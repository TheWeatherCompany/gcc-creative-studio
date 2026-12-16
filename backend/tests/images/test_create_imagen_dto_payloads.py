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
"""Image job payloads queued by the API on main must validate on this branch.

The DTO forbids extra fields, so a field the old API still sends and this
branch dropped would reject every job queued across a deploy.
"""

import pytest
from pydantic import ValidationError

from src.common.base_dto import GenerationModelEnum
from src.images.dto.create_imagen_dto import CreateImagenDto

# Every field CreateImagenDto carried on main, as the API serialises a job.
MAIN_SHAPED_PAYLOAD = {
    "prompt": "A lighthouse at dusk",
    "workspaceId": 1,
    "generationModel": "gemini-3.1-flash-image-preview",
    "aspectRatio": "16:9",
    "numberOfMedia": 1,
    "style": None,
    "negativePrompt": "",
    "colorAndTone": None,
    "lighting": None,
    "composition": None,
    "addWatermark": False,
    "upscaleFactor": "",
    "sourceAssetIds": [3],
    "sourceMediaItems": None,
    "useBrandGuidelines": False,
    "enhancePrompt": False,
    "googleSearch": False,
    "temperature": 0.4,
    "resolution": "2K",
}


def test_main_shaped_payload_with_temperature_validates():
    """A job queued by main's API, temperature included, still loads."""
    dto = CreateImagenDto.model_validate(MAIN_SHAPED_PAYLOAD)

    assert dto.temperature == 0.4
    assert dto.resolution == "2K"
    assert dto.generation_model == (
        GenerationModelEnum.GEMINI_3_1_FLASH_IMAGE_PREVIEW
    )


def test_temperature_defaults_to_unset():
    """Without a temperature the model's own default applies."""
    payload = {
        k: v for k, v in MAIN_SHAPED_PAYLOAD.items() if k != "temperature"
    }

    assert CreateImagenDto.model_validate(payload).temperature is None


@pytest.mark.parametrize("temperature", [-0.1, 2.1])
def test_temperature_outside_the_model_range_is_rejected(temperature):
    """Temperature is bounded to 0 through 2, as on main."""
    with pytest.raises(ValidationError):
        CreateImagenDto.model_validate(
            {**MAIN_SHAPED_PAYLOAD, "temperature": temperature}
        )
