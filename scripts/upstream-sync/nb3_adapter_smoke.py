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

"""Smoke-test upstream's Nano Banana 3 adapter against live Vertex AI.

Usage (from backend/, with gcloud application-default credentials):
    uv run python ../scripts/upstream-sync/nb3_adapter_smoke.py \
        --project twco-creative-studio

This makes real, billed Vertex calls. It is run by hand after an upstream sync
and never by CI or by an agent. `--project` is required on purpose: there is
no default and no environment fallback, so it cannot hit a project by accident.

Five cases, each printed as PASS or FAIL: 1K text-to-image, an edit with a
reference image, 4K, a batch of two, and a 2K clean upscale. Exits 1 if any
case fails.
"""

from __future__ import annotations

import argparse
import asyncio
import struct
import sys
import zlib
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

DEFAULT_LOCATION = "global"
PROMPT = "A red paper boat on calm water, soft morning light."
EDIT_PROMPT = "Make the boat blue."


def tiny_png(size: int = 64) -> bytes:
    """A solid-colour PNG, built without any imaging library."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    row = b"\x00" + b"\xc8\x30\x30" * size
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(row * size))
        + chunk(b"IEND", b"")
    )


async def _generate(adapter: Any, expected_images: int = 1, **kwargs: Any):
    result = await adapter.generate_content(**kwargs)
    images = [i for i in result.images if i.data]
    if len(images) < expected_images:
        raise AssertionError(f"expected {expected_images} image(s), got {len(images)}")


async def case_text_to_image_1k(adapter: Any) -> None:
    await _generate(adapter, prompt=PROMPT, image_size="1K")


async def case_edit_with_reference(adapter: Any) -> None:
    await _generate(
        adapter,
        prompt=EDIT_PROMPT,
        reference_images=[(tiny_png(), "image/png")],
        image_size="1K",
    )


async def case_4k(adapter: Any) -> None:
    await _generate(adapter, prompt=PROMPT, image_size="4K")


async def case_batch_of_two(adapter: Any) -> None:
    await asyncio.gather(
        _generate(adapter, prompt=PROMPT, image_size="1K"),
        _generate(adapter, prompt=PROMPT + " Wider shot.", image_size="1K"),
    )


async def case_clean_upscale_2k(adapter: Any) -> None:
    upscaled = await adapter.upscale_images([(tiny_png(), "image/png")], "2K")
    if len(upscaled) != 1 or not upscaled[0][0]:
        raise AssertionError(f"expected 1 upscaled image, got {len(upscaled)}")


CASES: tuple[tuple[str, Callable[[Any], Awaitable[None]]], ...] = (
    ("1K text-to-image", case_text_to_image_1k),
    ("edit with a reference image", case_edit_with_reference),
    ("4K image", case_4k),
    ("batch of two", case_batch_of_two),
    ("2K clean upscale", case_clean_upscale_2k),
)


async def run_cases(adapter: Any) -> list[tuple[str, str | None]]:
    """Runs every case; returns (name, error) with error None on a pass."""
    results: list[tuple[str, str | None]] = []
    for name, case in CASES:
        try:
            await case(adapter)
            results.append((name, None))
        except Exception as error:  # a failing case must not stop the rest
            results.append((name, f"{type(error).__name__}: {error}"))
    return results


def print_results(results: list[tuple[str, str | None]], out=None) -> int:
    """Prints PASS or FAIL per case and returns the process exit code."""
    out = out or sys.stdout
    for name, error in results:
        print(f"PASS  {name}" if error is None else f"FAIL  {name}: {error}", file=out)
    failed = sum(1 for _, error in results if error is not None)
    print(f"{len(results) - failed} passed, {failed} failed", file=out)
    return 1 if failed else 0


def default_adapter_factory(project: str, location: str) -> Any:
    """Builds the real adapter. Imported late so tests need no backend deps."""
    backend = Path(__file__).resolve().parents[2] / "backend"
    sys.path.insert(0, str(backend))
    from src.images.nano_banana_3_adapter import NanoBanana3Adapter

    return NanoBanana3Adapter(project_id=project, location=location)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--project",
        required=True,
        help="GCP project to call. No default, so it is always deliberate.",
    )
    parser.add_argument("--location", default=DEFAULT_LOCATION)
    return parser


def main(
    argv: list[str] | None = None,
    adapter_factory: Callable[[str, str], Any] = default_adapter_factory,
) -> int:
    args = build_parser().parse_args(argv)
    if not args.project.strip():
        print("--project must name a GCP project.", file=sys.stderr)
        return 2
    adapter = adapter_factory(args.project.strip(), args.location)
    return print_results(asyncio.run(run_cases(adapter)))


if __name__ == "__main__":
    sys.exit(main())
