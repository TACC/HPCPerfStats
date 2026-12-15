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
# sync_timedb lock and archive contract

Keep sync_timedb lock lifecycle and archival recovery behavior consistent

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

When changing ingest/archive paths under `hpcperfstats/dbload/sync_timedb.py`, `sync_timedb_archive_helpers.py`, `sync_timedb_parsing.py`, and shared lock helpers (`hpcperfstats/dbload/lib/file_locking.py`), preserve these behavior contracts.

Dated incidents behind these clauses: [sync-timedb-lock-and-archive-incidents](../../docs/history/sync-timedb-lock-and-archive-incidents.md).

## Lock path and lifecycle

- Lock path generation must be idempotent. Re-wrapping an already-locked target must not append repeated lock suffixes (for example avoid `.fnctl.lock.fnctl.lock...` growth).

- Lock files must be removed on normal release and on error/exception paths.

- Any cleanup path that can skip unlock due to early return/exception is a defect and must be fixed in the same change.

- Sidecar unlink protocol: a flock belongs to the sidecar's inode, not its path, so deleting the sidecar while anyone can still lock it silently splits one lock into two. (1) Every acquire (`_try_open_write_lock_fd`, `file_read_lock_wait`) re-checks `_sidecar_is_current` after `flock` and retries on a replaced or missing sidecar. (2) `file_write_lock` unlinks the sidecar before it unlocks, only while the path is still its inode. (3) Every other unlink goes through `_maybe_reset_stale_lock_file` (probe `LOCK_EX|LOCK_NB`, unlink while holding it); `_remove_read_lock_sidecar` and `_stats_file_read_lock` delegate to it. Forbidden: unconditional `os.remove` of a `*.fnctl.lock`; unlock-then-unlink. Production signature: appends running during a seal (`Incomplete read`, exit 27). Regression: `test_file_locking_mutual_exclusion.py`.

- Stale sidecars: On every write/read lock acquire, a single `_maybe_reset_stale_lock_file(..., expiry_seconds=0)` removes uncontended orphan sidecars regardless of mtime (post-crash safe). Read-lock callers that use `_archive_file_read_lock_wait` / tar populate must best-effort unlink the sidecar after release (`_remove_read_lock_sidecar`) - sealed-stream populate included (parity with tar populate). Generic `file_read_lock_wait` alone still leaves the sidecar; helpers that wrap it are responsible for cleanup. A leftover daily `.tar` / sealed-sibling sidecar needs no janitor: the next acquire on that path resets it (`_maybe_reset_stale_lock_file(..., 0)` above). The only tree sweep is `DayRawRemovalCoordinator` construction, which runs `cleanup_orphan_fnctl_lock_sidecars` (expiry=0) on the day-removal manifest dir (no archive-tree walk on boot); never unlink while the flock probe fails.

- `write_lock_contended`: day-close logs this only when `try_file_write_lock` exclusive flock fails on the daily `.tar` - a live SH/EX holder. Sidecar file presence alone is not contention (`ls *.fnctl.lock` is not a lock census).

## Archival recovery and compression behavior

- If archive reads fail due to known corruption/recovery scenarios, recover from paired compressed sources when available before hard failure. Open daily `.tar` repair (canonical): append, day-close reconcile, ingest membership, and populate tar scan must call `ensure_open_daily_tar_readable` (restore lease -> `repair_truncated_daily_tar_in_place` -> `replace_corrupt_tar_from_compressed_backup`) - not duplicate inline prelude blocks. Log token: `INFO: daily_tar_repair caller=` ... `outcome=ok|restore_deferred|repair_failed`.

- Tar/zst reconcile: when open `.tar` and `.tar.zst` member maps diverge, `reconcile_open_tar_with_sealed_zst` union-merges with the shared `choose_largest_member` rule (largest size wins per member key, then the newer member mtime, then the zst copy; the same rule as the gz merge and dedupe), streaming both archives once for per-member mtime and sha256 and copying each member from its chosen source, re-seals, and drops tar only under existing janitor gates (`remaining_raw_by_gz`, `force_remove_uncompressed_tar` for operator runs only).

- Maintenance order (day_close): repair/reconcile -> dedupe -> seal -> verify -> raw delete -> tar-drop. Do not wrap `atomic_seal_tar_to_zst` in an outer `file_write_lock` (reconcile holds at most one tar lock; seal acquires its own).

- zstd parallelism: keep it bounded by `archive_seal_parallel_workers` (default 2, set 1 on a saturated shared volume) and by per-process `-T`.
  - Seal slots are process-wide: every compress a day close starts holds one. `_run_day_close_job` calls non-blocking `try_claim_seal_slot` before each `seal_dirty_daily_archives` (seal and post-delete reseal) and returns `yielded` with `stage_exit seal result=yielded reason=seal_slot_busy` when none is free, releasing in `finally`.
  - Oldest waiting day first: a refused claim is recorded in `_SEAL_SLOT_WAITERS`, and a free slot goes only to the oldest live waiter (or a claimant older than every waiter); `seal_slot reserved_for=` logs once per reserved day per refused key. Waiters leave on claim, on `drop_seal_slot_waiter` (the day_close drain, for a claim that ended without a new refusal), when the day's `.tar` / `.tar.gz` / `.tar.zst` are all gone, or on restart; never on age (`sync-timedb-no-timers.md`). The day_close fill claims the reserved day through its yield backoff (`seal_slot_reserved_for`). Census `seal_slot_waiters=` / `seal_slot_oldest_waiter=`. Regression: `test_sync_timedb_seal_slots.py` (hpcperfstats02 2026-10-19, refused 46 times while newer days sealed).
  - `reconcile_open_tar_with_sealed_zst` claims one around its DE-9 / `missing_zst` seal and raises `DayCloseYieldError(reason=seal_slot_busy)` (`stage_exit reconcile_merge result=yielded reason=seal_slot_busy`).
  - The day-close tar drop (`remove_verified_uncompressed_daily_tars`) validates with `allow_auto_seal=False` and never seals.
  - Regression: `test_reconcile_seal_yields_its_day_close_slot_while_the_cap_is_full`, `test_reconcile_seal_waits_for_a_seal_slot`, `test_tar_drop_never_seals_a_day_without_its_sealed_copy`, `test_seal_yields_its_day_close_slot_while_the_seal_cap_is_full`.
  - Threads: archive seal/restore uses `archive_zstd_threads=4` (default; the former `0` -> `-T0` used every core per seal) -> `-T4`, and the operator seal/migrate scripts default `--threads` to the same value. Ingest/populate sealed streams use `ingest_zstd_threads=4` (default) -> `-T4`. Helpers pick via `zstd_thread_count_for(archive_threads)`.
  - No `nice`/`ionice` on any zstd: on a saturated shared volume the wrapper stretches multi-TB seals while space only frees when a seal ends. Do not reintroduce a priority wrapper.
  - Legacy `.tar.gz` reads use `zstd -d --format=gzip` only.

- Parallel multi-day seal: `seal_dirty_daily_archives` collects all seal-ready days, then seals via a bounded `ThreadPoolExecutor`; per-day failures must not abort other days. Do not seal the same path from two workers.

- Per-day seal lock timeout: `_seal_one_daily_tar` catches `TimeoutError` from `file_write_lock` (same as `CalledProcessError` / `RuntimeError`) so one contended daily `.tar` does not abort the whole maintenance pass.

- Supervisor blocking maintenance retired: seal/raw/`.tar` execution runs on orchestrator day_close threads (`sync-timedb-queue-orchestrator-contract.md`, `sync-timedb-archive-janitor-contract.md` A laws). Do not restore `ArchiveJanitor` tick debt or post-chunk hygiene. Pending stats discovery uses `fdfind`/`fd -X` GNU `stat` streamed into the in-process job store (`sync_timedb_job_discover`); no GNU `find -printf` fallback and no `xargs`. Do not reintroduce Python `scandir`+`stat` tree walks for path/mtime/size/inode as the discover worker without a measured reason.

- Legacy `.tar.gz` drop (single gate): every daily `.tar.gz` may be the last copy of its members (Ranch is not a complete backup), so exactly one function removes one: `unlink_legacy_gz_verified`. Pass 1 is the caller's (for a drop, `drop_legacy_gz_if_equivalent_to_zst` streams the gz and the zst and requires, per member key, the zst's chosen copy to have the size and sha256 of the gz's chosen copy, largest per key; smaller in-archive duplicates are not required). The gate then runs pass 2 (re-streams the placed zst by path, `zstd -dc` checks every frame checksum, proves the expected members by name, size and sha256), writes the sealed member map from the pass-2 listing only, rechecks the gz identity (from before pass 1) and the zst identity (from pass 2) under `file_write_lock(gz)` then `file_write_lock(zst)`, and only then unlinks the gz. Any mismatch, error or timeout keeps the gz and logs `ERROR legacy gz kept gz= reason=` once per gz identity. The post-seal drop in `_seal_one_daily_tar` runs only after a seal that placed or kept a zst. The gate's member hashing streams use `tarfile` stream mode over `zstd -dc` (the same member hasher as the offline `.sh`), fail closed on any zstd exit, tar error or short member. Regression: `test_sync_timedb_gz_unlink_gate.py` (static AST scan of every remove/unlink/rename/replace/move/rmtree and of delete argv, runtime guard in `hpcperfstats/tests/conftest.py`, pass 2, identity recheck, map after pass 2, kill at every gate step).

- Safe decompress: `decompress_compressed_to_tar` writes to a temp tar, verifies with `tar tf`, replaces the sibling `.tar`, and never removes the compressed source (it has no unlink option): a restored `.tar.zst` is replaced only by the reseal's `os.replace`, a restored `.tar.gz` only by `unlink_legacy_gz_verified` after the reseal is verified. Do not use in-place `zstd -d --rm` on archive paths. Empty dest files (`mkstemp` size 0) are not present - `_tar_dest_is_nonempty` must reject them so restore/migrate cannot skip zstd. Regression: `test_restore_for_append_keeps_compressed`, `test_restored_gz_dropped_only_through_gate`.

  - Ingest isolation (DE-45): `_decompress_to_path` releases the thread's DB backends (not inside `atomic`) before zstd and trims the output page cache each progress poll (`_RestoreOutputCacheTrim`: `sync_file_range(SYNC_FILE_RANGE_WRITE)` starts write-back of the newly written range without waiting for completion (it may block on queue admission), then DONTNEED of the range whose write-back an earlier poll started, never past the first page `mincore` still finds resident; no `fdatasync`). This applies to every restore (append `off`, day-close `finish`, prewarm `growth`, corrupt-tar replace). Restore lease, verify, `os.replace`, space and DB gates are unchanged. Regression: `test_decompress_releases_db_connections_before_zstd_starts`, `test_cache_trim_starts_writeback_then_drops_written_back_range`, `test_cache_trim_never_advances_past_dirty_range`, `test_cache_trim_bounded_per_tick_and_never_past_current_size`, `test_cache_trim_is_a_noop_when_page_cache_hints_disabled`, `test_progress_hook_called_once_per_poll_only_while_child_runs`.
  - Shutdown stop: once the process shutdown flag is set, the restore decompress, its `tar tf` verify and the day_close seal compress stop (process group killed, `SubprocessStopped`, not a `RuntimeError`); a stopped restore keeps its partial `.decomp.tmp` (none of the delete-on-failure paths runs) and no new restore starts, a stopped seal removes its `.tar.zst.tmp`, and the caller requeues with no attempt bump (`docs/reference/sync-timedb-state-machine.md`, shutdown stop). Regression: `test_drain_stops_inflight_restore_and_seal`, `test_seal_stops_on_shutdown_and_removes_tmp`, `test_stopped_restore_requeues_without_attempt_bump`.
  - Fail-closed unique-copy unlink (A-D): never unlink the only production `.tar.gz` / `.tar.zst` / open `.tar` until a verified replacement exists.

  - A - a `.tar.gz` is unlinked only by `unlink_legacy_gz_verified` (see Legacy `.tar.gz` drop). Forbidden: any other `os.remove` / `os.unlink` / rename over a gz, and `zstd --rm`. A caller holding the gz write lock passes `already_locked=True` so the drop and the gate skip a nested lock on the same path (symptom without it: 180s read-lock timeout, `gzip_members=0`).

  - B - `decompress_compressed_to_tar` / wait-owner / `_run_owned_restore`: size-0 dest is not success (`_tar_dest_is_nonempty`).

  - C - `replace_corrupt_tar_from_compressed_backup`: restore to `.rebuild.tmp` then `os.replace`; never unlink `tar_path` before replacement. Keep corrupt tar when restore fails.

  - D - day-close `tar_drop` requires a truthy `post_seal` return (`bool(run_post_seal_verify_sync(...))`); False or exception blocks drop. After `raw_delete`, if remaining raw is gone and `.tar.zst` is still missing, same-job reseal + re-verify before drop. Prefer `try_finish_tar_drop_if_ready` when sealed sibling exists. `phase=done` + sealed dual must not forever-yield on append/handoff before tar_drop (04 class). `phase=done` + verified-not-deleted must reopen delete inside `apply_batch_delete` (02 class). Do not change `raw_delete` order. Temps/locks/sidecars are exempt.

- Fail-closed append: when a sealed sibling exists but `.tar` is missing, abort append if decompress/restore fails; never create a new tar while `.tar.zst` / `.tar.gz` is present. Existence sampling and the append (`clone_append`, see Clone append writer below; never `tar -c` / `tar -r`) run inside `file_write_lock`. `replace_corrupt_tar_from_compressed_backup` must not return `True` when sealed siblings remain and `.tar` is still absent. `_archive_stats_files_body` must return `False` (not raise through the archive pool) when restore fails so the supervisor retries on a later chunk; call `ensure_daily_tar_restored_for_append` immediately before each append attempt.

- Membership before restore (noop sealed days): `_archive_stats_files_body` must resolve `existing_members` via the members store / sealed stream before decompressing a sealed daily archive when sibling `.tar` is missing. Compute `filter_files_to_add_to_archive` first; if `to_add==0`, return success with `skip_finalize_invalidate` without decompress and without full mutable `tar_scan`. Restore / decompress only when `to_add>0`. Log `members_source=sealed_map|store|sealed_stream|tar_scan` accurately (do not label store-backed populate as `tar_scan`). Sealed-only days answer from the T0 sealed member map first (`sealed_members_lookup`, `members_source=sealed_map`); an empty answer from the store / sealed stream with no valid map is unproven, never "every file is new": `soft_skip reason=sealed_members_unavailable` + bounded requeue, no restore. Regression: `test_sealed_only_append_uses_sealed_member_map_and_skips_restore`, `test_sealed_only_append_requeues_when_membership_is_unproven`, `test_sealed_only_append_restores_when_map_lacks_the_file`.

- Sealed census / sealed extract (GNU tar): `_stream_compressed_archive_members` and sealed ingest iterators (`iter_sealed_daily_archive_member_*`) must use GNU `tar tvf` / `tar -x` (via `_run_gnu_tvf_file_members` + `_extract_member_copies`, one `tar -x -T <list>` pass per archive) - not Python `tarfile` / `_open_tarfile_for_read`. `tarfile` remains recovery + writer only (`tar_members_recoverable_via_tarfile`, dedupe rewrite, the clone writer's header build and logical-end walk).

- Open-tar authority (mutable `.tar` present): when sibling `YYYY-MM-DD.tar` exists, `_lookup_existing_members_for_archive_append` and `daily_archive_has_member_with_size` / `raw_stats_path_tar_append_decision` must use `get_mutable_tar_authority_member_map` (GNU `tar tvf` via `_run_gnu_tvf_file_members`, bypassing a warm members-store/L1 map). Populate census (`_populate_members_from_tar_scan`) uses the same GNU `tvf` helper under `_populate_tar_file_read_lock_wait`. Log `members_source=tar_scan` on append jobs. When a warm members-store map disagrees with the open tar for batch paths, log `archive_append open_tar_store_divergence` and call `invalidate_after_daily_tar_mutation` (`reason=open_tar_divergence`). Store/sealed fast paths remain for sealed-only days (no sibling `.tar`). After this process appends, `update_mutable_tar_authority_after_append` stores the post-append size, mtime, and members in that map and the next lookup reuses it while `st_size` and `st_mtime_ns` match (`members_source` stays `tar_scan`, so the pre-append `tar tf` stays skipped); `invalidate_mutable_tar_authority_members` still drops the map for seal, restore, dedupe, failed merge, and external mutation. After a successful append, `verify_tar_archive_readable` runs only when `st_size` did not grow; the repair path is unchanged. Regression: `test_archive_stats_files_body_uses_open_tar_not_store_when_mutable_tar_exists`, `test_raw_stats_path_needs_tar_append_when_store_claims_but_open_tar_missing`, `test_lookup_members_source_tar_scan_when_mutable_tar_exists`, `test_open_tar_append_merge_does_not_rescan`, `test_open_tar_cache_hit_skips_pre_append_verify`.

- No archive on disk (new-tar bootstrap): when no sibling `.tar` and no sealed path exist (`daily_archive_populate_source_exists` false), L1/store member maps must not suppress append or ingest `need_archival` - `get_existing_archive_members_for_daily_archive` returns `{}`, `daily_archive_has_member_with_size` returns false, and `_append_to_tar` creates the archive (clone writer: `.atomic.` temp + hard link) when `to_add>0`. Regression: `test_get_existing_archive_members_empty_when_no_archive_despite_l1`, `test_archive_stats_files_body_to_add_when_store_warm_no_archive_on_disk`, `test_raw_stats_path_needs_tar_append_when_store_warm_no_archive_on_disk`, `test_archive_stats_files_creates_new_tar_when_missing`.

- Seal shrink guard: `atomic_seal_tar_to_zst` never replaces an existing `.tar.zst` whose member key (`get_tar_member_name`) the tar lacks or holds at a smaller size; it returns `SEAL_NEEDS_MERGE` and logs `WARNING seal guard: tar lacks existing zst members missing_members= sample= zst= -> reconcile_merge` once per (zst, tar) identity. Day-close maps it to `seal_guard_merge` (yield backoff plus an attempt bump) and the refusal records the tar in `_SEAL_GUARD_MERGE_DUE`, so the next claim runs `reconcile_merge` even when `skip_merge_remaining_raw` is set. The seal decides the guard from the zst's members itself (map, else one stream), so an invalid sealed map never blocks it or burns an attempt. The merged tar is proven by pass 1 (`chosen_set_mismatch` on the merge tmp before its `os.replace`) and the placed zst by pass 2 after the seal (the tar is kept for that seal); a mismatch is `seal_guard_merge_verify_failed` (both files kept, ERROR once), and a guard trip after this claim's merge is `seal_guard_after_merge` (ERROR, dead letter at once). The byte-sum refusal stays. A refused seal skips the post-seal gz drop. Regression: `test_reseal_missing_zst_member_becomes_union_merge`, `test_seal_guard_trips_on_smaller_tar_copy`, `test_reseal_superset_tar_does_not_merge`, `test_seal_guard_route_runs_merge_despite_skip_merge_remaining_raw`, `test_seal_guard_trip_after_merge_dead_letters`, `test_seal_guard_invalid_map_decides_without_map`, `test_seal_guard_merge_kill_at_every_step`.

- If archival batching/chunking behavior changes, keep recovery semantics deterministic and test-covered.

- Daily `.tar` removal (scheduled): after seal, unlink `YYYY-MM-DD.tar` only when `build_remaining_raw_stats_by_daily_gz` reports no closed raw stats paths for that day (every archive maintenance pass: seal -> verified raw removal -> gated `.tar` removal). Require tar + sealed archive (`.tar.zst` or legacy `.tar.gz`) integrity validation before unlink.

- Daily `.tar` removal: day close (`remove_verified_uncompressed_daily_tars`) uses `remaining_raw_by_gz` (no closed raw for day) and validation hints; never `force_remove_uncompressed_tar=True` on the day_close path.

- Maintenance snapshot: day close never builds a full `build_archive_maintenance_snapshot`; it uses the day-scoped closed-raw map (`build_remaining_raw_for_daily_tar` with `allow_full_snapshot=False`), memoized within one day_close job. Do not rescan the raw tree between seal, raw removal, and `.tar` removal within one day-close pass.

- Idempotent seal: `atomic_seal_tar_to_zst` skips recompress when the tar and zst member maps match and `zstd -t` of the kept zst passes; the old zst is tested only on that skip path (a changed tar is resealed and the new file gets its own `zstd -t`), and a missing tar returns without reading the zst. `_seal_skip_existing_zst_equivalent` returns `(skipped, zst_members)`; `atomic_seal_tar_to_zst` evaluates skip once per attempt (optional `skip_result` from async DAY_CLOSE) and reuses `zst_members` for the shrink guard instead of rescanning zst inside `file_write_lock`. Zst member maps use `_sealed_archive_members_via_store_or_scan`.

- Dedupe invalidates members cache: successful `dedupe_tar_keep_largest_file_per_member` (including janitor/async pre-seal dedupe) must call `invalidate_after_daily_tar_mutation` so L1/store member maps match the rewritten `.tar`.

- Restore from sealed invalidates members cache: successful `decompress_compressed_to_tar` (all wrappers: `ensure_daily_tar_restored_for_append`, corrupt replace, gated prewarm restore) must call `invalidate_after_daily_tar_mutation` twice - `reason=tar_restore_pre` on the compressed path before `os.replace` (drop sealed / corrupt-tar identity keys) and `reason=tar_restore` on the restored `.tar` after replace (and optional sealed unlink). Sealed membership is untrusted; do not leave warm sealed+`tar=None` members-store maps that can skip populate. Failed decompress must not invalidate.

## INV-COPY and check-cost tiers (dead-end remediation)

- INV-COPY (DL-0): at every instant every byte of every closed raw file exists in (a) the raw file, (b) a sealed `.tar.zst` member proven by the sealed member map (name + size, keyed by the zst identity; a larger copy only with the cached DL-3 prefix proof), or (c) an open `.tar` whose identity has not changed since the member was confirmed. A destructive operation proves another holder at that moment; a stored manifest status is not proof.

- Check-cost tiers. T0 = `stat` / dict lookup (identity, manifest, `sealed_members_lookup`); T1 = seek-based GNU `tar tf/tvf/tvR` on an uncompressed tar (cached by identity); T2 = full decompress (`zstd -t`, `zstd -dc | tar tf`).
  - Destructive gates use only T0/T1, with one exception: the legacy gz unlink gate (`unlink_legacy_gz_verified`), whose pass 1 and pass 2 are T2 reads of one day's gz and zst, run once per day by the `migrate_legacy_gz` stage under its single flight and one seal slot, or once per seal of a day that still has a gz (the post-seal drop in `_seal_one_daily_tar`). The stage's entry predicates (`legacy_gz_stage_case`: existence checks, the sealed member map, a GNU `tvf` of a kept tar) stay T0/T1.
  - T2 otherwise runs only at seal (on the new file), in the single background map rebuild (`request_sealed_member_map_rebuild`) and the DL-3 prefix pass on the same worker (under a seal slot, one pass per archive identity), and in the A18 integrity sweep.
  - The A18 integrity sweep (`sealed_integrity_sweep_once`) checks one archive per idle reconstruct pass, on a single-flight daemon `integrity-sweep` thread so a multi-hour check never blocks the reconstruct-coordinator (regression `test_sync_timedb_integrity_sweep_background.py`). It does one read per check: the member stream (`zstd -d -c | tar tvf`, rc=1 on any zstd error) verifies every frame checksum, so there is no separate `zstd -t` pass.
  - Only a stream a child judged bad records `failed`. A signalled child, `OSError` / `TimeoutError` / `MemoryError` is inconclusive: no row, rate-limited WARN, retried later. A `zstd` SIGPIPE after a clean `tar` is a complete read, since GNU `tar` exits 0 only past the end-of-archive marker, and its listing is compared with the expected members as usual (regression `test_trailing_bytes_after_eoa_record_an_ok_row`, `test_second_tar_past_eoa_fails_against_the_sealed_map`).
  - A `failed` row is re-read after `SEALED_INTEGRITY_FAILED_RECHECK_S` even with an unchanged identity (regression `test_signal_killed_decompress_records_no_failed_row`, `test_stale_failed_row_with_unchanged_identity_is_rechecked`).
  - Regression: `test_delete_gate_never_spawns_zstd`, `test_validation_with_sibling_tar_uses_sealed_map_not_stream`.

- Sealed member map: `atomic_seal_tar_to_zst` writes `{daily_dir}/.sync_timedb_sealed_members/<day>.json` after `zstd -t` passes; `_sealed_archive_members_via_store_or_scan` answers from it with a sibling tar (one stream refreshes a missing/stale map), and sealed-only populate (`_populate_members_from_sealed_scan`) answers from it before streaming; a populate stream on a miss saves the map (regression `test_sync_timedb_redundant_zstd.py`).

- Raw delete (DL-2/DL-3): `_apply_batch_delete_body` deletes a `verified` raw only when the current sealed map covers it (`raw_member_coverage`: same size, or a larger copy of the same key whose first `raw_size` bytes have the raw's sha256, proven by the sealed-member-map worker under a seal slot and cached by archive identity, member key and raw identity; `sync-timedb-db-before-archive-contract.md` DL-3 raw coverage); no valid map -> `delete_deferred=sealed_copy_unproven` + one background rebuild; an exact-size `<name>.vN` preservation copy (stored after a prefix mismatch) also covers it; prefix not proven yet -> `delete_deferred=dl3_prefix_pending` (raw kept); a member the open tar covers (appended after the last seal) -> `delete_deferred=reseal_pending` (raw kept; the seal stage reseals it, DE-42); member absent, smaller or mismatched in both with no copy yet -> reset to `skipped_not_in_archive` (the append then stores the copy). The prefix pass is the worker's T2 (or T1 seek in an open tar), never the delete path's.

- No destructive restore (DL-1): `replace_corrupt_tar_from_compressed_backup` restores only when every readable-prefix member of the corrupt tar (T1 `tvf`) is in the sealed map, and renames the old tar to `<tar>.pre-restore.<ts>` (removed after post-seal parity) instead of overwriting.

- Readability tri-state (DE-29): `probe_tar_archive_readability` -> `readable` / `corrupt` / `transient` / `missing`. Only `corrupt` may repair, restore, salvage or set `day_skip`; `transient` (EAGAIN/ENOSPC spawning, signal-killed child, environment errno in stderr) defers. A sealed path is probed with `zstd_compressed_archive_pipe_rc` (`decompress -c | tar tf -`), whose exit codes fold through the same `_gnu_tvf_pipeline_rc` (in `zstd_cli.py`) as the integrity sweep: `tar` rc 0 plus a decompressor SIGPIPE is readable (bytes past the end-of-archive marker are never read); `tar` failure plus SIGPIPE is `corrupt`; any signal-killed child is `transient` (the bool `zstd_compressed_archive_pipe_readable` counts both as not readable). Regression: `test_sync_timedb_zstd_pipe_trailing_bytes.py`, `test_sealed_probe_maps_the_pipe_code_to_a_state`.

- Copy-and-verify salvage (DE-11/DE-23): `salvage_truncated_tar_prefix` cuts a truncated open tar at the previous member's data end (never at the reported pax header block), after backing up and sha256-verifying `[C, S)`; post-cut `tar -tvR` must list exactly the kept members at size `C + 1024`, else the tail is written back byte-identically. Interrupted salvages are committed or undone by `recover_interrupted_salvage`. No valid prefix + no sealed copy -> `.tar.corrupt.<ts>` (never delete); with a sealed copy the DL-1 restore handles it. Backups stay until post-seal parity (`remove_salvage_backups_after_parity`).

- Append rollback (DE-23): the clone writer never writes below the old logical end, so a failed append truncates back to it (exact old size when the old tail was zeros); a killed append is undone from its journal (see Clone append writer). Raw files are only read, so the batch is redone on requeue.

- Rewrites (DL-5): union rebuild and dedupe replace the tar only when the new member names are a superset of the live tar's under the write lock (`_rewrite_keeps_source_member_names`). Post-seal tar drop re-checks the tar identity under the lock (DL-4). Compress yield removes only temp outputs (DL-8).

- Unreadable zst (DE-9): reconcile classifies `seal_from_tar`; before it compresses, the seal classifies the unreadable sealed file with `probe_tar_archive_readability` (`zstd -dc | tar tf -`, so a zstd-valid file holding a truncated tar is `corrupt`; `zstd -t` alone passes it). `corrupt` renames it to `.zst.corrupt.<ts>` under the zst lock (never overwrite; aborts if its identity changed since the probe) and reseals from the tar; `readable` or `transient` (a signalled child) aborts with no compress. Regression: `test_zstd_valid_zst_holding_a_truncated_tar_reseals_from_tar`, `test_transient_zst_probe_aborts_the_seal_before_compressing`, `test_sealed_probe_maps_the_pipe_code_to_a_state`.

- Space admission (A16): `archive_space_admit` gates seal, restore, union rebuild, union extract (`union_extract`), sealed-ingest spool extract (`ingest_spool_extract`), repair, salvage and the dedupe copy against `sync_archive_min_free_bytes`, and under space pressure refuses all of them but the seal; a denial is `env:ENOSPC` (defer), never a failure or `day_skip`.

## Clone append writer

Daily-tar appends go through `clone_append` (`sync_timedb_tar_clone_append.py`) only; there is no `tar -r` and no pax convert (extract + recreate) anywhere. Reason: `tar -r` copies whole batches slowly and doubles the day's disk use on a nearly full volume.

- Members: pax header (`tarfile` `PAX_FORMAT`; name = `get_tar_member_name`, mode, uid/gid/uname/gname, float mtime, pax `size` above 8 GiB) with a reader-ignored pax `comment` sized so member data starts on a 4 KiB boundary; data `FICLONERANGE`-cloned from the raw file; 512 padding; 1024-byte EOF. Works on any base format (GNU, ustar, pax), so giants never need the archive rewritten.

- Truncate first: the tar is truncated to its logical end (header walk, never file size) before writing. XFS clones a source's partial last block only at the destination EOF; skipping the truncate silently copies every member onto a GNU-padded tar (`test_clone_append_onto_gnu_b20_tar_clones_every_member`).

- Copy fallback: `CLONE_FALLBACK_ERRNOS` (EXDEV, EOPNOTSUPP, EINVAL, ENOTTY, ENOSYS) switch the rest of the batch to a `dd` copy under `run_subprocess_with_progress` (tar growth = progress, `stage=tar_append_copy`, idle kill -> rollback -> `tar append idle stall`). Never copy in-process: a hung in-process copy is not noticed. The clone ioctl and the commit fsync stay in-process (metadata-sized).

- Commit protocol: (1) under the lock `recover_interrupted_append`; (2) write `<day>.tar.append_journal` = `{old_end, old_size, st_dev, st_ino, tail_sha256}` durably (`.atomic.` temp, fsync, `os.replace`, dir fsync) before touching the tar; (3) truncate, write members, EOF; (4) fsync the tar; (5) unlink the journal + dir fsync = commit. Any exception in 3-4 rolls back and drops the journal; a failed rollback keeps the journal.

- Recovery: `recover_interrupted_append` truncates only a tar whose `st_dev`/`st_ino` and pre-append tail hash match the journal (else `stale`: journal dropped, tar untouched); an unreadable journal moves to `.corrupt.<ts>` and the tar is left to the readability repair. It runs at orchestrator startup (`recover_all_interrupted_appends`, before pools start), first thing under every daily-tar write lock (append, corrupt replace, tar drop, salvage, repair, union rebuild, reconcile drop, dedupe, both seal sites, restore replace; pinned by `test_tar_write_lock_holders_recover_journal_first`), and in the scratch sweep (recover-then-remove, no idle age, same day guards and locks).

- Working files: the journal (above), its `.atomic.*` write temp and a new tar's `.atomic.*<day>.tar` temp (both `WRITE_TEMP_RE`, removed after the idle limit). Nothing else; no list files, part files or staging dirs. `hps_pax_convert_*` stays in `STAGING_DIR_RE` only to sweep old residue.

- Space: `_append_batch_need` reserves `take * CLONE_HEADER_BYTES` when `clone_capable(tar, first raw)` (process-cached `O_TMPFILE` clone probe; raw on another device is never capable), else raw bytes. Under space pressure a clone append to an existing open tar (or a new tar) is the only append that runs; sealed-day restores (append, day close, ingest) and copying appends wait until pressure ends, and `archive_space_admit` refuses every op but `seal`. Without pressure, appends that need a sealed-day restore are capped at one in flight, behind every no-restore batch (DE-44), and none starts while any day waits for a seal slot (`live_seal_slot_waiter_count() > 0`; waiters whose files are gone are pruned first); a restore already running finishes (DE-46). Regression (`test_sync_timedb_space_pressure.py`): `test_append_batch_need_clone_capable`, `test_clone_days_append_under_pressure`, `test_pressure_selects_only_clone_appends_to_existing_tars`, `test_pressure_refuses_every_day_close_and_ingest_restore`, `test_pressure_refuses_tar_rewrites_but_not_the_seal`; `test_append_restore_held_while_a_day_waits_for_a_seal_slot` (`test_sync_timedb_queue_orchestrator.py`).

- Telemetry: `archive_job_done … appended= cloned= copied= write_s=` (same single line).

- Regression: `hpcperfstats/tests/test_sync_timedb_tar_clone_append.py` (roundtrip, alignment, GNU b20 base, copy fallback, hung-copy idle kill, giant mixed format, rollback, journal/stale/corrupt/orphan recovery, SIGKILL at every commit step, salvage of a clone-written tar), `test_sweep_recovers_then_removes_append_journal`, `test_orchestrator_startup_recovers_journals`, `test_tar_drop_removes_append_journal`, `test_append_batch_need_clone_capable`.

## Day-close cold path (queue orchestrator)

- Entry point: In-process job-store day_close jobs leased by `run_sync_timedb_queue_orchestrator` (`_run_day_close_job`). Cap inflight with `sync_day_close_max_inflight`. Do not restore `ArchiveJanitor` / `sync_timedb_archive_janitor.py`.

- Pipeline order (canonical, loss-safe): repair/reconcile -> pre-seal verify -> dedupe -> seal -> post-seal verify -> raw remove / validate -> `.tar` drop; `allow_auto_seal=False` on raw removal when using `DayRawRemovalCoordinator`. Seal tries `_seal_skip_existing_zst_equivalent` before compress; at most one compress per day per attempt.

- Legacy gz stage (`migrate_legacy_gz`): the daily-dir scan enqueues a day with a `.tar.gz` and no `.tar` as `<day>.tar` (days in day_close dead-letter cooldown are skipped). `_day_close_migrate_legacy_gz` runs at job entry, after the live-ingest yield and the seal quiet check and before `day_close_is_complete` and `disk_remaining_raw`, only on a `legacy_gz_stage_case` day (T0/T1). In order: `archive_seal_parallel_workers < 2` yields `seal_workers_below_2` (logged once, rate limited) so normal seals never stall; `_BOOT_FULL_DISCOVER_PENDING` yields; `daily_tar_janitor_mutation_should_defer(phase="migrate_legacy_gz")` yields to the hot path; closed raw for the day hands off to `no_tar_handoff` unless every raw file is a gz member at a size >= its own (one gz listing under the slot, negative cache per gz identity and raw set); the process-wide single flight (`migrate_single_flight`) and one seal slot (`seal_slot_busy`); strict `archive_space_admit` for the gz size (plus the zst size when a zst exists; denial `env:ENOSPC`); then `try_file_write_lock(<day>.tar)` with `recover_interrupted_append`, then `try_file_write_lock(<day>.tar.gz)`, the day marked sealing for the whole block (contended -> `write_lock_contended`). Every yield requeues with backoff and no attempt bump. `converted` / `dropped` / `merged` continue the job; `legacy_gz_kept` (gate refusal) and `legacy_gz_fail` are `_DAY_CLOSE_YIELD_BUMP_OUTCOMES`: yield backoff plus an attempt bump, bounded by the dead-letter cooldown.

- Seal quiet period: every seal and reseal (seal stage, post-delete reseal, reconcile DE-9/`missing_zst`, `migrate_legacy_gz`) runs only on a seal-quiet day (`jr.day_seal_wait_reason`; `sync_seal_quiet_hours`, default 24; no bypass, also under space pressure; user decision 2026-12-10). The stamp is `SyncTimedbJobStore.note_day_appended`, called only by `_drain_append_ready` for `ArchiveAppendOutcome.appended > 0`; a missing stamp falls back to the open tar mtime and is pinned. A waiting day is never a seal-slot waiter. Regression: `test_sync_timedb_seal_quiet_period.py`. Never set `force_remove_uncompressed_tar=True` on the production path.

- Hot wins flock: day_close defers/yields via `sync_timedb_day_close_cooperation` when ingest/populate needs the tar (`sync-timedb-hot-path-janitor-lock-priority.md`). Path-level recheck before `os.remove`.

## Required tests when behavior changes

- Queue orchestrator + day_close: `test_sync_timedb_queue_orchestrator.py`, `test_sync_timedb_architecture_contract.py` (B-09 predicates), regression battery (`sync-timedb-change-regression-gate.md`).

- Extend/add focused tests around:

  - lock path normalization/idempotence

  - lock file cleanup after success and exceptions

  - bulk stale `*.fnctl.lock` cleanup (safe removal vs active holder)

  - archive recovery/fallback paths

  - zstd thread-count selection (`archive_zstd_threads` -> `-T4` default for archive paths; `ingest_zstd_threads` -> `-T4` default for ingest) and parallel seal worker cap

  - parallel multi-day seal isolation (one day's failure does not abort others)

  - safe decompress, fail-closed append, membership-before-restore noop sealed skip, seal shrink guard, scheduled `.tar` removal

  - archive finalize/prune throttled zombie reap

  - seal `TimeoutError` isolation during multi-day maintenance

  - day_close: seal quiet rule, remaining-raw empty, path-level delete recheck, yield vs hot path

## Overlap

- Complements `runtime-resource-and-metrics-safety.md` (resource limits) and `pipeline-metrics-e2e-maintenance.md` (pipeline-level regression coverage).

- Complements `sync-timedb-db-before-archive-contract.md` - head-timestamp DB `exists()` gate before raw stats tar append or filesystem removal (when `sync_archive_require_db_ingest` is enabled).

- Complements `sync-timedb-archive-janitor-contract.md` - A cold-path laws (B tick retired) and `sync-timedb-queue-orchestrator-contract.md`.
