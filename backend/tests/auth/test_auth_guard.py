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

import ast
import json
import logging
import pathlib
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import requests
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from src.auth import identity_provider, okta_verifier
from src.auth.auth_guard import RoleChecker, get_current_user
from src.config.config_service import config_service
from src.users.user_model import UserModel, UserRoleEnum
from src.users.user_service import UserService
from tests.auth.conftest import (
    GROUP_ADMIN,
    GROUP_UNMAPPED,
    GROUP_USER,
    OMIT,
)

GOOGLE_ACCESS_TOKEN = "ya29" + ".fake_access_token_secret"


@pytest.fixture(name="mock_user_service")
def fixture_mock_user_service():
    service = AsyncMock()
    service.create_user_if_not_exists.return_value = UserModel(
        id=1,
        email="test@example.com",
        roles=["user"],
        name="Test User",
    )
    return service


@pytest.fixture(name="mock_request")
def fixture_mock_request():
    """A request with no agent header, as the browser sends."""
    request = MagicMock(spec=Request)
    request.headers = {}
    return request


@pytest.fixture(name="agents_disabled", autouse=True)
def fixture_agents_disabled(monkeypatch):
    """The shipped default; tests that need agents on say so."""
    monkeypatch.setattr(config_service, "ENABLE_AGENTS", False)


@pytest.fixture(name="protected_client")
def fixture_protected_client(mock_user_service):
    """A route behind the real guard, so headers are parsed as in prod."""
    app = FastAPI()
    app.dependency_overrides[UserService] = lambda: mock_user_service

    @app.get("/protected")
    async def protected(user: UserModel = Depends(get_current_user)):
        return {"email": user.email}

    return TestClient(app)


class TestGetCurrentUser:
    """Tests for get_current_user.

    These drive real signed tokens through the real verifier; only the JWKS
    fetch and the user service are stubbed.
    """

    @pytest.mark.anyio
    async def test_valid_token_provisions_user(
        self, mint_token, mock_user_service, mock_request
    ):
        user = await get_current_user(
            request=mock_request,
            token=mint_token(),
            user_service=mock_user_service,
        )

        assert user.email == "test@example.com"
        mock_user_service.create_user_if_not_exists.assert_called_once_with(
            email="test@example.com",
            name="Test User",
            picture="http://example.com/pic.jpg",
            roles=["user"],
        )

    @pytest.mark.anyio
    @pytest.mark.parametrize(
        ("groups", "expected_roles"),
        [
            ([GROUP_ADMIN, GROUP_USER], ["admin", "user"]),
            ([GROUP_USER, GROUP_UNMAPPED], ["user"]),
            ([GROUP_ADMIN], ["admin"]),
        ],
    )
    async def test_roles_come_from_the_groups_claim(
        self,
        mint_token,
        mock_user_service,
        mock_request,
        groups,
        expected_roles,
    ):
        """The token decides the roles; unmapped groups are ignored."""
        await get_current_user(
            request=mock_request,
            token=mint_token(groups=groups),
            user_service=mock_user_service,
        )

        _, kwargs = mock_user_service.create_user_if_not_exists.call_args
        assert kwargs["roles"] == expected_roles

    @pytest.mark.anyio
    @pytest.mark.parametrize("groups", [[GROUP_UNMAPPED], [], OMIT])
    async def test_no_role_conferring_group_returns_403(
        self, mint_token, mock_user_service, mock_request, groups
    ):
        """The backstop that replaces upstream's ALLOWED_* allowlist.

        Reachable by assigning the Okta app to an individual rather than to a
        group. It must not fall through to a default 'user' role.
        """
        with pytest.raises(HTTPException) as exc_info:
            await get_current_user(
                request=mock_request,
                token=mint_token(groups=groups),
                user_service=mock_user_service,
            )

        assert exc_info.value.status_code == 403
        assert "Ask an administrator" in exc_info.value.detail
        assert GROUP_USER in exc_info.value.detail
        mock_user_service.create_user_if_not_exists.assert_not_called()

    @pytest.mark.anyio
    async def test_allowlist_settings_and_hd_are_not_consulted(
        self, mint_token, mock_user_service, mock_request, monkeypatch
    ):
        """Okta assignment is the allowlist, so a set ALLOWED_* changes nothing.

        Okta tokens carry no `hd`, so honouring ALLOWED_ORGS would lock out
        every user the moment someone set it.
        """
        monkeypatch.setattr(
            config_service, "ALLOWED_ORGS_STR", "other-company.com"
        )
        monkeypatch.setattr(
            config_service, "ALLOWED_EMAILS_STR", "someone@else.com"
        )

        user = await get_current_user(
            request=mock_request,
            token=mint_token(hd="some-other-company.com"),
            user_service=mock_user_service,
        )

        assert user.email == "test@example.com"

    @pytest.mark.anyio
    async def test_expired_token_returns_401(
        self, mint_token, mock_user_service, mock_request
    ):
        now = int(time.time())
        token = mint_token(iat=now - 7200, exp=now - 3600)

        with pytest.raises(HTTPException) as exc_info:
            await get_current_user(
                request=mock_request,
                token=token,
                user_service=mock_user_service,
            )

        assert exc_info.value.status_code == 401
        assert exc_info.value.detail == "Authentication token has expired."

    @pytest.mark.anyio
    async def test_unreachable_key_set_returns_503_not_401(
        self, jwks_endpoint, mint_token, mock_user_service, mock_request
    ):
        """The frontend answers a 401 by signing in again.

        A JWKS outage answered with a 401 sends every user round the login
        loop for as long as it lasts. The response must not carry the JWKS
        URL either: this path is reachable without credentials.
        """
        jwks_endpoint.behave("status_503")

        with pytest.raises(HTTPException) as exc_info:
            await get_current_user(
                request=mock_request,
                token=mint_token(),
                user_service=mock_user_service,
            )

        assert exc_info.value.status_code == 503
        assert "127.0.0.1" not in exc_info.value.detail
        mock_user_service.create_user_if_not_exists.assert_not_called()

    @pytest.mark.anyio
    async def test_hanging_key_set_returns_503_within_the_bound(
        self,
        jwks_endpoint,
        mint_token,
        mock_user_service,
        mock_request,
        monkeypatch,
    ):
        """A JWKS endpoint that accepts and never answers must not pin the
        request for PyJWT's 30-second default.

        The server holds the connection for 5 seconds, so a fetch without
        the bound takes at least that long; with it, well under.
        """
        monkeypatch.setattr(okta_verifier, "JWKS_FETCH_TIMEOUT_SECONDS", 0.5)
        okta_verifier.reset_jwks_client()
        token = mint_token()
        jwks_endpoint.behave("hang")
        started = time.monotonic()

        with pytest.raises(HTTPException) as exc_info:
            await get_current_user(
                request=mock_request,
                token=token,
                user_service=mock_user_service,
            )

        assert exc_info.value.status_code == 503
        assert time.monotonic() - started < 3

    @pytest.mark.anyio
    @pytest.mark.parametrize(
        "claims",
        [
            {"aud": "0oaSomeOtherApp"},
            {"iss": "https://attacker.okta.com"},
        ],
    )
    async def test_token_for_another_audience_or_issuer_returns_401(
        self, mint_token, mock_user_service, mock_request, claims
    ):
        with pytest.raises(HTTPException) as exc_info:
            await get_current_user(
                request=mock_request,
                token=mint_token(**claims),
                user_service=mock_user_service,
            )

        assert exc_info.value.status_code == 401
        assert exc_info.value.detail == "Invalid authentication token."

    @pytest.mark.anyio
    async def test_bad_signature_returns_401(
        self, mint_token, mock_user_service, mock_request
    ):
        attacker_key = rsa.generate_private_key(
            public_exponent=65537, key_size=2048
        )

        with pytest.raises(HTTPException) as exc_info:
            await get_current_user(
                request=mock_request,
                token=mint_token(key=attacker_key),
                user_service=mock_user_service,
            )

        assert exc_info.value.status_code == 401

    @pytest.mark.anyio
    async def test_missing_email_returns_403(
        self, mint_token, mock_user_service, mock_request
    ):
        with pytest.raises(HTTPException) as exc_info:
            await get_current_user(
                request=mock_request,
                token=mint_token(email=OMIT),
                user_service=mock_user_service,
            )

        assert exc_info.value.status_code == 403
        assert "User identity could not be confirmed" in exc_info.value.detail

    @pytest.mark.anyio
    @pytest.mark.parametrize(
        ("secret_reason", "kept"),
        [
            (
                "Token has wrong signature: "
                "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiIxIn0.c2ln",
                "Token has wrong signature",
            ),
            (
                "Wrong number of segments in AbCdEfGhIjKlMnOpQrStUvWxYz123456",
                "Wrong number of segments",
            ),
        ],
    )
    async def test_rejection_log_keeps_the_reason_and_redacts_secrets(
        self, mock_user_service, mock_request, caplog, secret_reason, kept
    ):
        with (
            patch(
                "src.auth.auth_guard.identity_provider.verify",
                side_effect=identity_provider.InvalidIdentity(secret_reason),
            ),
            caplog.at_level(logging.WARNING, logger="src.auth.auth_guard"),
            pytest.raises(HTTPException) as exc_info,
        ):
            await get_current_user(
                request=mock_request,
                token="bad-token",
                user_service=mock_user_service,
            )

        assert exc_info.value.status_code == 401
        assert kept in caplog.text
        assert "eyJhbGciOiJSUzI1NiJ9" not in caplog.text
        assert "AbCdEfGhIjKlMnOpQrStUvWxYz123456" not in caplog.text


class TestAgentCredentialsRefused:
    """With ENABLE_AGENTS off, upstream's agent paths authenticate nobody.

    Upstream sends any `ya29.` bearer to Google's tokeninfo and takes the
    token in `X-User-Authorization` in place of the bearer, then
    JIT-provisions whoever it names. Neither has an Okta assignment behind
    it. Both must be refused before anything is verified, so tokeninfo is
    patched and must never be called.
    """

    @pytest.mark.parametrize(
        "headers",
        [
            {"Authorization": f"Bearer {GOOGLE_ACCESS_TOKEN}"},
            {"Authorization": f"bearer {GOOGLE_ACCESS_TOKEN}"},
            {"X-User-Authorization": f"Bearer {GOOGLE_ACCESS_TOKEN}"},
            {"X-User-Authorization": "Bearer {okta}"},
            {
                "Authorization": "Bearer {okta}",
                "X-User-Authorization": "Bearer {okta}",
            },
        ],
        ids=[
            "ya29-bearer",
            "ya29-lowercase-scheme",
            "agent-header-google-token",
            "agent-header-valid-okta-token",
            "agent-header-beside-valid-bearer",
        ],
    )
    def test_agent_credentials_get_401_without_tokeninfo(
        self, protected_client, mock_user_service, mint_token, headers
    ):
        okta_token = mint_token()
        headers = {k: v.format(okta=okta_token) for k, v in headers.items()}

        with patch("requests.get") as tokeninfo:
            response = protected_client.get("/protected", headers=headers)

        assert response.status_code == 401
        assert response.json() == {
            "detail": "Agent authentication is not enabled."
        }
        tokeninfo.assert_not_called()
        mock_user_service.create_user_if_not_exists.assert_not_called()

    def test_enabled_agents_reach_tokeninfo_and_still_fail_closed(
        self, protected_client, mock_user_service, monkeypatch
    ):
        """Turning agents on is not enough to let a Google token in.

        tokeninfo answers without Okta groups, so the role check refuses
        it. This also shows the patch above sits on the call tokeninfo
        really makes.
        """
        monkeypatch.setattr(config_service, "ENABLE_AGENTS", True)
        tokeninfo_response = MagicMock(status_code=200)
        tokeninfo_response.json.return_value = {"email": "agent@example.com"}

        with patch(
            "requests.get", return_value=tokeninfo_response
        ) as tokeninfo:
            response = protected_client.get(
                "/protected",
                headers={"Authorization": f"Bearer {GOOGLE_ACCESS_TOKEN}"},
            )

        tokeninfo.assert_called_once()
        assert response.status_code == 403
        mock_user_service.create_user_if_not_exists.assert_not_called()


class TestAgentTokenInfoPathWhenEnabled:
    """Upstream's tokeninfo handling, which still ships behind ENABLE_AGENTS."""

    @pytest.fixture(autouse=True)
    def _agents_enabled(self, monkeypatch):
        monkeypatch.setattr(config_service, "ENABLE_AGENTS", True)

    @pytest.mark.anyio
    @pytest.mark.parametrize(
        "response_kwargs",
        [
            {"status_code": 400, "text": "invalid_token"},
            {"status_code": 200, "json_data": {"scope": "openid"}},
        ],
    )
    async def test_ya29_invalid_token_returns_sanitized_401(
        self, mock_user_service, mock_request, caplog, response_kwargs
    ):
        mock_resp = MagicMock(
            status_code=response_kwargs["status_code"],
            text=response_kwargs.get("text", ""),
        )
        if "json_data" in response_kwargs:
            mock_resp.json.return_value = response_kwargs["json_data"]

        with (
            patch("requests.get", return_value=mock_resp),
            caplog.at_level(logging.INFO, logger="src.auth.auth_guard"),
            pytest.raises(HTTPException) as exc_info,
        ):
            await get_current_user(
                request=mock_request,
                token=GOOGLE_ACCESS_TOKEN,
                user_service=mock_user_service,
            )

        assert exc_info.value.status_code == 401
        assert exc_info.value.detail == "Invalid Google access token."
        assert "fake_access_token_secret" not in caplog.text

    @pytest.mark.anyio
    @pytest.mark.parametrize("status_code", [429, 503])
    async def test_ya29_tokeninfo_unavailable_returns_503(
        self, mock_user_service, mock_request, caplog, status_code
    ):
        mock_resp = MagicMock(status_code=status_code, text="rate limited")

        with (
            patch("requests.get", return_value=mock_resp),
            caplog.at_level(logging.INFO, logger="src.auth.auth_guard"),
            pytest.raises(HTTPException) as exc_info,
        ):
            await get_current_user(
                request=mock_request,
                token=GOOGLE_ACCESS_TOKEN,
                user_service=mock_user_service,
            )

        assert exc_info.value.status_code == 503
        assert GOOGLE_ACCESS_TOKEN not in caplog.text

    @pytest.mark.anyio
    async def test_ya29_transport_error_returns_503_and_redacts(
        self, mock_user_service, mock_request, caplog
    ):
        with (
            patch(
                "requests.get",
                side_effect=requests.exceptions.Timeout(
                    f"Timeout hitting ?access_token={GOOGLE_ACCESS_TOKEN}"
                ),
            ),
            caplog.at_level(logging.INFO, logger="src.auth.auth_guard"),
            pytest.raises(HTTPException) as exc_info,
        ):
            await get_current_user(
                request=mock_request,
                token=GOOGLE_ACCESS_TOKEN,
                user_service=mock_user_service,
            )

        assert exc_info.value.status_code == 503
        assert GOOGLE_ACCESS_TOKEN not in caplog.text


class TestEmailNormalisation:
    """The email claim is lowercased once, at the guard.

    Anything less lets Okta's casing and the stored row's casing disagree,
    and the unique index on users.email compares exact strings, so one
    person would end up as two rows.
    """

    @pytest.mark.anyio
    @pytest.mark.parametrize(
        ("claim", "expected"),
        [
            ("Test.User@Example.COM", "test.user@example.com"),
            ("  test@example.com  ", "test@example.com"),
        ],
    )
    async def test_email_claim_is_normalised(
        self, mint_token, mock_user_service, mock_request, claim, expected
    ):
        await get_current_user(
            request=mock_request,
            token=mint_token(email=claim),
            user_service=mock_user_service,
        )

        kwargs = mock_user_service.create_user_if_not_exists.call_args.kwargs
        assert kwargs["email"] == expected


class TestUnexpectedFailures:
    """Nothing internal reaches the response body.

    This endpoint is reachable without credentials, so the exception text
    (which names unset settings, database instances and hostnames) has to
    stay in the log.
    """

    OPAQUE_DETAIL = "An unexpected error occurred during authentication."

    @pytest.mark.anyio
    async def test_provisioning_failure_returns_an_opaque_500(
        self, mint_token, mock_user_service, mock_request
    ):
        mock_user_service.create_user_if_not_exists.side_effect = RuntimeError(
            "connection to db-instance-prod-7f3a failed: password auth",
        )

        with pytest.raises(HTTPException) as exc_info:
            await get_current_user(
                request=mock_request,
                token=mint_token(),
                user_service=mock_user_service,
            )

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail == self.OPAQUE_DETAIL

    @pytest.mark.anyio
    async def test_a_status_code_attribute_cannot_set_the_response_status(
        self, mint_token, mock_user_service, mock_request
    ):
        """Upstream let an arbitrary exception pick its own status."""

        class WeirdError(RuntimeError):
            status_code = 204

        mock_user_service.create_user_if_not_exists.side_effect = WeirdError(
            "nope"
        )

        with pytest.raises(HTTPException) as exc_info:
            await get_current_user(
                request=mock_request,
                token=mint_token(),
                user_service=mock_user_service,
            )

        assert exc_info.value.status_code == 500

    @pytest.mark.anyio
    async def test_an_unknown_role_name_never_reaches_provisioning(
        self, mint_token, mock_user_service, mock_request
    ):
        """A misspelt role in the group map must not grant the rest.

        The user is in a correctly mapped group too, so a lookup that
        skipped the bad name would provision them with "user".
        """
        config_service.OKTA_GROUP_ROLE_MAP_STR = json.dumps(
            {GROUP_USER: "user", GROUP_ADMIN: "admn"}
        )

        with pytest.raises(HTTPException) as exc_info:
            await get_current_user(
                request=mock_request,
                token=mint_token(groups=[GROUP_USER, GROUP_ADMIN]),
                user_service=mock_user_service,
            )

        assert exc_info.value.status_code == 500
        mock_user_service.create_user_if_not_exists.assert_not_called()

    @pytest.mark.anyio
    async def test_missing_okta_config_does_not_leak_the_setting_names(
        self, mint_token, mock_user_service, mock_request
    ):
        token = mint_token()
        config_service.OKTA_AUDIENCE = ""

        with pytest.raises(HTTPException) as exc_info:
            await get_current_user(
                request=mock_request,
                token=token,
                user_service=mock_user_service,
            )

        assert exc_info.value.status_code == 500
        assert "OKTA_AUDIENCE" not in exc_info.value.detail


def test_no_auth_module_imports_firebase_admin():
    """Firebase Admin verified upstream's tokens; nothing here may use it.

    Re-importing it is how a sync would quietly bring back a second way to
    authenticate.
    """
    auth_dir = pathlib.Path(__file__).resolve().parents[2] / "src" / "auth"
    offenders = []
    for path in sorted(auth_dir.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            offenders += [
                f"{path.name}: {name}"
                for name in names
                if name.split(".")[0] == "firebase_admin"
            ]

    assert list(auth_dir.glob("*.py")), "src/auth not found"
    assert not offenders


class TestRoleChecker:
    """Tests for RoleChecker class."""

    def test_role_checker_authorized(self):
        checker = RoleChecker(allowed_roles=[UserRoleEnum.ADMIN])
        user = UserModel(
            id=1,
            email="admin@example.com",
            roles=["admin"],
            name="Admin User",
        )
        checker(user=user)

    def test_role_checker_forbidden(self):
        checker = RoleChecker(allowed_roles=[UserRoleEnum.ADMIN])
        user = UserModel(
            id=1,
            email="user@example.com",
            roles=["user"],
            name="Regular User",
        )

        with pytest.raises(HTTPException) as exc_info:
            checker(user=user)

        assert exc_info.value.status_code == 403
        assert "do not have sufficient permissions" in exc_info.value.detail
