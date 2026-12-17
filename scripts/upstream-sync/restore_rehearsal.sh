#!/usr/bin/env bash
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# Rehearses the database half of "Restoring the database" in
# docs/phase-3-handoff.md on a throwaway local Postgres (embedded `pgserver`,
# no Docker, no Cloud SQL). A pg_dump stands in for the Cloud SQL backup and
# dropping and reloading the database stands in for `gcloud sql backups
# restore` onto the same instance; everything else is the files the runbook
# runs on prod:
#
#   1. builds a database at 651c4819409e with the OLD checkout's Alembic and
#      loads old_code_seed.sql, dated two hours back;
#   2. takes the C.2 marker (restore_marker.sql), writes one row between the
#      marker and the backup, and dumps the database (the C.2 backup);
#   3. writes rows as the old API would during steps 1 and 2, migrates to
#      8fc57c521452, takes the C.4 marker and dumps again (the C.4 backup);
#   4. migrates to the new head and writes rows as the new code would;
#   5. on that database, runs restore_lost_rows.sql and requires it to list
#      exactly the rows written after the C.2 marker, and runs
#      restore_sequence_floor.sql;
#   6. restores the C.2 dump, applies the sequence floor, and requires
#      restore_check.sh to pass, the old code's probe to pass, the rows written
#      after the backup to be gone and a new row to get an unused ID;
#   7. restores the C.4 dump and requires restore_check.sh and the probe to
#      pass at 8fc57c521452.
# Each check has a control that must fail: restore_check.sh on the unrestored
# database and on a marker with one count changed, the lost-rows report without
# a marker time, and the sequence before the floor is applied.
#
# The old checkout is a temporary `git worktree` of OLD_REF. Everything lives in
# one directory that the EXIT trap removes after stopping the Postgres it
# started.
#
# Needs: git, uv, and network access for `uv` to fetch pgserver and the old
# checkout's locked dependencies. Run it with the Claude sandbox off.
#
# Exit status: 0 when every check passed, 1 when any failed (the summary names
# them), 2 on a usage or setup error.

set -euo pipefail

OLD_REF="8c09b52"
KEEP_WORK=0

usage() {
  cat <<'EOF'
Usage: restore_rehearsal.sh [--old-ref REF] [--keep-work-dir]

  --old-ref REF      Commit whose Alembic builds the start schema and whose
                     code runs the probe (default: 8c09b52, main before the
                     upstream merge).
  --keep-work-dir    Do not delete the temporary directory (it still stops
                     Postgres and removes the worktree).
EOF
}

while (($#)); do
  case "$1" in
    --old-ref) OLD_REF="${2:?--old-ref needs a value}"; shift 2 ;;
    --keep-work-dir) KEEP_WORK=1; shift ;;
    -h | --help) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

START_REVISION="651c4819409e"
# The checkpoints come from old_code_on_new_schema.sh, the list that
# scripts/upstream-sync/tests/test_migration_checkpoints.py keeps in step with
# the Alembic graph and docs/phase-3-handoff.md, so they cannot drift here.
read -r -a CHECKPOINTS <<<"$(sed -n '/^CHECKPOINTS=(/,/^)/s/^  \([0-9a-f]\{12\}\)$/\1/p' \
  "$SCRIPT_DIR/old_code_on_new_schema.sh" | tr '\n' ' ')"
((${#CHECKPOINTS[@]} >= 3)) \
  || { echo "could not read CHECKPOINTS from old_code_on_new_schema.sh (got ${#CHECKPOINTS[@]})" >&2; exit 2; }
# Migration step 2's target: the C.4 backup is taken here, before step 3.
C4_REVISION="${CHECKPOINTS[1]}"
HEAD_REVISION="${CHECKPOINTS[${#CHECKPOINTS[@]} - 1]}"

# A short path: a Unix socket path over 103 bytes is rejected on macOS.
WORK_DIR="$(mktemp -d /tmp/rrh.XXXXXX)"
OLD_TREE="$WORK_DIR/old"
PGDATA="$WORK_DIR/pgdata"
PG_BIN=""
PG_STARTED=0
WORKTREE_ADDED=0
FAILED=()

cleanup() {
  local status=$?
  trap - EXIT INT TERM
  if ((PG_STARTED)); then
    "$PG_BIN/pg_ctl" stop -D "$PGDATA" -m fast >/dev/null 2>&1 || true
    if pgrep -f "postgres -D $PGDATA" >/dev/null 2>&1; then
      echo "WARNING: a postgres for $PGDATA is still running; stop it with" >&2
      echo "  $PG_BIN/pg_ctl stop -D $PGDATA -m immediate" >&2
      KEEP_WORK=1
    fi
  fi
  if ((WORKTREE_ADDED)); then
    git -C "$REPO_ROOT" worktree remove --force "$OLD_TREE" >/dev/null 2>&1 || true
    git -C "$REPO_ROOT" worktree prune >/dev/null 2>&1 || true
  fi
  if ((KEEP_WORK)); then
    echo "Kept $WORK_DIR" >&2
  else
    rm -rf "$WORK_DIR"
  fi
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

step() { printf '\n==> %s\n' "$*"; }
fail() { FAILED+=("$1"); printf 'FAILED: %s\n' "$1"; }
ok() { printf 'ok: %s\n' "$1"; }

command -v git >/dev/null || { echo "git not found" >&2; exit 2; }
command -v uv >/dev/null || { echo "uv not found" >&2; exit 2; }
git -C "$REPO_ROOT" rev-parse --verify --quiet "$OLD_REF^{commit}" >/dev/null \
  || { echo "unknown --old-ref: $OLD_REF" >&2; exit 2; }

# --- Old checkout and Postgres ---------------------------------------------
step "Checking out $OLD_REF as a temporary worktree"
git -C "$REPO_ROOT" worktree add --detach --quiet "$OLD_TREE" "$OLD_REF"
WORKTREE_ADDED=1
( cd "$OLD_TREE/backend" && uv sync --all-extras --python 3.12 --frozen --quiet )

step "Starting a local Postgres from the pgserver package"
PG_BIN="$(cd "$WORK_DIR" && uv run --no-project --python 3.12 --with pgserver python -c \
  'import os, pgserver; print(os.path.join(os.path.dirname(pgserver.__file__), "pginstall", "bin"))')"
PG_PORT="$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')"
mkdir "$WORK_DIR/sock"
"$PG_BIN/initdb" -D "$PGDATA" -U postgres --auth=trust -E UTF8 >"$WORK_DIR/initdb.log"
PG_STARTED=1
"$PG_BIN/pg_ctl" start -w -D "$PGDATA" -l "$WORK_DIR/postgres.log" \
  -o "-p $PG_PORT -c listen_addresses=127.0.0.1 -c unix_socket_directories=$WORK_DIR/sock" \
  >/dev/null
"$PG_BIN/createdb" -h 127.0.0.1 -p "$PG_PORT" -U postgres creative_studio

export PROJECT_ID="dummy-project-id" ENVIRONMENT="local" RUN_MIGRATIONS_ON_STARTUP="false"
export DB_HOST="127.0.0.1" DB_PORT="$PG_PORT" DB_USER="postgres" DB_PASS="x" DB_NAME="creative_studio"
unset INSTANCE_CONNECTION_NAME USE_CLOUD_SQL_AUTH_PROXY
# restore_check.sh reads these, as it does on prod.
export DATABASE_URL="postgresql://postgres@127.0.0.1:$PG_PORT/creative_studio"
export PSQL="$PG_BIN/psql"

psql_db() { "$PG_BIN/psql" -h 127.0.0.1 -p "$PG_PORT" -U postgres creative_studio -X -q -v ON_ERROR_STOP=1 "$@"; }
scalar() { psql_db -At -c "$1"; }
old_backend() { ( cd "$OLD_TREE/backend" && PYTHONPATH=. "$@" ); }
new_alembic() {
  ( cd "$REPO_ROOT/backend" && uv run --frozen alembic upgrade "$1" ) >"$WORK_DIR/alembic-$1.log" 2>&1 \
    || { tail -20 "$WORK_DIR/alembic-$1.log"; echo "migration to $1 failed" >&2; exit 2; }
}

probe() {
  local label="$1" log="$WORK_DIR/probe-$2.log"
  if old_backend uv run --frozen python "$SCRIPT_DIR/old_code_schema_probe.py" \
    --label "$label" >"$log" 2>&1; then
    ok "old code probe passes $label"
  else
    grep -E '^(FAIL|[0-9]+ check)' "$log" || tail -20 "$log"
    fail "old code probe $label"
  fi
}

# One media_items row in the columns every revision has; prints its id.
new_item() {
  scalar "INSERT INTO media_items (workspace_id, user_email, user_id, mime_type, model, aspect_ratio, status, gcs_uris, thumbnail_uris, prompt) VALUES (1, 'admin@example.com', 1, 'image/png', 'gemini-3-pro-image-preview', '1:1', 'processing', ARRAY['gs://b/$1.png']::varchar[], ARRAY[]::varchar[], '$1') RETURNING id"
}
new_upload() {
  scalar "INSERT INTO source_assets (workspace_id, user_id, gcs_uri, original_filename, mime_type, aspect_ratio, file_hash, scope, asset_type) VALUES (1, 2, 'gs://b/$1.png', '$1.png', 'image/png', '1:1', '$1', 'private', 'generic_image') RETURNING id"
}
new_favorite() { scalar "INSERT INTO media_item_favorites (user_id, media_item_id) VALUES (2, $1) RETURNING id"; }
new_folder() { scalar "INSERT INTO folders (workspace_id, user_id, user_email, name) VALUES (1, 1, 'admin@example.com', '$1') RETURNING id"; }
present() { scalar "SELECT count(*) FROM $1 WHERE id = $2"; }

# Ids in the first column of one section of restore_lost_rows.sql's output
# (psql -A -F '|'), as a sorted, space-separated list.
section_ids() {
  awk -v title="$2" -F '|' '
    index($0, title) == 1 { on = 1; header = 1; next }
    on && header { header = 0; next }
    on && /^\(/ { exit }
    on && NF { print $1 }
  ' "$1" | sort -n | tr '\n' ' ' | sed 's/ $//'
}
sorted() { printf '%s\n' "$@" | sort -n | tr '\n' ' ' | sed 's/ $//'; }

restore_dump() {
  "$PG_BIN/dropdb" -h 127.0.0.1 -p "$PG_PORT" -U postgres --force creative_studio
  "$PG_BIN/createdb" -h 127.0.0.1 -p "$PG_PORT" -U postgres creative_studio
  "$PG_BIN/pg_restore" -h 127.0.0.1 -p "$PG_PORT" -U postgres -d creative_studio \
    --exit-on-error "$1"
}

# --- Prod today --------------------------------------------------------------
step "Building the database at $START_REVISION with the old checkout's Alembic"
old_backend uv run --frozen alembic upgrade "$START_REVISION" >"$WORK_DIR/alembic-start.log" 2>&1 \
  || { tail -20 "$WORK_DIR/alembic-start.log"; echo "could not build the start schema" >&2; exit 2; }
psql_db -f "$SCRIPT_DIR/old_code_seed.sql"
# The seed's rows are prod's existing data: date them before any marker.
for t in brand_guidelines folders media_item_favorites media_items media_templates source_assets tags users workflows workspaces; do
  psql_db -c "UPDATE $t SET created_at = created_at - interval '2 hours'" >/dev/null
  if [[ "$t" != media_item_favorites ]]; then
    psql_db -c "UPDATE $t SET updated_at = created_at" >/dev/null
  fi
done
psql_db -c "UPDATE workflow_runs SET started_at = coalesce(started_at, now()) - interval '2 hours'" >/dev/null

# --- C.2 ---------------------------------------------------------------------
step "C.2: marker, one write between the marker and the backup, then the backup"
psql_db -At -f "$SCRIPT_DIR/restore_marker.sql" >"$WORK_DIR/marker-c2.txt"
cat "$WORK_DIR/marker-c2.txt"
marker_c2="$(sed -n 's/^marker_at|//p' "$WORK_DIR/marker-c2.txt")"
between_item="$(new_item between-marker-and-backup)"
"$PG_BIN/pg_dump" -h 127.0.0.1 -p "$PG_PORT" -U postgres -Fc -f "$WORK_DIR/c2.dump" creative_studio

step "Old API writes during steps 1 and 2, then the C.4 marker and backup at $C4_REVISION"
window_item="$(new_item during-steps-1-and-2)"
window_favorite="$(new_favorite "$window_item")"
# A generation from before the marker finishes after the backup: the restore
# must put it back to processing, and the report must list it as changed.
changed_item="$(scalar "SELECT min(id) FROM media_items WHERE status = 'processing'")"
psql_db -c "UPDATE media_items SET status = 'completed', updated_at = now() WHERE id = $changed_item" >/dev/null
new_alembic "${CHECKPOINTS[0]}"
new_alembic "$C4_REVISION"
psql_db -At -f "$SCRIPT_DIR/restore_marker.sql" >"$WORK_DIR/marker-c4.txt"
"$PG_BIN/pg_dump" -h 127.0.0.1 -p "$PG_PORT" -U postgres -Fc -f "$WORK_DIR/c4.dump" creative_studio

step "Steps 3 to 10, then writes as the new code would make them"
for revision in "${CHECKPOINTS[@]:2}"; do
  new_alembic "$revision"
done
[[ "$(scalar "SELECT string_agg(version_num, ',') FROM alembic_version")" == "$HEAD_REVISION" ]] \
  || { echo "database is not at $HEAD_REVISION after the migrations" >&2; exit 2; }
post_item="$(new_item after-cutover)"
post_upload="$(new_upload after-cutover)"
post_favorite="$(new_favorite 1)"
post_folder="$(new_folder after-cutover)"
post_user="$(scalar "INSERT INTO users (email, roles, name, picture) VALUES ('new.person@example.com', ARRAY['user'], 'New', 'https://example.com/n.png') RETURNING id")"
broken_max_item="$(scalar "SELECT max(id) FROM media_items")"

# --- Before the restore --------------------------------------------------------
step "Control: restore_check.sh must fail on the database that was not restored"
if out="$("$SCRIPT_DIR/restore_check.sh" "$WORK_DIR/marker-c2.txt")"; then
  printf '%s\n' "$out"
  fail "restore_check.sh passed on a database at the new head"
elif [[ "$out" != *"RESTORE-VERSION-FAILED (expected $START_REVISION, got $HEAD_REVISION)"* ]]; then
  printf '%s\n' "$out"
  fail "restore_check.sh failed on the unrestored database for a reason other than the revision"
else
  ok "restore_check.sh reports RESTORE-VERSION-FAILED before the restore"
fi

step "R.3: what the C.2 restore loses (restore_lost_rows.sql), and the sequence floor"
if psql_db -f "$SCRIPT_DIR/restore_lost_rows.sql" >"$WORK_DIR/lost-nomarker.txt" 2>&1; then
  fail "restore_lost_rows.sql ran without marker_at"
elif ! grep -q 'marker_at is required' "$WORK_DIR/lost-nomarker.txt"; then
  tail -5 "$WORK_DIR/lost-nomarker.txt"
  fail "restore_lost_rows.sql refused without marker_at, but not with its own message"
else
  ok "restore_lost_rows.sql refuses to run without marker_at"
fi
if ! psql_db -A -F '|' -v marker_at="$marker_c2" -f "$SCRIPT_DIR/restore_lost_rows.sql" >"$WORK_DIR/lost-rows.txt" 2>&1; then
  tail -10 "$WORK_DIR/lost-rows.txt"
  fail "restore_lost_rows.sql failed at $HEAD_REVISION"
else
  check_section() {
    local title="$1" want="$2" got
    got="$(section_ids "$WORK_DIR/lost-rows.txt" "$title")"
    if [[ "$got" == "$want" ]]; then
      ok "lost-rows lists '$title' as [$got]"
    else
      fail "lost-rows '$title': expected [$want], got [$got]"
    fi
  }
  check_section "== Generations created at or after the marker" "$(sorted "$between_item" "$window_item" "$post_item")"
  check_section "== Generations created before the marker and changed since" "$changed_item"
  check_section "== Uploads created at or after the marker" "$post_upload"
  check_section "== Favorites added at or after the marker" "$(sorted "$window_favorite" "$post_favorite")"
  check_section "== Folders created at or after the marker" "$post_folder"
  check_section "== Users who first signed in at or after the marker" "$post_user"
  # Per person: generations, uploads, favorites, folders. admin@example.com
  # made the three generations and the folder; user 2 the upload and both
  # favorites. The notice is written from these lines.
  per_person="$(awk '/^== Per person/ { on = 1; next } on && /^\(/ { exit } on' "$WORK_DIR/lost-rows.txt" | sed 1d)"
  if [[ "$per_person" == $'admin@example.com|3|0|0|1\ncreator.mixed@example.com|0|1|2|0' ]]; then
    ok "lost-rows per person: admin 3 generations and 1 folder, creator 1 upload and 2 favorites"
  else
    fail "lost-rows per person: got [$per_person]"
  fi
  summary_media="$(awk -F '|' '/^== Rows per table/ { on = 1; next } on && $1 == "media_items" { print; exit }' "$WORK_DIR/lost-rows.txt")"
  [[ "$summary_media" == "media_items|3|1" ]] \
    || fail "lost-rows summary for media_items: expected [media_items|3|1] (created, changed), got [$summary_media]"
fi
psql_db -At -f "$SCRIPT_DIR/restore_sequence_floor.sql" >"$WORK_DIR/sequence-floor.sql"
for seq in folders media_item_favorites media_items source_assets users workspaces; do
  grep -q "public.${seq}_id_seq" "$WORK_DIR/sequence-floor.sql" \
    || fail "restore_sequence_floor.sql did not cover ${seq}_id_seq"
done

# --- The C.2 restore -----------------------------------------------------------
step "R.4: restore the C.2 backup over the database"
start=$(date +%s)
restore_dump "$WORK_DIR/c2.dump"
echo "restored in $(($(date +%s) - start))s (a local pg_restore of a small database; not a Cloud SQL figure)"

step "R.5: sequence floor"
seq_before="$(scalar "SELECT last_value FROM media_items_id_seq")"
if ((seq_before < broken_max_item)); then
  ok "without the floor media_items_id_seq is back at $seq_before, below the lost id $broken_max_item"
else
  fail "control: the restore did not move media_items_id_seq back (at $seq_before, lost ids up to $broken_max_item)"
fi
psql_db -f "$WORK_DIR/sequence-floor.sql" >/dev/null

step "R.7: checks on the restored database"
if out="$("$SCRIPT_DIR/restore_check.sh" "$WORK_DIR/marker-c2.txt")"; then
  printf '%s\n' "$out"
  ok "restore_check.sh passes after the C.2 restore"
else
  printf '%s\n' "$out"
  fail "restore_check.sh after the C.2 restore"
fi
awk -F '|' 'BEGIN { OFS = "|" } $1 == "rows" && $2 == "media_items" { $3 = $3 + 1 } { print }' \
  "$WORK_DIR/marker-c2.txt" >"$WORK_DIR/marker-c2-wrong.txt"
if out="$("$SCRIPT_DIR/restore_check.sh" "$WORK_DIR/marker-c2-wrong.txt")"; then
  fail "control: restore_check.sh passed with a marker whose media_items count is one higher"
elif [[ "$out" != *"RESTORE-ROWS-FAILED"*"media_items: marker"* ]]; then
  printf '%s\n' "$out"
  fail "control: restore_check.sh failed on a wrong count but did not name media_items"
else
  ok "restore_check.sh reports RESTORE-ROWS-FAILED and names media_items when a count differs"
fi
grep -v '^rows|users|' "$WORK_DIR/marker-c2.txt" >"$WORK_DIR/marker-c2-no-users.txt"
if out="$("$SCRIPT_DIR/restore_check.sh" "$WORK_DIR/marker-c2-no-users.txt")"; then
  fail "control: restore_check.sh passed with the users table missing from the marker"
elif [[ "$out" != *"users: marker MISSING"* ]]; then
  printf '%s\n' "$out"
  fail "control: restore_check.sh failed without the users line but did not report users as missing"
else
  ok "restore_check.sh reports a table missing from one side as MISSING"
fi
probe "after the C.2 restore" c2
for id in "$window_item" "$post_item"; do
  [[ "$(present media_items "$id")" == 0 ]] || fail "media_items $id, written after the backup, survived the restore"
done
[[ "$(present source_assets "$post_upload")" == 0 ]] || fail "the upload written after the backup survived the restore"
[[ "$(present media_items "$between_item")" == 1 ]] \
  || fail "media_items $between_item, written between the marker and the backup, is missing"
[[ "$(scalar "SELECT status FROM media_items WHERE id = $changed_item")" == processing ]] \
  || fail "media_items $changed_item did not go back to processing"
next_item="$(new_item after-restore)"
if ((next_item > broken_max_item)); then
  ok "the first generation after the restore gets id $next_item, above every lost id ($broken_max_item)"
else
  fail "the first generation after the restore reused id $next_item (lost ids up to $broken_max_item)"
fi
next_upload="$(new_upload after-restore)"
next_favorite="$(new_favorite 1)"
next_folder="$(new_folder after-restore)"
if ((next_upload > post_upload && next_favorite > post_favorite && next_folder > post_folder)); then
  ok "uploads, favorites and folders after the restore get ids above the lost ones too"
else
  fail "a lost id was reused: upload $next_upload (lost $post_upload), favorite $next_favorite (lost $post_favorite), folder $next_folder (lost $post_folder)"
fi

# --- The C.4 restore -----------------------------------------------------------
step "Restore the C.4 backup instead: the database stays at $C4_REVISION"
restore_dump "$WORK_DIR/c4.dump"
if out="$("$SCRIPT_DIR/restore_check.sh" "$WORK_DIR/marker-c4.txt")" \
  && [[ "$out" == *"RESTORE-VERSION-OK ($C4_REVISION)"* ]]; then
  printf '%s\n' "$out"
  ok "restore_check.sh passes after the C.4 restore"
else
  printf '%s\n' "$out"
  fail "restore_check.sh after the C.4 restore"
fi
probe "after the C.4 restore ($C4_REVISION)" c4
[[ "$(present media_items "$window_item")" == 1 ]] \
  || fail "media_items $window_item, written before the C.4 backup, is missing after the C.4 restore"

# --- Summary -------------------------------------------------------------------
step "Summary"
if ((${#FAILED[@]})); then
  printf 'FAILED (%d):\n' "${#FAILED[@]}"
  printf '  - %s\n' "${FAILED[@]}"
  exit 1
fi
echo "The restore procedure's database steps held at both backups."
