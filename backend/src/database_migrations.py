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
"""Database migrations runner, locking mechanism and startup head check."""


import asyncio
import enum
import logging
import os
import sys
from pathlib import Path

import asyncpg
from alembic.config import Config
from alembic.script import ScriptDirectory

from src.config.config_service import config_service
from src.database import get_connection

logger = logging.getLogger(__name__)

# A fixed ID for the advisory lock.
# This ensures that all instances of the application will contend for the
# same lock. The ID is arbitrary but must be consistent across all
# instances.
MIGRATION_LOCK_ID = 42

# backend/alembic, anchored on this file so the head check does not depend on
# the process's working directory.
ALEMBIC_SCRIPT_LOCATION = Path(__file__).resolve().parent.parent / "alembic"


class MigrationUpgradeError(RuntimeError):
    """`alembic upgrade head` exited non-zero."""


class SchemaBehindError(RuntimeError):
    """The database is at an older revision than this image's head."""


class SchemaState(enum.Enum):
    """Where the database's revision sits relative to this image's head."""

    AT_HEAD = "at_head"
    BEHIND = "behind"
    # The database holds a revision this image has never heard of: a newer
    # image migrated it, and this one is a rollback.
    AHEAD = "ahead"


def load_script_directory() -> ScriptDirectory:
    """Reads this image's revision graph without running env.py."""
    config = Config()
    config.set_main_option("script_location", str(ALEMBIC_SCRIPT_LOCATION))
    return ScriptDirectory.from_config(config)


def get_code_head(script: ScriptDirectory) -> str:
    """Returns the single head revision, refusing a branched graph.

    `alembic upgrade head` cannot run against more than one head, so a
    branched graph is a packaging bug to fix with a merge revision, not
    something to start on.
    """
    heads = sorted(script.get_heads())
    if len(heads) != 1:
        listed = ", ".join(heads) or "none"
        raise RuntimeError(
            f"Expected exactly one Alembic head in this image, found "
            f"{len(heads)}: {listed}. Add a merge revision."
        )
    return heads[0]


def classify_schema(
    db_revisions: set[str], code_head: str, known_revisions: set[str]
) -> SchemaState:
    """Compares the database's alembic_version rows with this image."""
    if db_revisions - known_revisions:
        return SchemaState.AHEAD
    if db_revisions == {code_head}:
        return SchemaState.AT_HEAD
    # A known ancestor of the head, or no version row at all.
    return SchemaState.BEHIND


async def read_database_revisions() -> set[str]:
    """Returns the revisions in alembic_version; empty if never migrated."""
    conn = await get_connection()
    try:
        rows = await conn.fetch("SELECT version_num FROM alembic_version")
    except asyncpg.UndefinedTableError:
        return set()
    finally:
        await conn.close()
    return {row["version_num"] for row in rows}


async def get_schema_state(
    script: ScriptDirectory, code_head: str
) -> tuple[SchemaState, str]:
    """Reads the database revision and classifies it against this image.

    Returns the state and the database revision(s) as a printable label.
    """
    db_revisions = await read_database_revisions()
    known_revisions = {rev.revision for rev in script.walk_revisions()}
    state = classify_schema(db_revisions, code_head, known_revisions)
    return state, ", ".join(sorted(db_revisions)) or "none"


async def check_schema_head(script: ScriptDirectory, code_head: str) -> None:
    """Refuses to start on a database behind this image's head.

    A database ahead of the head (a revision this image does not know) is the
    image-rollback case: it starts with a warning so a rollback can serve,
    relying on the newer migrations staying readable by this release.
    """
    state, db_label = await get_schema_state(script, code_head)
    if state is SchemaState.AT_HEAD:
        logger.info("Database schema is at this image's head %s.", code_head)
    elif state is SchemaState.AHEAD:
        logger.warning(
            "Database revision %s is not known to this image (head %s). "
            "Assuming a newer image migrated it and starting anyway.",
            db_label,
            code_head,
        )
    else:
        # Logged once, by the caller that turns this into a failed startup.
        raise SchemaBehindError(
            f"Database revision {db_label} is behind this image's head "
            f"{code_head}; refusing to start. Run `alembic upgrade head` "
            f"against this database first."
        )


async def run_pending_migrations():
    """Brings the database to this image's head, or checks that it is there.

    With RUN_MIGRATIONS_ON_STARTUP (the default) this runs
    `alembic upgrade head` under the advisory lock first. With it off, nothing
    here takes the lock, spawns Alembic or runs DDL. Either way, startup then
    fails if the database is behind this image's head.
    """
    script = load_script_directory()
    code_head = get_code_head(script)

    if config_service.RUN_MIGRATIONS_ON_STARTUP:
        try:
            await upgrade_database()
        except MigrationUpgradeError:
            # An older image over a newer database fails here with "Can't
            # locate revision". Decide from the database rather than from
            # Alembic's wording: only a revision unknown to this image
            # excuses the failure, and the check below then warns.
            state, _ = await get_schema_state(script, code_head)
            if state is not SchemaState.AHEAD:
                raise
    else:
        logger.info(
            "RUN_MIGRATIONS_ON_STARTUP is false; skipping `alembic upgrade "
            "head` and checking the schema head only."
        )

    await check_schema_head(script, code_head)


async def upgrade_database():
    """Acquires a Postgres advisory lock and runs Alembic migrations.
    This ensures that only one instance runs migrations at a time.
    """
    logger.info("Attempting to run pending database migrations...")

    conn = None
    try:
        # We need a raw connection to execute the lock command and keep it open
        # while the subprocess runs.
        # Using the existing get_connection helper which returns an asyncpg
        # connection wrapped in SQLAlchemy's AsyncConnection if using
        # create_async_engine, BUT get_connection returns the raw asyncpg
        # connection from the Connector?
        # Let's check src/database.py again.
        # get_connection returns `conn` from `connector.connect_async`,
        # which IS an asyncpg connection.

        conn = await get_connection()

        # Acquire advisory lock
        # pg_advisory_lock waits until the lock is available.
        # We use transaction-level lock or session-level?
        # Since we are holding the connection, session-level is fine.
        logger.info("Acquiring advisory lock for migrations...")
        await conn.execute("SELECT pg_advisory_lock($1)", MIGRATION_LOCK_ID)
        logger.info("Advisory lock acquired.")

        # Run Alembic migrations in a subprocess
        # We use subprocess to avoid event loop conflicts with the running app
        # and to ensure a clean environment for Alembic.
        # Resolve alembic executable path relative to the current python
        # interpreter

        alembic_cmd = os.path.join(os.path.dirname(sys.executable), "alembic")

        logger.info("Running '%s upgrade head'...", alembic_cmd)
        process = await asyncio.create_subprocess_exec(
            alembic_cmd,
            "upgrade",
            "head",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        stdout, stderr = await process.communicate()

        if process.returncode == 0:
            # Combine stdout and stderr to check for migration actions
            # Alembic often logs to stderr by default
            full_output = (stdout.decode() if stdout else "") + (
                stderr.decode() if stderr else ""
            )

            if "Running upgrade" in full_output:
                logger.info("Migrations applied successfully.")
                logger.info("Alembic Output:\n%s", full_output.strip())
            else:
                logger.info(
                    "Database is already up to date. No pending migrations."
                )
                # We can still log the output at debug level if needed, or just
                # skip it to reduce noise
                logger.debug("Alembic Output:\n%s", full_output.strip())
        else:
            logger.error("Migrations failed.")
            if stdout:
                logger.info("Alembic Output:\n%s", stdout.decode().strip())
            if stderr:
                logger.error("Alembic Error:\n%s", stderr.decode().strip())
            raise MigrationUpgradeError("Database migrations failed.")

    except Exception as e:
        logger.error("Error during migration process: %s", e)
        raise
    finally:
        if conn:
            try:
                # Release advisory lock
                logger.info("Releasing advisory lock...")
                await conn.execute(
                    "SELECT pg_advisory_unlock($1)", MIGRATION_LOCK_ID
                )
                logger.info("Advisory lock released.")
            except Exception as e:
                logger.error("Error releasing advisory lock: %s", e)
            finally:
                try:
                    await conn.close()
                except Exception as e:
                    logger.error("Error closing database connection: %s", e)
