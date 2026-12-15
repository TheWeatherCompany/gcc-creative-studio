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
"""Tests for workflow step model normalisation."""

import pytest

from src.workflows.schema.workflow_model import (
    GenerateTextSettings,
    WorkflowBase,
)


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ("gemini-2.5-pro", "gemini-4-argon"),
        ("gemini-2.5-flash", "gemini-4-hydrogen"),
        ("gemini-3.7-flash", "gemini-3.7-flash"),
    ],
)
def test_generate_text_settings_maps_retired_model(stored, expected):
    settings = GenerateTextSettings(model=stored, temperature=0.5)

    assert settings.model == expected


def test_stored_workflow_row_loads_with_mapped_text_model():
    """A saved row still names the retired model; loading it must remap."""
    workflow = WorkflowBase.model_validate(
        {
            "name": "Old workflow",
            "steps": [
                {
                    "step_id": "step_1",
                    "type": "generate_text",
                    "inputs": {"prompt": "Hello"},
                    "settings": {
                        "model": "gemini-2.5-pro",
                        "temperature": 0.7,
                    },
                },
            ],
        },
    )

    assert workflow.steps[0].settings.model == "gemini-4-argon"
