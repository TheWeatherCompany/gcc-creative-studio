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
import {ReactiveFormsModule, FormsModule} from '@angular/forms';
import {MatDialogModule, MatDialogRef} from '@angular/material/dialog';
import {MatSnackBar, MatSnackBarModule} from '@angular/material/snack-bar';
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
import {CUSTOM_ELEMENTS_SCHEMA, Injector} from '@angular/core';
import {of, Subject, throwError} from 'rxjs';
import {
  GenerationModelConfig,
  MODEL_CONFIGS,
} from '../common/config/model-config';
import {
  SourceAssetResponseDto,
  SourceAssetService,
} from '../common/services/source-asset.service';
import {setAppInjector} from '../app-injector';
import {NotificationService} from '../common/services/notification.service';
import {AssetTypeEnum} from '../admin/source-assets-management/source-asset.model';

import {VideoComponent} from './video.component';
import {SearchService} from '../services/search/search.service';
import {WorkspaceStateService} from '../services/workspace/workspace-state.service';
import {VideoStateService} from '../services/video-state.service';
import {GalleryService} from '../gallery/gallery.service';
import {GalleryItem} from '../common/models/gallery-item.model';
import {reuseNavigation} from '../gallery/generations-feed/feed-navigation';

describe('VideoComponent', () => {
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
            startVeoGeneration,
            getVeoMediaItem,
          },
        },
        {
          provide: WorkspaceStateService,
          useValue: {
            getActiveWorkspaceId: () => 1,
          },
        },
        {
          provide: VideoStateService,
          useValue: {
            // The real defaults, so the tests see what a new user gets.
            getState: () => new VideoStateService().getState(),
            updateState: jasmine.createSpy('updateState'),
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
      expect(component.maxOutputs).withContext('picker limit').toBe(4);
      expect(submittedCount()).toBe(4);
    });
  });

  describe('model choice for reference inputs', () => {
    const model = (value: string) =>
      MODEL_CONFIGS.find(m => m.value === value)!;
    const omni = model('gemini-omni-1.1-flash-preview');
    const veo = model('veo-3.1-generate-001');

    /** Attaches a reference through the same selector dialog the UI opens. */
    function attach(kind: 'image' | 'video'): void {
      const picked = {id: 7, gcsUri: 'gs://bucket/ref', presignedUrl: 'url'};
      const open = component.dialog.open as jasmine.Spy;
      (jasmine.isSpy(open)
        ? open
        : spyOn(component.dialog, 'open')
      ).and.returnValue({
        afterClosed: () => of(picked),
      } as unknown as MatDialogRef<unknown>);
      if (kind === 'image') {
        component.openImageSelectorForReference();
      } else {
        component.openVideoSelectorForReference();
      }
    }

    function submit(): void {
      component.searchRequest.prompt = 'a test prompt';
      component.searchTerm();
    }

    beforeEach(() => {
      component.selectModel(veo);
      component.currentMode = 'Ingredients to Video';
    });

    // Veo 3.1 takes reference images. Adding one used to switch to Omni,
    // which is 720p only, with nothing but a snackbar to say so.
    it('should keep Veo when a reference image is added', () => {
      attach('image');

      expect(component.searchRequest.generationModel).toBe(veo.value);
      expect(component.modelNotice).toBeNull();
      submit();
      const sent = startVeoGeneration.calls.mostRecent().args[0];
      expect(sent.generationModel).toBe(veo.value);
      expect(sent.referenceImages?.length).toBe(1);
    });

    it('should switch to Omni with a notice by the model picker for a reference video', () => {
      attach('video');

      expect(component.searchRequest.generationModel).toBe(omni.value);
      expect(component.modelNotice?.blocking).toBeFalse();
      expect(component.modelNotice?.text).toContain(veo.viewValue);
      expect(component.modelNotice?.text).toContain(omni.viewValue);
    });

    // Vertex rejects reference images on Veo 3.1 Lite, but the backend queues
    // the job, so it only failed later in the worker.
    it('should move off Veo 3.1 Lite when a reference image is added', () => {
      const lite = model('veo-3.1-lite-generate-001');
      component.selectModel(lite);
      attach('image');

      expect(component.searchRequest.generationModel).not.toBe(lite.value);
      expect(component.modelNotice?.blocking).toBeFalse();
      expect(component.modelNotice?.text).toContain(lite.viewValue);
      submit();
      const sent = startVeoGeneration.calls.mostRecent().args[0];
      expect(sent.generationModel).not.toBe(lite.value);
      expect(sent.referenceImages?.length).toBe(1);
    });

    // Omni has no resolution picker, so a 4K pick carried over from Veo was
    // sent as is and the backend rejected it, despite the 720p notice.
    it('should send 1K after a switch to Omni from a 4K Veo pick', () => {
      component.onResolutionChanged('4K');
      attach('video');
      submit();

      const sent = startVeoGeneration.calls.mostRecent().args[0];
      expect(sent.generationModel).toBe(omni.value);
      expect(sent.resolution).toBe('1K');
    });

    // Veo's backend path accepts a reference video but never sends it, so the
    // user would get a generation that silently ignored their reference.
    it('should block, not switch, when the picked model cannot take the reference', () => {
      component.selectModel(omni);
      attach('video');
      component.selectModel(veo);

      submit();

      expect(startVeoGeneration).not.toHaveBeenCalled();
      expect(component.searchRequest.generationModel).toBe(veo.value);
      expect(component.modelNotice?.blocking).toBeTrue();
    });
  });

  // The feed's Reuse passes uploaded start and end frames as asset ids. The
  // request only carries those in Frames to Video, so without the mode switch
  // the reused generation ran as text to video with no frames.
  it('sends the start and end frames of a reused generation that were uploaded assets', () => {
    const asset = (assetId: number, role: string) => ({
      assetId,
      role,
      presignedUrl: `https://storage.test/asset-${assetId}.png`,
    });
    const row = {
      id: 7,
      model: 'veo-3.1-generate-001',
      mimeType: 'video/mp4',
      aspectRatio: '16:9',
      metadata: {originalPrompt: 'a fox in the snow'},
    } as unknown as GalleryItem;
    const detail = {
      ...row,
      enrichedSourceAssets: [asset(11, 'start_frame'), asset(12, 'end_frame')],
    } as unknown as GalleryItem;

    (
      component as unknown as {applyRemixState(state: unknown): void}
    ).applyRemixState(reuseNavigation(row, detail)!.remixState);
    component.searchTerm();

    expect(startVeoGeneration).toHaveBeenCalledOnceWith(
      jasmine.objectContaining({
        prompt: 'a fox in the snow',
        startImageAssetId: {id: 11, type: 'source_asset'},
        endImageAssetId: {id: 12, type: 'source_asset'},
      }),
    );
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
      setAppInjector(TestBed.inject(Injector));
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

    describe('on a start or end slot', () => {
      it('upload an image into the slot it landed on', () => {
        component.onModeChanged('Frames to Video');

        component.onSlotFileAdded({num: 2, file: file('9.png')});

        expect(uploadAsset).toHaveBeenCalledOnceWith(jasmine.any(File), {
          assetType: AssetTypeEnum.GENERIC_IMAGE,
        });
        expect(component.image1Preview).toBeNull();
        expect(component.image2Preview).toBe('https://storage.test/9.png');
      });

      // Two videos left over from Concatenate, then Text to Video from the
      // menu, which clears nothing. Moving on to Frames to Video, from the
      // menu or from a paste, must drop both videos without passing through
      // Extend Video, which clears the prompt.
      const leftoverCases: [string, () => void, string | null][] = [
        ['from the menu', () => {}, null],
        [
          'from a paste',
          () => component.onSlotFileAdded({num: 1, file: file('3.png')}),
          'https://storage.test/3.png',
        ],
        [
          'from a paste whose upload fails',
          () => {
            uploadAsset.and.returnValue(throwError(() => ({status: 500})));
            component.onSlotFileAdded({num: 1, file: file('3.png')});
          },
          null,
        ],
      ];
      for (const [name, afterSwitch, start] of leftoverCases) {
        it(`move on to Frames to Video ${name} with no old video and the prompt kept`, () => {
          component.onModeChanged('Concatenate Video');
          component.onSlotFileAdded({num: 1, file: file('1.mp4', 'video/mp4')});
          component.onSlotFileAdded({num: 2, file: file('2.mp4', 'video/mp4')});
          expect([component.image1Preview, component.image2Preview])
            .withContext('two leftover videos')
            .toEqual([
              'https://storage.test/1.mp4',
              'https://storage.test/2.mp4',
            ]);
          component.onModeChanged('Text to Video');
          component.onPromptChanged('a fox in the snow');
          const notices = spyOn(TestBed.inject(NotificationService), 'show');

          component.onModeChanged('Frames to Video');
          afterSwitch();

          expect(component.currentMode).toBe('Frames to Video');
          expect(component.searchRequest.prompt).toBe('a fox in the snow');
          expect(component.image1Preview).withContext('start').toBe(start);
          expect(component.image2Preview).withContext('end').toBeNull();
          expect(
            notices.calls
              .allArgs()
              .map(a => a[0] as string)
              .filter(m => /Extend Mode|Concatenate Mode/.test(m)),
          ).toEqual([]);
        });
      }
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

  describe('Omni 1.2 Flash', () => {
    const model = (value: string) =>
      MODEL_CONFIGS.find(m => m.value === value)!;
    const omni11 = model('gemini-omni-1.1-flash-preview');
    const omni12 = model('gemini-omni-1.2-flash');
    const veo = model('veo-3.1-generate-001');
    const sentRequest = () => startVeoGeneration.calls.mostRecent().args[0];

    function submit(): void {
      component.searchRequest.prompt = 'a test prompt';
      component.searchTerm();
    }

    /** Answers the selector dialog with `picked`, as a user's pick would. */
    function pick(picked: unknown): void {
      const open = component.dialog.open as jasmine.Spy;
      (jasmine.isSpy(open)
        ? open
        : spyOn(component.dialog, 'open')
      ).and.returnValue({
        afterClosed: () => of(picked),
      } as unknown as MatDialogRef<unknown>);
    }
    const asset = (mimeType: string) => ({
      id: 7,
      gcsUri: 'gs://bucket/x',
      mimeType,
      presignedUrl: 'url',
    });

    // Each input that takes 15s off the table, added the way the page adds it.
    const capped: [string, () => void][] = [
      [
        'a reference image',
        () => {
          component.currentMode = 'Ingredients to Video';
          pick(asset('image/png'));
          component.openImageSelectorForReference();
        },
      ],
      [
        'a reference video',
        () => {
          component.currentMode = 'Ingredients to Video';
          pick(asset('video/mp4'));
          component.openVideoSelectorForReference();
        },
      ],
      [
        'an end frame asset',
        () => {
          component.currentMode = 'Frames to Video';
          pick(asset('image/png'));
          component.openImageSelector(2);
        },
      ],
      [
        'an end frame from the gallery',
        () => {
          component.currentMode = 'Frames to Video';
          pick({
            mediaItem: {id: 9, mimeType: 'image/png', presignedUrls: ['u']},
            selectedIndex: 0,
          });
          component.openImageSelector(2);
        },
      ],
      [
        'a video to extend',
        () => {
          pick(asset('video/mp4'));
          component.openImageSelector(1);
        },
      ],
    ];

    beforeEach(() => {
      setAppInjector(TestBed.inject(Injector));
      component.selectModel(omni12);
      component.onDurationChanged(15);
    });

    it('should list 1.1 first, so remix and Edit with Omni stay on 1.1', () => {
      (
        component as unknown as {applyRemixState(state: unknown): void}
      ).applyRemixState({generationModel: 'gemini-omni', isOmniMode: true});
      expect(component.searchRequest.generationModel).toBe(omni11.value);
    });

    it('should send 15s with no inputs, or with a start frame alone', () => {
      submit();
      expect(sentRequest().durationSeconds).withContext('text').toBe(15);

      component.currentMode = 'Frames to Video';
      pick(asset('image/png'));
      component.openImageSelector(1);
      expect(component.searchRequest.durationSeconds).toBe(15);
      submit();
      expect(sentRequest().generationModel).toBe(omni12.value);
      expect(sentRequest().durationSeconds).withContext('start frame').toBe(15);
    });

    for (const [input, attach] of capped) {
      // The user sees the button move when the input lands, not at Generate.
      it(`should move a 15s pick to 10s as soon as ${input} is added`, () => {
        attach();

        expect(component.searchRequest.durationSeconds).toBe(10);
        expect(
          TestBed.inject(VideoStateService).updateState,
        ).toHaveBeenCalledWith(jasmine.objectContaining({durationSeconds: 10}));
      });

      // A saved 15s comes back with the saved inputs, and nothing saves before
      // the user hits Generate.
      it(`should send 10s, not a restored 15s, with ${input}`, () => {
        attach();
        component.searchRequest.durationSeconds = 15;

        submit();

        expect(sentRequest().durationSeconds).toBe(10);
      });
    }

    // Slot 1 holding a video flips the page to Extend Video, so only restored
    // state can have both at once; the request still sends it as a source video.
    it('should cap a video start frame kept in Frames to Video', () => {
      component.currentMode = 'Frames to Video';
      (component as unknown as {_input1IsVideo: boolean})._input1IsVideo = true;
      component.saveState();
      expect(component.searchRequest.durationSeconds).toBe(10);
    });

    // A reference left over from Ingredients to Video is not sent, so it must
    // not shorten a text request.
    it('should keep 15s when the reference is not sent in this mode', () => {
      component.currentMode = 'Ingredients to Video';
      pick(asset('image/png'));
      component.openImageSelectorForReference();
      expect(component.referenceImages.length).toBe(1);
      component.onModeChanged('Text to Video');
      component.onDurationChanged(15);

      submit();

      expect(sentRequest().durationSeconds).toBe(15);
      expect(sentRequest().referenceImages).toBeUndefined();
    });

    // The feed composer shares the saved state and offers 15s for its text
    // requests, while this page restores the inputs that cap 1.2 at 10s.
    it('should show 10s, not a 15s left by the feed composer, on restore', () => {
      const saved = {
        ...new VideoStateService().getState(),
        model: omni12.value,
        durationSeconds: 15,
        mode: 'Ingredients to Video',
        referenceImages: [{previewUrl: 'x', sourceAssetId: 1}],
      };
      (
        TestBed.inject(VideoStateService) as {getState: () => unknown}
      ).getState = () => saved;

      (component as unknown as {restoreState(): void}).restoreState();

      expect(component.searchRequest.durationSeconds).toBe(10);
    });

    it('should keep a duration that still fits when an input is added', () => {
      component.onDurationChanged(6);
      capped[0][1]();
      expect(component.searchRequest.durationSeconds).toBe(6);
    });

    // Every path to another model ends in selectModel, so the pick has to
    // follow the model, not only the picker.
    it('should send at most 10s when Edit with Omni switches 1.2 at 15s to 1.1', () => {
      component.handleEditWithOmni({
        mediaItem: {
          id: 5,
          model: omni11.value,
          presignedThumbnailUrls: ['t'],
        } as never,
        selectedIndex: 0,
      });

      expect(component.searchRequest.generationModel).toBe(omni11.value);
      expect(component.searchRequest.durationSeconds).toBe(10);
      submit();
      expect(sentRequest().durationSeconds).toBe(10);
    });

    describe('the default Omni model', () => {
      beforeEach(() => component.selectModel(veo));

      it('should be where Edit with Omni lands for an item no Omni model made', () => {
        component.handleEditWithOmni({
          mediaItem: {
            id: 5,
            model: 'veo-3.1-generate-001',
            presignedThumbnailUrls: ['t'],
          } as never,
          selectedIndex: 0,
        });

        expect(component.searchRequest.generationModel).toBe(omni12.value);
      });

      it('should be where Veo 3.0 goes when an image is attached', () => {
        component.searchRequest.generationModel = 'veo-3.0-generate-001';
        component.startImageAssetId = 7;

        submit();

        expect(component.searchRequest.generationModel).toBe(omni12.value);
        expect(startVeoGeneration).not.toHaveBeenCalled();
      });

      it('should be where Veo 3.0 goes when a video is attached', () => {
        component.searchRequest.generationModel = 'veo-3.0-generate-001';
        pick(asset('video/mp4'));

        component.openImageSelector(1);

        expect(component.searchRequest.generationModel).toBe(omni12.value);
      });
    });

    // The backend sends the parent back as input on a multi-turn edit, so a
    // parent caps 1.2 at 10s for as long as it is sent.
    it('should cap 1.2 at 10s while Edit with Omni has its parent as the reference', () => {
      component.handleEditWithOmni({
        mediaItem: {id: 5, presignedThumbnailUrls: ['t']} as never,
        selectedIndex: 0,
      });
      component.selectModel(omni12);
      fixture.detectChanges();

      const box = fixture.nativeElement.querySelector('app-flow-prompt-box');
      expect(box.hasSourceVideoInput).withContext('offered list').toBeTrue();
      component.onDurationChanged(15);
      expect(component.searchRequest.durationSeconds).toBe(10);
      submit();
      expect(sentRequest().generationModel).toBe(omni12.value);
      expect(sentRequest().parentMediaItemId).toBe(5);
      expect(sentRequest().durationSeconds).toBe(10);
    });

    // Vertex refuses an edit that differs in length from the video it edits,
    // so the page shows and sends the parent's length, whichever way it got
    // there: the lightbox here has the item, the feed and the detail page
    // only name it.
    describe('the duration of an edit', () => {
      const parent = (seconds: number, model = omni12.value, id = 5) =>
        ({
          id,
          model,
          durationSeconds: seconds,
          presignedThumbnailUrls: ['t'],
        }) as never;
      const remix = (model = omni12.value) =>
        (
          component as unknown as {applyRemixState(state: unknown): void}
        ).applyRemixState({
          generationModel: model,
          isOmniMode: true,
          parentMediaItemId: 5,
          parentMediaIndex: 0,
          referenceVideo: {id: 5, type: 'media_item', index: 0},
        });
      const locked = () => {
        fixture.detectChanges();
        return fixture.nativeElement.querySelector('app-flow-prompt-box')
          .lockedDuration;
      };

      it('should show and send the length of the item the lightbox hands over', () => {
        component.handleEditWithOmni({mediaItem: parent(15), selectedIndex: 0});

        expect(getVeoMediaItem).not.toHaveBeenCalled();
        expect(component.searchRequest.durationSeconds).toBe(15);
        expect(locked()).toBe(15);
        // Nothing the page does can move it while the edit lasts.
        component.onDurationChanged(8);
        submit();
        expect(sentRequest().parentMediaItemId).toBe(5);
        expect(sentRequest().durationSeconds).toBe(15);
      });

      it('should lock a 4s item on 1.1 at 4s whatever was picked', () => {
        component.onDurationChanged(8);
        component.handleEditWithOmni({
          mediaItem: parent(4, omni11.value),
          selectedIndex: 0,
        });

        expect(locked()).toBe(4);
        submit();
        expect(sentRequest().durationSeconds).toBe(4);
      });

      it('should read the item when the lightbox hands over one with no duration', () => {
        getVeoMediaItem.and.returnValue(of({durationSeconds: 12}));

        component.handleEditWithOmni({
          mediaItem: {id: 5, model: omni12.value} as never,
          selectedIndex: 0,
        });

        expect(getVeoMediaItem).toHaveBeenCalledOnceWith(5);
        expect(locked()).toBe(12);
      });

      // The feed and the detail page navigate with no duration.
      describe('read from the item when only its ID is known', () => {
        let answer: Subject<{durationSeconds?: number}>;
        beforeEach(() => {
          answer = new Subject();
          getVeoMediaItem.and.returnValue(answer);
          component.onDurationChanged(8);
        });

        it('should not hold Generate back, then show and send the length when it arrives', () => {
          remix();
          expect(getVeoMediaItem).toHaveBeenCalledOnceWith(5);
          expect(locked()).toBeNull();
          submit();
          expect(sentRequest().parentMediaItemId).toBe(5);
          expect(sentRequest().durationSeconds).toBe(8);

          answer.next({durationSeconds: 15});

          expect(locked()).toBe(15);
          expect(component.searchRequest.durationSeconds).toBe(15);
          submit();
          expect(sentRequest().durationSeconds).toBe(15);
          expect(
            TestBed.inject(VideoStateService).updateState,
          ).toHaveBeenCalledWith(
            jasmine.objectContaining({durationSeconds: 15}),
          );
        });

        it('should apply over the pick restored from the saved state', () => {
          const saved = {
            ...new VideoStateService().getState(),
            model: omni12.value,
            durationSeconds: 6,
          };
          (
            TestBed.inject(VideoStateService) as {getState: () => unknown}
          ).getState = () => saved;
          (component as unknown as {restoreState(): void}).restoreState();
          remix();

          answer.next({durationSeconds: 12});

          expect(component.searchRequest.durationSeconds).toBe(12);
          expect(locked()).toBe(12);
        });

        it('should be dropped when the edit ended before it arrived', () => {
          remix();
          component.clearReferenceVideo(new Event('click'));

          answer.next({durationSeconds: 15});

          expect(locked()).toBeNull();
          expect(component.searchRequest.durationSeconds).toBe(8);
          component.referenceVideo = {
            id: 5,
            type: 'media_item',
            previewUrl: '',
            index: 0,
          };
          component.currentMode = 'Ingredients to Video';
          submit();
          expect(sentRequest().parentMediaItemId).toBeUndefined();
          expect(sentRequest().durationSeconds).toBe(8);
        });

        it('should be dropped when another item is being edited by then', () => {
          remix();
          component.handleEditWithOmni({
            mediaItem: parent(6, omni12.value, 9),
            selectedIndex: 0,
          });

          answer.next({durationSeconds: 15});

          expect(locked()).toBe(6);
          expect(component.searchRequest.durationSeconds).toBe(6);
        });
      });

      it('should leave the edit unlocked when the read fails or has no duration', () => {
        getVeoMediaItem.and.returnValue(throwError(() => new Error('down')));
        remix();
        expect(locked()).toBeNull();

        getVeoMediaItem.and.returnValue(of({durationSeconds: null}));
        remix();
        expect(locked()).toBeNull();
        submit();
        expect(sentRequest().parentMediaItemId).toBe(5);
      });

      it('should not lock a length the model does not offer', () => {
        component.handleEditWithOmni({mediaItem: parent(5), selectedIndex: 0});
        expect(locked()).withContext('5s on 1.2').toBeNull();

        component.handleEditWithOmni({
          mediaItem: parent(15, omni11.value),
          selectedIndex: 0,
        });
        expect(locked()).withContext('15s on 1.1').toBeNull();
        expect(component.searchRequest.durationSeconds).toBe(10);
      });

      it('should unlock when a reference image ends the edit, and the ordinary cap applies', () => {
        component.handleEditWithOmni({mediaItem: parent(15), selectedIndex: 0});
        expect(locked()).toBe(15);

        capped[0][1]();

        expect(locked()).toBeNull();
        expect(component.searchRequest.durationSeconds).toBe(10);
        submit();
        expect(sentRequest().parentMediaItemId).toBeUndefined();
        expect(sentRequest().durationSeconds).toBe(10);
      });

      it('should unlock when the reference video is removed, and offer every length again', () => {
        component.handleEditWithOmni({mediaItem: parent(15), selectedIndex: 0});

        component.clearReferenceVideo(new Event('click'));
        component.onDurationChanged(6);

        expect(locked()).toBeNull();
        submit();
        expect(sentRequest().durationSeconds).toBe(6);
      });

      it('should read the item again for the next edit, not keep the last one', () => {
        component.handleEditWithOmni({mediaItem: parent(15), selectedIndex: 0});
        getVeoMediaItem.and.returnValue(of({durationSeconds: 8}));

        remix();

        expect(getVeoMediaItem).toHaveBeenCalledOnceWith(5);
        expect(locked()).toBe(8);
      });

      it('should not carry a length over to the next edit of an item with none', () => {
        component.handleEditWithOmni({mediaItem: parent(15), selectedIndex: 0});
        component.handleEditWithOmni({
          mediaItem: {id: 9, model: omni12.value} as never,
          selectedIndex: 0,
        });

        expect(locked()).toBeNull();
      });
    });

    // The backend continues a parent that comes with a request, so it must
    // go only with the edit it belongs to, not with a later generation.
    describe('the parent item after the edit', () => {
      beforeEach(() => {
        component.handleEditWithOmni({
          mediaItem: {id: 5, presignedThumbnailUrls: ['t']} as never,
          selectedIndex: 1,
        });
        component.selectModel(omni12);
        submit();
        expect(sentRequest().parentMediaItemId).withContext('edit').toBe(5);
        expect(sentRequest().parentMediaIndex).withContext('edit').toBe(1);
      });

      function expectNoParent(): void {
        submit();
        expect(sentRequest().parentMediaItemId).toBeUndefined();
        expect(sentRequest().parentMediaIndex).toBeUndefined();
      }

      it('should not be sent once the reference video is cleared, and 15s is allowed again', () => {
        component.clearReferenceVideo(new Event('click'));
        component.onDurationChanged(15);

        expectNoParent();
        expect(sentRequest().durationSeconds).toBe(15);
      });

      it('should not be sent once another video replaces the reference', () => {
        pick(asset('video/mp4'));
        component.openVideoSelectorForReference();

        expectNoParent();
        expect(sentRequest().referenceVideo.type).toBe('source_asset');
      });

      it('should not be sent after leaving Ingredients to Video, nor when coming back', () => {
        component.onModeChanged('Text to Video');
        expectNoParent();

        component.onModeChanged('Ingredients to Video');
        expectNoParent();
      });

      // Picking the same take again starts a new reference, not the edit.
      const pickParentTakeAgain = () => {
        pick({
          mediaItem: {id: 5, presignedThumbnailUrls: ['a', 'b']},
          selectedIndex: 1,
        });
        component.openVideoSelectorForReference();
      };

      it('should not come back when the cleared reference is picked again', () => {
        component.clearReferenceVideo(new Event('click'));
        pickParentTakeAgain();

        expect(component.referenceVideo?.id).toBe(5);
        expectNoParent();
      });

      it('should not come back when the replaced reference is swapped back', () => {
        pick(asset('video/mp4'));
        component.openVideoSelectorForReference();
        pickParentTakeAgain();

        expect(component.referenceVideo?.id).toBe(5);
        expectNoParent();
      });

      it('should not be sent when the reference is no longer the parent, however it changed', () => {
        component.referenceVideo = {
          id: 9,
          type: 'media_item',
          previewUrl: '',
          index: 1,
        };

        expectNoParent();
      });

      it('should not be sent when the reference is another take of the parent', () => {
        component.referenceVideo = {
          id: 5,
          type: 'media_item',
          previewUrl: '',
          index: 0,
        };

        expectNoParent();
      });

      it('should not be sent when the mode is not Ingredients to Video, however it got there', () => {
        component.currentMode = 'Frames to Video';

        expectNoParent();
      });

      it('should not cap 1.2 at 10s once the parent is not sent', () => {
        component.currentMode = 'Text to Video';
        fixture.detectChanges();

        const box = fixture.nativeElement.querySelector('app-flow-prompt-box');
        expect(box.hasSourceVideoInput).toBeFalse();
        component.onDurationChanged(15);
        expectNoParent();
        expect(sentRequest().durationSeconds).toBe(15);
      });

      it('should not be sent after the inputs are reset', () => {
        (
          component as unknown as {applyRemixState(state: unknown): void}
        ).applyRemixState({prompt: 'a remix'});

        expectNoParent();
      });
    });

    // The backend continues a take's interaction only on the model that made
    // it, and only for the take the request names.
    it('should send the take and open on 1.2 for an item made by 1.2, still capped at 10s', () => {
      component.selectModel(veo);

      component.handleEditWithOmni({
        mediaItem: {
          id: 5,
          model: omni12.value,
          presignedThumbnailUrls: ['t0', 't1'],
        } as never,
        selectedIndex: 1,
      });
      component.onDurationChanged(15);
      submit();

      expect(sentRequest().generationModel).toBe(omni12.value);
      expect(sentRequest().parentMediaItemId).toBe(5);
      expect(sentRequest().parentMediaIndex).toBe(1);
      expect(sentRequest().referenceVideo.index).toBe(1);
      expect(sentRequest().durationSeconds).toBe(10);
    });

    it('should open on 1.1 for an item made by 1.1', () => {
      component.handleEditWithOmni({
        mediaItem: {id: 5, model: omni11.value} as never,
        selectedIndex: 0,
      });
      submit();

      expect(sentRequest().generationModel).toBe(omni11.value);
      expect(sentRequest().parentMediaIndex).toBe(0);
    });

    it('should send the take and model that a gallery remix carries', () => {
      const remix = (state: unknown) =>
        (
          component as unknown as {applyRemixState(state: unknown): void}
        ).applyRemixState(state);

      remix({
        generationModel: omni12.value,
        isOmniMode: true,
        parentMediaItemId: 5,
        parentMediaIndex: 2,
        referenceVideo: {id: 5, type: 'media_item', index: 2},
      });
      submit();
      expect(sentRequest().generationModel).toBe(omni12.value);
      expect(sentRequest().parentMediaIndex).toBe(2);
      expect(sentRequest().durationSeconds).toBe(10);

      // The bare prefix still resolves to 1.1, and no take means take 0.
      remix({
        generationModel: 'gemini-omni',
        isOmniMode: true,
        parentMediaItemId: 5,
        referenceVideo: {id: 5, type: 'media_item', index: 0},
      });
      submit();
      expect(sentRequest().generationModel).toBe(omni11.value);
      expect(sentRequest().parentMediaIndex).toBe(0);
    });

    it('should send no take when there is no parent item', () => {
      submit();

      expect(sentRequest().parentMediaItemId).toBeUndefined();
      expect(sentRequest().parentMediaIndex).toBeUndefined();
    });

    // The backend continues an edit only when nothing else is attached, so
    // the page must not call it an edit, nor send the parent, until then.
    describe('an edit with other references attached', () => {
      const snackbar = () =>
        spyOn(
          (component as unknown as {_snackBar: MatSnackBar})._snackBar,
          'open',
        );
      const edit = () =>
        component.handleEditWithOmni({
          mediaItem: {id: 5, model: omni11.value} as never,
          selectedIndex: 0,
        });

      beforeEach(() => component.selectModel(omni11));

      it('should not send the parent while a reference image is attached, and say so', () => {
        const open = snackbar();
        pick(asset('image/png'));
        component.currentMode = 'Ingredients to Video';
        component.openImageSelectorForReference();

        edit();
        submit();

        expect(sentRequest().parentMediaItemId).toBeUndefined();
        expect(sentRequest().referenceImages.length).toBe(1);
        expect(open.calls.mostRecent().args[0]).toContain('Remove them');

        component.clearReferenceImage(0, new MouseEvent('click'));
        submit();
        expect(sentRequest().parentMediaItemId).toBe(5);
      });

      it('should not send the parent while a reference audio is attached', () => {
        const open = snackbar();
        component.currentMode = 'Ingredients to Video';
        component.referenceAudio = {id: 4, type: 'source_asset', name: 'a'};

        edit();
        submit();

        expect(sentRequest().parentMediaItemId).toBeUndefined();
        expect(sentRequest().referenceAudio.id).toBe(4);
        expect(open.calls.mostRecent().args[0]).toContain('Remove them');

        component.clearReferenceAudio(new Event('click'));
        submit();
        expect(sentRequest().parentMediaItemId).toBe(5);
      });

      it('should say it is an edit when nothing else is attached', () => {
        const open = snackbar();

        edit();

        expect(open.calls.mostRecent().args[0]).toContain(
          'Modifying current video',
        );
      });

      it('should not send the parent of a remix onto references restored from before, and say so', () => {
        const open = snackbar();
        const saved = {
          ...new VideoStateService().getState(),
          model: omni11.value,
          mode: 'Ingredients to Video',
          referenceImages: [{previewUrl: 'x', sourceAssetId: 1}],
        };
        (
          TestBed.inject(VideoStateService) as {getState: () => unknown}
        ).getState = () => saved;
        (component as unknown as {restoreState(): void}).restoreState();

        (
          component as unknown as {applyRemixState(state: unknown): void}
        ).applyRemixState({
          generationModel: omni11.value,
          isOmniMode: true,
          parentMediaItemId: 5,
          parentMediaIndex: 0,
          referenceVideo: {id: 5, type: 'media_item', index: 0},
        });
        submit();

        expect(sentRequest().parentMediaItemId).toBeUndefined();
        expect(open.calls.mostRecent().args[0]).toContain('Remove them');
      });
    });

    it('should move a pick the new model does not offer, on a model with no cap', () => {
      component.selectModel(veo);
      expect(component.searchRequest.durationSeconds).toBe(8);
    });

    describe('audio reference', () => {
      beforeEach(() => {
        component.currentMode = 'Ingredients to Video';
        component.referenceAudio = {id: 4, type: 'source_asset', name: 'a'};
      });

      it('should block an audio reference carried over from 1.1 instead of sending it', () => {
        component.selectModel(omni11);
        expect(component.modelNotice).toBeNull();

        component.selectModel(omni12);
        expect(component.modelNotice?.blocking).toBeTrue();
        expect(component.modelNotice?.text).toContain('reference audio');
        submit();
        expect(startVeoGeneration).not.toHaveBeenCalled();
      });

      it('should still send an audio reference on 1.1', () => {
        component.selectModel(omni11);
        submit();
        expect(sentRequest().referenceAudio).toEqual(
          jasmine.objectContaining({id: 4}),
        );
      });
    });
  });
});
