# sync_timedb stall signatures

This page lists the `sync_timedb` log lines, census tokens, sidecars and thread titles that show whether ingest, archive and day_close make progress.
It is for operators and developers reading pipeline logs; the checks that use them are in [Verify sync_timedb after a deploy](../how-to/operate/verify-sync-timedb.md).

Every token is a literal from the code at `HEAD`; `...` stands for fields left out.

## Census sidecars

The orchestrator keeps its census on disk, not in Valkey.
An empty job-store snapshot does not mean the site is caught up: reconstruct predicates over disk and the database decide that.

| Path                                                    | Holds                                                                        |
| ------------------------------------------------------- | ---------------------------------------------------------------------------- |
| `<ARCHIVE_DIR>/.sync_timedb_job_store.json`             | Job-store snapshot: ingest, append, discover and day_close queues and leases |
| `<ARCHIVE_DIR>/.sync_timedb_archive_members/<DAY>.json` | Members-store map, skip and degraded state for one day                       |
| `<ARCHIVE_DIR>/.sync_timedb_zero_host_ingest_mark.json` | Zero-host ingest marks for the archive and delete DB gate                    |
| `<ARCHIVE_DIR>/.sync_timedb_last_exit.json`             | Last-exit record of the orchestrator process (below)                         |
| `<DAILY_DIR>/.sync_timedb_sealed_integrity.json`        | Sealed-archive integrity sweep results, one row per checked day              |
| `<DAILY_DIR>/.sync_timedb_tar_salvage/`                 | Truncated-tar salvage backups; empty after post-seal parity                  |

`<ARCHIVE_DIR>`: `[PIPELINE] archive_dir`; `<DAILY_DIR>`: `[PIPELINE] daily_archive_dir`.
`<DAY>`: the calendar day `YYYY-MM-DD`.

Each integrity row holds the day's `status`, the `.tar.zst` identity it checked and `checked_at`; a failed row adds the readable and expected member counts and `action=reseal_from_tar` (an open tar exists, day_close reseals) or `action=operator_restore_needed`.
A row is failed only when the check judged the stream: `zstd` or `tar` exited non-zero on its own, or a clean stream did not list the expected members.
A `zstd` SIGPIPE after `tar` exited clean is a judged stream: GNU `tar` exits 0 only after it read the end-of-archive marker, so the bytes `zstd` was still writing lay past it; the listing is compared with the expected members as usual, so a second archive past the marker fails against the sealed member map.
A check that never judged it (a signal-killed `zstd` or `tar`, the read-lock wait timeout, another `OSError`, `MemoryError`, an environment errno in stderr) writes no row and logs `WARN: sealed integrity sweep inconclusive path= err=`, at most once per day per `SEALED_INTEGRITY_INCONCLUSIVE_RETRY_S` with `suppressed_n=`; the day stays unchecked and goes behind the other due days for that interval.
The sweep checks a failed day again once its `checked_at` is older than `SEALED_INTEGRITY_FAILED_RECHECK_S`, even when its identity is unchanged, so a failed row that stays failed was confirmed again within that interval.

### Last-exit record

`.sync_timedb_last_exit.json` is a JSON object with `schema_version` (4; records with 1, 2 or 3 are still read), `state`, `process_id` (uuid4 hex), `pid`, `boot_id`, `started_at`, `stopping_at`, `signal`, `code`, `reason`, `error_type` (the exception class name of an `error` exit, else null), `stall_reason` (the reason a stall watchdog gave for the exit, else null), `stall_detail` (the exception class and first 200 characters of the message, whitespace turned into `_`, when a caught exception set `stall_reason`, else null; update_metrics only), `drain_s` and `exited_at`.
Only the orchestrator writes it, inside its `archive_dir` flock, through a temp file and `os.replace`, while it holds the single-writer lock `.sync_timedb_last_exit.lock`; a process that finds the lock busy writes nothing and logs `WARN: queue_orchestrator last_exit lock busy path= action=not_recording` once:

| `state`    | Written when                                                                                                                                  |
| ---------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| `running`  | The flock is held at boot                                                                                                                     |
| `stopping` | The main loop first sees the shutdown flag, before the drain                                                                                  |
| `exited`   | The orchestrator returns or raises; `code`/`reason` are `143 shutdown`, `143 boot_interrupted`, `2 db_unavailable`, `1 error` or `0 run_once` |

The next boot grades the record it finds (`LastExitSidecar.classify` in `hpcperfstats/dbload/lib/daemon_last_exit.py`, with the sync_timedb reasons in `sync_timedb_last_exit.py`) and prints the grade on its `boot_ready` line:

| `previous_exit=` | Record found                                                                                                             |
| ---------------- | ------------------------------------------------------------------------------------------------------------------------ |
| `clean`          | `state=exited`; `exit_code=`, `exit_reason=` and `drain_s=` come from it                                                 |
| `drain_killed`   | `state=stopping` with no `exited` after it: the stop budget ran out during the drain (for example a plain `podman stop`) |
| `crashed`        | `state=running`: the process died with no shutdown flag (OOM kill, SIGKILL)                                              |
| `none`           | No file, or one that fails validation                                                                                    |

The file is not a registered persistence sidecar: it validates itself, so a persistence contract reset leaves it alone.
`--jid` runs and exits before the flock never touch it.
A failed write logs one `WARN: queue_orchestrator last_exit write failed path=... state=... err=...` per process and never blocks the exit.

## Thread titles and log prefixes

Each long-lived thread sets the title `sync_timedb.py [thread:<ROLE>]` and the log prefix `[sync_timedb:thread:<ROLE>]`.
The kernel keeps only the first 15 bytes of a thread name, so `ps -L` shows `sync_timedb.py` for every thread; count roles from log prefixes.
The process title stays `sync_timedb.py [main]`.

The roles are `SYNC_TIMEDB_THREAD_ROLES` in `hpcperfstats/dbload/lib/sync_timedb_roles.py`:

| Role                                        | Work                                                                     |
| ------------------------------------------- | ------------------------------------------------------------------------ |
| `main`                                      | Orchestrator main loop, boot and shutdown                                |
| `ingest-coordinator`                        | Ingest fill, claims and ACKs                                             |
| `ingest-pool`                               | Raw file parse and ingest                                                |
| `ingest-write-pool`                         | Database write stage                                                     |
| `append-coordinator`                        | Daily tar append jobs                                                    |
| `archive-pool`                              | Archive thread pool the append jobs run on                               |
| `archive-seal`                              | Seal of a daily tar to `.tar.zst`                                        |
| `archive-validation`                        | Legacy `.tar.gz` validation workers                                      |
| `archive-discovery`                         | Stats-file head metadata reads                                           |
| `populate-pool`                             | Members-store populate from the daily tar or sealed file                 |
| `reconstruct-coordinator`                   | Idle reconstruct passes, census and progress lines                       |
| `day-close-coordinator`                     | Claims day_close jobs                                                    |
| `day-close`                                 | day_close workers                                                        |
| `day-raw-removal`                           | Thread-name prefix of the day raw removal session executor (no log role) |
| `day-raw-removal-verify`                    | Day raw removal verify and delete passes                                 |
| `sealed-map-rebuild`                        | Sealed member map rebuild worker                                         |
| `integrity-sweep`                           | Sealed-archive integrity sweep                                           |
| `discover-bg`                               | Background discover walk                                                 |
| `gz-gate-stream-watch`                      | Progress watchdog of a legacy `.tar.gz` member stream                    |
| `job-store-persist`                         | Only writer of the job-store sidecar                                     |
| `sidecar-persist-file_complete_ingest_mark` | Write-behind writer of the file-complete ingest mark sidecar             |
| `sidecar-persist-zero_host_ingest_mark`     | Write-behind writer of the zero-host ingest mark sidecar                 |
| `sealed-archive-pool`                       | Manual `sync_timedb_archive.py` CLI only, not run by supervisord         |

Shared libraries set four more roles (`EXTERNAL_THREAD_ROLES`): `daily-tar-restore-renew` (lease renewal during a sealed-to-tar restore), `hps-log-drain` (log drain), `idle-pool-recover` (idle pool recovery) and `worker` (pool worker processes, log prefix `worker:<POOL>`).

`<ROLE>`: one of the roles above, for example `[thread:populate-pool]`; a pool thread name can carry an index (`ingest-write-7` belongs to `ingest-write-pool`).
`queue_orchestrator thread_start role=<ROLE>` logs once per role per process, the first time a thread of that role starts, so roles that start only under load (pools, day-close workers, writers) log it later than boot.
Threads of the `listend.py` and `update_metrics.py` pools never log it.

## Orchestrator summary lines

`queue_orchestrator boot_ready` logs once per process, right after `boot discover submitted`, when boot holds the flock, the pools are up and the first discover walk is queued:

| Token                                                      | Meaning                                                                                                                               |
| ---------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| `archive_dir=`, `pid=`, `process_id=`, `flock=held`        | The archive this process owns, its PID and the `process_id` of its last-exit record                                                   |
| `build=`, `abi=`, `gil=`, `codon=`                         | Image commit from `build_identity.json` (`unknown` when missing), interpreter ABI (`cp314t`), GIL state `1`/`0`, `enabled`/`disabled` |
| `pool=`, `hot_cap=`, `catchup_cap=`, `day_close_max=`      | Ingest pool size, its two bands and the day_close worker cap                                                                          |
| `seal_quiet_h=`, `remediation=`                            | `[PIPELINE] sync_seal_quiet_hours` and the effective remediation mode                                                                 |
| `job_store=`                                               | `present` (snapshot found), `reconstructed` (a persistence reset removed it) or `absent`                                              |
| `jobs=`, `days_incomplete=`, `leases_stolen=`              | Queued jobs loaded, days with queued or in-flight ingest or append, dead-owner leases stolen                                          |
| `discover_submitted=`                                      | Boot discover identities newly queued                                                                                                 |
| `persistence_reset=`                                       | `1` when the persistence contract reset the registered sidecars at this boot                                                          |
| `previous_exit=`, `exit_code=`, `exit_reason=`, `drain_s=` | The graded [last-exit record](#last-exit-record); `-` when unknown                                                                    |

The first boot on a fresh archive shows `job_store=reconstructed persistence_reset=1`.

`queue_orchestrator progress day=` prints omit-zeros day counters every `PROGRESS_REPORT_INTERVAL_S`:

| Counter                                                                  | Meaning                                                                                                        |
| ------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------- |
| `discover=`, `unresolved_day=`, `skip_complete=`                         | Discover outcomes; `unresolved_day=` files have no resolvable day, `skip_complete=` files are already complete |
| `ingest=`, `ingested=`, `db_skip=`, `timeout=`, `fail=`, `soft_requeue=` | Ingest outcomes                                                                                                |
| `archive=`, `append_drop=`                                               | Append outcomes                                                                                                |
| `gate_skip=`, `ingest_handoff=`                                          | Gate skips and handoffs to ingest                                                                              |
| `dc_run=`                                                                | A day_close slot is busy, including a long pre-seal verify                                                     |
| `complete=`                                                              | Day finished: filesystem complete on a seal-quiet day (`[PIPELINE] sync_seal_quiet_hours`)                     |
| `incomplete_raw=`                                                        | Closed raw remains; the day is requeued, not acknowledged                                                      |
| `deferred_quiet=`, `yielded=`, `verify_failed=`                          | day_close dropped because the day is not seal-quiet, yielded cooperatively, or failed verify                   |
| `gz_migrated=`, `gz_merged=`                                             | Legacy `.tar.gz` converted or dropped, or union-merged (`migrate_legacy_gz`)                                   |
| `reconcile=`, `dedupe=`                                                  | `reconcile_merge` and `dedupe` stages ran                                                                      |
| `sealed=`, `raw_delete=`, `tar_delete=`                                  | Seal ok exit (also the reseal after a raw delete), raw delete, tar drop                                        |
| `dead_letter=`, `attempt_bump=`, `requeue_noprogress=`                   | Dead letters, attempt bumps and no-progress requeues                                                           |
| `reconstruct_enq=`, `incomplete_seen=`                                   | Reconstruct found incomplete days                                                                              |
| `populate_wait=`, `populate_degraded=`                                   | A waiter marked the day hot for members-store populate; the day's members shard marked degraded                |

Day-close identities are full daily tar paths, and `day_close=4/61` on a census line is inflight over queued jobs, not a day count.

`queue_orchestrator status` prints every `PROGRESS_REPORT_INTERVAL_S`.
It always prints `ingest_hot=` and `ingest_catchup=` as `<INFLIGHT>/<QUEUED>`, even idle (`ingest_hot=0/0`, `ingest_catchup=0/0`).
It also prints `orphan_inflight=` (store inflight of a kind that is not busy), `<KIND>_q_delta=`, `oldest_day=` and `oldest_age_s=`; the per-kind `<KIND>=<INFLIGHT>/<QUEUED>` ratios, `busy=` and `fill_block=` are on the census line only.
Its daily archive backlog tokens come from one name-only listing of `<DAILY_DIR>` and print even when 0 (absent means the directory could not be listed):

| Token              | Counts                                                                            |
| ------------------ | --------------------------------------------------------------------------------- |
| `days_open=`       | Days that still have a `.tar` or `.tar.gz` (a finished day keeps only `.tar.zst`) |
| `days_seal_quiet=` | Open days that are seal-quiet (`[PIPELINE] sync_seal_quiet_hours`)                |
| `open_tar=`        | `.tar` without `.tar.zst`                                                         |
| `dual_tar_zst=`    | `.tar` with `.tar.zst` (a seal not yet finished by tar drop)                      |
| `tar_gz=`          | Legacy `.tar.gz` files                                                            |

The `fill_block=` values below appear on the census line while the fill submits nothing.
Do not grep `ingest_hot` alone as a stall probe.

| `fill_block=` value                                   | Fill failure                                           |
| ----------------------------------------------------- | ------------------------------------------------------ |
| `claim_none`                                          | No claimable ingest job                                |
| `skip_missing`, `skip_reband`, `skip_fp`, `skip_lock` | Path missing, re-banded, fingerprint changed or locked |
| `band_cap`                                            | Hot or catch-up band at its cap                        |
| `submit_err`                                          | Submit raised                                          |
| `skip_rss_pressure`                                   | Tree RSS at the roof (`rss_hold`)                      |

`queue_orchestrator census` prints every 60 seconds:

- `<KIND>=<INFLIGHT>/<QUEUED>` per kind and `busy=`.
- `total_ingested=`: successful ingests with rows written since process start, including `0`, excluding `db_skip`.
- `total_completed=`: every successful ACK since process start, including `db_skip` and other archive-complete outcomes.
- `codon_slot_occ=<HELD>/<N>` when the Codon bridge is on, and `fill_block=` while set.
- `uptime_s=` (seconds since process start) and `census_gap_s=` (seconds since the previous census line, `-` on the first).
- `total_day_complete=`, `total_tar_delete=`, `total_dead_letter=`, `total_gate_skip=`, `total_ingest_handoff=`: process-lifetime totals of the matching day counters, dated or undated; window resets never clear them.
- The health tokens below, and `populate_deferred_append=` (populate polls deferred by an append in flight since the previous census line).

| Token                                                                | Meaning                                                                                                                                                                                                                                                                                                                                                           |
| -------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `coord_idle_s=ingest:<S>,append:<S>,day_close:<S>`                   | Seconds since each coordinator loop last iterated; a value that only grows is a hung coordinator                                                                                                                                                                                                                                                                  |
| `dc_stage=<DAY>:<STAGE>:<AGE_S>:<IDLE_S>`                            | Oldest running day_close stage: its age and the seconds since its last heartbeat; `-` when no stage runs                                                                                                                                                                                                                                                          |
| `dead_letter=<LIVE>/<TERMINAL>`                                      | Dead letters in the job store, live and out of cycles                                                                                                                                                                                                                                                                                                             |
| `persist=<NAME>:<AGE_S>[:<ERR>],...`                                 | Per write-behind writer: seconds a write has been owed (`0` while clean) and the error type of a failing write; `persist=-` with no writer                                                                                                                                                                                                                        |
| `codon_respawn_n=`                                                   | Codon worker respawns since boot                                                                                                                                                                                                                                                                                                                                  |
| `sealed_map_q=`                                                      | Sealed member map rebuild items queued or running                                                                                                                                                                                                                                                                                                                 |
| `populate_q=<PENDING>/<RUNNING>`                                     | Members-store populate requests                                                                                                                                                                                                                                                                                                                                   |
| `integrity=<OK>/<FAILED>/<UNCHECKED>/<OLDEST_S>`                     | Sealed archives by integrity result at the last sweep call, and the age of the oldest current check (`-` with none); `integrity=-` until the first sweep call                                                                                                                                                                                                     |
| `seal_slot_waiters=<N> seal_slot_oldest_waiter=<DAY>`                | Days refused a seal slot and still waiting, and the oldest of them (`-` with none); the next free slot goes to that day                                                                                                                                                                                                                                           |
| `seal_quiet_wait=<N>`                                                | Days the last daily-dir scan did not enqueue because they are not seal-quiet; absent when 0                                                                                                                                                                                                                                                                       |
| `raw_gate_held=<N>`                                                  | Days whose seal or tar drop a live segment named for the day holds (`stage_exit seal result=yielded reason=unarchived_raw_gate`); each hold ends when the segment goes idle, or with `day_close raw_gate expired day= n= reason=max_hold\|space_pressure held_s=`                                                                                                 |
| `append_writers=<N>/<CAP> parked=<M> restoring=<R> restore_held=<H>` | Append batches in flight and the writer cap, claims parked in the day lists, in-flight batches whose tar still needs its sealed-day restore (at most `APPEND_RESTORE_SLOTS`), and the restore batches the last dispatch pass held because a day waits for a seal slot (`restore_held` above 0 with `seal_slot_waiters` above 0 is the expected hold, not a stall) |

Each day_close stage enters through one stage mark, and long stage loops (seal, dedupe, merge and migrate yield polls, day raw removal verify and delete) heartbeat it; the worker's entry is cleared when its job ends, also on error.
A seal of the `seal` stage or the post-delete reseal also beats its day from a watcher thread whenever its I/O grew since the last look: the temp `.zst` size, or the read and write bytes of the seal thread or of a `zstd` or `tar` child process it started.
So a healthy multi-hour equivalence scan or compress keeps `<IDLE_S>` small, and a seal whose reads and writes stop shows a growing `<IDLE_S>`.
A rising `<IDLE_S>` on a stage that is still running is a hung stage; a large `<AGE_S>` with a small `<IDLE_S>` is a long stage that is progressing.

A rising `total_completed` means files complete even when `ingest=0/0` or `total_ingested` is frozen during `db_skip` catch-up.
A frozen `total_completed` with `ingest=0/0` is idle ingest.
A restart resets every census counter and total to 0; `uptime_s=` falling between two lines shows it.
An ingest-zero window between `stuck_cohort_recycle` and `ingest pool recycled via pause protocol` is the recycle join.

`<KIND>`: `ingest`, `append`, `discover` or `day_close`; `<INFLIGHT>`, `<QUEUED>`, `<HELD>`, `<N>`: counts.

Periodic discover rescans log `queue_orchestrator discover seen=... ingest=... append=... day_close=... skipped=...`; the boot pass logs the same tokens as `queue_orchestrator boot discover seen=`.

The ingest pool splits into a hot band and a catch-up band: `hot_cap = (2 * pool) // 3` and `catchup_cap` takes the rest (`ingest_band_slot_caps`; 64 slots give 42 and 22).

## Ingest lines

| Line or token                                                                                                       | Meaning                                                                                                                                                                                                                      |
| ------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ingest file path=... outcome=... elapsed_s=... timeout_s=... ingest_ok=... archive=... db_skip=... size_bytes=...` | One line per file                                                                                                                                                                                                            |
| `parse_elapsed_s=`, `postgres_s=`, `elapsed_s=`                                                                     | Parse time, ORM write time, total wall time                                                                                                                                                                                  |
| `ingest per-file timeout`                                                                                           | Budget expired; includes `size_bytes=` and `bytes_per_s=`; the file soft-requeues (`outcome=timeout`)                                                                                                                        |
| `idle_stall`, `advancing=false`, `tar append idle stall`                                                            | Heartbeat stopped for `[PIPELINE] sync_ingest_stall_idle_s`; the file soft-requeues                                                                                                                                          |
| `ingest fill empty deep_queue`                                                                                      | Local inflight is zero but the score map is deep; with `fill_block=`, `stats=`, `hot_used=`, `catch_used=`                                                                                                                   |
| `ingest fill under-capacity`                                                                                        | Inflight below the pool, deep map, fill submitted 0; same tokens                                                                                                                                                             |
| `queue_orchestrator ingest defer` with `transient defer open-tar repair during append_inflight`                     | The open tar needs a repair while the day's append runs; the claim parks on the append (`dead_letter ... reason=owner_park`) and is readmitted when that append finishes or the next one starts; a readable tar never defers |
| `queue_orchestrator dead_letter readmit n= gone=`                                                                   | Dead letters re-admitted after their `cycle` / `readmit_at` cooldown or owner park; `gone=` entries dropped because their raw file left disk                                                                                 |
| `ACTION_REQUIRED kind=dead_letter_terminal ERROR: queue_orchestrator dead_letter terminal`                          | day_close dead letter out of cycles; operator action                                                                                                                                                                         |
| `stuck_cohort_recycle`                                                                                              | Census `oldest_inflight_s` past `[PIPELINE] sync_ingest_stuck_inflight_recycle_s` (default `3600`) recycled                                                                                                                  |
| `DEBUG: file_complete_ingest_mark recorded`                                                                         | Only with `[DEFAULT] debug`; the `outcome=ingested` line reports the file at INFO                                                                                                                                            |
| `ERROR: write-behind write failed name=... fail_n=... err=...`                                                      | A sidecar write keeps failing; retries back off (`interval_s * 2**min(fail_n, MAX_BACKOFF_EXP)`), one line per writer per `interval_s` with `suppressed_n=`; census `persist=` names the writer                              |
| `zero_host_ingest_mark recorded`                                                                                    | Zero-host mark written for the DB gate                                                                                                                                                                                       |
| `not_head_tail_ingested`, `skipped_not_head_tail_ingested`                                                          | DB gate: head or tail seconds not yet in `host_data`                                                                                                                                                                         |
| `daily_tar_repair caller=<CALLER> outcome=ok`                                                                       | Truncated open tar repaired before ingest; `open_tar_gnu_tvf_failed` logs once per day                                                                                                                                       |

`<CALLER>`: `ingest_membership`, `populate_tar_scan` or an `append_` caller.

Long ingest, tar and zstd work logs progress as `progress stage=... advancing=true|false idle_s=... metric=bytes|lines|members`; `idle_s` counts seconds since the last progress, and liveness alone never resets it.
Per stage and path, `advancing=true` logs at the start and end of the work and at most once per `_PROGRESS_ADVANCING_LOG_INTERVAL_S` in between; `advancing=false` logs at most once per `_PROGRESS_LOG_MIN_INTERVAL_S` on its own clock (`sync_timedb_progress_io.py`), so a stall shows without waiting for the advancing interval.

With `[PIPELINE] sync_ingest_telemetry = yes`, `ingest file path=` lines add parse-stage tokens (`lock_s`, `decode_s`, `feed_s`, `proc_merge_s`, `hw_df_s`, `proc_df_s`, `build_df_s`, `delta_s`, `collapse_normalize_s`, `collapse_host_sum_s`, `collapse_ccm_s`, `collapse_gpu_s`, `collapse_concat_s`, `collapse_sort_s`, `collapse_s`, `arc_s`, `concat_s`, `start_s`, `chunk_setup_s`, `take_cols_s`, `heap_release_s`, `jid_invalidate_s`, `stages_sum_s`, and `parse_unaccounted_s` = `parse_elapsed_s - stages_sum_s - postgres_s`), write tokens (`orm_materialize_s`, `orm_bulk_prep_s`, `batch_iter_s`, `write_setup_s`, `db_execute_s`, `db_commit_s`, `copy_s`, `conflict_insert_s`), `overlap_headroom_s` and `orm_rows`.
Every line carries `host_insert_arm=` and `proc_insert_arm=`.
`scripts/measure_pipeline_ingest_rate.py` reads them and prints `decision_next_dense=`, `dense_tier_top_parse_hold=`, `decision_next=` and `mid_tier_name=`; a tier needs `_MID_TIER_MIN_SAMPLES` files, `telem_incomplete_re_soak` means the phase samples are missing, and `parse_unaccounted_investigate` flags a large residual.
Size tiers are `lt_8mib`, `8mib_64mib`, `64mib_1gib`, `1_4gib` and `ge_4gib`; `decision_next=write_timescale_path` fires when `postgres_frac` is high.

## Memory admission lines

| Line or token                                                                       | Meaning                                                                                                                                                      |
| ----------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `queue_orchestrator rss_hold rss_mib=... limit_mib=... inflight=<N>`                | Tree RSS at the roof (`[PIPELINE] sync_process_tree_rss_limit_cgroup_pct` of `memory.max`); admission pauses, at most one line per 30 s with `suppressed_n=` |
| `queue_orchestrator rss_release rss_mib_before=... rss_mib_after=... limit_mib=...` | Nothing in flight and RSS over the roof, so one `gc.collect()` and `malloc_trim` ran; a small gap means the heap is live                                     |
| `skip_cgroup_headroom`, `skip_budget`, `skip_file_cache_pressure`                   | Admission skipped under cgroup, budget or file-cache pressure; never a `dead_letter` reason                                                                  |
| `file_cache_cgroup_pct=`, `file_cache_cfg_mib=`, `file_cache_ok=`, `file_mib=`      | File-cache gate census when `[PIPELINE] sync_cgroup_admit_max_file_cache_cgroup_pct` (default `60`) is above 0                                               |
| `admit_alone`, `alone_progress=`                                                    | With nothing in flight, one ingest or append is admitted despite pressure                                                                                    |
| `sync_timedb_mem_telemetry:`                                                        | Memory telemetry lines when `[PIPELINE] sync_timedb_mem_telemetry = yes`                                                                                     |

A sustained `rss_hold` with `inflight=0`, or with `inflight` not falling, is a gate bug: an idle pool always admits.
A small `rss_release` gap means you raise the roof percentage or lower `[PIPELINE] sync_ingest_pool_processes`; with `[PIPELINE] sync_ingest_malloc_trim_after_file = no`, holds are expected.

## Archive and day_close lines

A day_close job runs its stages in this order (`DAY_CLOSE_STAGES`), each logged as `stage_enter` and `stage_exit` with `stage=`:
`migrate_legacy_gz`, `complete_check`, `disk_remaining_raw`, `pre_seal_verify`, `wait_on_ingest`, `reconcile_merge`, `dedupe`, `no_tar_handoff`, `raw_delete_pre_seal`, `seal`, `post_seal_verify`, `raw_delete`, `tar_drop`.
A job skips stages that do not apply to its day, and a yield ends the claim at the current stage.

| Line or token                                                                                                                                      | Meaning                                                                                                                                                                                                                                                                                                                                                      |
| -------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `INFO: archive_job_done day=... outcome=... tar_bytes=... members_source=... mapped=... to_add=... appended=... cloned=... copied=... write_s=...` | One line per append job                                                                                                                                                                                                                                                                                                                                      |
| `cloned=` equal to `appended=`, `copied=0`                                                                                                         | Reflink clone append; `copied>0` means the copy fallback ran (no reflink on that filesystem)                                                                                                                                                                                                                                                                 |
| `archive append recovered tar= old_end= dropped_bytes=`                                                                                            | A killed append rolled back at the next startup, lock holder or sweep (`archive scratch recovered journal`)                                                                                                                                                                                                                                                  |
| `Gate tail metadata`                                                                                                                               | Gate tail metadata batch for paths that need it                                                                                                                                                                                                                                                                                                              |
| `queue_orchestrator day_close stage_enter`, `stage_exit`, `vacate ... outcome= held_s=`                                                            | day_close lifecycle; the claim logs nothing, the vacate carries its `day=` and `identity=` plus `held_s=` (claim to vacate); `yielded` vacates are rate limited                                                                                                                                                                                              |
| `stage_progress ... advancing=true` with `members_done` rising                                                                                     | Long merge that is progressing, not a stall                                                                                                                                                                                                                                                                                                                  |
| `progress stage=tar_union_extract path=<ARCHIVE>` while `members_done=0`                                                                           | One extract pass over a source archive of a union merge or a sealed-ingest spool; after the pass ends `members_done` rises per member, and a pass that stops reading is idle-killed                                                                                                                                                                          |
| `stall_confirmed`                                                                                                                                  | Confirmed no progress; the worker yields its lease cooperatively                                                                                                                                                                                                                                                                                             |
| `wait_on_ingest skip_yield reason=append_idle`                                                                                                     | Idle append and no hot ingest: day_close continues instead of yielding                                                                                                                                                                                                                                                                                       |
| `day raw removal deleted day=... n=... bytes=... elapsed_s=...`                                                                                    | One line per pass that removed raw files; the manifest records every file, and a failed delete logs `Could not remove <PATH>`                                                                                                                                                                                                                                |
| `queue_orchestrator day_close tar_drop`                                                                                                            | Open tar dropped after seal and raw delete                                                                                                                                                                                                                                                                                                                   |
| `pre_seal_verify classify progress`                                                                                                                | Pre-seal classify advancing on a large day                                                                                                                                                                                                                                                                                                                   |
| `daily_tar_restore begin`, `daily_tar_restore end`                                                                                                 | Exclusive sealed-to-tar restore; at most one owner per day                                                                                                                                                                                                                                                                                                   |
| `archive decompress restore begin`                                                                                                                 | Restore started before a long decompress                                                                                                                                                                                                                                                                                                                     |
| `Archive members cache invalidated ... reason=tar_restore_pre`, `reason=tar_restore`                                                               | Member maps invalidated around a restore                                                                                                                                                                                                                                                                                                                     |
| `day_close yield tar=... phase=... reason=<REASON>`                                                                                                | day_close yields to `populate_active`, `ingest_tar_hot` or `daily_tar_restore`                                                                                                                                                                                                                                                                               |
| `janitor: day_close defer ... phase=raw_delete reason=write_lock_contended path=...`                                                               | A live reader or writer holds the exclusive write lock on the daily `.tar` during raw delete                                                                                                                                                                                                                                                                 |
| `ERROR: queue_orchestrator day_close dead_letter_now id=... outcome=<OUTCOME>`                                                                     | The day_close job is dead-lettered at once, with no retry; `<OUTCOME>` is `seal_guard_after_merge`                                                                                                                                                                                                                                                           |
| `INFO: dl3 prefix check archive=... raws=... tier=T2 elapsed_s=...`                                                                                | The sealed-member-map worker proved or refuted, in one archive pass under a seal slot, whether larger archived copies start with their raw files (DL-3 coverage)                                                                                                                                                                                             |
| `WARNING dl3 prefix mismatch day=... raw=... member=... archive=...`                                                                               | A larger archived copy of the raw's member key does not start with the raw's bytes; the next append stores the raw as a `<name>.vN` preservation copy, after which the raw is deleted; once per day, then `suppressed_n=`                                                                                                                                    |
| `sync_timedb_archive: skipped preserved copies day=... n=... archive=...`                                                                          | The sealed-archive ingest left `.vN` preservation copies out (their samples are the raw's, already in the DB); once per day, then `suppressed_n=`                                                                                                                                                                                                            |
| `WARN: dl3 prefix read failed archive=... err=...`                                                                                                 | The prefix pass could not read the archive; its raw files count as not covered (kept, appended again) until the archive changes                                                                                                                                                                                                                              |
| manifest `delete_deferred=dl3_prefix_pending`                                                                                                      | The raw's sealed copy is larger and its prefix is not proven yet; the raw stays and the next delete pass checks again                                                                                                                                                                                                                                        |
| manifest `delete_deferred=reseal_pending`                                                                                                          | The raw is in the open tar but not in the sealed copy (appended after the last seal); the raw stays until the seal stage reseals the day, which waits for the day's append and ingest work, and the delete pass after it removes the raw                                                                                                                     |
| manifest `delete_deferred=sealed_copy_unproven`                                                                                                    | The day has a sealed file but no valid sealed member map for it; the delete pass queued one background rebuild (`sealed_member_map rebuild path=`, census `sealed_map_q=`) and the next delete pass checks again; a day with no sealed file is `reseal_pending` instead                                                                                      |
| `INFO: seal_slot reserved_for=<DAY> refused=<KEY> waiters=<N>`                                                                                     | A seal slot is free but held for the older waiting `<DAY>`, so the newer `<KEY>` yields `seal_slot_busy`; once per reserved day per key                                                                                                                                                                                                                      |
| `queue_orchestrator day_close seal_quiet_wait day=<DAY> reason=append_pending` or `reason=quiet_wait`                                              | The day is not seal-quiet (`[PIPELINE] sync_seal_quiet_hours`): ingest or append work is held for it, or its last append (or day end) is too recent; it is not enqueued for day_close, and a claim already running drops with `outcome=deferred_quiet`; at most one line per day per `SEAL_QUIET_LOG_INTERVAL_S` (3600 s), the next one with `suppressed_n=` |
| `stage_exit ... stage=seal result=yielded reason=seal_quiet_append_pending` or `reason=seal_quiet_quiet_wait`                                      | An append reached the day while its claim ran, so the seal stage dropped the claim before claiming a seal slot (the day is no seal-slot waiter)                                                                                                                                                                                                              |

`<REASON>`: one of the listed yield reasons.

### Seal guard merge

`WARNING seal guard: tar lacks existing zst members missing_members=<N> sample=<KEY> zst=<ZST> -> reconcile_merge` means the seal refused to replace a `.tar.zst` that holds a member the tar lacks or holds smaller, and routed the day to the union merge (logged once per tar and zst identity).
The day heals itself: its next claim logs `queue_orchestrator day_close stage_exit day=<DAY> stage=reconcile_merge result=ok`, and the seal then places the merged copy.
The deploy smoke check `SYNC-SEAL-GUARD-MERGE` grades the line info when that `result=ok` line follows for the same day in the window, and warn otherwise.

### Operator action lines

Four lines that need an operator carry the prefix `ACTION_REQUIRED kind=<KIND>` in front of the unchanged message, with the same rate limits:

| `<KIND>`                  | Line                                                                                                                                                 |
| ------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------- |
| `dead_letter_terminal`    | `ERROR: queue_orchestrator dead_letter terminal kind=... identity=... reason=...` (day_close)                                                        |
| `reverify_exhausted`      | `ERROR: queue_orchestrator day_close reverify_cycles exhausted day=...`                                                                              |
| `operator_restore_needed` | `ERROR: sealed integrity sweep failed path=... action=operator_restore_needed` (no open tar to reseal from; `action=reseal_from_tar` stays untagged) |
| `legacy_gz_kept`          | `ERROR legacy gz kept gz=... reason=...`                                                                                                             |

`grep ACTION_REQUIRED` over the pipeline log lists every open operator action; [Verify dead-end remediation](../how-to/operate/verify-sync-timedb.md#verify-dead-end-remediation) says what to do for each.

## Legacy gzip migration lines

The day_close stage `migrate_legacy_gz` converts a daily `.tar.gz` with no `.tar.zst` to a verified `.tar.zst`, drops the `.tar.gz` of a day whose `.tar.zst` already holds every member, and union-merges the two otherwise.
A `.tar.gz` is removed only after the placed `.tar.zst` is read a second time and the identities of both files are rechecked.

| Line or token                                                                                                                                            | Meaning                                                                                                                                                                                                                                                                                                                 |
| -------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `janitor: day_close defer tar=... phase=migrate_legacy_gz reason=<DEFER>`                                                                                | The stage deferred to the hot path; at most one line per tar per `JANITOR_DEFER_LOG_INTERVAL_S` (30 s), the next one with `suppressed_n=`; each deferred claim still logs a `stage_exit ... result=yielded` line with the same reason                                                                                   |
| `queue_orchestrator day_close stage_exit day=... stage=migrate_legacy_gz result=ok reason=converted`                                                     | A day with only a `.tar.gz` now has a verified `.tar.zst`, and the `.tar.gz` is gone                                                                                                                                                                                                                                    |
| `stage_exit ... stage=migrate_legacy_gz result=ok reason=dropped` or `reason=merged`, with `gz_only_n= zst_only_n= gz_won_n= zst_won_n= tie_zst_wins_n=` | `dropped`: the `.tar.zst` already held every member, so the `.tar.gz` was removed; `merged`: a merged `.tar.zst` replaced the old one before the removal; the counts are member names only in the gzip, only in the zst, won by the gzip copy, won by the zst copy, and equal-size equal-mtime ties won by the zst copy |
| `stage_exit ... stage=migrate_legacy_gz result=ok reason=raw_not_in_gz`                                                                                  | Closed raw for the day is not all in the `.tar.gz`, so the day goes to ingest first; `cached=1` means the same `.tar.gz` and raw set were checked before                                                                                                                                                                |
| `stage_exit ... stage=migrate_legacy_gz result=ok reason=not_stage_day`                                                                                  | Under the locks the day is not a stage day, so the job goes on to the next stage                                                                                                                                                                                                                                        |
| `stage_exit ... stage=migrate_legacy_gz result=yielded reason=<YIELD>`                                                                                   | The stage gave its claim back with a backoff and no attempt bump                                                                                                                                                                                                                                                        |
| `stage_exit ... stage=migrate_legacy_gz result=kept reason=gate`                                                                                         | The removal gate kept the `.tar.gz`; read the `ERROR legacy gz kept` line; the claim backs off and its attempt count rises toward the dead-letter cooldown                                                                                                                                                              |
| `stage_exit ... stage=migrate_legacy_gz result=fail reason=<FAIL>`                                                                                       | The convert or merge failed (also `ERROR legacy gz convert failed` or `ERROR legacy gz merge failed` with `gz=`, `reason=` and `err=`); the `.tar.gz` stays, and the attempt count rises as for `kept`                                                                                                                  |
| `ERROR legacy gz kept gz=... reason=<GATE>`                                                                                                              | The `.tar.gz` stays on disk; logged once per `.tar.gz` identity, with `suppressed_n=` after repeats                                                                                                                                                                                                                     |
| `Removed legacy gzip archive after zst equivalence: <GZ>`                                                                                                | The gate removed a `.tar.gz`, from the stage or from the drop after a seal                                                                                                                                                                                                                                              |
| `Keeping legacy gzip <GZ>: member mismatch with <ZST>`                                                                                                   | The drop after a seal found a gzip member that the `.tar.zst` lacks; the `migrate_legacy_gz` stage merges the day on a later claim                                                                                                                                                                                      |
| `Removed kept tar after legacy gz merge: <TAR>`                                                                                                          | A kept uncompressed `.tar` was removed after the merged `.tar.zst` was proven to cover it                                                                                                                                                                                                                               |
| `INFO: migrate_legacy_gz tie_zst_wins day=... tie_zst_wins_n=N`                                                                                          | Members of equal size and mtime but different content took the zst copy; once per day, with `suppressed_n=` after repeats                                                                                                                                                                                               |
| `queue_orchestrator migrate_legacy_gz wait reason=seal_workers_below_2 archive_seal_parallel_workers=N`                                                  | `[PIPELINE] archive_seal_parallel_workers` is below 2, so the stage waits and normal seals keep the only slot; rate limited, with `suppressed_n=`                                                                                                                                                                       |
| `legacy_gz_days=`, `legacy_gz_kept=`, `legacy_gz_merged=` on `queue_orchestrator census`                                                                 | Days with a `.tar.gz` at the last daily-dir scan; stage `kept` outcomes and union merges since process start; each token is absent when 0                                                                                                                                                                               |
| `gz_migrated=`, `gz_merged=` on `queue_orchestrator progress day=`                                                                                       | The day was converted or dropped (`gz_migrated`) or merged (`gz_merged`)                                                                                                                                                                                                                                                |

`<DEFER>`: `daily_tar_restore`, `ingest_tar_hot`, `populate_active`, `inflight_append`, `delete_disqualified` or `write_lock_contended`.
`<YIELD>`: a `<DEFER>` value, `seal_workers_below_2`, `full_discover_pending`, `raw_listing_failed:<EXC>`, `migrate_single_flight`, `seal_slot_busy`, `env:ENOSPC`, or `write_lock_contended` when the stage's own `.tar` or `.tar.gz` lock is held elsewhere.
`<GATE>`: for example `gz_identity_changed`, `zst_identity_changed`, `zst_missing`, `pass1_read_failed:<EXC>`, `pass2_read_failed:<EXC>`, `kept_tar_not_covered:<MEMBER>` or `unlink_failed:<EXC>`.
`<FAIL>`: a failed check such as `pass1:chosen_set_mismatch`, or an exception class name.
`<GZ>`, `<ZST>`, `<TAR>`: daily archive paths; `<EXC>`: an exception class name; `<MEMBER>`: a member name.
A census `legacy_gz_days=` that falls across T1 and T2 with `legacy_gz_kept=` absent is a healthy migration.

A smaller `[PIPELINE] sync_timedb_tar_append_batch_size` (default `256`) shortens each append job; `[PIPELINE] sync_archive_pool_processes` (default `4`) sets how many days append at once.

## Members-store populate lines

| Line                                                                                                                            | Meaning                                                                                        |
| ------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------- |
| `transient tar populate EOF during hot/append`, then `prefer sealed fallback` or `populate sealed fallback after dirty-tar EOF` | A dirty open tar fell back to the sealed copy; a forever loop of the EOF line alone is a stall |
| `transient fnctl read lock timeout during tar populate`                                                                         | Populate waited on a tar lock; healthy when `populate_source=tar` follows                      |
| `WARNING: populate-pool unavailable is not an immediate L2 fatal`                                                               | The populate pool restarts and ingest waits within `populate_max_seconds`; recoverable         |
| `populate_recovering`                                                                                                           | Prewarm summary token: populate recovered after a retry                                        |
| `ERROR: archive members populate stalled or timed out`                                                                          | Populate gave up; escalate                                                                     |
| `Quarantined unparsable raw` with `outcome=quarantine`                                                                          | File moved to quarantine; its `fail_reason` never contains `ingest per-file timeout`           |

## Lines that must not appear

These lines mark a regression:

| Line                                                                                     | Means                                                                                | Deploy smoke check                             |
| ---------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------ | ---------------------------------------------- |
| `DB lock wait`                                                                           | An in-process lock around ORM writes; it must not appear on the ingest write path    | `SYNC-FORBIDDEN-DB-LOCK-WAIT`                  |
| `canceling statement due to statement timeout` on `host_data_ingest_stage`               | A write-stage session without its ingest statement timeout                           | `SYNC-FORBIDDEN-WRITE-STAGE-STATEMENT-TIMEOUT` |
| Dozens of `another command is already in progress` per file                              | The write path did not roll back and reset its connection after a failed bulk insert | `SYNC-FORBIDDEN-ALREADY-IN-PROGRESS`           |
| Two `zstd -d -o .../<DAY>.tar.decomp.tmp` processes for one day                          | Two concurrent restores of one daily tar                                             | `SYNC-FORBIDDEN-DUAL-ZSTD-RESTORE`             |
| `dead_letter kind=ingest ... ArchiveMembersStoreUnavailableError` growing during appends | Owner park not applied: an append-inflight defer escalated through `env_defer`       | `SYNC-FORBIDDEN-DEAD-LETTER-MEMBERS-STORE`     |

`DB lock wait` is not a Postgres lock: uniqueness comes from Postgres unique indexes with `ON CONFLICT`, and `postgres_s=` is the ORM write time.

## Stall patterns

Read 2 or 3 consecutive status and census lines before you call a stall:

| Pattern                                                                                                                    | Diagnosis                                            | Deploy smoke check               |
| -------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------- | -------------------------------- |
| Queues non-zero, queued delta near 0, no day ACKs                                                                          | Stall                                                | `SYNC-STALL-QUEUE-NO-ACK-<KIND>` |
| Inflight without `busy=`                                                                                                   | Orphan inflight                                      | `SYNC-STALL-ORPHAN-INFLIGHT`     |
| `gate_skip=` without `ingest_handoff=`                                                                                     | ACK thrash                                           | `SYNC-STALL-ACK-THRASH`          |
| Empty queues and no `reconstruct_enq=` or `incomplete_seen=` on a backlog site                                             | False done                                           | `SYNC-STALL-FALSE-DONE`          |
| Census `ingest=` at the full pool, deep map, frozen `total_completed`                                                      | Completion-rate stall                                | `SYNC-STALL-COMPLETION-RATE`     |
| `ingest_catchup` inflight above `catchup_cap` while `ingest_hot` is queued deep                                            | Hot-band starvation                                  | `SYNC-STALL-HOT-BAND-STARVATION` |
| `ingest fill empty deep_queue ... local_inflight=0 ... fill_block=skip_file_cache_pressure` with frozen `total_completed`  | Alone-progress admit missing                         | `SYNC-STALL-ALONE-PROGRESS`      |
| `day_close=` sticky at `[PIPELINE] sync_day_close_max_inflight` with no `stage_enter` lines                                | day_close hang before its first stage                | `SYNC-STALL-DAY-CLOSE-PRE-STAGE` |
| One `coord_idle_s=` value growing across census lines                                                                      | Hung coordinator loop                                | `SYNC-COORD-IDLE-<ROLE>`         |
| `dc_stage=` with `<IDLE_S>` growing across census lines                                                                    | Hung day_close stage                                 | `SYNC-STAGE-STUCK-<STAGE>`       |
| `census_gap_s=` well above 60 or census lines missing                                                                      | Reconstruct coordinator delayed or hung              | `SYNC-CENSUS-ALIVE`              |
| One `persist=` writer age growing, with `:<ERR>`                                                                           | Sidecar writes failing                               | `SYNC-PERSIST-<NAME>`            |
| One day yielding `seal_slot_busy` on every claim while newer days seal, `seal_slot_oldest_waiter=` absent or newer than it | Seal slots not going to the oldest waiting day (bug) | `SYNC-STALL-SEAL-SLOT-ORDER`     |
| Census `busy=discover` with no `discover seen=` line for `DISCOVER_STALL_S`                                                | Discover pass hung                                   | `SYNC-STALL-DISCOVER`            |
| `rss_hold ... inflight=0` lines spanning `RSS_HOLD_STALL_S`                                                                | Memory admission holds an idle pool (gate bug)       | `SYNC-STALL-RSS-HOLD`            |
| `codon_slot_occ=<N>/<N>` on every census for `CODON_STALL_S` with frozen `total_completed`                                 | Codon parse slots stay full                          | `SYNC-STALL-CODON-SLOTS`         |
| The newest `progress stage=` line of a path has `advancing=false` and `idle_s=` at least `PROGRESS_IDLE_FAIL_S`            | A tar restore, seal or append copy stopped           | `SYNC-STALL-PROGRESS-<STAGE>`    |

The deploy smoke thresholds are the named constants in `tests/sync_smoke/components.py`; `<KIND>`, `<ROLE>`, `<STAGE>` and `<NAME>` are the queue kind, coordinator role, stage and writer the finding names.

For a completion-rate stall, compare `parse_elapsed_s=` with `postgres_s=`, check thread `wchan` (`futex_do_wait` across most threads means lock contention), and confirm `readlink /proc/<PID>/exe` is `/opt/python3.14t/bin/python3.14t`.
`<PID>`: the `sync_timedb.py [main]` process ID.

Do not fix a stall by raising `[PIPELINE] sync_day_close_max_inflight` or `[PIPELINE] sync_ingest_queue_max_size`, by capping ingest fill below `[PIPELINE] sync_ingest_pool_processes`, or by wiping persistence.

## State snapshot invariants

The deploy smoke reads a read-only snapshot of the archive state (`tests/sync_smoke/collect_facts.py`) and grades it with these invariants (`tests/sync_smoke/invariants.py`, which also holds the named stale ages).
A seal-quiet day is one the snapshot's `seal_wait` section does not list: the collector judges `[PIPELINE] sync_seal_quiet_hours` from the job store snapshot (`last_append` stamps, queued ingest and append), the live ingest and append dead letters and open-tar mtimes; in-flight claims are not in the snapshot.

| Deploy smoke check                     | Fails (or warns) on                                                                                                                                                                                                                                                                                                                                                                      |
| -------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `SYNC-INVARIANT-MANIFEST-DONE-RAW`     | a `phase=done` raw removal manifest whose raw files are still on disk, or whose verified, undeleted entries were not all stat-checked (`raw_unchecked`); entries whose raw is gone are info (`stale_entries`)                                                                                                                                                                            |
| `SYNC-INVARIANT-VERIFIED-RAW-STUCK`    | the oldest seal-quiet day keeps as many or more verified, undeleted raw files still on disk as at the previous tier (warn: only newer days); the collector's `verified_on_disk`, or the manifest count when its stat budget ran out; entries whose raw is gone are info (`stale_entries`)                                                                                                |
| `SYNC-INVARIANT-TAR-ZST-DUAL`          | warn: a seal-quiet done day keeps both `.tar` and `.tar.zst` at this tier and the previous one while `[PIPELINE] archive_keep_uncompressed_tar` is `no` (n/a without a previous tier: the startup scan re-enqueues its `tar_drop`)                                                                                                                                                       |
| `SYNC-INVARIANT-APPEND-JOURNAL-STALE`  | warn: a `<DAY>.tar.append_journal` survives from the previous tier                                                                                                                                                                                                                                                                                                                       |
| `SYNC-INVARIANT-SALVAGE-STALE`         | warn: a `.sync_timedb_tar_salvage/` manifest is `restore_failed` and not `covered` by the day's sealed copy (the message names the operator action; a covered pair is info and the idle pass removes it), or a salvage file (an orphan `.tail` included) is left on a day whose raw removal manifest is `phase=done` (a leak); info while a salvage waits for its day's post-seal parity |
| `SYNC-INVARIANT-PENDING-NOT-BUSY`      | warn: the job store holds queued ingest, append or day_close work while the census shows no busy kind (a queued discover waits for its timer claim; `SYNC-STALL-DISCOVER` grades a stuck one)                                                                                                                                                                                            |
| `SYNC-INVARIANT-DEAD-LETTER-TERMINAL`  | terminal entries in the queue dead-letter sidecar                                                                                                                                                                                                                                                                                                                                        |
| `SYNC-INVARIANT-MEMBERS-SHARD-FLAGGED` | warn: a members-store shard is populate-degraded or carries a day skip                                                                                                                                                                                                                                                                                                                   |
| `SYNC-INVARIANT-JOB-STORE-STALE`       | the job store snapshot is older than `JOB_STORE_STALE_S` while the census queues change                                                                                                                                                                                                                                                                                                  |
| `SYNC-INVARIANT-DECOMP-TMP-STALE`      | warn: a `*.tar.decomp.tmp` older than `DECOMP_TMP_STALE_S` that no zstd restore writes                                                                                                                                                                                                                                                                                                   |
| `SYNC-INVARIANT-PRE-RESTORE-STALE`     | warn: a `*.tar.pre-restore.*` copy of a seal-quiet day older than `PRE_RESTORE_STALE_S`                                                                                                                                                                                                                                                                                                  |
| `SYNC-INVARIANT-TWO-RESTORES`          | two `zstd -d -o ...tar.decomp.tmp` restores running for one day                                                                                                                                                                                                                                                                                                                          |
| `SYNC-INVARIANT-PERSISTENCE-RESET`     | warn: the persistence contract was written after the running main started (this boot wiped the job store, dead letters and marks)                                                                                                                                                                                                                                                        |
