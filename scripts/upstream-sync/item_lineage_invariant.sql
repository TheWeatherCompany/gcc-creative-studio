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

-- Checks item_lineage against the lineage that media_items itself implies.
--
-- Why: revision c8d4e2f1a9b0 builds item_lineage with one INSERT ... SELECT
-- wrapped in `EXCEPTION WHEN OTHERS THEN RAISE WARNING`. A failure in that
-- backfill (malformed JSON, a numeric overflow, a lock timeout) leaves the
-- table empty or short, the migration still succeeds and Alembic prints
-- nothing. This file is the only thing that notices.
--
-- It rebuilds the edge set from media_items.source_assets and
-- media_items.source_media_items the way the backfill reads them (same
-- aliases, same ID and index validation, same de-duplication) and compares it
-- with item_lineage per (workspace, child, parent, parent_index), counting
-- edges. The role and primary flag are the backfill's own classification, so
-- they are not re-derived here.
--
-- Run right after the migration, before the job queue resumes:
--     psql -v ON_ERROR_STOP=1 -f item_lineage_invariant.sql "$DATABASE_URL"
--
-- On prod, pass a cutoff: the old API keeps writing media_items rows after the
-- backfill and has no item_lineage code, so those rows would read as missing
-- edges. Set it to the time just before the backfill's migration started:
--     psql -v ON_ERROR_STOP=1 -v lineage_cutoff='2026-12-17 03:00:00+00' -f ...
-- With it, only media_items rows created before it (and the item_lineage rows
-- the backfill copied from them, which carry the same created_at) are compared.
-- Without it every row counts.
-- It only reads. It exits non-zero (psql exit status 3) when a check fails,
-- after printing the offending keys.
--
-- A key that exists because new code wrote lineage after the migration shows
-- up as "unexpected" only if media_items does not imply it; edges written by
-- the same code from the same JSON columns match.

\set ON_ERROR_STOP on

\if :{?lineage_cutoff}
\else
    \set lineage_cutoff infinity
\endif

CREATE TEMP TABLE _lineage_derived ON COMMIT PRESERVE ROWS AS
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
        LEFT(COALESCE(NULLIF(btrim(sa_elem->>'role'), ''), 'input'), 64) AS raw_role
    FROM media_items mi
    INNER JOIN workspaces w ON w.id = mi.workspace_id
    CROSS JOIN LATERAL jsonb_array_elements(
        CASE
            WHEN jsonb_typeof(mi.source_assets) = 'array' THEN mi.source_assets
            ELSE '[]'::jsonb
        END
    ) AS sa_elem
    WHERE jsonb_typeof(sa_elem) = 'object'
      AND mi.created_at < :'lineage_cutoff'::timestamptz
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
        LEFT(COALESCE(NULLIF(btrim(smi_elem->>'role'), ''), 'input'), 64) AS raw_role
    FROM media_items mi
    INNER JOIN workspaces w ON w.id = mi.workspace_id
    CROSS JOIN LATERAL jsonb_array_elements(
        CASE
            WHEN jsonb_typeof(mi.source_media_items) = 'array' THEN mi.source_media_items
            ELSE '[]'::jsonb
        END
    ) AS smi_elem
    WHERE jsonb_typeof(smi_elem) = 'object'
      AND mi.created_at < :'lineage_cutoff'::timestamptz
),
deduped AS (
    SELECT DISTINCT ON (
        workspace_id, child_type, child_id, parent_type, parent_id, parent_index, raw_role
    ) *
    FROM raw_edges
    WHERE parent_id IS NOT NULL
      AND parent_id > 0
      AND NOT (parent_type = child_type AND parent_id = child_id)
)
SELECT workspace_id, child_type, child_id, parent_type, parent_id, parent_index,
       COUNT(*) AS edges
FROM deduped
GROUP BY workspace_id, child_type, child_id, parent_type, parent_id, parent_index;

CREATE TEMP TABLE _lineage_actual ON COMMIT PRESERVE ROWS AS
SELECT workspace_id, child_type, child_id, parent_type, parent_id, parent_index,
       COUNT(*) AS edges
FROM item_lineage
WHERE created_at < :'lineage_cutoff'::timestamptz
GROUP BY workspace_id, child_type, child_id, parent_type, parent_id, parent_index;

CREATE TEMP TABLE _lineage_result (
    check_name text NOT NULL,
    violations bigint NOT NULL,
    fatal boolean NOT NULL
) ON COMMIT PRESERVE ROWS;

-- Edges media_items implies that item_lineage lacks (the backfill skipped them).
CREATE TEMP TABLE _lineage_missing ON COMMIT PRESERVE ROWS AS
SELECT d.workspace_id, d.child_type, d.child_id, d.parent_type, d.parent_id,
       d.parent_index, d.edges AS derived_edges, COALESCE(a.edges, 0) AS actual_edges
FROM _lineage_derived d
LEFT JOIN _lineage_actual a USING (
    workspace_id, child_type, child_id, parent_type, parent_id, parent_index)
WHERE COALESCE(a.edges, 0) < d.edges;

-- Edges item_lineage holds that media_items does not imply.
CREATE TEMP TABLE _lineage_unexpected ON COMMIT PRESERVE ROWS AS
SELECT a.workspace_id, a.child_type, a.child_id, a.parent_type, a.parent_id,
       a.parent_index, COALESCE(d.edges, 0) AS derived_edges, a.edges AS actual_edges
FROM _lineage_actual a
LEFT JOIN _lineage_derived d USING (
    workspace_id, child_type, child_id, parent_type, parent_id, parent_index)
WHERE a.edges > COALESCE(d.edges, 0);

INSERT INTO _lineage_result
SELECT 'derivable edges (informational)', COALESCE(SUM(edges), 0), false
FROM _lineage_derived;

INSERT INTO _lineage_result
SELECT 'item_lineage rows (informational)', COUNT(*), false FROM item_lineage;

INSERT INTO _lineage_result
SELECT 'edges missing from item_lineage',
       COALESCE(SUM(derived_edges - actual_edges), 0), true
FROM _lineage_missing;

INSERT INTO _lineage_result
SELECT 'edges in item_lineage that media_items does not imply',
       COALESCE(SUM(actual_edges - derived_edges), 0), true
FROM _lineage_unexpected;

-- The backfill's classification marks at most one primary parent per child.
INSERT INTO _lineage_result
SELECT 'children with more than one primary parent', COUNT(*), true
FROM (
    SELECT workspace_id, child_type, child_id
    FROM item_lineage
    WHERE is_primary_parent
    GROUP BY workspace_id, child_type, child_id
    HAVING COUNT(*) > 1
) multi;

-- The backfill does not check that a parent row exists, so this is a count to
-- read, not a failure.
INSERT INTO _lineage_result
SELECT 'edges whose parent row does not exist (informational)', COUNT(*), false
FROM item_lineage il
WHERE NOT EXISTS (
    SELECT 1
    FROM media_items mp
    WHERE il.parent_type = 'media_item' AND mp.id = il.parent_id
    UNION ALL
    SELECT 1
    FROM source_assets sp
    WHERE il.parent_type = 'source_asset' AND sp.id = il.parent_id
);

\echo
\echo '== item_lineage invariant =='
SELECT check_name, violations,
       CASE WHEN NOT fatal THEN 'info'
            WHEN violations = 0 THEN 'ok'
            ELSE 'FAIL' END AS status
FROM _lineage_result
ORDER BY fatal, check_name;

\echo
\echo '-- missing edges (first 50) --'
SELECT * FROM _lineage_missing ORDER BY workspace_id, child_id, parent_type, parent_id LIMIT 50;
\echo '-- unexpected edges (first 50) --'
SELECT * FROM _lineage_unexpected ORDER BY workspace_id, child_id, parent_type, parent_id LIMIT 50;

DO $$
DECLARE
    failing text;
BEGIN
    SELECT string_agg(check_name || '=' || violations, '; ')
    INTO failing
    FROM _lineage_result
    WHERE fatal AND violations > 0;
    IF failing IS NOT NULL THEN
        RAISE EXCEPTION 'item_lineage invariant failed: %', failing;
    END IF;
END
$$;

\echo 'item_lineage invariant holds.'
