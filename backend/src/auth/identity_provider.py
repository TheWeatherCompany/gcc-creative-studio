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
"""The identity provider behind `get_current_user`.

The guard talks only to this module, so the provider can change without
touching it. Today the provider is Okta: `okta_verifier` does the JWT work,
and this module sorts its failures into the two kinds the guard has to
answer differently. A token that was judged and rejected is a 401, which
sends the browser back to sign in. A key set that could not be fetched says
nothing about the token, and answering it with a 401 turns a JWKS blip into
a login loop, so it is a 503.
"""

import http.client
import json
from typing import Any

import jwt

from src.auth import okta_verifier
from src.users.user_model import UserRoleEnum

# The decoded token payload as the provider returned it. Not a TypedDict:
# Okta can omit or retype any claim the application reads, so the shape is
# checked where each claim is read rather than promised here.
Claims = dict[str, Any]


class IdentityUnavailable(Exception):
    """The provider's signing keys could not be fetched or read."""


class InvalidIdentity(Exception):
    """The token was checked and rejected."""


class IdentityExpired(InvalidIdentity):
    """The token was valid once and has expired."""


# Failures fetching or reading the JWKS. PyJWT wraps urllib's URLError
# (which covers every non-2xx status) and timeouts in
# PyJWKClientConnectionError, but not a connection dropped while reading the
# response, a truncated body, or a body that is not JSON. PyJWT turns JSON
# errors in the token itself into DecodeError, so JSONDecodeError can only
# come from the key set.
_UNAVAILABLE_ERRORS = (
    jwt.PyJWKClientConnectionError,
    jwt.PyJWKSetError,
    json.JSONDecodeError,
    http.client.HTTPException,
    OSError,
)


def verify(token: str) -> Claims:
    """Verifies a bearer token and returns its claims.

    Raises:
        IdentityUnavailable: The signing keys could not be fetched or read.
        IdentityExpired: The token has expired.
        InvalidIdentity: The token is invalid for any other reason (bad
            signature, wrong audience or issuer, unknown key, malformed).
        okta_verifier.OktaConfigurationError: The provider is not
            configured. Left unwrapped: it is a deployment fault, not a
            property of the token or of the network.

    """
    try:
        return okta_verifier.verify(token)
    except _UNAVAILABLE_ERRORS as exc:
        raise IdentityUnavailable(str(exc)) from exc
    except jwt.ExpiredSignatureError as exc:
        raise IdentityExpired(str(exc)) from exc
    except jwt.PyJWTError as exc:
        raise InvalidIdentity(str(exc)) from exc


def roles_from_claims(claims: Claims) -> list[UserRoleEnum]:
    """The application roles the token's groups confer, sorted.

    A role name in the group map that is not a UserRoleEnum raises
    ValueError rather than being dropped, so a configuration typo fails
    closed instead of quietly granting the rest.
    """
    groups = claims.get("groups") or []
    return [
        UserRoleEnum(role) for role in okta_verifier.roles_from_groups(groups)
    ]


def rejection_reason(claims: Claims) -> str:
    """Why a token conferred no role, for the log rather than the response.

    Names the groups the token carried, which is what an administrator needs
    to see to tell an unmapped group from a missing assignment.
    """
    groups = claims.get("groups") or []
    return f"no role-conferring group in token groups {groups}"


def rejection_detail(
    claims: Claims,  # pylint: disable=unused-argument
) -> str:
    """The 403 text for a token that confers no role.

    Takes the claims so a provider can tailor the message to the token; the
    Okta text names the groups that would grant access, which come from
    configuration.
    """
    known = ", ".join(okta_verifier.mapped_group_names())
    groups_hint = (
        f" Access is granted through membership of: {known}." if known else ""
    )
    return (
        "You are not a member of an Okta group that grants access to this "
        "application. Ask an administrator to add you." + groups_hint
    )
