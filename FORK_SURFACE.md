# Fork surface

Everything this fork owns or patches relative to
[GoogleCloudPlatform/gcc-creative-studio](https://github.com/GoogleCloudPlatform/gcc-creative-studio),
so an upstream sync is a review of named seams, not a hunt through a 900-file diff.

Two kinds of entry:

- **Fork-owned**: a path upstream does not have. An upstream sync never conflicts here;
  it can only make us stale (an upstream feature that overlaps ours).
- **Patched upstream file**: a file upstream has and we edit. Every sync can conflict
  here, so each entry says where the seam is and what must survive.

Each row says why we carry it and whether it could go upstream (`yes`, `maybe` or `no`).
Moving a row to `yes` and sending it upstream is how this file gets shorter.

**Status** says where the entry stands:

- `main`: on `main` today.
- `P1 L<n>`: lands with Phase 1 layer `n` of the upstream alignment (`v26.12.08`). Until that
  PR merges, the entry describes the seam, not code on `main`. Names were checked against the
  layer branches.
- `P2 <layer>`: re-applied as an overlay in Phase 2, on top of upstream's file. These rows may
  name planned symbols that exist neither on `main` nor upstream yet (for example
  `GENERATION_PRIVATE_FIRST`, `resolve_generation_context`, `ENABLE_AGENTS`, `ENABLE_WORKFLOWS`);
  the names come from the plan and can change when the overlay is written.

This file was seeded from the alignment plan's Phase 2 "kept ours" list and Phase 1 layers, and
from the paths `scripts/upstream-sync/hazard_scan.py` reports as present on `main` and absent at
`v26.12.08`. It names seams, not line numbers, because lines move. Phase 2 completes it against
the merge tree; the CI gate that compares `git diff <upstream tag> HEAD` with this file is a
Phase 3 step and is not part of this change.

## How to use it in a sync

1. `python3 scripts/upstream-sync/hazard_scan.py main <upstream-tag> --out hazard-report.md`
2. Read the report next to this file. Every finding that touches a row here needs a keep or
   adopt decision written into the sync PR.
3. After the merge, `python3 scripts/upstream-sync/standalone_codemod.py frontend/src` adds the
   `standalone: false` keys that Angular 20 needs on classes declared in an NgModule.

## Deployment and build (kept ours)

| Path | What | Why | Upstream-able | Status |
| --- | --- | --- | --- | --- |
| `infra/**` | Terraform modules and the `dev-infra-example` environment | Upstream replaced `infra/` with `infrastructure/`. Modules we apply from the external environment repo. Git's rename detection paired some of our deleted `infra/` files with unrelated upstream files in the last scan, so read the rename list in the hazard report with care | no | main |
| `.github/workflows/**` | CI, license check, Gemini review, the sync bot | Our workflows pin actions by SHA; upstream's use mutable tags. Each upstream workflow change gets a keep or adopt call | no | main |
| `.github/workflows/upstream-sync.yml` | Weekly sync bot, now manual only | The Monday schedule is off while the alignment runs; Phase 3 rebuilds the bot on this tooling | no | main |
| `.github/dependabot.yml` | Dependency update config | Upstream deleted it; we keep Dependabot | maybe | main |
| `backend/cloudbuild.yaml` | Backend Cloud Build pipeline | Uses `_REGION`; upstream renamed it `_GCP_REGION`. Cloud Build rejects a substitution the template never mentions, so a rename here breaks the trigger until Terraform changes | no | main |
| `frontend/cloudbuild-deploy.yaml` | Frontend deploy pipeline | Injects the Okta issuer and client ID and fails the build if either is empty; upstream injects a Google client ID instead. Node 24 | no | main |
| `frontend/firebase.json` | Firebase Hosting rewrites | Region is a literal; upstream uses `REGION_PLACEHOLDER` and a new `GOOGLE_CLIENT_ID` secret | no | main |
| `backend/Dockerfile` | Backend image | Runs as non-root UID 1000, applies Debian updates, installs ffmpeg without recommends (PR #77) | maybe | main |
| `frontend/Dockerfile` | Frontend image | Unprivileged nginx on UID 101 with a healthcheck; Node 24 builder (PR #77) | maybe | main |
| `frontend/package.json`, `frontend/package-lock.json` | Frontend dependencies | Angular 20 and Node 24; upstream's lock is older | no | main |
| `docker-compose.yml`, `bootstrap.sh` | Local development setup | Patched relative to upstream; check both when upstream changes them | no | main |

## Database and migrations

| Path or symbol | What | Why | Upstream-able | Status |
| --- | --- | --- | --- | --- |
| `DB_IP_TYPE` in `backend/src/config/config_service.py`; `get_ip_type()` in `backend/src/database.py`, called at the app pool and the migration connection there and in `backend/alembic/env.py` | Cloud SQL connector IP type as a setting (`PUBLIC` or `PRIVATE`), `PUBLIC` by default | Upstream hardcodes `IPTypes.PRIVATE`, which would cut prod off its database. Phase 2 keeps all three call sites on `get_ip_type()` when upstream's files win | yes | P1 L3 |
| `RUN_MIGRATIONS_ON_STARTUP` in `config_service.py`; `backend/src/database_migrations.py` (`run_pending_migrations`, `classify_schema`, `check_schema_head`); its callers in `backend/main.py` and `backend/bootstrap/bootstrap.py` | Migrations can run out of band; startup compares `alembic_version` with the code's head | Refuses to serve against a database behind the code, tolerates one ahead of it (rollback), never runs DDL when disabled | yes | P1 L5 |
| `backend/alembic/versions/d1e2f3a4b5c6_add_media_item_favorites.py` | Favorites migration | Revision exists only on our side of the history | no | main |
| `backend/alembic/versions/651c4819409e_add_library_folders.py` | Our folders migration | Upstream carries the same schema as `d4e5f6a7b8c9`; Phase 2 ties our history to upstream's with a `down_revision` tuple and keeps every other revision byte-identical | no | main |
| `WorkspaceScopeEnum.PERSONAL`, `WorkflowRunStatusEnum.QUEUED`, `STEP_FAILED` and `NEEDS_ATTENTION` | Tolerant enum members | The code serving during the migration window must read rows the new migrations write. Upstream carries the same members, so Phase 2 takes upstream's files | yes | P1 L4 |

## Generation jobs and limits

| Path or symbol | What | Why | Upstream-able | Status |
| --- | --- | --- | --- | --- |
| `backend/src/common/generation_executor.py` | Shared executor with tracked in-flight jobs and `fail_inflight_jobs` on shutdown | Our generations survive restarts; upstream's `executor` is a plain pool | maybe | main |
| The job seam: `GenerationExecutor.submit(fn, /, *args, **kwargs)` routing registered jobs, `submit_job`, worker-only `run_local` in `backend/src/common/generation_executor.py`; `ALLOWED_JOBS` and `tracked_ids` in `backend/src/jobs/job_registry.py`; `backend/tests/jobs/test_job_routing.py` | Registered generation jobs route from upstream's plain `executor.submit(...)` call text, binding the tracked ID by signature: `media_item_id` (keyword or positional) or a `media_item_ids` list | Upstream's call sites stay byte-identical after a merge. Both shapes are tracked; the routing test checks every registered job's call text and that its rows bind. Upstream's Nano Banana 3 jobs pass `media_item_ids=[...]` lists but are not in `ALLOWED_JOBS` yet: registering them is a Phase 2 step | no | P1 L6 |
| `backend/src/jobs/**` (`dispatch.py`, `internal_jobs_controller.py`, `job_codec.py`, `job_rows.py`, `task_auth.py`) | Generation worker: Cloud Tasks dispatch and the internal job endpoints | Long jobs run on an always-on worker that is drained on deploy, not killed with the request revision | no | main |
| `JOB_*` settings, `GENERATION_MAX_WORKERS` | Job dispatch mode, queue, worker URL, pool size | Config for the worker above | no | main |
| `backend/src/common/job_policy.py`, `db_errors.py`, `adc_health_check.py`, `log_utils.py` | Stale-job policy, constraint-name extraction so conflicts surface as 409 instead of 500, the credential health check (kept from our removed Firebase client), log sanitising | Operational hardening upstream does not have | maybe | main |
| `GENERATION_MAX_PER_USER`, `GENERATION_EFFECTIVE_MAX_PER_USER`; the check in `imagen_service.py` and `veo_service.py` | Per-user, per-media-type cap on in-flight generations | One user cannot take every worker slot. Its 429 must not burn a workflow step's retries once workflows are enabled | yes | main |
| `backend/main.py` wiring: `build_executor` (from `src/jobs/dispatch.py`), `fail_inflight_jobs`, `validate_configuration` (from `okta_verifier.py`), the internal jobs router | Starts the executor and worker routes | On `main` today. Upstream's `main.py` wins at the merge, then this wiring is re-applied | no | main, P2 worker-wiring |

## Authentication

| Path or symbol | What | Why | Upstream-able | Status |
| --- | --- | --- | --- | --- |
| `backend/src/auth/okta_verifier.py`, `OKTA_*` settings | Okta token verification and group to role mapping | Upstream authenticates with Google Identity Platform | no | main |
| `backend/src/auth/identity_provider.py` | `verify`, `roles_from_claims`, `rejection_detail`, and `IdentityUnavailable`, `InvalidIdentity` and `IdentityExpired`, behind a small module; `auth_guard.py` maps a JWKS outage to 503 and a bad token to 401, and a soft-deleted user gets 403 | Lets upstream's `auth_guard.py` call us from three patch points instead of being replaced; fixes the JWKS login loop | maybe | P1 L7 |
| `backend/src/auth/auth_guard.py` | Our guard today, already calling `identity_provider`; Phase 2 patches upstream's `_verify_identity_token`, the `ALLOWED_EMAILS` and `ALLOWED_ORGS` block and email normalisation to call `identity_provider.py` | Keeps upstream's guard and swaps only the identity source | no | P2 auth-config |
| `backend/src/users/user_service.py`, `user_repository.py` | Okta role reconciliation on login; soft-delete handling | Upstream's soft-delete handling merged with our role reconciliation | maybe | P2 auth-config |
| `frontend/src/app/common/services/okta-auth.provider.ts` and `auth.service.ts`, `frontend/src/app/auth.interceptor.ts`, `frontend/src/app/login/auth-callback.component.ts`, `frontend/src/environments/*` | Okta PKCE sign-in, session stream and interceptor | Upstream uses Firebase auth in the browser. Phase 2 puts a typed `AuthPort` on `AuthService` for the methods upstream's consumers call | no | main, P2 auth-config |
| `frontend/src/app/common/services/media-upload/media-upload.service.ts` | Upstream file we patch: reads the user from our session stream instead of `@angular/fire/auth` `user()` | The upload path breaks without a Firebase user | no | P2 auth-config |

## Features we carry

| Path or symbol | What | Why | Upstream-able | Status |
| --- | --- | --- | --- | --- |
| `GITHUB_RELEASE_REPO` setting (`config_service.py`) and the admin version banner | Which repository the version banner reads releases from | Upstream's default points at its own repo; ours points at this fork, or the banner is hidden | no | P2 auth-config |
| Omni default and one-time migration in `frontend/src/app/services/video-state.service.ts` | `DEFAULT_OMNI_MODEL` is `gemini-omni-1.2-flash`; a saved 1.1 selection is rewritten once, and the `omniDefaultMigrated` flag in the saved state means a later manual pick of 1.1 sticks | Upstream ships the picker but keeps its own default; the migration is ours and is kept against upstream's version of the file | maybe | P1 L1 |
| `backend/src/favorites/**`, `backend/tests/favorites/**`, favorites UI | Favoriting media items and the favorites gallery query | Fork feature; upstream has no favorites | yes | main |
| `backend/src/common/prompt_options.py` | Prompt option helpers | Used by `imagen_service.py` and `veo_service.py` | maybe | main |
| Nano Banana 2.1 (`GEMINI_NANO_BANANA_2_1` in `backend/src/common/base_dto.py`, `frontend/src/app/common/config/model-config.ts`) | Model support, ordered after Nano Banana 2 so the frontend's first-match lookup and defaults keep working | Upstream does not list 2.1 | yes | main |
| Nano Banana 3 path (`GEMINI_NANO_BANANA_3` in `base_dto.py`, `model-config.ts`, `imagen_service.py`) | Our routing of Nano Banana 3 through the image service | Upstream ships a fuller path (`nb3_generation_handlers.py`, `nb3_upscale_handlers.py`, `nano_banana_3_adapter.py`, `NANO_BANANA_3_MODEL_ID`) whose `executor.submit` calls pass `media_item_ids` lists. Phase 2 decides which path wins; the hazard report shows both | no | main, P2 backend-features |
| Edit with Omni continuation (`backend/src/videos/veo_service.py`, `dto/create_veo_dto.py`; `video.component.ts`, `media-lightbox`, `media-detail`) | An Omni edit continues from its parent video and takes the parent's duration | Fork feature on top of Omni 1.2 | maybe | main |
| Gemini 4 text defaults (`GEMINI_MODEL_ID`, `GEMINI_AUDIO_ANALYSIS_MODEL_ID`, `RETIRED_TEXT_MODEL_REPLACEMENTS` and `normalize_retired_text_model` in `base_dto.py`) | Retired 2.5 text models map to `gemini-4-argon` and `gemini-4-hydrogen` | Hand port of upstream's retirement hotfix, which cannot be cherry-picked | yes | P1 L2 |
| `frontend/src/app/gallery/generations-feed/**`, `common/upload/**`, `utils/download-media.ts`, `utils/prompt-submit.ts` | Generations feed, paste and drop uploads, Enter-to-submit, direct download | Creative team workflow | maybe | main, P2 frontend-features |
| Workspace switcher `sessionReady$` gate, the #34 tripwire tests | Waits for the Okta session before loading workspaces | Follows from our auth session stream | no | P2 frontend-features |
| Multiple takes, hover preview | Video Studio and gallery behaviour | Creative team workflow | maybe | P2 frontend-features |
| Folder hardening (advisory locks, bounded recursive walks, savepoint-safe bulk operations) on upstream's folder service | Keeps concurrent folder operations safe | Applied on top of upstream's folder service and promotion path | yes | P2 backend-features |
| `GENERATION_PRIVATE_FIRST` in `resolve_generation_context` (default `false`) | Keeps today's shared generation routing | Upstream's private-first routing needs a notice to the creative team before it is flipped | no | P2 backend-features |
| `ENABLE_AGENTS`, `ENABLE_WORKFLOWS` (default `false`) router gates, lazy `vertexai.init`, Google Drive hidden | Ship upstream's agents and workflows code unmounted | No real workflow use in prod; the workflow token contract test gates un-hiding | no | P2 auth-config |

## Tooling

| Path | What | Why | Upstream-able | Status |
| --- | --- | --- | --- | --- |
| `scripts/upstream-sync/hazard_scan.py` | Markdown report of every upstream change that can bite, conflicting or not | A clean `git merge` says nothing about a changed default or a renamed substitution | maybe | P1 L8 |
| `scripts/upstream-sync/standalone_codemod.py` | Adds `standalone: false` to NgModule-declared classes | Needed after merging upstream's NgModule app into Angular 20 | no | P1 L8 |
| `.github/workflows/upstream-sync-tooling.yml` | Runs the tooling tests on pull requests | Keeps the sync tooling honest between syncs | no | P1 L8 |
| `FORK_SURFACE.md` | This file | The checklist for every sync | no | P1 L8 |

## Fork-owned paths with no decision yet

The hazard report for `v26.12.08` lists these as present on `main` and absent upstream. Phase 2
classifies each as kept, replaced by upstream's equivalent, or dropped, and moves it into a table above.

- `backend/src/workbench/router.py`, `schemas.py`, `service.py`: upstream restructured the workbench into `workbench_service.py` and friends.
- `frontend/src/app/common/components/gallery-view-toggle/**` and `workspace-picker-dialog/**`.
- `frontend/src/app/components/add-voice-dialog/**`.
- `frontend/src/app/services/search/generation-job-tracker.ts`.
- `frontend/src/app/workflows/workflow-editor/step-components/step-configs/{edit-image,generate-image,virtual-try-on}-step.config.ts`.
- `frontend/src/environments/environment.development.ts` and `environment.test.ts`.
- `backend/tests/config/**`, `backend/tests/jobs/**`, `backend/tests/favorites/**` and the other test directories that only exist because of the paths above.
