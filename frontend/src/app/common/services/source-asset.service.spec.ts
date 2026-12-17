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

import {provideHttpClient} from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import {TestBed} from '@angular/core/testing';
import {WorkspaceStateService} from '../../services/workspace/workspace-state.service';
import {ROUTING_CASES} from '../../testing/workspace-routing.testing';
import {SourceAssetService} from './source-asset.service';

describe('SourceAssetService upload target', () => {
  afterEach(() => TestBed.inject(HttpTestingController).verify());

  for (const c of ROUTING_CASES) {
    it(`uploads to the output workspace when the caller names none, with ${c.name} active`, () => {
      const workspaceState = {};
      c.route(workspaceState);
      TestBed.configureTestingModule({
        providers: [
          provideHttpClient(),
          provideHttpClientTesting(),
          {provide: WorkspaceStateService, useValue: workspaceState},
        ],
      });
      const http = TestBed.inject(HttpTestingController);

      TestBed.inject(SourceAssetService)
        .uploadAsset(new File(['x'], 'ref.png', {type: 'image/png'}))
        .subscribe();

      const req = http.expectOne(r => r.url.endsWith('/source_assets/upload'));
      expect((req.request.body as FormData).get('workspaceId')).toBe(
        String(c.workspaceId),
      );
      req.flush({});
      // A landed upload refreshes the asset list.
      http.match(r => r.url.endsWith('/source_assets/search'));
    });
  }
});
