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
import {
  AfterViewInit,
  Component,
  HostListener,
  Inject,
  OnDestroy,
  OnInit,
  PLATFORM_ID,
  signal,
} from '@angular/core';
import {MatChipInputEvent} from '@angular/material/chips';
import {MatDialog} from '@angular/material/dialog';
import {MatIconRegistry} from '@angular/material/icon';
import {MatSnackBar} from '@angular/material/snack-bar';
import {DomSanitizer, SafeResourceUrl} from '@angular/platform-browser';
import {Router} from '@angular/router';
import {isPlatformBrowser} from '@angular/common';
import {finalize, map, Observable, Subscription} from 'rxjs';
import {AssetTypeEnum} from '../admin/source-assets-management/source-asset.model';
import {ImageCropperDialogComponent} from '../common/components/image-cropper-dialog/image-cropper-dialog.component';
import {ConfirmationDialogComponent} from '../common/components/confirmation-dialog/confirmation-dialog.component';
import {
  ImageSelectorComponent,
  MediaItemSelection,
} from '../common/components/image-selector/image-selector.component';
import {
  GenerationModelConfig,
  MODEL_CONFIGS,
  DEFAULT_OUTPUTS,
  clampOutputs,
  durationsFor,
  editWithOmniModel,
  maxOutputsFor,
} from '../common/config/model-config';
import {JobStatus, MediaItem} from '../common/models/media-item.model';
import {
  ReferenceImage,
  ReferenceVideo,
  ReferenceAudio,
  SourceMediaItemLink,
  VeoRequest,
} from '../common/models/search.model';
import {
  SourceAssetResponseDto,
  SourceAssetService,
} from '../common/services/source-asset.service';
import {
  EnrichedSourceAsset,
  GenerationParameters,
} from '../fun-templates/media-template.model';
import {
  ConcatenationInput,
  SearchService,
} from '../services/search/search.service';
import {VideoStateService} from '../services/video-state.service';
import {WorkspaceStateService} from '../services/workspace/workspace-state.service';
import {GalleryService} from '../gallery/gallery.service';

import {
  handleErrorSnackbar,
  handleInfoSnackbar,
  handleSuccessSnackbar,
} from '../utils/handleMessageSnackbar';
import {NumPos} from '../common/components/flow-prompt-box/flow-prompt-box.component';
import {
  PendingUploads,
  uploadReferenceFiles,
} from '../common/components/flow-prompt-box/prompt-box-uploads';

@Component({
  selector: 'app-video',
  templateUrl: './video.component.html',
  styleUrl: './video.component.scss',
  standalone: false,
})
export class VideoComponent implements OnInit, AfterViewInit, OnDestroy {
  // Emits the list of the user's in-flight and finished video jobs. Multiple
  // generations can run at once, each rendered as its own card.
  activeVideoJobs$: Observable<MediaItem[]>;
  // The job currently opened in the inline lightbox, if any.
  selectedJob: MediaItem | null = null;
  public readonly JobStatus = JobStatus; // Expose enum to the template
  isBrowser = false;

  @HostListener('window:keydown.control.enter', ['$event'])
  handleCtrlEnter(event: Event) {
    const keyboardEvent = event as KeyboardEvent;
    if (!this.isLoading) {
      keyboardEvent.preventDefault();
      this.searchTerm();
    }
  }

  templateParams: GenerationParameters | undefined;

  // --- Component State ---
  videoDocuments: MediaItem | null = null;
  isLoading = false;
  /** Slot and reference uploads from a drop or paste; Generate waits for them. */
  private uploads = new PendingUploads();
  isAudioGenerationDisabled = false;
  startImageAssetId: number | null = null;
  endImageAssetId: number | null = null;
  sourceMediaItems: (SourceMediaItemLink | null)[] = [null, null];
  image1Preview: string | null = null;
  image2Preview: string | null = null;
  showDefaultDocuments = false;
  isConcatenateMode = false;
  isExtensionMode = false;
  referenceImages: ReferenceImage[] = [];
  referenceImagesType: 'ASSET' | 'STYLE' = 'ASSET';
  referenceVideo: ReferenceVideo | null = null;
  referenceAudio: ReferenceAudio | null = null;
  parentMediaItemId: number | null = null;
  parentMediaIndex = 0;
  /** The parent item's duration, once known. An edit takes it. */
  private parentDurationSeconds: number | null = null;
  private parentDurationLookup: Subscription | null = null;
  currentMode = 'Text to Video';
  modes = [
    {value: 'Text to Video', icon: 'description', label: 'Text to Video'},
    {value: 'Frames to Video', icon: 'image', label: 'Frames to Video'},
    {
      value: 'Ingredients to Video',
      icon: 'layers',
      label: 'Ingredients to Video',
    },
    {value: 'Extend Video', icon: 'extension', label: 'Extend Video'},
    {value: 'Concatenate Video', icon: 'merge', label: 'Concatenate Video'},
  ];

  // Internal state to track input types
  private _input1IsVideo = false;
  private _input2IsVideo = false;
  private pendingRemixState: any = null;
  private pendingSourceAssets: EnrichedSourceAsset[] | null = null;

  searchRequest: VeoRequest = {
    prompt: '',
    generationModel: 'gemini-omni-1.1-flash-preview',
    aspectRatio: '16:9',
    numberOfMedia: DEFAULT_OUTPUTS,
    style: null,
    lighting: null,
    colorAndTone: null,
    composition: null,
    negativePrompt: '',
    generateAudio: true,
    durationSeconds: 8,
    useBrandGuidelines: false,
    enhancePrompt: false,
    referenceImages: [],
    resolution: '1K',
  };

  /**
   * The takes per prompt the user picked. searchRequest.numberOfMedia is this
   * clamped to the current model, so passing through a model with a lower
   * limit and back does not lose the choice.
   */
  preferredOutputs = DEFAULT_OUTPUTS;

  /**
   * Set when an input forced a model change, and shown by the model picker
   * until the user picks a model or dismisses it. A snackbar alone was easy
   * to miss, and the switch can change the resolution.
   */
  modelSwitchNotice: string | null = null;

  // --- Negative Prompt Chips ---
  negativePhrases: string[] = [];

  // --- Dropdown Options ---
  generationModels: GenerationModelConfig[] = [];
  selectedGenerationModel = '';
  aspectRatioOptions: {value: string; viewValue: string; disabled: boolean}[] =
    [
      {value: '16:9', viewValue: '16:9 \n Horizontal', disabled: false},
      {value: '9:16', viewValue: '9:16 \n Vertical', disabled: false},
    ];
  selectedAspectRatio = this.aspectRatioOptions[0].viewValue;
  videoStyles = [
    'Cinematic',
    'Fantasy',
    'Modern',
    'Monochrome',
    'Photorealistic',
    'Realistic',
    'Sketch',
    'Vintage',
  ];
  lightings = [
    'Ambient',
    'Backlighting',
    'Cinematic',
    'Dramatic',
    'Dramatic Light',
    'Exposure',
    'Golden Hour',
    'Low Lighting',
    'Multiexposure',
    'Natural',
    'Studio',
    'Studio Light',
  ];
  colorsAndTones = [
    'Black & White',
    'Cool',
    'Golden',
    'Monochrome',
    'Muted',
    'Pastel',
    'Toned',
    'Vibrant',
    'Warm',
  ];
  numberOfVideosOptions = [1, 2, 3, 4];
  compositions = [
    'Closeup',
    'Knolling',
    'Landscape photography',
    'Photographed through window',
    'Shallow depth of field',
    'Shot from above',
    'Shot from below',
    'Surface detail',
    'Wide angle',
  ];

  constructor(
    private sanitizer: DomSanitizer,
    public matIconRegistry: MatIconRegistry,
    public service: SearchService,
    public router: Router,
    private _snackBar: MatSnackBar,
    public dialog: MatDialog,
    private http: HttpClient,
    private workspaceStateService: WorkspaceStateService,
    private sourceAssetService: SourceAssetService,
    private videoStateService: VideoStateService,

    @Inject(GalleryService)
    private galleryService: GalleryService,
    @Inject(PLATFORM_ID) private platformId: Object,
  ) {
    this.generationModels = MODEL_CONFIGS.filter(m => m.type === 'VIDEO');
    this.searchRequest.generationModel = 'gemini-omni-1.1-flash-preview';
    this.selectedGenerationModel =
      this.generationModels.find(
        m => m.value === 'gemini-omni-1.1-flash-preview',
      )?.viewValue || this.generationModels[0].viewValue;

    this.isBrowser = isPlatformBrowser(this.platformId);
    this.activeVideoJobs$ = this.service.activeVideoJobs$.pipe(
      map(jobs =>
        jobs.map(
          job =>
            this.galleryService.mapUnifiedItem(job) as unknown as MediaItem,
        ),
      ),
    );

    this.matIconRegistry
      .addSvgIcon(
        'content-type-icon',
        this.setPath(`${this.path}/content-type-icon.svg`),
      )
      .addSvgIcon(
        'lighting-icon',
        this.setPath(`${this.path}/lighting-icon.svg`),
      )
      .addSvgIcon(
        'number-of-images-icon',
        this.setPath(`${this.path}/number-of-images-icon.svg`),
      )
      .addSvgIcon(
        'gemini-spark-icon',
        this.setPath(`${this.path}/gemini-spark-icon.svg`),
      );

    const navigation = this.router.getCurrentNavigation();
    this.templateParams =
      navigation?.extras.state?.['templateParams'] ||
      (this.isBrowser ? history.state?.templateParams : undefined);
    this.applyTemplateParameters();

    const remixState =
      navigation?.extras.state?.['remixState'] ||
      (this.isBrowser ? history.state?.remixState : undefined);
    if (remixState) {
      this.pendingRemixState = remixState;
    }

    const sourceAssets = (navigation?.extras.state?.['sourceAssets'] ||
      (this.isBrowser ? history.state?.sourceAssets : undefined)) as
      | EnrichedSourceAsset[]
      | undefined;
    if (sourceAssets) {
      this.pendingSourceAssets = sourceAssets;
    }

    // Load persisted prompt
    this.searchRequest.prompt = this.service.videoPrompt;
  }

  ngOnDestroy(): void {
    this.forgetParentDuration();
  }

  ngOnInit(): void {
    this.restoreState();
    if (this.pendingRemixState) {
      this.applyRemixState(this.pendingRemixState);
    }
    if (this.pendingSourceAssets) {
      this.applySourceAssets(this.pendingSourceAssets);
    }
    this.restoreInFlightGenerations();
  }

  /**
   * Re-attaches cards and polling to generations that are still running
   * server-side, so a reload does not leave an empty grid while the backend
   * still counts those jobs against the per-user cap.
   */
  private restoreInFlightGenerations(): void {
    if (!this.isBrowser) return;
    this.service.restoreActiveVideoJobs();
  }

  public saveState() {
    this.applyDurationLimit();
    this.videoStateService.updateState({
      prompt: this.searchRequest.prompt,
      aspectRatio: this.searchRequest.aspectRatio,
      resolution: this.searchRequest.resolution,
      model: this.searchRequest.generationModel,
      style: this.searchRequest.style,
      colorAndTone: this.searchRequest.colorAndTone,
      lighting: this.searchRequest.lighting,
      // The picked count, not the clamped one, so it survives Omni.
      numberOfMedia: this.preferredOutputs,
      durationSeconds: this.searchRequest.durationSeconds,
      composition: this.searchRequest.composition,
      generateAudio: this.searchRequest.generateAudio,
      negativePrompt: this.searchRequest.negativePrompt || '',
      useBrandGuidelines: this.searchRequest.useBrandGuidelines,
      enhancePrompt: this.searchRequest.enhancePrompt || false,
      mode: this.currentMode,
      referenceImages: this.referenceImages,
      referenceImagesType: this.referenceImagesType,
      referenceVideo: this.referenceVideo,
      referenceAudio: this.referenceAudio,
    });
  }

  private restoreState() {
    const state = this.videoStateService.getState();
    this.searchRequest.prompt = state.prompt;
    this.searchRequest.aspectRatio = state.aspectRatio;
    this.searchRequest.resolution = state.resolution || '1K';
    this.searchRequest.generationModel = state.model;
    this.searchRequest.style = state.style;
    this.searchRequest.colorAndTone = state.colorAndTone;
    this.searchRequest.lighting = state.lighting;
    this.preferredOutputs = state.numberOfMedia;
    this.applyOutputsLimit();
    this.searchRequest.durationSeconds = state.durationSeconds;
    this.searchRequest.composition = state.composition;
    this.searchRequest.generateAudio = state.generateAudio;
    this.searchRequest.negativePrompt = state.negativePrompt;
    this.searchRequest.useBrandGuidelines = state.useBrandGuidelines;
    this.searchRequest.enhancePrompt = state.enhancePrompt;
    this.currentMode = state.mode || 'Text to Video';
    this.referenceImages = state.referenceImages || [];
    this.referenceImagesType = state.referenceImagesType || 'ASSET';
    this.referenceVideo = state.referenceVideo || null;
    this.referenceAudio = state.referenceAudio || null;
    // The feed composer shares this state and offers 15s, which the restored
    // inputs here may not allow; clamp now so the chip matches what is sent.
    this.applyDurationLimit();

    this.negativePhrases = state.negativePrompt
      ? state.negativePrompt.split(', ').filter(Boolean)
      : [];

    // Update selected options for UI
    const modelOption = this.generationModels.find(
      m => m.value === state.model,
    );
    if (modelOption) {
      this.selectedGenerationModel = modelOption.viewValue;
    }
    const ratioOption = this.aspectRatioOptions.find(
      r => r.value === state.aspectRatio,
    );
    if (ratioOption) {
      this.selectedAspectRatio = ratioOption.viewValue;
    }
  }

  ngAfterViewInit(): void {
    if (this.isBrowser) {
      const remixState = history.state?.remixState;
      // Use a timeout to ensure the view is stable before opening a dialog.
      setTimeout(() => {
        if (remixState?.startConcatenation) {
          this.openImageSelector(2); // Open selector for the second video
        }
      }, 1500);
    }
  }

  private path = '../../assets/images';

  private setPath(url: string): SafeResourceUrl {
    return this.sanitizer.bypassSecurityTrustResourceUrl(url);
  }

  selectModel(model: {value: string; viewValue: string}): void {
    this.modelSwitchNotice = null;
    this.searchRequest.generationModel = model.value;
    this.selectedGenerationModel = model.viewValue;

    this.clearOtherImage(1);

    // Active video models (Veo 3.1 & Omni) support audio.
    this.isAudioGenerationDisabled = false;
    this.searchRequest.generateAudio = true;

    // These models only support 16:9 and 9:16 aspect ratios.
    const supportedRatios = ['16:9', '9:16'];
    if (!supportedRatios.includes(this.searchRequest.aspectRatio)) {
      this.searchRequest.aspectRatio = '16:9';
      const landscapeOption = this.aspectRatioOptions.find(
        opt => opt.value === '16:9',
      )!;
      this.selectedAspectRatio = landscapeOption.viewValue;
    }

    this.applyOutputsLimit();
    this.applyResolutionLimit();

    this.aspectRatioOptions.forEach(opt => {
      opt.disabled = !supportedRatios.includes(opt.value);
    });

    this.saveState();
  }

  selectAspectRatio(ratio: string | {value: string; viewValue: string}): void {
    if (typeof ratio === 'string') {
      this.searchRequest.aspectRatio = ratio;
      const option = this.aspectRatioOptions.find(
        opt => opt.value === ratio || opt.viewValue.includes(ratio),
      );
      if (option) {
        this.selectedAspectRatio = option.viewValue;
      }
    } else {
      this.searchRequest.aspectRatio = ratio.value;
      this.selectedAspectRatio = ratio.viewValue;
    }
    this.saveState();
  }

  onResolutionChanged(resolution: '1K' | '2K' | '4K') {
    this.searchRequest.resolution = resolution;
    this.saveState();
  }

  onDurationChanged(duration: number) {
    this.searchRequest.durationSeconds = duration;
    this.saveState();
  }

  selectVideoStyle(style: string): void {
    this.searchRequest.style === style
      ? (this.searchRequest.style = null)
      : (this.searchRequest.style = style);
    this.saveState();
  }

  selectLighting(lighting: string): void {
    this.searchRequest.lighting === lighting
      ? (this.searchRequest.lighting = null)
      : (this.searchRequest.lighting = lighting);
    this.saveState();
  }

  selectColor(color: string): void {
    this.searchRequest.colorAndTone === color
      ? (this.searchRequest.colorAndTone = null)
      : (this.searchRequest.colorAndTone = color);
    this.saveState();
  }

  selectNumberOfVideos(num: number): void {
    this.preferredOutputs = num;
    this.applyOutputsLimit();
    this.saveState();
  }

  /** Largest count the picker offers for the current model. */
  get maxOutputs(): number {
    return maxOutputsFor(this.currentModelConfig());
  }

  private currentModelConfig(): GenerationModelConfig | undefined {
    return this.generationModels.find(
      m => m.value === this.searchRequest.generationModel,
    );
  }

  /** Re-derives the request's count after the model changes. */
  private applyOutputsLimit(): void {
    this.searchRequest.numberOfMedia = clampOutputs(
      this.preferredOutputs,
      this.currentModelConfig(),
    );
  }

  /**
   * Drops a resolution the current model can't render. Omni has no picker and
   * renders at 1K only, so a 2K or 4K pick carried over from Veo would be
   * rejected by the backend.
   */
  private applyResolutionLimit(): void {
    const config = this.currentModelConfig();
    if (!config) return;
    const supported = config.capabilities.supportedResolutions;
    const resolution = this.searchRequest.resolution;
    if (!resolution || !supported.includes(resolution)) {
      this.searchRequest.resolution = supported[0] ?? '1K';
    }
  }

  /**
   * The three inputs below mirror what searchTerm sends in the current mode;
   * an input that is attached but not sent (a reference left over from another
   * mode) does not count.
   */
  get hasReferenceInputs(): boolean {
    return (
      this.currentMode === 'Ingredients to Video' &&
      (this.referenceImages.length > 0 ||
        !!this.referenceVideo ||
        !!this.referenceAudio)
    );
  }

  /**
   * Whether this is an Edit with Omni request: the parent item is sent only
   * while its picked take is still the reference video in Ingredients to
   * Video and nothing else is attached. The backend continues the interaction
   * only then (a continuation sends just the parent video and the prompt),
   * and counts the parent as a source video, since the edit sends it back.
   */
  get hasParentItem(): boolean {
    return (
      this.currentMode === 'Ingredients to Video' &&
      this.parentMediaItemId !== null &&
      this.referenceIsParent() &&
      this.referenceImages.length === 0 &&
      !this.referenceAudio
    );
  }

  /**
   * Tells the user whether the parent item is being edited. Reference images
   * and audio stay attached; they keep the edit from continuing until the user
   * removes them.
   */
  private notifyEditState(): void {
    this._snackBar.open(
      this.hasParentItem
        ? 'Multi-turn conversational mode activated. Modifying current video!'
        : 'Edit with Omni only continues the video with no other reference images or audio. Remove them to modify the current video.',
      'OK',
      {duration: 5000},
    );
  }

  private referenceIsParent(): boolean {
    return (
      this.referenceVideo?.type === 'media_item' &&
      this.referenceVideo.id === this.parentMediaItemId &&
      (this.referenceVideo.index ?? 0) === this.parentMediaIndex
    );
  }

  private clearParentItem(): void {
    this.parentMediaItemId = null;
    this.parentMediaIndex = 0;
    this.forgetParentDuration();
  }

  private forgetParentDuration(): void {
    this.parentDurationSeconds = null;
    this.parentDurationLookup?.unsubscribe();
    this.parentDurationLookup = null;
  }

  /**
   * The duration an Edit with Omni request must take: Vertex refuses an edit
   * that differs in length from the video it edits. Null (no lock) unless the
   * parent's duration is known and the selected model offers it.
   */
  get editDuration(): number | null {
    if (!this.hasParentItem || this.parentDurationSeconds === null) {
      return null;
    }
    const offered = durationsFor(this.currentModelConfig());
    return offered.includes(this.parentDurationSeconds)
      ? this.parentDurationSeconds
      : null;
  }

  /**
   * Reads the parent item's duration unless it is already known. The feed and
   * the detail page navigate here without it. A failure, or an item with no
   * duration, leaves the edit unlocked: the backend takes the parent's
   * duration either way. Ending the edit or moving to another item cancels
   * the read (forgetParentDuration), so a late answer never applies.
   */
  private lookUpParentDuration(): void {
    const parentId = this.parentMediaItemId;
    if (parentId === null || this.parentDurationSeconds !== null) return;
    this.parentDurationLookup?.unsubscribe();
    this.parentDurationLookup = this.service
      .getVeoMediaItem(parentId)
      .subscribe({
        next: item => {
          this.setParentDuration(item.durationSeconds);
          this.saveState();
        },
        error: () => {},
      });
  }

  private setParentDuration(seconds: number | null | undefined): void {
    const whole = Math.round(seconds ?? 0);
    this.parentDurationSeconds = whole >= 1 ? whole : null;
  }

  get hasSourceVideoInput(): boolean {
    return (
      this.hasParentItem ||
      this.currentMode === 'Extend Video' ||
      (this.currentMode === 'Frames to Video' && this._input1IsVideo)
    );
  }

  get hasEndFrameInput(): boolean {
    return (
      this.currentMode === 'Frames to Video' &&
      (this.endImageAssetId !== null || !!this.sourceMediaItems[1])
    );
  }

  /**
   * Moves a duration the API would reject for this request to the longest one
   * the model takes. Two things shorten the list: Omni 1.2 allows 15s only for
   * plain text or a start frame, so a 15s pick drops to 10s once a reference,
   * an end frame or a source video is added; and a switch to a model with a
   * shorter list (Edit with Omni, a remix, the picker) leaves the old pick
   * behind. Runs from saveState (every attach, clear, mode and model change),
   * from restoreState so a restored pick is what the chip shows, and again
   * when the request is built, for paths that set the model directly.
   */
  private applyDurationLimit(): void {
    const config = this.currentModelConfig();
    if (!config) return;
    // An edit is as long as the video it edits, whatever the limits say.
    const locked = this.editDuration;
    if (locked !== null) {
      this.searchRequest.durationSeconds = locked;
      return;
    }
    const allowed = durationsFor(config, {
      hasReferences: this.hasReferenceInputs,
      hasSourceVideo: this.hasSourceVideoInput,
      hasEndFrame: this.hasEndFrameInput,
    });
    const longest = allowed.at(-1);
    if (longest && !allowed.includes(this.searchRequest.durationSeconds)) {
      this.searchRequest.durationSeconds = longest;
    }
  }

  /**
   * The attached Ingredients to Video input that `model` cannot take, or null
   * if it can take them all.
   */
  private unsupportedInput(
    model: GenerationModelConfig | undefined,
  ): string | null {
    const capabilities = model?.capabilities;
    if (!capabilities) return null;
    if (
      (this.referenceVideo || this.referenceAudio) &&
      !capabilities.supportsReferenceMedia
    ) {
      return 'a reference video or audio';
    }
    if (this.referenceAudio && !capabilities.supportsAudioReference) {
      return 'a reference audio';
    }
    if (
      this.referenceImages.length > 0 &&
      (!capabilities.supportedModes?.includes('Ingredients to Video') ||
        this.referenceImages.length > capabilities.maxReferenceImages)
    ) {
      return this.referenceImages.length === 1
        ? 'a reference image'
        : `${this.referenceImages.length} reference images`;
    }
    return null;
  }

  /**
   * Why the current model cannot run with the attached inputs. The backend
   * would drop or reject them, so generation is blocked until the user
   * removes them or picks another model.
   */
  get inputsBlockedNotice(): string | null {
    if (this.currentMode !== 'Ingredients to Video') return null;
    const model = this.currentModelConfig();
    const input = this.unsupportedInput(model);
    return input && model
      ? `${model.viewValue} can't use ${input}. Remove it, or pick a model that accepts it.`
      : null;
  }

  /** What the prompt box shows by the model picker, if anything. */
  get modelNotice(): {text: string; blocking: boolean} | null {
    const blocked = this.inputsBlockedNotice;
    if (blocked) return {text: blocked, blocking: true};
    return this.modelSwitchNotice
      ? {text: this.modelSwitchNotice, blocking: false}
      : null;
  }

  /**
   * Keeps the chosen model when it can take the attached inputs. Otherwise
   * switches to the first model that can, and says so by the model picker.
   */
  private ensureModelTakesInputs(): void {
    const current = this.currentModelConfig();
    const input = this.unsupportedInput(current);
    if (!current || !input) return;
    const fallback = this.generationModels.find(m => !this.unsupportedInput(m));
    // With no model to fall back to, the submit check blocks instead.
    if (!fallback) return;
    this.selectModel(fallback);
    this.modelSwitchNotice =
      `Switched from ${current.viewValue} to ${fallback.viewValue}, which ` +
      `accepts ${input}.` +
      (fallback.capabilities.supportedResolutions.length
        ? ''
        : ' It renders at 720p.');
  }

  selectComposition(composition: string): void {
    this.searchRequest.composition === composition
      ? (this.searchRequest.composition = null)
      : (this.searchRequest.composition = composition);
    this.saveState();
  }

  toggleAudio(): void {
    if (!this.isAudioGenerationDisabled) {
      this.searchRequest.generateAudio = !this.searchRequest.generateAudio;
      this.saveState();
    }
  }

  addNegativePhrase(event: MatChipInputEvent): void {
    const value = (event.value || '').trim();
    if (value) this.negativePhrases.push(value);
    this.searchRequest.negativePrompt = this.negativePhrases.join(', ');

    // Clear the input value
    event.chipInput!.clear();
    this.saveState();
  }

  removeNegativePhrase(phrase: string): void {
    const index = this.negativePhrases.indexOf(phrase);
    if (index >= 0) this.negativePhrases.splice(index, 1);
    this.searchRequest.negativePrompt = this.negativePhrases.join(', ');
    this.saveState();
  }
  onPromptChanged(prompt: string) {
    this.searchRequest.prompt = prompt;
    this.service.videoPrompt = prompt;
    this.saveState();
  }

  onModeChanged(mode: string) {
    console.log('Mode changed to:', mode);
    if (this.currentMode === mode) {
      return;
    }

    // If we are switching FROM Concatenate TO Extend, we should keep the first video
    // but clear the second one (as Extend only takes one video input).
    if (this.currentMode === 'Concatenate Video' && mode === 'Extend Video') {
      if (this.image2Preview) {
        this.clearVideo(2);
      }
    }
    // If we are switching FROM Extend TO Concatenate, we keep the first video (if any).
    // No need to clear anything.

    // If we are entering Extend or Concatenate mode, ensure we only keep video inputs.
    if (mode === 'Extend Video' || mode === 'Concatenate Video') {
      if (this.image1Preview && !this._input1IsVideo) {
        this.clearInput(1);
      }
      if (this.image2Preview && !this._input2IsVideo) {
        this.clearInput(2);
      }
    }

    // If we are entering Frames to Video mode, ensure we only keep image inputs.
    // Reset the slots directly: clearInput would move a video from slot 2
    // into slot 1 and run updateModeAndNotify, which switches to Extend Video
    // and clears the prompt before this mode is set.
    if (mode === 'Frames to Video') {
      if (this.image1Preview && this._input1IsVideo) {
        this.resetSlot(1);
      }
      if (this.image2Preview && this._input2IsVideo) {
        this.resetSlot(2);
      }
    }

    this.currentMode = mode;
    // The edit ends with the mode it was made in.
    if (mode !== 'Ingredients to Video') {
      this.clearParentItem();
    }

    if (mode === 'Extend Video') {
      this.isExtensionMode = true;
      this.isConcatenateMode = false;
      this._showModeNotification('extend');
    } else if (mode === 'Concatenate Video') {
      this.isConcatenateMode = true;
      this.isExtensionMode = false;
      this._showModeNotification('concatenate');
    } else {
      this.isExtensionMode = false;
      this.isConcatenateMode = false;
    }

    this.saveState();
  }

  onClearReferenceImage(data: {index: number; event: Event}) {
    this.clearReferenceImage(data.index, data.event as MouseEvent);
  }

  searchTerm() {
    if (this.uploads.any) {
      handleInfoSnackbar(
        this._snackBar,
        'Wait for the upload to finish, then generate.',
      );
      return;
    }
    const activeWorkspaceId = this.workspaceStateService.getActiveWorkspaceId();
    if (!activeWorkspaceId) {
      handleErrorSnackbar(
        this._snackBar,
        {message: 'Please select a workspace first.'},
        'Workspace',
      );
      return;
    }
    this.searchRequest.workspaceId = activeWorkspaceId;

    if (this.isConcatenateMode) {
      if (!activeWorkspaceId) {
        handleErrorSnackbar(
          this._snackBar,
          {message: 'Workspace ID is missing'},
          'Concatenate videos',
        );
        return;
      }
      const inputs: ConcatenationInput[] = [];

      // Input 1
      if (this.sourceMediaItems[0]) {
        inputs.push({
          id: this.sourceMediaItems[0].mediaItemId,
          type: 'media_item',
        });
      } else if (this.startImageAssetId !== null) {
        inputs.push({id: this.startImageAssetId, type: 'source_asset'});
      }

      // Input 2
      if (this.sourceMediaItems[1]) {
        inputs.push({
          id: this.sourceMediaItems[1].mediaItemId,
          type: 'media_item',
        });
      } else if (this.endImageAssetId !== null) {
        inputs.push({id: this.endImageAssetId, type: 'source_asset'});
      }

      if (inputs.length < 2) {
        this._snackBar.open(
          'Please select at least two videos to concatenate.',
          'OK',
          {duration: 5000},
        );
        return;
      }

      const name = 'Concatenated Video';

      this.isLoading = true;
      this.service
        .concatenateVideos({
          workspaceId: activeWorkspaceId,
          name,
          inputs,
          aspectRatio: this.searchRequest.aspectRatio,
        })
        .pipe(finalize(() => (this.isLoading = false)))
        .subscribe({
          error: err =>
            handleErrorSnackbar(this._snackBar, err, 'Concatenate videos'),
        });
      return;
    }
    if (!this.searchRequest.prompt && !this.isExtensionMode) {
      handleInfoSnackbar(
        this._snackBar,
        'Please enter a prompt to generate a video.',
      );
      return;
    }

    const blocked = this.inputsBlockedNotice;
    if (blocked) {
      handleInfoSnackbar(this._snackBar, blocked);
      return;
    }

    const hasSourceAssets = this.startImageAssetId || this.endImageAssetId;
    const hasSourceMediaItems = this.sourceMediaItems.some(i => !!i);
    const isVeo3 = [
      'veo-3.0-fast-generate-001',
      'veo-3.0-generate-001',
    ].includes(this.searchRequest.generationModel);

    if (
      (hasSourceAssets || hasSourceMediaItems) &&
      isVeo3 &&
      !this.isExtensionMode &&
      !this.isConcatenateMode
    ) {
      const omniModel = this.generationModels.find(
        m => m.value === 'gemini-omni-1.1-flash-preview',
      );
      if (omniModel) {
        this.selectModel(omniModel);
        handleSuccessSnackbar(
          this._snackBar,
          "Veo 3 doesn't support images as input, so we've switched to Gemini Omni for you.",
        );
        return;
      } else {
        const veo31Model = this.generationModels.find(
          m => m.value === 'veo-3.1-generate-001',
        );
        if (veo31Model) {
          this.selectModel(veo31Model);
          handleSuccessSnackbar(
            this._snackBar,
            "Veo 3.0 doesn't support images as input, so we've switched to Veo 3.1 for you.",
          );
          return;
        }
      }
    }

    this.isLoading = true;
    this.videoDocuments = null;

    const validSourceMediaItems = this.sourceMediaItems.filter(
      (i): i is SourceMediaItemLink => !!i,
    );

    // --- Build the two separate R2V reference payloads ---
    const referenceImagesPayload: {
      assetId: number;
      referenceType: 'ASSET' | 'STYLE';
    }[] = [];
    const sourceMediaItemsForReference: SourceMediaItemLink[] = [];

    for (const refImage of this.referenceImages) {
      if (refImage.sourceAssetId) {
        referenceImagesPayload.push({
          assetId: refImage.sourceAssetId,
          referenceType: this.referenceImagesType, // Use the global type
        });
      } else if (refImage.sourceMediaItem) {
        sourceMediaItemsForReference.push({
          ...refImage.sourceMediaItem,
          // Use the global type to determine the role
          role:
            this.referenceImagesType === 'STYLE'
              ? 'image_reference_style'
              : 'image_reference_asset',
        });
      }
    }

    // Some paths (remix, templates) set the model directly, so clamp here too.
    this.applyOutputsLimit();
    this.applyResolutionLimit();
    this.applyDurationLimit();
    const payload: VeoRequest = {
      ...this.searchRequest,
      startImageAssetId:
        this.currentMode === 'Frames to Video' &&
        !this._input1IsVideo &&
        this.startImageAssetId !== null
          ? {id: this.startImageAssetId, type: 'source_asset'}
          : undefined,
      sourceVideoAssetId:
        ((this.currentMode === 'Frames to Video' && this._input1IsVideo) ||
          this.currentMode === 'Extend Video') &&
        this.startImageAssetId !== null
          ? {id: this.startImageAssetId, type: 'source_asset'}
          : undefined,
      endImageAssetId:
        this.currentMode === 'Frames to Video' && this.endImageAssetId !== null
          ? {id: this.endImageAssetId, type: 'source_asset'}
          : undefined,
      referenceImages:
        this.currentMode === 'Ingredients to Video' &&
        referenceImagesPayload.length > 0
          ? referenceImagesPayload
          : undefined,
      sourceMediaItems:
        this.currentMode === 'Ingredients to Video'
          ? sourceMediaItemsForReference
          : this.currentMode === 'Frames to Video' ||
              this.currentMode === 'Extend Video'
            ? validSourceMediaItems
            : undefined,
      referenceVideo:
        this.currentMode === 'Ingredients to Video' && this.referenceVideo
          ? {
              id: this.referenceVideo.id,
              type: this.referenceVideo.type,
              index: this.referenceVideo.index,
            }
          : undefined,
      referenceAudio:
        this.currentMode === 'Ingredients to Video' && this.referenceAudio
          ? {
              id: this.referenceAudio.id,
              type: this.referenceAudio.type,
              index: this.referenceAudio.index,
            }
          : undefined,
      parentMediaItemId: this.hasParentItem
        ? (this.parentMediaItemId ?? undefined)
        : undefined,
      parentMediaIndex: this.hasParentItem ? this.parentMediaIndex : undefined,
    };

    // TODO: Add notification when video is completed after the pooling
    this.service
      .startVeoGeneration(payload)
      .pipe(finalize(() => (this.isLoading = false)))
      .subscribe({
        next: (initialResponse: MediaItem) => {
          // This logic is now handled by the 'tap' operator in the service,
          // but it's fine to also have it here. The key is the 'error' block.
          console.log('Job started successfully:', initialResponse);
          // The component's main display will be driven by the service's observable
        },
        error: error => {
          // This block will now execute correctly if the POST request fails.
          console.error('Search error:', error);
          handleErrorSnackbar(this._snackBar, error, 'Search');
        },
      });
  }

  rewritePrompt() {
    if (!this.searchRequest.prompt) return;

    this.isLoading = true;
    const promptToSend = this.searchRequest.prompt;
    this.searchRequest.prompt = '';
    this.service
      .rewritePrompt({
        targetType: 'video',
        userPrompt: promptToSend,
      })
      .pipe(finalize(() => (this.isLoading = false)))
      .subscribe({
        next: (response: {prompt: string}) => {
          this.searchRequest.prompt = response.prompt;
          this.saveState();
        },
        error: error => {
          handleErrorSnackbar(this._snackBar, error, 'Rewrite prompt');
        },
      });
  }

  getRandomPrompt() {
    this.isLoading = true;
    this.searchRequest.prompt = '';
    this.service
      .getRandomPrompt({target_type: 'video'})
      .pipe(finalize(() => (this.isLoading = false)))
      .subscribe({
        next: (response: {prompt: string}) => {
          this.searchRequest.prompt = response.prompt;
          this.saveState();
        },
        error: error => {
          handleErrorSnackbar(this._snackBar, error, 'Get random prompt');
        },
      });
  }

  resetAllFilters() {
    this.searchRequest = {
      prompt: '',
      generationModel: 'veo-3.0-generate-001',
      aspectRatio: '16:9',
      numberOfMedia: DEFAULT_OUTPUTS,
      style: null,
      lighting: null,
      colorAndTone: null,
      composition: null,
      negativePrompt: '',
      generateAudio: true,
      durationSeconds: 8,
      useBrandGuidelines: false,
      enhancePrompt: false,
    };
    this.preferredOutputs = DEFAULT_OUTPUTS;
    this.videoStateService.resetState();
  }

  private applyTemplateParameters(): void {
    if (!this.templateParams) {
      return;
    }

    if (this.templateParams.prompt) {
      this.searchRequest.prompt = this.templateParams.prompt;
    }

    if (this.templateParams.numMedia) {
      this.preferredOutputs = this.templateParams.numMedia;
      this.applyOutputsLimit();
    }

    if (this.templateParams.model) {
      const templateModel = this.templateParams.model;
      const modelOption = this.generationModels.find(m =>
        m.value.toLowerCase().includes(templateModel.toLowerCase()),
      );
      if (modelOption) {
        this.searchRequest.generationModel = modelOption.value;
        this.selectedGenerationModel = modelOption.viewValue;
        this.applyOutputsLimit();
      }
    }

    if (this.templateParams.aspectRatio) {
      const templateAspectRatio = this.templateParams.aspectRatio;
      const aspectRatioOption = this.aspectRatioOptions.find(
        r => r.value === templateAspectRatio,
      );
      if (aspectRatioOption) {
        this.searchRequest.aspectRatio = aspectRatioOption.value;
        this.selectedAspectRatio = aspectRatioOption.viewValue;
      }
    }

    if (this.templateParams.durationSeconds)
      this.searchRequest.durationSeconds = this.templateParams.durationSeconds;

    if (this.templateParams.style) {
      this.searchRequest.style = this.templateParams.style;
    }

    if (this.templateParams.lighting) {
      this.searchRequest.lighting = this.templateParams.lighting;
    }

    if (this.templateParams.colorAndTone) {
      this.searchRequest.colorAndTone = this.templateParams.colorAndTone;
    }

    if (this.templateParams.composition) {
      this.searchRequest.composition = this.templateParams.composition;
    }

    if (this.templateParams.negativePrompt) {
      this.negativePhrases = this.templateParams.negativePrompt
        .split(',')
        .map((p: string) => p.trim())
        .filter(Boolean);
      this.searchRequest.negativePrompt = this.negativePhrases.join(', ');
    }

    this.saveState();
  }

  openImageSelector(imageNumber: NumPos): void {
    const dialogRef = this.dialog.open(ImageSelectorComponent, {
      width: '90vw',
      height: '80vh',
      maxWidth: '90vw',
      data: {
        mimeType: this.getMimeTypeForSelector(),
        showFooter: true,
        maxSelection: 1,
      },
      panelClass: 'image-selector-dialog',
    });

    dialogRef
      .afterClosed()
      .subscribe((result: MediaItemSelection | SourceAssetResponseDto) => {
        if (result) {
          this.processInput(result, imageNumber);
          this.updateModeAndNotify();
        }
        // If a new image is selected, clear the other one.
        this.clearOtherImage(imageNumber);
      });
  }

  private processInput(
    result: MediaItemSelection | SourceAssetResponseDto,
    imageNumber: NumPos,
  ) {
    // 1. Determine if the new input is a video
    const isVideo =
      'gcsUri' in result
        ? result.mimeType?.startsWith('video/')
        : (result as MediaItemSelection).mediaItem.mimeType?.startsWith(
            'video/',
          );

    if (isVideo) {
      // If we are in Extend Video mode, we don't need to force a switch if the model supports it.
      // Veo 3.1 supports video extension.
      const isVeo30 = [
        'veo-3.0-fast-generate-001',
        'veo-3.0-generate-001',
      ].includes(this.searchRequest.generationModel);

      if (isVeo30) {
        const omniModel = this.generationModels.find(
          m => m.value === 'gemini-omni-1.1-flash-preview',
        );
        if (omniModel) {
          this.selectModel(omniModel);
          handleSuccessSnackbar(
            this._snackBar,
            "Veo 3.0 doesn't support video as input, so we've switched to Gemini Omni for you.",
          );
        } else {
          const veo31Model = this.generationModels.find(
            m => m.value === 'veo-3.1-generate-001',
          );
          if (veo31Model) {
            this.selectModel(veo31Model);
            handleSuccessSnackbar(
              this._snackBar,
              "Veo 3.0 doesn't support video as input, so we've switched to Veo 3.1 for you.",
            );
          }
        }
      }
    }
    this.clearSourceMediaItem(imageNumber);
    this.clearImageAssetId(imageNumber);

    if (imageNumber === 1) {
      this._input1IsVideo = !!isVideo;
      this.image1Preview = this.getPreviewUrl(result);
      this.setInputSource(1, result, 'video_extension_source');
    } else {
      // imageNumber === 2
      this._input2IsVideo = !!isVideo;
      this.image2Preview = this.getPreviewUrl(result);
      this.setInputSource(2, result, 'end_frame');
    }
  }

  private getPreviewUrl(
    result: MediaItemSelection | SourceAssetResponseDto,
  ): string | null {
    if ('gcsUri' in result) {
      return result.presignedThumbnailUrl || result.presignedUrl;
    }
    const selection = result as MediaItemSelection;
    const isVideo = selection.mediaItem.mimeType?.startsWith('video/');
    const urlArray = isVideo
      ? selection.mediaItem.presignedThumbnailUrls
      : selection.mediaItem.presignedUrls;
    return urlArray?.[selection.selectedIndex] || null;
  }

  private setInputSource(
    imageNumber: NumPos,
    result: MediaItemSelection | SourceAssetResponseDto,
    role: string,
  ) {
    const index = imageNumber - 1;

    if ('gcsUri' in result) {
      const targetAssetId =
        imageNumber === 1 ? 'startImageAssetId' : 'endImageAssetId';
      this[targetAssetId] = result.id;
    } else {
      const selection = result as MediaItemSelection;
      const isVideo = selection.mediaItem.mimeType?.startsWith('video/');
      // Determine role based on whether it's a video for extend/concat or just a frame
      const finalRole = isVideo
        ? role
        : imageNumber === 1
          ? 'start_frame'
          : 'end_frame';
      this.sourceMediaItems[index] = {
        mediaItemId: selection.mediaItem.id,
        mediaIndex: selection.selectedIndex,
        role: finalRole,
      };
    }
  }

  // This method is called by both click and drop events
  handleFileUpload(file: File, imageNumber: NumPos): void {
    if (file.type.startsWith('image/')) {
      // If it's an image, upload directly
      this.uploadImageDirectly(file, imageNumber);
    } else if (file.type.startsWith('video/')) {
      // If it's a video, upload directly
      this.uploadVideoDirectly(file, imageNumber);
    } else {
      handleErrorSnackbar(
        this._snackBar,
        {message: 'Unsupported file type.'},
        'File Upload',
      );
    }
  }

  uploadImageDirectly(file: File, imageNumber: NumPos) {
    this.isLoading = true;
    this.uploads
      .track(
        this.sourceAssetService.uploadAsset(file, {
          assetType: AssetTypeEnum.GENERIC_IMAGE,
        }),
      )
      .pipe(finalize(() => (this.isLoading = false)))
      .subscribe({
        next: (asset: SourceAssetResponseDto) => {
          this.processInput(asset, imageNumber);
          this.updateModeAndNotify();
          this.clearOtherImage(imageNumber);
        },
        error: (error: any) => {
          handleErrorSnackbar(this._snackBar, error, 'File upload');
        },
      });
  }

  openCropperDialog(file: File, imageNumber: NumPos) {
    ImageCropperDialogComponent.open(this.dialog, {imageFile: file}).subscribe(
      result => {
        if (result && result.id) {
          this.processInput(result, imageNumber);
          this.updateModeAndNotify();
          this.clearOtherImage(imageNumber);
        }
      },
    );
  }

  onEditPromptImage(data: {num: NumPos}) {
    const previewUrl = data.num === 1 ? this.image1Preview : this.image2Preview;
    if (!previewUrl) return;

    ImageCropperDialogComponent.open(this.dialog, {
      imageUrl: previewUrl,
    }).subscribe(result => {
      if (result && result.id) {
        this.processInput(result, data.num);
        this.updateModeAndNotify();
      }
    });
  }

  onEditPromptReferenceImage(data: {index: number; ref: ReferenceImage}) {
    ImageCropperDialogComponent.openEditPromptReferenceImage(
      this.dialog,
      data,
      this.referenceImages,
      () => this.saveState(),
    );
  }

  uploadVideoDirectly(file: File, imageNumber: NumPos) {
    this.isLoading = true;
    // No aspectRatio is sent for videos, so we don't pass the second argument
    this.uploads
      .track(this.sourceAssetService.uploadAsset(file))
      .pipe(finalize(() => (this.isLoading = false)))
      .subscribe({
        next: (asset: SourceAssetResponseDto) => {
          this.processInput(asset, imageNumber);
          this.updateModeAndNotify();
          this.clearOtherImage(imageNumber);
        },
        error: (error: any) => {
          handleErrorSnackbar(this._snackBar, error, 'File upload');
        },
      });
  }

  /** A file dropped or pasted onto a start/end slot of the prompt box. */
  onSlotFileAdded({num, file}: {num: NumPos; file: File}) {
    this.handleFileUpload(file, num);
  }

  clearInput(imageNumber: NumPos) {
    if (imageNumber === 1) {
      this.startImageAssetId = null;
      this.image1Preview = null;
      this._input1IsVideo = false;
      this.clearSourceMediaItem(1);

      // If the second input was a video, move it to the first slot.
      if (this._input2IsVideo) {
        this.image1Preview = this.image2Preview;
        this.sourceMediaItems[0] = this.sourceMediaItems[1];
        this.startImageAssetId = this.endImageAssetId;
        this._input1IsVideo = true;
        this.clearInput(2); // Clear the second slot now that it's moved
        return; // updateModeAndNotify will be called by the recursive clearInput
      }
    } else {
      this.endImageAssetId = null;
      this.image2Preview = null;
      this._input2IsVideo = false;
      this.clearSourceMediaItem(2);
    }

    this.updateModeAndNotify();
  }

  /** Empties one slot, with none of clearInput's moving or mode switching. */
  private resetSlot(imageNumber: NumPos) {
    if (imageNumber === 1) {
      this.startImageAssetId = null;
      this.image1Preview = null;
      this._input1IsVideo = false;
    } else {
      this.endImageAssetId = null;
      this.image2Preview = null;
      this._input2IsVideo = false;
    }
    this.clearSourceMediaItem(imageNumber);
  }

  clearVideo(imageNumber: NumPos) {
    this.clearInput(imageNumber);
  }

  onClearImage(data: {num: NumPos; event: Event}) {
    data.event.stopPropagation();
    this.clearInput(data.num);
  }

  private clearImageAssetId(imageNumber: NumPos) {
    const targetAssetId =
      imageNumber === 1 ? 'startImageAssetId' : 'endImageAssetId';
    this[targetAssetId] = null;
    this.clearSourceMediaItem(imageNumber); // Clear the corresponding media item slot
  }

  private clearSourceMediaItem(imageNumber: NumPos) {
    // Set the specific index to null to clear the slot for that image.
    if (this.sourceMediaItems.length >= imageNumber) {
      this.sourceMediaItems[imageNumber - 1] = null;
    }
  }

  private clearOtherImage(imageNumberJustSet: NumPos) {
    const isVeo3 = [
      'veo-3.0-fast-generate-001',
      'veo-3.0-generate-001',
    ].includes(this.searchRequest.generationModel);

    const image1Set = !!this.startImageAssetId || !!this.sourceMediaItems[0];
    const image2Set = !!this.endImageAssetId || !!this.sourceMediaItems[1];
    const totalImages = (image1Set ? 1 : 0) + (image2Set ? 1 : 0);

    if (
      isVeo3 &&
      !this.isConcatenateMode &&
      !this.isExtensionMode &&
      totalImages === 2
    ) {
      const imageToClear = imageNumberJustSet === 1 ? 2 : 1;
      if (imageToClear === 1) {
        this.startImageAssetId = null;
        this.image1Preview = null;
        this.sourceMediaItems[0] = null;
      } else {
        // Clearing image 2
        this.endImageAssetId = null;
        this.image2Preview = null;
        this.sourceMediaItems[1] = null;
      }

      handleSuccessSnackbar(
        this._snackBar,
        "Veo 3 doesn't support 2 images as input, so we've cleared the other one for you.",
      );
    }
  }

  private resetInputs() {
    this.sourceMediaItems = [null, null];
    this.image1Preview = null;
    this.image2Preview = null;
    this.startImageAssetId = null;
    this.endImageAssetId = null;
    this.isExtensionMode = false;
    this.isConcatenateMode = false;
    this.clearParentItem();
    // Note: active video jobs are intentionally NOT cleared here. Resetting the
    // inputs (e.g. for a remix/extend flow) must not wipe other in-flight or
    // finished generations the user still wants to see.
  }

  /** Switches mode to match the slots, then saves so the duration follows. */
  private updateModeAndNotify() {
    this.switchModeToMatchInputs();
    this.saveState();
  }

  private switchModeToMatchInputs() {
    if (this._input1IsVideo && this._input2IsVideo) {
      if (this.currentMode !== 'Concatenate Video') {
        this.currentMode = 'Concatenate Video';
        this.selectedMode.set('Concatenate Video');
        this.isConcatenateMode = true;
        this.isExtensionMode = false;
        this.searchRequest.prompt = '';
        this._showModeNotification('concatenate');
      }
    } else if (this._input1IsVideo || this._input2IsVideo) {
      // If we are already in Concatenate Video mode, don't switch to Extend just because we have 1 video.
      // We assume the user is building up to 2 videos.
      if (this.currentMode === 'Concatenate Video') {
        return;
      }

      if (this.currentMode !== 'Extend Video') {
        this.currentMode = 'Extend Video';
        this.selectedMode.set('Extend Video');
        this.isExtensionMode = true;
        this.isConcatenateMode = false;
        this.searchRequest.prompt = '';
        this._showModeNotification('extend');
      }
    } else {
      this.isExtensionMode = false;
      this.isConcatenateMode = false;
    }
  }

  private _showModeNotification(mode: 'extend' | 'concatenate') {
    let message = '';
    if (mode === 'extend') {
      message =
        'Extend Mode: You can now write a prompt to add a new segment to this video.';
    } else if (mode === 'concatenate') {
      message =
        'Concatenate Mode: The prompt is disabled. Click "Concatenate" to join the videos.';
    }

    handleInfoSnackbar(this._snackBar, message);
  }

  private getMimeTypeForSelector():
    | 'image/*'
    | 'image/png'
    | 'video/mp4'
    | null {
    if (
      this.isConcatenateMode ||
      this.isExtensionMode ||
      this.currentMode === 'Extend Video' ||
      this.currentMode === 'Concatenate Video'
    ) {
      return 'video/mp4';
    }

    if (this.currentMode === 'Frames to Video') {
      return 'image/*';
    }

    const anyInputIsPresent = !!this.image1Preview || !!this.image2Preview;
    const anyInputIsVideo = this._input1IsVideo || this._input2IsVideo;

    if (!anyInputIsPresent) {
      return null;
    }

    // If any slot has something, restrict to that type's mimeType.
    return anyInputIsVideo ? 'video/mp4' : 'image/*';
  }

  /** What the prompt box's start/end slots accept from a drop or paste. */
  get slotAcceptTypes(): string {
    return this.getMimeTypeForSelector() ?? 'image/*,video/*';
  }

  private applyRemixState(remixState: {
    prompt?: string;
    startImageAssetId?: number;
    endImageAssetId?: number;
    startImagePreviewUrl?: string;
    endImagePreviewUrl?: string;
    sourceMediaItems?: SourceMediaItemLink[];
    startConcatenation?: boolean;
    aspectRatio?: string;
    generationModel?: string;
    isOmniMode?: boolean;
    parentMediaItemId?: number;
    parentMediaIndex?: number;
    referenceVideo?: {
      id: number;
      type: 'source_asset' | 'media_item';
      previewUrl?: string;
      index?: number;
      name?: string;
    };
    referenceAudio?: {
      id: number;
      type: 'source_asset' | 'media_item';
      name: string;
      index?: number;
    };
  }): void {
    this.resetInputs();
    if (remixState.prompt) this.searchRequest.prompt = remixState.prompt;
    if (remixState.startImageAssetId) {
      this.startImageAssetId = remixState.startImageAssetId;
      this.sourceMediaItems[0] = null;
      // Only Frames to Video sends asset frames with the request.
      this.currentMode = 'Frames to Video';
    }
    if (remixState.endImageAssetId) {
      this.endImageAssetId = remixState.endImageAssetId;
      this.sourceMediaItems[1] = null;
      this.currentMode = 'Frames to Video';
    }
    if (remixState.startImagePreviewUrl)
      this.image1Preview = remixState.startImagePreviewUrl;
    if (remixState.endImagePreviewUrl)
      this.image2Preview = remixState.endImagePreviewUrl;

    if (remixState.sourceMediaItems?.length) {
      remixState.sourceMediaItems.forEach(item => {
        if (item.role === 'start_frame') {
          this.sourceMediaItems[0] = item;
          this.startImageAssetId = null;
          this.image1Preview = remixState.startImagePreviewUrl || null;
          // Switch to Ingredients to Video mode if we have start or end frames
          this.currentMode = 'Frames to Video';
          this.saveState();
        } else if (item.role === 'end_frame') {
          this.sourceMediaItems[1] = item;
          this.endImageAssetId = null;
          this.image2Preview = remixState.endImagePreviewUrl || null;
          // Switch to Ingredients to Video mode if we have start or end frames
          this.currentMode = 'Frames to Video';
          this.saveState();
        } else if (item.role === 'video_extension_source') {
          // This is the case for extending a video
          this.sourceMediaItems[0] = item;
          this._input1IsVideo = true;
          this.startImageAssetId = null;
          this.image1Preview = remixState.startImagePreviewUrl || null;
          this.isExtensionMode = true;
          this.searchRequest.prompt = ''; // Clear prompt for extension
        } else if (item.role === 'concatenation_source') {
          this.sourceMediaItems[0] = {...item, role: 'video_source'};
          this.image1Preview = remixState.startImagePreviewUrl || null;
          this._input1IsVideo = true;
          this.isConcatenateMode = true;
          this.searchRequest.prompt = '';
        }
      });
    }

    if (remixState.startConcatenation) {
      this.isConcatenateMode = true;
    }

    if (remixState.isOmniMode) {
      this.currentMode = 'Ingredients to Video';
      if (remixState.parentMediaItemId !== undefined) {
        this.parentMediaItemId = remixState.parentMediaItemId;
        this.parentMediaIndex = remixState.parentMediaIndex ?? 0;
        this.forgetParentDuration();
      }
    }

    if (remixState.referenceVideo) {
      this.referenceVideo = {
        id: remixState.referenceVideo.id,
        type: remixState.referenceVideo.type,
        previewUrl: remixState.referenceVideo.previewUrl || '',
        index: remixState.referenceVideo.index,
      };
    }

    if (remixState.referenceAudio) {
      this.referenceAudio = {
        id: remixState.referenceAudio.id,
        type: remixState.referenceAudio.type,
        name: remixState.referenceAudio.name,
        index: remixState.referenceAudio.index,
      };
    }

    if (remixState.aspectRatio) {
      const aspectRatioOption = this.aspectRatioOptions.find(
        r => r.value === remixState.aspectRatio,
      );
      if (aspectRatioOption) {
        this.searchRequest.aspectRatio = aspectRatioOption.value;
        this.selectedAspectRatio = aspectRatioOption.viewValue;
      }
    }

    if (remixState.generationModel) {
      const modelVal = remixState.generationModel;
      // Try either exact value match or prefix/partial match (like gemini-omni)
      const modelOption = this.generationModels.find(
        m => m.value === modelVal || m.value.startsWith(modelVal),
      );
      if (modelOption) this.selectModel(modelOption);
    }

    this.lookUpParentDuration();

    // References restored from before keep this edit from continuing.
    if (
      remixState.isOmniMode &&
      this.parentMediaItemId !== null &&
      this.referenceIsParent() &&
      !this.hasParentItem
    ) {
      this.notifyEditState();
    }
  }

  handleEditWithOmni(event: {mediaItem: MediaItem; selectedIndex: number}) {
    this.parentMediaItemId = event.mediaItem.id;
    this.parentMediaIndex = event.selectedIndex;
    this.forgetParentDuration();
    this.setParentDuration(event.mediaItem.durationSeconds);
    this.currentMode = 'Ingredients to Video';
    this.selectedMode.set('Ingredients to Video');

    // The item's own model, so the backend can continue its interaction.
    const itemModel = editWithOmniModel(event.mediaItem.model);
    const omniModel =
      this.generationModels.find(m => m.value === itemModel) ??
      this.generationModels.find(
        m => m.value === 'gemini-omni-1.1-flash-preview',
      );
    if (omniModel) {
      this.selectModel(omniModel);
    }

    this.referenceVideo = {
      id: event.mediaItem.id,
      type: 'media_item',
      previewUrl:
        event.mediaItem.presignedThumbnailUrls?.[event.selectedIndex] || '',
      index: event.selectedIndex,
    };

    this.saveState();
    this.lookUpParentDuration();

    this.notifyEditState();
  }

  handleExtendWithAi(event: {mediaItem: MediaItem; selectedIndex: number}) {
    const remixState = {
      sourceMediaItems: [
        {
          mediaItemId: event.mediaItem.id,
          mediaIndex: event.selectedIndex,
          role: 'video_extension_source',
        },
      ],
      startImagePreviewUrl:
        event.mediaItem.presignedThumbnailUrls?.[event.selectedIndex],
    };
    this.applyRemixState(remixState);
  }

  handleConcatenate(event: {mediaItem: MediaItem; selectedIndex: number}) {
    const remixState = {
      sourceMediaItems: [
        {
          mediaItemId: event.mediaItem.id,
          mediaIndex: event.selectedIndex,
          role: 'concatenation_source',
        },
      ],
      startImagePreviewUrl:
        event.mediaItem.presignedThumbnailUrls?.[event.selectedIndex],
      startConcatenation: true,
    };
    this.applyRemixState(remixState);
    // Use a timeout to ensure the view is stable before opening a dialog.
    setTimeout(() => {
      this.openImageSelector(2);
    }, 1500);
  }

  openVideoSelectorForReference(): void {
    const dialogRef = this.dialog.open(ImageSelectorComponent, {
      width: '90vw',
      height: '80vh',
      maxWidth: '90vw',
      data: {
        mimeType: 'video/*',
        multiSelect: false,
      },
      panelClass: 'image-selector-dialog',
    });

    dialogRef.afterClosed().subscribe((result: any) => {
      if (!result) return;

      const res = Array.isArray(result) ? result[0] : result;
      if ('gcsUri' in res) {
        this.referenceVideo = {
          id: res.id,
          type: 'source_asset',
          previewUrl: res.presignedThumbnailUrl || res.presignedUrl || '',
          index: 0,
        };
      } else {
        const thumbnail =
          res.mediaItem.presignedThumbnailUrls?.[res.selectedIndex];
        const previewUrl =
          thumbnail || res.mediaItem.presignedUrls?.[res.selectedIndex];
        if (previewUrl) {
          this.referenceVideo = {
            id: res.mediaItem.id,
            type: 'media_item',
            previewUrl: previewUrl,
            index: res.selectedIndex,
          };
        }
      }
      // Another reference ends the edit of the parent.
      if (!this.referenceIsParent()) this.clearParentItem();
      this.ensureModelTakesInputs();
      this.saveState();
    });
  }

  clearReferenceVideo(event: Event): void {
    event.stopPropagation();
    this.referenceVideo = null;
    this.clearParentItem();
    this.saveState();
  }

  openAudioSelectorForReference(): void {
    const dialogRef = this.dialog.open(ImageSelectorComponent, {
      width: '90vw',
      height: '80vh',
      maxWidth: '90vw',
      data: {
        mimeType: 'audio/*',
        multiSelect: false,
      },
      panelClass: 'image-selector-dialog',
    });

    dialogRef.afterClosed().subscribe((result: any) => {
      if (!result) return;

      const res = Array.isArray(result) ? result[0] : result;
      if ('gcsUri' in res) {
        this.referenceAudio = {
          id: res.id,
          type: 'source_asset',
          name: res.name || 'Audio Reference',
          index: 0,
        };
      } else {
        this.referenceAudio = {
          id: res.mediaItem.id,
          type: 'media_item',
          name: res.mediaItem.title || 'Audio Reference',
          index: res.selectedIndex,
        };
      }
      this.ensureModelTakesInputs();
      this.saveState();
    });
  }

  clearReferenceAudio(event: Event): void {
    event.stopPropagation();
    this.referenceAudio = null;
    this.saveState();
  }

  openImageSelectorForReference(): void {
    const config = MODEL_CONFIGS.find(
      cfg => cfg.value === this.searchRequest.generationModel,
    );
    const maxReferenceImages = config?.capabilities.maxReferenceImages ?? 3;
    const remainingSlots = maxReferenceImages - this.referenceImages.length;

    if (remainingSlots <= 0) return;

    const dialogRef = this.dialog.open(ImageSelectorComponent, {
      width: '90vw',
      height: '80vh',
      maxWidth: '90vw',
      data: {
        mimeType: 'image/*', // Only allow images for references
        multiSelect: true,
        maxSelection: remainingSlots,
      },
      panelClass: 'image-selector-dialog',
    });

    dialogRef.afterClosed().subscribe((result: any) => {
      if (!result) return;

      const results = Array.isArray(result) ? result : [result];

      results.forEach(res => {
        if (this.referenceImages.length < maxReferenceImages) {
          if ('gcsUri' in res) {
            this.referenceImages.push({
              sourceAssetId: res.id,
              previewUrl: res.presignedUrl || '',
            });
          } else {
            const previewUrl = res.mediaItem.presignedUrls?.[res.selectedIndex];
            if (previewUrl) {
              this.referenceImages.push({
                previewUrl: previewUrl,
                sourceMediaItem: {
                  mediaItemId: res.mediaItem.id,
                  mediaIndex: res.selectedIndex,
                  role: 'image_reference_asset', // Role is now set dynamically in searchTerm
                },
              });
            }
          }
        }
      });
      this.handleReferenceImageAdded();
      this.saveState();
    });
  }

  /**
   * Reference images dropped or pasted onto the prompt box. They upload
   * straight away; the edit overlay on each thumbnail opens the cropper.
   */
  onReferenceFilesAdded(files: File[]): void {
    uploadReferenceFiles(
      files,
      {
        maxReferences: () =>
          this.currentModelConfig()?.capabilities.maxReferenceImages ?? 3,
        referenceCount: () => this.referenceImages.length,
        takesReferences: () => this.currentMode === 'Ingredients to Video',
        upload: file =>
          this.uploads.track(
            this.sourceAssetService.uploadAsset(file, {
              assetType: AssetTypeEnum.GENERIC_IMAGE,
            }),
          ),
        add: asset => {
          this.referenceImages.push({
            sourceAssetId: asset.id,
            previewUrl: asset.presignedUrl || '',
          });
          this.handleReferenceImageAdded();
          this.saveState();
        },
      },
      this._snackBar,
    );
  }

  private handleReferenceImageAdded(): void {
    if (this.referenceImages.length === 1) {
      // If there's a start/end frame or a video for extension/concatenation, clear them.
      const hadInputs = this.image1Preview || this.image2Preview;
      const snackbarMessage =
        'Start/end frames and extension videos have been cleared to use reference images.';
      if (this.image1Preview || this.image2Preview) {
        this.startImageAssetId = null;
        this.image1Preview = null;
        this._input1IsVideo = false;
        this.sourceMediaItems[0] = null;
        this.endImageAssetId = null;
        this.image2Preview = null;
        this._input2IsVideo = false;
        this.sourceMediaItems[1] = null;
        this.updateModeAndNotify();
        this._snackBar.open(snackbarMessage, 'OK', {duration: 5000});
      }
    }
    this.ensureModelTakesInputs();
  }

  clearReferenceImage(index: number, event: MouseEvent) {
    event.stopPropagation();
    this.referenceImages.splice(index, 1);
    this.saveState();
  }

  private applySourceAssets(sourceAssets: EnrichedSourceAsset[]): void {
    if (!sourceAssets || sourceAssets.length === 0) {
      return;
    }

    this.resetInputs();

    let hasAddedReferenceImage = false;

    for (const asset of sourceAssets) {
      if (asset.role === 'image_reference_asset') {
        if (this.referenceImages.length < 3) {
          this.referenceImages.push({
            sourceAssetId: asset.assetId,
            previewUrl: asset.presignedUrl,
          });
          hasAddedReferenceImage = true;
        }
      } else {
        // Assume other roles like 'input' are for start/end frames.
        // Currently, we only process the first one.
        if (!this.image1Preview) {
          this.processInput(
            // Construct a valid SourceAssetResponseDto from the EnrichedSourceAsset
            {
              id: asset.assetId,
              gcsUri: asset.gcsUri,
              presignedUrl: asset.presignedUrl,
              mimeType: asset.gcsUri.endsWith('.mp4')
                ? 'video/mp4'
                : 'image/png',
              originalFilename: 'remix-asset',
              // Add other required fields with default/null values
            } as SourceAssetResponseDto,
            1,
          );
        }
      }
    }

    if (hasAddedReferenceImage) {
      this.handleReferenceImageAdded();
      this.currentMode = 'Ingredients to Video';
    }
    this.updateModeAndNotify();
  }

  promptText = signal<string>('');

  // Menu open/close states
  isModeMenuOpen = signal<boolean>(false);
  isSettingsMenuOpen = signal<boolean>(false);
  isExpandMenuOpen = signal<boolean>(false);
  isSettingsDropdownOpen = signal<'aspect' | 'outputs' | 'model' | null>(null);

  // Selected values
  selectedMode = signal<string>('Text to Video');
  selectedNewAspectRatio = signal<string>('Landscape (16:9)');
  selectedModel = signal<string>('Veo 3.1 - Fast');
  selectedPreset = signal<string>('');

  // --- Event Handlers ---

  onPromptInput(event: Event) {
    const target = event.target as HTMLTextAreaElement;
    this.promptText.set(target.value);
  }

  // --- Menu Toggles ---

  toggleModeMenu() {
    this.isModeMenuOpen.set(!this.isModeMenuOpen());
    this.isSettingsMenuOpen.set(false);
    this.isExpandMenuOpen.set(false);
  }

  toggleSettingsMenu() {
    this.isSettingsMenuOpen.set(!this.isSettingsMenuOpen());
    this.isModeMenuOpen.set(false);
    this.isExpandMenuOpen.set(false);
    this.isSettingsDropdownOpen.set(null); // Close inner dropdowns
  }

  toggleExpandMenu() {
    this.isExpandMenuOpen.set(!this.isExpandMenuOpen());
    this.isModeMenuOpen.set(false);
    this.isSettingsMenuOpen.set(false);
  }

  // --- Select Handlers ---

  selectMode(mode: string) {
    this.selectedMode.set(mode);
    this.isModeMenuOpen.set(false);
    console.log('Selected Mode:', mode);
  }

  selectNewAspectRatio(ratio: string) {
    this.selectedNewAspectRatio.set(ratio);
    this.isSettingsDropdownOpen.set(null);
    console.log('Selected Aspect Ratio:', ratio);
  }

  selectNewModel(model: string) {
    this.selectedModel.set(model);
    this.isSettingsDropdownOpen.set(null);
    console.log('Selected Model:', model);
  }

  selectPreset(preset: string) {
    this.selectedPreset.set(preset);
    this.isExpandMenuOpen.set(false);
    console.log('Selected Preset:', preset);
    // You could also append this to the prompt, e.g.:
    // this.promptText.set(this.promptText() + ' ' + preset);
  }

  /** Opens a completed job in the inline lightbox. */
  openJob(job: MediaItem) {
    if (job.status === JobStatus.COMPLETED) {
      this.selectedJob = job;
    }
  }

  /** Returns from the inline lightbox to the grid of job cards. */
  backToResults() {
    this.selectedJob = null;
  }

  /** Removes a single job card (e.g. dismissing a failed generation). */
  dismissJob(job: MediaItem) {
    this.service.removeVideoJob(job.id);
    if (this.selectedJob?.id === job.id) {
      this.selectedJob = null;
    }
  }

  trackJobById(_index: number, job: MediaItem): number {
    return job.id;
  }

  deleteGeneratedMedia() {
    const job = this.selectedJob;
    if (!job?.id) return;

    const workspaceId = this.workspaceStateService.getActiveWorkspaceId();
    if (workspaceId === null) return;

    const dialogRef = this.dialog.open(ConfirmationDialogComponent, {
      data: {
        title: 'Delete Video',
        message: 'Are you sure you want to delete this generation result?',
      },
    });

    dialogRef.afterClosed().subscribe(result => {
      if (result) {
        this.galleryService
          .bulkDelete([{id: job.id, type: 'media_item'}], workspaceId)
          .subscribe({
            next: () => {
              handleSuccessSnackbar(
                this._snackBar,
                'Video deleted successfully',
              );
              this.service.removeVideoJob(job.id);
              this.selectedJob = null;
            },
            error: err => {
              handleErrorSnackbar(this._snackBar, err, 'Delete results');
            },
          });
      }
    });
  }
}
