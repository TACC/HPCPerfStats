---
paths:
  - "monitor/src/**/KEYS*"
  - "monitor/src/**/KEYS*/**"
  - "monitor/src/*_*.h"
  - "monitor/src/arm_power_*"
  - "monitor/src/arm_power_*/**"
  - "monitor/src/ib.h"
  - "monitor/src/nvidia_gpu.h"
  - "monitor/src/rabbitmq*"
  - "monitor/src/rabbitmq*/**"
  - "monitor/src/stats*"
  - "monitor/src/stats*/**"
  - "monitor/tests/test_*_schema_contract.c"
---
# Monitor: schema KEYS headers

Shared KEYS headers and schema contract tests (no duplicated macros)

## Single source of truth

- Collector `KEYS` macros belong in a dedicated `src/<type>.h` (pattern: `ib.h`, `host_cpu.h`, `host_mem.h`, `nvidia_gpu.h`).
- The matching `.c` includes that header; do not duplicate `KEYS` in both files.
- New host collectors (`host_*`): add `host_<domain>.h` when adding or extending contract-tested keys.

## Contract tests

- `test_*_schema_contract.c` must `#include` the production KEYS header, then:

```c
#include "host_cpu.h"
#define X SCHEMA_DEF
static const char host_cpu_schema_def[] = JOIN(KEYS);
#undef X
#undef KEYS
```

- `#undef KEYS` before including the next header - never include two KEYS headers without undefining between them.
- Do not paste a copy of `KEYS` into contract tests (drift risk).

## When KEYS change

Same change set: update header, registry if needed, contract test (automatic if including header), `check_emitted_variable_names.py`, rename map if consumers need migration (monitor-consumer-schema-migration), and the per-key description in `docs/metric_descriptions.tsv` plus the regenerated `docs/METRICS_REFERENCE.md` (`scripts/gen_metrics_reference.py`; monitor-raw-data-format-docs).

Positional kernel-text parsers. Some collectors read their keys in order from a kernel text line through `str_collect_key_list` (`collect.c`), for example `/proc/self/mountstats` events, xprt and per-op lines (`nfs.c`). For these, removing a key from the KEYS list does not remove its field: every later key then reads an earlier field. This happened in 2469bc31, which shifted NFS `delay` and `xprt_bad_xids` until 6e37ac61. Skip such fields by the kernel's documented field index (the `nfs_skip_fields` pattern). Every KEYS removal or reorder needs a fixture test that asserts the named fields read the right values, as `tests/test_nfs_mountstats_parse.c` does with `tests/fixtures/nfs/`.

## Runtime schema options

A key's schema options come from its `KEYS` entry, except `G=<n>`. The emitter adds `G=<n>` at schema emit to each key in a self-rotated group (`perf_util_rotate`, `monitor-x86-direct-perf.md` law 2), never in `KEYS`. Schema contract tests compare against `KEYS` with `G=` stripped. `G` is in `SCHEMA_OPTIONS` (`python/tests/test_wire_drift.py`) and `src/schema_entry_parse.c`.

Cross-links: monitor-emitted-variable-naming, monitor-c-new-function-unittests.
