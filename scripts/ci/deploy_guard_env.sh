# shellcheck shell=sh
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

# Sourced by deploy_guard.sh and deploy_gate.sh so the guard writes its
# decision where the gate reads it. /workspace persists between build steps;
# DEPLOY_GUARD_WORKSPACE only exists so tests can point it elsewhere.
DEPLOY_GUARD_DECISION_FILE="${DEPLOY_GUARD_DECISION_FILE:-${DEPLOY_GUARD_WORKSPACE:-/workspace}/.deploy-guard-decision}"
export DEPLOY_GUARD_DECISION_FILE
