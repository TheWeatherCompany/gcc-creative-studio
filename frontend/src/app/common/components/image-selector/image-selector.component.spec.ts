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

import {NO_ERRORS_SCHEMA} from '@angular/core';
import {ComponentFixture, TestBed} from '@angular/core/testing';
import {By} from '@angular/platform-browser';
import {
  MAT_DIALOG_DATA,
  MatDialog,
  MatDialogRef,
} from '@angular/material/dialog';
import {HttpErrorResponse} from '@angular/common/http';
import {of, throwError, Observable, Subject} from 'rxjs';
import {AssetTypeEnum} from '../../../admin/source-assets-management/source-asset.model';
import {
  FolderSelectionResult,
  GalleryFolderLocation,
} from '../../models/folder.model';
import {MediaItem} from '../../models/media-item.model';
import {
  SourceAssetResponseDto,
  SourceAssetService,
} from '../../services/source-asset.service';
import {WorkspaceRole} from '../../models/workspace-member.model';
import {WorkspaceScope} from '../../models/workspace.model';
import {UserService} from '../../services/user.service';
import {WorkspaceStateService} from '../../../services/workspace/workspace-state.service';
import {ImageCropperDialogComponent} from '../image-cropper-dialog/image-cropper-dialog.component';
import {StudioButtonComponent} from '../studio-button/studio-button.component';
import {
  ImageSelectorComponent,
  ImageSelectorDialogData,
  MediaItemSelection,
} from './image-selector.component';
import {MatSnackBar} from '@angular/material/snack-bar';
import {stubAppInjectorGet} from '../../../testing/app-injector.testing';
import {FileDropDirective} from '../../upload/file-drop.directive';
import {FilePasteDirective} from '../../upload/file-paste.directive';
const UPLOADED_ASSET: SourceAssetResponseDto = {
  id: 11,
  userId: '3',
  gcsUri: 'gs://bucket/a.png',
  originalFilename: 'a.png',
  mimeType: 'image/png',
  aspectRatio: '1:1',
  fileHash: 'hash',
  createdAt: '2026-01-01',
  updatedAt: '2026-01-01',
  presignedUrl: 'https://signed/a.png',
  presignedOriginalUrl: 'https://signed/a-original.png',
};

const SUMMER_LOCATION: GalleryFolderLocation = {
  folderId: 2,
  breadcrumbs: [
    {id: 1, name: 'Marketing', parentId: null},
    {id: 2, name: 'Summer', parentId: 1},
  ],
};

function buildSelection(
  mediaItem: Partial<MediaItem> & {itemType?: string},
): MediaItemSelection {
  return {mediaItem: mediaItem as MediaItem, selectedIndex: 0};
}

describe('ImageSelectorComponent', () => {
  let fixture: ComponentFixture<ImageSelectorComponent>;
  let component: ImageSelectorComponent;
  let dialogRefSpy: jasmine.SpyObj<MatDialogRef<ImageSelectorComponent>>;
  let sourceAssetServiceSpy: jasmine.SpyObj<SourceAssetService>;

  async function setup(data: ImageSelectorDialogData): Promise<void> {
    dialogRefSpy = jasmine.createSpyObj<MatDialogRef<ImageSelectorComponent>>(
      'MatDialogRef',
      ['close', 'addPanelClass'],
    );
    sourceAssetServiceSpy = jasmine.createSpyObj<SourceAssetService>(
      'SourceAssetService',
      ['uploadAsset', 'downloadExternalAsset'],
    );
    sourceAssetServiceSpy.uploadAsset.and.returnValue(of(UPLOADED_ASSET));

    await TestBed.configureTestingModule({
      declarations: [ImageSelectorComponent, StudioButtonComponent],
      providers: [
        {provide: MatDialogRef, useValue: dialogRefSpy},
        {provide: MAT_DIALOG_DATA, useValue: data},
        {provide: SourceAssetService, useValue: sourceAssetServiceSpy},
        {
          provide: MatDialog,
          useValue: jasmine.createSpyObj('MatDialog', ['open']),
        },
        {
          provide: UserService,
          useValue: {getUserDetails: () => ({email: 'me@example.com'})},
        },
      ],
      schemas: [NO_ERRORS_SCHEMA],
    }).compileComponents();

    fixture = TestBed.createComponent(ImageSelectorComponent);
    component = fixture.componentInstance;
    fixture.detectChanges();
  }

  const query = (selector: string): HTMLElement | null =>
    fixture.nativeElement.querySelector(selector);
  const buttonById = (id: string): StudioButtonComponent =>
    fixture.debugElement
      .query(By.css(`#${id}`))
      .injector.get(StudioButtonComponent);

  describe('media mode', () => {
    beforeEach(async () => {
      await setup({
        mimeType: 'image/*',
        assetType: AssetTypeEnum.GENERIC_IMAGE,
      });
    });

    it('keeps the upload controls, both tabs and the media title', () => {
      expect(component.isFolderMode).toBeFalse();
      expect(query('.selector-title')?.textContent).toContain('Select Media');
      expect(query('#image-selector-upload-btn')).not.toBeNull();
      expect(fixture.nativeElement.querySelectorAll('mat-tab').length).toBe(2);
      expect(query('.folder-footer')).toBeNull();
      expect(component.currentUserEmail).toBe('me@example.com');
    });

    it('closes with a mapped source asset on single selection', () => {
      component.onMediaItemSelected(
        buildSelection({
          id: 5,
          itemType: 'source_asset',
          userId: 3,
          gcsUris: ['gs://bucket/b.png'],
          presignedUrls: ['https://signed/b.png'],
          mimeType: 'image/png',
        } as Partial<MediaItem>),
      );
      expect(dialogRefSpy.close).toHaveBeenCalledWith(
        jasmine.objectContaining({
          id: 5,
          userId: '3',
          gcsUri: 'gs://bucket/b.png',
          presignedUrl: 'https://signed/b.png',
        }),
      );
    });

    it('closes with the raw selection for generated media', () => {
      const selection = buildSelection({id: 9});
      component.onMediaItemSelected(selection);
      expect(dialogRefSpy.close).toHaveBeenCalledWith(selection);
    });

    it('closes with the uploaded asset when uploading an image', () => {
      const file = new File(['x'], 'photo.png', {type: 'image/png'});
      component.handleFileSelect(file);
      expect(sourceAssetServiceSpy.uploadAsset).toHaveBeenCalledWith(
        file,
        {assetType: AssetTypeEnum.GENERIC_IMAGE},
        null,
        null,
      );
      expect(dialogRefSpy.close).toHaveBeenCalledWith(UPLOADED_ASSET);
      expect(component.isUploading).toBeFalse();
    });

    it('opens the cropper before uploading when cropping is enabled', () => {
      const cropSpy = spyOn(
        ImageCropperDialogComponent,
        'open',
      ).and.returnValue(of(UPLOADED_ASSET));
      component.shouldCrop = true;
      component.handleFileSelect(
        new File(['x'], 'photo.png', {type: 'image/png'}),
      );
      expect(cropSpy).toHaveBeenCalled();
      expect(dialogRefSpy.close).toHaveBeenCalledWith(UPLOADED_ASSET);
    });

    it('uploads videos directly', () => {
      const file = new File(['x'], 'clip.mp4', {type: 'video/mp4'});
      component.handleFileSelect(file);
      expect(sourceAssetServiceSpy.uploadAsset).toHaveBeenCalledWith(
        file,
        {},
        null,
        null,
      );
      expect(dialogRefSpy.close).toHaveBeenCalledWith(UPLOADED_ASSET);
    });

    it('rejects unsupported files', () => {
      const errorSpy = spyOn(console, 'error');
      component.handleFileSelect(
        new File(['x'], 'notes.txt', {type: 'text/plain'}),
      );
      expect(errorSpy).toHaveBeenCalled();
      expect(sourceAssetServiceSpy.uploadAsset).not.toHaveBeenCalled();
    });

    it('uploads the file picked from the file input', () => {
      const handleSpy = spyOn(component, 'handleFileSelect');
      const file = new File(['x'], 'photo.png', {type: 'image/png'});
      component.onFileInputChange({
        currentTarget: {files: [file], value: 'photo.png'},
      } as unknown as Event);
      expect(handleSpy).toHaveBeenCalledWith(file);
    });

    describe('dropping a link to an image from another page', () => {
      it('downloads it through the backend and uploads it', () => {
        const handleSpy = spyOn(component, 'handleFileSelect');
        const blob = new Blob(['x'], {type: 'image/png'});
        sourceAssetServiceSpy.downloadExternalAsset.and.returnValue(of(blob));

        component.onUriDropped('https://example.com/cat.png');

        expect(
          sourceAssetServiceSpy.downloadExternalAsset,
        ).toHaveBeenCalledWith('https://example.com/cat.png');
        const uploaded = handleSpy.calls.mostRecent().args[0];
        expect(uploaded.type).toBe('image/png');
        expect(component.isUploading).toBeFalse();
      });

      it('stops uploading and uploads nothing when the image cannot be downloaded', () => {
        spyOn(console, 'error');
        sourceAssetServiceSpy.downloadExternalAsset.and.returnValue(
          throwError(() => new Error('cors')),
        );

        component.onUriDropped('https://example.com/cat.png');

        expect(component.isUploading).toBeFalse();
        expect(sourceAssetServiceSpy.uploadAsset).not.toHaveBeenCalled();
      });
    });

    it('keeps the dialog open when the cropper is dismissed', () => {
      spyOn(ImageCropperDialogComponent, 'open').and.returnValue(of(undefined));
      component.shouldCrop = true;
      component.handleFileSelect(
        new File(['x'], 'photo.png', {type: 'image/png'}),
      );
      expect(dialogRefSpy.close).not.toHaveBeenCalled();
    });

    it('returns the accepted file types for each media type', () => {
      expect(component.getAcceptTypes()).toBe('image/*');
      component.data.mimeType = 'audio/*';
      expect(component.getAcceptTypes()).toContain('.mp3');
      component.data.mimeType = 'video/*';
      expect(component.getAcceptTypes()).toContain('.mp4');
      component.data.mimeType = null;
      expect(component.getAcceptTypes()).toContain('video/*');
    });

    it('closes with the picked asset', () => {
      component.onAssetSelected(UPLOADED_ASSET);
      expect(dialogRefSpy.close).toHaveBeenCalledWith(UPLOADED_ASSET);
    });
  });

  describe('media mode with multi-select', () => {
    beforeEach(async () => {
      await setup({
        mimeType: 'image/*',
        assetType: AssetTypeEnum.GENERIC_IMAGE,
        multiSelect: true,
        maxSelection: 2,
      });
    });

    it('keeps the dialog open on item click and closes with all selections', () => {
      const generated = buildSelection({id: 1});
      const uploaded = buildSelection({
        id: 2,
        itemType: 'source_asset',
      } as Partial<MediaItem>);
      const extra = buildSelection({id: 3});

      component.onMediaItemSelected(generated);
      expect(dialogRefSpy.close).not.toHaveBeenCalled();

      component.onMediaSelected(generated);
      component.onMediaSelected(uploaded);
      component.onMediaSelected(extra);
      expect(component.selectedMediaItems.size).toBe(2);
      fixture.detectChanges();
      expect(query('.selector-footer')).not.toBeNull();

      component.closeWithSelection();
      const closedWith = dialogRefSpy.close.calls.mostRecent().args[0];
      expect(Array.isArray(closedWith)).toBeTrue();
      expect((closedWith as unknown[]).length).toBe(2);
    });

    it('toggles a selected item off', () => {
      const generated = buildSelection({id: 1});
      component.onMediaSelected(generated);
      component.onMediaSelected(generated);
      expect(component.selectedMediaItems.size).toBe(0);
      component.closeWithSelection();
      expect(dialogRefSpy.close).not.toHaveBeenCalled();
    });
  });

  describe('folder mode', () => {
    beforeEach(async () => {
      await setup({
        mimeType: 'video/*',
        assetType: AssetTypeEnum.GENERIC_IMAGE,
        selectionTarget: 'folder',
        initialFolderId: 2,
      });
    });

    it('hides the upload controls, drop overlay and second tab', () => {
      fixture.detectChanges();

      expect(component.isFolderMode).toBeTrue();
      expect(component.initialFolderId).toBe(2);
      expect(query('.selector-title')?.textContent).toContain(
        'Select a Folder',
      );
      expect(query('#image-selector-upload-btn')).toBeNull();
      expect(query('mat-slide-toggle')).toBeNull();
      expect(query('.drop-overlay')).toBeNull();
      expect(fixture.nativeElement.querySelectorAll('mat-tab').length).toBe(1);
    });

    it('ignores pasted and dropped files, since a folder pick uploads nothing', () => {
      const select = spyOn(component, 'handleFileSelect');

      component.onFilesAdded([new File(['x'], 'a.png', {type: 'image/png'})]);

      expect(select).not.toHaveBeenCalled();
      expect(sourceAssetServiceSpy.uploadAsset).not.toHaveBeenCalled();
    });

    it('disables "Use this folder" at the root', () => {
      expect(component.canConfirmFolder()).toBeFalse();
      expect(query('#folder-selector-location')?.textContent).toContain(
        'All Media',
      );
      expect(buttonById('folder-selector-confirm-btn').disabled).toBeTrue();

      component.confirmFolderSelection();
      expect(dialogRefSpy.close).not.toHaveBeenCalled();
    });

    it('enables "Use this folder" once a folder is open', () => {
      component.onCurrentFolderChange(SUMMER_LOCATION);
      fixture.detectChanges();

      expect(component.canConfirmFolder()).toBeTrue();
      const location = query('#folder-selector-location');
      expect(location?.textContent).toContain('Marketing / Summer');
      expect(location?.title).toBe('Marketing / Summer');
      expect(buttonById('folder-selector-confirm-btn').disabled).toBeFalse();
    });

    it('closes with the current folder on confirm', () => {
      component.onCurrentFolderChange(SUMMER_LOCATION);
      fixture.detectChanges();

      query('#folder-selector-confirm-btn')?.click();

      const expected: FolderSelectionResult = {
        folderId: 2,
        folderName: 'Summer',
        path: 'Marketing / Summer',
      };
      expect(dialogRefSpy.close).toHaveBeenCalledWith(expected);
    });

    it('closes without a result on cancel', () => {
      query('#folder-selector-cancel-btn')?.click();
      expect(dialogRefSpy.close).toHaveBeenCalledWith();
    });

    it('ignores media clicks, selections, drops and uploads', () => {
      const selection = buildSelection({id: 1});
      component.onMediaItemSelected(selection);
      component.onMediaSelected(selection);
      component.handleFileSelect(
        new File(['x'], 'photo.png', {type: 'image/png'}),
      );
      const handleSpy = spyOn(component, 'handleFileSelect');
      component.onFilesAdded([new File(['x'], 'photo.png')]);

      expect(dialogRefSpy.close).not.toHaveBeenCalled();
      expect(component.selectedMediaItems.size).toBe(0);
      expect(sourceAssetServiceSpy.uploadAsset).not.toHaveBeenCalled();
      expect(handleSpy).not.toHaveBeenCalled();
    });
  });

  describe('workspace browse and upload destination toggles', () => {
    beforeEach(async () => {
      await setup({
        mimeType: 'image/*',
        assetType: AssetTypeEnum.GENERIC_IMAGE,
      });
    });

    it('defaults source and upload target to the active shared workspace and switches both cleanly', () => {
      const workspaceState = TestBed.inject(WorkspaceStateService);
      workspaceState.setWorkspaces([
        {
          id: 10,
          name: 'My Private Space',
          ownerId: 'user-1',
          scope: WorkspaceScope.PERSONAL,
          members: [],
          memberIds: [],
        },
        {
          id: 30,
          name: 'Campaign Shared',
          ownerId: 'user-2',
          scope: WorkspaceScope.PRIVATE,
          currentUserRole: WorkspaceRole.EDITOR,
          members: [],
          memberIds: [],
        },
      ]);
      workspaceState.setActiveWorkspaceId(30);
      fixture.detectChanges();

      expect(component.canSwitchSource()).toBeTrue();
      expect(component.canChooseUploadDestination()).toBeTrue();
      expect(component.selectedSourceWorkspaceId()).toBe(30);
      expect(component.uploadTargetWorkspaceId()).toBe(30);
      expect(
        query('#selector-upload-active-btn')?.getAttribute('aria-pressed'),
      ).toBe('true');

      const personalSrcBtn = query('#selector-source-personal-btn');
      const activeSrcBtn = query('#selector-source-active-btn');
      expect(personalSrcBtn?.getAttribute('aria-pressed')).toBe('false');
      expect(activeSrcBtn?.getAttribute('aria-pressed')).toBe('true');

      component.setSourceMode('personal');
      fixture.detectChanges();
      expect(component.selectedSourceWorkspaceId()).toBe(10);
      expect(personalSrcBtn?.getAttribute('aria-pressed')).toBe('true');

      component.setUploadTargetMode('personal');
      fixture.detectChanges();
      expect(component.uploadTargetWorkspaceId()).toBe(10);
      expect(
        query('#selector-upload-personal-btn')?.getAttribute('aria-pressed'),
      ).toBe('true');

      component.setUploadTargetMode('active');
      fixture.detectChanges();
      expect(component.uploadTargetWorkspaceId()).toBe(30);
      expect(
        query('#selector-upload-active-btn')?.getAttribute('aria-pressed'),
      ).toBe('true');

      const file = new File(['img'], 'team.png', {type: 'image/png'});
      component.onFileInputChange({
        currentTarget: {files: [file], value: 'team.png'},
      } as unknown as Event);
      expect(sourceAssetServiceSpy.uploadAsset).toHaveBeenCalledWith(
        file,
        {assetType: AssetTypeEnum.GENERIC_IMAGE},
        30,
        null,
      );
    });

    it('hides team upload destination toggle when user is a VIEWER in a private workspace', () => {
      const workspaceState = TestBed.inject(WorkspaceStateService);
      workspaceState.setWorkspaces([
        {
          id: 10,
          name: 'Personal',
          ownerId: 'user-1',
          scope: WorkspaceScope.PERSONAL,
          members: [],
          memberIds: [],
        },
        {
          id: 31,
          name: 'Read Only Team',
          ownerId: 'user-2',
          scope: WorkspaceScope.PRIVATE,
          currentUserRole: WorkspaceRole.VIEWER,
          members: [],
          memberIds: [],
        },
      ]);
      workspaceState.setActiveWorkspaceId(31);
      fixture.detectChanges();

      expect(component.canSwitchSource()).toBeTrue();
      expect(component.canChooseUploadDestination()).toBeFalse();
      expect(component.uploadTargetWorkspaceId()).toBe(10);
      expect(query('#selector-upload-active-btn')).toBeNull();
    });

    it('keeps selectedKeysSet synchronized across source switches and clears on selectionCleared', () => {
      const sel1 = buildSelection({id: 11, itemType: 'media_item'});
      const sel2 = buildSelection({id: 22, itemType: 'source_asset'});

      component.onMediaSelected(sel1);
      component.setSourceMode('personal');
      component.onMediaSelected(sel2);
      component.setSourceMode('active');

      expect(Array.from(component.selectedKeysSet)).toEqual([
        'media_item:11',
        'source_asset:22',
      ]);

      component.onSelectionCleared();
      expect(component.selectedMediaItems.size).toBe(0);
      expect(component.selectedKeysSet.size).toBe(0);
    });

    it('locks browse and upload toggles to personal workspace when lockToPersonalWorkspace is true and forwards targetWorkspaceId when cropping', async () => {
      const workspaceState = TestBed.inject(WorkspaceStateService);
      workspaceState.setWorkspaces([
        {
          id: 10,
          name: 'My Workspace',
          ownerId: 'user-1',
          scope: WorkspaceScope.PERSONAL,
          members: [],
          memberIds: [],
        },
        {
          id: 30,
          name: 'Campaign Shared',
          ownerId: 'user-2',
          scope: WorkspaceScope.PRIVATE,
          currentUserRole: WorkspaceRole.EDITOR,
          members: [],
          memberIds: [],
        },
      ]);
      workspaceState.setActiveWorkspaceId(30);

      component.setUploadTargetMode('active');
      component.shouldCrop = true;
      const matDialog = TestBed.inject(MatDialog) as jasmine.SpyObj<MatDialog>;
      matDialog.open.and.returnValue({afterClosed: () => of(undefined)} as any);
      const cropFile = new File(['img'], 'crop.png', {type: 'image/png'});
      component.handleFileSelect(cropFile);
      expect(matDialog.open).toHaveBeenCalledWith(
        jasmine.anything(),
        jasmine.objectContaining({
          data: jasmine.objectContaining({targetWorkspaceId: 30}),
        }),
      );

      TestBed.resetTestingModule();
      await setup({
        mimeType: 'image/*',
        assetType: AssetTypeEnum.GENERIC_IMAGE,
        lockToPersonalWorkspace: true,
      });
      const lockedState = TestBed.inject(WorkspaceStateService);
      lockedState.setWorkspaces([
        {
          id: 10,
          name: 'My Workspace',
          ownerId: 'user-1',
          scope: WorkspaceScope.PERSONAL,
          members: [],
          memberIds: [],
        },
        {
          id: 30,
          name: 'Campaign Shared',
          ownerId: 'user-2',
          scope: WorkspaceScope.PRIVATE,
          currentUserRole: WorkspaceRole.EDITOR,
          members: [],
          memberIds: [],
        },
      ]);
      lockedState.setActiveWorkspaceId(30);
      fixture.detectChanges();

      expect(component.canSwitchSource()).toBeFalse();
      expect(component.canChooseUploadDestination()).toBeFalse();
      expect(component.selectedSourceWorkspaceId()).toBe(10);
      expect(component.uploadTargetWorkspaceId()).toBe(10);
      expect(query('#selector-source-active-btn')).toBeNull();
      expect(query('#selector-upload-active-btn')).toBeNull();
    });
  });
});

describe('ImageSelectorComponent file intake', () => {
  let fixture: ComponentFixture<ImageSelectorComponent>;
  let component: ImageSelectorComponent;
  let dialogRef: jasmine.SpyObj<MatDialogRef<ImageSelectorComponent>>;
  let assets: jasmine.SpyObj<SourceAssetService>;
  let notifications: jasmine.SpyObj<{show: (...args: unknown[]) => void}>;

  /**
   * `realTemplate` renders the actual template so the directive bindings are
   * exercised; otherwise the template is blanked and only the class runs.
   */
  function setup(
    data: Partial<ImageSelectorComponent['data']> = {},
    realTemplate = false,
  ) {
    dialogRef = jasmine.createSpyObj('MatDialogRef', [
      'close',
      'addPanelClass',
    ]);
    assets = jasmine.createSpyObj('SourceAssetService', [
      'uploadAsset',
      'downloadExternalAsset',
    ]);
    assets.uploadAsset.and.callFake((f: File) =>
      of({
        id: f.size,
        originalFilename: f.name,
      } as unknown as SourceAssetResponseDto),
    );
    TestBed.configureTestingModule({
      declarations: [ImageSelectorComponent],
      imports: [FileDropDirective, FilePasteDirective],
      providers: [
        {provide: MatDialogRef, useValue: dialogRef},
        {provide: SourceAssetService, useValue: assets},
        {
          provide: MatDialog,
          useValue: {
            get openDialogs() {
              return [dialogRef];
            },
          },
        },
        {provide: MatSnackBar, useValue: {}},
        {provide: UserService, useValue: {getUserDetails: () => null}},
        {
          provide: MAT_DIALOG_DATA,
          useValue: {
            mimeType: 'image/*',
            assetType: AssetTypeEnum.GENERIC_IMAGE,
            ...data,
          },
        },
      ],
      schemas: [NO_ERRORS_SCHEMA],
    });
    if (!realTemplate) {
      TestBed.overrideTemplate(ImageSelectorComponent, '');
    }
    fixture = TestBed.createComponent(ImageSelectorComponent);
    component = fixture.componentInstance;
    fixture.detectChanges();
  }

  beforeEach(() => {
    notifications = jasmine.createSpyObj('NotificationService', ['show']);
    stubAppInjectorGet(notifications);
  });

  const img = (name: string, size: number) =>
    new File(['x'.repeat(size)], name, {type: 'image/png'});
  const waitFor = async (done: () => boolean) => {
    for (let i = 0; i < 100 && !done(); i++) {
      await new Promise(resolve => setTimeout(resolve, 5));
    }
  };
  const toastText = () => notifications.show.calls.allArgs().map(a => a[0]);

  describe('class behaviour', () => {
    it('uploads several files and closes with all of them, capped at maxSelection', () => {
      setup({multiSelect: true, maxSelection: 2});
      component.onFilesAdded([
        img('a.png', 1),
        img('b.png', 2),
        img('c.png', 3),
      ]);
      expect(assets.uploadAsset).toHaveBeenCalledTimes(2);
      expect(dialogRef.close).toHaveBeenCalledOnceWith([
        jasmine.objectContaining({originalFilename: 'a.png'}),
        jasmine.objectContaining({originalFilename: 'b.png'}),
      ]);
      expect(toastText()).toEqual([
        jasmine.stringMatching('Only the first 2 of 3'),
      ]);
    });

    it('closes with a single asset, not an array, for one file', () => {
      setup({maxSelection: 1});
      component.onFilesAdded([img('a.png', 1)]);
      expect(dialogRef.close).toHaveBeenCalledOnceWith(
        jasmine.objectContaining({originalFilename: 'a.png'}),
      );
    });

    it('ignores new files while an upload is running', () => {
      setup({multiSelect: true});
      const pending = new Subject<SourceAssetResponseDto>();
      assets.uploadAsset.and.returnValue(pending);
      component.onFilesAdded([img('a.png', 1), img('b.png', 2)]);
      expect(component.isUploading).toBeTrue();

      component.onFilesAdded([img('c.png', 3), img('d.png', 4)]);
      expect(assets.uploadAsset).toHaveBeenCalledTimes(2);
    });

    it('sends the asset type for images only, not for video or audio', () => {
      setup({multiSelect: true, mimeType: null});
      component.onFilesAdded([
        img('a.png', 1),
        new File(['x'], 'b.mp4', {type: 'video/mp4'}),
      ]);
      expect(assets.uploadAsset.calls.argsFor(0)[1]).toEqual({
        assetType: AssetTypeEnum.GENERIC_IMAGE,
      });
      expect(assets.uploadAsset.calls.argsFor(1)[1]).toEqual({});
    });

    it('uploads a batch as-is and says so when Edit before upload is on', () => {
      setup({multiSelect: true});
      component.shouldCrop = true;
      component.onFilesAdded([img('a.png', 1), img('b.png', 2)]);
      expect(dialogRef.close).toHaveBeenCalledWith([
        jasmine.objectContaining({originalFilename: 'a.png'}),
        jasmine.objectContaining({originalFilename: 'b.png'}),
      ]);
      expect(toastText()).toEqual([
        jasmine.stringMatching('Edit before upload works on one file'),
      ]);
    });

    it('lets the other uploads finish when one fails, then closes with those that landed', () => {
      setup({multiSelect: true});
      spyOn(console, 'error');
      const pending: Record<string, Subject<SourceAssetResponseDto>> = {
        'a.png': new Subject(),
        'b.png': new Subject(),
        'c.png': new Subject(),
      };
      assets.uploadAsset.and.callFake((f: File) => pending[f.name]);
      component.onFilesAdded([
        img('a.png', 1),
        img('b.png', 2),
        img('c.png', 3),
      ]);

      pending['b.png'].error(new Error('413'));
      expect(pending['a.png'].observed).toBeTrue();
      expect(pending['c.png'].observed).toBeTrue();
      expect(dialogRef.close).not.toHaveBeenCalled();

      pending['a.png'].next({id: 1} as unknown as SourceAssetResponseDto);
      pending['a.png'].complete();
      pending['c.png'].next({id: 3} as unknown as SourceAssetResponseDto);
      pending['c.png'].complete();
      expect(dialogRef.close).toHaveBeenCalledOnceWith([
        jasmine.objectContaining({id: 1}),
        jasmine.objectContaining({id: 3}),
      ]);
      expect(component.isUploading).toBeFalse();
      expect(notifications.show).toHaveBeenCalledTimes(1);
      expect(notifications.show.calls.mostRecent().args[0]).toContain('b.png');
      expect(notifications.show.calls.mostRecent().args[0]).not.toContain(
        'a.png',
      );
    });

    it('puts the backend reason for each failed file in the batch toast', () => {
      setup({multiSelect: true});
      spyOn(console, 'error');
      const reasons: Record<string, unknown> = {
        'b.png': {error: {detail: 'Cannot upload an empty file.'}},
        'c.png': {error: {detail: [{msg: 'Unsupported image'}]}},
        'd.png': new Error('Network down'),
      };
      assets.uploadAsset.and.callFake((f: File) =>
        f.name in reasons
          ? throwError(() => reasons[f.name])
          : of({id: 1} as unknown as SourceAssetResponseDto),
      );
      component.onFilesAdded([
        img('a.png', 1),
        img('b.png', 2),
        img('c.png', 3),
        img('d.png', 4),
      ]);

      const toast = notifications.show.calls.mostRecent().args[0] as string;
      expect(toast).toContain('b.png: Cannot upload an empty file.');
      expect(toast).toContain('c.png: Unsupported image');
      expect(toast).toContain('d.png: Network down');
      expect(toast).not.toContain('a.png');
    });

    describe('with Edit before upload on', () => {
      let cropper: jasmine.Spy;
      beforeEach(() => {
        cropper = spyOn(ImageCropperDialogComponent, 'open').and.returnValue(
          new Subject(),
        );
      });

      it('opens the cropper for one file in a multiSelect dialog', () => {
        setup({multiSelect: true});
        component.shouldCrop = true;
        component.onFilesAdded([img('a.png', 1)]);
        expect(cropper).toHaveBeenCalledTimes(1);
        expect(assets.uploadAsset).not.toHaveBeenCalled();
        expect(toastText()).toEqual([]);
      });

      it('opens the cropper for the one file left after the cap', () => {
        setup({multiSelect: true, maxSelection: 1});
        component.shouldCrop = true;
        component.onFilesAdded([img('a.png', 1), img('b.png', 2)]);
        expect(cropper).toHaveBeenCalledTimes(1);
        expect(cropper.calls.mostRecent().args[1].imageFile.name).toBe('a.png');
        expect(assets.uploadAsset).not.toHaveBeenCalled();
        expect(toastText()).toEqual([
          jasmine.stringMatching('Only the first 1 of 2'),
        ]);
      });
    });

    it('closes with a single asset, not an array, for one file in a multiSelect dialog', () => {
      setup({multiSelect: true});
      component.onFilesAdded([img('a.png', 1)]);
      expect(dialogRef.close).toHaveBeenCalledOnceWith(
        jasmine.objectContaining({originalFilename: 'a.png'}),
      );
    });

    const failures: {
      name: string;
      files: File[];
      fail: (f: File) => boolean;
    }[] = [
      {name: 'one image', files: [img('a.png', 1)], fail: () => true},
      {
        name: 'one video',
        files: [new File(['x'], 'a.mp4', {type: 'video/mp4'})],
        fail: () => true,
      },
      {
        name: 'every file of a batch',
        files: [img('a.png', 1), img('b.png', 2)],
        fail: () => true,
      },
    ];
    failures.forEach(({name, files, fail}) => {
      it(`keeps the dialog open, resets uploading and shows an error when ${name} fails`, () => {
        setup({multiSelect: true});
        spyOn(console, 'error');
        assets.uploadAsset.and.callFake(
          (f: File): Observable<SourceAssetResponseDto> =>
            fail(f)
              ? throwError(() => new Error('boom'))
              : of({id: 1} as unknown as SourceAssetResponseDto),
        );
        component.onFilesAdded(files);
        expect(dialogRef.close).not.toHaveBeenCalled();
        expect(component.isUploading).toBeFalse();
        expect(notifications.show).toHaveBeenCalledTimes(1);
        expect(notifications.show.calls.mostRecent().args[1]).toBe('error');
      });
    });

    it('names files of an unsupported type and uploads nothing', () => {
      setup({});
      component.onFilesAdded([
        new File(['x'], 'notes.txt', {type: 'text/plain'}),
      ]);
      expect(assets.uploadAsset).not.toHaveBeenCalled();
      expect(dialogRef.close).not.toHaveBeenCalled();
      expect(toastText()).toEqual([jasmine.stringMatching('notes.txt')]);
    });

    it('clears the file input so the same file can be picked twice', () => {
      setup({});
      const input = document.createElement('input');
      input.type = 'file';
      const dt = new DataTransfer();
      dt.items.add(img('a.png', 1));
      input.files = dt.files;
      expect(input.value).not.toBe('');

      component.onFileInputChange({currentTarget: input} as unknown as Event);
      expect(assets.uploadAsset).toHaveBeenCalledTimes(1);
      expect(input.value).toBe('');
    });

    it('filters picked files by the dialog accept list like drop and paste do', () => {
      setup({multiSelect: true, mimeType: 'video/mp4'});
      const input = document.createElement('input');
      input.type = 'file';
      const dt = new DataTransfer();
      dt.items.add(new File(['x'], 'clip.mov'));
      dt.items.add(new File(['x'], 'notes.pdf', {type: 'application/pdf'}));
      input.files = dt.files;

      component.onFileInputChange({currentTarget: input} as unknown as Event);
      expect(assets.uploadAsset).toHaveBeenCalledTimes(1);
      expect(assets.uploadAsset.calls.argsFor(0)[0].name).toBe('clip.mov');
      expect(toastText()).toEqual([jasmine.stringMatching('notes.pdf')]);
    });

    it('accepts picked images that arrive without a MIME type', () => {
      setup({multiSelect: true});
      const input = document.createElement('input');
      input.type = 'file';
      const dt = new DataTransfer();
      dt.items.add(new File(['x'], 'a.jpg'));
      dt.items.add(new File(['x'], 'b.png'));
      input.files = dt.files;

      component.onFileInputChange({currentTarget: input} as unknown as Event);
      expect(assets.uploadAsset).toHaveBeenCalledTimes(2);
      expect(toastText()).toEqual([]);
    });

    describe('a URL dropped from another site', () => {
      const fetchResults: {name: string; result: () => Observable<Blob>}[] = [
        {
          name: 'the request is blocked',
          result: () => throwError(() => new TypeError('Failed to fetch')),
        },
        {
          name: 'the server answers with an error',
          result: () => throwError(() => new HttpErrorResponse({status: 403})),
        },
      ];
      fetchResults.forEach(({name, result}) => {
        it(`shows a toast and frees the dialog when ${name}`, async () => {
          setup({});
          assets.downloadExternalAsset.and.callFake(result);
          spyOn(console, 'error');
          component.onUriDropped('https://example.com/cat.png');
          await waitFor(() => !component.isUploading);

          expect(component.isUploading).toBeFalse();
          expect(assets.uploadAsset).not.toHaveBeenCalled();
          expect(toastText()).toEqual([
            jasmine.stringMatching('couldn.t be downloaded'),
          ]);
        });
      });

      it('does not fetch another URL while an upload is running', () => {
        setup({});
        component.isUploading = true;
        component.onUriDropped('https://example.com/cat.png');
        expect(assets.downloadExternalAsset).not.toHaveBeenCalled();
      });

      it('uploads the fetched image like any other file', async () => {
        setup({});
        assets.downloadExternalAsset.and.returnValue(
          of(new Blob(['x'], {type: 'image/png'})),
        );
        component.onUriDropped('https://example.com/cat.png');
        await waitFor(() => dialogRef.close.calls.count() > 0);

        expect(assets.uploadAsset.calls.argsFor(0)[0].name).toBe(
          'downloaded_image',
        );
        expect(dialogRef.close).toHaveBeenCalledTimes(1);
      });
    });
  });

  describe('template wiring', () => {
    function dropOn(el: Element, ...files: File[]) {
      const dt = new DataTransfer();
      files.forEach(f => dt.items.add(f));
      el.dispatchEvent(
        new DragEvent('drop', {
          dataTransfer: dt,
          bubbles: true,
          cancelable: true,
        }),
      );
    }

    function pasteFiles(...files: File[]) {
      const dt = new DataTransfer();
      files.forEach(f => dt.items.add(f));
      const event = new ClipboardEvent('paste', {
        clipboardData: dt,
        bubbles: true,
        cancelable: true,
      });
      document.body.dispatchEvent(event);
      return event;
    }

    const zone = () => fixture.nativeElement.querySelector('.gallery-wrapper');

    it('accepts several dropped files when multiSelect is on', () => {
      setup({multiSelect: true}, true);
      dropOn(zone(), img('a.png', 1), img('b.png', 2));
      expect(dialogRef.close).toHaveBeenCalledOnceWith([
        jasmine.objectContaining({originalFilename: 'a.png'}),
        jasmine.objectContaining({originalFilename: 'b.png'}),
      ]);
    });

    it('takes only the first dropped file when multiSelect is off', () => {
      setup({maxSelection: 1}, true);
      dropOn(zone(), img('a.png', 1), img('b.png', 2));
      expect(assets.uploadAsset).toHaveBeenCalledTimes(1);
      expect(dialogRef.close).toHaveBeenCalledOnceWith(
        jasmine.objectContaining({originalFilename: 'a.png'}),
      );
    });

    const wrongType = new File(['x'], 'clip.mp4', {type: 'video/mp4'});
    [
      {name: 'dropped', intake: () => dropOn(zone(), wrongType)},
      {name: 'pasted', intake: () => pasteFiles(wrongType)},
    ].forEach(({name, intake}) => {
      it(`refuses a ${name} file the dialog does not accept, and says so`, () => {
        setup({}, true);
        intake();
        expect(assets.uploadAsset).not.toHaveBeenCalled();
        expect(toastText()).toEqual([jasmine.stringMatching('clip.mp4')]);
      });
    });

    it('does not light up the drop zone while an upload is running', () => {
      setup({}, true);
      component.isUploading = true;
      fixture.detectChanges();
      const dt = new DataTransfer();
      dt.items.add(img('a.png', 1));
      zone().dispatchEvent(
        new DragEvent('dragenter', {
          dataTransfer: dt,
          bubbles: true,
          cancelable: true,
        }),
      );
      fixture.detectChanges();
      expect(zone().classList).not.toContain('file-drop-active');
    });

    it('leaves a paste alone while an upload is running', () => {
      setup({}, true);
      component.isUploading = true;
      fixture.detectChanges();
      const event = pasteFiles(img('a.png', 1));
      expect(event.defaultPrevented).toBeFalse();
      expect(assets.uploadAsset).not.toHaveBeenCalled();
    });

    it('accepts several pasted files when multiSelect is on', () => {
      setup({multiSelect: true}, true);
      pasteFiles(img('a.png', 1), img('b.png', 2));
      expect(dialogRef.close).toHaveBeenCalledOnceWith([
        jasmine.objectContaining({originalFilename: 'a.png'}),
        jasmine.objectContaining({originalFilename: 'b.png'}),
      ]);
    });

    [true, false].forEach(multiSelect => {
      it(`${multiSelect ? 'lets' : 'does not let'} the file picker choose several files when multiSelect is ${multiSelect}`, () => {
        setup({multiSelect}, true);
        expect(
          fixture.nativeElement.querySelector('input[type=file]').multiple,
        ).toBe(multiSelect);
      });
    });
  });
});
