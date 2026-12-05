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

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

Retired. Post-chunk hygiene (`_schedule_post_chunk_hygiene` / `_run_post_chunk_hygiene_body`) and the B supervisor chunk-boundary seal schedule are gone.

Production cold path is in-process `day_close` jobs drained by the queue orchestrator (`run_sync_timedb_queue_orchestrator`) on day_close threads. Do not reintroduce:

- `signal_scheduled_maintenance_pass` every N chunks
- `run_supervisor_day_raw_removal_delete_pass` at chunk boundaries
- `ArchiveJanitor` tick debt as a second coordinator

## Overlap

- `.claude/rules/sync-timedb-queue-orchestrator-contract.md` - production coordinator
- `.claude/rules/sync-timedb-archive-janitor-contract.md` - A day-close worker laws (B tick retired)
- `.claude/rules/sync-timedb-lock-and-archive-contract.md` - seal/unseal/delete contracts
