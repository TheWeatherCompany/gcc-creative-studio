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

import {HttpClient} from '@angular/common/http';
import {Injectable, OnDestroy} from '@angular/core';
import {
  BehaviorSubject,
  combineLatest,
  Observable,
  of,
  Subscription,
} from 'rxjs';
import {
  catchError,
  debounceTime,
  shareReplay,
  switchMap,
  map,
  tap,
} from 'rxjs/operators';
import {environment} from '../../environments/environment';
import {
  AudioAnalysis,
  ItemLineageResponse,
  LineageItemType,
  MediaItem,
} from '../common/models/media-item.model';
import {
  BulkCopyItem,
  GalleryItem,
  PaginatedGalleryResponse,
  PromoteItemsRequest,
  PromoteResponse,
  PromoteTargetWorkspace,
  PromotionSummary,
  RevisionHistoryResponse,
} from '../common/models/gallery-item.model';
import {
  GalleryFiltersState,
  GallerySearchDto,
} from '../common/models/search.model';
import {
  BulkMoveFailureReason,
  BulkMoveResponse,
  ConflictStrategy,
} from '../common/models/folder.model';
import {WorkspaceStateService} from '../services/workspace/workspace-state.service';

/** User-facing text for each reason a bulk-move item can come back failed. */
export const BULK_MOVE_FAILURE_TEXT: Record<BulkMoveFailureReason, string> = {
  NOT_FOUND: 'no longer exists',
  ALREADY_IN_TARGET: 'already in that workspace',
  UNSUPPORTED_TYPE: 'cannot be moved',
  MOVE_FAILED: 'failed on the server',
};

@Injectable({
  providedIn: 'root',
})
export class GalleryService implements OnDestroy {
  private imagesCache$ = new BehaviorSubject<GalleryItem[]>([]);
  public isLoading$ = new BehaviorSubject<boolean>(false);
  private allImagesLoaded$ = new BehaviorSubject<boolean>(false);
  private currentPage = 0;
  private pageSize = 40;
  private allFetchedImages: GalleryItem[] = [];
  // Bumped by resetCache(). A response is applied only if no reset happened
  // after its request went out, so a page from an old workspace or filter set
  // can never advance the page counter or land in the grid.
  private loadGeneration = 0;
  // Loaded items the caller has since deleted (see removeLoadedItems). The
  // backend no longer counts them, so later pages start that much earlier.
  private removedCount = 0;
  private filters$ = new BehaviorSubject<GallerySearchDto | null>(null);
  private uiFiltersState: GalleryFiltersState | null = null;
  private dataLoadingSubscription: Subscription;
  private audioAnalysisCache = new Map<
    number,
    Observable<AudioAnalysis | null>
  >();

  constructor(
    private http: HttpClient,
    private workspaceStateService: WorkspaceStateService,
  ) {
    this.dataLoadingSubscription = combineLatest([
      this.workspaceStateService.activeWorkspaceId$,
      this.filters$,
    ])
      .pipe(
        // Reset the paging as soon as the workspace or filters change, not
        // when the debounce fires. A new search empties the grid, so the
        // sentinel can call loadGallery() inside the debounce window; with the
        // page back at 0, its page-1 gate turns that call away instead of
        // fetching the new filters at the old offset.
        tap(() => this.resetCache()),
        debounceTime(50),
        switchMap(([workspaceId, filters]) => {
          if (!filters || !workspaceId) {
            return of(null);
          }
          if (!workspaceId) {
            // Wait for the workspace list. If it settled on no workspace
            // (it failed to load or is empty), end in the empty state rather
            // than a blank page with neither a spinner nor a message.
            if (this.workspaceStateService.hasSettled()) {
              this.isLoading$.next(false);
              this.allImagesLoaded$.next(true);
            }
            return of(null);
          }
          this.isLoading$.next(true);
          this.resetCache();
          const generation = this.loadGeneration;

          const body: GallerySearchDto = {
            ...filters,
            workspaceId,
          };

          return this.fetchImages(body).pipe(
            map(response => ({response, generation})),
            catchError(err => {
              this.handleFetchError(err, generation);
              return of(null);
            }),
          );
        }),
      )
      .subscribe(result => {
        if (result) {
          this.processFetchResponse(result.response, result.generation);
        }
      });
  }

  get images$(): Observable<GalleryItem[]> {
    return this.imagesCache$.asObservable();
  }

  get allImagesLoaded(): Observable<boolean> {
    return this.allImagesLoaded$.asObservable();
  }

  ngOnDestroy() {
    this.dataLoadingSubscription.unsubscribe();
  }

  setFilters(filters: GallerySearchDto) {
    if (this.workspaceStateService.getActiveWorkspaceId()) {
      this.isLoading$.next(true);
      this.allImagesLoaded$.next(false);
    }
    this.filters$.next(filters);
  }

  loadGallery(reset = false): void {
    const activeWorkspaceId = this.workspaceStateService.getActiveWorkspaceId();
    if (this.isLoading$.value || !activeWorkspaceId) {
      return;
    }

    if (reset) {
      this.resetCache();
    }

    if (this.allImagesLoaded$.value) {
      return;
    }

    // Once filters are set, the workspace/filters pipeline owns the first
    // page. The scroll sentinel is visible on an empty grid, so without this
    // it would race the debounced pipeline for page 1. An explicit reset is
    // a deliberate reload, so it may fetch page 1 itself.
    if (!reset && this.filters$.value && this.currentPage === 0) {
      return;
    }

    const body: GallerySearchDto = {
      ...this.filters$.value,
      workspaceId: activeWorkspaceId,
      offset: this.currentPage * this.pageSize - this.removedCount,
      limit: this.pageSize,
    };

    const generation = this.loadGeneration;
    const page = this.currentPage + 1;
    this.fetchImages(body)
      .pipe(
        catchError(err => {
          this.handleFetchError(err, generation);
          return of(null);
        }),
      )
      .subscribe(response => {
        if (response) {
          this.processFetchResponse(response, generation, true, page);
        }
      });
  }

  public fetchImages(
    body: GallerySearchDto,
  ): Observable<PaginatedGalleryResponse> {
    this.isLoading$.next(true);

    const galleryUrl = `${environment.backendURL}/gallery/search`;
    return this.http
      .post<PaginatedGalleryResponse>(galleryUrl, body)
      .pipe(shareReplay(1));
  }

  public searchGalleryPage(
    filters: GallerySearchDto,
    workspaceIdOverride?: number | null,
  ): Observable<PaginatedGalleryResponse> {
    const body: GallerySearchDto = {
      ...filters,
      workspaceId:
        workspaceIdOverride ??
        filters.workspaceId ??
        this.workspaceStateService.getActiveWorkspaceId() ??
        undefined,
    };
    const galleryUrl = `${environment.backendURL}/gallery/search`;
    return this.http.post<PaginatedGalleryResponse>(galleryUrl, body).pipe(
      map(response => ({
        ...response,
        data: this.mapUnifiedResponse(response.data || []),
      })),
    );
  }

  public getItemRevisions(itemId: number): Observable<RevisionHistoryResponse> {
    const url = `${environment.backendURL}/gallery/item/${itemId}/revisions`;
    return this.http
      .get<{
        rootId: number;
        revisionCount: number;
        takes: Record<string, unknown>[];
        promotions?: Record<string, unknown>[];
      }>(url)
      .pipe(
        map(res => ({
          rootId: res.rootId,
          revisionCount: res.revisionCount,
          takes: (res.takes || []).map(take =>
            this.mapUnifiedItem({...take, itemType: 'media_item'}),
          ),
          promotions: (res.promotions || []).map(p =>
            this.mapPromotionSummary(p),
          ),
        })),
      );
  }

  public getPromoteTargets(
    sourceWorkspaceId: number,
    items: BulkCopyItem[],
  ): Observable<PromoteTargetWorkspace[]> {
    const url = `${environment.backendURL}/gallery/promote-targets`;
    return this.http.post<PromoteTargetWorkspace[]>(url, {
      sourceWorkspaceId,
      items,
    });
  }

  public promoteItems(
    request: PromoteItemsRequest,
  ): Observable<PromoteResponse> {
    const url = `${environment.backendURL}/gallery/promote`;
    return this.http.post<PromoteResponse>(url, request);
  }

  /**
   * Runs one search and returns its rows, leaving the paging and the loading
   * state alone: for re-reading the newest rows without disturbing the pages
   * already loaded.
   */
  searchOnce(body: GallerySearchDto): Observable<GalleryItem[]> {
    const galleryUrl = `${environment.backendURL}/gallery/search`;
    return this.http
      .post<PaginatedGalleryResponse>(galleryUrl, body)
      .pipe(map(response => this.mapUnifiedResponse(response.data)));
  }

  private resetCache() {
    this.loadGeneration++;
    this.allFetchedImages = [];
    this.currentPage = 0;
    this.removedCount = 0;
    this.allImagesLoaded$.next(false);
    this.imagesCache$.next([]);
    this.audioAnalysisCache.clear();
  }

  private handleFetchError(err: unknown, generation: number) {
    if (generation !== this.loadGeneration) {
      return;
    }
    console.error('Failed to fetch gallery images', err);
    this.isLoading$.next(false);
    this.allImagesLoaded$.next(true);
  }

  private processFetchResponse(
    response: PaginatedGalleryResponse,
    generation: number,
    append = false,
    // The page that was asked for. After a removal the offset no longer sits
    // on a page boundary, so the backend's own page number would be one short.
    page = response.page,
  ) {
    if (generation !== this.loadGeneration) {
      return;
    }
    // Set the page served (1-based) rather than counting responses, so the
    // next offset is always the page after it.
    this.currentPage = page;
    this.allFetchedImages = append
      ? [...this.allFetchedImages, ...this.mapUnifiedResponse(response.data)]
      : this.mapUnifiedResponse(response.data);
    this.imagesCache$.next(this.allFetchedImages);

    // Compare with `count`, not `totalPages`: after a removal the pages are
    // shifted, and a last page can be counted while items remain after it.
    if (
      this.currentPage * this.pageSize - this.removedCount >=
      response.count
    ) {
      this.allImagesLoaded$.next(true);
    }
    this.isLoading$.next(false);
  }

  /**
   * Drops deleted items from the loaded pages. The backend has stopped
   * counting them, so every later item has moved up; the next page starts
   * earlier by as many, or the items at the page boundary would be skipped.
   */
  removeLoadedItems(items: {id: number; type: string}[]): void {
    const removed = new Set(items.map(item => `${item.type}:${item.id}`));
    const kept = this.allFetchedImages.filter(
      item => !removed.has(`${item.itemType}:${item.id}`),
    );
    this.removedCount += this.allFetchedImages.length - kept.length;
    this.allFetchedImages = kept;
    this.imagesCache$.next(kept);
  }

  getMedia(id: number): Observable<GalleryItem> {
    const detailUrl = `${environment.backendURL}/gallery/item/${id}`;
    return this.http
      .get<any>(detailUrl)
      .pipe(
        map(response =>
          this.mapUnifiedItem({...response, itemType: 'media_item'}),
        ),
      );
  }

  getItemLineage(
    itemType: LineageItemType,
    id: number,
  ): Observable<ItemLineageResponse> {
    const url = `${environment.backendURL}/gallery/lineage/${itemType}/${id}`;
    return this.http.get<ItemLineageResponse>(url).pipe(
      map(res => ({
        spine: res?.spine ?? [],
        derivatives: res?.derivatives ?? [],
      })),
      catchError(err => {
        console.warn(`Failed to fetch lineage for ${itemType} ${id}`, err);
        return of({spine: [], derivatives: []});
      }),
    );
  }

  getAudioAnalysis(id: number): Observable<AudioAnalysis | null> {
    const cached = this.audioAnalysisCache.get(id);
    if (cached) {
      return cached;
    }
    const url = `${environment.backendURL}/gallery/item/${id}/audio-analysis`;
    const req$ = this.http
      .get<{audioAnalysis?: AudioAnalysis | null}>(url)
      .pipe(
        map(res => res?.audioAnalysis ?? null),
        catchError(err => {
          console.error(`Failed to fetch audio analysis for item ${id}`, err);
          this.audioAnalysisCache.delete(id);
          return of(null);
        }),
        shareReplay(1),
      );
    this.audioAnalysisCache.set(id, req$);
    return req$;
  }

  getAsset(id: number): Observable<GalleryItem> {
    const assetUrl = `${environment.backendURL}/source_assets/${id}`;
    return this.http.get<any>(assetUrl).pipe(
      map(asset => {
        const item = {
          ...asset,
          itemType: 'source_asset',
          gcsUris:
            asset.gcsUris ||
            (asset.gcsUri
              ? [asset.gcsUri]
              : asset.gcs_uri
                ? [asset.gcs_uri]
                : []),
          thumbnailUris:
            asset.thumbnailUris ||
            (asset.thumbnailGcsUri
              ? [asset.thumbnailGcsUri]
              : asset.thumbnail_gcs_uri
                ? [asset.thumbnail_gcs_uri]
                : []),
          presignedUrls:
            asset.presignedUrls ||
            (asset.presignedUrl
              ? [asset.presignedUrl]
              : asset.presigned_url
                ? [asset.presigned_url]
                : []),
          presignedThumbnailUrls:
            asset.presignedThumbnailUrls ||
            (asset.presignedThumbnailUrl
              ? [asset.presignedThumbnailUrl]
              : asset.presigned_thumbnail_url
                ? [asset.presigned_thumbnail_url]
                : []),
          metadata: asset.metadata || {
            assetType: asset.assetType || asset.asset_id || asset.asset_type,
            original_filename: asset.filename || asset.original_filename,
            mime_type: asset.mimeType || asset.mime_type,
          },
        };
        return this.mapUnifiedItem(item);
      }),
    );
  }

  private mapUnifiedResponse(data: any[]): GalleryItem[] {
    return data.map(item => this.mapUnifiedItem(item));
  }

  private mapPromotionSummary(raw: Record<string, unknown>): PromotionSummary {
    return {
      targetWorkspaceId: Number(
        raw['targetWorkspaceId'] ?? raw['target_workspace_id'] ?? 0,
      ),
      targetWorkspaceName: String(
        raw['targetWorkspaceName'] ?? raw['target_workspace_name'] ?? '',
      ),
      targetItemId: Number(raw['targetItemId'] ?? raw['target_item_id'] ?? 0),
      targetFolderId: (raw['targetFolderId'] ??
        raw['target_folder_id'] ??
        null) as number | null,
      promotedRevisionNumber: (raw['promotedRevisionNumber'] ??
        raw['promoted_revision_number'] ??
        null) as number | null,
      promotedFromMediaItemId: (raw['promotedFromMediaItemId'] ??
        raw['promoted_from_media_item_id'] ??
        null) as number | null,
    };
  }

  public mapUnifiedItem(item: any): GalleryItem {
    const metadata = item.metadata || {};
    const pick = (a: string, b: string) =>
      item[a] ?? item[b] ?? metadata[a] ?? metadata[b];
    const rawPromotions = (item.promotions ??
      metadata.promotions ??
      []) as Record<string, unknown>[];
    const galleryItem: GalleryItem = {
      id: item.id,
      tags: item.tags,
      workspaceId: item.workspaceId,
      workspaceName: item.workspaceName || item.workspace_name,
      workspaceScope: item.workspaceScope || item.workspace_scope,
      // Both casings, for the same reason as isFavorite below. A root item
      // arrives as null, which GalleryItem types as absent.
      folderId: item.folderId ?? item.folder_id ?? undefined,
      userId: item.userId,
      createdAt: item.createdAt,
      itemType: item.itemType || 'media_item',
      status: item.status,
      revisionRootId:
        item.revisionRootId ??
        item.revision_root_id ??
        metadata.revisionRootId ??
        metadata.revision_root_id ??
        null,
      revisionParentId:
        item.revisionParentId ??
        item.revision_parent_id ??
        metadata.revisionParentId ??
        metadata.revision_parent_id ??
        null,
      revisionNumber:
        item.revisionNumber ??
        item.revision_number ??
        metadata.revisionNumber ??
        metadata.revision_number ??
        1,
      revisionCount:
        item.revisionCount ??
        item.revision_count ??
        metadata.revisionCount ??
        metadata.revision_count ??
        1,
      isLatestRevision:
        item.isLatestRevision ?? item.is_latest_revision ?? true,
      promotedFromMediaItemId:
        item.promotedFromMediaItemId ??
        item.promoted_from_media_item_id ??
        metadata.promotedFromMediaItemId ??
        metadata.promoted_from_media_item_id ??
        null,
      promotedFromRootId:
        item.promotedFromRootId ??
        item.promoted_from_root_id ??
        metadata.promotedFromRootId ??
        metadata.promoted_from_root_id ??
        null,
      promotions: Array.isArray(rawPromotions)
        ? rawPromotions.map(p => this.mapPromotionSummary(p))
        : [],
      isFavorite: item.isFavorite ?? item.is_favorite ?? false,
      gcsUris: item.gcsUris,
      thumbnailUris: item.thumbnailUris,
      presignedUrls: item.presignedUrls,
      presignedThumbnailUrls: item.presignedThumbnailUrls,
      batchId: pick('batchId', 'batch_id') ?? null,
      hasAlpha: Boolean(pick('hasAlpha', 'has_alpha') ?? false),
      backgroundMode: pick('backgroundMode', 'background_mode') ?? null,
      outputFormat: pick('outputFormat', 'output_format') ?? null,
      thinkingLevel: pick('thinkingLevel', 'thinking_level') ?? null,
      ultraHighReferenceDetail: Boolean(
        pick('ultraHighReferenceDetail', 'ultra_high_reference_detail'),
      ),
      imageSearch: Boolean(pick('imageSearch', 'image_search')),
      urlContext: Boolean(pick('urlContext', 'url_context')),
      useBrandGuidelines: pick('useBrandGuidelines', 'use_brand_guidelines'),
      enhancePrompt: pick('enhancePrompt', 'enhance_prompt'),
      metadata: metadata,
      mimeType:
        metadata.mimeType ||
        metadata.mime_type ||
        item.mimeType ||
        (metadata.isVideo ||
        metadata.is_video ||
        metadata.assetType === 'youtube_video' ||
        metadata.asset_type === 'youtube_video' ||
        item.assetType === 'youtube_video'
          ? 'video/mp4'
          : undefined),
      aspectRatio:
        metadata.aspectRatio || metadata.aspect_ratio || item.aspectRatio,
      prompt:
        item.prompt ||
        metadata.prompt ||
        metadata.originalFilename ||
        metadata.original_filename ||
        'Asset',
      originalPrompt:
        item.originalPrompt ||
        metadata.originalPrompt ||
        metadata.original_prompt ||
        metadata.originalFilename ||
        metadata.original_filename ||
        'Asset',
      model: item.model || metadata.model,
      userEmail:
        item.userEmail ||
        item.user_email ||
        metadata.userEmail ||
        metadata.user_email,
      userPicture: item.userPicture || item.user_picture,
      titles: item.titles || metadata.titles,
      descriptions: item.descriptions || metadata.descriptions,

      generationTime:
        item.generationTime ||
        metadata.generationTime ||
        metadata.generation_time,
      voiceName: item.voiceName || metadata.voiceName || metadata.voice_name,
      languageCode:
        item.languageCode || metadata.languageCode || metadata.language_code,
      seed: item.seed ?? metadata.seed,
      numMedia: item.numMedia || metadata.numMedia || metadata.num_media,
      duration: item.duration || metadata.duration,
      durationSeconds: item.durationSeconds,
      resolution: item.resolution || metadata.resolution,
      googleSearch:
        item.googleSearch ?? metadata.googleSearch ?? metadata.google_search,
      groundingMetadata:
        item.groundingMetadata ||
        metadata.groundingMetadata ||
        metadata.grounding_metadata,
      rewrittenPrompt:
        item.rewrittenPrompt ||
        metadata.rewrittenPrompt ||
        metadata.rewritten_prompt,
      negativePrompt:
        item.negativePrompt ||
        metadata.negativePrompt ||
        metadata.negative_prompt,
      enrichedSourceAssets:
        item.enrichedSourceAssets || metadata.enriched_source_assets,
      enrichedSourceMediaItems:
        item.enrichedSourceMediaItems || metadata.enriched_source_media_items,
      style: item.style || metadata.style,
      lighting: item.lighting || metadata.lighting,
      colorAndTone: item.colorAndTone || metadata.color_and_tone,
      composition: item.composition || metadata.composition,
      modifiers: item.modifiers || metadata.modifiers,
      comment: item.comment || metadata.comment,
      critique: item.critique || metadata.critique,
      rawData: item.rawData || metadata.raw_data,
      audioAnalysis:
        item.audioAnalysis || item.audio_analysis || metadata.audio_analysis,
      errorMessage:
        item.errorMessage ||
        item.error_message ||
        metadata.errorMessage ||
        metadata.error_message,
      addWatermark: item.addWatermark ?? metadata.add_watermark,
      originalGcsUris: item.originalGcsUris || item.original_gcs_uris || [],
      originalPresignedUrls:
        item.originalPresignedUrls || item.original_presigned_urls || [],
      deletedAt: item.deletedAt || item.deleted_at || metadata.deleted_at, // Added mapping for soft delete
    };
    return galleryItem;
  }

  favorite(itemId: number): Observable<boolean> {
    const url = `${environment.backendURL}/gallery/item/${itemId}/favorite`;
    return this.http
      .post<Record<string, unknown>>(url, {})
      .pipe(map(response => this.readFavoriteState(response, true)));
  }

  unfavorite(itemId: number): Observable<boolean> {
    const url = `${environment.backendURL}/gallery/item/${itemId}/favorite`;
    return this.http
      .delete<Record<string, unknown>>(url)
      .pipe(map(response => this.readFavoriteState(response, false)));
  }

  /**
   * Reads the favorite state out of a favorite/unfavorite response.
   *
   * The endpoint answers in camelCase (`isFavorite`), but it used to answer in
   * snake_case, which silently produced `undefined` here and left the heart
   * unlit even though the write had succeeded. `requested` is the state the
   * caller asked for, and it is the right answer for any 2xx whose body does
   * not carry the field.
   */
  private readFavoriteState(
    response: Record<string, unknown> | null,
    requested: boolean,
  ): boolean {
    const value = response?.['isFavorite'] ?? response?.['is_favorite'];
    if (typeof value === 'boolean') {
      return value;
    }
    // Warn rather than fall back silently: a 2xx with no state in it means
    // the contract drifted again, and the whole point of the last drift was
    // that it was invisible until someone clicked a heart.
    console.warn(
      'Favorite response carried no favorite state; assuming the requested one',
      response,
    );
    return requested;
  }

  createTemplateFromMediaItem(mediaItemId: number): Observable<{id: string}> {
    return this.http.post<{id: string}>(
      `${environment.backendURL}/media-templates/from-media-item/${mediaItemId}`,
      {},
    );
  }

  bulkDelete(
    items: {id: number; type: string}[],
    workspaceId: number,
  ): Observable<{deleted_count: number}> {
    const url = `${environment.backendURL}/gallery/bulk-delete`;
    return this.http.post<{deleted_count: number}>(url, {
      items,
      workspace_id: workspaceId,
    });
  }

  bulkDownload(
    items: {id: number; type: string}[],
    workspaceId: number,
  ): Observable<Blob> {
    const url = `${environment.backendURL}/gallery/bulk-download`;
    return this.http.post(
      url,
      {items, workspace_id: workspaceId},
      {responseType: 'blob'},
    );
  }

  bulkCopy(
    items: {id: number; type: string}[],
    targetWorkspaceId: number,
    conflictStrategy?: ConflictStrategy | null,
  ): Observable<{copied_count: number}> {
    const url = `${environment.backendURL}/gallery/bulk-copy`;
    const body: Record<string, unknown> = {
      items,
      target_workspace_id: targetWorkspaceId,
    };
    if (conflictStrategy) {
      body['conflict_strategy'] = conflictStrategy;
    }
    return this.http.post<{copied_count: number}>(url, body);
  }

  /**
   * Moves items to another workspace. The response is passed through as is:
   * a partial move still answers 200, and only `failed` says which requested
   * items stayed behind and why, so callers must read it rather than treat
   * any success as "everything moved". `moved_count` counts rows (a folder
   * counts everything it carried); use `moved.length` for requested items.
   */
  bulkMove(
    items: {id: number; type: string}[],
    targetWorkspaceId: number,
    conflictStrategy?: ConflictStrategy | null,
  ): Observable<BulkMoveResponse> {
    const url = `${environment.backendURL}/gallery/bulk-move`;
    const body: Record<string, unknown> = {
      items,
      target_workspace_id: targetWorkspaceId,
    };
    if (conflictStrategy) {
      body['conflict_strategy'] = conflictStrategy;
    }
    return this.http.post<BulkMoveResponse>(url, body);
  }

  restoreMediaItem(id: number, itemType: string): Observable<any> {
    const url = `${environment.backendURL}/gallery/items/${id}/restore?item_type=${itemType}`;
    return this.http.post(url, {});
  }

  get filtersState(): GalleryFiltersState | null {
    return this.uiFiltersState;
  }

  setFiltersState(state: GalleryFiltersState | null): void {
    this.uiFiltersState = state;
  }
}
