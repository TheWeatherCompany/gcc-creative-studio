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

"""The cutover's lineage gap backfill derives edges as c8d4e2f1a9b0 does.

item_lineage_gap_backfill.sql carries a copy of the migration's INSERT, with
media_items swapped for the window's rows. If the two drift, rows created
during the cutover get edges with other roles or primary flags than every
row before them, and the invariant (which compares parents, not roles) would
not notice. Its behaviour on a real database is checked by
old_code_on_new_schema.sh.
"""

import ast
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
MIGRATION = (
    REPO
    / "backend"
    / "alembic"
    / "versions"
    / "c8d4e2f1a9b0_create_item_lineage_table.py"
)
GAP_SQL = REPO / "scripts" / "upstream-sync" / "item_lineage_gap_backfill.sql"

INSERT = re.compile(
    r"INSERT INTO item_lineage \(.*?FROM classified;", re.DOTALL
)


def _migration_backfill_sql() -> str:
    for node in ast.parse(MIGRATION.read_text(encoding="utf-8")).body:
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "BACKFILL_ITEM_LINEAGE_SQL"
        ):
            return ast.literal_eval(node.value)
    raise AssertionError(f"BACKFILL_ITEM_LINEAGE_SQL not found in {MIGRATION}")


def _without_comments(sql: str) -> str:
    """Drops -- and /* */ comments, so a commented-out guard does not count.

    The file has no string literal that contains either marker.
    """
    return re.sub(r"--[^\n]*", "", re.sub(r"/\*.*?\*/", "", sql, flags=re.DOTALL))


def _insert(sql: str) -> str:
    matches = INSERT.findall(sql)
    assert len(matches) == 1, "expected exactly one item_lineage INSERT"
    return " ".join(matches[0].split())


def test_gap_backfill_insert_is_the_migrations_on_the_windows_rows():
    """Only the source of the rows may differ from the migration's INSERT."""
    gap = _insert(GAP_SQL.read_text(encoding="utf-8"))
    assert gap.count("FROM _gap_media_items mi") == 2
    assert "FROM media_items" not in gap
    assert gap.replace("FROM _gap_media_items mi", "FROM media_items mi") == (
        _insert(_migration_backfill_sql())
    )


def test_gap_backfill_reads_only_the_windows_rows_without_edges_under_a_lock():
    """The guards that make it safe on a live table and on a rerun.

    Without the cutoff it would fill rows the invariant reports as backfill
    failures; without NOT EXISTS a rerun would duplicate every edge; without
    the lock taken first, a lineage write could land between the check and the
    insert.
    """
    sql = " ".join(_without_comments(GAP_SQL.read_text(encoding="utf-8")).split())
    lock = "LOCK TABLE item_lineage IN SHARE ROW EXCLUSIVE MODE;"
    temp = re.search(
        r"CREATE TEMP TABLE _gap_media_items ON COMMIT DROP AS (.*?);", sql
    )
    assert temp, "the CREATE TEMP TABLE _gap_media_items block is missing"
    assert lock in sql and sql.index(lock) < temp.start()
    rows = temp.group(1)
    assert "FROM media_items mi WHERE" in rows
    assert "mi.created_at >= :'lineage_cutoff'::timestamptz" in rows
    assert re.search(
        r"AND NOT EXISTS \( SELECT 1 FROM item_lineage il "
        r"WHERE il.child_type = 'media_item' AND il.child_id = mi.id \)",
        rows,
    )


def test_gap_backfill_runs_in_one_transaction_and_refuses_without_a_cutoff():
    """A dry run must roll back, and a missing cutoff must stop psql.

    Without BEGIN each statement commits on its own, so the dry run's ROLLBACK
    undoes nothing. Without RAISE EXCEPTION the \\warn alone lets psql go on.
    """
    sql = " ".join(_without_comments(GAP_SQL.read_text(encoding="utf-8")).split())
    assert "BEGIN;" in sql
    dry = re.search(r"\\if :\{\?dry_run\} ROLLBACK; .*?\\else COMMIT; \\endif", sql)
    assert dry, "ROLLBACK must be the dry_run branch and COMMIT the other"
    assert sql.index("BEGIN;") < dry.start()
    assert re.search(
        r"\\if :\{\?lineage_cutoff\} \\else .*?RAISE EXCEPTION .*?\\endif", sql
    )
    assert sql.index("RAISE EXCEPTION") < sql.index("BEGIN;")
