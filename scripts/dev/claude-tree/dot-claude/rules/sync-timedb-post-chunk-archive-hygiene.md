---
paths:
  - "hpcperfstats/dbload/lib/**"
  - "hpcperfstats/dbload/lib/multiprocessing_pool_health.py"
  - "hpcperfstats/dbload/lib/sync_timedb_*.py"
  - "hpcperfstats/dbload/lib/sync_timedb_*/**/*.py"
  - "hpcperfstats/dbload/sync_timedb*.py"
  - "hpcperfstats/dbload/sync_timedb.py"
  - "hpcperfstats/dbload/sync_timedb_archive.py"
---
# sync_timedb post-chunk archive hygiene

Post-chunk archive hygiene retired; day_close owns seal/delete/tar-drop via queue orchestrator

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

**Retired.** Post-chunk hygiene (`_schedule_post_chunk_hygiene` / `_run_post_chunk_hygiene_body`) and the B supervisor chunk-boundary seal schedule are **gone**.

Production cold path is **in-process `day_close` jobs** drained by the **queue orchestrator** (`run_sync_timedb_queue_orchestrator`) on day_close threads. Do **not** reintroduce:

- `signal_scheduled_maintenance_pass` every N chunks
- `run_supervisor_day_raw_removal_delete_pass` at chunk boundaries
- `ArchiveJanitor` tick debt as a second coordinator

## Overlap

- **`sync-timedb-queue-orchestrator-contract.mdc`** — production coordinator
- **`sync-timedb-archive-janitor-contract.mdc`** — A day-close worker laws (B tick retired)
- **`sync-timedb-lock-and-archive-contract.mdc`** — seal/unseal/delete contracts
