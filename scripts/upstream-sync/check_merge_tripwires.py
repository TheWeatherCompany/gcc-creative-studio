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

"""Fail when an upstream merge brings back a known prod breaker.

Usage:
    check_merge_tripwires.py [ROOT]

Each of these merges cleanly from upstream and breaks prod:
- a hardcoded `ip_type=IPTypes.<X>` at a Cloud SQL connector call site, which
  ignores DB_IP_TYPE (upstream dials PRIVATE; prod needs PUBLIC);
- `REGION_PLACEHOLDER` in `frontend/firebase.json`, which our deploy pipeline
  never substitutes, so Hosting rewrites point at a region that does not exist;
- more than one Alembic head, which makes `alembic upgrade head` refuse to run.

Prints one line per finding and exits 1 if there is any. Pure Python 3.12
standard library, so it runs without the backend's dependencies.
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path

CONNECTOR_GLOBS = (
    "backend/main.py",
    "backend/src/**/*.py",
    "backend/alembic/env.py",
    "backend/bootstrap/**/*.py",
)
HARDCODED_IP_TYPE = re.compile(r"\bip_type\s*=\s*IPTypes\.\w+")
FIREBASE_JSON = "frontend/firebase.json"
VERSIONS_DIR = "backend/alembic/versions"


def check_ip_types(root: Path) -> list[str]:
    findings = []
    for pattern in CONNECTOR_GLOBS:
        for path in sorted(root.glob(pattern)):
            text = path.read_text(encoding="utf-8")
            for match in HARDCODED_IP_TYPE.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                findings.append(
                    f"{path.relative_to(root)}:{line}: hardcoded "
                    f"`{match.group(0)}`; dial get_ip_type() so DB_IP_TYPE "
                    "applies"
                )
    return findings


def check_firebase_region(root: Path) -> list[str]:
    path = root / FIREBASE_JSON
    if not path.is_file():
        return [f"{FIREBASE_JSON}: missing"]
    if "REGION_PLACEHOLDER" in path.read_text(encoding="utf-8"):
        return [
            f"{FIREBASE_JSON}: REGION_PLACEHOLDER is never substituted by "
            "our deploy pipeline; keep the literal region"
        ]
    return []


def _literal(node: ast.expr | None) -> object:
    try:
        return ast.literal_eval(node) if node is not None else None
    except ValueError:
        return None


def _revision_ids(path: Path) -> tuple[str | None, list[str]]:
    """The file's `revision` and its `down_revision` parents."""
    revision, parents = None, []
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        elif isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        else:
            continue
        for target in targets:
            name = getattr(target, "id", None)
            if name == "revision":
                revision = _literal(value)
            elif name == "down_revision":
                down = _literal(value)
                if isinstance(down, str):
                    parents = [down]
                elif isinstance(down, (tuple, list)):
                    parents = list(down)
    return revision, parents


def check_alembic_heads(root: Path) -> list[str]:
    versions = root / VERSIONS_DIR
    files = sorted(p for p in versions.glob("*.py") if p.name != "__init__.py")
    revisions: set[str] = set()
    referenced: set[str] = set()
    findings = []
    for path in files:
        revision, parents = _revision_ids(path)
        if not isinstance(revision, str):
            findings.append(f"{path.relative_to(root)}: no readable revision")
            continue
        revisions.add(revision)
        referenced.update(parents)
    heads = sorted(revisions - referenced)
    if len(heads) != 1:
        findings.append(
            f"{VERSIONS_DIR}: {len(heads)} Alembic heads ({', '.join(heads)}); "
            "join them so `alembic upgrade head` can run"
        )
    return findings


CHECKS = (check_ip_types, check_firebase_region, check_alembic_heads)


def run(root: Path) -> list[str]:
    return [finding for check in CHECKS for finding in check(root)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("root", nargs="?", type=Path, default=Path("."))
    args = parser.parse_args(argv)
    findings = run(args.root)
    for finding in findings:
        print(finding)
    if not findings:
        print("check_merge_tripwires: no tripwire tripped")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
