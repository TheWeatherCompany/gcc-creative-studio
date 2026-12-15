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

"""Both deploy pipelines run the guard and deploy through the gate.

Upstream syncs merge into these build files, so a merge can silently drop the
guard step or unwrap the deploy command.
"""

from __future__ import annotations

import unittest
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[3]
GUARD_ARG = "/workspace/scripts/ci/deploy_guard.sh"
# deploy_guard.sh finds gcloud's bundled Python, which this image documents
# (and which its Dockerfile asserts); it has no python3 on PATH.
GUARD_IMAGE = "gcr.io/google.com/cloudsdktool/cloud-sdk"
GATE_ARG = "/workspace/scripts/ci/deploy_gate.sh"

PIPELINES = {
    "backend/cloudbuild.yaml": ("Deploy", ["gcloud", "run", "deploy"]),
    "frontend/cloudbuild-deploy.yaml": (
        "Deploy to Firebase Hosting",
        ["npx", "firebase", "deploy"],
    ),
}


class CloudBuildWiringTest(unittest.TestCase):
    """The guard step sits right before each deploy, which goes through the gate."""

    def test_guard_precedes_gated_deploy(self):
        """Guard runs immediately before the deploy; deploy waits on it."""
        for path, (deploy_id, command) in PIPELINES.items():
            with self.subTest(path=path):
                steps = yaml.safe_load((REPO / path).read_text())["steps"]
                ids = [s.get("id") for s in steps]
                deploy_at = ids.index(deploy_id)
                guard, deploy = steps[deploy_at - 1], steps[deploy_at]

                self.assertEqual(guard.get("name"), GUARD_IMAGE)
                self.assertEqual(guard.get("entrypoint"), "sh")
                self.assertEqual(guard.get("args"), [GUARD_ARG])
                env = {e.split("=", 1)[0] for e in guard.get("env", [])}
                self.assertLessEqual(
                    {"BUILD_ID", "LOCATION", "PROJECT_ID", "SHORT_SHA"}, env
                )

                self.assertEqual(deploy.get("entrypoint"), "sh")
                self.assertEqual(deploy["args"][0], GATE_ARG)
                self.assertEqual(deploy["args"][1 : 1 + len(command)], command)
                # A step with waitFor starts as soon as those steps finish,
                # so it must name the guard or it runs alongside it.
                if "waitFor" in deploy:
                    self.assertEqual(deploy["waitFor"], [guard["id"]])

    def test_scripts_exist_where_steps_call_them(self):
        """Cloud Build checks the repo out at /workspace."""
        for arg in (GUARD_ARG, GATE_ARG):
            self.assertTrue((REPO / arg.removeprefix("/workspace/")).is_file(), arg)


if __name__ == "__main__":
    unittest.main()
