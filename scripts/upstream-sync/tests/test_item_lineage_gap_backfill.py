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
