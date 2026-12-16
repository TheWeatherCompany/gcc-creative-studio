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
"""Tests for the identity provider's failure classification.

The guard answers an unavailable provider with a 503 and a rejected token
with a 401, and the frontend signs the user in again on a 401. Misfiling a
JWKS outage as a bad token is a login loop; misfiling a bad token as an
outage strands a user with a stale token. These drive real tokens through
the real verifier against a local JWKS server, so PyJWT's own fetch and
error wrapping are what get classified.
"""

import json
import time

import pytest

from src.auth import identity_provider
from src.config.config_service import config_service
from src.users.user_model import UserRoleEnum
from tests.auth.conftest import GROUP_ADMIN, GROUP_USER


class TestVerifyClassification:
    """Which failures are the provider's and which are the token's."""

    @pytest.mark.parametrize(
        "behaviour",
        [
            "status_503",
            "refused",
            "drop",
            "reset",
            "truncated",
            "not_json",
            "no_keys",
        ],
    )
    def test_a_key_set_that_cannot_be_fetched_or_read_is_unavailable(
        self, behaviour, jwks_endpoint, mint_token
    ):
        """None of these says anything about the token.

        A 5xx and a refused connection arrive wrapped by PyJWT; a dropped
        or reset connection, a truncated body, an HTML page and an empty key
        set do not, and each would otherwise surface as a 401 or a 500.
        """
        jwks_endpoint.behave(behaviour)

        with pytest.raises(identity_provider.IdentityUnavailable):
            identity_provider.verify(mint_token())

    def test_an_unknown_key_id_is_invalid_not_unavailable(
        self, jwks_endpoint, mint_token
    ):
        """The key set was fetched and does not hold the token's key.

        PyJWT reports this with the same base class as a fetch failure, so
        catching that base class as unavailable would leave a user with a
        stale token on a 503 instead of sending them to sign in again.
        """
        del jwks_endpoint  # Serving the real key set.

        with pytest.raises(identity_provider.InvalidIdentity):
            identity_provider.verify(mint_token(kid="never-published"))

    def test_an_expired_token_is_reported_as_expired(self, mint_token):
        """The guard gives expiry its own 401 detail and log line."""
        now = int(time.time())

        with pytest.raises(identity_provider.IdentityExpired):
            identity_provider.verify(mint_token(iat=now - 7200, exp=now - 3600))


class TestRolesFromClaims:
    """The seam's role contract, which the guard and Phase 2 rely on."""

    def test_roles_are_user_role_enum_members(self):
        """Plain strings compare equal to members, so check the type."""
        roles = identity_provider.roles_from_claims(
            {"groups": [GROUP_USER, GROUP_ADMIN]}
        )

        assert roles == [UserRoleEnum.ADMIN, UserRoleEnum.USER]
        assert all(
            type(role) is UserRoleEnum  # pylint: disable=unidiomatic-typecheck
            for role in roles
        )

    def test_an_unknown_role_name_in_the_map_fails_closed(self):
        """OKTA_GROUP_ROLE_MAP is hand-written JSON in a .tfvars string.

        Dropping a misspelt role would quietly grant whatever else the
        user's groups confer; raising keeps the typo visible.
        """
        config_service.OKTA_GROUP_ROLE_MAP_STR = json.dumps(
            {GROUP_USER: "user", GROUP_ADMIN: "admn"}
        )

        with pytest.raises(ValueError):
            identity_provider.roles_from_claims(
                {"groups": [GROUP_USER, GROUP_ADMIN]}
            )
