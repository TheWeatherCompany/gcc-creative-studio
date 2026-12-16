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
"""Fixture tests for check_merge_tripwires."""

from pathlib import Path

import pytest

import check_merge_tripwires

DATABASE_OK = """from google.cloud.sql.connector import IPTypes


def get_ip_type() -> IPTypes:
    return IPTypes[config_service.DB_IP_TYPE]


async def get_connection():
    return await connector.connect_async(name, "asyncpg", ip_type=get_ip_type())
"""

FIREBASE_OK = '{"hosting": {"rewrites": [{"run": {"region": "us-central1"}}]}}'


def _revision(revision: str, down: str) -> str:
    return (
        "from typing import Union\n\n"
        f'revision: str = "{revision}"\n'
        f"down_revision: Union[str, None] = {down}\n"
    )


TREE_OK = {
    "backend/src/database.py": DATABASE_OK,
    "backend/alembic/env.py": DATABASE_OK,
    "frontend/firebase.json": FIREBASE_OK,
    "backend/alembic/versions/a_first.py": _revision("a", "None"),
    "backend/alembic/versions/b_ours.py": _revision("b", '"a"'),
    "backend/alembic/versions/c_upstream.py": _revision("c", '"a"'),
    "backend/alembic/versions/d_tie_in.py": _revision("d", '("c", "b")'),
}


def _build(tmp_path: Path, changes: dict[str, str | None] | None = None) -> Path:
    """TREE_OK with `changes` applied; None deletes a file."""
    files = dict(TREE_OK)
    for path, content in (changes or {}).items():
        if content is None:
            files.pop(path)
        else:
            files[path] = content
    for path, content in files.items():
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return tmp_path


def test_a_clean_tree_trips_nothing(tmp_path):
    """The fixtures below each break exactly one thing in this tree."""
    assert check_merge_tripwires.run(_build(tmp_path)) == []
    assert check_merge_tripwires.main([str(tmp_path)]) == 0


@pytest.mark.parametrize(
    "path",
    ["backend/src/database.py", "backend/alembic/env.py"],
)
@pytest.mark.parametrize("ip_type", ["PRIVATE", "PUBLIC"])
def test_a_hardcoded_ip_type_at_a_connector_call_site_trips(
    tmp_path, path, ip_type
):
    """Upstream's files dial IPTypes.PRIVATE; any literal ignores DB_IP_TYPE."""
    hardcoded = DATABASE_OK.replace(
        "ip_type=get_ip_type()", f"ip_type=IPTypes.{ip_type}"
    )
    root = _build(tmp_path, {path: hardcoded})

    findings = check_merge_tripwires.run(root)

    assert findings == [
        f"{path}:9: hardcoded `ip_type=IPTypes.{ip_type}`; dial "
        "get_ip_type() so DB_IP_TYPE applies"
    ]
    assert check_merge_tripwires.main([str(root)]) == 1


def test_region_placeholder_in_firebase_json_trips(tmp_path):
    """Upstream's firebase.json carries a placeholder our deploy never fills."""
    root = _build(
        tmp_path,
        {
            "frontend/firebase.json": FIREBASE_OK.replace(
                "us-central1", "REGION_PLACEHOLDER"
            )
        },
    )
    assert check_merge_tripwires.run(root) == [
        "frontend/firebase.json: REGION_PLACEHOLDER is never substituted by "
        "our deploy pipeline; keep the literal region"
    ]


def test_a_missing_firebase_json_trips_rather_than_passing(tmp_path):
    """A deleted or moved file must not make the check pass vacuously."""
    root = _build(tmp_path, {"frontend/firebase.json": None})
    assert check_merge_tripwires.run(root) == ["frontend/firebase.json: missing"]


def test_two_alembic_heads_trip(tmp_path):
    """A merge without the tie-in leaves our branch as a second head."""
    root = _build(
        tmp_path,
        {"backend/alembic/versions/d_tie_in.py": _revision("d", '"c"')},
    )
    assert check_merge_tripwires.run(root) == [
        "backend/alembic/versions: 2 Alembic heads (b, d); join them so "
        "`alembic upgrade head` can run"
    ]


def test_an_unreadable_revision_file_trips(tmp_path):
    """A revision id the check cannot read would hide a head."""
    root = _build(
        tmp_path,
        {"backend/alembic/versions/e_odd.py": "revision = make_id()\n"},
    )
    assert check_merge_tripwires.run(root) == [
        "backend/alembic/versions/e_odd.py: no readable revision"
    ]

