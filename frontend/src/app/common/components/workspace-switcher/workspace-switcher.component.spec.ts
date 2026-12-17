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

import {OverlayContainer} from '@angular/cdk/overlay';
import {PLATFORM_ID, CUSTOM_ELEMENTS_SCHEMA} from '@angular/core';
import {
  ComponentFixture,
  fakeAsync,
  flush,
  TestBed,
} from '@angular/core/testing';
import {
  MatDialog,
  MatDialogRef,
  MatDialogModule,
} from '@angular/material/dialog';
import {MatMenuModule} from '@angular/material/menu';
import {WorkspacePickerDialogData} from '../workspace-picker-dialog/workspace-picker-dialog.component';
import {MatDividerModule} from '@angular/material/divider';
import {MatIconModule} from '@angular/material/icon';
import {
  HttpClientTestingModule,
  HttpTestingController,
} from '@angular/common/http/testing';
import {environment} from '../../../../environments/environment';
import {MatSnackBar, MatSnackBarModule} from '@angular/material/snack-bar';
import {MatTooltipModule} from '@angular/material/tooltip';
import {NoopAnimationsModule} from '@angular/platform-browser/animations';
import {
  ActivatedRoute,
  convertToParamMap,
  provideRouter,
} from '@angular/router';
import {of, BehaviorSubject, Subject, throwError} from 'rxjs';
import {BrandGuidelineModel} from '../../models/brand-guideline.model';
import {JobStatus} from '../../models/media-item.model';
import {UserModel, UserRolesEnum} from '../../models/user.model';
import {WorkspaceRole} from '../../models/workspace-member.model';
import {Workspace, WorkspaceScope} from '../../models/workspace.model';
import {BrandGuidelineService} from '../../services/brand-guideline/brand-guideline.service';
import {NotificationService} from '../../services/notification.service';
import {UserService} from '../../services/user.service';
import {WorkspaceStateService} from '../../../services/workspace/workspace-state.service';
import {WorkspaceService} from '../../../services/workspace/workspace.service';
import {useTestBedAppInjector} from '../../../testing/app-injector.testing';
import {WorkspaceSwitcherComponent} from './workspace-switcher.component';
import {CommonModule} from '@angular/common';
import {MatProgressSpinnerModule} from '@angular/material/progress-spinner';
import {AuthService} from '../../services/auth.service';
describe('WorkspaceSwitcherComponent', () => {
  const SESSION_KEY_PREFIX = 'cs_active_workspace_id';
  const SESSION_KEY = `${SESSION_KEY_PREFIX}:10`;

  const publicWs: Workspace = {
    id: 1,
    name: 'Public Workspace',
    ownerId: '99',
    scope: WorkspaceScope.PUBLIC,
    members: [],
    memberIds: [],
    currentUserRole: null,
  };

  const personalWs: Workspace = {
    id: 2,
    name: 'My Workspace',
    ownerId: '10',
    scope: WorkspaceScope.PERSONAL,
    members: [],
    memberIds: [],
    currentUserRole: WorkspaceRole.OWNER,
  };

  const privateViewerWs: Workspace = {
    id: 3,
    name: 'Client Viewer Team',
    ownerId: '99',
    scope: WorkspaceScope.PRIVATE,
    members: [],
    memberIds: [],
    currentUserRole: WorkspaceRole.VIEWER,
  };

  const privateAdminWs: Workspace = {
    id: 4,
    name: 'Client Admin Team',
    ownerId: '99',
    scope: WorkspaceScope.PRIVATE,
    members: [],
    memberIds: [],
    currentUserRole: WorkspaceRole.ADMIN,
  };

  const privateEditorWs: Workspace = {
    id: 5,
    name: 'Client Editor Team',
    ownerId: '99',
    scope: WorkspaceScope.PRIVATE,
    members: [],
    memberIds: [],
    currentUserRole: WorkspaceRole.EDITOR,
  };

  let fixture: ComponentFixture<WorkspaceSwitcherComponent>;
  let component: WorkspaceSwitcherComponent;
  let workspaceStateService: WorkspaceStateService;
  let workspaceServiceSpy: jasmine.SpyObj<WorkspaceService>;
  let brandGuidelineServiceSpy: jasmine.SpyObj<BrandGuidelineService>;
  let dialogSpy: jasmine.SpyObj<MatDialog>;
  let overlayContainer: OverlayContainer;
  let snackBarSpy: jasmine.SpyObj<MatSnackBar>;
  let notificationServiceSpy: jasmine.SpyObj<NotificationService>;
  let currentUser: UserModel;

  async function setup(options?: {
    workspaces?: Workspace[];
    queryWorkspaceId?: string | null;
    user?: UserModel;
    legacyWorkspaceId?: string;
  }): Promise<void> {
    sessionStorage.clear();
    localStorage.removeItem('USER_DETAILS');
    localStorage.removeItem('activeWorkspaceId');

    currentUser = options?.user ?? {
      id: 10,
      email: 'creator@example.com',
      roles: [UserRolesEnum.USER],
    };
    if (options?.legacyWorkspaceId) {
      // As the app finds it on the first load after the upgrade: still signed
      // in, with the old unscoped key left behind.
      localStorage.setItem('USER_DETAILS', JSON.stringify(currentUser));
      localStorage.setItem('activeWorkspaceId', options.legacyWorkspaceId);
    }

    workspaceServiceSpy = jasmine.createSpyObj<WorkspaceService>(
      'WorkspaceService',
      ['getWorkspaces', 'createWorkspace', 'inviteUser'],
    );
    workspaceServiceSpy.getWorkspaces.and.returnValue(
      of(options?.workspaces ?? [publicWs, privateViewerWs, personalWs]),
    );
    workspaceServiceSpy.inviteUser.and.returnValue(of(void 0));
    brandGuidelineServiceSpy = jasmine.createSpyObj<BrandGuidelineService>(
      'BrandGuidelineService',
      [
        'getBrandGuidelineForWorkspace',
        'createBrandGuideline',
        'deleteBrandGuideline',
        'setProcessingState',
        'clearActiveJob',
        'clearCache',
        'syncUser',
      ],
      {activeBrandGuidelineJob$: of(null)},
    );
    brandGuidelineServiceSpy.getBrandGuidelineForWorkspace.and.returnValue(
      of(null),
    );
    brandGuidelineServiceSpy.createBrandGuideline.and.returnValue(
      of({} as BrandGuidelineModel),
    );
    brandGuidelineServiceSpy.deleteBrandGuideline.and.returnValue(of(void 0));
    dialogSpy = jasmine.createSpyObj<MatDialog>('MatDialog', ['open']);
    snackBarSpy = jasmine.createSpyObj<MatSnackBar>('MatSnackBar', ['open']);
    notificationServiceSpy = jasmine.createSpyObj<NotificationService>(
      'NotificationService',
      ['show'],
    );

    const queryParams = options?.queryWorkspaceId
      ? {workspaceId: options.queryWorkspaceId}
      : {};

    await TestBed.configureTestingModule({
      declarations: [WorkspaceSwitcherComponent],
      imports: [
        MatMenuModule,
        MatDividerModule,
        MatIconModule,
        MatTooltipModule,
        NoopAnimationsModule,
      ],
      providers: [
        WorkspaceStateService,
        {provide: WorkspaceService, useValue: workspaceServiceSpy},
        {provide: AuthService, useValue: {sessionReady$: of(true)}},
        {provide: BrandGuidelineService, useValue: brandGuidelineServiceSpy},
        {
          provide: UserService,
          useValue: {getUserDetails: () => currentUser},
        },
        {
          provide: ActivatedRoute,
          useValue: {
            snapshot: {queryParamMap: convertToParamMap(queryParams)},
          },
        },
        {provide: MatDialog, useValue: dialogSpy},
        {provide: MatSnackBar, useValue: snackBarSpy},
        {provide: NotificationService, useValue: notificationServiceSpy},
        {provide: PLATFORM_ID, useValue: 'browser'},
      ],
    }).compileComponents();

    useTestBedAppInjector();
    workspaceStateService = TestBed.inject(WorkspaceStateService);
    overlayContainer = TestBed.inject(OverlayContainer);
    fixture = TestBed.createComponent(WorkspaceSwitcherComponent);
    component = fixture.componentInstance;
  }

  afterEach(() => {
    overlayContainer?.ngOnDestroy();
    sessionStorage.clear();
    localStorage.removeItem('USER_DETAILS');
    localStorage.removeItem('activeWorkspaceId');
  });

  it('pins PERSONAL workspace first, defaults fresh session to PUBLIC, and writes only to per-user sessionStorage', async () => {
    const localSetSpy = spyOn(Storage.prototype, 'setItem').and.callThrough();
    await setup();
    fixture.detectChanges();

    expect(component.workspaces.map(w => w.id)).toEqual([2, 1, 3]);
    expect(component.activeWorkspaceId).toBe(1);
    expect(workspaceStateService.personalWorkspaceId()).toBe(2);
    expect(sessionStorage.getItem(SESSION_KEY)).toBe('1');
    expect(sessionStorage.getItem(SESSION_KEY_PREFIX)).toBeNull();
    expect(localStorage.getItem('activeWorkspaceId')).toBeNull();
    expect(
      localSetSpy.calls.allArgs().some(([key]) => key === 'activeWorkspaceId'),
    ).toBeFalse();

    expect(component.getWorkspaceIcon(WorkspaceScope.PERSONAL)).toBe('person');
    expect(component.getWorkspaceIcon(WorkspaceScope.PUBLIC)).toBe('public');
    expect(component.getWorkspaceIcon(WorkspaceScope.PRIVATE)).toBe('lock');
  });

  it('respects precedence: URL query param > current active > sessionStorage > public', async () => {
    await setup({queryWorkspaceId: '3'});
    sessionStorage.setItem(SESSION_KEY, '1');
    fixture.detectChanges();

    expect(component.activeWorkspaceId).toBe(3);

    TestBed.resetTestingModule();
    await setup();
    sessionStorage.setItem(SESSION_KEY, '3');
    fixture.detectChanges();
    expect(component.activeWorkspaceId).toBe(3);
    expect(notificationServiceSpy.show).not.toHaveBeenCalled();
  });

  it('carries the pre-upgrade workspace choice over once when it is still visible', async () => {
    await setup({legacyWorkspaceId: '3'});
    fixture.detectChanges();

    expect(component.activeWorkspaceId).toBe(3);
    expect(sessionStorage.getItem(SESSION_KEY)).toBe('3');
    expect(localStorage.getItem('activeWorkspaceId')).toBeNull();
  });

  it('falls back to PUBLIC when the pre-upgrade workspace is no longer visible', async () => {
    await setup({legacyWorkspaceId: '999'});
    fixture.detectChanges();

    expect(component.activeWorkspaceId).toBe(1);
    expect(localStorage.getItem('activeWorkspaceId')).toBeNull();
    expect(notificationServiceSpy.show).not.toHaveBeenCalled();
  });

  it('shows Access Denied snackbar only for inaccessible ?workspaceId query params and falls back silently for stale session keys or user switches', async () => {
    // 1. Inaccessible URL query param triggers Access Denied snackbar and falls back to public.
    await setup({queryWorkspaceId: '999'});
    fixture.detectChanges();
    expect(component.activeWorkspaceId).toBe(1);
    expect(notificationServiceSpy.show).toHaveBeenCalledWith(
      jasmine.stringContaining('permission to access the requested workspace'),
      'error',
      jasmine.anything(),
      undefined,
      jasmine.anything(),
    );

    // 2. Stale sessionStorage ID for same user falls back to public silently without Access Denied snackbar.
    TestBed.resetTestingModule();
    await setup();
    sessionStorage.setItem(SESSION_KEY, '999');
    fixture.detectChanges();
    expect(component.activeWorkspaceId).toBe(1);
    expect(notificationServiceSpy.show).not.toHaveBeenCalled();

    // 3. Switching user identity ignores previous user activeWorkspaceId/sessionStorage and lands in the public workspace cleanly.
    component.setActiveWorkspace(3);
    expect(sessionStorage.getItem(SESSION_KEY)).toBe('3');
    const personalWsUserB: Workspace = {
      id: 22,
      name: 'My Workspace',
      ownerId: '20',
      scope: WorkspaceScope.PERSONAL,
      members: [],
      memberIds: [],
      currentUserRole: WorkspaceRole.OWNER,
    };
    currentUser = {
      id: 20,
      email: 'userb@example.com',
      roles: [UserRolesEnum.USER],
    };
    workspaceServiceSpy.getWorkspaces.and.returnValue(
      of([publicWs, personalWsUserB]),
    );
    component.loadWorkspaces();
    expect(component.activeWorkspaceId).toBe(1);
    expect(sessionStorage.getItem(`${SESSION_KEY_PREFIX}:20`)).toBe('1');
    expect(notificationServiceSpy.show).not.toHaveBeenCalled();
  });

  it('gates Invite Users and Brand Guidelines by workspace scope and WorkspaceRole', async () => {
    await setup({
      workspaces: [
        publicWs,
        personalWs,
        privateViewerWs,
        privateEditorWs,
        privateAdminWs,
      ],
    });
    fixture.detectChanges();

    // PERSONAL active: neither Invite nor Brand Guidelines available.
    component.setActiveWorkspace(2);
    expect(component.canInvite).toBeFalse();
    expect(component.canAccessBrandGuidelines).toBeFalse();
    expect(component.canPerformEditActionsOnBrandGuidelines).toBeFalse();

    // PRIVATE VIEWER: can view Brand Guidelines, cannot invite or edit Brand Guidelines.
    component.setActiveWorkspace(3);
    expect(component.canInvite).toBeFalse();
    expect(component.canAccessBrandGuidelines).toBeTrue();
    expect(component.canPerformEditActionsOnBrandGuidelines).toBeFalse();

    // PRIVATE EDITOR: can view Brand Guidelines, cannot invite or edit Brand Guidelines.
    component.setActiveWorkspace(5);
    expect(component.canInvite).toBeFalse();
    expect(component.canAccessBrandGuidelines).toBeTrue();
    expect(component.canPerformEditActionsOnBrandGuidelines).toBeFalse();

    // PRIVATE ADMIN: can invite and edit Brand Guidelines with Owner parity.
    component.setActiveWorkspace(4);
    expect(component.canInvite).toBeTrue();
    expect(component.canAccessBrandGuidelines).toBeTrue();
    expect(component.canPerformEditActionsOnBrandGuidelines).toBeTrue();
  });

  it('reactively updates workspaces when WorkspaceStateService updates externally', async () => {
    await setup();
    fixture.detectChanges();

    const newlyCreated: Workspace = {
      id: 99,
      name: 'Brand Launch',
      ownerId: '10',
      scope: WorkspaceScope.PRIVATE,
      members: [],
      memberIds: [],
      currentUserRole: WorkspaceRole.OWNER,
    };
    workspaceStateService.setWorkspaces([publicWs, personalWs, newlyCreated]);
    expect(component.workspaces.map(w => w.id)).toEqual([2, 1, 99]);

    component.setActiveWorkspace(99);
    expect(component.activeWorkspace?.name).toBe('Brand Launch');
  });

  it('offers Invite in the picker only when canInvite is true and blocks handler bypasses', async () => {
    await setup({
      workspaces: [
        publicWs,
        personalWs,
        privateViewerWs,
        privateEditorWs,
        privateAdminWs,
      ],
    });
    fixture.detectChanges();

    // The picker dialog receives the permission flags; it renders Invite only
    // when canInvite is true.
    const pickerData = (): WorkspacePickerDialogData => {
      dialogSpy.open.calls.reset();
      dialogSpy.open.and.returnValue({
        afterClosed: () => of(undefined),
      } as MatDialogRef<unknown>);
      component.openWorkspacePicker();
      return dialogSpy.open.calls.mostRecent().args[1]
        ?.data as WorkspacePickerDialogData;
    };

    for (const workspaceId of [privateViewerWs.id, privateEditorWs.id]) {
      component.setActiveWorkspace(workspaceId);
      const data = pickerData();
      expect(data.canInvite).toBeFalse();
      expect(data.canAccessBrandGuidelines).toBeTrue();

      dialogSpy.open.calls.reset();
      component.openInviteDialog(new MouseEvent('click'));
      expect(dialogSpy.open).not.toHaveBeenCalled();
    }

    component.setActiveWorkspace(privateAdminWs.id);
    expect(pickerData().canInvite).toBeTrue();
    dialogSpy.open.calls.reset();

    dialogSpy.open.and.returnValue({
      afterClosed: () => of(null),
    } as MatDialogRef<unknown>);
    component.openInviteDialog(new MouseEvent('click'));
    expect(dialogSpy.open).toHaveBeenCalledTimes(1);
  });

  it('blocks Brand Guidelines delete and upload mutations when viewer or editor triggers closed actions', async () => {
    await setup({
      workspaces: [publicWs, personalWs, privateViewerWs, privateAdminWs],
    });
    fixture.detectChanges();

    const existingGuideline: BrandGuidelineModel = {
      id: 77,
      name: 'Acme',
      workspaceId: privateViewerWs.id,
      sourcePdfGcsUris: ['gs://b/a.pdf'],
      colorPalette: ['#000000'],
      status: JobStatus.COMPLETED,
    };
    brandGuidelineServiceSpy.getBrandGuidelineForWorkspace.and.returnValue(
      of(existingGuideline),
    );

    component.setActiveWorkspace(privateViewerWs.id);
    dialogSpy.open.and.returnValue({
      afterClosed: () => of({delete: true}),
    } as MatDialogRef<unknown>);
    component.openBrandGuidelinesDialog(new MouseEvent('click'));
    expect(dialogSpy.open).toHaveBeenCalledTimes(1);
    expect(
      brandGuidelineServiceSpy.deleteBrandGuideline,
    ).not.toHaveBeenCalled();

    dialogSpy.open.calls.reset();
    dialogSpy.open.and.returnValue({
      afterClosed: () =>
        of({
          name: 'Upload Attempt',
          file: new File(['pdf'], 'brand.pdf', {type: 'application/pdf'}),
        }),
    } as MatDialogRef<unknown>);
    component.openBrandGuidelinesDialog(new MouseEvent('click'));
    expect(brandGuidelineServiceSpy.setProcessingState).not.toHaveBeenCalled();
    expect(
      brandGuidelineServiceSpy.createBrandGuideline,
    ).not.toHaveBeenCalled();

    component.setActiveWorkspace(privateAdminWs.id);
    dialogSpy.open.calls.reset();
    dialogSpy.open.and.returnValues(
      {afterClosed: () => of({delete: true})} as MatDialogRef<unknown>,
      {afterClosed: () => of(true)} as MatDialogRef<unknown>,
    );
    component.openBrandGuidelinesDialog(new MouseEvent('click'));
    expect(dialogSpy.open).toHaveBeenCalledTimes(2);
    expect(brandGuidelineServiceSpy.deleteBrandGuideline).toHaveBeenCalledWith(
      existingGuideline.id,
    );
  });

  it('preserves BrandGuidelineService cache across same-user workspace switches and clears singleton cache across SPA logout/login destroy-recreate', async () => {
    await setup({
      workspaces: [publicWs, personalWs, privateViewerWs],
    });
    fixture.detectChanges();
    brandGuidelineServiceSpy.clearCache.calls.reset();
    brandGuidelineServiceSpy.syncUser.calls.reset();

    // Same-user workspace switches keep per-workspace cache intact and delegate user sync.
    component.setActiveWorkspace(publicWs.id);
    component.setActiveWorkspace(personalWs.id);
    component.setActiveWorkspace(privateViewerWs.id);
    expect(brandGuidelineServiceSpy.clearCache).not.toHaveBeenCalled();
    expect(brandGuidelineServiceSpy.syncUser).toHaveBeenCalledWith(currentUser);

    // Clearing active workspace clears the cache.
    component.setActiveWorkspace(null);
    expect(brandGuidelineServiceSpy.clearCache).toHaveBeenCalledTimes(1);

    // End-to-end SPA logout -> destroy WorkspaceSwitcherComponent -> User B login -> recreate
    // against a real BrandGuidelineService singleton clears User A cached entries.
    TestBed.resetTestingModule();
    localStorage.setItem(
      'USER_DETAILS',
      JSON.stringify({id: 10, email: 'usera@example.com'}),
    );
    let activeUser: UserModel = {
      id: 10,
      email: 'usera@example.com',
      roles: [UserRolesEnum.USER],
    };
    const wsSvc = jasmine.createSpyObj<WorkspaceService>('WorkspaceService', [
      'getWorkspaces',
      'createWorkspace',
      'inviteUser',
    ]);
    wsSvc.getWorkspaces.and.returnValue(of([publicWs, personalWs]));
    await TestBed.configureTestingModule({
      declarations: [WorkspaceSwitcherComponent],
      imports: [
        HttpClientTestingModule,
        MatMenuModule,
        MatDividerModule,
        MatIconModule,
        MatTooltipModule,
        NoopAnimationsModule,
      ],
      providers: [
        WorkspaceStateService,
        BrandGuidelineService,
        {provide: WorkspaceService, useValue: wsSvc},
        {provide: AuthService, useValue: {sessionReady$: of(true)}},
        {provide: UserService, useValue: {getUserDetails: () => activeUser}},
        {
          provide: ActivatedRoute,
          useValue: {snapshot: {queryParamMap: convertToParamMap({})}},
        },
        {
          provide: MatDialog,
          useValue: jasmine.createSpyObj<MatDialog>('MatDialog', ['open']),
        },
        {
          provide: MatSnackBar,
          useValue: jasmine.createSpyObj<MatSnackBar>('MatSnackBar', ['open']),
        },
        {
          provide: NotificationService,
          useValue: jasmine.createSpyObj<NotificationService>(
            'NotificationService',
            ['show'],
          ),
        },
        {provide: PLATFORM_ID, useValue: 'browser'},
      ],
    }).compileComponents();

    const realBrandService = TestBed.inject(BrandGuidelineService);
    const httpMock = TestBed.inject(HttpTestingController);
    const fixtureA = TestBed.createComponent(WorkspaceSwitcherComponent);
    fixtureA.detectChanges();

    realBrandService.getBrandGuidelineForWorkspace(publicWs.id).subscribe();
    httpMock
      .expectOne(`${environment.backendURL}/brand-guidelines/workspace/1`)
      .flush({
        id: 1,
        name: 'User A Brand',
        workspaceId: 1,
        sourcePdfGcsUris: [],
        colorPalette: ['#1A73E8'],
        status: JobStatus.COMPLETED,
      });
    expect(realBrandService.hasCachedWorkspaceGuideline(1)).toBeTrue();

    // Same-user switch preserves cached guideline
    fixtureA.componentInstance.setActiveWorkspace(personalWs.id);
    fixtureA.componentInstance.setActiveWorkspace(publicWs.id);
    expect(realBrandService.hasCachedWorkspaceGuideline(1)).toBeTrue();

    // SPA logout destroys WorkspaceSwitcherComponent, then User B logs in & mounts new instance
    fixtureA.destroy();
    localStorage.removeItem('USER_DETAILS');
    activeUser = {
      id: 20,
      email: 'userb@example.com',
      roles: [UserRolesEnum.USER],
    };
    localStorage.setItem('USER_DETAILS', JSON.stringify(activeUser));

    const fixtureB = TestBed.createComponent(WorkspaceSwitcherComponent);
    fixtureB.detectChanges();
    expect(realBrandService.hasCachedWorkspaceGuideline(1)).toBeFalse();
    fixtureB.destroy();
    httpMock.verify();
  });
});

describe('WorkspaceSwitcherComponent session readiness gate', () => {
  let component: WorkspaceSwitcherComponent;
  let fixture: ComponentFixture<WorkspaceSwitcherComponent>;

  /** Not a BehaviorSubject and not `of(...)`: nothing is ready at ngOnInit. */
  let sessionReady$: Subject<boolean>;
  let getWorkspaces: jasmine.Spy;

  const publicWorkspace: Workspace = {
    id: 1,
    name: 'Google',
    ownerId: '1',
    scope: WorkspaceScope.PUBLIC,
    members: [],
    memberIds: [],
  };

  beforeEach(async () => {
    sessionReady$ = new Subject<boolean>();
    getWorkspaces = jasmine
      .createSpy('getWorkspaces')
      .and.returnValue(of([publicWorkspace]));

    await TestBed.configureTestingModule({
      declarations: [WorkspaceSwitcherComponent],
      imports: [
        CommonModule,
        NoopAnimationsModule,
        MatDialogModule,
        MatDividerModule,
        MatIconModule,
        MatMenuModule,
        MatProgressSpinnerModule,
        MatSnackBarModule,
        MatTooltipModule,
      ],
      providers: [
        provideRouter([]),
        {
          provide: AuthService,
          useValue: {sessionReady$: sessionReady$.asObservable()},
        },
        {
          provide: WorkspaceService,
          useValue: {
            getWorkspaces,
            createWorkspace: jasmine.createSpy('createWorkspace'),
            inviteUser: jasmine.createSpy('inviteUser'),
          },
        },
        {
          provide: WorkspaceStateService,
          useValue: {
            activeWorkspaceId$: new BehaviorSubject<number | null>(null),
            workspaces$: of([]),
            syncUser: jasmine.createSpy('syncUser'),
            setWorkspaces: jasmine.createSpy('setWorkspaces'),
            readStoredWorkspaceId: () => null,
            setActiveWorkspaceId: jasmine.createSpy('setActiveWorkspaceId'),
            getActiveWorkspaceId: () => null,
          },
        },
        {
          provide: BrandGuidelineService,
          useValue: {
            activeBrandGuidelineJob$: of(null),
            clearActiveJob: jasmine.createSpy('clearActiveJob'),
            clearCache: jasmine.createSpy('clearCache'),
            syncUser: jasmine.createSpy('syncUser'),
            getBrandGuidelineForWorkspace: jasmine
              .createSpy('getBrandGuidelineForWorkspace')
              .and.returnValue(of(null)),
          },
        },
        {
          provide: UserService,
          useValue: {
            getUserDetails: () => ({
              id: '1',
              name: 'Test User',
              email: 'test@example.com',
              roles: [],
            }),
          },
        },
      ],
      schemas: [CUSTOM_ELEMENTS_SCHEMA],
    }).compileComponents();

    fixture = TestBed.createComponent(WorkspaceSwitcherComponent);
    component = fixture.componentInstance;
    // Clear any workspace preference a sibling spec left behind, so
    // initializeActiveWorkspace takes a deterministic path.
    localStorage.removeItem('activeWorkspaceId');
  });

  // A successful load writes the chosen workspace back to localStorage, and
  // Karma shares one browser context across every spec file. Clean up after
  // the fact too, so nothing downstream inherits this spec's preference.
  afterEach(() => {
    localStorage.removeItem('activeWorkspaceId');
  });

  it('does not fetch workspaces before the session is ready', () => {
    fixture.detectChanges(); // runs ngOnInit

    expect(getWorkspaces).not.toHaveBeenCalled();
  });

  it('does not fetch workspaces while the session reports not ready', () => {
    fixture.detectChanges();

    sessionReady$.next(false);

    expect(getWorkspaces).not.toHaveBeenCalled();
  });

  it('fetches workspaces exactly once when the session becomes ready', () => {
    fixture.detectChanges();
    expect(getWorkspaces).not.toHaveBeenCalled();

    sessionReady$.next(true);

    expect(getWorkspaces).toHaveBeenCalledTimes(1);
    expect(component.workspaces).toEqual([publicWorkspace]);
  });

  // `take(1)` matters: sessionReady$ flips back to false on logout and to true
  // again on the next login, and a re-fetch per emission would hammer the API
  // from a component that is only ever built once.
  it('does not re-fetch on later session-ready emissions', () => {
    fixture.detectChanges();

    sessionReady$.next(true);
    sessionReady$.next(true);
    sessionReady$.next(false);
    sessionReady$.next(true);

    expect(getWorkspaces).toHaveBeenCalledTimes(1);
  });

  // The gallery waits for the active workspace. If the list fails to load or
  // is empty, the switcher must still settle on none, or the gallery stays
  // blank with neither a spinner nor "No media items found".
  it('settles on no workspace when the list fails to load', () => {
    getWorkspaces.and.returnValue(throwError(() => ({status: 500})));
    fixture.detectChanges();
    sessionReady$.next(true);

    // Settled for this page, but the saved workspace stays for the next load.
    expect(
      TestBed.inject(WorkspaceStateService).setActiveWorkspaceId,
    ).toHaveBeenCalledOnceWith(null, {persist: false});
  });

  it('settles on no workspace when the list is empty', () => {
    getWorkspaces.and.returnValue(of([]));
    fixture.detectChanges();
    sessionReady$.next(true);

    expect(
      TestBed.inject(WorkspaceStateService).setActiveWorkspaceId,
    ).toHaveBeenCalledOnceWith(null);
  });
});

/**
 * Which workspace wins once the list arrives. The session gate above delays
 * that moment, so something else (a folder deep link switching to the
 * folder's own workspace) may already have set the active workspace; a stale
 * localStorage value must not override it.
 */
