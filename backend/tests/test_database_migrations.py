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

"""Tests for the startup migration switch and the schema head check.

The revision graph is the real one under backend/alembic; only the database
connection and the Alembic subprocess are faked.
"""

import logging
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import asyncpg
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi import FastAPI

from bootstrap import bootstrap
from main import lifespan
from src import database_migrations
from src.config.config_service import config_service
from src.database_migrations import (
    MigrationUpgradeError,
    SchemaBehindError,
    get_code_head,
    load_script_directory,
)

# conftest replaces run_pending_migrations for the whole session once tests
# start; this module is imported before that, so this is the real one.
REAL_RUN_PENDING_MIGRATIONS = database_migrations.run_pending_migrations

BACKEND_DIR = Path(__file__).resolve().parent.parent
UNKNOWN_REVISION = "ffffffffffff"


def _real_revisions():
    script = load_script_directory()
    head = get_code_head(script)
    ancestor = script.get_revision(head).down_revision
    assert isinstance(ancestor, str), "head should have a single parent"
    return head, ancestor


HEAD, ANCESTOR = _real_revisions()


class FakeConnection:
    """An asyncpg connection stand-in that records every statement."""

    def __init__(self, revisions, statements=None):
        self.revisions = revisions
        # Shared with the faked Alembic spawn when ordering matters.
        self.statements = [] if statements is None else statements
        self.closed = False

    async def execute(self, sql, *_args):
        self.statements.append(sql)

    async def fetch(self, sql, *_args):
        self.statements.append(sql)
        if self.revisions is None:
            raise asyncpg.UndefinedTableError(
                'relation "alembic_version" does not exist'
            )
        return [{"version_num": rev} for rev in self.revisions]

    async def close(self):
        self.closed = True


@pytest.fixture(name="database")
def fixture_database():
    """Fakes get_connection; set .revisions to what alembic_version holds.

    .statements is one ordered log across every connection.
    """

    class Database:
        revisions = [HEAD]
        statements = []

    database = Database()

    async def get_connection():
        return FakeConnection(database.revisions, database.statements)

    with patch.object(database_migrations, "get_connection", get_connection):
        yield database


def _alembic_exits(returncode, stderr=b"", log=None):
    """Fakes the Alembic subprocess; records its argv in log if given."""
    process = MagicMock()
    process.returncode = returncode
    process.communicate = AsyncMock(return_value=(b"", stderr))

    async def spawn(*argv, **_kwargs):
        if log is not None:
            log.append(" ".join(argv[1:]))
        return process

    return AsyncMock(side_effect=spawn)


@pytest.mark.anyio
@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize(
    "db_revisions, starts",
    [
        ([HEAD], True),
        ([ANCESTOR], False),
        # Image rollback: a newer image already migrated the database.
        ([UNKNOWN_REVISION], True),
        # Never migrated: alembic_version does not exist.
        (None, False),
    ],
    ids=["at-head", "behind", "ahead", "no-version-table"],
)
async def test_startup_check_outcomes(
    database, caplog, enabled, db_revisions, starts
):
    """Starts at or ahead of the head, refuses behind it, in both modes.

    With the switch on, the faked upgrade succeeds without moving the
    database, so the outcome is decided by the check alone.
    """
    database.revisions = db_revisions
    with (
        patch.object(config_service, "RUN_MIGRATIONS_ON_STARTUP", enabled),
        patch(
            "src.database_migrations.asyncio.create_subprocess_exec",
            _alembic_exits(0),
        ),
        caplog.at_level(logging.INFO, logger="src.database_migrations"),
    ):
        if starts:
            await REAL_RUN_PENDING_MIGRATIONS()
        else:
            with pytest.raises(SchemaBehindError) as excinfo:
                await REAL_RUN_PENDING_MIGRATIONS()
            assert HEAD in str(excinfo.value)
            if db_revisions:
                assert ANCESTOR in str(excinfo.value)

    warnings = [
        r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
    ]
    if db_revisions == [UNKNOWN_REVISION]:
        assert len(warnings) == 1
        assert UNKNOWN_REVISION in warnings[0] and HEAD in warnings[0]
    else:
        assert not warnings


@pytest.mark.anyio
async def test_disabled_mode_never_locks_or_spawns_alembic(database):
    """The out-of-band mode only reads alembic_version."""
    spawn = _alembic_exits(0)
    with (
        patch.object(config_service, "RUN_MIGRATIONS_ON_STARTUP", False),
        patch("src.database_migrations.asyncio.create_subprocess_exec", spawn),
    ):
        await REAL_RUN_PENDING_MIGRATIONS()

    spawn.assert_not_called()
    assert database.statements == ["SELECT version_num FROM alembic_version"]


@pytest.mark.anyio
async def test_enabled_mode_upgrades_under_the_lock(database):
    """Default settings at head: the upgrade runs, between lock and unlock.

    Spawning Alembic outside the lock would let every replica migrate at
    once, so the spawn is ordered against the SQL in one log.
    """
    spawn = _alembic_exits(0, log=database.statements)
    with patch("src.database_migrations.asyncio.create_subprocess_exec", spawn):
        await REAL_RUN_PENDING_MIGRATIONS()

    assert database.statements[:3] == [
        "SELECT pg_advisory_lock($1)",
        "upgrade head",
        "SELECT pg_advisory_unlock($1)",
    ]


@pytest.mark.anyio
async def test_failed_upgrade_over_a_newer_database_still_starts(
    database, caplog
):
    """Alembic cannot locate the database's revision: the rollback case."""
    database.revisions = [UNKNOWN_REVISION]
    stderr = (
        f"FAILED: Can't locate revision identified by '{UNKNOWN_REVISION}'"
    ).encode()
    with (
        patch(
            "src.database_migrations.asyncio.create_subprocess_exec",
            _alembic_exits(255, stderr),
        ),
        caplog.at_level(logging.WARNING, logger="src.database_migrations"),
    ):
        await REAL_RUN_PENDING_MIGRATIONS()

    assert any(
        r.levelno == logging.WARNING and UNKNOWN_REVISION in r.getMessage()
        for r in caplog.records
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    "db_revisions", [[ANCESTOR], [HEAD]], ids=["left-behind", "at-head"]
)
async def test_any_other_upgrade_failure_refuses_to_start(
    database, db_revisions
):
    """Only an unknown database revision excuses a failed upgrade."""
    database.revisions = db_revisions
    with patch(
        "src.database_migrations.asyncio.create_subprocess_exec",
        _alembic_exits(1, b"sqlalchemy.exc.ProgrammingError: boom"),
    ):
        with pytest.raises(MigrationUpgradeError):
            await REAL_RUN_PENDING_MIGRATIONS()


@pytest.mark.anyio
async def test_branched_revision_graph_refuses_before_touching_the_db(
    database, tmp_path
):
    """Two heads cannot be upgraded with `upgrade head`, so never start."""
    versions = tmp_path / "versions"
    versions.mkdir()
    for rev in ("aaaaaaaaaaaa", "bbbbbbbbbbbb"):
        (versions / f"{rev}_branch.py").write_text(
            f'revision = "{rev}"\ndown_revision = None\n'
            "branch_labels = None\ndepends_on = None\n"
        )
    spawn = _alembic_exits(0)
    with (
        patch.object(database_migrations, "ALEMBIC_SCRIPT_LOCATION", tmp_path),
        patch("src.database_migrations.asyncio.create_subprocess_exec", spawn),
    ):
        with pytest.raises(RuntimeError, match="aaaaaaaaaaaa, bbbbbbbbbbbb"):
            await REAL_RUN_PENDING_MIGRATIONS()

    spawn.assert_not_called()
    assert not database.statements


def test_heads_match_the_alembic_cli_from_any_directory(monkeypatch, tmp_path):
    """The check reads the same graph `alembic upgrade head` will, by path."""
    # The CLI resolves script_location against its cwd, which is backend/.
    monkeypatch.chdir(BACKEND_DIR)
    cli_heads = ScriptDirectory.from_config(
        Config(str(BACKEND_DIR / "alembic.ini"))
    ).get_heads()
    monkeypatch.chdir(tmp_path)

    assert cli_heads
    assert load_script_directory().get_heads() == cli_heads


@pytest.mark.anyio
async def test_lifespan_never_serves_behind_the_head(database, caplog):
    """Startup fails with one ERROR naming both revisions; nothing is built."""
    database.revisions = [ANCESTOR]
    app = FastAPI()
    with (
        patch.object(config_service, "RUN_MIGRATIONS_ON_STARTUP", False),
        patch(
            "src.database_migrations.run_pending_migrations",
            REAL_RUN_PENDING_MIGRATIONS,
        ),
        caplog.at_level(logging.INFO),
    ):
        with pytest.raises(SchemaBehindError):
            async with lifespan(app):
                pytest.fail("the app must not start serving")

    errors = [
        r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR
    ]
    assert len(errors) == 1
    assert ANCESTOR in errors[0] and HEAD in errors[0]
    assert not hasattr(app.state, "executor")


@pytest.mark.anyio
async def test_connection_closes_when_unlock_fails():
    """A failed unlock must not leak the migration connection."""
    conn = FakeConnection([HEAD])

    async def execute(sql, *_args):
        if "unlock" in sql:
            raise ConnectionResetError("connection lost")

    conn.execute = execute
    with (
        patch.object(
            database_migrations, "get_connection", AsyncMock(return_value=conn)
        ),
        patch(
            "src.database_migrations.asyncio.create_subprocess_exec",
            _alembic_exits(0),
        ),
    ):
        await database_migrations.upgrade_database()

    assert conn.closed


@pytest.mark.anyio
async def test_bootstrap_upgrades_even_with_the_startup_switch_off():
    """Bootstrap seeds rows straight after, so it never skips the upgrade."""
    order = []

    async def upgrade():
        order.append("upgrade")

    async def seed(*_args):
        order.append("seed")

    session = MagicMock()
    session.return_value.__aenter__ = AsyncMock(return_value=MagicMock())
    session.return_value.__aexit__ = AsyncMock(return_value=False)
    with (
        patch.object(config_service, "RUN_MIGRATIONS_ON_STARTUP", False),
        patch.object(database_migrations, "upgrade_database", upgrade),
        patch.object(bootstrap, "async_session_local", session),
        patch.object(bootstrap, "ensure_admin_user_exists", seed),
        patch.object(bootstrap, "ensure_default_workspace_exists", seed),
        patch.object(bootstrap, "seed_vto_assets", seed),
        patch.object(bootstrap, "seed_media_templates", seed),
        patch.object(bootstrap, "cleanup_connector", AsyncMock()),
    ):
        await bootstrap.main()

    assert order == ["upgrade"] + ["seed"] * 4
