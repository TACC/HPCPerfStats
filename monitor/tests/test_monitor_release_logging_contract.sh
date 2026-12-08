#!/bin/sh
# Regression: release logging gates (startup summary, hourly timer, first-fail classes).
set -e

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "${ROOT}"

grep -q 'monitor_log_release_startup_summary' src/monitor.c \
  || { echo "monitor.c must emit release startup summary" >&2; exit 1; }
grep -q 'define MONITOR_RELEASE_HOURLY_SEC 3600' src/monitor_release_log.h \
  || { echo "monitor_release_log.h must define the one-hour release period" >&2; exit 1; }
grep -q '(double)MONITOR_RELEASE_HOURLY_SEC, (double)MONITOR_RELEASE_HOURLY_SEC' src/monitor.c \
  || { echo "hourly_status_timer must run every MONITOR_RELEASE_HOURLY_SEC" >&2; exit 1; }
grep -q 'monitor_daemon_hourly_status_cb' src/monitor_daemon.c \
  || { echo "monitor_daemon.c must implement hourly status callback" >&2; exit 1; }
grep -q 'hourly_status_timer' src/monitor.c \
  || { echo "monitor.c must start hourly_status_timer in release" >&2; exit 1; }
grep -q 'rmq_note_send_failure' src/stats_buffer_rmq.c \
  || { echo "stats_buffer_rmq.c must gate RMQ failure ERROR via first-fail helper" >&2; exit 1; }
grep -q 'stats_buffer_rmq_get_failure_counts' src/stats_buffer.h \
  || { echo "stats_buffer.h must export RMQ failure counters" >&2; exit 1; }
grep -q 'monitor_log_debug' src/monitor_options.c \
  || { echo "monitor_options.c must demote conf echoes to monitor_log_debug" >&2; exit 1; }
# Conf apply must not echo keys with monitor_log_info. The single allowed line is the one-shot
# per-process notice for the retired emit_value_sentinels key.
retired_notice='monitor_log_info("%s: emit_value_sentinels in file %s is retired and ignored'
info_lines=$(grep -c 'monitor_log_info' src/monitor_options.c || true)
notice_lines=$(grep -cF "${retired_notice}" src/monitor_options.c || true)
if test "${info_lines}" -ne 1 || test "${notice_lines}" -ne 1; then
  echo "monitor_options.c must not use monitor_log_info for conf echoes" >&2
  exit 1
fi

grep -q 'MONITOR_REL_FAIL_RING_RESEND' src/monitor_daemon.c \
  || { echo "monitor_daemon.c must latch ring resend failures" >&2; exit 1; }
grep -q 'ring_resend_fail_delta' src/monitor_daemon.c \
  || { echo "hourly status must include ring_resend_fail_delta" >&2; exit 1; }
grep -q 'ib_mad_fail_delta' src/monitor_daemon.c \
  || { echo "hourly status must include ib_mad_fail_delta" >&2; exit 1; }
grep -q 'opa_mad_fail_delta' src/monitor_daemon.c \
  || { echo "hourly status must include opa_mad_fail_delta" >&2; exit 1; }
# Contention enters the hourly WARN limit suppressed count in the hourly line; the startup Config
# line names the contention settings in force.
grep -q 'pmu_contention_enter_delta=%lu' src/monitor_daemon.c \
  || { echo "hourly status must include pmu_contention_enter_delta" >&2; exit 1; }
grep -q 'MONITOR_REL_FAIL_PMU_CONTENTION' src/perf_util_contention.c \
  || { echo "perf_util_contention.c must count suppressed contention enters" >&2; exit 1; }
# One definition for both hourly periods: the contention WARN / INFO limit is the status period.
grep -q 'MONITOR_RELEASE_HOURLY_SEC \* NS_PER_S' src/perf_util_contention.c \
  || { echo "contention WARN / INFO limit must be MONITOR_RELEASE_HOURLY_SEC" >&2; exit 1; }
if test "$(grep -rhE 'define [A-Z_]+ 3600$' src | wc -l)" -ne 1; then
  echo "a second 3600 s period is defined in src (use MONITOR_RELEASE_HOURLY_SEC)" >&2
  exit 1
fi
grep -q 'cpu_counter_mode=%s pmu_contention=%d/%.2f/%ds;' src/monitor.c \
  || { echo "startup Config line must carry pmu_contention=<window>/<threshold>/<hold>s" >&2; exit 1; }
grep -q 'MONITOR_REL_FAIL_OPA_MAD' src/opa.c \
  || { echo "opa.c must use OPA MAD first-fail counter" >&2; exit 1; }
grep -q 'opa_mad_dyn_available' src/opa.c \
  || { echo "opa.c must gate MAD on opa_mad_dyn_available when dlopen" >&2; exit 1; }
grep -q 'monitor_stderr_quiet_begin' src/ib_mad.c \
  || { echo "ib_mad.c must quiet stderr around MAD RPC" >&2; exit 1; }
grep -q 'MONITOR_REL_FAIL_IB_MAD' src/ib_mad.c \
  || { echo "ib_mad.c must use IB MAD first-fail counter" >&2; exit 1; }
grep -q 'MONITOR_REL_FAIL_NVIDIA_ZERO' src/nvidia_gpu.c \
  || { echo "nvidia_gpu.c must first-fail zero-row warnings" >&2; exit 1; }
# Release must not emit ungated per-attempt socket/login detail ERROR strings.
if grep -n 'ERROR("socket failed to open")' src/stats_buffer_rmq.c >/dev/null 2>&1; then
  echo "stats_buffer_rmq.c must not emit ungated release socket ERROR" >&2
  exit 1
fi
if grep -n 'ERROR("amqp login failed")' src/stats_buffer_rmq.c >/dev/null 2>&1; then
  echo "stats_buffer_rmq.c must not emit ungated release login ERROR" >&2
  exit 1
fi

echo "test_monitor_release_logging_contract passed"
