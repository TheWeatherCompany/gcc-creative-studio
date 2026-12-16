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
"""Tests for UnifiedGalleryRepository using mocks."""

import datetime
import re
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import asyncpg

from src.common.base_dto import GenerationModelEnum, MimeTypeEnum
from src.common.schema.media_item_model import JobStatusEnum
from src.galleries.dto.gallery_search_dto import GallerySearchDto
from src.galleries.repository.unified_gallery_repository import (
    UnifiedGalleryRepository,
)


class MockItem:
    def __init__(self, **kwargs):
        for k, v in kwargs.items():
            setattr(self, k, v)


@pytest.fixture(name="mock_db")
def fixture_mock_db():
    return AsyncMock()


@pytest.mark.anyio
async def test_query_various_filters(mock_db):
    repo = UnifiedGalleryRepository(db=mock_db)

    # Mock the count and data results
    mock_count_result = MagicMock()
    mock_count_result.scalar_one.return_value = 5

    mock_data_result = MagicMock()
    # Use real object instead of mock to satisfy Pydantic validation
    mock_item = MockItem(
        id=1,
        workspace_id=10,
        user_id=1,
        created_at=datetime.datetime.now(),
        item_type="media_item",
        status="completed",
        gcs_uris=["gs://b/1"],
        thumbnail_uris=[],
        deleted_at=None,
        metadata_={"mime_type": "image/png"},
    )

    mock_data_result.scalars.return_value.all.return_value = [mock_item]

    mock_db.execute.side_effect = [mock_count_result, mock_data_result]

    # 1. Test query with many filters to hit all branches
    search_dto = GallerySearchDto(
        workspace_id=10,
        status=JobStatusEnum.COMPLETED,
        user_email="test@test.com",
        mime_type=MimeTypeEnum.IMAGE_PNG,
        model=GenerationModelEnum.IMAGEN_3_001,
        start_date=datetime.date(2025, 1, 1),
        end_date=datetime.date(2025, 1, 31),
        query="sunset",
        limit=10,
        offset=0,
    )
    # Give it an item_type if it supports it
    search_dto.item_type = "media_item"

    res = await repo.query(search_dto, user_id=1)

    assert res.count == 5
    assert len(res.data) == 1
    assert mock_db.execute.call_count == 2


@pytest.mark.anyio
async def test_query_free_text_matches_tag_substring(mock_db):
    """A free-text query folds tag names into the ILIKE OR so a partial tag
    term (e.g. "sun" for a "sunset" tag) matches the item."""
    repo = UnifiedGalleryRepository(db=mock_db)

    mock_count_result = MagicMock()
    mock_count_result.scalar_one.return_value = 1

    mock_data_result = MagicMock()
    tagged_item = MockItem(
        id=7,
        workspace_id=10,
        user_id=1,
        created_at=datetime.datetime.now(),
        item_type="media_item",
        status="completed",
        gcs_uris=["gs://b/7"],
        thumbnail_uris=[],
        deleted_at=None,
        metadata_={
            "mime_type": "image/png",
            "prompt": "a calm scene",
            "tags": [
                {
                    "id": 1,
                    "name": "sunset",
                    "color": "#E8EAED",
                    "workspace_id": 10,
                }
            ],
        },
    )
    mock_data_result.scalars.return_value.all.return_value = [tagged_item]

    mock_db.execute.side_effect = [mock_count_result, mock_data_result]

    search_dto = GallerySearchDto(
        workspace_id=10,
        query="sun",
        limit=10,
        offset=0,
    )

    res = await repo.query(search_dto)

    # The item whose only "sun" hit is the tag name is returned.
    assert res.count == 1
    assert [item.id for item in res.data] == [7]

    # Prove the tag names are part of the free-text OR: the compiled data
    # query extracts tag names via a JSON path and ILIKEs them alongside the
    # existing prompt/file_name/model/original_filename columns.
    data_stmt = mock_db.execute.call_args_list[1].args[0]
    compiled = str(
        data_stmt.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    ).lower()
    assert "jsonb_path_query_array" in compiled
    assert "$[*].name" in compiled
    assert "ilike" in compiled


@pytest.mark.anyio
async def test_query_free_text_binds_tag_path_as_jsonpath(mock_db):
    """The tag path must reach Postgres as jsonpath. Bound as a plain string
    it arrives as VARCHAR, and jsonb_path_query_array(jsonb, varchar) does not
    exist, so every free-text search failed with a 500. literal_binds hides
    this (an inlined literal is untyped and coerces), so render the SQL the way
    asyncpg sends it, with real bind parameters."""
    repo = UnifiedGalleryRepository(db=mock_db)

    mock_count_result = MagicMock()
    mock_count_result.scalar_one.return_value = 0
    mock_data_result = MagicMock()
    mock_data_result.scalars.return_value.all.return_value = []
    mock_db.execute.side_effect = [mock_count_result, mock_data_result]

    await repo.query(
        GallerySearchDto(workspace_id=10, query="sun", limit=10, offset=0)
    )

    data_stmt = mock_db.execute.call_args_list[1].args[0]
    compiled = data_stmt.compile(dialect=asyncpg.dialect())
    # asyncpg numbers parameters in positiontup order: $1, $2, ...
    (placeholder,) = [
        position
        for position, name in enumerate(compiled.positiontup, start=1)
        if compiled.binds[name].value == "$[*].name"
    ]
    assert re.search(
        rf"jsonb_path_query_array\([^;]*?, "
        rf"CAST\(\${placeholder}::\w+ AS JSONPATH\)\)",
        str(compiled),
    ), str(compiled)


@pytest.mark.anyio
async def test_query_threads_current_user_id_into_favorites_subquery(mock_db):
    """`favorites_only` compiles to a correlated EXISTS against
    media_item_favorites that is scoped to the requesting user.

    Honest about the limit: this asserts the `current_user_id` parameter is
    threaded into the statement the repository builds, not that the SQL is
    semantically correct (nothing here touches a real engine). That is
    deliberate. The regression being guarded is the parameter disappearing from
    `query()` entirely, which would widen the favorites filter to every user's
    favorites while still returning rows and still passing every other test.
    """
    repo = UnifiedGalleryRepository(db=mock_db)

    mock_count_result = MagicMock()
    mock_count_result.scalar_one.return_value = 1

    mock_data_result = MagicMock()
    favorited_item = MockItem(
        id=42,
        workspace_id=10,
        user_id=1,
        created_at=datetime.datetime.now(),
        item_type="media_item",
        status="completed",
        gcs_uris=["gs://b/42"],
        thumbnail_uris=[],
        deleted_at=None,
        metadata_={"mime_type": "image/png"},
    )
    mock_data_result.scalars.return_value.all.return_value = [favorited_item]

    # Third execute: the per-user favorite-state lookup for the rows on this
    # page, which also has to carry the requesting user's id.
    mock_favorite_result = MagicMock()
    mock_favorite_result.scalars.return_value.all.return_value = [42]

    mock_db.execute.side_effect = [
        mock_count_result,
        mock_data_result,
        mock_favorite_result,
    ]

    search_dto = GallerySearchDto(
        workspace_id=10,
        limit=10,
        offset=0,
    )
    search_dto.favorites_only = True

    res = await repo.query(search_dto, current_user_id=99)

    data_stmt = mock_db.execute.call_args_list[1].args[0]
    compiled_data = str(
        data_stmt.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    ).lower()

    # The correlation itself: an EXISTS over the favorites join table tied to
    # the gallery row, scoped to the caller, and guarded to media items so a
    # source_asset sharing an id cannot match.
    assert "exists" in compiled_data
    assert "media_item_favorites" in compiled_data
    assert "media_item_favorites.user_id = 99" in compiled_data
    assert "media_item_favorites.media_item_id = unified_gallery_view.id" in (
        compiled_data
    )
    assert "unified_gallery_view.item_type = 'media_item'" in compiled_data

    # And the per-row `is_favorite` hydration is scoped to the same user.
    favorite_stmt = mock_db.execute.call_args_list[2].args[0]
    compiled_favorites = str(
        favorite_stmt.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    ).lower()
    assert "media_item_favorites.user_id = 99" in compiled_favorites

    assert mock_db.execute.call_count == 3
    assert [item.id for item in res.data] == [42]
    assert res.data[0].is_favorite is True


@pytest.mark.anyio
async def test_query_hydrates_is_favorite_on_an_unfiltered_page(mock_db):
    """The per-row `is_favorite` hydration is gated on `current_user_id` alone,
    not on `favorites_only`.

    This is the ordinary gallery-browsing path and the backend half of the
    frontend list-mapping regression: hearts have to render correctly on a
    normal page, not only inside a favorites-filtered view. A port that folds
    the hydration branch into the `favorites_only` branch would still pass the
    filtered test above, so this case exists to catch that.
    """
    repo = UnifiedGalleryRepository(db=mock_db)

    mock_count_result = MagicMock()
    mock_count_result.scalar_one.return_value = 3

    def row(item_id, item_type="media_item"):
        return MockItem(
            id=item_id,
            workspace_id=10,
            user_id=1,
            created_at=datetime.datetime.now(),
            item_type=item_type,
            status="completed",
            gcs_uris=[f"gs://b/{item_id}"],
            thumbnail_uris=[],
            deleted_at=None,
            metadata_={"mime_type": "image/png"},
        )

    mock_data_result = MagicMock()
    mock_data_result.scalars.return_value.all.return_value = [
        row(1),
        row(2),
        # Same id as the favorited media item, different type: a source asset
        # is never favorited and must not inherit the flag.
        row(1, item_type="source_asset"),
    ]

    mock_favorite_result = MagicMock()
    mock_favorite_result.scalars.return_value.all.return_value = [1]

    mock_db.execute.side_effect = [
        mock_count_result,
        mock_data_result,
        mock_favorite_result,
    ]

    # favorites_only left at its default False: this is plain browsing.
    search_dto = GallerySearchDto(workspace_id=10, limit=10, offset=0)

    res = await repo.query(search_dto, current_user_id=99)

    data_stmt = mock_db.execute.call_args_list[1].args[0]
    compiled_data = str(
        data_stmt.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    ).lower()
    # Not a favorites-filtered page, so no EXISTS narrowing the result set...
    assert "media_item_favorites" not in compiled_data

    # ...but the hydration round trip still happens, still scoped to the caller.
    assert mock_db.execute.call_count == 3
    favorite_stmt = mock_db.execute.call_args_list[2].args[0]
    compiled_favorites = str(
        favorite_stmt.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    ).lower()
    assert "media_item_favorites.user_id = 99" in compiled_favorites

    assert [item.is_favorite for item in res.data] == [True, False, False]


@pytest.mark.anyio
async def test_query_without_current_user_id_skips_favorite_lookup(mock_db):
    """No requesting user means no favorites work at all.

    Two things are proved here, and both are intentional behaviour rather than
    bugs: the `favorites_only` filter is skipped outright (the page comes back
    unfiltered, because there is no user to scope it to), and the hydration
    round trip does not happen, so `is_favorite` stays false rather than
    leaking some other user's state.
    """
    repo = UnifiedGalleryRepository(db=mock_db)

    mock_count_result = MagicMock()
    mock_count_result.scalar_one.return_value = 1

    mock_data_result = MagicMock()
    mock_data_result.scalars.return_value.all.return_value = [
        MockItem(
            id=42,
            workspace_id=10,
            user_id=1,
            created_at=datetime.datetime.now(),
            item_type="media_item",
            status="completed",
            gcs_uris=["gs://b/42"],
            thumbnail_uris=[],
            deleted_at=None,
            metadata_={"mime_type": "image/png"},
        )
    ]
    mock_db.execute.side_effect = [mock_count_result, mock_data_result]

    search_dto = GallerySearchDto(workspace_id=10, limit=10, offset=0)
    search_dto.favorites_only = True

    res = await repo.query(search_dto)

    data_stmt = mock_db.execute.call_args_list[1].args[0]
    compiled_data = str(
        data_stmt.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    ).lower()
    assert "media_item_favorites" not in compiled_data

    assert mock_db.execute.call_count == 2
    assert res.data[0].is_favorite is False


@pytest.mark.anyio
async def test_query_mime_type_wildcard(mock_db):
    repo = UnifiedGalleryRepository(db=mock_db)

    mock_count_result = MagicMock()
    mock_count_result.scalar_one.return_value = 2
    mock_data_result = MagicMock()
    mock_data_result.scalars.return_value.all.return_value = []
    mock_db.execute.side_effect = [mock_count_result, mock_data_result]

    search_dto = GallerySearchDto(
        mime_type="image/*",
        limit=10,
        offset=0,
    )

    await repo.query(search_dto)
    assert mock_db.execute.call_count == 2


@pytest.mark.anyio
async def test_query_tags_and_deleted(mock_db):
    repo = UnifiedGalleryRepository(db=mock_db)

    mock_count_result = MagicMock()
    mock_count_result.scalar_one.return_value = 1
    mock_data_result = MagicMock()
    mock_item = MockItem(
        id=2,
        workspace_id=10,
        user_id=1,
        created_at=datetime.datetime.now(),
        item_type="source_asset",
        status="completed",
        gcs_uris=["gs://b/2"],
        thumbnail_uris=[],
        deleted_at=datetime.datetime.now(),
        metadata_={
            "mime_type": "image/png",
            "tags": [{"name": "tag1", "workspace_id": 10}],
        },
    )
    mock_data_result.scalars.return_value.all.return_value = [mock_item]
    mock_db.execute.side_effect = [mock_count_result, mock_data_result]

    search_dto = GallerySearchDto(
        workspace_id=10,
        include_deleted=True,
        tags=["tag1"],
        limit=10,
        offset=0,
    )

    res = await repo.query(search_dto)
    assert res.count == 1
    assert len(res.data) == 1
    assert mock_db.execute.call_count == 2


@pytest.mark.anyio
async def test_query_include_external(mock_db):
    repo = UnifiedGalleryRepository(db=mock_db)

    mock_count_result = MagicMock()
    mock_count_result.scalar_one.return_value = 1
    mock_data_result = MagicMock()
    mock_item = MockItem(
        id=3,
        workspace_id=10,
        user_id=1,
        created_at=datetime.datetime.now(),
        item_type="source_asset",
        status="completed",
        gcs_uris=[],
        thumbnail_uris=[],
        deleted_at=None,
        metadata_={
            "mime_type": "video/mp4",
            "external_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        },
    )
    mock_data_result.scalars.return_value.all.return_value = [mock_item]
    mock_db.execute.side_effect = [mock_count_result, mock_data_result]

    search_dto = GallerySearchDto(
        workspace_id=10,
        include_external=True,
        limit=10,
        offset=0,
    )

    res = await repo.query(search_dto)
    assert res.count == 1
    assert len(res.data) == 1
    assert mock_db.execute.call_count == 2


@pytest.mark.anyio
async def test_list_folder_loop_items_is_scoped_and_ordered(mock_db):
    repo = UnifiedGalleryRepository(db=mock_db)
    count_result = MagicMock()
    count_result.scalar_one.return_value = 250
    rows_result = MagicMock()
    rows_result.__iter__.return_value = iter(
        [("media_item", 3), ("source_asset", 4)]
    )
    mock_db.execute.side_effect = [count_result, rows_result]

    rows, total = await repo.list_folder_loop_items(
        workspace_id=10, folder_id=5, mime_type_prefix="video", limit=100
    )

    assert (rows, total) == ([("media_item", 3), ("source_asset", 4)], 250)
    sqls = [
        str(call.args[0].compile(compile_kwargs={"literal_binds": True}))
        for call in mock_db.execute.await_args_list
    ]
    for sql in sqls:
        assert "workspace_id = 10" in sql
        assert "folder_id = 5" in sql
        assert "'media_item'" in sql and "'completed'" in sql
        assert "'source_asset'" in sql
        assert "deleted_at IS NULL" in sql
        assert "'video/%'" in sql
        assert "external_url" in sql
    assert "created_at ASC" in sqls[1]
    assert "LIMIT 100" in sqls[1]
    assert "is_latest_revision" in sqls[0]
    assert "is_latest_revision" in sqls[1]


def _compiled_sql(statement) -> str:
    return str(statement.compile(compile_kwargs={"literal_binds": True}))


@pytest.mark.anyio
async def test_filter_linked_loop_items_is_one_scoped_query(mock_db):
    repo = UnifiedGalleryRepository(db=mock_db)
    result = MagicMock()
    result.__iter__.return_value = iter(
        [("media_item", 3), ("source_asset", 4)]
    )
    mock_db.execute.return_value = result

    found = await repo.filter_linked_loop_items(
        workspace_id=10,
        media_item_ids=[3, 9, 3],
        source_asset_ids=[4],
        mime_type_prefix="audio",
    )

    assert found == {("media_item", 3), ("source_asset", 4)}
    mock_db.execute.assert_awaited_once()
    sql = _compiled_sql(mock_db.execute.await_args.args[0])
    assert "workspace_id = 10" in sql
    assert "deleted_at IS NULL" in sql
    assert "'audio/%'" in sql
    assert "external_url" in sql
    assert "'completed'" in sql
    assert "IN (3, 9)" in sql
    assert "IN (4)" in sql
    assert "folder_id" not in sql
    # Pinned workflow links must stay resolvable across newer takes
    assert "is_latest_revision" not in sql


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("media_item_ids", "source_asset_ids", "expected_filter"),
    [
        (
            [5],
            [],
            "item_type = 'media_item' AND unified_gallery_view.id IN (5)",
        ),
        (
            [],
            [6],
            "item_type = 'source_asset' AND unified_gallery_view.id IN (6)",
        ),
    ],
    ids=["media-items-only", "source-assets-only"],
)
async def test_filter_linked_loop_items_filters_only_given_kinds(
    mock_db, media_item_ids, source_asset_ids, expected_filter
):
    repo = UnifiedGalleryRepository(db=mock_db)
    result = MagicMock()
    result.__iter__.return_value = iter([])
    mock_db.execute.return_value = result

    found = await repo.filter_linked_loop_items(
        workspace_id=10,
        media_item_ids=media_item_ids,
        source_asset_ids=source_asset_ids,
        mime_type_prefix="image",
    )

    assert found == set()
    sql = _compiled_sql(mock_db.execute.await_args.args[0])
    assert expected_filter in sql
    assert sql.count(" IN (") == 1


@pytest.mark.anyio
async def test_filter_linked_loop_items_without_ids_skips_query(mock_db):
    repo = UnifiedGalleryRepository(db=mock_db)

    found = await repo.filter_linked_loop_items(
        workspace_id=10,
        media_item_ids=[],
        source_asset_ids=[],
        mime_type_prefix="image",
    )

    assert found == set()
    mock_db.execute.assert_not_awaited()


@pytest.mark.anyio
async def test_lookup_linked_loop_item_workspaces_maps_and_skips_empty(mock_db):
    repo = UnifiedGalleryRepository(db=mock_db)
    assert (
        await repo.lookup_linked_loop_item_workspaces(
            media_item_ids=[],
            source_asset_ids=[],
            mime_type_prefix="image",
        )
        == {}
    )
    mock_db.execute.assert_not_awaited()

    result = MagicMock()
    result.__iter__.return_value = iter(
        [
            ("media_item", 3, 20),
            ("source_asset", 4, 30),
            ("media_item", 5, None),
        ]
    )
    mock_db.execute.return_value = result

    ws_map = await repo.lookup_linked_loop_item_workspaces(
        media_item_ids=[3, 5],
        source_asset_ids=[4],
        mime_type_prefix="image",
    )

    assert ws_map == {("media_item", 3): 20, ("source_asset", 4): 30}
    sql = _compiled_sql(mock_db.execute.await_args.args[0])
    assert "workspace_id =" not in sql
    assert "deleted_at IS NULL" in sql
    # Pinned item workspace resolution includes superseded takes
    assert "is_latest_revision" not in sql


@pytest.mark.anyio
async def test_query_contradictory_filters_prune_both_branches(mock_db):
    repo = UnifiedGalleryRepository(db=mock_db)

    empty = await repo.query(
        GallerySearchDto(
            workspace_id=10,
            item_type="source_asset",
            model=GenerationModelEnum.IMAGEN_3_001,
            limit=10,
            offset=0,
        )
    )
    assert empty.count == 0
    assert empty.total_pages == 0
    assert empty.data == []
    mock_db.execute.assert_not_awaited()


@pytest.mark.anyio
async def test_query_short_circuits_stage2_when_empty(mock_db):
    repo = UnifiedGalleryRepository(db=mock_db)

    zero_count = MagicMock()
    zero_count.scalar_one.return_value = 0
    mock_db.execute.return_value = zero_count

    res_empty = await repo.query(
        GallerySearchDto(workspace_id=10, limit=10, offset=0)
    )
    assert res_empty.count == 0
    assert res_empty.total_pages == 0
    assert res_empty.data == []
    assert mock_db.execute.await_count == 1

    mock_db.reset_mock()
    past_end = MagicMock()
    past_end.scalar_one.return_value = 5
    mock_db.execute.return_value = past_end

    res_oob = await repo.query(
        GallerySearchDto(workspace_id=10, limit=10, offset=10)
    )
    assert res_oob.count == 5
    assert res_oob.total_pages == 1
    assert res_oob.data == []
    assert mock_db.execute.await_count == 1
