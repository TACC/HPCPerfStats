#!/usr/bin/env bash
# After a node's campaign run: what holds perf counters, and what CPU counter rotation costs
# without the daemon (the counterfactual for the campaign's counter_rotation numbers).
#
#   measurement/bin/counter_rotation_check.sh [--daemon-rows] [--out DIR]   (root, after the run)
#
# Records the processes holding perf_event fds (eBPF perf attachments from `bpftool perf list`
# listed apart: they hold no counter), nmi_watchdog and perf_event_mux_interval_ms, then measures
# node interrupts and interrupt time for HPCS_CHECK_SECONDS (default 60) each: no events, then
# every core event the daemon opens in cpu_counter_mode reduced and in full, for the kernel to
# rotate (the daemon self-rotates the part that does not fit; c573-002 2026-11-24: kernel rotation
# 1,000/s per CPU at 3.0 us each); on Grace the 7-event fit7 set, which fits, first. perf stat only.
#
# --daemon-rows: then runs the daemon with cpu_counter_mode reduced, full and auto (auto with
# perf_event_mux_interval_ms raised to HPCS_RAISED_MUX_MS, default 10) in the unit's conf
# (HPCS_DAEMON_CONF, default /etc/hpcperfstats/hpcperfstats.conf), measures each after
# HPCS_DAEMON_SETTLE seconds (default 60) and prints the daemon's cpu_counter_mode log line (its
# verdict: fits, rotated <G> or opened) and its AMD uncore begin line (... events per CPU, ...).
# The interval is the core PMU's: devices/cpu on x86, the first devices/armv8_pmuv3_* on Grace.
# A reduced or full row at the default interval self-rotates a set that does not fit (perf group
# ioctls each collect, no kernel rotation); the auto row at the raised interval resolves to full
# and opens the whole core set for the kernel to rotate. Only the core interval is raised: on AMD
# the uncore fit rule reads the amd_df interval, left as found, so a Milan auto row self-rotates
# its DF set unless the site raised amd_df. Each row prints a verdict per begin line (OK or
# MISMATCH against that table, see row_verdicts); any MISMATCH makes the exit status 1.
# Every exit path restores the conf, the mux interval and the unit state.
# --out DIR: write the report there (default measurement/results), as
# counter_rotation_<host>_<UTC>.txt.
# HPCS_CPUINFO / HPCS_PROC_STAT / HPCS_PMU_DEVICES override the /proc and /sys paths for the tests.
set -u
SECS="${HPCS_CHECK_SECONDS:-60}"
CPUINFO="${HPCS_CPUINFO:-/proc/cpuinfo}"
STAT="${HPCS_PROC_STAT:-/proc/stat}"
PMU_DEVICES="${HPCS_PMU_DEVICES:-/sys/bus/event_source/devices}"
CONF="${HPCS_DAEMON_CONF:-/etc/hpcperfstats/hpcperfstats.conf}"
SETTLE="${HPCS_DAEMON_SETTLE:-60}"
RAISED_MUX="${HPCS_RAISED_MUX_MS:-10}"
UNIT=hpcperfstats
RESULTS="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/results"
DAEMON_ROWS=0

while test $# -gt 0; do
  case "$1" in
    --daemon-rows) DAEMON_ROWS=1 ;;
    --out)
      test $# -ge 2 || {
        echo "STOP: --out needs a directory"
        exit 2
      }
      RESULTS="$2"
      shift
      ;;
    -h | --help)
      sed -n '2,29p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "STOP: unknown option $1 (see --help)"
      exit 2
      ;;
  esac
  shift
done
OUT="${RESULTS}/counter_rotation_$(hostname -s)_$(date -u +%Y%m%dT%H%MZ).txt"

command -v perf >/dev/null || {
  echo "STOP: perf not installed"
  exit 1
}
if pgrep -x hpcperfstatsd >/dev/null || pgrep -f '[o]verhead_profile.py' >/dev/null; then
  echo "STOP: hpcperfstatsd or the harness is running; this measures the node without them"
  echo "      (after the run: systemctl stop hpcperfstats, run this, systemctl start hpcperfstats)"
  exit 1
fi

field() { awk -F': *' -v k="$1" '$1 ~ "^"k"[ \t]*$" {print $2; exit}' "${CPUINFO}"; }
VENDOR="$(field vendor_id)"
FAMILY="$(field 'cpu family')"
PART="$(field 'CPU part')"
# SETS lists the measured rows as <label>=<events>, in order. On x86 reduced and full are every
# event x86_core_perf.c opens in that mode: instructions, cycles (ref-cycles on Intel), the keyed
# events and the mode's FLOP-total members (Intel reduced adds the combined 0x03 / 0x18 / 0x60
# umasks; AMD event 0x03 takes a merged counter pair; on AMD both modes open the same set and
# differ only in what stays always on). On Grace arm_core_perf.c opens its whole set in both modes,
# so reduced and "monitor" (the full set) are the same events; fit7 is a 7-event set that fits
# the general counters, the counterfactual without rotation.
MUX="${PMU_DEVICES}/cpu/perf_event_mux_interval_ms"
case "${VENDOR}/${FAMILY}/${PART}" in
  AuthenticAMD/25/*)
    CLASS="AMD Zen3/Zen4, 6 general counters"
    FULL="cycles,instructions,r00c0,rff03"
    SETS="reduced=${FULL} full=${FULL}"
    SLOTS="reduced and full 5 slots"
    ;;
  AuthenticAMD/26/*)
    CLASS="AMD Zen5, 6 general counters"
    FULL="cycles,instructions,r00c0,r0f03,raf03,r8f03"
    SETS="reduced=${FULL} full=${FULL}"
    SLOTS="reduced and full 9 slots"
    ;;
  GenuineIntel/6/*)
    CLASS="Intel server, fixed instructions/cycles/ref-cycles + 8 general counters (HT off)"
    FULL="instructions,cycles,ref-cycles,r01c7,r02c7,r04c7,r08c7,r10c7,r20c7,r40c7,r80c7"
    SETS="reduced=${FULL},r03c7,r18c7,r60c7 full=${FULL}"
    SLOTS="reduced 11 general slots, full 8"
    ;;
  */*/0xd4f)
    CLASS="Grace Neoverse V2, cycle counter + 6 general counters"
    FIT7="cycles,r08,r801c,r8018,r8014,r80c1,r80c0"
    SETS="fit7=${FIT7} reduced=${FIT7},r80e3,r80e7 monitor=${FIT7},r80e3,r80e7"
    SLOTS="fit7 6 general slots, reduced and monitor 8"
    for MUX in "${PMU_DEVICES}"/armv8_pmuv3*/perf_event_mux_interval_ms; do break; done
    ;;
  *)
    echo "STOP: no event sets for vendor '${VENDOR}' family '${FAMILY}' part '${PART}'"
    exit 1
    ;;
esac

mkdir -p "${RESULTS}" || exit 1
TMP="$(mktemp -d)"
MUX_ORIG="$(cat "${MUX}" 2>/dev/null || echo unknown)"
UNIT_WAS=""
CONF_SAVED=0
MISMATCHES=0

# Undo --daemon-rows: conf, mux interval, then the unit back to its state before the run. The
# conf copy stays in TMP (named in the warning) when it cannot be written back.
# shellcheck disable=SC2317,SC2329  # invoked via trap
restore() {
  local keep=0
  if test "${CONF_SAVED}" = 1; then
    cat "${TMP}/conf" >"${CONF}" || {
      echo "WARN: could not restore ${CONF}; the original is ${TMP}/conf"
      keep=1
    }
    if test "${MUX_ORIG}" != unknown && test "$(cat "${MUX}" 2>/dev/null)" != "${MUX_ORIG}"; then
      echo "${MUX_ORIG}" >"${MUX}" || echo "WARN: could not restore ${MUX} to ${MUX_ORIG}"
    fi
    if test "${UNIT_WAS}" = active; then
      systemctl restart "${UNIT}"
    else
      systemctl stop "${UNIT}"
    fi
  fi
  test "${keep}" = 1 || rm -rf "${TMP}"
}
trap restore EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# intr total and irq+softirq jiffies from /proc/stat.
snap() { awk '/^intr /{i=$2} /^cpu /{j=$7+$8} END{print i, j}' "${STAT}"; }

measure() { # measure <label> <events or "none">
  local a b
  read -r -a a <<<"$(snap)"
  if test "$2" = none; then
    sleep "${SECS}"
  else
    : >"${TMP}/perf"
    perf stat -a -x, -e "$2" -o "${TMP}/perf" -- sleep "${SECS}" >/dev/null 2>&1
  fi
  read -r -a b <<<"$(snap)"
  awk -v l="$1" -v i=$((b[0] - a[0])) -v j=$((b[1] - a[1])) -v s="${SECS}" -v n="$(nproc)" \
    'BEGIN { printf "%-12s interrupts/s %10.0f  per CPU %7.1f  irq cores %.4f\n",
             l, i / s, i / s / n, j / 100 / s }'
  if test "$2" != none; then
    awk -F, 'NF > 4 && $1 !~ /^#/ { printf "             %-14s running %s%%\n", $3, $5 }' \
      "${TMP}/perf"
  fi
}

holders() {
  local p n b
  bpftool perf list 2>/dev/null | awk '$1 == "pid" { print $2 }' >"${TMP}/bpf"
  echo "possible counter holders (perf_event fds not attached to an eBPF program):"
  for p in /proc/[0-9]*; do
    n=$(find "$p/fd" -maxdepth 1 -lname 'anon_inode:\[perf_event\]' 2>/dev/null | wc -l)
    b=$(grep -cx "${p#/proc/}" "${TMP}/bpf")
    test $((n - b)) -gt 0 && echo "  $(cat "$p/comm" 2>/dev/null) $((n - b))"
  done | sort
  echo "eBPF perf attachments (bpftool perf list; they hold no counter):"
  if command -v bpftool >/dev/null; then
    bpftool perf list 2>/dev/null | sed 's/^/  /'
  else
    echo "  bpftool not installed"
  fi
}

# row_verdicts <cpu_counter_mode> <journal>: one verdict line per core and AMD uncore begin line
# of a daemon row, OK when the plan matches the rotation table, MISMATCH (counted in MISMATCHES)
# otherwise. A set that fits its counters may read fits. A set that does not: reduced self-rotates
# (rotated G, G >= 2); full and auto open the whole set for the kernel (opened) when the PMU's
# interval is raised above its default, else self-rotate. The AMD uncore rule reads its own
# amd_df interval; an auto row whose core interval was not raised is a MISMATCH.
row_verdicts() {
  local out
  out="$(awk -v mode="$1" '
    function expect(fit, raised) {
      if (mode == "reduced" || !raised) return fit ? "fits or rotated G" : "rotated G"
      return fit ? "fits or opened" : "opened"
    }
    function ok(v, e) {
      if (v == "fits") return e ~ /fits/
      if (v == "opened") return e ~ /opened/
      return e ~ /rotated/ && v ~ /^rotated [0-9]+$/ && substr(v, 9) + 0 >= 2
    }
    function verdict_of(line) {
      sub(/.*: /, "", line); sub(/, unverified on this class$/, "", line)
      sub(/^fallback \(no amd_umc PMU\), /, "", line)
      return line
    }
    function raised_of(line) {
      if (!match(line, /interval [0-9]+ ms, default [0-9]+ ms/)) return 0
      split(substr(line, RSTART, RLENGTH), f, " ")
      return f[2] + 0 > f[5] + 0
    }
    function report(what, v, e, why) {
      bad = !ok(v, e) || why != ""
      printf "daemon-%s verdict: %s %s %s (%s)\n", mode, what, v, bad ? "MISMATCH" : "OK", \
        why != "" ? why : "expect " e
      n_bad += bad
    }
    /_core_perf: cpu_counter_mode=/ && !core {
      core = 1
      line = $0
      if (match(line, /[0-9]+ general slots needed, [0-9]+ counters/)) {
        split(substr(line, RSTART, RLENGTH), f, " "); need = f[1]; cnt = f[5]
      } else if (match(line, /\([0-9]+ always on, [0-9]+ rotated\), [0-9]+ counters/)) {
        split(substr(line, RSTART, RLENGTH), f, " "); need = substr(f[1], 2); cnt = f[6]
      } else { need = 1; cnt = 0 }
      r = raised_of(line)
      report("core", verdict_of(line), expect(need + 0 <= cnt + 0, r),
             mode == "auto" && !r && verdict_of(line) != "fits" ? "auto row interval not raised" : "")
      next
    }
    /events per CPU, [0-9]+ counters/ {
      line = $0
      sub(/.*; /, "", line)
      pmu = line; sub(/ .*/, "", pmu)
      match(line, /[0-9]+ events per CPU, [0-9]+ counters/)
      split(substr(line, RSTART, RLENGTH), f, " ")
      report(pmu, verdict_of(line), expect(f[1] + 0 <= f[5] + 0, raised_of(line)), "")
    }
    END {
      if (!core) { printf "daemon-%s verdict: core missing MISMATCH (no cpu_counter_mode line)\n", mode; n_bad++ }
      print "#bad " n_bad + 0
    }' "$2")"
  grep -v '^#bad ' <<<"${out}"
  MISMATCHES=$((MISMATCHES + $(sed -n 's/^#bad //p' <<<"${out}")))
}

daemon_row() { # daemon_row <cpu_counter_mode> <perf_event_mux_interval_ms>
  local since
  {
    grep -v '^[[:space:]]*cpu_counter_mode[[:space:]]' "${TMP}/conf"
    echo "cpu_counter_mode $1"
  } >"${CONF}" || return 1
  if test "${MUX_ORIG}" != unknown; then
    echo "$2" >"${MUX}" || return 1
  fi
  since="$(date +%s)"
  systemctl restart "${UNIT}" || {
    echo "daemon-$1 FAIL: systemctl restart ${UNIT}"
    return 1
  }
  sleep "${SETTLE}"
  journalctl -u "${UNIT}" --since "@${since}" -o cat >"${TMP}/journal" 2>/dev/null
  echo "daemon-$1 log: $(grep -m1 '_core_perf: cpu_counter_mode=' "${TMP}/journal" ||
    echo 'no cpu_counter_mode line')"
  grep 'events per CPU' "${TMP}/journal" | sed "s/^/daemon-$1 uncore: /"
  row_verdicts "$1" "${TMP}/journal"
  measure "daemon-$1" none
}

report() {
  echo "host $(hostname -s)  $(date -u +%FT%TZ)  kernel $(uname -r)  CPUs $(nproc)"
  echo "class: ${CLASS} (${SLOTS})"
  echo "nmi_watchdog=$(cat /proc/sys/kernel/nmi_watchdog 2>/dev/null || echo unknown)"
  echo "perf_event_mux_interval_ms=${MUX_ORIG}"
  holders
  echo "governor=$(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor 2>/dev/null || echo none)"
  local set
  measure none none
  for set in ${SETS}; do measure "${set%%=*}" "${set#*=}"; done
  test "${DAEMON_ROWS}" = 1 || return 0
  UNIT_WAS="$(systemctl is-active "${UNIT}" 2>/dev/null)"
  cp -p "${CONF}" "${TMP}/conf" || {
    echo "daemon rows FAIL: cannot read ${CONF}"
    return 1
  }
  CONF_SAVED=1
  daemon_row reduced "${MUX_ORIG}" && daemon_row full "${MUX_ORIG}" \
    && daemon_row auto "${RAISED_MUX}" || return 1
  if test "${MISMATCHES}" = 0; then
    echo "daemon rows verdict: OK"
  else
    echo "daemon rows verdict: MISMATCH (${MISMATCHES})"
    return 1
  fi
}

# Not a pipe: report runs in this shell, so its CONF_SAVED / UNIT_WAS reach the EXIT trap.
report > >(tee "${OUT}")
rc=$?
echo "saved ${OUT}"
exit "${rc}"
