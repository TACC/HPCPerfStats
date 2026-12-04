# update_metrics batch resilience incidents

Historical record, 2026-12-04. Not maintained.

This record keeps the dated production evidence and introduction dates that were removed from the `update-metrics-batch-resilience` rule when it was condensed for Claude Code.
The contracts themselves stay in the rule.

## Introduction dates of the contracts

| Date | Contract |
| --- | --- |
| 2026-10-30 | Scheduler default becomes one continuous sliding session; supervised passes loop in-process (pass cadence). |
| 2026-10-31 | Prewarm worker processes (`lib/prewarm_process_pool.py`); backfill lane "skip, never defer" (user decision 2026-10-31: whole-database recompute speed matters). |
| 2026-11-01 | `_in_window_per_host_bounds` index-probe exception; backfill lane turn every fill. |
| 2026-11-02 | Columnar COPY statement timeout (`metrics_copy_statement_timeout_ms`). |
| 2026-11-21 | Memory admission (count and memory bounded); frame release through the one-slot `HANDOFF` box. |

## Incidents

- COPY timeout (2026-11-02), hs04: 4 hosts x 15 min alone took 268 s at ~10 ms/read during `fstrim`, so a 120 s statement cancel only made the bisect re-read the same rows.
- `_in_window_per_host_bounds` (2026-11-01), hs04 production: `SELECT host, MIN(time), MAX(time) ... GROUP BY host` read ~1.4M index entries per 16 hosts x 1 h, 5-14 s per slice on PowerStore NVMe/TCP at ~12 ms/read; 31 statement timeouts in 12 h starved the producer and the backfill lane.
- Memory admission (2026-11-21), hs04 OOM at ~188 GB RSS: a fixed golden-corpus 201 rows per host-minute let RSS reach ~2x the budget and the cgroup OOM-killed update_metrics.
- Hosts-squared cost term, hs04 job 100430 (162 hosts): 1254 B/row peak against 140; the second `nhosts` factor was retired from the cost model.
- One row per (jid, metric), hs04 2026-11-23: about half of `dram_bw_node_imbalance` rows were stale `imc` NULLs.
- `time_imbalance` complexity (stall audit finding #19): the former `O(nhosts x nt^2)` implementation produced the process-worker signature `MetricsComputeJobTimeoutError: compute_metrics exceeded 900s` on ~48-54 host / multi-hour jobs.
- Backfill lane turn (2026-11-01), hs04: a loop `break` on fresh prefetch skipped the lane: `backfill_cursor_end_time=none`, 28718 stale, 0 admits in 16 h.
