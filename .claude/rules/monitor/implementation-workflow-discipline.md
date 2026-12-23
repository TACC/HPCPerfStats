---
paths:
  - ".claude/rules/monitor/**/*.md"
  - "monitor/**"
---
# Implementation Workflow Discipline

Pointer to agent-discipline-core and implementation-review-workflow (do not duplicate close gate)

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory. It is superseded for close discipline by `agent-discipline-core.md` and `plan-completion-gate.md`. Read `implementation-review-workflow.md` when implementing. This file is a Related rules index only.

## Related rules (cross-links)

Use these during plan, implement, self-review, and verification - do not restate their full text here.

| Rule | When to consult |
| --- | --- |
| [agent-discipline-core.md](agent-discipline-core.md) | Always-on control plane - task router, pre-close checklist, rule authoring pointer |
| [plan-completion-gate.md](plan-completion-gate.md) | Close sequence before "done" (all non-trivial code changes) |
| [plan-creation-contract.md](plan-creation-contract.md) | Plan authoring structure and completion bar |
| [plan-template-enforcement.md](plan-template-enforcement.md) | PLAN_TEMPLATE alignment |
| [surgical-bug-fix-mandate.md](surgical-bug-fix-mandate.md) | Zero-expansion bug patches; compress root-cause block |
| [refactor-dedup-priorities.md](refactor-dedup-priorities.md) | Less code first; bug-fix compression order |
| [monitor-no-dead-code-or-stale-comments.md](monitor-no-dead-code-or-stale-comments.md) | No dead statics/macros, alias wrappers, unused includes/params, stale or planning-ID comments, non-ASCII comment glyphs |
| [implementation-review-workflow.md](implementation-review-workflow.md) | Pre-code plan + post-code self-review detail |
| [every-error-regression-test.md](every-error-regression-test.md) | Regression test law for fixes |
| [global-testing-discipline.md](global-testing-discipline.md) | After every implementation: run the right tests and builds |
| [traceback-fix-discipline.md](traceback-fix-discipline.md) | Traceback or runtime-error fixes |
| [monitor-c-conventions.md](monitor-c-conventions.md) | Monitor C edits |
| [monitor-c-testing-standards.md](monitor-c-testing-standards.md) | Monitor unit/contract tests |
| [monitor-workspace-contract.md](monitor-workspace-contract.md) | Scope, RabbitMQ/listend contract |
| [shared-node-affinity-monitor-contract.md](shared-node-affinity-monitor-contract.md) | Shared-node multi-jid `%jobs`/`%affinity`, full-resource fast path |
| [monitor-static-build-verification.md](monitor-static-build-verification.md) | Canonical `build_static_bundle.sh` path |
| [monitor-static-bundle-feature-matrix.md](monitor-static-bundle-feature-matrix.md) | Bundle `--disable-*` / Stampede3+LS6 fleet MAD dlopen matrix |
| [tacc-lmod-build-environment.md](tacc-lmod-build-environment.md) | TACC SSH hosts: Lmod modules + Stampede3 build practices |
| [monitor-build-clean-workspace.md](monitor-build-clean-workspace.md) | Pre-compile clean workspace in build scripts |
| [monitor-dual-verify-cross-and-static.md](monitor-dual-verify-cross-and-static.md) | Static bundle on required arches; foreign cross only for portable / DCGM GPU |
| [monitor-valgrind-cpp-linter-gate.md](monitor-valgrind-cpp-linter-gate.md) | Plan-close Valgrind Memcheck `make check` + full-tree clang-format/clang-tidy (no git hooks) |
| [monitor-collect-tier-gating.md](monitor-collect-tier-gating.md) | Two-tier collect/emit |
| [monitor-schema-keys-headers.md](monitor-schema-keys-headers.md) | Shared KEYS headers |
| [monitor-consumer-schema-migration.md](monitor-consumer-schema-migration.md) | Breaking output migrations |
| [monitor-consumer-side-plan.md](monitor-consumer-side-plan.md) | Consumer handoff plans |
| [monitor-debug-shm.md](monitor-debug-shm.md) | DEBUG `/dev/shm` mirror (`schema`/`fast`/`full`) |
| [monitor-security-hardening.md](monitor-security-hardening.md) | Privileged dump/shm/`dlopen`/exec/conf path hardening |
| [monitor-systemd-service-contract.md](monitor-systemd-service-contract.md) | Root-daemon systemd sandbox, device access, package/test coupling |
| [monitor-memory-bounds.md](monitor-memory-bounds.md) | Ring / spool / DCGM / job discovery / failed-path list edits: RAM window plus disk spool, capped inserts, engine backoff, `st_end` teardown, unit memory cap, `run_memory_soak.sh` for memory claims |
| [monitor-runtime-path-coherence.md](monitor-runtime-path-coherence.md) | Default paths across CLI, startup modes, unit allowlists, RPM, docs, tests |
| [monitor-debug-vs-symbols.md](monitor-debug-vs-symbols.md) | `--enable-debug` vs `-g`; release quiet logging policy |
| [monitor-roofline-peak-detect.md](monitor-roofline-peak-detect.md) | `host_roofline_peak` NVML/smi/DRM/EDAC + allowlisted identity |
| [monitor-value-sentinel-contract.md](monitor-value-sentinel-contract.md) | Value sentinels: unread key emits a catalog code, append-only codes, error-path lint, fault-injection coverage |
| [monitor-shm-message-correctness.md](monitor-shm-message-correctness.md) | Capability slug, validators, shm goldens |
| [monitor-raw-data-format-docs.md](monitor-raw-data-format-docs.md) | Output change updates `docs/RAW_DATA_FORMAT.md`, `python/hpcperfstats_raw`, `docs/metric_descriptions.tsv` + regenerated `METRICS_REFERENCE.md` in the same change |
| [monitor-shm-validation-probe-parity.md](monitor-shm-validation-probe-parity.md) | Collector `dev` ↔ `host_live_probes.py` sync |
| [monitor-ib-sysfs-parsing.md](monitor-ib-sysfs-parsing.md) | IB port state parsers |
| [monitor-beegfs-procfs.md](monitor-beegfs-procfs.md) | BeeGFS client detect + TCP-counter I/O bytes |
| [monitor-xpum-integration.md](monitor-xpum-integration.md) | Intel PVC / XPU Manager (`intel_gpu`) |
| [monitor-arm-direct-perf.md](monitor-arm-direct-perf.md) | Grace / aarch64 direct perf readers: scaled reads, never pinned, D1 keys and widths |
| [monitor-x86-direct-perf.md](monitor-x86-direct-perf.md) | Intel / AMD x86 direct perf readers (core, IMC / HBM / DF, RAPL): no PMU library, no MSR, never pinned, verified event rows, sentinels, D6 sharing keys |
| [claude-config-layout.md](../claude-config-layout.md) | No silent rule drift, rule trees in sync; exactly one `.claude/`, at the checkout root |
| [python-venv-enforcement.md](python-venv-enforcement.md) | Python tooling: repo `.venv` |
| [monitor-overhead-measurement.md](monitor-overhead-measurement.md) | Overhead profile harness (`measurement/`, `--measure-overhead`): release RPM only, paired blocks, NOT_MEASURED |
| [monitor-operator-node-testing.md](monitor-operator-node-testing.md) | Operator node verification / measurement runs: no script removes our RPM, a conf or the spool; Stampede3 nodes are handed back by hand (`measurement/RUNBOOK.md`), LS6 / Vista / Horizon keep the release RPM (`measurement/lib/visit_end.sh`); a pin reaches operators only after `scripts/campaign_pin_gate.sh` passed on it, and a wave starts with one canary node |
| [monitor-docs-structure-and-style.md](monitor-docs-structure-and-style.md) | New or moved monitor docs: `monitor/docs/{how-to,explanation,reference}/` placement, templates, `EXTRA_DIST` + `make check` pins |
| [monitor-measurement-records.md](monitor-measurement-records.md) | Every cited measurement committed under `docs/measurements/` in the same task; README layout; tables rebuilt; plan and record agree |
| [test-first-discipline.md](test-first-discipline.md) | Test-first workflow |
| [logic-change-checklist.md](logic-change-checklist.md) | Runtime logic changes |
| skill [monitor-test-runs-output-directory](../../skills/monitor-test-runs-output-directory/SKILL.md) | Run logs under `test_runs/` |

## Workflow summary

1. Clarify - ask when ambiguous; read owning code first.
2. Plan - per `plan-creation-contract.md` / `PLAN_TEMPLATE.md` for non-trivial work.
3. Implement - match conventions; Read triggered domain rules before editing.
4. Verify - per `global-testing-discipline.md` and monitor dual-verify rules.
5. Close - per `plan-completion-gate.md` (Agent rule dispatch -> Code cleanup pass with the `awesome-code-cleanup` skill -> Final code review -> Post-implementation review).

If the monitor plan implies consumer changes, add Consumer follow-up plan per monitor-consumer-side-plan (even when implementing monitor-only in this session).
