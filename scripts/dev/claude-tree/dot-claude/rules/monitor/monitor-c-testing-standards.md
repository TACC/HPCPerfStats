---
paths:
  - "monitor/src/**"
  - "monitor/tests/**"
---
# Monitor C unit testing standards

Industry-standard C unit test discipline for the monitor (make check drivers)

Complements [monitor-c-new-function-unittests.mdc](monitor-c-new-function-unittests.mdc) and workspace **global-testing-discipline**. Human-facing summary: [HPCPerfStats/monitor/tests/README.md](../HPCPerfStats/monitor/tests/README.md) “Writing unit tests”.

## Test pyramid

| Layer | Use when | Examples |
|-------|----------|----------|
| **Unit** | Default for new logic | `test_dict.c`, `test_path_read.c`, `test_ib_port_state.c` |
| **Contract** | Compile-time / string invariants | `test_*_schema_contract.c`, `check_emitted_variable_names.py` |
| **Integration** | Broker, root, live hardware | `test_rabbitmq_integration.sh` only |

Do not duplicate integration scenarios as unit tests.

## F.I.R.S.T. + AAA

Every driver must be **Fast** (no `sleep`, no live IB/GPU/DCGM), **Independent** (no order dependency between `test_*.c` programs), **Repeatable** (deterministic inputs; env thresholds instead of wall clock when needed), **Self-validating** (`assert` / non-zero exit), **Timely** (same change as production).

Structure each `static void test_*()` as **Arrange → Act → Assert**. Reset module globals in `main()` between groups (`collect_tier_set_enabled(0)`, cache invalidation helpers).

## Module-specific test hygiene

- **`collect_tier`**: default is **disabled** (`collect_tier_set_enabled(0)`). Phase/tier gating tests must **`collect_tier_set_enabled(1)`** in Arrange — see **monitor-collect-tier-gating**.
- **Linking `ib_mad.c`**: use **`test_ib_mad_stubs.c`** + **`test_stats_stub.c`**; do not redefine `stats_set` in the driver. One stub set per `check_PROGRAMS` target.
- **RabbitMQ stats_buffer tests**: reuse **`stats_buffer_test_core_sources`** in `tests/Makefile.am` — do not duplicate the long `*_SOURCES` block.
- **`struct stats`**: `s_dev[]` is flexible — use `char buf[sizeof(struct stats) + N]` + cast, not stack `struct stats` with `snprintf` to `s_dev`.

## Link production code

- Register drivers in **`tests/Makefile.am`**: `check_PROGRAMS`, `*_SOURCES`, `*_LDADD`.
- Keep **`monitor_unit_cppflags`** aligned with `src/Makefile.am` `hpcperfstatsd_CPPFLAGS`.
- **Never** copy production algorithms into test files to “verify the math”.
- Prefer **extracting** helpers into linkable `.c`/`.h` over `#ifdef TEST` in production; documented hooks only (e.g. `STATS_BUFFER_TEST_SEND_HOOK`).

## Required coverage per exported function

1. Happy path (contract: return value, output, emitted keys/strings).
2. At least one **NULL** or invalid-input path where production guards it.
3. At least one **error/boundary** path (empty input, truncation, parse failure).
4. **Regression** test for every bug fix ([traceback-fix-discipline.mdc](traceback-fix-discipline.mdc)).

Test **behavior**, not static helper names.

## C-specific hygiene

- Save/restore **errno** when asserting failure paths.
- Fixtures under **`TMPDIR`** / `mkstemp`; always clean up.
- Stub **`stats_set`** via `test_stats_stub.c` or local recorder when linking units that emit stats without full `stats.c`.
- Guard optional-backend tests with `#ifdef MONITOR_CPU_BACKEND_ARM` / `MONITOR_CPU_BACKEND_X86` / `RABBITMQ` (prefer portable helpers that build everywhere, like `cpu_counter_metrics_arm_util.c` or the direct perf readers driven by `tests/test_fake_perf.{c,h}`); document skips in `tests/README.md`.

## Naming

- File: `tests/test_<module>.c`
- Helpers: `static void test_<unit>_<scenario>(void)`
- Update **`tests/README.md`** layout table when adding drivers.

## Anti-patterns

- Flaky tests (wall clock, races, host-specific `/sys` without skip).
- Root-only or fabric-required **unit** tests.
- Global state leakage without reset.
- `printf`-only checks with no assertion.
- Monolithic `main()` without helper functions.

## Verification

After substantive test or monitor C changes:

1. `HPCPerfStats/monitor/scripts/build_static_bundle.sh` (canonical static bundle).
2. `make check` in `.build-static`.
3. `HPCPerfStats/monitor/scripts/cross_compile_test.sh` when production C changed **and** **`monitor-dual-verify-cross-and-static.mdc`** §3 requires a foreign family.
4. `make distclean` in the build dir after success.
