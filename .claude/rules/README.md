---
paths:
  - ".claude/rules/**"
---
# Rules layout

An index of the rule tree for people: what lives where, how a rule loads, and how to add one. The law for adding or changing a rule is `claude-config-layout.md`.

## What lives where

- `.claude/rules/<name>.md` - container rules (everything outside `monitor/`).
- `.claude/rules/monitor/<name>.md` - monitor rules, with `paths:` under `monitor/**`.
- `.claude/rules/shared/<name>.md` - general laws for both stacks, always-on; the `monitor` agent (`.claude/agents/monitor.md`, started without `CLAUDE.md` or any always-on rule) must Read them before its first edit.
- Container rule globs stop at `monitor/` and monitor rule globs stay inside it: one agent per stack (`workspace-guardrails.md`), enforced by `hook_gate.py` `stack_decision`. Claude Code matches a glob without a leading `/` at any depth, so a container glob whose first segment also exists under `monitor/` (`scripts/`, `tests/`, `docs/`, root files) starts with `/` (`/scripts/**`); the hook anchors every glob anyway. `hpcperfstats/tests/test_claude_hooks_rule_globs.py` fails when a rule glob reaches the other stack's files.
- `.claude/skills/<name>/SKILL.md` - procedures and catalogs that load on demand.
- Authoritative path: edit the rule files in `.claude/rules/` and `.claude/rules/monitor/` directly; each rule exists once.
- Hooks live in `.claude/hooks/` and are wired in `.claude/settings.json`; both are read from the checkout, so there is no copy step.

## How a rule loads

- A rule without `paths:` loads in every session.
- Mandatory when triggered, not optional. A rule loads when an edited file matches its `paths:`; the edit gate denies the edit until every matching rule is loaded.
- `hook_gate.py` (PreToolUse) denies an edit until every rule whose `paths:` match the file is loaded. It gates Bash writes the same way (redirections, `tee`, `sed -i` / `perl -i`, `cp` / `mv` / `install` / `ln`, `dd of=`, `truncate`, literal paths an inline interpreter script writes), and the post-tool hook records those files as edits for the Stop hook. Paths a program computes at runtime are not seen, so edit gated files with Edit or Write.
- `hook_stop.py` (Stop) checks the close-gate headings, the rule dispatch list, the plan template sections and the sync_timedb regression battery before a turn ends. It counts edits by the main agent and by finished subagents; a subagent that is still running (a SubagentStart ledger row without a later SubagentStop row, or whose last SubagentStop row has `background: true` because background work it started was still live) is skipped until it stops for good, or until that row is more than `SUBAGENT_STALE_S` (2 h) older than the session's newest ledger row, so an agent that never sends a stop event cannot hide its edits.

## Always-on container rules (no `paths:`)

Loaded in every session. Keep these short; do not add a rule without `paths:` without removing another.

| File | Role |
| --- | --- |
| `agent-discipline-core.md` | Control plane - pre-close checklist, task index, when to load domain rules |
| `plan-completion-gate.md` | Close sequence (awesome-code-cleanup pass + senior review + self-review) |
| `every-error-regression-test.md` | Regression test law for fixes |
| `workspace-guardrails.md` | `monitor/` read-only (unless `HPCPERFSTATS_AGENT_PROFILE` is `dual`), agent profiles, one agent per stack, compose wiring, fail-closed unique-copy unlink |
| `workspace-layout-and-python-env.md` | `.venv` path, rules directory |

## Shared always-on rules (both stacks)

Loaded in every container session; Read by the `monitor` agent before its first edit (the edit gate requires them). Keep these short.

| File | Role |
| --- | --- |
| `shared/agent-conduct.md` | Working with the user, the shared checkout, agents and one agent per stack, expensive verification (one full run per candidate tree; compose project lock; `hook_heavy_runs.py`), host and public-repo hygiene |
| `shared/engineering-laws.md` | Root cause first, hangs and failure, contracts between components, tests and guards, evidence, hygiene, security |
| `shared/operator-shell-blocks.md` | Paste safety, block shape and shell idioms for every operator block |
| `shared/no-silent-utility-removal.md` | LAW: never fix by removing utility without the user's answer |

## Monitor rules that load for every monitor file (`paths: monitor/**`)

Loaded whenever a file under `monitor/**` is edited. Keep these short; do not add another rule scoped to all of `monitor/**` without removing one.

| File | Role |
| --- | --- |
| `monitor/agent-discipline-core.md` | Control plane - pre-close checklist, task index, when to load domain rules |
| `monitor/plan-completion-gate.md` | Close sequence (awesome-code-cleanup pass + senior review + self-review) |
| `monitor/every-error-regression-test.md` | Regression test law for fixes |
| `monitor/monitor-workspace-contract.md` | Monitor-only scope (container edits allowed when `HPCPERFSTATS_AGENT_PROFILE` is `dual`); monitor agent under monitor rules only; RabbitMQ/listend message contract |
| `monitor/python-venv-enforcement.md` | `.venv` path |

The single `.claude/` directory law lives in `claude-config-layout.md`; out-of-monitor work (profile `monitor`) lives in `workspace-guardrails.md`.

## Adding a new domain rule (same task, non-optional)

Follow `claude-config-layout.md`. In short:

1. Default: give the rule `paths:` (a rule without `paths:` loads in every session).
2. Write `paths:` when file patterns are stable; a rule whose trigger is not a file pattern becomes a skill.
3. A rule is a file with `paths:`; tests prove it loads. There is no registration and no copy step.
4. Do not duplicate close-gate or testing law (link instead).

## Notable container contracts

See the filename in `.claude/rules/`:

- `openapi-spa-wire-validation-contract.md` - OpenAPI serializers must match live Django JSON validated by Orval Zod in `parseApiResponse`; wire contract tests required (`test_*_openapi_wire_contract.py`).
- `frontend-stack-wiring-contract.md` - SPA routing, thin hooks, `response-schema-registry.ts`, and test mock layers must stay wired; see view -> hook -> API map and drift guards.
- `interactive-ready-controls.md` - hide or skeleton until ready; shown controls must be immediately interactive (`initialLoading`, `tableBusy`, lazy sections).
- `rabbitmq-memory-cgroup-contract.md` - compose `mem_limit` 96g + watermark absolute strictly below cgroup (64GiB); `ERL_FLAGS=+MBas aobf +MBlmbcs 512 +MHlmbcs 512`; recreate rabbitmq; never classic-queue "fix".
- `postgres-custom-image-and-migrate-contract.md` - homemade Alpine PG18 + Timescale bake, `io_method=worker`, logical migrate (not `pg_upgrade`).
- `podman-runtime.md` - rootless `podman`/`podman-compose`, isolated test/development projects, project-scoped cleanup, and mandatory `/data` storage for non-DNF caches/tools/temp and container state.
- `compose-operator-terminal-commands.md` - plans and blocked diagnostics: INI paths first, filtered service-specific logs (not raw pipeline firehose), one `podman-compose -p hpcperfstats exec` block per service; update_metrics census uses `get_metrics_pool_processes()` as the thread count and `[thread:metrics-pool]`.
- `operator-commands` skill - when operator commands fail, update the skill's reference for that area in the same task; do not repeat broken patterns.
- `plan-live-disk-sync.md` - live plan file on disk is authority; chat does not count; operator discovery Completed findings vs Pending commands.
- `package-lib-colocation.md` - new library modules under flat `{parent}/lib/`; import prefixes; `.gitignore` negation so lib trees are committed; Django migrations stay under `site/lib/machine/`.
- `deploy-ini-with-code-no-phase-zero.md` - no pre-code INI redeploy; proactive read-only operator data gathering for plans.
- `sync-timedb-change-regression-gate.md` - mandatory `tests/run_sync_timedb_regression_battery.sh` before sync_timedb stall PR close; T0/T1/T2 operator verify (`docs/how-to/operate/verify-sync-timedb.md`); the Stop hook requires the battery run before close.
- `pipeline-daemon-smoke-signatures.md` - listend and update_metrics log lines and tokens the deploy smoke reads change only with their signatures row, doc anchor and drift test; the shared smoke core `tests/smoke_core/` holds the one parser, report, baseline and coverage gate.
- `sync-timedb-queue-orchestrator-contract.md` - greenfield `job:v1` orchestrator (exclusive flock, streaming submit, sliding-window pools, B-09 predicates).
- `sync-timedb-state-machine-contract.md` - before editing sync_timedb state-bearing code, load the rule and `docs/reference/sync-timedb-state-machine.md`; INV-NEG / INV-COPY change protocol, exit table, `--write-doc` + drift guard. The rule's required-reading marker makes the edit gate require that doc loaded like a rule.
- `sync-timedb-no-timers.md` - no internal wall soft-kills; progress kinds + idle kill/yield.
- `update-metrics-batch-resilience.md` - update_metrics uses bounded titled 3.14t threads only; parent persistence, DB statement-timeout boundaries, partial stall recovery, lazy Future release, and no process-pool/SIGALRM fallback.
- `sync-timedb-anti-log-spam.md` - hot wait/poll/retry/defer INFO must rate-limit with `suppressed_n=` (process-local limiter); never bare `log_print` in those loops.
- `startup-migration-bounded-work.md` - `django_startup` migrate must stay bounded (no unbounded hypertable work); production never runs `makemigrations`.
- `migration-fail-closed-gates.md` - a migration that cannot do its work yet raises (stays unapplied, retries); never NOTICE-and-skip, which Django records as applied (hpcperfstats03 `0032`/`0040`); lock contention uses bounded retry then raise.
- `dockerignore-test-artifacts-sync.md` - `.dockerignore` must exclude test-only paths; keep `test_dockerignore_test_artifacts.py` in sync when test layout changes.
- `frontend-prod-test-build-boundary.md` - `build` vs `build:prod`, `tsconfig.app`/`test`, `frontend/test/` tree, production static export exclusions.
- `frontend-static-prod-serve-only.md` - nginx may only serve web-required static assets; strip/deny config/test leftovers (`nginx-csp-*.inc`, etc.) before nginx online. Brotli/Gzip sidecars come from Python `compress_static_sidecars` after collectstatic/heal, not from `copy-next-export`.
- `no-cdn-in-production.md` - no third-party asset CDNs in production (self-host/vendor; jsDelivr only in tests).
- `docs-structure-and-style.md` - Diataxis docs tree: placement table (tutorials / how-to operate+develop / reference / explanation; records in `docs/history/`, `docs/measurements/`, `docs/plans/`), the index is `docs/index.md` (never `docs/README.md`, which the rules' `paths:` treat as the install README), quadrant templates and P/V/S standards in `docs/reference/documentation-style.md`, edit the generator not the output, one home per fact, and every pin moves with a doc in the same commit; rule `paths:` cover every new directory before any doc moves; monitor docs follow `monitor/monitor-docs-structure-and-style.md`.
- `docs-current-state-only.md` - every evergreen page (`README.md`, `docs/index.md`, `docs/{tutorials,how-to,reference,explanation}/**`, `monitor/docs/{how-to,explanation,reference}/**`, and the core docs at their current paths) describes current code only (no changelog/history tables, no "previously"/"no longer", no old defaults); ASCII plus degree, micro and accented proper names; records exempt, release notes exempt only from current-state wording; paste-safe bash fences; drift guard `hpcperfstats/tests/test_core_docs_drift_guard.py`. Per-doc content triggers: `readme-installation-sync.md`, `researcher-job-detail-doc-sync.md`, `deploy-concurrency-doc-sync.md`, `design-document-sync.md`, `testing-doc-sync.md`.
- `python-docstring-and-typing-contract.md` - Google-style Args/Returns + signature hints for every in-scope Python `def`; hard inventory gate via `scripts/python_def_inventory.py` / `docs/python_def_inventory.json`.
- `surgical-bug-fix-mandate.md` - bug-fix / ticket / error-refactor patches are zero-expansion repairs of the root-cause block (compress that block; do not append nested conditionals; no unrelated adjacent cleanup; no new helpers unless 3+ copies or the user asks); RCA + compression metrics in chat (or PLAN_TEMPLATE metric block) before the first product-code edit; not always-on (it loads by `paths:` and on bug prompts).
- `refactor-dedup-priorities.md` - less code first, no golf; bug-fix Boy Scout compresses the failing block only.
- `no-dead-code-or-stale-comments.md` - patterns the 2026-11 repo-wide cleanup removed (back-compat dead defs, pass-through aliases, redundant branches, value-copying / stale / planning-ID comments, rulers, non-ASCII comment glyphs, `python_def_inventory.json` drift) with Don't / Do / example rows; monitor C counterpart `monitor/monitor-no-dead-code-or-stale-comments.md`.
- `no-production-env-for-ini-config.md` - production must not require `.env` / shell env flags for site config in INI or settings (e.g. TLS `proxy_ssl_source` mount).
- `syslog-cluster-ingest.md` - cluster syslog under `data_dir/logs/`; not supervisord programs; manual root enable + render.
- `python-image-interpreter-contract.md` - GIL `/opt/python3.14` (`/usr/local`) for web; baked `/opt/python3.14t` for `listend`/`sync_timedb`/`update_metrics`; jemalloc both ways; no INI ABI switch.
- `shared-node-affinity-consumer-contract.md` - `%jobs` / `%affinity` side tables and `dev=j:<jid>` stamp; no `host_data` UNIQUE migration.
- `codon-python-parity-contract.md` - Codon canonical for sync_timedb/listend parse and update_metrics reductions; same-task CPython/NumPy twin parity, `PARITY_FEATURES` registry + drift guards (`test_codon_parity_registry.py`).
- `unlazy-scope-lifecycle.md` - only live unlazy scopes stay under `.unlazy/`; at scope close retire (unmet gates, plan-linked evidence, resume notes) to `<workspace_root>/.unlazy-retired/<scope>/` with a `README.md` row, or delete (closed, unreferenced, debris); `.claude/scripts/unlazy_scopes.mjs` suggests the action.
- `host-data-real-values-only.md` - ingest (sync_timedb, listend) writes only real readings to `host_data` (value, delta, rate, sentinel code); fills, scaling and rotated-channel handling happen in update_metrics.
- `codon-sync-timedb-parse-contract.md` - Codon-NumPy parse+collapse hot path, 3.14t pyext, A/B >= 1.25x vs Incremental, fail-closed CPython bridge.

## Notable monitor contracts

See the filename in `.claude/rules/monitor/`:

- `shared-node-affinity-monitor-contract.md` - compile-time multi-jid `%jobs`/`%affinity`; full-resource unmarked fast path; no `scontrol`/`nvidia-smi`/`sched_setaffinity`
- `monitor-static-build-verification.md` / `monitor-dual-verify-cross-and-static.md` - canonical static bundle; foreign cross only for portable / multi-arch diffs (skip ARM for x86-only direct perf; skip x86 for `arm` CPU-backend-only)
- `monitor-valgrind-cpp-linter-gate.md` - plan-close Valgrind Memcheck + full-tree clang-format/clang-tidy (scripts only; no git hooks)
- `tacc-lmod-build-environment.md` - on TACC SSH hosts: Lmod `module avail`/`module load`, fix agent MODULEPATH, Stampede3 build practices
- `monitor-build-clean-workspace.md` - pre-compile clean workspace in `prepare_rpmbuild_dirs.sh`, `build_static_bundle.sh`, `cross_compile_test.sh`
- `monitor-workspace-contract.md` - scope and listend consumer contract
- `monitor-consumer-side-plan.md` - secondary consumer plan when emit changes need ingest work
- `monitor-shm-validation-probe-parity.md` - collector `dev` enumeration must match `host_live_probes.py`
- `monitor-raw-data-format-docs.md` - any change to what the daemon prints updates `docs/RAW_DATA_FORMAT.md`, the `python/hpcperfstats_raw` reader, `docs/metric_descriptions.tsv` and the generated `docs/METRICS_REFERENCE.md` in the same change; `make check` (`tests/test_raw_data_reader.sh`) fails on drift
- `monitor-beegfs-procfs.md` - BeeGFS client detect + I/O bytes from the client's storage TCP counters (no server query); capacity via `statvfs`
- `monitor-security-hardening.md` - privileged dump/shm/`dlopen`/exec/conf hardening
- `monitor-systemd-service-contract.md` - root-daemon sandbox invariants, required device access, and unit/package/test coupling
- `monitor-memory-bounds.md` - RAM window of about two send intervals with the backlog in the disk spool, no uncapped inserts, vendor-engine failures back off instead of re-initializing per sample, no per-pid paths in long-lived lists, `st_end` for every `st_begin` resource, the unit memory cap, and `run_memory_soak.sh` behind every memory claim
- `monitor-runtime-path-coherence.md` - default path synchronization across CLI, startup permissions, systemd, RPM, docs, and tests
- `monitor-roofline-peak-detect.md` - `host_roofline_peak` NVML/smi/DRM/EDAC gaps + allowlisted GB200/Grace identity
- `monitor-xpum-integration.md` - Intel PVC / XPU Manager (`intel_gpu`, vendored headers, libxpum dlopen)
- `monitor-arm-direct-perf.md` - Grace / aarch64 `host_cpu_hw` and `arm_aarch64_imc` by direct perf (3.1+, no PMU library) and the shared `perf_util` helper: enabled/running scaling, never pinned, sysfs names then MIDR table, D1 keys, W=48 modulo emit, `cpu_counter_mode` `reduced` / `full` on Grace too (sets that do not fit are self-rotated in perf groups; no key `DISABLED`)
- `monitor-x86-direct-perf.md` - Intel / AMD `host_cpu_hw`, IMC / HBM / DF uncore and RAPL by direct perf (3.1 Phases 2+3, no PMU library, no MSR): verified event rows per `cpu_counter_mode` (`reduced` / `full`, archived banner `fit` = `reduced`; sets that do not fit are self-rotated in perf groups with `ROTATED_OUT` on rotated-out collects, no key `DISABLED`, contended FLOP keys `PMU_CONTENDED` in `reduced`), weighted `fp_ops_retired` on Intel and AMD, sentinels, D6 sharing keys and the watchdog-aware begin verdict on x86, all-socket uncore sums, RAPL running totals
- `monitor-debug-vs-symbols.md` - `--enable-debug` vs `-g`; release quiet logging (startup + hourly + first-fail RMQ)
- `plan-creation-contract.md` / `plan-template-enforcement.md` - plan authoring; template at `HPCPerfStats/docs/plans/PLAN_TEMPLATE.md` (bug plans: RCA + Target File + Fix compression sequence + Minimally Invasive Fix + Compression metric block)
- `surgical-bug-fix-mandate.md` - bug-fix / ticket / error-refactor patches are zero-expansion repairs of the root-cause block (compress that block; do not append nested conditionals; no unrelated adjacent cleanup; no new helpers unless 3+ copies or the user asks); RCA + compression metrics in chat (or PLAN_TEMPLATE metric block) before the first product-code edit; not always-on (it loads by `paths:` and on bug prompts)
- `refactor-dedup-priorities.md` - less code first, simplicity, branch reduction; bug-fix Boy Scout compresses only the failing ~30-line block
- `monitor-docs-structure-and-style.md` - monitor docs live in `monitor/docs/{how-to,explanation,reference}/` (Diataxis), start from the quadrant templates in `HPCPerfStats/docs/reference/documentation-style.md`, and a move updates `EXTRA_DIST`, doc-executing tests, rule `paths:` and inbound links in the same commit; for monitor paths it governs over the container `docs-structure-and-style.md`
- `monitor-no-dead-code-or-stale-comments.md` - C patterns the 2026-11 cleanup removed (dead statics/macros, wrapper and alias macros, unused includes/params, write-only state, duplicate conditions, stale / value-copying / planning-ID comments, non-ASCII comment glyphs) plus what to keep (contract-grepped text, KEYS, vendored headers)
