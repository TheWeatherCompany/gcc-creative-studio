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

# Checks a restored database against the marker taken before its backup.
#
#   restore_check.sh MARKER_FILE
#
# MARKER_FILE is the output of restore_marker.sql from just before the backup
# that was restored (marker-c2.txt or marker-c4.txt). The database is the one
# $DATABASE_URL names; psql is $PSQL if set, else psql on PATH.
#
# It reruns restore_marker.sql with the marker's own time and compares:
#   RESTORE-VERSION-OK / RESTORE-VERSION-FAILED  alembic_version is the
#       marker's (651c4819409e for the C.2 backup).
#   RESTORE-ROWS-OK / RESTORE-ROWS-FAILED  every table holds exactly as many
#       rows created before the marker time as it did at the marker.
# Tables with no timestamp are printed as INFO lines and not judged.
#
# Exit status: 0 when both are OK, 1 when either failed, 2 when the check could
# not run (RESTORE-CHECK-ERROR).

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PSQL="${PSQL:-psql}"

error() { echo "RESTORE-CHECK-ERROR: $*"; exit 2; }

[[ $# -eq 1 ]] || error "usage: restore_check.sh MARKER_FILE"
marker_file="$1"
[[ -r "$marker_file" ]] || error "cannot read $marker_file"
[[ -n "${DATABASE_URL:-}" ]] || error "DATABASE_URL is not set"

marker_at="$(sed -n 's/^marker_at|//p' "$marker_file")"
want_version="$(sed -n 's/^alembic_version|//p' "$marker_file")"
[[ -n "$marker_at" && -n "$want_version" ]] \
  || error "$marker_file has no marker_at or alembic_version line; is it a restore_marker.sql output?"
grep -q '^rows|' "$marker_file" || error "$marker_file has no rows lines"

if ! now="$("$PSQL" -X -At -v ON_ERROR_STOP=1 -v marker_at="$marker_at" \
  -f "$SCRIPT_DIR/restore_marker.sql" "$DATABASE_URL" 2>&1)"; then
  printf '%s\n' "$now" | tail -5
  error "psql failed; is the instance up and DATABASE_URL right?"
fi

status=0
got_version="$(printf '%s\n' "$now" | sed -n 's/^alembic_version|//p')"
if [[ "$got_version" == "$want_version" ]]; then
  echo "RESTORE-VERSION-OK ($got_version)"
else
  echo "RESTORE-VERSION-FAILED (expected $want_version, got ${got_version:-nothing})"
  status=1
fi

# Join the two "rows|" lists on table name, so a table missing from either side
# shows up as a difference rather than being skipped.
diffs="$(join -t '|' -a 1 -a 2 -e MISSING -o 0,1.2,2.2 \
  <(sed -n 's/^rows|//p' "$marker_file" | sort -t '|' -k1,1) \
  <(printf '%s\n' "$now" | sed -n 's/^rows|//p' | sort -t '|' -k1,1) \
  | awk -F '|' '$2 != $3 { printf "  %s: marker %s, restored %s\n", $1, $2, $3 }')"
tables="$(grep -c '^rows|' "$marker_file")"
if [[ -z "$diffs" ]]; then
  echo "RESTORE-ROWS-OK ($tables tables match the marker)"
else
  echo "RESTORE-ROWS-FAILED (rows created before $marker_at differ from the marker):"
  printf '%s\n' "$diffs"
  status=1
fi

join -t '|' -a 1 -a 2 -e MISSING -o 0,1.2,2.2 \
  <(sed -n 's/^info|//p' "$marker_file" | sort -t '|' -k1,1) \
  <(printf '%s\n' "$now" | sed -n 's/^info|//p' | sort -t '|' -k1,1) \
  | awk -F '|' '{ printf "INFO %s: marker %s, now %s (not judged: no timestamp)\n", $1, $2, $3 }'

exit "$status"
