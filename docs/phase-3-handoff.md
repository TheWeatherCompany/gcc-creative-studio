# Phase 3 handoff: rehearsal and cutover

This is what Phase 2 hands to Phase 3 (the migration rehearsal on a prod snapshot, then the
cutover). It is self-contained: everything Phase 3 relies on from the alignment plan, which is Max's
working document and is not in the repository, is written out here. Where this file and that plan
differ, this file is newer and says why.

Phase 2's integration branch is `merge/v26.12.08`: upstream's `v26.12.08` (`8a8a5f7`, upstream's
merge of develop, PR #402) plus the fork's behaviour. It has not reached `main`. `main` is still
`8c09b52` (the merge of the Phase 1 stack, PRs #123 to #130), and prod runs that.

What you run:

| Script | What it does |
| --- | --- |
| `scripts/upstream-sync/old_code_on_new_schema.sh` | Old code against the new schema, step by step. Local only, no Cloud SQL. See [Old code on the new schema](#old-code-on-the-new-schema). |
| `scripts/upstream-sync/item_lineage_invariant.sql` | Run on the snapshot and again after the real migration. See [The item_lineage invariant](#the-item_lineage-invariant). |
| `scripts/upstream-sync/old_code_schema_probe.py` | The database half of the first script; it also runs on its own against any database. |
| `scripts/upstream-sync/old_code_seed.sql` | Synthetic rows the first script loads at `651c4819409e`. Not prod data. |

## Owner checks before the rehearsal

Read-only, run by Max. Checks 1, 3, 8, 9, 10, 11 and the model-ID check (5) come from the alignment
plan; the rest I added after reading the migrations. Expected results are what the plan or the code
assumes, not something I have seen in prod.

| # | Check | Expected | If not |
| --- | --- | --- | --- |
| 1 | `SELECT version_num FROM alembic_version;` | exactly one row, `651c4819409e` | Stop. The checkpoint list starts from this revision. A second row means a branch is half applied. |
| 2 | `SHOW server_version;` | 15 or newer (the local run used 16.2) | Tell me: `ADD COLUMN ... DEFAULT` and several lock behaviours below assume Postgres 11 or newer. |
| 3 | Row counts for `media_items`, `source_assets`, `users`, `workspaces`, `workflow_runs`, `folders` | any; they size the lock windows | They go in the rehearsal log. |
| 4 | `SELECT count(*) AS media_items, count(*) FILTER (WHERE jsonb_typeof(source_assets) = 'array' AND jsonb_array_length(source_assets) > 0) AS with_source_assets, count(*) FILTER (WHERE jsonb_typeof(source_media_items) = 'array' AND jsonb_array_length(source_media_items) > 0) AS with_source_media_items FROM media_items;` | any | Sizes the `item_lineage` backfill (step 8), which reads every `media_items` row once. |
| 5 | `SELECT model, count(*) FROM media_items WHERE model IN ('imagen-4.0-upscale-preview', 'gemini-3.1-flash-preview') GROUP BY model;` | zero rows, or rows the creative team can live with | Upstream removed both IDs from its model list; Layer 4 keeps them readable, but the UI may not offer them. |
| 6 | `SELECT indexname FROM pg_indexes WHERE indexname LIKE 'uq_folders_%' ORDER BY 1;` | two rows: `uq_folders_workspace_parent_name_active` and `uq_folders_workspace_root_name_active` | Replaces the plan's "any folder with two same-named children" check (upstream's `e5f6a7b8c9d0` adds a unique constraint and the plan feared it would fail on duplicates); see the note below this table. |
| 7 | `SELECT owner_id, count(*) FROM workspaces WHERE scope = 'personal' GROUP BY owner_id HAVING count(*) > 1;` | zero rows | Step 6 (`c8f3a1b2d4e5`) creates a unique index on personal workspaces per owner and fails on a duplicate. |
| 8 | Whether `gemini-omni-1.1-flash-preview` still serves | yes | Decides whether saved 1.1 selections still work before the one-time move to 1.2. |
| 9 | Whether Omni 1.2 accepts an audio reference | yes or no | Decides whether Layer 4 keeps audio references. |
| 10 | `scripts/upstream-sync/nb3_adapter_smoke.py` (Layer 4) against `twco-creative-studio` | all five cases pass | A failure means cutover ships `fallback/nb2-default`. |
| 11 | Whether `gemini-3.5-flash` and `gemini-3.1-pro-preview` answer in our Vertex project | yes | They are upstream's defaults for metadata generation and the audio rewriter. |

Check 6 replaces the plan's duplicate-folder check. Revision `651c4819409e` (ours, the revision prod
is at) already creates the same two unique indexes that upstream's `e5f6a7b8c9d0` creates, with the
same names, expressions and `WHERE` clauses, so prod cannot hold two active folders with the same
(case and whitespace folded) name under one parent. `e5f6a7b8c9d0`'s renaming `UPDATE`s match no
rows and its `CREATE UNIQUE INDEX IF NOT EXISTS` statements do nothing. If check 6 returns fewer
than two rows, prod is not at the schema this reads from; stop.

## Decisions this handoff relies on

Made by Max (2026-12-04 and 2026-12-16), repeated here so Phase 3 does not need the plan:

- **Workflows ship hidden.** A read-only check of prod (`twco-creative-studio`, 2026-12-04) found one
  deployed Cloud Workflow, created 2026-10-15, with one execution ever (succeeded the same day), and 85
  `/api/workflows*` requests in 30 days of retained logs, 84 of them from one browser in one hour. So
  `ENABLE_WORKFLOWS=false` (unmounts the workflow and executor routers and their post-auth and dispatch
  hooks, hides the nav entry) and `WORKFLOW_TOKEN_ENCRYPTION_KEY` stays unset. Un-hiding later needs
  three things: the Okta token contract test passing, the key set, and the fix for the per-user cap's
  429 burning workflow step retries. Enabling agents (`ENABLE_AGENTS`) is its own auth review.
- **Generation routing stays shared.** Upstream's private-first routing is behind
  `GENERATION_PRIVATE_FIRST`, default `false`. Flipping it needs a Slack notice to the creative team first.
- **Folder gates are upstream's.** Non-admins can manage only folders they created and move only items
  they own. The cutover notice says so.
- **Nano Banana 3:** upstream's path replaces our routing and its model is the default image model, gated
  on Max's adapter smoke test (check 10). If the smoke test fails, cutover ships the prepared
  `fallback/nb2-default` branch, which the orchestrator builds on the tip of the stack from the Layer 4
  and Layer 5 patches: one commit that sets the backend default (`create_imagen_dto.py`) and the frontend
  default (`DEFAULT_IMAGE_MODEL_ID` in `model-config.ts`) to `gemini-3.1-flash-image` (Nano Banana 2; the
  `-preview` form is a deprecated alias in `base_dto.py`). Both sides must agree in either state;
  `backend/tests/images/test_default_model_agreement.py` fails if they do not.
  Nano Banana 2.1 stays fork-only.
- **Omni 1.2** is the default video model, and a saved 1.1 selection is moved once.
- **Soft-delete admin endpoints keep answering 410.** Okta stays the only access control; the soft-delete
  403 gate is set and cleared by SQL only.

## Migration checkpoints

30 revision files are new relative to `main` (`8c09b52`, the merge of the Phase 1 stack). The plan
says 28 upstream migrations; I count 30 including `d4e5f6a7b8c9`, the one revision whose
`down_revision` the fork edited (it is now `("7a8b9c0d1e2f", "651c4819409e")`, which ties our
history to upstream's). The graph has one head, `d4f9a2b7c1e3`, with `651c4819409e` and
`d1e2f3a4b5c6` in its ancestry.

Run each step as a separate `alembic upgrade <revision>` from the new tree's `backend/`, in this
order, and record duration and lock waits for each. `alembic upgrade` runs everything in one
transaction (`backend/alembic/env.py` does not turn on `transaction_per_migration`; on a scratch
database one `upgrade` produced a single transaction id across all 22 relations it created), so a
failed step rolls back to the previous checkpoint and nothing half-applies.

| Step | Upgrade to | Applies, in Alembic order | Why it is its own stop |
| --- | --- | --- | --- |
| 1 | `e5f6a7b8c9d0` | `26d7faae3788`, `5ec709cf70e9`, `4ab6682d4db9`, `ae0287db1562`, `8493cfe9111e`, `5c8041789c36`, `9c836db56fb1`, `0f876fc3e07a`, `f7df23ff0c1d`, `c3d4e5f6a7b8`, `03595bfbe826`, `2fb2b1601608`, `7ec3aed70c3f`, `582bbd507011`, `7a8b9c0d1e2f`, `d4e5f6a7b8c9`, `e5f6a7b8c9d0` | Upstream's storyboard, timeline, title and description, and view changes, ending with the folders tie-in. It must be one run: upstream's view rebuilds drop `folder_id` from `unified_gallery_view` and only `d4e5f6a7b8c9` puts it back, and the old code selects it. |
| 2 | `8fc57c521452` | `e5b7a1c93f20`, `8fc57c521452` | Workflow templates table, then a merge of the two heads. |
| 3 | `31a0c8217a51` | `31a0c8217a51` | The lossy one. See [The lossy step](#the-lossy-step). |
| 4 | `b7e2d9c4f1a3` | `a1c2e3f4b5d6`, `b7e2d9c4f1a3` | `scenes.scene_id`, then a merge of the two heads. |
| 5 | `c8f4a2e91d05` | `c8f4a2e91d05` | Eight `CREATE INDEX` statements, not `CONCURRENTLY`: four on `media_items`, two on `source_assets`, two on tag tables. Size from check 3. |
| 6 | `c8f3a1b2d4e5` | `c8f3a1b2d4e5` | Creates a personal workspace per user, adds five columns with foreign keys to `media_items`, builds five indexes on it, adds a column and index to `source_assets`, and rebuilds the view. |
| 7 | `a9e4c2f18b07` | `b3f1c9d2e8a4`, `d7e3b1a9c5f2`, `a9e4c2f18b07` | Projects and agent sessions tables; re-creates foreign keys on the storyboard, scene, timeline and clip tables with `ON DELETE CASCADE`. Small tables. |
| 8 | `c8d4e2f1a9b0` | `c8d4e2f1a9b0` | Builds `item_lineage` and backfills it from `media_items` in a block that swallows every error. Run [the invariant](#the-item_lineage-invariant) right after. |
| 9 | `b3d9f7e2a1c6` | `b3d9f7e2a1c6` | One index on `lower(users.email)`. Last but one, as the plan asks. |
| 10 | `d4f9a2b7c1e3` | `d4f9a2b7c1e3` | Eight nullable Nano Banana 3 columns on `media_items`, then one index on `batch_id` and the view drop and rebuild. Last. |

The order is the plan's (graph order, `31a0c8217a51` alone, `b3d9f7e2a1c6` and `d4f9a2b7c1e3` last)
with one change: the plan did not say where the first stops go, and stopping at `f7df23ff0c1d`,
`7ec3aed70c3f` or `7a8b9c0d1e2f` breaks the old code's gallery queries, so step 1 runs through
`e5f6a7b8c9d0`. `scripts/upstream-sync/tests/test_migration_checkpoints.py` keeps this table, the
list in `old_code_on_new_schema.sh` and the Alembic graph in agreement.

### Locks per step

Taken from each revision's `upgrade()` (its Alembic calls and SQL, up to `downgrade()`) and checked
against Postgres 16.2 with `pg_locks` for the statement kinds that matter: `ADD COLUMN` takes
`ACCESS EXCLUSIVE` on the table, and `ADD COLUMN ... IF NOT EXISTS` takes it **even when the column
exists**; a foreign key (in `CREATE TABLE` or `ADD COLUMN`) takes `SHARE ROW EXCLUSIVE` on the table it
references; a non-concurrent `CREATE INDEX` takes `SHARE` on its table, again even for
`CREATE INDEX IF NOT EXISTS` on an index that exists; `DROP VIEW` takes `ACCESS EXCLUSIVE` on the view;
`UPDATE` and `INSERT` take `ROW EXCLUSIVE` plus row locks; a plain read of a table takes `ACCESS SHARE`.
`SHARE` and `SHARE ROW EXCLUSIVE` block every write to the table and let reads through; `ACCESS EXCLUSIVE`
blocks reads and writes. Because each step is one transaction, **every lock is held until the step
commits**, not only while its own statement runs: the locks of the last statement in a step sit on the
tables the first statement touched.

"Waits" means old-API traffic that queues behind the lock: a generation request creates a `media_items`
row, an upload a `source_assets` row, a first sign-in inserts a `users` row, and a sign-in whose role, name
or picture changed updates it.

| Step | Locks held until the step commits | What the old API waits on |
| --- | --- | --- |
| 1 | `media_items`, `source_assets`: ACCESS EXCLUSIVE (`ADD COLUMN` in `03595bfbe826` and `582bbd507011`; `d4e5f6a7b8c9`'s `ADD COLUMN IF NOT EXISTS` takes it again). `unified_gallery_view`: ACCESS EXCLUSIVE (`DROP VIEW`, first in `5ec709cf70e9`, then rebuilt). `users`, `workspaces`: SHARE ROW EXCLUSIVE (foreign keys from `storyboards`). `folders`: SHARE (`CREATE INDEX IF NOT EXISTS` on existing indexes). New or hidden-feature tables the old code never touches: `agent_chat_events`, `storyboards`, `timelines`, `scenes`, `video_clips`, `audio_clips` (ACCESS EXCLUSIVE). | Every read and write of `media_items` and `source_assets`, and every gallery read, from the first of those statements to commit; writes to `users`, `workspaces` and `folders`. |
| 2 | `users`: SHARE ROW EXCLUSIVE (foreign key from the new `workflow_templates`). | Writes to `users`; reads continue. |
| 3 | `workflow_runs`: ACCESS EXCLUSIVE (15 `ADD COLUMN`, 4 `CREATE INDEX`, two `UPDATE` backfills whose row locks sit inside it). `users`: SHARE ROW EXCLUSIVE (foreign key from the new `workflow_user_sessions`). | Reads and writes of `workflow_runs` (the workflow feature, almost unused in prod); writes to `users`. |
| 4 | `scenes`: ACCESS EXCLUSIVE (`ADD COLUMN scene_id`). The merge revision `b7e2d9c4f1a3` takes no lock. | Nothing the old code uses: `scenes` belongs to the Workbench tables step 1 creates. |
| 5 | `media_items`, `source_assets`, `media_item_tags`, `source_asset_tags`: SHARE (eight non-concurrent `CREATE INDEX`, all held until commit). | Writes to those four tables for the whole step (new generations, uploads, tagging); reads continue. |
| 6 | `workspaces`: SHARE (the unique partial index), then ROW EXCLUSIVE (one personal workspace per user, read from `users`; the matching `workspace_members` rows are inserted, which takes ROW EXCLUSIVE and does not conflict with other inserts). `media_items`: ACCESS EXCLUSIVE (five `ADD COLUMN` with self-referencing foreign keys, then five indexes). `source_assets`: ACCESS EXCLUSIVE (`ADD COLUMN`, index). `unified_gallery_view`: ACCESS EXCLUSIVE (`DROP VIEW`, rebuilt). `timelines`: ROW EXCLUSIVE (`UPDATE`). | Every read and write of `media_items` and `source_assets`, and every gallery read, from the first `ADD COLUMN` to commit, through the index builds; writes to `workspaces` for the whole step. Writes to `workspace_members` do not wait. |
| 7 | `users`, `workspaces`: SHARE ROW EXCLUSIVE (foreign keys from the new `projects` and `agent_sessions`). `storyboards`, `timelines`, `scenes`, `video_clips`, `audio_clips`: ACCESS EXCLUSIVE (`ADD COLUMN`, `SET NOT NULL`, foreign keys dropped and re-created with `ON DELETE CASCADE`; backfill `UPDATE`s lock rows). `projects`: SHARE ROW EXCLUSIVE (foreign keys from `storyboards` and `timelines`). `agent_sessions`: ACCESS EXCLUSIVE (`ADD COLUMN` in `d7e3b1a9c5f2`). | Writes to `users` and `workspaces`; the Workbench tables are not used by the old code. |
| 8 | `workspaces`: SHARE ROW EXCLUSIVE (foreign key from the new `item_lineage`), held through the whole backfill. `media_items`: ACCESS SHARE only (the backfill reads it). `item_lineage`: new, ROW EXCLUSIVE for the backfill and SHARE for its three index builds. | Writes to `workspaces` for the whole backfill. `media_items` reads and writes continue: the scan is CPU and I/O load, not a lock. |
| 9 | `users`: SHARE (non-concurrent `CREATE INDEX` on `lower(email)`). | Writes to `users` until commit, so a first sign-in or a role, name or picture change waits; reads continue. |
| 10 | `media_items`: ACCESS EXCLUSIVE (eight `ADD COLUMN`, then the `batch_id` index). `unified_gallery_view`: ACCESS EXCLUSIVE (`DROP VIEW`, rebuilt). | Every read and write of `media_items` and every gallery read, from the first `ADD COLUMN` to commit. |

`scripts/upstream-sync/tests/test_migration_checkpoints.py` checks that this table has a row for every
step, that each row names a lock mode, and that every table a step's revisions alter, index, update,
insert into, drop a view on or reference appears in its row. A migration that starts locking a new table
fails it until the row is updated. It does not check the modes themselves; the list above is the reading
the rehearsal should confirm.

What each step is expected to cost is a reading of the SQL, not a measurement: the local run used
14 media rows, took 5 to 10 seconds per step, and almost all of that is Python and Alembic start-up.
The rehearsal supplies the real numbers. Steps 1, 5, 6, 8 and 10 are the ones to watch:

- Steps 1, 6 and 10 hold `ACCESS EXCLUSIVE` on `media_items`, so reads and writes of it wait for as long
  as the step takes to reach commit; steps 6 and 10 build indexes inside that lock. The rehearsal must
  time each of these three steps end to end and note the longest wait a concurrent `SELECT` and `INSERT`
  on `media_items` sees (run a read and an insert loop against the snapshot during the step).
- Step 5 holds `SHARE` on `media_items` and `source_assets` to commit: writes wait, reads continue.
- Steps 1, 2, 3, 7 and 9 take `SHARE ROW EXCLUSIVE` or `SHARE` on `users` (and 1 and 7 on `workspaces`):
  sign-ins that create or change a user wait. Step 1 is covered above; the others are short (small or
  new tables), but the rehearsal times them too.
- Step 8 holds `SHARE ROW EXCLUSIVE` on `workspaces` for the whole backfill, so its length is the length
  of the `workspaces` write stall; it does not block `media_items`.

If the measured lock window is longer than the creative team can tolerate, that is a decision for Max
before cutover (for example a maintenance banner, or rewriting the index builds as `CONCURRENTLY` in a
fork-owned migration, which this stack does not do).

### The lossy step

`31a0c8217a51` rewrites existing `workflow_runs` rows: status `failed` and `scheduled` become
`needs_attention`, and `execution_ids` is filled in where it was NULL. Its `downgrade()` maps
`needs_attention` and `step_failed` back to `failed` and `queued` to `canceled`, then drops the new
columns, so the original `failed` versus `scheduled` split and anything written into the new columns
are gone (its own docstring says so). Take a backup and a point-in-time marker before step 3 as well
as before step 1. Workflows ship hidden and prod has had one workflow run (see "Decisions this handoff relies on"), so the data at risk is small, but the step is kept apart so a problem in it can be
undone by restore without losing steps 1 and 2.

I have not run any `downgrade()` in this phase. Treat a restore from the backup as the only rollback.

### What the old code does at each stop

`old_code_on_new_schema.sh` runs `8c09b52`'s database code after every step (see the next section).
It passed at every stop of the list above. The same check failed when I stopped earlier, at
`f7df23ff0c1d`, `7ec3aed70c3f` or `7a8b9c0d1e2f`: the old ORM selects `unified_gallery_view.folder_id`
and those revisions leave it out (`UndefinedColumnError`). That is why step 1 is large.

An old instance that restarts mid-window finds `alembic_version` holding revisions it does not know.
Its startup check classifies that as "ahead" and serves with a warning, and with
`RUN_MIGRATIONS_ON_STARTUP` true it first runs `alembic upgrade head`, which fails with "Can't locate
revision", and carries on. The probe exercises exactly that path (`run_pending_migrations`) at every
stop and confirms `alembic_version` is unchanged.

## Old code on the new schema

```
scripts/upstream-sync/old_code_on_new_schema.sh [--old-ref REF] [--skip-suite] [--report-dir DIR] [--keep-work-dir]
```

Run it with the sandbox off. It needs `uv`, `git` and network access for `uv` to fetch `pgserver` and
the old tree's locked dependencies. It takes about two and a half minutes.

1. Checks out the old ref (`8c09b52`, main before the merge) as a temporary worktree.
2. Starts a local Postgres 16.2 from the `pgserver` package on a random loopback port.
3. Builds a database at `651c4819409e` with the old tree's Alembic and loads `old_code_seed.sql`.
4. Runs `old_code_schema_probe.py` with the old code, then applies each checkpoint above with the new
   tree's Alembic and runs the probe again.
5. Runs `item_lineage_invariant.sql`, then runs it a second time with one edge deleted and requires
   that to fail.
6. Runs the old tree's whole backend suite with `DB_*` pointing at the migrated database.
7. Stops Postgres, removes the worktree and the temporary directory in an `EXIT` trap, and checks no
   postmaster for its data directory is left. The directory is kept, and its path printed, in two cases:
   you passed `--keep-work-dir`, or the postmaster refused to stop (the script then prints the
   `pg_ctl stop -m immediate` command to run). Check `ps -Ao command | grep 'pginstall/bin/postgres -D'`
   is empty before you walk away.

What the probe checks at each stop: every column the old ORM maps is selectable on every mapped table
and view; rows are read through the old ORM into the old pydantic models (so an enum value the old
code does not know fails, including `needs_attention` runs and `personal` workspaces); the old ORM can
insert into every table it writes (rolled back); and the old startup path returns.

What the suite proves, said plainly: almost nothing about the database. `8c09b52`'s suite mocks
`get_db` and the session and compiles SQL with `postgresql.dialect()`; in this run it opened zero
connections to the database, and the only transactions the database recorded were the script's own
queries (1072 passed, the same count as the baseline on `8c09b52`). It proves the old code still passes
its own tests in an environment that has the new schema, and nothing more. The probe is where the old code actually talks to the new schema.
Neither covers SQL the old code builds as strings at request time (the recursive folder queries in
`backend/src/folders/repository/folder_repository.py`); those touch only the `folders` table, which
the migrations leave as it was.

### Result of the local run (integration stack tip, Layers 1 to 5 and this layer, 2026-12-16)

Every probe passed at the start state and at all 10 checkpoints; the invariant held and failed when an
edge was deleted; the old suite passed (1072). Failures: none. The earlier run that stopped at the three
intermediate revisions failed the probe three times for the one reason above, and that is the evidence
for the step 1 grouping.

I ran it first on Layer 1's head and again on the tip of the full stack, with the same result. The
migrations are Layer 1's and no overlay changes them, so the second run mainly shows the overlays did
not disturb the graph.

Limits of this result: 14 synthetic media rows, not prod data; Postgres 16.2 locally, prod's version
unknown (check 2); no concurrent traffic, so lock waits are not measured at all. Rerun it on the final
tip of the integration branch before the rehearsal, because the last follow-ups to Layers 4 and 5 land
after this run.

### Against the rehearsal snapshot

`old_code_on_new_schema.sh` is a local run: it always starts its own Postgres and builds its own database,
and has no option to point at Cloud SQL. Against the restored snapshot, run the probe alone, with the old
tree, after each step:

```
git worktree add /tmp/old-8c09b52 8c09b52 && cd /tmp/old-8c09b52/backend && uv sync --all-extras --frozen
# DB_HOST, DB_PORT, DB_USER, DB_PASS and DB_NAME point at the snapshot instance
# (through the Cloud SQL Auth Proxy: USE_CLOUD_SQL_AUTH_PROXY=true); PROJECT_ID is any value
PYTHONPATH=. uv run python <repo>/scripts/upstream-sync/old_code_schema_probe.py --label "after step N"
```

It has only been run against local Postgres. Its write check inserts and rolls back, and its startup
check runs the old tree's `run_pending_migrations`, which takes the migration advisory lock, so run it only
against the throwaway instance, never against prod. The probe needs rows to read: on a real snapshot it
reads whatever is there, which is a better test than the synthetic seed.

## The item_lineage invariant

`c8d4e2f1a9b0` fills `item_lineage` inside a PL/pgSQL block ending `EXCEPTION WHEN OTHERS THEN RAISE
WARNING`. If the backfill fails for any reason, the migration succeeds, Alembic prints nothing and the
table is left empty or short. `item_lineage_invariant.sql` rebuilds the edge set the backfill should
have produced from `media_items.source_assets` and `media_items.source_media_items`, with the same
aliases, ID range checks and de-duplication, and compares it with `item_lineage` per (workspace, child,
parent, parent index), counting edges. It fails on a missing edge, on an edge `media_items` does not
imply, and on a child with more than one primary parent; it prints, without failing, the number of
edges whose parent row does not exist (the backfill does not check).

```
psql -v ON_ERROR_STOP=1 -f scripts/upstream-sync/item_lineage_invariant.sql "$DATABASE_URL"
```

It only reads. Run it on the snapshot after step 8 and again on prod after the real step 8, before the
queue resumes.

**Use a `created_at` cutoff on prod.** The old API keeps serving after step 8 and writes
`source_assets` and `source_media_items` on new `media_items` rows (a video request does it when it
creates its placeholder row) but has no `item_lineage` code, so every such row shows up as a missing
edge. That is not a backfill failure. Record the time just before you run step 8 (`SELECT now();`,
and take a minute off to cover a transaction that started earlier and had not committed), then run:

```
psql -v ON_ERROR_STOP=1 -v lineage_cutoff='2026-12-17 03:00:00+00' \
  -f scripts/upstream-sync/item_lineage_invariant.sql "$DATABASE_URL"
```

With `lineage_cutoff` set, both sides of the comparison only count rows created before it (the backfill
copies each item's `created_at` onto its edges, so the filter is the same on both sides); without it
every row counts. Rows written after the cutoff are not covered by the check. After the new code has
written lineage for new generations it can also report extra edges if new code derives them from
something other than those two JSON columns; read the printed keys before treating that as a failure.
A failure on the rehearsal snapshot (no cutoff needed there: nothing writes to it) means step 8 needs a
fix before the cutover, because there is no later point at which the backfill runs again (it only runs
while the table is empty).

## Jobs that need the queue paused, and why

Jobs run on the worker through Cloud Tasks. A task carries a job name and its arguments. During the
cutover the API and the worker deploy concurrently and in no fixed order, so for a while the new API
can enqueue a task the old worker receives. Two kinds of difference make that fail. The first is
specific to a few jobs:

| Job | Difference | What goes wrong on an old worker |
| --- | --- | --- |
| `src.workbench.workbench_service:_process_timeline_in_background` | new job name | Not in the old `ALLOWED_JOBS`; the row is failed. |
| `src.images.nb3_generation_handlers:_process_nb3_generation_in_background` | new job name | Same. |
| `src.images.nb3_upscale_handlers:_process_clean_upscale_in_background` | new job name | Same. |
| `src.audios.audio_service:_process_audio_in_background` | gains `allowed_workspace_ids`, always sent (positionally) by the new API | The bind fails with an unexpected argument. |
| `src.videos.veo_service:_process_video_concatenation_in_background` | gains `user_email`, always sent | Same. |
| `src.images.imagen_service:_process_upload_upscale_in_background` | gains `media_index`, sent only when non-zero (upstream's `**({...} if media_index else {})`) | Same, but only for an upscale of a later output. |

An old worker fails each of these at bind time and marks the row `FAILED` with "The job could not be
started on the worker". The list is Layer 3's (it names all three signature changes; the plan named two)
and matches my own signature comparison of every registered job on `8c09b52` against the final tip of the stack.

The second kind covers nearly every job: a job's DTO argument gained fields, and `BaseDto` forbids
extra fields (`extra="forbid"`). The new job codec dumps the whole model, defaults included, so the
body always carries the new keys and the old worker's validation rejects it with the same "could not
be started" failure. Compared field by field, `8c09b52` against the final tip of the stack (fields compared through `model_fields`, rerun after Layers 4 and 5 finished; the lists did not change):

| Job argument | Fields the new DTO has and the old one lacks |
| --- | --- |
| `CreateImagenDto` (image generation) | `background`, `context_workspace_id`, `descriptions`, `external_url`, `file_name`, `folder_id`, `image_search`, `metadata_generation_model`, `output_format`, `parent_media_item_id`, `reference_video`, `thinking_level`, `titles`, `ultra_high_reference_detail`, `url_context` |
| `CreateVeoDto` (video generation) | `context_workspace_id`, `descriptions`, `file_name`, `folder_id`, `metadata_generation_model`, `reference_videos`, `titles` |
| `VtoDto` (virtual try-on) | `context_workspace_id`, `folder_id`, `parent_media_item_id` |
| `CreateAudioDto` (audio) | `descriptions`, `enhance_prompt`, `file_name`, `folder_id`, `metadata_generation_model`, `parent_media_item_id`, `reference_audio`, `source_asset_ids`, `source_media_items`, `titles` |
| `ConcatenateVideosDto` (video concatenation) | `parent_media_item_id` |

Only the upload-upscale job takes no changed DTO (its arguments are plain values plus `UserModel`, which
is unchanged), and it fails on an old worker only when `media_index` is non-zero. So the pause covers
**every job**, not just the six rows above: do not let any task through to an old worker, and do not
shorten the pause because a job is not in the first table. Rerun the comparison if a later change touches one of these DTOs; the recorded-payload replay in
`backend/tests/jobs/test_recorded_payloads.py` is the test that notices a DTO change.

The reverse direction, an old API's task on the new worker, is safe except for one case Layer 4 closed,
as long as the row is still `PROCESSING` when the task runs (see the sweep below): every new parameter
and DTO field has a default, so an old task body binds (the audio job falls back to the job's own
workspace, the stricter reading), and `CreateImagenDto` keeps `temperature`, which the old API still
sends and upstream's DTO would have rejected (`extra="forbid"`). `backend/tests/jobs/test_recorded_payloads.py`
replays task bodies recorded from `8c09b52`'s own codec through the new worker, one per registered job,
with and without `media_index`. Two further rules from the same layer: the internal job endpoint now
refuses unknown envelope fields (`RunJobRequest`), so a future envelope field has to reach every worker
before any API sends it; and a retried batch is narrowed to the rows still `PROCESSING`, so a redelivery
after a crash does not redo finished rows.

### The stuck-job sweep must be paused with the queue

Cloud Scheduler job `cs-<env>-sweep-stuck-jobs` (`infra/modules/platform/main.tf`, schedule
`*/10 * * * *`) calls `/internal/jobs/sweep`, which marks every `PROCESSING` generation row whose
`created_at` is older than 40 minutes (`STUCK_JOB_STALE_AFTER` in `backend/src/common/job_policy.py`)
`FAILED`. While the queue is paused the old API keeps creating `PROCESSING` rows and enqueueing tasks that
wait in the queue. A window that outlasts 40 minutes (10 migration steps, the merge, a Cloud Build and
the wait for 100 percent will usually do that) gets those rows failed by the sweep, and when the queue
resumes the worker answers `skipped` for any row that is no longer `PROCESSING`, so the task never runs.
The user sees a failed generation that was never attempted.

So the sweep is paused with the queue and resumed last:

- Pause: `gcloud scheduler jobs pause cs-<env>-sweep-stuck-jobs --location <region>` and the queue
  `cs-<env>-generation` (`gcloud tasks queues pause`). Do not run the admin "cleanup stuck jobs" action
  during the window either; it applies the same 40-minute rule.
- Resume, in this order: the queue first, then the sweep job once the queue's backlog has drained. A
  backlog that takes more than 40 minutes to drain would otherwise be failed by the first sweep.
- With the sweep paused, a worker that really died leaves a row `PROCESSING` until the sweep resumes.
  That is accepted for the length of the window.

Rule: pause the queue and the sweep before step 1, keep both paused through the merge and the deploy, and
resume the queue only when the API and the worker both serve the new revision at 100 percent, then the
sweep. The frontend follows the backend.

## The merge commit rule

The integration PR is merged to `main` with a **merge commit**. Not squash, not rebase. Upstream's
history has to stay an ancestor of `main`, otherwise the next `git merge` of an upstream tag treats every
file upstream ever touched as new on both sides. Layer 1's head is itself a two-parent merge commit
(`e85f1dd`, the merge of `8c09b52` and upstream's `8a8a5f7`); nothing in the stack may rebase, squash,
amend or cherry-pick it.

After the merge, on `main`:

```
git fetch upstream --tags
test "$(git merge-base main v26.12.08)" = "$(git rev-parse 'v26.12.08^{commit}')" && echo ok
```

The merge base must be `8a8a5f7` (upstream's merge of develop, the `v26.12.08` tag). If it is anything
else the merge was not a merge commit, or `main` was rewritten; stop before deploying. The repository
setting that allows merge commits was inferred from the Phase 1 merge (`8c09b52` is one) and not read.

## Cutover order

The order, with the plan's Phase 3 written out and the corrections found while writing the scripts. The
rehearsal comes first and is Max's, with an agent writing the scripts.

**A. Rehearsal** on a throwaway Cloud SQL instance restored from a prod snapshot:

1. Owner checks (above).
2. The 10 steps with durations and lock waits; steps 1, 6 and 10 end to end with a concurrent read and
   insert on `media_items`.
3. The invariant after step 8; `old_code_schema_probe.py` against the instance after each step.
4. Size the worker: memory with a workbench timeline render (it now runs on the worker) and an NB3 batch.
   The plan assumed 2 GiB is enough and left it unmeasured.
5. Rerun `old_code_on_new_schema.sh` locally on the final tip of the integration branch.

**B. Infra-config** (a separate repo and its own change window): `RUN_MIGRATIONS_ON_STARTUP=false`,
`ENABLE_WORKFLOWS=false`, `ENABLE_AGENTS=false`, `WORKFLOW_TOKEN_ENCRYPTION_KEY` unset, worker memory from
the rehearsal.

**C. Cutover:**

1. Slack notice to the creative team, drafted for the stakeholder channel: the window, upstream's folder
   ownership gates (non-admins manage only folders they created and move only items they own), Nano
   Banana 3 as the new default image model if the smoke test passed, workflows hidden for now.
2. Backup and a point-in-time marker.
3. Pause the Cloud Tasks queue `cs-<env>-generation` **and** the Cloud Scheduler job
   `cs-<env>-sweep-stuck-jobs`, then wait for in-flight jobs to finish. A job gets 2 attempts of 900
   seconds plus backoff, about 31 minutes at most.
4. Steps 1 to 10, one `alembic upgrade` each. The old API and worker keep serving; the old code is safe
   at every stop (see above). Another backup marker before step 3 (the lossy one). The locks each
   step holds, and what waits on them, are in "Locks per step"; sign-ins that create or change a user wait at
   steps 1, 2, 3, 7 and 9, writes to `workspaces` at steps 1, 6, 7 and 8, and `media_items` writes at steps 1,
   5, 6 and 10 (reads too at 1, 6 and 10).
5. Run the invariant after step 8 (with the cutoff, see above), and when step 10 is done confirm the
   database is at the head with `alembic current` (prints `d4f9a2b7c1e3 (head)`) or
   `SELECT version_num FROM alembic_version`, which returns only `d4f9a2b7c1e3`. Do not use
   `alembic heads`: it reads the migration files, never the database, and reports the same head
   whether or not the steps ran.
6. Merge the integration PR with a merge commit; check the merge base.
7. Deploy backend and worker; wait for both at 100 percent on the new revision; then the frontend.
   Keep the queue and the sweep paused until then.
8. Resume the queue, then (once its backlog has drained) the sweep scheduler job.
9. Smoke tests, then a stated point-of-no-return window: after it, restoring the backup discards every
   generation and favorite written since cutover.

**D. After** (not part of this stack): enable the `FORK_SURFACE.md` CI gate on `git diff v26.12.08 HEAD`;
rebuild the sync bot to build "upstream tag plus manifest plus codemod" and open a PR with the hazard
report (it replaces PR #90); let Dependabot regenerate against the new base; revisit #78 (private IP) as
its own infra project. Un-hiding workflows, enabling agents and flipping `GENERATION_PRIVATE_FIRST` are
separate changes (see "Decisions this handoff relies on").

The fork's startup check is still in place on the integration branch: `run_pending_migrations()` in
`backend/src/database_migrations.py` runs `check_schema_head` on every startup, including with
`RUN_MIGRATIONS_ON_STARTUP` false, and `backend/main.py` re-raises its failure (Layer 3 confirmed this and
`backend/tests/test_database_migrations.py::test_lifespan_never_serves_behind_the_head` guards it). So
deploying before step 10 fails to start instead of half working.

## Not done here

- The rehearsal numbers (lock waits, durations, worker memory) and every prod-only fact in the owner
  checks.
- Running any `downgrade()`.
- The sync bot rebuild, the `FORK_SURFACE.md` CI gate on `git diff v26.12.08 HEAD`, and un-hiding
  workflows or agents (cutover order, D).
