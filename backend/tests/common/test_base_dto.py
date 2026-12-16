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
"""Tests for the retired Gemini text model mapping."""

import pytest

from src.common.base_dto import (
    GenerationModelEnum,
    normalize_retired_text_model,
)


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("gemini-2.5-pro", "gemini-4-argon"),
        ("gemini-2.5-flash", "gemini-4-hydrogen"),
        # Enum members normalise by value, so a stored enum row is covered.
        (GenerationModelEnum.GEMINI_2_5_PRO, "gemini-4-argon"),
        (GenerationModelEnum.GEMINI_2_5_FLASH, "gemini-4-hydrogen"),
        # Active text models pass through untouched.
        ("gemini-4-argon", "gemini-4-argon"),
        ("gemini-3.7-flash", "gemini-3.7-flash"),
        # Only the text models are retired. Image and TTS models stay as is.
        ("gemini-2.5-flash-image", "gemini-2.5-flash-image"),
        ("gemini-2.5-pro-tts", "gemini-2.5-pro-tts"),
        ("gemini-2.5-flash-tts", "gemini-2.5-flash-tts"),
    ],
)
def test_normalize_retired_text_model(model, expected):
    assert normalize_retired_text_model(model) == expected


@pytest.mark.parametrize("value", ["gemini-2.5-pro", "gemini-2.5-flash"])
def test_retired_text_models_stay_loadable_for_old_rows(value):
    """Old media items and workflow rows still name the retired models."""
    assert GenerationModelEnum(value).value == value
