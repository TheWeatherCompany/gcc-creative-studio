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

"""Runs the OLD release's database code against whatever schema it is given.

Used by old_code_on_new_schema.sh, with the old checkout's `backend/` on
PYTHONPATH and its virtualenv, after each migration checkpoint. The old suite
mocks the database, so this is the part of the check that actually talks SQL.
Every check prints PASS or FAIL; the exit status is 1 if any failed.

Checks, all against the live database named by the DB_* environment:

1. columns:  every column the old ORM maps, on every mapped table and view, can
             be selected.
2. read:     rows are read through the old ORM and validated by the old
             pydantic models, the way the old repositories do, so an enum value
             the old code does not know about fails here.
3. write:    the old ORM inserts a row into each table it writes, inside a
             transaction that is rolled back. A column a migration added NOT
             NULL without a default fails here.
4. startup:  the old image's own `run_pending_migrations`, the code a restarted
             old instance runs, returns instead of refusing to start.

Not covered: anything the old code does through raw SQL strings it builds at
request time; the suite does not reach those either.
"""

import argparse
import asyncio
import sys
import traceback

from sqlalchemy import select, text

from src.common.schema.media_item_model import MediaItem, MediaItemModel
from src.database import Base, async_session_local, engine
from src.favorites.schema.favorite_model import MediaItemFavorite
from src.folders.schema.folder_model import Folder, FolderModel
from src.source_assets.schema.source_asset_model import (
    SourceAsset,
    SourceAssetModel,
)
from src.users.user_model import User, UserModel
from src.workflows.schema.workflow_model import (
    Workflow,
    WorkflowModel,
    WorkflowRunModel,
)
from src.workflows.schema.workflow_run_model import WorkflowRun
from src.workspaces.schema.workspace_model import Workspace, WorkspaceModel

# The other mapped classes, imported so their tables are in Base.metadata.
from src.brand_guidelines.schema import brand_guideline_model  # noqa: F401
from src.common.schema import unified_gallery_view  # noqa: F401
from src.media_templates.schema import media_template_model  # noqa: F401
from src.tags.schema import tags_model  # noqa: F401

# ORM class and the pydantic model the old repositories validate it into.
READ_PAIRS = [
    (User, UserModel),
    (Workspace, WorkspaceModel),
    (Folder, FolderModel),
    (SourceAsset, SourceAssetModel),
    (MediaItem, MediaItemModel),
    (Workflow, WorkflowModel),
    (WorkflowRun, WorkflowRunModel),
]

FAILURES: list[str] = []


def report(name: str, error: BaseException | None) -> None:
    if error is None:
        print(f"PASS  {name}")
        return
    FAILURES.append(name)
    print(f"FAIL  {name}: {type(error).__name__}: {str(error).splitlines()[0]}")
    traceback.print_exception(error, limit=3, file=sys.stdout)


async def check_columns() -> None:
    """Every mapped column of every mapped table or view is selectable."""
    for table in Base.metadata.sorted_tables:
        name = f"columns: {table.name}"
        try:
            async with engine.connect() as conn:
                await conn.execute(select(*table.c).limit(1))
            report(name, None)
        except Exception as error:  # pylint: disable=broad-except
            report(name, error)


async def check_reads() -> None:
    """Old ORM rows validate into the old pydantic models."""
    for orm_class, schema in READ_PAIRS:
        name = f"read: {orm_class.__name__} -> {schema.__name__}"
        try:
            async with async_session_local() as session:
                rows = (
                    (await session.execute(select(orm_class))).scalars().all()
                )
                for row in rows:
                    schema.model_validate(row)
            report(name + f" ({len(rows)} rows)", None)
        except Exception as error:  # pylint: disable=broad-except
            report(name, error)


async def check_writes() -> None:
    """The old ORM can still insert, and the insert is rolled back."""
    name = "write: user, workspace, folder, source asset, media item, favorite, workflow run"
    try:
        async with async_session_local() as session:
            user = User(
                email="probe@example.com",
                roles=["user"],
                name="Probe",
                picture="https://example.com/p.png",
            )
            session.add(user)
            await session.flush()
            workspace = Workspace(
                name="probe", owner_id=user.id, scope="private"
            )
            session.add(workspace)
            await session.flush()
            folder = Folder(
                workspace_id=workspace.id,
                user_id=user.id,
                user_email=user.email,
                name="probe",
            )
            session.add(folder)
            await session.flush()
            asset = SourceAsset(
                workspace_id=workspace.id,
                user_id=user.id,
                gcs_uri="gs://b/probe.png",
                original_filename="probe.png",
                mime_type="image/png",
                aspect_ratio="1:1",
                file_hash="probe",
                scope="private",
                asset_type="generic_image",
                folder_id=folder.id,
            )
            media = MediaItem(
                workspace_id=workspace.id,
                user_email=user.email,
                user_id=user.id,
                mime_type="image/png",
                model="gemini-nano-banana-3",
                aspect_ratio="1:1",
                status="processing",
                gcs_uris=[],
                thumbnail_uris=[],
                folder_id=folder.id,
            )
            session.add_all([asset, media])
            await session.flush()
            session.add(
                MediaItemFavorite(user_id=user.id, media_item_id=media.id)
            )
            workflow = Workflow(
                id="probe-wf", user_id=user.id, name="probe", steps=[]
            )
            session.add(workflow)
            await session.flush()
            session.add(
                WorkflowRun(
                    id="probe-run",
                    workflow_id=workflow.id,
                    user_id=user.id,
                    workspace_id=workspace.id,
                    status="running",
                    workflow_snapshot={},
                )
            )
            await session.flush()
            await session.rollback()
        report(name, None)
    except Exception as error:  # pylint: disable=broad-except
        report(name, error)


async def check_startup() -> None:
    """The old image's startup path serves instead of refusing."""
    # Imported here so the module-level engine above is not affected.
    from src.database_migrations import (  # pylint: disable=import-outside-toplevel
        get_schema_state,
        get_code_head,
        load_script_directory,
        run_pending_migrations,
    )

    name = "startup: run_pending_migrations returns"
    try:
        async with engine.connect() as conn:
            before = (
                (
                    await conn.execute(
                        text("SELECT version_num FROM alembic_version")
                    )
                )
                .scalars()
                .all()
            )
        script = load_script_directory()
        state, label = await get_schema_state(script, get_code_head(script))
        await run_pending_migrations()
        async with engine.connect() as conn:
            after = (
                (
                    await conn.execute(
                        text("SELECT version_num FROM alembic_version")
                    )
                )
                .scalars()
                .all()
            )
        if sorted(before) != sorted(after):
            raise AssertionError(
                f"old startup changed alembic_version {sorted(before)} -> {sorted(after)}"
            )
        report(name + f" ({state.value}, database at {label})", None)
    except BaseException as error:  # pylint: disable=broad-except
        report(name, error)


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--label", default="", help="Printed before the checks."
    )
    args = parser.parse_args()
    if args.label:
        print(f"--- old code probe: {args.label}")
    await check_columns()
    await check_reads()
    await check_writes()
    await check_startup()
    await engine.dispose()
    if FAILURES:
        print(f"{len(FAILURES)} check(s) failed")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
