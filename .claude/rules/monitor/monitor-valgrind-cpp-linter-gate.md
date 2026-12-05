---
paths:
  - "monitor/**/Makefile.am"
  - "monitor/**/configure.ac"
  - "monitor/.clang-format"
  - "monitor/.clang-tidy"
  - "monitor/Makefile.am"
  - "monitor/configure.ac"
  - "monitor/scripts/**"
  - "monitor/scripts/build_static_bundle.sh"
  - "monitor/scripts/cross_compile_test.sh"
  - "monitor/scripts/run_cpp_linter.sh"
  - "monitor/scripts/run_valgrind_check.sh"
  - "monitor/scripts/valgrind.supp"
  - "monitor/src/**"
  - "monitor/src/Makefile.am"
  - "monitor/tests/**"
---
# Monitor Valgrind + cpp-linter plan-close gate

Plan-close gate - Valgrind Memcheck make check and full-tree clang-format/clang-tidy (no git hooks)

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

## Law

Before finishing any plan implementation that edits monitor C sources, tests, Autotools, or verify scripts under `HPCPerfStats/monitor/`, both of the following must succeed and be logged under `test_runs/`:

1. `./scripts/run_valgrind_check.sh` - configure/build in `.build-valgrind` (`-g -O1`, `--enable-all-static`), then `make check` with Valgrind Memcheck via Automake `LOG_COMPILER`/`LOG_FLAGS`, then `make distclean` (unless `SKIP_DISTCLEAN=1` for a same-turn follow-up).
2. `./scripts/run_cpp_linter.sh` - clang-format `--dry-run -Werror` and clang-tidy on all of `src/**/*.{c,h}` and `tests/**/*.{c,h}` (not changed-files-only; `third_party/` excluded).

This gate is additive to dual-verify (`build_static_bundle.sh` + arch-scoped `cross_compile_test.sh`). It does not replace the static bundle. Foreign cross remains optional per `.claude/rules/monitor/monitor-dual-verify-cross-and-static.md` §3.

## No git hooks

- Do not install pre-commit / git hooks for this gate.
- Do not edit `.pre-commit-config.yaml` for clang-format/clang-tidy as part of this rule.
- Canonical invocation is the two scripts above (tools may live in workspace `.venv` via `tests/requirements-cpp-linter.txt`).

## Tooling notes

| Need | Hint |
| --- | --- |
| `valgrind` | On TACC: fix MODULEPATH then `module load valgrind` (see tacc-lmod-build-environment). Script fails with a clear hint if missing. |
| Suppressions | [`scripts/valgrind.supp`](../scripts/valgrind.supp) - start minimal; add only proven false positives. |
| Leak fail gate | `--errors-for-leak-kinds=definite` + `--error-exitcode=1` (possible/reachable noise does not fail by default). |
| clang-format / clang-tidy | `module load python/…` then `.venv/bin/pip install -r tests/requirements-cpp-linter.txt` |
| compile_commands.json | Optional for tidy (`bear`, or point `COMPILE_COMMANDS`); without it the script passes `-std=gnu11 -Isrc`. Prefer `.build-static` or `.build-valgrind` compile DB when present. |

## Config

- [`.clang-format`](../.clang-format) - 2-space, Linux braces (aligns with monitor-c-conventions).
- [`.clang-tidy`](../.clang-tidy) - C-safe checks only (no C++ `modernize-*`).

Apply format with `CLANG_FORMAT_FIX=1 ./scripts/run_cpp_linter.sh` when establishing or restoring a green baseline.

## Overlap

- `.claude/rules/monitor/monitor-dual-verify-cross-and-static.md` - static on required arches; foreign cross only for portable / multi-arch diffs.
- `.claude/rules/monitor/monitor-static-build-verification.md` - canonical static path; Valgrind uses a separate `.build-valgrind` tree.
- `.claude/rules/monitor/monitor-post-verify-distclean.md` - Valgrind script distcleans `.build-valgrind` after success.
- `.claude/rules/monitor/monitor-build-clean-workspace.md` - Valgrind script removes stale `.build-valgrind` (and leftover `.build-asan`) before configure.
- `.claude/rules/monitor/plan-completion-gate.md` / `PLAN_TEMPLATE.md` - checklist and testing matrix cite this gate.
- `.claude/rules/monitor/tacc-lmod-build-environment.md` - MODULEPATH / `module load` before assuming missing tools.
- `.claude/skills/monitor-test-runs-output-directory/SKILL.md` - logs under `test_runs/valgrind-check-*.log` and `test_runs/cpp-linter-*.log`.
