---
paths:
  - "monitor/**"
  - "monitor/src/**/KEYS*"
  - "monitor/src/**/KEYS*/**"
  - "monitor/src/rabbitmq*"
  - "monitor/src/rabbitmq*/**"
  - "monitor/src/stats*"
  - "monitor/src/stats*/**"
---
# Monitor: consumer schema migration

Breaking monitor output changes — rename map, legacy-formats page, coordinated rollout

## When this applies

Any change that breaks **historical** ingest or queries:

- `st_name` consolidation (e.g. `host_ib_sw` → `host_ib`)
- **Device id** format (`mlx5_0/1` → `mlx5_0.1`)
- **Event key** renames (`rx_bytes` → `sw_rx_bytes`)
- New sparse row shape (`@fast`/`@full`) or schema suffix (`,R=S`)
- Retired keys (e.g. `vl15_dropped`) — add **negative** contract assertion

## Required artifacts (monitor change set)

1. **`HPCPerfStats/hpcperfstats/dbload/lib/monitor_naming/monitor_variable_rename_map.yaml`**
   - `types:` for typename moves
   - `events:` for **per-key** renames (not only typename)
   - `removed_legacy:` for retired typenames/keys
2. **`monitor/docs/reference/legacy-formats.md`** — legacy vs current table for archives the older build wrote, plus the rollout note (deploy monitor + consumer together when needed).
3. **Contract tests** — `test_*_schema_contract.c` or golden tests for new shape.
4. **Consumer secondary plan** — structured what/why/rollout/verify section per **monitor-consumer-side-plan** (implementation still requires explicit user authorization).

## Two-tier rollout

- Default `enable_slow_tier 1` is valid when consumer parses tier markers.
- Document **`enable_slow_tier 0`** only as escape hatch for old stacks.
- Do not leave the monitor docs claiming consumers “will mis-align” after consumer tier support ships.

Cross-links: **monitor-workspace-contract**, **monitor-readme-maintenance**, **monitor-emitted-variable-naming**.
