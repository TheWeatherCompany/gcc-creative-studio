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
"""Guards the allowlist between the API and the worker.

An upstream sync that renames or moves a job function breaks dispatch; the
first tests catch that. The rest keep the worker from importing arbitrary
names out of a request body.
"""

import inspect
import json
import typing

import pytest

from src.jobs import job_registry
from src.jobs.job_registry import (
    ALIGNED_WITH_IDS,
    ALLOWED_JOBS,
    MEDIA_ITEM_IDS_PARAM,
    UnknownJobError,
    job_name,
    resolve_job,
)


def register_jobs(monkeypatch, *fns):
    """Adds test-only job functions to ALLOWED_JOBS for one test."""
    monkeypatch.setattr(
        job_registry,
        "ALLOWED_JOBS",
        job_registry.ALLOWED_JOBS
        | {f"{fn.__module__}:{fn.__qualname__}" for fn in fns},
    )


@pytest.mark.parametrize("name", sorted(ALLOWED_JOBS))
def test_every_allowed_job_resolves_to_itself(name):
    assert job_name(resolve_job(name)) == name


@pytest.mark.parametrize("name", sorted(ALLOWED_JOBS))
def test_every_allowed_job_names_the_rows_it_tracks(name):
    # The executor tracks, fails on shutdown and sends to the worker the ID(s)
    # a job binds under these names, so a sync that renames one loses them.
    params = list(inspect.signature(resolve_job(name)).parameters)
    assert ("media_item_id" in params) != ("media_item_ids" in params)
    assert params[0] in ("media_item_id", "media_item_ids")


@pytest.mark.parametrize(
    "name",
    sorted(
        n
        for n in ALLOWED_JOBS
        if MEDIA_ITEM_IDS_PARAM in inspect.signature(resolve_job(n)).parameters
    ),
)
def test_every_list_argument_of_a_batch_job_is_aligned_with_its_ids(name):
    # A retry of a part-finished batch drops the finished IDs and slices the
    # declared arguments to match. An upstream list argument left off the
    # declaration would keep every entry, and clean upscale's
    # zip(..., strict=True) would raise on the retry.
    hints = typing.get_type_hints(resolve_job(name))
    lists = {
        param
        for param, hint in hints.items()
        if param != MEDIA_ITEM_IDS_PARAM
        and list
        in {typing.get_origin(h) for h in (hint, *typing.get_args(hint))}
    }
    assert lists == set(ALIGNED_WITH_IDS.get(name, ()))


def test_aligned_arguments_are_declared_only_for_registered_jobs():
    # A misspelled or renamed job name here would silently stop slicing.
    assert set(ALIGNED_WITH_IDS) <= ALLOWED_JOBS


@pytest.mark.parametrize(
    "name",
    [
        "os:system",
        "src.images.imagen_service:ImagenService",
        "not-a-job-name",
    ],
)
def test_unlisted_names_are_never_resolved(name):
    with pytest.raises(UnknownJobError):
        resolve_job(name)


def test_unlisted_functions_cannot_be_dispatched():
    with pytest.raises(UnknownJobError):
        job_name(json.dumps)
