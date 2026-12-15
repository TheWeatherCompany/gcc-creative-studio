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
import {ComponentFixture, TestBed} from '@angular/core/testing';
import {HttpClientTestingModule} from '@angular/common/http/testing';
import {MatDialog} from '@angular/material/dialog';
import {MatSnackBar} from '@angular/material/snack-bar';
import {Router} from '@angular/router';
import {of, Subject, throwError} from 'rxjs';
import {Injector, CUSTOM_ELEMENTS_SCHEMA} from '@angular/core';

import {HomeComponent} from './home.component';
import {SearchService} from '../services/search/search.service';
import {ImageStateService} from '../services/image-state.service';
import {WorkspaceStateService} from '../services/workspace/workspace-state.service';
import {NotificationService} from '../common/services/notification.service';
import {setAppInjector} from '../app-injector';
import {MatTooltipModule} from '@angular/material/tooltip';
import {MatSlideToggleModule} from '@angular/material/slide-toggle';
import {MatChipsModule} from '@angular/material/chips';
import {MatFormFieldModule} from '@angular/material/form-field';
import {MatMenuModule} from '@angular/material/menu';
import {MatButtonModule} from '@angular/material/button';
import {MatProgressSpinnerModule} from '@angular/material/progress-spinner';
import {MatIconModule} from '@angular/material/icon';
import {NoopAnimationsModule} from '@angular/platform-browser/animations';
import {
  GenerationModelConfig,
  MODEL_CONFIGS,
} from '../common/config/model-config';
import {
  SourceAssetResponseDto,
  SourceAssetService,
} from '../common/services/source-asset.service';
import {MediaItem} from '../common/models/media-item.model';

describe('HomeComponent', () => {
  let component: HomeComponent;
  let fixture: ComponentFixture<HomeComponent>;
  let mockSearchService: jasmine.SpyObj<SearchService>;
  let mockImageStateService: jasmine.SpyObj<ImageStateService>;
  let mockWorkspaceStateService: jasmine.SpyObj<WorkspaceStateService>;
  let mockRouter: jasmine.SpyObj<Router>;
  let mockMatDialog: jasmine.SpyObj<MatDialog>;
  let mockMatSnackBar: jasmine.SpyObj<MatSnackBar>;
  let mockNotificationService: jasmine.SpyObj<NotificationService>;

  const initialState = {
    prompt: '',
    negativePrompt: '',
    aspectRatio: '1:1',
    model: 'gemini-3.1-flash-lite-image',
    lighting: null,
    watermark: false,
    googleSearch: false,
    resolution: '1K',
    style: null,
    colorAndTone: null,
    numberOfMedia: 1,
    composition: null,
    useBrandGuidelines: false,
    enhancePrompt: false,
    mode: 'Text to Image',
  };

  beforeEach(async () => {
    mockSearchService = jasmine.createSpyObj(
      'SearchService',
      [
        'startImagenGeneration',
        'rewritePrompt',
        'getRandomPrompt',
        'restoreActiveImageJobs',
        'removeImageJob',
      ],
      {
        activeImageJobs$: of([]),
        imagePrompt: '',
      },
    );
    mockImageStateService = jasmine.createSpyObj(
      'ImageStateService',
      ['updateState', 'getState', 'resetState'],
      {
        state$: of(initialState),
      },
    );
    mockWorkspaceStateService = jasmine.createSpyObj('WorkspaceStateService', [
      'getActiveWorkspaceId',
    ]);
    mockWorkspaceStateService.getActiveWorkspaceId.and.returnValue(1);
    mockRouter = jasmine.createSpyObj('Router', [
      'navigate',
      'getCurrentNavigation',
    ]);
    mockMatDialog = jasmine.createSpyObj('MatDialog', ['open']);
    mockMatSnackBar = jasmine.createSpyObj('MatSnackBar', ['open']);
    mockNotificationService = jasmine.createSpyObj('NotificationService', [
      'show',
    ]);

    mockRouter.getCurrentNavigation.and.returnValue({
      extras: {state: {}},
    } as any);

    await TestBed.configureTestingModule({
      declarations: [HomeComponent],
      imports: [
        HttpClientTestingModule,
        NoopAnimationsModule,
        MatIconModule,
        MatProgressSpinnerModule,
        MatButtonModule,
        MatMenuModule,
        MatFormFieldModule,
        MatChipsModule,
        MatSlideToggleModule,
        MatTooltipModule,
      ],
      providers: [
        {provide: SearchService, useValue: mockSearchService},
        {provide: ImageStateService, useValue: mockImageStateService},
        {provide: WorkspaceStateService, useValue: mockWorkspaceStateService},
        {provide: Router, useValue: mockRouter},
        {provide: MatDialog, useValue: mockMatDialog},
        {provide: MatSnackBar, useValue: mockMatSnackBar},
        {provide: NotificationService, useValue: mockNotificationService},
      ],
      schemas: [CUSTOM_ELEMENTS_SCHEMA],
    }).compileComponents();

    setAppInjector(TestBed.inject(Injector));

    fixture = TestBed.createComponent(HomeComponent);
    component = fixture.componentInstance;
    fixture.detectChanges();
  });

  it('should create', () => {
    expect(component).toBeTruthy();
  });

  it('should initialize with default search request values', () => {
    const defaultSearchRequest = {
      prompt: '',
      generationModel: 'gemini-3.1-flash-lite-image',
      aspectRatio: '1:1',
      numberOfMedia: 1,
      style: null,
      lighting: null,
      colorAndTone: null,
      composition: null,
      addWatermark: false,
      negativePrompt: '',
      useBrandGuidelines: false,
      enhancePrompt: false,
      googleSearch: false,
      resolution: '1K' as const,
    };
    expect(component.searchRequest).toEqual(defaultSearchRequest);
  });

  it('should initialize with default UI state', () => {
    expect(component.isLoading).toBeFalse();
    expect(component.isSubmittingImage).toBeFalse();
    expect(component.currentMode).toBe('Text to Image');
    expect(component.negativePhrases.length).toBe(0);
  });

  it('should load and apply state from ImageStateService on init', () => {
    const testState = {
      ...initialState,
      prompt: 'a cat',
      model: 'gemini-3.1-flash-image',
    };
    (
      Object.getOwnPropertyDescriptor(mockImageStateService, 'state$')
        ?.get as jasmine.Spy
    ).and.returnValue(of(testState));
    component.ngOnInit();
    fixture.detectChanges();

    expect(component.searchRequest.prompt).toBe('a cat');
    expect(component.searchRequest.generationModel).toBe(
      'gemini-3.1-flash-image',
    );
  });

  describe('with router navigation extras', () => {
    it('should apply remixState', () => {
      const remixState = {
        prompt: 'remix prompt',
        generationModel: 'gemini-3.1-flash-image',
        aspectRatio: '16:9',
        negativePrompt: 'blurry',
        sourceAssetIds: [123],
        previewUrls: ['http://example.com/image.png'],
      };
      mockRouter.getCurrentNavigation.and.returnValue({
        extras: {state: {remixState}},
      } as any);
      component.applyRemixState(remixState);
      fixture.detectChanges();

      expect(component.searchRequest.prompt).toBe('remix prompt');
      expect(component.searchRequest.generationModel).toBe(
        'gemini-3.1-flash-image',
      );
      expect(component.currentMode).toBe('Ingredients to Image');
      expect(component.referenceImages.length).toBe(1);
      expect(component.referenceImages[0].sourceAssetId).toBe(123);
    });

    it('should apply templateParams', () => {
      const templateParams = {
        prompt: 'template prompt',
        model: 'gemini-3.1-flash-image',
        aspectRatio: '9:16' as const,
      };
      mockRouter.getCurrentNavigation.and.returnValue({
        extras: {state: {templateParams}},
      } as any);
      component.templateParams = templateParams as any;
      component['applyTemplateParameters']();
      fixture.detectChanges();

      expect(component.searchRequest.prompt).toBe('template prompt');
      expect(component.searchRequest.generationModel).toBe(
        'gemini-3.1-flash-image',
      );
      expect(component.searchRequest.aspectRatio).toBe('9:16');
    });
  });

  it('should update searchRequest and save state when selecting a model', () => {
    const model = MODEL_CONFIGS.find(
      m => m.value === 'gemini-3.1-flash-image',
    )!;
    component.selectModel(model);
    expect(component.searchRequest.generationModel).toBe(
      'gemini-3.1-flash-image',
    );
    expect(mockImageStateService.updateState).toHaveBeenCalled();
  });

  ['gemini-nano-banana-2.1', 'gemini-nano-banana-3'].forEach(rejecting => {
    it(`should drop a saved temperature when selecting ${rejecting} but keep it for Nano Banana 2`, () => {
      const pick = (value: string) =>
        component.selectModel(MODEL_CONFIGS.find(m => m.value === value)!);
      component.searchRequest.temperature = 0.7;

      pick('gemini-3.1-flash-image');
      expect(component.searchRequest.temperature).toBe(0.7);

      // The API rejects a temperature for this model.
      pick(rejecting);
      expect(component.searchRequest.temperature).toBeUndefined();
    });
  });

  it('should show the Google Search toggle for every model that supports it', () => {
    const shows = (value: string) => {
      component.selectModel(MODEL_CONFIGS.find(m => m.value === value)!);
      fixture.detectChanges();
      return (fixture.nativeElement.textContent as string).includes(
        'Google Search',
      );
    };
    expect(shows('gemini-nano-banana-2.1')).toBeTrue();
    expect(shows('gemini-nano-banana-3')).toBeTrue();
    expect(shows('gemini-3.1-flash-image')).toBeTrue();
    expect(shows('gemini-2.5-flash-image')).toBeFalse();
  });

  it('should update searchRequest and save state when selecting an aspect ratio', () => {
    const ratio = {value: '16:9', viewValue: '16:9 \n Horizontal'};
    component.selectAspectRatio(ratio);
    expect(component.searchRequest.aspectRatio).toBe('16:9');
    expect(mockImageStateService.updateState).toHaveBeenCalled();
  });

  it('should update searchRequest and save state when selecting a resolution', () => {
    component.onResolutionChanged('2K');
    expect(component.searchRequest.resolution).toBe('2K');
    expect(mockImageStateService.updateState).toHaveBeenCalled();

    component.onResolutionChanged('4K');
    expect(component.searchRequest.resolution).toBe('4K');
    expect(mockImageStateService.updateState).toHaveBeenCalled();
  });

  it('should toggle style and save state when selecting an image style', () => {
    component.selectImageStyle('Cinematic');
    expect(component.searchRequest.style).toBe('Cinematic');
    expect(mockImageStateService.updateState).toHaveBeenCalled();
    component.selectImageStyle('Cinematic');
    expect(component.searchRequest.style).toBeNull();
    expect(mockImageStateService.updateState).toHaveBeenCalled();
  });

  it('should add a negative phrase and save state', () => {
    const event = {value: 'blurry', chipInput: {clear: () => {}}} as any;
    component.addNegativePhrase(event);
    expect(component.negativePhrases).toEqual(['blurry']);
    expect(component.searchRequest.negativePrompt).toBe('blurry');
    expect(mockImageStateService.updateState).toHaveBeenCalled();
  });

  it('should remove a negative phrase and save state', () => {
    component.negativePhrases = ['blurry', 'dark'];
    component.searchRequest.negativePrompt = 'blurry, dark';
    component.removeNegativePhrase('blurry');
    expect(component.negativePhrases).toEqual(['dark']);
    expect(component.searchRequest.negativePrompt).toBe('dark');
    expect(mockImageStateService.updateState).toHaveBeenCalled();
  });

  it('should call searchTerm and start image generation on generate click', () => {
    component.searchRequest.prompt = 'a test prompt';
    mockSearchService.startImagenGeneration.and.returnValue(
      of({id: 'job1'} as any),
    );
    component.searchTerm();
    expect(mockSearchService.startImagenGeneration).toHaveBeenCalled();
    // The submit flag only covers the request itself. Once it resolves the
    // Generate button is live again, so a second generation can be queued
    // while the first is still running server-side.
    expect(component.isSubmittingImage).toBeFalse();
  });

  it('should disable generate only for the submit, not the generation', () => {
    component.searchRequest.prompt = 'a test prompt';
    const submit = new Subject<any>();
    mockSearchService.startImagenGeneration.and.returnValue(submit as any);

    component.searchTerm();
    // The POST is still open: the button is disabled so the same request
    // cannot be fired twice.
    expect(component.isSubmittingImage).toBeTrue();

    // The job is accepted and now runs server-side as its own card. The
    // button must come back so another generation can be queued: this flag
    // used to stay set for the whole generation.
    submit.next({id: 1, status: 'processing'});
    submit.complete();
    expect(component.isSubmittingImage).toBeFalse();
  });

  it('should restore hidden cards when the per-user cap rejects a submit', () => {
    component.searchRequest.prompt = 'a test prompt';
    mockSearchService.startImagenGeneration.and.returnValue(
      throwError(() => ({status: 429})),
    );
    // ngOnInit already restored once; only the rejection's call should count.
    mockSearchService.restoreActiveImageJobs.calls.reset();

    component.searchTerm();

    // Otherwise "you already have N in progress" lands on an empty screen.
    expect(mockSearchService.restoreActiveImageJobs).toHaveBeenCalled();
  });

  it('should restore in-flight generations on init', () => {
    expect(mockSearchService.restoreActiveImageJobs).toHaveBeenCalled();
  });

  it('should only open completed jobs in the lightbox', () => {
    component.imagenDocuments = null;

    component.openJob({id: 1, status: 'processing'} as any);
    expect(component.imagenDocuments).toBeNull();

    const completed = {id: 2, status: 'completed'} as any;
    component.openJob(completed);
    expect(component.imagenDocuments).toBe(completed);

    component.backToResults();
    expect(component.imagenDocuments).toBeNull();
  });

  it('should stop tracking a dismissed job and close it if open', () => {
    const job = {id: 7, status: 'failed'} as any;
    component.imagenDocuments = job;

    component.dismissJob(job);

    expect(mockSearchService.removeImageJob).toHaveBeenCalledWith(7);
    expect(component.imagenDocuments).toBeNull();
  });

  it('should show snackbar if prompt is empty on searchTerm', () => {
    component.searchRequest.prompt = '';
    component.searchTerm();
    expect(mockNotificationService.show).toHaveBeenCalledWith(
      'Please enter a prompt to generate an image.',
      'info',
      undefined,
      'info',
      5000,
    );
    expect(mockSearchService.startImagenGeneration).not.toHaveBeenCalled();
  });

  it('should call rewritePrompt and update the prompt', () => {
    component.searchRequest.prompt = 'old prompt';
    mockSearchService.rewritePrompt.and.returnValue(of({prompt: 'new prompt'}));
    component.rewritePrompt();
    expect(mockSearchService.rewritePrompt).toHaveBeenCalled();
    expect(component.searchRequest.prompt).toBe('new prompt');
    expect(mockImageStateService.updateState).toHaveBeenCalled();
  });

  it('should call getRandomPrompt and update the prompt', () => {
    mockSearchService.getRandomPrompt.and.returnValue(
      of({prompt: 'random prompt'}),
    );
    component.getRandomPrompt();
    expect(mockSearchService.getRandomPrompt).toHaveBeenCalled();
    expect(component.searchRequest.prompt).toBe('random prompt');
    expect(mockImageStateService.updateState).toHaveBeenCalled();
  });

  it('should open ImageSelectorComponent when openImageSelector is called', () => {
    mockMatDialog.open.and.returnValue({afterClosed: () => of(null)} as any);
    component.openImageSelector();
    expect(mockMatDialog.open).toHaveBeenCalled();
  });

  it('should navigate to /video with correct state for generateVideoWithImage', () => {
    component.imagenDocuments = {
      id: 123,
      originalPrompt: 'test',
      presignedUrls: ['url1'],
    } as any;
    component.generateVideoWithImage({role: 'start', index: 0});
    expect(mockRouter.navigate).toHaveBeenCalledWith(
      ['/video'],
      jasmine.any(Object),
    );
    const navArgs = mockRouter.navigate.calls.mostRecent().args;
    expect(
      navArgs[1]?.state?.['remixState'].sourceMediaItems[0].mediaItemId,
    ).toBe(123);
  });

  it('should reset all filters and state on resetAllFilters', () => {
    component.searchRequest.prompt = 'a test';
    component.resetAllFilters();
    expect(component.searchRequest.prompt).toBe('');
    expect(component.negativePhrases.length).toBe(0);
    expect(component.referenceImages.length).toBe(0);
    expect(mockImageStateService.resetState).toHaveBeenCalled();
  });

  it('should add a result image to referenceImages on editResultImage', () => {
    component.imagenDocuments = {id: 123, presignedUrls: ['url1']} as any;
    component.editResultImage(0);
    expect(component.referenceImages.length).toBe(1);
    expect(component.referenceImages[0].sourceMediaItem?.mediaItemId).toBe(123);
    expect(component.currentMode).toBe('Ingredients to Image');
    expect(mockImageStateService.updateState).toHaveBeenCalled();
  });

  describe('takes per prompt', () => {
    /** The count sent, after checking it is the one the x-chip showed. */
    function submittedCount(): number | undefined {
      const shown = component.searchRequest.numberOfMedia;
      component.searchRequest.prompt = 'a test prompt';
      mockSearchService.startImagenGeneration.and.returnValue(of({} as any));
      component.searchTerm();
      const sent =
        mockSearchService.startImagenGeneration.calls.mostRecent().args[0]
          .numberOfMedia;
      expect(sent).withContext('shown count').toBe(shown);
      return sent;
    }

    // Extra takes cost extra tokens, so the user opts in to them.
    it('should send one take until the user picks more', () => {
      expect(submittedCount()).toBe(1);
      component.selectNumberOfImages(4);
      expect(submittedCount()).toBe(4);
    });
  });

  it('should clear an image from referenceImages', () => {
    component.referenceImages = [{previewUrl: 'url1'} as any];
    const event = new MouseEvent('click');
    spyOn(event, 'stopPropagation');
    component.clearImage(0, event);
    expect(component.referenceImages.length).toBe(0);
    expect(event.stopPropagation).toHaveBeenCalled();
  });

  describe('dropped or pasted reference files', () => {
    // Nano Banana (Gemini 2.5 Flash Image) takes two references.
    const twoRefModel = MODEL_CONFIGS.find(
      m => m.value === 'gemini-2.5-flash-image',
    )!;
    const png = (n: number) => new File(['x'], `${n}.png`, {type: 'image/png'});
    const asset = (n: number) =>
      ({
        id: n,
        gcsUri: `gs://bucket/${n}.png`,
        presignedUrl: `https://storage.test/${n}.png`,
      }) as SourceAssetResponseDto;
    let uploadAsset: jasmine.Spy;
    let pending: Subject<SourceAssetResponseDto>[];
    const land = () =>
      pending.splice(0).forEach((s, i) => {
        s.next(asset(i + 1));
        s.complete();
      });

    beforeEach(() => {
      component.selectedGenerationModelObject = twoRefModel;
      component.currentMode = 'Ingredients to Image';
      component.referenceImages = [];
      pending = [];
      uploadAsset = spyOn(
        TestBed.inject(SourceAssetService),
        'uploadAsset',
      ).and.callFake(() => {
        const upload = new Subject<SourceAssetResponseDto>();
        pending.push(upload);
        return upload;
      });
      mockNotificationService.show.calls.reset();
    });

    it('uploads only as many as the model has room for', () => {
      component.referenceImages = [{previewUrl: 'existing'}];

      component.onReferenceFilesAdded([png(1), png(2), png(3)]);
      land();

      expect(uploadAsset).toHaveBeenCalledTimes(1);
      expect(component.referenceImages.map(r => r.previewUrl)).toEqual([
        'existing',
        'https://storage.test/1.png',
      ]);
    });

    it('drops an upload that lands after the user left Ingredients to Image', () => {
      component.onReferenceFilesAdded([png(1)]);
      component.onModeChanged('Text to Image');
      land();

      expect(component.referenceImages).toEqual([]);
    });

    // A generation started before the upload lands would go out without it.
    it('holds Generate until the pasted image has uploaded', () => {
      component.searchRequest.prompt = 'a cat';
      mockSearchService.startImagenGeneration.and.returnValue(
        of({} as MediaItem),
      );
      component.onReferenceFilesAdded([png(1)]);

      component.searchTerm();
      expect(mockSearchService.startImagenGeneration).not.toHaveBeenCalled();
      expect(mockNotificationService.show).toHaveBeenCalledWith(
        'Wait for the image to finish uploading, then generate.',
        'info',
        undefined,
        'info',
        5000,
      );

      land();
      component.searchTerm();
      expect(mockSearchService.startImagenGeneration).toHaveBeenCalledOnceWith(
        jasmine.objectContaining({sourceAssetIds: [1]}),
      );
    });
  });
});
