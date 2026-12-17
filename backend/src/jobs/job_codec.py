# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Turns a job call into a JSON body for Cloud Tasks, and back again.

Each argument is serialized with the job function's own type hint, so the
upstream-owned job signatures stay the single source of truth. Raw bytes are
too big for a task body (1 MB cap), so they are staged in GCS and the body
carries a reference instead, wherever they sit: a top-level argument, or a
field of a DTO or dataclass inside a list (clean upscale's specs).

Some upstream hints are looser than the calls (upload-upscale passes None for
a str gcs_uri and an int source_asset_id). In-process nothing checks them, so
for parity a value that would not validate against its own hint is sent
untyped, returned as-is on decode, and logged once per process as hint
drift.
"""

import dataclasses
import inspect
import logging
import typing
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, TypeAdapter, ValidationError

logger = logging.getLogger(__name__)

STAGED_BYTES_KEY = "__staged_bytes_uri__"
RAW_VALUE_KEY = "__raw__"
_UNTYPED = TypeAdapter(Any)
# (function, parameter) pairs already logged, so a known drift warns once per
# process rather than on every job.
_logged_drift: set[tuple[str, str]] = set()


def _hints(fn: Callable) -> dict[str, Any]:
    return typing.get_type_hints(fn)


def _is_staged(raw: Any) -> bool:
    return isinstance(raw, dict) and set(raw) == {STAGED_BYTES_KEY}


def _is_untyped(raw: Any) -> bool:
    return isinstance(raw, dict) and set(raw) == {RAW_VALUE_KEY}


def _contains_bytes(value: Any) -> bool:
    if isinstance(value, (bytes, bytearray)):
        return True
    if isinstance(value, BaseModel):
        return any(_contains_bytes(v) for v in dict(value).values())
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return any(
            _contains_bytes(getattr(value, f.name))
            for f in dataclasses.fields(value)
        )
    if isinstance(value, dict):
        return any(_contains_bytes(v) for v in value.values())
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_contains_bytes(v) for v in value)
    return False


def _stage_tree(tree: Any, stage_bytes: Callable[[bytes], str]) -> Any:
    """Replaces every bytes leaf of a python-mode dump with a staged ref."""
    if isinstance(tree, (bytes, bytearray)):
        return {STAGED_BYTES_KEY: stage_bytes(bytes(tree))}
    if isinstance(tree, dict):
        return {k: _stage_tree(v, stage_bytes) for k, v in tree.items()}
    if isinstance(tree, (list, tuple, set, frozenset)):
        return [_stage_tree(v, stage_bytes) for v in tree]
    return tree


def _hydrate(raw: Any, load_bytes: Callable[[str], bytes]) -> Any:
    """Loads every staged ref in a JSON tree back into bytes."""
    if _is_staged(raw):
        return load_bytes(raw[STAGED_BYTES_KEY])
    if isinstance(raw, dict):
        return {k: _hydrate(v, load_bytes) for k, v in raw.items()}
    if isinstance(raw, list):
        return [_hydrate(v, load_bytes) for v in raw]
    return raw


def _json_safe(tree: Any, stage_bytes: Callable[[bytes], str]) -> Any:
    return _UNTYPED.dump_python(_stage_tree(tree, stage_bytes), mode="json")


def _encode_value(
    fn: Callable,
    name: str,
    hint: Any,
    value: Any,
    stage_bytes: Callable[[bytes], str],
) -> Any:
    adapter = TypeAdapter(hint)
    # JSON mode would inline bytes, so a value holding any is dumped to
    # Python objects first and each bytes leaf staged.
    has_bytes = _contains_bytes(value)
    mode = "python" if has_bytes else "json"
    # The validate check below covers mismatches, so skip per-call warnings.
    dumped = adapter.dump_python(
        value, mode=mode, by_alias=True, warnings=False
    )
    try:
        adapter.validate_python(dumped)
    except ValidationError:
        if (fn.__qualname__, name) not in _logged_drift:
            _logged_drift.add((fn.__qualname__, name))
            logger.warning(
                "Job argument %s of %s does not match its type hint; "
                "sending it untyped.",
                name,
                fn.__qualname__,
            )
        untyped = _UNTYPED.dump_python(value, mode=mode)
        return {
            RAW_VALUE_KEY: (
                _json_safe(untyped, stage_bytes) if has_bytes else untyped
            )
        }
    return _json_safe(dumped, stage_bytes) if has_bytes else dumped


def encode_call(
    fn: Callable,
    args: tuple,
    kwargs: dict[str, Any],
    stage_bytes: Callable[[bytes], str],
) -> dict[str, Any]:
    """Returns the JSON-safe keyword arguments for calling fn later."""
    bound = inspect.signature(fn).bind(*args, **kwargs)
    hints = _hints(fn)
    encoded = {}
    for name, value in bound.arguments.items():
        if isinstance(value, (bytes, bytearray)):
            encoded[name] = {STAGED_BYTES_KEY: stage_bytes(bytes(value))}
        else:
            encoded[name] = _encode_value(
                fn, name, hints.get(name, Any), value, stage_bytes
            )
    return encoded


def decode_call(
    fn: Callable,
    encoded: dict[str, Any],
    load_bytes: Callable[[str], bytes],
) -> dict[str, Any]:
    """Rebuilds fn's keyword arguments, validating typed ones by hint."""
    hints = _hints(fn)
    kwargs = {}
    for name, raw in encoded.items():
        if _is_staged(raw):
            kwargs[name] = load_bytes(raw[STAGED_BYTES_KEY])
        elif _is_untyped(raw):
            kwargs[name] = _hydrate(raw[RAW_VALUE_KEY], load_bytes)
        else:
            kwargs[name] = TypeAdapter(hints.get(name, Any)).validate_python(
                _hydrate(raw, load_bytes)
            )
    return kwargs


def staged_uris(encoded: Any) -> list[str]:
    """Returns the GCS URIs of every staged bytes value, at any depth."""
    if _is_staged(encoded):
        return [encoded[STAGED_BYTES_KEY]]
    if isinstance(encoded, dict):
        children = encoded.values()
    elif isinstance(encoded, list):
        children = encoded
    else:
        return []
    return [uri for child in children for uri in staged_uris(child)]
