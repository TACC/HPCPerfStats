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
---
# Monitor: `make distclean` after verification

After monitor compile/test/dist verification, run make distclean in the build directory used

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

After you successfully run **monitor Autotools** verification in a directory that has a generated **`Makefile`** from **`./configure`**, run **`make distclean`** in **that same directory** before treating the work as done—unless the user explicitly asked to keep the configured tree or you still need that tree in the **same turn** for a follow-up step.

## Which directory

| Verification flow | Where to run `make distclean` |
|-------------------|------------------------------|
| **`build_static_bundle.sh`** then **`make` / `make check`** | **`HPCPerfStats/monitor/.build-static`** (the bundle’s build tree root) |
| **`./configure` in `HPCPerfStats/monitor`** then **`make check`** or **`make dist`** | **`HPCPerfStats/monitor`** (in-source build) |
| **`tests/run_tests.sh`** / **`make -C <dir> check`** | **`<dir>`** (the configured build directory passed to `make -C`) |

**Not** in **`PREFIX`** / **`rpmbuild/static-prefix`** / **`.build/prefix-static`**—those are dependency install trees, not the monitor Autotools build dir.

## Ordering

- Multiple steps in the **same** build dir (e.g. **`make`** then **`make check`**): run **`make distclean` once**, **after the last** successful step—not between them.
- Verification **fails**: fix it first; run **`make distclean`** only after a **successful** final run for that verification pass (or state in the handoff that cleanup was skipped because verify never succeeded).

## Handoffs

State that **`make distclean`** ran in the relevant build directory after success, or say explicitly that cleanup was skipped (failed verify, user override, or same-turn follow-up still using the tree).

## Relation to other rules

This supplements **global-testing-discipline** and **monitor-static-build-verification** (canonical **`build_static_bundle.sh`** + **`make check`**): those rules require *running* tests; this rule requires *cleaning up* the Autotools tree afterward when verification succeeded. **`run_valgrind_check.sh`** distcleans **`.build-valgrind`** the same way (see **monitor-valgrind-cpp-linter-gate**).
