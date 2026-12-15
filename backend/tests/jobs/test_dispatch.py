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

"""Guards what the API sends to Cloud Tasks, and what happens when it can't."""

import functools
import json
import sqlite3
import threading
from unittest.mock import MagicMock

import pytest
from google.cloud import tasks_v2
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.audios.audio_service import _process_audio_in_background
from src.audios.dto.create_audio_dto import CreateAudioDto
from src.common.base_dto import GenerationModelEnum
from src.common.generation_executor import GenerationExecutor
from src.config.config_service import config_service
from src.images.dto.create_imagen_dto import CreateImagenDto
from src.images.imagen_service import (
    _process_image_in_background,
    _process_upload_upscale_in_background,
)
from src.jobs.dispatch import (
    ENQUEUE_FAILED_MESSAGE,
    CloudTasksExecutor,
    build_executor,
    fail_job_from_thread,
)
from src.jobs.job_codec import STAGED_BYTES_KEY, decode_call
from src.users.user_model import UserModel, UserRoleEnum
from src.videos.dto.create_veo_dto import CreateVeoDto
from src.videos.veo_service import _process_video_in_background
from tests.jobs.test_job_registry import register_jobs
from tests.jobs.test_job_rows import _CREATE_MEDIA_ITEMS

QUEUE = "projects/p/locations/us-central1/queues/q"
WORKER = "https://worker.example"
INVOKER = "invoker@p.iam.gserviceaccount.com"
USER = UserModel(
    id=3, email="u@example.com", roles=[UserRoleEnum.USER], name="U"
)
AUDIO_DTO = CreateAudioDto(
    workspace_id=1,
    prompt="A cute cat running",
    model=GenerationModelEnum.LYRIA_002,
    sample_count=1,
)
IMAGEN_DTO = CreateImagenDto(
    workspace_id=1,
    prompt="A sunset on a beach",
    generation_model=GenerationModelEnum.GEMINI_3_1_FLASH_IMAGE_PREVIEW,
    aspect_ratio="1:1",
)
VEO_DTO = CreateVeoDto(
    workspace_id=1,
    prompt="A cute cat running",
    generation_model=GenerationModelEnum.VEO_3_QUALITY,
    aspect_ratio="16:9",
    duration_seconds=5,
)


def _batch_job(media_item_ids: list[int], prompt: str):
    """Stands in for upstream's Nano Banana 3 jobs, which take a list."""


def _job_without_ids(prompt: str):
    """A registered job that names no row to track."""


class _RecordingTasksClient:
    def __init__(self, error=None):
        self.calls = []
        self.error = error

    def create_task(self, parent, task):
        if self.error:
            raise self.error
        self.calls.append((parent, task))


def _executor(client, fail_job, gcs=None):
    return CloudTasksExecutor(
        queue_path=QUEUE,
        target_url=WORKER,
        invoker_sa=INVOKER,
        dispatch_deadline_seconds=900,
        tasks_client=client,
        gcs_service=gcs or MagicMock(),
        fail_job=fail_job,
        max_workers=2,
    )


def test_enqueue_sends_an_oidc_task_the_worker_can_decode():
    client = _RecordingTasksClient()
    executor = _executor(client, fail_job=MagicMock())

    executor.submit(
        _process_audio_in_background, 7, AUDIO_DTO, "u@example.com", 3
    ).result(timeout=5)
    executor.shutdown()

    [(parent, task)] = client.calls
    request = task.http_request
    assert parent == QUEUE
    assert request.url == f"{WORKER}/internal/jobs/run"
    assert request.oidc_token.service_account_email == INVOKER
    assert request.oidc_token.audience == WORKER
    assert tasks_v2.Task.pb(task).dispatch_deadline.seconds == 900
    body = json.loads(request.body)
    # Exactly what workers before list jobs read, so either side can deploy
    # first and tasks already queued still run.
    assert set(body) == {"job", "media_item_id", "kwargs"}
    assert (
        body["job"] == "src.audios.audio_service:_process_audio_in_background"
    )
    assert body["media_item_id"] == 7
    assert decode_call(
        _process_audio_in_background, body["kwargs"], load_bytes=None
    ) == {
        "media_item_id": 7,
        "request_dto": AUDIO_DTO,
        "user_email": "u@example.com",
        "user_id": 3,
    }


def test_upload_bytes_go_to_gcs_not_into_the_task():
    uploaded = {}

    def upload(content_bytes, destination_blob_name, mime_type):
        uploaded[destination_blob_name] = content_bytes
        return f"gs://bucket/{destination_blob_name}"

    gcs = MagicMock()
    gcs.upload_bytes_to_gcs.side_effect = upload
    client = _RecordingTasksClient()
    executor = _executor(client, fail_job=MagicMock(), gcs=gcs)

    executor.submit(
        _process_upload_upscale_in_background,
        media_item_id=9,
        workspace_id=1,
        user=USER,
        gcs_uri=None,
        file_bytes=b"\x89PNG\r\n\x1a\n",
        filename="in.png",
        upscale_factor="x2",
        aspect_ratio=None,
        mime_type="image/png",
    ).result(timeout=5)
    executor.shutdown()

    [blob_name] = uploaded
    assert blob_name.startswith("job_payloads/")
    assert uploaded[blob_name] == b"\x89PNG\r\n\x1a\n"
    body = json.loads(client.calls[0][1].http_request.body)
    assert body["kwargs"]["file_bytes"] == {
        STAGED_BYTES_KEY: f"gs://bucket/{blob_name}"
    }


@pytest.mark.parametrize(
    "fn,args,kwargs,id_field",
    [
        (
            _process_image_in_background,
            (),
            {
                "media_item_id": 7,
                "request_dto": IMAGEN_DTO,
                "current_user": USER,
            },
            {"media_item_id": 7},
        ),
        (
            _process_video_in_background,
            (),
            {"media_item_id": 7, "request_dto": VEO_DTO, "user_email": "u@x"},
            {"media_item_id": 7},
        ),
        (
            _process_audio_in_background,
            (7, AUDIO_DTO, "u@example.com", 3),
            {},
            {"media_item_id": 7},
        ),
        (
            _batch_job,
            (),
            {"media_item_ids": [7, 8], "prompt": "p"},
            {"media_item_ids": [7, 8]},
        ),
    ],
    ids=["imagen by keyword", "veo by keyword", "audio positional", "batch"],
)
def test_a_submitted_job_is_one_task_in_flight_until_sent(
    monkeypatch, fn, args, kwargs, id_field
):
    # Upstream's call shapes. main.py's shutdown hook fails whatever
    # inflight_job_ids() lists, so a SIGTERM mid-enqueue must still see every
    # row of the job, and a sent one must not.
    register_jobs(monkeypatch, _batch_job)
    [tracked] = id_field.values()
    release = threading.Event()
    client = MagicMock()
    client.create_task.side_effect = lambda **_: release.wait(timeout=5)
    executor = _executor(client, fail_job=MagicMock())

    future = executor.submit(fn, *args, **kwargs)
    assert sorted(executor.inflight_job_ids()) == sorted(
        tracked if isinstance(tracked, list) else [tracked]
    )
    release.set()
    future.result(timeout=5)
    executor.shutdown()

    assert executor.inflight_job_ids() == []
    [call] = client.create_task.call_args_list
    body = json.loads(call.kwargs["task"].http_request.body)
    assert set(body) == {"job", "kwargs", *id_field}
    assert {k: body[k] for k in id_field} == id_field


@pytest.mark.parametrize(
    "fn,kwargs",
    [
        (_job_without_ids, {"prompt": "p"}),
        (_batch_job, {"media_item_ids": [], "prompt": "p"}),
    ],
    ids=["no media_item_id", "empty media_item_ids"],
)
def test_a_job_call_that_names_no_row_is_refused_before_queueing(
    monkeypatch, fn, kwargs
):
    # Nothing could track it or fail it, so the row would spin until the sweep.
    register_jobs(monkeypatch, _job_without_ids, _batch_job)
    client = _RecordingTasksClient()
    executor = _executor(client, fail_job=MagicMock())

    with pytest.raises(TypeError):
        executor.submit(fn, **kwargs)
    executor.shutdown()

    assert client.calls == []
    assert executor.inflight_job_ids() == []


def _unregistered_with_an_id(media_item_id: int, release: threading.Event):
    """Takes media_item_id like a job, but is not in ALLOWED_JOBS."""
    release.wait(timeout=5)
    return media_item_id


@pytest.mark.parametrize(
    "fn",
    [_unregistered_with_an_id, functools.partial(_unregistered_with_an_id)],
    ids=["function", "partial"],
)
def test_an_unregistered_callable_runs_here_untracked(fn):
    # Brand guidelines take this path, as does anything asyncio's
    # run_in_executor hands over, which may have no __qualname__. Only
    # registration routes a job, not having a media_item_id.
    client = _RecordingTasksClient()
    executor = _executor(client, fail_job=MagicMock())
    release = threading.Event()

    future = executor.submit(fn, 5, release)
    assert executor.inflight_job_ids() == []
    release.set()
    assert future.result(timeout=5) == 5
    executor.shutdown()

    assert client.calls == []


def _not_a_registered_job(media_item_id: int):
    """Stands in for a function someone forgot to add to ALLOWED_JOBS."""


@pytest.mark.parametrize(
    "client,fn,tracked,args",
    [
        (
            _RecordingTasksClient(error=RuntimeError("queue down")),
            _process_audio_in_background,
            5,
            (5, AUDIO_DTO, "u@example.com", 3),
        ),
        (_RecordingTasksClient(), _not_a_registered_job, 5, (5,)),
        (
            _RecordingTasksClient(error=RuntimeError("queue down")),
            _batch_job,
            [5, 6],
            ([5, 6], "p"),
        ),
    ],
    ids=["enqueue fails", "job not registered", "batch enqueue fails"],
)
def test_a_job_that_cannot_be_enqueued_is_failed_not_stranded(
    monkeypatch, client, fn, tracked, args
):
    register_jobs(monkeypatch, _batch_job)
    fail_job = MagicMock()
    executor = _executor(client, fail_job=fail_job)

    executor.submit_job(tracked, fn, *args).result(timeout=5)
    executor.shutdown()

    assert client.calls == []
    assert [c.args for c in fail_job.call_args_list] == [
        (i, ENQUEUE_FAILED_MESSAGE)
        for i in (tracked if isinstance(tracked, list) else [tracked])
    ]


@pytest.mark.parametrize(
    "mode,expected",
    [("in_process", GenerationExecutor), ("cloud_tasks", CloudTasksExecutor)],
)
def test_build_executor_follows_the_dispatch_mode(monkeypatch, mode, expected):
    monkeypatch.setattr(config_service, "JOB_DISPATCH_MODE", mode)
    monkeypatch.setattr(config_service, "JOB_TASKS_QUEUE", QUEUE)
    monkeypatch.setattr(config_service, "JOB_WORKER_URL", WORKER)
    monkeypatch.setattr(config_service, "JOB_TASKS_INVOKER_SA", INVOKER)
    executor = build_executor()
    try:
        assert type(executor) is expected
    finally:
        executor.shutdown()


def _sqlite_worker_database(path, error=None):
    """Stands in for WorkerDatabase: a fresh engine on the caller's loop."""

    class _FakeWorkerDatabase:
        engine = None

        async def __aenter__(self):
            if error:
                raise error
            self.engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
            return async_sessionmaker(self.engine, expire_on_commit=False)

        async def __aexit__(self, *exc):
            await self.engine.dispose()

    return _FakeWorkerDatabase


@pytest.mark.parametrize(
    "error,expected_row",
    [
        (None, ("failed", ENQUEUE_FAILED_MESSAGE)),
        (RuntimeError("database down"), ("processing", None)),
    ],
    ids=["marks the row failed", "swallows a database error"],
)
def test_fail_job_from_thread_works_from_a_pool_thread(
    monkeypatch, tmp_path, error, expected_row
):
    # A failed enqueue calls this on a pool thread, which has no event loop.
    # If it stops opening its own, the row is stranded as PROCESSING.
    path = tmp_path / "rows.db"
    with sqlite3.connect(path) as conn:
        conn.execute(_CREATE_MEDIA_ITEMS)
        conn.execute(
            "INSERT INTO media_items (id, status) VALUES (5, 'processing')"
        )
    monkeypatch.setattr(
        "src.jobs.dispatch.WorkerDatabase",
        _sqlite_worker_database(path, error),
    )
    escaped = []

    def run():
        try:
            fail_job_from_thread(5, ENQUEUE_FAILED_MESSAGE)
        except BaseException as exc:  # pylint: disable=broad-exception-caught
            escaped.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    thread.join(timeout=10)

    assert not escaped
    with sqlite3.connect(path) as conn:
        assert (
            conn.execute(
                "SELECT status, error_message FROM media_items WHERE id = 5"
            ).fetchone()
            == expected_row
        )
