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
"""Tests for the shared base DTO enums."""

from enum import Enum

import pytest

from src.common.base_dto import (
    GenerationModelEnum,
    normalize_retired_text_model,
)


def test_generation_model_enum_resolves_argon_model_id():
    """The Argon model ID string maps to its enum member."""
    model = GenerationModelEnum("gemini-4-argon")
    assert model is GenerationModelEnum.GEMINI_4_ARGON


def test_generation_model_enum_resolves_hydrogen_model_id():
    """The Hydrogen model ID string maps to its enum member."""
    model = GenerationModelEnum("gemini-4-hydrogen")
    assert model is GenerationModelEnum.GEMINI_4_HYDROGEN


@pytest.mark.parametrize(
    ("raw_model", "expected"),
    [
        ("gemini-2.5-pro", "gemini-4-argon"),
        (GenerationModelEnum.GEMINI_2_5_PRO, "gemini-4-argon"),
        ("gemini-2.5-flash", "gemini-4-hydrogen"),
        (GenerationModelEnum.GEMINI_2_5_FLASH, "gemini-4-hydrogen"),
        ("gemini-4-argon", "gemini-4-argon"),
        ("gemini-4-hydrogen", "gemini-4-hydrogen"),
        ("gemini-3.8-flash", "gemini-3.8-flash"),
        (GenerationModelEnum.GEMINI_3_5_FLASH, "gemini-3.5-flash"),
        ("gemini-2.5-flash-image", "gemini-2.5-flash-image"),
        ("gemini-2.5-flash-tts", "gemini-2.5-flash-tts"),
    ],
)
def test_normalize_retired_text_model_returns_plain_str(raw_model, expected):
    """Retired Gemini 2.5 text IDs map to Gemini 4 and all outputs are plain strs."""
    normalized = normalize_retired_text_model(raw_model)
    assert normalized == expected
    assert isinstance(normalized, str)
    assert not isinstance(normalized, Enum)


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


@pytest.mark.parametrize(
    "model",
    [
        "imagen-4.0-upscale-preview",
        "gemini-3.1-flash-preview",
        "gemini-nano-banana-2.1",
        "gemini-2.5-pro",
        "gemini-2.5-flash",
    ],
)
def test_media_item_row_with_a_retired_or_fork_only_model_loads(model):
    """Rows written before the upgrade keep loading, so none of these enum
    members can be dropped while such rows exist."""
    from src.common.schema.media_item_model import MediaItemModel

    item = MediaItemModel.model_validate(
        {
            "workspace_id": 1,
            "user_id": 1,
            "user_email": "u@example.com",
            "mime_type": "image/png",
            "model": model,
            "status": "completed",
            "aspect_ratio": "1:1",
            "gcs_uris": ["gs://b/1"],
        }
    )

    assert GenerationModelEnum(item.model) is GenerationModelEnum(model)


def test_nano_banana_2_1_and_3_never_get_sampling_params():
    """The API rejects temperature for both; other models keep it."""
    assert (
        not GenerationModelEnum.GEMINI_NANO_BANANA_2_1.supports_sampling_params
    )
    assert not GenerationModelEnum.GEMINI_NANO_BANANA_3.supports_sampling_params
    assert GenerationModelEnum.GEMINI_3_1_FLASH_IMAGE.supports_sampling_params


@pytest.mark.parametrize(
    "model, expected",
    [
        (GenerationModelEnum.GEMINI_OMNI, True),
        (GenerationModelEnum.GEMINI_OMNI_FLASH_PREVIEW, True),
        (GenerationModelEnum.GEMINI_OMNI_1_1_FLASH_PREVIEW, True),
        (GenerationModelEnum.GEMINI_OMNI_1_2_FLASH, False),
        (GenerationModelEnum.VEO_3_1_GENERATE_001, False),
        (GenerationModelEnum.GEMINI_3_1_FLASH_IMAGE, False),
    ],
)
def test_reference_audio_is_an_explicit_allowlist(model, expected):
    """Only Omni before 1.2 takes reference audio; a new model stays off."""
    assert model.supports_reference_audio is expected
