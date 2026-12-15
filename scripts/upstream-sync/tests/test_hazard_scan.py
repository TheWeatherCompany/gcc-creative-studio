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

"""Fixture tests for hazard_scan: one synthetic repo per hazard category.

Each test builds an `ours` and an `upstream` commit, scans them and checks the
findings a reviewer would act on. Dropping a detector leaves its category empty
and fails its test.
"""

import pytest

import hazard_scan
from hazard_scan import Finding

EM_DASH = "\u2014"


def scan(repo) -> dict[int, list[Finding]]:
    """Run every detector over the fixture repo."""
    scan_obj, results = hazard_scan.build_report(repo, "ours", "upstream")
    scan_obj.git.close()
    return results


def pick(
    results, category: int, title: str, kind: str | None = None
) -> Finding:
    """The one finding with this title (and kind), or a readable failure."""
    matches = [
        f
        for f in results[category]
        if f.title == title and (kind is None or f.kind == kind)
    ]
    titles = [(f.kind, f.title) for f in results[category]]
    assert (
        len(matches) == 1
    ), f"{title!r} {kind}: {len(matches)} matches in {titles}"
    return matches[0]


def titles(results, category: int, kind: str) -> set[str]:
    return {f.title for f in results[category] if f.kind == kind}


def test_settings_default_change_addition_and_removal(make_repo):
    """A changed default, a new setting and a dropped one each get a finding with both lines."""
    repo = make_repo(
        ours={
            "backend/src/config/config_service.py": (
                "from pydantic_settings import BaseSettings\n\n"
                "class ConfigService(BaseSettings):\n"
                '    GEMINI_MODEL_ID: str = "gemini-2.5-pro"\n'
                "    LEGACY_FLAG: bool = False\n"
                "    KEPT: int = 1\n"
            )
        },
        upstream={
            "backend/src/config/config_service.py": (
                "from pydantic_settings import BaseSettings\n\n"
                "class ConfigService(BaseSettings):\n"
                "    KEPT: int = 1\n"
                '    GEMINI_MODEL_ID: str = "gemini-4-argon"\n'
                '    GITHUB_RELEASE_REPO: str = "upstream/repo"\n'
            )
        },
    )
    results = scan(repo)
    changed = pick(results, 1, "GEMINI_MODEL_ID", "changed")
    assert (changed.upstream.line, changed.ours.line) == (5, 4)
    assert "gemini-4-argon" in changed.upstream_text
    assert "gemini-2.5-pro" in changed.ours_text
    assert pick(results, 1, "GITHUB_RELEASE_REPO", "added").upstream.line == 6
    assert pick(results, 1, "LEGACY_FLAG", "removed").ours.line == 5
    assert "KEPT" not in {f.title for f in results[1]}


def test_cloud_build_substitution_secret_placeholder_and_region(make_repo):
    """A renamed substitution, a new secret, a placeholder and a region literal are all itemised."""
    ours = {
        "backend/cloudbuild.yaml": (
            "steps:\n"
            "  - name: 'gcr.io/cloud-builders/docker'\n"
            "    args: ['build', '${_REGION}-docker.pkg.dev/${_SERVICE_NAME}']\n"
            "substitutions:\n"
            "  _REGION: 'us-central1'\n"
        ),
        "frontend/cloudbuild-deploy.yaml": (
            "steps:\n"
            "  - name: 'node:24-alpine'\n"
            "    secretEnv:\n"
            "      - FIREBASE_API_KEY\n"
        ),
        "frontend/firebase.json": '{"run": {"region": "us-central1"}}\n',
    }
    upstream = {
        "backend/cloudbuild.yaml": (
            "steps:\n"
            "  - name: 'gcr.io/cloud-builders/docker'\n"
            "    args: ['build', '${_GCP_REGION}-docker.pkg.dev/${_SERVICE_NAME}']\n"
        ),
        "frontend/cloudbuild-deploy.yaml": (
            "steps:\n"
            "  - name: 'node:20-alpine'\n"
            '    script: sed -i "s|REGION_PLACEHOLDER|${_GCP_REGION}|g" firebase.json\n'
            "    secretEnv:\n"
            "      - FIREBASE_API_KEY\n"
            "      - GOOGLE_CLIENT_ID\n"
            "availableSecrets:\n"
            "  - versionName: projects/${PROJECT_ID}/secrets/GOOGLE_CLIENT_ID/versions/latest\n"
        ),
        "frontend/firebase.json": '{"run": {"region": "REGION_PLACEHOLDER"}}\n',
    }
    results = scan(make_repo(ours, upstream))
    assert {
        "substitution _GCP_REGION",
        "placeholder REGION_PLACEHOLDER",
    } <= titles(results, 2, "added")
    assert "secret GOOGLE_CLIENT_ID" in titles(results, 2, "added")
    assert "substitution _REGION" in titles(results, 2, "removed")
    assert "builder image node" in titles(results, 2, "changed")
    assert "firebase region" in titles(results, 2, "changed")
    unchanged = {"substitution _SERVICE_NAME", "secret FIREBASE_API_KEY"}
    assert not unchanged & {f.title for f in results[2]}


def test_iptypes_change_pairs_each_call_site_and_skips_unchanged_lines(
    make_repo,
):
    """PUBLIC to PRIVATE is reported per call site, in order; an untouched IPTypes import is not."""

    def database(ip_type: str) -> str:
        return (
            "from google.cloud.sql.connector import Connector, IPTypes\n"
            "def a(c):\n"
            f"    return c.connect(ip_type=IPTypes.{ip_type},)\n"
            "def b(c):\n"
            f"    return c.connect(ip_type=IPTypes.{ip_type},)\n"
        )

    results = scan(
        make_repo(
            {"backend/src/database.py": database("PUBLIC")},
            {"backend/src/database.py": database("PRIVATE")},
        )
    )
    changed = [f for f in results[3] if f.kind == "changed"]
    assert [(f.upstream.line, f.ours.line) for f in changed] == [(3, 3), (5, 5)]
    assert all(f.title == "IPTypes.PRIVATE" for f in changed)
    assert len(results[3]) == 2


def test_dockerfile_dropped_user_and_base_image_change(make_repo):
    """A removed USER (root image) and a changed base image are flagged; the file is always noted."""
    ours = (
        "FROM node:24-alpine AS builder\nRUN npm ci\n"
        "FROM nginxinc/nginx-unprivileged:alpine\nUSER 101\n"
    )
    upstream = "FROM node:20-alpine AS builder\nRUN npm ci\nFROM nginx:alpine\n"
    results = scan(
        make_repo(
            {"frontend/Dockerfile": ours}, {"frontend/Dockerfile": upstream}
        )
    )
    assert "runs as root" in pick(results, 4, "USER", "removed").note
    assert pick(results, 4, "FROM builder", "changed").upstream.line == 1
    assert pick(results, 4, "FROM stage 1", "changed").ours_text.endswith(
        "nginx-unprivileged:alpine"
    )
    assert any(
        f.kind == "note" and "frontend/Dockerfile" in f.title
        for f in results[4]
    )


def test_model_ids_pair_default_changes_and_list_new_ids(make_repo):
    """A retired default pairs with its replacement, enum members are diffed, and tests are ignored."""
    ours = {
        "backend/src/config/config_service.py": 'GEMINI_MODEL_ID = "gemini-2.5-pro"  # old\n',
        "backend/src/common/base_dto.py": (
            "from enum import Enum\n"
            "class GenerationModelEnum(str, Enum):\n"
            '    VEO = "veo-3.1-generate-001"\n'
        ),
        "backend/tests/helpers.py": 'MODEL = "gemini-9-only-in-tests"\n',
    }
    upstream = {
        "backend/src/config/config_service.py": (
            f'GEMINI_MODEL_ID = "gemini-4-argon"  # new {EM_DASH} note\n'
        ),
        "backend/src/common/base_dto.py": (
            "from enum import Enum\n"
            "class GenerationModelEnum(str, Enum):\n"
            '    VEO = "veo-3.1-generate-001"\n'
            '    GEMINI_4 = "gemini-4-argon"\n'
        ),
        "backend/tests/helpers.py": 'MODEL = "gemini-8-only-in-tests"\n',
    }
    results = scan(make_repo(ours, upstream))
    changed = pick(results, 5, "gemini-4-argon", "changed")
    assert "gemini-2.5-pro" in changed.ours_text
    assert (
        pick(
            results, 5, "enum member GenerationModelEnum.GEMINI_4", "added"
        ).upstream.line
        == 4
    )
    summary = next(
        f.title
        for f in results[5]
        if "nowhere on ours" in f.title and "upstream and" in f.title
    )
    assert "gemini-4-argon" in summary
    assert not any(
        "only-in-tests" in f.title + f.upstream_text for f in results[5]
    )


def test_model_id_lines_pair_only_when_they_differ_by_the_id(make_repo):
    """Two unrelated lines that both mention a model ID stay an addition and a removal."""
    ours = {"backend/src/a.py": 'x = "veo-2.0-generate-001"\n'}
    upstream = {
        "backend/src/a.py": 'register_model_family(name, "gemini-3.8-flash", options, extra)\n'
    }
    results = scan(make_repo(ours, upstream))
    assert titles(results, 5, "changed") == set()
    assert titles(results, 5, "added") == {"gemini-3.8-flash"}
    assert titles(results, 5, "removed") == {"veo-2.0-generate-001"}


def test_auth_header_lines_are_code_only(make_repo):
    """A new Authorization header is reported; docstring and comment mentions are not."""
    ours = (
        "def guard(request):\n"
        '    """Reads the bearer token."""\n'
        "    return None\n"
    )
    upstream = (
        "def guard(request):\n"
        '    """Reads the bearer token and the Authorization header."""\n'
        "    # Authorization comes from the proxy\n"
        '    value = request.headers["Authorization"]\n'
        "    return value\n"
    )
    results = scan(
        make_repo(
            {"backend/src/auth/guard.py": ours},
            {"backend/src/auth/guard.py": upstream},
        )
    )
    assert [(f.kind, f.upstream.line) for f in results[6]] == [("added", 4)]


def test_executor_submit_shapes_signatures_and_unchanged_sites(make_repo):
    """Keyword, positional and list ID shapes are reported; an identical site is not."""
    ours = (
        "def _process_video(media_item_id, request_dto): pass\n"
        "def _process_other(media_item_id): pass\n"
        "def go(executor, item):\n"
        "    executor.submit_job(item.id, _process_video, media_item_id=item.id, request_dto=1)\n"
        "    executor.submit(_process_other, item.id)\n"
    )
    upstream = (
        "def _process_video(media_item_id, request_dto): pass\n"
        "def _process_other(media_item_id): pass\n"
        "def _process_nb3(media_item_ids, request_dto): pass\n"
        "def _process_timeline(media_item_id, timeline_id): pass\n"
        "def go(executor, item, cs):\n"
        "    executor.submit(_process_video, media_item_id=item.id, request_dto=1)\n"
        "    executor.submit(_process_other, item.id)\n"
        "    executor.submit(_process_nb3, media_item_ids=[c.id for c in cs], request_dto=1)\n"
        "    executor.submit(_process_timeline, item.id, 7)\n"
    )
    results = scan(
        make_repo(
            {"backend/src/svc.py": ours}, {"backend/src/svc.py": upstream}
        )
    )
    video = pick(results, 7, "_process_video", "changed")
    assert "submit_job: tracked id as first argument item.id" in video.ours_text
    assert "submit: keyword media_item_id=item.id" in video.upstream_text
    nb3 = pick(results, 7, "_process_nb3", "added")
    assert "list media_item_ids=[c.id for c in cs]" in nb3.upstream_text
    assert "def _process_nb3(media_item_ids, request_dto)" in nb3.upstream_text
    assert (
        "positional, first argument item.id"
        in pick(results, 7, "_process_timeline", "added").upstream_text
    )
    assert "_process_other" not in {f.title for f in results[7]}


def test_workflow_triggers_pins_secrets_and_new_files(make_repo):
    """Dropped schedules, SHA-pin downgrades, new secrets and inactive workflows are called out."""
    sha = "a" * 40
    ours = {
        ".github/workflows/ci.yml": (
            'name: ci\non:\n  pull_request:\n  schedule:\n    - cron: "0 13 * * 1"\n'
            f"jobs:\n  t:\n    steps:\n      - uses: actions/checkout@{sha} # v5.1.0\n"
        ),
        ".github/dependabot.yml": "version: 2\n",
    }
    upstream = {
        ".github/workflows/ci.yml": (
            "name: ci\non:\n  pull_request:\n  push:\n"
            "jobs:\n  t:\n    steps:\n      - uses: actions/checkout@v4\n"
            "      - run: echo ${{ secrets.NEW_KEY }}\n"
        ),
        ".github/workflows/release.yml": (
            "on: workflow_dispatch\njobs:\n  r:\n    permissions:\n      contents: write\n"
            "    steps:\n      - uses: docker/login-action@v3\n"
        ),
        ".github/workflows/off.yml": "# name: off\n# on: push\n",
    }
    results = scan(make_repo(ours, upstream))
    assert (
        "keep ours"
        in pick(
            results,
            8,
            ".github/workflows/ci.yml: action actions/checkout",
            "changed",
        ).note
    )
    assert pick(
        results, 8, ".github/workflows/ci.yml: trigger schedule", "removed"
    )
    assert pick(
        results, 8, ".github/workflows/ci.yml: cron schedule", "removed"
    )
    assert pick(results, 8, ".github/workflows/ci.yml: trigger push", "added")
    assert pick(
        results, 8, ".github/workflows/ci.yml: secrets.NEW_KEY", "added"
    )
    release = pick(results, 8, ".github/workflows/release.yml", "added")
    assert "1 tag-pinned" in release.upstream_text
    assert "write permissions: contents" in release.upstream_text
    assert (
        "commented out"
        in pick(results, 8, ".github/workflows/off.yml", "added").upstream_text
    )
    assert pick(results, 8, ".github/dependabot.yml", "removed")


def revision(rev: str, down: str, body: str = "") -> str:
    return (
        f'revision: str = "{rev}"\n'
        f"down_revision: str | tuple | None = {down}\n"
        f"def upgrade():\n    {body or 'pass'}\n"
    )


def test_alembic_heads_views_merges_and_ours_only_revisions(make_repo):
    """A plain merge leaves two heads; view rebuilds, merge revisions and edited migrations are flagged."""
    versions = "backend/alembic/versions"
    ours = {
        f"{versions}/aaa111_root.py": revision("aaa111", "None"),
        f"{versions}/bbb222_ours_only.py": revision("bbb222", '"aaa111"'),
        f"{versions}/eee555_doc.py": revision("eee555", '"aaa111"'),
    }
    upstream = {
        f"{versions}/aaa111_root.py": revision(
            "aaa111", "None", body="op.execute('select 1')"
        ),
        f"{versions}/zzz999_view.py": revision(
            "zzz999",
            '"aaa111"',
            body="op.execute('CREATE OR REPLACE VIEW v AS SELECT 1')",
        ),
        f"{versions}/ddd444_merge.py": revision(
            "ddd444", '("zzz999", "aaa111")'
        ),
        f"{versions}/eee555_doc.py": revision("eee555", '"aaa111"')
        + "# reworded comment\n",
    }
    results = scan(make_repo(ours, upstream))
    notes = [f for f in results[9] if f.kind == "note"]
    assert any(
        f.title == "heads after a plain merge: bbb222, ddd444, eee555"
        and "fails" in f.note
        for f in notes
    )
    assert (
        "rebuilds a view" in pick(results, 9, "revision zzz999", "added").note
    )
    assert "merge revision" in pick(results, 9, "revision ddd444", "added").note
    assert pick(results, 9, "revision bbb222", "removed").ours.line == 1
    assert (
        "will not rerun"
        in pick(results, 9, "revision aaa111 edited in place", "changed").note
    )
    assert (
        "comments or docstring only"
        in pick(results, 9, "revision eee555 edited in place", "changed").note
    )
    added_order = [f.title for f in results[9] if f.kind == "added"]
    assert added_order.index("revision zzz999") < added_order.index(
        "revision ddd444"
    )


def test_directories_renames_and_nested_removals(make_repo):
    """A replaced top-level directory names its successor; git's rename pairing carries a score."""
    script = "#!/bin/sh\n" + "echo hi\n" * 30
    ours = {
        "infra/pre/entrypoint.sh": script,
        "infra/main.tf": "resource a {}\n",
        "backend/src/jobs/a.py": "a = 1\n",
        "backend/src/jobs/b.py": "b = 2\n",
        "backend/src/keep.py": "k = 1\n",
    }
    upstream = {
        "infrastructure/pre/entrypoint.sh": script,
        "infrastructure/new.tf": "resource b {}\n",
        "docs/a.md": "# docs\n",
        "backend/src/keep.py": "k = 1\n",
    }
    results = scan(make_repo(ours, upstream))
    gone = pick(results, 10, "top-level directory infra/", "removed")
    assert (
        "infrastructure/" in gone.note
        and "1 of 2 files share a relative path" in gone.note
    )
    assert pick(results, 10, "top-level directory docs/", "added")
    assert pick(results, 10, "directory backend/src/jobs/", "removed")
    assert "directory infra/pre/" not in titles(results, 10, "removed")
    assert "backend/src" not in {
        t.rstrip("/").split(" ")[-1] for t in titles(results, 10, "removed")
    }
    renamed = pick(results, 10, "100% similarity", "renamed")
    assert (renamed.ours.path, renamed.upstream.path) == (
        "infra/pre/entrypoint.sh",
        "infrastructure/pre/entrypoint.sh",
    )
    assert "crosses top-level directories" in renamed.note


def test_report_has_every_category_and_no_banned_dashes(make_repo, tmp_path):
    """The CLI writes all ten sections and strips em and en dashes quoted from source lines."""
    repo = make_repo(
        {"backend/src/a.py": 'MODEL = "gemini-2.5-pro"\n'},
        {
            "backend/src/a.py": f'MODEL = "gemini-4-argon"  # new {EM_DASH} note \u2013 here\n'
        },
    )
    out = tmp_path / "report.md"
    assert (
        hazard_scan.main(
            ["ours", "upstream", "--repo", str(repo), "--out", str(out)]
        )
        == 0
    )
    report = out.read_text(encoding="utf-8")
    for number, title in hazard_scan.CATEGORY_TITLES.items():
        assert f"## {number}. {title}" in report
    assert "gemini-4-argon" in report
    assert EM_DASH not in report and "\u2013" not in report


def test_unknown_ref_exits_with_a_readable_error(make_repo, capsys):
    """A typo in a ref is a clear message and exit code 2, not a traceback."""
    repo = make_repo({"a.txt": "x\n"}, {"a.txt": "y\n"})
    assert hazard_scan.main(["ours", "no-such-ref", "--repo", str(repo)]) == 2
    assert "unknown ref: no-such-ref" in capsys.readouterr().err


def test_iptype_setting_helper_pairs_with_upstreams_hardcoded_type(make_repo):
    """Our `get_ip_type()` call site reads as a change from upstream's `IPTypes.PRIVATE`, not two stray lines."""
    ours = "def a(c):\n    return c.connect(ip_type=get_ip_type(),)\n"
    upstream = "def a(c):\n    return c.connect(ip_type=IPTypes.PRIVATE,)\n"
    results = scan(
        make_repo(
            {"backend/src/database.py": ours},
            {"backend/src/database.py": upstream},
        )
    )
    changed = pick(results, 3, "IPTypes.PRIVATE", "changed")
    assert "get_ip_type()" in changed.ours_text
    assert len(results[3]) == 1


def test_alembic_reparented_revision_and_dangling_parent(make_repo):
    """A revision moved to a new parent, and one whose parent upstream lacks, are both reported."""
    versions = "backend/alembic/versions"
    ours = {
        f"{versions}/aaa111_root.py": revision("aaa111", "None"),
        f"{versions}/fff666_moved.py": revision("fff666", '"aaa111"'),
    }
    upstream = {
        f"{versions}/aaa111_root.py": revision("aaa111", "None"),
        f"{versions}/ccc333_mid.py": revision("ccc333", '"aaa111"'),
        f"{versions}/fff666_moved.py": revision("fff666", '"ccc333"'),
        f"{versions}/ggg777_dangling.py": revision("ggg777", '"missing000"'),
    }
    results = scan(make_repo(ours, upstream))
    moved = pick(results, 9, "revision fff666 down_revision", "changed")
    assert "down_revision ccc333" in moved.upstream_text
    assert "down_revision aaa111" in moved.ours_text
    assert (
        "down_revision missing upstream"
        in pick(results, 9, "revision ggg777", "added").note
    )


def test_submit_signatures_are_compared_across_changed_files(make_repo):
    """A job defined in another changed file is compared by signature; one in an untouched file is noted."""
    ours = {
        "backend/src/jobs_impl.py": "def _process_a(media_item_id, request_dto): pass\n",
        "backend/src/svc.py": "def go(executor, x):\n    executor.submit(_process_a, media_item_id=x)\n    # ours\n",
        "backend/src/stable.py": "def _process_b(media_item_id): pass\n",
        "backend/src/other.py": "def go(executor, x):\n    executor.submit(_process_b, media_item_id=x)\n# ours\n",
    }
    upstream = {
        "backend/src/jobs_impl.py": "def _process_a(item_id, request_dto): pass\n",
        "backend/src/svc.py": "def go(executor, x):\n    executor.submit(_process_a, media_item_id=x)\n    # upstream\n",
        "backend/src/stable.py": "def _process_b(media_item_id): pass\n",
        "backend/src/other.py": "def go(executor, x):\n    executor.submit(_process_b, media_item_id=x)\n# upstream\n",
    }
    results = scan(make_repo(ours, upstream))
    changed = pick(results, 7, "_process_a", "changed")
    assert "def _process_a(item_id, request_dto)" in changed.upstream_text
    assert "def _process_a(media_item_id, request_dto)" in changed.ours_text
    assert "_process_b" not in {f.title for f in results[7]}
    assert any(
        f.kind == "note" and "no signature to compare" in f.title
        for f in results[7]
    )
