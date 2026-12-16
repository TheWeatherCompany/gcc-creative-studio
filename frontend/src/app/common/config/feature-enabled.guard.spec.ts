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

import {TestBed} from '@angular/core/testing';
import {Router, UrlTree} from '@angular/router';
import {RouterTestingModule} from '@angular/router/testing';
import {featureEnabled} from './feature-enabled.guard';
import {DEFAULT_FEATURE_FLAGS, FEATURE_FLAGS} from './feature-flags';

describe('featureEnabled guard', () => {
  const run = (guardFeature: 'workflows' | 'agents' | 'googleDrive') =>
    TestBed.runInInjectionContext(() =>
      featureEnabled(guardFeature)({} as never, {} as never),
    );

  beforeEach(() => {
    TestBed.configureTestingModule({imports: [RouterTestingModule]});
  });

  it('keeps every hidden feature off by default', () => {
    expect(DEFAULT_FEATURE_FLAGS).toEqual({
      workflows: false,
      agents: false,
      googleDrive: false,
    });
  });

  it('redirects a direct visit to a hidden feature to the home page', () => {
    const result = run('workflows');

    expect(result instanceof UrlTree).toBeTrue();
    expect(TestBed.inject(Router).serializeUrl(result as UrlTree)).toBe('/');
  });

  it('lets the visit through once its own flag is on', () => {
    TestBed.overrideProvider(FEATURE_FLAGS, {
      useValue: {...DEFAULT_FEATURE_FLAGS, workflows: true},
    });

    expect(run('workflows')).toBeTrue();
  });

  it('checks the flag of the feature it guards, not another one', () => {
    TestBed.overrideProvider(FEATURE_FLAGS, {
      useValue: {...DEFAULT_FEATURE_FLAGS, workflows: true},
    });

    expect(run('agents') instanceof UrlTree).toBeTrue();
  });
});
