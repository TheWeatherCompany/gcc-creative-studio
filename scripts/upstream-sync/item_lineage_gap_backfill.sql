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

-- Fills item_lineage for media_items rows created during the cutover window.
--
-- Why: revision c8d4e2f1a9b0 backfills item_lineage once, and only while the
-- table is empty. The old API keeps serving after that migration and writes
-- source_assets and source_media_items on the rows it creates, but has no
-- item_lineage code. Image, try-on, upscale and audio jobs record lineage on the
-- worker when they finish, so the new worker covers those rows once the queue
-- resumes. Video generation and concatenation record it only in the API, at
-- request time, so an old-API video row never gets edges, and
-- get_item_lineage reads nothing else.
--
-- Run once on prod after the queue has resumed and its backlog has drained,
-- with the same lineage_cutoff the invariant used (recorded as now() minus one
-- minute just before migration step 8, c8d4e2f1a9b0; cutover step C.4):
--     psql -v ON_ERROR_STOP=1 -v lineage_cutoff='2026-12-17 03:00:00+00' \
--       -f item_lineage_gap_backfill.sql "$DATABASE_URL"
-- Add -v dry_run=1 to print the counts and roll back.
--
-- It only touches media_items rows created at or after the cutoff that have
-- no item_lineage edge at all, so it is safe to rerun: a second run finds
-- nothing. Rows the new code has already given edges are skipped, and the
-- new code's later writes replace a child's edges as a set
-- (LineageRepository.replace_child_edges), so they do not duplicate these.
-- The edges are derived exactly as c8d4e2f1a9b0 derives them;
-- scripts/upstream-sync/tests/test_item_lineage_gap_backfill.py keeps the two
-- in step. Unlike the migration it does not swallow errors.
--
-- It takes SHARE ROW EXCLUSIVE on item_lineage until it commits, so a
-- generation that records lineage meanwhile waits for it rather than racing
-- the NOT EXISTS check below. media_items is only read.

\set ON_ERROR_STOP on

\if :{?lineage_cutoff}
\else
    \warn 'lineage_cutoff is required: now() minus one minute, recorded just before migration step 8 (c8d4e2f1a9b0) ran.'
    DO $$ BEGIN RAISE EXCEPTION 'lineage_cutoff is not set'; END $$;
\endif

BEGIN;

LOCK TABLE item_lineage IN SHARE ROW EXCLUSIVE MODE;

CREATE TEMP TABLE _gap_media_items ON COMMIT DROP AS
SELECT mi.*
FROM media_items mi
WHERE mi.created_at >= :'lineage_cutoff'::timestamptz
  AND NOT EXISTS (
      SELECT 1
      FROM item_lineage il
      WHERE il.child_type = 'media_item'
        AND il.child_id = mi.id
  );

SELECT count(*) AS rows_without_edges_since_cutoff,
       count(*) FILTER (
           WHERE (jsonb_typeof(source_assets) = 'array' AND jsonb_array_length(source_assets) > 0)
              OR (jsonb_typeof(source_media_items) = 'array' AND jsonb_array_length(source_media_items) > 0)
       ) AS with_source_references
FROM _gap_media_items;

INSERT INTO item_lineage (
    workspace_id,
    child_type,
    child_id,
    child_index,
    parent_type,
    parent_id,
    parent_index,
    role,
    is_primary_parent,
    action_summary,
    created_at
)
WITH raw_edges AS (
    SELECT
        mi.workspace_id,
        'media_item'::varchar(16) AS child_type,
        mi.id AS child_id,
        'source_asset'::varchar(16) AS parent_type,
        CASE
            WHEN COALESCE(sa_elem->>'asset_id', sa_elem->>'assetId', '') ~ '^[0-9]{1,10}$' THEN
                CASE
                    WHEN COALESCE(sa_elem->>'asset_id', sa_elem->>'assetId')::bigint
                         BETWEEN 1 AND 2147483647
                    THEN COALESCE(sa_elem->>'asset_id', sa_elem->>'assetId')::integer
                END
        END AS parent_id,
        0 AS parent_index,
        LEFT(
            COALESCE(NULLIF(btrim(sa_elem->>'role'), ''), 'input'),
            64
        ) AS raw_role,
        mi.mime_type,
        mi.model,
        mi.original_prompt,
        mi.prompt,
        mi.comment,
        mi.audio_analysis,
        mi.created_at
    FROM _gap_media_items mi
    INNER JOIN workspaces w ON w.id = mi.workspace_id
    CROSS JOIN LATERAL jsonb_array_elements(
        CASE
            WHEN jsonb_typeof(mi.source_assets) = 'array' THEN mi.source_assets
            ELSE '[]'::jsonb
        END
    ) AS sa_elem
    WHERE jsonb_typeof(sa_elem) = 'object'
    UNION ALL
    SELECT
        mi.workspace_id,
        'media_item'::varchar(16) AS child_type,
        mi.id AS child_id,
        'media_item'::varchar(16) AS parent_type,
        CASE
            WHEN COALESCE(smi_elem->>'media_item_id', smi_elem->>'mediaItemId', '') ~ '^[0-9]{1,10}$' THEN
                CASE
                    WHEN COALESCE(smi_elem->>'media_item_id', smi_elem->>'mediaItemId')::bigint
                         BETWEEN 1 AND 2147483647
                    THEN COALESCE(smi_elem->>'media_item_id', smi_elem->>'mediaItemId')::integer
                END
        END AS parent_id,
        CASE
            WHEN COALESCE(smi_elem->>'media_index', smi_elem->>'mediaIndex', '') ~ '^[0-9]{1,10}$' THEN
                CASE
                    WHEN COALESCE(smi_elem->>'media_index', smi_elem->>'mediaIndex')::bigint
                         BETWEEN 0 AND 2147483647
                    THEN COALESCE(smi_elem->>'media_index', smi_elem->>'mediaIndex')::integer
                    ELSE 0
                END
            ELSE 0
        END AS parent_index,
        LEFT(
            COALESCE(NULLIF(btrim(smi_elem->>'role'), ''), 'input'),
            64
        ) AS raw_role,
        mi.mime_type,
        mi.model,
        mi.original_prompt,
        mi.prompt,
        mi.comment,
        mi.audio_analysis,
        mi.created_at
    FROM _gap_media_items mi
    INNER JOIN workspaces w ON w.id = mi.workspace_id
    CROSS JOIN LATERAL jsonb_array_elements(
        CASE
            WHEN jsonb_typeof(mi.source_media_items) = 'array' THEN mi.source_media_items
            ELSE '[]'::jsonb
        END
    ) AS smi_elem
    WHERE jsonb_typeof(smi_elem) = 'object'
),
deduped AS (
    SELECT DISTINCT ON (
        workspace_id,
        child_type,
        child_id,
        parent_type,
        parent_id,
        parent_index,
        raw_role
    )
        *
    FROM raw_edges
    WHERE parent_id IS NOT NULL
      AND parent_id > 0
      AND NOT (parent_type = child_type AND parent_id = child_id)
),
counted AS (
    SELECT
        d.*,
        COUNT(*) OVER (
            PARTITION BY d.workspace_id, d.child_type, d.child_id
        ) AS edge_count,
        COUNT(*) FILTER (WHERE d.raw_role = 'audio_reference') OVER (
            PARTITION BY d.workspace_id, d.child_type, d.child_id
        ) AS audio_ref_count,
        COUNT(*) FILTER (WHERE d.raw_role = 'video_extension_source') OVER (
            PARTITION BY d.workspace_id, d.child_type, d.child_id
        ) AS video_ext_count,
        COUNT(*) FILTER (WHERE d.raw_role = 'video_reference') OVER (
            PARTITION BY d.workspace_id, d.child_type, d.child_id
        ) AS video_ref_count
    FROM deduped d
),
classified AS (
    SELECT
        c.*,
        CASE
            WHEN c.raw_role IN (
                'concatenation_source',
                'vto_person',
                'vto_top',
                'vto_bottom',
                'vto_dress',
                'vto_shoe',
                'mask'
            ) THEN FALSE
            WHEN c.model IN ('htdemucs_6s', 'htdemucs-6s')
             AND c.raw_role = 'audio_reference'
             AND c.audio_ref_count = 1 THEN TRUE
            WHEN c.mime_type LIKE 'audio/%'
             AND c.raw_role = 'audio_reference'
             AND c.audio_ref_count = 1 THEN TRUE
            WHEN c.mime_type LIKE 'audio/%'
             AND c.audio_ref_count >= 1
             AND c.raw_role <> 'audio_reference' THEN FALSE
            WHEN c.edge_count = 1 THEN TRUE
            WHEN c.raw_role = 'video_extension_source'
             AND c.video_ext_count = 1 THEN TRUE
            WHEN c.mime_type LIKE 'video/%'
             AND c.video_ext_count = 0
             AND c.raw_role = 'video_reference'
             AND c.video_ref_count = 1 THEN TRUE
            ELSE FALSE
        END AS is_primary
    FROM counted c
)
SELECT
    workspace_id,
    child_type,
    child_id,
    NULL::integer AS child_index,
    parent_type,
    parent_id,
    parent_index,
    LEFT(
        CASE
            WHEN is_primary AND model IN ('htdemucs_6s', 'htdemucs-6s') AND raw_role = 'audio_reference' THEN 'audio_stem_source'
            WHEN is_primary AND mime_type LIKE 'audio/%' AND raw_role = 'audio_reference' THEN 'audio_iteration_source'
            WHEN is_primary AND original_prompt = 'Upscale Job' THEN 'upscale_source'
            WHEN is_primary AND mime_type LIKE 'image/%' AND raw_role = 'input' THEN 'image_edit_source'
            ELSE raw_role
        END,
        64
    ) AS role,
    is_primary AS is_primary_parent,
    CASE
        WHEN NOT is_primary THEN NULL
        WHEN model IN ('htdemucs_6s', 'htdemucs-6s') THEN COALESCE(
            CASE
                WHEN jsonb_typeof(audio_analysis) = 'object' THEN
                    CASE
                        WHEN jsonb_typeof(audio_analysis->'iteration_steps') = 'array'
                        THEN NULLIF(btrim((audio_analysis->'iteration_steps')->>-1), '')
                    END
            END,
            NULLIF(btrim(comment), ''),
            'Isolated audio stems'
        )
        WHEN original_prompt = 'Upscale Job' THEN 'Upscaled image'
        ELSE COALESCE(
            NULLIF(btrim(original_prompt), ''),
            NULLIF(btrim(prompt), ''),
            CASE
                WHEN raw_role = 'video_extension_source' THEN 'Extended video'
                ELSE 'Edited media'
            END
        )
    END AS action_summary,
    created_at
FROM classified;

\echo 'item_lineage gap backfill: inserted' :ROW_COUNT 'edge(s)'

SELECT count(DISTINCT il.child_id) AS media_items_given_edges
FROM item_lineage il
INNER JOIN _gap_media_items g ON g.id = il.child_id
WHERE il.child_type = 'media_item';

\if :{?dry_run}
    ROLLBACK;
    \echo 'dry_run set: rolled back'
\else
    COMMIT;
\endif
