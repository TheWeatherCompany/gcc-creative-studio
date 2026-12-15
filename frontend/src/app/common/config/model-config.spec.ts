/**
 * Copyright 2026 Google LLC
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

import {MODEL_CONFIGS} from './model-config';

describe('MODEL_CONFIGS', () => {
  const imageModels = MODEL_CONFIGS.filter(m => m.type === 'IMAGE');
  const nanoBanana3 = imageModels.find(m => m.value === 'gemini-nano-banana-3');

  it('should keep Nano Banana 2 as the first image model, since resetting the filters selects the first one', () => {
    expect(imageModels[0].value).toBe('gemini-3.1-flash-image');
  });

  it('should list Nano Banana 3 right after Nano Banana 2.1', () => {
    const values = imageModels.map(m => m.value);
    expect(values.indexOf('gemini-nano-banana-3')).toBe(
      values.indexOf('gemini-nano-banana-2.1') + 1,
    );
  });

  it('should offer Nano Banana 3 only the resolutions and options the backend accepts', () => {
    const capabilities = nanoBanana3!.capabilities;
    // The backend rejects 8K, and Vertex rejects a temperature for this model.
    expect(capabilities.supportedResolutions).toEqual(['1K', '2K', '4K']);
    expect(capabilities.supportsTemperature).toBeFalsy();
    expect(capabilities.maxReferenceImages).toBe(14);
  });
});
