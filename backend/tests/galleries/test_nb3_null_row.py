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
"""A prod-shaped Nano Banana 3 row, with every NB3 column NULL, still works.

Rows written before the upgrade name the NB3 model but carry none of the NB3
metadata columns. They must load, show under the NB3 gallery filter and
serialise, or every NB3 image already in the gallery disappears.
"""

import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.dialects import postgresql

from src.common.base_dto import GenerationModelEnum
from src.common.schema.media_item_model import (
    JobStatusEnum,
    MediaItemModel,
)
from src.galleries.dto.gallery_response_dto import MediaItemResponse
from src.galleries.dto.gallery_search_dto import GallerySearchDto
from src.galleries.repository.unified_gallery_repository import (
    UnifiedGalleryRepository,
)

NB3_COLUMNS = (
    "batch_id",
    "background_mode",
    "output_format",
    "thinking_level",
    "ultra_high_reference_detail",
    "image_search",
    "url_context",
    "has_alpha",
)


def _null_nb3_row() -> dict:
    return {
        "id": 77,
        "workspace_id": 10,
        "user_id": 1,
        "user_email": "u@example.com",
        "mime_type": "image/png",
        "model": "gemini-nano-banana-3",
        "aspect_ratio": "1:1",
        "status": "completed",
        "gcs_uris": ["gs://b/77"],
        "thumbnail_uris": [],
        **{column: None for column in NB3_COLUMNS},
    }


def test_null_nb3_row_loads_and_serialises():
    """Every NB3 column NULL: the model loads and the response serialises."""
    item = MediaItemModel.model_validate(_null_nb3_row())

    response = MediaItemResponse.model_validate(item.model_dump())

    assert response.model == GenerationModelEnum.GEMINI_NANO_BANANA_3
    for column in NB3_COLUMNS:
        assert getattr(response, column) is None, column
    assert '"gemini-nano-banana-3"' in response.model_dump_json()


@pytest.mark.anyio
async def test_null_nb3_row_appears_under_the_nb3_gallery_filter():
    """The NB3 filter matches on the model name, never on NB3 columns."""
    db = AsyncMock()
    count = MagicMock()
    count.scalar_one.return_value = 1
    page = MagicMock()
    page.scalars.return_value.all.return_value = [
        SimpleNamespace(
            id=77,
            workspace_id=10,
            user_id=1,
            created_at=datetime.datetime.now(),
            item_type="media_item",
            status=JobStatusEnum.COMPLETED.value,
            gcs_uris=["gs://b/77"],
            thumbnail_uris=[],
            deleted_at=None,
            metadata_={
                "mime_type": "image/png",
                "model": "gemini-nano-banana-3",
                **{column: None for column in NB3_COLUMNS},
            },
        )
    ]
    db.execute.side_effect = [count, page]

    result = await UnifiedGalleryRepository(db=db).query(
        GallerySearchDto(
            workspace_id=10,
            model=GenerationModelEnum.GEMINI_NANO_BANANA_3,
            limit=10,
            offset=0,
        ),
        user_id=1,
    )

    assert [item.id for item in result.data] == [77]
    keys = str(
        db.execute.call_args_list[0]
        .args[0]
        .compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    ).lower()
    assert "media_items.model in ('gemini-nano-banana-3')" in keys
    for column in NB3_COLUMNS:
        assert f"media_items.{column} is not null" not in keys, column
