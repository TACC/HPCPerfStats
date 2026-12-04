---
paths:
  - "hpcperfstats/dbload/lib/sync_timedb_archive_helpers.py"
  - "hpcperfstats/dbload/lib/sync_timedb_archive_members_coord.py"
  - "hpcperfstats/dbload/lib/sync_timedb_archive_members_store.py"
  - "hpcperfstats/dbload/lib/sync_timedb_populate_pool.py"
  - "hpcperfstats/dbload/sync_timedb*.py"
  - "hpcperfstats/tests/test_sync_timedb_archive*.py"
  - "hpcperfstats/tests/test_sync_timedb_archive.py"
  - "hpcperfstats/tests/test_sync_timedb_archive_members_store.py"
---
# sync_timedb Ingest Pool Shared I/O Coordination

Ingest pool workers must coordinate before shared sealed-archive I/O

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

When code on the ingest, archive, verify or day_close threads can read or decompress the **same daily archive** (`YYYY-MM-DD.tar`, `.tar.zst`, legacy `.tar.gz`) at once, coordinate through the in-process members store **before** local I/O.
Tests are cited as `file::name` under `hpcperfstats/tests/`.
"No direct test" marks a law that still holds but has no dedicated test; adding one is welcome.

## Trigger conditions

- Changes to `daily_archive_has_member_with_size`, `raw_stats_path_tar_append_decision`, `get_existing_archive_members_for_daily_archive`, `request_archive_members_populate_and_wait`, `execute_archive_members_populate_for_canonical`, `_populate_members_from_tar_scan`, `_populate_members_from_sealed_scan`, `populate_archive_members`, `_sealed_archive_members_via_store_or_scan`, `get_mutable_tar_authority_member_map`, `_archive_stats_files_body` or the populate pool.
- Any new lookup that streams a sealed daily archive, spawns `zstd`, or runs GNU `tar tvf` keyed by calendar day.

## Members store model

1. **Parallelism review (before merge):** ask "if N ingest threads hit the same cold calendar day, does each open the same archive?"
   If yes, the change is not complete without going through the store single-flight path below.
   Test: `test_sync_timedb_archive.py::test_ingest_sealed_single_flight_one_zstd_scan`.
2. **One in-process store:** `SyncTimedbArchiveMembersStore` holds one `_DayShard` per calendar day (its own `TimedRLock`, so distinct days do not serialize).
   Complete maps, `day_skip` and `degraded` persist in `{archive_dir}/.sync_timedb_archive_members/<day>.json`; `tar_hot`, `append_inflight`, `populate_owner`, `restore` and events stay in memory, and incomplete maps are never reloaded.
   There is no Valkey members bus; the process store is required (`require_process_archive_members_store`).
   Tests: `test_sync_timedb_archive_members_store.py::test_sticky_day_skip_survives_reload`, `test_sync_timedb_archive_members_store.py::test_degraded_survives_reload`, `test_sync_timedb_archive_members_store.py::test_ephemeral_flags_do_not_persist`, `test_sync_timedb_archive_members_store.py::test_incomplete_maps_are_not_reloaded`, `test_sync_timedb_archive_members_store.py::test_distinct_calendar_days_lock_concurrently`, `test_sync_timedb_archive_members_store_required.py::test_archive_members_client_retired_in_favor_of_store`.
3. **Per-process L1 is not dedupe:** `sync_archive_members_cache_*` (the L1 map cache) dedupes within the process only; the store's populate owner is the single-flight point.
4. **Single-flight populate:** `try_begin_populate` makes one thread the owner per `(day, identity)`; other callers block on the identity Event in `wait_for_complete`.
   `populate_archive_members` re-checks the complete map on every loop, publishes with `store_complete`, and on failure sets `degraded` and releases the owner (`finish_populate(complete=False)`).
   Completing an identity drops stale sibling identities and their events.
   Tests: `test_sync_timedb_archive_members_store.py::test_single_flight_second_waiter_does_not_scan`, `test_sync_timedb_archive_members_coord.py::test_populate_store_single_flight_and_warm_lookup`, `test_sync_timedb_archive_members_store.py::test_complete_identity_drops_stale_sibling_events_and_incomplete_maps`.
5. **Warm means complete and non-empty:** `members_cache_is_fully_warm` (`is_fully_warm`) is false for a complete empty map.
   A warm duplicate check is a point lookup (`member_match_when_warm` -> `lookup_member`), never a full-map copy.
   Tests: `test_sync_timedb_archive_members_coord.py::test_members_cache_is_fully_warm_without_full_map_copy`, `test_sync_timedb_archive_members_store.py::test_complete_members_round_trip_and_point_lookup`, `test_sync_timedb_archive_members_store.py::test_warm_lookup_across_shards`.

## Who may scan

6. **Only populate-pool threads scan:** `_populate_members_from_*` call `_ensure_populate_scan_allowed` (`may_run_archive_members_populate_scan`: `pool_kind == populate-pool`).
   `execute_archive_members_populate_for_canonical` raises `ArchiveMembersStoreUnavailableError` on `ingest-pool` and `archive-pool`; from any other thread it sets `pool_kind=populate-pool` for the call.
   Ingest and archive threads never stream a sealed archive themselves, including on a cold store, a degraded day, or with the populate pool down.
   Tests: `test_sync_timedb_archive.py::test_ingest_worker_never_streams_sealed_on_cold_store`, `test_sync_timedb_archive.py::test_ingest_worker_never_streams_sealed_when_populate_pool_down`, `test_sync_timedb_archive.py::test_ingest_sealed_path_uses_populate_not_parallel_point`.
7. **Enqueue or run:** `_enqueue_or_run_archive_members_populate` always enqueues from `ingest-pool` / `archive-pool`.
   Other callers try `reap_and_restart` on a stopped controller, enqueue when it runs, and only otherwise run `execute_archive_members_populate_for_canonical` inline (tests, CLI).
   Test: `test_sync_timedb_archive.py::test_ingest_worker_never_streams_sealed_when_populate_pool_down`.
8. **Populate pool:** `PopulatePoolController` runs `sync_archive_members_populate_pool_processes` long-lived `apply_async` loops on a `create_sync_timedb_thread_pool` pool (`[thread:populate-pool]`, no process title, no spawn).
   The orchestrator starts it before the boot discover submit, calls `reap_and_restart` each main-loop tick, and never after shutdown is requested.
   Tests: `test_sync_timedb_populate_pool.py::test_populate_pool_has_no_spawn_one`, `test_sync_timedb_populate_pool_title.py::test_populate_pool_worker_entry_no_process_title`, `test_sync_timedb_queue_orchestrator.py::test_orchestrator_starts_pools_before_boot_discover_submit`, `test_sync_timedb_queue_orchestrator.py::test_populate_pool_started_in_orchestrator`, `test_sync_timedb_queue_orchestrator.py::test_populate_reap_skipped_after_shutdown_requested`, `test_sync_timedb_populate_pool.py::test_populate_pool_reap_and_restart_replaces_dead_worker`, `test_sync_timedb_populate_pool.py::test_populate_pool_stop_joins_dead_processes`.
9. **Populate queue:** the in-process queue dedupes per calendar day (`_populate_queued`); a job whose day is ingest-hot at enqueue (`chunk_prewarm`, `populate_wait`, `populate_enqueue`) goes to the hot deque, which is drained before the cold FIFO.
   The queued-day flag clears on job completion or give-up, not on claim.
   A failed job requeues until `sync_archive_retry_max_attempts`, then drops (DE-16).
   The worker clears a `populate_enqueue` hot marker in `finally` (DE-7); a `populate_wait` marker belongs to its waiter, which clears it.
   `set_ingest_tar_hot` never lets `populate_enqueue` replace a reason already set, so the waiter's own enqueue keeps `populate_wait`.
   Tests: `test_sync_timedb_archive_members_store.py::test_dequeue_populate_prefers_hot_over_cold_without_scan`, `test_sync_timedb_architecture_contract.py::test_populate_queue_complete_clears_queued_day`, `test_sync_timedb_archive_members_store.py::test_populate_requeue_attempts_capped`, `test_sync_timedb_archive_members_store.py::test_populate_pool_clears_tar_hot`, `test_sync_timedb_archive_members_store.py::test_enqueue_keeps_waiter_populate_wait_hot_reason`.

## Ingest duplicate check

10. **Lookup order in `daily_archive_has_member_with_size`:**
    1. Sibling open tar exists: `_ensure_open_tar_readable_for_ingest_lookup`, then `get_mutable_tar_authority_member_map` (GNU `tvf`, reused while `st_size` and `st_mtime_ns` match).
       The open tar is authoritative even when the store is warm.
    2. No populate source (`daily_archive_populate_source_exists` false: no tar, no sealed): answer "not a member" with no populate enqueue or wait; `request_archive_members_populate_and_wait` and `get_existing_archive_members_for_daily_archive` return `{}`.
    3. L1 map cache, then the store point lookup when warm.
    4. Sealed-only and cold: `_member_match_via_store_or_sealed_point` -> `request_archive_members_populate_and_wait`, falling back to `wait_for_member_match`; a populate failure never becomes a local sealed point read.

    Tests: `test_sync_timedb_archive.py::test_daily_archive_has_member_prefers_open_tar_when_tar_and_sealed_exist`, `test_sync_timedb_archive.py::test_open_tar_append_merge_does_not_rescan`, `test_sync_timedb_architecture_contract.py::test_mutable_tar_authority_uses_tar_tvf_not_tarfile`, `test_sync_timedb_archive.py::test_daily_archive_has_member_no_wait_no_tar`, `test_sync_timedb_archive.py::test_concurrent_duplicate_check_avoids_parallel_tar_scans_with_store_warm`, `test_sync_timedb_archive.py::test_daily_archive_has_member_falls_back_when_populate_raises`, `test_sync_timedb_archive.py::test_sealed_member_match_does_not_nameerror_without_store`.
11. **Open tar readability on ingest:** `_ensure_open_tar_readable_for_ingest_lookup` probes the open tar first: a readable tar answers through the read-locked `get_mutable_tar_authority_member_map` even while `archive_append_inflight` is set (the probe and the map serialize with the writer, and the append re-filters existing members).
    `ensure_open_daily_tar_readable(defer_repair_while_append_inflight=True)` returns `transient_reason=append_inflight` for an unreadable tar while the day's append runs, before any salvage, repair or restore (ingest never repairs beside an append).
    That defer, `restore_in_progress` and a day_close yield raise `ArchiveOwnerDeferredError` (carries `day_token`); other transient repair defers raise `ArchiveMembersStoreUnavailableError`, and a space refusal `ArchiveSpaceDeferredError`.
    Only an open tar still unreadable after salvage, repair and sealed restore sets `day_skip` kind `open_tar_gnu_tvf_failed`.
    Tests: `test_sync_timedb_append_inflight_park.py::test_readable_open_tar_answers_member_while_append_inflight`, `test_sync_timedb_append_inflight_park.py::test_corrupt_open_tar_defers_to_append_without_repair`, `test_sync_timedb_archive.py::test_ingest_open_tar_tvf_failure_sets_day_skip_when_unrecoverable`, `test_sync_timedb_archive.py::test_ingest_membership_defers_while_daily_tar_restore_in_progress`, `test_sync_timedb_space_park.py::test_ingest_open_tar_lookup_raises_typed_space_deferral`, `test_sync_timedb_space_pressure.py::test_space_denied_restore_never_sets_day_skip`.
12. **Degraded day:** with `degraded` set and no `day_skip`, `request_archive_members_populate_and_wait` and `execute_archive_members_populate_for_canonical` clear the stale incomplete map and `degraded`, then populate again; with `day_skip` set they return `{}`.
    `_clear_stale_day_ingest_skip_if_tar_repaired` runs on populate entry before that check.
    Tests: `test_sync_timedb_archive.py::test_get_existing_archive_members_no_local_scan_when_degraded`, `test_sync_timedb_archive_members_coord.py::test_degraded_and_skip_does_not_short_circuit_clear`.
13. **Wait bound:** `wait_for_complete_members` waits up to `sync_archive_members_populate_max_seconds`, else the populate wait seconds, else 30 s, and returns `None` on timeout; `request_archive_members_populate_and_wait` then raises `ArchiveMembersStoreUnavailableError`.
    A set `day_skip` ends the wait with `ArchiveDayIngestSkipError` and no stream.
    No per-file wall deadline or timer applies to the wait (`respect_ingest_deadline` is ignored).
    Tests: `test_sync_timedb_archive.py::test_concurrent_waiters_no_zstd_after_day_skip`, `test_sync_timedb_ingest_file_timeout.py::test_ingest_populate_wait_survives_short_per_file_timeout`, `test_sync_timedb_archive.py::test_sealed_stream_timeout_no_longer_ingest_per_file`.
    `populate_archive_members` raising `ArchiveMembersPopulateStalledError` once `populate_max_seconds > 0` elapses: no direct test.
14. **Ingest drain:** every `ArchiveMembersStoreUnavailableError` is coordination, not a file defect (classified by type).
    `_drain_ingest_ready` logs `queue_orchestrator ingest defer` and requeues through `_requeue_bounded_without_attempt_bump` (counter `env_defer`, cap `sync_noprogress_escalate_after`); an `ArchiveSpaceDeferredError` under pressure parks the claim as a space dead letter, and an `ArchiveOwnerDeferredError` while `archive_day_owner_progress` reports a live owner parks it on that owner (`reason=owner_park`, held until the owner finishes or its `owner_gen` advances, never terminal); an owner defer with no live owner takes the `env_defer` bound.
    Tests: `test_sync_timedb_append_inflight_park.py::test_owner_defers_park_on_the_append_and_never_escalate`, `test_sync_timedb_append_inflight_park.py::test_owner_defer_without_a_live_owner_escalates_at_the_bound`, `test_sync_timedb_archive_members_coord.py::test_transient_ingest_archive_coordination_classifier`, `test_sync_timedb_archive_members_coord.py::test_members_unavailable_any_message_is_transient`, `test_sync_timedb_archive_members_coord.py::test_coord_defer_reaches_cooldown_not_quarantine`, `test_sync_timedb_queue_orchestrator.py::test_drain_hard_archive_unavailable_still_retries`.
15. **Day skip effect:** `raw_stats_path_tar_append_decision` turns `ArchiveDayIngestSkipError` into "no append" with a day-skip token (`need_archival=False` for that day), logged once per day; other days continue.
    Test: `test_sync_timedb_archive.py::test_raw_stats_needs_append_false_when_day_skipped`.
16. **Discover never waits on populate:** `discover_raw_needs_tar_append` answers from the open tar, L1 or a warm point lookup; cold, it answers "needs append" and enqueues populate fire-and-forget.
    Test: `test_sync_timedb_queue_orchestrator.py::test_discover_raw_needs_tar_append_cold_never_calls_populate_wait`.

## Populate source and failure classification

17. **Source:** a cold populate scans the open tar (`populate_source=tar`) whenever `YYYY-MM-DD.tar` exists, and the sealed archive only when the tar is absent.
    The sealed scan answers from the sealed member map first; a miss streams once and writes the map.
    Both censuses use GNU `tar tvf` (`_run_gnu_tvf_file_members`), not `tarfile`.
    The owner logs the source decision (inside `populate_archive_members` after `try_begin_populate`) and `INFO: populate_source=tar|sealed day=`; owner-only logging has no direct test.
    Tests: `test_sync_timedb_archive.py::test_populate_uses_tar_when_tar_exists_even_if_sealed_clean`, `test_sync_timedb_archive.py::test_populate_uses_tar_not_sealed_when_dirty`, `test_sync_timedb_archive.py::test_sealed_populate_when_tar_absent`, `test_sync_timedb_redundant_zstd.py::test_sealed_populate_answers_from_the_sealed_member_map`, `test_sync_timedb_redundant_zstd.py::test_sealed_populate_streams_and_saves_the_map_on_a_miss`, `test_sync_timedb_architecture_contract.py::test_populate_members_from_tar_scan_uses_tvf_not_tarfile`, `test_sync_timedb_architecture_contract.py::test_stream_compressed_archive_members_uses_gnu_tvf_not_tarfile`.
18. **Tar read lock:** tar populate first waits for a restore token (`wait_for_daily_tar_restore_before_populate`, bounded, WARN on timeout; no direct test), then takes the fnctl read lock in one blocking attempt (`_populate_tar_file_read_lock_wait`: `sync_archive_members_populate_max_seconds` when above 0, else `sync_archive_members_fnctl_read_lock_timeout_seconds`).
    A read-lock timeout raises `ArchiveMembersStoreUnavailableError` (transient fnctl) and never sets `day_skip`.
    Tests: `test_sync_timedb_archive.py::test_populate_tar_read_lock_wait_uses_populate_max_seconds`, `test_sync_timedb_archive.py::test_tar_populate_waits_fnctl_until_write_lock_released`.
19. **Append-inflight defer:** while `archive_append_inflight` is set for the day, `populate_archive_members` polls instead of scanning, except inside `archive_pre_append_member_lookup_context` (the append job's own lookup).
    A deferred poll logs nothing; it is counted, and the 60 s census carries `populate_deferred_append=<defers since the previous census line>`.
    Tests: `test_sync_timedb_archive.py::test_archive_append_cold_store_completes_with_inflight_first`, `test_sync_timedb_archive.py::test_f2_row5_append_inflight_defers_count_on_census`.
20. **Unreadable scan (`mark_archive_day_ingest_skip_and_raise`):** these are transient (`ArchiveMembersStoreUnavailableError`, no `day_skip`): fnctl read-lock timeout, an environment errno, a sealed archive that re-probes readable or transient, and a truncated tar while append is in flight, while a non-self hot reason is set, or while the mutable tar verifies readable.
    A truncated tar with a sealed sibling raises `prefer sealed fallback`, and `_populate_members_from_tar_scan` repopulates from the sealed archive.
    A sealed failure with a readable tar repopulates from the tar and clears `day_skip` and `degraded`.
    Only the remaining cases set `day_skip` and raise `ArchiveDayIngestSkipError`.
    Tests: `test_sync_timedb_archive_members_coord.py::test_eagain_zstd_spawn_does_not_set_day_skip`, `test_sync_timedb_archive.py::test_transient_oserror_is_not_corrupt_and_sets_no_day_skip`, `test_sync_timedb_archive.py::test_populate_members_from_tar_scan_truncated_unreadable`; the truncated-tar append, sealed-fallback and tar-fallback branches have no direct test.
21. **Day skip clear:** a stale skip clears when the authoritative archive reads again; the sealed-only re-check is age-gated by `set_at`.
    Tests: `test_sync_timedb_archive_members_coord.py::test_day_skip_clears_on_sealed_only_readable_day`, `test_sync_timedb_archive_members_coord.py::test_stale_day_skip_revalidated_and_cleared`, `test_sync_timedb_archive_members_coord.py::test_stale_flag_kept_when_gate_still_fails`, `test_sync_timedb_archive.py::test_clear_stale_day_ingest_skip_uses_members_store`.

## Archive append

22. **Append membership:** with an open tar, `_lookup_existing_members_for_archive_append` uses `get_mutable_tar_authority_member_map` (`members_source=tar_scan`), so store-only members still append.
    Without one it reads the sealed member map (`sealed_map`), else the store or populate (`store` / `sealed_stream`); with no archive on disk membership is empty and the batch bootstraps.
    A failed open-tar `tvf` is empty membership routed to repair, never a raise through the pool.
    Tests: `test_sync_timedb_archive.py::test_archive_stats_files_body_uses_open_tar_not_store_when_mutable_tar_exists`, `test_sync_timedb_archive.py::test_archive_stats_files_body_to_add_when_store_warm_no_archive_on_disk`, `test_sync_timedb_archive.py::test_raw_stats_path_needs_tar_append_when_store_warm_no_archive_on_disk`, `test_sync_timedb_archive.py::test_lookup_members_source_sealed_stream_when_tar_missing`, `test_sync_timedb_archive.py::test_archive_stats_files_body_no_raise_when_open_tar_tvf_fails_closed`, `test_sync_timedb_append_members_unavailable.py::test_append_requeues_when_open_tar_scan_returns_no_members`.
23. **Append inflight and restore:** `_archive_stats_files_body` returns `soft_requeue` (no attempt burn) when the day's `daily_tar_restore` is held, before setting `archive_append_inflight`; otherwise it sets `archive_append_inflight` before the pre-append lookup and clears it in `finally`.
    Tests: `test_sync_timedb_archive.py::test_archive_stats_files_body_soft_skips_when_daily_tar_restore`, `test_sync_timedb_archive.py::test_archive_append_soft_requeue_keeps_attempt`, `test_sync_timedb_queue_orchestrator.py::test_drain_append_soft_requeue_requeues_without_ack`, `test_sync_timedb_queue_orchestrator.py::test_drain_append_inflight_unavailable_requeues_without_attempt_bump`.
24. **Merge on append:** a successful append merges the new members into the complete map (`merge_appended_members`) and sets `skip_finalize_invalidate`; full invalidation runs only when the merge fails.
    Test: `test_sync_timedb_archive.py::test_tar_append_merges_store_without_invalidate`.
25. **Invalidation:** `invalidate_after_daily_tar_mutation` / `invalidate_daily_archive_members_cache` drop the L1 map, the mutable-tar authority entry and the store identity (`invalidate` also releases the populate owner and wakes waiters), and never touch the job-store sidecar.
    Seal, dedupe rewrite, restore and bootstrap append invalidate.
    Tests: `test_sync_timedb_archive.py::test_ensure_daily_tar_restored_invalidates_stale_store_warm`, `test_sync_timedb_archive_members_store.py::test_finish_and_invalidate_drop_unused_events_and_ephemeral_flags`, `test_sync_timedb_archive_members_store.py::test_invalidate_members_does_not_wipe_job_store`.

## Sealed-side comparisons

26. **One helper for sealed-side reads:** raw-removal validation (`validate_sealed_daily_archive_for_raw_removal`), day-close reconcile and seal-skip equivalence (`_seal_skip_existing_zst_equivalent`) read the sealed side through `_sealed_archive_members_via_store_or_scan`. The legacy gz drop, merge and unlink gate (`drop_legacy_gz_if_equivalent_to_zst`, `migrate_one_daily_legacy_gz`, `unlink_legacy_gz_verified`) need per-member sha256, so they stream both archives themselves (`stream_archive_member_digests`) on the day_close thread under a seal slot, never through the members store. The DL-3 prefix proof (`stream_member_prefix_digests`) likewise reads the archive itself, on the sealed-member-map worker under a seal slot, never through the members store or on an ingest thread.
    The ingest hot path never calls it.
    On a sealed-only day it takes the store single-flight path (one stream per day).
    Tests: `test_sync_timedb_archive.py::test_validate_sealed_uses_store_single_flight`, `test_sync_timedb_archive.py::test_seal_skip_store_single_flight_cold`.
27. **Sibling-tar exemption (data safety):** with a sibling `.tar`, the store answers from that tar (`populate_source=tar`), so a sealed-vs-tar comparison routed through the store compares the tar with itself and `reconcile_open_tar_with_sealed_zst` would delete a tar holding members the sealed archive lacks.
    With a sibling tar the helper reads the sealed member map, else streams the sealed archive directly once and rewrites the map.
    Forbidden: routing the sealed side of such a comparison back through the day's members store.
    Tests: `test_sync_timedb_archive.py::test_sealed_membership_read_not_answered_by_sibling_tar`, `test_sync_timedb_archive.py::test_validation_with_sibling_tar_uses_sealed_map_not_stream`, `test_sync_timedb_archive.py::test_reconcile_merge_tar_and_zst_only_members`, `test_sync_timedb_archive.py::test_reconcile_larger_size_wins_on_conflict`, `test_sync_timedb_archive.py::test_validate_sealed_daily_archive_fails_on_tar_gz_mismatch`.
28. **Legacy gzip compare:** both sides are direct hashing streams (no store, no snapshot reuse: name and size are not proof); a caller holding the gzip write lock passes `already_locked=True` so the gate's unlink uses `file_write_lock(..., already_held=True)`.
    Test: `test_sync_timedb_archive.py::test_drop_legacy_gz_already_locked_unlinks_under_held_write_lock`.

## Day-close cooperation

29. A day_close stage yields for a day only while that day has a live holder: `archive_append_inflight`, a populate owner thread (`archive_members_populate_owner_active_for_day`), or ingest jobs that resolve to the day.
    A leftover `ingest_tar_hot` or a complete members map is not a live holder.
    The cooperative yield check (`_hot_path_contention_reasons`) reports `ingest_tar_hot` or `populate_active`; detail lives in `sync-timedb-hot-path-janitor-lock-priority.mdc`.
    Tests: `test_sync_timedb_day_close_cooperation.py::test_hot_path_ingest_tar_hot`, `test_sync_timedb_day_close_cooperation.py::test_hot_path_populate_active`, `test_sync_timedb_day_close_cooperation.py::test_hot_path_complete_members_map_is_not_populate_active`, `test_sync_timedb_queue_orchestrator.py::test_day_close_live_ingest_or_populate_still_yields`, `test_sync_timedb_queue_orchestrator.py::test_day_close_stale_ingest_tar_hot_does_not_forever_yield`, `test_sync_timedb_queue_orchestrator.py::test_day_close_kick_set_ingest_tar_hot_does_not_forever_yield`.

## Sealed-archive CLI prewarm

30. `sync_timedb_archive.py` prewarms each chunk's days through `_prewarm_archive_members_for_sealed_chunk` -> `_prewarm_archive_members_for_days`: skip `store_warm` / `no_daily_archive`, set `ingest_tar_hot` reason `chunk_prewarm`, then `request_archive_members_populate_and_wait` (the CLI thread never streams).
    After the wait it re-resolves the identity before the warm check; a cold current identity with `archive_append_inflight` or returned members, a transient fnctl timeout, or populate-pool unavailable retries over `_FNCTL_POPULATE_RETRY_DELAYS_S` and exits through `_exit_on_archive_members_store_unavailable` only after the retries.
    Summary tokens per day: `store_warm`, `tar_populated`, `sealed_populated`, `day_ingest_skip`, `no_daily_archive`, `empty_archive`, `restore_failed`, `populate_recovering:<source>`.
    The prewarm retry and token logic has no direct test.
31. The CLI stall defer prefers `store_populate_active` over `idle_pool_ghost_inflight`, and defers `member_match_wait` while workers wait even when the day is `store_warm`.
    Tests: `test_sync_timedb_ingest_stall_diagnostics.py::test_ingest_stall_defer_store_populate_before_idle_ghost`, `test_sync_timedb_ingest_stall_diagnostics.py::test_ingest_stall_defer_member_match_wait_despite_store_warm`.

## Operator bulk invalidate

32. For many days needing cold reassessment, the host CLI `scripts/invalidate_archive_members.py` wipes `{archive_dir}/.sync_timedb_archive_members/<day>.json` only (never `.sync_timedb_job_store.json`) and then restarts the pipeline service so L1 is cold.
    `--dry-run` never unlinks or restarts, `--all` requires `--yes` unless dry-run, and `--no-restart` leaves L1 warm.
    It does not clear in-memory `ingest_tar_hot`, `archive_append_inflight` or `daily_tar_restore`.
    See `docs/how-to/operate/verify-sync-timedb.md` and `docs/reference/compose-services.md`.
    Tests: `test_invalidate_archive_members_cli.py::test_cli_all_without_yes_errors`, `test_invalidate_archive_members_cli.py::test_cli_dry_run_skips_restart`, `test_invalidate_archive_members_cli.py::test_cli_no_restart_skips_compose_restart`, `test_invalidate_archive_members_cli.py::test_cli_all_yes_no_restart_preserves_job_store`, `test_invalidate_archive_members_cli.py::test_script_help_imports_without_editable_install`.

## Overlap

- `sync-timedb-hot-path-janitor-lock-priority.mdc` — day_close yield and lock priority versus the hot path.
- `sync-timedb-anti-log-spam.mdc` — rate limits for populate defer and wait lines.
- `sync-timedb-state-machine-contract.mdc` — `day_skip`, `degraded`, `tar_hot` and populate exits (DE-6/6b/7/16/17).
- `sync-timedb-db-before-archive-contract.mdc` — DB-complete entry into `raw_stats_path_needs_tar_append`.
- `runtime-resource-and-metrics-safety.mdc` — pool health, exit codes and INI tunables outside this coordination.
- `exhaustive-error-path-analysis.mdc` — enumerate every producer before fixing one call site.
- `every-error-regression-test.mdc` — a concurrent single-flight test is mandatory for this class of bug.
- `process-title-and-pool-labels.mdc` — ingest, archive and populate workers are threads under `SyncTimedbThreadPool`.
