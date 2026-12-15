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

"""Report every upstream change that can break us, conflicting or not.

Usage:
    hazard_scan.py <ours-ref> <upstream-ref> [--out report.md] [--repo PATH]
                   [--rename-threshold PCT]

A clean `git merge` says nothing about a changed default, a renamed Cloud Build
substitution or a call shape that no longer matches the job seam. This script
compares two refs (never checking either out) and lists the changes that bit
past syncs, in ten categories, each with `path:line` on the upstream side and
the matching line on ours where one exists.

Pure Python 3.12 standard library plus git.
"""

from __future__ import annotations

import argparse
import ast
import dataclasses
import difflib
import re
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from pathlib import Path, PurePosixPath

OURS = "ours"
UPSTREAM = "upstream"

CATEGORY_TITLES = {
    1: "Settings and defaults (`config_service.py`)",
    2: "Cloud Build substitutions, secrets and placeholders",
    3: "Cloud SQL `IPTypes`",
    4: "Dockerfile `USER` and base images",
    5: "Model IDs",
    6: "Auth headers and token types",
    7: "`executor.submit(` call sites and job signatures",
    8: "`.github/` workflows",
    9: "Alembic revisions",
    10: "Deleted, new and renamed directories",
}

TEXT_EXTENSIONS = {
    ".py",
    ".ts",
    ".js",
    ".json",
    ".yaml",
    ".yml",
    ".tf",
    ".tfvars",
    ".sh",
    ".html",
    ".toml",
    ".example",
    ".cfg",
    ".ini",
}
MAX_BLOB_BYTES = 2_000_000
SNIPPET_WIDTH = 150
PER_FILE_CAP = 25
PAIR_RATIO = 0.8
LOW_CONTENT_LINES = 20

CONFIG_SERVICE_PATH = "backend/src/config/config_service.py"

SUBSTITUTION_RE = re.compile(r"(?<![A-Za-z0-9])(_[A-Z][A-Z0-9_]{2,})\b")
PLACEHOLDER_RE = re.compile(r"\b([A-Z][A-Z0-9_]*_PLACEHOLDER)\b")
SECRET_VERSION_RE = re.compile(r"secrets/([A-Za-z0-9_-]+)/versions")
FIREBASE_REGION_RE = re.compile(r'"region"\s*:\s*"([^"]+)"')
BUILDER_NAME_RE = re.compile(r"^\s*-?\s*name:\s*['\"]?([^'\"\s#]+)")

IPTYPE_RE = re.compile(
    r"\bIPTypes\b|\bip_type\b|\bDB_IP_TYPE\b|\bipv4_enabled\b|\bprivate_network\b"
)
# What a call site passes as the IP type: the enum member, or the setting helper.
IPTYPE_VALUE_RE = re.compile(r"IPTypes\.\w+|get_ip_type\(\)")

MODEL_ID_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])"
    r"((?:gemini|veo|imagen|lyria|virtual-try-on|text-embedding|textembedding-gecko"
    r"|chirp|nano-banana|claude)-[A-Za-z0-9._@-]*[0-9][A-Za-z0-9._@-]*)"
)
MODEL_ID_EXCLUDED_NAME_RE = re.compile(r"^(test_.*|conftest\.py|.*\.spec\.ts)$")

AUTH_RE = re.compile(
    r"\bauthorization\b|\bbearer\b|x-serverless-authorization|x-goog-[a-z-]+"
    r"|x-forwarded-authorization|www-authenticate|\bid_?token\b|\baccess_?token\b"
    r"|\brefresh_?token\b|\bverify_(?:oauth2|firebase)_token\b|\bverify_id_token\b"
    r"|\btoken_?type\b|\boidc\b|\bjwks?\b|\bjwt\.decode\b",
    re.IGNORECASE,
)

USES_RE = re.compile(
    r"^\s*-?\s*uses:\s*['\"]?([^\s'\"#]+)['\"]?(?:\s*#\s*(.*))?$"
)
PERMISSION_RE = re.compile(r"^\s+([a-z-]+):\s*write\s*$")
CRON_RE = re.compile(r"^\s*-?\s*cron:\s*[\"']?([^\"'#]+?)[\"']?\s*(?:#.*)?$")
WORKFLOW_SECRET_RE = re.compile(r"\$\{\{\s*(secrets|vars)\.([A-Za-z0-9_]+)")
SHA_RE = re.compile(r"[0-9a-f]{40}")
TRIGGER_NAME_RE = re.compile(r"^(\s+)([A-Za-z_][A-Za-z0-9_-]*):")

VIEW_RE = re.compile(
    r"(?i)\b(?:create\s+(?:or\s+replace\s+)?(?:materialized\s+)?view"
    r"|drop\s+(?:materialized\s+)?view|refresh\s+materialized\s+view"
    r"|op\.(?:create|drop)_view)\b"
)
VERSIONS_DIR_RE = re.compile(r"(?:^|/)alembic/versions/[^/]+\.py$")


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Loc:
    """A place in one of the two refs."""

    path: str
    line: int | None = None

    def __str__(self) -> str:
        return f"{self.path}:{self.line}" if self.line else self.path


@dataclasses.dataclass
class Finding:
    """One reportable difference between the two refs."""

    category: int
    kind: str  # added | removed | changed | note
    title: str
    upstream: Loc | None = None
    upstream_text: str = ""
    ours: Loc | None = None
    ours_text: str = ""
    note: str = ""
    width: int = SNIPPET_WIDTH


@dataclasses.dataclass(frozen=True)
class Item:
    """A keyed fact extracted from one file."""

    key: str
    value: str | None
    line: int
    text: str


@dataclasses.dataclass(frozen=True)
class Change:
    """One path that differs between the refs."""

    status: str  # A | D | M | T
    path: str


@dataclasses.dataclass(frozen=True)
class Rename:
    score: int
    old: str
    new: str


class ScanError(Exception):
    """A git failure that should end the run with a readable message."""


# ---------------------------------------------------------------------------
# Git access (read-only, nothing is ever checked out)
# ---------------------------------------------------------------------------


class Git:
    """Reads two refs of one repository."""

    def __init__(self, repo: Path):
        self.repo = repo
        self._batch: subprocess.Popen[bytes] | None = None
        self._cache: dict[tuple[str, str], str | None] = {}

    def run(self, *args: str) -> bytes:
        proc = subprocess.run(
            ["git", "-C", str(self.repo), *args],
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            detail = proc.stderr.decode("utf-8", "replace").strip()
            raise ScanError(f"git {' '.join(args)} failed: {detail}")
        return proc.stdout

    def text(self, *args: str) -> str:
        return self.run(*args).decode("utf-8", "replace")

    def resolve(self, ref: str) -> str:
        try:
            return self.text(
                "rev-parse", "--verify", f"{ref}^{{commit}}"
            ).strip()
        except ScanError:
            raise ScanError(f"unknown ref: {ref}") from None

    def short(self, ref: str) -> str:
        return self.text("rev-parse", "--short=7", f"{ref}^{{commit}}").strip()

    def changes(self, ours: str, upstream: str) -> list[Change]:
        raw = self.run(
            "diff", "--name-status", "--no-renames", "-z", ours, upstream
        )
        parts = raw.decode("utf-8", "replace").split("\0")
        out = []
        for i in range(0, len(parts) - 1, 2):
            out.append(Change(parts[i][:1], parts[i + 1]))
        return sorted(out, key=lambda c: c.path)

    def numstat(self, ours: str, upstream: str) -> dict[str, tuple[int, int]]:
        raw = self.run(
            "diff", "--numstat", "--no-renames", "-z", ours, upstream
        )
        out = {}
        for entry in raw.decode("utf-8", "replace").split("\0"):
            fields = entry.split("\t", 2)
            if len(fields) == 3 and fields[0].isdigit() and fields[1].isdigit():
                out[fields[2]] = (int(fields[0]), int(fields[1]))
        return out

    def renames(self, ours: str, upstream: str, threshold: int) -> list[Rename]:
        raw = self.run(
            "diff", "--name-status", f"-M{threshold}%", "-z", ours, upstream
        )
        parts = raw.decode("utf-8", "replace").split("\0")
        out = []
        i = 0
        while i < len(parts) - 1:
            status = parts[i]
            if status.startswith("R") and i + 2 < len(parts):
                out.append(
                    Rename(int(status[1:] or 0), parts[i + 1], parts[i + 2])
                )
                i += 3
            else:
                i += 2
        return sorted(out, key=lambda r: (r.old, r.new))

    def files(self, ref: str) -> list[str]:
        raw = self.run("ls-tree", "-r", "--name-only", "-z", ref)
        return [p for p in raw.decode("utf-8", "replace").split("\0") if p]

    def blob(self, ref: str, path: str) -> str | None:
        """File text at a ref; None when missing, binary or very large."""
        key = (ref, path)
        if key in self._cache:
            return self._cache[key]
        value = self._read(ref, path)
        self._cache[key] = value
        return value

    def _read(self, ref: str, path: str) -> str | None:
        if self._batch is None:
            self._batch = subprocess.Popen(
                ["git", "-C", str(self.repo), "cat-file", "--batch"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        assert self._batch.stdin and self._batch.stdout
        self._batch.stdin.write(f"{ref}:{path}\n".encode())
        self._batch.stdin.flush()
        header = self._batch.stdout.readline().decode().split()
        if len(header) != 3 or header[1] != "blob":
            return None
        size = int(header[2])
        data = self._batch.stdout.read(size + 1)[:size]
        if size > MAX_BLOB_BYTES or b"\0" in data[:8000]:
            return None
        return data.decode("utf-8", "replace")

    def close(self) -> None:
        if self._batch is not None:
            assert self._batch.stdin and self._batch.stdout
            self._batch.stdin.close()
            self._batch.stdout.close()
            self._batch.wait()
            self._batch = None


class Scan:
    """The two refs, what differs between them, and cached file reads."""

    def __init__(
        self, git: Git, ours: str, upstream: str, rename_threshold: int = 50
    ):
        self.git = git
        self.refs = {OURS: ours, UPSTREAM: upstream}
        self.rename_threshold = rename_threshold
        self.changes = git.changes(ours, upstream)
        self.numstat = git.numstat(ours, upstream)
        self._renames: list[Rename] | None = None

    def text(self, side: str, path: str) -> str | None:
        return self.git.blob(self.refs[side], path)

    def renames(self) -> list[Rename]:
        if self._renames is None:
            self._renames = self.git.renames(
                self.refs[OURS], self.refs[UPSTREAM], self.rename_threshold
            )
        return self._renames

    def files(self, side: str) -> list[str]:
        return self.git.files(self.refs[side])

    def texts(self, path: str) -> tuple[str | None, str | None]:
        return self.text(OURS, path), self.text(UPSTREAM, path)

    def changed_paths(self, accept: Callable[[str], bool]) -> list[str]:
        return [c.path for c in self.changes if accept(c.path)]


# ---------------------------------------------------------------------------
# Rendering helpers
# ---------------------------------------------------------------------------


def clean(text: str) -> str:
    """Strip characters the project bans from prose (em and en dashes)."""
    return text.replace("\u2014", "-").replace("\u2013", "-")


def snippet(text: str, width: int = SNIPPET_WIDTH) -> str:
    text = clean(" ".join(text.split()))
    if len(text) > width:
        text = text[: width - 3] + "..."
    return text


def code(text: str, width: int = SNIPPET_WIDTH) -> str:
    text = snippet(text, width)
    if "`" in text:
        return f"`` {text} ``"
    return f"`{text}`"


def is_test_path(path: str) -> bool:
    parts = PurePosixPath(path).parts
    name = parts[-1]
    return bool(
        "tests" in parts
        or "test" in parts
        or MODEL_ID_EXCLUDED_NAME_RE.match(name)
        or name.endswith((".spec.ts", ".test.ts"))
    )


def suffix(path: str) -> str:
    return PurePosixPath(path).suffix.lower()


# ---------------------------------------------------------------------------
# Generic comparison helpers
# ---------------------------------------------------------------------------


def join_notes(*notes: str) -> str:
    return "; ".join(n for n in notes if n)


def other_values(items: list[Item]) -> str:
    """Name every value when one key carries several (two USER lines, say)."""
    values = list(dict.fromkeys(i.value for i in items if i.value is not None))
    return f"values: {', '.join(values)}" if len(values) > 1 else ""


def diff_items(
    category: int,
    path: str,
    ours: list[Item],
    upstream: list[Item],
    label: Callable[[str], str] = lambda key: key,
    note_for: Callable[[Item | None, Item | None], str] = lambda o, u: "",
) -> list[Finding]:
    """Compare keyed facts: a key on one side only, or with different values."""
    by_key: dict[str, dict[str, list[Item]]] = defaultdict(
        lambda: {OURS: [], UPSTREAM: []}
    )
    order: list[str] = []
    for side, items in ((UPSTREAM, upstream), (OURS, ours)):
        for item in items:
            if item.key not in by_key:
                order.append(item.key)
            by_key[item.key][side].append(item)
    findings = []
    for key in order:
        o_items, u_items = by_key[key][OURS], by_key[key][UPSTREAM]
        if not o_items:
            u = u_items[0]
            findings.append(
                Finding(
                    category,
                    "added",
                    label(key),
                    upstream=Loc(path, u.line),
                    upstream_text=u.text,
                    note=join_notes(note_for(None, u), other_values(u_items)),
                )
            )
        elif not u_items:
            o = o_items[0]
            findings.append(
                Finding(
                    category,
                    "removed",
                    label(key),
                    ours=Loc(path, o.line),
                    ours_text=o.text,
                    note=join_notes(note_for(o, None), other_values(o_items)),
                )
            )
        else:
            o_vals = {i.value for i in o_items}
            u_vals = {i.value for i in u_items}
            if o_vals == u_vals:
                continue
            o = next((i for i in o_items if i.value not in u_vals), o_items[0])
            u = next((i for i in u_items if i.value not in o_vals), u_items[0])
            findings.append(
                Finding(
                    category,
                    "changed",
                    label(key),
                    upstream=Loc(path, u.line),
                    upstream_text=u.text,
                    ours=Loc(path, o.line),
                    ours_text=o.text,
                    note=note_for(o, u),
                )
            )
    return findings


def docstring_lines(text: str) -> set[int]:
    """Lines of a Python file that sit inside a bare string statement."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return set()
    lines: set[int] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            lines.update(
                range(node.lineno, (node.end_lineno or node.lineno) + 1)
            )
    return lines


def line_hits(
    text: str | None, regex: re.Pattern[str], path: str = ""
) -> list[tuple[int, str]]:
    """Code lines matching a regex, as (line number, stripped text).

    Comments and Python docstrings are skipped: prose that mentions a bearer
    token is not a hazard.
    """
    if not text:
        return []
    skip = docstring_lines(text) if suffix(path) == ".py" else set()
    hits = []
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or number in skip:
            continue
        if stripped.startswith(("#", "//", "*", "/*")):
            continue
        if regex.search(stripped):
            hits.append((number, stripped))
    return hits


def diff_line_hits(
    category: int,
    path: str,
    ours: list[tuple[int, str]],
    upstream: list[tuple[int, str]],
    label: Callable[[str], str],
    mask: Callable[[str], str] = lambda line: line,
    cap: int = PER_FILE_CAP,
) -> list[Finding]:
    """Lines present on one side only; a similar pair becomes one change.

    `mask` hides the matched token and any trailing comment, so two lines pair
    only when they differ in that token (a model ID, an IP type), not when they
    merely share a keyword.
    """
    ours_count = Counter(t for _, t in ours)
    upstream_count = Counter(t for _, t in upstream)
    added = []
    for number, text in upstream:
        if ours_count[text] > 0:
            ours_count[text] -= 1
        else:
            added.append((number, text))
    removed = []
    for number, text in ours:
        if upstream_count[text] > 0:
            upstream_count[text] -= 1
        else:
            removed.append((number, text))
    findings = []
    for number, text in added:
        best = None
        best_ratio = PAIR_RATIO - 1e-9
        for candidate in removed:
            ratio = difflib.SequenceMatcher(
                None, mask(candidate[1]), mask(text)
            ).ratio()
            if ratio > best_ratio:  # strict: ties keep the earliest line
                best, best_ratio = candidate, ratio
        if best is not None:
            removed.remove(best)
            findings.append(
                Finding(
                    category,
                    "changed",
                    label(text),
                    upstream=Loc(path, number),
                    upstream_text=text,
                    ours=Loc(path, best[0]),
                    ours_text=best[1],
                )
            )
        else:
            findings.append(
                Finding(
                    category,
                    "added",
                    label(text),
                    upstream=Loc(path, number),
                    upstream_text=text,
                )
            )
    for number, text in removed:
        findings.append(
            Finding(
                category,
                "removed",
                label(text),
                ours=Loc(path, number),
                ours_text=text,
            )
        )
    findings.sort(key=lambda f: (f.upstream or f.ours or Loc(path)).line or 0)
    if len(findings) > cap:
        extra = len(findings) - cap
        findings = findings[:cap]
        findings.append(
            Finding(
                category, "note", f"{path}: {extra} more matching lines differ"
            )
        )
    return findings


# ---------------------------------------------------------------------------
# 1. Settings and defaults
# ---------------------------------------------------------------------------


def python_items(text: str | None) -> list[Item]:
    """Annotated class attributes (settings) and methods (validators)."""
    if not text:
        return []
    tree = ast.parse(text)
    items = []
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        for node in cls.body:
            if isinstance(node, ast.AnnAssign) and isinstance(
                node.target, ast.Name
            ):
                shown = ast.unparse(node)
                items.append(Item(node.target.id, shown, node.lineno, shown))
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                body = ast.dump(node, annotate_fields=False)
                items.append(
                    Item(
                        f"{node.name}()",
                        body,
                        node.lineno,
                        f"def {node.name}(...)",
                    )
                )
    return items


def detect_settings(scan: Scan) -> list[Finding]:
    path = CONFIG_SERVICE_PATH
    if path not in scan.changed_paths(lambda p: p == path):
        return []
    ours, upstream = scan.texts(path)
    try:
        findings = diff_items(
            1,
            path,
            python_items(ours),
            python_items(upstream),
            label=lambda key: key,
        )
    except SyntaxError as exc:
        return [Finding(1, "note", f"{path} did not parse: {exc}")]
    for finding in findings:
        if finding.title.endswith("()") and finding.kind == "changed":
            finding.note = "method body differs (validator or property)"
    return findings


# ---------------------------------------------------------------------------
# 2. Cloud Build and Firebase hosting
# ---------------------------------------------------------------------------


def is_build_config(path: str) -> bool:
    name = PurePosixPath(path).name
    return name == "firebase.json" or (
        name.startswith("cloudbuild")
        and suffix(path) in {".yaml", ".yml", ".json"}
    )


def build_items(path: str, text: str | None) -> list[Item]:
    if not text:
        return []
    items: list[Item] = []
    in_secret_env = False
    secret_env_indent = 0
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        indent = len(line) - len(line.lstrip())
        if in_secret_env:
            entry = re.match(r"^\s*-\s+([A-Z][A-Z0-9_]+)\s*$", line)
            if entry:
                items.append(
                    Item(f"secret {entry.group(1)}", None, number, stripped)
                )
                continue
            if stripped and indent <= secret_env_indent:
                in_secret_env = False
        if re.match(r"^\s*secretEnv:\s*$", line):
            in_secret_env, secret_env_indent = True, indent
            continue
        if stripped.startswith("#"):
            continue
        for match in SECRET_VERSION_RE.finditer(line):
            items.append(
                Item(f"secret {match.group(1)}", None, number, stripped)
            )
        for match in PLACEHOLDER_RE.finditer(line):
            items.append(
                Item(f"placeholder {match.group(1)}", None, number, stripped)
            )
        for match in SUBSTITUTION_RE.finditer(line):
            if "PLACEHOLDER" in match.group(1):
                continue
            items.append(
                Item(f"substitution {match.group(1)}", None, number, stripped)
            )
        region = FIREBASE_REGION_RE.search(line)
        if region:
            items.append(
                Item("firebase region", region.group(1), number, stripped)
            )
        builder = BUILDER_NAME_RE.match(line)
        if builder and (":" in builder.group(1) or "/" in builder.group(1)):
            image, _, tag = builder.group(1).partition(":")
            items.append(
                Item(
                    f"builder image {image}", tag or "latest", number, stripped
                )
            )
    return items


def detect_build_config(scan: Scan) -> list[Finding]:
    findings = []
    for path in scan.changed_paths(is_build_config):
        ours, upstream = scan.texts(path)
        findings += diff_items(
            2, path, build_items(path, ours), build_items(path, upstream)
        )
        added, removed = scan.numstat.get(path, (0, 0))
        findings.append(
            Finding(
                2,
                "note",
                f"{path}: +{added}/-{removed} lines upstream",
                note="only substitutions, placeholders, secrets, regions and "
                "builder images are itemised",
            )
        )
    return findings


# ---------------------------------------------------------------------------
# 3. Cloud SQL IP types
# ---------------------------------------------------------------------------


def label_from(
    *regexes: re.Pattern[str], fallback: str = ""
) -> Callable[[str], str]:
    """Name a line by the first regex that matches it (earlier ones win)."""

    def label(line: str) -> str:
        for regex in regexes:
            match = regex.search(line)
            if match:
                return match.group(0)
        return fallback

    return label


TRAILING_COMMENT_RE = re.compile(r"\s+(?:#|//)\s.*$")


def masker(regex: re.Pattern[str], token: str) -> Callable[[str], str]:
    """Hide the matched token and a trailing comment before comparing lines."""

    def mask(line: str) -> str:
        return regex.sub(token, TRAILING_COMMENT_RE.sub("", line))

    return mask


def detect_iptypes(scan: Scan) -> list[Finding]:
    findings = []
    label = label_from(IPTYPE_VALUE_RE, IPTYPE_RE, fallback="ip type")
    mask = masker(IPTYPE_VALUE_RE, "<IPType>")
    for path in scan.changed_paths(lambda p: suffix(p) in TEXT_EXTENSIONS):
        if is_test_path(path):
            continue
        ours, upstream = scan.texts(path)
        findings += diff_line_hits(
            3,
            path,
            line_hits(ours, IPTYPE_RE, path),
            line_hits(upstream, IPTYPE_RE, path),
            label,
            mask,
        )
    return findings


# ---------------------------------------------------------------------------
# 4. Dockerfiles
# ---------------------------------------------------------------------------


def is_dockerfile(path: str) -> bool:
    name = PurePosixPath(path).name
    return (
        name == "Dockerfile"
        or name.startswith("Dockerfile.")
        or name.endswith(".Dockerfile")
    )


def dockerfile_items(text: str | None) -> list[Item]:
    if not text:
        return []
    items = []
    stage = 0
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        from_match = re.match(
            r"(?i)^FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?",
            stripped,
        )
        if from_match:
            alias = from_match.group(2) or f"stage {stage}"
            items.append(
                Item(f"FROM {alias}", from_match.group(1), number, stripped)
            )
            stage += 1
            continue
        user_match = re.match(r"(?i)^USER\s+(\S+)", stripped)
        if user_match:
            items.append(Item("USER", user_match.group(1), number, stripped))
    return items


def user_note(o: Item | None, u: Item | None) -> str:
    if o and not u and o.key == "USER":
        return "upstream sets no USER here, so its image runs as root"
    if u and not o and u.key == "USER":
        return "upstream adds a USER; check file ownership and writable paths"
    return ""


def detect_dockerfiles(scan: Scan) -> list[Finding]:
    findings = []
    for path in scan.changed_paths(is_dockerfile):
        ours, upstream = scan.texts(path)
        findings += diff_items(
            4,
            path,
            dockerfile_items(ours),
            dockerfile_items(upstream),
            note_for=user_note,
        )
        added, removed = scan.numstat.get(path, (0, 0))
        findings.append(
            Finding(
                4,
                "note",
                f"{path}: +{added}/-{removed} lines upstream",
                note="only FROM and USER lines are itemised",
            )
        )
    return findings


# ---------------------------------------------------------------------------
# 5. Model IDs
# ---------------------------------------------------------------------------


def model_label(line: str) -> str:
    ids = MODEL_ID_RE.findall(line)
    return ", ".join(dict.fromkeys(ids)) if ids else "model id"


def enum_items(text: str | None) -> list[Item]:
    if not text:
        return []
    items = []
    for cls in (
        n for n in ast.walk(ast.parse(text)) if isinstance(n, ast.ClassDef)
    ):
        for node in cls.body:
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id.isupper()
                and isinstance(node.value, ast.Constant)
            ):
                shown = ast.unparse(node)
                items.append(
                    Item(
                        f"{cls.name}.{node.targets[0].id}",
                        repr(node.value.value),
                        node.lineno,
                        shown,
                    )
                )
    return items


def detect_model_ids(scan: Scan) -> list[Finding]:
    findings = []
    ours_ids: set[str] = set()
    upstream_ids: set[str] = set()
    mask = masker(MODEL_ID_RE, "<ID>")
    for path in scan.changed_paths(lambda p: suffix(p) in TEXT_EXTENSIONS):
        if is_test_path(path) or path.startswith("docs/"):
            continue
        ours, upstream = scan.texts(path)
        ours_hits = line_hits(ours, MODEL_ID_RE, path)
        upstream_hits = line_hits(upstream, MODEL_ID_RE, path)
        ours_ids.update(i for _, t in ours_hits for i in MODEL_ID_RE.findall(t))
        upstream_ids.update(
            i for _, t in upstream_hits for i in MODEL_ID_RE.findall(t)
        )
        findings += diff_line_hits(
            5, path, ours_hits, upstream_hits, model_label, mask
        )
    for path in scan.changed_paths(
        lambda p: PurePosixPath(p).name == "base_dto.py"
    ):
        ours, upstream = scan.texts(path)
        try:
            members = diff_items(
                5, path, enum_items(ours), enum_items(upstream)
            )
        except SyntaxError as exc:
            findings.append(Finding(5, "note", f"{path} did not parse: {exc}"))
            continue
        for finding in members:
            finding.title = f"enum member {finding.title}"
        findings += members
    summary = [
        Finding(
            5,
            "note",
            "model IDs on upstream and nowhere on ours (among changed files): "
            + (", ".join(sorted(upstream_ids - ours_ids)) or "none"),
        ),
        Finding(
            5,
            "note",
            "model IDs on ours and nowhere on upstream (among changed files): "
            + (", ".join(sorted(ours_ids - upstream_ids)) or "none"),
        ),
    ]
    return summary + findings


# ---------------------------------------------------------------------------
# 6. Auth headers and token types
# ---------------------------------------------------------------------------


def detect_auth(scan: Scan) -> list[Finding]:
    findings = []
    label = label_from(AUTH_RE, fallback="auth")
    mask = masker(AUTH_RE, "<T>")
    for path in scan.changed_paths(
        lambda p: suffix(p) in {".py", ".ts", ".js"}
    ):
        if is_test_path(path):
            continue
        ours, upstream = scan.texts(path)
        findings += diff_line_hits(
            6,
            path,
            line_hits(ours, AUTH_RE, path),
            line_hits(upstream, AUTH_RE, path),
            lambda line: label(line).lower(),
            mask,
        )
    return findings


# ---------------------------------------------------------------------------
# 7. executor.submit call sites
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class SubmitSite:
    path: str
    line: int
    function: str
    shape: str
    signature: str
    call: str


def id_shape(call: ast.Call, method: str) -> str:
    """How the call passes the tracked ID: first argument, keyword, list or positional."""
    keywords = {kw.arg: kw.value for kw in call.keywords if kw.arg}
    parts = []
    if method == "submit_job" and call.args:
        parts.append(
            f"tracked id as first argument {ast.unparse(call.args[0])}"
        )
    if "media_item_id" in keywords:
        parts.append(
            f"keyword media_item_id={ast.unparse(keywords['media_item_id'])}"
        )
    elif "media_item_ids" in keywords:
        parts.append(
            f"list media_item_ids={ast.unparse(keywords['media_item_ids'])}"
        )
    elif method == "submit" and len(call.args) > 1:
        parts.append(f"positional, first argument {ast.unparse(call.args[1])}")
    if not parts:
        parts.append(
            "no media_item_id argument (keywords: "
            + (", ".join(keywords) or "none")
            + ")"
        )
    return f"{method}: " + "; ".join(parts)


UNRESOLVED_SIGNATURE = (
    "defined outside the changed files, signature not compared"
)


def function_signatures(text: str | None) -> dict[str, str]:
    """`def name(args)` for every function in a module, by name."""
    if not text:
        return {}
    return {
        n.name: f"def {n.name}({ast.unparse(n.args)})"
        for n in ast.walk(ast.parse(text))
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
    }


def submit_sites(
    path: str, text: str | None, known: dict[str, str] | None = None
) -> list[SubmitSite]:
    """Calls to `<executor>.submit(fn, ...)` and `<executor>.submit_job(id, fn, ...)`.

    `known` holds signatures of functions defined in other changed files; a
    function defined in the calling file takes precedence.
    """
    if not text:
        return []
    tree = ast.parse(text)
    defs = {**(known or {}), **function_signatures(text)}
    sites = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"submit", "submit_job"}
            and "executor" in ast.unparse(node.func.value).lower()
        ):
            continue
        method = node.func.attr
        fn_index = 1 if method == "submit_job" else 0
        name = (
            ast.unparse(node.args[fn_index])
            if len(node.args) > fn_index
            else "?"
        )
        signature = defs.get(name) or f"{name} ({UNRESOLVED_SIGNATURE})"
        sites.append(
            SubmitSite(
                path,
                node.lineno,
                name,
                id_shape(node, method),
                signature,
                f"{ast.unparse(node.func)}(...{name}...)",
            )
        )
    return sorted(sites, key=lambda s: (s.path, s.line))


def detect_submits(scan: Scan) -> list[Finding]:
    findings = []
    ours_sites: dict[str, list[SubmitSite]] = defaultdict(list)
    upstream_sites: dict[str, list[SubmitSite]] = defaultdict(list)
    paths = scan.changed_paths(
        lambda p: suffix(p) == ".py" and not is_test_path(p)
    )
    known: dict[str, dict[str, str]] = {OURS: {}, UPSTREAM: {}}
    for path in paths:
        for side, text in zip((OURS, UPSTREAM), scan.texts(path)):
            try:
                for name, signature in function_signatures(text).items():
                    known[side].setdefault(name, signature)
            except SyntaxError:
                findings.append(Finding(7, "note", f"{path} did not parse"))
    for path in paths:
        ours, upstream = scan.texts(path)
        for side, text, bucket in (
            (OURS, ours, ours_sites),
            (UPSTREAM, upstream, upstream_sites),
        ):
            try:
                for site in submit_sites(path, text, known[side]):
                    bucket[site.function].append(site)
            except SyntaxError:
                pass  # already noted above
    for name in sorted(set(ours_sites) | set(upstream_sites)):
        o_list, u_list = ours_sites.get(name, []), upstream_sites.get(name, [])
        for index in range(max(len(o_list), len(u_list))):
            o = o_list[index] if index < len(o_list) else None
            u = u_list[index] if index < len(u_list) else None
            if o and u and (o.shape, o.signature) == (u.shape, u.signature):
                continue
            findings.append(submit_finding(name, o, u))
    if any(
        UNRESOLVED_SIGNATURE in site.signature
        for sites in (*ours_sites.values(), *upstream_sites.values())
        for site in sites
    ):
        findings.insert(
            0,
            Finding(
                7,
                "note",
                "a submitted function defined in a file that does not differ "
                "between the refs has no signature to compare; only its call "
                "shape is checked",
            ),
        )
    return findings


def submit_finding(
    name: str, o: SubmitSite | None, u: SubmitSite | None
) -> Finding:
    def text(site: SubmitSite) -> str:
        return f"{site.call} | id: {site.shape} | {site.signature}"

    width = 600
    if o and u:
        return Finding(
            7,
            "changed",
            name,
            upstream=Loc(u.path, u.line),
            upstream_text=text(u),
            ours=Loc(o.path, o.line),
            ours_text=text(o),
            width=width,
        )
    if u:
        return Finding(
            7,
            "added",
            name,
            upstream=Loc(u.path, u.line),
            upstream_text=text(u),
            width=width,
        )
    assert o
    return Finding(
        7,
        "removed",
        name,
        ours=Loc(o.path, o.line),
        ours_text=text(o),
        width=width,
    )


# ---------------------------------------------------------------------------
# 8. GitHub workflows
# ---------------------------------------------------------------------------


def workflow_triggers(text: str) -> list[Item]:
    items = []
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = re.match(r"^[\"']?on[\"']?:\s*(.*)$", line)
        if not match:
            continue
        inline = match.group(1).split("#")[0].strip()
        if inline:
            for name in re.findall(r"[A-Za-z_][A-Za-z0-9_-]*", inline):
                items.append(
                    Item(f"trigger {name}", None, index + 1, line.strip())
                )
            break
        child_indent = None
        for offset, child in enumerate(lines[index + 1 :], start=index + 2):
            if child.strip() and not child.startswith((" ", "\t", "#")):
                break
            entry = TRIGGER_NAME_RE.match(child)
            if not entry:
                continue
            if child_indent is None:
                child_indent = len(entry.group(1))
            if len(entry.group(1)) == child_indent:
                items.append(
                    Item(
                        f"trigger {entry.group(2)}", None, offset, child.strip()
                    )
                )
        break
    return items


def workflow_items(text: str | None) -> list[Item]:
    if not text:
        return []
    items = workflow_triggers(text)
    for number, line in enumerate(text.splitlines(), start=1):
        uses = USES_RE.match(line)
        if uses and not uses.group(1).startswith("./"):
            action, _, ref = uses.group(1).partition("@")
            items.append(Item(f"action {action}", ref, number, line.strip()))
        cron = CRON_RE.match(line)
        if cron:
            items.append(
                Item("cron schedule", cron.group(1), number, line.strip())
            )
        permission = PERMISSION_RE.match(line)
        if permission:
            items.append(
                Item(
                    f"write permission {permission.group(1)}",
                    None,
                    number,
                    line.strip(),
                )
            )
        for match in WORKFLOW_SECRET_RE.finditer(line):
            items.append(
                Item(
                    f"{match.group(1)}.{match.group(2)}",
                    None,
                    number,
                    line.strip(),
                )
            )
    return items


def pin_kind(ref: str) -> str:
    return "SHA-pinned" if SHA_RE.fullmatch(ref) else "tag-pinned"


def action_note(o: Item | None, u: Item | None) -> str:
    """Flag a move between SHA pins and mutable tags, and say how old each pin is."""
    items = [i for i in (u, o) if i and i.key.startswith("action ")]
    if not items:
        return ""
    if u and o and pin_kind(u.value or "") != pin_kind(o.value or ""):
        return f"upstream {pin_kind(u.value or '')}, ours {pin_kind(o.value or '')}: keep ours"
    if u and not o:
        return f"upstream {pin_kind(u.value or '')}"
    tags = {"upstream": comment_tag(u), "ours": comment_tag(o)}
    shown = ", ".join(f"{side} {tag}" for side, tag in tags.items() if tag)
    kind = pin_kind((u or o).value or "")  # type: ignore[union-attr]
    return f"both {kind}" + (f" ({shown})" if shown else "")


def comment_tag(item: Item | None) -> str:
    match = item and re.search(r"#\s*(\S+)\s*$", item.text)
    return match.group(1) if match else ""


def workflow_summary(text: str | None) -> str:
    code_lines = [
        line
        for line in (text or "").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if text and not code_lines:
        return "entire file is commented out (inactive)"
    items = workflow_items(text)
    triggers = sorted(
        {
            i.key.removeprefix("trigger ")
            for i in items
            if i.key.startswith("trigger ")
        }
    )
    actions = [i for i in items if i.key.startswith("action ")]
    pinned = sum(1 for i in actions if SHA_RE.fullmatch(i.value or ""))
    secrets = sorted(
        {i.key for i in items if i.key.startswith(("secrets.", "vars."))}
    )
    writes = sorted(
        {
            i.key.removeprefix("write permission ")
            for i in items
            if i.key.startswith("write permission")
        }
    )
    return (
        f"triggers: {', '.join(triggers) or 'none found'}; "
        f"{len(actions)} actions ({pinned} SHA-pinned, {len(actions) - pinned} tag-pinned); "
        f"secrets/vars: {', '.join(secrets) or 'none'}; "
        f"write permissions: {', '.join(writes) or 'none'}"
    )


def detect_workflows(scan: Scan) -> list[Finding]:
    findings = []
    for change in scan.changes:
        if not change.path.startswith(".github/"):
            continue
        path = change.path
        is_workflow = path.startswith(".github/workflows/")
        ours, upstream = scan.texts(path)
        if change.status == "A":
            findings.append(
                Finding(
                    8,
                    "added",
                    path,
                    upstream=Loc(path, 1),
                    upstream_text=(
                        workflow_summary(upstream)
                        if is_workflow
                        else "new file"
                    ),
                    width=400,
                )
            )
        elif change.status == "D":
            findings.append(
                Finding(
                    8,
                    "removed",
                    path,
                    ours=Loc(path, 1),
                    ours_text=(
                        workflow_summary(ours)
                        if is_workflow
                        else "file removed upstream"
                    ),
                    width=400,
                )
            )
        elif is_workflow:
            changed = diff_items(
                8,
                path,
                workflow_items(ours),
                workflow_items(upstream),
                note_for=action_note,
            )
            for finding in changed:
                finding.title = f"{path}: {finding.title}"
            findings += changed or [
                Finding(8, "note", f"{path} changed, no tracked fact differs")
            ]
        else:
            findings.append(Finding(8, "note", f"{path} changed"))
    return findings


# ---------------------------------------------------------------------------
# 9. Alembic
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Revision:
    rev: str
    down: tuple[str, ...]
    path: str
    line: int
    views: tuple[str, ...]


def literal_names(node: ast.expr) -> tuple[str, ...]:
    value = ast.literal_eval(node)
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(value)


def parse_revision(path: str, text: str | None) -> Revision | None:
    if not text:
        return None
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    rev = down = None
    line = 1
    for node in tree.body:
        target = value = None
        if isinstance(node, ast.AnnAssign) and isinstance(
            node.target, ast.Name
        ):
            target, value = node.target.id, node.value
        elif isinstance(node, ast.Assign) and isinstance(
            node.targets[0], ast.Name
        ):
            target, value = node.targets[0].id, node.value
        if value is None:
            continue
        if target == "revision":
            rev, line = literal_names(value), node.lineno
        elif target == "down_revision":
            down = literal_names(value)
    if not rev:
        return None
    views = tuple(
        f"{number}: {match.group(0).lower()}"
        for number, row in enumerate(text.splitlines(), start=1)
        for match in [VIEW_RE.search(row)]
        if match
    )
    return Revision(rev[0], down or (), path, line, views)


def code_fingerprint(text: str | None) -> str | None:
    """The module's code with comments and docstrings ignored."""
    if not text:
        return None
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    body = tree.body
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
    ):
        body = body[1:]
    return "\n".join(ast.dump(node) for node in body)


def revision_graph(scan: Scan, side: str) -> dict[str, Revision]:
    graph = {}
    for path in scan.files(side):
        if VERSIONS_DIR_RE.search(path):
            parsed = parse_revision(path, scan.text(side, path))
            if parsed:
                graph[parsed.rev] = parsed
    return graph


def heads_of(graph: dict[str, Revision]) -> list[str]:
    parents = {d for r in graph.values() for d in r.down}
    return sorted(r for r in graph if r not in parents)


def topological(graph: dict[str, Revision], wanted: Iterable[str]) -> list[str]:
    wanted = set(wanted)
    done: list[str] = []
    seen: set[str] = set()

    def visit(rev: str) -> None:
        if rev in seen or rev not in graph:
            return
        seen.add(rev)
        for parent in graph[rev].down:
            visit(parent)
        if rev in wanted:
            done.append(rev)

    for rev in sorted(wanted):
        visit(rev)
    return done


def detect_alembic(scan: Scan) -> list[Finding]:
    ours = revision_graph(scan, OURS)
    upstream = revision_graph(scan, UPSTREAM)
    if not ours and not upstream:
        return []
    findings = []
    merged = dict(upstream)
    merged.update({r: v for r, v in ours.items() if r not in upstream})
    for side, graph in ((OURS, ours), (UPSTREAM, upstream)):
        findings.append(
            Finding(
                9,
                "note",
                f"{side} heads: {', '.join(heads_of(graph)) or 'none'}",
            )
        )
    merged_heads = heads_of(merged)
    findings.append(
        Finding(
            9,
            "note",
            f"heads after a plain merge: {', '.join(merged_heads)}",
            note=(
                "more than one head means `alembic upgrade head` fails until a "
                "merge or tie-in revision joins them"
                if len(merged_heads) > 1
                else ""
            ),
        )
    )
    for rev in topological(upstream, set(upstream) - set(ours)):
        r = upstream[rev]
        notes = []
        if len(r.down) > 1:
            notes.append("merge revision")
        if r.down and any(d not in upstream for d in r.down):
            notes.append("down_revision missing upstream")
        if r.views:
            notes.append("rebuilds a view (" + "; ".join(r.views[:3]) + ")")
        down = ", ".join(r.down) or "none (root)"
        findings.append(
            Finding(
                9,
                "added",
                f"revision {rev}",
                upstream=Loc(r.path, r.line),
                upstream_text=f"revision {rev}, down_revision {down}",
                note="; ".join(notes),
            )
        )
    paired = {r.old: r for r in scan.renames()}
    for rev in sorted(set(ours) - set(upstream)):
        r = ours[rev]
        down = ", ".join(r.down) or "none (root)"
        notes = [
            "exists only on ours; a plain merge keeps it as its own branch"
        ]
        if r.path in paired:
            pair = paired[r.path]
            notes.append(
                f"git pairs this file with {pair.new} at {pair.score}% similarity"
            )
        findings.append(
            Finding(
                9,
                "removed",
                f"revision {rev}",
                ours=Loc(r.path, r.line),
                ours_text=f"revision {rev}, down_revision {down}",
                note="; ".join(notes),
            )
        )
    for rev in sorted(set(ours) & set(upstream)):
        o, u = ours[rev], upstream[rev]
        if o.down != u.down:
            findings.append(
                Finding(
                    9,
                    "changed",
                    f"revision {rev} down_revision",
                    upstream=Loc(u.path, u.line),
                    upstream_text=f"down_revision {', '.join(u.down) or 'none'}",
                    ours=Loc(o.path, o.line),
                    ours_text=f"down_revision {', '.join(o.down) or 'none'}",
                )
            )
        elif scan.text(OURS, o.path) != scan.text(UPSTREAM, u.path):
            added, removed = scan.numstat.get(u.path, (0, 0))
            if code_fingerprint(scan.text(OURS, o.path)) == code_fingerprint(
                scan.text(UPSTREAM, u.path)
            ):
                note = f"comments or docstring only (+{added}/-{removed} lines); the migration runs the same"
            else:
                note = (
                    f"an applied migration changed (+{added}/-{removed} lines); "
                    "databases already at this revision will not rerun it"
                )
            findings.append(
                Finding(
                    9,
                    "changed",
                    f"revision {rev} edited in place",
                    upstream=Loc(u.path, u.line),
                    ours=Loc(o.path, o.line),
                    note=note,
                )
            )
    return findings


# ---------------------------------------------------------------------------
# 10. Directories and renames
# ---------------------------------------------------------------------------

DIR_DEPTH = 3


def directory_counts(paths: list[str]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for path in paths:
        parts = PurePosixPath(path).parts[:-1]
        for depth in range(1, min(len(parts), DIR_DEPTH) + 1):
            counts["/".join(parts[:depth])] += 1
    return dict(counts)


def topmost(dirs: Iterable[str]) -> list[str]:
    chosen: list[str] = []
    for d in sorted(dirs, key=lambda v: (v.count("/"), v)):
        if not any(d.startswith(c + "/") for c in chosen):
            chosen.append(d)
    return sorted(chosen)


def successor_note(
    old: str,
    ours_files: list[str],
    upstream_files: list[str],
    new_dirs: list[str],
) -> str:
    """Name the new top-level directory that took over an old one, if any."""
    if "/" in old:
        return ""
    relative = {
        p[len(old) + 1 :] for p in ours_files if p.startswith(old + "/")
    }
    best = None
    for new in new_dirs:
        if "/" in new:
            continue
        shared = {
            p[len(new) + 1 :] for p in upstream_files if p.startswith(new + "/")
        } & relative
        by_name = new.startswith(old) or old.startswith(new)
        if shared or by_name:
            score = (len(shared), by_name)
            if best is None or score > best[0]:
                best = (score, new, len(shared))
    if best is None:
        return ""
    return f"likely replaced by `{best[1]}/` ({best[2]} of {len(relative)} files share a relative path)"


def detect_directories(scan: Scan) -> list[Finding]:
    ours_files, upstream_files = scan.files(OURS), scan.files(UPSTREAM)
    ours_dirs, upstream_dirs = directory_counts(ours_files), directory_counts(
        upstream_files
    )
    gone = topmost(set(ours_dirs) - set(upstream_dirs))
    new = topmost(set(upstream_dirs) - set(ours_dirs))
    findings = []
    for d in gone:
        level = "top-level directory" if "/" not in d else "directory"
        findings.append(
            Finding(
                10,
                "removed",
                f"{level} {d}/",
                ours=Loc(d),
                ours_text=f"{ours_dirs[d]} files on ours, none upstream",
                note=successor_note(d, ours_files, upstream_files, new),
            )
        )
    for d in new:
        level = "top-level directory" if "/" not in d else "directory"
        findings.append(
            Finding(
                10,
                "added",
                f"{level} {d}/",
                upstream=Loc(d),
                upstream_text=f"{upstream_dirs[d]} files upstream, none on ours",
            )
        )
    for rename in scan.renames():
        old_lines = len((scan.text(OURS, rename.old) or "").splitlines())
        notes = []
        if (
            PurePosixPath(rename.old).parts[0]
            != PurePosixPath(rename.new).parts[0]
        ):
            notes.append("crosses top-level directories")
        if rename.score == 100:
            notes.append("identical content: a real move")
        elif old_lines <= LOW_CONTENT_LINES:
            notes.append(
                f"source has only {old_lines} lines, so this may be licence-header noise"
            )
        findings.append(
            Finding(
                10,
                "renamed",
                f"{rename.score}% similarity",
                upstream=Loc(rename.new),
                ours=Loc(rename.old),
                note="; ".join(notes),
            )
        )
    return findings


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

DETECTORS: dict[int, Callable[[Scan], list[Finding]]] = {
    1: detect_settings,
    2: detect_build_config,
    3: detect_iptypes,
    4: detect_dockerfiles,
    5: detect_model_ids,
    6: detect_auth,
    7: detect_submits,
    8: detect_workflows,
    9: detect_alembic,
    10: detect_directories,
}


def run_detectors(scan: Scan) -> dict[int, list[Finding]]:
    return {category: detect(scan) for category, detect in DETECTORS.items()}


def render_finding(finding: Finding) -> list[str]:
    if finding.kind == "note":
        line = f"- note: {clean(finding.title)}"
        return [line + (f" ({clean(finding.note)})" if finding.note else "")]
    lines = [f"- **{finding.kind}** {code(finding.title)}"]
    if finding.upstream:
        text = (
            f" {code(finding.upstream_text, finding.width)}"
            if finding.upstream_text
            else ""
        )
        lines.append(f"  - upstream: `{finding.upstream}`{text}")
    if finding.ours:
        text = (
            f" {code(finding.ours_text, finding.width)}"
            if finding.ours_text
            else ""
        )
        lines.append(f"  - ours: `{finding.ours}`{text}")
    elif finding.kind == "added":
        lines.append("  - ours: no matching line")
    if finding.note:
        lines.append(f"  - {clean(finding.note)}")
    return lines


def render_report(scan: Scan, results: dict[int, list[Finding]]) -> str:
    ours_ref, upstream_ref = scan.refs[OURS], scan.refs[UPSTREAM]
    statuses = Counter(c.status for c in scan.changes)
    out = [
        "# Upstream hazard report",
        "",
        f"- ours: `{ours_ref}` (`{scan.git.short(ours_ref)}`)",
        f"- upstream: `{upstream_ref}` (`{scan.git.short(upstream_ref)}`)",
        f"- files that differ: {len(scan.changes)} "
        f"({statuses['A']} only upstream, {statuses['D']} only ours, {statuses['M']} modified)",
        "- generated by `scripts/upstream-sync/hazard_scan.py`; it reads both refs "
        "with git and checks nothing out",
        "",
        "## Summary",
        "",
        "| # | Category | Findings |",
        "|---|----------|----------|",
    ]
    for category, title in CATEGORY_TITLES.items():
        findings = [f for f in results.get(category, []) if f.kind != "note"]
        kinds = Counter(f.kind for f in findings)
        detail = (
            ", ".join(f"{n} {k}" for k, n in sorted(kinds.items())) or "none"
        )
        out.append(f"| {category} | {title} | {detail} |")
    for category, title in CATEGORY_TITLES.items():
        out += ["", f"## {category}. {title}", ""]
        findings = results.get(category, [])
        if not findings:
            out.append("No differences found.")
            continue
        for finding in findings:
            out += render_finding(finding)
    return "\n".join(out) + "\n"


def build_report(
    repo: Path, ours: str, upstream: str, rename_threshold: int = 50
) -> tuple[Scan, dict[int, list[Finding]]]:
    git = Git(repo)
    try:
        for ref in (ours, upstream):
            git.resolve(ref)
        scan = Scan(git, ours, upstream, rename_threshold)
        return scan, run_detectors(scan)
    except ScanError:
        git.close()
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("ours", help="our ref, for example main")
    parser.add_argument(
        "upstream", help="the upstream ref, for example v26.12.08"
    )
    parser.add_argument(
        "--out", type=Path, help="write the report here (default: stdout)"
    )
    parser.add_argument(
        "--repo", type=Path, default=Path("."), help="repository path"
    )
    parser.add_argument(
        "--rename-threshold",
        type=int,
        default=50,
        help="git similarity percent for renames",
    )
    args = parser.parse_args(argv)
    try:
        scan, results = build_report(
            args.repo, args.ours, args.upstream, args.rename_threshold
        )
        report = render_report(scan, results)
        scan.git.close()
    except ScanError as exc:
        print(f"hazard_scan: {exc}", file=sys.stderr)
        return 2
    if args.out:
        args.out.write_text(report, encoding="utf-8")
        print(f"wrote {args.out}")
    else:
        sys.stdout.write(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
