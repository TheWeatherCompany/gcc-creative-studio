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

"""Fixture tests for standalone_codemod."""

from pathlib import Path

import pytest

import standalone_codemod

MODULE = """import {NgModule} from '@angular/core';
import {PlainComponent} from './plain.component';
import {KeyedComponent, FalseComponent} from './keyed.component';
import {TruncatePipe} from './truncate.pipe';
import {HighlightDirective} from './highlight.directive';
import {SingleLineComponent} from './single-line.component';
import {NoCommaComponent} from './no-comma.component';
import {ItemComponent} from './item/item.component';
import {SHARED} from './shared-list';

const LOCAL = [PlainComponent, TruncatePipe];

// declarations: [CommentedOutComponent]
@NgModule({
  declarations: [
    ...LOCAL,
    KeyedComponent,
    FalseComponent,
    HighlightDirective,
    SingleLineComponent,
    NoCommaComponent,
    ItemComponent,
    ...SHARED,
  ],
})
export class AppModule {}
"""

FILES = {
    "app.module.ts": MODULE,
    "shared-list.ts": (
        "import {FromListComponent} from './from-list.component';\n"
        "export const SHARED = [FromListComponent];\n"
    ),
    "plain.component.ts": (
        "import {Component} from '@angular/core';\n\n"
        "@Component({\n"
        "  selector: 'app-plain',\n"
        "  template: `<p>standalone {{ '}' }} ${'x'}</p>`, // standalone in a string\n"
        "  styleUrls: ['./plain.component.scss'],\n"
        "})\n"
        "export class PlainComponent {}\n"
    ),
    "keyed.component.ts": (
        "import {Component} from '@angular/core';\n\n"
        "@Component({selector: 'app-keyed', template: '', standalone: true})\n"
        "export class KeyedComponent {}\n\n"
        "@Component({\n  selector: 'app-false',\n  standalone: false,\n})\n"
        "export class FalseComponent {}\n"
    ),
    "truncate.pipe.ts": (
        "import {Pipe} from '@angular/core';\n\n"
        "@Pipe({name: 'truncate'})\n"
        "export class TruncatePipe {}\n"
    ),
    "highlight.directive.ts": (
        "import {Directive} from '@angular/core';\n\n"
        "@Directive({\n  selector: '[appHighlight]',\n})\n"
        "export class HighlightDirective {}\n"
    ),
    "single-line.component.ts": (
        "import {Component} from '@angular/core';\n\n"
        "@Component({selector: 'app-single', template: ''})\n"
        "export class SingleLineComponent {}\n"
    ),
    "no-comma.component.ts": (
        "import {Component} from '@angular/core';\n\n"
        "@Component({\n  selector: 'app-no-comma',\n  template: '' // last property, no comma\n})\n"
        "export class NoCommaComponent {}\n"
    ),
    "from-list.component.ts": (
        "import {Component} from '@angular/core';\n\n"
        "@Component({\n  selector: 'app-from-list',\n  template: '',\n})\n"
        "export class FromListComponent {}\n"
    ),
    "item/item.component.ts": (
        "import {Component} from '@angular/core';\n\n"
        "@Component({\n  selector: 'app-item',\n  template: '',\n})\n"
        "export class ItemComponent {}\n"
    ),
    # Same class name, never declared: must be left alone.
    "other/item.component.ts": (
        "import {Component} from '@angular/core';\n\n"
        "@Component({\n  selector: 'app-other-item',\n  template: '',\n})\n"
        "export class ItemComponent {}\n"
    ),
    "orphan.component.ts": (
        "import {Component} from '@angular/core';\n\n"
        "@Component({\n  selector: 'app-orphan',\n  template: '',\n})\n"
        "export class OrphanComponent {}\n"
    ),
    "commented-out.component.ts": (
        "import {Component} from '@angular/core';\n\n"
        "@Component({\n  selector: 'app-commented',\n  template: '',\n})\n"
        "export class CommentedOutComponent {}\n"
    ),
}


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    for name, content in FILES.items():
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return tmp_path


def snapshot(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): p.read_text()
        for p in sorted(root.rglob("*.ts"))
    }


def test_declared_classes_gain_the_key_and_nothing_else_changes(tree):
    """Declared components, pipes and directives get `standalone: false`; everything else is untouched."""
    before = snapshot(tree)
    changed, warnings = standalone_codemod.run(tree)
    after = snapshot(tree)

    assert warnings == []
    assert {p.relative_to(tree).as_posix() for p in changed} == {
        "plain.component.ts",
        "truncate.pipe.ts",
        "highlight.directive.ts",
        "single-line.component.ts",
        "no-comma.component.ts",
        "from-list.component.ts",
        "item/item.component.ts",
    }
    for name in (
        "app.module.ts",
        "shared-list.ts",
        "keyed.component.ts",
        "other/item.component.ts",
        "orphan.component.ts",
        "commented-out.component.ts",
    ):
        assert after[name] == before[name], name

    assert (
        "  styleUrls: ['./plain.component.scss'],\n  standalone: false,\n})"
        in after["plain.component.ts"]
    )
    assert (
        "@Pipe({name: 'truncate', standalone: false})"
        in after["truncate.pipe.ts"]
    )
    assert (
        "  selector: '[appHighlight]',\n  standalone: false,\n})"
        in after["highlight.directive.ts"]
    )
    assert (
        "@Component({selector: 'app-single', template: '', standalone: false})"
        in after["single-line.component.ts"]
    )
    assert (
        "  template: '', // last property, no comma\n  standalone: false,\n})"
        in after["no-comma.component.ts"]
    )


def test_a_second_run_changes_nothing(tree):
    """The codemod is idempotent."""
    standalone_codemod.run(tree)
    once = snapshot(tree)
    changed, _ = standalone_codemod.run(tree)
    assert changed == []
    assert snapshot(tree) == once


def test_existing_standalone_values_are_preserved(tree):
    """`standalone: true` and `standalone: false` on declared classes are not rewritten."""
    standalone_codemod.run(tree)
    text = (tree / "keyed.component.ts").read_text()
    assert "standalone: true" in text
    assert text.count("standalone") == 2


def test_check_mode_reports_without_writing(tree):
    """--check exits 1 and leaves files alone while changes are pending, then 0 once applied."""
    before = snapshot(tree)
    assert standalone_codemod.main([str(tree), "--check"]) == 1
    assert snapshot(tree) == before
    assert standalone_codemod.main([str(tree)]) == 0
    assert standalone_codemod.main([str(tree), "--check"]) == 0


def test_unresolvable_import_falls_back_to_a_unique_class_name(tmp_path):
    """A class imported through a barrel is matched by name when exactly one class has it."""
    (tmp_path / "app.module.ts").write_text(
        "import {NgModule} from '@angular/core';\n"
        "import {BarrelComponent} from './barrel';\n"
        "@NgModule({declarations: [BarrelComponent]})\n"
        "export class AppModule {}\n"
    )
    (tmp_path / "barrel.ts").write_text("export * from './impl.component';\n")
    (tmp_path / "impl.component.ts").write_text(
        "import {Component} from '@angular/core';\n"
        "@Component({selector: 'app-b', template: ''})\n"
        "export class BarrelComponent {}\n"
    )
    changed, _ = standalone_codemod.run(tmp_path)
    assert [p.name for p in changed] == ["impl.component.ts"]


def test_decorator_that_is_not_an_object_literal_is_reported(tmp_path):
    """A shared metadata variable cannot be edited safely, so it is skipped with a warning."""
    (tmp_path / "app.module.ts").write_text(
        "import {NgModule} from '@angular/core';\n"
        "import {SharedMetaComponent} from './meta.component';\n"
        "@NgModule({declarations: [SharedMetaComponent]})\n"
        "export class AppModule {}\n"
    )
    (tmp_path / "meta.component.ts").write_text(
        "import {Component} from '@angular/core';\n"
        "const META = {selector: 'app-m', template: ''};\n"
        "@Component(META)\n"
        "export class SharedMetaComponent {}\n"
    )
    changed, warnings = standalone_codemod.run(tmp_path)
    assert changed == []
    assert any("SharedMetaComponent" in w for w in warnings)


def test_ambiguous_unresolved_name_is_left_alone_and_reported(tmp_path):
    """Two classes share a name behind a barrel import: neither is edited, and the user is told."""
    (tmp_path / "app.module.ts").write_text(
        "import {NgModule} from '@angular/core';\n"
        "import {DupComponent} from './barrel';\n"
        "@NgModule({declarations: [DupComponent]})\n"
        "export class AppModule {}\n"
    )
    (tmp_path / "barrel.ts").write_text("export * from './a/dup.component';\n")
    for folder in ("a", "b"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "dup.component.ts").write_text(
            "import {Component} from '@angular/core';\n"
            "@Component({selector: 'app-dup', template: ''})\n"
            "export class DupComponent {}\n"
        )
    changed, warnings = standalone_codemod.run(tmp_path)
    assert changed == []
    assert any("DupComponent" in w and "not unique" in w for w in warnings)


def write_module(root: Path, declarations: str, imports: str = "") -> None:
    """An AppModule declaring the given expression."""
    (root / "app.module.ts").write_text(
        "import {NgModule} from '@angular/core';\n"
        f"{imports}"
        f"@NgModule({{declarations: {declarations}}})\n"
        "export class AppModule {}\n"
    )


def write_component(path: Path, name: str, decorator_arg: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "import {Component} from '@angular/core';\n"
        f"@Component({decorator_arg})\n"
        f"export class {name} {{}}\n"
    )


def test_empty_decorator_object_gets_the_key(tmp_path):
    """`@Component({})` becomes `@Component({standalone: false})`."""
    write_module(
        tmp_path,
        "[EmptyComponent]",
        "import {EmptyComponent} from './empty';\n",
    )
    write_component(tmp_path / "empty.ts", "EmptyComponent", "{}")
    standalone_codemod.run(tmp_path)
    assert (
        "@Component({standalone: false})" in (tmp_path / "empty.ts").read_text()
    )


def test_decorator_spreading_another_object_is_left_alone_and_reported(
    tmp_path,
):
    """A spread may carry `standalone`, so the decorator is not edited and the user is told."""
    write_module(
        tmp_path,
        "[SpreadComponent]",
        "import {SpreadComponent} from './spread';\n",
    )
    write_component(
        tmp_path / "spread.ts",
        "SpreadComponent",
        "{...BASE, selector: 'app-s'}",
    )
    before = (tmp_path / "spread.ts").read_text()
    changed, warnings = standalone_codemod.run(tmp_path)
    assert changed == []
    assert (tmp_path / "spread.ts").read_text() == before
    assert any("SpreadComponent" in w and "spreads" in w for w in warnings)


def test_spec_files_and_node_modules_are_never_edited(tmp_path):
    """Declared-looking classes in specs and dependencies are outside the codemod's reach."""
    write_module(
        tmp_path,
        "[SpecHostComponent, LibComponent]",
        "import {SpecHostComponent} from './host.spec';\n"
        "import {LibComponent} from './node_modules/pkg/lib.component';\n",
    )
    write_component(
        tmp_path / "host.spec.ts", "SpecHostComponent", "{selector: 'a'}"
    )
    write_component(
        tmp_path / "node_modules/pkg/lib.component.ts",
        "LibComponent",
        "{selector: 'b'}",
    )
    changed, _ = standalone_codemod.run(tmp_path)
    assert changed == []


def test_cyclic_const_spreads_terminate(tmp_path):
    """Two arrays that spread each other do not loop forever, and still yield their classes."""
    write_module(
        tmp_path,
        "[...A]",
        "import {LoopComponent} from './loop';\n"
        "const A = [...B, LoopComponent];\nconst B = [...A];\n",
    )
    write_component(tmp_path / "loop.ts", "LoopComponent", "{selector: 'l'}")
    changed, _ = standalone_codemod.run(tmp_path)
    assert [p.name for p in changed] == ["loop.ts"]


def test_unresolvable_spread_warns_and_fails_check(tmp_path):
    """A declarations spread the codemod cannot follow must not pass --check silently."""
    write_module(
        tmp_path, "[...SHARED]", "import {SHARED} from '@app/shared-list';\n"
    )
    changed, warnings = standalone_codemod.run(tmp_path)
    assert changed == []
    assert any("SHARED" in w and "could not be resolved" in w for w in warnings)
    assert standalone_codemod.main([str(tmp_path), "--check"]) == 1


def test_bad_root_and_unbalanced_source_exit_2(tmp_path, capsys):
    """A mistyped root or unreadable source is an error, never a clean pass."""
    assert standalone_codemod.main([str(tmp_path / "missing"), "--check"]) == 2
    assert "is not a directory" in capsys.readouterr().err
    (tmp_path / "broken.ts").write_text(
        "@Component({selector: 'a'\nexport class X {}\n"
    )
    assert standalone_codemod.main([str(tmp_path), "--check"]) == 2
    assert "unbalanced brackets" in capsys.readouterr().err
