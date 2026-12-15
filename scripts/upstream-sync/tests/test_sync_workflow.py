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

"""The weekly upstream sync must stay manual until the sync bot is rebuilt."""

import re
from pathlib import Path

WORKFLOW = (
    Path(__file__).resolve().parents[3]
    / ".github"
    / "workflows"
    / "upstream-sync.yml"
)


def test_upstream_sync_has_no_schedule_trigger():
    """A merge from upstream or an edit must not bring the Monday cron back."""
    lines = [
        l
        for l in WORKFLOW.read_text(encoding="utf-8").splitlines()
        if not l.lstrip().startswith("#")
    ]
    triggers = "\n".join(lines)
    assert not re.search(r"^\s{0,4}schedule:", triggers, re.M)
    assert not re.search(r"\bcron:", triggers)
    assert re.search(r"^\s{2}workflow_dispatch:", triggers, re.M)
