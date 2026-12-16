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
"""Guards the settings whose shipped default is a fork decision."""

import pytest

from src.config.config_service import ConfigService


def _load(monkeypatch, name):
    monkeypatch.delenv(name, raising=False)
    return ConfigService(_env_file=None, PROJECT_ID="dummy-project-id")


@pytest.mark.parametrize(
    "name", ["ENABLE_AGENTS", "ENABLE_WORKFLOWS", "GENERATION_PRIVATE_FIRST"]
)
def test_hidden_or_notice_gated_features_default_to_off(monkeypatch, name):
    """Prod sets none of these, so an unset flag must mean off: agents and
    workflows stay unmounted, and generations keep landing in the shared
    workspace until the creative team has been told."""
    assert getattr(_load(monkeypatch, name), name) is False


def test_release_banner_reads_this_fork_by_default(monkeypatch):
    """Upstream's default repository would show the fork's admins upstream's
    release notes, so the default must stay ours."""
    config = _load(monkeypatch, "GITHUB_RELEASE_REPO")
    assert config.GITHUB_RELEASE_REPO == "TheWeatherCompany/gcc-creative-studio"
