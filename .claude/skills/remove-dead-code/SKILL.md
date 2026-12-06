---
name: remove-dead-code
description: "Find and remove dead code in HPCPerfStats (one package, a directory, or the whole tree) without changing behavior: reachability from this codebase's real roots, iterated to a fixpoint, with the (a)/(b)/(c)/(d) classification, holds, per-unit tests and one commit per unit. Use when the user asks to find, audit or remove dead, unused or unreachable code, unused INI keys or flags, or test-only helpers in the product tree, or to run or resume a dead-code campaign."
argument-hint: "[package, directory, unit id, or 'tree' for a whole-tree campaign]"
---

# Remove Dead Code

How the 2026-11 dead-code campaign worked: the monitor plan, then container units U01-U29 and
L1-L3, a cross-unit pass and a final whole-tree fixpoint, about 60 commits and nothing broken.
The archived plans are `<workspace_root>/archive/cursor-era/plans/dead-code-semantic-units.plan.md`
and `dead-code-monitor-units.plan.md`; the briefs, reports, `HELD.md` and `DECISIONS.md` are in
`<workspace_root>/test_runs/dead-code-main/` and `test_runs/dead-code-monitor/`. Read the plan when
a case here is unclear; it records why each call was made.

Behavior must not change. A deletion that turns out to fix a bug is a bug fix: it needs a
regression test (`every-error-regression-test.md`) and the user's go-ahead.

## Scope: pick the shape first

| Argument | Shape |
| --- | --- |
| One package, file set or unit id from `reference/unit-map.md` | One unit: run the procedure below in this session, one commit |
| Several units, or `tree` | Campaign: write a live plan `.plans/dead-code-<scope>.plan.md` (plan rules first), split it into units from `reference/unit-map.md`, run waves consumers-first, then the cross-unit pass and the final fixpoint (section *Campaign*) |

`monitor/**` is governed by `.claude/rules/monitor/` and has its own seed, gate, units (M1-M11)
and verify runner: read `reference/monitor.md` in full before a monitor unit. It needs profile
`dual`, or the user's confirmation under profile `container`.

| Reference | Read when |
| --- | --- |
| `reference/unit-map.md` | Picking a container unit: paths, roots, hazards and tests per unit, waves, minimum runs |
| `reference/monitor.md` | Any unit under `monitor/` |
| `reference/leaf-brief.md` | Launching agents for parallel units |

## Definitions

- **Dead:** a def, class, constant, module, INI getter or key, CLI flag, shell function,
  config entry or test helper with no production caller. A use inside another dead def does not
  count.
- **Production:** any file outside `tests/`, `test_*.py`, `conftest.py`,
  `docs/python_def_inventory.json`, `docs/` and `.claude/rules/`. Tests count as callers only
  for test helpers, which is why test-only functions look alive: this was the largest hidden
  class (63 of the 66 level-0 names were referenced only by tests).
- **Fixpoint:** dead code that calls dead code never shows zero references. Delete, rescan the
  whole checkout, repeat until a full pass finds no new name. Most units needed 2-3 passes.

## Proof of deadness

1. Whole-word grep over the whole checkout, every language:
   `git grep -nw <name>` from the checkout root (Python, TS, shell, Dockerfiles, YAML, JSON,
   pyproject, templates, frontend, `monitor/`, `.claude/`). Hits only in the def, its own tests,
   docs, rules or the generated inventory mean dead.
2. Dynamic use before deleting (the grep misses these): `getattr`, `globals()[...]`,
   `importlib`, string dispatch tables, `__all__` re-exports, `monkeypatch.setattr` targets,
   registry decorators, names built in f-strings, Django settings strings, `dlsym` strings and
   function-pointer tables in C. Hotspots measured at the start: `dbload` (232 non-test
   `getattr`/`globals()[`), `analysis` (134), `site/lib/machine` (32 plus 19 registry decorators
   and 877 `monkeypatch.setattr` in its tests), `scripts` (11 plus 12 `importlib`).
3. `git log -S <name> --oneline` to find when the last caller disappeared; say it in the report.
4. Tools as seeds, never as proof:
   - `../.venv/bin/vulture hpcperfstats scripts/vulture_whitelist.py --min-confidence 60`; the
     pre-push gate runs at 80, which misses unused functions. At 60 most Django/DRF hits are
     false positives (model fields, serializer and view hooks).
   - `ruff` F/ARG/RET/SIM.
   - Frontend: `npm run lint:dead` (knip) and
     `npx tsc --noEmit --noUnusedLocals --noUnusedParameters` in `hpcperfstats/site/frontend`.
     knip treats tests as entries, so a test-only export needs a manual grep.
   - Monitor C: `monitor/scripts/unreachable_functions.allowlist` and `run_warning_gate.sh`.

## Roots of this codebase

A name reachable from one of these is live:

- supervisord programs in `services-conf/*.conf`: `listend.py`, `rabbitmq_watcher.py`,
  `dbload/sync_timedb.py`, `analysis/metrics/update_metrics.py`,
  `-m hpcperfstats.dbload.ingest_coverage_sweeper`, `rsync_data_wrapper.sh`.
- `pyproject.toml` `[tool.setuptools] script-files` and every pre-commit `entry:` line.
- Django: `settings.py` string lists (middleware, apps, DRF classes, LOGGING), `urls.py`,
  `api_urls.py`, `management/commands/*.py` (keep `handle(*args, **options)`), templates,
  `apps.ready()`. Migrations are never deleted, and a helper only a migration uses is live.
- Frontend: `knip.json` `entry` plus Next `app/**` routes; the SPA calls API endpoints by URL.
- Scripts and commands the docs or rules tell operators to run (syslog render and seal,
  `sync_acct.py`, `update_xalt.py`, operator paste blocks in `operator-commands` references).
- Compose `command:` lines, Dockerfile entrypoints, shell `source` libraries in `scripts/lib`.
- A `tests/run_*_workflow.sh` harness and whatever it reaches; benchmark and soak harnesses.
- Codon-compiled names and C extension symbols (`pyext_*_init.c`); the baked `.so` depends on
  them, so a "can never run" block such as `RUN_MAIN` in `dbload/codon/feed_collapse.py` can be load-bearing.
- `.claude/hooks/*.py` entry points wired in `.claude/settings.json`.
- Monitor: `main()`, collector tables, `dlsym` strings, `KEYS`, configure options, the systemd
  unit (detail in `reference/monitor.md`).

## Keep (standing user decisions and verified hazards)

- Operator CLI flags and env knobs, even with no in-repo caller: operators drive them from loops
  outside the repo. The `repair_jstamp_deltas` flags were removed and had to be restored
  (`9ae1bd6a`).
- `scripts/retired/` (archive; the documented 0032 repair path).
- `scripts/vulture_whitelist.py`, `load_frame_npz` (next to its writer), the phase profiler
  (`metrics_phase_profile_report.py`), `update_xalt.py`.
- Test-only params kept as documented test seams; `*_for_tests` / `reset_*` hooks that reset
  state the product module owns (say why in the report, otherwise move them to the test tree).
- Unmanaged Django models and fields (schema mirror), stored-shape fields others may read.
- Explicit `None` kwargs that differ from an omitted kwarg (`CacheMiddleware`).
- C mirrors and anchors: `CATALOG_VERSION`, `DOCUMENTED_SCHEDULER_STALL_REASONS`, the
  `LIVE_DISTINCT_*` constants that operator fingerprint blocks read as source text,
  `# --- <name>` slice anchors in `services-conf/db.Dockerfile`.
- Monitor: the keep list in `reference/monitor.md` (`KEYS`, emitted names, guarded code,
  vendored headers).
- Generated or vendored files (`src/api/generated*`, `src/components/ui/*`,
  `variableMetadata*`, OpenAPI yaml, the sync_timedb state-machine appendix, the monitor
  consumer map): regenerate with their generator, never hand-edit.
- Everything in the *Keep* list of `no-dead-code-or-stale-comments.md`.

## Classify every candidate

| Class | Meaning | Action |
| --- | --- | --- |
| (a) | A doc or rule needs the behavior and live code provides it | Delete; repoint the doc or rule to the live function in the same commit, with file::test evidence |
| (b) | A doc or rule needs the behavior and nothing live provides it | Do not delete. Ask the user (lost behavior or obsolete rule?) |
| (c) | Obsolete | Delete; rewrite the doc or rule text to current behavior (`feature-removal-doc-sweep`) |
| (d) | An INI getter or key whose only callers are dead (a documented key that does nothing) | Do not delete. Ask the user |

Also report: checks that can never fire, values computed and never read (write-only attributes
and globals), waits whose result nothing uses, unused params of private functions, duplicate
config entries, and helpers that exist only for tests (move them into the test tree, for example
`columnar/testing.py` -> `analysis/metrics/tests/columnar_testing.py`). Real bugs found on the
way (the `sync_acct` `jobs_in_db` prefilter that never matched numeric JobIDs) are reported, not
silently fixed.

Every (b), (d), "keep or delete?" and behavior-change item goes to the user with
AskUserQuestion, batched (the campaign used batches of up to 4). Record each answer in the plan
or in the run directory `DECISIONS.md`; answers are binding for later units.

## Holds

A candidate is held, not deleted, when its last caller, its test or the doc or rule citing it
is in a path another session is changing (check `sessions_list` and
`git status --porcelain -- <paths>`), or when the edit it needs lies outside the unit. Record
each held row (unit, name, why held, exact edit) in the plan appendix or `HELD.md` in the same
turn; a chat-only report does not count. Held rows are cleared by the cross-unit pass.

## One-unit procedure

1. Before editing: `sessions_list`, `git status --porcelain -- <unit paths>`; stop and ask if
   another session has uncommitted changes there. Load the rules the edit gate names plus
   `no-dead-code-or-stale-comments.md`, `refactor-dedup-priorities.md` and skill
   `feature-removal-doc-sweep`.
2. Run the unit's tests and `scripts/run_tests.py --no-django -q <test paths>` (serial and
   `-n 16`) before any edit; log under `test_runs/dead-code-<scope>/`.
3. Fixpoint loop: list candidates, prove each (section *Proof*), classify, delete (a)/(c) with
   their doc, rule and test edits, rescan the whole checkout, repeat until a pass finds nothing.
4. Tests: delete tests that only cover deleted code; port tests of live behavior onto the live
   function without weakening an assertion. Removing an INI key needs a release-notes row and a
   test that an old INI still setting it loads.
5. Re-run the unit's tests plus the area minimum in `reference/unit-map.md` (DB, Valkey, web
   E2E, sync_timedb regression battery before and after, monitor static bundle and gate).
6. Regenerate what the deletion invalidated, immediately before committing:
   `../.venv/bin/python3 scripts/python_def_inventory.py --write docs/python_def_inventory.json`
   (commit it only if every changed entry belongs to the unit; if another session's entries
   show up, wait for its commit and regenerate), OpenAPI and Orval, generated docs.
7. Close sequence (skill `close`), then one commit per unit when the user asks:
   `git isolated-commit -m "<area>: remove dead <what> (<why>)" -- <unit paths> docs/python_def_inventory.json`.
   If it aborts because HEAD moved, regenerate the inventory and retry.
8. Report: fixpoint passes (names found per pass); the candidate table
   `name | file:line | kind | proof | git log -S | class | action`; held rows; questions asked
   and answers; tests before and after with log paths; the commit.

No deletion after a real fixpoint is a valid result: commit nothing and say so.

## Campaign (several units or the whole tree)

1. Live plan first (plan rules, `PLAN_TEMPLATE.md`): roots, standing decisions, defaults, the
   unit table, an appendix for held rows, todos per wave plus `cross-unit-pass`,
   `final-fixpoint`, the compose runs, `code-cleanup`, `git-hooks-pre-close`,
   `post-implementation-review`. Per-change Approach groups are N/A (not a bug plan).
2. Seed: an AST scan of top-level names in production `.py` with no whole-word hit in any
   non-test, non-doc, non-rule file, plus vulture 60 and knip. This is level 0, not a fixpoint;
   each unit re-derives its own list.
3. Order consumers before providers: deleting a dead caller makes its providers' helpers dead.
   Waves: edges (frontend, scripts, harnesses, tools, config), web, analysis, ingest, and paths
   other sessions own last (Wave L). Models and `conf_parser` + INI run last in their waves,
   because a getter dies only when its last caller is gone. A whole-tree campaign splits in two
   plans: the container units and a monitor plan (`dead-code-monitor-<scope>.plan.md`, monitor
   rules and template appendix) with its own order, Python tools, C families, build, then tests
   and the allowlist (`reference/monitor.md`); both share the decisions and the commit procedure.
4. Parallel units (skill `unlazy`, up to 10 agents): one detached worktree per unit
   (`git worktree add --detach <workspace_root>/.HPCPerfStats-dc-<unit> HEAD`, with the
   `isolated-commit.link` inputs symlinked in; worktrees need the user's authorization), a
   disjoint `owns-<unit>.txt` list, and the brief in `reference/leaf-brief.md`. Subagents cannot
   run `git isolated-commit` or write under `test_runs/`: they copy verified files into the
   checkout after `git diff --quiet HEAD -- <paths>` passes, and the driver re-verifies and
   commits. Agents edit only with Edit/Write so the rule hook sees every edit. Generate the
   inventory in a clean worktree, because the generator walks the filesystem (untracked
   `.unlazy` files polluted it once).
5. Cross-unit pass: apply every held row and every user decision that spans units, with
   disjoint file sets per agent; re-run providers whose consumers changed late.
6. Final fixpoint: re-run the seed scan, vulture 60, knip and tsc over the whole checkout and
   compare with the start; any new name re-opens its unit. Repeat until nothing new.
7. Final compose runs on the finished tree (web E2E, DB workflow, Valkey workflow, the
   update_metrics diagnosis workflow; the sync_timedb battery on every sync_timedb change),
   both hook stages green, push only when the user asks and nothing is queued. If sync_timedb
   runtime paths changed, give the operator the tiered T0/T1/T2 verify from
   `docs/how-to/operate/verify-sync-timedb.md`, not T0 alone.

## Lessons from the campaign

- Test-only helpers were the biggest class; check every `*_for_tests`, `reset_*` and helper whose
  only hits are in `tests/`.
- Write-only state is common: attributes, globals and cache tokens set and never read.
- Rules and docs cite helpers that no longer run (a per-tick lock janitor, a reopen/delete-phase
  family, a residual cache nothing wrote): these are (b) or (c), never silent deletes.
- INI getters called only by dead code are documented keys that do nothing (the (d) case:
  `sync_checkpoint_flush_batch_size`, `get_live_distinct_use_legacy_hostlist`).
- Duplicate config wins easy lines: `.dockerignore` and `.gitignore` duplicates (with the
  `dockerignore-test-artifacts-sync.md` table), compose env set twice (`STATIC_ROOT`,
  RabbitMQ ERL args; an operator read-only check proved the effective flags unchanged first).
- Compose-only tests can fail at HEAD too: reproduce at HEAD without the change before blaming
  the deletion, and log both runs.
- Removing a symbol from a Codon or C build needs a bake or build to verify, not only pytest.
