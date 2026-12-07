# update_metrics state machine

This page lists every state a job, a scheduler pass and the `update_metrics.py` process can be in, every gate that reads that state, and the exit of each negative state.
It is for `update_metrics` developers and for operators reading the scheduler census.

A job here means metrics (`metrics_data`) and its artifacts (job plots, job detail, multiprecision mix, per-type detail); a job is finished only when both succeeded.
The companion page for ingest is the [sync_timedb state machine](sync-timedb-state-machine.md).
The [update_metrics review of 2026-10-30](../history/update-metrics-review-2026-10-30.md) is the evidence behind the rationale lines below.

Code:

- `hpcperfstats/analysis/metrics/update_metrics.py` (scheduler)
- `hpcperfstats/analysis/metrics/lib/metrics.py` (compute, persist, gate failure), `lib/metrics_sliding_session.py`, `lib/metrics_idle_slot_supplement.py`
- `hpcperfstats/site/lib/machine/job_plot_artifacts.py`, `job_detail_artifacts.py`, `cache_utils.py` (`mark_jids_metrics_dirty`), `public_metrics_artifacts.py`

Invariant INV-NEG, as in `sync_timedb`: every negative state has a clear on the success path, a bounded retry and a terminal resolution; [section 6](#section-6-negative-state-exit-table) lists each negative state's exits.

## Section 1 Storage model

| Store                                                                                                                                                                       | Lives in                 | Written by                                                                                                                                                                                                                              | Survives restart     |
| --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------- |
| `metrics_data` (one row per catalog metric: `value` or `no_data_reason`)                                                                                                    | PostgreSQL               | worker task `_unwrap_and_persist` -> `_persist_metrics_batch` (sliding path) or the parent (barrier path); `persist_window_coverage_gate_failure`                                                                                       | yes                  |
| `job_data.metrics_distinct_time_count`, `telemetry_first_time`, `telemetry_last_time`, `host_data_schema_json`                                                              | PostgreSQL               | `_persist_metrics_batch`, in the same transaction as the metric rows, so Phase B type-detail completeness sees the schema                                                                                                               | yes                  |
| `job_data.metrics_dirty_at` (migration 0041, partial index 0042)                                                                                                            | PostgreSQL               | see [dirty stamp](#dirty-stamp)                                                                                                                                                                                                         | yes                  |
| `job_data.metrics_version` (migration 0043, index `job_data_metrics_version_idx` on `(metrics_version, end_time)`)                                                          | PostgreSQL               | `_persist_metrics_batch` writes `METRICS_CONTRACT_VERSION` (`lib/metrics.py`) with every persist; `persist_metrics_failed_final` after the daily backoff step; NULL = computed before 0043, or never                                    | yes                  |
| `job_data.metrics_coverage` (0043)                                                                                                                                          | PostgreSQL               | hosts covering the window / hosts in `host_list` as readiness measured it, written by the persist (`_attach_telemetry_bounds_to_candidate` -> worker payload); `< 1.0` labels a partial result; a backfill skip stores the ratio it saw | yes                  |
| `job_data.metrics_skipped_since` (0043)                                                                                                                                     | PostgreSQL               | set by a backfill skip (old job with incomplete host_data; `record_backfill_skips`), cleared by every persist; after `metrics_backfill_quiescence_days` without a newer dirty stamp the job is computed partial                         | yes                  |
| `job_data.performance_sort_rank` (0048; job-list Performance rank 0-6, NULL = Unranked; indexes `job_data_perf_*`)                                                          | PostgreSQL               | `refresh_job_performance_rank` on commit of the metrics persist, failed-final and artifact persist; `PerformanceRankRefresher` fill and reconcile                                                                                       | yes                  |
| `metrics_scheduler_state` row `backfill_cursor` (0043)                                                                                                                      | PostgreSQL               | `_iter_backfill_pks`: `{version, end_time, jid}` of the last fully processed sweep page, written when the next page is requested, deleted when the sweep runs dry, ignored under another `METRICS_CONTRACT_VERSION`                     | yes                  |
| `job_plot_artifact` (`plot_kind` x `layout=normal`; payload is a plot or an `unavailable_reason`; `input_fingerprint` is the real fingerprint or a `retry<n>:` fingerprint) | PostgreSQL               | prewarm `persist_job_plot_artifacts_for_jid`                                                                                                                                                                                            | yes                  |
| `job_detail_artifact` (`job_detail`, `multiprecision_mix`, `type_detail/<type>`; same fingerprint rule)                                                                     | PostgreSQL               | prewarm `persist_job_detail_artifacts_for_jid`                                                                                                                                                                                          | yes                  |
| `/pub/` expansion-factor artifacts                                                                                                                                          | PostgreSQL / cache       | `_PublicEfRefresher` (background) or the blocking phase (one-shot runs)                                                                                                                                                                 | yes                  |
| Valkey plot / detail / jid-derived cache keys                                                                                                                               | Valkey                   | invalidated by persist, gate failure, `--jid`, ingest                                                                                                                                                                                   | yes (TTL)            |
| `_JOB_FAILURE_MEMORY` (jid -> attempts, retry time, last error; at most 100k)                                                                                               | process memory           | `_note_job_outcome`                                                                                                                                                                                                                     | no (survives passes) |
| `_BACKFILL_ADMIT_TIMES` (hourly rate-brake window), `_BACKFILL_FAILED_FINAL` count, per-pass `backfill_*` stats and `backfill_inflight_jids`                                | process memory           | backfill lane feeder / consumer accounting                                                                                                                                                                                              | no                   |
| `_ARTIFACT_CATCHUP_LAST_SCAN` (day -> last Phase B scan)                                                                                                                    | process memory           | `_artifact_catchup_due`                                                                                                                                                                                                                 | no                   |
| `_PUBLIC_EF_STATUS` (refreshes, degraded, consecutive degraded, last stats)                                                                                                 | process memory           | `_record_public_ef_refresh`                                                                                                                                                                                                             | no                   |
| Ready queue, `scheduled_jids`, deferred-not-ready map, strict cooldowns, rescan seen set, scheduler stats                                                                   | process memory, per pass | scheduler threads                                                                                                                                                                                                                       | no                   |

The failure memory and the Phase B throttle are process memory, so a restart resets both.

### Dirty stamp

The shared ingest write stage stamps `metrics_dirty_at` on ended jobs (`_invalidate_jid_caches` -> `mark_jids_metrics_dirty`), for both `sync_timedb` ingest and `listend` live DB ingest.

- Inside the 7-day window it stamps only already-processed jobs; older than the window it stamps every job, so never-processed jobs reached by the archive backlog go to the backfill lane.
- It never stamps a job whose `runtime` is below `METRICS_MIN_RUNTIME_S` (`cache_utils.py`, the listing's minimum), because no listing would consume that stamp; a NULL `runtime` is stamped, as the listing keeps it. `mark_overlapping_jobs_metrics_dirty` (sacct ingest) follows the same rule.
- `_persist_metrics_batch` clears stamps older than `compute_started_at`; `persist_window_coverage_gate_failure` and a backfill skip (`record_backfill_skips`, stamps older than the readiness check) clear it too.

### Fingerprints

`PlotArtifactInputFingerprintHex` / `DetailArtifactInputFingerprintHex` (SQL, `artifact_readiness_expressions.py`) fingerprint artifact inputs.
The plot fingerprint covers jid, start and end, host list, `metrics_distinct_time_count`, telemetry bounds, Bokeh version and `APP_PLOT_ARTIFACT_SCHEMA_VERSION`, so a recompute that changes the sample count makes every plot stale.

A retry fingerprint is `retry<n>:` plus a 64-character prefix of the real one.
It never equals the real fingerprint, so Phase B and the website treat the row as not built (`artifact_build_failure_fingerprint`, `ARTIFACT_BUILD_RETRY_LIMIT = 3`).

## Section 2 Data workflow

```mermaid
flowchart TD
  accTitle: update_metrics data workflow
  accDescr {
    The process picks a mode, then each pass lists candidate jobs, gates them on readiness,
    computes metrics and prewarms artifacts in one sliding session, and records one outcome
    per job.
  }
  subgraph proc[update_metrics.py process]
    start([supervisord start\nsleep 90]) --> argv{mode}
    argv -- --jid --> onejid[_main_one_jid] --> exitj([exit 0/1])
    argv -- explicit dates / sleep_after off --> single[one pass\npublic_ef=blocking]
    single --> exits([sleep 600 / exit 0])
    argv -- supervised default --> loop[_run_continuous_scheduler]
    loop --> pass[pass over rebuilt 7-day window\npublic_ef=background]
    pass --> idle[idle metrics_scheduler_pass_interval_s] --> pass
    loop -.-> ef[_PublicEfRefresher thread\npublic-ef-pool x4\nevery\nmetrics_public_ef_interval_s]
    loop -.-> pr[PerformanceRankRefresher thread\nfill NULL ranks newest first,\nthen reconcile lap in jid order]
  end

  subgraph onepass[one pass]
    lst[Listing per day\nPhase A: need metrics, dirty,\nor metrics_version < current] --> prod
    phb[Phase B: artifact catch-up\n<=1/h/day] --> prod
    bfl[backfill lane before the window:\ndirty first, then metrics_version < current,\nnewest first, cursor, slot-capped]
    bfl --> prod
    resc[rescan thread\n2 newest days] --> prod
    prod[readiness producer\nskip failure backoff\nproxy reject -> per-host coverage]
    prod -->|ready| rq[(ready_queue\nunique via scheduled_jids)]
    prod -->|not ready, wait not over| dq[(deferred\n10 -> 300 s backoff)]
    prod -->|not covered after host wait| gf[gate failure\none transaction]
    dq --> prod
    rq --> slide[one continuous sliding session\nmax_inflight = pool threads\nadmit: budget + headroom]
    slide --> w1[worker: compute + persist\n_unwrap_and_persist]
    slide --> wa[artifact-only ref:\nprewarm only]
    w1 -->|ok| w2[worker: prewarm\njob detail -> type detail -> plots]
    w1 -->|fail| out
    w2 --> out[(outcome per job\nok = metrics_ok and prewarm_ok)]
    wa --> out
    out --> acct[_record_outcomes\ncounters, scheduled_jids,\nfailure memory, completion rate]
  end
  ingest[sync_timedb ingest] -->|late rows for ended job| dirty[(metrics_dirty_at)]
  dirty --> lst
  dirty --> bfl
```

Every path into compute passes the readiness producer, and every job leaves the pass as exactly one recorded outcome.

### Admission

A job starts only while a pool thread is free and its estimated memory fits:

- `MemoryCostModel.cost` (`lib/metrics_sliding_session.py`) = `estimated_sample_count` (`max(1, nhosts) x ceil(runtime / 60)`) x rows per host-minute x `METRICS_PEAK_BYTES_PER_ROW`, plus the metrics pivot grids: the largest grid `G` = host-minutes x grid bytes per host-minute, and `min(PIVOT_CACHE_MAX_BYTES, G x PIVOTED_TYPES_PER_JOB)` held beside it.
- Both densities are the p90 of recent finished jobs (the grid one learned from `HANDOFF.size`, the bound `distinct_time_count() x widest x 8 x 2`, divided by host-minutes), never below `METRICS_ROWS_PER_HOST_MINUTE` / `METRICS_GRID_BYTES_PER_HOST_MINUTE`.
  A job whose metrics finished is costed at its measured frame rows from then on (its grids are gone).
- The summed cost of every job in flight (metrics or prewarm phase; artifact-only jobs count in full) stays within `metrics_memory_budget_pct` of the memory base (cgroup `memory.max`, else host `MemTotal`).
- Memory headroom (cgroup `memory.max - (current - inactive_file)`, else host `MemAvailable`; read at most once a second) must be at least `metrics_admit_headroom_mib`.
- With nothing in flight one job always starts, so a job larger than the budget runs alone.
- A refused ready-queue job stays queued and smaller jobs behind it may start; once it has waited `metrics_memory_budget_head_wait_s`, jobs of its lane and lower-priority lanes stop starting ahead of it (an aged backfill job never holds back fresh jobs; an aged fresh job holds back both lanes).

The same check gates the primary fill and the continuous refill, and the size estimate is carried on every ref rebuild (`_job_refs_from_jids`, deferred and remembered candidates).
A pause logs `metrics scheduler: admit paused reason=memory_headroom` (throttled), and the session start logs `metrics scheduler: memory budget bytes=`.
Once a minute while work is in flight the session hands its picture to the `metrics census` line (`mem_gib=handoff:,rss:,est:,meas:,budget:` and `admit=inflight:,rows_hmin:,grid_b_hmin:`).
The prewarm process pool itself stays queue-free.
The production densities behind the cost model are in [update_metrics memory admission](../explanation/pipeline-concurrency.md#update_metrics-memory-admission).

The barrier batch path (`Metrics.run`, then prewarm for the whole batch) runs only when the sliding session is disabled (`metrics_idle_slot_supplement_enabled=no`) or the pool lacks `apply_async`.

## Section 3 Per-job state

States are derived from rows plus process memory:

| State                                   | Condition                                                                                                                                                                                              | Selected by                                                 | Next                                                          |
| --------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------- | ------------------------------------------------------------- |
| `ineligible`                            | `runtime < METRICS_MIN_RUNTIME_S`, or ended before the window with the current `metrics_version`, not dirty and not skipped                                                                            | nothing                                                     | none                                                          |
| `needs_metrics`                         | fewer catalog-metric rows than `expected_job_metric_row_count()`, or a catalog row with no value and no reason; only current catalog names count, so a renamed metric is computed                      | Phase A, rescan                                             | readiness                                                     |
| `dirty`                                 | `metrics_dirty_at` set (late host_data)                                                                                                                                                                | Phase A in window; backfill lane dirty pass before it       | readiness, recompute                                          |
| `version_stale`                         | ended before the window, `metrics_version` NULL or `< METRICS_CONTRACT_VERSION`, not dirty, `metrics_skipped_since` NULL or older than the quiescence cutoff                                           | backfill lane sweep (newest first, cursor)                  | backfill readiness ([section 4.5](#section-45-backfill-lane)) |
| `awaiting_ingest`                       | backfill lane found the host_data incomplete: `metrics_skipped_since` newer than the quiescence cutoff, no dirty stamp since                                                                           | nothing (listed again when dirty or when the clock elapses) | `dirty` -> full re-check; quiescence -> `partial_final`       |
| `partial_final`                         | computed with the hosts that reported: current `metrics_version`, `metrics_coverage < 1.0`, `metrics_skipped_since` NULL (a persist clears it; a skip that only recorded a ratio is `awaiting_ingest`) | nothing                                                     | `dirty` (late rows) -> full recompute                         |
| `gate_failed`                           | catalog complete with `INSUFFICIENT_DATA_FOR_METRICS_PROCESSING` rows                                                                                                                                  | Phase A recheck                                             | readiness again                                               |
| `waiting_for_hosts`                     | union of hosts covers the window, some host does not, job ended less than `metrics_readiness_host_wait_seconds` ago                                                                                    | deferred                                                    | ready once all hosts cover or the wait passes                 |
| `waiting_for_data`                      | window not covered, job ended less than the host wait ago                                                                                                                                              | deferred, no gate row                                       | ready or `gate_failed`                                        |
| `failing`                               | in `_JOB_FAILURE_MEMORY`, retry time in the future                                                                                                                                                     | skipped before readiness                                    | retried after 5 min / 30 min / 2 h / 6 h / then daily         |
| `artifacts_missing` / `artifacts_stale` | missing plot or detail rows, fewer type-detail rows than schema types, or any fingerprint other than current (includes retry fingerprints)                                                             | Phase B (at most once an hour per day)                      | prewarm only                                                  |
| `done`                                  | metrics complete, no gate rows, not dirty, every artifact current                                                                                                                                      | nothing                                                     | none                                                          |
| `done_with_failed_artifacts`            | a failure payload stored under the real fingerprint after `ARTIFACT_BUILD_RETRY_LIMIT` builds                                                                                                          | nothing                                                     | terminal until inputs change                                  |

```mermaid
stateDiagram-v2
  accTitle: update_metrics per-job state
  accDescr {
    A job becomes a candidate through Phase A, the backfill sweep or a dirty stamp, waits or
    fails with bounded backoff, computes, prewarms artifacts and ends done; late rows make it
    dirty again.
  }
  [*] --> needs_metrics: job ends in window, runtime >= METRICS_MIN_RUNTIME_S
  needs_metrics --> candidate: Phase A / rescan
  dirty --> candidate: Phase A or backfill dirty pass
  version_stale --> candidate: backfill sweep (slot-capped)
  candidate --> awaiting_ingest: backfill lane, a host missing (skip)
  awaiting_ingest --> candidate: dirty stamp, or quiescence elapsed
  awaiting_ingest --> partial_final: quiescence elapsed, computed with reporting hosts
  partial_final --> dirty: ingest stamps late rows
  gate_failed --> candidate: Phase A recheck
  candidate --> failing_skip: in failure backoff
  failing_skip --> candidate: backoff over
  candidate --> waiting: not covered / some host missing
  waiting --> candidate: deferred recheck (10..300 s)
  waiting --> gate_failed: host wait over, still uncovered
  candidate --> computing: ready -> ready_queue -> session
  artifacts_missing --> prewarming: Phase B (artifact-only)
  computing --> prewarming: metrics persisted
  computing --> failing: worker / persist / stall error
  prewarming --> done: all artifacts built
  prewarming --> failing: ArtifactBuildFailedError / DB error (retry fp rows)
  failing --> candidate: backoff over (listing selects it again)
  done --> dirty: ingest stamps late rows
  prewarming --> done_with_failed_artifacts: 3rd failed build
```

No state is a dead end: every negative state returns to `candidate` on a bounded clock, and only new input data reopens a `done` job.

## Section 4 Scheduler and process states

### Section 4.1 Process

| State               | Entered                                                                                                                                                                               | Left                                                                                                                                                                                                                                                                                                      |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `boot`              | supervisord `sleep 90; exec python3.14t update_metrics.py`                                                                                                                            | after imports and the Codon gate: `codon_metrics status=enabled ...` logged; on `/opt/python3.14t` a missing `/opt/hpcperfstats/codon_metrics/hpcperfstats_codon_metrics.so` logs `codon_metrics status=disabled reason=... required=1` and exits (`SystemExit`, supervisord restarts; rebuild the image) |
| `one_jid`           | `--jid <JID>`                                                                                                                                                                         | exit 0 when metrics and artifacts succeed, else 1                                                                                                                                                                                                                                                         |
| `single_pass`       | explicit dates or `sleep_after` off                                                                                                                                                   | blocking `/pub/` phase, one pass, `/pub/` refresh, then 600 s sleep (explicit dates) and exit 0                                                                                                                                                                                                           |
| `continuous`        | supervised default                                                                                                                                                                    | `_run_continuous_scheduler`: pass -> close DB connections -> idle `metrics_scheduler_pass_interval_s` -> next pass; ends on shutdown                                                                                                                                                                      |
| `public_ef_refresh` | thread started by `continuous`                                                                                                                                                        | refreshes immediately and every `metrics_public_ef_interval_s`; stops with the loop                                                                                                                                                                                                                       |
| `performance_rank`  | thread started by `continuous`                                                                                                                                                        | fills NULL `performance_sort_rank` newest `end_time` first (`FILL_PAUSE_S` between pages), then one reconcile page of the whole table every `RECONCILE_INTERVAL_S`; a jid whose UPDATE fails alone is skipped for the process life; stops with the loop                                                   |
| `stall_exit`        | `stats.stall_exit_triggered`                                                                                                                                                          | `MetricsSchedulerStallExit` -> exit 1 -> restart                                                                                                                                                                                                                                                          |
| `db_unavailable`    | `DatabaseUnavailableExit`                                                                                                                                                             | exit 2                                                                                                                                                                                                                                                                                                    |
| `sigterm`           | SIGTERM sets `shutdown_requested`; within `SHUTDOWN_POLL_S` the census thread writes `state=stopping` to the last-exit record, so a SIGKILL during the drain grades as `drain_killed` | exit 143                                                                                                                                                                                                                                                                                                  |

`<JID>` is a Slurm job ID.

### Section 4.2 Readiness producer

Per candidate, in order:

| Step             | Gate                                                                                                                                                         | Outcome                                               |
| ---------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------- |
| failure backoff  | `_job_failure_backoff_active(jid)`                                                                                                                           | dropped before any query (`failure_backoff_skips`)    |
| proxy            | window coverage on aggregate host min/max, in batches of `metrics_proxy_reject_jid_batch_size` jids                                                          | `reject` -> defer (gate row only after the host wait) |
| strict cooldown  | 30 s after a strict DB error                                                                                                                                 | defer                                                 |
| strict           | aggregate coverage and every host covers the window (`_WindowBounds.host_coverage`), unless the job ended at least `metrics_readiness_host_wait_seconds` ago | ready -> `ready_queue` (unique)                       |
| deferred         | `_deferred_retry_after_s`: 10 s doubling to 300 s; quarantine 300 s after 30 tries or 900 s                                                                  | rechecked while the consumer has work                 |
| listing DB error | keyset page timeout                                                                                                                                          | day cooldown 60 s, iterator rebuilt                   |

The producer exits in one of three ways:

1. Listing done, no rescan backlog, and either no deferred jids or an idle consumer: normal end (`listing done; leaving N not-ready jid(s) to the next pass`).
2. Listing not done and no progress for `STALL_EXIT_AFTER_SECONDS` with an idle consumer: `no_ready_candidates` stall exit.
3. An unexpected fill exception: `listing_query_failed` stall exit.

### Section 4.3 Consumer and compute

The consumer pops the first ready batch and runs one continuous sliding session (`continuous=True`):

- Every slot is fed FIFO from `ready_queue`, fresh-lane refs first, then backfill.
- With an empty queue the session waits (the stall clock restarts when work resumes) until `_session_should_stop()`: producer done and queue empty, or failures with no metrics persisted for `STALL_EXIT_AFTER_SECONDS` (`compute_all_failed` stall exit).
- Each finished job is accounted immediately (`on_result` -> `on_outcome` -> `_record_outcomes`).
- A no-progress stall inside the session fails pending items (`sliding_session_stall`; items already in prewarm keep their committed metrics outcome) and resets the pool.

On the barrier path only, `effective_batch_cap` halves when a batch reaches `metrics_compute_watchdog_s` and grows by 16 after a full batch with no failure (`_next_compute_batch_cap`).

Per-job compute is columnar and pandas-free:

1. `compute_metrics` opens the job once (`open_job_table`: `jid_table` metadata plus one psycopg `COPY ... (FORMAT BINARY)` per host x time chunk, decoded by the Codon K0 kernel into a sorted `JobFrame`).
2. It computes every metric from `FrameIndex` reductions (Codon `group_reduce` / `grid_mean` / `join_sorted`; NumPy reference on hosts without the pyext).
3. It leaves the table in `HANDOFF` for the detail and plot prewarm of the same job on the same pool thread, so each job fetches its data once.
4. The prewarm pops the table and hands it to the prewarm worker process in a one-slot box that the send empties, so the metrics thread holds no copy while the child works.

Every terminal session row (failure, stall, shutdown) discards the job's `HANDOFF` entry, and the handoff counts the `FrameIndex` arrays as well as the frame against its byte cap.
Kernels are single-threaded and write into caller buffers; parallelism is jobs across pool threads.
With the kernel loaded, a kernel failure raises `CodonKernelError`, the job fails into the failure memory and nothing falls back to NumPy.
Contract: `.claude/rules/update-metrics-columnar-codon-contract.md`.

### Section 4.4 Outcome statuses

`ok` (the scheduler outcome) = metrics persisted and prewarm succeeded; `metrics_ok` keeps the metrics half.

| Status (`failure_kind`)                                                                                     | Producer                                                                                 | Counted as                                           |
| ----------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------- | ---------------------------------------------------- |
| finished                                                                                                    | metrics ok + prewarm ok (or artifact-only + prewarm ok)                                  | `processed`, `metrics_ok_total`                      |
| `prewarm_failed`                                                                                            | metrics ok, prewarm raised / stalled / did not run                                       | `failed`, `metrics_ok_total`, `prewarm_failed_total` |
| `empty_rows`                                                                                                | worker payload without rows; without this status Phase A would relist the job every pass | `failed`                                             |
| `worker_db_error`, `worker_compute_error`, `worker_stall_timeout`                                           | worker                                                                                   | `failed`, `worker_failed_outcomes_total`             |
| `parent_persist_timeout`, `parent_persist_db_error`                                                         | persist                                                                                  | `failed`, `parent_persist_failures_total`            |
| `missing_run_outcome`, `empty_worker_payload`, `per_jid_retry_exception`, `stall_recovery_budget_exhausted` | barrier path                                                                             | `failed`                                             |
| `sliding_session_stall`, `sliding_worker_exception`, `sliding_persist_exception`                            | sliding session                                                                          | `failed`                                             |
| `sliding_session_interrupted`                                                                               | shutdown                                                                                 | `failed` (not remembered as a job failure)           |

Every non-finished outcome except a shutdown interruption enters the failure backoff; a finished one clears it.

Stall reasons:

- Producer: `no_ready_candidates`, `listing_query_failed`.
- Consumer: `compute_stuck_inflight`, `compute_all_failed`, `worker_failed_outcomes`, `parent_persist_failed`; each clears once metrics persist again.

Consumer stall decisions use `max(processed, metrics_ok_total)`, so artifact-only failures never look like a wedged compute stage.

### Section 4.5 Backfill lane

Everything that ended before the 7-day window is the lane's domain.
The lane decides readiness from data arrival, never from `sync_timedb` day-close state, because day close says nothing about whether a job's hosts reported.

| Step                           | Rule                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| listing (`_iter_backfill_pks`) | Pass 1: `metrics_dirty_at IS NOT NULL AND end_time < window_start` (partial index, newest first). Pass 2: `metrics_version IS NULL OR < METRICS_CONTRACT_VERSION`, not dirty, `metrics_skipped_since` NULL or `<= now - metrics_backfill_quiescence_days`, newest first from the persisted cursor. Cheap `job_data` predicates only: no `host_data`, no fingerprints (`.claude/rules/update-metrics-job-listing-new-data-type.md`). A disabled lane (`metrics_backfill_enabled = no`) runs pass 1 only, the dirty catch-up of processed jobs                                                                                                                                                                                                                                                                                                                                                                                                                              |
| cursor                         | `metrics_scheduler_state["backfill_cursor"]` = `(end_time, jid)` of the last fully processed page, written when the next page is requested, cleared when the sweep runs dry (lap wrap), ignored after a version bump; a restart revisits at most one page                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| order and slots                | Fresh days are listed first every fill; the lane is consulted last, every fill, even when the fresh days already filled the round's prefetch (a full prefetch ends only the fresh days; lane admits stop at the lane's room, not the prefetch), and only while its work-conserving cap has room and the hourly rate brake (`metrics_backfill_max_jobs_per_hour`) is open. `cap = max(metrics_backfill_min_slots, pool - metrics_backfill_fresh_reserve_slots - fresh_active)` (`_backfill_slot_cap`), where `fresh_active` = fresh jobs in flight + fresh refs queued; room = cap - (backfill in flight + queued). An idle fresh window hands all but the reserve threads to the sweep (32 threads -> 30), a busy one takes them back as its jobs queue, and the lane never drops below its floor (default pool // 5). The consumer pops fresh-lane refs before backfill refs (`pop_fresh_first`), so a backfill job never holds a slot a queued fresh job is waiting for |
| readiness (`backfill=True`)    | Failure backoff -> proxy -> strict as the fresh lane, with two differences: every host must cover the window (no `metrics_readiness_host_wait_seconds` admission of partial data), and an uncovered window writes no gate-failure catalog. Not ready means skip, not defer: `record_backfill_skips` sets `metrics_skipped_since = now`, stores the coverage ratio it saw and consumes the dirty stamp the check looked at                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| quiescence                     | A listed job with `metrics_skipped_since` set and no dirty stamp has waited the quiescence period with no new data: admitted without a probe as `partial_final` (`backfill_partial_total`), `metrics_coverage < 1.0`. A later dirty stamp relists it in pass 1, and a full re-check either computes it whole or skips it again                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| persist                        | Every persist stamps `metrics_version = METRICS_CONTRACT_VERSION`, `metrics_coverage`, `metrics_skipped_since = NULL` (`_provenance_stamp_fields`). Bumping the constant is the whole "recompute everything" operator action: the next pass relists in-window jobs through Phase A (`metrics_version < METRICS_CONTRACT_VERSION` in `_annotate_metrics_listing_gates`; NULL stays with the lane) and the sweep restarts at the newest old job                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| failure memory                 | Same `_JOB_FAILURE_MEMORY`; at the daily step a backfill job whose metrics fail is closed out by `persist_metrics_failed_final` (missing catalog rows get `METRICS_FAILED_FINAL_REASON`, version stamped) so the sweep moves on (`backfill_failed_final`); prewarm-only failures keep their metrics and stay on daily retry                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| pass lifetime                  | The lane keeps a pass open while old jobs remain; once every fresh day is listed the producer rebuilds the fresh day iterators in place every `metrics_scheduler_pass_interval_s` (`_maybe_relist_fresh_date_states`, log `fresh window relisted while the backfill lane keeps the pass open`), so the window is relisted at the same cadence as separate passes and the sweep never idles. Lane listing progress (skips included) advances the producer stall clock; a rate-brake wait is not a stall. A pass ends when the sweep wraps                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| operator                       | `update_metrics.py --backfill-status` prints the census; `--backfill-finalize-partials [--before YYYY-MM-DD]` computes every still-skipped job before the date (the operator knows the range is fully ingested)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |

## Section 5 Artifact writes

The prewarm writes job detail first, then plots, per jid.
Retries within a pass: up to 2, and only for `DatabaseError` / `InterfaceError`.

| Step                            | Skips when                                                                 | On error                                                                                                                      |
| ------------------------------- | -------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------- |
| job detail + multiprecision mix | both rows carry the current fingerprint, so current rows are never rebuilt | an FSIO / BeeGFS / NFS / GPU-inventory sub-query that raises is recorded; the detail row gets a retry fingerprint             |
| type detail per schema type     | a row with the current fingerprint exists                                  | failure payload under a retry fingerprint                                                                                     |
| plots per `JOB_PLOT_KINDS`      | every kind is current                                                      | builder exception: failure payload under a retry fingerprint; "interpreter shutdown" text: no row; batch upsert error: raised |

After writing, a function that stored any retry-fingerprint row raises `ArtifactBuildFailedError` (job not finished).
The third failed build of the same inputs stores the real fingerprint (terminal unavailable).

## Section 6 Negative-state exit table

| Negative state            | Clear on success                                      | Bounded retry                                                         | Terminal                                                                                                                              |
| ------------------------- | ----------------------------------------------------- | --------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| not ready (deferred)      | ready -> queue, meta released                         | 10 s doubling to 300 s, in-pass while the consumer works              | pass ends normally; next pass relists; after the host wait -> `gate_failed`                                                           |
| waiting for hosts         | every host covers                                     | same as deferred                                                      | after `metrics_readiness_host_wait_seconds` computes with the reporting hosts                                                         |
| `gate_failed`             | recompute overwrites                                  | relisted every pass (Phase A recheck); late data sets `dirty`         | stays until data arrives (dirty catch-up reaches it outside the window)                                                               |
| `dirty`                   | persist clears stamps older than the compute start    | relisted every pass (in window) / every lane fill (older)             | gate failure consumes the stamp when still uncovered (in window); a backfill skip consumes it and starts the quiescence clock (older) |
| `version_stale`           | persist stamps the current version                    | sweep lap, newest first, cursor resumes after restart                 | `failed_final` after the daily backoff step (version stamped, missing rows reasoned)                                                  |
| `awaiting_ingest`         | dirty stamp -> full re-check passes -> computed whole | not relisted while waiting (no probes); a dirty stamp relists at once | quiescence elapsed -> `partial_final` (coverage < 1), or `--backfill-finalize-partials`                                               |
| `partial_final`           | dirty stamp -> full recompute (coverage 1.0)          | n/a (terminal until data arrives)                                     | stays partial, labeled by `metrics_coverage`                                                                                          |
| compute / persist failure | finished outcome clears memory                        | 5 min -> 30 min -> 2 h -> 6 h                                         | daily retry, logged once                                                                                                              |
| prewarm failure           | finished outcome                                      | failure backoff; Phase B relists retry-fingerprint rows hourly        | 3rd build stores the real fingerprint                                                                                                 |
| strict / listing cooldown | expires (30 s / 60 s)                                 | yes                                                                   | n/a                                                                                                                                   |
| `/pub/` degraded          | next clean refresh resets the consecutive count       | every `metrics_public_ef_interval_s`                                  | warning with `consecutive=` count                                                                                                     |
| consumer stall            | metrics persist again                                 | 900 s                                                                 | process exit 1                                                                                                                        |

## Section 7 Operator census

The `metrics census` line (every `CENSUS_LOG_INTERVAL_S`) comes from the process census thread (`_ProcessCensus`, role `census`) in continuous mode, between passes too; one-shot and explicit-date runs print it from the per-pass `_CompletionReporter`. While a pass runs the line carries the pass groups below (`_format_metrics_census`), one `group=key:value,...` token per concern:

| Group                                                                               | Meaning                                                                                                                                                                                      |
| ----------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `jobs=done_1h:,done:,ok:,attempted:`                                                | finished jobs; moves as jobs finish                                                                                                                                                          |
| `queue=ready:,enq:,deq:,inflight:`                                                  | ready queue                                                                                                                                                                                  |
| `scan=days_pending:,candidates:,not_ready:`                                         | listing; a pass with nothing ready shows `ready:0,inflight:0`                                                                                                                                |
| `readiness=proxy_nr:,strict_nr:,strict_ok:,cooldown:,gate_fail:,err_1h:,err:`       | readiness producer                                                                                                                                                                           |
| `strict=batch:,calls:,timeouts:,avg_ms:`                                            | strict coverage queries                                                                                                                                                                      |
| `deferred=q:,due:,quar:`                                                            | deferred map                                                                                                                                                                                 |
| `batch=phase:,done:c/n,age_s:,idle_s:,total:`                                       | current batch; `idle_s` = seconds since a jid of the batch last finished, so a slow batch reads `idle_s` small and a stuck one large                                                         |
| `fail=batch_exc:,per_jid:,worker:,persist:,prewarm:,failing:,daily:,backoff_skips:` | failure counters                                                                                                                                                                             |
| `prewarm=backlog:,oldest_s:,backpressure:,inline:`                                  | prewarm                                                                                                                                                                                      |
| `pub_ef=degraded:,exc:,watchdog:,pending:`                                          | `/pub/` refresher                                                                                                                                                                            |
| `mem_gib=handoff:,rss:`                                                             | memory; plus `est:,meas:,budget:` and an `admit=inflight:,rows_hmin:,grid_b_hmin:` group while a sliding session reported in-flight work within two `ADMISSION_TELEMETRY_INTERVAL_S` periods |
| `gc=n:,pause_s:`                                                                    | cyclic GC                                                                                                                                                                                    |
| `backfill=v:,slots:k/n,queued:,done:,skipped:,partial:,failed_final:`               | backfill lane; `slots` is in flight / the cap in force ([section 4.5](#section-45-backfill-lane))                                                                                            |
| `backfill_db(hourly)=dirty:,stale:,awaiting:,partial_final:,cursor:`                | cheap `job_data` counts (`_backfill_census`) refreshed at most every `BACKFILL_CENSUS_INTERVAL_S` and repeated in between; `n/a` until the first count, and for an hour after a failed one   |

`census_error=<Type>` means the stats getter raised; the reporter's own counts still print.

The process census then appends, on every line:

| Token                                                                                                   | Meaning                                                                                                                                 |
| ------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------- |
| `uptime_s=` `census_gap_s=`                                                                             | process age; seconds since the previous census line (`-` on the first)                                                                  |
| `contract=`                                                                                             | `METRICS_CONTRACT_VERSION`                                                                                                              |
| `pass=n:,age_s:,state:,listing:`                                                                        | passes begun, age of the running pass, `running` or `idle`, and `open` / `done` for the running pass's day listing (`-` between passes) |
| `idle_s=producer:,rescan:,pub_ef:`                                                                      | seconds since each loop last iterated (`-` before its first)                                                                            |
| `phaseb=days_due:,last_age_s:,listed:`                                                                  | days whose Phase B scan is due again, age of the newest scan, jobs Phase B listed (process lifetime)                                    |
| `brake=on` / `brake=off`                                                                                | the backfill hourly rate brake (holds the lane's slots at 0 by design)                                                                  |
| `ready_oldest_s=`                                                                                       | age of the oldest ready ref, counted from the first census that saw it                                                                  |
| `pub_ef_age_s=`                                                                                         | seconds since the last finished `/pub/` EF refresh                                                                                      |
| `totals=done:,failed:,prewarm_failed:,gate_failed:,partial_final:,stall_exit:,prewarm_worker_replaced:` | process-lifetime sums of the finished passes plus the running one; a restart resets them                                                |

Other log lines:

- `metrics backfill status: version= window_start= remaining_dirty= remaining_stale= awaiting_ingest= partial_final= cursor_end_time= min_slots= fresh_reserve= pool= enabled= quiescence_days=` (`--backfill-status`).
- `metrics backfill: jid= failed_final version= last_error=`; `metrics scheduler: fresh window relisted while the backfill lane keeps the pass open`.
- `metrics_deferred_coverage jid= start_ok= end_ok= ... hosts_covered=N/M` (once per jid per pass).
- `metrics scheduler: listing done; leaving N not-ready jid(s) to the next pass`.
- `metrics scheduler: pass N done; next pass in Ss pass_s= done= public_ef_last={...} performance_rank={filled, reconciled, poison, laps}`.
- `performance rank: filling filled_total= poison=` (hourly), `performance rank: fill done filled_total= poison= elapsed_s=`, `performance rank: reconcile lap N done rewritten_total= poison=`, `performance rank: jid=X rank refresh failed, skipped: ...` (once per jid), `performance rank: listing failed: ...`.
- `metrics scheduler: jid=X failed N times; retrying daily (last=...)`, prefixed `ACTION_REQUIRED kind=backfill_failed_final` for a backfill job that is then closed out.
- `metrics scheduler: WARNING /pub/ EF refresh degraded consecutive= degraded_total= stats=` after each degraded background refresh, prefixed `ACTION_REQUIRED kind=pub_ef_degraded` when the refresh raised, a worker failed (`worker_exceptions`), or `consecutive=` reaches 2; one refresh that only tripped the no-progress watchdog still writes its artifacts and stays untagged.
- `metrics scheduler: /pub/ EF artifacts degraded {...}`: the phase line; prefixed `ACTION_REQUIRED kind=pub_ef_degraded` on the blocking path only (the background refresher tags the line above).
- `ACTION_REQUIRED kind=stall_exit metrics scheduler: stall exit triggered (stall_reason=...); exiting for supervisor restart.`
- `update_metrics boot_ready pid= process_id= build= abi= gil= mode=continuous contract= codon= codon_required= pool= workers= days= backfill= memory_budget_gib= previous_exit= exit_code= exit_reason= drain_s= stall_reason=` once per continuous boot, after the background threads start; the previous exit is read from `{archive_dir}/.update_metrics_last_exit.json` (`UPDATE_METRICS_LAST_EXIT`).
- `update_metrics thread_start role=<role>` once per role per process (`UPDATE_METRICS_THREAD_ROLES`).
- `metrics scheduler: candidate rescan failed day= errors_total=` (at most once per 300 s).
- `Finished metrics scheduler ... processed= failed= metrics_ok_total= prewarm_failed_total= ... deferred_meta_size= ...`.
- `plot prewarm failed jid= kind=`, `type_detail artifact prewarm failed jid= type=` (Django logger, warning level).
- `codon_metrics status=enabled module=hpcperfstats_codon_metrics gil=off dir=/opt/hpcperfstats/codon_metrics required=1` at boot (or `status=disabled reason=... required=0|1`; `required=1` exits with `ACTION_REQUIRED kind=codon_unavailable update_metrics refusing to start: ...`).
- `Metrics absolute pool effective_cores= metrics_pool_processes=` and `metrics scheduler: memory budget bytes= base= pct= headroom_mib=` at boot.
- `Candidate iterators ready for N day(s); first keyset/readiness ...` when a pass has listed its days.
- `metrics scheduler: listing query failed day=<DAY>; cooling down Ns: <ERROR>`; the day is listed again after the cooldown.
- `metrics scheduler: no progress for Ss; exiting producer (attempted_total= candidate_jids= deferred_not_ready= rescan_backlog=).`
- `metrics scheduler: window_rollover today= old_end= new_end=` once per local day; `metrics scheduler: window_rollover census failed <TYPE>`.
- `jid=X compute complete total= metrics= ...` per finished job.
- `prewarm process pool: ready processes= max_tasks_per_child= stall_timeout_s=` and `prewarm process pool: worker replaced reason= rebuilds=`.
- `plot artifact prewarm failed: <ERROR>`; for a stalled prewarm worker the error is `prewarm worker exceeded Ns jid=X; killed`.
- `metrics scheduler: /pub/ EF refresh failed: <ERROR>`.
- `<CONTEXT>: database unavailable, exiting: <ERROR>` from `run_with_db_retry` and the other database-availability paths (exit 2).
- `<CONTEXT>: abandoned task after pool reset, not exiting: <ERROR>` replaces that line when the failing thread runs a task that `SyncTimedbThreadPool.terminate` abandoned: `reset_pool_hard` socket-shuts the task's backend, libpq reports "server closed the connection unexpectedly", the task ends and the process keeps running.

Exit codes: 0 normal or shutdown, 1 stall exit or `--jid` failure, 2 database unavailable, 143 SIGTERM.

### Section 7.1 Deploy smoke checks

The deploy smoke grades each tier's update_metrics log and database facts with the checks in `tests/metrics_smoke/checks.py` and writes `metrics_t<N>/report.json` (`python3 -m metrics_smoke.analyze`).
The line and token table is `tests/metrics_smoke/signatures.py`; the component registry and the thresholds named below are in `tests/metrics_smoke/components.py`.
A check that cannot read its input is `skipped`, never a pass; a continuous-only check is `n/a` for a `strict_date` run; a T0 that ends before the first census is `skipped` with the `too-early` tag.

| Check                                     | Tiers  | Fails (or warns) on                                                                                                                                                                                                                                                                         |
| ----------------------------------------- | ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `METRICS-T0-BOOT-READY`                   | T0     | no `boot_ready` within `BOOT_READY_FAIL_S` of the container start, or a Codon refusal                                                                                                                                                                                                       |
| `METRICS-T0-PREVIOUS-EXIT`                | T0     | the process before the deploy `crashed`, or exited on a stall or database loss (warn: `drain_killed`)                                                                                                                                                                                       |
| `METRICS-T0-BOOT-CONFIG`                  | T0     | `boot_ready` lacks pool tokens, its `pool=` differs from `metrics_pool_processes=`, or its `contract=` differs from the installed code (warn: memory budget mismatch)                                                                                                                       |
| `METRICS-T0-ROLES`                        | T0     | a required role logs no `thread_start`, a role logs twice, an unknown role, or a pool role missing after its pool had work                                                                                                                                                                  |
| `METRICS-CODON`                           | all    | Codon kernel required but refused or disabled (warn: disabled, not required)                                                                                                                                                                                                                |
| `METRICS-RESTART`                         | all    | a `boot_ready` after the deploy's own whose previous exit is not a clean shutdown, or a restart with no `boot_ready` (warn: restart after a clean shutdown)                                                                                                                                 |
| `METRICS-LAST-EXIT-RECORD`                | all    | `.update_metrics_last_exit.json` missing, invalid or not `running` (warn: another `process_id`)                                                                                                                                                                                             |
| `METRICS-CENSUS-ALIVE`                    | all    | a census gap above `CENSUS_GAP_FAIL_S`                                                                                                                                                                                                                                                      |
| `METRICS-TOTALS-RESET`                    | all    | a `totals=` key or `uptime_s` falls with no `boot_ready` between the two census lines                                                                                                                                                                                                       |
| `METRICS-CENSUS-ERROR`                    | all    | warn: `census_error=` on a census line                                                                                                                                                                                                                                                      |
| `METRICS-PASS-CADENCE`                    | all    | no pass began, or `pass=state:idle` longer than `PASS_IDLE_FAIL_S`                                                                                                                                                                                                                          |
| `METRICS-LISTING-PROGRESS`                | T0, T1 | no listing line and no running pass                                                                                                                                                                                                                                                         |
| `METRICS-LISTING-STALL`                   | all    | `listing:open` with no finished job for `LISTING_OPEN_FAIL_S`                                                                                                                                                                                                                               |
| `METRICS-LISTING-FAILED`                  | all    | one day's listing query failed `LISTING_FAILS_PER_DAY_FAIL` times (warn: fewer)                                                                                                                                                                                                             |
| `METRICS-RESCAN`, `METRICS-PRODUCER`      | all    | `idle_s=rescan:` or `idle_s=producer:` above `STALL_EXIT_AFTER_S` in a running pass, or the producer's `no progress` exit                                                                                                                                                                   |
| `METRICS-RESCAN-FAILED`                   | all    | warn: `candidate rescan failed` lines                                                                                                                                                                                                                                                       |
| `METRICS-READINESS-DEGRADED`              | all    | warn: the deferred queue gauge `q` rising on `DEFERRED_RISING_LINES` census lines in a row, or strict `timeouts` rising (`quar` counts quarantines for the process life and is not graded)                                                                                                  |
| `METRICS-ADMISSION`                       | all    | jobs ready with nothing in flight for `STALL_EXIT_AFTER_S`                                                                                                                                                                                                                                  |
| `METRICS-COMPUTE`                         | all    | `batch idle_s` above `STALL_EXIT_AFTER_S` with jobs in flight, or no finished job across `COMPLETED_WINDOW` census lines with jobs ready                                                                                                                                                    |
| `METRICS-COMPLETIONS`                     | all    | `totals done` rose in the last hour while `jobs done_1h` reads 0                                                                                                                                                                                                                            |
| `METRICS-FAILING`                         | all    | newest census `fail=daily:` at least `FAILING_DAILY_FAIL`, or `failing:` above 0 on the last `COMPLETED_WINDOW` census lines (warn: newest `failing:` above 0)                                                                                                                              |
| `METRICS-DB-UNAVAILABLE`                  | all    | any `database unavailable, exiting` line; the `abandoned task after pool reset, not exiting` line is classified and no check grades it                                                                                                                                                      |
| `METRICS-STALL-EXIT`                      | all    | any stall-exit line, or `totals stall_exit` above 0                                                                                                                                                                                                                                         |
| `METRICS-FRESH-COVERAGE`                  | T1, T2 | jobs ended 2-26 h ago with computed metrics (`metrics_version` set and not a `gate_failed` job) below `Q2_FAIL_PCT` (warn: below `Q2_WARN_PCT`), or stamped above the contract; the finding reports the `gate_failed` count; jobs with a runtime below `METRICS_MIN_RUNTIME_S` are left out |
| `METRICS-GATE-FAILED`                     | T1, T2 | share of jobs ended 2-26 h ago that are `gate_failed` (window telemetry still missing `metrics_readiness_host_wait_seconds` after the job ended) above `GATE_FAILED_FAIL_PCT` (warn: above `GATE_FAILED_WARN_PCT`); late data heals them (ingest marks the job `dirty`); same runtime floor |
| `METRICS-PREWARM`                         | all    | `prewarm=oldest_s:` above `PREWARM_OLDEST_FAIL_S`                                                                                                                                                                                                                                           |
| `METRICS-PREWARM-KILLED`                  | all    | `PREWARM_KILL_FAIL_JOBS` or more jobs with a killed or replaced prewarm worker, or one job killed twice (warn: fewer)                                                                                                                                                                       |
| `METRICS-ARTIFACTS`                       | T1, T2 | computed jobs of 2-26 h ago with plot and detail artifacts below `ARTIFACT_FAIL_PCT` (warn: below `ARTIFACT_WARN_PCT`); `gate_failed` jobs (artifacts deleted by the gate) and jobs below `METRICS_MIN_RUNTIME_S` are left out                                                              |
| `METRICS-PHASE-B`                         | T1, T2 | days due with the newest Phase B scan older than `PHASE_B_AGE_FAIL_S` (warn at T2: `listed` flat since T1 with days due)                                                                                                                                                                    |
| `METRICS-BACKFILL-PROGRESS`               | T1, T2 | census `backfill` done, skipped and failed_final did not rise, and the remaining jobs (exact facts counts, else census `backfill_db(hourly)` counts) did not fall since the previous tier while lane slots were free and the brake off; planner estimates that did not fall are `skipped`   |
| `METRICS-BACKFILL-SLOTS`                  | T1, T2 | 0 slots in flight on every census with stale jobs left and the brake off                                                                                                                                                                                                                    |
| `METRICS-BACKFILL-CURSOR`                 | T1, T2 | the `backfill_cursor` row unchanged since the previous tier while jobs remain                                                                                                                                                                                                               |
| `METRICS-BACKFILL-FAILED-FINAL`           | all    | `ACTION_REQUIRED kind=backfill_failed_final` (warn: failed_final rows on jobs ended 2-26 h ago)                                                                                                                                                                                             |
| `METRICS-PARTIAL-FINAL`                   | T2     | a backfill job ended after the quiescence cutoff stored `partial_final`                                                                                                                                                                                                                     |
| `METRICS-DIRTY-STALE`                     | T1, T2 | oldest `metrics_dirty_at` older than `DIRTY_OLDEST_FAIL_S`; jobs below `METRICS_MIN_RUNTIME_S` are left out                                                                                                                                                                                 |
| `METRICS-PUB-EF`                          | all    | `pub_ef_age_s` above `PUB_EF_AGE_FAIL_S`, or no refresh in that much uptime                                                                                                                                                                                                                 |
| `METRICS-PUB-EF-DEGRADED`                 | all    | a refresh-failed line, `consecutive=` at `PUB_EF_CONSECUTIVE_FAIL`, worker exceptions or `error` in the stats, or 2+ degraded refreshes (warn: one watchdog timeout)                                                                                                                        |
| `METRICS-ROLLOVER`                        | T2     | two rollovers for one day, or none after the deploy crossed a local midnight                                                                                                                                                                                                                |
| `METRICS-GC-MEMORY`                       | all    | warn: GC pauses above `GC_PAUSE_SHARE_WARN` of uptime, or `rss` above the budget                                                                                                                                                                                                            |
| `METRICS-PERF-RANK`                       | all    | warn: performance rank listing or per-job failures (a T0 with no line is `too-early` until `RANK_PROGRESS_LOG_INTERVAL_S` after its `thread_start`)                                                                                                                                         |
| `METRICS-ERRORS`                          | all    | warn: ERROR or WARN lines no other check grades, counted per class                                                                                                                                                                                                                          |
| `METRICS-LOG-WINDOW`, `METRICS-TELEMETRY` | all    | warn: the capture starts late, or the image logs no update_metrics telemetry                                                                                                                                                                                                                |

## Section 8 Knobs and constants

`[PIPELINE]` keys with their defaults from `conf_parser.py`; operator guidance for the main ones is in [Pipeline configuration](pipeline-configuration.md#update_metrics-pools).

| Key                                           | Default           | Governs                                                                                                        |
| --------------------------------------------- | ----------------- | -------------------------------------------------------------------------------------------------------------- |
| `metrics_pool_processes`                      | 32                | worker threads (free-threaded 3.14t), sliding `max_inflight`                                                   |
| `metrics_scheduler_pass_interval_s`           | 60                | idle between passes of the continuous loop                                                                     |
| `metrics_public_ef_interval_s`                | 3600              | background `/pub/` refresh period (minimum 60)                                                                 |
| `metrics_scheduler_mode`                      | global_priority   | round-robin over days, or `strict_date` (per-day passes)                                                       |
| `metrics_scheduler_ready_queue_target`        | 100               | ready-queue cap, probe target                                                                                  |
| `metrics_idle_slot_supplement_enabled`        | yes               | sliding session (continuous) vs barrier batches                                                                |
| `metrics_supplement_sample_soft_max`          | 10000             | prefer supplement jobs with `estimated_sample_count` below this                                                |
| `metrics_supplement_sample_hard_max`          | 80000             | never supplement at or above this sample count (at least the soft max)                                         |
| `metrics_plot_prewarm_mode`                   | pipeline_required | `inline` runs prewarm on the consumer thread                                                                   |
| `metrics_prewarm_processes`                   | auto              | Bokeh prewarm worker processes: `auto` = one per metrics thread, `0` = prewarm on the metrics threads          |
| `metrics_prewarm_max_tasks_per_child`         | 100               | tasks a prewarm worker runs before it is recycled; `0` = never                                                 |
| `metrics_memory_budget_pct`                   | 40                | in-flight memory budget as a percent of the memory base; `0` = count cap only                                  |
| `metrics_memory_budget_head_wait_s`           | 600               | how long an oversized ready job may be passed before its lane waits for it                                     |
| `metrics_admit_headroom_mib`                  | 16384             | minimum memory headroom for a new job while another runs; `0` = off                                            |
| `metrics_plot_aggregate_time_slice_s`         | 3600              | plot aggregate SQL time slice (minimum 60)                                                                     |
| `metrics_plot_aggregate_max_host_time_points` | 1000000           | maximum host x time rows per plot aggregate frame                                                              |
| `metrics_run_poll_timeout_s`                  | 5                 | session poll timeout                                                                                           |
| `metrics_run_stall_timeout_s`                 | 900               | session / imap no-progress stall detection                                                                     |
| `metrics_worker_statement_timeout_ms`         | 120000            | worker compute statement timeout                                                                               |
| `metrics_copy_statement_timeout_ms`           | 600000            | each host_data COPY (8 hosts x at most 15 min); pipeline only, web keeps the portal timeout                    |
| `metrics_persist_statement_timeout_ms`        | 120000            | persist statement timeout                                                                                      |
| `metrics_persist_lock_timeout_ms`             | 10000             | persist lock timeout                                                                                           |
| `metrics_gc_threshold`                        | 0                 | `gc.set_threshold` at scheduler start; `0` = interpreter default                                               |
| `metrics_proxy_reject_jid_batch_size`         | 48                | jids per proxy readiness batch (minimum 8)                                                                     |
| `metrics_compute_batch_max_window_s`          | 0.0               | barrier path: maximum sum of job window seconds per batch; `0` disables                                        |
| `metrics_compute_batch_max_single_job_s`      | 0.0               | barrier path: maximum window seconds of one job in a batch; `0` disables                                       |
| `metrics_compute_batch_unknown_runtime_s`     | 172800.0          | window seconds assumed when job times are unknown                                                              |
| `metrics_compute_watchdog_s`                  | 120.0             | barrier path: metrics-phase wall per batch before the batch cap halves                                         |
| `metrics_compute_total_watchdog_s`            | 0.0               | barrier path: full batch wall watchdog; `0` uses the metrics-only watchdog                                     |
| `metrics_sentinel_min_coverage`               | 0.5               | a host series with a smaller valid-sample share is excluded from the metric                                    |
| `metrics_sentinel_scale_partial_sums`         | no                | scale a host-summed metric by hosts / remaining hosts when some hosts are static; `no` gives the value None    |
| `metrics_sentinel_partial_device_max_frac`    | 0.30              | largest unreadable-device share a collapsed sample is scaled up for; above it the sample is a gap              |
| `metrics_sentinel_fill_max_gap_s`             | 900               | longest interior sentinel gap, in seconds, that metrics interpolate                                            |
| `metrics_sentinel_fill_max_frac`              | 0.10              | largest share of a host series' buckets metrics may interpolate                                                |
| `metrics_deferred_not_ready_retry_s`          | 10.0              | first deferred readiness retry, doubling to 300 s                                                              |
| `metrics_deferred_not_ready_max_retries`      | 30                | deferred retries before quarantine                                                                             |
| `metrics_deferred_not_ready_max_age_s`        | 900.0             | deferred age before quarantine                                                                                 |
| `metrics_deferred_not_ready_quarantine_s`     | 300.0             | deferred quarantine interval                                                                                   |
| `metrics_readiness_require_window_coverage`   | yes               | coverage gate and gate-failure writes                                                                          |
| `metrics_readiness_start_margin_seconds`      | 600               | per-host coverage tolerance after Slurm `start_time`                                                           |
| `metrics_readiness_end_margin_seconds`        | 600               | per-host coverage tolerance before Slurm `end_time`                                                            |
| `metrics_readiness_host_wait_seconds`         | 21600             | wait for every host; also the earliest gate-failure write (fresh lane only)                                    |
| `metrics_backfill_enabled`                    | yes               | backfill lane ([section 4.5](#section-45-backfill-lane)); `no` keeps only the dirty catch-up of processed jobs |
| `metrics_backfill_min_slots`                  | 0                 | floor of the lane's work-conserving slot cap; `0` = `metrics_pool_processes // 5`, at least 1                  |
| `metrics_backfill_fresh_reserve_slots`        | 2                 | pool threads never given to the lane, so an arriving fresh job starts at once; clamped below the pool size     |
| `metrics_backfill_quiescence_days`            | 7                 | days a skipped old job waits with no new host_data before a partial compute                                    |
| `metrics_backfill_max_jobs_per_hour`          | 0                 | sliding-hour ceiling on backfill admits (DB load brake); `0` = unlimited                                       |

Code constants:

- `ARTIFACT_BUILD_RETRY_LIMIT = 3`, `JOB_FAILURE_BACKOFF_S`, `ARTIFACT_CATCHUP_INTERVAL_S = 3600`, `RESCAN_RECENT_DAYS = 2`, `PUBLIC_EF_POOL_THREADS = 4`, `STALL_EXIT_AFTER_SECONDS = 900`, `BACKFILL_RATE_WINDOW_S = 3600`, `SHUTDOWN_POLL_S = 1.0`.
- `METRICS_MIN_RUNTIME_S = 300` (`site/lib/machine/cache_utils.py`): the shortest job runtime update_metrics lists; the dirty stamps and Admin Monitor Q2 count by the same rule.
- `METRICS_CONTRACT_VERSION` (`lib/metrics.py`, value 19): bump it on any metric semantics change (catalog members, formulas, aggregation rules, units), and the lane recomputes every job, newest first.
  Untagged `host_data` rows on hosts a job holds alone count toward the job (`job_exclusive_hosts` in `lib/job_host_data_scope.py`).
