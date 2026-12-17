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

import {Component} from '@angular/core';
import {TestBed} from '@angular/core/testing';
import {Router, Routes, provideRouter} from '@angular/router';
import {RouterTestingHarness} from '@angular/router/testing';
import {routes} from './app-routing.module';
import {AuthGuardService} from './common/services/auth.guard.service';
import {
  DEFAULT_FEATURE_FLAGS,
  FEATURE_FLAGS,
  FeatureFlags,
} from './common/config/feature-flags';

@Component({template: '', standalone: true})
class StubComponent {}

/**
 * The app's real route table with its real guards, minus the screens: every
 * component is a stub and lazy modules are dropped, so the test follows only
 * the redirects and canActivate checks that decide where a URL ends up.
 */
function withStubScreens(table: Routes): Routes {
  return table.map(route => ({
    ...route,
    ...(route.component ? {component: StubComponent} : {}),
    ...(route.loadChildren ? {loadChildren: undefined, children: []} : {}),
    ...(route.children ? {children: withStubScreens(route.children)} : {}),
  }));
}

describe('hidden feature routes', () => {
  const hiddenUrls = [
    '/workflows',
    '/workflows/new',
    '/workflows/edit/1',
    '/workflows/7/executions',
    '/workbench',
    '/projects',
  ];

  async function visit(url: string, flags: FeatureFlags): Promise<string> {
    TestBed.configureTestingModule({
      providers: [
        provideRouter(withStubScreens(routes)),
        // Sign-in is not under test here.
        {provide: AuthGuardService, useValue: {canActivate: () => true}},
        {provide: FEATURE_FLAGS, useValue: flags},
      ],
    });
    const harness = await RouterTestingHarness.create();
    await harness.navigateByUrl(url);
    return TestBed.inject(Router).url;
  }

  for (const url of hiddenUrls) {
    it(`sends ${url} to the home page while its feature is off`, async () => {
      expect(await visit(url, DEFAULT_FEATURE_FLAGS)).toBe('/');
    });
  }

  const reachable: [string, string, Partial<FeatureFlags>][] = [
    ['/workflows', '/workflows', {workflows: true}],
    ['/workflows/new', '/workflows/new', {workflows: true}],
    ['/workflows/edit/1', '/workflows/edit/1', {workflows: true}],
    ['/workbench', '/workbench', {agents: true}],
    // The old URL still lands on the workbench.
    ['/projects', '/workbench', {agents: true}],
  ];
  for (const [url, ends, on] of reachable) {
    it(`takes ${url} to ${ends} once its feature is on`, async () => {
      expect(await visit(url, {...DEFAULT_FEATURE_FLAGS, ...on})).toBe(ends);
    });
  }
});
