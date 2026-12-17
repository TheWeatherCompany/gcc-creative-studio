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

-- Writes the SQL that keeps a restored database from handing out an ID the
-- lost rows already used.
--
-- Why: a restore puts every sequence back to its value at the backup. The
-- next generation would then get the ID of a generation the restore threw
-- away, and the paused Cloud Tasks queue still holds tasks for those lost IDs.
-- The worker runs a task only while its row is PROCESSING, so a task for a
-- lost generation is skipped while that ID is unused, but would run its old
-- arguments into a new row that reused the ID. Links and logs that name a lost
-- ID would point at someone else's item too.
--
-- Run it on the database you are about to overwrite, BEFORE the restore, and
-- keep the output; run the output on the restored database before it takes
-- traffic (docs/phase-3-handoff.md, "Restoring the database", R.3 and R.5):
--
--     psql -X -At -v ON_ERROR_STOP=1 -f restore_sequence_floor.sql "$DATABASE_URL" > sequence-floor.sql
--     psql -X -v ON_ERROR_STOP=1 -f sequence-floor.sql "$DATABASE_URL"
--
-- The output is one statement. It moves each sequence up to the value it had
-- here and never down, and skips sequences the restored schema does not have
-- (tables the new code added).

\set ON_ERROR_STOP on
\set QUIET on
\pset format unaligned
\pset tuples_only on

SELECT 'SELECT f.seq, setval(to_regclass(f.seq), greatest(f.floor, coalesce(pg_sequence_last_value(to_regclass(f.seq)), 0)), true) AS moved_to'
       || ' FROM (VALUES '
       || string_agg(format('(%L, %s::bigint)', quote_ident(schemaname) || '.' || quote_ident(sequencename), last_value), ', '
                     ORDER BY sequencename)
       || ') AS f(seq, floor) WHERE to_regclass(f.seq) IS NOT NULL ORDER BY 1;'
FROM pg_sequences
WHERE schemaname = 'public'
  AND last_value IS NOT NULL;
