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

"""Decide whether this Cloud Build build may deploy.

Pushes to main can start several builds of one trigger at once, and they can
finish in any order. Only the newest may deploy: a build skips its deploy when
a newer build of the same trigger is QUEUED, WORKING or SUCCESS.

Writes "deploy" or "skip" to DEPLOY_GUARD_DECISION_FILE for deploy_gate.sh.
Exits non-zero, writing nothing, when the ordering cannot be verified, so the
deploy step never runs on a guess.

Reads BUILD_ID, LOCATION and PROJECT_ID (Cloud Build default substitutions),
SHORT_SHA and DEPLOY_GUARD_DECISION_FILE from the environment. Standard
library only. Started by deploy_guard.sh with gcloud's bundled Python, since
the cloud-sdk image has no python3 on PATH.
"""

from __future__ import annotations

import calendar
import json
import os
import re
import subprocess
import sys
import time

# A newer build in one of these states will deploy (or already has), so this
# one must not. FAILURE, CANCELLED, TIMEOUT and the rest will never deploy.
BLOCKING_STATUSES = frozenset({"QUEUED", "WORKING", "SUCCESS"})

_TIMESTAMP = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})$"
)


class GuardError(Exception):
    """The guard could not verify build ordering."""


def _timestamp_key(value: str) -> tuple[int, int]:
    """Returns (epoch seconds, nanoseconds) for an RFC 3339 timestamp.

    The API trims trailing zeros from fractional seconds, so the strings are
    not comparable as text.
    """
    match = _TIMESTAMP.match(value or "")
    if not match:
        raise GuardError(f"unparseable createTime {value!r}")
    whole, fraction, offset = match.groups()
    seconds = calendar.timegm(time.strptime(whole, "%Y-%m-%dT%H:%M:%S"))
    if offset != "Z":
        sign = 1 if offset[0] == "+" else -1
        seconds -= sign * (int(offset[1:3]) * 3600 + int(offset[4:6]) * 60)
    return seconds, int((fraction or "").ljust(9, "0"))


def _list_bound(key: tuple[int, int]) -> str:
    """Formats a createTime key floored to milliseconds, for the list filter.

    gcloud rewrites create_time to milliseconds by rounding, so passing the
    full value could move the bound past this build's createTime and drop a
    build created within the same millisecond. Flooring keeps the server's
    result a superset; the client-side check below is exact.
    """
    seconds, nanos = key
    whole = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(seconds))
    return f"{whole}.{nanos // 1_000_000:03d}Z"


def _gcloud_json(args: list[str]):
    """Runs gcloud with JSON output and returns the parsed result."""
    proc = subprocess.run(
        ["gcloud", *args, "--format=json"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise GuardError(
            f"`gcloud {' '.join(args)}` exited {proc.returncode}: "
            f"{proc.stderr.strip()}"
        )
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise GuardError(f"`gcloud {' '.join(args)}` returned invalid JSON: {e}") from e


def decide() -> tuple[str, str]:
    """Returns (decision, log line). Raises GuardError if unverifiable."""
    build_id = os.environ.get("BUILD_ID", "")
    commit = os.environ.get("SHORT_SHA") or "(unknown commit)"
    # Builds are regional. In any other region (gcloud defaults to global)
    # describe can't find this build, so a wrong region fails closed.
    scope = [
        f"--region={os.environ.get('LOCATION', '')}",
        f"--project={os.environ.get('PROJECT_ID', '')}",
    ]

    me = _gcloud_json(["builds", "describe", build_id, *scope])
    trigger_id = me.get("buildTriggerId")
    if not trigger_id:
        return "deploy", (
            f"DEPLOY GUARD: build {build_id} was not started by a trigger; "
            f"no ordering to check. Deploying commit {commit}."
        )
    my_time = _timestamp_key(me.get("createTime", ""))

    # trigger_id and create_time are rewritten into the server-side API filter
    # (gcloud's cloudbuild filter_rewrite), so the default --limit only sees
    # newer builds of this trigger. The millisecond bound can return this
    # build too, so the checks below compare full precision.
    newer = _gcloud_json(
        [
            "builds",
            "list",
            *scope,
            f'--filter=trigger_id="{trigger_id}" AND '
            f'create_time>"{_list_bound(my_time)}"',
        ]
    )

    for build in newer:
        if (
            build.get("buildTriggerId") == trigger_id
            and build.get("status") in BLOCKING_STATUSES
            and _timestamp_key(build.get("createTime", "")) > my_time
        ):
            newer_commit = (build.get("substitutions") or {}).get("SHORT_SHA", "?")
            return "skip", (
                f"DEPLOY GUARD: SKIPPING DEPLOY of commit {commit} (build "
                f"{build_id}): newer build {build['id']} (commit {newer_commit}, "
                f"{build['status']}) of the same trigger deploys instead."
            )

    return "deploy", (
        f"DEPLOY GUARD: no newer build of trigger {trigger_id} is queued, "
        f"running or done. Deploying commit {commit} (build {build_id})."
    )


def main() -> int:
    """Entry point."""
    decision_file = os.environ["DEPLOY_GUARD_DECISION_FILE"]
    try:
        decision, line = decide()
    except GuardError as e:
        print(
            f"DEPLOY GUARD: could not verify build ordering, refusing to "
            f"deploy: {e}",
            file=sys.stderr,
        )
        return 1
    with open(decision_file, "w", encoding="utf-8") as f:
        f.write(decision + "\n")
    print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
