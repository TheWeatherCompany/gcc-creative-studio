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
"""Tests for User Service."""


import datetime
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from src.users.user_model import UserModel, UserRoleEnum
from src.users.user_service import DISABLED_ACCOUNT_DETAIL, UserService


@pytest.fixture(name="mock_user_repo")
def fixture_mock_user_repo():
    """Provides a mocked UserRepository."""
    # We mock the UserRepository class itself to avoid DB dependency
    repo = AsyncMock()
    return repo


@pytest.fixture(name="user_service")
def fixture_user_service(mock_user_repo):
    """Provides a UserService with a mocked repository."""
    return UserService(user_repo=mock_user_repo)


class TestCreateUserIfNotExists:
    """Tests for UserService.create_user_if_not_exists.

    Roles arrive from the Okta groups claim and are authoritative, so they
    are written on create and reconciled on every later sign-in.
    """

    @pytest.mark.anyio
    async def test_creates_user_with_roles_from_the_token(
        self, user_service, mock_user_repo, mock_user
    ):
        mock_user_repo.get_by_email.return_value = None
        mock_user_repo.create.return_value = mock_user

        result = await user_service.create_user_if_not_exists(
            email="New@Example.com",
            name="New User",
            picture="http://pic.jpg",
            roles=["admin", "user"],
        )

        assert result == mock_user
        mock_user_repo.get_by_email.assert_called_once_with(
            "new@example.com", include_deleted=True
        )
        created = mock_user_repo.create.call_args[0][0]
        assert created["email"] == "new@example.com"
        assert created["name"] == "New User"
        assert created["roles"] == ["admin", "user"]

    @pytest.mark.anyio
    @pytest.mark.parametrize(
        ("email", "raw_name", "expected_name"),
        [
            ("colleague@example.com", None, "colleague"),
            ("colleague@example.com", "   ", "colleague"),
            ("colleague@example.com", "A", "colleague"),
            ("a@example.com", None, "User"),
        ],
    )
    async def test_new_user_missing_or_short_name_uses_fallback(
        self,
        user_service,
        mock_user_repo,
        mock_user,
        email,
        raw_name,
        expected_name,
    ):
        """UserCreateDto requires two characters, so an empty Okta
        displayName would otherwise 500 on the user's first request."""
        mock_user_repo.get_by_email.return_value = None
        mock_user_repo.create.return_value = mock_user

        await user_service.create_user_if_not_exists(
            email=email,
            name=raw_name,
            picture="",
            roles=["user"],
        )

        assert mock_user_repo.create.call_args[0][0]["name"] == expected_name

    @pytest.mark.anyio
    async def test_roles_from_the_token_are_stored_as_plain_strings(
        self, user_service, mock_user_repo, mock_user
    ):
        """The guard passes UserRoleEnum members.

        str() of a member is "UserRoleEnum.ADMIN", so the text[] column has
        to receive the values.
        """
        mock_user_repo.get_by_email.return_value = None
        mock_user_repo.create.return_value = mock_user

        await user_service.create_user_if_not_exists(
            email="new@example.com",
            name="New User",
            picture="",
            roles=[UserRoleEnum.ADMIN, UserRoleEnum.USER],
        )

        stored = mock_user_repo.create.call_args[0][0]["roles"]
        assert stored == ["admin", "user"]
        # isinstance would pass: a str-mixin enum member is a str.
        assert all(
            type(role) is str  # pylint: disable=unidiomatic-typecheck
            for role in stored
        )

    @pytest.mark.anyio
    async def test_no_write_when_nothing_changed(
        self, user_service, mock_user_repo, mock_user
    ):
        """This runs on every authenticated request.

        A naive reconcile would issue an UPDATE per API call, so the
        no-op path must not touch the database at all. Role order and
        duplicates in the claim do not count as a change either.
        """
        mock_user.roles = [UserRoleEnum.ADMIN, UserRoleEnum.USER]
        mock_user_repo.get_by_email.return_value = mock_user

        result = await user_service.create_user_if_not_exists(
            email="user@example.com",
            name="Regular User",
            picture="http://example.com/user.jpg",
            roles=["user", "admin"],
        )

        assert result == mock_user
        mock_user_repo.create.assert_not_called()
        mock_user_repo.update.assert_not_called()

    @pytest.mark.anyio
    @pytest.mark.parametrize(
        ("stored_roles", "token_roles"),
        [
            ([UserRoleEnum.USER], ["admin", "user"]),
            ([UserRoleEnum.ADMIN], ["user"]),
        ],
        ids=["promoted", "demoted"],
    )
    async def test_roles_follow_the_groups_claim(
        self,
        user_service,
        mock_user_repo,
        mock_user,
        stored_roles,
        token_roles,
    ):
        """Removal from an Okta group has to take effect, not just addition."""
        mock_user.roles = stored_roles
        mock_user_repo.get_by_email.return_value = mock_user
        mock_user_repo.update.return_value = mock_user

        await user_service.create_user_if_not_exists(
            email="user@example.com",
            name="Regular User",
            picture="http://example.com/user.jpg",
            roles=token_roles,
        )

        mock_user_repo.update.assert_called_once_with(1, {"roles": token_roles})

    @pytest.mark.anyio
    async def test_updates_a_changed_name_and_picture(
        self, user_service, mock_user_repo, mock_user
    ):
        mock_user_repo.get_by_email.return_value = mock_user
        mock_user_repo.update.return_value = mock_user

        await user_service.create_user_if_not_exists(
            email="user@example.com",
            name="Renamed User",
            picture="http://example.com/new.jpg",
            roles=["user"],
        )

        mock_user_repo.update.assert_called_once_with(
            1,
            {"name": "Renamed User", "picture": "http://example.com/new.jpg"},
        )

    @pytest.mark.anyio
    @pytest.mark.parametrize("empty_name", ["", "   ", None])
    async def test_empty_claims_do_not_blank_a_stored_name_or_picture(
        self, user_service, mock_user_repo, mock_user, empty_name
    ):
        mock_user_repo.get_by_email.return_value = mock_user

        await user_service.create_user_if_not_exists(
            email="user@example.com",
            name=empty_name,
            picture="",
            roles=["user"],
        )

        mock_user_repo.update.assert_not_called()

    @pytest.mark.anyio
    @pytest.mark.parametrize("existing_name", ["", "   "])
    async def test_invited_placeholder_gets_okta_roles_and_name_on_first_login(
        self, user_service, mock_user_repo, existing_name
    ):
        """A workspace invite provisions a nameless row with the default role.

        Its owner's first sign-in must fill the row in place, roles included,
        rather than create a second one.
        """
        placeholder = UserModel(
            id=99,
            email="invited@example.com",
            roles=[UserRoleEnum.USER],
            name=existing_name,
            picture="",
        )
        hydrated = placeholder.model_copy(
            update={"name": "Invited Colleague", "roles": ["admin"]}
        )
        mock_user_repo.get_by_email.return_value = placeholder
        mock_user_repo.update.return_value = hydrated

        result = await user_service.create_user_if_not_exists(
            email="Invited@Example.com",
            name="Invited Colleague",
            picture="",
            roles=["admin"],
        )

        assert result == hydrated
        mock_user_repo.update.assert_awaited_once_with(
            99, {"roles": ["admin"], "name": "Invited Colleague"}
        )
        mock_user_repo.create.assert_not_called()

    @pytest.mark.anyio
    async def test_a_soft_deleted_user_is_refused_without_a_create(
        self, user_service, mock_user_repo, mock_user
    ):
        """The soft-delete filter hides the row from an ordinary lookup.

        The create that followed hit the unique index on users.email and
        surfaced as a 500. The fake honours include_deleted the way the real
        repository does, so dropping it from the lookup fails here too.
        """
        deleted = mock_user.model_copy(
            update={"deleted_at": datetime.datetime.now(datetime.UTC)}
        )

        async def get_by_email(email, include_deleted=False):
            found = email == deleted.email
            return deleted if found and include_deleted else None

        mock_user_repo.get_by_email.side_effect = get_by_email

        with pytest.raises(HTTPException) as exc_info:
            await user_service.create_user_if_not_exists(
                email="User@Example.com",
                name="Regular User",
                picture="",
                roles=["user"],
            )

        assert exc_info.value.status_code == 403
        assert exc_info.value.detail == DISABLED_ACCOUNT_DETAIL
        mock_user_repo.create.assert_not_called()
        mock_user_repo.update.assert_not_called()

    @pytest.mark.anyio
    async def test_integrity_error_race_returns_the_reconciled_user(
        self, user_service, mock_user_repo, mock_user, mock_admin
    ):
        """A concurrent first request won the insert; this one syncs it."""
        mock_user_repo.get_by_email.side_effect = [None, mock_user]
        mock_user_repo.create.side_effect = IntegrityError(
            "INSERT", {}, Exception("duplicate key")
        )
        mock_user_repo.update.return_value = mock_admin

        result = await user_service.create_user_if_not_exists(
            email="user@example.com",
            name="Regular User",
            picture="",
            roles=["admin"],
        )

        assert result == mock_admin
        mock_user_repo.db.rollback.assert_awaited_once()
        mock_user_repo.update.assert_awaited_once_with(1, {"roles": ["admin"]})

    @pytest.mark.anyio
    async def test_integrity_error_race_raises_403_for_soft_deleted_user(
        self, user_service, mock_user_repo
    ):
        deleted_user = UserModel(
            id=43,
            email="deleted@example.com",
            roles=[UserRoleEnum.USER],
            name="Deleted User",
            deleted_at=datetime.datetime.now(datetime.UTC),
        )
        mock_user_repo.get_by_email.side_effect = [None, deleted_user]
        mock_user_repo.create.side_effect = IntegrityError(
            "INSERT", {}, Exception("duplicate key")
        )

        with pytest.raises(HTTPException) as exc_info:
            await user_service.create_user_if_not_exists(
                email="deleted@example.com",
                name="Deleted User",
                picture="",
                roles=["user"],
            )

        assert exc_info.value.status_code == 403
        assert exc_info.value.detail == DISABLED_ACCOUNT_DETAIL
        mock_user_repo.db.rollback.assert_awaited_once()
        mock_user_repo.update.assert_not_called()

    @pytest.mark.anyio
    async def test_integrity_error_reraises_when_user_still_missing(
        self, user_service, mock_user_repo
    ):
        mock_user_repo.get_by_email.side_effect = [None, None]
        mock_user_repo.create.side_effect = IntegrityError(
            "INSERT", {}, Exception("other constraint")
        )

        with pytest.raises(IntegrityError):
            await user_service.create_user_if_not_exists(
                email="broken@example.com",
                name="Broken User",
                picture="",
                roles=["user"],
            )

        mock_user_repo.db.rollback.assert_awaited_once()


class TestGetUserById:
    """Tests for UserService.get_user_by_id."""

    @pytest.mark.anyio
    async def test_get_user_found(
        self, user_service, mock_user_repo, mock_user
    ):
        mock_user_repo.get_by_id.return_value = mock_user

        result = await user_service.get_user_by_id(1)

        assert result == mock_user
        mock_user_repo.get_by_id.assert_called_once_with(1)

    @pytest.mark.anyio
    async def test_get_user_not_found(self, user_service, mock_user_repo):
        mock_user_repo.get_by_id.return_value = None

        result = await user_service.get_user_by_id(999)

        assert result is None
        mock_user_repo.get_by_id.assert_called_once_with(999)
