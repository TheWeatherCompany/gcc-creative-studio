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
"""PostgreSQL contract tests for sign-in provisioning.

These go through the real app, guard, service and repository against a
migrated database, so the case-insensitive email match is the SQL one, not a
fake's. Only the Okta signature check is replaced by fixed claims.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select, update

from src.common import (
    events as _events,
)  # noqa: F401  # registers soft-delete hook
from src.config.config_service import config_service
from src.database import get_db
from main import app
from src.users.repository.user_repository import UserRepository
from src.users.user_model import User
from src.users.user_service import DISABLED_ACCOUNT_DETAIL
from src.workspaces.workspace_service import WorkspaceService
from tests.postgres_harness import (
    drop_throwaway_db,
    make_nullpool_session_factory,
    recreate_throwaway_db,
    run_alembic_upgrade,
)

GROUP_USER = "Test Group User"
GROUP_ADMIN = "Test Group Admin"


def _sign_in(client: TestClient, email: str, groups: list[str]):
    """GET /api/users/me as the Okta identity `email` in `groups`."""
    claims = {"email": email, "name": "Okta Name", "groups": groups}
    with (
        patch.object(config_service, "ENABLE_AGENTS", False),
        patch.object(
            config_service,
            "OKTA_GROUP_ROLE_MAP_STR",
            json.dumps({GROUP_USER: "user", GROUP_ADMIN: "admin"}),
        ),
        patch(
            "src.auth.auth_guard.identity_provider.verify",
            return_value=claims,
        ),
    ):
        return client.get(
            "/api/users/me",
            headers={"Authorization": "Bearer okta-token"},
        )


@pytest.fixture(name="database")
async def fixture_database():
    """A migrated throwaway database and the app wired to it."""
    db_name = f"test_sign_in_{uuid.uuid4().hex[:10]}"
    await recreate_throwaway_db(db_name)
    engine = None
    try:
        run_alembic_upgrade(db_name, "head")
        engine, session_factory = make_nullpool_session_factory(db_name)

        async def _override_get_db():
            async with session_factory() as session:
                yield session

        app.dependency_overrides[get_db] = _override_get_db
        yield session_factory
    finally:
        app.dependency_overrides.pop(get_db, None)
        if engine is not None:
            await engine.dispose()
        await drop_throwaway_db(db_name)


async def _rows_for(session_factory, email: str) -> list[User]:
    async with session_factory() as session:
        result = await session.execute(
            select(User)
            .where(func.lower(User.email) == email.lower())
            .execution_options(include_deleted=True)
        )
        return list(result.scalars().all())


@pytest.mark.anyio
@pytest.mark.parametrize(
    "stored_email",
    ["deleted.user@example.com", "Deleted.User@Example.COM"],
    ids=["same-case", "stored-in-other-case"],
)
async def test_soft_deleted_user_gets_403_until_sql_clears_it(
    database, stored_email
):
    """A soft-deleted row is a 403 with the disabled-account detail.

    Not a 500 from the unique index, and not a fresh account, even when the
    stored address differs in case from Okta's. deleted_at is set and
    cleared by SQL only, so that is how the test does it too.
    """
    async with database() as session:
        session.add(
            User(email=stored_email, name="Deleted User", roles=["user"])
        )
        await session.commit()
        await session.execute(
            update(User)
            .where(User.email == stored_email)
            .values(deleted_at=func.now())
            .execution_options(include_deleted=True)
        )
        await session.commit()

    client = TestClient(app)
    response = _sign_in(client, "deleted.user@example.com", [GROUP_USER])

    assert response.status_code == 403, response.text
    assert response.json()["detail"] == DISABLED_ACCOUNT_DETAIL
    assert len(await _rows_for(database, stored_email)) == 1

    async with database() as session:
        await session.execute(
            update(User)
            .where(User.email == stored_email)
            .values(deleted_at=None)
            .execution_options(include_deleted=True)
        )
        await session.commit()

    restored = _sign_in(client, "deleted.user@example.com", [GROUP_USER])
    assert restored.status_code == 200, restored.text
    assert restored.json()["email"] == stored_email


@pytest.mark.anyio
async def test_invited_user_signs_in_once_to_one_row_with_okta_roles(
    database,
):
    """Upstream's invite provisioning writes a nameless "user" placeholder.

    Its owner's first sign-in, with Okta spelling the address differently,
    must fill that row in with the Okta-derived roles, not add a second.
    """
    async with database() as session:
        workspaces = WorkspaceService(
            workspace_repo=MagicMock(),
            user_repo=UserRepository(db=session),
            email_service=MagicMock(),
        )
        # pylint: disable-next=protected-access
        placeholder = await workspaces._get_or_provision_invited_user(
            "invited.colleague@example.com"
        )
        await session.commit()

    response = _sign_in(
        TestClient(app), "Invited.Colleague@Example.com", [GROUP_ADMIN]
    )

    assert response.status_code == 200, response.text
    rows = await _rows_for(database, "invited.colleague@example.com")
    assert [row.id for row in rows] == [placeholder.id]
    assert rows[0].roles == ["admin"]
    assert rows[0].name == "Okta Name"
