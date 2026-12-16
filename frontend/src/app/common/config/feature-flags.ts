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

import {InjectionToken} from '@angular/core';

/**
 * Features that ship hidden. The backend reports no flag for these (it only
 * unmounts the routers when ENABLE_WORKFLOWS / ENABLE_AGENTS are false), so
 * the frontend hides them statically. Flip a value here only together with
 * the matching backend flag.
 */
export interface FeatureFlags {
  /** The workflows nav entry and routes. Backend: ENABLE_WORKFLOWS. */
  workflows: boolean;
  /** The agent workbench nav entry and routes. Backend: ENABLE_AGENTS. */
  agents: boolean;
  /** Import from Google Drive. Needs a Google client id we do not ship. */
  googleDrive: boolean;
}

export const DEFAULT_FEATURE_FLAGS: FeatureFlags = {
  workflows: false,
  agents: false,
  googleDrive: false,
};

export const FEATURE_FLAGS = new InjectionToken<FeatureFlags>('FEATURE_FLAGS', {
  providedIn: 'root',
  factory: () => DEFAULT_FEATURE_FLAGS,
});
