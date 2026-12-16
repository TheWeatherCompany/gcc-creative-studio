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

import {
  HttpClientTestingModule,
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import {TestBed, fakeAsync, tick} from '@angular/core/testing';
import {BehaviorSubject, of} from 'rxjs';
import {environment} from '../../environments/environment';
import {WorkspaceStateService} from '../services/workspace/workspace-state.service';
import {GalleryService} from './gallery.service';
import {provideHttpClient} from '@angular/common/http';
import {GalleryItem} from '../common/models/gallery-item.model';
import {BulkMoveResponse} from '../common/models/folder.model';
describe('GalleryService', () => {
  let service: GalleryService;
  let httpMock: HttpTestingController;
  let activeWorkspaceIdSubject: BehaviorSubject<number | null>;
  const searchUrl = `${environment.backendURL}/gallery/search`;

  beforeEach(() => {
    activeWorkspaceIdSubject = new BehaviorSubject<number | null>(null);
    TestBed.configureTestingModule({
      imports: [HttpClientTestingModule],
      providers: [
        GalleryService,
        {
          provide: WorkspaceStateService,
          useValue: {
            activeWorkspaceId$: activeWorkspaceIdSubject.asObservable(),
            getActiveWorkspaceId: () => activeWorkspaceIdSubject.value,
            hasSettled: () => false,
          },
        },
      ],
    });
    httpMock = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    service?.ngOnDestroy();
    httpMock.verify();
  });

  it('waits for an active workspace before firing search on filter change', fakeAsync(() => {
    service = TestBed.inject(GalleryService);
    service.setFilters({limit: 40});
    tick(100);
    httpMock.expectNone(searchUrl);

    activeWorkspaceIdSubject.next(42);
    tick(100);
    const req = httpMock.expectOne(searchUrl);
    expect(req.request.body).toEqual({limit: 40, workspaceId: 42});
    req.flush({
      count: 0,
      page: 1,
      pageSize: 40,
      totalPages: 0,
      data: [],
    });
  }));

  it('skips loadGallery when active workspace is not resolved yet', () => {
    service = TestBed.inject(GalleryService);
    service.loadGallery();
    httpMock.expectNone(searchUrl);

    activeWorkspaceIdSubject.next(7);
    service.loadGallery();
    const req = httpMock.expectOne(searchUrl);
    expect(req.request.body.workspaceId).toBe(7);
    req.flush({
      count: 0,
      page: 1,
      pageSize: 40,
      totalPages: 0,
      data: [],
    });
  });

  it('immediately sets isLoading$ true and allImagesLoaded false on setFilters when workspace is active', fakeAsync(() => {
    service = TestBed.inject(GalleryService);

    // Without active workspace, setFilters does not flip loading state early.
    service.setFilters({limit: 40});
    expect(service.isLoading$.value).toBeFalse();

    // Put service into empty/loaded state via empty response.
    activeWorkspaceIdSubject.next(7);
    tick(100);
    httpMock.expectOne(searchUrl).flush({
      count: 0,
      page: 1,
      pageSize: 40,
      totalPages: 0,
      data: [],
    });

    let allLoaded = false;
    const sub = service.allImagesLoaded.subscribe(v => (allLoaded = v));
    expect(allLoaded).toBeTrue();
    expect(service.isLoading$.value).toBeFalse();

    // Calling setFilters clears allImagesLoaded and enters loading synchronously before debounce.
    service.setFilters({limit: 40, query: 'next'});
    expect(service.isLoading$.value).toBeTrue();
    expect(allLoaded).toBeFalse();

    tick(100);
    httpMock.expectOne(searchUrl).flush({
      count: 0,
      page: 1,
      pageSize: 40,
      totalPages: 0,
      data: [],
    });
    expect(service.isLoading$.value).toBeFalse();
    sub.unsubscribe();
  }));

  it('fetches item revision history and maps revision metadata', () => {
    service = TestBed.inject(GalleryService);
    let takesLen = 0;
    let firstTakeScope: string | undefined;
    let firstTakeIsLatest: boolean | undefined;
    let revisionCount = 0;
    let promotionWorkspaceName = '';

    service.getItemRevisions(55).subscribe(res => {
      takesLen = res.takes.length;
      revisionCount = res.revisionCount;
      firstTakeScope = res.takes[0]?.workspaceScope;
      firstTakeIsLatest = res.takes[0]?.isLatestRevision;
      promotionWorkspaceName = res.promotions?.[0]?.targetWorkspaceName ?? '';
    });

    const req = httpMock.expectOne(
      `${environment.backendURL}/gallery/item/55/revisions`,
    );
    expect(req.request.method).toBe('GET');
    req.flush({
      rootId: 50,
      revisionCount: 2,
      takes: [
        {
          id: 50,
          itemType: 'media_item',
          workspaceId: 1,
          revisionNumber: 1,
          isLatestRevision: false,
          workspaceName: 'My Workspace',
          workspaceScope: 'personal',
        },
        {
          id: 55,
          itemType: 'media_item',
          workspaceId: 1,
          revisionNumber: 2,
          isLatestRevision: true,
        },
      ],
      promotions: [
        {
          target_workspace_id: 3,
          target_workspace_name: 'Campaign Team',
          target_item_id: 901,
          promoted_revision_number: 1,
        },
      ],
    });

    expect(revisionCount).toBe(2);
    expect(takesLen).toBe(2);
    expect(firstTakeScope).toBe('personal');
    expect(firstTakeIsLatest).toBeFalse();
    expect(promotionWorkspaceName).toBe('Campaign Team');

    const mapped = service.mapUnifiedItem({
      id: 99,
      workspaceId: 2,
      promoted_from_media_item_id: 50,
      promoted_from_root_id: 50,
      promotions: [
        {
          targetWorkspaceId: 3,
          targetWorkspaceName: 'Campaign Team',
          targetItemId: 901,
          promotedRevisionNumber: 1,
        },
      ],
    });
    expect(mapped.promotedFromMediaItemId).toBe(50);
    expect(mapped.promotedFromRootId).toBe(50);
    expect(mapped.promotions?.[0]?.targetWorkspaceName).toBe('Campaign Team');
  });

  it('calls promote-targets and promote endpoints', () => {
    service = TestBed.inject(GalleryService);
    let targetName = '';
    service
      .getPromoteTargets(10, [{id: 55, type: 'media_item'}])
      .subscribe(targets => {
        targetName = targets[0]?.workspaceName ?? '';
      });
    const reqTargets = httpMock.expectOne(
      `${environment.backendURL}/gallery/promote-targets`,
    );
    expect(reqTargets.request.method).toBe('POST');
    expect(reqTargets.request.body).toEqual({
      sourceWorkspaceId: 10,
      items: [{id: 55, type: 'media_item'}],
    });
    reqTargets.flush([
      {
        workspaceId: 3,
        workspaceName: 'Campaign Team',
        scope: 'private',
        existingCount: 0,
        newCount: 1,
      },
    ]);
    expect(targetName).toBe('Campaign Team');

    let promotedCount = 0;
    service
      .promoteItems({
        sourceWorkspaceId: 10,
        targetWorkspaceId: 3,
        targetFolderId: 8,
        items: [{id: 55, type: 'media_item'}],
        mode: 'update_or_create',
      })
      .subscribe(res => {
        promotedCount = res.promotedCount;
      });
    const reqPromote = httpMock.expectOne(
      `${environment.backendURL}/gallery/promote`,
    );
    expect(reqPromote.request.method).toBe('POST');
    expect(reqPromote.request.body.targetFolderId).toBe(8);
    reqPromote.flush({
      promotedCount: 1,
      updatedCount: 0,
      createdCount: 1,
      targetWorkspaceId: 3,
      targetFolderId: 8,
      promotedItems: [],
    });
    expect(promotedCount).toBe(1);
  });

  it('fetches item lineage for media_item and source_asset', () => {
    service = TestBed.inject(GalleryService);
    let responseData: any;
    service.getItemLineage('media_item', 42).subscribe(res => {
      responseData = res;
    });

    const req = httpMock.expectOne(
      `${environment.backendURL}/gallery/lineage/media_item/42`,
    );
    expect(req.request.method).toBe('GET');
    req.flush({
      spine: [
        {
          itemType: 'source_asset',
          id: 10,
          mediaIndex: 0,
          prompt: 'Uploaded: hero.png',
          deleted: false,
        },
        {
          itemType: 'media_item',
          id: 42,
          mediaIndex: 0,
          role: 'image_edit_source',
          prompt: 'Add sunset glow',
          deleted: false,
        },
      ],
      derivatives: [],
    });

    expect(responseData.spine.length).toBe(2);
    expect(responseData.spine[1].role).toBe('image_edit_source');
  });

  it('returns empty lineage spine and derivatives on HTTP error', () => {
    service = TestBed.inject(GalleryService);
    spyOn(console, 'warn');
    let responseData: any;
    service.getItemLineage('source_asset', 99).subscribe(res => {
      responseData = res;
    });

    const req = httpMock.expectOne(
      `${environment.backendURL}/gallery/lineage/source_asset/99`,
    );
    req.flush('Not found', {status: 404, statusText: 'Not Found'});

    expect(responseData).toEqual({spine: [], derivatives: []});
    expect(console.warn).toHaveBeenCalled();
  });

  it('preserves seed: 0 in getMedia and unified metadata mapping', () => {
    service = TestBed.inject(GalleryService);
    let mappedSeed: number | undefined;
    service.getMedia(501).subscribe(item => {
      mappedSeed = item.seed;
    });

    const req = httpMock.expectOne(
      `${environment.backendURL}/gallery/item/501`,
    );
    req.flush({
      id: 501,
      workspaceId: 1,
      createdAt: '2026-07-08T22:20:10Z',
      status: 'COMPLETED',
      mimeType: 'audio/wav',
      seed: 0,
      gcsUris: ['gs://b/0.wav'],
    });
    expect(mappedSeed).toBe(0);

    let metadataSeed: number | undefined;
    service.getMedia(502).subscribe(item => {
      metadataSeed = item.seed;
    });
    const req2 = httpMock.expectOne(
      `${environment.backendURL}/gallery/item/502`,
    );
    req2.flush({
      id: 502,
      workspaceId: 1,
      createdAt: '2026-07-08T22:20:10Z',
      status: 'COMPLETED',
      mimeType: 'audio/wav',
      metadata: {seed: 0},
      gcsUris: ['gs://b/1.wav'],
    });
    expect(metadataSeed).toBe(0);
  });

  it('caches getAudioAnalysis per item and evicts failed requests for retry', () => {
    service = TestBed.inject(GalleryService);
    spyOn(console, 'error');
    const results: Array<unknown> = [];

    service.getAudioAnalysis(77).subscribe(res => results.push(res));
    const failReq = httpMock.expectOne(
      `${environment.backendURL}/gallery/item/77/audio-analysis`,
    );
    failReq.flush('Server Error', {status: 500, statusText: 'Error'});
    expect(results).toEqual([null]);

    // Subsequent call after error must trigger a fresh HTTP request
    service.getAudioAnalysis(77).subscribe(res => results.push(res));
    service.getAudioAnalysis(77).subscribe(res => results.push(res));
    const retryReq = httpMock.expectOne(
      `${environment.backendURL}/gallery/item/77/audio-analysis`,
    );
    retryReq.flush({audioAnalysis: {tracks: [{waveform: [0.2, 0.8]}]}});
    expect(results).toEqual([
      null,
      {tracks: [{waveform: [0.2, 0.8]}]},
      {tracks: [{waveform: [0.2, 0.8]}]},
    ]);
  });

  it('maps NB3 camelCase and snake_case metadata fields in mapUnifiedItem', () => {
    service = TestBed.inject(GalleryService);

    const mappedCamel = service.mapUnifiedItem({
      id: 46,
      workspaceId: 1,
      createdAt: '2026-12-05T00:00:00Z',
      metadata: {
        hasAlpha: true,
        batchId: 'batch-1',
        backgroundMode: 'TRANSPARENT',
        outputFormat: 'PNG',
        thinkingLevel: 'HIGH',
        ultraHighReferenceDetail: true,
        imageSearch: true,
        urlContext: true,
        useBrandGuidelines: true,
        enhancePrompt: false,
      },
      gcsUris: ['gs://bucket/46.png'],
    });
    expect(mappedCamel.hasAlpha).toBeTrue();
    expect(mappedCamel.batchId).toBe('batch-1');
    expect(mappedCamel.backgroundMode).toBe('TRANSPARENT');
    expect(mappedCamel.outputFormat).toBe('PNG');
    expect(mappedCamel.thinkingLevel).toBe('HIGH');
    expect(mappedCamel.ultraHighReferenceDetail).toBeTrue();
    expect(mappedCamel.imageSearch).toBeTrue();
    expect(mappedCamel.urlContext).toBeTrue();
    expect(mappedCamel.useBrandGuidelines).toBeTrue();
    expect(mappedCamel.enhancePrompt).toBeFalse();

    const mappedSnake = service.mapUnifiedItem({
      id: 47,
      workspaceId: 1,
      createdAt: '2026-12-05T00:00:00Z',
      batch_id: 'batch-2',
      metadata: {
        has_alpha: true,
        background_mode: 'OPAQUE',
        output_format: 'JPEG',
        thinking_level: 'MEDIUM',
        ultra_high_reference_detail: true,
        image_search: false,
        url_context: true,
        use_brand_guidelines: false,
        enhance_prompt: true,
      },
      gcsUris: ['gs://bucket/47.jpg'],
    });
    expect(mappedSnake.batchId).toBe('batch-2');
    expect(mappedSnake.hasAlpha).toBeTrue();
    expect(mappedSnake.backgroundMode).toBe('OPAQUE');
    expect(mappedSnake.outputFormat).toBe('JPEG');
    expect(mappedSnake.thinkingLevel).toBe('MEDIUM');
    expect(mappedSnake.ultraHighReferenceDetail).toBeTrue();
    expect(mappedSnake.imageSearch).toBeFalse();
    expect(mappedSnake.urlContext).toBeTrue();
    expect(mappedSnake.useBrandGuidelines).toBeFalse();
    expect(mappedSnake.enhancePrompt).toBeTrue();
  });
});

describe('GalleryService favorite state', () => {
  let service: GalleryService;
  let httpMock: HttpTestingController;

  const url = (id: number) =>
    `${environment.backendURL}/gallery/item/${id}/favorite`;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        GalleryService,
        provideHttpClient(),
        provideHttpClientTesting(),
        {
          provide: WorkspaceStateService,
          useValue: {
            activeWorkspaceId$: of(1),
            getActiveWorkspaceId: () => 1,
          },
        },
      ],
    });
    service = TestBed.inject(GalleryService);
    httpMock = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    httpMock.verify();
  });

  it('reads the camelCase isFavorite the backend DTO emits', () => {
    let state: boolean | undefined;
    service.favorite(7).subscribe(value => (state = value));

    const req = httpMock.expectOne(url(7));
    expect(req.request.method).toBe('POST');
    req.flush({isFavorite: true});

    expect(state).toBeTrue();
  });

  // Regression: the endpoint originally answered {"is_favorite": true}, which
  // read as undefined and dropped the heart back to its unlit state right
  // after the optimistic flip lit it.
  it('still reads a snake_case is_favorite body', () => {
    let state: boolean | undefined;
    service.favorite(7).subscribe(value => (state = value));

    httpMock.expectOne(url(7)).flush({is_favorite: true});

    expect(state).toBeTrue();
  });

  it('falls back to the requested state when the body carries no field', () => {
    const warn = spyOn(console, 'warn');

    let favorited: boolean | undefined;
    service.favorite(7).subscribe(value => (favorited = value));
    httpMock.expectOne(url(7)).flush({});
    expect(favorited).toBeTrue();

    let unfavorited: boolean | undefined;
    service.unfavorite(7).subscribe(value => (unfavorited = value));
    httpMock.expectOne(url(7)).flush({});
    expect(unfavorited).toBeFalse();

    // The fallback keeps the UI honest, but it must not be silent: an
    // unreadable 2xx means the response contract drifted again.
    expect(warn).toHaveBeenCalledTimes(2);
  });

  it('honours an explicit false over the requested state', () => {
    let state: boolean | undefined;
    service.favorite(7).subscribe(value => (state = value));

    httpMock.expectOne(url(7)).flush({isFavorite: false});

    expect(state).toBeFalse();
  });

  it('unfavorite issues a DELETE and reads its state', () => {
    let state: boolean | undefined;
    service.unfavorite(9).subscribe(value => (state = value));

    const req = httpMock.expectOne(url(9));
    expect(req.request.method).toBe('DELETE');
    req.flush({isFavorite: false});

    expect(state).toBeFalse();
  });
});

/**
 * The favorite state has two independent read paths: the toggle endpoint
 * response (covered above) and the gallery list mapping, which is what paints
 * the hearts on first render. `mapUnifiedItem` is the only place the list path
 * reads it, and the field arrives snake_case from the unified view, so a
 * mapping that only looks at `isFavorite` renders every heart unlit with no
 * error, no console warning and no failing request. These tests drive the real
 * list fetch so the assertion sits on a flushed payload rather than on the
 * mapper called in isolation.
 */
describe('GalleryService list mapping favorite state', () => {
  let service: GalleryService;
  let httpMock: HttpTestingController;

  const searchUrl = `${environment.backendURL}/gallery/search`;

  /**
   * Minimal list row: only the fields the mapper needs to produce an item.
   * `metadata` is deliberately omitted, so every metadata-derived field maps
   * to undefined here. That is fine for the favorite assertions below; anyone
   * extending this block to cover other mapped fields needs to add it.
   */
  const listRow = (overrides: Record<string, unknown>) => ({
    id: 11,
    workspaceId: 1,
    itemType: 'media_item',
    createdAt: '2026-01-01T00:00:00Z',
    ...overrides,
  });

  /** Runs the list fetch and returns the mapped items the gallery renders. */
  const fetchList = (rows: Array<Record<string, unknown>>): GalleryItem[] => {
    let items: GalleryItem[] = [];
    service.images$.subscribe(value => (items = value));

    service.loadGallery();
    const req = httpMock.expectOne(searchUrl);
    expect(req.request.method).toBe('POST');
    req.flush({data: rows, count: rows.length, page: 1, totalPages: 1});

    return items;
  };

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        GalleryService,
        provideHttpClient(),
        provideHttpClientTesting(),
        {
          provide: WorkspaceStateService,
          useValue: {
            activeWorkspaceId$: of(1),
            getActiveWorkspaceId: () => 1,
          },
        },
      ],
    });
    service = TestBed.inject(GalleryService);
    httpMock = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    httpMock.verify();
  });

  // Regression: the unified gallery view answers snake_case `is_favorite`. A
  // mapping without that fallback leaves `isFavorite` undefined on every
  // favorited row, so the gallery opens with every heart unlit and nothing
  // anywhere reports a problem.
  it('maps a snake_case is_favorite row to isFavorite', () => {
    const items = fetchList([listRow({is_favorite: true})]);

    expect(items.length).toBe(1);
    expect(items[0].isFavorite).toBeTrue();
  });

  it('maps a camelCase isFavorite row to isFavorite', () => {
    const items = fetchList([listRow({isFavorite: true})]);

    expect(items.length).toBe(1);
    expect(items[0].isFavorite).toBeTrue();
  });

  // An unfavorited row carries no field at all and the card binds the heart
  // directly, so the default has to be a real `false`, not undefined.
  it('defaults a row carrying no favorite field to false', () => {
    const items = fetchList([listRow({})]);

    expect(items.length).toBe(1);
    expect(items[0].isFavorite).toBeFalse();
  });

  it('reads each row independently across a mixed page', () => {
    const items = fetchList([
      listRow({id: 1, is_favorite: true}),
      listRow({id: 2, is_favorite: false}),
      listRow({id: 3, isFavorite: true}),
      listRow({id: 4}),
    ]);

    expect(items.map(item => item.isFavorite)).toEqual([
      true,
      false,
      true,
      false,
    ]);
  });
});

/**
 * Same two casings as the favorite state above, and the same failure mode if
 * one is missed: every item reads as sitting at the root, so the move dialog
 * marks the wrong current folder and a move to the real one is not skipped.
 */

describe('GalleryService bulk copy and move', () => {
  let service: GalleryService;
  let httpMock: HttpTestingController;

  const copyUrl = `${environment.backendURL}/gallery/bulk-copy`;
  const moveUrl = `${environment.backendURL}/gallery/bulk-move`;
  const items = [
    {id: 1, type: 'media_item'},
    {id: 2, type: 'folder'},
  ];

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        GalleryService,
        provideHttpClient(),
        provideHttpClientTesting(),
        {
          provide: WorkspaceStateService,
          useValue: {
            activeWorkspaceId$: of(1),
            getActiveWorkspaceId: () => 1,
          },
        },
      ],
    });
    service = TestBed.inject(GalleryService);
    httpMock = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    httpMock.verify();
  });

  it('sends conflict_strategy on a copy only when one is given', () => {
    service.bulkCopy(items, 9).subscribe();
    const plain = httpMock.expectOne(copyUrl);
    expect(plain.request.body).toEqual({items, target_workspace_id: 9});
    plain.flush({copied_count: 2});

    service.bulkCopy(items, 9, 'keep_both').subscribe();
    const withStrategy = httpMock.expectOne(copyUrl);
    expect(withStrategy.request.body).toEqual({
      items,
      target_workspace_id: 9,
      conflict_strategy: 'keep_both',
    });
    withStrategy.flush({copied_count: 2});
  });

  it('posts a move and sends conflict_strategy only when one is given', () => {
    service.bulkMove(items, 9).subscribe();
    const plain = httpMock.expectOne(moveUrl);
    expect(plain.request.method).toBe('POST');
    expect(plain.request.body).toEqual({items, target_workspace_id: 9});
    plain.flush({moved_count: 0, moved: [], failed: []});

    service.bulkMove(items, 9, 'merge').subscribe();
    const withStrategy = httpMock.expectOne(moveUrl);
    expect(withStrategy.request.body.conflict_strategy).toBe('merge');
    withStrategy.flush({moved_count: 0, moved: [], failed: []});
  });

  // A partial move answers 200. If the response were narrowed to
  // moved_count, a caller could not tell it from a full success.
  it('hands a partial failure to the caller untouched', () => {
    const body: BulkMoveResponse = {
      moved_count: 4,
      moved: [{id: 2, type: 'folder'}],
      failed: [{id: 1, type: 'media_item', reason: 'NOT_FOUND'}],
    };
    let received: BulkMoveResponse | undefined;
    service.bulkMove(items, 9).subscribe(res => (received = res));

    httpMock.expectOne(moveUrl).flush(body);

    expect(received).toEqual(body);
    expect(received!.failed[0].reason).toBe('NOT_FOUND');
  });
});
