# Agent Discipline Core

Always-on discipline: pre-close checklist, implementation habits and the index of task-triggered rules. Read every triggered domain rule before editing; do not skip one.

This rule has no `paths:`, so it loads in every session.

Why this file exists: the repo has 70+ domain rules. Loading all of them every turn (~2500+ lines) causes attention collapse: agents skip steps the user marked important. This file is the always-on control plane. Domain rules are binding when triggered. Make sure each triggered rule is loaded (Read it with the Read tool when it was not loaded automatically); do not guess its content.

User-level `~/.claude/CLAUDE.md` and `~/.claude/rules/` count equally with project rules. If they conflict, follow the stricter requirement.

## Always-on companions (loaded every session)

| Rule | Law |
| --- | --- |
| `plan-completion-gate.md` | No "done" without `## Final code review (senior engineer pass)` and `## Post-implementation review` (all non-trivial code changes) |
| `every-error-regression-test.md` | Every fix for a failure needs a regression test before close |
| `workspace-guardrails.md` | `monitor/` read-only; compose service wiring; fail-closed unique-copy unlink |
| `workspace-layout-and-python-env.md` | Single `<workspace_root>/.venv/bin/python3`; edit rules in `.claude/rules/` |

## Pre-close checklist (verify before final message)

Answer YES or N/A (one-line reason) for each row. If any row is NO, keep working.

| # | Check |
| --- | --- |
| 1 | Senior code review section written (`## Final code review (senior engineer pass)`) |
| 2 | Post-implementation review written (Why it works, >= 3 edge cases, convention check) |
| 3 | Regression test added or updated for every failure or bug fixed (`every-error-regression-test.md`) |
| 4 | Relevant tests executed; pass/fail reported; log under `test_runs/` if run |
| 5 | Triggered domain rules (every rule whose `paths:` match a file you edit, plus the task rules in the index below) were loaded before editing (auto-loaded, or Read with the Read tool on the `.claude/rules/<name>.md` path). List them under `## Agent rule dispatch` at close; the hook verifies that each listed domain rule was loaded |
| 6 | Compose workflows run with rootless Podman when DB/Valkey/RabbitMQ/ingest semantics changed (`compose-required-for-data-services-changes.md`, `podman-runtime.md`) |
| 7 | Plan YAML todos synced if implementing a plan (`plan-completion-gate.md`) |
| 8 | New or re-triggered domain rules: a new rule is a file with `paths:`; tests prove it loads (`claude-config-layout.md`). Verify in Final code review when the diff touches `.claude/rules/**` |
| 9 | Code cleanup pass: after tests pass and before git hooks / senior review, the `awesome-code-cleanup` skill ran over this change's diff (touched hunks only, behavior-preserving, bug fixes stay in the root-cause block), tests re-run, and a `Code cleanup pass:` line is in Final code review (`plan-completion-gate.md` close-sequence step 1) |
| 10 | No silent utility removal - nothing was turned off, bypassed, downgraded to a fallback, made mutually exclusive or deleted as a fix without the user's AskUserQuestion answer; `Utility removed: none` (or the approved item) is in Final code review (`no-silent-utility-removal.md`) |

The user may reply `Close gate incomplete`. Then redo the full close sequence without argument.

## Triggered rules

A rule with `paths:` loads when you work on a file that matches them. Triggered rules are not optional because they are not always-on: before editing, make sure every rule whose `paths:` match your diff is loaded, and Read it with the Read tool when it was not loaded automatically.

All rules live in `.claude/rules/` (monitor rules in `.claude/rules/monitor/`). Each rule's own `paths:` says when it loads; there is no separate path table.

### Task index (triggers that are not paths)

When your task matches a row, Read the rules it names before editing.

| Task | Read these rules |
| --- | --- |
| Startup archive scan | `sync-timedb-canonical-startup-archive-scan.md` |
| Ingest pool + sealed archive / in-process members store | `sync-timedb-ingest-pool-io-coordination.md`, `sync-timedb-hot-path-janitor-lock-priority.md`, `sync-timedb-anti-log-spam.md` (`sync_timedb_populate_pool.py`, populate queue, `request_archive_members_populate_and_wait`, `test_sync_timedb_archive_members_store.py`, `test_sync_timedb_archive.py`) |
| Bug form / traceback / stall / timeout | `bugfix-and-perf-change-playbook.md`, skill `exhaustive-error-path-analysis`, `logic-change-checklist.md`, `surgical-bug-fix-mandate.md`, `refactor-dedup-priorities.md`, `no-silent-utility-removal.md` |
| API routes, status bands, auth | `api-breaking-change-contract.md`, `pipeline-endpoint-matrix-drift-guard.md` |
| Migrations | `django-migration-numbering.md`, `startup-migration-bounded-work.md`, `migration-fail-closed-gates.md` |
| Job Detail, Extended Search, metadata | `search-metric-artifact-sync.md`, `variable-metadata-cross-source-sync.md`, `variable-metadata-monitor-contract.md`, `researcher-job-detail-doc-sync.md`, `job-detail-analysis-tab-consistency.md`, `gpu-host-data-source-priority.md` |
| Plots / Bokeh embed | `job-plot-artifacts-caching.md`, `host-data-read-boundary.md`, `bokeh-layout-surface-split.md`, `no-scientific-notation-web.md`, `job-detail-bokeh-plot-help.md` |
| Frontend fonts / CSP middleware / SPA asset URLs | `no-cdn-in-production.md` |
| Web-facing pages | `web-pages-e2e-test-maintenance.md`, `web-pages-full-e2e-completion-gate.md` |
| Pre-code planning | `implementation-review-workflow.md` |
| Plan or change blocked - operator must run terminal commands for facts | `compose-operator-terminal-commands.md`, skill `operator-commands` (when pastes fail) |
| User asks for a plan, or you write a live plan | `plan-creation-contract.md`, `plan-live-disk-sync.md`, `plan-template-enforcement.md`, `compose-operator-terminal-commands.md`, `deploy-ini-with-code-no-phase-zero.md`, skill `operator-commands`, `docs/plans/PLAN_TEMPLATE.md`. Write live plans to `.plans/<name>.plan.md`, not `docs/plans/`; write the disk file first, chat does not count; plan close requires `code-cleanup` (awesome-code-cleanup skill on the diff), then `git-hooks-pre-close` (all commit + push hooks green), then `post-implementation-review` |
| Job Detail GPU inventory / `nvidia_gpu` vs `amd_gpu` precedence | `gpu-host-data-source-priority.md`, `monitor-analysis-architecture-sync.md` |
| Job Detail plots / host_plot | `host-data-read-boundary.md`, `job-plot-artifacts-caching.md` |
| Job Detail Bokeh help / Summary metric prose | `job-detail-bokeh-plot-help.md`, `job-plot-artifacts-caching.md`, `variable-metadata-cross-source-sync.md` |
| Bokeh fixture regen | `bokeh-version-and-vendor-patch-upgrade.md`, `no-cdn-in-production.md` |
| Frontend jest-axe / Playwright axe (`axe-test-utils`, page shell tests) | `frontend-a11y-regression.md` |
| Compose image config | `immutable-image-ini-policy.md`, `hpcperfstats-ini-format.md`, `no-production-env-for-ini-config.md` |
| `[SYSLOG]` / cluster-syslog docs | `syslog-cluster-ingest.md`, `readme-installation-sync.md` |
| Test runners | `testing-doc-sync.md`, `compose-operator-terminal-commands.md` |
| SPA views `JobDetail`/`JobList`/`Search`/`HostDetail`/`TypeDetail`, `JobListHeaderFilters`/`LayoutPub`/`NavLink` | `researcher-job-detail-doc-sync.md` |
| Python ABI / pipeline interpreter | `python-image-interpreter-contract.md`, `immutable-image-ini-policy.md`, `process-title-and-pool-labels.md` |
| Frontend test/prod build boundary changes | `frontend-prod-test-build-boundary.md`, `dockerignore-test-artifacts-sync.md`, `python-image-interpreter-contract.md` |

Hooks (same close discipline as implementation): writing a live plan counts as closeable work. The Stop hook enforces the chat close headings, the PLAN_TEMPLATE and operator-discovery command shape in the live disk plan file, and load proof for listed rules. The edit gate denies an edit until the rules its path triggers are loaded.

## Implementation habits (short)

- Test-first for behavior changes: `test-first-discipline.md`, `testing-best-practices.md`
- Surgical bug-fixes: zero-expansion repair of the root-cause block (compress, do not append nested conditionals; no unrelated adjacent cleanup). Read `surgical-bug-fix-mandate.md` and `refactor-dedup-priorities.md` before the first product-code patch
- Do not remove utility as a fix - no disable guard, fallback switch, feature-off default, mutual exclusion, deleted flag/test: fix the root cause, or ask with AskUserQuestion first: `no-silent-utility-removal.md`
- 3+ duplicate logic -> shared helper: skill `duplicate-threshold-helper-mandate` (how: `refactor-dedup-priorities.md`)
- No dead code or stale comments: delete what your change orphans; no alias wrappers, value-copying comments or planning IDs: `no-dead-code-or-stale-comments.md`
- Code cleanup pass on every non-trivial change: run the `awesome-code-cleanup` skill over the diff before git hooks / senior review (pre-close checklist #9, `plan-completion-gate.md` close-sequence step 1)
- Multi-layer features -> wire all layers: `end-to-end-feature-wiring-contract.md`
- Container workflows: use the committed Podman runners; keep test/dev projects isolated with `/data` layout per `podman-runtime.md` (production project `hpcperfstats` is exempt from `/data/user/$USER`)
- Operator terminal commands (plans, blocked diagnostics): `compose-operator-terminal-commands.md` - INI paths first, filtered service-specific logs, one block per Compose service; on failure update the `operator-commands` skill reference

## Rule authoring

Adding or changing a rule, skill, hook or `CLAUDE.md`: `claude-config-layout.md`.

## Overlap

- `plan-completion-gate.md`: close sequence detail
- `plan-template-enforcement.md`: plan-only reminder (not always-on)
- Rules with `paths:` are mandatory when triggered; loading only on a path match is not deprioritization
