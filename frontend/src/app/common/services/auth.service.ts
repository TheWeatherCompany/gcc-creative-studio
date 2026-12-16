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

import {isPlatformBrowser} from '@angular/common';
import {HttpClient, HttpErrorResponse, HttpHeaders} from '@angular/common/http';
import {Injectable, PLATFORM_ID, inject} from '@angular/core';
import {Router} from '@angular/router';
import {BehaviorSubject, EMPTY, Observable, from, of, throwError} from 'rxjs';
import {catchError, map, switchMap, tap} from 'rxjs/operators';
import {environment} from '../../../environments/environment';
import {UserModel, UserRolesEnum} from '../models/user.model';
import {
  AuthRenewalError,
  SessionSupersededError,
  isLoginPath,
  sanitizeReturnUrl,
  toAuthRenewalError,
} from './auth-token.utils';
import {OKTA_AUTH} from './okta-auth.provider';
import {SearchService} from '../../services/search/search.service';
import {UserService} from './user.service';

const USER_DETAILS = 'USER_DETAILS';
const LOGIN_ROUTE = '/login';
const HOME_ROUTE = '/';

@Injectable({
  providedIn: 'root',
})
export class AuthService {
  /** Null during server-side rendering. See OKTA_AUTH. */
  private readonly oktaAuth = inject(OKTA_AUTH, {optional: true});
  private readonly platformId = inject(PLATFORM_ID);

  private started = false;

  /**
   * Set once a re-authentication redirect is under way. Lives only as long
   * as the page: signing in again leaves it.
   */
  private reauthenticating = false;

  /**
   * Renewed tokens the backend still answered with a 401. Also lives only as
   * long as the page.
   */
  private readonly rejectedRenewedTokens = new Set<string>();

  private readonly sessionReady = new BehaviorSubject<boolean>(false);

  /**
   * Emits true once an authenticated request will actually carry a token.
   *
   * Components that fetch on init need this. Angular builds the app shell
   * while `handleCallback()` is still exchanging the code, so a component
   * that calls the API from `ngOnInit` races the token write and loses. With
   * nothing stored yet, the interceptor drops the request. With the previous
   * session's tokens still stored, it sends the outgoing token, which the
   * backend can refuse, and the 401 handling then starts another renewal or
   * sign-in.
   *
   * A BehaviorSubject rather than an event, so a late subscriber on a plain
   * page reload (tokens already in storage, no callback to wait for) gets the
   * current answer immediately instead of hanging for an emission that
   * already happened.
   */
  readonly sessionReady$ = this.sessionReady.asObservable();

  constructor(
    private router: Router,
    private httpClient: HttpClient,
    private userService: UserService,
    private searchService: SearchService,
  ) {
    // Seeds the reload case, where tokens are already in storage and there is
    // no callback to wait for.
    //
    // `isLoginRedirect()` is the important half. Mid-callback the *previous*
    // session's tokens are usually still in storage, so `isLoggedIn()` alone
    // says yes and a component would fetch with the outgoing token. That is
    // how a stale token produced a 403 rather than a clean 401: the token was
    // real and verifiable, just issued before the current sign-in.
    if (
      isPlatformBrowser(this.platformId) &&
      !this.oktaAuth?.isLoginRedirect() &&
      this.isLoggedIn()
    ) {
      this.sessionReady.next(true);
    }
  }

  /**
   * Sends the browser to Okta to authenticate.
   *
   * `returnUrl` is stashed by okta-auth-js and handed back to
   * `handleCallback()` so a deep link survives the round trip.
   */
  async login(returnUrl: string = HOME_ROUTE): Promise<void> {
    if (!this.oktaAuth) return;

    this.oktaAuth.setOriginalUri(returnUrl);
    await this.oktaAuth.signInWithRedirect();
  }

  /**
   * Completes the redirect: exchanges the authorization code for tokens,
   * stores them, then syncs the profile with the backend.
   *
   * Emits the URL the user was originally headed for. The caller navigates;
   * doing it here would make this method impossible to test without a router.
   */
  handleCallback(): Observable<string> {
    if (!this.oktaAuth) {
      return throwError(
        () => new Error('Okta is not available outside the browser.'),
      );
    }
    const oktaAuth = this.oktaAuth;

    return from(oktaAuth.storeTokensFromRedirect()).pipe(
      switchMap(() => this.getApiToken$()),
      switchMap(token => {
        if (!token) {
          return throwError(
            () =>
              new Error(
                'Okta returned no usable token. Please try signing in again.',
              ),
          );
        }
        return this.syncUserWithBackend$(token);
      }),
      map(() => oktaAuth.getOriginalUri() || HOME_ROUTE),
      tap(() => oktaAuth.removeOriginalUri()),
    );
  }

  // Upstream's guards, interceptor and agent chat are written against the
  // session interfaces in auth-token.utils.ts. The methods below satisfy them
  // with the Okta session, so those files stay as upstream ships them.

  /**
   * The API token for upstream's interceptor and guards.
   *
   * With no session this completes without a value and sends the browser to
   * /login, except while a login redirect is being completed: then the code
   * exchange is still writing the tokens, and navigating away would abandon
   * it. A session whose renewal fails errors with AuthRenewalError, which the
   * callers hand to onSessionRenewalFailed.
   */
  getValidIdentityPlatformToken$(): Observable<string> {
    if (!this.oktaAuth || !isPlatformBrowser(this.platformId)) {
      return EMPTY;
    }
    if (!this.isLoggedIn()) {
      if (!this.isCompletingLogin()) {
        this.redirectToLogin(this.currentUrl());
      }
      return EMPTY;
    }
    return this.getApiToken$().pipe(
      switchMap(token =>
        token
          ? of(token)
          : throwError(
              () =>
                new AuthRenewalError('The Okta session could not be renewed.'),
            ),
      ),
    );
  }

  /** An expired token counts as long as a refresh token can renew it. */
  hasRenewableSession(): boolean {
    return this.isLoggedIn();
  }

  /**
   * A fresh token after the backend answered `rejectedToken` with a 401.
   *
   * Reuses a newer stored token when another request already renewed;
   * otherwise forces one renewal. Refuses to hand back a token the backend
   * has already rejected after renewal, so a token the server will never
   * accept (a misconfigured audience, say) ends in a sign-in instead of a
   * renewal on every request.
   */
  renewAfterUnauthorized$(rejectedToken: string): Observable<string> {
    if (!this.oktaAuth || !isPlatformBrowser(this.platformId)) {
      return throwError(
        () =>
          new AuthRenewalError(
            'Okta is not available outside the browser.',
            rejectedToken,
          ),
      );
    }
    if (this.rejectedRenewedTokens.has(rejectedToken)) {
      return throwError(
        () =>
          new AuthRenewalError(
            'The server rejected a renewed token.',
            rejectedToken,
          ),
      );
    }
    const current = this.getAccessToken();
    if (
      current &&
      current !== rejectedToken &&
      !this.rejectedRenewedTokens.has(current)
    ) {
      return of(current);
    }

    const oktaAuth = this.oktaAuth;
    this.ensureStarted();
    const key =
      environment.okta.tokenForApi === 'access' ? 'accessToken' : 'idToken';
    return from(oktaAuth.tokenManager.renew(key)).pipe(
      map(renewed => {
        const fields = renewed as {accessToken?: string; idToken?: string};
        const token =
          key === 'accessToken' ? fields?.accessToken : fields?.idToken;
        if (!token || token === rejectedToken) {
          throw new AuthRenewalError(
            'Okta returned no new token.',
            rejectedToken,
          );
        }
        return token;
      }),
      catchError(error =>
        throwError(() => toAuthRenewalError(error, rejectedToken)),
      ),
    );
  }

  /** Remembers a renewed token that the backend still rejected. */
  recordRejectedRenewedToken(token: string): void {
    this.rejectedRenewedTokens.add(token);
  }

  /**
   * The session could not be renewed: sign in again through Okta.
   *
   * Straight to Okta rather than to the login page, so a user whose Okta
   * session is still alive comes back to where they were without a click.
   * Many requests fail together when a session lapses, so only the first
   * starts the redirect; none does on the login routes, where a redirect
   * would fight the page.
   */
  onSessionRenewalFailed(targetUrl?: string, error?: Error): void {
    if (error instanceof SessionSupersededError) return;
    if (!isPlatformBrowser(this.platformId) || this.isCompletingLogin()) {
      return;
    }
    if (this.reauthenticating) return;
    this.reauthenticating = true;

    const returnUrl =
      sanitizeReturnUrl(targetUrl ?? this.currentUrl()) ?? HOME_ROUTE;
    this.login(returnUrl).catch(loginError => {
      this.reauthenticating = false;
      console.error('Could not start the Okta sign-in.', loginError);
    });
  }

  /** Sends the browser to the login page, keeping an internal return URL. */
  redirectToLogin(returnUrl?: string | null): void {
    const safeReturnUrl = sanitizeReturnUrl(returnUrl);
    if (safeReturnUrl && safeReturnUrl !== HOME_ROUTE) {
      void this.router.navigate([LOGIN_ROUTE], {
        queryParams: {returnUrl: safeReturnUrl},
      });
      return;
    }
    void this.router.navigate([LOGIN_ROUTE]);
  }

  /** The stored API token, unrenewed; upstream's name for getAccessToken. */
  getToken(): string | null {
    return this.getAccessToken();
  }

  /** True on /login and /login/callback, or while Okta's redirect lands. */
  private isCompletingLogin(): boolean {
    return (
      !!this.oktaAuth?.isLoginRedirect() ||
      isLoginPath(window.location.pathname)
    );
  }

  private currentUrl(): string {
    return `${window.location.pathname}${window.location.search}`;
  }

  /**
   * The token to put in the Authorization header, renewing it if needed.
   *
   * Which token that is comes from `environment.okta.tokenForApi`. Phase 1
   * sends the ID token because the tenant has no custom authorization server
   * yet; phase 2 sends the access token. Emits null when there is no session.
   */
  getApiToken$(): Observable<string | null> {
    if (!this.oktaAuth || !isPlatformBrowser(this.platformId)) {
      return of(null);
    }
    const oktaAuth = this.oktaAuth;

    this.ensureStarted();

    if (environment.okta.tokenForApi === 'access') {
      return from(oktaAuth.getOrRenewAccessToken()).pipe(
        catchError(error => this.noSession('access token renewal', error)),
      );
    }

    // There is no getOrRenewIdToken(), so renew explicitly when the stored
    // ID token has expired.
    return from(oktaAuth.tokenManager.getTokens()).pipe(
      switchMap(tokens => {
        const idToken = tokens.idToken;
        if (!idToken) return of(null);
        if (!oktaAuth.tokenManager.hasExpired(idToken)) {
          return of(idToken.idToken);
        }
        return from(oktaAuth.tokenManager.renew('idToken')).pipe(
          map(renewed => (renewed as {idToken?: string})?.idToken ?? null),
        );
      }),
      catchError(error => this.noSession('ID token renewal', error)),
    );
  }

  /**
   * Reports a token failure as "no session", but noisily.
   *
   * Returning null is right: getValidIdentityPlatformToken$ turns it into an
   * AuthRenewalError, the interceptor hands that to onSessionRenewalFailed,
   * and the user is sent back through Okta. Swallowing the cause silently is
   * not. An expired refresh token, an Okta outage and a
   * missing CORS Trusted Origin all land here and are otherwise
   * indistinguishable from simply being signed out, which makes the
   * silent-renewal failures the hardest thing here to diagnose in production.
   */
  private noSession(operation: string, error: unknown): Observable<null> {
    console.error(
      `Okta ${operation} failed; continuing without a token. If this repeats ` +
        'for signed-in users, check that this origin is a Trusted Origin ' +
        'with CORS enabled in Okta.',
      error,
    );
    return of(null);
  }

  /**
   * The current API token without attempting a renewal.
   *
   * Convenience for callers that cannot await; prefer `getApiToken$()`.
   */
  getAccessToken(): string | null {
    if (!this.oktaAuth || !isPlatformBrowser(this.platformId)) return null;

    return environment.okta.tokenForApi === 'access'
      ? (this.oktaAuth.getAccessToken() ?? null)
      : (this.oktaAuth.getIdToken() ?? null);
  }

  /**
   * Whether there is a live, unexpired session.
   *
   * A pure predicate on purpose. The previous version navigated to /login as
   * a side effect, which meant merely asking the question could move the
   * user; the guards now own that decision.
   */
  isLoggedIn(): boolean {
    if (!this.oktaAuth || !isPlatformBrowser(this.platformId)) return false;

    const tokens = this.oktaAuth.tokenManager.getTokensSync();
    const token =
      environment.okta.tokenForApi === 'access'
        ? tokens.accessToken
        : tokens.idToken;

    if (!token) return false;

    // An expired token is still a session if a refresh token can renew it.
    if (this.oktaAuth.tokenManager.hasExpired(token)) {
      return !!tokens.refreshToken;
    }
    return true;
  }

  /** Alias retained for existing call sites. */
  isUserLoggedIn(): boolean {
    return this.isLoggedIn();
  }

  /**
   * Clears local tokens and the cached profile, then redirects through Okta's
   * logout so the Okta session ends too, not just this app's copy of it.
   */
  async logout(route: string = LOGIN_ROUTE): Promise<void> {
    this.clearLocalSession();

    if (!this.oktaAuth) {
      await this.router.navigateByUrl(route);
      return;
    }

    try {
      await this.oktaAuth.signOut({
        postLogoutRedirectUri: this.oktaAuth.options.postLogoutRedirectUri,
      });
    } catch (error) {
      console.error('Okta sign-out failed; clearing local session.', error);
      this.oktaAuth.tokenManager.clear();
      await this.router.navigateByUrl(route);
    }
  }

  isUserAdmin(): boolean {
    if (!isPlatformBrowser(this.platformId)) return false;

    return (
      this.userService.getUserDetails()?.roles?.includes(UserRolesEnum.ADMIN) ||
      false
    );
  }

  isUserWorkflows(): boolean {
    if (!isPlatformBrowser(this.platformId)) return false;

    return (
      this.userService
        .getUserDetails()
        ?.roles?.includes(UserRolesEnum.WORKFLOWS) || false
    );
  }

  /**
   * Fetches the profile the backend derives from the token and caches it.
   *
   * The backend is the source of truth for roles, so this runs on every
   * login rather than trusting whatever is already in localStorage.
   */
  syncUserWithBackend$(token: string): Observable<UserModel> {
    const headers = new HttpHeaders().set('Authorization', `Bearer ${token}`);
    return this.httpClient
      .get<UserModel>(`${environment.backendURL}/users/me`, {headers})
      .pipe(
        tap((userDetails: UserModel) => {
          if (isPlatformBrowser(this.platformId)) {
            localStorage.setItem(USER_DETAILS, JSON.stringify(userDetails));
          }
          // The backend has accepted the token and returned roles, so this is
          // the earliest point at which another API call is certain to work.
          this.sessionReady.next(true);
        }),
        catchError((error: HttpErrorResponse) => {
          console.error('Failed to sync user with backend', error);
          return throwError(
            () =>
              new Error(
                error?.error?.detail ||
                  'Could not synchronize your user profile with the server.',
              ),
          );
        }),
      );
  }

  private clearLocalSession(): void {
    if (!isPlatformBrowser(this.platformId)) return;

    this.sessionReady.next(false);
    localStorage.removeItem(USER_DETAILS);
    localStorage.removeItem('showTooltip');
    // Generation jobs are tracked in a root-scoped service, so without this the
    // outgoing user's cards and their polling would survive into the next
    // sign-in in the same tab.
    this.searchService.clearActiveImageJob();
    this.searchService.clearActiveVideoJob();
    this.searchService.clearActiveVtoJob();
    this.searchService.clearActiveAudioJob();
  }

  /**
   * Starts the token auto-renew service exactly once.
   *
   * Deferred rather than done in the constructor because AuthService is
   * constructed during SSR hydration too, and start() schedules timers.
   * (Vestigial: SSR was removed, so hydration no longer happens; harmless.)
   */
  private ensureStarted(): void {
    if (this.started || !this.oktaAuth) return;
    this.started = true;
    void this.oktaAuth.start();
  }
}
