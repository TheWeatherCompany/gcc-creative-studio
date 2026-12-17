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

-- The restore marker: the time, the Alembic revision, and how many rows each
-- table the old code uses held before that time.
--
-- Taken just before each cutover backup (C.2 and C.4 in
-- docs/phase-3-handoff.md, "Restoring the database"), and run again after a
-- restore with the marker's own time, so the two outputs can be compared line
-- for line by restore_check.sh:
--
--     psql -X -At -v ON_ERROR_STOP=1 -f restore_marker.sql "$DATABASE_URL" > marker-c2.txt
--     psql -X -At -v ON_ERROR_STOP=1 -v marker_at='<marker_at from the file>' \
--       -f restore_marker.sql "$DATABASE_URL"
--
-- Without marker_at the marker time is now() minus one minute. The old API
-- keeps writing while the backup is taken, so the backup holds a few rows the
-- marker did not see; counting only rows created before the marker time keeps
-- those out of the comparison. The minute covers a request whose transaction
-- (and created_at) started before the marker and committed after it.
--
-- Output, one fact per line, '|' separated:
--     marker_at|<UTC timestamp>
--     alembic_version|<revisions, comma separated>
--     rows|<table>|<rows created before marker_at>
--     info|<table>|<all rows>        (tables with no timestamp; not compared)
--
-- Read only. It uses only tables and columns that exist at every revision from
-- 651c4819409e to the new head, so it runs on either side of the cutover.

\set ON_ERROR_STOP on
\set QUIET on
\pset format unaligned
\pset tuples_only on

BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;

\if :{?marker_at}
\else
SELECT to_char((now() - interval '1 minute') AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS.US') || '+00' AS marker_at
\gset
\endif

SELECT 'marker_at|' || to_char(:'marker_at'::timestamptz AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS.US') || '+00';
SELECT 'alembic_version|' || coalesce(string_agg(version_num, ',' ORDER BY version_num), '(none)') FROM alembic_version;

SELECT 'rows|' || t || '|' || n
FROM (
    SELECT 'brand_guidelines' AS t, (SELECT count(*) FROM brand_guidelines WHERE created_at < :'marker_at'::timestamptz) AS n
    UNION ALL SELECT 'folders', (SELECT count(*) FROM folders WHERE created_at < :'marker_at'::timestamptz)
    UNION ALL SELECT 'media_item_favorites', (SELECT count(*) FROM media_item_favorites WHERE created_at < :'marker_at'::timestamptz)
    UNION ALL SELECT 'media_items', (SELECT count(*) FROM media_items WHERE created_at < :'marker_at'::timestamptz)
    UNION ALL SELECT 'media_templates', (SELECT count(*) FROM media_templates WHERE created_at < :'marker_at'::timestamptz)
    UNION ALL SELECT 'source_assets', (SELECT count(*) FROM source_assets WHERE created_at < :'marker_at'::timestamptz)
    UNION ALL SELECT 'tags', (SELECT count(*) FROM tags WHERE created_at < :'marker_at'::timestamptz)
    UNION ALL SELECT 'users', (SELECT count(*) FROM users WHERE created_at < :'marker_at'::timestamptz)
    UNION ALL SELECT 'workflow_runs', (SELECT count(*) FROM workflow_runs WHERE started_at < :'marker_at'::timestamptz)
    UNION ALL SELECT 'workflows', (SELECT count(*) FROM workflows WHERE created_at < :'marker_at'::timestamptz)
    UNION ALL SELECT 'workspaces', (SELECT count(*) FROM workspaces WHERE created_at < :'marker_at'::timestamptz)
) counts
ORDER BY t;

SELECT 'info|' || t || '|' || n
FROM (
    SELECT 'media_item_tags' AS t, (SELECT count(*) FROM media_item_tags) AS n
    UNION ALL SELECT 'source_asset_tags', (SELECT count(*) FROM source_asset_tags)
    UNION ALL SELECT 'workspace_members', (SELECT count(*) FROM workspace_members)
) counts
ORDER BY t;

COMMIT;
