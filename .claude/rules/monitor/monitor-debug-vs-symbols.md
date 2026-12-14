---
paths:
  - "monitor/**/**/*.am"
  - "monitor/**/*.am"
  - "monitor/configure.ac"
  - "monitor/src/ib_mad.c"
  - "monitor/src/monitor.c"
  - "monitor/src/monitor_daemon.*"
  - "monitor/src/monitor_daemon.*/**"
  - "monitor/src/monitor_log.*"
  - "monitor/src/monitor_log.*/**"
  - "monitor/src/monitor_options.c"
  - "monitor/src/monitor_release_log.*"
  - "monitor/src/monitor_release_log.*/**"
  - "monitor/src/nvidia_gpu.c"
  - "monitor/src/opa.c"
  - "monitor/src/opa_mad_*.c"
  - "monitor/src/opa_mad_*/**/*.c"
  - "monitor/src/opa_umad*.c"
  - "monitor/src/opa_source.c"
  - "monitor/src/roofline_hw_peak.c"
  - "monitor/src/roofline_hw_peak_detect.c"
  - "monitor/src/stats_buffer_rmq.c"
---
# Monitor: debug build vs debug symbols vs release logging

`--enable-debug` vs compiler `-g` / symbol tables; release vs DEBUG logging

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

## Debug macro vs symbols

- `--enable-debug` (or the project's equivalent) typically controls compile-time `DEBUG` macros: extra logging, verbose syslog, diagnostic branches, and possibly assert-like checks. Treat it as behavioral debug, not merely "symbols."
- `-g` / DWARF: Debug symbols for **gdb**/`perf` can be present without defining `DEBUG`. Release-style builds may still use `-g` for separate debuginfo (RPM) or post-mortem analysis; do not conflate "has `-g`" with "daemon spews verbose logs."
- When documenting or answering "is this a debug build?", distinguish:
  - Macro `DEBUG` -> verbose code paths, extra prints.
  - Optimizer level (`-O0` vs `-O2`) -> debugging vs production performance.
  - Symbols -> stack traces in gdb without changing runtime behavior.
- Changing `configure.ac` defaults for CFLAGS should be reviewed for static bundle and RPM expectations (see monitor-version-and-packaging, monitor-static-build-verification).
- RPM `hpc_debug_build`: spec sets `HPC_BUNDLE_ENABLE_DEBUG=1` so `build_static_bundle.sh` passes `--enable-debug` (DEBUG `/dev/shm` mirror). `-g3` symbols alone do not define `DEBUG`; release RPMs use `--disable-debug` (see monitor-debug-shm).

## Release (`!DEBUG`) operational logging

Release builds must stay quiet in the journal:

1. Startup - compact block after types init: version, enabled `st_name`s, one conf/probe line (`monitor_log_release_startup_summary` in `monitor.c`); the `Config:` line carries `pmu_contention=<window>/<threshold>/<hold>s`. Conf key echoes use `monitor_log_debug` (no-op without `DEBUG`).
2. Hourly rollup - `MONITOR_RELEASE_HOURLY_SEC` (`monitor_release_log.h`) `ev_timer` prints buffered/sent/resent, RMQ failure deltas, and named failure deltas (`ring_resend_fail`, `ib_mad_fail`, `nvidia_zero`, `opa_mad_fail`, `pmu_contention_enter_delta`). Tick-based `print_buffer_status` is DEBUG-only. The PMU contention WARN / INFO (`perf_util_contention`) is time-bounded: at most one each per hour (the same `MONITOR_RELEASE_HOURLY_SEC` as the hourly status line), kept across SIGHUP. Suppressed enters count in `pmu_contention_enter_delta`. Unlike the first-fail latches of item 3, success does not clear it.
3. Recurring failures (first-fail) - first failure of each class logs immediately; further attempts only increment counters until success clears latches (`monitor_release_log_*` / `monitor_release_fail_*`):
   - RMQ connect / queue / publish (`stats_buffer_rmq.c`)
   - Ring buffer resend `status != 0` (`monitor_daemon.c`)
   - IB MAD collect errors (`ib_mad.c`); libibmad `ibwarn` stderr is quieted around MAD open/query/close via `monitor_stderr_quiet_*`
   - OPA MAD (`opa.c`, `opa_umad.c`): with `--enable-opa-mad-dlopen`, if `liboib_utils` is missing, probe once then skip it (one-shot warn; no per-sample MAD ERROR). The per-port source latch (`opa_source.c`) logs one line per port at begin / SIGHUP only when the port reads umad (info) or has no traffic source (warn). Open/query failures of either MAD path (liboib_utils, libibumad) go through `opa_mad_report_fail`: `MONITOR_REL_FAIL_OPA_MAD` first-fail + hourly `opa_mad_fail_delta`; cooldown warn on streak threshold (`opa_mad_backoff.c`, >=300s).
   - `nvidia_gpu` zero-row warn (`nvidia_gpu.c`)
4. RMQ detail - per-attempt socket/login/publish `ERROR` strings are DEBUG-only; release relies on the latched class summary above.
5. Keep rare events: jobid load/unload, config reload, shutdown, init hard-failures, IB/OPA MAD cooldown warn (streak threshold).
6. Do not add logging on collect/sample hot paths (monitor-jitter-and-fidelity-priority). Roofline cadence-skip chatter is DEBUG-only.

DEBUG builds keep verbose timer/status/RMQ TRACE-style chatter.

## Overlap

- monitor-debug-shm - `/dev/shm` mirror requires behavioral `DEBUG`.
- monitor-c-conventions - daemon logging facade `monitor_log_*`.
- monitor-ib-sysfs-parsing - healthy HFI + missing `liboib_utils` is sysfs-only, not a fabric failure.
