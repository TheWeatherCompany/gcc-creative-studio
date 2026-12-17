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

"""Inventories every route main.py mounts, with the feature flags off and on.

The backend's Cloud Run service allows unauthenticated invocations, so a
route is protected only if its own dependencies refuse the caller. An
upstream sync can add a router, or a route that skips the guard, without a
conflict; this walks the whole app and sends each route a request it must
refuse. The Okta tokens are genuine RS256 tokens checked by the real
verifier; only the JWKS fetch is stubbed.
"""

import ast
import contextlib
import importlib.util
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient
from google.auth import exceptions as google_auth_exceptions

from src.agents.agent_controller import router as agent_router
from src.auth import okta_verifier
from src.auth.auth_guard import get_post_auth_hooks
from src.config import logger_config
from src.config.config_service import config_service
from src.database import get_db
from src.projects.project_controller import (
    projects_router,
    storyboards_router,
)
from src.workbench.workbench_controller import router as workbench_router
from src.workflows.queue.run_state_service import get_dispatch_hook
from src.workflows.workflow_controller import router as workflow_router
from src.workflows_executor.workflows_executor_controller import (
    router as workflows_executor_router,
)

BACKEND = Path(__file__).resolve().parents[1]
FLAGS = ("ENABLE_AGENTS", "ENABLE_WORKFLOWS")
# Reachable without a token on purpose: the health check (Cloud Run's startup
# probe), FastAPI's generated docs, and the generation options, which list
# enum values and read no data.
PUBLIC = {
    "/",
    "/openapi.json",
    "/docs",
    "/docs/oauth2-redirect",
    "/redoc",
    "/api/options/image-generation",
}
# Cloud Tasks and Cloud Scheduler call these with a Google OIDC token for the
# job invoker, not an Okta token; verify_task_token decides.
TASK_TOKEN = {"/internal/jobs/run", "/internal/jobs/sweep"}
HIDDEN_ROUTERS = {
    "ENABLE_WORKFLOWS": (workflow_router, workflows_executor_router),
    "ENABLE_AGENTS": (
        agent_router,
        workbench_router,
        projects_router,
        storyboards_router,
    ),
}
KID = "route-inventory-key"


def _load_main(enabled: bool):
    """Runs main.py afresh with every ENABLE_* flag set to enabled."""
    state = "on" if enabled else "off"
    spec = importlib.util.spec_from_file_location(
        f"main_with_flags_{state}", BACKEND / "main.py"
    )
    module = importlib.util.module_from_spec(spec)
    with (
        patch.multiple(config_service, **{flag: enabled for flag in FLAGS}),
        # Logging is configured once per process; redoing it would drop
        # pytest's capture handlers.
        patch.object(logger_config, "setup_logging"),
    ):
        spec.loader.exec_module(module)
    return module


def _routes(app) -> dict[str, set[str]]:
    """Every mounted path and its methods, through included routers too."""
    routes = {}
    for route in iter_route_contexts(app.routes):
        assert route.methods, f"{route.path} is not an HTTP route"
        routes.setdefault(route.path, set()).update(route.methods)
    return routes


def _router_paths(router) -> set[str]:
    return {route.path for route in iter_route_contexts(router.routes)}


@pytest.fixture(name="signing_key", scope="module")
def fixture_signing_key():
    """The Okta tenant's key, generated once for the module."""
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(name="tokens")
def fixture_tokens(monkeypatch, signing_key):
    """Bearer tokens the guard must refuse, signed by the trusted key."""
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(
        signing_key.public_key(), as_dict=True
    )
    jwk.update({"kid": KID, "use": "sig", "alg": "RS256"})
    okta_verifier.reset_jwks_client()
    monkeypatch.setattr(
        "jwt.jwks_client.PyJWKClient.fetch_data",
        lambda self: {"keys": [jwk]},
    )
    now = int(time.time())

    def mint(**claims):
        payload = {
            "iss": config_service.OKTA_ISSUER,
            "aud": config_service.OKTA_AUDIENCE,
            "iat": now - 7200,
            "exp": now + 3600,
            "sub": "00uRouteInventory",
            "email": "inventory@example.com",
            "groups": ["Test Group User"],
            **claims,
        }
        return jwt.encode(
            payload, signing_key, algorithm="RS256", headers={"kid": KID}
        )

    yield {
        "no token": None,
        "expired token": mint(exp=now - 3600),
        "wrong-issuer token": mint(iss="https://attacker.example.com"),
    }
    okta_verifier.reset_jwks_client()


@pytest.fixture(name="task_auth")
def fixture_task_auth(monkeypatch):
    """Configures the job invoker, and refuses tokens as google-auth does."""
    monkeypatch.setattr(
        config_service, "JOB_TASKS_INVOKER_SA", "invoker@p.iam.example.com"
    )
    monkeypatch.setattr(config_service, "JOB_WORKER_URL", "https://worker")

    def verify(token, *_, **__):
        if (
            "attacker"
            in jwt.decode(token, options={"verify_signature": False})["iss"]
        ):
            raise google_auth_exceptions.GoogleAuthError("Wrong issuer")
        raise ValueError("Token expired")

    monkeypatch.setattr(
        "src.jobs.task_auth.id_token.verify_oauth2_token", verify
    )


@pytest.mark.parametrize(
    "enabled", [False, True], ids=["flags off", "flags on"]
)
def test_every_route_is_public_by_name_or_refuses_a_bad_token(
    enabled, tokens, task_auth
):
    del task_auth
    app = _load_main(enabled).app

    async def no_db():
        # A route that never asks for a token would reach the database.
        yield AsyncMock()

    app.dependency_overrides[get_db] = no_db
    client = TestClient(app, raise_server_exceptions=False)
    accepted = []
    for path, methods in sorted(_routes(app).items()):
        if path in PUBLIC:
            continue
        url = re.sub(r"\{[^}]+\}", "1", path)
        for method in sorted(methods - {"HEAD", "OPTIONS"}):
            for case, token in tokens.items():
                headers = {"Authorization": f"Bearer {token}"} if token else {}
                status = client.request(
                    method, url, headers=headers
                ).status_code
                if status != 401:
                    accepted.append(f"{method} {path} with {case}: {status}")
    assert not accepted


@pytest.mark.parametrize(
    "enabled", [False, True], ids=["flags off", "flags on"]
)
def test_hidden_features_are_mounted_only_when_enabled(enabled):
    mounted = set(_routes(_load_main(enabled).app))
    for routers in HIDDEN_ROUTERS.values():
        for router in routers:
            paths = _router_paths(router)
            assert paths
            if enabled:
                assert paths <= mounted
            else:
                assert not paths & mounted
    assert PUBLIC | TASK_TOKEN <= mounted


@pytest.mark.anyio
@pytest.mark.parametrize(
    "enabled", [False, True], ids=["flags off", "flags on"]
)
async def test_workflow_hooks_are_registered_only_when_enabled(enabled):
    # The post-auth hook stores every caller's bearer token for Cloud
    # Workflows to replay, so with workflows hidden it must not run at all.
    module = _load_main(enabled)
    with (
        patch.object(config_service, "ENABLE_WORKFLOWS", enabled),
        patch("src.auth.okta_verifier.validate_configuration"),
        patch("src.common.adc_health_check.check_adc_authentication"),
    ):
        async with module.lifespan(module.app):
            hooks = get_post_auth_hooks()
            dispatch_hook = get_dispatch_hook()
    assert bool(hooks) is enabled
    assert (dispatch_hook is not None) is enabled
    assert not get_post_auth_hooks()
    assert get_dispatch_hook() is None


@contextlib.contextmanager
def _lifespan_patches(module, failed):
    """Startup checks stubbed and in-flight job failing recorded."""
    with (
        patch.object(module, "fail_inflight_jobs", failed),
        patch("src.auth.okta_verifier.validate_configuration"),
        patch("src.common.adc_health_check.check_adc_authentication"),
    ):
        yield


@pytest.mark.anyio
async def test_shutdown_fails_jobs_and_stops_the_pool_even_when_serving_fails():
    # Code after a bare yield is skipped when the app exits on an exception,
    # which would leave this process's PROCESSING rows to the sweep.
    module = _load_main(False)
    failed = AsyncMock()
    with (
        _lifespan_patches(module, failed),
        pytest.raises(RuntimeError, match="serving failed"),
    ):
        async with module.lifespan(module.app):
            raise RuntimeError("serving failed")
    failed.assert_awaited_once()
    with pytest.raises(RuntimeError, match="after shutdown"):
        module.app.state.executor.submit(print)


@pytest.mark.anyio
async def test_shutdown_cancels_queued_jobs_instead_of_running_them():
    # Shutdown has just marked this process's jobs FAILED; one that starts
    # anyway would generate media for a row already shown as failed.
    module = _load_main(False)
    started, ran = threading.Event(), []

    def running_job():
        started.set()
        time.sleep(0.3)

    failed = AsyncMock()
    with (
        _lifespan_patches(module, failed),
        patch.object(config_service, "GENERATION_MAX_WORKERS", 1),
    ):
        async with module.lifespan(module.app):
            module.app.state.executor.submit(running_job)
            module.app.state.executor.submit(ran.append, "queued job")
            assert started.wait(timeout=5)
    assert not ran


@pytest.mark.anyio
async def test_shutdown_fails_jobs_before_waiting_on_workflow_tasks():
    # The post-auth drain has no timeout; failing the jobs after it could
    # leave them for the sweep when SIGKILL lands first.
    module = _load_main(True)
    order = []
    failed = AsyncMock(side_effect=lambda _: order.append("fail jobs"))
    drained = AsyncMock(side_effect=lambda: order.append("drain"))
    with (
        _lifespan_patches(module, failed),
        patch.object(config_service, "ENABLE_WORKFLOWS", True),
        patch(
            "src.workflows.queue.workflow_dispatcher.drain_post_auth_tasks",
            drained,
        ),
    ):
        async with module.lifespan(module.app):
            pass
    assert order == ["fail jobs", "drain"]


def _env_model_imports() -> str:
    """The model imports alembic/env.py makes before it imports main."""
    tree = ast.parse((BACKEND / "alembic" / "env.py").read_text())
    return "\n".join(
        ast.unparse(node)
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        and (node.module or "").startswith("src.")
    )


def _tables_the_migrations_create() -> set[str]:
    created, dropped = set(), set()
    for path in (BACKEND / "alembic" / "versions").glob("*.py"):
        upgrades = [
            node
            for node in ast.parse(path.read_text()).body
            if isinstance(node, ast.FunctionDef) and node.name == "upgrade"
        ]
        for node in (n for fn in upgrades for n in ast.walk(fn)):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "op"
                and node.func.attr in ("create_table", "drop_table")
                and node.args
                and isinstance(node.args[0], ast.Constant)
            ):
                table = node.args[0].value
                (created if node.func.attr == "create_table" else dropped).add(
                    table
                )
    return created - dropped


def test_alembic_sees_every_migrated_table_with_the_flags_off():
    # Autogenerate diffs the database against Base.metadata as env.py leaves
    # it; a table missing there (a hidden feature's) becomes a drop_table.
    probe = (
        f"{_env_model_imports()}\n"
        "import main\n"
        "from src.database import Base\n"
        "print(sorted(Base.metadata.tables))"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=BACKEND,
        env={
            "PATH": "/usr/bin:/bin",
            "PROJECT_ID": "dummy-project-id",
            "ENVIRONMENT": "local",
            "ENABLE_AGENTS": "false",
            "ENABLE_WORKFLOWS": "false",
        },
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    registered = set(ast.literal_eval(result.stdout.strip().splitlines()[-1]))
    migrated = _tables_the_migrations_create()
    assert {"agent_sessions", "projects", "timelines"} <= migrated
    assert migrated - registered == set()


def test_importing_main_with_agents_off_never_initialises_vertex_agents():
    # Alembic's env.py imports main, so whatever main imports runs on every
    # migration. The agent service calls vertexai.init at import time.
    probe = (
        "import sys, main; " "print('src.agents.agent_service' in sys.modules)"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=BACKEND,
        env={
            "PATH": "/usr/bin:/bin",
            "PROJECT_ID": "dummy-project-id",
            "ENVIRONMENT": "local",
            "ENABLE_AGENTS": "false",
            "ENABLE_WORKFLOWS": "false",
        },
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    assert result.stdout.strip().splitlines()[-1] == "False"
