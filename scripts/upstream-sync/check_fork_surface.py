#!/usr/bin/env python3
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

"""Checks that FORK_SURFACE.md names a guarding test for every row.

Every table in the file has a `Status` column and a `Guard` column.

Status: comma-separated tokens, each `main`, `P1 L<1-8>` or `P2 L<1-6>`
(where the entry lives: on main, in a Phase 1 layer, or in a Phase 2 layer).

Guard: one or more test files in backticks, each optionally followed by
`::test_name` (Python files only), for example
`backend/tests/jobs/test_job_routing.py::test_every_registered_job_binds`.
A file is a test if it is `test_*.py` under `backend/tests/` or
`scripts/upstream-sync/tests/`, or `*.spec.ts` under `frontend/src/`. A row
with nothing to test says `no test: <reason>` instead. Directories and globs
do not count: deleting one test out of a directory must turn the check red.

The section "Fork-owned paths with no decision yet" must hold no entries.

Usage: check_fork_surface.py [FORK_SURFACE.md]    exit 1 on any problem
"""

import re
import sys
from pathlib import Path

STATUS_TOKEN = re.compile(r"^(main|P1 L[1-8]|P2 L[1-6])$")
CITATION = re.compile(r"`([^`]+)`")
TEST_FILE = re.compile(
    r"^(?:(?:backend/tests|scripts/upstream-sync/tests)/(?:.+/)?test_[^/]+\.py"
    r"|frontend/src/(?:.+/)?[^/]+\.spec\.ts)$"
)
UNDECIDED_HEADING = "Fork-owned paths with no decision yet"


def split_row(line: str) -> list[str]:
    """Splits a Markdown table row on unescaped pipes outside backticks."""
    cells: list[str] = []
    current: list[str] = []
    in_code = False
    for char in line.strip().strip("|"):
        if char == "`":
            in_code = not in_code
        if char == "|" and not in_code:
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    cells.append("".join(current).strip())
    return cells


def check_citation(root: Path, citation: str) -> str | None:
    """Returns why a cited test does not hold up, or None if it does."""
    path, _, name = citation.partition("::")
    if any(char in path for char in "*?["):
        return f"`{path}` is a glob; cite the test files"
    if not TEST_FILE.match(path):
        return f"`{path}` is not a test file path"
    target = root / path
    if not target.is_file():
        return f"`{path}` does not exist"
    if name:
        if not path.endswith(".py"):
            return f"`{citation}`: `::name` is only supported on Python tests"
        if not re.search(
            rf"^\s*(?:async\s+)?def {re.escape(name)}\(",
            target.read_text(encoding="utf-8"),
            re.MULTILINE,
        ):
            return f"`{path}` has no test function `{name}`"
    return None


def check_row(root: Path, headers: list[str], cells: list[str]) -> list[str]:
    """Returns the problems with one table row."""
    label = cells[0][:60] if cells else "(empty row)"
    if len(cells) != len(headers):
        return [f"{label}: {len(cells)} cells, expected {len(headers)}"]
    row = dict(zip(headers, cells))
    problems = []

    status = row["Status"]
    tokens = [token.strip() for token in status.split(",")]
    for token in tokens:
        if not STATUS_TOKEN.match(token):
            problems.append(f"{label}: unknown status `{token}`")

    guard = row["Guard"]
    if guard.lower().startswith("no test:"):
        if not guard[len("no test:") :].strip():
            problems.append(f"{label}: `no test:` needs a reason")
        return problems
    citations = CITATION.findall(guard)
    if not citations:
        problems.append(f"{label}: no guard test cited")
    for citation in citations:
        problem = check_citation(root, citation)
        if problem:
            problems.append(f"{label}: {problem}")
    return problems


def check_fork_surface(text: str, root: Path) -> list[str]:
    """Returns every problem in a FORK_SURFACE.md body, checking paths in root."""
    problems: list[str] = []
    headers: list[str] | None = None
    section = ""
    rows_seen = 0
    undecided_entries = 0
    for line in text.splitlines():
        if line.startswith("#"):
            section = line.lstrip("#").strip()
            headers = None
            continue
        if section == UNDECIDED_HEADING and re.match(r"^\s*[-*] ", line):
            undecided_entries += 1
        if not line.lstrip().startswith("|"):
            headers = None
            continue
        cells = split_row(line)
        if headers is None:
            headers = cells
            for column in ("Status", "Guard"):
                if column not in headers:
                    problems.append(
                        f"table under '{section}' has no {column} column"
                    )
            continue
        if all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells):
            continue
        if "Status" in headers and "Guard" in headers:
            rows_seen += 1
            problems.extend(check_row(root, headers, cells))
    if undecided_entries:
        problems.append(
            f"'{UNDECIDED_HEADING}' still lists {undecided_entries} entries; "
            "move each into a table as kept, replaced by upstream's, or dropped"
        )
    if not rows_seen:
        problems.append("no table rows found")
    return problems


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else Path("FORK_SURFACE.md")
    problems = check_fork_surface(
        path.read_text(encoding="utf-8"), path.resolve().parent
    )
    for problem in problems:
        print(problem)
    print(f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
