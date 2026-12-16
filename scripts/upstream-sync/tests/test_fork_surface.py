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

"""Tests for check_fork_surface: every FORK_SURFACE.md row names a real test."""

from pathlib import Path

import pytest

import check_fork_surface

PY_TEST = "backend/tests/jobs/test_job_routing.py"
SPEC = "frontend/src/app/home/home.component.spec.ts"


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A repository holding one Python test file and one Angular spec."""
    for path, body in (
        (
            PY_TEST,
            "def test_sync():\n    pass\n\nasync def test_async():\n    pass\n",
        ),
        (SPEC, "describe('home', () => {});\n"),
    ):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    return tmp_path


def surface(*rows: str, extra: str = "") -> str:
    """A FORK_SURFACE.md body with one table of the given row strings."""
    table = "\n".join(
        [
            "| Path | What | Guard | Status |",
            "| --- | --- | --- | --- |",
            *rows,
        ]
    )
    return f"# Fork surface\n\n## Jobs\n\n{table}\n{extra}"


def row(guard: str, status: str = "P2 L3") -> str:
    """One table row with the given Guard and Status cells."""
    return f"| `backend/main.py` | wiring | {guard} | {status} |"


def test_cited_files_and_functions_that_exist_pass(tree: Path):
    """A row citing an existing file, function and spec has no problems."""
    text = surface(
        row(f"`{PY_TEST}::test_sync`, `{PY_TEST}::test_async`, `{SPEC}`"),
        row("no test: a Dockerfile has nothing to import", "main, P1 L3"),
    )
    assert check_fork_surface.check_fork_surface(text, tree) == []


def test_deleting_a_cited_test_file_fails(tree: Path):
    """The check goes red when a cited test file is removed."""
    text = surface(row(f"`{PY_TEST}`"))
    assert check_fork_surface.check_fork_surface(text, tree) == []

    (tree / PY_TEST).unlink()

    problems = check_fork_surface.check_fork_surface(text, tree)
    assert any(f"`{PY_TEST}` does not exist" in problem for problem in problems)


@pytest.mark.parametrize(
    ("guard", "status", "expected"),
    [
        pytest.param(
            f"`{PY_TEST}::test_gone`",
            "P2 L3",
            "no test function `test_gone`",
            id="function renamed away",
        ),
        pytest.param(
            f"`{SPEC}::home`",
            "P2 L5",
            "only supported on Python tests",
            id="name on a spec",
        ),
        pytest.param(
            "`backend/tests/jobs/`",
            "P2 L3",
            "is not a test file path",
            id="directory",
        ),
        pytest.param(
            "`backend/tests/jobs/test_*.py`",
            "P2 L3",
            "is a glob",
            id="glob",
        ),
        pytest.param(
            "`backend/main.py`",
            "P2 L3",
            "is not a test file path",
            id="source file, not a test",
        ),
        pytest.param("", "P2 L3", "no guard test cited", id="empty guard"),
        pytest.param("TBD", "P2 L3", "no guard test cited", id="prose guard"),
        pytest.param(
            "no test:",
            "P2 L3",
            "`no test:` needs a reason",
            id="no reason given",
        ),
        pytest.param(
            f"`{PY_TEST}`",
            "P2 auth-config",
            "unknown status `P2 auth-config`",
            id="pre-Phase-2 layer name",
        ),
        pytest.param(
            f"`{PY_TEST}`",
            "P2 L7",
            "unknown status `P2 L7`",
            id="no such layer",
        ),
        pytest.param(
            f"`{PY_TEST}`", "", "unknown status ``", id="empty status"
        ),
    ],
)
def test_a_row_that_does_not_hold_up_is_reported(
    tree: Path, guard: str, status: str, expected: str
):
    """Each way a row can fail to name a real test is reported by name."""
    problems = check_fork_surface.check_fork_surface(
        surface(row(guard, status)), tree
    )
    assert any(expected in problem for problem in problems), problems


def test_a_table_without_guard_and_status_columns_is_reported(tree: Path):
    """A table that never got the columns cannot pass by being skipped."""
    text = (
        "# Fork surface\n\n## Tooling\n\n"
        "| Path | What |\n| --- | --- |\n| `a` | b |\n"
    )
    problems = check_fork_surface.check_fork_surface(text, tree)
    assert "table under 'Tooling' has no Status column" in problems
    assert "table under 'Tooling' has no Guard column" in problems


def test_a_pipe_inside_backticks_stays_in_its_cell(tree: Path):
    """A `a | b` code span in a cell must not shift the Guard column."""
    text = surface(
        f"| `x | y` | wiring | `{PY_TEST}` | P2 L3 |",
    )
    assert check_fork_surface.check_fork_surface(text, tree) == []


def test_undecided_fork_owned_paths_are_reported(tree: Path):
    """Entries left under 'no decision yet' fail until moved into a table."""
    text = surface(
        row(f"`{PY_TEST}`"),
        extra=(
            "\n## Fork-owned paths with no decision yet\n\n"
            "- `backend/src/workbench/router.py`: restructured upstream.\n"
            "- `frontend/src/app/services/search/generation-job-tracker.ts`.\n"
        ),
    )
    problems = check_fork_surface.check_fork_surface(text, tree)
    assert any("still lists 2 entries" in problem for problem in problems)


def test_a_file_with_no_rows_is_reported(tree: Path):
    """An emptied FORK_SURFACE.md cannot pass by having nothing to check."""
    problems = check_fork_surface.check_fork_surface("# Fork surface\n", tree)
    assert "no table rows found" in problems


def test_fork_surface_names_tests_that_exist_on_this_branch():
    """Every row of the real FORK_SURFACE.md cites a test file and function
    that exists, uses a known layer, and no undecided path is left. Deleting
    or renaming a cited test turns this red until the row is changed."""
    repo = Path(__file__).resolve().parents[3]
    text = (repo / "FORK_SURFACE.md").read_text(encoding="utf-8")
    assert check_fork_surface.check_fork_surface(text, repo) == []
