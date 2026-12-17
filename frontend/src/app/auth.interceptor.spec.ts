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
import {
  HTTP_INTERCEPTORS,
  HttpClient,
  HttpHeaders,
  provideHttpClient,
  withInterceptorsFromDi,
} from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import {EMPTY, of, throwError} from 'rxjs';

import {AuthInterceptor} from './auth.interceptor';
import {AuthService} from './common/services/auth.service';

describe('AuthInterceptor', () => {
  let http: HttpClient;
  let httpMock: HttpTestingController;
  let authService: jasmine.SpyObj<AuthService>;

  beforeEach(() => {
    authService = jasmine.createSpyObj<AuthService>('AuthService', [
      'getValidIdentityPlatformToken$',
      'renewAfterUnauthorized$',
      'onSessionRenewalFailed',
      'recordRejectedRenewedToken',
    ]);
    TestBed.configureTestingModule({
      providers: [
        {provide: AuthService, useValue: authService},
        {provide: HTTP_INTERCEPTORS, useClass: AuthInterceptor, multi: true},
        provideHttpClient(withInterceptorsFromDi()),
        provideHttpClientTesting(),
      ],
    });
    http = TestBed.inject(HttpClient);
    httpMock = TestBed.inject(HttpTestingController);
  });

  afterEach(() => httpMock.verify());

  it('adds the bearer token to backend requests', () => {
    authService.getValidIdentityPlatformToken$.and.returnValue(of('tok'));

    http.get('/api/thing').subscribe();

    const req = httpMock.expectOne('/api/thing');
    expect(req.request.headers.get('Authorization')).toBe('Bearer tok');
    req.flush({});
  });

  it('passes through requests that already carry an explicit Authorization header', () => {
    const headers = new HttpHeaders().set('Authorization', 'Bearer explicit');

    http.get('/api/users/me', {headers}).subscribe();

    const req = httpMock.expectOne('/api/users/me');
    expect(req.request.headers.get('Authorization')).toBe('Bearer explicit');
    expect(authService.getValidIdentityPlatformToken$).not.toHaveBeenCalled();
    req.flush({});
  });

  it('drops requests quietly when there is no session (no sign-out)', () => {
    authService.getValidIdentityPlatformToken$.and.returnValue(EMPTY);

    http.get('/api/thing').subscribe();

    httpMock.expectNone('/api/thing');
    expect(authService.onSessionRenewalFailed).not.toHaveBeenCalled();
  });

  it('reports renewal errors and rethrows them to the caller', () => {
    authService.getValidIdentityPlatformToken$.and.returnValue(
      throwError(() => new Error('silent sign-in failed')),
    );
    const onError = jasmine.createSpy('onError');

    http.get('/api/thing').subscribe({error: onError});

    expect(onError).toHaveBeenCalled();
    expect(authService.onSessionRenewalFailed).toHaveBeenCalled();
  });

  it('does not report 500, 403 or 503 backend HTTP errors as session failures', () => {
    authService.getValidIdentityPlatformToken$.and.returnValue(of('tok'));
    const on500 = jasmine.createSpy('on500');
    const on403 = jasmine.createSpy('on403');
    const on503 = jasmine.createSpy('on503');

    http.get('/api/thing').subscribe({error: on500});
    httpMock
      .expectOne('/api/thing')
      .flush('boom', {status: 500, statusText: 'Server Error'});

    http.get('/api/admin-only').subscribe({error: on403});
    httpMock
      .expectOne('/api/admin-only')
      .flush({detail: 'Forbidden'}, {status: 403, statusText: 'Forbidden'});

    // The backend's answer when Okta's signing keys cannot be fetched. The
    // token was never judged, so signing in again would only loop.
    http.get('/api/users/me').subscribe({error: on503});
    httpMock.expectOne('/api/users/me').flush(
      {
        detail: 'The sign-in service could not be reached. Try again shortly.',
      },
      {status: 503, statusText: 'Service Unavailable'},
    );

    expect(on500).toHaveBeenCalled();
    expect(on403).toHaveBeenCalled();
    expect(on503).toHaveBeenCalled();
    expect(authService.renewAfterUnauthorized$).not.toHaveBeenCalled();
    expect(authService.onSessionRenewalFailed).not.toHaveBeenCalled();
  });

  it('renews once and retries once on a backend 401 (e.g. slow client clock)', () => {
    authService.getValidIdentityPlatformToken$.and.returnValue(of('stale-tok'));
    authService.renewAfterUnauthorized$.and.returnValue(of('fresh-tok'));
    let responseBody: unknown;

    http.get('/api/thing').subscribe(res => (responseBody = res));

    const first = httpMock.expectOne('/api/thing');
    expect(first.request.headers.get('Authorization')).toBe('Bearer stale-tok');
    first.flush(
      {detail: 'Token expired'},
      {status: 401, statusText: 'Unauthorized'},
    );

    expect(authService.renewAfterUnauthorized$).toHaveBeenCalledOnceWith(
      'stale-tok',
    );
    const retried = httpMock.expectOne('/api/thing');
    expect(retried.request.headers.get('Authorization')).toBe(
      'Bearer fresh-tok',
    );
    retried.flush({ok: true});
    expect(responseBody).toEqual({ok: true});
    expect(authService.onSessionRenewalFailed).not.toHaveBeenCalled();
  });

  it('does not loop if the retried request also returns 401', () => {
    authService.getValidIdentityPlatformToken$.and.returnValue(of('stale-tok'));
    authService.renewAfterUnauthorized$.and.returnValue(of('fresh-tok'));
    const onError = jasmine.createSpy('onError');

    http.get('/api/thing').subscribe({error: onError});

    httpMock
      .expectOne('/api/thing')
      .flush(
        {detail: 'Token expired'},
        {status: 401, statusText: 'Unauthorized'},
      );
    httpMock
      .expectOne('/api/thing')
      .flush(
        {detail: 'Still unauthorized'},
        {status: 401, statusText: 'Unauthorized'},
      );

    expect(authService.renewAfterUnauthorized$).toHaveBeenCalledTimes(1);
    expect(authService.recordRejectedRenewedToken).toHaveBeenCalledOnceWith(
      'fresh-tok',
    );
    expect(onError).toHaveBeenCalled();
  });

  it('skips 401 renewal when backend rejects an unauthorized organization', () => {
    authService.getValidIdentityPlatformToken$.and.returnValue(of('tok'));
    const onError = jasmine.createSpy('onError');

    http.get('/api/thing').subscribe({error: onError});
    httpMock
      .expectOne('/api/thing')
      .flush(
        {detail: 'User is not authorized to access this application.'},
        {status: 401, statusText: 'Unauthorized'},
      );

    expect(authService.renewAfterUnauthorized$).not.toHaveBeenCalled();
    expect(authService.onSessionRenewalFailed).not.toHaveBeenCalled();
    expect(onError).toHaveBeenCalled();
  });

  it('leaves non-backend requests untouched', () => {
    http.get('https://example.com/asset.json').subscribe();
    http.get('//evil.example/asset.json').subscribe();

    const httpsReq = httpMock.expectOne('https://example.com/asset.json');
    expect(httpsReq.request.headers.has('Authorization')).toBeFalse();
    httpsReq.flush({});

    const protoRelReq = httpMock.expectOne('//evil.example/asset.json');
    expect(protoRelReq.request.headers.has('Authorization')).toBeFalse();
    protoRelReq.flush({});

    expect(authService.getValidIdentityPlatformToken$).not.toHaveBeenCalled();
  });
});
