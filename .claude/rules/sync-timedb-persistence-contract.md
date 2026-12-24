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
# sync_timedb Persistence Contract

Versioned persistence API and sidecar registry for sync_timedb operator artifacts

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

All operator sidecars under `{archive_data_dir}` share one versioned persistence API.

## Canonical module

| Concern | Location |
| --- | --- |
| Contract version, registry, reset | `hpcperfstats/dbload/lib/sync_timedb_persistence.py` |
| Startup gate | `ensure_persistence_contract()` in `run_sync_timedb_queue_orchestrator` (and `--jid` path) |

## Contract file

`{archive_data_dir}/.sync_timedb_persistence.json`:

```json
{"contract_version": 8, "written_at": 1710000000.0}
```

Startup: if missing or `contract_version != SYNC_TIMEDB_PERSISTENCE_CONTRACT_VERSION`, call `reset_sync_timedb_persistence()` (unlink all registered artifacts and `LEGACY_ORPHAN_ARTIFACT_PATHS`), write fresh contract, proceed with empty in-memory state.

## Registered artifacts (`PERSISTENCE_ARTIFACT_REGISTRY`)

| Kind | Path |
| --- | --- |
| `ingest_checkpoint` | `.sync_timedb_state.json` (envelope with `entries`) |
| `archive_dead_letter` | `.sync_timedb_dead_letter.json` |
| `archive_maint_hints` | `.sync_archive_maint_hints.json` |
| `day_close_manifest` | `.sync_timedb_async_day_close.json` |
| `day_raw_removal_dir` | `.sync_timedb_day_raw_removal/` |
| `unparsable_raw` | `.sync_timedb_unparsable_raw.json` |
| `zero_host_ingest_mark` | `.sync_timedb_zero_host_ingest_mark.json` (fingerprint -> successful zero-host-row ingest; archive/delete OR path) |
| `file_complete_ingest_mark` | `.sync_timedb_file_complete_ingest_mark.json` (fingerprint -> sync_timedb completed path via ingest or `db_skip=full_scan`, or a head/tail `db_skip` while listend live DB ingest is off; required for archive/delete when listend live DB ingest is on) |
| `late_append_hold` | `.sync_timedb_late_append_hold.json` (`entries` day -> first pending unix time of the late-segment hold; written only by the append-coordinator when a day starts or ends a hold) |

Write-behind (marks, job store): these sidecars keep the master in memory and write one merged snapshot per interval from a named writer thread (`sync_timedb_write_behind.py`); only removals / `replace_all` are durable before return. The on-disk format and contract version are unchanged, so no sidecar reset is needed. New pool-shared sidecars must use this helper, not a per-event `file_write_lock` rewrite.

### Zero-host mark provenance (RC-0)

The zero-host mark bypasses the head+tail DB proof in `.claude/rules/sync-timedb-db-before-archive-contract.md`. Therefore:

- Quarantine only files with no lines; mark the rest on DB host rows (2026-10-29, operator decision): every real stats file has host lines or proc lines. A file with neither (`stats_rows_parsed == 0` and `proc_rows == 0`) is quarantined as `empty` on all three ingest paths. Any other file ingests, and `maybe_record_zero_host_ingest_mark_from_outcome` marks it when 0 host rows were written to the DB (`stats_rows == 0`), whatever the parser saw, so it archives instead of waiting on a head/tail DB proof that needs host rows. The parser's count is not a gate input; it is reported in the `ingest file … stats_rows=… stats_rows_parsed=…` line, where `stats_rows_parsed>0 stats_rows=0` means host lines were lost before the DB. Regression: `test_maybe_record_gates_on_host_rows_written`, `test_file_with_host_or_proc_lines_ingests_and_is_zero_host_marked`, `test_file_with_no_lines_at_all_is_quarantined_empty`, `test_payload_with_host_lines_that_collapse_away_still_ingests`, `test_worker_result_marks_every_ingest_with_no_host_rows_written`, `test_zero_host_mark_on_db_rows_and_log_reports_both_counts`.
- Accepted tradeoff: the historical failure (resumed streaming ingest skipped the `!` schema block, dropped every hardware line, logged `stats_rows=0` with large `proc_rows`) would be marked again; the parser defect itself is fixed and forbidden in `.claude/rules/sync-timedb-parsing-collapse-vectorization.md`, and the log line is the signal.
- Codon parsed count (2026-10-29): the Codon kernel reports `parsed_host_rows` (host records fed in before delta/collapse) per window over IPC `PROTO_VER=5` (`.claude/rules/codon-sync-timedb-parse-contract.md`). `_on_chunk` adds it to `stats_rows_parsed` for COPY frames (stats dict key) and SoA frames (`DeltaCarryState.codon_parsed_host_rows`), including windows whose host rows all collapsed away, so the ingest log line shows host lines dropped inside Codon. Only a frame without the field (host fakes, pre-v5 sender) falls back to counting post-collapse `host_copy` rows. History: before the interim fallback the COPY branch never counted, `stats_rows_parsed` was always 0, and every Codon ingest recorded a zero-host mark (23,947 of 23,997 ingests on hpcperfstats04). No contract bump: the extra marks already on disk sit beside a file-complete mark for the same file and a bump would reset every mark and re-ingest the archive. Regression: `test_codon_ingest_reports_the_host_rows_it_parsed`, `test_codon_soa_frame_uses_the_kernel_parsed_count_from_carry`, `test_file_stream_hands_on_chunk_every_parsed_row_after_coalescing`.
- Bumping `SYNC_TIMEDB_PERSISTENCE_CONTRACT_VERSION` clears poisoned marks via `reset_sync_timedb_persistence()` (required when this gate semantics change). The 2026-10-29 switch to the DB-row gate did not bump: it only adds marks, and a bump would reset every mark and re-ingest the archive.

Legacy orphans (reset-only, v6+): `.sync_timedb_startup_tar_seal.json`, `.sync_timedb_startup_raw_removal.json` - removed on contract bump; no loader.

API: `load_persistence_document(path, kind)` / `save_persistence_document(path, kind, payload)` - no ad-hoc JSON load/save for registered kinds in `dbload/`.

## Bump policy

Increment `SYNC_TIMEDB_PERSISTENCE_CONTRACT_VERSION` in the same PR as any change to:

- day-close submit eligibility (`enqueue_day_close_if_needed` / `enqueue_cheap_day_close_if_needed` in `sync_timedb_job_reconstruct.py`)
- checkpoint processed semantics
- raw-removal manifest phases / retryable skip reasons
- async `complete` / filesystem truth
- maint hints debt/day_phases interpretation
- DB-head/delete gate behavior affecting persisted skip reasons

No bump for an additive scan source: a change that only makes a new set of days eligible (the daily-dir scan enqueuing gz-only and gz + zst days for the `migrate_legacy_gz` stage) does not bump when the meaning of existing persisted state is unchanged; the same reasoning kept the zero-host DB-row gate and the dead-end remediation fields (below) without a bump.

Add or extend `test_sync_timedb_persistence.py` and its `test_persistence_artifact_registry_matches_dbload_sidecars` drift guard.

## Dead-end remediation state (2026-10-26, no contract bump)

Added without bumping `SYNC_TIMEDB_PERSISTENCE_CONTRACT_VERSION` (a bump would wipe live dead letters, marks and the job snapshot); every change is schema-compatible and migrates in place behind the A17 snapshot (`.sync_timedb_migration_backup/dead-ends-v1/`, sha256-verified) and `sync_dead_end_remediation_mode = report | apply`.

- Queue dead letter entries: `kind`, `identity`, `attempt`, `reason`, `recorded_at`, `first_recorded_at`, `cycle`, `env`, `readmit_at`, `terminal`, `readmitted_at`, `space` (2026-11-14, DE-34: a space-pressure park keeps its cycle, is never terminal and is blocked/held while pressure lasts; absent = false, no contract bump), `owner_day` / `owner_gen` (2026-12-02, DE-38: an ingest parked on its day's append, restore or populate owner, held while that owner is live at the recorded generation; absent = empty / 0, no contract bump), `evidence` (2026-12-24, DE-51: tar and zst identity and build of a terminal day_close, compared before its weekly retry; absent = changed, no contract bump). Each readmit pass drops non-terminal ingest/append entries whose raw file is gone (`drop_dead_letters_for_missing_raw`). Legacy entries normalize to cycle 1 (`readmit_at = recorded_at + backoff[0]`); fill-skip reasons re-admit immediately. Trim drops only terminal entries; past the cap live entries are kept with a rate-limited `WARN: queue dead letter over cap` (the old newest-N trim evicted 647 live ingest cooldowns on hpcperfstats01).
- Quarantine manifest entries add `failure_class`.
- Day-removal manifest adds `reverify_cycles` and `verified_tar_identity`; only `skipped_quarantine` is terminal (`REPAIR_REQUIRED_STATUSES` block `phase=done`).
- Members `day_skip` adds `set_at` (G3 re-validation age).
- Unregistered, self-validating sidecars beside the daily archives: `.sync_timedb_sealed_members/<day>.json` (kind `sealed_member_map`, keyed by zst identity), `.sync_timedb_tar_salvage/`, `.sync_timedb_sealed_integrity.json`. A contract reset does not remove them; stale maps are rejected by identity.
- Unregistered, self-validating sidecar in `archive_dir`: `.sync_timedb_last_exit.json` (`daemon_last_exit.py` `LastExitSidecar` with `SYNC_TIMEDB_LAST_EXIT` in `sync_timedb_last_exit.py`; `LAST_EXIT_SCHEMA_VERSION` 4; version 2 added `error_type`, version 3 `stall_reason`, version 4 `stall_detail`; `state` running / stopping / exited, `process_id`, `pid`, `boot_id`, `code`, `reason`, `drain_s`). Only `run_sync_timedb_queue_orchestrator` writes it, inside the `archive_dir` flock (tmp + `os.replace`; a failed write logs one WARN and never blocks the exit); a single-writer flock on `.sync_timedb_last_exit.lock` means a second process writes nothing and logs one WARN. Every reader validates it (`LastExitSidecar.read`), and `LastExitSidecar.classify` grades it for the boot_ready line. It is not in the persistence registry, so a contract reset leaves it alone and never bumps for it; a field change bumps its own `schema_version`. `--jid` and pre-flock exits never touch it. Tests: `test_sync_timedb_last_exit.py`. listend and update_metrics keep the same unregistered sidecar through `LastExitSidecar` (`LISTEND_LAST_EXIT` in `listend.py`, `UPDATE_METRICS_LAST_EXIT` in `update_metrics.py`): `.listend_last_exit.json` / `.update_metrics_last_exit.json` with single-writer `.listend_last_exit.lock` / `.update_metrics_last_exit.lock`; tests `test_listend_exit_code.py`, `analysis/metrics/tests/test_update_metrics_boot_ready.py`.
- Unregistered, self-validating sidecars: `{daily_dir}/.sync_timedb_restored_tars/<day>.json` (restored-tar marker, `tar_ino` null for an intent marker; stale markers removed when read) and `{archive_dir}/.sync_timedb_space_budget.json` (raw inflow samples and reclaim headroom; an unreadable or other-version file reads as empty). A contract reset leaves them alone.
- Unregistered, self-validating sidecars in `archive_dir`: `.sync_timedb_space_alert.json` (last space forecast, written by sync_timedb, read by the Admin Monitor API) and `.listend_spool_headroom.json` (smallest node spool time, written by listend). Both carry their write time and read as absent once stale; a contract reset leaves them alone.
- Job store snapshot `last_append` (2026-12-10, DE-48): per-day unix time of the last member-writing append; absent = empty; no contract bump.
- Day-removal manifest `first_raw_gate_block_at` (2026-12-15): unix time a live segment named for the day first held its seal or tar drop (the raw gate hold clock); absent = not held yet, so a day already blocked at deploy starts its hold then; no contract bump (additive, and a bump would wipe every manifest, mark and dead letter).
- Registry kind `late_append_hold` (2026-12-16): new file; absence, an unknown version or a broken file reads as empty, so a held day starts its clock at first sight; no contract bump.
- Registry kinds `archive_dead_letter`, `archive_maint_hints`, `day_close_manifest` stay registered but unused (documented in `docs/reference/sync-timedb-state-machine.md` section 8).

## Archival ground-truth (hints ≠ done)

Persisted manifests and `archive_maint_hints` (`day_phases`, debt) are hints only at decision time. Seal eligibility, delete, tar-drop, and `day_close_is_complete` must re-check disk + DB predicates (`has_closed_raw_on_disk`, `day_close_filesystem_complete`, `remaining_raw_by_gz_has_paths_on_disk`) - stale hint/manifest `phase=done` or `tar_dropped` must not skip work. When a day-removal manifest loads (`DayRawRemovalCoordinator._get_or_create_day`), `reopen_done_with_blocking_raw_on_disk` reopens a `phase=done` manifest whose raw is still on disk (an entry `_entry_blocks_done` counts, or unmanifested raw) to `verification_complete`, drops `verify_stage` from post-seal to pre-seal and bumps `reverify_cycles`. See `test_try_finish_tar_drop_manifest_done_stale_accrual`, `test_done_manifest_with_verified_raw_on_disk_reopens_on_load` and `test_done_manifest_reopen_on_load_clears_post_seal_verify_stage` in `test_sync_timedb_day_raw_removal.py`.

## Operator notes

- Contract bump triggers one-time full reprocess on next startup (intentional); manual `.sync_*` delete is not required.
- Log lines: `sync_timedb: persistence contract vN active` / `persistence reset old=M new=N`.

## Overlap

- `.claude/rules/sync-timedb-archive-janitor-contract.md` - day-close timing; scheduled pass no longer accrues `DAY_CLOSE` debt.
- `.claude/rules/sync-timedb-db-before-archive-contract.md` - head-ingest gate and manifest retry semantics.
- `.claude/rules/runtime-resource-and-metrics-safety.md` - ingest/archive orchestration safety.
