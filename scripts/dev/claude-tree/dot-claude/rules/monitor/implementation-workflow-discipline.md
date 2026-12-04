---
paths:
  - ".claude/rules/monitor/**/*.md"
  - "monitor/**"
---
# Implementation Workflow Discipline

Pointer to agent-discipline-core and implementation-review-workflow (do not duplicate close gate)

**Activation:** `alwaysApply: false` — superseded for close discipline by **`agent-discipline-core.mdc`** and **`plan-completion-gate.mdc`**. Read **`implementation-review-workflow.mdc`** when implementing. This file is a **Related rules index** only.

## Related rules (cross-links)

Use these during **plan**, **implement**, **self-review**, and **verification** — do not restate their full text here.

| Rule | When to consult |
|------|-----------------|
| [agent-discipline-core.mdc](agent-discipline-core.mdc) | **Always-on control plane** — task router, pre-close checklist, dual registration |
| [plan-completion-gate.mdc](plan-completion-gate.mdc) | Close sequence before "done" (all non-trivial code changes) |
| [plan-creation-contract.mdc](plan-creation-contract.mdc) | Plan authoring structure and completion bar |
| [plan-template-enforcement.mdc](plan-template-enforcement.mdc) | PLAN_TEMPLATE alignment |
| [surgical-bug-fix-mandate.mdc](surgical-bug-fix-mandate.mdc) | Zero-expansion bug patches; compress root-cause block |
| [refactor-dedup-priorities.mdc](refactor-dedup-priorities.mdc) | Less code first; bug-fix compression order |
| [monitor-no-dead-code-or-stale-comments.mdc](monitor-no-dead-code-or-stale-comments.mdc) | No dead statics/macros, alias wrappers, unused includes/params, stale or planning-ID comments, non-ASCII comment glyphs |
| [implementation-review-workflow.mdc](implementation-review-workflow.mdc) | Pre-code plan + post-code self-review detail |
| [every-error-regression-test.mdc](every-error-regression-test.mdc) | Regression test law for fixes |
| [global-testing-discipline.mdc](global-testing-discipline.mdc) | After every implementation: run the right tests and builds |
| [traceback-fix-discipline.mdc](traceback-fix-discipline.mdc) | Traceback or runtime-error fixes |
| [monitor-c-conventions.mdc](monitor-c-conventions.mdc) | Monitor C edits |
| [monitor-c-testing-standards.mdc](monitor-c-testing-standards.mdc) | Monitor unit/contract tests |
| [monitor-workspace-contract.mdc](monitor-workspace-contract.mdc) | Scope, RabbitMQ/listend contract |
| [shared-node-affinity-monitor-contract.mdc](shared-node-affinity-monitor-contract.mdc) | Shared-node multi-jid `%jobs`/`%affinity`, full-resource fast path |
| [monitor-static-build-verification.mdc](monitor-static-build-verification.mdc) | Canonical `build_static_bundle.sh` path |
| [monitor-static-bundle-feature-matrix.mdc](monitor-static-bundle-feature-matrix.mdc) | Bundle `--disable-*` / Stampede3+LS6 fleet MAD dlopen matrix |
| [tacc-lmod-build-environment.mdc](tacc-lmod-build-environment.mdc) | TACC SSH hosts: Lmod modules + Stampede3 build practices |
| [monitor-build-clean-workspace.mdc](monitor-build-clean-workspace.mdc) | Pre-compile clean workspace in build scripts |
| [monitor-dual-verify-cross-and-static.mdc](monitor-dual-verify-cross-and-static.mdc) | Static bundle on required arches; foreign cross only for portable / DCGM GPU |
| [monitor-valgrind-cpp-linter-gate.mdc](monitor-valgrind-cpp-linter-gate.mdc) | Plan-close Valgrind Memcheck `make check` + full-tree clang-format/clang-tidy (no git hooks) |
| [monitor-collect-tier-gating.mdc](monitor-collect-tier-gating.mdc) | Two-tier collect/emit |
| [monitor-schema-keys-headers.mdc](monitor-schema-keys-headers.mdc) | Shared KEYS headers |
| [monitor-consumer-schema-migration.mdc](monitor-consumer-schema-migration.mdc) | Breaking output migrations |
| [monitor-consumer-side-plan.mdc](monitor-consumer-side-plan.mdc) | Consumer handoff plans |
| [monitor-debug-shm.mdc](monitor-debug-shm.mdc) | DEBUG `/dev/shm` mirror (`schema`/`fast`/`full`) |
| [monitor-security-hardening.mdc](monitor-security-hardening.mdc) | Privileged dump/shm/`dlopen`/exec/conf path hardening |
| [monitor-systemd-service-contract.mdc](monitor-systemd-service-contract.mdc) | Root-daemon systemd sandbox, device access, package/test coupling |
| [monitor-memory-bounds.mdc](monitor-memory-bounds.mdc) | Ring / spool / DCGM / job discovery / failed-path list edits: RAM window plus disk spool, capped inserts, engine backoff, `st_end` teardown, unit memory cap, `run_memory_soak.sh` for memory claims |
| [monitor-runtime-path-coherence.mdc](monitor-runtime-path-coherence.mdc) | Default paths across CLI, startup modes, unit allowlists, RPM, docs, tests |
| [monitor-debug-vs-symbols.mdc](monitor-debug-vs-symbols.mdc) | `--enable-debug` vs `-g`; release quiet logging policy |
| [monitor-roofline-peak-detect.mdc](monitor-roofline-peak-detect.mdc) | `host_roofline_peak` NVML/smi/DRM/EDAC + allowlisted identity |
| [monitor-value-sentinel-contract.mdc](monitor-value-sentinel-contract.mdc) | Value sentinels: unread key emits a catalog code, append-only codes, error-path lint, fault-injection coverage |
| [monitor-shm-message-correctness.mdc](monitor-shm-message-correctness.mdc) | Capability slug, validators, shm goldens |
| [monitor-raw-data-format-docs.mdc](monitor-raw-data-format-docs.mdc) | Output change updates `docs/RAW_DATA_FORMAT.md`, `python/hpcperfstats_raw`, `docs/metric_descriptions.tsv` + regenerated `METRICS_REFERENCE.md` in the same change |
| [monitor-shm-validation-probe-parity.mdc](monitor-shm-validation-probe-parity.mdc) | Collector `dev` ↔ `host_live_probes.py` sync |
| [monitor-ib-sysfs-parsing.mdc](monitor-ib-sysfs-parsing.mdc) | IB port state parsers |
| [monitor-beegfs-procfs.mdc](monitor-beegfs-procfs.mdc) | BeeGFS client detect + TCP-counter I/O bytes |
| [monitor-xpum-integration.mdc](monitor-xpum-integration.mdc) | Intel PVC / XPU Manager (`intel_gpu`) |
| [monitor-arm-direct-perf.mdc](monitor-arm-direct-perf.mdc) | Grace / aarch64 direct perf readers: scaled reads, never pinned, D1 keys and widths |
| [monitor-x86-direct-perf.mdc](monitor-x86-direct-perf.mdc) | Intel / AMD x86 direct perf readers (core, IMC / HBM / DF, RAPL): no PMU library, no MSR, never pinned, verified event rows, sentinels, D6 sharing keys |
| [monitor-cursor-rules-sync.mdc](monitor-cursor-rules-sync.mdc) | Edit both `.cursor/rules/` and `monitor/cursor-rules/`; **`cp` hooks.json** after hook/rule registration |
| [python-venv-enforcement.mdc](python-venv-enforcement.mdc) | Python tooling: repo `.venv` |
| [workspace-single-cursor-directory.mdc](workspace-single-cursor-directory.mdc) | Single `<workspace_root>/.cursor/`; real-file `hooks.json` (not symlink) |
| [monitor-overhead-measurement.mdc](monitor-overhead-measurement.mdc) | Overhead profile harness (`measurement/`, `--measure-overhead`): release RPM only, paired blocks, NOT_MEASURED |
| [monitor-docs-structure-and-style.mdc](monitor-docs-structure-and-style.mdc) | New or moved monitor docs: `monitor/docs/{how-to,explanation,reference}/` placement, templates, `EXTRA_DIST` + `make check` pins |
| [monitor-measurement-records.mdc](monitor-measurement-records.mdc) | Every cited measurement committed under `docs/measurements/` in the same task; README layout; tables rebuilt; plan and record agree |
| [test-first-discipline.mdc](test-first-discipline.mdc) | Test-first workflow |
| [logic-change-checklist.mdc](logic-change-checklist.mdc) | Runtime logic changes |
| [test-runs-output-directory.mdc](test-runs-output-directory.mdc) | Run logs under `test_runs/` |

## Workflow summary

1. **Clarify** — ask when ambiguous; read owning code first.
2. **Plan** — per **`plan-creation-contract.mdc`** / **`PLAN_TEMPLATE.md`** for non-trivial work.
3. **Implement** — match conventions; Read triggered domain rules before editing.
4. **Verify** — per **`global-testing-discipline.mdc`** and monitor dual-verify rules.
5. **Close** — per **`plan-completion-gate.mdc`** (Agent rule dispatch → Code cleanup pass with the `awesome-code-cleanup` skill → Final code review → Post-implementation review).

If the monitor plan implies consumer changes, add **Consumer follow-up plan** per **monitor-consumer-side-plan** (even when implementing monitor-only in this session).
