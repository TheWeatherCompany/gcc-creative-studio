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
"""Guards routing jobs from upstream's plain executor.submit(...) call text.

Upstream calls executor.submit(job, ...) and an upstream sync keeps that text,
so the executor itself must recognise a job and track the row(s) it names.
"""

import ast
import importlib
import threading
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from main import lifespan
from src.common import generation_executor
from src.common.generation_executor import INTERRUPTED_ERROR_MESSAGE
from src.jobs.job_registry import ALLOWED_JOBS, resolve_job, tracked_ids
from tests.jobs.test_job_registry import register_jobs
from tests.jobs.test_job_rows import _CREATE_MEDIA_ITEMS

SRC = Path(__file__).resolve().parents[2] / "src"
# The executor itself: its submit calls pass the job through, not a job.
EXECUTOR_MODULES = {"src.common.generation_executor"}
# Submitted to the executor but not a generation job: no media item row to
# track, so it runs on the API pool untracked by design.
UNTRACKED_OK = {
    "src.brand_guidelines.brand_guideline_service"
    ":_process_brand_guideline_in_background",
}
runs = []


def _single_job(media_item_id: int):
    runs.append(media_item_id)
    # Still running when the test's lifespan shuts down.
    threading.Event().wait(timeout=0.5)


def _batch_job(media_item_ids: list[int]):
    runs.append(media_item_ids)
    threading.Event().wait(timeout=0.5)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fn,args,kwargs,ids",
    [
        (_single_job, (), {"media_item_id": 1}, [1]),
        (_single_job, (1,), {}, [1]),
        (_batch_job, (), {"media_item_ids": [1, 2]}, [1, 2]),
    ],
    ids=["by keyword", "positional", "batch"],
)
async def test_an_in_process_job_runs_once_and_is_failed_on_shutdown(
    monkeypatch, tmp_path, fn, args, kwargs, ids
):
    # in_process mode: the job runs on the API's own pool, so a deploy that
    # stops the process must fail every row the job was working on.
    register_jobs(monkeypatch, _single_job, _batch_job)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/jobs.db")
    async with engine.begin() as conn:
        await conn.execute(text(_CREATE_MEDIA_ITEMS))
        await conn.execute(
            text(
                "INSERT INTO media_items (id, status) VALUES"
                " (1, 'processing'), (2, 'processing'), (3, 'processing')"
            )
        )
    runs.clear()
    app = FastAPI()

    with patch.object(
        generation_executor,
        "async_session_local",
        async_sessionmaker(engine, expire_on_commit=False),
    ):
        async with lifespan(app):
            app.state.executor.submit(fn, *args, **kwargs)
            assert sorted(app.state.executor.inflight_job_ids()) == ids

    async with engine.connect() as conn:
        result = await conn.execute(
            text("SELECT id, status, error_message FROM media_items")
        )
        rows = {r.id: (r.status, r.error_message) for r in result}
    await engine.dispose()
    assert rows == {
        i: (
            ("failed", INTERRUPTED_ERROR_MESSAGE)
            if i in ids
            else ("processing", None)
        )
        for i in (1, 2, 3)
    }
    assert runs == [kwargs.get("media_item_ids", 1)]


def _submit_calls():
    """Yields (module, call node) for each .submit(...) call under src."""
    for path in sorted(SRC.rglob("*.py")):
        module = ".".join(path.relative_to(SRC.parent).with_suffix("").parts)
        if module in EXECUTOR_MODULES:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "submit"
            ):
                yield module, node


def _submitted_name(module: str, call: ast.Call) -> str:
    """The module:qualname of the function a submit call hands over."""
    assert call.args and isinstance(call.args[0], ast.Name), ast.unparse(call)
    fn = getattr(importlib.import_module(module), call.args[0].id)
    return f"{fn.__module__}:{fn.__qualname__}"


def _registered_submit_calls():
    """Yields (job name, call node) for each executor.submit(job, ...)."""
    for module, call in _submit_calls():
        name = _submitted_name(module, call)
        if name in ALLOWED_JOBS:
            yield name, call


def _keyword_names(call: ast.Call) -> set[str]:
    """Every keyword a call can pass, including constant-key ** dicts.

    Upstream's upload-upscale call adds media_index with
    **({"media_index": ...} if media_index else {}); any other ** hides the
    names, so it fails.
    """
    names = set()
    for kw in call.keywords:
        if kw.arg:
            names.add(kw.arg)
            continue
        value = kw.value
        dicts = (
            [value.body, value.orelse]
            if isinstance(value, ast.IfExp)
            else [value]
        )
        for d in dicts:
            assert isinstance(d, ast.Dict), ast.unparse(call)
            for key in d.keys:
                assert isinstance(key, ast.Constant), ast.unparse(call)
                names.add(key.value)
    return names


def test_every_submitted_function_is_a_registered_job_or_known_untracked():
    # submit() runs an unregistered function on the API pool untracked: never
    # sent to the worker and never failed on shutdown. Removing a job from
    # ALLOWED_JOBS, or an upstream sync adding one, must not pass quietly.
    submitted = {
        _submitted_name(module, call) for module, call in _submit_calls()
    }
    assert submitted - UNTRACKED_OK == ALLOWED_JOBS
    assert UNTRACKED_OK <= submitted


def test_every_job_is_submitted_with_upstreams_call_text_and_binds_its_rows():
    # A call that binds no media_item_id raises TypeError at submit time, which
    # the services' mocked executors never see. Checks our call sites now and
    # upstream's after a sync.
    calls = list(_registered_submit_calls())
    assert {name for name, _ in calls} == ALLOWED_JOBS
    for name, call in calls:
        assert not any(isinstance(a, ast.Starred) for a in call.args), name
        tracked_ids(
            resolve_job(name),
            tuple([1] for _ in call.args[1:]),
            {kw: [1] for kw in _keyword_names(call)},
        )
