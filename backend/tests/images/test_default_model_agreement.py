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
"""The backend and frontend default image models must be the same model.

A mismatch means an API client that omits the model gets a different model
from the one the UI shows as the default. Changing either side alone fails
this test.
"""

import re
from pathlib import Path

from src.images.dto.create_imagen_dto import CreateImagenDto

MODEL_CONFIG = (
    Path(__file__).resolve().parents[3]
    / "frontend"
    / "src"
    / "app"
    / "common"
    / "config"
    / "model-config.ts"
)


def _frontend_default_image_model() -> str:
    source = MODEL_CONFIG.read_text(encoding="utf-8")
    default = re.search(
        r"export const DEFAULT_IMAGE_MODEL_ID\s*=\s*(\w+|'[^']+')\s*;", source
    )
    assert default, "DEFAULT_IMAGE_MODEL_ID not found in model-config.ts"
    value = default.group(1)
    if value.startswith("'"):
        return value.strip("'")
    constant = re.search(rf"export const {value}\s*=\s*'([^']+)'\s*;", source)
    assert constant, f"{value} is not a string constant in model-config.ts"
    return constant.group(1)


def test_backend_and_frontend_default_to_the_same_image_model():
    """The DTO default equals the frontend's DEFAULT_IMAGE_MODEL_ID."""
    backend = CreateImagenDto.model_fields["generation_model"].default

    assert backend.value == _frontend_default_image_model()
