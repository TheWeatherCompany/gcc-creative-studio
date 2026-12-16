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
import {MatSnackBar} from '@angular/material/snack-bar';
import {
  BehaviorSubject,
  catchError,
  EMPTY,
  forkJoin,
  map,
  Observable,
  of,
  Subscription,
  switchMap,
  tap,
  throwError,
  timer,
} from 'rxjs';
import {environment} from '../../../environments/environment';
import {
  isNanoBanana3Model,
  MODEL_CONFIGS,
  NANO_BANANA_3_MODEL_ID,
} from '../../common/config/model-config';
import {JobStatus, MediaItem} from '../../common/models/media-item.model';
import {
  CleanUpscaleRequest,
  CleanUpscaleResponse,
  ImagenRequest,
  VeoRequest,
} from '../../common/models/search.model';
import {clampResolutionForModel} from '../image-state.service';
import {
  handleErrorSnackbar,
  handleSuccessSnackbar,
} from '../../utils/handleMessageSnackbar';
import {GenerationJobTracker} from './generation-job-tracker';

export interface ConcatenationInput {
  id: number;
  type: 'media_item' | 'source_asset';
}
export interface ConcatenateVideosDto {
  workspaceId: number;
  parentMediaItemId?: number | null;
  name: string;
  inputs: ConcatenationInput[];
  aspectRatio: string;
}

const NB3_ONLY_IMAGEN_FIELDS: ReadonlyArray<keyof ImagenRequest> = [
  'background',
  'outputFormat',
  'thinkingLevel',
  'imageSearch',
  'urlContext',
  'ultraHighReferenceDetail',
];

@Injectable({
  providedIn: 'root',
})
export class SearchService {
  // Video and image generation both support multiple concurrent jobs per user:
  // each tracker holds the list of in-flight/finished jobs for its media type
  // and polls each one independently, keyed by media item id.
  private readonly videoJobs: GenerationJobTracker;
  public readonly activeVideoJobs$: Observable<MediaItem[]>;

  private readonly imageJobs: GenerationJobTracker;
  private readonly batches = new Map<
    number,
    {
      initialItem: MediaItem;
      latestById: Map<number, MediaItem>;
      errorsById: Map<number, number>;
    }
  >();
  public readonly activeImageJobs$: Observable<MediaItem[]>;

  private activeAudioJob = new BehaviorSubject<MediaItem | null>(null);
  public activeAudioJob$ = this.activeAudioJob.asObservable();
  private audioPollingSubscription: Subscription | null = null;

  // Persisted prompts
  imagePrompt = '';
  videoPrompt = '';

  private activeVtoJob = new BehaviorSubject<MediaItem | null>(null);
  public activeVtoJob$ = this.activeVtoJob.asObservable();
  private vtoPollingSubscription: Subscription | null = null;

  constructor(
    private http: HttpClient,
    private _snackBar: MatSnackBar,
  ) {
    // Built here rather than in a field initializer: with ES2022 class fields
    // those run before the constructor assigns the injected parameters.
    this.videoJobs = new GenerationJobTracker(
      {
        mediaLabel: 'Video',
        successMessage: 'Your video is ready!',
        initialPollDelayMs: 5000,
        pollIntervalMs: 15000,
      },
      mediaId => this.getVeoMediaItem(mediaId),
      this._snackBar,
    );
    this.activeVideoJobs$ = this.videoJobs.jobs$;

    this.imageJobs = new GenerationJobTracker(
      {
        mediaLabel: 'Image',
        successMessage: 'Your images are ready!',
        initialPollDelayMs: 2000,
        pollIntervalMs: 5000,
      },
      mediaId => this.fetchImageJob(mediaId),
      this._snackBar,
    );
    this.activeImageJobs$ = this.imageJobs.jobs$;
  }

  ngOnDestroy(): void {
    this.imageJobs.clear();
    this.videoJobs.clear();
    this.stopVtoPolling();
    this.stopAudioPolling();
  }

  sanitizeImagenRequest(searchRequest: ImagenRequest): ImagenRequest {
    const cleaned: Record<string, unknown> = {};
    for (const [key, value] of Object.entries(searchRequest)) {
      if (value !== undefined) {
        cleaned[key] = value;
      }
    }
    const payload = cleaned as ImagenRequest;
    if (payload.negativePrompt === null) {
      payload.negativePrompt = '';
    }
    if (!payload.sourceAssetIds?.length) {
      delete payload.sourceAssetIds;
    }
    if (!payload.sourceMediaItems?.length) {
      delete payload.sourceMediaItems;
    }
    if (payload.folderId === null) {
      delete payload.folderId;
    }
    if (payload.parentMediaItemId === null) {
      delete payload.parentMediaItemId;
    }

    const isNb3 = isNanoBanana3Model(payload.generationModel);
    if (!isNb3) {
      for (const field of NB3_ONLY_IMAGEN_FIELDS) {
        delete payload[field];
      }
      const cfg = MODEL_CONFIGS.find(
        m => m.type === 'IMAGE' && m.value === payload.generationModel,
      );
      if (cfg && !cfg.capabilities.supportsGoogleSearch) {
        delete payload.googleSearch;
      }
      if (payload.resolution !== undefined) {
        payload.resolution = clampResolutionForModel(
          payload.generationModel,
          payload.resolution,
        );
      }
      return payload;
    }

    payload.generationModel = NANO_BANANA_3_MODEL_ID;
    delete payload.externalUrl;

    if (typeof payload.background === 'string') {
      const bg = payload.background.trim().toUpperCase();
      if (bg === 'AUTO' || bg === 'OPAQUE' || bg === 'TRANSPARENT') {
        payload.background = bg;
      } else if (!bg) {
        delete payload.background;
      }
    } else if (payload.background === null) {
      delete payload.background;
    }

    const rawFormat =
      typeof payload.outputFormat === 'string'
        ? payload.outputFormat.trim().toUpperCase()
        : '';
    if (rawFormat === 'PNG' || rawFormat === 'IMAGE/PNG') {
      payload.outputFormat = 'PNG';
    } else if (
      rawFormat === 'JPEG' ||
      rawFormat === 'JPG' ||
      rawFormat === 'IMAGE/JPEG'
    ) {
      payload.outputFormat = 'JPEG';
    } else if (!rawFormat || rawFormat === 'AUTO') {
      delete payload.outputFormat;
    }

    if (payload.background === 'TRANSPARENT') {
      payload.outputFormat = 'PNG';
    }

    if (typeof payload.thinkingLevel === 'string') {
      const tl = payload.thinkingLevel.trim().toUpperCase();
      if (
        tl === 'MINIMAL' ||
        tl === 'LOW' ||
        tl === 'MEDIUM' ||
        tl === 'HIGH'
      ) {
        payload.thinkingLevel = tl;
      } else {
        delete payload.thinkingLevel;
      }
    } else if (payload.thinkingLevel === null) {
      delete payload.thinkingLevel;
    }

    if (payload.resolution === '8K' && (payload.numberOfMedia ?? 1) > 1) {
      payload.numberOfMedia = 1;
    }

    return payload;
  }

  searchImagen(searchRequest: ImagenRequest) {
    const searchURL = `${environment.backendURL}/images/generate-images`;
    return this.http
      .post(searchURL, this.sanitizeImagenRequest(searchRequest))
      .pipe(map(response => response as MediaItem));
  }

  startCleanUpscale(
    req: CleanUpscaleRequest,
  ): Observable<CleanUpscaleResponse> {
    const body: CleanUpscaleRequest = {
      workspaceId: req.workspaceId,
      targetResolution: req.targetResolution,
      ...(req.mediaItemIds?.length ? {mediaItemIds: req.mediaItemIds} : {}),
      ...(req.sourceAssetIds?.length
        ? {sourceAssetIds: req.sourceAssetIds}
        : {}),
      ...(req.inlineImagesBase64?.length
        ? {inlineImagesBase64: req.inlineImagesBase64}
        : {}),
      ...(req.folderId !== undefined && req.folderId !== null
        ? {folderId: req.folderId}
        : {}),
      ...(req.parentMediaItemId !== undefined && req.parentMediaItemId !== null
        ? {parentMediaItemId: req.parentMediaItemId}
        : {}),
    };
    return this.http.post<CleanUpscaleResponse>(
      `${environment.backendURL}/images/clean-upscale`,
      body,
    );
  }

  /**
   * Starts the image generation job by POSTing to the backend.
   */
  startImagenGeneration(searchRequest: ImagenRequest): Observable<MediaItem> {
    const searchURL = `${environment.backendURL}/images/generate-images`;
    return this.http
      .post<MediaItem>(searchURL, this.sanitizeImagenRequest(searchRequest))
      .pipe(
        tap(initialItem => {
          this.registerBatch(initialItem);
          this.imageJobs.start(initialItem);
        }),
      );
  }

  /**
   * Re-attaches tracking to the image generations that are still running
   * server-side. See restoreActiveVideoJobs for why this needs a dedicated
   * endpoint rather than a gallery search.
   */
  restoreActiveImageJobs(): void {
    const url = `${environment.backendURL}/images/active`;
    this.http.get<MediaItem[]>(url).subscribe({
      next: items => {
        // The endpoint lists a batch as one row per take. Tracked per row they
        // would each get a card and a toast, so a batch comes back as the one
        // job it was submitted as.
        const batches = new Map<string, MediaItem[]>();
        const singles: MediaItem[] = [];
        for (const item of items ?? []) {
          if (item.batchId) {
            batches.set(item.batchId, [
              ...(batches.get(item.batchId) ?? []),
              item,
            ]);
          } else {
            singles.push(item);
          }
        }
        for (const item of singles) {
          this.imageJobs.track(item);
        }
        for (const rows of batches.values()) {
          if (rows.length === 1) {
            this.imageJobs.track(rows[0]);
            continue;
          }
          // Already tracked, from this tab or an earlier restore.
          if (rows.some(row => this.isTrackedImageJob(row.id))) {
            continue;
          }
          const lead = {...rows[0], batchItems: rows};
          this.registerBatch(lead);
          this.imageJobs.track(lead);
        }
      },
      error: err => {
        // Non-fatal: the user just does not get their in-flight cards back.
        console.error('Could not restore in-flight image generations', err);
      },
    });
  }

  /**
   * The caller's in-flight image generations (VTO and upscale included),
   * fetched without tracking them: nothing starts polling, and nothing
   * announces them when they finish.
   */
  listActiveImageJobs(): Observable<MediaItem[]> {
    return this.http.get<MediaItem[]>(
      `${environment.backendURL}/images/active`,
    );
  }

  /** Removes a single image job from the active list and stops its polling. */
  removeImageJob(mediaId: number): void {
    this.batches.delete(mediaId);
    this.imageJobs.remove(mediaId);
  }

  /** Clears all active image jobs and stops every poll. */
  clearActiveImageJob(): void {
    this.batches.clear();
    this.imageJobs.clear();
  }

  private isTerminalJobStatus(status?: JobStatus | string | null): boolean {
    return (
      status === JobStatus.COMPLETED ||
      status === JobStatus.FAILED ||
      status === JobStatus.STOPPED
    );
  }

  private extractPollingErrorMessage(err: unknown): string {
    const e = err as {
      error?: {detail?: unknown; message?: string};
      message?: string;
      statusText?: string;
    } | null;
    const detail = e?.error?.detail;
    if (typeof detail === 'string' && detail.trim()) {
      return detail.trim();
    }
    if (typeof e?.error?.message === 'string' && e.error.message.trim()) {
      return e.error.message.trim();
    }
    if (typeof e?.message === 'string' && e.message.trim()) {
      return e.message.trim();
    }
    if (typeof e?.statusText === 'string' && e.statusText.trim()) {
      return e.statusText.trim();
    }
    return 'Polling failed';
  }

  private mergeBatchMediaItems(
    initialItem: MediaItem,
    latestItems: MediaItem[],
  ): MediaItem {
    const completedItems = latestItems.filter(
      item => item.status === JobStatus.COMPLETED,
    );
    const failedItems = latestItems.filter(
      item => item.status === JobStatus.FAILED,
    );
    const stoppedItems = latestItems.filter(
      item => item.status === JobStatus.STOPPED,
    );
    const hasPending = latestItems.some(
      item => !this.isTerminalJobStatus(item.status),
    );

    let aggregateStatus: JobStatus;
    if (hasPending) {
      aggregateStatus = JobStatus.PROCESSING;
    } else if (completedItems.length > 0) {
      aggregateStatus = JobStatus.COMPLETED;
    } else if (failedItems.length > 0) {
      aggregateStatus = JobStatus.FAILED;
    } else if (stoppedItems.length > 0) {
      aggregateStatus = JobStatus.STOPPED;
    } else {
      aggregateStatus =
        latestItems[0]?.status ?? initialItem.status ?? JobStatus.PROCESSING;
    }

    const gcsUris: string[] = [];
    const presignedUrls: string[] = [];
    const originalPresignedUrls: string[] = [];
    const presignedThumbnailUrls: string[] = [];
    const titles: string[] = [];
    const descriptions: string[] = [];

    for (const item of completedItems) {
      if (item.gcsUris?.length) {
        gcsUris.push(...item.gcsUris);
      }
      if (item.presignedUrls?.length) {
        presignedUrls.push(...item.presignedUrls);
      }
      if (item.originalPresignedUrls?.length) {
        originalPresignedUrls.push(...item.originalPresignedUrls);
      }
      if (item.presignedThumbnailUrls?.length) {
        presignedThumbnailUrls.push(...item.presignedThumbnailUrls);
      }
      if (item.titles?.length) {
        titles.push(...item.titles);
      }
      if (item.descriptions?.length) {
        descriptions.push(...item.descriptions);
      }
    }

    const errorMessages = Array.from(
      new Set(
        failedItems
          .map(item => (item.errorMessage || item.error_message || '').trim())
          .filter(Boolean),
      ),
    );
    const combinedError =
      errorMessages.length > 0
        ? errorMessages.join(' | ')
        : failedItems.length > 0
          ? `${failedItems.length} of ${latestItems.length} images failed.`
          : undefined;

    const primary = completedItems[0] ?? latestItems[0] ?? initialItem;
    const groundingItem = latestItems.find(
      item =>
        item.groundingMetadata !== undefined && item.groundingMetadata !== null,
    );

    return {
      ...initialItem,
      ...primary,
      // The tracker keys a job by this id, so it must not follow the first
      // finished output.
      id: initialItem.id,
      status: aggregateStatus,
      gcsUris,
      presignedUrls,
      ...(originalPresignedUrls.length > 0 ? {originalPresignedUrls} : {}),
      presignedThumbnailUrls,
      ...(titles.length > 0 ? {titles} : {}),
      ...(descriptions.length > 0 ? {descriptions} : {}),
      numMedia: presignedUrls.length || gcsUris.length || latestItems.length,
      batchId: initialItem.batchId ?? primary.batchId ?? null,
      batchItems: latestItems,
      hasAlpha:
        completedItems.some(item => Boolean(item.hasAlpha)) ||
        Boolean(primary.hasAlpha),
      ...(groundingItem?.groundingMetadata !== undefined
        ? {groundingMetadata: groundingItem.groundingMetadata}
        : {}),
      errorMessage: combinedError,
      error_message: combinedError,
    };
  }

  private static readonly MAX_TRANSIENT_POLL_ERRORS = 3;

  private isRetryablePollError(err: unknown): boolean {
    if (err && typeof err === 'object' && 'status' in err) {
      const status = Number((err as {status?: unknown}).status);
      if (Number.isFinite(status)) {
        return status === 0 || status === 429 || status >= 500;
      }
    }
    return true;
  }

  /**
   * A request for several outputs comes back as one item whose `batchItems`
   * are the per-output rows. The tracker polls a single id, so the batch is
   * registered under that id and `fetchImageJob` polls and merges its rows.
   */
  private registerBatch(initialItem: MediaItem): void {
    const seen = new Set<number>();
    const latestById = new Map<number, MediaItem>();
    for (const child of initialItem.batchItems ?? []) {
      if (typeof child.id === 'number' && !seen.has(child.id)) {
        seen.add(child.id);
        latestById.set(child.id, child);
      }
    }
    if (latestById.size > 1) {
      this.batches.set(initialItem.id, {
        initialItem,
        latestById,
        errorsById: new Map(),
      });
    }
  }

  /** Whether this id is a tracked job, or one take of a tracked batch. */
  private isTrackedImageJob(mediaId: number): boolean {
    if (this.imageJobs.peek(mediaId)) {
      return true;
    }
    for (const batch of this.batches.values()) {
      if (batch.latestById.has(mediaId)) {
        return true;
      }
    }
    return false;
  }

  private fetchImageJob(mediaId: number): Observable<MediaItem> {
    const batch = this.batches.get(mediaId);
    if (!batch) {
      return this.getImagenMediaItem(mediaId).pipe(
        catchError(err => {
          // A transient failure is retried by the tracker's next tick; one
          // the server will repeat (a 403, a 404) ends the job now.
          if (this.isRetryablePollError(err)) {
            return throwError(() => err);
          }
          const message = this.extractPollingErrorMessage(err);
          return of({
            ...(this.imageJobs.peek(mediaId) ?? {id: mediaId, gcsUris: []}),
            id: mediaId,
            status: JobStatus.FAILED,
            errorMessage: message,
            error_message: message,
          } as MediaItem);
        }),
      );
    }
    const childIds = [...batch.latestById.keys()];
    return forkJoin(
      childIds.map(id => {
        const cached = batch.latestById.get(id)!;
        if (this.isTerminalJobStatus(cached.status)) {
          return of(cached);
        }
        return this.getImagenMediaItem(id).pipe(
          tap(() => batch.errorsById.set(id, 0)),
          catchError(err => {
            console.error(`Polling failed for batch media item ${id}`, err);
            const errCount = (batch.errorsById.get(id) ?? 0) + 1;
            batch.errorsById.set(id, errCount);
            if (
              this.isRetryablePollError(err) &&
              errCount < SearchService.MAX_TRANSIENT_POLL_ERRORS
            ) {
              return of(cached);
            }
            const fallbackMsg = this.extractPollingErrorMessage(err);
            return of({
              ...cached,
              status: JobStatus.FAILED,
              errorMessage: fallbackMsg,
              error_message: fallbackMsg,
            } as MediaItem);
          }),
        );
      }),
    ).pipe(
      map(latestItems => {
        for (const item of latestItems) {
          batch.latestById.set(item.id, item);
        }
        if (latestItems.every(item => this.isTerminalJobStatus(item.status))) {
          this.batches.delete(mediaId);
        }
        return this.mergeBatchMediaItems(batch.initialItem, latestItems);
      }),
    );
  }

  getImagenMediaItem(mediaId: number): Observable<MediaItem> {
    // Note: We need to add this endpoint to the backend or use a generic one.
    // For now, assuming we'll add /images/{mediaId} or use a common gallery endpoint.
    // Given the current backend structure, we might need to add this.
    // Let's assume we'll add it.
    const getURL = `${environment.backendURL}/gallery/item/${mediaId}`;
    return this.http.get<MediaItem>(getURL);
  }

  /**
   * Starts the video generation job by POSTing to the backend.
   * It returns an Observable of the initial MediaItem.
   */
  startVeoGeneration(searchRequest: VeoRequest): Observable<MediaItem> {
    const searchURL = `${environment.backendURL}/videos/generate-videos`;

    return this.http.post<MediaItem>(searchURL, searchRequest).pipe(
      // The 'tap' operator lets us perform a side-effect (like starting polling)
      // without affecting the value passed to the component's subscription.
      tap(initialItem => this.videoJobs.start(initialItem)),
    );
  }

  concatenateVideos(payload: ConcatenateVideosDto): Observable<MediaItem> {
    const url = `${environment.backendURL}/videos/concatenate`;
    return this.http
      .post<MediaItem>(url, payload)
      .pipe(tap(initialResponse => this.videoJobs.start(initialResponse)));
  }

  /**
   * Re-attaches tracking to the user's generations that are still running
   * server-side. Job state lives in memory here, so without this a reload (or a
   * second tab) shows an empty grid while the backend still counts those jobs
   * against the per-user cap: the next submit would 429 with nothing on screen
   * to wait for.
   *
   * Uses the dedicated /videos/active endpoint rather than a gallery search:
   * the gallery forces status=COMPLETED for non-admins, so a search for
   * PROCESSING rows comes back empty for ordinary users. /videos/active also
   * derives the user from the token and returns exactly the rows the per-user
   * cap counts, so the restored cards and the cap cannot disagree.
   */
  restoreActiveVideoJobs(): void {
    const url = `${environment.backendURL}/videos/active`;
    this.http.get<MediaItem[]>(url).subscribe({
      next: items => {
        for (const item of items ?? []) {
          this.trackVideoJob(item);
        }
      },
      error: err => {
        // Non-fatal: the user just does not get their in-flight cards back.
        console.error('Could not restore in-flight video generations', err);
      },
    });
  }

  /**
   * The caller's in-flight video generations, fetched without tracking them.
   * See listActiveImageJobs.
   */
  listActiveVideoJobs(): Observable<MediaItem[]> {
    return this.http.get<MediaItem[]>(
      `${environment.backendURL}/videos/active`,
    );
  }

  /**
   * Starts tracking a generation that this browser session did not submit:
   * after a page reload, or in a second tab, the in-flight jobs still exist
   * server-side and still count against the per-user cap, so they need cards
   * and polling here too. A job already being tracked is left alone.
   */
  trackVideoJob(item: MediaItem): void {
    this.videoJobs.track(item);
  }

  /** Removes a single job from the active list and stops its polling. */
  removeVideoJob(mediaId: number): void {
    this.videoJobs.remove(mediaId);
  }

  /** Clears all active video jobs and stops every poll. */
  clearActiveVideoJob() {
    this.videoJobs.clear();
  }

  /**
   * Fetches the current state of a media item by its ID.
   * @param mediaId The unique ID of the media item to check.
   * @returns An Observable of the MediaItem.
   */
  getVeoMediaItem(mediaId: number): Observable<MediaItem> {
    const getURL = `${environment.backendURL}/gallery/item/${mediaId}`;
    return this.http.get<MediaItem>(getURL);
  }

  getRandomPrompt(payload: {
    target_type: 'image' | 'video' | 'audio';
  }): Observable<{prompt: string}> {
    return this.http.post<{prompt: string}>(
      `${environment.backendURL}/gemini/random-prompt`,
      payload,
    );
  }

  /**
   * Starts the VTO generation job by POSTing to the backend.
   * Returns an Observable of the initial MediaItem.
   */
  startVtoGeneration(vtoRequest: any): Observable<MediaItem> {
    const url = `${environment.backendURL}/images/generate-images-for-vto`;

    return this.http.post<MediaItem>(url, vtoRequest).pipe(
      tap(initialItem => {
        this.activeVtoJob.next(initialItem);
        this.startVtoPolling(initialItem.id);
      }),
    );
  }

  /**
   * Private method to poll the status of a VTO job.
   * @param mediaId The ID of the job to poll.
   */
  private startVtoPolling(mediaId: number): void {
    this.stopVtoPolling();

    this.vtoPollingSubscription = timer(5000, 15000) // Start after 5s, then every 15s
      .pipe(
        switchMap(() => this.getVtoMediaItem(mediaId)),
        tap(latestItem => {
          this.activeVtoJob.next(latestItem);

          if (this.isTerminalJobStatus(latestItem.status)) {
            this.stopVtoPolling();
            if (latestItem.status === JobStatus.COMPLETED) {
              handleSuccessSnackbar(
                this._snackBar,
                'Your VTO result is ready!',
              );
            } else if (latestItem.status === JobStatus.FAILED) {
              handleErrorSnackbar(
                this._snackBar,
                {message: latestItem.errorMessage || latestItem.error_message},
                `VTO generation failed: ${latestItem.errorMessage || latestItem.error_message}`,
              );
            }
          }
        }),
        catchError(err => {
          console.error('VTO polling failed', err);
          this.stopVtoPolling();
          return EMPTY;
        }),
      )
      .subscribe();
  }

  private stopVtoPolling(): void {
    this.vtoPollingSubscription?.unsubscribe();
    this.vtoPollingSubscription = null;
  }

  /**
   * Fetches the current state of a VTO media item by its ID.
   * @param mediaId The unique ID of the media item to check.
   * @returns An Observable of the MediaItem.
   */
  getVtoMediaItem(mediaId: number): Observable<MediaItem> {
    const url = `${environment.backendURL}/gallery/item/${mediaId}`;
    return this.http.get<MediaItem>(url);
  }

  clearActiveVtoJob() {
    this.activeVtoJob.next(null);
    this.stopVtoPolling();
  }

  /**
   * Starts the Audio generation job by POSTing to the backend.
   * Returns an Observable of the initial MediaItem.
   */
  startAudioGeneration(audioRequest: any): Observable<MediaItem> {
    const searchURL = `${environment.backendURL}/audios/generate`;

    return this.http.post<MediaItem>(searchURL, audioRequest).pipe(
      tap(initialItem => {
        this.activeAudioJob.next(initialItem);
        this.startAudioPolling(initialItem.id);
      }),
    );
  }

  clearActiveAudioJob() {
    this.activeAudioJob.next(null);
  }

  /**
   * Private method to poll the status of an audio item.
   * @param mediaId The ID of the job to poll.
   */
  private startAudioPolling(mediaId: number): void {
    this.stopAudioPolling();

    this.audioPollingSubscription = timer(5000, 15000)
      .pipe(
        switchMap(() => this.getAudioMediaItem(mediaId)),
        tap(latestItem => {
          this.activeAudioJob.next(latestItem);

          if (this.isTerminalJobStatus(latestItem.status)) {
            this.stopAudioPolling();
            if (latestItem.status === JobStatus.COMPLETED) {
              handleSuccessSnackbar(this._snackBar, 'Your audio is ready!');
            } else if (latestItem.status === JobStatus.FAILED) {
              handleErrorSnackbar(
                this._snackBar,
                {message: latestItem.errorMessage || latestItem.error_message},
                `Audio generation failed: ${latestItem.errorMessage || latestItem.error_message}`,
              );
            }
          }
        }),
        catchError(err => {
          console.error('Polling failed', err);
          this.stopAudioPolling();
          return EMPTY;
        }),
      )
      .subscribe();
  }

  private stopAudioPolling(): void {
    this.audioPollingSubscription?.unsubscribe();
    this.audioPollingSubscription = null;
  }

  /**
   * Fetches the current state of a media item by its ID.
   * @param mediaId The unique ID of the media item to check.
   * @returns An Observable of the MediaItem.
   */
  getAudioMediaItem(mediaId: number): Observable<MediaItem> {
    const getURL = `${environment.backendURL}/gallery/item/${mediaId}`;
    return this.http.get<MediaItem>(getURL);
  }
}
