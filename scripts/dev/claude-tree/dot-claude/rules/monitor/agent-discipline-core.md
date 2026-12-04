---
paths:
  - ".claude/rules/monitor/**/*.md"
  - "monitor/**"
---
# Agent Discipline Core (monitor workspace)

MASTER — non-negotiable discipline + task router; Read triggered domain rules before editing (do not skip)

**Why this file exists:** The monitor workspace has **30+** domain rules. Loading all of them every turn causes **attention collapse**—agents skip steps you marked important. This file is the **always-on control plane**. Domain rules are **binding when triggered**; you must **Read** them (tool), not guess.

**Cursor Settings User Rules count equally** with workspace rules. If they conflict on close discipline, follow the **stricter** requirement.

## Always-on companions (read every session)

| Rule | Law |
|------|-----|
| **`plan-completion-gate.mdc`** | No "done" without **Final code review (senior engineer pass)** + **Post-implementation review** (all non-trivial code changes) |
| **`every-error-regression-test.mdc`** | Every fix for a failure needs a regression test before close |
| **`monitor-workspace-contract.mdc`** | Monitor-only edits under `HPCPerfStats/monitor/`; consumer contract via `listend.py` |
| **`python-venv-enforcement.mdc`** | Single `<workspace_root>/.venv/bin/python`; edit rules in `HPCPerfStats/monitor/cursor-rules/` |
| **`workspace-single-cursor-directory.mdc`** | Exactly one `<workspace_root>/.cursor/`; never `HPCPerfStats/.cursor/` or other nested `.cursor/` |
| **`out-of-monitor-hpcperfstats-rules.mdc`** | When user authorizes non-monitor edits, load `hpcperfstats/cursor-rules/` for that work |

## Pre-close checklist (verify before final message)

Answer **YES** or **N/A (one-line reason)** for each row. If any row is **NO**, keep working.

| # | Check |
|---|--------|
| 1 | **Senior code review** section written (`## Final code review (senior engineer pass)`) |
| 2 | **Post-implementation review** written (Why it works, ≥3 edge cases, convention check) |
| 3 | **Regression test** added/updated for every failure/bug fixed (`every-error-regression-test.mdc`) |
| 4 | **Relevant tests executed** (`make check`, static bundle, cross-compile when applicable); pass/fail reported; log under `test_runs/` if run |
| 5 | **Triggered domain rules** below were **Read** (Read tool on the `.mdc` path) before editing — list them under **`## Agent rule dispatch`** at close; hook verifies Read calls for listed domain rules |
| 6 | **Dual verify** on **required CPU families** when substantive monitor C changed (`monitor-dual-verify-cross-and-static.mdc` §3 — skip ARM for **x86-only** direct perf core / uncore / RAPL / CPUID; skip x86 for `arm` CPU-backend-only (Grace direct perf); shared `perf_util` and both-arch bundle scripts need **both** families; foreign cross for portable / DCGM-NVML GPU) |
| 7 | **Valgrind + cpp-linter** run when plan implementation touched monitor C/tests/scripts (`monitor-valgrind-cpp-linter-gate.mdc`: `run_valgrind_check.sh` + `run_cpp_linter.sh`; log under `test_runs/`) |
| 8 | **Plan YAML** todos synced if implementing a plan (`plan-completion-gate.mdc`) |
| 9 | **New/re-triggered domain rules** dual-registered in **both** this file (task router) and `cursor-hooks/hook_task_router.py` (`MONITOR_ROUTER_ENTRIES`), then **`cp HPCPerfStats/cursor-hooks/hooks.json .cursor/hooks.json`** — verify in **Final code review** when the diff touches `cursor-rules/*.mdc` |
| 10 | **Code cleanup pass** — after tests pass and before the senior review, the **`awesome-code-cleanup`** skill ran over this change's diff (touched hunks only, behavior-preserving, bug fixes stay in the root-cause block), tests re-run, and a `Code cleanup pass:` line is in **Final code review** (`plan-completion-gate.mdc` close-sequence step 1) |

User may reply **`Close gate incomplete`** — redo the full close sequence without argument.

## Task router — MUST Read before editing

Use the **Read** tool on the listed `HPCPerfStats/monitor/cursor-rules/<file>.mdc` when your diff touches the trigger paths. **Triggered rules are not optional** because they are not `alwaysApply`.

### Monitor C source and collectors

| Trigger paths | Read these rules |
|---------------|------------------|
| `HPCPerfStats/monitor/src/**` | `monitor-c-conventions.mdc`, `monitor-jitter-and-fidelity-priority.mdc`, `monitor-c-refactor-standards.mdc`, `monitor-valgrind-cpp-linter-gate.mdc` |
| `HPCPerfStats/monitor/src/**`, `tests/**`, `measurement/**`, `scripts/**/*.py` | `monitor-no-dead-code-or-stale-comments.mdc` (no dead statics/macros, wrapper or alias macros, unused includes/params, duplicate conditions, stale / value-copying / planning-ID comments, non-ASCII comment glyphs) |
| `HPCPerfStats/monitor/src/x86_core_perf*`, `x86_uncore_perf*`, `x86_rapl*`, `rapl_powercap*`, `intel_rapl.c`, `amd64_rapl.c`, `intel_*_imc*`, `amd_cpuid_match*`, `amd_processor*`, `amd_x86_uncore_df*`, `cpu_counter_metrics.c` / `.h`, `cpu_counter_metrics_x86_publish*`, `cpuid.*`, `intel_cpuid_match*`, `stats_registry.c`, `configure.ac` (x86 direct perf: core / uncore / RAPL, no PMU library, no MSR) | `monitor-x86-direct-perf.mdc` |
| `HPCPerfStats/monitor/src/*ib*.c`, `opa.c` / `opa_sysfs.*`, IB sysfs parsers | `monitor-ib-sysfs-parsing.mdc` |
| `HPCPerfStats/monitor/src/*dcgm*`, `*gpu*` (incl. `nvidia_gpu_nvml*`), `third_party/nvidia-nvml/**` | `monitor-dcgm-integration.mdc` |
| `HPCPerfStats/monitor/src/perf_util*`, `arm_core_perf*`, `arm_imc*`, `cpu_counter_metrics.c`, `cpu_counter_metrics_arm_*` (Grace direct perf and the shared perf helper: scaled reads, D1 keys / widths, SCF re-scan) | `monitor-arm-direct-perf.mdc` |
| `HPCPerfStats/monitor/src/arm_power_*` (`host_power_socket`, hwmon power meters) | `monitor-dcgm-integration.mdc`, `monitor-schema-keys-headers.mdc`, `monitor-emitted-variable-naming.mdc` |
| `HPCPerfStats/monitor/src/*intel_gpu*`, `*xpum*`, `third_party/intel-xpum/**` | `monitor-xpum-integration.mdc` |
| `HPCPerfStats/monitor/src/**` (any collector read or failure branch), `scripts/check_sentinel_error_paths.*`, `scripts/lib/sentinel_*.py`, sentinel catalog / setter / fault-matrix tests | `monitor-value-sentinel-contract.mdc` |
| DEBUG shm mirror paths | `monitor-debug-shm.mdc` |
| Release vs DEBUG logging (`monitor.c`, `monitor_daemon*`, `monitor_options.c`, `monitor_log*`, `monitor_release_log*`, `stats_buffer_rmq.c`, `ib_mad.c`, `opa.c`, `opa_mad_*`, `nvidia_gpu.c`, `roofline_hw_peak.c`, `configure.ac`, `*.am`) | `monitor-debug-vs-symbols.mdc` |
| Shm message correctness scripts, slug goldens | `monitor-shm-message-correctness.mdc` |
| Collector device enumeration (`net.c`, `mem.c`, `x86_uncore_perf.c`, ...) or `host_live_probes.py` | `monitor-shm-validation-probe-parity.mdc` |
| `HPCPerfStats/monitor/src/beegfs*`, `tests/test_beegfs*`, `tests/fixtures/beegfs/**` | `monitor-beegfs-procfs.mdc` |
| `HPCPerfStats/monitor/src/roofline_hw_peak*`, `tests/test_roofline*` | `monitor-roofline-peak-detect.mdc` |
| `secure_path.*`, `dyn_lib_path.*`, `fileio.h`, `daemonize.c`, `monitor_daemon.c` (dump list), `stats_buffer_debug_shm.*`, `*_dyn.c` (env dlopen), `beegfs*`, `intel_gpu_xpumcli.c`, `hwdetect.c`, `roofline_hw_peak*`, `hpcperfstats.spec` (conf mode), `scripts/check_unsafe_c_patterns*` | `monitor-security-hardening.mdc` |
| `hpcperfstats.service`, `hpcperfstats.spec`, `tests/test_hpcperfstats_service*.sh`, `tests/test_service_unit_lshw.sh`, `tests/test_service_unit_contract.sh` | `monitor-systemd-service-contract.mdc` |
| `HPCPerfStats/monitor/src/stats_buffer*.c`, `stats_spool.*`, `monitor_daemon.c`, `*dcgm*`, `job_proc_discover.c`, `path_open_fail_once.*` (RAM window, disk spool, engine backoff, per-pid lists, `st_end`, unit memory cap) | `monitor-memory-bounds.mdc` |
| `monitor_cli.c`, `monitor_options.c`, `hpcperfstats.service`, `hpcperfstats.spec`, `tests/test_monitor_cli.c`, `tests/test_hpcperfstats_service*.sh` | `monitor-runtime-path-coherence.mdc` |
| `job_proc_discover.*`, `job_gpu_assign.*`, `job_sched_affinity.*`, `job_shared_emit.*`, `job_emit_filter.*`, `job_cgroup_mem.*`, `host_mem_job.*`, shared-node paths in `monitor_daemon.c` / `monitor.c`, `tests/test_job_*`, `tests/test_host_mem_job*` | `shared-node-affinity-monitor-contract.mdc` |

### Emit contract, RabbitMQ, schema

| Trigger paths | Read these rules |
|---------------|------------------|
| `HPCPerfStats/monitor/src/stats*.c`, `rabbitmq*.c`, `KEYS*.h`, schema emit | `monitor-workspace-contract.mdc`, `monitor-collect-tier-gating.mdc`, `monitor-schema-keys-headers.mdc`, `monitor-rabbitmq-integration-required.mdc`, `monitor-emitted-variable-naming.mdc` |
| Breaking output / rename / tier markers | `monitor-consumer-schema-migration.mdc`, `monitor-consumer-side-plan.mdc` |
| Anything that changes what the daemon prints: `src/stats_text_format.*`, `stats_buffer.c`, `stats_buffer_rows.*`, `stats_sentinel.h`, `schema*`, `collect_tier.c`, `monitor_daemon.c`, `job_shared_emit.c`, `job_emit_filter.c`, `src/*.h` (KEYS), any collector key/device change; `docs/RAW_DATA_FORMAT.md`, `docs/METRICS_REFERENCE.md`, `docs/metric_descriptions.tsv`, `python/**`, `scripts/gen_metrics_reference.py`, `scripts/lib/keys_catalog.py`, `tests/test_raw_data_reader.sh` | `monitor-raw-data-format-docs.mdc` |

### Build, configure, packaging, scripts

| Trigger paths | Read these rules |
|---------------|------------------|
| `HPCPerfStats/monitor/configure.ac`, `Makefile.am`, `src/Makefile.am` | `configure-autoconf-awk-m4.mdc`, `monitor-c-conventions.mdc` |
| `HPCPerfStats/monitor/scripts/**`, `hpcperfstats.spec` | `monitor-static-build-verification.mdc`, `monitor-static-bundle-feature-matrix.mdc`, `monitor-dual-verify-cross-and-static.mdc`, `monitor-post-verify-distclean.mdc`, `monitor-build-clean-workspace.mdc`, `monitor-version-and-packaging.mdc`, `monitor-local-build-deps.mdc`, `tacc-lmod-build-environment.mdc`, `monitor-valgrind-cpp-linter-gate.mdc` |
| `HPCPerfStats/monitor/measurement/**`, `scripts/prepare_rpmbuild_dirs.sh`, `scripts/lib/measure_overhead.sh` (overhead profile) | `monitor-overhead-measurement.mdc` |
| `HPCPerfStats/monitor/measurement/**`, `HPCPerfStats/docs/measurements/**` (committed measurement records: profiles, checks, campaign summaries) | `monitor-measurement-records.mdc` |
| `HPCPerfStats/monitor/**` (substantive C/build change) | `global-testing-discipline.mdc` |
| Shell / build on TACC HPC (`*.tacc.utexas.edu`, `$TACC_SYSTEM`) | `tacc-lmod-build-environment.mdc` — fix MODULEPATH, `module avail` / `module load` before assuming missing OS tools |

### Tests and bugfixes

| Trigger paths | Read these rules |
|---------------|------------------|
| `HPCPerfStats/monitor/tests/**` | `monitor-c-testing-standards.mdc`, `monitor-c-new-function-unittests.mdc`, `global-testing-discipline.mdc`, `monitor-valgrind-cpp-linter-gate.mdc` |
| Traceback / runtime error / test failure fix | `traceback-fix-discipline.mdc`, `logic-change-checklist.mdc`, `every-error-regression-test.mdc`, `surgical-bug-fix-mandate.mdc`, `refactor-dedup-priorities.mdc` |
| `HPCPerfStats/monitor/src/**`, `HPCPerfStats/monitor/tests/**` (bug-fix / ticket / error-refactor patches) | `surgical-bug-fix-mandate.mdc`, `refactor-dedup-priorities.mdc` |

### Docs and README

| Trigger paths | Read these rules |
|---------------|------------------|
| `HPCPerfStats/monitor/README.md`, `tests/README.md`, `docs/{how-to,explanation,reference}/**` (legacy-formats holds migration tables) | `monitor-readme-maintenance.mdc` |
| `HPCPerfStats/monitor/README.md`, `docs/**/*.md` (incl. `docs/how-to/**`, `docs/explanation/**`, `docs/reference/**`), `tests/**/README.md`, `measurement/**/*.md` | `monitor-docs-structure-and-style.mdc` (placement, templates, `EXTRA_DIST` + `make check` on moves); evergreen quadrant pages also follow `HPCPerfStats/hpcperfstats/cursor-rules/docs-current-state-only.mdc` |

### Cursor rules (domain rule authoring)

| Trigger paths | Read these rules |
|---------------|------------------|
| `HPCPerfStats/monitor/cursor-rules/*.mdc`, `.cursor/rules/**` | `agent-discipline-core.mdc`, `implementation-review-workflow.mdc`, `implementation-workflow-discipline.mdc`, `plan-template-enforcement.mdc`, `cursor-rules-maker.mdc`, `monitor-cursor-rules-sync.mdc` |
| `.cursor/**`, `HPCPerfStats/.cursor/**`, `cursor-hooks/**` | `monitor-cursor-rules-sync.mdc`, `workspace-single-cursor-directory.mdc` |
| `cursor-hooks/**`, `test_cursor_hooks.py` | `global-testing-discipline.mdc` |

### Plans (only when authoring or implementing a plan)

| Trigger | Read |
|---------|------|
| User asks for a plan / Cursor Plan / `docs/plans/` / `.cursor/plans/` | `plan-creation-contract.mdc`, `plan-live-disk-sync.mdc`, `plan-template-enforcement.mdc`, `HPCPerfStats/docs/plans/PLAN_TEMPLATE.md` — live plans at **`<workspace_root>/.cursor/plans/*.plan.md`**; plan close requires **`code-cleanup`** (awesome-code-cleanup skill on the diff) before **`post-implementation-review`** |
| Pre-code planning | `implementation-review-workflow.mdc` |

### Authorized non-monitor edits

| Trigger paths | Read these rules |
|---------------|------------------|
| `HPCPerfStats/hpcperfstats/**` (when user authorized) | `out-of-monitor-hpcperfstats-rules.mdc` — then Read rules from `hpcperfstats/cursor-rules/` per that file's router |

**Hooks (same close discipline as implementation):** `CreatePlan` counts as closeable work. **`stop`** enforces chat close headings plus `PLAN_TEMPLATE.md` sections inside the plan body, **live plan disk write** to `.cursor/plans/*.plan.md` (`plan-live-disk-sync.mdc`), and **Read before `CreatePlan`** for `plan-creation-contract.mdc`, `plan-live-disk-sync.mdc`, `PLAN_TEMPLATE.md`, and domain rules referenced in the plan. **`postToolUse`** warns mid-turn when those reads are missing.

## Implementation habits (short)

- **Test-first** for behavior changes: `test-first-discipline.mdc`, `monitor-c-testing-standards.mdc`
- **Canonical verify** for monitor C: `build_static_bundle.sh` + `make check` on arches that compile the change; `cross_compile_test.sh` only for portable / multi-arch diffs per **`monitor-dual-verify-cross-and-static.mdc`** (shared `perf_util` and both-arch bundle scripts need **x86 and aarch64**; skip ARM only for x86-only direct perf core / uncore / RAPL / CPUID); on plan close also **`run_valgrind_check.sh`** + **`run_cpp_linter.sh`** per **`monitor-valgrind-cpp-linter-gate.mdc`**
- **Surgical bug-fixes:** zero-expansion repair of the root-cause block (compress, do not append nested conditionals; no unrelated adjacent cleanup) — Read `surgical-bug-fix-mandate.mdc` and `refactor-dedup-priorities.mdc` before the first product-code patch
- **Code cleanup pass** on every non-trivial change — run the `awesome-code-cleanup` skill over the diff before the senior review (pre-close checklist #10, `plan-completion-gate.mdc` close-sequence step 1)
- **Consumer contract** — read `listend.py` before changing emit shape; attach **Consumer follow-up plan** when needed (`monitor-consumer-side-plan.mdc`)
- **Scope** — default monitor-only; explicit user override required for `hpcperfstats/` edits

## Creating or changing domain rules (mandatory)

When you **add** a new `HPCPerfStats/monitor/cursor-rules/*.mdc` or materially change triggers for an existing rule:

1. Default **`alwaysApply: false`** — do not add new always-on rules without removing another (see `RULES_README.md`).
2. Add **`globs:`** when trigger paths are stable file patterns.
3. Add an **Activation** note at the top (see existing demoted rules).
4. **Dual registration (same task, non-optional)** — every new or re-triggered domain rule must appear in **both**:
   - **this file** — task router table above (`Trigger paths` → `Read these rules`);
   - **`cursor-hooks/hook_task_router.py`** — matching `MONITOR_ROUTER_ENTRIES` path patterns (close-gate auto-detect + Read-before-edit hooks).
   A rule missing from either file is **orphaned**; hooks will not dispatch it correctly.
5. **Workspace hooks.json copy (same task, non-optional)** — after dual registration (and after any edit to `HPCPerfStats/cursor-hooks/hooks.json`), copy the checked-in config into the workspace so Cursor loads it (Cursor refuses a symlinked project `hooks.json`):

   ```bash
   cp HPCPerfStats/cursor-hooks/hooks.json .cursor/hooks.json
   ```

   Run from the Cursor **workspace root**. Do **not** `ln -sf` `.cursor/hooks.json`.
6. Update **`RULES_README.md`** when policy changes (always-on count, hook behavior, router conventions).
7. Add a one-line cross-link in **`implementation-workflow-discipline.mdc`** Related rules table when agents should consult the rule during implement/verify.

The Cursor hook `check-new-rule-router.py` injects a reminder if a new `.mdc` is written without a reference in this file; keep **`hook_task_router.py`** in sync manually (see step 4), then **`cp`** `hooks.json` (step 5).

## Full rule catalog

All `*.mdc` files live in `HPCPerfStats/monitor/cursor-rules/` (symlinked from `.cursor/rules/`). Index by filename; use the router above to know **when** to Read them.

## Overlap

- **`plan-completion-gate.mdc`** — close sequence detail
- **`plan-template-enforcement.mdc`** — plan-only reminder (not always-on)
- **`implementation-workflow-discipline.mdc`** — short pointer table; detail here and in **`implementation-review-workflow.mdc`**
- Demoted rules remain **mandatory when triggered**; demotion is not deprioritization
