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

"""Replays task bodies an API wrote earlier through this worker.

The API and the worker deploy separately, and the queue holds bodies across
a deploy, so a worker must run what an older API sent. A round trip through
today's codec cannot show that: both ends move together. These bodies are
frozen when recorded. main-8c09b52.json came from main's API before the
v26.12.08 merge, using that tree's own codec and DTOs; this-branch.json from
this branch's API, so a later sync that breaks it fails here.

To re-record this-branch.json after registering a job, add its case to
test_job_codec.CASES, then from backend/ with PROJECT_ID set run:

    uv run python -m tests.jobs.test_recorded_payloads
"""

import functools
import inspect
import json
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from main import app
from src.database import get_db
from src.jobs import internal_jobs_controller as controller
from src.jobs.job_codec import encode_call
from src.jobs.job_registry import ALLOWED_JOBS, job_name, resolve_job
from src.jobs.task_auth import verify_task_token
from tests.jobs.test_job_routing import (
    _keyword_names,
    _registered_submit_calls,
)

RECORDED = Path(__file__).parent / "recorded_payloads"
THIS_BRANCH = RECORDED / "this-branch.json"


def _load(path: Path) -> list[dict]:
    return json.loads(path.read_text())["payloads"]


def _all_payloads():
    for path in sorted(RECORDED.glob("*.json")):
        for payload in _load(path):
            case = payload["case"]
            yield pytest.param(payload, id=f"{path.stem}: {case}")


@pytest.fixture(name="worker")
def fixture_worker():
    """The worker endpoint, stopping just before it would run the job."""

    async def override_get_db():
        yield AsyncMock()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[verify_task_token] = lambda: None
    gcs = MagicMock()
    ran = []

    def run_local(fn, /, **kwargs):
        ran.append((fn, kwargs))
        future = Future()
        future.set_result(None)
        return future

    with (
        patch.object(controller, "GcsService", return_value=gcs),
        patch.object(controller, "is_processing", AsyncMock(return_value=True)),
        patch.object(controller, "fail_processing_job", AsyncMock()),
        TestClient(app, raise_server_exceptions=False) as http,
    ):
        with patch.object(http.app.state.executor, "run_local", run_local):
            yield http, gcs, ran
    app.dependency_overrides.clear()


@pytest.mark.parametrize("payload", _all_payloads())
def test_a_recorded_body_decodes_and_binds_on_this_worker(worker, payload):
    http, gcs, ran = worker
    staged = {
        uri: bytes.fromhex(data) for uri, data in payload["staged_hex"].items()
    }
    gcs.download_bytes_from_gcs.side_effect = staged.get

    response = http.post("/internal/jobs/run", json=payload["body"])

    assert response.json() == {"status": "done"}
    [(fn, kwargs)] = ran
    assert job_name(fn) == payload["body"]["job"]
    inspect.signature(fn).bind(**kwargs)


def test_every_registered_job_has_a_body_recorded_from_this_branch():
    assert {p["body"]["job"] for p in _load(THIS_BRANCH)} == ALLOWED_JOBS


def test_recorded_bodies_carry_the_arguments_their_call_sites_pass():
    # A body recorded from hand-picked arguments proves little if the real
    # call site passes others; this ties each recording to the call text.
    recorded = {}
    for payload in _load(THIS_BRANCH):
        recorded.setdefault(payload["body"]["job"], []).append(
            set(payload["body"]["kwargs"])
        )
    for name, call in _registered_submit_calls():
        params = list(inspect.signature(resolve_job(name)).parameters)
        definite = set(params[: len(call.args) - 1]) | {
            kw.arg for kw in call.keywords if kw.arg
        }
        possible = definite | _keyword_names(call)
        assert any(
            definite <= keys <= possible for keys in recorded[name]
        ), name


def _stage_hex(staged: dict[str, str], data: bytes) -> str:
    uri = f"gs://bucket/job_payloads/recorded-{len(staged)}"
    staged[uri] = data.hex()
    return uri


def _record() -> None:
    # pylint: disable=import-outside-toplevel
    from tests.jobs.test_job_codec import CASES

    payloads = []
    for case_id, fn, kwargs in CASES:
        staged: dict[str, str] = {}
        stage = functools.partial(_stage_hex, staged)
        ids = kwargs.get("media_item_ids", kwargs.get("media_item_id"))
        id_field = (
            "media_item_ids" if isinstance(ids, list) else "media_item_id"
        )
        body = {
            "job": job_name(fn),
            id_field: ids,
            "kwargs": encode_call(fn, (), kwargs, stage_bytes=stage),
        }
        payloads.append({"case": case_id, "body": body, "staged_hex": staged})
    document = {
        "recorded_from": "this branch's API, from test_job_codec.CASES",
        "payloads": payloads,
    }
    THIS_BRANCH.write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n"
    )


if __name__ == "__main__":
    _record()
