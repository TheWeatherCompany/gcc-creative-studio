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

# Runs deploy_guard.py with gcloud's own Python. The cloud-sdk image has no
# python3 on PATH; its Dockerfile asserts that, and asserts that
# `gcloud info --format='value(basic.python_location)'` names the bundled
# interpreter, which is what this asks for.

set -eu

here=$(dirname "$0")
# shellcheck source=scripts/ci/deploy_guard_env.sh
. "$here/deploy_guard_env.sh"

if ! python=$(gcloud info --format='value(basic.python_location)') || [ -z "$python" ]; then
  echo "DEPLOY GUARD: could not verify build ordering, refusing to deploy: gcloud did not report its Python interpreter." >&2
  exit 1
fi
exec "$python" "$here/deploy_guard.py"
