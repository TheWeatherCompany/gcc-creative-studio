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

"""Guards a Nano Banana 3 clean-upscale batch across the Cloud Tasks boundary.

The batch carries its images inside a list of dataclasses, and its rows
finish one by one, so a delivery has to stage nested bytes and a retry has to
skip the rows that already finished. Each test enqueues through the real
CloudTasksExecutor and runs upstream's real job on the worker endpoint; only
Vertex, GCS and the database are faked.
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from main import app
from src.common.schema.media_item_model import JobStatusEnum
from src.database import get_db
from src.images.nb3_upscale_handlers import (
    _process_clean_upscale_in_background,
)
from src.jobs import internal_jobs_controller as controller
from src.jobs.dispatch import CloudTasksExecutor
from src.jobs.internal_jobs_controller import JOB_REJECTED_MESSAGE
from src.jobs.task_auth import verify_task_token
from tests.jobs.test_job_codec import clean_upscale_call, png_bytes

# Cloud Tasks rejects a task bigger than this.
TASK_SIZE_LIMIT = 1_000_000


class _BlobStore:
    """Stands in for GcsService on both sides of the queue."""

    def __init__(self):
        self.blobs = {}
        self.deleted = []

    def upload_bytes_to_gcs(
        self, content_bytes, destination_blob_name, mime_type
    ):
        del mime_type
        uri = f"gs://bucket/{destination_blob_name}"
        self.blobs[uri] = content_bytes
        return uri

    def download_bytes_from_gcs(self, gcs_uri):
        return self.blobs.get(gcs_uri)

    def delete_blob_from_uri(self, gcs_uri):
        self.deleted.append(gcs_uri)


class _Adapter:
    """Upstream's NB3 adapter, answering each image with a PNG."""

    model_id = "nb3"
    location = "global"

    def __init__(self):
        self.inputs = []

    async def upscale_images(self, inputs, **_):
        self.inputs.append([data for data, _ in inputs])
        return [(png_bytes(), "image/png") for _ in inputs]


class _Rows:
    """Records the media_items writes the job makes, per row."""

    def __init__(self):
        self.writes = {}

    def repository(self, db):
        rows = self

        class _Repo:
            def __init__(self):
                self.db = db

            async def update(self, media_item_id, data):
                rows.writes.setdefault(media_item_id, []).append(data["status"])
                return object()

        return _Repo()


class _WorkerDatabase:
    async def __aenter__(self):
        return MagicMock(
            return_value=MagicMock(
                __aenter__=AsyncMock(return_value=AsyncMock()),
                __aexit__=AsyncMock(return_value=None),
            )
        )

    async def __aexit__(self, *exc):
        return None


def _enqueue(kwargs, store):
    """Returns the task body the API would send for this job call."""
    tasks = MagicMock()
    executor = CloudTasksExecutor(
        queue_path="projects/p/locations/l/queues/q",
        target_url="https://worker.example",
        invoker_sa="invoker@p.iam.gserviceaccount.com",
        dispatch_deadline_seconds=900,
        tasks_client=tasks,
        gcs_service=store,
        fail_job=MagicMock(side_effect=AssertionError("enqueue failed")),
        max_workers=1,
    )
    try:
        executor.submit(_process_clean_upscale_in_background, **kwargs)
    finally:
        executor.shutdown(wait=True)
    return tasks.create_task.call_args.kwargs["task"].http_request.body


@pytest.fixture(name="worker")
def fixture_worker():
    """The worker endpoint running upstream's real clean-upscale job."""

    async def override_get_db():
        yield AsyncMock()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[verify_task_token] = lambda: None
    store, adapter, rows = _BlobStore(), _Adapter(), _Rows()
    processing = set()
    output_gcs = MagicMock()
    output_gcs.upload_bytes_to_gcs.return_value = "gs://bucket/out.png"
    handlers = "src.images.nb3_upscale_handlers"
    with (
        patch.object(controller, "GcsService", return_value=store),
        patch.object(
            controller,
            "is_processing",
            AsyncMock(side_effect=lambda _, i: i in processing),
        ),
        patch.object(controller, "fail_processing_job", AsyncMock()) as fail,
        patch(f"{handlers}.WorkerDatabase", _WorkerDatabase),
        patch(f"{handlers}.MediaRepository", side_effect=rows.repository),
        patch(f"{handlers}._make_nb3_adapter", return_value=adapter),
        patch(f"{handlers}.GcsService", return_value=output_gcs),
        patch(f"{handlers}.record_lineage_safely", AsyncMock()),
        patch(
            "src.images.nb3_generation_handlers"
            ".generate_image_thumbnail_from_gcs",
            return_value="gs://bucket/thumb.png",
        ),
        TestClient(app, raise_server_exceptions=False) as http,
    ):
        yield http, store, adapter, rows, processing, fail
    app.dependency_overrides.clear()


def test_a_large_batch_crosses_the_queue_by_reference_and_is_cleaned_up(
    worker,
):
    http, store, adapter, rows, processing, _ = worker
    # Noise barely compresses, so the two PNGs alone exceed the task limit.
    pngs = [png_bytes(size=600, noise=True), png_bytes(size=600, noise=True)]
    assert sum(map(len, pngs)) > TASK_SIZE_LIMIT
    kwargs = clean_upscale_call(*pngs)

    body = _enqueue(kwargs, store)

    assert len(body) < TASK_SIZE_LIMIT
    assert b"PNG" not in body
    staged = set(store.blobs)
    processing.update(kwargs["media_item_ids"])
    response = http.post("/internal/jobs/run", json=json.loads(body))
    assert response.json() == {"status": "done"}
    assert adapter.inputs == [pngs]
    assert rows.writes == {
        i: [JobStatusEnum.COMPLETED] for i in kwargs["media_item_ids"]
    }
    assert sorted(store.deleted) == sorted(staged)


def test_a_retried_batch_runs_only_the_rows_that_had_not_finished(worker):
    http, store, adapter, rows, processing, _ = worker
    pngs = [png_bytes(size=8), png_bytes(size=16), png_bytes(size=24)]
    kwargs = clean_upscale_call(*pngs)
    first, *rest = kwargs["media_item_ids"]
    body = json.loads(_enqueue(kwargs, store))
    # The first attempt finished the first row, then its instance died.
    processing.update(rest)

    response = http.post("/internal/jobs/run", json=body)

    assert response.json() == {"status": "done"}
    # Upstream zips IDs with specs strictly: the specs were sliced with them.
    assert adapter.inputs == [pngs[1:]]
    assert first not in rows.writes
    assert rows.writes == {i: [JobStatusEnum.COMPLETED] for i in rest}


def test_a_batch_whose_specs_do_not_match_its_ids_is_rejected(worker):
    http, store, adapter, rows, processing, fail = worker
    kwargs = clean_upscale_call(png_bytes(size=8), png_bytes(size=16))
    body = json.loads(_enqueue(kwargs, store))
    body["kwargs"]["specs"] = body["kwargs"]["specs"][:1]
    # Only the first row is left, so slicing by position alone would pair
    # it with a spec and run, hiding that the lists no longer line up.
    processing.add(kwargs["media_item_ids"][0])

    response = http.post("/internal/jobs/run", json=body)

    assert response.json() == {"status": "rejected"}
    assert [c.args[1:] for c in fail.await_args_list] == [
        (i, JOB_REJECTED_MESSAGE) for i in kwargs["media_item_ids"]
    ]
    assert not adapter.inputs
    assert not rows.writes
