---
paths:
  - "monitor/**/*.c"
  - "monitor/**/*.h"
  - "monitor/tests/**"
---
# New monitor C functions: unit tests

Require unit tests when adding new C functions in the monitor

When you **add a new function** or **extract** logic into a new named function under `HPCPerfStats/monitor/` (production code usually in `src/`):

1. **Add automated coverage** under `make check`: extend an existing `tests/test_*.c` driver or add a new one, and register it in **`tests/Makefile.am`** as a `check_PROGRAMS` target included in `TESTS` (same patterns as `test_schema_parse`, `test_stats_text_format`, `test_monitor_cli`, `test_x86_rapl`). Link production units with `$(top_srcdir)/src/foo.c` when needed; keep `monitor_unit_cppflags` in that file aligned with `src/Makefile.am` `hpcperfstatsd_CPPFLAGS` for `-D` flags.
2. **Cover behavior**, not just compilation: assert return values, state transitions, and string/output content relevant to the function’s contract.
3. **`static` helpers**: Prefer making the logic **linkable** (dedicated `.c` / header used by both the daemon and tests) so the function can be called directly. If it must stay `static`, test it **only through** a public caller that is itself fully covered, and keep that caller’s tests strict enough that the helper’s branches are exercised.
4. **Exceptions** (document in the PR/commit message if used): thin wrappers that only call `exit`, `abort`, or a single library entry with no testable logic may rely on a **subprocess test** (e.g. `fork` + exit status) or an existing shell integration test instead of a direct call from the parent test process.

This is additive to the workspace **global-testing-discipline** rule: new monitor C functions are not done until `make check` covers them per the bullets above.

For AAA structure, F.I.R.S.T. properties, anti-patterns, and verification flow, also follow [monitor-c-testing-standards.mdc](monitor-c-testing-standards.mdc).
