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
"""Test keypair and JWKS stubbing for the Okta verifier.

These fixtures mint genuine RS256 tokens and stub only the network fetch of
the JWKS document. Everything downstream of that (signature verification,
iss/aud/exp checks) is the real implementation, so a test failure means the
verifier is wrong rather than that a mock drifted. Tests that classify fetch
failures use jwks_endpoint instead, which keeps the real fetch and points it
at a local server.
"""

import json
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt import PyJWKClient

from src.auth import okta_verifier
from src.config.config_service import config_service

TEST_ISSUER = "https://your-org.okta.com"
TEST_AUDIENCE = "0oaTestClientId123"
TEST_KID = "test-signing-key"

# Sentinel letting a test drop a default claim entirely. A plain string
# rather than an object identity check, because pytest can load this
# conftest under a different module name than an explicit import of it,
# which would give the test and the fixture two distinct sentinels.
OMIT = "__OMIT_CLAIM__"

# Deliberately generic. The real Okta group names are deployment configuration
# and live in the Terraform environment repo, so the suite must not encode them.
GROUP_USER = "Test Group User"
GROUP_ADMIN = "Test Group Admin"
GROUP_MULTI_ROLE = "Test Group Multi Role"
GROUP_UNMAPPED = "Test Group Unmapped"

# Captured at import, before stub_jwks replaces it, so jwks_endpoint can put
# the real network fetch back.
_REAL_FETCH_DATA = PyJWKClient.fetch_data


@pytest.fixture(name="rsa_keypair", scope="session")
def fixture_rsa_keypair():
    """A single RSA keypair reused across the module; generation is slow."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private_key


@pytest.fixture(name="jwks_document")
def fixture_jwks_document(rsa_keypair):
    """The JWKS document a stubbed Okta tenant would serve."""
    public_jwk = jwt.algorithms.RSAAlgorithm.to_jwk(
        rsa_keypair.public_key(), as_dict=True
    )
    public_jwk.update({"kid": TEST_KID, "use": "sig", "alg": "RS256"})
    return {"keys": [public_jwk]}


@pytest.fixture(name="okta_config", autouse=True)
def fixture_okta_config():
    """Points config at the test issuer and restores it afterwards."""
    original = (
        config_service.OKTA_ISSUER,
        config_service.OKTA_AUDIENCE,
        config_service.OKTA_CLIENT_ID,
        config_service.OKTA_GROUP_ROLE_MAP_STR,
        config_service.ENVIRONMENT,
    )

    config_service.OKTA_ISSUER = TEST_ISSUER
    config_service.OKTA_AUDIENCE = TEST_AUDIENCE
    config_service.OKTA_CLIENT_ID = ""
    config_service.OKTA_GROUP_ROLE_MAP_STR = json.dumps(
        {
            GROUP_USER: "user",
            GROUP_ADMIN: "admin",
            GROUP_MULTI_ROLE: ["user", "workflows"],
        }
    )

    yield

    (
        config_service.OKTA_ISSUER,
        config_service.OKTA_AUDIENCE,
        config_service.OKTA_CLIENT_ID,
        config_service.OKTA_GROUP_ROLE_MAP_STR,
        config_service.ENVIRONMENT,
    ) = original
    okta_verifier.reset_jwks_client()


@pytest.fixture(name="stub_jwks", autouse=True)
def fixture_stub_jwks(monkeypatch, jwks_document):
    """Serves the test JWKS instead of hitting the network."""
    okta_verifier.reset_jwks_client()
    monkeypatch.setattr(
        "jwt.jwks_client.PyJWKClient.fetch_data",
        lambda self: jwks_document,
    )
    yield
    okta_verifier.reset_jwks_client()


@pytest.fixture(name="mint_token")
def fixture_mint_token(rsa_keypair):
    """Mints a signed RS256 token, with per-test claim overrides."""

    def _mint(
        key=None,
        kid: str = TEST_KID,
        **claim_overrides,
    ) -> str:
        now = int(time.time())
        claims = {
            "iss": TEST_ISSUER,
            "aud": TEST_AUDIENCE,
            "iat": now,
            "exp": now + 3600,
            "sub": "00uTestUser",
            "email": "test@example.com",
            "name": "Test User",
            "picture": "http://example.com/pic.jpg",
            "groups": [GROUP_USER],
        }
        claims.update(claim_overrides)
        claims = {k: v for k, v in claims.items() if v != OMIT}
        return jwt.encode(
            claims,
            key or rsa_keypair,
            algorithm="RS256",
            headers={"kid": kid},
        )

    return _mint


class _JwksHandler(BaseHTTPRequestHandler):
    """Serves the key set, or fails the way a tenant or network can."""

    def do_GET(self):  # pylint: disable=invalid-name
        """Answers according to the server's current behaviour."""
        behaviour = self.server.behaviour
        if behaviour == "hang":
            # Accepts and sends nothing until released, capped at 5 seconds
            # so a client with no timeout still finishes.
            self.server.release.wait(timeout=5)
            self.close_connection = True
            return
        if behaviour == "drop":
            # Closes the connection without a status line.
            self.close_connection = True
            return

        status, body, length = 200, None, None
        if behaviour == "status_503":
            status, body = 503, b"upstream unavailable"
        elif behaviour == "not_json":
            body = b"<html>Sign in to continue</html>"
        elif behaviour == "truncated":
            body, length = b'{"keys": [', 4096
        elif behaviour == "no_keys":
            body = json.dumps({"keys": []}).encode()
        else:
            body = json.dumps(self.server.jwks_document).encode()

        if behaviour == "reset":
            body, length = b'{"keys": [', 4096

        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(length or len(body)))
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

        if behaviour == "reset":
            # Linger 0 makes close() send RST rather than FIN, so the client
            # reading the body gets ConnectionResetError, not a short read.
            self.connection.setsockopt(
                socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
            )
            self.connection.close()

    def log_message(self, format, *args):  # pylint: disable=redefined-builtin
        """Keeps request lines out of the test output."""


class _JwksEndpoint:
    """A local HTTP server standing in for the tenant's JWKS URI."""

    def __init__(self, jwks_document):
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _JwksHandler)
        self._server.jwks_document = jwks_document
        self._server.behaviour = "serve"
        self._server.release = threading.Event()
        self.port = self._server.server_port
        self.uri = f"http://127.0.0.1:{self.port}/v1/keys"
        # A short poll keeps shutdown() from adding half a second per test.
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self._thread.start()
        self._stopped = False

    def behave(self, behaviour: str) -> None:
        """Sets how the next fetch fails; "refused" closes the port and
        "hang" accepts the connection and never answers."""
        if behaviour == "refused":
            self.stop()
            # Nothing listens on the port now, so connecting is refused.
            with socket.socket() as probe:
                assert probe.connect_ex(("127.0.0.1", self.port)) != 0
            return
        self._server.behaviour = behaviour

    def stop(self) -> None:
        """Shuts the server down and releases the port."""
        self._server.release.set()
        if not self._stopped:
            self._server.shutdown()
            self._server.server_close()
            self._stopped = True


@pytest.fixture(name="jwks_endpoint")
def fixture_jwks_endpoint(stub_jwks, monkeypatch, jwks_document):
    """Points the verifier at a real local JWKS server with real fetches.

    Undoes stub_jwks for the test, so PyJWT's own urllib fetch and its error
    wrapping run unmodified; only the server's answers are scripted.
    """
    del stub_jwks  # Requested only so it is applied first and undone here.
    monkeypatch.setattr(PyJWKClient, "fetch_data", _REAL_FETCH_DATA)
    endpoint = _JwksEndpoint(jwks_document)
    monkeypatch.setattr(config_service, "OKTA_JWKS_URI_OVERRIDE", endpoint.uri)
    okta_verifier.reset_jwks_client()
    yield endpoint
    endpoint.stop()
