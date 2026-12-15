#!/bin/sh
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

# Runs the deploy command given as arguments only if deploy_guard.py decided
# "deploy". Cloud Build has no conditional steps, so the deploy step is wrapped
# in this. POSIX sh: it runs in both the cloud-sdk and node:24-alpine images.
#
# No decision means the guard step did not run (or failed). Refuse rather than
# deploy unguarded.

set -eu

# shellcheck source=scripts/ci/deploy_guard_env.sh
. "$(dirname "$0")/deploy_guard_env.sh"
decision_file=$DEPLOY_GUARD_DECISION_FILE

if [ ! -f "$decision_file" ]; then
  echo "DEPLOY GUARD: no decision at $decision_file; the guard step did not run. Refusing to deploy." >&2
  exit 1
fi

decision=$(cat "$decision_file")
case "$decision" in
  deploy)
    exec "$@"
    ;;
  skip)
    echo "DEPLOY GUARD: deploy skipped; a newer build deploys instead (see the deploy guard step)."
    exit 0
    ;;
  *)
    echo "DEPLOY GUARD: unrecognised decision '$decision' in $decision_file. Refusing to deploy." >&2
    exit 1
    ;;
esac
