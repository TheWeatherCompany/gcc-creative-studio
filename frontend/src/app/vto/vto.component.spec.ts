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
import {MatStepperModule} from '@angular/material/stepper';
import {MatRadioModule} from '@angular/material/radio';
import {MatButtonModule} from '@angular/material/button';
import {MatIconModule} from '@angular/material/icon';
import {MatProgressSpinnerModule} from '@angular/material/progress-spinner';
import {MatDialogModule} from '@angular/material/dialog';
import {MatSnackBarModule} from '@angular/material/snack-bar';
import {NoopAnimationsModule} from '@angular/platform-browser/animations';
import {provideHttpClient} from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import {provideRouter} from '@angular/router';
import {CUSTOM_ELEMENTS_SCHEMA} from '@angular/core';
import {of} from 'rxjs';

import {VtoComponent} from './vto.component';
import {SearchService} from '../services/search/search.service';
import {VtoStateService} from '../services/vto-state.service';
import {WorkspaceStateService} from '../services/workspace/workspace-state.service';
import {GalleryService} from '../gallery/gallery.service';
import {SourceAssetService} from '../common/services/source-asset.service';
import {AssetScopeEnum} from '../admin/source-assets-management/source-asset.model';
import {NotificationService} from '../common/services/notification.service';
import {useTestBedAppInjector} from '../testing/app-injector.testing';
import {ROUTING_CASES} from '../testing/workspace-routing.testing';
import {FileDropDirective} from '../common/upload/file-drop.directive';
import {FilePasteDirective} from '../common/upload/file-paste.directive';

describe('VtoComponent', () => {
  let component: VtoComponent;
  let fixture: ComponentFixture<VtoComponent>;
  let uploadAsset: jasmine.Spy;
  let notifications: jasmine.SpyObj<NotificationService>;

  beforeEach(async () => {
    uploadAsset = jasmine.createSpy('uploadAsset');
    notifications = jasmine.createSpyObj('NotificationService', ['show']);
    await TestBed.configureTestingModule({
      declarations: [VtoComponent],
      imports: [
        ReactiveFormsModule,
        FormsModule,
        MatStepperModule,
        MatRadioModule,
        MatButtonModule,
        MatIconModule,
        MatProgressSpinnerModule,
        MatDialogModule,
        MatSnackBarModule,
        NoopAnimationsModule,
        FileDropDirective,
        FilePasteDirective,
      ],
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        provideRouter([]),
        {
          provide: SearchService,
          useValue: {
            activeVtoJob$: of(null),
            startVtoGeneration: jasmine
              .createSpy('startVtoGeneration')
              .and.returnValue(of({})),
            clearActiveVtoJob: jasmine.createSpy('clearActiveVtoJob'),
          },
        },
        {
          provide: VtoStateService,
          useValue: {
            getState: () => ({}),
            updateState: jasmine.createSpy('updateState'),
            resetState: jasmine.createSpy('resetState'),
          },
        },
        {
          provide: WorkspaceStateService,
          useValue: {
            getActiveWorkspaceId: () => 1,
            personalWorkspaceId: () => 1,
            getOutputWorkspaceId: () => 1,
            getReferencedGenerationWorkspaceParams: () => ({workspaceId: 1}),
          },
        },
        {provide: SourceAssetService, useValue: {uploadAsset}},
        {provide: NotificationService, useValue: notifications},
        {
          provide: GalleryService,
          useValue: {
            bulkDelete: jasmine.createSpy('bulkDelete').and.returnValue(of({})),
          },
        },
      ],
      schemas: [CUSTOM_ELEMENTS_SCHEMA],
    }).compileComponents();

    useTestBedAppInjector();
    fixture = TestBed.createComponent(VtoComponent);
    component = fixture.componentInstance;
    fixture.detectChanges();
    // Settle the initial asset load; `isLoading` also gates pasting.
    TestBed.inject(HttpTestingController)
      .expectOne(req => req.url.endsWith('/source_assets/vto-assets'))
      .flush({
        female_models: [],
        male_models: [],
        tops: [],
        bottoms: [],
        dresses: [],
        shoes: [],
      });
    fixture.detectChanges();
  });

  describe('dropping a photo', () => {
    function drop(f: File): void {
      const dt = new DataTransfer();
      dt.items.add(f);
      fixture.nativeElement.querySelector('.drop-zone').dispatchEvent(
        new DragEvent('drop', {
          dataTransfer: dt,
          bubbles: true,
          cancelable: true,
        }),
      );
    }

    it('uses it as the uploaded model', () => {
      uploadAsset.and.returnValue(
        of({id: 7, originalFilename: 'me.png', presignedUrl: 'u'}),
      );
      drop(new File(['x'], 'me.png', {type: 'image/png'}));
      expect(component.firstFormGroup.get('model')?.value).toEqual(
        jasmine.objectContaining({
          id: 'uploaded',
          inputLink: {sourceAssetId: 7},
        }),
      );
      expect(component.isLoading).toBeFalse();
    });

    it('says so when the file is not an image', () => {
      drop(new File(['x'], 'notes.pdf', {type: 'application/pdf'}));
      expect(uploadAsset).not.toHaveBeenCalled();
      expect(notifications.show.calls.mostRecent().args.slice(0, 2)).toEqual([
        "Can't use notes.pdf here.",
        'info',
      ]);
    });
  });

  describe('pasting a photo', () => {
    function paste(): void {
      const dt = new DataTransfer();
      dt.items.add(new File(['x'], 'image.png', {type: 'image/png'}));
      document.dispatchEvent(
        new ClipboardEvent('paste', {clipboardData: dt, cancelable: true}),
      );
    }

    beforeEach(() => {
      uploadAsset.and.returnValue(
        of({id: 7, originalFilename: 'me.png', presignedUrl: 'u'}),
      );
    });

    it('uploads it while the stepper is on the model step', () => {
      paste();
      expect(uploadAsset).toHaveBeenCalledTimes(1);
    });

    it('ignores it while another upload is in flight', () => {
      component.isLoading = true;
      fixture.detectChanges();
      paste();
      expect(uploadAsset).not.toHaveBeenCalled();
    });

    it('ignores it once the stepper has moved past the model step', () => {
      component.firstFormGroup.get('model')?.setValue({id: 'f1'});
      component.stepper.next();
      fixture.detectChanges();
      expect(component.stepper.selectedIndex).toBe(1);
      paste();
      expect(uploadAsset).not.toHaveBeenCalled();
    });
  });

  for (const c of ROUTING_CASES) {
    it(`sends tryOn to the output workspace with ${c.name} active`, () => {
      const searchService = TestBed.inject(SearchService) as any;
      c.route(TestBed.inject(WorkspaceStateService));
      component.firstFormGroup.get('model')?.setValue({
        id: 'model-1',
        name: 'Model',
        imageUrl: 'https://example.com/model.png',
        size: 'M',
        inputLink: {sourceAssetId: 101},
      });
      component.secondFormGroup.get('top')?.setValue({
        id: 'top-1',
        name: 'Shirt',
        imageUrl: 'https://example.com/shirt.png',
        type: 'top',
        inputLink: {sourceMediaItem: {mediaItemId: 202, mediaIndex: 0}},
      });

      component.tryOn();

      const payload =
        searchService.startVtoGeneration.calls.mostRecent().args[0];
      expect(payload.workspaceId).toBe(c.workspaceId);
      expect(payload.contextWorkspaceId).toBe(c.contextWorkspaceId);
      expect('parentMediaItemId' in payload).toBeFalse();
      expect(payload.personImage).toEqual({sourceAssetId: 101});
      expect(payload.topImage).toEqual({
        sourceMediaItem: {mediaItemId: 202, mediaIndex: 0},
      });
    });
  }

  it('should set parentMediaItemId when personImage references a sourceMediaItem', () => {
    const searchService = TestBed.inject(SearchService) as any;
    const workspaceStateService = TestBed.inject(WorkspaceStateService) as any;
    workspaceStateService.getReferencedGenerationWorkspaceParams = () => ({
      workspaceId: 11,
      contextWorkspaceId: 22,
    });
    component.firstFormGroup.get('model')?.setValue({
      id: 'model-2',
      name: 'Generated Model',
      imageUrl: 'https://example.com/model2.png',
      size: 'M',
      inputLink: {sourceMediaItem: {mediaItemId: 55, mediaIndex: 0}},
    });
    component.secondFormGroup.get('top')?.setValue({
      id: 'top-1',
      name: 'Shirt',
      imageUrl: 'https://example.com/shirt.png',
      type: 'top',
      inputLink: {sourceMediaItem: {mediaItemId: 202, mediaIndex: 0}},
    });

    component.tryOn();

    const payload = searchService.startVtoGeneration.calls.mostRecent().args[0];
    expect(payload.parentMediaItemId).toBe(55);
    expect(payload.personImage).toEqual({
      sourceMediaItem: {mediaItemId: 55, mediaIndex: 0},
    });
  });

  for (const c of ROUTING_CASES) {
    it(`uploads a dropped person image to the output workspace with ${c.name} active`, () => {
      c.route(TestBed.inject(WorkspaceStateService));
      uploadAsset.and.returnValue(
        of({id: 7, originalFilename: 'person.png', presignedUrl: 'u'}),
      );
      const file = new File(['img'], 'person.png', {type: 'image/png'});
      const dt = new DataTransfer();
      dt.items.add(file);

      fixture.nativeElement.querySelector('.drop-zone').dispatchEvent(
        new DragEvent('drop', {
          dataTransfer: dt,
          bubbles: true,
          cancelable: true,
        }),
      );

      expect(uploadAsset).toHaveBeenCalledOnceWith(
        file,
        {assetType: undefined, scope: AssetScopeEnum.PRIVATE},
        c.workspaceId,
        null,
      );
    });
  }
});
