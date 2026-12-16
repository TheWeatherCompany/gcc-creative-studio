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
"""Guards the tie-in between our Alembic history and upstream's.

Upstream's ``d4e5f6a7b8c9`` revises both ``7a8b9c0d1e2f`` (upstream) and our
``651c4819409e``, so prod (at ``651c4819409e``) upgrades along upstream's
graph to a single head. The schema test proves that path ends in the same
schema as a fresh database. It needs an embedded Postgres from ``pgserver``,
which is not a project dependency, so it skips unless run with
``uv run --with pgserver pytest tests/alembic/test_fork_tie_in.py``.
"""

import asyncio
import difflib
import os
import socket
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from tests.postgres_harness import (
    connect_throwaway_db,
    in_worker_thread,
    recreate_throwaway_db,
    run_alembic_upgrade,
)

BACKEND_DIR = Path(__file__).resolve().parents[2]
HEAD = "d4f9a2b7c1e3"
PROD_REVISION = "651c4819409e"
FAVORITES_REVISION = "d1e2f3a4b5c6"
FRESH_DB = "tie_in_fresh"
PROD_SHAPED_DB = "tie_in_prod_shaped"


def _script() -> ScriptDirectory:
    cfg = Config()
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    return ScriptDirectory.from_config(cfg)


def test_single_head_descends_from_both_fork_revisions():
    """Our folders and favorites revisions sit below upstream's one head.

    Without the tie-in tuple, 651c4819409e is a second head and
    `alembic upgrade head` refuses to run on prod.
    """
    script = _script()
    assert script.get_heads() == [HEAD]

    ancestry = {rev.revision for rev in script.iterate_revisions(HEAD, "base")}
    assert PROD_REVISION in ancestry
    assert FAVORITES_REVISION in ancestry


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def embedded_postgres(tmp_path_factory) -> Iterator[Path]:
    """A throwaway Postgres on a loopback TCP port, stopped in `finally`."""
    pgserver = pytest.importorskip("pgserver")
    bin_dir = Path(pgserver.__file__).parent / "pginstall" / "bin"
    data_dir = tmp_path_factory.mktemp("tie_in_pg") / "data"
    port = _free_port()
    subprocess.run(
        [
            str(bin_dir / "initdb"),
            "-D",
            str(data_dir),
            "-U",
            "postgres",
            "--auth=trust",
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            str(bin_dir / "pg_ctl"),
            "start",
            "-w",
            "-D",
            str(data_dir),
            "-l",
            str(data_dir.parent / "server.log"),
            "-o",
            f"-c listen_addresses=127.0.0.1 -p {port} "
            "-c unix_socket_directories=''",
        ],
        check=True,
        capture_output=True,
    )
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("DB_HOST", "127.0.0.1")
            mp.setenv("DB_PORT", str(port))
            mp.setenv("DB_USER", "postgres")
            mp.setenv("DB_PASS", "")
            yield bin_dir
    finally:
        subprocess.run(
            [
                str(bin_dir / "pg_ctl"),
                "stop",
                "-D",
                str(data_dir),
                "-m",
                "fast",
            ],
            check=False,
            capture_output=True,
        )


def _run(coro) -> None:
    in_worker_thread(asyncio.run, coro)


async def _seed_prod_shaped(db_name: str) -> None:
    """Rows of every kind prod holds at 651c4819409e.

    The Nano Banana 3 row is written the way our generate_content routing
    (#119) wrote it: model `gemini-nano-banana-3`, none of upstream's NB3
    columns, which only exist after d4f9a2b7c1e3.
    """
    conn = await connect_throwaway_db(db_name)
    try:
        user_id = await conn.fetchval(
            "INSERT INTO users (email, roles, name, picture) "
            "VALUES ('a@example.com', ARRAY['user'], 'A', '') RETURNING id"
        )
        workspace_id = await conn.fetchval(
            "INSERT INTO workspaces (name, owner_id, scope) "
            "VALUES ('Team', $1, 'public') RETURNING id",
            user_id,
        )
        await conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role) "
            "VALUES ($1, $2, 'owner')",
            workspace_id,
            user_id,
        )
        root = await conn.fetchval(
            "INSERT INTO folders (workspace_id, user_id, user_email, name) "
            "VALUES ($1, $2, 'a@example.com', 'Root') RETURNING id",
            workspace_id,
            user_id,
        )
        child = await conn.fetchval(
            "INSERT INTO folders "
            "(workspace_id, user_id, user_email, name, parent_id) "
            "VALUES ($1, $2, 'a@example.com', 'Child', $3) RETURNING id",
            workspace_id,
            user_id,
            root,
        )
        media_ids = []
        for mime_type, model in (
            ("image/png", "gemini-3-pro-image"),
            ("image/png", "gemini-nano-banana-3"),
            ("video/mp4", "gemini-omni-1.2-flash"),
            ("audio/mpeg", "lyria-002"),
        ):
            media_ids.append(
                await conn.fetchval(
                    "INSERT INTO media_items (workspace_id, user_id, "
                    "user_email, folder_id, mime_type, model, aspect_ratio, "
                    "status, gcs_uris, thumbnail_uris, prompt) "
                    "VALUES ($1, $2, 'a@example.com', $3, $4, $5, '1:1', "
                    "'completed', ARRAY['gs://b/o'], ARRAY['gs://b/t'], "
                    "'a prompt') RETURNING id",
                    workspace_id,
                    user_id,
                    child,
                    mime_type,
                    model,
                )
            )
        await conn.execute(
            "INSERT INTO source_assets (workspace_id, user_id, gcs_uri, "
            "original_filename, mime_type, aspect_ratio, file_hash, scope, "
            "asset_type, folder_id) VALUES ($1, $2, 'gs://b/s', 's.png', "
            "'image/png', '1:1', 'hash', 'private', 'generic_image', $3)",
            workspace_id,
            user_id,
            root,
        )
        for media_id in media_ids:
            await conn.execute(
                "INSERT INTO media_item_favorites (user_id, media_item_id) "
                "VALUES ($1, $2)",
                user_id,
                media_id,
            )
    finally:
        await conn.close()


def _schema_dump(bin_dir: Path, db_name: str) -> list[str]:
    result = subprocess.run(
        [
            str(bin_dir / "pg_dump"),
            "--schema-only",
            "--no-owner",
            "--no-privileges",
            "-h",
            os.environ["DB_HOST"],
            "-p",
            os.environ["DB_PORT"],
            "-U",
            os.environ["DB_USER"],
            db_name,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    # Newer pg_dump builds add a random \restrict key per run.
    lines = [
        line
        for line in result.stdout.splitlines()
        if not line.startswith(("\\restrict", "\\unrestrict"))
    ]
    return _ignore_column_order(lines)


def _ignore_column_order(lines: list[str]) -> list[str]:
    """Sorts the column lines of each CREATE TABLE body.

    Prod added `folder_id` (651c4819409e) before upstream's `titles`,
    `descriptions` and `external_url`; a fresh database adds it after them.
    Only the ordinal position differs, and nothing reads these tables by
    position, so position is the one thing this comparison ignores.
    """
    normalized: list[str] = []
    body: list[str] | None = None
    for line in lines:
        if body is not None:
            if line == ");":
                normalized.extend(sorted(body))
                normalized.append(line)
                body = None
            else:
                body.append(line.rstrip(","))
        else:
            normalized.append(line)
            if line.startswith("CREATE TABLE ") and line.endswith("("):
                body = []
    return normalized


def test_prod_shaped_upgrade_matches_a_fresh_schema(embedded_postgres):
    """Prod's path to head ends in the same schema as a fresh database.

    Prod upgrades from 651c4819409e with live rows; a fresh database runs the
    whole graph. A data-dependent migration step, or a tie-in that applies
    upstream's folders DDL in a different order, shows up as a schema diff.
    """
    _run(recreate_throwaway_db(FRESH_DB))
    run_alembic_upgrade(FRESH_DB, "head")

    _run(recreate_throwaway_db(PROD_SHAPED_DB))
    run_alembic_upgrade(PROD_SHAPED_DB, PROD_REVISION)
    _run(_seed_prod_shaped(PROD_SHAPED_DB))
    run_alembic_upgrade(PROD_SHAPED_DB, "head")

    fresh = _schema_dump(embedded_postgres, FRESH_DB)
    prod_shaped = _schema_dump(embedded_postgres, PROD_SHAPED_DB)

    diff = "\n".join(
        difflib.unified_diff(fresh, prod_shaped, "fresh", "prod-shaped", n=2)
    )
    assert not diff, diff
