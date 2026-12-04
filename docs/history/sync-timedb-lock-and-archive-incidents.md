# sync_timedb lock and archive incidents

Historical record, 2026-12-04. Not maintained.

Dated production evidence that was moved out of the rule `.claude/rules/sync-timedb-lock-and-archive-contract.md` (source: `hpcperfstats/cursor-rules/sync-timedb-lock-and-archive-contract.mdc`).
The laws, symbols and regression test names stay in the rule; this file keeps the host, date and size of each incident.
Entries are grouped by the rule clause they belong to.

## Sidecar unlink protocol

- The protocol dates from 2026-10-28.
  Its production signature, appends running during a seal (`Incomplete read`, exit 27), was seen on hpcperfstats04.

## INV-COPY and check-cost tiers

- The section came from the dead-end remediation of 2026-10-26.
- hpcperfstats01 2026-12-02: 08-03 / 08-04 frozen `operator_restore_needed` while `zstd -t` passed (led to the re-read of a `failed` integrity row after `SEALED_INTEGRITY_FAILED_RECHECK_S`; regression `test_signal_killed_decompress_records_no_failed_row`, `test_stale_failed_row_with_unchanged_identity_is_rechecked`).
- hpcperfstats01 2026-11-11: an inline 2026-08-02 check stopped census and reconstruct for 5.6 h (led to the background `integrity-sweep` thread; regression `test_sync_timedb_integrity_sweep_background.py`).

## Sealed member map

- hpcperfstats01 2026-11-11: every sealed-only populate decompressed the whole day (regression `test_sync_timedb_redundant_zstd.py`).

## zstd parallelism

- hpcperfstats02 2026-11-28: a reconcile seal ran as a third multi-TB `zstd` beside two capped seals (regression `test_reconcile_seal_yields_its_day_close_slot_while_the_cap_is_full`, `test_reconcile_seal_waits_for_a_seal_slot`, `test_tar_drop_never_seals_a_day_without_its_sealed_copy`).
- 2026-11-02, hpcperfstats01: four multi-TB seals at ~50 MB/s each on a saturated shared volume freed nothing for 6+ h (regression `test_seal_yields_its_day_close_slot_while_the_seal_cap_is_full`).
- 2026-11-04: the `archive_zstd_threads` default became `4`; it was `0` -> `-T0`, which used every core per seal.
- 2026-11-02: `nice`/`ionice` were removed from every zstd.
  On a saturated shared volume the wrapper stretched multi-TB seals past nine hours while space only frees when a seal ends.

## Fail-closed unique-copy unlink, clause A

- hpcperfstats02 2025-03-20 canary: 180s read-lock timeout, `gzip_members=0` (a caller holding the gz write lock took a nested lock on the same path; fixed by `already_locked=True`).

## Membership before restore (noop sealed days)

- hpcperfstats01 2026-11-02: 07-31 and 08-02, 115-122 GB zst each, restored to 900+ GB of `.decomp.tmp` on a 98% full volume for 16.7k raw files all already sealed at the same size (led to the T0 sealed member map answer and `soft_skip reason=sealed_members_unavailable`).

## Clone append writer

- The clone writer dates from 2026-11-01.
  Production signature that motivated it: hpcperfstats01 2026-11-01, `tar -r` copied 25-50 GB batches at 18-30 MB/s (5-10 min each) and doubled the day's disk use on a 98% full XFS.

## Stale mentions dropped from the rule (operator review, 2026-12-04)

The code no longer has these names or behaviors (checked with `git grep` on 2026-12-04), so the Claude rule no longer states them.

- Supervisor blocking maintenance bullet: "`archive_maintenance_interval_seconds` is deprecated and ignored."
  No code reads or warns about the key.
- Daily `.tar` removal bullet: "janitor `TAR_DROP` debt uses `remaining_raw_by_gz`" and "never `force_remove_uncompressed_tar=True` on the janitor path" now name day close (`remove_verified_uncompressed_daily_tars`).
- Daily `.tar` removal bullet: "Legacy `_archive_maintenance_pipeline` helpers remain for tests/tooling only - not scheduled on the supervisor hot path."
  The helpers no longer exist.
- Maintenance snapshot bullet: "full `build_archive_maintenance_snapshot` on heavy scheduled maintenance passes (`reason=startup`, explicit `day_ingest_complete` when queued - not every N ingest chunks at chunk boundary), not every tick.
  Per-tick janitor work is day-scoped.
  Hints v2 (`debt_queue`, `day_phases`, `validated_days`) under `archive_dir`."
  Day close builds the day-scoped map with `allow_full_snapshot=False` and no production caller passes a maintenance snapshot.
