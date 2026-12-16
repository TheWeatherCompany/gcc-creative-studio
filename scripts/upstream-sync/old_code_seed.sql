-- Copyright 2026 Google LLC
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     http://www.apache.org/licenses/LICENSE-2.0
--
-- Unless required by applicable law or agreed to in writing, software
-- distributed under the License is distributed on an "AS IS" BASIS,
-- WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
-- See the License for the specific language governing permissions and
-- limitations under the License.

-- Rows for a database at Alembic revision 651c4819409e (prod's revision), used
-- by old_code_on_new_schema.sh. Synthetic, not a copy of prod. Each group
-- exists to exercise one migration or one old-code read:
--   * folders, one soft-deleted with an active sibling's name (651c4819409e
--     already carries e5f6a7b8c9d0's unique indexes, so active duplicates
--     cannot exist at that revision)
--   * workflow_runs failed/scheduled -> 31a0c8217a51 rewrites them
--   * media rows of every type, with source_assets and source_media_items
--     JSON, including edges the backfill skips -> c8d4e2f1a9b0 fills item_lineage
--   * every user                   -> c8f3a1b2d4e5 adds a personal workspace
--   * a Nano Banana 3 row          -> must stay readable after d4f9a2b7c1e3
-- The seed must stay valid at 651c4819409e only; it never names a column a
-- later revision adds.

BEGIN;

INSERT INTO users (id, email, roles, name, picture, deleted_at) VALUES
    (1, 'admin@example.com', ARRAY['admin'], 'Admin', 'https://example.com/a.png', NULL),
    (2, 'Creator.Mixed@Example.com', ARRAY['creator'], 'Creator', 'https://example.com/c.png', NULL),
    (3, 'gone@example.com', ARRAY['user'], 'Gone', 'https://example.com/g.png', now());

INSERT INTO workspaces (id, name, owner_id, scope) VALUES
    (1, 'Default Workspace', 1, 'public'),
    (2, 'Brand team', 2, 'private');

INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
    (1, 1, 'owner'), (1, 2, 'member'),
    (2, 2, 'owner'), (2, 1, 'member');

INSERT INTO folders (id, workspace_id, user_id, user_email, name, parent_id, deleted_at) VALUES
    (1, 1, 1, 'admin@example.com', 'Campaigns', NULL, NULL),
    (2, 1, 1, 'admin@example.com', 'campaigns ', NULL, now()),
    (4, 1, 1, 'admin@example.com', 'Drafts', 1, NULL),
    (6, 2, 2, 'creator.mixed@example.com', 'Campaigns', NULL, NULL);

INSERT INTO source_assets (id, workspace_id, user_id, gcs_uri, original_filename,
                           mime_type, aspect_ratio, file_hash, scope, asset_type,
                           folder_id) VALUES
    (1, 1, 1, 'gs://b/ref1.png', 'ref1.png', 'image/png', '1:1', 'h1', 'private', 'generic_image', 4),
    (2, 1, 2, 'gs://b/voice.wav', 'voice.wav', 'audio/wav', '1:1', 'h2', 'private', 'generic_image', NULL);

INSERT INTO media_items (id, workspace_id, user_email, user_id, mime_type, model,
                         prompt, original_prompt, aspect_ratio, status, gcs_uris,
                         thumbnail_uris, source_assets, source_media_items,
                         folder_id, deleted_at) VALUES
    -- A plain image, and a Nano Banana 3 image created by our routing (every
    -- column a later revision adds for NB3 is absent here, hence NULL later).
    (1, 1, 'admin@example.com', 1, 'image/png', 'gemini-3-pro-image-preview',
     'a red fox', 'a red fox', '1:1', 'completed', ARRAY['gs://b/1.png'], ARRAY['gs://b/1_t.png'],
     NULL, NULL, 1, NULL),
    (2, 1, 'admin@example.com', 1, 'image/png', 'gemini-nano-banana-3',
     'a blue fox', 'a blue fox', '16:9', 'completed', ARRAY['gs://b/2.png'], ARRAY['gs://b/2_t.png'],
     '[{"asset_id": 1, "role": "input"}]', NULL, NULL, NULL),
    -- An edit of item 1 and an upscale of item 2.
    (3, 1, 'admin@example.com', 1, 'image/png', 'gemini-3-pro-image-preview',
     'make it night', 'make it night', '1:1', 'completed', ARRAY['gs://b/3.png'], ARRAY['gs://b/3_t.png'],
     NULL, '[{"media_item_id": 1, "media_index": 0, "role": "input"}]', NULL, NULL),
    (4, 1, 'admin@example.com', 1, 'image/png', 'imagen-4.0-upscale-preview',
     'Upscale Job', 'Upscale Job', '16:9', 'completed', ARRAY['gs://b/4.png'], ARRAY['gs://b/4_t.png'],
     NULL, '[{"mediaItemId": 2, "mediaIndex": 0, "role": "input"}]', NULL, NULL),
    -- Videos: an Omni 1.2 extension of item 5 and a plain Veo clip.
    (5, 1, 'creator.mixed@example.com', 2, 'video/mp4', 'gemini-omni-1.2-flash',
     'a fox runs', 'a fox runs', '16:9', 'completed', ARRAY['gs://b/5.mp4'], ARRAY['gs://b/5_t.png'],
     '[{"asset_id": 1, "role": "start_frame"}]', NULL, NULL, NULL),
    (6, 1, 'creator.mixed@example.com', 2, 'video/mp4', 'gemini-omni-1.2-flash',
     'it keeps running', 'it keeps running', '16:9', 'completed', ARRAY['gs://b/6.mp4'], ARRAY['gs://b/6_t.png'],
     NULL, '[{"media_item_id": 5, "media_index": 0, "role": "video_extension_source"}]', NULL, NULL),
    (7, 2, 'creator.mixed@example.com', 2, 'video/mp4', 'veo-3.1-fast-generate-001',
     'waves', 'waves', '9:16', 'completed', ARRAY['gs://b/7.mp4'], ARRAY['gs://b/7_t.png'],
     NULL, NULL, 6, NULL),
    -- Audio: an iteration of a source asset and a stem split.
    (8, 1, 'creator.mixed@example.com', 2, 'audio/wav', 'lyria-002',
     'calm piano', 'calm piano', '1:1', 'completed', ARRAY['gs://b/8.wav'], ARRAY[]::varchar[],
     '[{"asset_id": 2, "role": "audio_reference"}]', NULL, NULL, NULL),
    (9, 1, 'creator.mixed@example.com', 2, 'audio/wav', 'htdemucs_6s',
     'split stems', 'split stems', '1:1', 'completed', ARRAY['gs://b/9.wav'], ARRAY[]::varchar[],
     NULL, '[{"media_item_id": 8, "media_index": 0, "role": "audio_reference"}]', NULL, NULL),
    -- Edges the lineage backfill must skip without failing, in rows the old
    -- pydantic models still accept: a parent ID above the int4 range and an
    -- item that names itself.
    (10, 1, 'admin@example.com', 1, 'image/png', 'gemini-3-pro-image-preview',
     'odd inputs', 'odd inputs', '1:1', 'completed', ARRAY['gs://b/10.png'], ARRAY['gs://b/10_t.png'],
     '[{"asset_id": 99999999999, "role": "input"}]',
     '[{"media_item_id": 10, "media_index": 0, "role": "input"}]', NULL, NULL),
    -- In-flight, failed and soft-deleted rows.
    (12, 1, 'admin@example.com', 1, 'image/png', 'gemini-3-pro-image-preview',
     'still going', 'still going', '1:1', 'processing', ARRAY[]::varchar[], ARRAY[]::varchar[],
     NULL, NULL, NULL, NULL),
    (13, 1, 'admin@example.com', 1, 'image/png', 'gemini-3-pro-image-preview',
     'broke', 'broke', '1:1', 'failed', ARRAY[]::varchar[], ARRAY[]::varchar[],
     NULL, NULL, NULL, NULL),
    (14, 1, 'admin@example.com', 1, 'image/png', 'gemini-3-pro-image-preview',
     'deleted', 'deleted', '1:1', 'completed', ARRAY['gs://b/14.png'], ARRAY['gs://b/14_t.png'],
     '[{"asset_id": 1, "role": "input"}]', NULL, NULL, now());

INSERT INTO media_item_favorites (user_id, media_item_id) VALUES (1, 1), (2, 5);

INSERT INTO workflows (id, user_id, name, steps) VALUES ('wf-1', 1, 'Pipeline', '[]');

-- 31a0c8217a51 rewrites failed and scheduled to needs_attention and backfills
-- execution_ids; running, completed and canceled stay as they are.
INSERT INTO workflow_runs (id, workflow_id, user_id, workspace_id, status, workflow_snapshot) VALUES
    ('run-failed', 'wf-1', 1, 1, 'failed', '{"name": "Pipeline", "steps": []}'),
    ('run-sched', 'wf-1', 1, 1, 'scheduled', '{"name": "Pipeline", "steps": []}'),
    ('run-done', 'wf-1', 1, 1, 'completed', '{"name": "Pipeline", "steps": []}'),
    ('run-live', 'wf-1', 2, 1, 'running', '{"name": "Pipeline", "steps": []}'),
    ('run-cancel', 'wf-1', 2, 1, 'canceled', '{"name": "Pipeline", "steps": []}');

-- Past the explicit IDs above, without printing a row per call.
DO $$
BEGIN
    PERFORM setval('users_id_seq', 10);
    PERFORM setval('workspaces_id_seq', 10);
    PERFORM setval('folders_id_seq', 10);
    PERFORM setval('source_assets_id_seq', 10);
    PERFORM setval('media_items_id_seq', 20);
END
$$;

COMMIT;
