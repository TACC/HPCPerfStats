---
paths:
  - "monitor/**/*.c"
  - "monitor/**/*.h"
  - "monitor/src/**/KEYS*"
  - "monitor/src/**/KEYS*/**"
  - "monitor/src/arm_power_*"
  - "monitor/src/arm_power_*/**"
  - "monitor/src/rabbitmq*"
  - "monitor/src/rabbitmq*/**"
  - "monitor/src/stats*"
  - "monitor/src/stats*/**"
  - "monitor/tests/**"
---
# Monitor emitted variable naming

Enforce monitor emitted variable naming (st_name + event keys)

- **Canonical spec:** `HPCPerfStats/docs/explanation/monitor-naming-scheme.md` (rules) and `HPCPerfStats/hpcperfstats/dbload/lib/monitor_naming/monitor_variable_rename_map.yaml`.
- **Level 1 (`st_name`):** lowercase snake `{origin}_{domain}[_{variant}]`; architecture/generation in the type, not the key.
- **Level 2 (event keys):** lowercase snake `{resource}_{signal}[_{qualifier}]`; units in schema suffix (`U=`), not key text when avoidable.
- **Kernel mirrors:** map `/proc`/`/sys` fields to snake_case at emit time (`host_key_alias_emit` for mem/proc).
- **Portable semantics:** reuse `instr_retired`, `dram_cas_reads`, `pkg_energy`, etc. across backends.
- **Forbidden in emission:** `CTL*`, `CTR*`, `FIXED_CTR*`, `MSR_*`, hex control tokens, schema `,C`, PascalCase in `KEYS`/`stats_set`.
- **Do not rename:** environment variables (`HPCPERFSTATS_*`), `dlsym` symbol strings, CPUID vendor strings (`GenuineIntel`), `/proc/stat` `cpuN` prefix checks.
- **New collector:** (1) KEYS in shared header (**monitor-schema-keys-headers**), (2) matching `stats_set`, (3) `stats_registry.c`, (4) schema contract test, (5) update rename map if new or **renamed** keys, (6) run `scripts/check_emitted_variable_names.py`.
- **Renamed/retired keys:** add **`events:`** entries in `monitor_variable_rename_map.yaml` for every consumer-visible key change (not only `types:`). Retired keys: `removed_legacy` + negative contract test when applicable (**monitor-consumer-schema-migration**).
- Cross-links: **monitor-c-conventions**, **monitor-c-new-function-unittests**.
