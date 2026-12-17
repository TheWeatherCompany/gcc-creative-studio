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
| `scripts/upstream-sync/item_lineage_gap_backfill.sql` | Run once on prod after the queue has drained: lineage for the rows the old API wrote after step 8. See [Rows written during the window](#rows-written-during-the-window). |
| `scripts/upstream-sync/old_code_schema_probe.py` | The database half of the first script; it also runs on its own against any database. |
| `scripts/upstream-sync/old_code_seed.sql` | Synthetic rows the first script loads at `651c4819409e`. Not prod data. |
| `scripts/upstream-sync/restore_marker.sql` | Taken before each cutover backup (C.2, C.4): the time, the revision, and the row count per table. See [Restoring the database](#restoring-the-database). |
| `scripts/upstream-sync/restore_lost_rows.sql`, `restore_sequence_floor.sql` | Run before a restore: what it will throw away, and the SQL that keeps lost IDs from being reused. |
| `scripts/upstream-sync/restore_check.sh` | Run after a restore: the revision and row counts against the marker. |
| `scripts/upstream-sync/restore_rehearsal.sh` | The database half of the restore, rehearsed on a local Postgres. Local only, no Cloud SQL. |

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
are gone (its own docstring says so). Take a backup and a restore marker before step 3 (C.4) as well
as before step 1 (C.2). Workflows ship hidden and prod has had one workflow run (see "Decisions this handoff relies on"), so the data at risk is small, but the step is kept apart so a problem in it can be
undone by restoring the C.4 backup without losing steps 1 and 2.

I have not run any `downgrade()` in this phase. Treat a restore from the backup as the only rollback; the
procedure is [Restoring the database](#restoring-the-database).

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
   that to fail. Then checks `item_lineage_gap_backfill.sql` on three late rows (one with no edges after
   the cutoff, one after it that already has an edge, one from before it): it refuses to run without a
   cutoff, fills only the first, a second run inserts nothing, and the invariant without a cutoff then
   passes.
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

Rerun on 2026-12-16 on the runbook-fixes branch (the integration branch plus the gap backfill), with
`--skip-suite`: every probe passed, the invariant and its controls held, and the gap backfill control
passed. Removing the script's cutoff filter, its "no edges yet" filter, or its refusal to run without a
cutoff each made that control fail.

Limits of this result: 14 synthetic media rows, not prod data; Postgres 16.2 locally, prod's version
unknown (check 2); no concurrent traffic, so lock waits are not measured at all. Rerun it on the final
tip of the integration branch before the rehearsal, because the last follow-ups to Layers 4 and 5 land
after this run.

### Against the rehearsal snapshot

`old_code_on_new_schema.sh` is a local run: it always starts its own Postgres and builds its own database,
and has no option to point at Cloud SQL. Against the restored snapshot, run the probe alone, with the old
tree, after each step. Point `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASS` and `DB_NAME` at the snapshot
instance (through the Cloud SQL Auth Proxy: `USE_CLOUD_SQL_AUTH_PROXY=true`); `PROJECT_ID` can be any
value:

```
git worktree add /tmp/old-8c09b52 8c09b52 && cd /tmp/old-8c09b52/backend && uv sync --all-extras --frozen
PYTHONPATH=. uv run python <repo>/scripts/upstream-sync/old_code_schema_probe.py --label "after step N"
```

It has only been run against local Postgres. Its write check inserts and rolls back, and its startup
check runs the old tree's `run_pending_migrations`, which with `RUN_MIGRATIONS_ON_STARTUP` true (the old
code's default) runs `alembic upgrade head` under the migration advisory lock; set
`RUN_MIGRATIONS_ON_STARTUP=false` in the shell so it only reads `alembic_version`. Run it only against the
throwaway instance, never against prod, with one exception: R.7 in
[Restoring the database](#restoring-the-database), after a restore, with the API closed, the queue
paused and that variable false. The probe needs rows to read: on a real snapshot it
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

### Rows written during the window

The cutoff keeps the old API's rows out of the check; it does not give them lineage. Most of them get it
anyway: image, try-on, upscale and audio jobs record lineage on the worker when they finish
(`_process_image_in_background`, `_process_vto_in_background`, `_process_upload_upscale_in_background`,
`_process_audio_in_background`), so the new worker writes it when the queue resumes. Video generation and
concatenation record it only in the API, at request time (`start_video_generation_job` and
`start_video_concatenation_job` in `backend/src/videos/veo_service.py`), and the worker path writes none.
So every video row the old API creates between step 8 and the new API reaching 100 percent has source
references in `media_items` and no `item_lineage` edges, and `get_item_lineage` reads only `item_lineage`:
those videos show no parents. `c8d4e2f1a9b0` will not fill them, because its backfill runs only while the
table is empty.

`item_lineage_gap_backfill.sql` closes that gap. It runs the migration's own `INSERT` (same aliases, range
checks, de-duplication, roles and primary-parent rules; `scripts/upstream-sync/tests/test_item_lineage_gap_backfill.py`
fails if the two copies drift) over `media_items` rows created at or after the cutoff that have no
`item_lineage` edge at all. Run it once the queue's backlog has drained, with the cutoff you recorded for
step 8. The first run has `dry_run=1`: it prints the counts and rolls back.

```
psql -v ON_ERROR_STOP=1 -v lineage_cutoff='2026-12-17 03:00:00+00' -v dry_run=1 \
  -f scripts/upstream-sync/item_lineage_gap_backfill.sql "$DATABASE_URL"
psql -v ON_ERROR_STOP=1 -v lineage_cutoff='2026-12-17 03:00:00+00' \
  -f scripts/upstream-sync/item_lineage_gap_backfill.sql "$DATABASE_URL"
```

It refuses to run without `lineage_cutoff`, does not swallow errors (unlike the migration), and is safe to
rerun: a child that has any edge is skipped, so a second run inserts nothing. A row the new code later
writes lineage for is not duplicated either, because the new code replaces a child's edges as a set
(`LineageRepository.replace_child_edges`). It holds `SHARE ROW EXCLUSIVE` on `item_lineage` until it
commits, so a generation that records lineage at that moment waits for it. After it, the invariant without
a cutoff should hold for every row the old API wrote; read any key it prints before treating it as a
failure (see above).

## Jobs that need the queue paused, and why

Jobs run on the worker through Cloud Tasks. A task carries a job name and its arguments. During the
cutover the API and the worker deploy concurrently and in no fixed order (the merge starts both builds; see
[The merge is the deploy](#the-merge-is-the-deploy)), so for a while the new API can enqueue a task the old
worker receives. Two kinds of difference make that fail. The first is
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
sweep. The frontend follows the backend, by hand (see the next section).

## The merge is the deploy

There is no separate deploy step. Three Cloud Build triggers watch pushes to `main`, and merging the
integration PR starts every one whose files it changes, which is all three:

| Trigger (prod name) | Defined in | Fires on | Deploys |
| --- | --- | --- | --- |
| `cstudio-be-trigger` | `infra/modules/platform/main.tf` (`module "backend_service"`), `infra/modules/cloud-run-service/main.tf` | `backend/**` | API, Cloud Run `cstudio-be` |
| `cstudio-worker-trigger` | `infra/modules/platform/main.tf` (`module "worker_service"`), `infra/modules/cloud-run-service/main.tf` | `backend/**` | worker, Cloud Run `cstudio-worker` |
| `twco-creative-studio-trigger` | `infra/modules/platform/main.tf` (`module "frontend_service"`), `infra/modules/firebase-hosting-service/main.tf` | `frontend/**` | SPA, Firebase Hosting |

The names are `"${service_name}-trigger"` in both modules. The prod values come from
`creative-studio-infra-config` `prod/prod.tfvars` on its `main` (`eba192a`, the worker rollout's stage 2
config): project `twco-creative-studio`, region `us-central1`, `backend_service_name = "cstudio-be"`, the
frontend module's `service_name` is the project ID, and `worker_service_name` is not set, so it is the
module default `cstudio-worker`. The same file sets `environment = "development"`, so `cs-<env>` below is
`cs-development` on prod. I read these from Terraform, not from the live project: confirm the names with
`gcloud builds triggers list --project=twco-creative-studio --region=us-central1 --format='value(name,disabled)'`
before the window.

Nothing orders the three builds. If the new SPA goes live before the new API, it sends fields the old
`BaseDto` rejects (`extra="forbid"`), such as `contextWorkspaceId` on generation requests, and
generations fail with 422 until the API catches up. So the frontend trigger is disabled before the merge
and run by hand once the API and the worker serve the new revision at 100 percent (cutover steps C.7 and
C.11).

The other direction, the old SPA on the new API, happens anyway: browsers that still have the old SPA
open keep using it after the frontend deploys. I have not tested old-SPA requests against the new API end
to end; the smoke test in C.10 checks one generation from the old SPA before C.11.

`backend/cloudbuild.yaml` deploys with `gcloud run deploy --image` only, so a new revision keeps the
environment the service carries at that moment. Section B's settings therefore have to be live on both
services before the merge (C.6), not after it.

### The deploy guard does not order the services

PR #138's deploy guard (`scripts/ci/deploy_guard.py`, run as the "Deploy guard" step of
`backend/cloudbuild.yaml` and `frontend/cloudbuild-deploy.yaml`, enforced by `scripts/ci/deploy_gate.sh`)
compares a build only with newer builds **of the same trigger**: it skips the deploy when one is
`QUEUED`, `WORKING` or `SUCCESS`. It has no view of the other triggers, so it does nothing for the order
of API, worker and SPA. What it does change in this window:

- A second push to `main` that touches `backend/**` while the merge's builds run makes the merge's API and
  worker builds skip their deploys, and the newer commit deploys instead. When you wait for 100 percent
  (C.10), check the image tag against the commit you expect, which may be the newer one.
- The manual frontend run in C.11 is a build of that trigger, so the guard applies to it: it deploys
  unless a newer build of the trigger is queued, running or done. With the trigger disabled since C.7
  there is none.
- A build the guard cannot verify fails rather than deploys ("refusing to deploy"). If the API or worker
  build fails that way, rerun its trigger; do not resume the queue until both are at 100 percent.

## The merge commit rule

The integration PR is merged to `main` with a **merge commit**. Not squash, not rebase. Upstream's
history has to stay an ancestor of `main`, otherwise the next `git merge` of an upstream tag treats every
file upstream ever touched as new on both sides. Layer 1's head is itself a two-parent merge commit
(`e85f1dd`, the merge of `8c09b52` and upstream's `8a8a5f7`); nothing in the stack may rebase, squash,
amend or cherry-pick it.

This is a check **before** the merge (C.8). A check after it cannot stop anything: the merge has already
started the deploys. The repository allows all three methods (read with
`gh api repos/TheWeatherCompany/gcc-creative-studio --jq '{allow_merge_commit,allow_squash_merge,allow_rebase_merge}'`
on 2026-12-16: all `true`). Max can allow only
merge commits for the window (repository admin; not run by this phase). The first command restricts
them; the second, run after the cutover (C.14), puts back what the read above showed:

```
gh api -X PATCH repos/TheWeatherCompany/gcc-creative-studio \
  -F allow_merge_commit=true -F allow_squash_merge=false -F allow_rebase_merge=false
gh api -X PATCH repos/TheWeatherCompany/gcc-creative-studio \
  -F allow_squash_merge=true -F allow_rebase_merge=true
```

Merge from the CLI so the method is explicit: `gh pr merge 146 --merge --repo TheWeatherCompany/gcc-creative-studio`.

Right after the merge, confirm it on `main`:

```
git fetch origin && git fetch upstream --tags
test "$(git merge-base origin/main v26.12.08)" = "$(git rev-parse 'v26.12.08^{commit}')" && echo ok
```

The merge base must be `8a8a5f7` (upstream's merge of develop, the `v26.12.08` tag). If it is not, the
deploys are already running with the right files (a squash of this PR produces the same tree);
the damage is to history and the next upstream sync, not to prod. Let the cutover finish and do not revert
`main` mid-window. Repairing the history is a separate decision for Max afterwards; one option, untested
here, is a `git merge -s ours v26.12.08` on `main`, which records the ancestry without changing a file.

## Cutover order

The order, with the plan's Phase 3 written out and the corrections found while writing the scripts. The
rehearsal comes first and is Max's, with an agent writing the scripts.

**A. Rehearsal** on a throwaway Cloud SQL instance restored from a prod snapshot:

1. Owner checks (above).
2. The 10 steps with durations and lock waits; steps 1, 6 and 10 end to end with a concurrent read and
   insert on `media_items`.
3. The invariant after step 8; `old_code_schema_probe.py` against the instance after each step.
4. Size the worker: memory with an NB3 batch and a video generation, run at the same time on one worker
   instance. Not a workbench timeline render: `backend/main.py` mounts the workbench router only when
   `ENABLE_AGENTS` is true, and it ships `false` (section B), so nothing can start one. The plan assumed
   2 GiB is enough and left it unmeasured; resize before workbench or agents are enabled.
5. Rerun `old_code_on_new_schema.sh` locally on the final tip of the integration branch.
6. Rerun `restore_rehearsal.sh` locally on the same tip (see
   [Rehearsing the restore](#rehearsing-the-restore)). It must end with
   `The restore procedure's database steps held at both backups.`
7. **Max only: restore the throwaway instance from its own backup, and time it.** This is the one part of
   the restore that cannot run locally, and the restore's duration is the length of the outage. Its
   backup is taken before item 2 and its restore runs last, because the restore puts the instance back
   to `651c4819409e`. Use a second worktree of
   `merge/v26.12.08`, so its `cutover-state/` cannot be mistaken for the real one, and point
   `DATABASE_URL` and the `DB_*` variables at the throwaway instance:
   1. Before migration step 1 on the instance: write the instance's name to `cutover-state/instance.txt`
      (do not run C.2's first block: it reads prod's name from `cstudio-be`) and run C.2's marker and
      backup block. Note how long `gcloud sql backups create` takes.
   2. Run the migration steps (item 2 above), then R.3, R.4, R.5 and R.7's `restore_check.sh` and probe
      blocks against the instance, with `label=c2`. Time R.4 from the command to `RESTORE-DONE`; the
      `startTime` and `endTime` it prints are the operation's own.
   3. Record both durations in the rehearsal log, with check 3's row counts and the instance's storage
      size. Every verdict must be OK. R.1, R.6 and the reopening in R.8 touch prod services and are not
      part of this item.

**B. Infra-config** (a separate repo and its own change window): `RUN_MIGRATIONS_ON_STARTUP=false`,
`ENABLE_WORKFLOWS=false`, `ENABLE_AGENTS=false`, `WORKFLOW_TOKEN_ENCRYPTION_KEY` unset, worker memory from
the rehearsal.

**C. Cutover:**

Run the blocks below in one terminal, in order: C.9 sets `merge_sha` and `sha`, and C.10, C.11 and C.14
read them. They work in bash and in zsh as they are (no `#` comments, which a zsh without
`interactivecomments` would run as arguments), and they print a verdict word for each check.

1. Slack notice to the creative team, drafted for the stakeholder channel: the window, upstream's folder
   ownership gates (non-admins manage only folders they created and move only items they own), Nano
   Banana 3 as the new default image model if the smoke test passed, workflows hidden for now.
2. Backup and restore marker. The backup is an on-demand Cloud SQL backup and the marker is the
   output of `restore_marker.sql`, saved next to it; [What the backup is](#what-the-backup-is) says why
   and [Restoring the database](#restoring-the-database) is how they are used. Run these blocks from
   the root of a checkout of `merge/v26.12.08`, with `DATABASE_URL` pointing at prod through the Cloud
   SQL Auth Proxy (as for the invariant). They keep what they record in `cutover-state/` under that
   directory; keep the directory until the point-of-no-return window in C.15 has passed.

   First find the instance and read how its backups are set up:

   ```
   P=(--project=twco-creative-studio --region=us-central1)
   mkdir -p cutover-state
   if ! conn=$(gcloud run services describe cstudio-be "${P[@]}" --format=json \
     | jq -er '.spec.template.spec.containers[0].env[]? | select(.name == "INSTANCE_CONNECTION_NAME") | .value'); then
     echo "INSTANCE-UNKNOWN: read the error above"
   elif ! cfg=$(gcloud sql instances describe "${conn##*:}" --project=twco-creative-studio \
     --format='value(settings.backupConfiguration.enabled,settings.backupConfiguration.pointInTimeRecoveryEnabled,settings.backupConfiguration.backupTier)'); then
     echo "GCLOUD-ERROR (sql instances describe ${conn##*:})"
   else
     printf '%s\n' "${conn##*:}" > cutover-state/instance.txt
     echo "INSTANCE-OK (${conn##*:}; automated backups, PITR, tier: $cfg)"
   fi
   ```

   Go on only on `INSTANCE-OK`. The other three values are for the record: the procedure does not need
   automated backups or point-in-time recovery. If the tier reads `ENHANCED`, backups are managed by
   Backup and DR and restore by a Backup and DR ID instead; stop and tell me.

   Then the marker and the backup. The same block runs again in C.4 with `label=c4`:

   ```
   label=c2
   inst=$(cat cutover-state/instance.txt)
   desc="cutover-$label-$(date -u +%Y%m%dT%H%M%SZ)"
   if [ -z "$inst" ]; then
     echo "INSTANCE-NOT-SET: run the block above first"
   elif ! psql -X -At -v ON_ERROR_STOP=1 -f scripts/upstream-sync/restore_marker.sql "$DATABASE_URL" \
     > "cutover-state/marker-$label.txt"; then
     echo "MARKER-FAILED ($label): read the error above; take no backup until it passes"
   elif ! gcloud sql backups create --instance="$inst" --project=twco-creative-studio --description="$desc"; then
     echo "BACKUP-FAILED ($label): read the error above"
   else
     bid=$(gcloud sql backups list --instance="$inst" --project=twco-creative-studio --limit=50 \
       --format='value(id,description,status)' | awk -v d="$desc" '$2 == d && $3 == "SUCCESSFUL" {print $1; exit}')
     if [ -n "$bid" ]; then
       printf '%s\n' "$bid" > "cutover-state/backup-$label.txt"
       echo "BACKUP-OK ($label: id $bid, $(sed -n 's/^alembic_version|//p' "cutover-state/marker-$label.txt"))"
     else
       echo "BACKUP-NOT-FOUND ($label): no SUCCESSFUL backup is described $desc; list the backups and look"
     fi
   fi
   ```

   Go on to C.3 only on `BACKUP-OK (c2: id <id>, 651c4819409e)`. `gcloud sql backups create` waits for
   the backup to finish; the old API keeps serving while it runs. The marker is taken first, on purpose:
   it counts only rows created at least a minute before it ran, so every row it counts is in the backup,
   and R.7 can require the restored counts to match it exactly.
3. Pause the Cloud Tasks queue `cs-<env>-generation` **and** the Cloud Scheduler job
   `cs-<env>-sweep-stuck-jobs`, then wait for in-flight jobs to finish. A job gets 2 attempts of 900
   seconds plus backoff, about 31 minutes at most.
4. Steps 1 to 10, one `alembic upgrade` each. The old API and worker keep serving; the old code is safe
   at every stop (see above). Before step 3 (the lossy one), run C.2's marker and backup block again
   with `label=c4`; it must print `BACKUP-OK (c4: id <id>, 8fc57c521452)`. The locks each
   step holds, and what waits on them, are in "Locks per step"; sign-ins that create or change a user wait at
   steps 1, 2, 3, 7 and 9, writes to `workspaces` at steps 1, 6, 7 and 8, and `media_items` writes at steps 1,
   5, 6 and 10 (reads too at 1, 6 and 10). Just before migration step 8 (`c8d4e2f1a9b0`), record the
   lineage cutoff: `SELECT now() - interval '1 minute';` (the minute covers a transaction that started
   earlier and had not committed). The invariant in C.5 and the gap backfill in C.13 both take it.
5. Run the invariant after step 8 (with the cutoff, see above), and when step 10 is done confirm the
   database is at the head with `alembic current` (prints `d4f9a2b7c1e3 (head)`) or
   `SELECT version_num FROM alembic_version`, which returns only `d4f9a2b7c1e3`. Do not use
   `alembic heads`: it reads the migration files, never the database, and reports the same head
   whether or not the steps ran.
6. Confirm section B is live on **both** the API and the worker, on the revision that serves 100 percent
   of traffic. The merge deploys new revisions that inherit each service's current environment (see
   [The merge is the deploy](#the-merge-is-the-deploy)), and `RUN_MIGRATIONS_ON_STARTUP` defaults to
   `true` in the new code:

   ```
   P=(--project=twco-creative-studio --region=us-central1)
   for svc in cstudio-be cstudio-worker; do
     if ! json=$(gcloud run services describe "$svc" "${P[@]}" --format=json); then
       echo "$svc GCLOUD-ERROR (services describe)"; continue
     fi
     rev=$(jq -r '[.status.traffic[]? | select(.percent == 100) | .revisionName] | first // empty' <<<"$json")
     if [ -z "$rev" ]; then
       echo "$svc NO-100-PERCENT-REVISION"; continue
     fi
     if ! rj=$(gcloud run revisions describe "$rev" "${P[@]}" --format=json); then
       echo "$svc GCLOUD-ERROR (revisions describe)"; continue
     fi
     env=$(jq -r '.spec.containers[0].env[]? | "\(.name)=\(.value // "(from a secret)")"' <<<"$rj")
     ok=1
     for want in RUN_MIGRATIONS_ON_STARTUP=false ENABLE_WORKFLOWS=false ENABLE_AGENTS=false; do
       if ! printf '%s\n' "$env" | grep -qix "$want"; then
         got=$(printf '%s\n' "$env" | grep "^${want%%=*}=")
         echo "$svc ENV-WRONG ($want expected, got ${got:-nothing})"; ok=0
       fi
     done
     if printf '%s\n' "$env" | grep -q '^WORKFLOW_TOKEN_ENCRYPTION_KEY='; then
       echo "$svc ENV-WRONG (WORKFLOW_TOKEN_ENCRYPTION_KEY is set, expected absent)"; ok=0
     fi
     gpf=$(printf '%s\n' "$env" | grep '^GENERATION_PRIVATE_FIRST=')
     if [ -n "$gpf" ] && ! printf '%s\n' "$gpf" | grep -qix 'GENERATION_PRIVATE_FIRST=false'; then
       echo "$svc ENV-WRONG ($gpf, expected absent or false)"; ok=0
     fi
     [ "$ok" = 1 ] && echo "$svc ENV-OK ($rev)"
     echo "$svc memory=$(jq -r '.spec.containers[0].resources.limits.memory // "unset"' <<<"$rj")"
   done
   ```

   Both services must print `ENV-OK`. It checks `RUN_MIGRATIONS_ON_STARTUP`, `ENABLE_WORKFLOWS` and
   `ENABLE_AGENTS` are `false`, `WORKFLOW_TOKEN_ENCRYPTION_KEY` is absent, and `GENERATION_PRIVATE_FIRST`
   is absent or `false`; each `ENV-WRONG` line names the one that is not. Compare the worker's `memory`
   with the rehearsal's figure by eye. On `ENV-WRONG` or `NO-100-PERCENT-REVISION`, stop: apply section B
   first. `GCLOUD-ERROR` is not a result: read the error, fix it, run the block again. Do not apply
   infra-config again until C.11 is done (the next item explains why).
7. Disable the frontend trigger so the merge cannot deploy the SPA. There is no `--disabled` flag on
   `gcloud builds triggers update`; export, edit and import:

   ```
   gcloud beta builds triggers export twco-creative-studio-trigger --project=twco-creative-studio \
     --region=us-central1 --destination=fe-trigger.yaml
   ```

   Set `disabled: true` in `fe-trigger.yaml` (add the line if it is absent), then import it and check it.
   The `describe` must print `True`:

   ```
   gcloud builds triggers import --source=fe-trigger.yaml --project=twco-creative-studio --region=us-central1
   gcloud builds triggers describe twco-creative-studio-trigger --project=twco-creative-studio \
     --region=us-central1 --format='value(disabled)'
   ```

   The exported file carries the trigger's `id`, so `import` patches the existing trigger in place
   rather than creating a second one (confirmed in review of this runbook; the `describe` above checks
   it). The console's Disable action on the trigger does the same. Terraform does not know about this: an
   infra-config apply before C.11 would set it back to enabled (`google_cloudbuild_trigger` has a
   `disabled` argument that defaults to false). None of these commands were run in this phase.
8. Check the merge method before merging (see [The merge commit rule](#the-merge-commit-rule)): restrict
   the repository to merge commits for the window, or at least confirm `allow_merge_commit` and merge
   from the CLI with `--merge`.
9. Just before merging, record the revisions that serve now and the commit `main` is at. A rollback
   after the merge sends traffic back to exactly these revisions and rebuilds the SPA from that commit
   ([R.6](#r6-roll-the-apps-back)); nothing else records them:

   ```
   P=(--project=twco-creative-studio --region=us-central1)
   mkdir -p cutover-state
   : > cutover-state/revisions.txt
   for svc in cstudio-be cstudio-worker; do
     if ! json=$(gcloud run services describe "$svc" "${P[@]}" --format=json); then
       echo "$svc GCLOUD-ERROR (services describe)"; continue
     fi
     rev=$(jq -r '[.status.traffic[]? | select(.percent == 100) | .revisionName] | first // empty' <<<"$json")
     if [ -z "$rev" ]; then
       echo "$svc NO-100-PERCENT-REVISION"; continue
     fi
     printf '%s %s\n' "$svc" "$rev" >> cutover-state/revisions.txt
     echo "$svc RECORDED ($rev)"
   done
   if git fetch -q origin main && old_main=$(git rev-parse origin/main); then
     printf 'main %s\n' "$old_main" >> cutover-state/revisions.txt
     echo "MAIN-RECORDED ($old_main)"
   else
     echo "MAIN-UNKNOWN: read the error above"
   fi
   ```

   Merge only when both services print `RECORDED` and `main` prints `MAIN-RECORDED` with the commit
   C.6 saw serving (today `8c09b52`, the merge of the Phase 1 stack). The revisions should be the ones
   C.6 printed `ENV-OK` for.

   Merge the integration PR with a merge commit. **This is the deploy**: the API and worker builds start
   on the push. Then record the merge commit, which C.10 and C.11 check against, and confirm the merge
   base on `main` (it no longer stops anything; see the rule):

   ```
   merge_sha=$(gh pr view 146 --repo TheWeatherCompany/gcc-creative-studio --json mergeCommit --jq .mergeCommit.oid)
   sha=$(printf '%s' "$merge_sha" | cut -c1-7)
   [ -n "$sha" ] && echo "MERGE-COMMIT $merge_sha" || echo "MERGE-COMMIT-UNKNOWN: is PR 146 merged?"
   ```

   `sha` is the first seven characters, which is what Cloud Build's `SHORT_SHA` and the image tags carry.
10. Wait for the API and the worker at 100 percent on the new revision. Reading the service template is
   not enough: `gcloud run deploy --image` writes the new image into the template even when the new
   revision fails its startup probe, and traffic then stays on the old revision
   (`infra/modules/cloud-run-service/main.tf`, the `startup_probe` comment). Check the builds, then the
   revision that actually serves. The block prints one verdict per check; read the verdicts, not the
   raw output:

   ```
   P=(--project=twco-creative-studio --region=us-central1)
   [ -n "$sha" ] || echo "SHA-NOT-SET: run the C.9 block first"
   for trig in cstudio-be-trigger cstudio-worker-trigger; do
     if ! id=$(gcloud builds triggers describe "$trig" "${P[@]}" --format='value(id)') || [ -z "$id" ]; then
       echo "$trig GCLOUD-ERROR (triggers describe)"; continue
     fi
     if ! rows=$(gcloud builds list "${P[@]}" --filter="trigger_id=\"$id\"" --limit=20 \
       --format='value(id,status,substitutions.SHORT_SHA,createTime)'); then
       echo "$trig GCLOUD-ERROR (builds list)"; continue
     fi
     printf '== %s\n%s\n' "$trig" "$rows"
     st=$(printf '%s\n' "$rows" | awk -v s="$sha" '$3 == s {print $2; exit}')
     case "$st" in
       SUCCESS) echo "$trig BUILD-OK" ;;
       QUEUED|PENDING|WORKING) echo "$trig BUILD-RUNNING ($st): wait, then run the block again" ;;
       "") [ -z "$rows" ] && echo "$trig NO-BUILDS-LISTED" || echo "$trig NO-BUILD-FOR-$sha" ;;
       *) echo "$trig BUILD-FAILED ($st)" ;;
     esac
   done
   for svc in cstudio-be cstudio-worker; do
     if ! json=$(gcloud run services describe "$svc" "${P[@]}" --format=json); then
       echo "$svc GCLOUD-ERROR (services describe)"; continue
     fi
     created=$(jq -r '.status.latestCreatedRevisionName // empty' <<<"$json")
     ready=$(jq -r '.status.latestReadyRevisionName // empty' <<<"$json")
     rev=$(jq -r '[.status.traffic[]? | select(.percent == 100) | .revisionName] | first // empty' <<<"$json")
     [ -n "$created" ] && [ "$created" = "$ready" ] && echo "$svc READY-OK ($ready)" \
       || echo "$svc NOT-READY (created=${created:-none} ready=${ready:-none})"
     [ -n "$rev" ] && [ "$rev" = "$ready" ] && echo "$svc TRAFFIC-OK ($rev at 100)" \
       || echo "$svc TRAFFIC-MISMATCH (serving=${rev:-none})"
     if [ -z "$rev" ]; then
       echo "$svc IMAGE-MISMATCH (no revision at 100 percent)"
     elif ! img=$(gcloud run revisions describe "$rev" "${P[@]}" --format='value(spec.containers[0].image)'); then
       echo "$svc GCLOUD-ERROR (revisions describe)"
     elif [ -n "$sha" ] && [ "${img##*:}" = "$sha" ]; then
       echo "$svc IMAGE-OK"
     else
       echo "$svc IMAGE-MISMATCH (${img:-none})"
     fi
   done
   ```

   The newest build of `$sha` is the one judged: the list is newest first and `awk` stops at the first
   match.

   The build list filters on `trigger_id` alone on purpose. gcloud sends `trigger_id` to the server, but
   it cannot send `substitutions.SHORT_SHA`, and when only part of a filter goes to the server it applies
   the whole filter again on the client, where the field is `buildTriggerId`: a filter with both terms
   matches no build at all. So the commit is picked out in the shell. (Checked with SDK 594.0.1's own
   `filter_rewrite` and `resource_filter` code against a fake build; the deploy guard's filter is
   `trigger_id` plus `create_time`, which goes to the server whole, so it is not affected.)

   How to read the verdicts:
   - Any `BUILD-RUNNING`: the rollout is still going (a new revision can take up to 30 + 54 x 10 seconds
     to pass its startup probe, `infra/modules/cloud-run-service/main.tf`), and `NOT-READY` is expected
     meanwhile. Wait and run the block again. Judge the service lines only once both builds are
     `BUILD-OK` or `BUILD-FAILED`.
   - `GCLOUD-ERROR (...)`: the named call failed, so nothing is known about that trigger or service. Read
     the error printed above it (credentials, project, region), fix it, and run the block again. It is
     not a result.
   - `SHA-NOT-SET`: `sha` is empty in this shell. Run the C.9 block first; every other verdict in this run
     is meaningless.
   - `IMAGE-MISMATCH` while both builds print `BUILD-OK`: the deploy guard skipped this commit's deploy
     because a newer push landed (`scripts/ci/deploy_gate.sh` exits 0 on a skip, so the build still
     reads `SUCCESS`). Find the build that deployed (the image tag the line prints, or the newest
     `SUCCESS` build in the list), confirm its commit contains the merge
     (`git merge-base --is-ancestor "$merge_sha" <that commit>`), point `merge_sha` and `sha` at it, and
     run the block again.
   - `TRAFFIC-MISMATCH`: no revision serves 100 percent, or the one that does is not the latest ready
     revision (a split, or a pinned old revision). Do not go on; find out who set the traffic.
   - `NO-BUILD-FOR-<sha>` or `NO-BUILDS-LISTED`: the trigger did not fire for that commit. Find out why
     before going on. If another commit reached `main` after the merge, the deploy guard may have let
     its builds deploy instead (see above): only then set `merge_sha` and `sha` to that commit, which
     contains the merge, and run the block again.
   - Go on to C.11 only when both triggers print `BUILD-OK` and both services print `READY-OK`,
     `TRAFFIC-OK` and `IMAGE-OK`. A `SUCCESS` build can be one the deploy guard skipped, which is why
     the service lines are checked as well.
   - `BUILD-FAILED`, or `NOT-READY` once both builds have finished: the new code is not serving
     everywhere. Do not go on to C.11. A revision that failed its probe leaves traffic on the old
     revision, and the old code works on the new schema at every stop (see "What the old code does at
     each stop"). If both services failed, prod serves the old API, the old worker and the old SPA. If
     only one failed, the other is already on the new revision (the service whose lines are all OK): a
     new API with the old worker, or the other way round, which is the mismatch the paused queue
     covers (see "Jobs that need the queue paused, and why"). Either way: keep the queue and the sweep paused, read the
     build or revision logs, and fix forward with a new push to `main` (the frontend trigger is still
     disabled). Restoring the backup is the only rollback of the database
     ([Restoring the database](#restoring-the-database); the backups are from C.2 and C.4); use it only
     if the database itself is the problem
     ([When to restore, and when to fix forward](#when-to-restore-and-when-to-fix-forward)).

   Then, with the old SPA still live, start one image and one video generation from it. The jobs wait
   in the paused queue; what matters is that the request is accepted. If one gets a **422** while the API
   itself is healthy (every verdict above is OK, other requests succeed), go straight to C.11: the new SPA
   matches the new API, and the old SPA in open browsers goes away on reload. Do not restore the backup for
   a 422. Save the request (endpoint and body, from the browser's network panel) and the response body,
   which names the rejected or missing field, for a follow-up after the window. Restoring the backup is
   only for a failure of the new API or worker that the database causes or that damages it, and that
   cannot be fixed forward ([When to restore, and when to fix forward](#when-to-restore-and-when-to-fix-forward)).
   Keep the queue and the sweep paused until then.
11. Deploy the frontend by hand. Re-enable the trigger (import `fe-trigger.yaml` again with
   `disabled: false`, or the console's Enable action), confirm it, run it, and wait for that build:

   The check prints `ENABLED`, `DISABLED` or `DESCRIBE-FAILED`; C.14 runs it again:

   ```
   P=(--project=twco-creative-studio --region=us-central1)
   if ! dis=$(gcloud builds triggers describe twco-creative-studio-trigger "${P[@]}" --format='value(disabled)'); then
     fe=DESCRIBE-FAILED
   elif [ "$dis" = True ]; then
     fe=DISABLED
   else
     fe=ENABLED
   fi
   echo "frontend trigger $fe"
   ```

   An empty `disabled` means enabled (the field is left out when false). Run the frontend only on
   `ENABLED`. On `DISABLED` the import did not take; fix that first, because a disabled trigger would also
   miss every later push to `main`. On `DESCRIBE-FAILED` read the error and run the check again.

   ```
   if [ -z "$sha" ]; then
     echo "SHA-NOT-SET: run the C.9 block first"
   elif [ "$fe" != ENABLED ]; then
     echo "FRONTEND-NOT-RUN: trigger is $fe"
   elif ! bid=$(gcloud builds triggers run twco-creative-studio-trigger "${P[@]}" --branch=main \
     --format='value(metadata.build.id)') || [ -z "$bid" ]; then
     echo "FRONTEND-RUN-FAILED: read the error above, fix it, run this block again"
   else
     echo "build $bid"
     while :; do
       st=$(gcloud builds describe "$bid" "${P[@]}" --format='value(status)')
       case "$st" in
         QUEUED|PENDING|WORKING) sleep 20 ;;
         "") echo "status unknown (describe failed), retrying"; sleep 20 ;;
         *) break ;;
       esac
     done
     if ! bsha=$(gcloud builds describe "$bid" "${P[@]}" --format='value(substitutions.SHORT_SHA)'); then
       echo "GCLOUD-ERROR (builds describe $bid): status $st, commit unknown; describe it again"
     elif [ "$st" = SUCCESS ] && [ -n "$bsha" ] && [ "$bsha" = "$sha" ]; then
       echo "FRONTEND-BUILD-OK"
     elif [ "$st" = SUCCESS ]; then
       echo "FRONTEND-BUILD-OTHER-COMMIT (built ${bsha:-unknown}, expected $sha)"
     else
       echo "FRONTEND-BUILD-FAILED ($st)"
     fi
   fi
   ```

   `gcloud builds triggers run` returns as soon as the build starts: its result is a long-running
   operation whose `metadata.build` is the new build, hence `metadata.build.id`. An empty `bid` means the
   run itself failed (a permission error, or a trigger that is still disabled); there is no build to
   wait for, and the last frontend build in the list is one from before the window, so do not pick a
   build from the list instead. Read the error, fix it, and run the block again. A describe that fails
   during the wait leaves the status unknown, so the loop retries rather than calling it a failure; press
   Ctrl-C if it keeps failing and check the build in the console.

   `FRONTEND-BUILD-OTHER-COMMIT` means `main` moved since C.9 and the build used the newer commit. The
   rule: confirm that commit contains the merge (`git merge-base --is-ancestor "$merge_sha" <built commit>`),
   set `merge_sha` and `sha` to it, and run the C.10 block again. If C.10 then passes for that commit, the
   SPA matches the API and worker it serves, and this counts as `FRONTEND-BUILD-OK`. If it does not
   contain the merge, or C.10 fails, stop.

   Go on to C.12 only on `FRONTEND-BUILD-OK` (or `FRONTEND-BUILD-OTHER-COMMIT` once that rule passes). On `FRONTEND-RUN-FAILED` or `FRONTEND-BUILD-FAILED`, stop: the old SPA stays live
   (Firebase Hosting keeps the last release), which C.10 showed the new API accepts. Read the build log
   (`gcloud builds log "$bid" "${P[@]}"`), fix the cause, and run the trigger again. Keep the queue and the
   sweep paused until the frontend build succeeds. If the old SPA got a 422 in C.10, users cannot generate
   until then; say so in the stakeholder channel.

   Re-enabling first means the run does not depend on whether a disabled trigger accepts a manual run,
   which I have not checked. As far as I know, enabling a trigger does not replay the push it missed, and
   nothing else should push to `main` in the window.
12. Resume the queue, then (once its backlog has drained) the sweep scheduler job.
13. Once the backlog has drained, run `item_lineage_gap_backfill.sql` with the cutoff recorded before
   migration step 8 (`c8d4e2f1a9b0`) in C.4 (see
   [Rows written during the window](#rows-written-during-the-window)): dry run, then the real run.
14. Put back the repository's merge methods if C.8 restricted them, and run C.11's trigger check again:
   it must print `frontend trigger ENABLED`.
15. Smoke tests, then a stated point-of-no-return window. Until it ends, a restore is still possible
   ([Restoring the database](#restoring-the-database)) and discards every generation, upload and
   favorite written since the C.2 backup; once it ends, fix forward only. Say in the stakeholder channel
   when it ends. Keep `cutover-state/` and the cutover backups at least until then.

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

## Restoring the database

Restoring a cutover backup is the only way to roll the database back ([The lossy step](#the-lossy-step)).
This section is the procedure: when to use it, what to do before, the restore, the app rollback, how to
tell it worked, and what it costs the creative team. Nothing here has run against Cloud SQL; the
database steps were rehearsed on a local Postgres ([Rehearsing the restore](#rehearsing-the-restore)),
and A.7 times the Cloud SQL restore on the throwaway instance.

### When to restore, and when to fix forward

A restore overwrites prod's database with the backup and throws away everything written since, for
every user. Use it only when the database is the problem and cannot be fixed forward. Max decides.

| Where you are | What happened | Do |
| --- | --- | --- |
| C.4, a migration step fails | The step's transaction rolled back; the database is at the previous checkpoint and the old code serves on it. | Do not restore. Fix the step and run it again, or stop the cutover at that checkpoint. |
| C.4 or C.5, before the merge | A step committed but left wrong data (for example the invariant fails after step 8, or step 3's rewrite is wrong). | Restore the newest backup taken before the bad step: C.4's for steps 3 to 10, C.2's for steps 1 and 2. Run R.1 to R.5, R.7 and R.8; skip R.6, because the old code never stopped serving. Or stop and decide: the old code is safe at every stop, so there is no hurry. |
| C.10, a build fails or a revision is `NOT-READY` | The old revision keeps serving; the database is fine. | Do not restore. Fix forward with a new push to `main` (C.10). |
| C.10, the old SPA gets a 422 | The old SPA sends what the new API rejects. | Do not restore. Go to C.11 (C.10). |
| C.11, the frontend build fails | The old SPA stays live, and the new API accepts it. | Do not restore. Fix the build and run it again (C.11). |
| C.10 to C.15, after the merge | The new API or worker cannot serve against the migrated database, or is damaging data, and no fix forward is quick. | Restore the C.2 backup and roll the apps back: R.1 to R.10. |
| After the C.15 window has ended | Anything. | Do not restore. Fix forward. |

After the merge, restore C.2's backup, not C.4's. C.4's puts the database at `8fc57c521452`, where the
old code works but reads the schema as ahead of it, the next cutover attempt would start halfway, and
the checks below expect `651c4819409e`. The only gain would be the rows written while steps 1 and 2
ran; with the queue paused those are few.

If you stop the cutover before the merge, also put back what C.7 and C.8 changed: re-enable the
frontend trigger and the merge methods (C.14), or the next push to `main` does not deploy the SPA.

### What the backup is

C.2 and C.4 each take an **on-demand Cloud SQL backup** (`gcloud sql backups create`) and save a
**restore marker** just before it (`restore_marker.sql`: the time minus one minute, `alembic_version`,
and how many rows each table the old code uses held before that time). The restore is
`gcloud sql backups restore` of that backup.

Why that mechanism, from the Terraform:

- The instance is `google_sql_database_instance.default` in `infra/modules/postgresql/main.tf`:
  `creative-studio-db-<suffix>`, where the suffix is a `random_id` that lives only in Terraform state,
  so C.2 reads the name from `cstudio-be`'s `INSTANCE_CONNECTION_NAME` instead. `POSTGRES_18`, tier
  `db-custom-2-7680`, `ENTERPRISE`, public IP, database `creative_studio`, user `studio_user`. Project
  `twco-creative-studio` and region `us-central1` come from `creative-studio-infra-config`
  `prod/prod.tfvars` on its `main` (`eba192a`, the worker rollout's stage 2 config), which sets nothing
  else about the database.
- It has **no `backup_configuration` block**. Terraform therefore neither turns on automated backups nor
  point-in-time recovery, and whatever the live instance has was set some other way. I have not read the
  live values; C.2's first block prints them. On-demand backups need neither, so the procedure does not
  depend on them. A point-in-time clone would need PITR, which nothing guarantees, and makes a new
  instance (see [Restoring to a new instance instead](#restoring-to-a-new-instance-instead)). An export
  (`gcloud sql export sql`) would have to be imported back into a database by hand; it is not used.
- `deletion_protection = false` (Terraform's own guard, with the comment "Set to true for production"),
  and the API's `settings.deletion_protection_enabled` is not set. Neither affects a restore. It does
  mean nothing stops the instance being deleted, so never delete it as part of a rollback.

What the restore does: it **overwrites the instance in place**. All data on it is replaced by the
backup's; its name, connection name, IP and settings stay, so nothing has to be repointed. The instance is unavailable while it runs, every open connection is dropped (the API,
the worker, your Auth Proxy session), and new connections fail until it is back. The old code's pool uses
`pool_pre_ping` (`backend/src/database.py` on `8c09b52`), so instances reconnect on their own afterwards.

How long: I have no figure for this instance. A restore's length grows with the data on the instance,
and check 3 gives row counts, not bytes. A.7 measures it on the throwaway instance restored from a prod
snapshot, which has the same data; use that figure for the outage notice. The outage runs from R.1
(the API closed) to R.8 (open again): the restore, plus R.6's old revisions starting, plus the checks.

### Before you start

- Run the blocks from the root of a checkout of `merge/v26.12.08`, in the directory that holds
  `cutover-state/` (C.2 and C.9 wrote it; `.gitignore` keeps it out of commits). The files there survive
  a lost terminal; the shell variables do not. R.2 sets `label`, `inst` and `bid`, and R.3, R.4 and R.7
  use them, so in a new terminal run R.2 again first; those blocks print `... -NOT-SET: run R.2 first`
  otherwise. The blocks have no `#` comments and print a verdict word per check, like C.10 and C.11.
- `DATABASE_URL` points at prod through the Cloud SQL Auth Proxy, as for the invariant. R.4 drops the
  proxy's connections; the proxy reconnects on the next command.
- `label` names the backup: `c2` (always, after the merge) or `c4`. R.2's block sets `label=c2`;
  change that one line for `c4`, and the later blocks follow.
- The queue and the scheduler job are `cs-development-generation` and `cs-development-sweep-stuck-jobs`
  on prod, the names C.3 paused (`environment = "development"` in `prod.tfvars`; see
  [The stuck-job sweep](#the-stuck-job-sweep-must-be-paused-with-the-queue)).

### R.1 Freeze

Pause the queue and the sweep (they are paused already unless C.12 resumed them), and stop the traffic
that writes to the database by closing the API to the internet:

```
P=(--project=twco-creative-studio --region=us-central1)
L=(--project=twco-creative-studio --location=us-central1)
gcloud tasks queues pause cs-development-generation "${L[@]}"
gcloud scheduler jobs pause cs-development-sweep-stuck-jobs "${L[@]}"
gcloud run services update cstudio-be "${P[@]}" --ingress=internal
q=$(gcloud tasks queues describe cs-development-generation "${L[@]}" --format='value(state)')
s=$(gcloud scheduler jobs describe cs-development-sweep-stuck-jobs "${L[@]}" --format='value(state)')
ing=$(gcloud run services describe cstudio-be "${P[@]}" --format=json | jq -r '.metadata.annotations["run.googleapis.com/ingress"] // empty')
resp=$(curl -s -m 20 -w '\n%{http_code}' "https://gcs.corp.weather.com/api/users/me?r=$RANDOM")
code=$(printf '%s\n' "$resp" | tail -n 1)
[ "$q" = PAUSED ] && echo "QUEUE-PAUSED" || echo "QUEUE-NOT-PAUSED (${q:-describe failed})"
[ "$s" = PAUSED ] && echo "SWEEP-PAUSED" || echo "SWEEP-NOT-PAUSED (${s:-describe failed})"
[ "$ing" = internal ] && echo "INGRESS-INTERNAL" || echo "INGRESS-NOT-INTERNAL (${ing:-describe failed})"
if [ "$code" = 000 ]; then
  echo "API-CHECK-FAILED: curl could not connect at all; check your network and run the curl again"
elif printf '%s' "$resp" | grep -q '"detail"'; then
  echo "API-STILL-REACHABLE (http $code, answered by the API)"
else
  echo "API-CLOSED (http $code)"
fi
```

Go on only on `QUEUE-PAUSED`, `SWEEP-PAUSED`, `INGRESS-INTERNAL` and `API-CLOSED`. A pause command
that reports the job is already paused is fine; the verdicts read the state, not the command.

- `--ingress=internal` changes a setting of the service, not of a revision, so no revision is created and
  traffic stays where it is. The browser reaches the API through Firebase Hosting's `/api/**` rewrite
  (`frontend/firebase.json`), which comes from outside the project, so with internal ingress the site's
  API calls fail. I have not tried that against this setup; the `curl` is the check, through the same
  domain users use (`frontend_custom_domain` in `prod.tfvars`). It asks for `/api/users/me` without a
  token, which the old and the new API both answer with 401 and a JSON `detail` (checked with FastAPI's
  test client on `8c09b52` and on this branch); the old `/api/version` is gone from the new API, which
  would answer it with a 404 and look closed. A `detail` in the answer means the API itself answered:
  `API-STILL-REACHABLE`. On that verdict ingress did not close it; take away the public invoker role instead, which Firebase Hosting needs because it proxies
  without credentials (`allow_unauthenticated` in `infra/modules/cloud-run-service/variables.tf`):
  `gcloud run services remove-iam-policy-binding cstudio-be --project=twco-creative-studio
  --region=us-central1 --member=allUsers --role=roles/run.invoker`, and run the two `curl` lines and the
  `if` after them again. R.8 then adds it back (`add-iam-policy-binding` with the same flags) as well as opening
  ingress.
- The worker already has internal ingress (`infra/modules/platform/main.tf`, `module "worker_service"`)
  and takes only queue and scheduler requests, which are now paused.
- Jobs already running on the worker finish or fail; there is no need to wait for them. Anything they
  write is lost in the restore anyway.
- Terraform does not know about the ingress change. An infra-config apply before R.8 would open the API
  again; do not run one until R.10 is done.
- Post the first notice in [R.9](#r9-tell-the-creative-team), so users know the errors are expected.

Then the frontend trigger. Run C.11's trigger check. If it prints `ENABLED` (C.11 already ran), disable it
again exactly as in C.7, and run the check until it prints `DISABLED`. Until `main` is reverted (R.10),
any push to `main` would otherwise deploy the new SPA over the old API. If it prints `DISABLED`, leave
it. The backend triggers can stay as they are: a push to `main` before the revert builds the new code,
whose revision refuses to start on the restored schema (its startup check sees the database behind its
head) and gets no traffic.

### R.2 Choose the backup

```
label=c2
inst=$(cat cutover-state/instance.txt)
bid=$(cat "cutover-state/backup-$label.txt")
want=$(sed -n 's/^alembic_version|//p' "cutover-state/marker-$label.txt")
if [ -z "$inst" ] || [ -z "$bid" ] || [ -z "$want" ]; then
  echo "STATE-MISSING: cutover-state/ has no instance, backup or marker for $label"
elif ! st=$(gcloud sql backups describe "$bid" --instance="$inst" --project=twco-creative-studio --format='value(status)'); then
  echo "GCLOUD-ERROR (backups describe $bid)"
elif [ "$st" = SUCCESSFUL ]; then
  echo "BACKUP-READY ($label: id $bid on $inst, restores to $want)"
else
  echo "BACKUP-NOT-USABLE ($label: backup $bid is $st)"
fi
```

Go on only on `BACKUP-READY`. On `STATE-MISSING`, `cutover-state/` is not the one C.2 wrote: find it.
If it is lost, `gcloud sql backups list --instance=<instance> --project=twco-creative-studio` lists the
backups with their descriptions (`cutover-c2-<UTC time>`), but the marker file cannot be rebuilt, and
R.7's row check then has nothing to compare with.

### R.3 Before overwriting: what will be lost

Three things, all from the database as it is now, before R.4 replaces it:

```
m=$(sed -n 's/^marker_at|//p' "cutover-state/marker-$label.txt")
if [ -z "$m" ] || [ -z "$inst" ]; then
  echo "MARKER-NOT-SET: run R.2 first"
elif psql -X -v ON_ERROR_STOP=1 -v marker_at="$m" -f scripts/upstream-sync/restore_lost_rows.sql "$DATABASE_URL" \
  > "cutover-state/lost-rows-$label.txt"; then
  echo "LOST-ROWS-OK (cutover-state/lost-rows-$label.txt)"
else
  echo "LOST-ROWS-FAILED: read the error above"
fi
if psql -X -At -v ON_ERROR_STOP=1 -f scripts/upstream-sync/restore_sequence_floor.sql "$DATABASE_URL" \
  > cutover-state/sequence-floor.sql && grep -q media_items_id_seq cutover-state/sequence-floor.sql; then
  echo "SEQUENCE-FLOOR-SAVED"
else
  echo "SEQUENCE-FLOOR-FAILED: read the error above"
fi
pre="cutover-prerestore-$(date -u +%Y%m%dT%H%M%SZ)"
if [ -z "$inst" ]; then
  echo "PRE-RESTORE-BACKUP-NOT-RUN: run R.2 first"
elif gcloud sql backups create --instance="$inst" --project=twco-creative-studio --description="$pre"; then
  echo "PRE-RESTORE-BACKUP-OK ($pre)"
else
  echo "PRE-RESTORE-BACKUP-FAILED: read the error above"
fi
```

Go on only when all three are OK.

- `restore_lost_rows.sql` lists every generation, upload, favorite and folder created at or after the
  marker, and every generation created before it and changed since, with a per-person summary: what
  [What a restore loses](#what-a-restore-loses) and the notice are written from. It runs now, with the
  API closed, so the list is final. The marker is up to a minute before the backup, so a row from that
  minute can be listed and still survive; read the list as "may be lost".
- `restore_sequence_floor.sql` writes the SQL R.5 runs. A restore puts every ID sequence back to its
  value at the backup, so the next generation would reuse the ID of one the restore threw away. The
  paused queue still holds tasks for those lost IDs; the worker runs a task only while its row is
  `PROCESSING`, so a task for a lost ID is skipped while the ID is unused, but would run its old
  arguments into a new row that reused it. R.5 moves each sequence above every ID used here.
- The pre-restore backup keeps the database as it is now. Nothing in this procedure uses it; it is what
  lets anything in the lost list be recovered later (restored to a scratch instance and copied across),
  and what any investigation of the failure reads. It takes about as long as C.2's backup did.

### R.4 Restore

`gcloud sql backups restore` asks for confirmation: it is about to replace all data on prod's instance.

```
t0=$(date -u +%Y-%m-%dT%H:%M:%S)
if [ -z "$bid" ] || [ -z "$inst" ]; then
  echo "BACKUP-NOT-SET: run R.2 first"
else
  if gcloud sql backups restore "$bid" --restore-instance="$inst" --project=twco-creative-studio --timeout=unlimited; then
    echo "RESTORE-COMMAND-RETURNED"
  else
    echo "RESTORE-COMMAND-FAILED: read the error above; the operation below says whether a restore started"
  fi
  gcloud sql operations list --instance="$inst" --project=twco-creative-studio --filter='operationType=RESTORE_VOLUME' \
    --limit=1 --format='value(status,error.errors[0].code,startTime,endTime)' \
    | awk -F '\t' -v t0="$t0" -v i="$inst" '
        { seen = 1 }
        $3 < t0 { print "RESTORE-NOT-FOUND: the newest restore started before " t0; next }
        $1 != "DONE" { print "RESTORE-RUNNING (" $1 "): run the list again until it is DONE"; next }
        $2 != "" { print "RESTORE-FAILED (" $2 ")"; next }
        { print "RESTORE-DONE (" $3 " to " $4 ")" }
        END { if (!seen) print "RESTORE-NOT-FOUND: no restore operation on " i }'
fi
```

Go on only on `RESTORE-DONE`. Without the backup instance flag, the restore source is the same instance
(`--backup-instance` in `gcloud sql backups restore --help`, SDK 594.0.1). `--timeout=unlimited` makes the
command wait however long the restore takes instead of handing it off after an hour; if you interrupt
it, the restore carries on, and the `operations list` above tells you when it is `DONE`. On
`RESTORE-FAILED`, read the operation (`gcloud sql operations describe <name>`) and stop: the instance
state is unknown, and the pre-restore backup from R.3 is the way back to where you were.

### R.5 Sequence floor

```
if psql -X -v ON_ERROR_STOP=1 -f cutover-state/sequence-floor.sql "$DATABASE_URL"; then
  echo "SEQUENCE-FLOOR-OK"
else
  echo "SEQUENCE-FLOOR-FAILED: read the error above; do not reopen the API until it passes"
fi
```

It prints each sequence and the value it moved to. Run it before anything can write: it only ever
moves a sequence up, and it skips sequences that only the new schema has.

### R.6 Roll the apps back

Only after the merge (C.9). Before it, the old code is still the code: skip to R.7.

The backend: traffic goes back to the revisions C.9 recorded. Old revisions are kept, and their
environment is C.6's (`RUN_MIGRATIONS_ON_STARTUP=false`), so they start against the restored schema,
which is the head their code knows.

```
P=(--project=twco-creative-studio --region=us-central1)
for svc in cstudio-be cstudio-worker; do
  rev=$(awk -v s="$svc" '$1 == s {print $2}' cutover-state/revisions.txt)
  if [ -z "$rev" ]; then
    echo "$svc NO-RECORDED-REVISION"; continue
  fi
  if ! gcloud run services update-traffic "$svc" "${P[@]}" --to-revisions="$rev=100"; then
    echo "$svc TRAFFIC-UPDATE-FAILED ($rev)"; continue
  fi
  if ! json=$(gcloud run services describe "$svc" "${P[@]}" --format=json); then
    echo "$svc GCLOUD-ERROR (services describe)"; continue
  fi
  serving=$(jq -r '[.status.traffic[]? | select(.percent == 100) | .revisionName] | first // empty' <<<"$json")
  [ "$serving" = "$rev" ] && echo "$svc ROLLED-BACK ($rev at 100)" \
    || echo "$svc ROLLBACK-MISMATCH (serving ${serving:-none}, expected $rev)"
done
```

Both services must print `ROLLED-BACK`. On `NO-RECORDED-REVISION`, find the old revision by its image
tag, the first seven characters of the `main` line in `cutover-state/revisions.txt` (`8c09b52` today):
`gcloud run revisions list --service=<svc> --project=twco-creative-studio --region=us-central1
--format='value(metadata.name,spec.containers[0].image)'`, and pick the newest revision with that tag.
Traffic stays on that revision until something moves it. I have not checked whether a later
`gcloud run deploy` (the build's deploy step) moves it, so R.10 checks and moves it back to latest.

The SPA. If C.11 never printed `FRONTEND-BUILD-OK`, the old SPA is still live: nothing to do. If it did,
the new SPA is live and sends fields the old API rejects (422), so put the old one back before R.8 opens
the API:

- Preferred: the Firebase console, Hosting, site `twco-creative-studio`, release history: roll back to
  the release that was live before C.11. That changes no trigger and builds nothing.
- Or rebuild the old commit. Enable the frontend trigger as in C.11, run the block below, then disable
  it again as in C.7 and run C.11's trigger check until it prints `DISABLED`. The deploy guard lets this
  build deploy because it is the newest build of the trigger (`scripts/ci/deploy_guard.py` compares
  creation times, not commits). I have not run `gcloud builds triggers run --sha` against this trigger.

```
P=(--project=twco-creative-studio --region=us-central1)
old_main=$(awk '$1 == "main" {print $2}' cutover-state/revisions.txt)
old_sha=$(printf '%s' "$old_main" | cut -c1-7)
if [ -z "$old_main" ]; then
  echo "MAIN-NOT-RECORDED: cutover-state/revisions.txt has no main line"
elif ! fbid=$(gcloud builds triggers run twco-creative-studio-trigger "${P[@]}" --sha="$old_main" \
  --format='value(metadata.build.id)') || [ -z "$fbid" ]; then
  echo "OLD-FRONTEND-RUN-FAILED: is the trigger enabled? Read the error above"
else
  echo "build $fbid"
  while :; do
    st=$(gcloud builds describe "$fbid" "${P[@]}" --format='value(status)')
    case "$st" in
      QUEUED|PENDING|WORKING) sleep 20 ;;
      "") echo "status unknown (describe failed), retrying"; sleep 20 ;;
      *) break ;;
    esac
  done
  bsha=$(gcloud builds describe "$fbid" "${P[@]}" --format='value(substitutions.SHORT_SHA)')
  if [ "$st" = SUCCESS ] && [ -n "$bsha" ] && [ "$bsha" = "$old_sha" ]; then
    echo "OLD-FRONTEND-OK ($old_sha)"
  else
    echo "OLD-FRONTEND-FAILED ($st, built ${bsha:-unknown}, expected $old_sha)"
  fi
fi
```

### R.7 Check the restore

```
if [ -z "$label" ]; then
  echo "LABEL-NOT-SET: run R.2 first"
else
  scripts/upstream-sync/restore_check.sh "cutover-state/marker-$label.txt"
fi
```

It prints `RESTORE-VERSION-OK (651c4819409e)` (or `8fc57c521452` for `c4`) and `RESTORE-ROWS-OK`, then
`INFO` lines for the three tables with no timestamp (`media_item_tags`, `source_asset_tags`,
`workspace_members`), which it does not judge. It reruns `restore_marker.sql` with the marker's own
time and compares line for line.

- `RESTORE-VERSION-FAILED`: the database is not at the backup's revision. Do not go on; the restore did
  not do what R.4 said. Read the operation.
- `RESTORE-ROWS-FAILED`: it names each table whose count of rows created before the marker differs. A
  table that is short by a few rows can be a hard delete in the minute between the marker and the backup
  (unfavoriting deletes the row, and so does removing a tag); compare with the lost-rows file. Anything
  else, or a large difference, means the restore is not the backup you think it is: stop.
- `RESTORE-CHECK-ERROR`: the check could not run (no `DATABASE_URL`, psql failed, the marker file is not
  one). Fix it and run it again; it is not a result.

Then the old code's probe, with the old tree from [Against the rehearsal snapshot](#against-the-rehearsal-snapshot)
and the `DB_*` variables set as there. This is the one time it runs against prod: the API is closed and
the queue paused, so nothing else writes, its write check rolls back, and with
`RUN_MIGRATIONS_ON_STARTUP=false` its startup check only reads `alembic_version`. It reads every row of
the tables it checks, so on prod it takes longer than locally.

```
repo=$PWD
if [ ! -d /tmp/old-8c09b52/backend ]; then
  echo "OLD-TREE-MISSING: create it as in 'Against the rehearsal snapshot'"
elif (cd /tmp/old-8c09b52/backend && RUN_MIGRATIONS_ON_STARTUP=false PYTHONPATH=. \
  uv run --frozen python "$repo/scripts/upstream-sync/old_code_schema_probe.py" --label "after the restore"); then
  echo "PROBE-OK"
else
  echo "PROBE-FAILED: read the FAIL lines above"
fi
```

Go on to R.8 only on `RESTORE-VERSION-OK`, `RESTORE-ROWS-OK` (or a difference the lost-rows file
explains) and `PROBE-OK`, with R.6's `ROLLED-BACK` for both services if R.6 applied.

### R.8 Reopen, smoke test, resume

Open the API again (and add the invoker role back if R.1 removed it), and check the site reaches it.
`API-OPEN` is the API's own 401 for a request without a token, as in R.1:

```
P=(--project=twco-creative-studio --region=us-central1)
gcloud run services update cstudio-be "${P[@]}" --ingress=all
resp=$(curl -s -m 20 -w '\n%{http_code}' "https://gcs.corp.weather.com/api/users/me?r=$RANDOM")
code=$(printf '%s\n' "$resp" | tail -n 1)
if [ "$code" = 401 ] && printf '%s' "$resp" | grep -q '"detail"'; then
  echo "API-OPEN"
else
  echo "API-NOT-OPEN (http $code)"
fi
```

Then, in a browser with the site reloaded (so it runs the SPA that is live now), start one image and one
video generation. Both requests must be accepted; the jobs wait in the paused queue. A user the restore
removed (the lost-rows list has them) is created again on their next sign-in.

Then resume the queue, and once the smoke jobs have finished and the backlog has drained, the sweep:

```
L=(--project=twco-creative-studio --location=us-central1)
gcloud tasks queues resume cs-development-generation "${L[@]}"
q=$(gcloud tasks queues describe cs-development-generation "${L[@]}" --format='value(state)')
[ "$q" = RUNNING ] && echo "QUEUE-RUNNING" || echo "QUEUE-NOT-RUNNING (${q:-describe failed})"
```

Wait for both smoke generations to finish in the UI, then check the backlog:

```
L=(--project=twco-creative-studio --location=us-central1)
if ! left=$(gcloud tasks list --queue=cs-development-generation "${L[@]}" --limit=1 --format='value(name)'); then
  echo "GCLOUD-ERROR (tasks list)"
elif [ -n "$left" ]; then
  echo "QUEUE-NOT-DRAINED: wait and run this again"
else
  echo "QUEUE-DRAINED"
fi
```

On `QUEUE-DRAINED` resume the sweep:

```
L=(--project=twco-creative-studio --location=us-central1)
gcloud scheduler jobs resume cs-development-sweep-stuck-jobs "${L[@]}"
s=$(gcloud scheduler jobs describe cs-development-sweep-stuck-jobs "${L[@]}" --format='value(state)')
[ "$s" = ENABLED ] && echo "SWEEP-RESUMED" || echo "SWEEP-NOT-RESUMED (${s:-describe failed})"
```

What the backlog does: tasks for generations the restore removed find no row and are skipped (the
worker checks that the row exists and is `PROCESSING` before it binds any argument, `run_job` in
`backend/src/jobs/internal_jobs_controller.py` on `8c09b52`, so a task the new API sent is skipped too).
Tasks for generations from before the backup that are still `PROCESSING` run. A generation that was
`PROCESSING` at the backup and finished after it is `PROCESSING` again with no task left; the sweep
fails it 40 minutes after it was created, which is why the sweep resumes last. Those are the "changed
since" rows of the lost-rows file; their outputs are still in Cloud Storage.

### R.9 Tell the creative team

Use the lost-rows file from R.3. The templates are for pasting into the stakeholder channel; fill in
the angle brackets and drop lines that do not apply.

When R.1 closes the API:

```text
**Creative Studio is down for a rollback.** We are undoing today's upgrade because of <one line on what broke>. Expect errors until we post again here, about <minutes from A.7, plus 15> minutes. Please do not start new work until then.
```

When R.8 is done:

```text
**Creative Studio is back on the previous version.**

Anything created between **<C.2 backup time, local>** and **<R.4 time, local>** is no longer in the library:
- <n> generations (<names, or "list in the thread">)
- <n> uploads
- <n> favorites
- <n> folders

If you made something in that window, please run it again. We still have the generated files and can send them on request. Anything you deleted in that window is back. The folder rules and model defaults from the upgrade are gone with it, and we will post here before the upgrade is tried again.
```

### R.10 `main`, PR #146 and getting back to normal

`main` still holds #146's merge commit. Prod now runs the old code over the old schema, and the two only
stay that way while nothing deploys from `main`. Leave the merge commit alone during the window (as
[The merge commit rule](#the-merge-commit-rule) says) and revert it in a PR afterwards. A PR is
outward-facing, so these are the steps for Max, not something this runbook does:

```
merge_sha=$(gh pr view 146 --repo TheWeatherCompany/gcc-creative-studio --json mergeCommit --jq .mergeCommit.oid)
old_main=$(awk '$1 == "main" {print $2}' cutover-state/revisions.txt)
if [ -z "$merge_sha" ] || [ -z "$old_main" ]; then
  echo "REVERT-NOT-STARTED: PR 146 has no merge commit, or cutover-state/revisions.txt has no main line"
elif ! git fetch origin || ! git switch -c revert/v26.12.08-cutover origin/main \
  || ! git revert -m 1 --no-edit "$merge_sha"; then
  echo "REVERT-FAILED: read the error above"
elif git diff --quiet "$old_main" HEAD; then
  echo "REVERT-TREE-OK"
else
  echo "REVERT-TREE-DIFFERS: main moved after the merge; read git diff $old_main HEAD before pushing"
fi
```

`-m 1` keeps the first parent, `main` before the merge. With nothing else merged since, the revert's tree
is exactly the commit C.9 recorded, which is what `REVERT-TREE-OK` checks. Then push the branch and open
the PR against `main` (`gh pr create --repo TheWeatherCompany/gcc-creative-studio --base main`), and merge
it once reviewed. Any merge method is fine for the revert: the merge commit stays in `main`'s history, so
`v26.12.08` stays an ancestor (the merge base stays `8a8a5f7`).

Merging the revert is a push to `main` that touches `backend/**` and `frontend/**`:

1. The API and worker triggers build and deploy the old tree. Set `merge_sha` and `sha` to the revert's
   commit and run the C.10 block once both builds are done. If a service prints `TRAFFIC-MISMATCH` and
   `IMAGE-MISMATCH` with traffic still on the revision R.6 pinned, move it with `gcloud run services
   update-traffic <svc> --project=twco-creative-studio --region=us-central1 --to-latest`, and run the
   block again until every line is OK.
2. The frontend trigger is disabled (R.1), so the revert does not deploy the SPA. Re-enable it as in
   C.11, then run C.11's run block with `sha` set to the revert's commit. The SPA it builds is the same as
   the one R.6 restored.
3. Put back the merge methods if C.8 restricted them, and run C.11's trigger check: `ENABLED` (C.14).
4. Only now is an infra-config apply safe again: it would otherwise reopen ingress early (R.1) or
   disturb the traffic pin.

#146 stays merged; add a comment that links the revert PR. `merge/v26.12.08` stays as it is.

Trying the cutover again later: `main` then contains #146's commits and their revert, so merging
`merge/v26.12.08` again would bring in nothing (git counts those commits as merged already). The retry
starts with a revert of the revert on a branch from `main`, plus whatever fixes the failure needed, and
runs this whole runbook again from C.1 against a database back at `651c4819409e`.

### Restoring to a new instance instead

Not recommended, but it is the alternative Max may prefer: it keeps the broken database untouched for
investigation (the pre-restore backup in R.3 does that too). The restore itself needs an instance to
restore into, with the same database version:

```
new="creative-studio-db-restore-$(date -u +%Y%m%d%H%M)"
gcloud sql instances create "$new" --project=twco-creative-studio --region=us-central1 \
  --database-version=POSTGRES_18 --tier=db-custom-2-7680 --edition=ENTERPRISE \
  --database-flags=cloudsql.iam_authentication=on
gcloud sql backups restore "$bid" --restore-instance="$new" --backup-instance="$inst" \
  --project=twco-creative-studio --timeout=unlimited
```

or, only if C.2 showed point-in-time recovery on, `gcloud sql instances clone "$inst" "$new"
--point-in-time=<marker time>`. Then both services have to be pointed at it, and that is where it costs
more than it saves:

- The Cloud SQL connection is in each service's template (the `cloudsql` volume, `INSTANCE_CONNECTION_NAME`
  and `DB_HOST` in `infra/modules/cloud-run-service/main.tf`). Changing it makes a new revision from the
  template's image, which after the merge is the **new** image. So each service needs a new revision
  with the old image (from the recorded revision: `gcloud run revisions describe <rev>
  --format='value(spec.containers[0].image)'`) and the new connection, instead of R.6's traffic move.
  I have not checked that `gcloud run services update --set-cloudsql-instances` updates a connection
  that Terraform defined as a v2 volume.
- Terraform state still names the old instance, so the next infra-config apply points both services
  back at it. The new instance would have to be imported into state, or the old one restored anyway.
- R.7's checks run against the new instance; R.3's lost-rows list still comes from the old one.

Restoring in place has none of these steps, which is why the procedure uses it.

### What a restore loses

Everything written to the database after the backup, by anyone:

- generations (`media_items`) created after it: their rows are gone, their files stay in Cloud Storage
  and are listed with their `gs://` URIs;
- uploads (`source_assets`), favorites, folders and tags created after it;
- changes after it to rows that existed before: a generation that finished goes back to `PROCESSING`
  (then the sweep fails it), a rename or move is undone, and a delete is undone (the item comes back);
- users who first signed in after it (created again at their next sign-in), and role, name or picture
  changes;
- after a C.2 restore, everything the new schema added: the personal workspaces step 6 creates,
  `item_lineage`, projects and the other new tables. They do not exist at `651c4819409e`.

`restore_lost_rows.sql` lists row by row the generations created and changed, and the uploads,
favorites, folders and users created. Everything else (tags, and changes to uploads, folders, users and
workspaces) appears only as counts in its first section, which covers every table with a `created_at` or
`updated_at`. It cannot list deletes (the row is no longer there to read). Its summary per person is
what goes in the notice.

### Rehearsing the restore

`scripts/upstream-sync/restore_rehearsal.sh` runs the database half of R.2 to R.7 on a local Postgres
(the `pgserver` package, as `old_code_on_new_schema.sh` uses), with the same SQL files and
`restore_check.sh` the runbook runs. A `pg_dump` stands in for the Cloud SQL backup, and dropping and
reloading the database stands in for the restore onto the same instance.

```
scripts/upstream-sync/restore_rehearsal.sh [--old-ref REF] [--keep-work-dir]
```

Run it with the sandbox off. It needs `uv`, `git` and network access, takes about a minute and a half,
and cleans up its worktree, Postgres and temporary directory in an `EXIT` trap. What it does:

1. Builds a database at `651c4819409e` with `8c09b52`'s Alembic, loads `old_code_seed.sql`, and dates
   the seed two hours back (prod's existing rows).
2. Takes the C.2 marker, writes one row between the marker and the dump (the old API keeps writing while
   C.2's backup runs), and dumps.
3. Writes a generation and a favorite and finishes a `processing` generation (the old API during steps 1
   and 2), migrates to `8fc57c521452`, takes the C.4 marker and dumps again.
4. Runs steps 3 to 10 and writes a generation, an upload, a favorite, a folder and a user at the new
   head. The checkpoints are read from `old_code_on_new_schema.sh`, the list
   `test_migration_checkpoints.py` keeps in step with the graph.
5. Requires `restore_lost_rows.sql` to list exactly the rows written after the C.2 marker in each
   section (generations, uploads, favorites, folders, users), the finished generation as changed, the
   right counts per person and in the `media_items` summary line; requires it to refuse without
   `marker_at`.
6. Restores the C.2 dump, requires the sequence to have gone back below the lost IDs, applies the floor,
   and requires `restore_check.sh` to print `RESTORE-VERSION-OK (651c4819409e)` and `RESTORE-ROWS-OK`,
   the old code's probe to pass, the rows written after the dump to be gone, the row written between the
   marker and the dump to be there, the finished generation to be `processing` again, and the next
   generation, upload, favorite and folder to get IDs above every lost one.
7. Restores the C.4 dump and requires `restore_check.sh` (`8fc57c521452`) and the probe to pass.

Controls that must fail, and do: `restore_check.sh` on the database before the restore
(`RESTORE-VERSION-FAILED`), with one `media_items` count changed in the marker (`RESTORE-ROWS-FAILED`
naming `media_items`), and with the `users` line removed from the marker (`users: marker MISSING`). Breaking each guard in turn made the run fail: counting every `media_items` row
in the marker instead of those before its time; dropping the "changed since" test or the marker filter in
`restore_lost_rows.sql`; a sequence floor five below the real value, or none at all; a version check that
always passes; a row comparison that never reports.

Result on 2026-12-17, on this branch: every check passed.

What it does not cover: Cloud SQL itself (the backup and restore commands, their timing, the instance
restart and reconnects; A.7 is Max's), the gcloud blocks in R.1, R.4, R.6 and R.8 (run only against a
stub `gcloud`, see the PR), Firebase Hosting, whether internal ingress blocks the Hosting rewrite, and
prod-sized data.

## Not done here

- The rehearsal numbers (lock waits, durations, worker memory) and every prod-only fact in the owner
  checks.
- Running any `downgrade()`.
- Any Cloud SQL backup or restore, and every gcloud command in "Restoring the database". A.7 is the
  rehearsal of the Cloud SQL part; the database part ran locally (`restore_rehearsal.sh`).
- The sync bot rebuild, the `FORK_SURFACE.md` CI gate on `git diff v26.12.08 HEAD`, and un-hiding
  workflows or agents (cutover order, D).
