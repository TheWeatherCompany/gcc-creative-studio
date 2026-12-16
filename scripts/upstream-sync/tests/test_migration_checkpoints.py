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

"""The Phase 3 migration checkpoints match the Alembic graph and the handoff doc.

The checkpoint list lives in scripts/upstream-sync/old_code_on_new_schema.sh and
in docs/phase-3-handoff.md. A new migration, a re-parented one, or an edit to
only one of the two lists would make the rehearsal run something other than
what the handoff says, with no error until the cutover.
"""

import ast
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
VERSIONS = REPO / "backend" / "alembic" / "versions"
SCRIPT = REPO / "scripts" / "upstream-sync" / "old_code_on_new_schema.sh"
HANDOFF = REPO / "docs" / "phase-3-handoff.md"

REVISION = re.compile(r"`([0-9a-f]{12})`")


def read_graph() -> dict[str, tuple[str, ...]]:
    """Maps each revision to its parents by reading the migration files."""
    graph: dict[str, tuple[str, ...]] = {}
    for path in VERSIONS.glob("*.py"):
        values: dict[str, object] = {}
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.Assign):
                name, value = node.targets[0], node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                name, value = node.target, node.value
            else:
                continue
            if isinstance(name, ast.Name) and name.id in (
                "revision",
                "down_revision",
            ):
                values[name.id] = ast.literal_eval(value)
        parents = values["down_revision"]
        if parents is None:
            parents = ()
        elif isinstance(parents, str):
            parents = (parents,)
        graph[str(values["revision"])] = tuple(parents)
    return graph


def ancestors(graph: dict[str, tuple[str, ...]], revision: str) -> set[str]:
    """Every revision that must be applied before this one."""
    found: set[str] = set()
    stack = list(graph[revision])
    while stack:
        parent = stack.pop()
        if parent not in found:
            found.add(parent)
            stack.extend(graph[parent])
    return found


def script_checkpoints() -> tuple[str, list[str]]:
    """The start revision and the checkpoint array in the rehearsal script."""
    text = SCRIPT.read_text(encoding="utf-8")
    start = re.search(r'^START_REVISION="([0-9a-f]{12})"$', text, re.MULTILINE)
    block = re.search(
        r"^CHECKPOINTS=\(\n(.*?)^\)$", text, re.MULTILINE | re.DOTALL
    )
    assert (
        start and block
    ), "START_REVISION or CHECKPOINTS not found in the script"
    items = [
        line.split("#")[0].strip()
        for line in block.group(1).splitlines()
        if line.split("#")[0].strip()
    ]
    return start.group(1), items


def handoff_steps() -> list[tuple[str, set[str]]]:
    """(upgrade-to revision, revisions it applies) per row of the doc's table."""
    steps = []
    for line in HANDOFF.read_text(encoding="utf-8").splitlines():
        match = re.match(
            r"^\|\s*(\d+)\s*\|\s*`([0-9a-f]{12})`\s*\|([^|]*)\|", line
        )
        if match:
            steps.append(
                (match.group(2), set(REVISION.findall(match.group(3))))
            )
    return steps


def applied_per_step(
    graph: dict[str, tuple[str, ...]], start: str, checkpoints: list[str]
) -> list[set[str]]:
    """The revisions each `alembic upgrade <checkpoint>` newly applies."""
    done = {start} | ancestors(graph, start)
    result = []
    for checkpoint in checkpoints:
        needed = ({checkpoint} | ancestors(graph, checkpoint)) - done
        result.append(needed)
        done |= needed
    return result


@pytest.fixture(name="graph")
def graph_fixture() -> dict[str, tuple[str, ...]]:
    """The Alembic revision graph of this checkout."""
    return read_graph()


def test_script_and_handoff_list_the_same_checkpoints_in_order():
    """The doc and the script must not drift: one list, two places."""
    _, in_script = script_checkpoints()
    in_doc = [revision for revision, _ in handoff_steps()]
    assert in_script, "no checkpoints found in the script"
    assert in_doc == in_script


def test_checkpoints_walk_the_graph_to_its_only_head(graph):
    """Each stop is ahead of the last, the first is past prod, the last is head."""
    start, checkpoints = script_checkpoints()
    children = {parent for parents in graph.values() for parent in parents}
    heads = [revision for revision in graph if revision not in children]
    assert heads == [checkpoints[-1]]
    assert start in ancestors(graph, checkpoints[0])
    for earlier, later in zip(checkpoints, checkpoints[1:]):
        assert earlier in ancestors(
            graph, later
        ), f"{later} does not follow {earlier}"


def test_handoff_names_the_revisions_each_step_applies(graph):
    """The doc's 'Applies' column is what Alembic will do at each stop."""
    start, checkpoints = script_checkpoints()
    computed = applied_per_step(graph, start, checkpoints)
    assert [applied for _, applied in handoff_steps()] == computed


def test_the_lossy_revision_is_a_step_of_its_own(graph):
    """31a0c8217a51 rewrites rows and cannot be downgraded losslessly."""
    start, checkpoints = script_checkpoints()
    by_checkpoint = dict(
        zip(checkpoints, applied_per_step(graph, start, checkpoints))
    )
    assert by_checkpoint["31a0c8217a51"] == {"31a0c8217a51"}


def test_the_users_index_and_the_nb3_columns_go_last(graph):
    """The plan puts b3d9f7e2a1c6 and d4f9a2b7c1e3 at the end, one per step."""
    start, checkpoints = script_checkpoints()
    last_two = applied_per_step(graph, start, checkpoints)[-2:]
    assert checkpoints[-2:] == ["b3d9f7e2a1c6", "d4f9a2b7c1e3"]
    assert last_two == [{"b3d9f7e2a1c6"}, {"d4f9a2b7c1e3"}]


def test_the_folders_tie_in_is_in_the_first_step(graph):
    """Stopping before d4e5f6a7b8c9 leaves unified_gallery_view without folder_id.

    Upstream's view rebuilds drop the column the old ORM selects; the tie-in
    revision puts it back, so the old gallery works again only from there.
    """
    start, checkpoints = script_checkpoints()
    first = applied_per_step(graph, start, checkpoints)[0]
    assert "d4e5f6a7b8c9" in first


def test_handoff_prose_names_the_graphs_head_and_counts(graph):
    """The sentences an operator reads and checks prod against must not go stale.

    The head the doc says the database ends at, the number of new revisions and
    the number of steps are free text, so a new migration would otherwise leave
    them wrong while every table test still passes.
    """
    text = HANDOFF.read_text(encoding="utf-8")
    start, checkpoints = script_checkpoints()
    children = {parent for parents in graph.values() for parent in parents}
    (head,) = [revision for revision in graph if revision not in children]
    new_revisions = len(graph) - len({start} | ancestors(graph, start))

    assert f"one head, `{head}`" in text
    assert f"{new_revisions} revision files are new" in text
    assert re.findall(r"prints `([0-9a-f]{12}) \(head\)`", text) == [head]
    assert re.findall(r"returns only `([0-9a-f]{12})`", text) == [head]
    step_counts = re.findall(
        r"\b(\d+) (?:migration )?(?:steps|checkpoints)\b", text
    )
    assert step_counts
    assert set(step_counts) == {str(len(checkpoints))}
