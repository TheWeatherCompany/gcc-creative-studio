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

import {
  clampOutputs,
  DEFAULT_IMAGE_MODEL_ID,
  DEFAULT_OUTPUTS,
  editWithOmniModel,
  getSupportedModelDurations,
  isNanoBanana3Model,
  MAX_OUTPUTS,
  MODEL_CONFIGS,
  NANO_BANANA_3_ALIASES,
  NANO_BANANA_3_MODEL_ID,
  normalizeImageModelId,
} from './model-config';

describe('model-config Nano Banana 3 registry', () => {
  it('registers Nano Banana 3 with active NB3 capabilities and sets it as the default image model', () => {
    const nb3 = MODEL_CONFIGS.find(
      m => m.type === 'IMAGE' && m.value === NANO_BANANA_3_MODEL_ID,
    );
    expect(nb3).toBeDefined();
    expect(nb3!.viewValue).toBe('Nano Banana 3');

    const caps = nb3!.capabilities;
    expect(caps.defaultResolution).toBe('2K');
    expect(caps.supportedResolutions).toEqual(['1K', '2K', '4K', '8K']);
    expect(caps.maxReferenceImages).toBe(14);
    expect(caps.supportedAspectRatios.length).toBe(15); // auto + 14 ratios
    expect(caps.supportedAspectRatios[0]).toBe('auto');
    expect(caps.supportsGoogleSearch).toBeTrue();
    expect(caps.supportsImageSearch).toBeTrue();
    expect(caps.supportsUrlContext).toBeFalse();
    expect(caps.supportsTransparency).toBeTrue();
    expect(caps.supportsThinkingLevel).toBeTrue();
    expect(caps.supportsUltraHighRef).toBeTrue();
    expect(caps.supportsVideoReference).toBeTrue();

    expect(DEFAULT_IMAGE_MODEL_ID).toBe('gemini-3.1-flash-image');
    const defaultModel = MODEL_CONFIGS.find(
      m => m.type === 'IMAGE' && m.value === NANO_BANANA_3_MODEL_ID,
    );
    expect(defaultModel).toBeDefined();
    expect(defaultModel!.capabilities.supportedResolutions).toEqual([
      '1K',
      '2K',
      '4K',
      '8K',
    ]);
  });

  it('includes gemini-nano-banana-3 in NANO_BANANA_3_ALIASES', () => {
    expect(NANO_BANANA_3_ALIASES.has('gemini-nano-banana-3')).toBeTrue();
    expect(NANO_BANANA_3_ALIASES.size).toBe(1);
  });

  it('recognizes NB3 IDs and display name in isNanoBanana3Model', () => {
    expect(isNanoBanana3Model('gemini-nano-banana-3')).toBeTrue();
    expect(isNanoBanana3Model('  GEMINI-NANO-BANANA-3  ')).toBeTrue();
    expect(isNanoBanana3Model('Nano Banana 3')).toBeTrue();
    expect(isNanoBanana3Model('nano banana 3')).toBeTrue();
    expect(isNanoBanana3Model('gemini-3.1-flash-image')).toBeFalse();
    expect(isNanoBanana3Model('gemini-3.1-flash-lite-image')).toBeFalse();
    expect(isNanoBanana3Model(null)).toBeFalse();
    expect(isNanoBanana3Model(undefined)).toBeFalse();
    expect(isNanoBanana3Model('')).toBeFalse();
  });

  it('normalizes NB3 casing/display name while preserving other image model IDs and empty strings', () => {
    expect(normalizeImageModelId('gemini-nano-banana-3')).toBe(
      NANO_BANANA_3_MODEL_ID,
    );
    expect(normalizeImageModelId('  GEMINI-NANO-BANANA-3  ')).toBe(
      NANO_BANANA_3_MODEL_ID,
    );
    expect(normalizeImageModelId('Nano Banana 3')).toBe(NANO_BANANA_3_MODEL_ID);
    expect(normalizeImageModelId('gemini-3.1-flash-image')).toBe(
      'gemini-3.1-flash-image',
    );
    expect(normalizeImageModelId('  gemini-3.1-flash-lite-image  ')).toBe(
      'gemini-3.1-flash-lite-image',
    );
    expect(normalizeImageModelId(null)).toBe('');
    expect(normalizeImageModelId(undefined)).toBe('');
    expect(normalizeImageModelId('   ')).toBe('');
  });

  it('accepts 8K ResolutionTier in getSupportedModelDurations', () => {
    const veo = MODEL_CONFIGS.find(m => m.value === 'veo-3.1-generate-001');
    expect(getSupportedModelDurations(veo, 'Text to Video', '8K')).toEqual([8]);
  });
});

describe('model-config fork surface', () => {
  const imageValues = MODEL_CONFIGS.filter(m => m.type === 'IMAGE').map(
    m => m.value,
  );
  const find = (value: string) => MODEL_CONFIGS.find(m => m.value === value);

  it('keeps Nano Banana 2.1 after Nano Banana 2 and never first', () => {
    // resetAllFilters selects the first image model, so 2.1 first would make it
    // the default for everyone.
    expect(imageValues[0]).toBe(NANO_BANANA_3_MODEL_ID);
    expect(imageValues.indexOf('gemini-nano-banana-2.1')).toBe(
      imageValues.indexOf('gemini-3.1-flash-image') + 1,
    );
  });

  it('offers a temperature only on the image models whose API accepts one', () => {
    expect(find('gemini-nano-banana-2.1')!.capabilities.supportsTemperature)
      .withContext('2.1 rejects temperature')
      .toBeFalsy();
    expect(find(NANO_BANANA_3_MODEL_ID)!.capabilities.supportsTemperature)
      .withContext('NB3 rejects temperature')
      .toBeFalsy();
    expect(find('gemini-3.1-flash-image')!.capabilities.supportsTemperature)
      .withContext('NB2 accepts temperature')
      .toBeTrue();
  });

  it('does not offer Ingredients to Video on Veo 3.1 Lite', () => {
    for (const value of [
      'veo-3.1-lite-generate-001',
      'veo-3.1-lite-generate-preview',
    ]) {
      expect(find(value)!.capabilities.supportedModes)
        .withContext(value)
        .not.toContain('Ingredients to Video');
    }
  });

  it('opens Edit with Omni on the model that made the item when the picker offers it, else the prefix', () => {
    expect(editWithOmniModel('gemini-omni-1.1-flash-preview')).toBe(
      'gemini-omni-1.1-flash-preview',
    );
    // A retired Omni id is not in the picker: fall back to the prefix, which
    // resolves to the first (newest) Omni entry.
    expect(editWithOmniModel('gemini-omni-flash-preview')).toBe('gemini-omni');
    expect(editWithOmniModel('veo-3.1-generate-001')).toBe('gemini-omni');
    expect(editWithOmniModel(null)).toBe('gemini-omni');
  });

  it('clamps the take count to the model limit and defaults a bad value to one take', () => {
    const veo = find('veo-3.1-generate-001');
    expect(clampOutputs(undefined, veo)).toBe(DEFAULT_OUTPUTS);
    expect(clampOutputs(0, veo)).toBe(DEFAULT_OUTPUTS);
    expect(clampOutputs(99, veo)).toBe(MAX_OUTPUTS);
    expect(clampOutputs(2.9, veo)).toBe(2);
  });
});
