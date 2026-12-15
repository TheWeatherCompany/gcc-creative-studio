/**
 * Copyright 2025 Google LLC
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

export type GenerationType = 'IMAGE' | 'VIDEO' | 'AUDIO' | 'TEXT';

export type GenerationMode =
  | 'Text to Image'
  | 'Ingredients to Image'
  | 'Text to Video'
  | 'Frames to Video'
  | 'Ingredients to Video'
  | 'Text to Audio'
  | 'Multimodal to text';

export interface ModelCapability {
  supportedModes: GenerationMode[];
  maxReferenceImages: number; // Max images for ingredients/frames modes
  supportedAspectRatios: string[]; // e.g., ['16:9', '1:1']
  supportedResolutions: ('1K' | '2K' | '4K')[]; // e.g., ['1K', '2K', '4K']
  supportedDurations: number[];
  supportsAudio?: boolean; // For video
  supportsNegativePrompt?: boolean;
  supportsGoogleSearch?: boolean;
  supportsVoice?: boolean;
  supportsLanguage?: boolean;
  supportsSeed?: boolean;
  supportsVideoReference?: boolean;
  /**
   * Whether sampling temperature can be set. Most Gemini image models accept
   * it; Nano Banana 2.1 and 3 reject it, Imagen does not expose it, and Gemini
   * Omni rejects it outright.
   */
  supportsTemperature?: boolean;
  /** Most outputs one prompt may ask for. Absent means MAX_OUTPUTS. */
  maxOutputs?: number;
  /**
   * Accepts a reference video or audio in Ingredients to Video. Only Gemini
   * Omni does: the backend's Veo path accepts both fields but never sends
   * them to Veo.
   */
  supportsReferenceMedia?: boolean;
  /**
   * Accepts a reference audio, on top of supportsReferenceMedia. Omni 1.2
   * takes a reference video but its API has no audio input.
   */
  supportsAudioReference?: boolean;
  /**
   * Longest duration once the request carries a reference, a source video or
   * an end frame; the API takes longer clips only for plain text or a start
   * frame. Absent means supportedDurations is not narrowed.
   */
  maxConstrainedDuration?: number;
}

export interface GenerationModelConfig {
  value: string; // API value
  viewValue: string; // Display name
  type: GenerationType;
  icon?: string; // Material icon name
  imageSrc?: string; // For custom image icons (like banana)
  isSvg?: boolean; // If icon is an SVG
  isImage?: boolean; // If icon is an image
  capabilities: ModelCapability;
}

// Canonical set of Gemini Omni video model API values. Keep in sync with the
// backend GenerationModelEnum Omni members (see base_dto.GenerationModelEnum.is_omni).
export const OMNI_MODEL_VALUES: readonly string[] = [
  'gemini-omni-generate-preview',
  'gemini-omni-flash-preview',
  'gemini-omni-1.1-flash-preview',
  'gemini-omni-1.2-flash',
];

export function isOmniModelValue(value?: string | null): boolean {
  return !!value && OMNI_MODEL_VALUES.includes(value);
}

/**
 * The model Edit with Omni opens on. The backend continues the interaction
 * only on the model that made the item, so that model when the picker offers
 * it; otherwise the bare 'gemini-omni' prefix, which resolves to the first
 * Omni entry.
 */
export function editWithOmniModel(itemModel?: string | null): string {
  return itemModel &&
    isOmniModelValue(itemModel) &&
    MODEL_CONFIGS.some(m => m.value === itemModel)
    ? itemModel
    : 'gemini-omni';
}

/** What a video request carries that can shorten the longest allowed clip. */
export interface DurationInputs {
  /** A reference image, video or audio; a start frame alone is not one. */
  hasReferences?: boolean;
  hasSourceVideo?: boolean;
  hasEndFrame?: boolean;
}

/** The durations `model` offers for a request carrying `inputs`. */
export function durationsFor(
  model: GenerationModelConfig | undefined,
  inputs: DurationInputs = {},
): number[] {
  const durations = model?.capabilities?.supportedDurations ?? [];
  const cap = model?.capabilities?.maxConstrainedDuration;
  if (
    cap === undefined ||
    !(inputs.hasReferences || inputs.hasSourceVideo || inputs.hasEndFrame)
  ) {
    return durations;
  }
  return durations.filter(d => d <= cap);
}

/** The backend accepts 1 to 4 outputs per request (number_of_media). */
export const MAX_OUTPUTS = 4;

/**
 * Takes per prompt until the user picks more. One by product decision: extra
 * takes cost extra tokens, so the user opts in.
 */
export const DEFAULT_OUTPUTS = 1;

export function maxOutputsFor(
  model: GenerationModelConfig | undefined,
): number {
  return model?.capabilities?.maxOutputs ?? MAX_OUTPUTS;
}

/** The count a request should carry: the user's choice, within the model's limit. */
export function clampOutputs(
  requested: number | null | undefined,
  model: GenerationModelConfig | undefined,
): number {
  const wanted = Math.floor(Number(requested)) || DEFAULT_OUTPUTS;
  return Math.max(1, Math.min(wanted, maxOutputsFor(model)));
}

export const MODEL_CONFIGS: GenerationModelConfig[] = [
  // --- Image Models ---
  {
    value: 'gemini-3.1-flash-image',
    viewValue: 'Nano Banana 2',
    type: 'IMAGE',
    imageSrc: 'assets/images/banana-peel.png',
    isImage: true,
    capabilities: {
      supportedModes: ['Text to Image', 'Ingredients to Image'],
      maxReferenceImages: 14,
      supportedAspectRatios: [
        '1:1',
        '16:9',
        '9:16',
        '3:4',
        '4:3',
        '2:3',
        '3:2',
        '4:5',
        '5:4',
        '21:9',
        '1:4',
        '4:1',
        '1:8',
        '8:1',
      ], // All
      supportedResolutions: ['1K', '2K', '4K'],
      supportedDurations: [],
      supportsTemperature: true,
      supportsGoogleSearch: true,
      supportsVideoReference: true,
    },
  },
  {
    value: 'gemini-nano-banana-2.1',
    viewValue: 'Nano Banana 2.1',
    type: 'IMAGE',
    imageSrc: 'assets/images/banana-peel.png',
    isImage: true,
    capabilities: {
      supportedModes: ['Text to Image', 'Ingredients to Image'],
      maxReferenceImages: 14,
      supportedAspectRatios: [
        '1:1',
        '16:9',
        '9:16',
        '3:4',
        '4:3',
        '2:3',
        '3:2',
        '4:5',
        '5:4',
        '21:9',
        '1:4',
        '4:1',
        '1:8',
        '8:1',
      ],
      supportedResolutions: ['1K', '2K', '4K'],
      supportedDurations: [],
      // The API errors on temperature, seed, topK and topP for this model.
      supportsGoogleSearch: true,
      supportsVideoReference: true,
    },
  },
  {
    value: 'gemini-nano-banana-3',
    viewValue: 'Nano Banana 3',
    type: 'IMAGE',
    imageSrc: 'assets/images/banana-peel.png',
    isImage: true,
    capabilities: {
      supportedModes: ['Text to Image', 'Ingredients to Image'],
      maxReferenceImages: 14,
      supportedAspectRatios: [
        '1:1',
        '16:9',
        '9:16',
        '3:4',
        '4:3',
        '2:3',
        '3:2',
        '4:5',
        '5:4',
        '21:9',
        '1:4',
        '4:1',
        '1:8',
        '8:1',
      ],
      supportedResolutions: ['1K', '2K', '4K'],
      supportedDurations: [],
      // The API errors on temperature, seed, topK and topP for this model.
      supportsGoogleSearch: true,
      supportsVideoReference: true,
    },
  },
  {
    value: 'gemini-3.1-flash-lite-image',
    viewValue: 'Nano Banana 2 Lite',
    type: 'IMAGE',
    imageSrc: 'assets/images/banana-peel.png',
    isImage: true,
    capabilities: {
      supportedModes: ['Text to Image', 'Ingredients to Image'],
      maxReferenceImages: 14,
      supportedAspectRatios: [
        '1:1',
        '16:9',
        '9:16',
        '3:4',
        '4:3',
        '2:3',
        '3:2',
        '4:5',
        '5:4',
        '21:9',
        '1:4',
        '4:1',
        '1:8',
        '8:1',
      ], // All
      supportedResolutions: ['1K'],
      supportedDurations: [],
      supportsTemperature: true,
      supportsGoogleSearch: true,
      supportsVideoReference: true,
    },
  },
  {
    value: 'gemini-3-pro-image',
    viewValue: 'Nano Banana Pro',
    type: 'IMAGE',
    imageSrc: 'assets/images/banana-peel.png',
    isImage: true,
    capabilities: {
      supportedModes: ['Text to Image', 'Ingredients to Image'],
      maxReferenceImages: 14,
      supportedAspectRatios: [
        '1:1',
        '16:9',
        '9:16',
        '3:4',
        '4:3',
        '2:3',
        '3:2',
        '4:5',
        '5:4',
        '21:9',
      ], // All
      supportedResolutions: ['1K', '2K', '4K'],
      supportedDurations: [],
      supportsTemperature: true,
      supportsGoogleSearch: true,
      supportsVideoReference: true,
    },
  },
  {
    value: 'gemini-2.5-flash-image',
    viewValue: 'Nano Banana',
    type: 'IMAGE',
    imageSrc: 'assets/images/banana-peel.png',
    isImage: true,
    capabilities: {
      supportedModes: ['Text to Image', 'Ingredients to Image'],
      maxReferenceImages: 2,
      supportedAspectRatios: [
        '1:1',
        '16:9',
        '9:16',
        '3:4',
        '4:3',
        '2:3',
        '3:2',
        '4:5',
        '5:4',
        '21:9',
      ],
      supportedResolutions: ['1K', '2K', '4K'],
      supportedDurations: [],
      supportsVideoReference: true,
      supportsTemperature: true,
    },
  },

  // --- Text Models ---
  {
    value: 'gemini-2.5-pro',
    viewValue: 'Gemini 2.5 Pro',
    type: 'TEXT',
    icon: 'gemini-spark-icon',
    isSvg: true,
    capabilities: {
      supportedModes: ['Multimodal to text'],
      maxReferenceImages: 10,
      supportedAspectRatios: [],
      supportedResolutions: [],
      supportedDurations: [],
    },
  },
  {
    value: 'gemini-2.5-flash',
    viewValue: 'Gemini 2.5 Flash',
    type: 'TEXT',
    icon: 'gemini-spark-icon',
    isSvg: true,
    capabilities: {
      supportedModes: ['Multimodal to text'],
      maxReferenceImages: 10,
      supportedAspectRatios: [],
      supportedResolutions: [],
      supportedDurations: [],
    },
  },
  {
    value: 'gemini-3-pro-preview',
    viewValue: 'Gemini 3 Pro Preview',
    type: 'TEXT',
    icon: 'gemini-spark-icon',
    isSvg: true,
    capabilities: {
      supportedModes: ['Multimodal to text'],
      maxReferenceImages: 10,
      supportedAspectRatios: [],
      supportedResolutions: [],
      supportedDurations: [],
    },
  },
  {
    value: 'gemini-3-flash-preview',
    viewValue: 'Gemini 3 Flash Preview',
    type: 'TEXT',
    icon: 'gemini-spark-icon',
    isSvg: true,
    capabilities: {
      supportedModes: ['Multimodal to text'],
      maxReferenceImages: 10,
      supportedAspectRatios: [],
      supportedResolutions: [],
      supportedDurations: [],
    },
  },
  {
    value: 'gemini-3.7-flash',
    viewValue: 'Gemini 3.7 Flash',
    type: 'TEXT',
    icon: 'gemini-spark-icon',
    isSvg: true,
    capabilities: {
      supportedModes: ['Multimodal to text'],
      maxReferenceImages: 10,
      supportedAspectRatios: [],
      supportedResolutions: [],
      supportedDurations: [],
    },
  },
  {
    value: 'gemini-3.1-pro-preview',
    viewValue: 'Gemini 3.1 Pro Preview',
    type: 'TEXT',
    icon: 'gemini-spark-icon',
    isSvg: true,
    capabilities: {
      supportedModes: ['Multimodal to text'],
      maxReferenceImages: 10,
      supportedAspectRatios: [],
      supportedResolutions: [],
      supportedDurations: [],
    },
  },
  {
    value: 'gemini-3.1-flash-preview',
    viewValue: 'Gemini 3.1 Flash Preview',
    type: 'TEXT',
    icon: 'gemini-spark-icon',
    isSvg: true,
    capabilities: {
      supportedModes: ['Multimodal to text'],
      maxReferenceImages: 10,
      supportedAspectRatios: [],
      supportedResolutions: [],
      supportedDurations: [],
    },
  },
  {
    value: 'gemini-3.1-flash-lite-preview',
    viewValue: 'Gemini 3.1 Flash Lite Preview',
    type: 'TEXT',
    icon: 'gemini-spark-icon',
    isSvg: true,
    capabilities: {
      supportedModes: ['Multimodal to text'],
      maxReferenceImages: 10,
      supportedAspectRatios: [],
      supportedResolutions: [],
      supportedDurations: [],
    },
  },
  // --- Video Models ---
  {
    value: 'gemini-omni-1.1-flash-preview',
    viewValue: 'Gemini Omni 1.1 Flash',
    type: 'VIDEO',
    icon: 'layers',
    capabilities: {
      supportedModes: [
        'Text to Video',
        'Ingredients to Video',
        'Frames to Video',
      ],
      maxReferenceImages: 3,
      supportedAspectRatios: ['16:9', '9:16'],
      supportedResolutions: [],
      supportedDurations: [4, 6, 8, 10],
      supportsAudio: true,
      supportsReferenceMedia: true,
      supportsAudioReference: true,
    },
  },
  // After 1.1: remix and Edit with Omni resolve the 'gemini-omni' prefix to the
  // first match in this list.
  {
    value: 'gemini-omni-1.2-flash',
    viewValue: 'Gemini Omni 1.2 Flash',
    type: 'VIDEO',
    icon: 'layers',
    capabilities: {
      supportedModes: [
        'Text to Video',
        'Ingredients to Video',
        'Frames to Video',
      ],
      maxReferenceImages: 3,
      supportedAspectRatios: ['16:9', '9:16'],
      supportedResolutions: [],
      supportedDurations: [4, 6, 8, 10, 12, 15],
      maxConstrainedDuration: 10,
      supportsAudio: true,
      supportsReferenceMedia: true,
    },
  },
  {
    value: 'veo-3.1-generate-001',
    viewValue: 'Veo 3.1',
    type: 'VIDEO',
    icon: 'volume_up',
    capabilities: {
      supportedModes: [
        'Text to Video',
        'Ingredients to Video',
        'Frames to Video',
      ], // Assuming ingredients = image-to-video
      maxReferenceImages: 3,
      supportedAspectRatios: ['16:9', '9:16'],
      supportedResolutions: ['1K', '2K', '4K'],
      supportedDurations: [4, 6, 8],
      supportsAudio: true,
    },
  },
  {
    value: 'veo-3.1-lite-generate-001',
    viewValue: 'Veo 3.1 Lite',
    type: 'VIDEO',
    icon: 'volume_up',
    capabilities: {
      // Vertex lists reference images as not supported on Veo 3.1 Lite, so
      // the video page moves Ingredients to Video to a model that takes them.
      // maxReferenceImages stays at 3 so the add slot opens before the switch.
      supportedModes: ['Text to Video', 'Frames to Video'],
      maxReferenceImages: 3,
      supportedAspectRatios: ['16:9', '9:16'],
      supportedResolutions: ['1K', '2K'],
      supportedDurations: [4, 6, 8],
      supportsAudio: true,
    },
  },
  {
    value: 'veo-3.1-lite-generate-preview',
    viewValue: 'Veo 3.1 Lite (Preview)',
    type: 'VIDEO',
    icon: 'volume_up',
    capabilities: {
      // Vertex lists reference images as not supported on Veo 3.1 Lite, so
      // the video page moves Ingredients to Video to a model that takes them.
      // maxReferenceImages stays at 3 so the add slot opens before the switch.
      supportedModes: ['Text to Video', 'Frames to Video'],
      maxReferenceImages: 3,
      supportedAspectRatios: ['16:9', '9:16'],
      supportedResolutions: ['1K', '2K'],
      supportedDurations: [4, 6, 8],
      supportsAudio: true,
    },
  },
  {
    value: 'veo-3.1-fast-generate-001',
    viewValue: 'Veo 3.1 Fast',
    type: 'VIDEO',
    icon: 'volume_up',
    capabilities: {
      supportedModes: [
        'Text to Video',
        'Ingredients to Video',
        'Frames to Video',
      ],
      maxReferenceImages: 3,
      supportedAspectRatios: ['16:9', '9:16'],
      supportedResolutions: ['1K', '2K', '4K'],
      supportedDurations: [4, 6, 8],
      supportsAudio: true,
    },
  },

  // --- Audio Models ---
  {
    value: 'lyria-002',
    viewValue: 'Lyria',
    type: 'AUDIO',
    icon: 'music_note',
    capabilities: {
      supportedModes: ['Text to Audio'],
      maxReferenceImages: 0,
      supportedAspectRatios: [],
      supportedResolutions: [],
      supportedDurations: [],
      supportsSeed: true,
      supportsNegativePrompt: true,
      supportsVoice: false,
      supportsLanguage: false,
    },
  },
  {
    value: 'lyria-3-clip-preview',
    viewValue: 'Lyria 3 Clip Preview',
    type: 'AUDIO',
    icon: 'music_note',
    capabilities: {
      supportedModes: ['Text to Audio'],
      maxReferenceImages: 0,
      supportedAspectRatios: [],
      supportedResolutions: [],
      supportedDurations: [],
      supportsSeed: true,
      supportsNegativePrompt: true,
      supportsVoice: false,
      supportsLanguage: false,
    },
  },
  {
    value: 'lyria-3-pro-preview',
    viewValue: 'Lyria 3 Pro Preview',
    type: 'AUDIO',
    icon: 'music_note',
    capabilities: {
      supportedModes: ['Text to Audio'],
      maxReferenceImages: 0,
      supportedAspectRatios: [],
      supportedResolutions: [],
      supportedDurations: [],
      supportsSeed: true,
      supportsNegativePrompt: true,
      supportsVoice: false,
      supportsLanguage: false,
    },
  },
  {
    value: 'gemini-2.5-flash-tts',
    viewValue: 'Gemini 2.5 Flash TTS',
    type: 'AUDIO',
    icon: 'record_voice_over',
    capabilities: {
      supportedModes: ['Text to Audio'],
      maxReferenceImages: 0,
      supportedAspectRatios: [],
      supportedResolutions: [],
      supportedDurations: [],
      supportsVoice: true,
      supportsLanguage: true,
      supportsSeed: false,
      supportsNegativePrompt: false,
    },
  },
  {
    value: 'gemini-3.1-flash-tts-preview',
    viewValue: 'Gemini 3.1 Flash TTS Preview',
    type: 'AUDIO',
    icon: 'record_voice_over',
    capabilities: {
      supportedModes: ['Text to Audio'],
      maxReferenceImages: 0,
      supportedAspectRatios: [],
      supportedResolutions: [],
      supportedDurations: [],
      supportsVoice: true,
      supportsLanguage: true,
      supportsSeed: false,
      supportsNegativePrompt: false,
    },
  },
  {
    value: 'chirp_3',
    viewValue: 'Chirp',
    type: 'AUDIO',
    icon: 'music_note',
    capabilities: {
      supportedModes: ['Text to Audio'],
      maxReferenceImages: 0,
      supportedAspectRatios: [],
      supportedResolutions: [],
      supportedDurations: [],
      supportsVoice: true,
      supportsLanguage: true,
      supportsSeed: false,
      supportsNegativePrompt: false,
    },
  },
];

export const ASPECT_RATIO_LABELS: Record<string, string> = {
  '1:1': '1:1 (Square)',
  '16:9': '16:9 (Landscape)',
  '9:16': '9:16 (Portrait)',
  '4:3': '4:3 (Standard)',
  '3:4': '3:4 (Portrait)',
  '2:3': '2:3 (Classic)',
  '3:2': '3:2 (Classic Landscape)',
  '4:5': '4:5 (Social Portrait)',
  '5:4': '5:4 (Social Landscape)',
  '21:9': '21:9 (Cinematic)',
  '1:4': '1:4 (Skyscraper)',
  '4:1': '4:1 (Banner)',
  '1:8': '1:8 (Tall Ribbon)',
  '8:1': '8:1 (Wide Ribbon)',
};
