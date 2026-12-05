---
paths:
  - "monitor/src/**/*dcgm*"
  - "monitor/src/**/*dcgm*/**"
  - "monitor/src/*dcgm*"
  - "monitor/src/job_proc_discover.c"
  - "monitor/src/monitor_daemon.c"
  - "monitor/src/path_open_fail_once.*"
  - "monitor/src/path_open_fail_once.*/**"
  - "monitor/src/stats_buffer*.c"
  - "monitor/src/stats_buffer*/**/*.c"
  - "monitor/src/stats_spool.*"
  - "monitor/src/stats_spool.*/**"
---
# Monitor memory bounds

Daemon memory stays bounded - RAM window plus disk spool, no uncapped inserts, no per-sample vendor engine setup, no per-pid entries in long-lived lists, st_end for every st_begin resource, the unit memory cap, and run_memory_soak.sh behind every memory claim

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

`hpcperfstatsd` runs for months on every compute node; any growth that tracks uptime, outage length, pid churn or SIGHUP count ends in an OOM kill of the unit.
Every change on the trigger paths keeps these bounds.

## Bounds

1. RAM holds at most H entries; the backlog lives in the spool.
   The ring holds about two send intervals (`H = 2 * ceil(send_freq / sample_freq) + 4`).
   An insert that takes the ring past H appends the oldest entry to the disk spool (`stats_spool.c`, `-t` dir) and frees it.
   `buffer_hours` sizes the spool, never the ring.
   Only a spool write failure keeps samples in RAM, capped at `STATS_SPOOL_RAM_FALLBACK_SEC` of samples (6 h) with overwrite, and the spool is retried every `STATS_SPOOL_RETRY_SEC`.
2. No uncapped insert paths.
   Every path that adds to the ring, the spool index or any other daemon-lifetime container checks a cap before it grows.
   A new list, array or hash that lives across samples states its cap in a comment and has a unit test that drives it past the cap.
3. No vendor engine is set up and torn down per sample; failures back off.
   A fetch, group or watch failure drops only the per-attempt state (`nvidia_gpu_runtime_reset_groups`), keeps the engine (the embedded DCGM session), and retries on a backoff (`dcgm_retry_backoff_*`: 1, 2, 4, 8, 16, then every 20 samples).
   Rows during the backoff carry sentinels (`.claude/rules/monitor/monitor-value-sentinel-contract.md`), never a fresh engine per tick.
4. No per-pid paths in long-lived lists.
   `/proc/<pid>/...` paths and other per-process names never enter `path_open_fail_once` or any list that outlives one scan; a short-lived process that races a scan is skipped, not recorded.
   The failed-path list resets once per window (`path_open_fail_reset_skips`) and drops paths that did not fail again, so it holds at most one window of failures.
5. Every `st_begin` resource has an `st_end`.
   A type that opens fds, maps memory, starts an engine or allocates per-device state in `st_begin` releases it in `st_end`.
   SIGHUP runs `st_end` then `st_begin`, so repeated reloads hold no more than one begin's resources (`tests/test_stats_runtime_st_end.c`).
   Exception: a vendor engine whose stop/start itself leaks (embedded DCGM, ~200 KiB per cycle) is kept across `st_end` and released at process exit (`atexit`) and by `st_disable` when the enable pass leaves the type disabled (`tests/test_stats_runtime_type_controls.c`, `tests/test_nvidia_gpu_dcgm_reset.c`).
6. The unit keeps its memory cap.
   `src/hpcperfstats.service` keeps `MemoryAccounting=yes`, `MemoryHigh=256M` and `MemoryMax=512M` (`tests/test_service_unit_contract.sh`; `.claude/rules/monitor/monitor-systemd-service-contract.md`).
   On cgroup v1 (RHEL/Rocky 8 default; `stat -fc %T /sys/fs/cgroup` is `tmpfs`, v2 is `cgroup2fs`) only `MemoryMax` applies (`memory.limit_in_bytes`): the 512M OOM cap holds, `MemoryHigh` adds no reclaim pressure and the cgroup has no `memory.events`.
   Spool page cache is charged to the unit, so spool writes start writeback (`sync_file_range`) and drop written and consumed ranges (`POSIX_FADV_DONTNEED`).
7. A memory claim needs `run_memory_soak.sh`.
   Any statement that a change lowers, bounds or does not raise RSS or `memory.current` cites a `measurement/bin/run_memory_soak.sh` run (`verdict.txt`), with the binary, node, duration and outage shape.
   A unit test or Valgrind run proves no leak, not a bound.

## Checks

- Unit tests for the bound you touch: `test_stats_spool`, `test_ring_buffer`, `test_nvidia_gpu_dcgm_reset`, `test_stats_runtime_st_end`, `test_stats_runtime_phase`, `test_path_open_fail_once`.
- `run_valgrind_check.sh` (`.claude/rules/monitor/monitor-valgrind-cpp-linter-gate.md`) for leaks.
- `measurement/bin/run_memory_soak.sh` for any RSS or cgroup memory claim.

## Overlap

- `.claude/rules/monitor/monitor-jitter-and-fidelity-priority.md` - per-tick cost; the spool's per-tick I/O stays within the resend budget and collectors stay untouched.
- `.claude/rules/monitor/monitor-dcgm-integration.md` - the two-level DCGM teardown, backoff and module deny list in detail.
- `.claude/rules/monitor/monitor-systemd-service-contract.md` - the unit's sandbox and memory cap lines.
