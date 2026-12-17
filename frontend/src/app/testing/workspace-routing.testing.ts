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

import {WorkspaceRole} from '../common/models/workspace-member.model';
import {Workspace, WorkspaceScope} from '../common/models/workspace.model';
import {WorkspaceStateService} from '../services/workspace/workspace-state.service';

export const PERSONAL_WORKSPACE_ID = 11;
export const SHARED_WORKSPACE_ID = 22;
export const READ_ONLY_WORKSPACE_ID = 33;

const ROUTING_METHODS = [
  'getActiveWorkspaceId',
  'getOutputWorkspaceId',
  'personalWorkspaceId',
  'getTargetWorkspaceParam',
  'getReferencedGenerationWorkspaceParams',
] as const;

const WORKSPACES: Workspace[] = [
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
  {
    id: READ_ONLY_WORKSPACE_ID,
    name: 'Team (viewer)',
    ownerId: '2',
    scope: WorkspaceScope.PRIVATE,
    currentUserRole: WorkspaceRole.VIEWER,
    members: [],
    memberIds: [],
  },
];

/**
 * Points a WorkspaceStateService stub's routing methods at a real service in
 * which the caller's personal workspace is loaded and `activeId` is active.
 * A surface tested through this sends wherever the real routing says.
 */
function routeWithActive(stub: object, activeId: number): void {
  const state = new WorkspaceStateService();
  state.setWorkspaces(WORKSPACES);
  state.setActiveWorkspaceId(activeId, {persist: false});
  for (const name of ROUTING_METHODS) {
    (stub as Record<string, unknown>)[name] = () => state[name]();
  }
}

/** A shared workspace the caller may write to is active. */
export function routeWithSharedWorkspaceActive(stub: object): void {
  routeWithActive(stub, SHARED_WORKSPACE_ID);
}

/** A PRIVATE workspace in which the caller is a VIEWER is active. */
export function routeWithReadOnlyWorkspaceActive(stub: object): void {
  routeWithActive(stub, READ_ONLY_WORKSPACE_ID);
}

export interface RoutingCase {
  name: string;
  route: (stub: object) => void;
  /** Where outputs and uploads must go. */
  workspaceId: number;
  /** What a generation that takes one must send as `contextWorkspaceId`. */
  contextWorkspaceId: number | undefined;
}

/**
 * The two routes every generation and upload surface is tested on: output
 * stays in a writable active workspace, and moves to My Workspace, with the
 * active one as context, when the caller can only read it.
 */
export const ROUTING_CASES: RoutingCase[] = [
  {
    name: 'a shared workspace',
    route: routeWithSharedWorkspaceActive,
    workspaceId: SHARED_WORKSPACE_ID,
    contextWorkspaceId: undefined,
  },
  {
    name: 'a read-only team workspace',
    route: routeWithReadOnlyWorkspaceActive,
    workspaceId: PERSONAL_WORKSPACE_ID,
    contextWorkspaceId: READ_ONLY_WORKSPACE_ID,
  },
];
