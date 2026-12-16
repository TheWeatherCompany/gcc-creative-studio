# Copyright 2025 Google LLC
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
"""Tests for Veo Controller."""


from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.auth.auth_guard import get_current_user
from src.common.base_dto import GenerationModelEnum, MimeTypeEnum
from src.common.schema.media_item_model import JobStatusEnum, MediaItemModel
from src.galleries.dto.gallery_response_dto import MediaItemResponse
from src.users.user_model import UserModel, UserRoleEnum
from src.videos.veo_controller import router
from src.videos.veo_service import VeoService
from src.workspaces.workspace_auth_guard import WorkspaceAuth


@pytest.fixture(name="mock_user")
def fixture_mock_user():
    return UserModel(
        id=1, email="test@example.com", name="Test User", roles=["user"]
    )


@pytest.fixture(name="mock_veo_service")
def fixture_mock_veo_service():
    service = AsyncMock()
    service.start_video_generation_job = AsyncMock()
    service.start_video_concatenation_job = AsyncMock()
    service.list_active_video_generations = AsyncMock()
    return service


@pytest.fixture(name="mock_workspace_auth")
def fixture_mock_workspace_auth():
    auth = AsyncMock()
    auth.authorize = AsyncMock()
    auth.authorize_write = AsyncMock()
    return auth


@pytest.fixture(name="client")
def fixture_client(mock_user, mock_veo_service, mock_workspace_auth):
    app = FastAPI()
    app.include_router(router)

    # Setup app state
    app.state.executor = MagicMock()

    # Override dependencies
    app.dependency_overrides[get_current_user] = lambda: mock_user
    app.dependency_overrides[VeoService] = lambda: mock_veo_service
    app.dependency_overrides[WorkspaceAuth] = lambda: mock_workspace_auth

    return TestClient(app)


def test_generate_videos_success(client, mock_veo_service, mock_workspace_auth):
    # Setup
    mock_response = MediaItemResponse(
        id=123,
        workspace_id=1,
        user_id=1,
        user_email="test@example.com",
        mime_type=MimeTypeEnum.VIDEO_MP4,
        status="processing",
        original_prompt="Test",
        gcs_uris=[],
        thumbnail_uris=[],
        presigned_urls=[],
        presigned_thumbnail_urls=[],
        aspect_ratio="16:9",
        model="veo-3.0-generate-001",
    )
    mock_veo_service.start_video_generation_job.return_value = mock_response

    payload = {
        "prompt": "A running horse",
        "workspace_id": 1,
        "generation_model": "veo-3.0-generate-001",
        "aspect_ratio": "16:9",
        "duration_seconds": 5,
    }

    response = client.post("/api/videos/generate-videos", json=payload)

    assert response.status_code == 200
    assert response.json()["id"] == 123
    mock_workspace_auth.authorize.assert_called_once()
    mock_veo_service.start_video_generation_job.assert_called_once()


def test_generate_videos_passes_folder_id(client, mock_veo_service):
    mock_veo_service.start_video_generation_job.return_value = (
        MediaItemResponse(
            id=124,
            workspace_id=1,
            user_id=1,
            user_email="test@example.com",
            mime_type=MimeTypeEnum.VIDEO_MP4,
            status="processing",
            gcs_uris=[],
            aspect_ratio="16:9",
            model="veo-3.1-generate-001",
        )
    )
    payload = {"prompt": "A running horse", "workspace_id": 1, "folderId": 42}

    response = client.post("/api/videos/generate-videos", json=payload)

    assert response.status_code == 200
    request_dto = mock_veo_service.start_video_generation_job.call_args.kwargs[
        "request_dto"
    ]
    assert request_dto.folder_id == 42


def test_generate_videos_rejects_invalid_folder_id(client, mock_veo_service):
    payload = {"prompt": "A running horse", "workspace_id": 1, "folderId": 0}

    response = client.post("/api/videos/generate-videos", json=payload)

    assert response.status_code == 422
    mock_veo_service.start_video_generation_job.assert_not_called()


def test_concatenate_videos_success(
    client, mock_veo_service, mock_workspace_auth
):
    # Setup
    mock_response = MediaItemResponse(
        id=456,
        workspace_id=1,
        user_id=1,
        user_email="test@example.com",
        mime_type=MimeTypeEnum.VIDEO_MP4,
        status="processing",
        original_prompt="Concat",
        gcs_uris=[],
        thumbnail_uris=[],
        presigned_urls=[],
        presigned_thumbnail_urls=[],
        aspect_ratio="16:9",
        model="veo-3.0-generate-001",
    )
    mock_veo_service.start_video_concatenation_job.return_value = mock_response

    payload = {
        "name": "Concatenated Video",
        "workspace_id": 1,
        "inputs": [
            {"type": "media_item", "id": 1},
            {"type": "media_item", "id": 2},
        ],
        "aspect_ratio": "16:9",
    }

    response = client.post("/api/videos/concatenate", json=payload)

    assert response.status_code == 200
    assert response.json()["id"] == 456
    mock_workspace_auth.authorize.assert_called_once()
    mock_veo_service.start_video_concatenation_job.assert_called_once()


def test_generate_videos_value_error(client, mock_veo_service):
    # Setup service to raise ValueError
    mock_veo_service.start_video_generation_job.side_effect = ValueError(
        "Test ValueError message",
    )

    payload = {
        "prompt": "A running horse",
        "workspace_id": 1,
        "generation_model": "veo-3.0-generate-001",
        "aspect_ratio": "16:9",
        "duration_seconds": 5,
    }

    response = client.post("/api/videos/generate-videos", json=payload)

    assert response.status_code == 400
    assert "Test ValueError message" in response.json()["detail"]


def test_generate_videos_http_exception(client, mock_workspace_auth):
    from fastapi import HTTPException

    mock_workspace_auth.authorize.side_effect = HTTPException(
        status_code=403, detail="Forbidden workspace access"
    )

    payload = {
        "prompt": "A running horse",
        "workspace_id": 1,
        "generation_model": "veo-3.0-generate-001",
        "aspect_ratio": "16:9",
        "duration_seconds": 5,
    }

    response = client.post("/api/videos/generate-videos", json=payload)
    assert response.status_code == 403
    assert "Forbidden workspace access" in response.json()["detail"]


def test_generate_videos_general_exception(client, mock_veo_service):
    mock_veo_service.start_video_generation_job.side_effect = Exception(
        "System crash"
    )

    payload = {
        "prompt": "A running horse",
        "workspace_id": 1,
        "generation_model": "veo-3.0-generate-001",
        "aspect_ratio": "16:9",
        "duration_seconds": 5,
    }

    response = client.post("/api/videos/generate-videos", json=payload)
    assert response.status_code == 500
    assert "System crash" in response.json()["detail"]


def test_concatenate_videos_http_exception(client, mock_workspace_auth):
    from fastapi import HTTPException

    mock_workspace_auth.authorize.side_effect = HTTPException(
        status_code=403, detail="Forbidden workspace access"
    )

    payload = {
        "name": "Concatenated Video",
        "workspace_id": 1,
        "inputs": [
            {"type": "media_item", "id": 1},
            {"type": "media_item", "id": 2},
        ],
        "aspect_ratio": "16:9",
    }

    response = client.post("/api/videos/concatenate", json=payload)
    assert response.status_code == 403
    assert "Forbidden workspace access" in response.json()["detail"]


def test_concatenate_videos_general_exception(client, mock_veo_service):
    mock_veo_service.start_video_concatenation_job.side_effect = Exception(
        "Database is down"
    )

    payload = {
        "name": "Concatenated Video",
        "workspace_id": 1,
        "inputs": [
            {"type": "media_item", "id": 1},
            {"type": "media_item", "id": 2},
        ],
        "aspect_ratio": "16:9",
    }

    response = client.post("/api/videos/concatenate", json=payload)
    assert response.status_code == 500
    assert "Database is down" in response.json()["detail"]


def test_list_active_video_generations_for_non_admin_user(mock_user):
    """Exercises the real VeoService, not a mock of it.

    The first attempt at this feature reused the gallery search endpoint, which
    silently rewrites status to COMPLETED for non-admins, so restore returned
    nothing for ordinary users. This test drives the real service against a
    mocked repository with a plain "user" role, so that class of regression
    fails here rather than in production.
    """
    assert UserRoleEnum.ADMIN not in mock_user.roles

    in_flight = MediaItemModel(
        id=321,
        workspace_id=1,
        user_id=1,
        user_email="test@example.com",
        mime_type=MimeTypeEnum.VIDEO_MP4,
        model=GenerationModelEnum.VEO_3_QUALITY,
        aspect_ratio="16:9",
        status=JobStatusEnum.PROCESSING,
        gcs_uris=[],
        thumbnail_uris=[],
    )
    media_repo = AsyncMock()
    media_repo.list_active_generations = AsyncMock(return_value=[in_flight])
    real_service = VeoService(
        media_repo=media_repo,
        source_asset_repo=AsyncMock(),
        gcs_service=MagicMock(),
    )

    app = FastAPI()
    app.include_router(router)
    app.state.executor = MagicMock()
    app.dependency_overrides[get_current_user] = lambda: mock_user
    app.dependency_overrides[VeoService] = lambda: real_service
    client = TestClient(app)

    response = client.get("/api/videos/active")

    assert response.status_code == 200
    body = response.json()
    assert [item["id"] for item in body] == [321]
    assert body[0]["status"] == JobStatusEnum.PROCESSING.value
    kwargs = media_repo.list_active_generations.await_args.kwargs
    assert kwargs["user_id"] == 1
    assert kwargs["mime_type_prefix"] == "video/"


def test_generate_videos_veo_3_1_lite_preview_success(
    client, mock_veo_service, mock_workspace_auth
):
    mock_response = MediaItemResponse(
        id=124,
        workspace_id=1,
        user_id=1,
        user_email="test@example.com",
        mime_type=MimeTypeEnum.VIDEO_MP4,
        status="processing",
        original_prompt="Test",
        gcs_uris=[],
        thumbnail_uris=[],
        presigned_urls=[],
        presigned_thumbnail_urls=[],
        aspect_ratio="16:9",
        model="veo-3.1-lite-generate-preview",
    )
    mock_veo_service.start_video_generation_job.return_value = mock_response

    payload = {
        "prompt": "A running horse",
        "workspace_id": 1,
        "generation_model": "veo-3.1-lite-generate-preview",
        "aspect_ratio": "16:9",
        "duration_seconds": 5,
    }

    response = client.post("/api/videos/generate-videos", json=payload)

    assert response.status_code == 200
    assert response.json()["id"] == 124


def test_generate_videos_gemini_omni_1_1_flash_preview_success(
    client, mock_veo_service, mock_workspace_auth
):
    mock_response = MediaItemResponse(
        id=125,
        workspace_id=1,
        user_id=1,
        user_email="test@example.com",
        mime_type=MimeTypeEnum.VIDEO_MP4,
        status="processing",
        original_prompt="Test",
        gcs_uris=[],
        thumbnail_uris=[],
        presigned_urls=[],
        presigned_thumbnail_urls=[],
        aspect_ratio="16:9",
        model="gemini-omni-1.1-flash-preview",
    )
    mock_veo_service.start_video_generation_job.return_value = mock_response

    payload = {
        "prompt": "A futuristic metropolis with flying cars",
        "workspace_id": 1,
        "generation_model": "gemini-omni-1.1-flash-preview",
        "aspect_ratio": "16:9",
        "duration_seconds": 10,
    }

    response = client.post("/api/videos/generate-videos", json=payload)

    assert response.status_code == 200
    assert response.json()["id"] == 125
    assert response.json()["model"] == "gemini-omni-1.1-flash-preview"


VEO_MODELS = [
    GenerationModelEnum.VEO_3_1_PREVIEW,
    GenerationModelEnum.VEO_3_1_GENERATE_001,
    GenerationModelEnum.VEO_3_1_LITE_GENERATE_001,
    GenerationModelEnum.VEO_3_1_LITE_PREVIEW,
    GenerationModelEnum.VEO_3_1_FAST_GENERATE_001,
    GenerationModelEnum.VEO_3_FAST,
    GenerationModelEnum.VEO_3_QUALITY,
    GenerationModelEnum.VEO_3_FAST_PREVIEW,
    GenerationModelEnum.VEO_3_QUALITY_PREVIEW,
]
OMNI_REFERENCE_MODELS = [GenerationModelEnum.GEMINI_OMNI_1_1_FLASH_PREVIEW]
REFERENCE = {"id": 10, "type": "media_item"}


@pytest.mark.parametrize(
    "model, references, detail",
    [
        (
            model,
            {"referenceVideo": REFERENCE},
            "does not support",
        )
        for model in VEO_MODELS
    ]
    + [
        (
            model,
            {"referenceAudio": REFERENCE},
            "Reference audio needs a Gemini Omni model before 1.2",
        )
        for model in [
            *VEO_MODELS,
            GenerationModelEnum.GEMINI_OMNI_1_2_FLASH,
        ]
    ]
    + [
        (
            model,
            {"referenceVideo": REFERENCE, "referenceAudio": REFERENCE},
            None,
        )
        for model in OMNI_REFERENCE_MODELS
    ],
)
def test_reference_video_and_audio_need_a_model_that_reads_them(
    client, mock_veo_service, model, references, detail
):
    # Only the Omni path reads these; Veo used to accept and silently drop them.
    # Audio is read by the Omni models before 1.2 only.
    mock_veo_service.start_video_generation_job.return_value = (
        MediaItemResponse(
            id=1,
            workspace_id=1,
            user_email="test@example.com",
            mime_type=MimeTypeEnum.VIDEO_MP4,
            status="processing",
            gcs_uris=[],
            presigned_urls=[],
            aspect_ratio="16:9",
            model=model,
        )
    )
    payload = {
        "prompt": "A storm rolling in",
        "workspaceId": 1,
        "generationModel": model.value,
        **references,
    }

    response = client.post("/api/videos/generate-videos", json=payload)

    if detail is None:
        assert response.status_code == 200, response.json()
        mock_veo_service.start_video_generation_job.assert_called_once()
    else:
        assert response.status_code == 422
        assert detail in response.json()["detail"][0]["msg"]
        mock_veo_service.start_video_generation_job.assert_not_called()
