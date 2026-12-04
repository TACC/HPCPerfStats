# sync_timedb queue orchestrator incidents

Historical record, 2026-12-04. Not maintained.

Dated incident evidence moved out of the rule `.claude/rules/sync-timedb-queue-orchestrator-contract.md`
(source `hpcperfstats/cursor-rules/sync-timedb-queue-orchestrator-contract.mdc`). Each entry names the
law row it came from; the law itself stays in the rule.

## Streaming submit

- Since 2026-10-29 the walker pipeline is `fd | sort | tr` (oldest first); the walk listing took about 2 s for 732k files before the first enqueue.

## Ingest score order (2026-10-28)

- 2026-10-28: the old `LEASE_CONFLICT_SCORE_PENALTY = SCORE_STRIDE` summed into 100-270-day offsets on hpcperfstats04, persisted in the snapshot, flattened ~110k queued files to three score-days and held every day-close at the live-ingest gate.

## Seal failure visibility (2026-10-28)

- 2026-10-28, hpcperfstats04: seven zstd exit-27 seal failures on 08-22/08-23 logged `stage=seal result=ok` and no cause.

## Handoff open-tar check once per batch (2026-10-28)

- Before 2026-10-28, every path re-probed a 27-46 GB tar and logged `handoff fail` (hpcperfstats04: 132k lines for 51k paths).

## Seal deferred while raw is not in the tar (2026-10-28)

- 2026-10-28, hpcperfstats04: 08-22/08-23 sealed seconds after `handoff_to_ingest n=4147/20938`; zstd read a growing tar: `Incomplete read`, exit 27.
- Before the empty-listing fix, 09-18 on hpcperfstats04 (manifest `done`, 0 raw, tar 10541 vs zst 10526 members) deferred every claim and failed `post_seal_verify` forever.

## Dead archive scratch sweep (2026-10-29)

- 2026-10-29: sweep added. Production signature: 94 GB of `merge.tmp` from Aug/Sep on hpcperfstats04.
- 2026-11-11: boot sweep added. On hpcperfstats01 a restart left 219 GB of minutes-old `.zst.tmp` from killed seals on a full volume.

## Full-archive rediscover (2026-10-29)

- 2026-10-29, hpcperfstats04: 732k raw files on disk; the full walk at the next restart found ~25k never-ingested files and reopened 64 days.
- 2026-10-31, hpcperfstats01: the boot whole-archive walk left no `seen=` line, every later windowed walk logged `seen=0`, and 1.44M raw files waited for the 6 h walk.

## Seal waits for the boot whole-archive walk (2026-10-29)

- 2026-10-29, hpcperfstats04: 09-22, 09-28, 09-29 and 10-06 resealed minutes after the walk reached c102-004/c102-005.

## Seal checks for unarchived raw (2026-10-29)

- 2026-10-29, hpcperfstats04: 08-27 waited 14+ min at `stage_enter seal` while the check used `build_day_scoped_closed_raw_by_gz`.
- Before the check, the seal saw only raw the manifest and queues knew about (hpcperfstats04 2026-10-29: 08-25 sealed and deleted 9464 raw files with 189 never-queued files still on disk, then restored, appended and resealed).

## Reconcile merges, the seal stage seals (2026-10-30)

- 2026-10-30. Production signature: hpcperfstats02, 09-11 (322 GB) resealed by reconcile while its appends soft-requeued `open_tar_members_unavailable` for the whole compress, then needed a second full seal.

## Sealed-only reclassify reads the zst (2026-10-30)

- 2026-10-30. Production signature: hpcperfstats02, day close restored 09-04 and 09-06 (300-600 GB each) to reclassify a few raw files.

## Space pressure freezes growth (2026-10-30; freeze 2026-11-11)

- 2026-10-30: space pressure added. 2026-11-11: growth freeze; the restore slot and the one-day append hold were removed.
- Production signatures: hpcperfstats02 2026-10-30 (97% full, 300-600 GB restores for appends); hpcperfstats01 2026-11-11 (clearing 2T ended pressure; parallel restores expanded eight sealed days, ~1.9T of tar for 151G of zst, in hours).

## Day-scoped closed-raw walk is shared (2026-11-02)

- 2026-11-02, hpcperfstats01: 1.4M raw files; 05-01 / 06-20 / 06-22 / 06-26 held four of eight slots ~10 h behind `_DAY_SCOPED_CLOSED_RAW_COLLECT_LOCK`.
- 2026-11-26, hpcperfstats01: eight clean zst-only days held every slot ~30 h at `stage=complete_check` behind this walk (DE-35 adoption).

## Discover hands over oldest first (2026-10-29)

- 2026-10-29, hpcperfstats04: the walk streamed in host-directory order; 50k queued files across 08-16..10-29, 56 days restoring/appending/resealing every batch.
- 2026-10-29, hpcperfstats04: the boot snapshot plus 377 hot files held the queue over the cap, one eviction per file never made room, and the ~313 oldest files, 189 of them for 08-25, were counted as queued and silently dropped.

## Discover classify cost (2026-10-29)

- 2026-10-29: the oldest-first walk classified ~7 files/s; py-spy of the discover thread showed 2 of 3 samples in `get_mutable_tar_authority_member_map` re-listing the 21 GB 08-25 open tar (appends kept changing it) and 1 in `stats_file_head_ingested_in_db`.
- 2026-11-02 (sealing tar), hpcperfstats01: 647 waits / ~11 h on 07-31.
- 2026-11-11 (unreadable open tar), hpcperfstats01: `2026-10-14.tar` `Unexpected EOF` killed every oldest-first whole-archive walk at that day.

## Open-tar member scan failure is not an empty tar (2026-10-29)

- 2026-10-29: `get_mutable_tar_authority_member_map` used to cache `{}` under the tar's size+mtime, so every later append treated all its files as new until the tar changed.
- hpcperfstats04: `to_add=2`, 60 s write-lock wait, `append fail err=TimeoutError` mid-seal; the same job after the seal had `to_add=0`.

## Boot discover

- 2026-08-25, hpcperfstats03: 13h `[main]` sealed `populate_source=*`, zero ingest-pool.

## Discover bg Lock

- 2026-08-26, hpcperfstats03: py-spy idle on the nested lock acquire under submit; discover LIST LLEN=1; fill never starts.

## Discover subprocess stderr

- 2026-11-11, hpcperfstats01: raw deletes failed every census recount and whole-archive walk.

## Ingest recycle pause

- Stuck-cohort recycle added Sep-29.

## Append fill skip

- 2026-11-02, hpcperfstats01 07-31: a submitted batch for a sealing day waited the 60 s read lock and soft-requeued on a loop, 325 rounds.

## RSS-pressure admission gate (2026-10-25)

- 2026-10-25. Evidence: 30% and 15% roofs on a 128g cgroup (`test_runs/phase2/OVERNIGHT_NOTES.md`).

## Non-blocking day_close slot

- 01 2026-09-25 (H19 seal after skip_merge): `stage_enter seal` hang on remaining find after `skip_merge append_idle_remaining_raw`.
- 01 2026-09-26 (H19 post-seal after skip_merge): seal exit then hang before `post_seal_verify`; 02: `raw_delete` / `tar_drop skip remaining_raw` hang.
- 04 2026-09-24 (H22): H24 deployed + empty stage_enter with sticky day_close=cap was hang on get_day/manifest prefix.

## INV-NEG (dead-end remediation, 2026-10-26)

- INV-NEG (dead-end remediation) dates from 2026-10-26.

## Progress report

- 2026-11-15: census showed `ingest=60/0 ... fill_block=claim_none` from the tick that drained the queue.

## Stale mentions dropped from the rule (operator review, 2026-12-04)

The code no longer has these names or behaviors (checked with `git grep` on 2026-12-04), so the Claude rule no longer states them.

- Summary-table Streaming submit row: "never wait for full find to finish before first enqueue". Since the walker became `fd | sort | tr` (2026-10-29) the first enqueue waits for the sorted listing.
- Store inflight capacity row: the counter name "`catchup_used`" is `catch_used` in the code.
