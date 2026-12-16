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
"""Every Cloud Build substitution a template reads is passed by its triggers.

An upstream sync can rename a substitution in a template (v26.12.08 moved
`backend/cloudbuild.yaml` from `_REGION` to `_GCP_REGION`) without touching
the Terraform that creates the trigger, and the merge is clean. A template
default does not count: the trigger has to pass the value.

Where a trigger's substitutions come from:
- the literal map merged into `build_substitutions` for the module in
  `infra/modules/platform/main.tf` whose `cloudbuild_yaml_path` is the file;
- keys the called module adds itself (`_REPO_NAME` in cloud-run-service);
- `var.be_build_substitutions` / `var.fe_build_substitutions`, which the
  environment repo supplies. `infra/environments/dev-infra-example/dev.tfvars`
  is the documented shape of that input, so its keys count.
"""

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
PLATFORM = REPO / "infra/modules/platform/main.tf"
EXAMPLE_TFVARS = REPO / "infra/environments/dev-infra-example/dev.tfvars"

# ${_X} and the shell-escaped $${_X} both need _X defined.
TEMPLATE_REF = re.compile(r"\$\{(_[A-Z0-9_]+)")
TF_KEY = re.compile(r"^\s*(_[A-Z0-9_]+)\s*=", re.M)


def _block(text: str, header: re.Pattern[str]) -> str | None:
    """The brace-balanced body after the first match of `header`."""
    match = header.search(text)
    if not match:
        return None
    depth, start = 0, text.index("{", match.start())
    for pos in range(start, len(text)):
        depth += {"{": 1, "}": -1}.get(text[pos], 0)
        if depth == 0:
            return text[start : pos + 1]
    raise ValueError(f"unbalanced braces after {header.pattern!r}")


def _module_blocks(text: str) -> dict[str, str]:
    blocks = {}
    for match in re.finditer(r'^module\s+"([^"]+)"\s*\{', text, re.M):
        blocks[match.group(1)] = _block(
            text[match.start() :], re.compile(r"\{")
        )
    return blocks


def _environment_keys(var_name: str) -> set[str]:
    tfvars = EXAMPLE_TFVARS.read_text(encoding="utf-8")
    body = _block(tfvars, re.compile(rf"^{var_name}\s*=\s*\{{", re.M))
    return set(TF_KEY.findall(body)) if body else set()


def supplied_substitutions(template: str) -> dict[str, set[str]]:
    """What each trigger that builds `template` passes, by module name."""
    platform = PLATFORM.read_text(encoding="utf-8")
    by_trigger: dict[str, set[str]] = {}
    for name, block in _module_blocks(platform).items():
        if f'cloudbuild_yaml_path = "{template}"' not in re.sub(
            r"\s+", " ", block
        ):
            continue
        supplied = by_trigger[name] = set()
        subs = _block(block, re.compile(r"build_substitutions\s*="))
        if subs is None:
            continue
        supplied |= set(TF_KEY.findall(subs))
        for var_name in re.findall(r"var\.(\w+_build_substitutions)", block):
            supplied |= _environment_keys(var_name)
        source = re.search(r'source\s*=\s*"([^"]+)"', block).group(1)
        module_main = (PLATFORM.parent / source / "main.tf").read_text(
            encoding="utf-8"
        )
        trigger = _block(
            module_main,
            re.compile(r'resource\s+"google_cloudbuild_trigger"'),
        )
        added = _block(trigger, re.compile(r"substitutions\s*=")) or ""
        supplied |= set(TF_KEY.findall(added))
    if not by_trigger:
        raise AssertionError(f"no trigger in {PLATFORM} builds {template}")
    return by_trigger


@pytest.mark.parametrize(
    "template", ["backend/cloudbuild.yaml", "frontend/cloudbuild-deploy.yaml"]
)
def test_every_template_substitution_is_passed_by_its_trigger(template):
    """A template that reads a substitution no trigger passes fails the build."""
    used = set(
        TEMPLATE_REF.findall((REPO / template).read_text(encoding="utf-8"))
    )
    assert used, f"no substitutions found in {template}"
    missing = {
        trigger: sorted(used - supplied)
        for trigger, supplied in supplied_substitutions(template).items()
        if used - supplied
    }
    assert not missing, (
        f"{template} reads substitutions these triggers in "
        f"infra/modules/platform/main.tf do not pass: {missing}"
    )


def test_a_template_no_trigger_builds_is_an_error_not_a_pass():
    """A renamed cloudbuild_yaml_path must not leave the check vacuous."""
    with pytest.raises(AssertionError, match="no trigger"):
        supplied_substitutions("backend/renamed-cloudbuild.yaml")
