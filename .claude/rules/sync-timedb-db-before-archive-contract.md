---
paths:
  - "hpcperfstats/dbload/lib/**"
  - "hpcperfstats/dbload/lib/listend_db_ingest.py"
  - "hpcperfstats/dbload/lib/multiprocessing_pool_health.py"
  - "hpcperfstats/dbload/lib/sync_timedb_*.py"
  - "hpcperfstats/dbload/lib/sync_timedb_*/**/*.py"
  - "hpcperfstats/dbload/lib/sync_timedb_file_complete_ingest_mark.py"
  - "hpcperfstats/dbload/lib/sync_timedb_ingest_write_stage.py"
  - "hpcperfstats/dbload/lib/sync_timedb_sample_ingest.py"
  - "hpcperfstats/dbload/sync_timedb*.py"
  - "hpcperfstats/dbload/sync_timedb.py"
  - "hpcperfstats/dbload/sync_timedb_archive.py"
  - "hpcperfstats/listend.py"
  - "hpcperfstats/tests/test_listend_db_ingest.py"
  - "hpcperfstats/tests/test_sync_timedb_sample_ingest.py"
---
# sync_timedb DB-before-archive contract

Require DB head+tail ingest check before sync_timedb tar append or raw file removal

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

When changing ingest, archive, or raw-stats removal under `hpcperfstats/dbload/sync_timedb.py`, `sync_timedb_archive_helpers.py`, or `sync_timedb_ingest_readiness.py`, preserve the DB readiness gate.

Dated history of this contract: `docs/history/sync-timedb-db-before-archive-contract-incidents.md`.

## Mandatory behavior (when enabled)

- Default `sync_archive_require_db_ingest` is on (`conf_parser.get_sync_archive_require_db_ingest()`).
- Gate depth for host proof is always head + tail (first and last digit-leading timestamp lines). There is no sample/strided mode.
- No production path may append a raw monitor stats file to a daily `.tar` or delete that raw file from the archive tree unless `stats_file_head_ingested_in_db` returns true.
- Canonical implementation: `hpcperfstats/dbload/lib/sync_timedb_ingest_readiness.py`.

## Definition: archive/delete ready

Closed segment is archive/delete-ready when any of:

1. Durable sync_timedb file-complete mark (`sync_timedb_file_complete_ingest_mark.py`, written after successful ingest or `db_skip=full_scan`, and - only while `listend_db_ingest_enabled` is off - after a `db_skip=head_tail|tail_window`, which is the same proof case 3 accepts, so discover can read marks only via `jr.discover_ingest_is_complete` without requeueing those files every walk) - qualifies whether `listend_db_ingest_enabled` is on or off. Prefer this over head+tail I/O when the mark exists.
2. Durable zero-host ingest mark - successful ingest wrote no host rows to the DB (`stats_rows=0`; the file had host or proc lines, since a file with neither is quarantined as `empty`) and recorded a fingerprint mark under `{archive_dir}/.sync_timedb_zero_host_ingest_mark.json` (`sync_timedb_zero_host_ingest_mark.py`). The gate is host rows written, not the parser's `stats_rows_parsed` (`sync-timedb-persistence-contract.md` RC-0). `proc_data` has no `time` column - do not invent proc head/tail probes. Keep `need_archival=True` for these paths; do not clear archival marks as a substitute for gate readiness.
3. Host head+tail - only when `listend_db_ingest_enabled` is off and marks miss:
   - The first digit-leading timestamp line's hostname token has at least one `host_data` row in the same Unix second.
   - The last digit-leading timestamp line's hostname token has at least one `host_data` row in the same Unix second.
4. When `listend_db_ingest_enabled`: do not treat live-only head+tail as ready. Require file-complete or zero-host mark. Live listend never writes the file-complete mark. Weak ingest `_try_db_complete_head_tail_fast_path` / `_try_db_complete_tail_window_fast_path` return `None` when live on - fall through to duplicate-timestamp scan. See `listend-live-db-ingest-contract.md`.

- Monitor fractional seconds; do not use exact `time=` equality (Unix-second windows).
- `host` must be the hostname token from the stats file line (same field written to `host_data.host` during ingest). Do not use the archive path's parent directory name (often FQDN) for the DB lookup.
- Head and tail hosts may differ; both must pass. When head second equals tail second (tiny file), one DB probe is enough.
- Canonical probes: `read_stats_file_head_identity` + `read_stats_file_tail_identity` (EOF-backward streaming via `parse_last_timestamp_line_streaming`) + `head_timestamp_present_in_db` in `sync_timedb_ingest_readiness.py` / `sync_timedb_archive_helpers.py`.
- Limitation (live off): middle segments may be missing in DB and still pass when only the head and tail seconds are present.
- Fail closed: never-ingested / failed / incomplete host ingest without a mark still skips with manifest status `skipped_not_head_tail_ingested` (reason `not_head_tail_ingested`).
- Emergency override: `sync_archive_require_db_ingest = no` disables the gate (log once).

## Performance

- Per-path gate reads only the file head (until first digit-leading line) and a bounded EOF-backward tail (default 64KB chunks) - no full-file load.
- Append hot path: `_archive_stats_files_body` partitions mark-ready paths (file-complete / zero-host) and calls `collect_gate_identities_for_paths` only for unresolved paths - skip parallel gate-tail EOF I/O when marks already prove ready (live on or off).
- After a successful open-tar membership scan (`members_source=tar_scan`), skip the redundant pre-append `verify_tar_archive_readable` full `tar tf` (tvf already proved readability); keep repair/restore when tvf fails and keep post-append verify. Open-tar SoT unchanged (`sync-timedb-lock-and-archive-contract.md`).
- Maintenance `ready_paths` reuse `gate_identities_by_path` built from head metadata plus parallel tail reads (`collect_gate_identities_for_paths`); no strided full-file sample pass.
- Batched membership uses `sync_timedb_host_itimes.host_sampled_timestamp_seconds_all_present` for the small head+tail second sets (typically <=2 per host); overflow (cardinality cap or statement/lock timeout on wide scan) -> one batched per-second presence probe (`host_timestamp_seconds_present_batch`; per-second semantics as in the ingest duplicate scan).
- Ingest duplicate head/tail fast path: tail second membership uses `host_timestamp_second_present_in_db` (indexed per-second `exists()` + 60s TTL cache), not a wide itimes window scan.
- Wide itimes scans: windows wider than 24h are queried in non-overlapping 24h chunks; statement timeout on any chunk returns overflow without killing the ingest pool worker.
- Archive metadata discovery (head + gate-tail scans in `build_archive_maintenance_snapshot`) uses a `ThreadPoolExecutor` sized by `get_sync_ingest_pool_processes()` only (same INI/env as ingest pool cap). Long scans log begin + periodic progress (every 5000 paths or 60s when path count >= 1000).
- Path result cache keyed by `(path, mtime, size)` (TTL ~60s) for maintenance rescans.
- Archive pool workers call `close_old_connections()` at gate entry.

## Entry points (keep in sync when adding paths)

| Entry point | Gate |
| --- | --- |
| `sync_timedb.archive_stats_files` | `filter_paths_head_ingested` before `filter_files_to_add_to_archive` |
| `_parse_stats_file_payload` when `start_idx == -1` (DB-complete) | `need_archival` from `raw_stats_path_tar_append_decision` -> `daily_archive_has_member_with_size` in the archive of the file-name day (the day append routing, raw removal and the raw gate use; never the first sample's day, regression `test_db_complete_ingest_appends_to_the_file_name_day`) (DL-3 raw coverage, see below; L1 + members-store single-flight in `sync_timedb_archive_helpers.py` / `sync_timedb_archive_members_store.py`; ingest coordination order per `sync-timedb-ingest-pool-io-coordination.md`). When the sealed daily archive is unreadable, `ArchiveDayIngestSkipError` -> log once per day -> `need_archival=False` (skip tar-append duplicate-check for that calendar day; ingest continues). `ArchiveMembersStoreUnavailableError` (populate/store contract failure without day skip) is fatal - supervisor `sys.exit(1)`, not assume-append. Append dispatch still passes `filter_paths_head_ingested` |
| `classify_removable_raw_paths_for_members` / `classify_removable_raw_paths_for_daily_gz` / `classify_removable_raw_paths_for_open_tar` (`sync_timedb_archive_helpers.py`) | a path is removable only when `ingest_ready_fn` is true and the archive covers it (DL-3 raw coverage, below) |
| Orchestrator day_close (`_run_day_close_job` + `DayRawRemovalCoordinator`) | Pre-seal classify via open `.tar` (`classify_removable_raw_paths_for_open_tar`) decides what is safe to seal; post-seal tar/zst parity; `ingest_ready_fn=stats_file_head_ingested_in_db` at delete; DL-3 delete gate: the sealed member map of the current `.tar.zst` must also cover the raw file at delete time (DL-3 raw coverage, below; `delete_deferred=dl3_prefix_pending` while the prefix is unproven) (DL-2: never delete against only the mutable open tar; `sync-timedb-lock-and-archive-contract.md` INV-COPY); retryable paths requeue ingest jobs (no handoff pin set) |
| `DayRawRemovalCoordinator` async verify + day_close delete (`sync_timedb_day_raw_removal.py`) | per-day manifest `{archive_data_dir}/.sync_timedb_day_raw_removal/YYYY-MM-DD.json`; same classify contract; verify on background thread, `apply_batch_delete` on day_close thread; `on_pipeline_complete` on `phase=done`. Pre/post-seal verify skips paths in `get_quarantine_skip_paths()` (includes global `paths_pending_delete`) during classify; `apply_batch_delete` uses `_get_ingest_active_skip_paths()` or subtracts own-day `paths_pending_delete()` from quarantine when ingest helper unwired. When still ingest-active, defer delete and recheck. `phase=done` only when no closed raw remains or only terminal skips; retryable skips requeue ingest. Regression: `test_apply_batch_delete_deletes_when_only_in_paths_pending_delete`, `test_verification_complete_all_verified_deleted_retryable_skips_handoff`. |
| Production wiring | `ingest_ready_fn=stats_file_head_ingested_in_db` passed into day_close / `DayRawRemovalCoordinator` from `run_sync_timedb_queue_orchestrator` |

DL-3 raw coverage (`raw_member_coverage`, `sync_timedb_sealed_member_map.py`): an archive copy covers a closed raw file when its member key (`get_tar_member_name`) has the same size, or a larger size and a cached proof that its first `raw_size` bytes have the raw file's sha256; a smaller copy never covers. Every coverage caller uses it: `filter_files_to_add_to_archive` (skip the append), `get_verified_files_to_remove` and the classify helpers, `raw_path_in_sealed_members` (delete gate, seal unarchived-raw check, DE-35 adoption, day-close handoff `_open_tar_member_complete`) and `daily_archive_has_member_with_size`. The prefix result lives in a bounded in-process LRU (`_PREFIX_CACHE`, key archive identity, member key, raw identity) that the sealed-member-map worker fills under a seal slot, one archive pass per batch (`stream_member_prefix_digests`), never on a delete, claim or ingest path. Unknown is not covered: a delete defers and keeps the raw (`dl3_prefix_pending`), an append re-appends. A mismatch logs `WARNING dl3 prefix mismatch` once per day (`suppressed_n=`) and keeps both versions: the append stores the raw as a preservation copy `<name>.vN` (next free suffix, `preserved_copy_name`; suffix regex `PRESERVED_COPY_SUFFIX_RE`, shared by the writer, coverage and the ingest skip), and an exact-size `.vN` copy covers the raw (`raw_coverage_in_members`), so it becomes deletable and the re-append loop ends. An unreadable archive is not covered and gets no copy. Preservation copies are never ingested: the sealed-archive ingest (`_iter_sealed_daily_archive_spooled_members`, the only path that feeds archive members to `add_stats_file_to_db`) skips them and logs `skipped preserved copies day= n=` once per day, because their samples are the raw's, already in the DB before the append (the gate above). Seal dedupe keeps `<name>` and `<name>.vN` apart (distinct member keys). Coverage never replaces the DB head+tail gate: both are required before a delete. Regression: `test_raw_covered_when_archived_copy_is_prefix_extension`, `test_raw_not_covered_when_larger_copy_has_different_leading_bytes`, `test_equal_size_coverage_unchanged`, `test_prefix_check_never_reads_on_caller_path`, `test_delete_defers_while_dl3_prefix_pending`, `test_r2_raw_deleted_after_merge_where_zst_copy_won`, `test_prefix_mismatch_archives_raw_as_v2_and_raw_is_deletable`, `test_second_prefix_mismatch_archives_v3`, `test_prefix_mismatch_loop_ends_after_one_cycle`, `test_sealed_archive_ingest_skips_preserved_copies`, `test_preserved_copy_suffix_format_is_pinned`.

Out of scope for the DB gate: `remove_verified_uncompressed_daily_tars` (`.tar` only), tar dedupe/seal/recovery without raw stats paths.

## Unparsable closed raw (dead-letter quarantine)

Closed raw segments that cannot be ingested (missing head, load error, `parse_stats_lines` failure, empty dataframes) are moved off the hot tree at ingest parse failure and omitted from `build_archive_mapping` / `remaining_raw_by_gz` once quarantined. They must not disqualify janitor days indefinitely:

- Quarantine DLO: move to `{archive_data_dir}/.sync_timedb_unparsable_raw/` with manifest `{archive_data_dir}/.sync_timedb_unparsable_raw.json` via `quarantine_ingest_failed_raw_path` in `sync_timedb_archive_helpers.py` (called from `_parse_stats_file_payload` in `sync_timedb.py`). Two-phase: `shutil.move` first, then persist the manifest; rollback the move if the manifest save fails.
- What counts as a parse failure (DE-2/DE-19): only explicit input results (no initial timestamp/host, empty stats and proc_stats). Write-stage, shutdown, DB and code faults (`TypeError`/`ValueError` from our own code) are re-raised for the coordinator to retry and are never quarantined. Entries carry `failure_class` (`parse`, `empty`, `exhausted` terminal; `code_fault`, `env_<type>` restored by `restore_restorable_quarantines` at boot and on each idle reconstruct pass). A reappeared quarantined path is moved again (DE-3); destination collisions get `.N` (DE-4).
- When: synchronously in the ingest pool worker on permanent parse failure; on successful move return `ingest_ok=True` / `need_archival=False` so the supervisor does not rescan forever. On move failure keep `ingest_ok=False` for retry. Two-phase: `shutil.move` first, then persist the manifest (rollback the move if the manifest save fails) so a crash cannot leave a ghost original-path still on the hot tree while the manifest claims quarantine.
- Manifest: `reason` (`ingest_parse_failed`); optional `error_detail` for operator forensics.
- Deprecated: janitor tree scans-not used for DLO.

## Unmapped closed raw (parsable, not in mapping)

Parsable closed raw that is in no archive is a data gap and must block the seal of its day. Day close owns this check: `unarchived_raw_for_day` (`sync_timedb_day_raw_removal.py`) lists the day's raw by name before the seal, the post-delete reseal and every tar drop; the seal stage hands every closed file that neither the open tar nor the sealed member map covers (DL-3 raw coverage above) to ingest (`queue_orchestrator day_close stage_exit day=<D> stage=seal result=yielded reason=unarchived_raw n=<N>`), with no time cap. A quarantined file that the boot restore would move back into the day (`restorable_quarantine_paths_for_day`: `failure_class` `code_fault` or `env_<type>`, or a dead letter exhausted by a code fault, with its `original_path` named for the day and absent) is closed unarchived raw too, under the same coverage check and with no cap; it stays in quarantine (never handed to ingest) until `restore_restorable_quarantines` moves it back, at boot or on the next idle reconstruct pass (`boot=False`: no orphan walk, skipped while shutdown is requested or in report mode, under the quarantine manifest lock every quarantine move holds), and a terminal quarantine (`parse`, `empty`, `exhausted`) is never listed. A quarantine manifest that exists but does not load fails the gate closed (`RawGateCheckError`). A live segment named for the day (`segment_is_live`) holds the same steps (`reason=unarchived_raw_gate`) only up to a bounded hold, then takes the late path (`docs/reference/sync-timedb-state-machine.md`, raw gate). Regression: `test_sync_timedb_seal_after_full_discover.py::test_seal_yields_and_requeues_raw_that_is_in_no_archive`, `test_unarchived_raw_is_in_neither_the_open_tar_nor_the_sealed_copy`, `test_seal_refused_while_restorable_quarantine_names_the_day`, `test_sync_timedb_day_raw_removal.py::test_tar_drop_refused_for_unmanifested_raw_while_tar_exists`, `test_restorable_quarantine_of_the_day_blocks_seal_and_tar_drop`, `test_terminal_quarantine_never_blocks_the_tar_drop`, `test_unreadable_quarantine_manifest_fails_the_raw_gate_closed`, `test_idle_reconstruct_pass_restores_a_held_quarantine_without_a_boot`.

## Tar removal vs DB gate

- Append / raw delete: `stats_file_head_ingested_in_db` (when `sync_archive_require_db_ingest` is on).
- Uncompressed `.tar` unlink (day_close): `try_finish_tar_drop_if_ready` in `sync_timedb_day_raw_removal.py` unlinks only when the sealed `.tar.zst` (or `.tar.gz`) exists and `remaining_raw_by_gz_has_paths_on_disk` finds no path in the filtered map from `_remaining_raw_paths_blocking_tar_drop()` (`force_remove_uncompressed_tar=False`). Quarantine-terminal manifest entries (`skipped_quarantine`) and `get_quarantine_skip_paths()` paths intentionally left on disk do not block `.tar` unlink when manifest is `phase=done`. Verified-not-deleted non-quarantine raw and unmanifested closed raw still block, also while the `.tar` exists in `verification_complete` / `deleting` / `done` (the raw gate, `_raw_gate_paths`). Not-yet-ingested retryable paths block until ingest clears them. A deferred drop logs `tar_drop_skip day=… reason=… remaining_n=… quarantine_n=…`. Regression: `hpcperfstats/tests/test_sync_timedb_day_raw_removal.py::test_try_finish_tar_drop_quarantine_only_on_disk`, `hpcperfstats/tests/test_sync_timedb_day_raw_removal.py::test_try_finish_tar_drop_manifest_done_stale_accrual`, `hpcperfstats/tests/test_sync_timedb_queue_orchestrator.py::test_day_close_job_tar_drops_when_sealed_and_no_raw`.
- Under space pressure raw that waits only for this DB gate does not hold the `.tar`: the tar drops when the sealed member map covers every raw file left for the day (DL-3 raw coverage), no live segment holds it and tar equals zst. The raw stays until the DB gate passes. Regression: `test_pressure_drops_a_tar_whose_raw_is_all_sealed`, `test_raw_missing_from_the_zst_keeps_the_tar`.
- Raw delete/append DB gate is independent of the `.tar` filesystem gate.

## Ordering

Startup enqueues janitor debt (mtime scan) without blocking ingest. With the gate enabled, not-yet-ingested files are skipped for tar append and raw delete until a later pass after ingest catches up; they still block `.tar` removal via `remaining_raw_by_gz`.

## Tests

- Add or extend regression tests when changing gate semantics (`test_sync_timedb_ingest_readiness.py`, `test_sync_timedb_archive.py`).
- Follow `every-error-regression-test.md`.

## Overlap

- Complements `sync-timedb-lock-and-archive-contract.md` (locks, zstd seal/read, corrupt-tar recovery).
- Complements `runtime-resource-and-metrics-safety.md` for ingest/metrics paths.
- Complements `sync-timedb-archive-janitor-contract.md` (cold-path seal/raw/`.tar` and disqualification union).
- Complements `listend-live-db-ingest-contract.md` - live dual-write shares sample ingest + write stage; gate semantics when `listend_db_ingest_enabled` is on remain as above; shared write-path changes must keep listend wiring current.
