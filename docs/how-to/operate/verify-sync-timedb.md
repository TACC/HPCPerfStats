# Verify sync_timedb after a deploy

This page takes an operator through the T0, T1 and T2 checks that prove `sync_timedb` still makes progress after a pipeline redeploy.
The rebuild scripts run these checks as a scripted smoke; the manual steps below show what each check reads.
Use it when a deploy changes `sync_timedb` ingest, archive or day_close code, or when you suspect a stall.

> [!IMPORTANT]
> Do not mark a deploy verified on T0 alone.
> Backlog sites (months of incomplete days) can run valid giant-archive work for hours before an idle-spin stall appears.

The log lines, census tokens and sidecars named here are defined in [sync_timedb stall signatures](../../reference/sync-timedb-stall-signatures.md).

## Prerequisites

- The host battery `tests/run_sync_timedb_regression_battery.sh` passed before the deploy ([sync_timedb regression battery](../develop/run-tests.md#sync_timedb-regression-battery)).
- The new pipeline image is running: T0, T1 and T2 are post-deploy checks, and an empty job store before the deploy is a false negative, not a pass.
- You run every block on the pipeline host, from the Compose checkout that holds `docker-compose.yaml`.
- You grep the full pipeline log and limit the output with `tail` after `grep`.
  Never pass `--tail` to `logs` before `grep`: it reads only the end of the buffer and misses stall lines from hours earlier.

## Choose the tiers

Production runs one `sync_timedb.py` process per `archive_dir`, the queue orchestrator (`run_sync_timedb_queue_orchestrator`), under an exclusive flock.
Each tier has a time and its pass criteria:

| Tier        | When                                                                                      | Pass criteria                                                                                                                                                                                                         |
| ----------- | ----------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| T0 smoke    | 15 minutes after the deploy                                                               | One `boot_ready` line with `flock=held`; one `sync_timedb.py [main]` per `archive_dir`; `job_store=present` or `reconstructed`; required roles logged `thread_start`; previous exit `clean`; `total_completed` rising |
| T1 progress | 4 hours after the deploy, or after the first append or day_close progress on the head day | Ingest hot and catch-up depth trending (or reconstruct shows complete); `complete=` cadence on seal-quiet days with no remaining raw; status `open_tar=` and `dual_tar_zst=` falling                                  |
| T2 catch-up | 24 hours after the deploy, or when the head day advances                                  | Census totals advanced since T1; day_close drains seal-quiet days (`days_seal_quiet=` falling); no `ACTION_REQUIRED` line; no persistence wipe or contract bump used as a fix                                         |

Some deploys need fewer tiers:

- Interpreter-only redeploy: run T0 with the ABI check; skip T1 and T2 unless ingest, day_close or pool behavior changed.
- Pool-size change (`sync_ingest_pool_processes`, `metrics_pool_processes`, `gunicorn_workers`, `listend_db_ingest_pool_processes`): run T0 and T1; run T2 only if a new stall signature appears.
- One-job re-ingest: run the [`--jid` smoke](#smoke-test-a---jid-re-ingest) instead of the tiers.

## Run the scripted smoke

`./scripts/rebuild_pipeline.sh` and `./scripts/rebuild_full_site.sh` run the deploy smoke suite after every deploy and schedule T1 and T2 as systemd timers ([Deploy smoke](upgrade-the-stack.md#deploy-smoke) in Upgrade the stack).
Each tier captures the pipeline log and a read-only state snapshot, then grades them in a one-shot container on the running pipeline image.

To read the results (root, from the checkout):

```bash
tests/run_deploy_smoke.sh --status
tests/run_deploy_smoke.sh --status --deploy-id <DEPLOY_ID>
```

`--status` prints `suite.md` of the newest deploy (or of `<DEPLOY_ID>`): one line per tier with its exit and report paths.
Open `test_runs/deploy_smoke/<DEPLOY_ID>/sync_t<N>/report.md` for the findings; each fail or warn finding carries a log excerpt under `logs/` (its evidence lines, else its log window) and a `podman logs` block to paste.
The listend and `update_metrics` parts of the same tiers are in `listend_t<N>/` and `metrics_t<N>/` ([Verify listend after a deploy](verify-listend.md), [Verify update_metrics after a deploy](verify-update-metrics.md)).
To hand every part of every tier to Claude at once, run `tests/check_deploy_smoke.sh` ([Check the deploy smoke and get help from Claude](run-deployed-site-smoke.md#check-the-deploy-smoke-and-get-help-from-claude)).

To run a tier by hand (root, from the checkout):

```bash
tests/run_deploy_smoke.sh --now
tests/run_deploy_smoke.sh --tier t1 --deploy-id <DEPLOY_ID>
tests/run_sync_timedb_smoke.sh --tier t0 --now \
  --deploy-dir test_runs/deploy_smoke/<DEPLOY_ID>
```

The first line runs a full T0 (site, `sync_timedb`, listend and `update_metrics` parts) without the 15-minute wait and schedules T1 and T2; the second runs a scheduled tier now; the third runs only the `sync_timedb` part into an existing deploy directory.
`--deploy-kind interpreter` schedules T0 only and `--deploy-kind pool` T0 and T1 (default `full`: all three), as in [Choose the tiers](#choose-the-tiers).
Both wrappers wait for the shared smoke lock `/run/hpcperfstats-site-smoke.lock` only while they capture and analyze; a lock still held after the wait is `HARNESS-BUSY`.

`<DEPLOY_ID>`: the pipeline `StartedAt` as UTC `YYYYMMDDTHHMMSSZ`, a dash, and the first 12 characters of the image id (`tests/run_deploy_smoke.sh --print-deploy-id`).

Exit codes: 0 pass, 1 warn or skipped, 2 fail, 3 harness error.
Not enough data is `skipped`, never a pass.
The main finding ids:

| Finding id                                                                          | Reads                                                                                                                                                                                                                                                                                            | Grades                                                                                                                                                                                                                                                                        |
| ----------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `SYNC-T0-ONE-ORCHESTRATOR`                                                          | Process census, `boot_ready flock=held`                                                                                                                                                                                                                                                          | Fail on no `sync_timedb.py [main]` or more than one per `archive_dir`                                                                                                                                                                                                         |
| `SYNC-T0-BOOT-READY`                                                                | `boot_ready`                                                                                                                                                                                                                                                                                     | Warn while absent and the pipeline still logs; fail when absent and no `[sync_timedb` line for `BOOT_IDLE_FAIL_S`                                                                                                                                                             |
| `SYNC-T0-ABI`                                                                       | Process `exe`, `boot_ready abi=`/`gil=`                                                                                                                                                                                                                                                          | Fail on an interpreter other than `python3.14t` or the GIL on                                                                                                                                                                                                                 |
| `SYNC-T0-JOB-STORE`                                                                 | Facts, `boot_ready job_store=`                                                                                                                                                                                                                                                                   | Fail when the job store is absent with no reconstruct explanation                                                                                                                                                                                                             |
| `SYNC-T0-ROLES`                                                                     | `thread_start role=`                                                                                                                                                                                                                                                                             | Fail on a missing boot role (`REQUIRED_ROLES` in `tests/sync_smoke/components.py`)                                                                                                                                                                                            |
| `SYNC-T0-COMPLETED-RISING`                                                          | Last census lines                                                                                                                                                                                                                                                                                | Fail when `total_completed` is frozen with work queued                                                                                                                                                                                                                        |
| `SYNC-T0-DEADEND`                                                                   | [Dead-end lines](#verify-dead-end-remediation)                                                                                                                                                                                                                                                   | Warn on ERROR or report-mode lines                                                                                                                                                                                                                                            |
| `SYNC-T0-PREVIOUS-EXIT`                                                             | `boot_ready previous_exit=`                                                                                                                                                                                                                                                                      | Pass on `clean` 143 shutdown; warn on `boot_interrupted`, exit 2 or `drain_killed`; fail on exit 1 or `crashed`                                                                                                                                                               |
| `SYNC-DEPLOY-SKEW`                                                                  | `boot_ready build=` against the web build                                                                                                                                                                                                                                                        | Warn on a mismatch                                                                                                                                                                                                                                                            |
| `SYNC-T1-DAYCLOSE-CADENCE`, `SYNC-T1-HOT-BAND`, `SYNC-T2-ADVANCE`                   | Census totals, progress day counters, status bands                                                                                                                                                                                                                                               | Day completions (a day-close stage whose `dc_stage` is still advancing counts as activity), hot band use and counter advance between tiers                                                                                                                                    |
| `SYNC-ARCHIVE-DRAIN`                                                                | Status `days_seal_quiet`, else facts `days_open` absent from `seal_wait` (`sync_seal_quiet_hours`)                                                                                                                                                                                               | Warn when the seal-quiet open days do not fall from the previous tier, unless a day-close stage (`dc_stage`) is still advancing; n/a when no open day is seal-quiet                                                                                                           |
| `SYNC-GATE-DRAIN`, `SYNC-QUEUE-NOT-DRAINING-<Q>`                                    | `not_head_tail_ingested`, census `populate_q=` and `sealed_map_q=`, facts `dead_letters.overdue`                                                                                                                                                                                                 | Warn when a backlog does not fall from the previous tier while work exists; dead letters count only live entries past `readmit_at`, not parked and not readmitted since                                                                                                       |
| `SYNC-SEAL-GUARD-MERGE`                                                             | [Seal guard merge](../../reference/sync-timedb-stall-signatures.md#seal-guard-merge) line, `stage_exit stage=reconcile_merge result=ok`                                                                                                                                                          | Info when the same day's merge ends `result=ok` later in the window; warn otherwise                                                                                                                                                                                           |
| `SYNC-SEAL-FALSE-OK`                                                                | `stage_exit` lines of one day: `stage=seal result=ok` then `stage=post_seal_verify result=fail`, or `stage=reconcile_merge result=ok` then `reason=seal_guard_merge`                                                                                                                             | Warn once per day; fail when it repeats for one day                                                                                                                                                                                                                           |
| `SYNC-SEAL-REFUSED`                                                                 | `Seal refused: existing zst byte sum exceeds tar`, `tar member key collision` lines                                                                                                                                                                                                              | Warn; lists each day with both byte sums and the colliding names                                                                                                                                                                                                              |
| `SYNC-APPEND-SMALLER-COPY`                                                          | `archive append adds a smaller copy` lines                                                                                                                                                                                                                                                       | Warn                                                                                                                                                                                                                                                                          |
| `SYNC-HELD-FILES`                                                                   | Facts `stuck_days.held_files` (retryable dead letters past their first cooldown, restorable quarantines) and the log                                                                                                                                                                             | Warn; lists each raw file that holds its day with path, day, size, failure class, reason, `error_detail`, attempts, cycles, first and last recorded times, hours held and the last matching error line                                                                        |
| `SYNC-OPERATOR-ACTION`                                                              | `ACTION_REQUIRED kind=` lines                                                                                                                                                                                                                                                                    | Fail; names the day and the action                                                                                                                                                                                                                                            |
| `SYNC-CENSUS-ALIVE`, `SYNC-COORD-IDLE-<ROLE>`, `SYNC-STAGE-STUCK-<STAGE>`           | Census times, `coord_idle_s=`, `dc_stage=`                                                                                                                                                                                                                                                       | Fail on a missing census, a hung coordinator or a stage idle past `STAGE_IDLE_FAIL_S`; warn on a stage older than `STAGE_AGE_WARN_S`                                                                                                                                          |
| `SYNC-PERSIST-<NAME>`                                                               | `persist=`                                                                                                                                                                                                                                                                                       | Fail on a writer error; warn when the owed age is above `PERSIST_STALL_S` and rose without a reset over more than `PERSIST_STALL_S` of census lines                                                                                                                           |
| `SYNC-INTEGRITY`                                                                    | `integrity=`, integrity sidecar rows                                                                                                                                                                                                                                                             | Fail on `operator_restore_needed`; warn when an unchecked sealed day has waited over `INTEGRITY_UNCHECKED_WAIT_WARN_S` since its seal                                                                                                                                         |
| `SYNC-CODON`                                                                        | `codon parse_file failed`, `codon_respawn_n=`                                                                                                                                                                                                                                                    | Warn with the count (info while a known issue is open)                                                                                                                                                                                                                        |
| `SYNC-QUARANTINE-GROWTH`, `SYNC-REAPED-GROWTH`                                      | Terminal quarantines, lease reaps per hour                                                                                                                                                                                                                                                       | Warn when they appear or rise between tiers                                                                                                                                                                                                                                   |
| `SYNC-SPACE-PRESSURE`                                                               | Newest census `space=`, `free=`, `resume_at=`, `parked=`; `day_close stage_exit ... stage=seal result=ok` lines                                                                                                                                                                                  | Fail when a window of at least `SPACE_NO_SEAL_FAIL_S` is under pressure in every census line and completes no seal; warn while `space=pressure` (sealed-day restores and copying appends stay parked until free space reaches `resume_at`); n/a when the pressure gate is off |
| `SYNC-SPACE-LEDGER`                                                                 | Newest census `ledger=` (bytes by category: `open_tar`, `restored`, `dual`, `zst`, `temps`, `corrupt`, `quarantine`, raw by age, raw being written, syslog, broker, `shared`, `unexplained`), `never_removed=`, `restored_n=`, and the `space=` tiers `free=`, `listend_floor=`, `hard_reserve=` | Fail when `free=` is below `listend_floor=` or `hard_reserve=` (listend stops consuming and only seals free space); warn while `space=pressure`; n/a until the first `ledger=` line (one ledger interval after boot)                                                          |
| `SYNC-SPACE-FORECAST`                                                               | Newest census `loss_eta_h=`, `node_spool_h=`, `reclaim_per_h=`, `sealed_full_days=`                                                                                                                                                                                                              | Fail when samples are lost in under 24 h; warn when sealed days fill the disk in under 30 days; n/a until the first forecast                                                                                                                                                  |
| `SYNC-DAY-CLOSE-STALLED`                                                            | `ERROR: day_close stage stalled` lines                                                                                                                                                                                                                                                           | Fail per day and stage; send the line, it holds the stack of the hung thread                                                                                                                                                                                                  |
| `SYNC-COMPONENT-ERROR-<COMPONENT>`                                                  | ERROR and WARN lines per thread role or stage                                                                                                                                                                                                                                                    | Warn, or fail for lines the component marks fatal                                                                                                                                                                                                                             |
| `SYNC-STALL-<PATTERN>`, `SYNC-FORBIDDEN-<LINE>`                                     | [Stall patterns](../../reference/sync-timedb-stall-signatures.md#stall-patterns), [lines that must not appear](../../reference/sync-timedb-stall-signatures.md#lines-that-must-not-appear)                                                                                                       | Fail                                                                                                                                                                                                                                                                          |
| `SYNC-INVARIANT-<NAME>`                                                             | [State snapshot invariants](../../reference/sync-timedb-stall-signatures.md#state-snapshot-invariants) (manifests, tars, journals, job store; stuck days: `SYNC-INVARIANT-OPEN-TAR-AGE`, `SYNC-INVARIANT-APPEND-PENDING-AGE`, `SYNC-INVARIANT-REVERIFY-NEAR-CAP`)                                | Fail or warn per invariant                                                                                                                                                                                                                                                    |
| `SYNC-RESTARTED-BETWEEN-TIERS`, `SYNC-LOG-WINDOW-SHORT`                             | `uptime_s=` drop, StartedAt, log start                                                                                                                                                                                                                                                           | Warn; the tier rebaselines or skips the checks that need the missing hours                                                                                                                                                                                                    |
| `SYNC-INDICATORS-ABSENT`, `SYNC-DEPLOY-KIND-TIER`                                   | No census health tokens; a tier the deploy kind skips                                                                                                                                                                                                                                            | Info or n/a                                                                                                                                                                                                                                                                   |
| `SUITE-TIER-OVERDUE`                                                                | `suite.json` due times                                                                                                                                                                                                                                                                           | Warn on a tier past due by more than an hour (a timer lost to a reboot)                                                                                                                                                                                                       |
| `SYNC-COVERAGE-<COMPONENT>`, `SYNC-HARNESS-*`, `SYNC-BASELINE-MODE`, `HARNESS-BUSY` | Coverage gate, missing log or facts, loose file modes, lock                                                                                                                                                                                                                                      | Harness error (exit 3): fix the harness or the host, then rerun the tier                                                                                                                                                                                                      |

`<Q>`, `<ROLE>`, `<STAGE>`, `<NAME>`, `<COMPONENT>`, `<PATTERN>`, `<LINE>`: the queue, role, stage, writer, component, stall pattern or forbidden line the finding names.
The thresholds are the named constants in `tests/sync_smoke/components.py`.

A pre-existing problem that needs an operator and does not change between deploys (a sealed day marked `operator_restore_needed`, a flagged members shard) goes in `tests/sync_smoke/acknowledged.json`.
Each entry names the short host name, the exact finding id, one item of that finding (a day), a reason and an `expires` date.
While unexpired, a finding whose every item is acknowledged for this host is `info`, tagged `acknowledged`, with each item's reason and expiry in its message.
A finding that also has other items keeps its severity and lists only those in `actual`.
After `expires` the item fails again (tag `acknowledged-expired`).
`tests/run_sync_timedb_smoke.sh` passes the host's short name as `--host`; an unreadable or malformed list is `SYNC-HARNESS-ACKNOWLEDGED` (exit 3).

## Run T0

To run T0:

1. Print the archive paths and check the census sidecars:

   ```bash
   podman-compose -p hpcperfstats exec pipeline \
     su hpcperfstats -c 'python3 -c "
   import os
   from hpcperfstats.dbload.lib import conf_parser as cfg
   a = cfg.get_archive_dir_path()
   print(\"archive_dir\", a)
   print(\"daily_archive_dir\", cfg.get_daily_archive_dir_path())
   for n in (\".sync_timedb_job_store.json\",
             \".sync_timedb_archive_members\"):
       print(n, os.path.exists(os.path.join(a, n)))
   "'
   ```

   Paste back the printed lines.

2. Check the process, its interpreter and its thread roles:

   ```bash
   podman-compose -p hpcperfstats exec pipeline sh -c '
     ps -eo pid,nlwp,rss,args | grep "[s]ync_timedb.py"
     for p in $(pgrep -f "sync_timedb.py .main."); do
       readlink "/proc/$p/exe"
     done
   '
   podman-compose -p hpcperfstats logs pipeline 2>&1 \
     | grep -oE '\[sync_timedb:thread:[a-z-]+\]' \
     | sort | uniq -c
   podman-compose -p hpcperfstats logs pipeline 2>&1 \
     | grep -E 'python_abi|boot_ready|thread_start' | tail -40
   ```

   Paste back the process rows, the `exe` path, the role counts and the last matches.

3. Grep the orchestrator summary lines:

   ```bash
   P='queue_orchestrator (progress day=|status |census )'
   P="$P|sync_timedb_mem_telemetry:|skip_cgroup_headroom"
   P="$P|skip_file_cache_pressure|stuck_cohort_recycle"
   P="$P|dead_letter|archive_job_done |ingest per-file timeout"
   P="$P|ACTION_REQUIRED"
   podman-compose -p hpcperfstats logs pipeline 2>&1 \
     | grep -E "$P" | tail -80
   ```

   Paste back the matches.

T0 passes when all of these hold:

- One `sync_timedb.py [main]` row and one `readlink` result of `/opt/python3.14t/bin/python3.14t`.
  `python3` on the container PATH (`/usr/local/bin/python3`) is the GIL build and is not the daemon; `listend` and `update_metrics` run on the same free-threaded interpreter.
- A `python_abi ... Py_GIL_DISABLED=1` line.
- One `queue_orchestrator boot_ready` line since the start, with `flock=held`, `abi=cp314t`, `gil=0` and `build=` matching the deployed commit.
- `boot_ready job_store=present`, or `job_store=reconstructed persistence_reset=1` (first boot on a fresh archive, or a contract reset) with reconstruct lines that refill the queues.
- `boot_ready previous_exit=clean exit_code=143 exit_reason=shutdown`; `drain_killed` means the stop budget killed the drain ([Last-exit record](../../reference/sync-timedb-stall-signatures.md#last-exit-record)) and `crashed` means the process died without a shutdown.
- `thread_start role=` lines for `main`, `ingest-coordinator`, `ingest-write-pool`, `append-coordinator`, `populate-pool`, `reconstruct-coordinator`, `day-close-coordinator` and `discover-bg`.
- `queue_orchestrator census` lines show `total_completed=` rising while listend is on, and `census_gap_s=` near 60.

T0 fails on two orchestrators for one `archive_dir`, or on any pattern in [Stall patterns](../../reference/sync-timedb-stall-signatures.md#stall-patterns).

`ps -L` cannot show the thread roles: each thread title is `sync_timedb.py [thread:<ROLE>]`, and the kernel keeps only the first 15 bytes of a thread name, so every thread shows as `sync_timedb.py`.
Count the roles from log prefixes instead, as in step 2.

`<ROLE>`: a thread role such as `populate-pool`.

## Run T1 and T2

To run T1 and then T2:

1. Grep day_close progress and the day_close lifecycle:

   ```bash
   P='queue_orchestrator progress day=.*(dc_run=|complete='
   P="$P|incomplete_raw=|deferred_quiet=|yielded=|verify_failed="
   P="$P|tar_delete=)"
   P="$P|queue_orchestrator day_close (tar_drop|vacate"
   P="$P|seal_quiet_wait|stage_enter|stage_exit|stage_progress)"
   P="$P|stall_confirmed"
   podman-compose -p hpcperfstats logs pipeline 2>&1 \
     | grep -E "$P" | tail -80
   ```

2. Grep the ingest fill state:

   ```bash
   P='queue_orchestrator (status|census) |ingest fill (under-capacity'
   P="$P|empty deep_queue)"
   P="$P|ingest fill skip_(fp|missing|reband) penalty"
   podman-compose -p hpcperfstats logs pipeline 2>&1 \
     | grep -E "$P" | tail -80
   ```

3. Read the census health and the archive backlog:

   ```bash
   P='(uptime_s|census_gap_s|total_[a-z_]+|coord_idle_s'
   P="$P|dc_stage|dead_letter|persist|populate_q|sealed_map_q"
   P="$P|integrity|days_open|days_seal_quiet|open_tar"
   P="$P|dual_tar_zst|tar_gz|seal_quiet_wait)=[^ ]+"
   podman-compose -p hpcperfstats logs pipeline 2>&1 \
     | grep -E 'queue_orchestrator (census|status) ' \
     | tail -n 4 | grep -oE "$P"
   podman-compose -p hpcperfstats logs pipeline 2>&1 \
     | grep -F 'ACTION_REQUIRED' | tail -n 20
   ```

4. Repeat the greps at T2 and compare with the T1 output.

T1 passes when seal-quiet days with no remaining raw show `complete=` (and `tar_delete=` once the tar is dropped), days with remaining raw show `incomplete_raw=` or `yielded=`, and `ingest_hot=` inflight tracks the hot cap while hot work is queued.
T2 passes when the same counters keep advancing across the day and archive free space rises.
A day that still receives late raw stays out of day_close until it has been quiet for `sync_seal_quiet_hours` (census `seal_quiet_wait=`, line `day_close seal_quiet_wait day= reason=`), so it is sealed once after its last append instead of after every batch.
Across both tiers, `coord_idle_s=` values stay small, a `dc_stage=` entry's idle seconds stay small while its age grows, `persist=` shows no `:<ERR>` writer, `days_seal_quiet=`, `open_tar=` and `dual_tar_zst=` fall, and the `ACTION_REQUIRED` grep is empty.
`uptime_s=` lower at T2 than at T1 means the pipeline restarted between the tiers; compare totals from the restart on.

Day-close progress counters often land on `[sync_timedb:thread:reconstruct-coordinator]` lines, so do not filter by the day-close thread alone.

## Check the legacy gzip migration

On a site with daily `.tar.gz` archives, the day_close stage `migrate_legacy_gz` converts or merges them while the pipeline runs ([Legacy gzip migration lines](../../reference/sync-timedb-stall-signatures.md#legacy-gzip-migration-lines)).

To check it at T1 and again at T2:

1. Count the daily `.tar.gz` files:

   ```bash
   podman-compose -p hpcperfstats exec pipeline \
     su hpcperfstats -c 'python3 -c "
   import os
   from hpcperfstats.dbload.lib import conf_parser as cfg
   d = cfg.get_daily_archive_dir_path()
   n = [f for f in os.listdir(d) if f.endswith(\".tar.gz\")]
   print(\"daily_archive_dir\", d, \"tar_gz\", len(n))
   "'
   ```

2. Grep the census tokens and the stage lines:

   ```bash
   podman-compose -p hpcperfstats logs pipeline 2>&1 \
     | grep -F 'queue_orchestrator census' \
     | grep -oE '(total_completed|legacy_gz_[a-z]+)=[0-9]+' \
     | tail -n 12
   P='stage=migrate_legacy_gz result=(ok|kept|fail)'
   P="$P|legacy gz kept"
   podman-compose -p hpcperfstats logs pipeline 2>&1 \
     | grep -E "$P" | tail -n 40
   ```

   Paste back the count and the matches.

The check passes when all of these hold:

- The `tar_gz` count falls between T1 and T2.
- `legacy_gz_merged=` rises only with `reason=merged` stage lines, which run on days that have both a `.tar.gz` and a `.tar.zst`.
- `legacy_gz_kept=` stays absent (0).
  Any nonzero value is an `ERROR legacy gz kept gz=... reason=...` line to read: the `.tar.gz` stays on disk; do not remove it by hand.
- `total_completed=` keeps rising, so ingest is not starved while the stage runs.

## Smoke-test a --jid re-ingest

`sync_timedb.py --jid <JID>` re-ingests the raw files of one job: the job window padded by 1 hour on each side, plus one earlier and one later raw stats file per host.
It runs no archive, day_close or orchestrator work, so the tiers do not apply.

To run the smoke:

1. Run the re-ingest:

   ```bash
   podman-compose -p hpcperfstats exec pipeline \
     su hpcperfstats -c 'sync_timedb.py --jid <JID>'
   ```

   `<JID>`: the Slurm job ID.

2. Check the exit status and the `sync_timedb --jid:` lines.

The smoke passes on exit 0 with `sync_timedb --jid: jid=... hosts=...`, `discovered=` and `done jid=... ok=... fail=...` lines; zero matching files is a success (`nothing to ingest`).
It fails on exit 1: a missing job, empty hosts, a bad argument, or every ingest failing.

## Check the archive and delete DB gate

With `[PIPELINE] sync_archive_require_db_ingest = yes` (the default), tar append and raw delete wait until a raw file is in the database.
A file is ready when either condition holds:

- Its first and last digit-leading timestamp seconds are in `host_data` (a streaming head read and an EOF-backward tail read).
- It has a zero-host ingest mark: the ingest succeeded with no host rows (`stats_rows=0`, for example a proc-only file), and the mark is in `{archive_dir}/.sync_timedb_zero_host_ingest_mark.json`.
  Ingest writes the mark by itself (`record_zero_host_ingest_mark`).

To check the gate after a deploy:

1. Grep the gate reasons:

   ```bash
   podman-compose -p hpcperfstats logs pipeline 2>&1 \
     | grep -E 'not_head_tail_ingested|zero_host_ingest' \
     | tail -40
   ```

2. At T0, confirm that proc-only successes (`outcome=ingested` with no host rows) move on to append and delete.

3. At T1 and T2, confirm that `not_head_tail_ingested` counts fall as the head day's unprocessed files decline.

Raw coverage for append and delete is equal size, or a larger archived copy whose first bytes the sealed-member-map worker proved are the raw's.
At T1, `dl3 prefix check` lines show that worker running; a `WARNING dl3 prefix mismatch` line names a raw whose larger archived copy has other leading bytes; the next append stores it as a `<name>.vN` preservation copy, then day close deletes it.

Gate skips with ingest still progressing are not a stall.
Frozen `waiting_on_ingest` days with only gate skips and no ingest progress are a stall.
Manifest reasons `not_head_ingested` and `not_sample_ingested` stay retryable.

## Verify dead-end remediation

Dead-end recovery is described in the [sync_timedb state machine](../../reference/sync-timedb-state-machine.md).
Check these lines per tier:

| Tier | Expected lines                                                                                                                                                                                                                                                                                                                                                                       |
| ---- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| T0   | `dead_end migration snapshot verified` (or an ERROR plus report-mode lines), `queue_orchestrator day_remainder rebuilt ingest=... append=...`, `quarantine boot restore restored=...`, `Day raw removal reopen done ... reason=blocking_raw_on_disk` for frozen days                                                                                                                 |
| T1   | Every dead letter carries `cycle` and `readmit_at`; `queue_orchestrator dead_letter readmit n=` each idle pass while entries are due; `skipped_seal_invalid` counts fall as frozen days reseal; `tar salvaged to valid prefix` (or `archive_space_admit deny ... reason=env:ENOSPC`) for truncated tars; `.sync_timedb_tar_salvage/` and `*.pre-restore.*` empty after the day seals |
| T2   | Archive free space rises; each `sealed integrity sweep failed` line maps to a `.sync_timedb_sealed_integrity.json` row with `action=`; every operator-action line carries `ACTION_REQUIRED kind=` (`dead_letter_terminal`, `reverify_exhausted`, `operator_restore_needed`, `legacy_gz_kept`, `archive_data_loss_near`, `sealed_archive_full`)                                       |

A `.sync_timedb_sealed_integrity.json` row with `action=operator_restore_needed` needs a restore of that day's archive from tape.
The sweep reads a failed day again once its `checked_at` is older than `SEALED_INTEGRITY_FAILED_RECHECK_S` ([census sidecars](../../reference/sync-timedb-stall-signatures.md#census-sidecars)), so a row that stays failed has been confirmed by a fresh read.

## Verify the Codon parse bridge

Check the `codon_parse status=` startup line and the `codon_slot_occ=` census token with [Verify the result](../develop/build-codon-kernels.md#verify-the-result) in Build Codon kernels.

## Troubleshooting

Each symptom names its signature in [sync_timedb stall signatures](../../reference/sync-timedb-stall-signatures.md).

### Ingest fails with gnu tar tvf failed

Symptom: `queue_orchestrator ingest fail ... detail=gnu tar tvf failed path=.../<DAY>.tar`, often with `Unexpected EOF`.

```bash
P='daily_tar_repair caller=|archive_day_ingest_skip'
P="$P|open_tar_gnu_tvf_failed|gnu tar tvf failed path="
podman-compose -p hpcperfstats logs pipeline 2>&1 \
  | grep -E "$P" | tail -80
```

Expect `daily_tar_repair caller=<CALLER> outcome=ok` and then ingest, with `open_tar_gnu_tvf_failed` once per day.
Repeated ingest fails with no `daily_tar_repair` attempt on a day whose sibling `.tar` exists is a bug to escalate.

`<DAY>`: the calendar day `YYYY-MM-DD`; `<CALLER>`: `ingest_membership`, `populate_tar_scan` or an `append_` caller.

### Ingest per-file timeouts or slow writes

Symptom: `ingest per-file timeout` lines, or outcome lines with a large `postgres_s=`.

```bash
P='DB lock wait|ingest per-file timeout|ingest fail .*TimeoutError'
P="$P|outcome=ingested|idle_stall|advancing=false"
P="$P|tar append idle stall|canceling statement"
podman-compose -p hpcperfstats logs pipeline 2>&1 \
  | grep -E "$P" | tail -80
podman-compose -p hpcperfstats exec db psql -h localhost \
  -U hpcperfstats -c "SELECT pid, state, wait_event_type,
  wait_event, left(query, 80) FROM pg_stat_activity
  WHERE datname = current_database()
  AND query ~ '(host|proc)_data' ORDER BY pid;"
```

`pg_stat_activity` may show up to `sync_ingest_pool_processes` concurrent ingest inserts plus listend.
If Timescale insert waits overload the site, lower `[PIPELINE] sync_ingest_pool_processes`.
Do not raise `[PORTAL] db_statement_timeout_ms` for `host_data_ingest_stage` statement timeouts; write-stage sessions set their own timeout.

To print the effective stall clocks:

```bash
podman-compose -p hpcperfstats exec pipeline \
  su hpcperfstats -c 'python3 -c "
from hpcperfstats.dbload.lib import conf_parser as cfg
print(\"stall_idle_s\", cfg.get_sync_ingest_stall_idle_s())
print(\"max_s\", cfg.get_sync_ingest_per_file_timeout_max_s())
"'
```

### Two restores of one daily tar

Symptom: two `zstd -d -o .../<DAY>.tar.decomp.tmp` processes, or two `daily_tar_restore begin` lines for one day without an owner `end`.

`zstd -d -c` is a members-store populate and may run once per day in parallel across days.
`zstd -d -o ...decomp.tmp` is a sealed-to-tar restore (`decompress_compressed_to_tar`) and runs at most once per day site-wide.
Extra day_close workers log `day_close yield ... reason=daily_tar_restore` and wait.

```bash
P='daily_tar_restore (begin|end)|reason=daily_tar_restore'
P="$P|archive decompress restore begin"
P="$P|Archive members cache invalidated.*reason=tar_restore"
podman-compose -p hpcperfstats logs pipeline 2>&1 \
  | grep -E "$P" | tail -60
podman-compose -p hpcperfstats exec pipeline \
  sh -c 'ps -eo pid,etime,args | grep "[z]std -d"'
```

After a restore, expect `Archive members cache invalidated ... reason=tar_restore_pre` and then `reason=tar_restore`, followed by a cold populate for that day.

To clear stale restore files, stop the pipeline, delete `*.tar.decomp.tmp` under `daily_archive_dir`, and start it again:

```bash
podman-compose -p hpcperfstats stop pipeline
podman-compose -p hpcperfstats run --rm --no-deps pipeline \
  su hpcperfstats -c 'python3 -c "
import glob, os
from hpcperfstats.dbload.lib import conf_parser as cfg
d = cfg.get_daily_archive_dir_path()
for p in glob.glob(os.path.join(d, \"*.tar.decomp.tmp\")):
    print(\"remove\", p)
    os.remove(p)
"'
podman-compose -p hpcperfstats up -d pipeline
```

### A day_close write lock looks held

Symptom: `day_close defer ... reason=write_lock_contended`, or `*.fnctl.lock` files under `daily_archive_dir`.

A lock sidecar file is not proof of a held lock.
Probe the lock from inside the container (`fuser` is often missing from the image; `lsof` is installed):

```bash
podman-compose -p hpcperfstats exec pipeline \
  su hpcperfstats -c 'python3 -c "
import os
from hpcperfstats.dbload.lib import conf_parser as cfg
from hpcperfstats.dbload.lib.file_locking import (
    try_file_write_lock)
tar = os.path.join(cfg.get_daily_archive_dir_path(),
                   \"<DAY>.tar\")
try:
    with try_file_write_lock(tar):
        print(\"OK_uncontended\", tar)
except Exception as e:
    print(\"contended\", type(e).__name__, str(e)[:120])
"'
```

`OK_uncontended` with a leftover sidecar is not a stall.
Hours of `write_lock_contended` while the probe still fails mean a live holder is stuck.

### Cascading already in progress inserts

Symptom: many `error in single host_data insert:` or `error in single proc_data insert:` lines with `another command is already in progress` for one file.

```bash
P='another command is already in progress'
P="$P|error in single (host_data|proc_data) insert"
podman-compose -p hpcperfstats logs pipeline 2>&1 \
  | grep -E "$P" | tail -80
```

A rare single line per file is acceptable; dozens per file mean the write path did not reset its connection after a failed bulk insert.

### Many days need members-store reassessment

After a mass tar crash, invalidate the member maps with the host CLI and restart `pipeline`, as in [Archive members store](../../reference/compose-services.md#archive-members-store).
After the restart, expect a cold populate for each invalidated day, not a warm map.

### Ingest rate looks low

Capture a timestamped log and read the rate, as in [Connections and ingest rate](../../reference/compose-services.md#connections-and-ingest-rate):

```bash
podman-compose -p hpcperfstats logs --timestamps pipeline \
  > pipeline.log 2>&1
../.venv/bin/python3 scripts/measure_pipeline_ingest_rate.py \
  --log-file pipeline.log --since-minutes 480
```

The default window starts at the last `queue_orchestrator ingest write stage started`; `--include-startup` widens it.
With `[PIPELINE] sync_ingest_telemetry = yes` in the site INI (never a pipeline environment variable), read `decision_next_dense=` and `dense_tier_top_parse_hold=` first.
Ignore `decision_next=write_timescale_path` when `pg_stat_activity` shows idle `ClientRead` sessions.

## Related

- [sync_timedb stall signatures](../../reference/sync-timedb-stall-signatures.md)
- [Verify listend after a deploy](verify-listend.md)
- [Verify update_metrics after a deploy](verify-update-metrics.md)
- [sync_timedb regression battery](../develop/run-tests.md#sync_timedb-regression-battery)
- [Compose services: pipeline diagnostics](../../reference/compose-services.md#pipeline-diagnostics)
- [Pipeline concurrency](../../explanation/pipeline-concurrency.md)
- [Upgrade the stack](upgrade-the-stack.md)
