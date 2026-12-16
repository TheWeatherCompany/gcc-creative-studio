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

"""Endpoints Cloud Tasks and Cloud Scheduler call to run and sweep jobs.

/run executes one job inside the request, so Cloud Run sees the work and can
scale on it. Response codes drive Cloud Tasks retries: a job function records
its own failures and returns, so a normal return is 200 (no retry). Only a
crash or a timeout produces a retry, which is exactly the OOM case.
"""

import asyncio
import inspect
import logging
from functools import partial
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from src.common.storage_service import GcsService
from src.database import get_db
from src.jobs.job_codec import decode_call, staged_uris
from src.jobs.job_registry import narrow_batch, resolve_job
from src.jobs.job_rows import (
    fail_processing_job,
    fail_stale_jobs,
    is_processing,
)
from src.jobs.task_auth import verify_task_token

logger = logging.getLogger(__name__)

# Shown in the UI as "<Media> generation failed: <message>".
JOB_REJECTED_MESSAGE = (
    "The job could not be started on the worker. Please try again."
)
SWEPT_MESSAGE = "The job stopped responding. Please try again."

router = APIRouter(
    prefix="/internal/jobs",
    tags=["Internal Jobs"],
    dependencies=[Depends(verify_task_token)],
)


class RunJobRequest(BaseModel):
    """A single-ID job sends media_item_id; a batch job, media_item_ids."""

    # Fields an API adds to the envelope need a worker that reads them, so
    # an unknown one is refused rather than ignored (run_job fails the rows;
    # FastAPI's 422 would be retried). kwargs stays open: job signature
    # drift is caught when the arguments are bound.
    model_config = ConfigDict(extra="forbid")

    job: str
    media_item_id: int | None = None
    media_item_ids: list[int] | None = None
    kwargs: dict[str, Any]


def _named_ids(payload: dict[str, Any]) -> list[int]:
    """The row IDs an envelope that failed validation still names."""
    ids = payload.get("media_item_ids")
    if not isinstance(ids, list):
        ids = [payload.get("media_item_id")]
    return [i for i in ids if isinstance(i, int) and not isinstance(i, bool)]


def _load_staged(gcs: GcsService, uri: str) -> bytes:
    data = gcs.download_bytes_from_gcs(uri)
    if not data:
        raise RuntimeError(f"Staged job payload is missing: {uri}")
    return data


@router.post("/run")
async def run_job(
    request: Request,
    payload: dict[str, Any] = Body(...),
    db: AsyncSession = Depends(get_db),
):
    try:
        body = RunJobRequest.model_validate(payload)
    except ValidationError:
        # Validated here rather than by FastAPI: its 422 is retried by Cloud
        # Tasks until the queue gives up, with the rows left PROCESSING.
        ids = _named_ids(payload)
        logger.exception(
            "Rejected a job envelope.",
            extra={"json_fields": {"media_ids": ids}},
        )
        for rejected_id in ids:
            await fail_processing_job(db, rejected_id, JOB_REJECTED_MESSAGE)
        return {"status": "rejected"}
    if (body.media_item_id is None) == (not body.media_item_ids):
        raise HTTPException(
            status_code=400,
            detail="Send exactly one of media_item_id or media_item_ids.",
        )
    if body.media_item_ids:
        ids, id_log = body.media_item_ids, {"media_ids": body.media_item_ids}
    else:
        ids, id_log = [body.media_item_id], {"media_id": body.media_item_id}
    log_fields = {"json_fields": {**id_log, "job": body.job}}
    processing = [i for i in ids if await is_processing(db, i)]
    if not processing:
        # Finished, failed, swept, or a duplicate delivery. A batch runs
        # while any of its rows is still PROCESSING.
        return {"status": "skipped"}
    # End the read transaction now: the job below can run for minutes.
    await db.rollback()

    gcs = GcsService()
    try:
        fn = resolve_job(body.job)
        kwargs = await asyncio.to_thread(
            decode_call, fn, body.kwargs, partial(_load_staged, gcs)
        )
        if body.media_item_ids:
            # A retry after a crash mid-batch: rows that already finished
            # must not be generated and written again.
            kwargs = narrow_batch(body.job, kwargs, set(processing))
        # The API and worker deploy separately. If their job signatures differ,
        # calling fn would raise TypeError: a 500, a retry that fails the same
        # way, and a row left PROCESSING until the sweep.
        inspect.signature(fn).bind(**kwargs)
    except Exception:  # UnknownJobError, bad arguments, a missing blob
        logger.exception("Rejected a job delivery.", extra=log_fields)
        for rejected_id in ids:
            await fail_processing_job(db, rejected_id, JOB_REJECTED_MESSAGE)
        return {"status": "rejected"}

    # run_local, deliberately NOT .submit: that would track the job, and on a
    # cloud_tasks executor enqueue it again. PR #43's shutdown handler fails
    # every job the executor tracks. A job running here must stay PROCESSING
    # when its instance dies, so the Cloud Tasks retry (which skips
    # non-PROCESSING rows) can run it again. The app's pool, not to_thread,
    # keeps long jobs bounded by GENERATION_MAX_WORKERS and out of the default
    # pool that token checks and GCS calls share.
    await asyncio.wrap_future(
        request.app.state.executor.run_local(fn, **kwargs)
    )

    # Only after success: a crash leaves the bytes for the retry, and the
    # bucket's lifecycle rule removes anything left behind.
    for uri in staged_uris(body.kwargs):
        await asyncio.to_thread(gcs.delete_blob_from_uri, uri)
    return {"status": "done"}


@router.post("/sweep")
async def sweep_stuck_jobs(db: AsyncSession = Depends(get_db)):
    count = await fail_stale_jobs(db, SWEPT_MESSAGE)
    if count:
        logger.warning("Failed %d stuck generation job(s).", count)
    return {"failed": count}
