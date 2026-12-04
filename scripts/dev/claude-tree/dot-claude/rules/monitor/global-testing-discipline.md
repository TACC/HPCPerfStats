---
paths:
  - "monitor/**"
  - "monitor/**/Makefile.am"
  - "monitor/**/configure.ac"
  - "monitor/Makefile.am"
  - "monitor/configure.ac"
  - "monitor/scripts/**"
  - "monitor/scripts/build_static_bundle.sh"
  - "monitor/scripts/cross_compile_test.sh"
  - "monitor/src/Makefile.am"
  - "monitor/tests/**"
---
# Testing Discipline

Always test changes and resolve issues before proceeding

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

Do not assume something is working; run **appropriate** verification after implementing a feature, fixing issues, or making adjustments. If verification fails, stop and fix the issue before treating the work as done.

- **Python changes**: Prefer targeted unit tests; use the project `.venv` (see python-venv-enforcement).
- **Monitor C changes**: Use **`HPCPerfStats/monitor/scripts/build_static_bundle.sh`** as the **canonical** build/verify path (see **monitor-static-build-verification**). After it succeeds, run **`make check`** in `HPCPerfStats/monitor/.build-static` (build tree **root**, so the **`tests/`** subdir runs), or **`HPCPerfStats/monitor/tests/run_tests.sh`**. Do not substitute a minimal `configure && make && make check` against system libs as the only verification for monitor work. After successful monitor compile/test (or **`make dist`** in a configured **`monitor/`** tree), run **`make distclean`** in that same build directory per **monitor-post-verify-distclean**. Run foreign **`HPCPerfStats/monitor/scripts/cross_compile_test.sh`** only when **monitor-dual-verify-cross-and-static** §3 classifies the diff as portable or multi-arch (skip aarch64 for **x86-only** direct perf core / uncore / RAPL / CPUID; skip x86 for `arm` **CPU**-backend-only; shared `perf_util` and bundle scripts that change both families need **both** arches; DCGM **GPU** stays multi-arch).
- **New monitor C functions**: Follow **monitor-c-new-function-unittests** (extend or add `tests/test_*.c` and register in `HPCPerfStats/monitor/tests/Makefile.am`).
- Create new unit tests and update existing ones when changes could affect behavior, security, or correctness. For purely non-functional changes (formatting, comments-only), prefer running the existing relevant tests.

Important: fix problems at the cause, not the symptom.

Summaries should include the important changes, risks, and verification steps; avoid omitting critical details.
