#!/usr/bin/env bash
# mux_timer check (rpm_debug_shm_verify.sh, MUX_TIMER_CHECK): the daemon self-rotates every event
# set that does not fit its counters, so with it running and no other perf_event holder the
# kernel's perf multiplexing timer must not fire. Runs as root on a node with the debug RPM.
#
# 1. Other perf_event holders (bpftool eBPF attachments excluded): any -> NOT_RUN naming them,
#    since their own sets can arm the timer.
# 2. `perf record -a -e timer:hrtimer_expire_entry` for MUX_SECONDS (default 10) and `perf script`:
#    the perf_mux_hrtimer_handler expiries must be 0. A begin verdict `opened` in the daemon's
#    journal (a set handed to the kernel whole, e.g. Milan amd_df at a raised
#    perf_event_mux_interval_ms in full / auto) expects the timer instead (count > 0).
# 3. Local timer interrupts per CPU per s (/proc/interrupts LOC on x86, arch_timer on aarch64) over
#    MUX_LOC_SECONDS (default 30) with the unit running, then stopped (the unit is started again
#    on every path): running - stopped must stay within MUX_LOC_BOUND (default 10 per CPU per s).
#    Kernel rotation at the default interval measured +97 /s per CPU on GH200 (v31fit c642-041:
#    12.6 -> 110.0) and +997 /s on x86 (c460-220: 3.2 -> 1001.0); an idle node varies by under
#    1 /s per CPU between runs (c642-041 none 12.9 / reduced 12.6), so 10 separates the two.
# Exit 0 PASS, 1 FAIL, 2 NOT_RUN (no perf, tracepoint unavailable, foreign holder).
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib/node_check_common.sh
. "${HERE}/lib/node_check_common.sh"
SECONDS_REC="${MUX_SECONDS:-10}"
LOC_SECONDS="${MUX_LOC_SECONDS:-30}"
LOC_BOUND="${MUX_LOC_BOUND:-10}"
INTERRUPTS="${NC_INTERRUPTS:-/proc/interrupts}"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/mux-timer.XXXXXX")" || exit 2
STOPPED=0
# shellcheck disable=SC2317,SC2329  # invoked via trap
finish() {
  if test "${STOPPED}" = 1; then
    timeout 120 systemctl start "${NC_UNIT}"
    nc_wait_payload 900 "$(nc_mark)" ||
      echo "mux_timer: WARN: no full payload within 900 s after the start"
  fi
  rm -rf "${WORK}"
}
trap finish EXIT
trap 'exit 130' INT TERM

command -v perf >/dev/null 2>&1 || { echo "mux_timer: NOT_RUN: perf not installed"; exit 2; }
pid="$(nc_daemon_pid)" || { echo "mux_timer: FAIL: ${NC_UNIT} is not running"; exit 1; }
holders="$(nc_perf_holders "${pid}")"
if test -n "${holders}"; then
  echo "mux_timer: NOT_RUN: other perf_event holder(s): ${holders}"
  exit 2
fi

nc_journal_run "${WORK}/journal"
opened_re='(x86_core_perf: cpu_counter_mode=|arm_core_perf: cpu_counter_mode='
opened_re+='|amd_x86_uncore_df_[a-z0-9]+: .*open via direct perf).*: opened'
opened="$(grep -E "${opened_re}" "${WORK}/journal" | sed -E 's/: .*//' | sort -u | xargs)"
if ! timeout $((SECONDS_REC + 60)) perf record -q -a -e timer:hrtimer_expire_entry \
  -o "${WORK}/perf.data" -- sleep "${SECONDS_REC}" >"${WORK}/record.log" 2>&1; then
  echo "mux_timer: NOT_RUN: perf record of timer:hrtimer_expire_entry failed:" \
    "$(tail -n 1 "${WORK}/record.log")"
  exit 2
fi
n="$(timeout 300 perf script -i "${WORK}/perf.data" 2>/dev/null |
  grep -c 'function=perf_mux_hrtimer_handler')"
rc=0
if test -n "${opened}"; then
  if test "${n}" -gt 0; then
    echo "mux_timer: PASS: ${n} perf_mux_hrtimer_handler expiries in ${SECONDS_REC} s, expected" \
      "(begin verdict opened: ${opened})"
  else
    echo "mux_timer: FAIL: 0 perf_mux_hrtimer_handler expiries in ${SECONDS_REC} s, but ${opened}" \
      "began opened (kernel multiplexing expected)"
    rc=1
  fi
elif test "${n}" -eq 0; then
  echo "mux_timer: PASS: 0 perf_mux_hrtimer_handler expiries in ${SECONDS_REC} s"
else
  echo "mux_timer: FAIL: ${n} perf_mux_hrtimer_handler expiries in ${SECONDS_REC} s with the" \
    "daemon self-rotating (kernel multiplexing is running)"
  rc=1
fi

# loc_total: sum over CPUs of the local timer interrupt row.
loc_total() {
  awk 'NR == 1 { ncpu = NF; next }
       $1 == "LOC:" || /arch_timer/ { s = 0; for (i = 2; i <= ncpu + 1 && i <= NF; i++) s += $i
                                      print s, ncpu; exit }' "${INTERRUPTS}"
}
# loc_rate: local timer interrupts per CPU per s over LOC_SECONDS.
loc_rate() {
  local a b n
  read -r a n <<<"$(loc_total)"
  sleep "${LOC_SECONDS}"
  read -r b n <<<"$(loc_total)"
  awk -v a="${a:-0}" -v b="${b:-0}" -v n="${n:-0}" -v s="${LOC_SECONDS}" \
    'BEGIN { if (n > 0) printf "%.1f\n", (b - a) / n / s }'
}
on="$(loc_rate)"
timeout 120 systemctl stop "${NC_UNIT}" || {
  echo "mux_timer: FAIL: cannot stop ${NC_UNIT}"
  exit 1
}
STOPPED=1
off="$(loc_rate)"
if test -z "${on}" || test -z "${off}"; then
  echo "mux_timer: LOC NOT_RUN: no LOC / arch_timer row in ${INTERRUPTS}"
  test "${rc}" = 1 || rc=2
elif awk -v on="${on}" -v off="${off}" -v b="${LOC_BOUND}" 'BEGIN { exit !(on - off > b) }'; then
  echo "mux_timer: FAIL: LOC ${on} /s per CPU with the daemon, ${off} stopped: more than" \
    "${LOC_BOUND} extra (kernel rotation adds ~100-1000)"
  rc=1
else
  echo "mux_timer: LOC ${on} /s per CPU with the daemon, ${off} stopped (bound +${LOC_BOUND})"
fi
status=PASS
test "${rc}" = 1 && status=FAIL
test "${rc}" = 2 && status=NOT_RUN
expiries="${n} perf_mux_hrtimer_handler expiries${opened:+ (expected: ${opened})},"
echo "mux_timer: ${status}: ${expiries}" \
  "LOC $(awk -v on="${on:-0}" -v off="${off:-0}" 'BEGIN { printf "%+.1f", on - off }') /s per CPU"
exit "${rc}"
