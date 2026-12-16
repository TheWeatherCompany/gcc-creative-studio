# Copyright 2024 Google LLC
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

"""Veo Service for video generation."""

import asyncio
import base64
import logging
import os
import shutil
import sys
import tempfile
import time

from fastapi import Depends, HTTPException, status
from google.cloud.logging import Client as LoggerClient
from google.cloud.logging.handlers import CloudLoggingHandler
from google.genai import Client, types
from google.genai.interactions import VideoContent, VideoResponseFormatParam
import base64

from src.auth.iam_signer_credentials_service import IamSignerCredentials
from src.common.base_dto import (
    AspectRatioEnum,
    GenerationModelEnum,
    MimeTypeEnum,
    ReferenceImageTypeEnum,
)
from src.common.generation_executor import GenerationExecutor
from src.common.log_utils import sanitize_for_log
from src.common.media_utils import (
    VIDEO_THUMBNAIL_EXT,
    VIDEO_THUMBNAIL_MIME_TYPE,
    concatenate_videos,
    generate_thumbnail,
)
from src.common.prompt_options import apply_prompt_options, recorded_prompts
from src.common.schema.genai_model_setup import GenAIModelSetup
from src.common.schema.media_item_model import (
    AssetRoleEnum,
    JobStatusEnum,
    MediaItemModel,
    SourceAssetLink,
    SourceMediaItemLink,
)
from src.common.storage_service import GcsService
from src.common.vertex_error_utils import format_vertex_model_error
from src.config.config_service import config_service
from src.folders.agent_output_folder import resolve_agent_output_folder_id
from src.galleries.dto.gallery_response_dto import MediaItemResponse
from src.galleries.revision_lineage import (
    effective_revision_folder,
    resolve_revision_lineage,
)
from src.images.repository.media_item_repository import MediaRepository
from src.lineage.lineage_builder import ExplicitPrimarySpec
from src.lineage.lineage_service import record_lineage_safely
from src.lineage.schema.item_lineage_model import (
    LineageItemTypeEnum,
    LineageRoleEnum,
)
from src.multimodal.gemini_service import GeminiService, PromptTargetEnum
from src.source_assets.repository.source_asset_repository import (
    SourceAssetRepository,
)
from src.users.repository.user_repository import UserRepository
from src.users.user_model import UserModel
from src.videos.dto.concatenate_videos_dto import ConcatenateVideosDto
from src.videos.dto.create_veo_dto import (
    CreateVeoDto,
    dedupe_reference_images,
    reference_video_key,
)
from src.workspaces.generation_workspace import (
    WorkerReferenceAuthorizer,
    ensure_can_reference_inputs,
    get_active_media_item as _get_active_media_item,
    is_asset_deleted as _is_asset_deleted,
    resolve_generation_context,
)
from src.workspaces.repository.workspace_repository import WorkspaceRepository
from src.workspaces.workspace_auth_guard import WorkspaceAuth

logger = logging.getLogger(__name__)

VIDEO_RESOLUTION_MAP = {
    "1K": "720p",
    "2K": "1080p",
    "4K": "4k",
}


def _format_omni_prompt(
    prompt: str,
    aspect_ratio: AspectRatioEnum | str | None,
    *,
    keyword_check_prompt: str | None = None,
) -> str:
    """Formats prompt with aspect ratio and resolution directives for Gemini Omni."""
    cleaned_prompt = prompt.strip()
    check = (
        prompt if keyword_check_prompt is None else keyword_check_prompt
    ).lower()
    if (
        aspect_ratio == AspectRatioEnum.RATIO_9_16
        and "9:16" not in check
        and "vertical" not in check
        and "portrait" not in check
    ):
        directive = (
            "Aspect ratio: 9:16 vertical portrait format. Resolution: 720p."
        )
        return f"{cleaned_prompt}\n{directive}" if cleaned_prompt else directive
    if (
        aspect_ratio == AspectRatioEnum.RATIO_16_9
        and "16:9" not in check
        and "widescreen" not in check
        and "landscape" not in check
    ):
        directive = (
            "Aspect ratio: 16:9 widescreen landscape format. Resolution: 720p."
        )
        return f"{cleaned_prompt}\n{directive}" if cleaned_prompt else directive
    return prompt


# Logged when an Edit with Omni take falls back from a continuation to an
# ordinary request. Search the backend log for this phrase.
OMNI_CONTINUATION_FALLBACK = (
    "Omni continuation failed, falling back to an ordinary request"
)


# Logged at ERROR when the continuation request could not even be built or
# sent, a bug on our side rather than an answer from the API.
OMNI_CONTINUATION_BUG = (
    "Omni continuation request is invalid on our side, falling back to an "
    "ordinary request"
)


class OmniRequestError(Exception):
    """The SDK refused the request before sending it (a bug on our side)."""


def _is_request_bug(error: Exception) -> bool:
    """True for a type or value error: the SDK failed to build the request.

    That is what the SDK raises before sending (for example a TypeError from
    its create() or a pydantic validation error, which is a ValueError). Its
    HTTP and response errors derive from GenAiError, and httpx's transport
    errors from Exception, so none of them match.
    """
    return isinstance(error, (TypeError, ValueError))


def _is_rejection(error: Exception) -> bool:
    """True if the API refused the request itself (a 4xx that retrying repeats).

    Rate limits and request timeouts are 4xx too, but a later attempt can pass.
    """
    status = getattr(error, "status_code", None) or getattr(error, "code", None)
    return (
        isinstance(status, int)
        and 400 <= status < 500
        and status not in (408, 429)
    )


def _parent_interaction_context(
    raw_data: dict | None, take: int
) -> tuple[str, str] | None:
    """Returns (interaction ID, signature) of one take of a parent video.

    New items keep one entry per take under raw_data["interactions"], in take
    order. Flat keys are what upstream's first version wrote, so they win when
    present. An out-of-range take has no context: falling back to take 0 would
    continue a different video from the one the user picked.
    """
    if not raw_data:
        return None
    interaction_id = raw_data.get("interaction_id")
    signature = raw_data.get("signature")
    if not (interaction_id and signature):
        interactions = raw_data.get("interactions")
        if not isinstance(interactions, list) or not (
            0 <= take < len(interactions)
        ):
            return None
        entry = interactions[take]
        if not isinstance(entry, dict):
            return None
        interaction_id = entry.get("interaction_id")
        signature = entry.get("signature")
    if interaction_id and signature:
        return interaction_id, signature
    return None


def _edit_duration_seconds(
    parent_item: MediaItemModel,
    requested: int,
    model: GenerationModelEnum,
    log: logging.Logger,
) -> int:
    """Returns the duration an edit of parent_item must request.

    Vertex refuses an Omni edit whose duration differs from the video it
    edits, so the parent's stored duration replaces the request's. The stored
    value is the one requested when the parent was made. A parent without one,
    or longer than the model can make, leaves the request's value alone.
    """
    stored = parent_item.duration_seconds
    parent_duration = round(stored) if stored else 0
    if parent_duration < 1:
        log.info(
            f"Parent MediaItem {parent_item.id} has no stored duration; "
            f"keeping the requested {requested}s for the edit."
        )
        return requested
    longest = model.max_video_duration()
    if parent_duration > longest:
        log.warning(
            f"Parent MediaItem {parent_item.id} lasts {parent_duration}s, "
            f"longer than the {longest}s {model.value} can make; "
            f"keeping the requested {requested}s for the edit."
        )
        return requested
    if parent_duration != requested:
        log.info(
            f"Edit of parent MediaItem {parent_item.id}: using its "
            f"{parent_duration}s instead of the requested {requested}s."
        )
    return parent_duration


class EmptyGenerationError(Exception):
    """The model reported success but returned no videos.

    Raised rather than returned so the worker's failure handler writes FAILED:
    a silent return leaves the row PROCESSING, invisible to the user and
    counted against their concurrency cap. Typed so it is distinguishable from
    genuine infrastructure errors in logs.
    """


# Cap on how much of the model's text is quoted in a user-facing error.
_OMNI_ERROR_TEXT_MAX_CHARS = 300


def _pick_omni_video_part(contents: list, log: logging.Logger) -> VideoContent:
    """Returns the first video part of a Gemini Omni model output.

    The model can emit text alongside the video, in either order, so the video
    is not reliably contents[0]. Text parts are logged so the model's words
    are not lost, and are quoted back to the user if no video came with them.
    """
    texts = [part.text for part in contents if part.type == "text"]
    for text in texts:
        log.warning(f"Gemini Omni returned text: {text}")

    for part in contents:
        if part.type == "video" and (part.data or part.uri):
            return part

    text = " ".join(texts).strip()
    if not text:
        raise EmptyGenerationError("The model returned no video.")
    if len(text) > _OMNI_ERROR_TEXT_MAX_CHARS:
        text = text[:_OMNI_ERROR_TEXT_MAX_CHARS].rstrip() + "..."
    raise EmptyGenerationError(f"The model returned no video: {text}")


def _read_omni_video_bytes(
    part: VideoContent, gcs_service: GcsService
) -> bytes:
    """Returns the raw bytes of an Omni video part, inline or by URI."""
    if part.data:
        return base64.b64decode(part.data)
    # We never ask for delivery="uri", so inline data is the expected form.
    # If the API sends a URI anyway, on Vertex it is a Cloud Storage object.
    # Anything else (e.g. a Files API URL) we have no safe way to fetch.
    if not part.uri.startswith("gs://"):
        raise RuntimeError(
            f"The model returned the video at an unsupported URI: {part.uri}"
        )
    video_bytes = gcs_service.download_bytes_from_gcs(part.uri)
    if not video_bytes:
        raise RuntimeError(
            f"Could not download the generated video from {part.uri}."
        )
    return video_bytes


def _mark_job_failed(
    media_item_id: int,
    error: str,
    worker_logger: logging.Logger,
) -> None:
    """Best-effort FAILED write from a worker's *outer* handler.

    The inner handler owns the normal failure path, but it only exists once the
    event loop and DB session are up. A failure before that (LoggerClient init,
    WorkerDatabase setup, event-loop creation) would otherwise leave the row
    PROCESSING forever, which both hides the failure from the user and consumes
    one of their per-user concurrency slots. This opens its own short-lived
    session because the worker's session is out of scope by then.

    Only writes if the row is still PROCESSING, so it cannot clobber a status
    the inner handler (or a successful run) already wrote.
    """
    from src.database import WorkerDatabase

    async def _write() -> None:
        async with WorkerDatabase() as db_factory:
            async with db_factory() as db:
                media_repo = MediaRepository(db)
                item = await media_repo.get_by_id(media_item_id)
                current_status = getattr(item, "status", None)
                if getattr(current_status, "value", current_status) != (
                    JobStatusEnum.PROCESSING.value
                ):
                    return
                await media_repo.update(
                    media_item_id,
                    {
                        "status": JobStatusEnum.FAILED,
                        "error_message": error,
                    },
                )

    try:
        asyncio.run(_write())
    except Exception as write_error:  # pragma: no cover - last-resort logging
        worker_logger.error(
            "Could not mark job FAILED after worker setup failure.",
            extra={
                "json_fields": {
                    "media_id": media_item_id,
                    "error": str(write_error),
                },
            },
            exc_info=True,
        )


# --- STANDALONE WORKER FUNCTION ---
# This function will run in the background thread. It is defined outside the class.
def _process_video_in_background(
    media_item_id: int,
    request_dto: CreateVeoDto,
    user_email: str,
):  # type: ignore
    """This is the long-running worker task.

    It creates its own service instances because it runs in a separate thread.
    The long-running process that generates video, thumbnails, and updates the
    database record upon completion or failure.
    """
    # pylint: disable=import-outside-toplevel,unused-argument
    from src.database import WorkerDatabase

    # In a new process, the logging configuration is reset. We must re-configure it
    # to see logs with a level of INFO or lower.
    # --- HYBRID LOGGING SETUP FOR THE WORKER PROCESS ---
    worker_logger = logging.getLogger(f"video_worker.{media_item_id}")
    worker_logger.setLevel(logging.INFO)

    try:
        # Clear any handlers that might be inherited from the parent process
        if worker_logger.hasHandlers():
            worker_logger.handlers.clear()

        if os.getenv("ENVIRONMENT") == "production":
            # In PRODUCTION, use the CloudLoggingHandler for structured JSON logs.
            log_client = LoggerClient()
            handler = CloudLoggingHandler(
                log_client,
                name=f"video_worker.{media_item_id}",
            )
            worker_logger.addHandler(handler)
        else:
            # In DEVELOPMENT, use a simple stream handler for readable console output.
            handler = logging.StreamHandler(sys.stdout)
            formatter = logging.Formatter(
                "%(asctime)s - [VIDEO_WORKER] - %(levelname)s - %(message)s",
            )
            handler.setFormatter(formatter)
            worker_logger.addHandler(handler)

        # Create a new event loop for this process
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        async def _async_worker():
            async with WorkerDatabase() as db_factory:
                async with db_factory() as db:
                    # Create new instances of dependencies within this process
                    media_repo = MediaRepository(db)
                    source_asset_repo = SourceAssetRepository(db)
                    authorizer = WorkerReferenceAuthorizer(
                        db,
                        request_dto.workspace_id,
                        context_workspace_id=request_dto.context_workspace_id,
                        user_email=user_email,
                        workspace_auth_cls=WorkspaceAuth,
                        workspace_repo_cls=WorkspaceRepository,
                        user_repo_cls=UserRepository,
                    )
                    is_worker_item_allowed = (  # pylint: disable=invalid-name
                        authorizer.is_allowed
                    )

                    from src.brand_guidelines.repository.brand_guideline_repository import (
                        BrandGuidelineRepository,
                    )

                    brand_guideline_repo = BrandGuidelineRepository(db)
                    gemini_service = GeminiService(
                        brand_guideline_repo=brand_guideline_repo,
                    )

                    gcs_service = GcsService()

                    try:
                        cfg = config_service
                        gcs_output_directory = f"gs://{cfg.GENMEDIA_BUCKET}"

                        omni_kw_prompt: str | None = None
                        if request_dto.enhance_prompt:
                            rewritten_prompt = (
                                await gemini_service.enhance_prompt_from_dto(
                                    dto=request_dto,
                                    target_type=PromptTargetEnum.VIDEO,
                                )
                            )
                            # Update the prompt in the DTO for logging and future reference
                            request_dto.prompt = rewritten_prompt
                        elif request_dto.use_brand_guidelines:
                            omni_kw_prompt = request_dto.prompt
                            has_source_video = bool(
                                request_dto.source_video_asset_id
                            ) or any(
                                i.role == AssetRoleEnum.VIDEO_EXTENSION_SOURCE
                                for i in (request_dto.source_media_items or [])
                            )
                            seed = "Continue the video seamlessly."
                            dto_for_brand = (
                                request_dto.model_copy(update={"prompt": seed})
                                if has_source_video
                                and not omni_kw_prompt.strip()
                                else request_dto
                            )
                            prefixed = await gemini_service.apply_brand_guidelines_to_dto(
                                dto=dto_for_brand,
                            )
                            rewritten_prompt = prefixed
                            if prefixed == dto_for_brand.prompt:
                                rewritten_prompt = omni_kw_prompt
                            request_dto.prompt = rewritten_prompt
                        else:
                            rewritten_prompt = request_dto.prompt
                        request_dto.prompt = apply_prompt_options(
                            request_dto, rewritten_prompt
                        )

                        # --- Handle Source Assets for API Call ---
                        start_image_for_api: types.Image | None = None
                        end_image_for_api: types.Image | None = None
                        reference_images_for_api: list[
                            types.VideoGenerationReferenceImage
                        ] = []  # 1. Create a list for reference images

                        # --- Handle Video Extension ---
                        source_video_for_api: types.Video | None = None

                        # --- Handle Generated Inputs for Source Assets (start/end frames, source video, and references) ---
                        if request_dto.source_video_asset_id:
                            ref = request_dto.source_video_asset_id
                            if ref.type == "media_item":
                                parent_item = await _get_active_media_item(
                                    media_repo, ref.id
                                )
                                idx = ref.index or 0
                                if (
                                    not parent_item
                                    or not await is_worker_item_allowed(
                                        parent_item
                                    )
                                    or not parent_item.gcs_uris
                                    or not (
                                        0 <= idx < len(parent_item.gcs_uris)
                                    )
                                ):
                                    raise ValueError(
                                        f"Could not resolve source video media_item {ref.id} at index {idx}."
                                    )
                                source_video_for_api = types.Video(
                                    uri=parent_item.gcs_uris[idx],
                                    mime_type=parent_item.mime_type
                                    or "video/mp4",
                                )
                            else:
                                video_asset = await source_asset_repo.get_by_id(
                                    ref.id
                                )
                                if (
                                    not video_asset
                                    or _is_asset_deleted(video_asset)
                                    or not await is_worker_item_allowed(
                                        video_asset,
                                        allow_system_scope=True,
                                    )
                                    or not video_asset.gcs_uri
                                ):
                                    raise ValueError(
                                        f"Could not resolve source video asset {ref.id}."
                                    )
                                source_video_for_api = types.Video(
                                    uri=video_asset.gcs_uri,
                                    mime_type=video_asset.mime_type
                                    or "video/mp4",
                                )
                        if request_dto.start_image_asset_id:
                            ref = request_dto.start_image_asset_id
                            if ref.type == "media_item":
                                parent_item = await _get_active_media_item(
                                    media_repo, ref.id
                                )
                                idx = ref.index or 0
                                if (
                                    not parent_item
                                    or not await is_worker_item_allowed(
                                        parent_item
                                    )
                                ):
                                    raise ValueError(
                                        f"Start frame media_item {ref.id} is missing or outside workspace {request_dto.workspace_id}."
                                    )
                                if parent_item.gcs_uris and (
                                    0 <= idx < len(parent_item.gcs_uris)
                                ):
                                    start_image_for_api = types.Image(
                                        gcs_uri=parent_item.gcs_uris[idx],
                                        mime_type=parent_item.mime_type,
                                    )
                            else:
                                start_asset = await source_asset_repo.get_by_id(
                                    ref.id
                                )
                                if (
                                    not start_asset
                                    or _is_asset_deleted(start_asset)
                                    or not await is_worker_item_allowed(
                                        start_asset,
                                        allow_system_scope=True,
                                    )
                                ):
                                    raise ValueError(
                                        f"Start frame asset {ref.id} is missing or outside workspace {request_dto.workspace_id}."
                                    )
                                if start_asset.gcs_uri:
                                    start_image_for_api = types.Image(
                                        gcs_uri=start_asset.gcs_uri,
                                        mime_type=start_asset.mime_type,
                                    )

                        if request_dto.end_image_asset_id:
                            ref = request_dto.end_image_asset_id
                            if ref.type == "media_item":
                                parent_item = await _get_active_media_item(
                                    media_repo, ref.id
                                )
                                idx = ref.index or 0
                                if (
                                    not parent_item
                                    or not await is_worker_item_allowed(
                                        parent_item
                                    )
                                ):
                                    raise ValueError(
                                        f"End frame media_item {ref.id} is missing or outside workspace {request_dto.workspace_id}."
                                    )
                                if parent_item.gcs_uris and (
                                    0 <= idx < len(parent_item.gcs_uris)
                                ):
                                    end_image_for_api = types.Image(
                                        gcs_uri=parent_item.gcs_uris[idx],
                                        mime_type=parent_item.mime_type,
                                    )
                            else:
                                end_asset = await source_asset_repo.get_by_id(
                                    ref.id
                                )
                                if (
                                    not end_asset
                                    or _is_asset_deleted(end_asset)
                                    or not await is_worker_item_allowed(
                                        end_asset,
                                        allow_system_scope=True,
                                    )
                                ):
                                    raise ValueError(
                                        f"End frame asset {ref.id} is missing or outside workspace {request_dto.workspace_id}."
                                    )
                                if end_asset.gcs_uri:
                                    end_image_for_api = types.Image(
                                        gcs_uri=end_asset.gcs_uri,
                                        mime_type=end_asset.mime_type,
                                    )

                        if request_dto.reference_images:
                            worker_logger.info(
                                "Loading %s reference images.",
                                len(request_dto.reference_images),
                            )
                            for ref_dto in dedupe_reference_images(
                                request_dto.reference_images
                            ):
                                asset = await source_asset_repo.get_by_id(
                                    ref_dto.asset_id,
                                )
                                if asset and (
                                    _is_asset_deleted(asset)
                                    or not await is_worker_item_allowed(
                                        asset,
                                        allow_system_scope=True,
                                    )
                                ):
                                    raise ValueError(
                                        f"Reference image asset {ref_dto.asset_id} is deleted or outside workspace {request_dto.workspace_id}."
                                    )
                                if asset and asset.gcs_uri:
                                    image = types.Image(
                                        gcs_uri=asset.gcs_uri,
                                        mime_type=asset.mime_type,
                                    )

                                    # Map our DTO enum to the Google SDK's enum
                                    sdk_ref_type = None
                                    if (
                                        ref_dto.reference_type
                                        == ReferenceImageTypeEnum.ASSET
                                    ):
                                        sdk_ref_type = (
                                            types.VideoGenerationReferenceType.ASSET
                                        )
                                    elif (
                                        ref_dto.reference_type
                                        == ReferenceImageTypeEnum.STYLE
                                    ):
                                        sdk_ref_type = (
                                            types.VideoGenerationReferenceType.STYLE
                                        )

                                    if sdk_ref_type:
                                        reference_images_for_api.append(
                                            types.VideoGenerationReferenceImage(
                                                image=image,
                                                reference_type=sdk_ref_type,
                                            ),
                                        )

                        ref_videos_for_api: list[tuple[str, str]] = []
                        seen_ref_video_keys: set[tuple[str, int, int]] = set()

                        # --- Handle Generated Inputs for Media Items (start/end frames, source video, and references) ---
                        if request_dto.source_media_items:
                            for gen_input in request_dto.source_media_items:
                                parent_item = await _get_active_media_item(
                                    media_repo,
                                    gen_input.media_item_id,
                                )
                                if (
                                    parent_item
                                    and not await is_worker_item_allowed(
                                        parent_item
                                    )
                                ):
                                    raise ValueError(
                                        f"Media item {gen_input.media_item_id} does not belong to workspace {request_dto.workspace_id}."
                                    )
                                if (
                                    parent_item
                                    and parent_item.gcs_uris
                                    and 0
                                    <= gen_input.media_index
                                    < len(parent_item.gcs_uris)
                                ):
                                    gcs_uri = parent_item.gcs_uris[
                                        gen_input.media_index
                                    ]
                                    image_for_api = types.Image(
                                        gcs_uri=gcs_uri,
                                        mime_type=parent_item.mime_type,
                                    )

                                    if (
                                        gen_input.role
                                        == AssetRoleEnum.START_FRAME
                                    ):
                                        start_image_for_api = image_for_api
                                    elif (
                                        gen_input.role
                                        == AssetRoleEnum.END_FRAME
                                    ):
                                        end_image_for_api = image_for_api
                                    elif (
                                        gen_input.role
                                        == AssetRoleEnum.VIDEO_EXTENSION_SOURCE
                                    ):
                                        source_video_for_api = types.Video(
                                            uri=gcs_uri,
                                            mime_type=parent_item.mime_type
                                            or "video/mp4",
                                        )
                                    elif (
                                        gen_input.role
                                        == AssetRoleEnum.IMAGE_REFERENCE_ASSET
                                    ):
                                        image_for_api = types.Image(
                                            gcs_uri=gcs_uri,
                                            mime_type=parent_item.mime_type,
                                        )
                                        reference_images_for_api.append(
                                            types.VideoGenerationReferenceImage(
                                                image=image_for_api,
                                                reference_type=types.VideoGenerationReferenceType.ASSET,
                                            ),
                                        )
                                    elif (
                                        gen_input.role
                                        == AssetRoleEnum.IMAGE_REFERENCE_STYLE
                                    ):
                                        image_for_api = types.Image(
                                            gcs_uri=gcs_uri,
                                            mime_type=parent_item.mime_type,
                                        )
                                        reference_images_for_api.append(
                                            types.VideoGenerationReferenceImage(
                                                image=image_for_api,
                                                reference_type=types.VideoGenerationReferenceType.STYLE,
                                            ),
                                        )
                                    elif (
                                        gen_input.role
                                        == AssetRoleEnum.VIDEO_REFERENCE
                                    ):
                                        key = (
                                            "media_item",
                                            gen_input.media_item_id,
                                            gen_input.media_index or 0,
                                        )
                                        if key not in seen_ref_video_keys:
                                            seen_ref_video_keys.add(key)
                                            ref_videos_for_api.append(
                                                (
                                                    gcs_uri,
                                                    parent_item.mime_type
                                                    or "video/mp4",
                                                )
                                            )
                                else:
                                    if gen_input.role in (
                                        AssetRoleEnum.VIDEO_EXTENSION_SOURCE,
                                        AssetRoleEnum.VIDEO_REFERENCE,
                                    ):
                                        raise ValueError(
                                            f"Could not resolve video media_item {gen_input.media_item_id} at index {gen_input.media_index}."
                                        )
                                    worker_logger.warning(
                                        "Could not find or use generated_input: %s at index %s",
                                        gen_input.media_item_id,
                                        gen_input.media_index,
                                    )

                        # Resolve deduplicated reference videos from reference_videos / legacy reference_video
                        raw_ref_videos = list(
                            request_dto.reference_videos or []
                        )
                        if request_dto.reference_video is not None:
                            raw_ref_videos.append(request_dto.reference_video)

                        for ref in raw_ref_videos:
                            key = reference_video_key(ref)
                            if key in seen_ref_video_keys:
                                continue
                            seen_ref_video_keys.add(key)
                            if ref.type == "media_item":
                                idx = ref.index or 0
                                parent_item = await _get_active_media_item(
                                    media_repo, ref.id
                                )
                                if (
                                    not parent_item
                                    or not await is_worker_item_allowed(
                                        parent_item
                                    )
                                ):
                                    raise ValueError(
                                        f"Reference video media_item {ref.id} is missing or outside workspace {request_dto.workspace_id}."
                                    )
                                if not parent_item.gcs_uris or not (
                                    0 <= idx < len(parent_item.gcs_uris)
                                ):
                                    raise ValueError(
                                        f"Reference video media_item {ref.id} clip index {idx} is out of range."
                                    )
                                ref_videos_for_api.append(
                                    (
                                        parent_item.gcs_uris[idx],
                                        parent_item.mime_type or "video/mp4",
                                    )
                                )
                            else:
                                video_asset = await source_asset_repo.get_by_id(
                                    ref.id
                                )
                                if (
                                    not video_asset
                                    or _is_asset_deleted(video_asset)
                                    or not await is_worker_item_allowed(
                                        video_asset,
                                        allow_system_scope=True,
                                    )
                                    or not video_asset.gcs_uri
                                ):
                                    raise ValueError(
                                        f"Reference video asset {ref.id} is missing or outside workspace {request_dto.workspace_id}."
                                    )
                                ref_videos_for_api.append(
                                    (
                                        video_asset.gcs_uri,
                                        video_asset.mime_type or "video/mp4",
                                    )
                                )

                        # Validation to prevent conflicting inputs
                        if (
                            reference_images_for_api or ref_videos_for_api
                        ) and (
                            start_image_for_api
                            or end_image_for_api
                            or source_video_for_api
                        ):
                            raise ValueError(
                                "Reference media cannot be used at the same time as a start/end image or a source video.",
                            )

                        all_generated_videos: list[types.GeneratedVideo] = []
                        permanent_thumbnail_gcs_uris = []
                        final_gcs_uris = []
                        raw_data_dict = None
                        # Set when an edit takes its parent's duration.
                        edit_duration: int | None = None
                        model_name_for_api = request_dto.generation_model.value

                        start_time = time.monotonic()

                        if request_dto.generation_model.is_gemini_omni_model:
                            worker_logger.info(
                                "Running Gemini Omni video generation via Interactions API..."
                            )
                            vertex_client = GenAIModelSetup.get_omni_client()

                            interaction_id = None
                            thought_signature = None

                            # Resolve the reference audio. Only the Omni models
                            # before 1.2 take one: the DTO refuses it elsewhere.
                            ref_audio_uri = None
                            if request_dto.reference_audio:
                                ref = request_dto.reference_audio
                                if ref.type == "media_item":
                                    audio_item = await _get_active_media_item(
                                        media_repo, ref.id
                                    )
                                    if (
                                        not audio_item
                                        or not await is_worker_item_allowed(
                                            audio_item
                                        )
                                        or not audio_item.gcs_uris
                                    ):
                                        raise ValueError(
                                            f"Reference audio media_item {ref.id} is missing or outside workspace {request_dto.workspace_id}."
                                        )
                                    index = ref.index or 0
                                    ref_audio_uri = audio_item.gcs_uris[
                                        (
                                            index
                                            if 0
                                            <= index
                                            < len(audio_item.gcs_uris)
                                            else 0
                                        )
                                    ]
                                else:
                                    audio_asset = (
                                        await source_asset_repo.get_by_id(
                                            ref.id
                                        )
                                    )
                                    if (
                                        not audio_asset
                                        or _is_asset_deleted(audio_asset)
                                        or not await is_worker_item_allowed(
                                            audio_asset,
                                            allow_system_scope=True,
                                        )
                                        or not audio_asset.gcs_uri
                                    ):
                                        raise ValueError(
                                            f"Reference audio asset {ref.id} is missing or outside workspace {request_dto.workspace_id}."
                                        )
                                    ref_audio_uri = audio_asset.gcs_uri

                            # Check for Turn 2 conversational input context. Never
                            # for video extension or a start or end frame.
                            is_turn_2 = False
                            omni_duration = request_dto.duration_seconds
                            parent_index = request_dto.parent_media_index
                            parent_media_item = None
                            if (
                                request_dto.parent_media_item_id
                                and not source_video_for_api
                                and not start_image_for_api
                                and not end_image_for_api
                            ):
                                parent_media_item = (
                                    await _get_active_media_item(
                                        media_repo,
                                        request_dto.parent_media_item_id,
                                    )
                                )
                                if (
                                    parent_media_item
                                    and not await is_worker_item_allowed(
                                        parent_media_item,
                                    )
                                ):
                                    raise ValueError(
                                        f"Parent media_item {request_dto.parent_media_item_id} does not belong to workspace {request_dto.workspace_id}."
                                    )
                                parent_context = None
                                if parent_media_item:
                                    parent_context = (
                                        _parent_interaction_context(
                                            parent_media_item.raw_data,
                                            parent_index,
                                        )
                                    )
                                # Edit with Omni sends the picked take as the
                                # reference video. A parent item without it is
                                # a stale parent (the user moved on), not an
                                # edit. Continuing also sends only the parent
                                # video and the new prompt, so any other input
                                # would be dropped: run those as an ordinary
                                # request and keep them.
                                ref_is_parent = bool(
                                    parent_media_item
                                    and seen_ref_video_keys
                                    == {
                                        (
                                            "media_item",
                                            request_dto.parent_media_item_id,
                                            parent_index,
                                        )
                                    }
                                )
                                if ref_is_parent:
                                    # Vertex wants an edit to be as long as
                                    # the video it edits. That holds whatever
                                    # else is attached, so the parent's length
                                    # also wins over the 10s the DTO allows
                                    # with other references: a shorter request
                                    # would be refused for the mismatch.
                                    omni_duration = _edit_duration_seconds(
                                        parent_media_item,
                                        request_dto.duration_seconds,
                                        request_dto.generation_model,
                                        worker_logger,
                                    )
                                    if omni_duration != (
                                        request_dto.duration_seconds
                                    ):
                                        edit_duration = omni_duration
                                has_extra_inputs = bool(
                                    reference_images_for_api
                                    or ref_audio_uri
                                    or (
                                        seen_ref_video_keys
                                        and not ref_is_parent
                                    )
                                )
                                if has_extra_inputs:
                                    skip_reason = (
                                        "the request carries other inputs "
                                        "that a continuation would drop"
                                    )
                                elif not ref_is_parent:
                                    skip_reason = (
                                        "the request does not carry its take "
                                        "as the reference video"
                                    )
                                elif (
                                    parent_context is None
                                    or parent_index
                                    >= len(parent_media_item.gcs_uris or [])
                                ):
                                    skip_reason = f"it has no interaction context for take {parent_index}"
                                elif (
                                    parent_model := getattr(
                                        parent_media_item.model,
                                        "value",
                                        parent_media_item.model,
                                    )
                                ) != model_name_for_api:
                                    skip_reason = (
                                        f"it was made by {parent_model}, "
                                        f"not {model_name_for_api}"
                                    )
                                else:
                                    skip_reason = None
                                    # Omni takes the parent video inline, so
                                    # read it straight into memory.
                                    parent_uri = parent_media_item.gcs_uris[
                                        parent_index
                                    ]
                                    parent_video_bytes = (
                                        await asyncio.to_thread(
                                            gcs_service.download_bytes_from_gcs,
                                            parent_uri,
                                        )
                                    )
                                    if parent_video_bytes:
                                        is_turn_2 = True
                                        interaction1_id, signature1 = (
                                            parent_context
                                        )
                                    else:
                                        skip_reason = f"its video {parent_uri} could not be downloaded"
                                if skip_reason:
                                    worker_logger.warning(
                                        f"Not continuing parent MediaItem {request_dto.parent_media_item_id}: {skip_reason}. "
                                        "Running as an ordinary generation."
                                    )

                            # End the read transaction before the model calls
                            # so the connection isn't held (and dropped)
                            # meanwhile.
                            await db.rollback()

                            if is_turn_2:
                                worker_logger.info(
                                    "Performing Turn 2 Multi-Turn generation "
                                    "from parent MediaItem: %s",
                                    request_dto.parent_media_item_id,
                                )
                                prompt1 = (
                                    parent_media_item.original_prompt
                                    or parent_media_item.prompt
                                    or ""
                                )

                                turn2_input = [
                                    {
                                        "type": "user_input",
                                        "content": [
                                            {"type": "text", "text": prompt1}
                                        ],
                                    },
                                    # The SDK only takes a thought as a step
                                    # of its own, and the video as base64.
                                    {
                                        "type": "thought",
                                        "signature": signature1,
                                    },
                                    {
                                        "type": "model_output",
                                        "content": [
                                            {
                                                "type": "video",
                                                "data": base64.b64encode(
                                                    parent_video_bytes
                                                ).decode("ascii"),
                                                "mime_type": "video/mp4",
                                            },
                                        ],
                                    },
                                    {
                                        "type": "user_input",
                                        "content": [
                                            {
                                                "type": "text",
                                                "text": _format_omni_prompt(
                                                    request_dto.prompt,
                                                    request_dto.aspect_ratio,
                                                    keyword_check_prompt=omni_kw_prompt,
                                                ),
                                            }
                                        ],
                                    },
                                ]

                            # The ordinary request is also what a continuation
                            # falls back to, so it is always built.
                            if not is_turn_2:
                                worker_logger.info(
                                    "Performing Turn 1 Video Generation/R2V"
                                )
                            if source_video_for_api:
                                omni_prompt = (
                                    request_dto.prompt.strip()
                                    or "Continue the video seamlessly."
                                )
                            else:
                                omni_prompt = _format_omni_prompt(
                                    request_dto.prompt,
                                    request_dto.aspect_ratio,
                                    keyword_check_prompt=omni_kw_prompt,
                                )

                            t1_inputs = [{"type": "text", "text": omni_prompt}]

                            for ref_img in reference_images_for_api:
                                t1_inputs.append(
                                    {
                                        "type": "image",
                                        "mime_type": ref_img.image.mime_type,
                                        "uri": ref_img.image.gcs_uri,
                                    }
                                )

                            if start_image_for_api:
                                t1_inputs.append(
                                    {
                                        "type": "image",
                                        "mime_type": start_image_for_api.mime_type,
                                        "uri": start_image_for_api.gcs_uri,
                                    }
                                )

                            if end_image_for_api:
                                t1_inputs.append(
                                    {
                                        "type": "image",
                                        "mime_type": end_image_for_api.mime_type,
                                        "uri": end_image_for_api.gcs_uri,
                                    }
                                )

                            if source_video_for_api:
                                t1_inputs.append(
                                    {
                                        "type": "video",
                                        "mime_type": source_video_for_api.mime_type
                                        or "video/mp4",
                                        "uri": source_video_for_api.uri,
                                    }
                                )

                            for (
                                ref_video_uri,
                                ref_video_mime,
                            ) in ref_videos_for_api:
                                t1_inputs.append(
                                    {
                                        "type": "video",
                                        "mime_type": ref_video_mime,
                                        "uri": ref_video_uri,
                                    }
                                )

                            if ref_audio_uri:
                                t1_inputs.append(
                                    {
                                        "type": "audio",
                                        "mime_type": "audio/wav",
                                        "uri": ref_audio_uri,
                                    }
                                )

                            if source_video_for_api:
                                omni_task = "extend"
                            elif (
                                reference_images_for_api
                                or ref_videos_for_api
                                or ref_audio_uri
                            ):
                                omni_task = "reference_to_video"
                            elif start_image_for_api or end_image_for_api:
                                omni_task = "image_to_video"
                            else:
                                omni_task = "text_to_video"

                            final_gcs_uris = []
                            permanent_thumbnail_gcs_uris = []
                            interaction_details = []

                            duration_str = (
                                f"{omni_duration}s" if omni_duration else "8s"
                            )
                            # Use the SDK's typed VideoResponseFormatParam (added in
                            # google-genai 2.10.0) rather than an untyped dict. This gives
                            # us the Literal["16:9","9:16"] validation on aspect_ratio.
                            omni_response_format: VideoResponseFormatParam = {
                                "type": "video",
                                "duration": duration_str,
                            }
                            # Pass aspect ratio as a structured output param rather than
                            # relying only on the prompt-text hint, which the model does
                            # not reliably honor (yielding 16:9 output with the vertical
                            # subject pillarboxed inside). The prompt-text hint is kept as
                            # a harmless fallback. An extension keeps its source video's.
                            if (
                                omni_task != "extend"
                                and request_dto.aspect_ratio
                            ):
                                omni_response_format["aspect_ratio"] = (
                                    request_dto.aspect_ratio.value
                                    if isinstance(
                                        request_dto.aspect_ratio,
                                        AspectRatioEnum,
                                    )
                                    else request_dto.aspect_ratio
                                )

                            # Pin resolution alongside aspect_ratio. Without it the
                            # Omni model renders portrait content that does not fill
                            # the 9:16 frame and pads the bottom with a white band;
                            # specifying resolution makes it target the full frame.
                            _omni_resolution_map = {
                                "1K": "720p",
                                "2K": "1080p",
                                "4K": "4k",
                            }
                            if omni_task != "extend":
                                omni_response_format["resolution"] = (
                                    _omni_resolution_map.get(
                                        getattr(
                                            request_dto, "resolution", None
                                        ),
                                        "720p",
                                    )
                                )

                            # One interaction returns one video, so each take
                            # is its own call. On a follow-up turn every take
                            # continues the same parent interaction: the takes
                            # are alternatives, not a chain.
                            num_outputs = request_dto.number_of_media
                            worker_logger.info(
                                "Queueing %s Gemini Omni generation interactions.",
                                num_outputs,
                            )

                            async def create_interaction(continuation: bool):
                                max_retries = 3
                                last_err = None
                                for attempt in range(max_retries):
                                    try:
                                        if continuation:
                                            return await asyncio.to_thread(
                                                vertex_client.interactions.create,
                                                model=model_name_for_api,
                                                previous_interaction_id=interaction1_id,
                                                input=turn2_input,
                                                response_format=omni_response_format,
                                            )
                                        # Pass video_config.task via extra_body without a generation_config
                                        # kwarg; google-genai 2.9.0 strips video_config on typed
                                        # GenerationConfig and shallow-overwrites top-level extra_body keys.
                                        return await asyncio.to_thread(
                                            vertex_client.interactions.create,
                                            model=model_name_for_api,
                                            input=t1_inputs,
                                            response_format=omni_response_format,
                                            extra_body={
                                                "generation_config": {
                                                    "video_config": {
                                                        "task": omni_task
                                                    }
                                                }
                                            },
                                        )
                                    except Exception as e:
                                        last_err = e
                                        # A request the API rejected will be
                                        # rejected again, and one the SDK
                                        # could not build was never sent.
                                        bug = continuation and _is_request_bug(
                                            e
                                        )
                                        err_str = str(e)
                                        blocked = (
                                            "content_blocked" in err_str
                                            or "restricted individuals"
                                            in err_str
                                        )
                                        gives_up = (
                                            bug
                                            or blocked
                                            or (
                                                continuation
                                                and _is_rejection(e)
                                            )
                                        )
                                        retrying = (
                                            not gives_up
                                            and attempt < max_retries - 1
                                        )
                                        worker_logger.warning(
                                            f"Gemini Omni interactions API call attempt {attempt + 1} failed: {e}."
                                            + (
                                                " Retrying..."
                                                if retrying
                                                else ""
                                            )
                                        )
                                        if blocked:
                                            worker_logger.error(
                                                "Gemini Omni interactions API call blocked by policy/content filter. Stopping retries."
                                            )
                                        if bug:
                                            raise OmniRequestError(
                                                str(e)
                                            ) from e
                                        if gives_up:
                                            break
                                        if retrying:
                                            await asyncio.sleep(2)

                                raise last_err or Exception(
                                    "Failed to generate video after multiple attempts."
                                )

                            async def create_and_pick(continuation: bool):
                                interaction = await create_interaction(
                                    continuation
                                )
                                interaction_id = interaction.id
                                contents = []
                                thought_signature = None
                                if interaction.steps:
                                    for step in interaction.steps:
                                        if step.type == "thought":
                                            thought_signature = (
                                                thought_signature
                                                or step.signature
                                            )
                                        elif step.type == "model_output":
                                            contents.extend(step.content or [])
                                            if (
                                                hasattr(step, "signature")
                                                and step.signature
                                            ):
                                                thought_signature = (
                                                    step.signature
                                                )
                                            elif isinstance(
                                                step, dict
                                            ) and step.get("signature"):
                                                thought_signature = step.get(
                                                    "signature"
                                                )

                                video_part = _pick_omni_video_part(
                                    contents, worker_logger
                                )
                                return (
                                    interaction_id,
                                    thought_signature,
                                    video_part,
                                )

                            async def generate_single_omni_output(i: int):
                                result = None
                                if is_turn_2:
                                    try:
                                        result = await create_and_pick(True)
                                    except Exception as e:
                                        # An edit must not fail where the
                                        # ordinary request would work, so the
                                        # take runs as one, whether the call
                                        # failed or came back with no video.
                                        # Reading a video that came back is
                                        # not part of it: that interaction
                                        # already ran, so it is not run twice.
                                        # Nothing else shows that continuing
                                        # is broken.
                                        is_bug = isinstance(e, OmniRequestError)
                                        log = (
                                            worker_logger.error
                                            if is_bug
                                            else worker_logger.warning
                                        )
                                        log(
                                            f"{OMNI_CONTINUATION_BUG if is_bug else OMNI_CONTINUATION_FALLBACK}: "
                                            f"parent_media_item={request_dto.parent_media_item_id} "
                                            f"parent_take={parent_index} take={i} "
                                            f"model={model_name_for_api} "
                                            f"error={sanitize_for_log(e)}"
                                        )
                                if result is None:
                                    result = await create_and_pick(False)
                                (
                                    interaction_id,
                                    thought_signature,
                                    video_part,
                                ) = result
                                raw_video_bytes = await asyncio.to_thread(
                                    _read_omni_video_bytes,
                                    video_part,
                                    gcs_service,
                                )

                                # Write the video to scratch space, upload it
                                # and make its thumbnail. Not under the working
                                # directory: /app is read-only in the image.
                                output_filename = (
                                    f"videos/{media_item_id}_{i}.mp4"
                                )
                                with tempfile.TemporaryDirectory(
                                    prefix="omni_"
                                ) as scratch_dir:
                                    local_output_path = os.path.join(
                                        scratch_dir,
                                        os.path.basename(output_filename),
                                    )
                                    with open(local_output_path, "wb") as f:
                                        f.write(raw_video_bytes)

                                    # Upload local file to GCS
                                    final_gcs_uri = await asyncio.to_thread(
                                        gcs_service.upload_file_to_gcs,
                                        local_path=local_output_path,
                                        destination_blob_name=output_filename,
                                        mime_type="video/mp4",
                                    )

                                    # Generate local thumbnail
                                    thumbnail_path = await asyncio.to_thread(
                                        generate_thumbnail,
                                        local_output_path,
                                    )

                                    # Upload thumbnail to GCS
                                    thumbnail_gcs_uri = ""
                                    if thumbnail_path:
                                        thumbnail_gcs_blob = f"thumbnails/{media_item_id}_{i}{VIDEO_THUMBNAIL_EXT}"
                                        thumbnail_gcs_uri = (
                                            await asyncio.to_thread(
                                                gcs_service.upload_file_to_gcs,
                                                local_path=thumbnail_path,
                                                destination_blob_name=thumbnail_gcs_blob,
                                                mime_type=VIDEO_THUMBNAIL_MIME_TYPE,
                                            )
                                            or ""
                                        )

                                return (
                                    final_gcs_uri,
                                    thumbnail_gcs_uri,
                                    interaction_id,
                                    thought_signature,
                                )

                            tasks = [
                                generate_single_omni_output(i)
                                for i in range(num_outputs)
                            ]
                            # Like the Gemini image fan-out, a take that comes
                            # back with no video is dropped and the job fails
                            # only if every take is empty. Any other error
                            # fails the job, as it does for images. Gathering
                            # every result first lets the other takes finish
                            # and clean up their temp files before that.
                            parallel_results = await asyncio.gather(
                                *tasks, return_exceptions=True
                            )
                            takes = []
                            empty_takes = []
                            for take, result in enumerate(parallel_results, 1):
                                if isinstance(result, EmptyGenerationError):
                                    worker_logger.warning(
                                        "Gemini Omni take %s of %s was dropped: %s",
                                        take,
                                        num_outputs,
                                        result,
                                    )
                                    empty_takes.append(result)
                                elif isinstance(result, BaseException):
                                    raise result
                                else:
                                    takes.append(result)
                            if not takes:
                                raise empty_takes[0]

                            for (
                                final_gcs_uri,
                                thumbnail_gcs_uri,
                                interaction_id,
                                thought_signature,
                            ) in takes:
                                final_gcs_uris.append(final_gcs_uri)
                                permanent_thumbnail_gcs_uris.append(
                                    thumbnail_gcs_uri
                                )
                                interaction_details.append(
                                    {
                                        "interaction_id": interaction_id,
                                        "signature": thought_signature,
                                    }
                                )

                            raw_data_dict = {
                                "interactions": interaction_details
                            }

                        else:
                            client = GenAIModelSetup.get_regional_client()
                            # End the read transaction before the model call
                            # and polling so the connection isn't held (and
                            # dropped) meanwhile.
                            await db.rollback()

                            # Map DTO resolution ("1K", "2K", "4K") to GenAI SDK supported resolutions ("720p", "1080p", "4k")
                            api_resolution = VIDEO_RESOLUTION_MAP.get(
                                request_dto.resolution, "720p"
                            )

                            # Run sync API call in thread
                            operation: types.GenerateVideosOperation = (
                                await asyncio.to_thread(
                                    client.models.generate_videos,
                                    model=request_dto.generation_model,
                                    prompt=request_dto.prompt,
                                    image=start_image_for_api,
                                    video=source_video_for_api,
                                    config=types.GenerateVideosConfig(
                                        number_of_videos=request_dto.number_of_media,
                                        output_gcs_uri=gcs_output_directory,
                                        aspect_ratio=request_dto.aspect_ratio,
                                        resolution=api_resolution,
                                        negative_prompt=request_dto.negative_prompt,
                                        generate_audio=request_dto.generate_audio,
                                        # TODO: Pass from dto the secs if extending video (4, 5, 6, 7)
                                        duration_seconds=(
                                            request_dto.duration_seconds
                                            if not source_video_for_api
                                            else 7
                                        ),
                                        last_frame=end_image_for_api,
                                        reference_images=(
                                            reference_images_for_api
                                            if reference_images_for_api
                                            else None
                                        ),
                                    ),
                                )
                            )

                            # Poll the operation status until the video is ready
                            while not operation.done:
                                worker_logger.info(
                                    "Waiting for video generation to complete, polling video generation status...",
                                    extra={
                                        "json_fields": {
                                            "media_id": media_item_id,
                                            "operation_name": operation.name,
                                        },
                                    },
                                )
                                await asyncio.sleep(10)
                                operation = await asyncio.to_thread(
                                    client.operations.get,
                                    operation,
                                )

                            if operation.error:
                                raise RuntimeError(operation.error)

                            if (
                                not operation
                                or not operation.response
                                or not operation.response.generated_videos
                            ):
                                raise EmptyGenerationError(
                                    "Veo reported the operation as done but "
                                    "returned no generated videos."
                                )

                            # Download the generated video and create thumbnail.
                            # Scratch files go under tempfile, not the working
                            # directory: the image runs as a non-root user and
                            # /app is read-only to it.
                            thumbnail_path = ""

                            permanent_thumbnail_gcs_uris = []

                            for (
                                generated_video
                            ) in operation.response.generated_videos:
                                if (
                                    generated_video.video
                                    and generated_video.video.uri
                                ):
                                    prefix = f"gs://{cfg.GENMEDIA_BUCKET}/"
                                    output_path = (
                                        generated_video.video.uri.replace(
                                            prefix, ""
                                        )
                                    )

                                    with tempfile.TemporaryDirectory(
                                        prefix="veo_"
                                    ) as scratch_dir:
                                        # Step 1: Download the Video from GCS
                                        local_output_path = os.path.join(
                                            scratch_dir, output_path
                                        )
                                        downloaded_video_path = await asyncio.to_thread(
                                            gcs_service.download_from_gcs,
                                            gcs_uri_path=output_path,
                                            destination_file_path=local_output_path,
                                        )

                                        # Step 2: Generate Thumbnail from the first video frame
                                        thumbnail_path = (
                                            await asyncio.to_thread(
                                                generate_thumbnail,
                                                downloaded_video_path or "",
                                            )
                                        )

                                        # Step 3: Save the Thumbnail in GCS,
                                        # next to the video
                                        if thumbnail_path:
                                            try:
                                                thumbnail_gcs_uri = (
                                                    await asyncio.to_thread(
                                                        gcs_service.upload_file_to_gcs,
                                                        local_path=thumbnail_path,
                                                        destination_blob_name=os.path.relpath(
                                                            thumbnail_path,
                                                            scratch_dir,
                                                        ),
                                                        mime_type=VIDEO_THUMBNAIL_MIME_TYPE,
                                                    )
                                                    or ""
                                                )

                                                permanent_thumbnail_gcs_uris.append(
                                                    thumbnail_gcs_uri,
                                                )
                                            except Exception as e:
                                                print(
                                                    f"Failed to upload {thumbnail_path}. Error: {e}",
                                                )

                            all_generated_videos.extend(
                                operation.response.generated_videos or [],
                            )

                        end_time = time.monotonic()
                        generation_time = end_time - start_time
                        if (
                            not request_dto.generation_model.is_gemini_omni_model
                        ):
                            valid_generated_videos = [
                                img
                                for img in all_generated_videos
                                if img.video and img.video.uri
                            ]
                            final_gcs_uris = [
                                img.video.uri
                                for img in valid_generated_videos
                                if img.video and img.video.uri
                            ]

                        # --- WHEN COMPLETE, UPDATE THE RECORD IN POSTGRESQL ---
                        update_data = {
                            "status": JobStatusEnum.COMPLETED,
                            **recorded_prompts(request_dto, rewritten_prompt),
                            "gcs_uris": final_gcs_uris,  # The final GCS URLs
                            "thumbnail_uris": permanent_thumbnail_gcs_uris,
                            "generation_time": generation_time,
                            "num_media": len(final_gcs_uris),
                        }
                        if raw_data_dict is not None:
                            update_data["raw_data"] = raw_data_dict
                        if edit_duration is not None:
                            update_data["duration_seconds"] = edit_duration

                        if (
                            getattr(
                                request_dto, "metadata_generation_model", None
                            )
                            and final_gcs_uris
                        ):
                            try:
                                metadata = await asyncio.to_thread(
                                    gemini_service.generate_media_metadata,
                                    prompt=(
                                        "Describe this generated video "
                                        f"based on prompt: {rewritten_prompt}"
                                    ),
                                    media_uris=final_gcs_uris,
                                    model_name=request_dto.metadata_generation_model,
                                    mime_type="video/mp4",
                                )
                                titles = metadata.get("titles")
                                if titles:
                                    update_data["titles"] = titles
                                descriptions = metadata.get("descriptions")
                                if descriptions:
                                    update_data["descriptions"] = descriptions
                            except Exception as e:
                                worker_logger.warning(
                                    "Failed to generate metadata for media "
                                    "item %s: %s",
                                    media_item_id,
                                    e,
                                )

                        await media_repo.update(media_item_id, update_data)
                        worker_logger.info(
                            "Successfully processed video job.",
                            extra={
                                "json_fields": {
                                    "media_id": media_item_id,
                                    "generation_time_seconds": generation_time,
                                    "videos_generated": len(final_gcs_uris),
                                },
                            },
                        )

                    except Exception as e:
                        worker_logger.error(
                            "Video generation task failed.",
                            extra={
                                "json_fields": {
                                    "media_id": media_item_id,
                                    "error": str(e),
                                },
                            },
                            exc_info=True,
                        )  # exc_info=True still adds the full traceback
                        # --- ON FAILURE, UPDATE THE DOCUMENT WITH AN ERROR STATUS ---
                        video_location = (
                            "global"
                            if request_dto.generation_model.is_gemini_omni_model
                            else GenAIModelSetup.resolve_regional_location()
                        )
                        friendly_error = format_vertex_model_error(
                            e,
                            model_name=request_dto.generation_model.value,
                            location=video_location,
                        )
                        error_update_data = {
                            "status": JobStatusEnum.FAILED,
                            "error_message": friendly_error or str(e),
                        }
                        await media_repo.update(
                            media_item_id, error_update_data
                        )

        loop.run_until_complete(_async_worker())
        loop.close()

    except Exception as e:
        worker_logger.error(
            "Video generation task failed.",
            extra={"json_fields": {"media_id": media_item_id, "error": str(e)}},
            exc_info=True,
        )  # exc_info=True still adds the full traceback
        # The inner handler could not run (or re-raised), so write the failure
        # here. Leaving the row PROCESSING would strand it until the admin
        # stuck-job cleanup and burn a per-user concurrency slot in the meantime.
        _mark_job_failed(media_item_id, str(e), worker_logger)


def _process_video_concatenation_in_background(
    media_item_id: int,
    request_dto: ConcatenateVideosDto,
    user_email: str | None = None,
):
    """Background worker to concatenate multiple videos."""
    # pylint: disable=import-outside-toplevel
    from src.database import WorkerDatabase

    worker_logger = logging.getLogger(f"video_concat_worker.{media_item_id}")
    worker_logger.setLevel(logging.INFO)

    try:
        if worker_logger.hasHandlers():
            worker_logger.handlers.clear()

        if os.getenv("ENVIRONMENT") == "production":
            log_client = LoggerClient()
            handler = CloudLoggingHandler(
                log_client,
                name=f"video_concat_worker.{media_item_id}",
            )
            worker_logger.addHandler(handler)
        else:
            handler = logging.StreamHandler(sys.stdout)
            formatter = logging.Formatter(
                "%(asctime)s - [CONCAT_WORKER] - %(levelname)s - %(message)s",
            )
            handler.setFormatter(formatter)
            worker_logger.addHandler(handler)

        # Create a new event loop for this process
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        async def _async_worker():
            async with WorkerDatabase() as db_factory:
                async with db_factory() as db:
                    media_repo = MediaRepository(db)
                    gcs_service = GcsService()
                    source_asset_repo = SourceAssetRepository(db)
                    cfg = config_service

                    # Not under the working directory: /app is read-only
                    # in the image. The finally below removes it.
                    temp_dir = tempfile.mkdtemp(
                        prefix=f"concat_{media_item_id}_"
                    )
                    try:
                        start_time = time.monotonic()
                        local_video_paths = []
                        authorizer = WorkerReferenceAuthorizer(
                            db,
                            request_dto.workspace_id,
                            user_email=user_email,
                            workspace_auth_cls=WorkspaceAuth,
                            workspace_repo_cls=WorkspaceRepository,
                            user_repo_cls=UserRepository,
                        )

                        # 1. Download all source videos
                        for video_input in request_dto.inputs:
                            gcs_uri: str | None = None
                            if video_input.type == "media_item":
                                item = await _get_active_media_item(
                                    media_repo, video_input.id
                                )
                                if (
                                    not item
                                    or not await authorizer.is_allowed(item)
                                    or not item.gcs_uris
                                ):
                                    raise ValueError(
                                        f"MediaItem '{video_input.id}' not found, not accessible, or has no video.",
                                    )
                                gcs_uri = item.gcs_uris[0]
                            elif video_input.type == "source_asset":
                                asset = await source_asset_repo.get_by_id(
                                    video_input.id,
                                )
                                if (
                                    not asset
                                    or _is_asset_deleted(asset)
                                    or not await authorizer.is_allowed(
                                        asset, allow_system_scope=True
                                    )
                                    or not asset.gcs_uri
                                ):
                                    raise ValueError(
                                        f"SourceAsset '{video_input.id}' not found, not accessible, or has no video.",
                                    )
                                gcs_uri = asset.gcs_uri

                            # Basic validation that it's a video URI
                            if not gcs_uri or not gcs_uri.endswith(
                                (".mp4", ".mov", ".webm"),
                            ):
                                worker_logger.warning(
                                    "Skipping non-video URI for %s '%s'",
                                    video_input.type,
                                    video_input.id,
                                )
                                continue

                            # End the read transaction before the download so
                            # the connection isn't held through it and ffmpeg.
                            await db.rollback()

                            local_path = await asyncio.to_thread(
                                gcs_service.download_from_gcs,
                                gcs_uri_path=gcs_uri.replace(
                                    f"gs://{cfg.GENMEDIA_BUCKET}/",
                                    "",
                                ),
                                destination_file_path=f"{temp_dir}/{video_input.id}.mp4",
                            )
                            if not local_path:
                                raise RuntimeError(
                                    f"Failed to download video: {gcs_uri}"
                                )
                            local_video_paths.append(local_path)

                        # 2. Concatenate them
                        final_video_path = f"{temp_dir}/final_concatenated.mp4"
                        concatenated_path = await asyncio.to_thread(
                            concatenate_videos,
                            video_paths=local_video_paths,
                            output_path=final_video_path,
                        )
                        if not concatenated_path:
                            raise RuntimeError("ffmpeg concatenation failed.")

                        # 3. Upload the final video
                        final_gcs_uri = await asyncio.to_thread(
                            gcs_service.upload_file_to_gcs,
                            local_path=concatenated_path,
                            destination_blob_name=f"concatenated_videos/{media_item_id}.mp4",
                            mime_type="video/mp4",
                        )
                        if not final_gcs_uri:
                            raise RuntimeError(
                                "Failed to upload final concatenated video.",
                            )

                        # 4. Generate and upload thumbnail
                        thumbnail_path = await asyncio.to_thread(
                            generate_thumbnail,
                            concatenated_path,
                        )
                        thumbnail_gcs_uri = None
                        if thumbnail_path:
                            thumbnail_gcs_uri = await asyncio.to_thread(
                                gcs_service.upload_file_to_gcs,
                                local_path=thumbnail_path,
                                destination_blob_name=f"concatenated_videos/{media_item_id}_thumb{VIDEO_THUMBNAIL_EXT}",
                                mime_type=VIDEO_THUMBNAIL_MIME_TYPE,
                            )

                        end_time = time.monotonic()

                        # 5. Update the placeholder MediaItem
                        update_data = {
                            "status": JobStatusEnum.COMPLETED,
                            "gcs_uris": [final_gcs_uri],
                            "thumbnail_uris": (
                                [thumbnail_gcs_uri] if thumbnail_gcs_uri else []
                            ),
                            "generation_time": end_time - start_time,
                            "num_media": 1,
                        }
                        await media_repo.update(media_item_id, update_data)
                        worker_logger.info(
                            "Successfully concatenated videos for job %s",
                            media_item_id,
                        )

                    except Exception as e:
                        worker_logger.error(
                            "Video concatenation task failed: %s",
                            e,
                            exc_info=True,
                        )
                        error_update_data = {
                            "status": JobStatusEnum.FAILED,
                            "error_message": str(e),
                        }
                        await media_repo.update(
                            media_item_id, error_update_data
                        )
                    finally:
                        if os.path.exists(temp_dir):
                            shutil.rmtree(temp_dir)

        loop.run_until_complete(_async_worker())
        loop.close()

    except Exception as e:
        worker_logger.error(
            "Video concatenation worker failed to initialize: %s",
            e,
            exc_info=True,
        )
        _mark_job_failed(media_item_id, str(e), worker_logger)


class VeoService:
    """Service to handle video generation requests using Google's Veo API."""

    def __init__(
        self,
        media_repo: MediaRepository = Depends(),
        source_asset_repo: SourceAssetRepository = Depends(),
        gemini_service: GeminiService = Depends(),
        gcs_service: GcsService = Depends(),
        iam_signer_credentials: IamSignerCredentials = Depends(),
    ):
        """Initializes the service with its dependencies."""
        self.iam_signer_credentials = iam_signer_credentials
        self.media_repo = media_repo
        self.gemini_service = gemini_service
        self.gcs_service = gcs_service
        self.source_asset_repo = source_asset_repo

    async def _validate_workspace_references(
        self, request_dto: CreateVeoDto, user: UserModel
    ) -> None:
        """Verifies that every referenced SourceAsset and MediaItem exists, is
        accessible to the user across allowed workspaces (or SYSTEM scope for
        SourceAssets), and has a valid clip index.
        """
        source_asset_ids: list[int] = []
        media_refs: list[tuple[int, int, bool]] = []

        all_asset_refs = [
            request_dto.start_image_asset_id,
            request_dto.end_image_asset_id,
            request_dto.source_video_asset_id,
            *(request_dto.reference_videos or []),
            request_dto.reference_audio,
        ]
        if request_dto.reference_video is not None:
            all_asset_refs.append(request_dto.reference_video)

        for ref in all_asset_refs:
            if ref is None:
                continue
            if ref.type == "media_item":
                media_refs.append((ref.id, ref.index or 0, True))
            else:
                source_asset_ids.append(ref.id)

        for ref_img in request_dto.reference_images or []:
            source_asset_ids.append(ref_img.asset_id)

        for link in request_dto.source_media_items or []:
            media_refs.append((link.media_item_id, link.media_index or 0, True))

        if request_dto.parent_media_item_id is not None:
            media_refs.append((request_dto.parent_media_item_id, 0, False))

        checked_assets: set[int] = set()
        for asset_id in source_asset_ids:
            if asset_id in checked_assets:
                continue
            checked_assets.add(asset_id)
            asset = await self.source_asset_repo.get_by_id(asset_id)
            if asset is None or _is_asset_deleted(asset):
                raise HTTPException(
                    status_code=404,
                    detail=f"Source asset {asset_id} not found.",
                )

        fetched_media: dict[int, MediaItemModel] = {}
        for item_id, clip_index, require_clip in media_refs:
            if item_id not in fetched_media:
                media_item = await _get_active_media_item(
                    self.media_repo, item_id
                )
                if media_item is None:
                    raise HTTPException(
                        status_code=404,
                        detail=f"Media item {item_id} not found.",
                    )
                fetched_media[item_id] = media_item
            else:
                media_item = fetched_media[item_id]

            if require_clip and (
                not media_item.gcs_uris
                or not (0 <= clip_index < len(media_item.gcs_uris))
            ):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Media item {item_id} clip index {clip_index} "
                        "is out of range."
                    ),
                )

        await ensure_can_reference_inputs(
            self.media_repo.db,
            user,
            media_item_ids=list(fetched_media),
            source_asset_ids=list(checked_assets),
        )

    async def _enforce_per_user_cap(self, user: UserModel) -> None:
        """Rejects the request if the user already has the maximum number of
        in-flight video generations. This is a fairness guard so one user cannot
        occupy every slot of the shared generation pool.

        Note: the count-then-submit is not atomic, so bursts of simultaneous
        requests can briefly exceed the cap by a small margin. That is
        acceptable for a fairness limit; it is not a hard quota boundary.
        """
        active = await self.media_repo.count_active_generations(
            user_id=user.id,
            mime_type_prefix="video/",
        )
        limit = config_service.GENERATION_EFFECTIVE_MAX_PER_USER
        if active >= limit:
            logger.info(
                "Rejected video generation: per-user in-flight cap reached.",
                extra={
                    "json_fields": {
                        "user_id": user.id,
                        "active_generations": active,
                        "limit": limit,
                    },
                },
            )
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=(
                    f"You already have {active} video generations in progress. "
                    f"Please wait for one to finish before starting another "
                    f"(limit {limit})."
                ),
            )

    async def list_active_video_generations(
        self,
        user: UserModel,
    ) -> list[MediaItemResponse]:
        """Returns the caller's in-flight video generations.

        The frontend tracks generation jobs in memory, so a reload (or a second
        tab) loses the cards while the rows still count against the per-user
        cap. This rebuilds them from exactly the rows the cap counts.

        Deliberately not workspace-scoped, because the cap is not either: a job
        started in another workspace still occupies one of the user's slots and
        so still needs a card. The user is taken from the token rather than the
        request, so there is nothing here that can be pointed at someone else.
        """
        # Derived from the cap rather than hardcoded, so raising the cap cannot
        # leave a user with in-flight jobs that have no card. The headroom
        # covers the cap's non-atomic count-then-submit overshoot.
        limit = config_service.GENERATION_EFFECTIVE_MAX_PER_USER * 2 + 10
        items = await self.media_repo.list_active_generations(
            user_id=user.id,
            mime_type_prefix="video/",
            limit=limit,
        )
        # In-flight jobs have no output yet, so the presigned lists are empty:
        # the same shape the submit endpoints return for a fresh placeholder.
        return [
            MediaItemResponse(
                **item.model_dump(),
                presigned_urls=[],
                presigned_thumbnail_urls=[],
            )
            for item in items
        ]

    async def start_video_generation_job(
        self,
        request_dto: CreateVeoDto,
        user: UserModel,
        executor: GenerationExecutor,
    ) -> MediaItemResponse:
        """Immediately creates a placeholder MediaItem and starts the video generation
        in the background.

        Returns:
            The initial MediaItem with a 'processing' status and a pre-generated ID.

        """
        # 0. Enforce the per-user in-flight cap before doing any work.
        await self._enforce_per_user_cap(user)
        await self._validate_workspace_references(request_dto, user=user)

        # 1. Prepare source asset links if they exist
        source_assets: list[SourceAssetLink] = []
        source_media_items: list[SourceMediaItemLink] = []

        if request_dto.start_image_asset_id:
            ref = request_dto.start_image_asset_id
            if ref.type == "media_item":
                source_media_items.append(
                    SourceMediaItemLink(
                        media_item_id=ref.id,
                        media_index=ref.index or 0,
                        role=AssetRoleEnum.START_FRAME,
                    )
                )
            else:
                source_assets.append(
                    SourceAssetLink(
                        asset_id=ref.id,
                        role=AssetRoleEnum.START_FRAME,
                    )
                )

        if request_dto.end_image_asset_id:
            ref = request_dto.end_image_asset_id
            if ref.type == "media_item":
                source_media_items.append(
                    SourceMediaItemLink(
                        media_item_id=ref.id,
                        media_index=ref.index or 0,
                        role=AssetRoleEnum.END_FRAME,
                    )
                )
            else:
                source_assets.append(
                    SourceAssetLink(
                        asset_id=ref.id,
                        role=AssetRoleEnum.END_FRAME,
                    )
                )

        if request_dto.source_video_asset_id:
            ref = request_dto.source_video_asset_id
            if ref.type == "media_item":
                source_media_items.append(
                    SourceMediaItemLink(
                        media_item_id=ref.id,
                        media_index=ref.index or 0,
                        role=AssetRoleEnum.VIDEO_EXTENSION_SOURCE,
                    )
                )
            else:
                source_assets.append(
                    SourceAssetLink(
                        asset_id=ref.id,
                        role=AssetRoleEnum.VIDEO_EXTENSION_SOURCE,
                    )
                )

        if request_dto.reference_images:
            for ref_image in dedupe_reference_images(
                request_dto.reference_images
            ):
                role = (
                    AssetRoleEnum.IMAGE_REFERENCE_STYLE
                    if ref_image.reference_type == ReferenceImageTypeEnum.STYLE
                    else AssetRoleEnum.IMAGE_REFERENCE_ASSET
                )
                source_assets.append(
                    SourceAssetLink(
                        asset_id=ref_image.asset_id,
                        role=role,
                    ),
                )

        seen_video_keys: set[tuple[str, int, int]] = {
            ("media_item", item.media_item_id, item.media_index or 0)
            for item in (request_dto.source_media_items or [])
            if item.role == AssetRoleEnum.VIDEO_REFERENCE
        }
        raw_video_refs = list(request_dto.reference_videos or [])
        if request_dto.reference_video is not None:
            raw_video_refs.append(request_dto.reference_video)

        for ref in raw_video_refs:
            key = reference_video_key(ref)
            if key in seen_video_keys:
                continue
            seen_video_keys.add(key)
            if ref.type == "media_item":
                source_media_items.append(
                    SourceMediaItemLink(
                        media_item_id=ref.id,
                        media_index=ref.index or 0,
                        role=AssetRoleEnum.VIDEO_REFERENCE,
                    )
                )
            else:
                source_assets.append(
                    SourceAssetLink(
                        asset_id=ref.id,
                        role=AssetRoleEnum.VIDEO_REFERENCE,
                    )
                )

        # 1. Create a placeholder MediaItem (without ID, let DB generate it)
        combined_source_media_items = (
            request_dto.source_media_items or []
        ) + source_media_items
        # Only video-extension sources continue an existing video stack;
        # image start/end frames and R2V ingredients start a fresh video stack.
        revision_source_media = [
            item
            for item in combined_source_media_items
            if item.role
            in (
                AssetRoleEnum.VIDEO_EXTENSION_SOURCE,
                AssetRoleEnum.VIDEO_EXTENSION_CHUNK,
            )
        ]
        ctx = await resolve_generation_context(
            self.media_repo.db,
            request_dto.workspace_id,
            user,
            requested_folder_id=request_dto.folder_id,
            context_workspace_id=request_dto.context_workspace_id,
        )
        lineage = await resolve_revision_lineage(
            self.media_repo.db,
            user,
            ctx.output_workspace_id,
            explicit_parent_id=request_dto.parent_media_item_id,
            source_media_items=revision_source_media or None,
            requested_folder_id=request_dto.folder_id,
            resolved_folder_id=ctx.resolved_folder_id,
        )
        effective_folder_id = effective_revision_folder(
            request_dto.folder_id, ctx.resolved_folder_id, lineage
        )
        placeholder_item = MediaItemModel(
            workspace_id=ctx.output_workspace_id,
            folder_id=effective_folder_id,
            revision_root_id=lineage.revision_root_id,
            revision_parent_id=lineage.revision_parent_id,
            revision_number=lineage.revision_number,
            user_email=user.email,
            user_id=user.id,
            mime_type=MimeTypeEnum.VIDEO_MP4,
            model=request_dto.generation_model,
            original_prompt=request_dto.prompt,
            status=JobStatusEnum.PROCESSING,
            # Populate other known request parameters
            aspect_ratio=request_dto.aspect_ratio,
            style=request_dto.style,
            lighting=request_dto.lighting,
            color_and_tone=request_dto.color_and_tone,
            composition=request_dto.composition,
            negative_prompt=request_dto.negative_prompt,
            duration_seconds=request_dto.duration_seconds,
            source_media_items=combined_source_media_items or None,
            source_assets=source_assets or None,
            gcs_uris=[],
            thumbnail_uris=[],
            comment=getattr(request_dto, "file_name", None),
            titles=request_dto.titles,
            descriptions=request_dto.descriptions,
        )

        # 2. Save to DB to get the ID
        placeholder_item = await self.media_repo.create(placeholder_item)
        worker_dto = request_dto.model_copy(
            update={
                "workspace_id": ctx.output_workspace_id,
                "context_workspace_id": ctx.brand_workspace_id,
            }
        )

        omni_explicit_primary: ExplicitPrimarySpec | None = None
        has_conflicting_omni_input = bool(
            request_dto.start_image_asset_id
            or request_dto.end_image_asset_id
            or request_dto.source_video_asset_id
            or any(
                item.role
                in (
                    AssetRoleEnum.START_FRAME,
                    AssetRoleEnum.END_FRAME,
                    AssetRoleEnum.VIDEO_EXTENSION_SOURCE,
                )
                for item in combined_source_media_items
            )
        )
        if request_dto.parent_media_item_id and not has_conflicting_omni_input:
            requested_parent_idx = max(
                0, int(request_dto.parent_media_index or 0)
            )
            matching_parent_refs = [
                ref
                for ref in raw_video_refs
                if ref.type == "media_item"
                and ref.id == request_dto.parent_media_item_id
            ]
            matching_parent_ref = next(
                (
                    ref
                    for ref in matching_parent_refs
                    if (ref.index if ref.index is not None else 0)
                    == requested_parent_idx
                ),
                matching_parent_refs[0] if matching_parent_refs else None,
            )
            matching_source_links = [
                item
                for item in combined_source_media_items
                if item.role == AssetRoleEnum.VIDEO_REFERENCE
                and item.media_item_id == request_dto.parent_media_item_id
            ]
            matching_source_link = next(
                (
                    item
                    for item in matching_source_links
                    if (item.media_index or 0) == requested_parent_idx
                ),
                matching_source_links[0] if matching_source_links else None,
            )

            resolved_parent_idx: int | None = None
            if matching_parent_ref is not None:
                resolved_parent_idx = (
                    matching_parent_ref.index
                    if matching_parent_ref.index is not None
                    else requested_parent_idx
                )
            elif matching_source_link is not None:
                resolved_parent_idx = max(
                    0, int(matching_source_link.media_index or 0)
                )
            elif request_dto.generation_model.is_gemini_omni_model:
                resolved_parent_idx = requested_parent_idx

            if resolved_parent_idx is not None:
                omni_explicit_primary = ExplicitPrimarySpec(
                    parent_type=LineageItemTypeEnum.MEDIA_ITEM,
                    parent_id=request_dto.parent_media_item_id,
                    parent_index=resolved_parent_idx,
                    role=LineageRoleEnum.OMNI_EDIT_SOURCE.value,
                    action_summary=request_dto.prompt,
                )
        await record_lineage_safely(
            getattr(self.media_repo, "db", None),
            workspace_id=ctx.output_workspace_id,
            child_type=LineageItemTypeEnum.MEDIA_ITEM,
            child_id=placeholder_item.id,
            child_mime_type=MimeTypeEnum.VIDEO_MP4,
            user_prompt=request_dto.prompt,
            source_assets=source_assets,
            source_media_items=combined_source_media_items,
            explicit_primary=omni_explicit_primary,
        )

        # 3. Submit background task
        executor.submit(
            _process_video_in_background,
            media_item_id=placeholder_item.id,
            request_dto=worker_dto,
            user_email=user.email,
        )

        logger.info(
            "Video generation job successfully queued.",
            extra={
                "json_fields": {
                    "message": "Video generation job successfully queued.",
                    "media_id": placeholder_item.id,
                    "user_email": user.email,
                    "user_id": user.id,
                    "model": request_dto.generation_model,
                },
            },
        )

        # 5. Return the placeholder to the frontend
        return MediaItemResponse(
            **placeholder_item.model_dump(),
            presigned_urls=[],
            presigned_thumbnail_urls=[],
        )

    async def start_video_concatenation_job(
        self,
        request_dto: ConcatenateVideosDto,
        user: UserModel,
        executor: GenerationExecutor,
    ) -> MediaItemResponse:
        """Creates a placeholder for a video concatenation job and starts it in the background."""
        # Concatenation also consumes the shared generation pool, so it counts
        # against the same per-user in-flight cap.
        await self._enforce_per_user_cap(user)

        source_media_items: list[SourceMediaItemLink] = []
        source_assets: list[SourceAssetLink] = []
        auth_media_ids: list[int] = []
        auth_asset_ids: list[int] = []

        for video_input in request_dto.inputs:
            if video_input.type == "media_item":
                item = await _get_active_media_item(
                    self.media_repo, video_input.id
                )
                if not item or item.mime_type != MimeTypeEnum.VIDEO_MP4:
                    raise HTTPException(
                        status_code=400,
                        detail=f"MediaItem '{video_input.id}' not found or is not a video.",
                    )
                auth_media_ids.append(video_input.id)
                source_media_items.append(
                    SourceMediaItemLink(
                        media_item_id=video_input.id,
                        media_index=0,
                        role=AssetRoleEnum.CONCATENATION_SOURCE,
                    ),
                )
            elif video_input.type == "source_asset":
                asset = await self.source_asset_repo.get_by_id(video_input.id)
                if (
                    not asset
                    or _is_asset_deleted(asset)
                    or asset.mime_type != MimeTypeEnum.VIDEO_MP4
                ):
                    raise HTTPException(
                        status_code=400,
                        detail=f"SourceAsset '{video_input.id}' not found or is not a video.",
                    )
                auth_asset_ids.append(video_input.id)
                source_assets.append(
                    SourceAssetLink(
                        asset_id=video_input.id,
                        role=AssetRoleEnum.CONCATENATION_SOURCE,
                    ),
                )

        if request_dto.parent_media_item_id is not None:
            auth_media_ids.append(request_dto.parent_media_item_id)

        await ensure_can_reference_inputs(
            self.media_repo.db,
            user,
            media_item_ids=auth_media_ids,
            source_asset_ids=auth_asset_ids,
        )

        # 1. Create a placeholder (let DB generate ID)
        ctx = await resolve_generation_context(
            self.media_repo.db,
            request_dto.workspace_id,
            user,
            agent_folder_resolver=resolve_agent_output_folder_id,
        )
        lineage = await resolve_revision_lineage(
            self.media_repo.db,
            user,
            ctx.output_workspace_id,
            explicit_parent_id=request_dto.parent_media_item_id,
            source_media_items=source_media_items or None,
            requested_folder_id=None,
            resolved_folder_id=ctx.resolved_folder_id,
        )
        effective_folder_id = effective_revision_folder(
            None, ctx.resolved_folder_id, lineage
        )
        placeholder_item = MediaItemModel(
            workspace_id=ctx.output_workspace_id,
            folder_id=effective_folder_id,
            revision_root_id=lineage.revision_root_id,
            revision_parent_id=lineage.revision_parent_id,
            revision_number=lineage.revision_number,
            user_email=user.email,
            user_id=user.id,
            mime_type=MimeTypeEnum.VIDEO_MP4,
            model=GenerationModelEnum.VEO_3_QUALITY,  # Or a specific concat model if exists
            original_prompt=request_dto.name,  # Use name as prompt
            status=JobStatusEnum.PROCESSING,
            source_media_items=source_media_items,
            source_assets=source_assets,
            gcs_uris=[],
            thumbnail_uris=[],
            aspect_ratio=request_dto.aspect_ratio,
            # We could store the input IDs in source_assets or raw_data for traceability
            raw_data={
                "concatenation_inputs": [
                    i.model_dump() for i in request_dto.inputs
                ],
            },
            comment=getattr(request_dto, "file_name", None),
        )

        # 2. Save to DB
        placeholder_item = await self.media_repo.create(placeholder_item)
        worker_dto = request_dto.model_copy(
            update={"workspace_id": ctx.output_workspace_id}
        )
        await record_lineage_safely(
            getattr(self.media_repo, "db", None),
            workspace_id=ctx.output_workspace_id,
            child_type=LineageItemTypeEnum.MEDIA_ITEM,
            child_id=placeholder_item.id,
            child_mime_type=MimeTypeEnum.VIDEO_MP4,
            source_assets=source_assets,
            source_media_items=source_media_items,
        )

        # 3. Submit background task
        executor.submit(
            _process_video_concatenation_in_background,
            media_item_id=placeholder_item.id,
            request_dto=worker_dto,
            user_email=user.email,
        )

        logger.info("Video concatenation job queued: %s", placeholder_item.id)

        return MediaItemResponse(
            **placeholder_item.model_dump(),
            presigned_urls=[],
            presigned_thumbnail_urls=[],
        )
