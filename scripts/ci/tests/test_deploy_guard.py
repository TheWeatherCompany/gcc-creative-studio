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

"""Tests for deploy_guard.py and deploy_gate.sh against a stubbed gcloud."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

CI_DIR = Path(__file__).resolve().parent.parent
GUARD = CI_DIR / "deploy_guard.sh"
GATE = CI_DIR / "deploy_gate.sh"

REGION = "us-central1"
PROJECT = "test-project"
BACKEND_TRIGGER = "trigger-backend"
WORKER_TRIGGER = "trigger-worker"

# Answers like the regional API: a build is only found in its own region and
# project, so a guard that drops --region sees nothing. `builds list` fails
# unless --filter is exactly STUB_FILTER, the same-trigger, newer-than-me
# server filter that keeps the default --limit from hiding newer builds.
# `gcloud info` names STUB_PYTHON as gcloud's bundled interpreter.
STUB_GCLOUD = textwrap.dedent("""\
    import json, os, sys
    args = sys.argv[1:]
    stub = os.environ["STUB_DIR"]
    fail = os.environ.get("STUB_FAIL", "")
    scoped = f"--region={os.environ['STUB_REGION']}" in args and (
        f"--project={os.environ['STUB_PROJECT']}" in args
    )
    builds = json.load(open(os.path.join(stub, "builds.json")))
    if args == ["info", "--format=value(basic.python_location)"]:
        if fail == "info":
            sys.exit("ERROR: (gcloud.info) broken install")
        print("" if fail == "info-empty" else os.environ["STUB_PYTHON"])
    elif args[:2] == ["builds", "describe"]:
        if fail == "describe":
            sys.exit("ERROR: (gcloud.builds.describe) PERMISSION_DENIED")
        match = [b for b in builds if b["id"] == args[2]] if scoped else []
        if not match:
            sys.exit("ERROR: (gcloud.builds.describe) NOT_FOUND")
        print(json.dumps(match[0]))
    elif args[:2] == ["builds", "list"]:
        if fail == "list":
            sys.exit("ERROR: (gcloud.builds.list) PERMISSION_DENIED: "
                     "cloudbuild.builds.list denied")
        if fail == "list-json":
            print("not json")
            sys.exit(0)
        expected = "--filter=" + os.environ["STUB_FILTER"]
        if expected not in args:
            sys.exit(f"stub gcloud: expected {expected!r} in {args}")
        print(json.dumps(builds if scoped else []))
    else:
        sys.exit(f"stub gcloud: unexpected args {args}")
    """)


def list_filter(me):
    """The server filter for builds of me's trigger created after it.

    The bound is me's createTime floored to milliseconds: gcloud rounds the
    bound to milliseconds, and rounding up could skip a newer build.
    """
    whole, _, fraction = me["createTime"].removesuffix("Z").partition(".")
    bound = f"{whole}.{fraction.ljust(3, '0')[:3]}Z"
    return f'trigger_id="{me.get("buildTriggerId")}" AND create_time>"{bound}"'


def build(build_id, created, status="WORKING", trigger=BACKEND_TRIGGER, sha=None):
    """Returns a build resource shaped like `gcloud builds describe` JSON."""
    resource = {
        "id": build_id,
        "createTime": created,
        "status": status,
        "substitutions": {"SHORT_SHA": sha or build_id[:7]},
    }
    if trigger:
        resource["buildTriggerId"] = trigger
    return resource


class GuardTestCase(unittest.TestCase):
    """Runs the guard as Cloud Build would, with gcloud stubbed on PATH."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        stub = bin_dir / "gcloud"
        stub.write_text(f"#!{sys.executable}\n{STUB_GCLOUD}")
        stub.chmod(0o755)
        # The cloud-sdk image has no python3 on PATH; any python3 the guard
        # finds by name here fails. Only the interpreter gcloud reports works.
        self.write_script(bin_dir / "python3", "echo 'python3 from PATH' >&2\nexit 97")
        self.bundled_ran = self.tmp / "bundled-python-ran"
        bundled = self.tmp / "bundled" / "python3"
        bundled.parent.mkdir()
        self.write_script(
            bundled, f"touch '{self.bundled_ran}'\nexec '{sys.executable}' \"$@\""
        )
        self.decision_file = self.tmp / "decision"
        self.env = {
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "STUB_DIR": str(self.tmp),
            "STUB_REGION": REGION,
            "STUB_PROJECT": PROJECT,
            "STUB_PYTHON": str(bundled),
            "LOCATION": REGION,
            "PROJECT_ID": PROJECT,
            "DEPLOY_GUARD_DECISION_FILE": str(self.decision_file),
        }

    def tearDown(self):
        self._tmp.cleanup()

    @staticmethod
    def write_script(path, body):
        """Writes an executable sh script."""
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def run_guard(self, builds, me, **env):
        """Runs the guard as build `me` with `builds` in the project."""
        (self.tmp / "builds.json").write_text(json.dumps(builds))
        if self.decision_file.exists():
            self.decision_file.unlink()
        me_build = next(b for b in builds if b["id"] == me)
        run_env = {
            **self.env,
            "BUILD_ID": me,
            "SHORT_SHA": me[:7],
            "STUB_FILTER": list_filter(me_build),
            **env,
        }
        run_env = {k: v for k, v in run_env.items() if v is not None}
        return subprocess.run(
            ["sh", str(GUARD)],
            env=run_env,
            capture_output=True,
            text=True,
            check=False,
        )

    def decision(self):
        """Returns the written decision, or None if the guard wrote none."""
        if not self.decision_file.exists():
            return None
        return self.decision_file.read_text().strip()

    def assert_refused(self, result):
        """The guard failed the step and left no decision for the gate."""
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("could not verify build ordering", result.stderr)
        self.assertIsNone(self.decision())


class DecisionTest(GuardTestCase):
    """Which build of a burst gets to deploy."""

    def test_older_build_skips_and_newest_deploys(self):
        """Older build skips while a newer one is live; the newest deploys."""
        for status in ("QUEUED", "WORKING", "SUCCESS"):
            with self.subTest(newer_status=status):
                builds = [
                    build("old1111", "2026-12-15T10:00:00.100000000Z"),
                    build("new2222", "2026-12-15T10:00:05.200000000Z", status),
                ]
                older = self.run_guard(builds, "old1111")
                self.assertEqual(older.returncode, 0, older.stderr)
                self.assertEqual(self.decision(), "skip")
                self.assertIn("SKIPPING DEPLOY of commit old1111", older.stdout)
                self.assertIn("newer build new2222", older.stdout)

                newest = self.run_guard(builds, "new2222")
                self.assertEqual(newest.returncode, 0, newest.stderr)
                self.assertEqual(self.decision(), "deploy")

    def test_own_build_returned_by_list_does_not_skip(self):
        """The floored millisecond bound returns this build; it is ignored."""
        builds = [build("solo333", "2026-12-15T10:00:00.123999999Z")]
        result = self.run_guard(builds, "solo333")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.decision(), "deploy")
        self.assertIn("Deploying commit solo333", result.stdout)

    def test_newer_build_of_other_trigger_does_not_skip(self):
        """A newer worker build must not stop the backend build deploying."""
        builds = [
            build("back444", "2026-12-15T10:00:00Z"),
            build("work555", "2026-12-15T10:00:09Z", trigger=WORKER_TRIGGER),
        ]
        result = self.run_guard(builds, "back444")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.decision(), "deploy")

    def test_newer_build_that_will_not_deploy_does_not_skip(self):
        """A newer build that failed or was cancelled never deploys."""
        for status in ("FAILURE", "CANCELLED", "TIMEOUT", "INTERNAL_ERROR", "EXPIRED"):
            with self.subTest(newer_status=status):
                builds = [
                    build("old6666", "2026-12-15T10:00:00Z"),
                    build("new7777", "2026-12-15T10:00:09Z", status),
                ]
                result = self.run_guard(builds, "old6666")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.decision(), "deploy")

    def test_create_times_compare_numerically(self):
        """Fractional seconds vary in length, so text order is wrong."""
        builds = [
            build("old8888", "2026-12-15T10:00:00Z"),
            build("new9999", "2026-12-15T10:00:00.25Z"),
        ]
        self.run_guard(builds, "old8888")
        self.assertEqual(self.decision(), "skip")

    def test_create_time_offsets_are_applied(self):
        """10:00+01:00 is 09:00Z, older than this 09:30Z build."""
        builds = [
            build("me11111", "2026-12-15T09:30:00Z"),
            build("old2222", "2026-12-15T10:00:00+01:00"),
        ]
        result = self.run_guard(builds, "me11111")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.decision(), "deploy")

    def test_guard_runs_with_gclouds_python(self):
        """The guard runs on the interpreter `gcloud info` reports."""
        builds = [build("me11111", "2026-12-15T10:00:00Z")]
        result = self.run_guard(builds, "me11111")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.bundled_ran.exists())

    def test_default_decision_path_reaches_the_gate(self):
        """With no override, the gate reads what the guard wrote."""
        builds = [build("me11111", "2026-12-15T10:00:00Z")]
        workspace = {
            "DEPLOY_GUARD_DECISION_FILE": None,
            "DEPLOY_GUARD_WORKSPACE": str(self.tmp),
        }
        result = self.run_guard(builds, "me11111", **workspace)
        self.assertEqual(result.returncode, 0, result.stderr)
        deployed = self.tmp / "deployed"
        gate = subprocess.run(
            ["sh", str(GATE), "touch", str(deployed)],
            env={"PATH": os.environ["PATH"], "DEPLOY_GUARD_WORKSPACE": str(self.tmp)},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(gate.returncode, 0, gate.stderr)
        self.assertTrue(deployed.exists())

    def test_build_without_trigger_deploys(self):
        """A manual `gcloud builds submit` has no trigger to order against."""
        builds = [build("manual1", "2026-12-15T10:00:00Z", trigger=None)]
        result = self.run_guard(builds, "manual1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.decision(), "deploy")
        self.assertIn("not started by a trigger", result.stdout)


class RefusalTest(GuardTestCase):
    """When ordering can't be verified the build fails before deploying."""

    BUILDS = [build("me00000", "2026-12-15T10:00:00Z")]

    def test_list_failure_refuses(self):
        """Permission denied on list (IAM not applied) fails the step."""
        result = self.run_guard(self.BUILDS, "me00000", STUB_FAIL="list")
        self.assert_refused(result)
        self.assertIn("PERMISSION_DENIED", result.stderr)

    def test_describe_failure_refuses(self):
        """Permission denied on describe fails the step."""
        self.assert_refused(
            self.run_guard(self.BUILDS, "me00000", STUB_FAIL="describe")
        )

    def test_invalid_json_refuses(self):
        """Output that isn't JSON fails the step rather than reading as empty."""
        self.assert_refused(
            self.run_guard(self.BUILDS, "me00000", STUB_FAIL="list-json")
        )

    def test_gcloud_info_failure_refuses(self):
        """Without gcloud's Python the guard can't run; the step fails."""
        for fail in ("info", "info-empty"):
            with self.subTest(stub_fail=fail):
                self.assert_refused(
                    self.run_guard(self.BUILDS, "me00000", STUB_FAIL=fail)
                )

    def test_own_unparseable_create_time_refuses(self):
        """This build's createTime can't be read: refuse before listing."""
        builds = [build("me00000", "15 Dec 2026 10:00")]
        result = self.run_guard(builds, "me00000")
        self.assert_refused(result)
        self.assertIn("unparseable createTime", result.stderr)

    def test_unparseable_create_time_refuses(self):
        """A listed build the guard can't order fails the step."""
        builds = [
            build("me00000", "2026-12-15T10:00:00Z"),
            build("odd1111", "15 Dec 2026 10:00:05"),
        ]
        self.assert_refused(self.run_guard(builds, "me00000"))


class GateTest(unittest.TestCase):
    """deploy_gate.sh runs the deploy command only on a "deploy" decision."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.decision_file = self.tmp / "decision"
        self.marker = self.tmp / "deployed"

    def tearDown(self):
        self._tmp.cleanup()

    def run_gate(self, decision):
        """Runs the gate around a command that leaves a marker file."""
        if decision is not None:
            self.decision_file.write_text(decision + "\n")
        return subprocess.run(
            ["sh", str(GATE), "sh", "-c", f"touch '{self.marker}'"],
            env={
                "PATH": os.environ["PATH"],
                "DEPLOY_GUARD_DECISION_FILE": str(self.decision_file),
            },
            capture_output=True,
            text=True,
            check=False,
        )

    def test_deploy_runs_command(self):
        """A "deploy" decision runs the wrapped deploy command."""
        result = self.run_gate("deploy")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.marker.exists())

    def test_skip_does_not_run_command_and_passes(self):
        """A "skip" decision passes the step without deploying."""
        result = self.run_gate("skip")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.marker.exists())
        self.assertIn("deploy skipped", result.stdout)

    def test_missing_decision_refuses(self):
        """No decision means the guard didn't run; don't deploy unguarded."""
        result = self.run_gate(None)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.marker.exists())
        self.assertIn("the guard step did not run", result.stderr)

    def test_unknown_decision_refuses(self):
        """Anything but deploy or skip fails the step."""
        result = self.run_gate("maybe")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.marker.exists())


if __name__ == "__main__":
    unittest.main()
