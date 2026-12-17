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

import {WorkspaceScope} from '../common/models/workspace.model';
import {WorkspaceStateService} from '../services/workspace/workspace-state.service';

export const PERSONAL_WORKSPACE_ID = 11;
export const SHARED_WORKSPACE_ID = 22;

const ROUTING_METHODS = [
  'getActiveWorkspaceId',
  'getOutputWorkspaceId',
  'personalWorkspaceId',
  'getTargetWorkspaceParam',
  'getReferencedGenerationWorkspaceParams',
] as const;

/**
 * Points a WorkspaceStateService stub's routing methods at a real service in
 * which the caller's personal workspace is loaded and a shared one is active.
 * A generation surface tested through this sends wherever the real routing
 * says, so a return to personal-first output fails its test.
 */
export function routeWithSharedWorkspaceActive(stub: object): void {
  const state = new WorkspaceStateService();
  state.setWorkspaces([
    {
      id: PERSONAL_WORKSPACE_ID,
      name: 'My Workspace',
      ownerId: '1',
      scope: WorkspaceScope.PERSONAL,
      members: [],
      memberIds: [],
    },
    {
      id: SHARED_WORKSPACE_ID,
      name: 'Shared',
      ownerId: '2',
      scope: WorkspaceScope.PUBLIC,
      members: [],
      memberIds: [],
    },
  ]);
  state.setActiveWorkspaceId(SHARED_WORKSPACE_ID, {persist: false});
  for (const name of ROUTING_METHODS) {
    (stub as Record<string, unknown>)[name] = () => state[name]();
  }
}
