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

import logging
from typing import Any

from fastapi import Depends
from pydantic import BaseModel
from sqlalchemy import String, cast, distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.common.base_repository import BaseRepository
from src.common.dto.pagination_response_dto import PaginationResponseDto
from src.common.job_policy import stale_job_cutoff
from src.common.schema.media_item_model import (
    JobStatusEnum,
    MediaItem,
    MediaItemModel,
)
from src.database import get_db
from src.galleries.dto.gallery_search_dto import GallerySearchDto

logger = logging.getLogger(__name__)


class MediaRepository(BaseRepository[MediaItem, MediaItemModel]):
    """Handles database operations for MediaItem objects."""

    def __init__(self, db: AsyncSession = Depends(get_db)):
        super().__init__(model=MediaItem, schema=MediaItemModel, db=db)

    async def update(
        self,
        item_id: int,
        update_data: BaseModel | dict[str, Any],
    ) -> MediaItemModel | None:
        """Partial update; warns when the item is missing or soft-deleted.

        Generation workers finalize their placeholder item through this
        method: a ``None`` result means the generated output was discarded
        (e.g. its folder was deleted while the job was running).
        """
        updated = await super().update(item_id, update_data)
        if updated is None:
            logger.warning(
                "Media item %s not updated: it is missing or soft-deleted; "
                "the update was discarded.",
                item_id,
            )
        return updated

    def _active_generation_filters(
        self,
        user_id: int,
        mime_type_prefix: str | None = None,
    ) -> list:
        """Filters defining a user's in-flight (PROCESSING) generations.

        Optionally scoped to a mime-type prefix (e.g. "video/"). Shared by the
        count (which enforces the per-user concurrency cap) and the listing
        (which restores the user's cards after a reload) so the two can never
        disagree about what counts as in-flight.

        Rows older than STUCK_JOB_STALE_AFTER are excluded: the generation work
        happens in a background thread after the response is returned, so an
        instance replacement leaves the row PROCESSING with nothing left to
        finish it. Without the age bound those orphans would count against the
        cap forever and permanently lock the user out of new generations.
        """
        filters = [
            self.model.user_id == user_id,
            self.model.status == JobStatusEnum.PROCESSING.value,
            self.model.deleted_at.is_(None),
            self.model.created_at >= stale_job_cutoff(),
        ]
        if mime_type_prefix:
            filters.append(self.model.mime_type.like(f"{mime_type_prefix}%"))
        return filters

    async def count_active_generations(
        self,
        user_id: int,
        mime_type_prefix: str | None = None,
    ) -> int:
        """Counts a user's in-flight generation jobs, for the per-user cap.

        A Nano Banana 3 batch and a clean upscale write one row per image under
        one batch_id but occupy one worker, so a job is the distinct
        batch_id, or the row's own id when it has none.
        """
        job = func.coalesce(self.model.batch_id, cast(self.model.id, String))
        query = (
            select(func.count(distinct(job)))
            .select_from(self.model)
            .where(*self._active_generation_filters(user_id, mime_type_prefix))
        )
        result = await self.db.execute(query)
        return result.scalar_one()

    async def list_active_generations(
        self,
        user_id: int,
        mime_type_prefix: str | None = None,
        limit: int = 50,
    ) -> list[MediaItemModel]:
        """Lists the same rows count_active_generations counts.

        Used to rebuild the user's in-flight cards after a page reload. Sharing
        the filters with the count matters: restoring a row the cap does not
        count would show a spinner for a job that is never coming back.
        """
        query = (
            select(self.model)
            .where(*self._active_generation_filters(user_id, mime_type_prefix))
            .order_by(self.model.created_at.desc())
            .limit(limit)
        )
        result = await self.db.execute(query)
        return [
            self.schema.model_validate(item) for item in result.scalars().all()
        ]

    async def query(
        self,
        search_dto: GallerySearchDto,
        workspace_id: int | None = None,
    ) -> PaginationResponseDto[MediaItemModel]:
        """Performs a generic, paginated query on the media_library table."""
        query = select(self.model)

        if search_dto.user_email:
            query = query.where(self.model.user_email == search_dto.user_email)

        if search_dto.mime_type:
            if search_dto.mime_type.value.endswith("/*"):
                # Handle wildcard search (e.g., "image/*")
                prefix = search_dto.mime_type.value[:-1]  # Remove the "*"
                query = query.where(self.model.mime_type.like(f"{prefix}%"))
            else:
                # Handle exact match
                query = query.where(
                    self.model.mime_type == search_dto.mime_type.value
                )

        if search_dto.model:
            query = query.where(self.model.model == search_dto.model.value)

        if search_dto.status:
            query = query.where(self.model.status == search_dto.status.value)

        if workspace_id is not None:
            query = query.where(self.model.workspace_id == workspace_id)

        # Count
        count_query = select(func.count()).select_from(query.subquery())
        count_result = await self.db.execute(count_query)
        total_count = count_result.scalar_one()

        # Order and Pagination
        query = query.order_by(self.model.created_at.desc())
        query = query.offset(search_dto.offset).limit(search_dto.limit)

        # Execute
        result = await self.db.execute(query)
        items = result.scalars().all()

        media_item_data = [self.schema.model_validate(item) for item in items]

        # Calculate pagination metadata
        page = (search_dto.offset // search_dto.limit) + 1
        page_size = search_dto.limit
        total_pages = (total_count + page_size - 1) // page_size

        return PaginationResponseDto[MediaItemModel](
            count=total_count,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
            data=media_item_data,
        )
