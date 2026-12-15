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

"""Add `standalone: false` to every Angular class declared in an NgModule.

Usage:
    standalone_codemod.py [ROOT] [--check]

Angular 19 and later treat a component, directive or pipe with no `standalone`
key as standalone, so a class that an NgModule still lists in `declarations`
stops compiling. Upstream is an NgModule app whose decorators carry no key, so
after a merge each such class needs `standalone: false`.

The codemod finds the classes named in `declarations` (following spreads of
`const` arrays and resolving imports), then inserts one property into the
decorator of each class that lacks a `standalone` key. It edits only that
object literal, so formatting elsewhere is untouched and prettier stays clean.
A second run changes nothing. With --check it writes nothing and exits 1 when a
change is pending or a warning is raised (a spread or decorator it cannot read).

Pure Python 3.12 standard library.
"""

from __future__ import annotations

import argparse
import dataclasses
import re
import sys
from pathlib import Path

DECORATOR_RE = re.compile(r"@\s*(Component|Directive|Pipe)\s*\(")
NGMODULE_RE = re.compile(r"@\s*NgModule\s*\(")
IDENT_RE = re.compile(r"^[A-Za-z_$][\w$]*$")
IMPORT_RE = re.compile(
    r"import\s*(?:type\s+)?\{([^}]*)\}\s*from\s*['\"]([^'\"]+)['\"]", re.S
)
OPENERS = "([{"
CLOSERS = ")]}"


class CodemodError(Exception):
    """Source the codemod cannot read safely."""


# ---------------------------------------------------------------------------
# Lexing: blank out comments and strings so brackets can be matched by counting
# ---------------------------------------------------------------------------


def mask_source(text: str) -> str:
    """Same-length copy of TypeScript with comments and string contents blanked."""
    out = list(text)
    n = len(text)

    def blank(start: int, end: int) -> None:
        for k in range(start, min(end, n)):
            if out[k] != "\n":
                out[k] = " "

    def skip_string(i: int) -> int:
        quote = text[i]
        j = i + 1
        while j < n and text[j] != quote:
            j += 2 if text[j] == "\\" else 1
        blank(i + 1, j)
        return j + 1

    def skip_braces(j: int) -> int:
        depth = 1
        while j < n and depth:
            c = text[j]
            if c in "'\"":
                j = skip_string(j)
                continue
            if c == "`":
                j = skip_template(j)
                continue
            depth += (c == "{") - (c == "}")
            j += 1
        return j

    def skip_template(i: int) -> int:
        j = i + 1
        while j < n and text[j] != "`":
            if text[j] == "\\":
                j += 2
            elif text.startswith("${", j):
                j = skip_braces(j + 2)
            else:
                j += 1
        blank(i + 1, j)
        return j + 1

    i = 0
    while i < n:
        c = text[i]
        if text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            blank(i, j)
            i = j
        elif c in "'\"":
            i = skip_string(i)
        elif c == "`":
            i = skip_template(i)
        else:
            i += 1
    return "".join(out)


def match_close(masked: str, open_index: int) -> int:
    """Index of the bracket closing the one at `open_index`."""
    depth = 0
    for i in range(open_index, len(masked)):
        c = masked[i]
        if c in OPENERS:
            depth += 1
        elif c in CLOSERS:
            depth -= 1
            if depth == 0:
                return i
    raise CodemodError("unbalanced brackets")


def split_top_level(masked: str, start: int, end: int) -> list[tuple[int, int]]:
    """Comma-separated segments between two indices, at bracket depth zero.

    Each segment starts at its first real character: comments between the
    previous comma and the property are skipped, so a property's text can be
    matched from its first character.
    """
    segments = []
    depth = 0
    seg_start = start
    for i in range(start, end):
        c = masked[i]
        if c in OPENERS:
            depth += 1
        elif c in CLOSERS:
            depth -= 1
        elif c == "," and depth == 0:
            segments.append((seg_start, i))
            seg_start = i + 1
    segments.append((seg_start, end))
    trimmed = []
    for a, b in segments:
        if masked[a:b].strip():
            while masked[a].isspace():
                a += 1
            trimmed.append((a, b))
    return trimmed


# ---------------------------------------------------------------------------
# NgModule declarations
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Source:
    path: Path
    text: str
    masked: str


def property_value(
    masked: str, segment: tuple[int, int], text: str
) -> tuple[str, int, int] | None:
    """Return (key, value_start, value_end) for a `key: value` segment."""
    a, b = segment
    match = re.match(r"\s*['\"]?([A-Za-z_$][\w$]*)['\"]?\s*:\s*", text[a:b])
    if not match:
        return None
    return match.group(1), a + match.end(), b


def array_idents(src: Source, start: int, end: int) -> list[tuple[str, bool]]:
    """Identifiers in an array literal as (name, is_spread)."""
    inner = src.masked[start:end].strip()
    if not inner.startswith("["):
        return [(inner, True)] if IDENT_RE.match(inner) else []
    open_index = src.masked.index("[", start)
    close_index = match_close(src.masked, open_index)
    names = []
    for a, b in split_top_level(src.masked, open_index + 1, close_index):
        piece = src.masked[a:b].strip()
        if piece.startswith("..."):
            piece = piece[3:].strip()
            if IDENT_RE.match(piece):
                names.append((piece, True))
        elif IDENT_RE.match(piece):
            names.append((piece, False))
    return names


def imports_of(src: Source) -> dict[str, tuple[str, str]]:
    """Local name -> (exported name, module specifier) for named imports."""
    found = {}
    for match in IMPORT_RE.finditer(src.text):
        for part in match.group(1).split(","):
            bits = part.strip().removeprefix("type ").split(" as ")
            if bits[0].strip():
                found[bits[-1].strip()] = (bits[0].strip(), match.group(2))
    return found


class Project:
    """Every non-spec TypeScript file under a root, parsed lazily."""

    def __init__(self, root: Path):
        self.root = root
        self.paths = sorted(
            p
            for p in root.rglob("*.ts")
            if "node_modules" not in p.parts
            and not p.name.endswith((".d.ts", ".spec.ts"))
        )
        self._sources: dict[Path, Source] = {}
        self._by_real_path = {p.resolve(): p for p in self.paths}
        self.unresolved_spreads: list[str] = []

    def source(self, path: Path) -> Source:
        if path not in self._sources:
            text = path.read_text(encoding="utf-8")
            self._sources[path] = Source(path, text, mask_source(text))
        return self._sources[path]

    def resolve_import(self, origin: Path, specifier: str) -> Path | None:
        bases = (
            [origin.parent]
            if specifier.startswith(".")
            else [self.root, self.root.parent]
        )
        for base in bases:
            for candidate in (
                (base / f"{specifier}.ts"),
                (base / specifier / "index.ts"),
            ):
                found = self._by_real_path.get(candidate.resolve())
                if found:
                    return found
        return None

    def defines_class(self, path: Path, name: str) -> bool:
        return (
            re.search(
                rf"\bclass\s+{re.escape(name)}\b", self.source(path).masked
            )
            is not None
        )

    def locate(self, origin: Path, local_name: str) -> tuple[Path, str] | None:
        """File and class name a locally used identifier refers to."""
        if self.defines_class(origin, local_name):
            return origin, local_name
        entry = imports_of(self.source(origin)).get(local_name)
        if entry is None:
            return None
        exported, specifier = entry
        target = self.resolve_import(origin, specifier)
        if target is not None and self.defines_class(target, exported):
            return target, exported
        return None

    def const_array(
        self, origin: Path, name: str
    ) -> tuple[Path, int, int] | None:
        """Find `const NAME = [...]` in the file or the file it is imported from."""
        src = self.source(origin)
        found = re.search(
            rf"\b(?:const|let|var)\s+{re.escape(name)}\b[^=;]*=\s*", src.masked
        )
        if found:
            return origin, found.end(), len(src.masked)
        entry = imports_of(src).get(name)
        if entry:
            target = self.resolve_import(origin, entry[1])
            if target is not None and target != origin:
                return self.const_array(target, entry[0])
        return None

    def declared_names(
        self,
        origin: Path,
        start: int,
        end: int,
        seen: frozenset[tuple[Path, str]] = frozenset(),
    ) -> list[tuple[Path, str]]:
        """Identifiers a `declarations` value names, spreads of arrays followed."""
        src = self.source(origin)
        names = []
        for ident, is_spread in array_idents(src, start, end):
            if not is_spread:
                names.append((origin, ident))
                continue
            if (origin, ident) in seen:
                continue
            found = self.const_array(origin, ident)
            if found is None:
                self.unresolved_spreads.append(
                    f"{origin}: declarations spread {ident} could not be "
                    "resolved, so the classes it names are not marked; check "
                    "them by hand"
                )
                continue
            target, value_start, value_end = found
            names += self.declared_names(
                target, value_start, value_end, seen | {(origin, ident)}
            )
        return names

    def declared_classes(self) -> tuple[set[tuple[Path, str]], set[str]]:
        """(file, class) pairs declared in an NgModule, plus names left unresolved."""
        resolved: set[tuple[Path, str]] = set()
        unresolved: set[str] = set()
        for path in self.paths:
            src = self.source(path)
            for match in NGMODULE_RE.finditer(src.masked):
                paren = match.end() - 1
                obj_open = src.masked.find("{", paren)
                if obj_open < 0 or src.masked[paren + 1 : obj_open].strip():
                    continue
                obj_close = match_close(src.masked, obj_open)
                for segment in split_top_level(
                    src.masked, obj_open + 1, obj_close
                ):
                    prop = property_value(src.masked, segment, src.text)
                    if not prop or prop[0] != "declarations":
                        continue
                    for origin, ident in self.declared_names(
                        path, prop[1], prop[2]
                    ):
                        located = self.locate(origin, ident)
                        if located:
                            resolved.add(located)
                        else:
                            unresolved.add(ident)
        return resolved, unresolved


# ---------------------------------------------------------------------------
# Decorator edits
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Decorated:
    class_name: str
    kind: str
    obj_open: int
    obj_close: int


def class_after(masked: str, pos: int) -> str | None:
    """The class name following a decorator, skipping further decorators."""
    n = len(masked)
    while True:
        while pos < n and masked[pos].isspace():
            pos += 1
        if pos < n and masked[pos] == "@":
            pos += 1
            while pos < n and (masked[pos].isalnum() or masked[pos] in "_$."):
                pos += 1
            if pos < n and masked[pos] == "(":
                pos = match_close(masked, pos) + 1
            continue
        break
    match = re.match(
        r"(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)",
        masked[pos:],
    )
    return match.group(1) if match else None


def decorated_classes(src: Source, warn: list[str]) -> list[Decorated]:
    found = []
    for match in DECORATOR_RE.finditer(src.masked):
        paren = match.end() - 1
        close = match_close(src.masked, paren)
        inner = src.masked[paren + 1 : close]
        name = class_after(src.masked, close + 1)
        if name is None:
            continue
        stripped = inner.strip()
        if not (stripped.startswith("{") and stripped.endswith("}")):
            warn.append(
                f"{src.path}: {name} decorator argument is not an object literal"
            )
            continue
        obj_open = paren + 1 + inner.index("{")
        found.append(
            Decorated(
                name,
                match.group(1),
                obj_open,
                match_close(src.masked, obj_open),
            )
        )
    return found


def has_standalone_key(src: Source, deco: Decorated, warn: list[str]) -> bool:
    for a, b in split_top_level(src.masked, deco.obj_open + 1, deco.obj_close):
        piece = src.text[a:b].strip()
        if piece.startswith("..."):
            warn.append(
                f"{src.path}: {deco.class_name} decorator spreads another object"
            )
            return True
        if re.match(r"['\"]?standalone['\"]?\s*(?::|$)", piece):
            return True
    return False


def insertion_edits(src: Source, deco: Decorated) -> list[tuple[int, str]]:
    """Edits (position, text) that add `standalone: false` to one decorator."""
    masked, text = src.masked, src.text
    inner = masked[deco.obj_open + 1 : deco.obj_close]
    if not inner.strip():
        return [(deco.obj_open + 1, "standalone: false")]
    segments = split_top_level(masked, deco.obj_open + 1, deco.obj_close)
    last_end = segments[-1][1]
    while masked[last_end - 1].isspace():
        last_end -= 1
    comma = masked.find(",", last_end, deco.obj_close)
    trailing_comma = comma >= 0 and not masked[last_end:comma].strip()
    # Put the new line after the last property's own line, so a trailing
    # comment stays beside the property it describes.
    eol = text.find("\n", comma if trailing_comma else last_end)
    if "\n" not in inner or eol < 0 or eol > deco.obj_close:
        if trailing_comma:
            return [(comma + 1, " standalone: false,")]
        return [(last_end, ", standalone: false")]
    first_line = text.rfind("\n", 0, segments[0][0]) + 1
    indent = re.match(r"[ \t]*", text[first_line:]).group(0)  # type: ignore[union-attr]
    edits = [(eol, f"\n{indent}standalone: false,")]
    if not trailing_comma:
        edits.append((last_end, ","))
    return edits


def apply_edits(text: str, edits: list[tuple[int, str]]) -> str:
    for pos, insert in sorted(edits, key=lambda e: e[0], reverse=True):
        text = text[:pos] + insert + text[pos:]
    return text


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


def run(root: Path, check: bool = False) -> tuple[list[Path], list[str]]:
    """Update files under `root`; return (changed files, warnings)."""
    project = Project(root)
    resolved, unresolved = project.declared_classes()
    warnings: list[str] = list(project.unresolved_spreads)
    decorated: dict[Path, list[Decorated]] = {
        path: decorated_classes(project.source(path), warnings)
        for path in project.paths
    }
    name_count: dict[str, int] = {}
    for items in decorated.values():
        for deco in items:
            name_count[deco.class_name] = name_count.get(deco.class_name, 0) + 1
    changed = []
    for path, items in decorated.items():
        src = project.source(path)
        edits: list[tuple[int, str]] = []
        for deco in items:
            declared = (path, deco.class_name) in resolved
            if not declared and deco.class_name in unresolved:
                if name_count[deco.class_name] == 1:
                    declared = True
                else:
                    warnings.append(
                        f"{path}: {deco.class_name} is declared in a module but its import "
                        "could not be resolved and the name is not unique; add the key by hand"
                    )
            if declared and not has_standalone_key(src, deco, warnings):
                edits += insertion_edits(src, deco)
        if edits:
            changed.append(path)
            if not check:
                path.write_text(apply_edits(src.text, edits), encoding="utf-8")
    return changed, warnings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "root", nargs="?", type=Path, default=Path("frontend/src")
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="write nothing; exit 1 if a change is pending or a warning is raised",
    )
    args = parser.parse_args(argv)
    if not args.root.is_dir():
        print(
            f"standalone_codemod: {args.root} is not a directory",
            file=sys.stderr,
        )
        return 2
    try:
        changed, warnings = run(args.root, args.check)
    except CodemodError as exc:
        print(f"standalone_codemod: {exc}", file=sys.stderr)
        return 2
    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)
    verb = "would update" if args.check else "updated"
    for path in changed:
        print(f"{verb} {path}")
    print(
        f"{len(changed)} file(s) {verb.replace('would update', 'need changes')}"
    )
    return 1 if (args.check and (changed or warnings)) else 0


if __name__ == "__main__":
    sys.exit(main())
