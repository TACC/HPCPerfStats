---
paths:
  - ".claude/rules/monitor/**/*.md"
  - "monitor/**"
---
# Agent Discipline Core (monitor workspace)

MASTER - non-negotiable discipline + task router; Read triggered domain rules before editing (do not skip)

Why this file exists: The monitor workspace has 30+ domain rules. Loading all of them every turn causes attention collapse-agents skip steps you marked important. This file is the monitor control plane (it loads on monitor work). Domain rules are binding when triggered; you must Read them (tool), not guess.

User-level `~/.claude/CLAUDE.md` and `~/.claude/rules/` count equally with project rules. If they conflict, follow the stricter requirement.

## Always-on companions (read every session)

| Rule | Law |
| --- | --- |
| `plan-completion-gate.md` | No "done" without Final code review (senior engineer pass) + Post-implementation review (all non-trivial code changes) |
| `every-error-regression-test.md` | Every fix for a failure needs a regression test before close |
| `monitor-workspace-contract.md` | Monitor-only edits under `HPCPerfStats/monitor/`; consumer contract via `listend.py` |
| `python-venv-enforcement.md` | Single `<workspace_root>/.venv/bin/python`; edit rules in `.claude/rules/monitor/` |
| `claude-config-layout.md` | Exactly one `.claude/`, at the checkout root; no workspace-root `.claude/` or `CLAUDE.md`, and no other nested `.claude/` |
| `../shared/*.md` (agent conduct, engineering laws, operator shell blocks, no silent utility removal) | General laws for both stacks; the `monitor` agent Reads them first (edit gate) |
| `monitor-workspace-contract.md` -> *One agent per stack* | Monitor work runs in the `monitor` agent (`.claude/agents/monitor.md`) under these rules only; authorized non-monitor edits go to a container agent, and the monitor agent never loads container rules |

## Pre-close checklist (verify before final message)

Answer YES or N/A (one-line reason) for each row. If any row is NO, keep working.

| # | Check |
| --- | --- |
| 1 | Senior code review section written (`## Final code review (senior engineer pass)`) |
| 2 | Post-implementation review written (Why it works, >=3 edge cases, convention check) |
| 3 | Regression test added/updated for every failure/bug fixed (`every-error-regression-test.md`) |
| 4 | Relevant tests executed (`make check`, static bundle, cross-compile when applicable); pass/fail reported; log under `test_runs/` if run |
| 5 | Triggered domain rules below were loaded before editing (auto-loaded, or Read with the Read tool on the `.claude/rules/monitor/<name>.md` path) - list them under `## Agent rule dispatch` at close; the hook verifies that each listed domain rule was loaded |
| 6 | Dual verify on required CPU families when substantive monitor C changed (`monitor-dual-verify-cross-and-static.md` §3 - skip ARM for x86-only direct perf core / uncore / RAPL / CPUID; skip x86 for `arm` CPU-backend-only (Grace direct perf); shared `perf_util` and both-arch bundle scripts need both families; foreign cross for portable / DCGM-NVML GPU) |
| 7 | Valgrind + cpp-linter run when plan implementation touched monitor C/tests/scripts (`monitor-valgrind-cpp-linter-gate.md`: `run_valgrind_check.sh` + `run_cpp_linter.sh`; log under `test_runs/`) |
| 8 | Plan YAML todos synced if implementing a plan (`plan-completion-gate.md`) |
| 9 | New/re-triggered domain rules: a rule is a file with `paths:`; tests prove it loads (`claude-config-layout.md`) - verify in Final code review when the diff touches `.claude/rules/monitor/*.md` |
| 10 | Code cleanup pass - after tests pass and before the senior review, the `awesome-code-cleanup` skill ran over this change's diff (touched hunks only, behavior-preserving, bug fixes stay in the root-cause block), tests re-run, and a `Code cleanup pass:` line is in Final code review (`plan-completion-gate.md` close-sequence step 1) |
| 11 | No silent utility removal - nothing was turned off, bypassed, downgraded to a fallback, made mutually exclusive or deleted as a fix without the user's answer; `Utility removed: none` (or the approved item) is in Final code review (`../shared/no-silent-utility-removal.md`) |

User may reply `Close gate incomplete` - redo the full close sequence without argument.

## Task router - MUST Read before editing

When your diff touches the trigger paths, make sure each listed `.claude/rules/monitor/<file>.md` is loaded (Read it with the Read tool when it was not loaded automatically). Triggered rules are not optional because they are not always-on.

### Monitor C source and collectors

| Trigger paths | Read these rules |
| --- | --- |
| `HPCPerfStats/monitor/src/**` | `monitor-c-conventions.md`, `monitor-jitter-and-fidelity-priority.md`, `monitor-c-refactor-standards.md`, `monitor-valgrind-cpp-linter-gate.md` |
| `HPCPerfStats/monitor/src/**`, `tests/**`, `measurement/**`, `scripts/**/*.py` | `monitor-no-dead-code-or-stale-comments.md` (no dead statics/macros, wrapper or alias macros, unused includes/params, duplicate conditions, stale / value-copying / planning-ID comments, non-ASCII comment glyphs) |
| `HPCPerfStats/monitor/src/x86_core_perf*`, `x86_uncore_perf*`, `x86_rapl*`, `rapl_powercap*`, `intel_rapl.c`, `amd64_rapl.c`, `intel_*_imc*`, `amd_cpuid_match*`, `amd_processor*`, `amd_x86_uncore_df*`, `cpu_counter_metrics.c` / `.h`, `cpu_counter_metrics_x86_publish*`, `cpuid.*`, `intel_cpuid_match*`, `stats_registry.c`, `configure.ac` (x86 direct perf: core / uncore / RAPL, no PMU library, no MSR) | `monitor-x86-direct-perf.md` |
| `HPCPerfStats/monitor/src/*ib*.c`, `opa.c` / `opa_sysfs.*`, IB sysfs parsers | `monitor-ib-sysfs-parsing.md` |
| `HPCPerfStats/monitor/src/*dcgm*`, `*gpu*` (incl. `nvidia_gpu_nvml*`), `third_party/nvidia-nvml/**` | `monitor-dcgm-integration.md` |
| `HPCPerfStats/monitor/src/perf_util*`, `arm_core_perf*`, `arm_imc*`, `cpu_counter_metrics.c`, `cpu_counter_metrics_arm_*` (Grace direct perf and the shared perf helper: scaled reads, D1 keys / widths, SCF re-scan) | `monitor-arm-direct-perf.md` |
| `HPCPerfStats/monitor/src/arm_power_*` (`host_power_socket`, hwmon power meters) | `monitor-dcgm-integration.md`, `monitor-schema-keys-headers.md`, `monitor-emitted-variable-naming.md` |
| `HPCPerfStats/monitor/src/*intel_gpu*`, `*xpum*`, `third_party/intel-xpum/**` | `monitor-xpum-integration.md` |
| `HPCPerfStats/monitor/src/**` (any collector read or failure branch), `scripts/check_sentinel_error_paths.*`, `scripts/lib/sentinel_*.py`, sentinel catalog / setter / fault-matrix tests | `monitor-value-sentinel-contract.md` |
| DEBUG shm mirror paths | `monitor-debug-shm.md` |
| Release vs DEBUG logging (`monitor.c`, `monitor_daemon*`, `monitor_options.c`, `monitor_log*`, `monitor_release_log*`, `stats_buffer_rmq.c`, `ib_mad.c`, `opa.c`, `opa_mad_*`, `nvidia_gpu.c`, `roofline_hw_peak.c`, `configure.ac`, `*.am`) | `monitor-debug-vs-symbols.md` |
| Shm message correctness scripts, slug goldens | `monitor-shm-message-correctness.md` |
| Collector device enumeration (`net.c`, `mem.c`, `x86_uncore_perf.c`, ...) or `host_live_probes.py` | `monitor-shm-validation-probe-parity.md` |
| `HPCPerfStats/monitor/src/beegfs*`, `tests/test_beegfs*`, `tests/fixtures/beegfs/**` | `monitor-beegfs-procfs.md` |
| `HPCPerfStats/monitor/src/roofline_hw_peak*`, `tests/test_roofline*` | `monitor-roofline-peak-detect.md` |
| `secure_path.*`, `dyn_lib_path.*`, `fileio.h`, `daemonize.c`, `monitor_daemon.c` (dump list), `stats_buffer_debug_shm.*`, `*_dyn.c` (env dlopen), `beegfs*`, `intel_gpu_xpumcli.c`, `hwdetect.c`, `roofline_hw_peak*`, `hpcperfstats.spec` (conf mode), `scripts/check_unsafe_c_patterns*` | `monitor-security-hardening.md` |
| `hpcperfstats.service`, `hpcperfstats.spec`, `tests/test_hpcperfstats_service*.sh`, `tests/test_service_unit_lshw.sh`, `tests/test_service_unit_contract.sh` | `monitor-systemd-service-contract.md` |
| `HPCPerfStats/monitor/src/stats_buffer*.c`, `stats_spool.*`, `monitor_daemon.c`, `*dcgm*`, `job_proc_discover.c`, `path_open_fail_once.*` (RAM window, disk spool, engine backoff, per-pid lists, `st_end`, unit memory cap) | `monitor-memory-bounds.md` |
| `monitor_cli.c`, `monitor_options.c`, `hpcperfstats.service`, `hpcperfstats.spec`, `tests/test_monitor_cli.c`, `tests/test_hpcperfstats_service*.sh` | `monitor-runtime-path-coherence.md` |
| `job_proc_discover.*`, `job_gpu_assign.*`, `job_sched_affinity.*`, `job_shared_emit.*`, `job_emit_filter.*`, `job_cgroup_mem.*`, `host_mem_job.*`, shared-node paths in `monitor_daemon.c` / `monitor.c`, `tests/test_job_*`, `tests/test_host_mem_job*` | `shared-node-affinity-monitor-contract.md` |

### Emit contract, RabbitMQ, schema

| Trigger paths | Read these rules |
| --- | --- |
| `HPCPerfStats/monitor/src/stats*.c`, `rabbitmq*.c`, `KEYS*.h`, schema emit | `monitor-workspace-contract.md`, `monitor-collect-tier-gating.md`, `monitor-schema-keys-headers.md`, `monitor-rabbitmq-integration-required.md`, `monitor-emitted-variable-naming.md` |
| Breaking output / rename / tier markers | `monitor-consumer-schema-migration.md`, `monitor-consumer-side-plan.md` |
| Anything that changes what the daemon prints: `src/stats_text_format.*`, `stats_buffer.c`, `stats_buffer_rows.*`, `stats_sentinel.h`, `schema*`, `collect_tier.c`, `monitor_daemon.c`, `job_shared_emit.c`, `job_emit_filter.c`, `src/*.h` (KEYS), any collector key/device change; `docs/RAW_DATA_FORMAT.md`, `docs/METRICS_REFERENCE.md`, `docs/metric_descriptions.tsv`, `python/**`, `scripts/gen_metrics_reference.py`, `scripts/lib/keys_catalog.py`, `tests/test_raw_data_reader.sh` | `monitor-raw-data-format-docs.md` |

### Build, configure, packaging, scripts

| Trigger paths | Read these rules |
| --- | --- |
| `HPCPerfStats/monitor/configure.ac`, `Makefile.am`, `src/Makefile.am` | `configure-autoconf-awk-m4.md`, `monitor-c-conventions.md` |
| `HPCPerfStats/monitor/scripts/**`, `hpcperfstats.spec` | `monitor-static-build-verification.md`, `monitor-static-bundle-feature-matrix.md`, `monitor-dual-verify-cross-and-static.md`, `monitor-post-verify-distclean.md`, `monitor-build-clean-workspace.md`, `monitor-version-and-packaging.md`, `monitor-local-build-deps.md`, `tacc-lmod-build-environment.md`, `monitor-valgrind-cpp-linter-gate.md` |
| `HPCPerfStats/monitor/measurement/**`, `scripts/prepare_rpmbuild_dirs.sh`, `scripts/lib/measure_overhead.sh` (overhead profile) | `monitor-overhead-measurement.md` |
| `HPCPerfStats/monitor/measurement/**`, `HPCPerfStats/docs/measurements/**` (committed measurement records: profiles, checks, campaign summaries) | `monitor-measurement-records.md` |
| `HPCPerfStats/monitor/**` (substantive C/build change) | `global-testing-discipline.md` |
| Shell / build on TACC HPC (`*.tacc.utexas.edu`, `$TACC_SYSTEM`) | `tacc-lmod-build-environment.md` - fix MODULEPATH, `module avail` / `module load` before assuming missing OS tools |

### Tests and bugfixes

| Trigger paths | Read these rules |
| --- | --- |
| `HPCPerfStats/monitor/tests/**` | `monitor-c-testing-standards.md`, `monitor-c-new-function-unittests.md`, `global-testing-discipline.md`, `monitor-valgrind-cpp-linter-gate.md` |
| Traceback / runtime error / test failure fix | `traceback-fix-discipline.md`, `logic-change-checklist.md`, `every-error-regression-test.md`, `surgical-bug-fix-mandate.md`, `refactor-dedup-priorities.md` |
| `HPCPerfStats/monitor/src/**`, `HPCPerfStats/monitor/tests/**` (bug-fix / ticket / error-refactor patches) | `surgical-bug-fix-mandate.md`, `refactor-dedup-priorities.md` |

### Docs and README

| Trigger paths | Read these rules |
| --- | --- |
| `HPCPerfStats/monitor/README.md`, `tests/README.md`, `docs/{how-to,explanation,reference}/**` (legacy-formats holds migration tables) | `monitor-readme-maintenance.md` |
| `HPCPerfStats/monitor/README.md`, `docs/**/*.md` (incl. `docs/how-to/**`, `docs/explanation/**`, `docs/reference/**`), `tests/**/README.md`, `measurement/**/*.md` | `monitor-docs-structure-and-style.md` (placement, templates, `EXTRA_DIST` + `make check` on moves); evergreen pages also follow `monitor-docs-current-state-only.md` |

### Rules (domain rule authoring)

| Trigger paths | Read these rules |
| --- | --- |
| `.claude/rules/monitor/*.md`, `.claude/rules/**` | `agent-discipline-core.md`, `implementation-review-workflow.md`, `implementation-workflow-discipline.md`, `plan-template-enforcement.md`, `claude-config-layout.md` |
| `.claude/**` | `claude-config-layout.md` |
| `.claude/hooks/**`, `test_claude_hooks.py` | `global-testing-discipline.md` |

### Plans (only when authoring or implementing a plan)

| Trigger | Read |
| --- | --- |
| User asks for a plan / `docs/plans/` / `.plans/` | `plan-creation-contract.md`, `plan-live-disk-sync.md`, `plan-template-enforcement.md`, `HPCPerfStats/docs/plans/PLAN_TEMPLATE.md` - live plans at `.plans/*.plan.md`; plan close requires `code-cleanup` (awesome-code-cleanup skill on the diff), then `git-hooks-pre-close` (commit and push hooks green), before `post-implementation-review` |
| Pre-code planning | `implementation-review-workflow.md` |

### Authorized non-monitor edits

| Trigger paths | Read these rules |
| --- | --- |
| `HPCPerfStats/hpcperfstats/**` (when user authorized) | `workspace-guardrails.md` - hand the work to a container agent, which Reads rules from `.claude/rules/` per their `paths:` |

Hooks (same close discipline as implementation): writing a live plan counts as closeable work. The Stop hook enforces chat close headings; the plan write check (`hook_plan_checks.py`) enforces `PLAN_TEMPLATE.md` sections inside the plan body of the live disk plan `.plans/*.plan.md` (`plan-live-disk-sync.md`); the edit gate denies the plan write until `plan-creation-contract.md` and `plan-live-disk-sync.md` are loaded. Load `PLAN_TEMPLATE.md` and the domain rules referenced in the plan before writing the plan.

## Implementation habits (short)

- Test-first for behavior changes: `test-first-discipline.md`, `monitor-c-testing-standards.md`
- Canonical verify for monitor C: `build_static_bundle.sh` + `make check` on arches that compile the change; `cross_compile_test.sh` only for portable / multi-arch diffs per `monitor-dual-verify-cross-and-static.md` (shared `perf_util` and both-arch bundle scripts need x86 and aarch64; skip ARM only for x86-only direct perf core / uncore / RAPL / CPUID); on plan close also `run_valgrind_check.sh` + `run_cpp_linter.sh` per `monitor-valgrind-cpp-linter-gate.md`
- Surgical bug-fixes: zero-expansion repair of the root-cause block (compress, do not append nested conditionals; no unrelated adjacent cleanup) - Read `surgical-bug-fix-mandate.md` and `refactor-dedup-priorities.md` before the first product-code patch
- Code cleanup pass on every non-trivial change - run the `awesome-code-cleanup` skill over the diff before the senior review (pre-close checklist #10, `plan-completion-gate.md` close-sequence step 1)
- Consumer contract - read `listend.py` before changing emit shape; attach Consumer follow-up plan when needed (`monitor-consumer-side-plan.md`)
- Scope - default monitor-only; explicit user override required for `hpcperfstats/` edits

## Creating or changing domain rules (mandatory)

When you add a new `.claude/rules/monitor/*.md` or materially change triggers for an existing rule, follow `claude-config-layout.md` -> *Creating or changing domain rules*. Also add a one-line cross-link in `implementation-workflow-discipline.md` Related rules table when agents should consult the rule during implement/verify.

## Full rule catalog

All monitor rule files live in `.claude/rules/monitor/`. Index by filename; use the router above to know when to Read them.

## Overlap

- `plan-completion-gate.md` - close sequence detail
- `plan-template-enforcement.md` - plan-only reminder (not always-on)
- `implementation-workflow-discipline.md` - short pointer table; detail here and in `implementation-review-workflow.md`
- Demoted rules remain mandatory when triggered; demotion is not deprioritization
