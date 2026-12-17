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

# Runs the code that is in prod today against the schema the cutover migrates
# to. During the migration window the old API and worker keep serving while
# the migrations run, and after a rollback an older image can sit over the
# newer schema, so the old code has to keep working at every step.
#
# What it does, on a throwaway local Postgres (embedded `pgserver`, no Docker):
#   1. builds a database at the revision prod is at (651c4819409e) with the OLD
#      checkout's Alembic, and loads synthetic rows (old_code_seed.sql);
#   2. runs old_code_schema_probe.py with the old code (reads, writes and
#      startup against the live schema);
#   3. applies the NEW checkout's migrations one checkpoint at a time, in the
#      order docs/phase-3-handoff.md lists, and repeats the probe after each;
#   4. runs item_lineage_invariant.sql, and a negative control proving it can
#      fail; then item_lineage_gap_backfill.sql on rows written after the
#      backfill (a dry run first, then twice for real), to show it fills only
#      the gap, the dry run rolls back, and a rerun adds nothing;
#   5. runs the old checkout's backend test suite with the DB_* environment
#      pointing at that database, and reports how many connections the suite
#      opened (the suite mocks the database; see the handoff doc).
#
# The old checkout is a temporary `git worktree` of OLD_REF. Everything this
# creates lives in one directory that the EXIT trap removes after stopping the
# Postgres it started.
#
# Needs: git, uv, and network access for `uv` to fetch pgserver and the old
# checkout's locked dependencies. Run it with the Claude sandbox off (it opens
# a TCP port and writes under /tmp).
#
# Exit status: 0 when every probe, the invariant and the old suite pass;
# 1 when any failed (the summary names them); 2 on a usage or setup error.

set -euo pipefail

OLD_REF="8c09b52"
SKIP_SUITE=0
KEEP_WORK=0
REPORT_DIR=""

usage() {
  cat <<'EOF'
Usage: old_code_on_new_schema.sh [--old-ref REF] [--skip-suite] [--report-dir DIR] [--keep-work-dir]

  --old-ref REF      Commit whose code and tests run against the new schema
                     (default: 8c09b52, main before the upstream merge).
  --skip-suite       Run the probes and the invariant only.
  --report-dir DIR   Copy the per-step logs and the failing test list here.
  --keep-work-dir    Do not delete the temporary directory (it still stops
                     Postgres and removes the worktree).
EOF
}

while (($#)); do
  case "$1" in
    --old-ref) OLD_REF="${2:?--old-ref needs a value}"; shift 2 ;;
    --skip-suite) SKIP_SUITE=1; shift ;;
    --report-dir) REPORT_DIR="${2:?--report-dir needs a value}"; shift 2 ;;
    --keep-work-dir) KEEP_WORK=1; shift ;;
    -h | --help) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

# The revision prod is at, and the checkpoints to the new head, in graph order.
# docs/phase-3-handoff.md carries the same list with the reason for each stop;
# scripts/upstream-sync/tests/test_migration_checkpoints.py keeps the two, and
# the Alembic graph, from drifting apart.
START_REVISION="651c4819409e"
#
# The first stop is e5f6a7b8c9d0, not earlier: the upstream branch rebuilds
# unified_gallery_view without folder_id (f7df23ff0c1d, 7ec3aed70c3f and
# 7a8b9c0d1e2f each leave it that way) and only the tie-in revision
# d4e5f6a7b8c9 puts folder_id back. The old code selects folder_id, so a stop
# before it breaks the old gallery. Alembic runs one `upgrade` in one
# transaction (env.py leaves transaction_per_migration off), so the gap is
# never visible when they go in a single run.
CHECKPOINTS=(
  e5f6a7b8c9d0
  8fc57c521452
  31a0c8217a51
  b7e2d9c4f1a3
  c8f4a2e91d05
  c8f3a1b2d4e5
  a9e4c2f18b07
  c8d4e2f1a9b0
  b3d9f7e2a1c6
  d4f9a2b7c1e3
)

# A short path: a Unix socket path over 103 bytes is rejected on macOS.
WORK_DIR="$(mktemp -d /tmp/ocns.XXXXXX)"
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

command -v git >/dev/null || { echo "git not found" >&2; exit 2; }
command -v uv >/dev/null || { echo "uv not found" >&2; exit 2; }
git -C "$REPO_ROOT" rev-parse --verify --quiet "$OLD_REF^{commit}" >/dev/null \
  || { echo "unknown --old-ref: $OLD_REF" >&2; exit 2; }
[[ -n "$REPORT_DIR" ]] && mkdir -p "$REPORT_DIR"

# --- Old checkout -----------------------------------------------------------
step "Checking out $OLD_REF as a temporary worktree"
git -C "$REPO_ROOT" worktree add --detach --quiet "$OLD_TREE" "$OLD_REF"
WORKTREE_ADDED=1
( cd "$OLD_TREE/backend" && uv sync --all-extras --python 3.12 --frozen --quiet )

# --- Postgres ---------------------------------------------------------------
step "Starting a local Postgres from the pgserver package"
PG_BIN="$(cd "$WORK_DIR" && uv run --no-project --python 3.12 --with pgserver python -c \
  'import os, pgserver; print(os.path.join(os.path.dirname(pgserver.__file__), "pginstall", "bin"))')"
PG_PORT="$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')"
mkdir "$WORK_DIR/sock"
"$PG_BIN/initdb" -D "$PGDATA" -U postgres --auth=trust -E UTF8 >"$WORK_DIR/initdb.log"
PG_STARTED=1
"$PG_BIN/pg_ctl" start -w -D "$PGDATA" -l "$WORK_DIR/postgres.log" \
  -o "-p $PG_PORT -c listen_addresses=127.0.0.1 -c unix_socket_directories=$WORK_DIR/sock -c log_connections=on" \
  >/dev/null
"$PG_BIN/createdb" -h 127.0.0.1 -p "$PG_PORT" -U postgres creative_studio

# The backend reads these (src/config/config_service.py); nothing here can
# reach Cloud SQL because INSTANCE_CONNECTION_NAME stays empty.
export PROJECT_ID="dummy-project-id" ENVIRONMENT="local"
export DB_HOST="127.0.0.1" DB_PORT="$PG_PORT" DB_USER="postgres" DB_PASS="x" DB_NAME="creative_studio"
unset INSTANCE_CONNECTION_NAME USE_CLOUD_SQL_AUTH_PROXY

psql_db() { "$PG_BIN/psql" -h 127.0.0.1 -p "$PG_PORT" -U postgres creative_studio -X -q "$@"; }
old_backend() { ( cd "$OLD_TREE/backend" && PYTHONPATH=. "$@" ); }
save_report() { [[ -z "$REPORT_DIR" ]] || cp "$1" "$REPORT_DIR/$2"; }

probe() {
  local label="$1" log
  log="$WORK_DIR/probe-${label//[^A-Za-z0-9]/_}.log"
  if old_backend uv run --frozen python "$SCRIPT_DIR/old_code_schema_probe.py" \
    --label "$label" >"$log" 2>&1; then
    printf 'probe OK    %s\n' "$label"
  else
    printf 'probe FAIL  %s\n' "$label"
    grep -E '^(FAIL|[0-9]+ check)' "$log" || tail -20 "$log"
    fail "probe at $label"
  fi
  save_report "$log" "$(basename "$log")"
}

# --- Schema at prod's revision ---------------------------------------------
step "Building the database at $START_REVISION with the old checkout's Alembic"
old_backend uv run --frozen alembic upgrade "$START_REVISION" >"$WORK_DIR/alembic-start.log" 2>&1 \
  || { tail -20 "$WORK_DIR/alembic-start.log"; echo "could not build the start schema" >&2; exit 2; }
psql_db -v ON_ERROR_STOP=1 -f "$SCRIPT_DIR/old_code_seed.sql"
probe "$START_REVISION (before any migration)"

# --- Stepped migration with the new checkout --------------------------------
for revision in "${CHECKPOINTS[@]}"; do
  step "Checkpoint $revision (new checkout's Alembic)"
  log="$WORK_DIR/alembic-$revision.log"
  start=$(date +%s)
  if ! ( cd "$REPO_ROOT/backend" && uv run --frozen alembic upgrade "$revision" ) >"$log" 2>&1; then
    tail -25 "$log"
    fail "migration to $revision"
    echo "Cannot continue past a failed migration." >&2
    break
  fi
  printf 'applied in %ss; alembic_version: %s\n' "$(($(date +%s) - start))" \
    "$(psql_db -At -c "SELECT string_agg(version_num, ', ' ORDER BY version_num) FROM alembic_version")"
  save_report "$log" "alembic-$revision.log"
  probe "$revision"
done

# --- Invariants ------------------------------------------------------------
step "item_lineage invariant"
if psql_db -v ON_ERROR_STOP=1 -f "$SCRIPT_DIR/item_lineage_invariant.sql" >"$WORK_DIR/invariant.log" 2>&1; then
  grep -E 'info|ok|holds' "$WORK_DIR/invariant.log" || true
else
  tail -15 "$WORK_DIR/invariant.log"
  fail "item_lineage invariant"
fi
save_report "$WORK_DIR/invariant.log" invariant.log

step "Negative control: the invariant must fail, with its own message, when an edge is missing"
# One psql session, so the BEGIN and the DELETE are in force when the file runs
# and everything rolls back when the session ends. The DELETE reports how many
# rows it removed; the run only counts if exactly one went and the failure is
# the invariant's own, not a connection or SQL error.
if control_out=$(psql_db -v ON_ERROR_STOP=1 -c "BEGIN" \
  -c "WITH d AS (DELETE FROM item_lineage WHERE id = (SELECT min(id) FROM item_lineage) RETURNING 1) SELECT 'deleted=' || count(*) AS control FROM d" \
  -f "$SCRIPT_DIR/item_lineage_invariant.sql" 2>&1); then
  fail "item_lineage invariant passed with an edge deleted (it cannot fail)"
elif [[ "$control_out" != *"deleted=1"* ]]; then
  echo "$control_out" | tail -5
  fail "negative control did not delete exactly one item_lineage row"
elif [[ "$control_out" != *"item_lineage invariant failed: edges missing from item_lineage=1"* ]]; then
  echo "$control_out" | tail -5
  fail "negative control failed for a reason other than the invariant's own message"
else
  echo "invariant failed with its own message after one edge was deleted"
fi

step "Cutoff control: a row the old API writes after step 8 is missing an edge, unless the cutoff excludes it"
cutoff="$(psql_db -At -c "SELECT now()")"
late_row="INSERT INTO media_items (workspace_id, user_email, user_id, mime_type, model, aspect_ratio, status, gcs_uris, thumbnail_uris, source_media_items) VALUES (1, 'late@example.com', 1, 'image/png', 'gemini-3-pro-image-preview', '1:1', 'processing', ARRAY[]::varchar[], ARRAY[]::varchar[], '[{\"media_item_id\": 1, \"media_index\": 0, \"role\": \"input\"}]')"
if psql_db -v ON_ERROR_STOP=1 -c "BEGIN" -c "$late_row" \
  -f "$SCRIPT_DIR/item_lineage_invariant.sql" >/dev/null 2>&1; then
  fail "a media item written after the backfill did not read as a missing edge without a cutoff"
elif ! psql_db -v ON_ERROR_STOP=1 -v lineage_cutoff="$cutoff" -c "BEGIN" -c "$late_row" \
  -f "$SCRIPT_DIR/item_lineage_invariant.sql" >/dev/null 2>&1; then
  fail "the invariant still failed with a cutoff before the late media item"
else
  echo "the late row fails the invariant without a cutoff and passes with one"
fi

step "Gap backfill: old-API video rows written after step 8 get their edges once, and nothing else changes"
# Three rows with the same source references: one after the cutoff with no
# edges (the gap), one after it that new code already gave an edge, one from
# before the cutoff. Only the first may be filled, and a rerun adds nothing.
gap_cutoff="$(psql_db -At -c "SELECT now()")"
gap_row() {
  printf "(1, 'gap@example.com', 1, 'video/mp4', 'veo-3.1-fast-generate-001', '16:9', 'processing', ARRAY[]::varchar[], ARRAY[]::varchar[], %s, %s, %s)" \
    "'[{\"asset_id\": 1, \"role\": \"input\"}]'" \
    "'[{\"media_item_id\": 5, \"media_index\": 0, \"role\": \"video_extension_source\"}]'" "$1"
}
gap_ids="$(psql_db -v ON_ERROR_STOP=1 -At -c "WITH r AS (INSERT INTO media_items (workspace_id, user_email, user_id, mime_type, model, aspect_ratio, status, gcs_uris, thumbnail_uris, source_assets, source_media_items, created_at) VALUES $(gap_row 'now()'), $(gap_row 'now()'), $(gap_row "timestamptz '$gap_cutoff' - interval '1 hour'") RETURNING id) SELECT string_agg(id::text, ' ' ORDER BY id) FROM r")"
read -r gap_new gap_covered gap_early <<<"$gap_ids"
psql_db -v ON_ERROR_STOP=1 -c "INSERT INTO item_lineage (workspace_id, child_type, child_id, parent_type, parent_id, role) VALUES (1, 'media_item', $gap_covered, 'media_item', 5, 'video_extension_source')" >/dev/null
gap_edges() {
  psql_db -At -c "SELECT string_agg(n::text, ' ') FROM (SELECT (SELECT count(*) FROM item_lineage WHERE child_type = 'media_item' AND child_id = c) AS n FROM unnest(ARRAY[$gap_new, $gap_covered, $gap_early]) WITH ORDINALITY AS u(c, o) ORDER BY o) s"
}
gap_run() { psql_db -v ON_ERROR_STOP=1 -v lineage_cutoff="$gap_cutoff" "$@" -f "$SCRIPT_DIR/item_lineage_gap_backfill.sql" 2>&1; }
if gap_nocutoff=$(psql_db -v ON_ERROR_STOP=1 -f "$SCRIPT_DIR/item_lineage_gap_backfill.sql" 2>&1) \
  || [[ "$gap_nocutoff" != *"lineage_cutoff is required"* || "$(gap_edges)" != "0 1 0" ]]; then
  echo "$gap_nocutoff" | tail -5
  fail "gap backfill without a lineage_cutoff did not refuse with its own message"
elif ! gap_dry=$(gap_run -v dry_run=1) \
  || [[ "$gap_dry" != *"inserted 2 edge(s)"* || "$gap_dry" != *"dry_run set: rolled back"* || "$(gap_edges)" != "0 1 0" ]]; then
  echo "$gap_dry" | tail -5
  fail "gap backfill dry run did not report 2 edges and roll back (edge counts $(gap_edges))"
elif ! gap_first=$(gap_run); then
  echo "$gap_first" | tail -5
  fail "item_lineage gap backfill (first run)"
elif [[ "$gap_first" != *"inserted 2 edge(s)"* || "$(gap_edges)" != "2 1 0" ]]; then
  echo "$gap_first" | tail -5
  fail "gap backfill first run: expected 2 edges on the gap row only, got edge counts $(gap_edges) (gap, covered, before cutoff)"
elif ! gap_second=$(gap_run) || [[ "$gap_second" != *"inserted 0 edge(s)"* || "$(gap_edges)" != "2 1 0" ]]; then
  echo "$gap_second" | tail -5
  fail "gap backfill rerun changed item_lineage (edge counts $(gap_edges))"
else
  psql_db -v ON_ERROR_STOP=1 -c "DELETE FROM item_lineage WHERE child_type = 'media_item' AND child_id IN ($gap_covered, $gap_early)" \
    -c "DELETE FROM media_items WHERE id IN ($gap_covered, $gap_early)" >/dev/null
  if psql_db -v ON_ERROR_STOP=1 -f "$SCRIPT_DIR/item_lineage_invariant.sql" >/dev/null 2>&1; then
    echo "the gap row got the edges the invariant derives, the other rows were left alone, and a rerun inserted nothing"
  else
    fail "the invariant without a cutoff failed after the gap backfill"
  fi
fi
psql_db -v ON_ERROR_STOP=1 -c "DELETE FROM item_lineage WHERE child_type = 'media_item' AND child_id IN ($gap_new, $gap_covered, $gap_early)" \
  -c "DELETE FROM media_items WHERE id IN ($gap_new, $gap_covered, $gap_early)" >/dev/null

# --- The old suite ----------------------------------------------------------
if ((SKIP_SUITE)); then
  step "Skipping the old test suite (--skip-suite)"
else
  step "Running $OLD_REF's backend test suite with DB_* pointing at the migrated database"
  psql_db -c "SELECT pg_stat_reset()" >/dev/null
  log_offset=$(wc -c <"$WORK_DIR/postgres.log")
  suite_log="$WORK_DIR/old-suite.log"
  set +e
  ( cd "$OLD_TREE/backend" && uv run --frozen pytest tests -q -p no:cacheprovider \
    -o log_cli=false --tb=short -rfE --basetemp "$WORK_DIR/pt" ) >"$suite_log" 2>&1
  suite_status=$?
  set -e
  tail -5 "$suite_log"
  suite_connections=$(tail -c "+$((log_offset + 1))" "$WORK_DIR/postgres.log" \
    | grep -c 'connection authorized: user=postgres database=creative_studio' || true)
  suite_xacts=$(psql_db -At -c "SELECT xact_commit + xact_rollback FROM pg_stat_database WHERE datname = 'creative_studio'")
  echo "database activity during the suite: $suite_connections connection(s), $suite_xacts transaction(s) (this query adds one)"
  grep -E '^(FAILED|ERROR) ' "$suite_log" | sed -E 's/ - .*//' | sort -u >"$WORK_DIR/old-suite-failures.txt" || true
  save_report "$suite_log" old-suite.log
  save_report "$WORK_DIR/old-suite-failures.txt" old-suite-failures.txt
  if ((suite_status != 0)); then
    echo "failing tests:"
    cat "$WORK_DIR/old-suite-failures.txt"
    fail "old test suite (pytest exit $suite_status)"
  fi
fi

# --- Summary ---------------------------------------------------------------
step "Summary"
if ((${#FAILED[@]})); then
  printf 'FAILED (%d):\n' "${#FAILED[@]}"
  printf '  - %s\n' "${FAILED[@]}"
  exit 1
fi
echo "Old code (${OLD_REF}) passed every probe, the invariant and the old suite on the new schema."
