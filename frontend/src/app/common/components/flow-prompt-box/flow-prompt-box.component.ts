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

import {
  Component,
  EventEmitter,
  Input,
  Output,
  signal,
  HostListener,
  ViewChild,
  ElementRef,
  computed,
  OnInit,
  OnDestroy,
  inject,
} from '@angular/core';
import {MatSnackBar} from '@angular/material/snack-bar';
import {ReferenceImage} from '../../models/search.model';
import {
  GenerationModelConfig,
  isOmniModelValue,
  durationsFor,
} from '../../config/model-config';
import {MatIconModule} from '@angular/material/icon';
import {CommonModule} from '@angular/common';
import {FormsModule} from '@angular/forms';
import {MatButtonModule} from '@angular/material/button';
import {MatMenuModule} from '@angular/material/menu';
import {MatTooltipModule} from '@angular/material/tooltip';
import {FileDropDirective} from '../../upload/file-drop.directive';
import {FilePasteDirective} from '../../upload/file-paste.directive';
import {handleRejectedFilesSnackbar} from '../../../utils/handleMessageSnackbar';
import {PROMPT_SUBMIT_HINT, isSubmitEnter} from '../../../utils/prompt-submit';

export type NumPos = 1 | 2;

@Component({
  selector: 'app-flow-prompt-box',
  templateUrl: './flow-prompt-box.component.html',
  styleUrls: ['./flow-prompt-box.component.scss'],
  imports: [
    CommonModule,
    FormsModule,
    MatIconModule,
    MatButtonModule,
    MatMenuModule,
    MatTooltipModule,
    FileDropDirective,
    FilePasteDirective,
  ],
})
export class FlowPromptBoxComponent implements OnInit, OnDestroy {
  private snackBar = inject(MatSnackBar);

  @Input() searchRequest!: any; // Keep for now, but prefer individual inputs
  @Input() isLoading = false;
  @Input() prompt = '';
  @Input() aspectRatio = '16:9';
  @Input() outputs = 1;
  /** Counts offered by the outputs picker, x1 up to the model's limit. */
  outputOptions: number[] = [1, 2, 3, 4];
  /**
   * A note about the chosen model, shown by the model picker. A blocking one
   * explains why Generate will not run, so it cannot be dismissed.
   */
  @Input() modelNotice: {text: string; blocking: boolean} | null = null;
  @Output() modelNoticeDismissed = new EventEmitter<void>();
  @Input() set maxOutputs(max: number) {
    this.outputOptions = Array.from(
      {length: Math.max(1, max)},
      (_, i) => i + 1,
    );
  }
  @Input() aspectRatioOptions: {
    value: string;
    viewValue: string;
    disabled: boolean;
    icon?: string;
  }[] = [];
  @Input() modes: {value: string; icon: string; label: string}[] = [];

  // --- setter inputs ---
  private _generationModels: GenerationModelConfig[] = [];
  private generationModelsSignal = signal<GenerationModelConfig[]>([]);
  @Input() set generationModels(val: GenerationModelConfig[]) {
    this._generationModels = val || [];
    this.generationModelsSignal.set(val || []);
    this.updateSupportedResolutions();
  }
  get generationModels(): GenerationModelConfig[] {
    return this._generationModels;
  }
  private _selectedGenerationModel = '';
  private selectedGenerationModelSignal = signal<string>('');
  @Input() set selectedGenerationModel(val: string) {
    this._selectedGenerationModel = val;
    this.selectedGenerationModelSignal.set(val);
    this.updateSupportedResolutions();
  }
  get selectedGenerationModel(): string {
    return this._selectedGenerationModel;
  }

  @Input() set mode(val: string) {
    if (val) {
      const oldMode = this.selectedMode();
      this.selectedMode.set(val);
      this.updateSupportedResolutions(
        undefined,
        oldMode !== '' && oldMode !== val,
      );
    }
  }
  get mode(): string {
    return this.selectedMode();
  }

  @Input() set resolution(val: '1K' | '2K' | '4K' | undefined) {
    if (val) {
      this.selectedResolution.set(val);
    }
  }
  @Input() set duration(val: number | undefined) {
    if (val) {
      this.selectedDuration.set(val);
    }
  }

  // --- outputs ---
  @Output() generateClicked = new EventEmitter<void>();
  @Output() rewriteClicked = new EventEmitter<void>();
  @Output() modelSelected = new EventEmitter<any>();
  @Output() promptChanged = new EventEmitter<string>();
  @Output() resolutionChanged = new EventEmitter<'1K' | '2K' | '4K'>();
  @Output() durationChanged = new EventEmitter<number>();
  @Output() aspectRatioChanged = new EventEmitter<string>();
  @Output() outputsChanged = new EventEmitter<number>();
  @Output() modeChanged = new EventEmitter<string>();
  @Output() openImageSelector = new EventEmitter<NumPos>();
  @Output() editImage = new EventEmitter<{num: NumPos}>();
  @Output() clearImage = new EventEmitter<{num: NumPos; event: Event}>();
  @Output() openImageSelectorForReference = new EventEmitter<void>();
  @Output() referenceFilesAdded = new EventEmitter<File[]>();
  @Output() slotFileAdded = new EventEmitter<{num: NumPos; file: File}>();
  /** What the start/end slots take right now; the host knows the mode rules. */
  @Input() slotAccept = 'image/*,video/*';
  @Output() editReferenceImage = new EventEmitter<{
    index: number;
    ref: ReferenceImage;
  }>();
  @Output() clearReferenceImage = new EventEmitter<{
    index: number;
    event: Event;
  }>();
  @Output() toggleReferenceImagesType = new EventEmitter<boolean>();
  @Output() openVideoSelectorForReference = new EventEmitter<void>();
  @Output() clearReferenceVideo = new EventEmitter<Event>();
  @Output() openAudioSelectorForReference = new EventEmitter<void>();
  @Output() clearReferenceAudio = new EventEmitter<Event>();
  @Output() temperatureChanged = new EventEmitter<number | null>();

  @Input() externalUrl: string | null = null;
  @Output() openVideoUrlInputForReference = new EventEmitter<void>();
  @Output() clearExternalUrl = new EventEmitter<void>();

  @Input() image1Preview: string | null = null;
  @Input() image2Preview: string | null = null;
  @Input() referenceImages: ReferenceImage[] = [];
  @Input() referenceImagesType: 'ASSET' | 'STYLE' = 'ASSET';
  @Input() referenceVideo: any | null = null;
  @Input() referenceAudio: any | null = null;
  /**
   * What the host's request carries that can cap the duration on some models
   * (see maxConstrainedDuration). The host decides: it knows which inputs the
   * request sends in the current mode.
   */
  @Input() hasReferenceInputs = false;
  @Input() hasSourceVideoInput = false;
  @Input() hasEndFrameInput = false;
  /**
   * Set while the request must take this duration (Edit with Omni keeps the
   * length of the video it edits). It becomes the only option.
   */
  @Input() lockedDuration: number | null = null;
  /** null means "use the model's default" rather than a chosen value. */
  @Input() temperature: number | null = null;

  @ViewChild('modeTrigger') modeTrigger!: ElementRef;
  @ViewChild('modeMenu') modeMenu!: ElementRef;
  @ViewChild('settingsTrigger') settingsTrigger!: ElementRef;
  @ViewChild('settingsMenu') settingsMenu!: ElementRef;

  private resolutionTimeoutId: ReturnType<typeof setTimeout> | null = null;

  constructor(private eRef: ElementRef) {}

  @HostListener('document:click', ['$event'])
  clickout(event: any) {
    // Close Mode Menu if clicked outside trigger and menu
    if (
      this.isModeMenuOpen() &&
      this.modeTrigger &&
      !this.modeTrigger.nativeElement.contains(event.target) &&
      (!this.modeMenu || !this.modeMenu.nativeElement.contains(event.target))
    ) {
      this.isModeMenuOpen.set(false);
    }

    // Close Settings Menu if clicked outside trigger and menu
    if (
      this.isSettingsMenuOpen() &&
      this.settingsTrigger &&
      !this.settingsTrigger.nativeElement.contains(event.target) &&
      (!this.settingsMenu ||
        !this.settingsMenu.nativeElement.contains(event.target))
    ) {
      this.isSettingsMenuOpen.set(false);
    }
  }

  // All possible resolutions
  readonly ALL_RESOLUTIONS: ('1K' | '2K' | '4K')[] = ['1K', '2K', '4K'];

  // --- Logic moved from VideoComponent ---

  promptText = signal<string>('');

  // Menu open/close states
  isModeMenuOpen = signal<boolean>(false);
  isSettingsMenuOpen = signal<boolean>(false);
  isSettingsDropdownOpen = signal<
    'aspect' | 'outputs' | 'model' | 'resolution' | 'duration' | null
  >(null);
  selectedMode = signal<string>('Text to Video');
  selectedPreset = signal<string>('');
  selectedResolution = signal<'1K' | '2K' | '4K'>('1K');
  selectedDuration = signal<number>(4);

  supportedResolutions = signal<('1K' | '2K' | '4K')[]>([]);

  // --- Computed Values ---
  isExtendVideo = computed(() => this.selectedMode() === 'Extend Video');
  isConcatenateVideo = computed(
    () => this.selectedMode() === 'Concatenate Video',
  );
  isFramesToVideo = computed(() => this.selectedMode() === 'Frames to Video');
  isIngredientsToVideo = computed(
    () => this.selectedMode() === 'Ingredients to Video',
  );
  isIngredientsToImage = computed(
    () => this.selectedMode() === 'Ingredients to Image',
  );
  isTextToVideo = computed(() => this.selectedMode() === 'Text to Video');
  isVideoToImage = computed(() => this.selectedMode() === 'Video to Image');
  isImageMode = computed(() => this.selectedMode().includes('Image'));
  isIngredientsMode = computed(() =>
    this.selectedMode().startsWith('Ingredients to'),
  );
  frameSlots = computed<NumPos[]>(() => (this.isExtendVideo() ? [1] : [1, 2]));
  canEditImgSlot = computed(
    () => !this.isExtendVideo() && !this.isConcatenateVideo(),
  );
  hasResolutionOptions = computed(() => this.supportedResolutions().length > 0);
  hasDurationOptions = computed(
    () =>
      (this.getSelectedModelObject()?.capabilities?.supportedDurations ?? [])
        .length > 0,
  );

  youtubeThumbnailUrl = computed(() => {
    const url = this.externalUrl;
    if (!url) return null;
    const regExp =
      /^.*(youtu.be\/|v\/|u\/\w\/|embed\/|watch\?v=|&v=)([^#&?]*).*/;
    const match = url.match(regExp);
    const id = match && match[2].length === 11 ? match[2] : null;
    return id ? `https://img.youtube.com/vi/${id}/hqdefault.jpg` : null;
  });

  // --- Lifecycle Hooks ---
  ngOnInit(): void {
    this.updateSupportedResolutions();
  }

  ngOnDestroy(): void {
    if (this.resolutionTimeoutId) {
      clearTimeout(this.resolutionTimeoutId);
    }
  }

  // --- Event Handlers ---

  onPromptInput(event: Event) {
    const target = event.target as HTMLTextAreaElement;
    this.promptChanged.emit(target.value);
  }

  /** What the Generate button and the Enter key both check before submitting. */
  get canGenerate(): boolean {
    return !this.isLoading;
  }

  readonly submitHint = PROMPT_SUBMIT_HINT;

  /**
   * Enter submits like the Generate button. Shift+Enter, and the Enter that
   * confirms an IME candidate, are left to the textarea. Ctrl+Enter never
   * reaches here (it is not a plain `keydown.enter`): home and video already
   * submit on it from a window listener.
   */
  onPromptEnter(event: KeyboardEvent) {
    if (!isSubmitEnter(event)) return;
    // Swallowed while Generate is disabled, so a double tap during submission
    // does not leave stray newlines in the prompt.
    event.preventDefault();
    // A held Enter auto-repeats keydown; only the first press submits.
    if (event.repeat) return;
    if (this.canGenerate) this.generateClicked.emit();
  }

  /** Whether the active model accepts a reference video or audio. */
  get supportsReferenceMedia(): boolean {
    return !!this.getSelectedModelObject()?.capabilities
      ?.supportsReferenceMedia;
  }

  /** Whether the active model accepts a reference audio. */
  get supportsAudioReference(): boolean {
    return !!this.getSelectedModelObject()?.capabilities
      ?.supportsAudioReference;
  }

  /** Whether the active model accepts a sampling temperature. */
  get supportsTemperature(): boolean {
    return !!this.getSelectedModelObject()?.capabilities?.supportsTemperature;
  }

  onTemperatureInput(event: Event): void {
    const value = (event.target as HTMLInputElement).value;
    this.temperatureChanged.emit(value === '' ? null : Number(value));
  }

  onEditOverlayClick(num?: NumPos, index?: number, ref?: ReferenceImage): void {
    if (num) {
      this.editImage.emit({num});
    } else if (index !== undefined && ref) {
      this.editReferenceImage.emit({index, ref});
    }
  }

  /**
   * Hosts that bind neither file output (the feed composer) keep the
   * browser's own paste instead of having it swallowed.
   */
  get takesFiles(): boolean {
    return this.referenceFilesAdded.observed || this.slotFileAdded.observed;
  }

  /**
   * Paste, or a drop on the card outside the slots, takes images in image,
   * ingredients and text-only modes, else whatever the slots take. In Text to
   * Video, `slotAccept` reflects inputs left over from an earlier mode, and a
   * video would move the page on to Extend Video and clear the prompt.
   */
  pasteAccept(): string {
    return this.isImageMode() ||
      this.isIngredientsMode() ||
      this.isTextToVideo()
      ? 'image/*'
      : this.slotAccept;
  }

  /** Text to Image switches to Ingredients, which takes several references. */
  takesMultipleFiles(): boolean {
    return this.isIngredientsMode() || this.selectedMode() === 'Text to Image';
  }

  /**
   * The output a paste or card drop goes to in this mode, or null if none.
   * Text-only modes count only when the mode they switch to is offered.
   */
  private fileOutput():
    | FlowPromptBoxComponent['referenceFilesAdded']
    | FlowPromptBoxComponent['slotFileAdded']
    | null {
    const offered = (mode: string) => this.modes.some(m => m.value === mode);
    if (this.isIngredientsMode()) return this.referenceFilesAdded;
    if (
      this.isFramesToVideo() ||
      this.isConcatenateVideo() ||
      this.isExtendVideo()
    ) {
      return this.slotFileAdded;
    }
    if (
      this.selectedMode() === 'Text to Image' &&
      offered('Ingredients to Image')
    ) {
      return this.referenceFilesAdded;
    }
    if (this.isTextToVideo() && offered('Frames to Video')) {
      return this.slotFileAdded;
    }
    return null;
  }

  /**
   * Whether the card takes a file drop. When it doesn't, the drag passes
   * through as if the card were not a drop target, as in the feed composer.
   */
  get cardTakesDrop(): boolean {
    return !!this.fileOutput()?.observed;
  }

  /** Routes files from a paste or a drop on the card. */
  onFilesAdded(files: File[]): void {
    if (this.isIngredientsMode()) {
      this.referenceFilesAdded.emit(files);
      return;
    }
    if (
      this.isFramesToVideo() ||
      this.isConcatenateVideo() ||
      this.isExtendVideo()
    ) {
      const num: NumPos = this.image1Preview && !this.isExtendVideo() ? 2 : 1;
      this.slotFileAdded.emit({num, file: files[0]});
      return;
    }
    // A text-only mode moves to the mode that takes this input, as if the
    // user had picked it from the menu.
    if (this.fileOutput() === this.referenceFilesAdded) {
      this.selectMode('Ingredients to Image');
      this.referenceFilesAdded.emit(files);
    } else if (this.fileOutput() === this.slotFileAdded) {
      this.selectMode('Frames to Video');
      this.slotFileAdded.emit({num: 1, file: files[0]});
    }
  }

  onFilesRejected(files: File[]): void {
    handleRejectedFilesSnackbar(this.snackBar, files);
  }

  // --- Menu Toggles ---

  toggleModeMenu() {
    this.isModeMenuOpen.set(!this.isModeMenuOpen());
    this.isSettingsMenuOpen.set(false);
  }

  toggleSettingsMenu() {
    this.isSettingsMenuOpen.set(!this.isSettingsMenuOpen());
    this.isModeMenuOpen.set(false);
    this.isSettingsDropdownOpen.set(null); // Close inner dropdowns
  }

  // --- Select Handlers ---

  selectMode(mode: string) {
    const oldMode = this.selectedMode();
    this.selectedMode.set(mode);
    this.modeChanged.emit(mode);
    this.isModeMenuOpen.set(false);

    // Call the centralized update method and explicitly pass modeChanged=true
    this.updateSupportedResolutions(
      undefined,
      oldMode !== '' && oldMode !== mode,
    );

    // Only snap the duration if the current selection is no longer offered
    // (e.g. a resolution above 1K collapses to the longest duration). A valid
    // selection such as 4s must survive a mode change.
    const durations = this.getSelectedModelDurations();
    if (durations.length && !durations.includes(this.selectedDuration())) {
      const longest = durations.at(-1);
      if (longest) this.selectDuration(longest);
    }
  }

  selectResolution(resolution: '1K' | '2K' | '4K', model?: any) {
    if (!this.supportedResolutions().includes(resolution)) return;

    this.selectedResolution.set(resolution);
    this.resolutionChanged.emit(resolution);
    this.isSettingsDropdownOpen.set(null);

    if (resolution !== '1K') {
      const longest = this.getSelectedModelDurations(model).at(-1);
      if (longest) this.selectDuration(longest);
    }
  }

  selectDuration(duration: number) {
    this.selectedDuration.set(duration);
    this.durationChanged.emit(duration);
    this.isSettingsDropdownOpen.set(null);
  }

  selectNewAspectRatio(ratio: string) {
    this.aspectRatioChanged.emit(ratio);
    this.isSettingsDropdownOpen.set(null);
  }

  selectOutputs(count: number) {
    this.outputsChanged.emit(count);
    this.isSettingsDropdownOpen.set(null);
  }

  // Triggered from internal dropdown
  selectInternalModel(model: any) {
    if (this.isVideoToImage() && !model?.capabilities?.supportsVideoReference) {
      return;
    }
    this.isSettingsDropdownOpen.set(null);
    this.modelSelected.emit(model);

    this.updateSupportedResolutions(model);
    // A model with no resolution picker renders at 1K, and the host resets to
    // 1K, but not before this runs: a 2K or 4K kept from Veo would otherwise
    // collapse the new model's list to its longest duration and bump the pick.
    if (!this.supportedResolutions().length) this.selectedResolution.set('1K');

    const supportedDurations = this.getSelectedModelDurations(model);
    if (
      supportedDurations.length > 0 &&
      !supportedDurations.includes(this.selectedDuration())
    ) {
      const longest = supportedDurations.at(-1);
      if (longest) this.selectDuration(longest);
    }
  }

  selectPreset(preset: string) {
    this.selectedPreset.set(preset);
  }

  getSelectedModelObject(): GenerationModelConfig | undefined {
    return this.generationModelsSignal().find(
      m => m.viewValue === this.selectedGenerationModelSignal(),
    );
  }

  isOmniModel(model?: {value?: string}): boolean {
    const activeModel = model || this.getSelectedModelObject();
    return isOmniModelValue(activeModel?.value);
  }

  getSelectedModelResolutions(model?: any): ('1K' | '2K' | '4K')[] {
    const activeModel = model || this.getSelectedModelObject();
    if (this.isExtendVideo()) {
      const smallest = activeModel?.capabilities?.supportedResolutions?.[0];
      return smallest ? [smallest] : [];
    }
    return activeModel?.capabilities?.supportedResolutions ?? [];
  }

  getSelectedModelDurations(model?: any): number[] {
    if (this.lockedDuration !== null) return [this.lockedDuration];
    const activeModel = model || this.getSelectedModelObject();
    const durations = durationsFor(activeModel, {
      hasReferences: this.hasReferenceInputs,
      hasSourceVideo: this.hasSourceVideoInput,
      hasEndFrame: this.hasEndFrameInput,
    });
    // resolutions above 1K support only longest duration
    if (this.selectedResolution() !== '1K') {
      const longest = durations.at(-1);
      return longest ? [longest] : [];
    }

    return durations;
  }

  private updateSupportedResolutions(model?: any, modeChanged = false) {
    const supported = this.getSelectedModelResolutions(model);
    this.supportedResolutions.set(supported);

    const activeModel = model || this.getSelectedModelObject();

    // Notify user if resolution was artificially restricted by the current mode
    if (
      activeModel &&
      activeModel.capabilities?.supportedResolutions?.length > 1 &&
      supported.length === 1
    ) {
      // Only show the snackbar if the dropdown is opened or mode changed (avoid spamming on init)
      // Actually we can just show it if they selected the model manually or it's forced to change
      if (
        model ||
        modeChanged ||
        !supported.includes(this.selectedResolution())
      ) {
        this.snackBar.open(
          `For ${this.selectedMode()} mode, ${activeModel.viewValue} supports only ${supported[0]} resolution.`,
          'Close',
          {duration: 5000},
        );
      }
    }

    if (
      supported.length > 0 &&
      !supported.includes(this.selectedResolution())
    ) {
      const fallbackResolution = supported[0];
      this.selectedResolution.set(fallbackResolution);
      // Defer event emission to avoid ExpressionChangedAfterItHasBeenCheckedError in parent during change detection
      if (this.resolutionTimeoutId) clearTimeout(this.resolutionTimeoutId);
      this.resolutionTimeoutId = setTimeout(() =>
        this.resolutionChanged.emit(fallbackResolution),
      );
    }
  }
}
