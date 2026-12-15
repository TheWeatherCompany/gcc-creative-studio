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

import {GalleryItem} from '../../common/models/gallery-item.model';
import {editWithOmniNavigation} from './feed-navigation';

describe('editWithOmniNavigation', () => {
  const video = (model?: string) =>
    ({
      id: 7,
      itemType: 'media_item',
      mimeType: 'video/mp4',
      model,
    }) as unknown as GalleryItem;

  it('should carry the take being edited', () => {
    const {remixState} = editWithOmniNavigation(video(), 2);

    expect(remixState!['parentMediaItemId']).toBe(7);
    expect(remixState!['parentMediaIndex']).toBe(2);
  });

  // The backend continues the interaction only on the model that made it.
  [
    ['gemini-omni-1.2-flash', 'gemini-omni-1.2-flash'],
    ['gemini-omni-1.1-flash-preview', 'gemini-omni-1.1-flash-preview'],
    // An Omni model the picker does not offer, a non-Omni model and an item
    // with no model keep the prefix that resolves to the first Omni entry.
    ['gemini-omni-flash-preview', 'gemini-omni'],
    ['veo-3.1-generate-001', 'gemini-omni'],
    [undefined, 'gemini-omni'],
  ].forEach(([itemModel, expected]) => {
    it(`should open an item made by ${itemModel} on ${expected}`, () => {
      const {remixState} = editWithOmniNavigation(video(itemModel), 0);

      expect(remixState!['generationModel']).toBe(expected);
    });
  });
});
