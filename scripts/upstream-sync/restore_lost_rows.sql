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

-- What a restore will throw away: every row written, and every row changed,
-- since the marker of the backup about to be restored.
--
-- Run it on the database you are about to overwrite, BEFORE the restore
-- (docs/phase-3-handoff.md, "Restoring the database", R.3), with the marker
-- time from that backup's marker file:
--
--     psql -X -v ON_ERROR_STOP=1 -v marker_at='<marker_at from marker-c2.txt>' \
--       -f restore_lost_rows.sql "$DATABASE_URL" > lost-rows.txt
--
-- The lists are what the creative team needs to hear about: generations,
-- uploads, favorites and folders created since the marker are gone after the
-- restore (their files stay in Cloud Storage; the gs:// URIs are listed), and
-- rows created before it but changed since go back to how they were. Rows
-- deleted since the marker come back; no query can list them, because the row
-- is no longer here to read.
--
-- The marker is up to a minute earlier than the backup, so a row from that
-- minute can be listed here and still survive the restore. Read the list as
-- "may be lost", and check a row after the restore if it matters.
--
-- Read only. The per-table summary covers every table with a created_at or
-- updated_at column, including tables the new code added; the detailed lists
-- use only columns the old code also has, so the file runs at any revision.

\set ON_ERROR_STOP on
\set QUIET on

\if :{?marker_at}
\else
    \warn 'marker_at is required: the marker_at line of the marker file for the backup you are restoring.'
    DO $$ BEGIN RAISE EXCEPTION 'marker_at is not set'; END $$;
\endif

BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;

\echo
\echo '== Rows per table created, or changed, at or after the marker'
SELECT string_agg(
           format(
               'SELECT %L AS table_name, %s AS created_since_marker, %s AS changed_since_marker FROM %I',
               table_name,
               CASE WHEN has_created
                    THEN format('count(*) FILTER (WHERE created_at >= %L::timestamptz)', :'marker_at')
                    ELSE 'NULL::bigint' END,
               CASE WHEN has_updated AND has_created
                    THEN format('count(*) FILTER (WHERE created_at < %1$L::timestamptz AND updated_at >= %1$L::timestamptz)', :'marker_at')
                    WHEN has_updated
                    THEN format('count(*) FILTER (WHERE updated_at >= %L::timestamptz)', :'marker_at')
                    ELSE 'NULL::bigint' END,
               table_name),
           ' UNION ALL ' ORDER BY table_name)
       || ' ORDER BY 1' AS summary_sql
FROM (
    SELECT c.table_name,
           bool_or(c.column_name = 'created_at') AS has_created,
           bool_or(c.column_name = 'updated_at') AS has_updated
    FROM information_schema.columns c
    JOIN information_schema.tables t
      ON t.table_schema = c.table_schema AND t.table_name = c.table_name
    WHERE c.table_schema = 'public'
      AND t.table_type = 'BASE TABLE'
      AND c.column_name IN ('created_at', 'updated_at')
    GROUP BY c.table_name
) timed
\gset
:summary_sql;

\echo
\echo '== Generations created at or after the marker (gone after the restore)'
SELECT id, created_at, user_email, mime_type, model, status,
       left(coalesce(prompt, ''), 80) AS prompt,
       array_to_string(gcs_uris, ' ') AS gcs_uris
FROM media_items
WHERE created_at >= :'marker_at'::timestamptz
ORDER BY id;

\echo
\echo '== Generations created before the marker and changed since (they go back, for example to processing)'
SELECT id, created_at, updated_at, user_email, status, deleted_at
FROM media_items
WHERE created_at < :'marker_at'::timestamptz
  AND updated_at >= :'marker_at'::timestamptz
ORDER BY id;

\echo
\echo '== Uploads created at or after the marker (gone after the restore)'
SELECT sa.id, sa.created_at, u.email AS user_email, sa.original_filename, sa.mime_type, sa.gcs_uri
FROM source_assets sa
LEFT JOIN users u ON u.id = sa.user_id
WHERE sa.created_at >= :'marker_at'::timestamptz
ORDER BY sa.id;

\echo
\echo '== Favorites added at or after the marker (gone after the restore)'
SELECT f.id, f.created_at, u.email AS user_email, f.media_item_id
FROM media_item_favorites f
LEFT JOIN users u ON u.id = f.user_id
WHERE f.created_at >= :'marker_at'::timestamptz
ORDER BY f.id;

\echo
\echo '== Folders created at or after the marker (gone after the restore)'
SELECT id, created_at, user_email, name, parent_id
FROM folders
WHERE created_at >= :'marker_at'::timestamptz
ORDER BY id;

\echo
\echo '== Users who first signed in at or after the marker (they are created again on their next sign-in)'
SELECT id, created_at, email
FROM users
WHERE created_at >= :'marker_at'::timestamptz
ORDER BY id;

\echo
\echo '== Per person: what they lose (for the notice)'
SELECT lower(user_email) AS user_email,
       sum(generations) AS generations,
       sum(uploads) AS uploads,
       sum(favorites) AS favorites,
       sum(folders) AS folders
FROM (
    SELECT user_email, 1 AS generations, 0 AS uploads, 0 AS favorites, 0 AS folders
    FROM media_items WHERE created_at >= :'marker_at'::timestamptz
    UNION ALL
    SELECT u.email, 0, 1, 0, 0
    FROM source_assets sa LEFT JOIN users u ON u.id = sa.user_id
    WHERE sa.created_at >= :'marker_at'::timestamptz
    UNION ALL
    SELECT u.email, 0, 0, 1, 0
    FROM media_item_favorites f LEFT JOIN users u ON u.id = f.user_id
    WHERE f.created_at >= :'marker_at'::timestamptz
    UNION ALL
    SELECT user_email, 0, 0, 0, 1
    FROM folders WHERE created_at >= :'marker_at'::timestamptz
) lost
GROUP BY 1
ORDER BY 1;

COMMIT;
