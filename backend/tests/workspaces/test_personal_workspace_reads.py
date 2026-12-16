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
"""Reads of the personal workspaces that upstream's migration writes.

Upstream's migration adds one `scope = 'personal'` workspace per user with the
owner as the only member. The image serving during that window, or after a
rollback over the migrated database, has to read those rows and must not show
one user's workspace to another. These tests run the real service, guard and
repository against SQLite; the Postgres-only `users.roles` array is left NULL.
"""

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.users.user_model import UserModel, UserRoleEnum
from src.workspaces.repository.workspace_repository import WorkspaceRepository
from src.workspaces.schema.workspace_model import WorkspaceScopeEnum
from src.workspaces.workspace_auth_guard import WorkspaceAuth
from src.workspaces.workspace_service import WorkspaceService

ALICE, BOB, ADMIN = 1, 2, 3
PUBLIC_WS, ALICE_PERSONAL, BOB_PERSONAL, SHARED_WS = 10, 11, 12, 13

_DDL = [
    """CREATE TABLE users (
        id INTEGER PRIMARY KEY, email VARCHAR NOT NULL, roles VARCHAR,
        name VARCHAR, picture VARCHAR,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, deleted_at TIMESTAMP, deleted_by INTEGER)""",
    """CREATE TABLE workspaces (
        id INTEGER PRIMARY KEY, name VARCHAR NOT NULL,
        owner_id INTEGER NOT NULL, scope VARCHAR,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""",
    """CREATE TABLE workspace_members (
        workspace_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
        role VARCHAR, PRIMARY KEY (workspace_id, user_id))""",
]

_USERS = [
    (ALICE, "alice@example.com"),
    (BOB, "bob@example.com"),
    (ADMIN, "admin@example.com"),
]
# (id, name, owner, scope). The personal rows are shaped like the migration's:
# scope 'personal' with the owner's membership only.
_WORKSPACES = [
    (PUBLIC_WS, "Public", ADMIN, "public"),
    (ALICE_PERSONAL, "My Workspace", ALICE, "personal"),
    (BOB_PERSONAL, "My Workspace", BOB, "personal"),
    (SHARED_WS, "Shared", ALICE, "private"),
]
_MEMBERS = [
    (ALICE_PERSONAL, ALICE, "owner"),
    (BOB_PERSONAL, BOB, "owner"),
    (SHARED_WS, ALICE, "owner"),
    (SHARED_WS, BOB, "viewer"),
]


@pytest_asyncio.fixture(name="repo")
async def fixture_repo(tmp_path):
    """A real WorkspaceRepository over a seeded SQLite database."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/ws.db")
    async with engine.begin() as conn:
        for statement in _DDL:
            await conn.execute(text(statement))
        for user_id, email in _USERS:
            await conn.execute(
                text("INSERT INTO users (id, email) VALUES (:i, :e)"),
                {"i": user_id, "e": email},
            )
        for ws_id, name, owner, scope in _WORKSPACES:
            await conn.execute(
                text(
                    "INSERT INTO workspaces (id, name, owner_id, scope)"
                    " VALUES (:i, :n, :o, :s)"
                ),
                {"i": ws_id, "n": name, "o": owner, "s": scope},
            )
        for ws_id, user_id, role in _MEMBERS:
            await conn.execute(
                text(
                    "INSERT INTO workspace_members (workspace_id, user_id,"
                    " role) VALUES (:w, :u, :r)"
                ),
                {"w": ws_id, "u": user_id, "r": role},
            )
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    async with sessionmaker() as session:
        yield WorkspaceRepository(db=session)
    await engine.dispose()


def _user(user_id, role=UserRoleEnum.USER):
    return UserModel(
        id=user_id,
        email=f"user{user_id}@example.com",
        name="U",
        roles=[role],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "viewer, expected, hidden",
    [
        (
            _user(ALICE),
            {PUBLIC_WS, ALICE_PERSONAL, SHARED_WS},
            {BOB_PERSONAL},
        ),
        (
            _user(BOB),
            {PUBLIC_WS, BOB_PERSONAL, SHARED_WS},
            {ALICE_PERSONAL},
        ),
        # No admin-sees-everything path: an admin lists the same way. Upstream
        # also creates the listing user's own personal workspace, so the admin
        # gets a new row that is checked below rather than a fixed id.
        (
            _user(ADMIN, UserRoleEnum.ADMIN),
            {PUBLIC_WS},
            {ALICE_PERSONAL, BOB_PERSONAL},
        ),
    ],
    ids=["owner sees own", "other user sees own", "admin"],
)
async def test_listing_returns_personal_rows_only_to_their_owner(
    repo, viewer, expected, hidden
):
    """A personal workspace lists for its owner and for nobody else."""
    service = WorkspaceService(
        workspace_repo=repo, user_repo=None, email_service=None
    )

    listed = await service.list_workspaces_for_user(viewer)

    ids = {w.id for w in listed}
    assert expected <= ids
    assert not hidden & ids
    personal = [w for w in listed if w.scope == WorkspaceScopeEnum.PERSONAL]
    assert all(w.owner_id == viewer.id for w in personal)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "viewer, allowed",
    [
        (_user(ALICE), True),
        (_user(BOB), False),
        # An admin is not a member of another user's personal workspace.
        (_user(ADMIN, UserRoleEnum.ADMIN), False),
    ],
    ids=["owner", "other user", "admin"],
)
async def test_loading_a_personal_workspace_by_id(repo, viewer, allowed):
    """The guard that every workspace-scoped endpoint loads through reads a
    personal row and still refuses a user who is not a member."""
    guard = WorkspaceAuth(workspace_repo=repo)

    if not allowed:
        with pytest.raises(HTTPException) as denied:
            await guard.authorize(ALICE_PERSONAL, viewer)
        assert denied.value.status_code == 403
        return

    workspace = await guard.authorize(ALICE_PERSONAL, viewer)

    assert workspace.id == ALICE_PERSONAL
    assert workspace.scope == WorkspaceScopeEnum.PERSONAL
