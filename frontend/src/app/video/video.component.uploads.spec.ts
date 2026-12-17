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

import {ComponentFixture, TestBed} from '@angular/core/testing';
import {ReactiveFormsModule, FormsModule} from '@angular/forms';
import {MatDialogModule} from '@angular/material/dialog';
import {MatSnackBarModule} from '@angular/material/snack-bar';
import {MatMenuModule} from '@angular/material/menu';
import {MatButtonModule} from '@angular/material/button';
import {MatIconModule} from '@angular/material/icon';
import {MatTooltipModule} from '@angular/material/tooltip';
import {MatSelectModule} from '@angular/material/select';
import {MatFormFieldModule} from '@angular/material/form-field';
import {MatInputModule} from '@angular/material/input';
import {MatChipsModule} from '@angular/material/chips';
import {MatButtonToggleModule} from '@angular/material/button-toggle';
import {MatSlideToggleModule} from '@angular/material/slide-toggle';
import {MatSliderModule} from '@angular/material/slider';
import {MatRadioModule} from '@angular/material/radio';
import {MatProgressSpinnerModule} from '@angular/material/progress-spinner';
import {NoopAnimationsModule} from '@angular/platform-browser/animations';
import {provideHttpClient} from '@angular/common/http';
import {provideHttpClientTesting} from '@angular/common/http/testing';
import {provideRouter} from '@angular/router';
import {CUSTOM_ELEMENTS_SCHEMA} from '@angular/core';
import {of, Subject} from 'rxjs';
import {
  GenerationModelConfig,
  MODEL_CONFIGS,
} from '../common/config/model-config';
import {
  SourceAssetResponseDto,
  SourceAssetService,
} from '../common/services/source-asset.service';
import {useTestBedAppInjector} from '../testing/app-injector.testing';
import {
  routeWithSharedWorkspaceActive,
  SHARED_WORKSPACE_ID,
} from '../testing/workspace-routing.testing';
import {AssetTypeEnum} from '../admin/source-assets-management/source-asset.model';

import {VideoComponent} from './video.component';
import {ImageCropperDialogComponent} from '../common/components/image-cropper-dialog/image-cropper-dialog.component';
import {SearchService} from '../services/search/search.service';
import {WorkspaceStateService} from '../services/workspace/workspace-state.service';
import {VideoStateService} from '../services/video-state.service';
import {BrandGuidelineService} from '../common/services/brand-guideline/brand-guideline.service';
import {GalleryService} from '../gallery/gallery.service';

describe('VideoComponent takes, paste and drop', () => {
  let component: VideoComponent;
  let fixture: ComponentFixture<VideoComponent>;
  let startVeoGeneration: jasmine.Spy;
  // Reads an item with no duration unless a test says otherwise.
  let getVeoMediaItem: jasmine.Spy;

  beforeEach(async () => {
    localStorage.removeItem('video_state');
    getVeoMediaItem = jasmine
      .createSpy('getVeoMediaItem')
      .and.returnValue(of({}));
    startVeoGeneration = jasmine
      .createSpy('startVeoGeneration')
      .and.returnValue(of({}));
    await TestBed.configureTestingModule({
      declarations: [VideoComponent],
      imports: [
        ReactiveFormsModule,
        FormsModule,
        MatDialogModule,
        MatSnackBarModule,
        MatMenuModule,
        MatButtonModule,
        MatIconModule,
        MatTooltipModule,
        MatSelectModule,
        MatFormFieldModule,
        MatInputModule,
        MatChipsModule,
        MatButtonToggleModule,
        MatSlideToggleModule,
        MatSliderModule,
        MatRadioModule,
        MatProgressSpinnerModule,
        NoopAnimationsModule,
      ],
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        provideRouter([]),
        {
          provide: SearchService,
          useValue: {
            activeVideoJobs$: of([]),
            videoPrompt: '',
            trackVideoJob: jasmine.createSpy('trackVideoJob'),
            restoreActiveVideoJobs: jasmine.createSpy('restoreActiveVideoJobs'),
            removeVideoJob: jasmine.createSpy('removeVideoJob'),
            startVeoGeneration,
            getVeoMediaItem,
          },
        },
        {
          provide: WorkspaceStateService,
          useValue: {
            activeWorkspaceId$: of(1),
            getActiveWorkspaceId: () => 1,
            personalWorkspaceId: () => 1,
            getOutputWorkspaceId: () => 1,
            isPersonalWorkspaceActive: () => false,
            getReferencedGenerationWorkspaceParams: () => ({workspaceId: 1}),
          },
        },
        {
          provide: BrandGuidelineService,
          useValue: {
            cacheCleared$: new Subject<void>(),
            hasCachedWorkspaceGuideline: () => false,
            getCachedWorkspaceGuideline: () => undefined,
            getBrandGuidelineForWorkspace: () => of(null),
          },
        },
        {
          provide: VideoStateService,
          useValue: {
            // The real defaults, so the tests see what a new user gets.
            getState: () => new VideoStateService().getState(),
            updateState: jasmine.createSpy('updateState'),
            resetState: jasmine.createSpy('resetState'),
          },
        },
        {
          provide: GalleryService,
          useValue: {
            mapUnifiedItem: (item: any) => item,
          },
        },
      ],
      schemas: [CUSTOM_ELEMENTS_SCHEMA],
    }).compileComponents();

    useTestBedAppInjector();
    fixture = TestBed.createComponent(VideoComponent);
    component = fixture.componentInstance;
    fixture.detectChanges();
  });

  it('should create', () => {
    expect(component).toBeTruthy();
  });

  it('should open a new user on Omni 1.2', () => {
    expect(component.searchRequest.generationModel).toBe(
      'gemini-omni-1.2-flash',
    );
    expect(component.selectedGenerationModel).toBe('Gemini Omni 1.2 Flash');
  });

  describe('takes per prompt', () => {
    const model = (value: string) =>
      MODEL_CONFIGS.find(m => m.value === value)!;
    const omni = model('gemini-omni-1.1-flash-preview');
    const veo = model('veo-3.1-generate-001');

    /** The count sent, after checking it is the one the x-chip showed. */
    function submittedCount(): number | undefined {
      const shown = component.searchRequest.numberOfMedia;
      component.searchRequest.prompt = 'a test prompt';
      component.searchTerm();
      const sent = startVeoGeneration.calls.mostRecent().args[0].numberOfMedia;
      expect(sent).withContext('shown count').toBe(shown);
      return sent;
    }

    it('should send one take until the user picks more', () => {
      component.selectModel(veo);
      expect(submittedCount()).toBe(1);
    });

    // Omni used to be held to one take, and picking it reset the count to 1.
    // The backend now makes one Omni interaction per take.
    it('should offer and send up to 4 takes on Omni', () => {
      component.selectModel(veo);
      component.selectNumberOfVideos(4);
      component.selectModel(omni);

      expect(submittedCount()).toBe(4);
    });
  });

  describe('restoring saved takes', () => {
    it('keeps more than one take on Omni after a reload', () => {
      const store = TestBed.inject(VideoStateService) as unknown as {
        getState: () => Record<string, unknown>;
      };
      const defaults = store.getState();
      store.getState = () => ({
        ...defaults,
        model: 'gemini-omni-1.2-flash',
        numberOfMedia: 4,
      });

      const reloadedFixture = TestBed.createComponent(VideoComponent);
      reloadedFixture.detectChanges();

      expect(
        reloadedFixture.componentInstance.searchRequest.numberOfMedia,
      ).toBe(4);
    });
  });

  describe('dropped and pasted files', () => {
    const veo = MODEL_CONFIGS.find(m => m.value === 'veo-3.1-generate-001')!;
    const file = (name: string, type = 'image/png') =>
      new File(['x'], name, {type});
    const asset = (f: File) =>
      ({
        id: parseInt(f.name),
        gcsUri: `gs://bucket/${f.name}`,
        mimeType: f.type,
        presignedUrl: `https://storage.test/${f.name}`,
      }) as SourceAssetResponseDto;
    const pngs = (n: number, from = 1) =>
      Array.from({length: n}, (_, i) => file(`${from + i}.png`));
    let uploadAsset: jasmine.Spy;

    /** Makes uploads wait until `land()` is called. */
    function holdUploads() {
      const pending: [File, Subject<SourceAssetResponseDto>][] = [];
      uploadAsset.and.callFake((f: File) => {
        const upload = new Subject<SourceAssetResponseDto>();
        pending.push([f, upload]);
        return upload;
      });
      return () => {
        for (const [f, upload] of pending.splice(0)) {
          upload.next(asset(f));
          upload.complete();
        }
      };
    }

    beforeEach(() => {
      useTestBedAppInjector();
      uploadAsset = spyOn(
        TestBed.inject(SourceAssetService),
        'uploadAsset',
      ).and.callFake((f: File) => of(asset(f)));
    });

    describe('as reference images', () => {
      beforeEach(() => {
        component.selectModel(veo);
        component.onModeChanged('Ingredients to Video');
      });

      // Every video model ships with a cap of 3, so a model with another
      // cap is the only way to tell the model's limit from a fixed 3.
      it('stop at the model limit, not a fixed 3', () => {
        const fiveRefs: GenerationModelConfig = {
          ...veo,
          value: 'five-refs',
          viewValue: 'Five Refs',
          capabilities: {...veo.capabilities, maxReferenceImages: 5},
        };
        component.generationModels = [...component.generationModels, fiveRefs];
        component.selectModel(fiveRefs);

        component.onReferenceFilesAdded(pngs(7));

        expect(uploadAsset).toHaveBeenCalledTimes(5);
        expect(component.referenceImages.map(r => r.sourceAssetId)).toEqual([
          1, 2, 3, 4, 5,
        ]);
      });

      it('clear the frames and save, as a picked reference does', () => {
        component.image1Preview = 'https://storage.test/start.png';
        const updateState = TestBed.inject(VideoStateService)
          .updateState as jasmine.Spy;
        updateState.calls.reset();

        component.onReferenceFilesAdded(pngs(1));

        expect(component.image1Preview).toBeNull();
        expect(updateState).toHaveBeenCalledWith(
          jasmine.objectContaining({
            referenceImages: [
              {sourceAssetId: 1, previewUrl: 'https://storage.test/1.png'},
            ],
          }),
        );
      });

      // The user moved on to frames while the reference uploaded; adding it
      // then would wipe the start frame they just picked.
      it('drop an upload that lands after the user left Ingredients to Video', () => {
        const land = holdUploads();
        component.onReferenceFilesAdded(pngs(1));
        component.onModeChanged('Frames to Video');
        component.image1Preview = 'https://storage.test/start.png';

        land();

        expect(component.referenceImages).toEqual([]);
        expect(component.image1Preview).toBe('https://storage.test/start.png');
      });
    });

    // A generation started before the upload lands would go out without it.
    describe('hold Generate until the upload lands', () => {
      const cases: [string, () => void][] = [
        [
          'a reference image',
          () => {
            component.onModeChanged('Ingredients to Video');
            component.onReferenceFilesAdded(pngs(1));
          },
        ],
        [
          'a start frame',
          () => {
            component.onModeChanged('Frames to Video');
            component.onSlotFileAdded({num: 1, file: file('1.png')});
          },
        ],
        [
          'a video to extend',
          () => {
            component.onModeChanged('Extend Video');
            component.onSlotFileAdded({
              num: 1,
              file: file('1.mp4', 'video/mp4'),
            });
          },
        ],
      ];
      for (const [name, add] of cases) {
        it(`for ${name}`, () => {
          component.selectModel(veo);
          const land = holdUploads();
          add();

          component.searchRequest.prompt = 'a fox';
          component.searchTerm();
          expect(startVeoGeneration)
            .withContext('pending')
            .not.toHaveBeenCalled();

          land();
          component.searchTerm();
          expect(startVeoGeneration).withContext('landed').toHaveBeenCalled();
        });
      }
    });

    it('upload to the active shared workspace, not My Workspace', () => {
      routeWithSharedWorkspaceActive(TestBed.inject(WorkspaceStateService));
      component.selectModel(veo);
      component.onModeChanged('Ingredients to Video');
      component.onReferenceFilesAdded(pngs(1));
      component.onModeChanged('Frames to Video');
      component.onSlotFileAdded({num: 1, file: file('9.png')});
      component.onModeChanged('Extend Video');
      component.onSlotFileAdded({num: 1, file: file('1.mp4', 'video/mp4')});

      expect(uploadAsset.calls.allArgs().map(args => args[2])).toEqual([
        SHARED_WORKSPACE_ID,
        SHARED_WORKSPACE_ID,
        SHARED_WORKSPACE_ID,
      ]);
    });

    it('open the cropper and take dropped videos in the active shared workspace, not My Workspace', () => {
      routeWithSharedWorkspaceActive(TestBed.inject(WorkspaceStateService));
      const cropper = spyOn(
        ImageCropperDialogComponent,
        'open',
      ).and.returnValue(of(undefined));
      const drop = (f: File) =>
        ({
          preventDefault: () => {},
          dataTransfer: {files: [f]},
        }) as unknown as DragEvent;
      component.selectModel(veo);

      component.openCropperDialog(file('crop.png'), 1);
      component.image1Preview = 'https://storage.test/start.png';
      component.onEditPromptImage({num: 1});
      component.onEditPromptReferenceImage({
        index: 0,
        ref: {sourceAssetId: 1, previewUrl: 'https://storage.test/ref.png'},
      });
      component.onReferenceImageDrop(drop(file('drop.png')));
      component.searchRequest.generationModel = MODEL_CONFIGS.find(
        m => (m.capabilities.maxReferenceVideos ?? 0) > 0,
      )!.value;
      component.onReferenceVideoDrop(drop(file('ref.mp4', 'video/mp4')));

      expect(
        cropper.calls.allArgs().map(([, data]) => data.targetWorkspaceId),
      ).toEqual([
        SHARED_WORKSPACE_ID,
        SHARED_WORKSPACE_ID,
        SHARED_WORKSPACE_ID,
        SHARED_WORKSPACE_ID,
      ]);
      expect(uploadAsset.calls.allArgs().map(args => args[2])).toEqual([
        SHARED_WORKSPACE_ID,
      ]);
    });

    describe('on a start or end slot', () => {
      it('upload an image into the slot it landed on', () => {
        component.onModeChanged('Frames to Video');

        component.onSlotFileAdded({num: 2, file: file('9.png')});

        expect(uploadAsset).toHaveBeenCalledOnceWith(
          jasmine.any(File),
          {assetType: AssetTypeEnum.GENERIC_IMAGE},
          1,
          null,
        );
        expect(component.image1Preview).toBeNull();
        expect(component.image2Preview).toBe('https://storage.test/9.png');
      });
    });

    it('tell the slots what they take in each mode', () => {
      const cases: [string, string][] = [
        ['Frames to Video', 'image/*'],
        ['Extend Video', 'video/mp4'],
        ['Concatenate Video', 'video/mp4'],
      ];
      for (const [mode, accept] of cases) {
        component.onModeChanged(mode);
        expect(component.slotAcceptTypes).withContext(mode).toBe(accept);
      }
    });
  });
});
