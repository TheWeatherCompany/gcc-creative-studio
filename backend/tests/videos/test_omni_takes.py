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
"""Tests for Gemini Omni making several takes per prompt.

Omni returns one video per interaction, so N takes are N interactions whose
videos land on one media item, like the Gemini image fan-out.
"""

import base64
import itertools
import json
import logging
import os
import threading
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from google.genai import errors
from google.genai._gaos import models as sdk_models
from google.genai._gaos import utils as sdk_utils
from google.genai._gaos.google_genai import _normalize_create_body
from google.genai.interactions import Interaction, TextContent, VideoContent
from pydantic_core import PydanticSerializationError

from src.common.base_dto import GenerationModelEnum
from src.common.media_utils import VIDEO_THUMBNAIL_EXT
from src.config.config_service import config_service
from src.common.schema.media_item_model import (
    JobStatusEnum,
    MediaItemModel,
    MimeTypeEnum,
)
from src.videos.dto.create_veo_dto import CreateVeoDto
from src.videos.veo_service import (
    OMNI_CONTINUATION_BUG,
    OMNI_CONTINUATION_FALLBACK,
    _parent_interaction_context,
    _process_video_in_background,
)

MEDIA_ITEM_ID = 1234
NO_ASSET = object()
UPLOAD_URI = "gs://bucket/uploads/99.mp4"
VIDEO = VideoContent(
    data=base64.b64encode(b"fake-omni-video-bytes").decode(),
    mime_type="video/mp4",
)


def _interaction(contents):
    step = MagicMock(type="model_output", content=contents, signature="sig")
    return MagicMock(id="interaction-new", steps=[step])


def _video_uri(take):
    return f"gs://bucket/videos/{MEDIA_ITEM_ID}_{take}.mp4"


def _thumbnail_uri(take):
    return f"gs://bucket/thumbnails/{MEDIA_ITEM_ID}_{take}{VIDEO_THUMBNAIL_EXT}"


def _thumbnail(video_path):
    # Take 0 finishes last, so storing takes in completion order would show.
    if video_path.endswith("_0.mp4"):
        time.sleep(0.2)
    return video_path.replace(".mp4", VIDEO_THUMBNAIL_EXT)


def _run(
    dto,
    contents,
    fail_take_1=False,
    parent=None,
    first_call=None,
    parent_bytes=b"parent-video-bytes",
    uploaded=None,
    continuation_error=None,
    ordinary_error=None,
    answer=None,
    asset=None,
):
    """Runs the worker and returns (the row update, the create mock).

    first_call, if given, is what the first interaction returns in place of
    contents. Takes run in parallel, so which take gets it is not fixed.
    parent_bytes is what GCS returns for the parent video on a follow-up turn.
    uploaded, if given, collects the local path of every upload.
    continuation_error and ordinary_error make the calls with and without
    previous_interaction_id raise it. answer, if given, answers every call.
    asset, if given, is what the source asset repository returns.
    """

    def upload(local_path, destination_blob_name, mime_type):
        del mime_type
        if uploaded is not None:
            uploaded.append(local_path)
        if fail_take_1 and destination_blob_name.endswith("_1.mp4"):
            raise RuntimeError("upload failed")
        return f"gs://bucket/{destination_blob_name}"

    with (
        # A failed call is retried after a pause that tests need not wait for.
        patch("src.videos.veo_service.asyncio.sleep", new=AsyncMock()),
        patch("src.database.WorkerDatabase") as mock_worker_db_class,
        patch(
            "src.videos.veo_service.GenAIModelSetup.get_omni_client"
        ) as mock_omni_client_init,
        patch(
            "src.videos.veo_service.generate_thumbnail", side_effect=_thumbnail
        ),
        patch("src.videos.veo_service.MediaRepository") as mock_repo_class,
        patch(
            "src.videos.veo_service.SourceAssetRepository"
        ) as mock_asset_repo_class,
        patch("src.videos.veo_service.GcsService") as mock_gcs_class,
    ):
        mock_worker_db_class.return_value.__aenter__.return_value = MagicMock()
        create = mock_omni_client_init.return_value.interactions.create
        create.return_value = _interaction(contents)
        if first_call is not None:
            calls = itertools.count()
            lock = threading.Lock()

            def reply(**kwargs):
                del kwargs
                with lock:
                    first = next(calls) == 0
                return _interaction(first_call if first else contents)

            create.side_effect = reply
        if continuation_error or ordinary_error:

            def reply_by_kind(**kwargs):
                error = (
                    continuation_error
                    if "previous_interaction_id" in kwargs
                    else ordinary_error
                )
                if error:
                    raise error
                return _interaction(contents)

            create.side_effect = reply_by_kind
        if answer is not None:
            create.side_effect = answer
        mock_asset_repo = AsyncMock()
        mock_asset_repo.get_by_id.return_value = (
            None
            if asset is NO_ASSET
            else asset
            or MagicMock(
                gcs_uri=UPLOAD_URI, workspace_id=1, mime_type="video/mp4"
            )
        )
        mock_asset_repo_class.return_value = mock_asset_repo
        mock_repo = AsyncMock()
        mock_repo.get_by_id.return_value = parent
        mock_repo_class.return_value = mock_repo
        gcs = mock_gcs_class.return_value
        gcs.upload_file_to_gcs.side_effect = upload

        def download_bytes(gcs_uri):
            # Like the real method: only a full gs:// URI finds the video.
            if parent and gcs_uri == parent.gcs_uris[0]:
                return parent_bytes
            if parent and gcs_uri in parent.gcs_uris:
                return f"bytes of {gcs_uri}".encode()
            return None

        gcs.download_bytes_from_gcs.side_effect = download_bytes

        _process_video_in_background(
            media_item_id=MEDIA_ITEM_ID, request_dto=dto, user_email="t@t.com"
        )

    return mock_repo.update.call_args[0][1], create


def _dto(number_of_media, **kwargs):
    kwargs.setdefault(
        "generation_model", GenerationModelEnum.GEMINI_OMNI_1_1_FLASH_PREVIEW
    )
    if kwargs.get("parent_media_item_id"):
        # What Edit with Omni sends: the picked take is also the reference.
        kwargs.setdefault(
            "reference_video",
            {
                "id": kwargs["parent_media_item_id"],
                "type": "media_item",
                "index": kwargs.get("parent_media_index", 0),
            },
        )
    return CreateVeoDto(
        workspace_id=1,
        prompt="A storm rolling in",
        number_of_media=number_of_media,
        **kwargs,
    )


@pytest.fixture(autouse=True)
def _readonly_cwd(readonly_cwd):
    # /app is read-only in the image, so scratch files must go elsewhere.
    del readonly_cwd


def test_each_take_is_an_interaction_stored_in_take_order():
    uploaded = []
    update, create = _run(_dto(4), [VIDEO], uploaded=uploaded)

    assert create.call_count == 4
    assert update["status"] == JobStatusEnum.COMPLETED
    assert update["gcs_uris"] == [_video_uri(take) for take in range(4)]
    assert update["thumbnail_uris"] == [
        _thumbnail_uri(take) for take in range(4)
    ]
    assert update["num_media"] == 4
    assert len(update["raw_data"]["interactions"]) == 4
    # Scratch files are gone once the take is uploaded.
    assert uploaded
    assert not any(os.path.exists(path) for path in uploaded)


# Partial failure follows the Gemini image fan-out: a take with no video is
# dropped, and the job fails only if every take is empty. Any other error
# fails the job.
@pytest.mark.parametrize(
    "number_of_media, run_kwargs, expected",
    [
        (
            3,
            {"first_call": [TextContent(text="I can't generate that.")]},
            {"status": JobStatusEnum.COMPLETED, "num_media": 2},
        ),
        (
            2,
            {"contents": [TextContent(text="I can't generate that scene.")]},
            {
                "status": JobStatusEnum.FAILED,
                "error_message": (
                    "The model returned no video: I can't generate that scene."
                ),
            },
        ),
        (
            3,
            {"fail_take_1": True},
            {"status": JobStatusEnum.FAILED, "error_message": "upload failed"},
        ),
    ],
    ids=["one_take_empty", "every_take_empty", "one_take_errors"],
)
def test_failed_takes(number_of_media, run_kwargs, expected):
    run_kwargs = {"contents": [VIDEO], **run_kwargs}
    update, _ = _run(_dto(number_of_media), **run_kwargs)

    assert {key: update.get(key) for key in expected} == expected
    if update["status"] == JobStatusEnum.COMPLETED:
        # The surviving takes keep their own video and thumbnail, in order.
        takes = [
            int(uri.rsplit("_", 1)[1].split(".")[0])
            for uri in update["gcs_uris"]
        ]
        assert takes == sorted(takes)
        assert update["gcs_uris"] == [_video_uri(take) for take in takes]
        assert update["thumbnail_uris"] == [
            _thumbnail_uri(take) for take in takes
        ]


def _video_uri_of_parent(take):
    return f"gs://{config_service.GENMEDIA_BUCKET}/videos/99_{take}.mp4"


def _parent_item(raw_data=None, model=None, duration_seconds=None):
    """A finished Omni video with two takes that a follow-up turn continues.

    raw_data defaults to what generation stores: one entry per take.
    duration_seconds is the duration that was requested when it was made.
    """
    if raw_data is None:
        raw_data = {
            "interactions": [
                {"interaction_id": "interaction-take-0", "signature": "sig-0"},
                {"interaction_id": "interaction-take-1", "signature": "sig-1"},
            ]
        }
    return MediaItemModel(
        id=99,
        workspace_id=1,
        user_id=1,
        user_email="t@t.com",
        mime_type=MimeTypeEnum.VIDEO_MP4,
        model=model or GenerationModelEnum.GEMINI_OMNI_1_1_FLASH_PREVIEW,
        aspect_ratio="16:9",
        gcs_uris=[_video_uri_of_parent(0), _video_uri_of_parent(1)],
        thumbnail_uris=[],
        raw_data=raw_data,
        duration_seconds=duration_seconds,
    )


def _parent_video(call):
    """The parent video and signature a follow-up turn sent to Omni."""
    thought, model_output = call.kwargs["input"][1:3]
    return (
        base64.b64decode(model_output["content"][0]["data"]),
        thought["signature"],
    )


OMNI_1_1 = GenerationModelEnum.GEMINI_OMNI_1_1_FLASH_PREVIEW
OMNI_1_2 = GenerationModelEnum.GEMINI_OMNI_1_2_FLASH


def _durations(create):
    """The duration every Interactions call asked for."""
    return [
        call.kwargs["response_format"]["duration"]
        for call in create.call_args_list
    ]


# Vertex refuses an edit whose duration differs from the video it edits.
@pytest.mark.parametrize(
    "model, parent_duration, requested",
    [(OMNI_1_2, 15.0, 10), (OMNI_1_1, 4.0, 8)],
    ids=["15s item on Omni 1.2", "4s item on Omni 1.1"],
)
def test_an_edit_takes_the_duration_of_its_parent(
    model, parent_duration, requested, caplog
):
    with caplog.at_level(logging.INFO):
        update, create = _run(
            _dto(
                2,
                parent_media_item_id=99,
                generation_model=model,
                duration_seconds=requested,
            ),
            [VIDEO],
            parent=_parent_item(model=model, duration_seconds=parent_duration),
        )

    expected = f"{int(parent_duration)}s"
    assert [
        "previous_interaction_id" in call.kwargs
        for call in create.call_args_list
    ] == [True, True]
    assert _durations(create) == [expected, expected]
    # The new item stores what it was made at, not what the request carried.
    assert update["duration_seconds"] == int(parent_duration)
    assert (
        f"Edit of parent MediaItem 99: using its {expected} "
        f"instead of the requested {requested}s"
    ) in caplog.text


def test_the_fallback_request_of_an_edit_takes_its_parents_duration():
    update, create = _run(
        _dto(
            1,
            parent_media_item_id=99,
            generation_model=OMNI_1_2,
            duration_seconds=10,
        ),
        [VIDEO],
        parent=_parent_item(model=OMNI_1_2, duration_seconds=15.0),
        continuation_error=_Rejected("rejected"),
    )

    # The refused continuation, then the ordinary request that replaces it.
    assert [
        "previous_interaction_id" in call.kwargs
        for call in create.call_args_list
    ] == [True, False]
    assert _durations(create) == ["15s", "15s"]
    assert update["duration_seconds"] == 15


def test_an_edit_that_cannot_continue_still_takes_its_parents_duration():
    # Another model's interaction cannot be continued, but the request is
    # still an edit of that video.
    update, create = _run(
        _dto(
            1,
            parent_media_item_id=99,
            generation_model=OMNI_1_2,
            duration_seconds=10,
        ),
        [VIDEO],
        parent=_parent_item(model=OMNI_1_1, duration_seconds=8.0),
    )

    assert "previous_interaction_id" not in create.call_args.kwargs
    assert _durations(create) == ["8s"]
    assert update["duration_seconds"] == 8


# The parent's duration is not forced where it cannot be trusted or made.
# logged is the level of the line about the parent, None for no such line.
@pytest.mark.parametrize(
    "parent_duration, model, request_kwargs, logged, text",
    [
        (None, OMNI_1_2, {}, logging.INFO, "has no stored duration"),
        (15.0, OMNI_1_1, {}, logging.WARNING, "longer than the 10s"),
        (15.0, OMNI_1_2, {"reference_video": None}, None, None),
        (15.0, OMNI_1_2, {"parent_media_item_id": None}, None, None),
    ],
    ids=[
        "no stored duration",
        "longer than the model's longest",
        "parent item without its video as the reference",
        "no parent item",
    ],
)
def test_the_request_keeps_its_duration_where_the_parents_cannot_be_used(
    parent_duration, model, request_kwargs, logged, text, caplog
):
    request_kwargs = {"parent_media_item_id": 99, **request_kwargs}
    with caplog.at_level(logging.INFO):
        update, create = _run(
            _dto(
                1,
                generation_model=model,
                duration_seconds=7,
                **request_kwargs,
            ),
            [VIDEO],
            parent=_parent_item(model=model, duration_seconds=parent_duration),
        )

    assert update["status"] == JobStatusEnum.COMPLETED
    assert _durations(create) == ["7s"]
    assert "duration_seconds" not in update
    about_parent = [
        record
        for record in caplog.records
        if "Parent MediaItem 99" in record.getMessage()
    ]
    if logged is None:
        assert not about_parent
    else:
        assert [record.levelno for record in about_parent] == [logged]
        assert text in about_parent[0].getMessage()
        assert "keeping the requested 7s" in about_parent[0].getMessage()


def test_follow_up_turn_takes_each_continue_the_parent():
    parent = _parent_item()

    update, create = _run(
        _dto(2, parent_media_item_id=99), [VIDEO], parent=parent
    )

    # Without a take index the edit is of take 0.
    assert [
        call.kwargs["previous_interaction_id"] for call in create.call_args_list
    ] == [
        "interaction-take-0",
        "interaction-take-0",
    ]
    assert update["gcs_uris"] == [_video_uri(0), _video_uri(1)]
    # The parent video goes to Omni inline, as the model's previous output.
    for call in create.call_args_list:
        assert _parent_video(call) == (b"parent-video-bytes", "sig-0")


def test_follow_up_turn_continues_the_take_that_was_picked():
    update, create = _run(
        _dto(
            1,
            parent_media_item_id=99,
            parent_media_index=1,
        ),
        [VIDEO],
        parent=_parent_item(),
    )

    assert update["status"] == JobStatusEnum.COMPLETED
    create.assert_called_once()
    kwargs = create.call_args.kwargs
    assert kwargs["previous_interaction_id"] == "interaction-take-1"
    assert _parent_video(create.call_args) == (
        f"bytes of {_video_uri_of_parent(1)}".encode(),
        "sig-1",
    )


# A request that cannot continue runs as an ordinary one: it sends no
# previous_interaction_id and keeps every input it carries.
@pytest.mark.parametrize(
    "parent_kwargs, dto_kwargs, kept_uri",
    [
        (
            {"raw_data": {}},
            {},
            None,
        ),
        (
            {
                "raw_data": {
                    "interactions": [
                        {"interaction_id": "interaction-take-0"},
                        {"interaction_id": "interaction-take-1"},
                    ]
                }
            },
            {},
            None,
        ),
        (
            {"model": GenerationModelEnum.GEMINI_OMNI_FLASH_PREVIEW},
            {},
            None,
        ),
        (
            {},
            {"reference_video": {"id": 98, "type": "media_item", "index": 0}},
            _video_uri_of_parent(0),
        ),
        # An upload that happens to share the parent's ID is another video.
        (
            {},
            {"reference_video": {"id": 99, "type": "source_asset", "index": 0}},
            UPLOAD_URI,
        ),
        (
            {},
            {"reference_video": {"id": 99, "type": "media_item", "index": 1}},
            _video_uri_of_parent(1),
        ),
        (
            {},
            {"reference_audio": {"id": 98, "type": "media_item", "index": 1}},
            _video_uri_of_parent(1),
        ),
        # A parent left over from an earlier edit, with no reference video
        # (the user cleared it, or the request is for another mode).
        ({}, {"reference_video": None}, None),
        (
            {},
            {
                "reference_video": None,
                "start_image_asset_id": {"id": 98, "type": "media_item"},
            },
            _video_uri_of_parent(0),
        ),
        (
            {},
            {
                "source_media_items": [
                    {
                        "media_item_id": 98,
                        "media_index": 1,
                        "role": "image_reference_asset",
                    }
                ]
            },
            _video_uri_of_parent(1),
        ),
    ],
    ids=[
        "no_context",
        "context_without_signature",
        "parent_made_by_another_model",
        "other_item_as_reference_video",
        "upload_as_reference_video",
        "other_take_as_reference_video",
        "reference_audio",
        "no_reference_video",
        "stale_parent_with_a_start_frame",
        "reference_image",
    ],
)
def test_follow_up_turn_runs_as_an_ordinary_request_when_it_cannot_continue(
    parent_kwargs, dto_kwargs, kept_uri
):
    # The request's own model is 1.1; the model case has a parent from
    # another version.
    parent = _parent_item(**parent_kwargs)
    # The flat keys only describe one take, so only one video is held.
    if "interaction_id" in parent_kwargs.get("raw_data", {}):
        parent.gcs_uris = parent.gcs_uris[:1]

    update, create = _run(
        _dto(1, parent_media_item_id=99, **dto_kwargs), [VIDEO], parent=parent
    )

    assert update["status"] == JobStatusEnum.COMPLETED
    create.assert_called_once()
    kwargs = create.call_args.kwargs
    assert "previous_interaction_id" not in kwargs
    assert kwargs["input"][0]["type"] == "text"
    if kept_uri:
        assert kept_uri in [part.get("uri") for part in kwargs["input"]]


def test_follow_up_turn_needs_the_same_model_as_the_parent():
    update, create = _run(
        _dto(
            1,
            parent_media_item_id=99,
            generation_model=GenerationModelEnum.GEMINI_OMNI_1_2_FLASH,
        ),
        [VIDEO],
        parent=_parent_item(),
    )

    assert update["status"] == JobStatusEnum.COMPLETED
    assert "previous_interaction_id" not in create.call_args.kwargs
    assert create.call_args.kwargs["model"] == "gemini-omni-1.2-flash"


def test_follow_up_turn_continues_on_the_parents_own_newer_model():
    parent = _parent_item(model=GenerationModelEnum.GEMINI_OMNI_1_2_FLASH)

    _, create = _run(
        _dto(
            1,
            parent_media_item_id=99,
            generation_model=GenerationModelEnum.GEMINI_OMNI_1_2_FLASH,
        ),
        [VIDEO],
        parent=parent,
    )

    assert create.call_args.kwargs["model"] == "gemini-omni-1.2-flash"
    assert create.call_args.kwargs["previous_interaction_id"] == (
        "interaction-take-0"
    )


@pytest.mark.parametrize(
    "raw_data, take, expected",
    [
        (
            {
                "interaction_id": "flat",
                "signature": "flat-sig",
                "interactions": [{"interaction_id": "a", "signature": "b"}],
            },
            0,
            ("flat", "flat-sig"),
        ),
        (
            {"interaction_id": "flat"},
            1,
            None,
        ),
        (
            {
                "interactions": [
                    {"interaction_id": "a", "signature": "b"},
                    "not-an-entry",
                ]
            },
            1,
            None,
        ),
        (
            {"interactions": [{"interaction_id": "a", "signature": "b"}]},
            0,
            ("a", "b"),
        ),
        # Past the end is no context, not take 0's.
        (
            {"interactions": [{"interaction_id": "a", "signature": "b"}]},
            1,
            None,
        ),
        (None, 0, None),
    ],
    ids=[
        "flat_keys_win",
        "half_a_flat_pair",
        "malformed_entry",
        "listed_take",
        "take_past_the_end",
        "no_raw_data",
    ],
)
def test_parent_interaction_context(raw_data, take, expected):
    assert _parent_interaction_context(raw_data, take) == expected


def test_follow_up_turn_runs_as_an_ordinary_request_without_the_parent_video(
    caplog,
):
    with caplog.at_level(logging.WARNING):
        update, create = _run(
            _dto(
                1,
                parent_media_item_id=99,
                reference_video={"id": 99, "type": "media_item", "index": 0},
            ),
            [VIDEO],
            parent=_parent_item(),
            parent_bytes=None,
        )

    # Omni is never asked to continue from a video it was not given, and the
    # edit still happens, from the parent as a reference video.
    assert update["status"] == JobStatusEnum.COMPLETED
    create.assert_called_once()
    assert "previous_interaction_id" not in create.call_args.kwargs
    assert _video_uri_of_parent(0) in [
        part.get("uri") for part in create.call_args.kwargs["input"]
    ]
    assert "could not be downloaded" in caplog.text


class _Rejected(Exception):
    """An API refusal as the Interactions client raises it."""

    status_code = 400


# The edit must not fail where an ordinary request would have worked.
@pytest.mark.parametrize(
    "error, attempts",
    [
        (errors.ClientError(400, {"error": {"message": "bad input"}}), 1),
        (errors.ClientError(404, {"error": {"message": "no such id"}}), 1),
        (_Rejected("rejected"), 1),
        (errors.ServerError(503, {"error": {"message": "unavailable"}}), 3),
        (errors.ClientError(429, {"error": {"message": "slow down"}}), 3),
        (errors.ClientError(408, {"error": {"message": "timed out"}}), 3),
        (TimeoutError("timed out"), 3),
    ],
    ids=[
        "invalid_argument",
        "not_found",
        "rejection_with_status_code",
        "server_error",
        "rate_limited",
        "request_timeout",
        "timeout",
    ],
)
def test_follow_up_turn_falls_back_to_an_ordinary_request(
    error, attempts, caplog
):
    with caplog.at_level(logging.WARNING):
        update, create = _run(
            _dto(
                1,
                parent_media_item_id=99,
                parent_media_index=1,
                reference_video={"id": 99, "type": "media_item", "index": 1},
            ),
            [VIDEO],
            parent=_parent_item(),
            continuation_error=error,
        )

    continuations = [
        call
        for call in create.call_args_list
        if "previous_interaction_id" in call.kwargs
    ]
    ordinary = create.call_args_list[-1]
    # A refusal is not retried; anything that may pass is, before giving up.
    assert len(continuations) == attempts
    assert create.call_count == attempts + 1
    assert "previous_interaction_id" not in ordinary.kwargs
    assert ordinary.kwargs["input"][0]["type"] == "text"
    assert _video_uri_of_parent(1) in [
        part.get("uri") for part in ordinary.kwargs["input"]
    ]
    # The log says "Retrying..." only for the attempts that are followed by one.
    assert (
        sum(
            "API call attempt" in message and "Retrying..." in message
            for message in caplog.messages
        )
        == attempts - 1
    )
    assert update["status"] == JobStatusEnum.COMPLETED
    assert update["gcs_uris"] == [_video_uri(0)]
    # The take stores what the ordinary request returned.
    assert update["raw_data"]["interactions"] == [
        {"interaction_id": "interaction-new", "signature": "sig"}
    ]
    warning = next(
        record.getMessage()
        for record in caplog.records
        if OMNI_CONTINUATION_FALLBACK in record.getMessage()
    )
    assert "parent_media_item=99 parent_take=1 take=0" in warning
    assert "model=gemini-omni-1.1-flash-preview" in warning


def test_follow_up_turn_that_continues_makes_no_ordinary_call(caplog):
    with caplog.at_level(logging.WARNING):
        update, create = _run(
            _dto(2, parent_media_item_id=99), [VIDEO], parent=_parent_item()
        )

    assert update["status"] == JobStatusEnum.COMPLETED
    assert [
        "previous_interaction_id" in call.kwargs
        for call in create.call_args_list
    ] == [True, True]
    assert OMNI_CONTINUATION_FALLBACK not in caplog.text


def test_follow_up_turn_fails_when_the_ordinary_request_fails_too():
    update, create = _run(
        _dto(1, parent_media_item_id=99),
        [VIDEO],
        parent=_parent_item(),
        continuation_error=_Rejected("rejected"),
        ordinary_error=RuntimeError("ordinary failed"),
    )

    # One refused continuation, then the ordinary request's own three tries.
    assert create.call_count == 4
    assert update["status"] == JobStatusEnum.FAILED
    assert update["error_message"] == "ordinary failed"


def test_one_take_falls_back_while_the_other_continues():
    parent = _parent_item()
    calls = itertools.count()
    lock = threading.Lock()

    def reply(**kwargs):
        with lock:
            first_continuation = (
                "previous_interaction_id" in kwargs and next(calls) == 0
            )
        if first_continuation:
            raise _Rejected("rejected")
        return _interaction([VIDEO])

    update, create = _run(
        _dto(2, parent_media_item_id=99), [VIDEO], parent=parent, answer=reply
    )

    assert update["status"] == JobStatusEnum.COMPLETED
    assert update["num_media"] == 2
    # One take was refused and re-ran as an ordinary request; the other did
    # not need one.
    kinds = [
        "previous_interaction_id" in c.kwargs for c in create.call_args_list
    ]
    assert sorted(kinds) == [False, True, True]


def _sdk_request_body(create_call):
    """What the real SDK would put on the wire for a mocked create call.

    The mocked client takes any input, so this runs it through the SDK's own
    request types and serialization, which the real client does before any
    HTTP call.
    """
    kwargs = dict(create_call.kwargs)
    # The SDK merges extra_body into the request body after normalizing it.
    extra_body = kwargs.pop("extra_body", {})
    request = sdk_utils.unmarshal(
        {
            "api_version": "v1beta",
            "body": _normalize_create_body(kwargs),
        },
        sdk_models.CreateInteractionRequest,
    )
    serialized = sdk_utils.serialize_request_body(
        request.body,
        False,
        False,
        "json",
        sdk_models.CreateInteractionRequestBody,
    )
    return {**json.loads(serialized.content), **extra_body}


def test_the_continuation_input_survives_the_sdks_request_types():
    _, create = _run(
        _dto(1, parent_media_item_id=99, parent_media_index=1),
        [VIDEO],
        parent=_parent_item(),
    )

    body = _sdk_request_body(create.call_args)

    assert body["previous_interaction_id"] == "interaction-take-1"
    # The thought is a step of its own, with the signature of that take, and
    # the parent video travels as base64.
    assert body["input"][1] == {"type": "thought", "signature": "sig-1"}
    video = body["input"][2]["content"][0]
    assert base64.b64decode(video["data"]) == (
        f"bytes of {_video_uri_of_parent(1)}".encode()
    )
    assert "UNKNOWN" not in json.dumps(body)


def test_the_ordinary_input_survives_the_sdks_request_types():
    _, create = _run(
        _dto(
            1,
            reference_video={"id": 98, "type": "media_item", "index": 1},
            reference_audio={"id": 98, "type": "media_item", "index": 0},
            source_media_items=[
                {
                    "media_item_id": 98,
                    "media_index": 1,
                    "role": "image_reference_asset",
                }
            ],
        ),
        [VIDEO],
        parent=_parent_item(),
    )

    body = _sdk_request_body(create.call_args)

    assert [part["type"] for part in body["input"][0]["content"]] == [
        "text",
        "image",
        "video",
        "audio",
    ]
    assert "UNKNOWN" not in json.dumps(body)


def _model_steps(*steps):
    return sdk_utils.unmarshal(
        {
            "id": "interaction-new",
            "status": "completed",
            "model": "gemini-omni-1.1-flash-preview",
            "created": "2026-01-01T00:00:00Z",
            "updated": "2026-01-01T00:00:00Z",
            "steps": list(steps),
        },
        Interaction,
    )


def test_the_signature_is_read_from_the_thought_step_of_the_response():
    video_step = {
        "type": "model_output",
        "content": [
            {
                "type": "video",
                "data": VIDEO.data,
                "mime_type": "video/mp4",
            }
        ],
    }
    response = _model_steps(
        {"type": "thought", "signature": "c2lnLWZyb20tdGhvdWdodA=="},
        video_step,
    )

    update, _ = _run(_dto(1), [VIDEO], answer=lambda **kwargs: response)

    assert update["raw_data"]["interactions"] == [
        {
            "interaction_id": "interaction-new",
            "signature": "c2lnLWZyb20tdGhvdWdodA==",
        }
    ]


@pytest.mark.parametrize(
    "error",
    [
        TypeError("bad input"),
        PydanticSerializationError("cannot serialize the request"),
    ],
    ids=["type_error", "serialization_error"],
)
def test_a_continuation_the_sdk_cannot_build_is_logged_as_an_error(
    error, caplog
):
    with caplog.at_level(logging.WARNING):
        update, create = _run(
            _dto(1, parent_media_item_id=99),
            [VIDEO],
            parent=_parent_item(),
            continuation_error=error,
        )

    # Nothing was sent, so retrying cannot help; the take still gets made.
    assert create.call_count == 2
    assert "previous_interaction_id" not in create.call_args.kwargs
    assert update["status"] == JobStatusEnum.COMPLETED
    logged = [
        (record.levelno, record.getMessage())
        for record in caplog.records
        if OMNI_CONTINUATION_BUG in record.getMessage()
    ]
    assert [level for level, _ in logged] == [logging.ERROR]
    assert "parent_media_item=99 parent_take=0 take=0" in logged[0][1]
    assert OMNI_CONTINUATION_FALLBACK not in caplog.text
    assert "Retrying..." not in caplog.text


def test_a_continuation_that_returns_no_video_falls_back(caplog):
    def answer(**kwargs):
        if "previous_interaction_id" in kwargs:
            return _interaction([TextContent(text="I can't edit that.")])
        return _interaction([VIDEO])

    with caplog.at_level(logging.WARNING):
        update, create = _run(
            _dto(1, parent_media_item_id=99),
            [VIDEO],
            parent=_parent_item(),
            answer=answer,
        )

    assert [
        "previous_interaction_id" in call.kwargs
        for call in create.call_args_list
    ] == [True, False]
    assert update["status"] == JobStatusEnum.COMPLETED
    assert update["gcs_uris"] == [_video_uri(0)]
    warning = next(
        record.getMessage()
        for record in caplog.records
        if OMNI_CONTINUATION_FALLBACK in record.getMessage()
    )
    assert "The model returned no video: I can't edit that." in warning


def test_a_take_fails_when_the_continuation_and_the_ordinary_request_return_no_video():
    update, create = _run(
        _dto(1, parent_media_item_id=99),
        [TextContent(text="I can't edit that.")],
        parent=_parent_item(),
    )

    assert create.call_count == 2
    assert update["status"] == JobStatusEnum.FAILED
    assert update["error_message"] == (
        "The model returned no video: I can't edit that."
    )


def test_a_continuation_whose_video_cannot_be_read_is_not_generated_again():
    answer_uri = "gs://bucket/answers/take-0.mp4"

    update, create = _run(
        _dto(1, parent_media_item_id=99),
        [VideoContent(uri=answer_uri, mime_type="video/mp4")],
        parent=_parent_item(),
    )

    # The interaction ran and was paid for; only reading its video failed.
    create.assert_called_once()
    assert "previous_interaction_id" in create.call_args.kwargs
    assert update["status"] == JobStatusEnum.FAILED
    assert answer_uri in update["error_message"]


def _audio_dto(**kwargs):
    return _dto(
        1,
        reference_audio={"id": 9, "type": "source_asset"},
        **kwargs,
    )


def test_reference_audio_reaches_omni_as_an_audio_input_task_reference_to_video():
    """Omni before 1.2 reads the audio asset, and the task says so."""
    audio = MagicMock(
        gcs_uri="gs://bucket/voice.wav",
        workspace_id=1,
        mime_type="audio/wav",
        deleted_at=None,
    )

    update, create = _run(_audio_dto(), [VIDEO], asset=audio)

    assert update["status"] == JobStatusEnum.COMPLETED
    body = create.call_args.kwargs
    inputs = body["input"]
    audio_inputs = [i for i in inputs if i.get("type") == "audio"]
    assert audio_inputs == [
        {
            "type": "audio",
            "mime_type": "audio/wav",
            "uri": "gs://bucket/voice.wav",
        }
    ]
    assert body["extra_body"]["generation_config"]["video_config"] == {
        "task": "reference_to_video"
    }


def test_reference_audio_outside_the_workspace_fails_the_job():
    """An audio asset from another workspace is never handed to the model."""
    foreign = MagicMock(
        gcs_uri="gs://bucket/voice.wav",
        workspace_id=2,
        mime_type="audio/wav",
        deleted_at=None,
    )

    update, create = _run(_audio_dto(), [VIDEO], asset=foreign)

    assert update["status"] == JobStatusEnum.FAILED
    create.assert_not_called()


def test_missing_reference_audio_fails_the_job():
    """A deleted or unknown audio asset fails the job instead of dropping it."""
    update, create = _run(_audio_dto(), [VIDEO], asset=NO_ASSET)

    assert update["status"] == JobStatusEnum.FAILED
    create.assert_not_called()
