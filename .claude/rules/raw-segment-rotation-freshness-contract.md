---
paths:
  - "hpcperfstats/dbload/ingest_coverage_sweeper.py"
  - "hpcperfstats/dbload/lib/ingest_coverage.py"
  - "hpcperfstats/dbload/lib/sync_timedb_archive_helpers.py"
  - "hpcperfstats/lib/ingest_rotation.py"
  - "hpcperfstats/listend.py"
  - "hpcperfstats/site/lib/machine/admin_monitor_ingest_coverage*.py"
  - "hpcperfstats/site/lib/machine/admin_monitor_ingest_coverage*/**/*.py"
---
# Raw segment rotation ↔ freshness contract

Monitor $ rotation, listend segment close + ingest_rotation record, sync_timedb active-segment skip and host_data freshness derivation change together

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

## Chain (producer -> consumer)

1. Segment close. A monitor `$` rotation closes a host's raw segment; it fires on daemon start (`monitor.c`), config reload (`monitor_daemon.c`), job end and the `MONITOR_DAEMON_SCHEMA_ROTATE_SEC` timer (6 h, `monitor/src/monitor_daemon.h`). listend also closes it when a digit sample's site-local day (`[DEFAULT] timezone`) differs from the day of the segment's digit name: after a resend `$` named the segment for an old day, and at local midnight. The next close time is not predictable from the consumer side.
2. listend (`_rotate_current`, called by `append_monitor_payload_to_archive` for a `$` and for a day split) unlinks `current`, keeps the closed digit-epoch file, links a new epoch (a day split writes the schema of the host's last live `$` first, or the schema lines at the head of `current` when none is cached), and queues one `ingest_rotation:v1:{fqdn}` entry on the recent-host writer thread (`hpcperfstats/lib/ingest_rotation.py`): `{rotated_at, closed_epoch, closed_bytes, new_epoch, closed_last_sample_at}`, `LTRIM 0 7`, TTL `RECENT_HOST_TTL_SECONDS`. `closed_last_sample_at` comes from `read_stats_file_tail_identity` on the closed file in the writer thread, never on the consume / archive path. A failed tail read stores `null`. Ack, pause, archive and DB-gate behavior are unchanged (`listend-live-db-ingest-contract.md`).
3. sync_timedb skips the live segment (`segment_is_live` / `stats_file_is_active_segment` in `sync_timedb_archive_helpers.py`: same inode as `current` and written within `live_segment_idle_s()` = max(`sync_seal_quiet_hours`, 6 h); state machine in `docs/reference/sync-timedb-state-machine.md`), so `host_data` reaches the newest closed segment, plus an idle `current` of a silent node. A lag of up to one rotation period is by design. An idle `current` ingested this way can put `host_data` past `closed_last_sample_at`; `ingest_backlog_s` floors at 0, so the freshness derivation needs no change. A day split is one more close; it only moves `closed_until` forward, so the freshness derivation needs no change.
4. Freshness consumers (Admin Monitor ingest coverage in `hpcperfstats/dbload/lib/ingest_coverage.py::derive_host_status`, future readiness checks) derive freshness only from that record:
   - `closed_until` = newest `rotated_at`; `open_segment_age_s` = now − `closed_until` (shown, never flagged - no `monitor_quiet` status);
   - `ingest_backlog_s` = `closed_last_sample_at` − newest `host_data.time` (floor 0, whole seconds, both monitor sample clocks);
   - `current` at backlog 0; `ingest_behind` only when two consecutive sweeps see a backlog for the same `closed_last_sample_at`; `unknown` without a usable record.

## Law

- A change to the rotation interval or triggers, listend's close/epoch logic, the `ingest_rotation:v1` record shape, or the active-segment skip must update the freshness derivation and its tests in the same change - and the reverse.
- Forbidden: judging `host_data` freshness from a fixed hours INI setting, from `now()`, or by comparing listend's receive clock (`rotated_at`) with sample times (normal send lag and RabbitMQ buffering would flag healthy hosts).
- Every coverage-sweeper read of `host_data` stays inside the last 7 days (`RECENT_DATA_DAYS`; `compress_after => INTERVAL '8d'`, migration `0032`). If `compress_after` is ever lowered below 7 days, lower this bound in the same change.
- Bump the `v1` key version when the record shape changes incompatibly.

## Tests

- `hpcperfstats/tests/test_listend_archive.py` - `test_listend_dollar_records_rotation` and the tail-failure / Valkey-error cases.
- `hpcperfstats/tests/test_ingest_coverage_sweeper.py` - `test_derive_host_status` matrix (send lag, buffered monitor, 20 h open segment, two-sweep `ingest_behind`, null-tail fallback, whole-second compare) and the 7-day bound.

## Overlap

- `listend-live-db-ingest-contract.md` - `$` rotate hardlinks, ack/archive ordering, queued Valkey writer.
- `sync-timedb-state-machine-contract.md` + `docs/reference/sync-timedb-state-machine.md` - active-segment skip.
- `update-metrics-columnar-codon-contract.md` - the consumed side of the same Admin Monitor section (`FrameIndex._select`).
- Monitor side: `.claude/rules/monitor/monitor-consumer-side-plan.md` cross-links here for `monitor_daemon` rotation edits.
