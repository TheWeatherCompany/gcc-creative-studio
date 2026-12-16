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
"""Guards the DB_IP_TYPE setting that picks the Cloud SQL address."""

import pytest
from pydantic import ValidationError

from src.config.config_service import ConfigService


def _load(monkeypatch, value=None):
    if value is None:
        monkeypatch.delenv("DB_IP_TYPE", raising=False)
    else:
        monkeypatch.setenv("DB_IP_TYPE", value)
    return ConfigService(_env_file=None, PROJECT_ID="dummy-project-id")


def test_db_ip_type_defaults_to_public(monkeypatch):
    """Nothing sets DB_IP_TYPE in prod yet, so unset must keep today's
    public-IP connection.
    """
    assert _load(monkeypatch).DB_IP_TYPE == "PUBLIC"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("PRIVATE", "PRIVATE"),
        ("private", "PRIVATE"),
        (" Private ", "PRIVATE"),
        ("public", "PUBLIC"),
        # An empty value from a templated env block means "not set".
        ("", "PUBLIC"),
    ],
)
def test_db_ip_type_is_read_from_the_environment(monkeypatch, raw, expected):
    assert _load(monkeypatch, raw).DB_IP_TYPE == expected


@pytest.mark.parametrize("raw", ["PSC", "internal", "true"])
def test_db_ip_type_rejects_anything_but_public_or_private(monkeypatch, raw):
    """A typo must stop startup rather than quietly connect the other way."""
    with pytest.raises(ValidationError, match="DB_IP_TYPE") as excinfo:
        _load(monkeypatch, raw)
    assert "'PUBLIC' or 'PRIVATE'" in str(excinfo.value)
