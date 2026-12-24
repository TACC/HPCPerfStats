#!/usr/bin/env bash
# Slurm job for the PMU_CONTENDED sentinel check: the node's running hpcperfstatsd (release RPM,
# effective cpu_counter_mode reduced) covers the whole job while it runs an all-CPU load for
# --phase-a seconds, the same load plus a foreign `perf stat` holder for --phase-b seconds (the
# daemon's FLOP keys publish -13 PMU_CONTENDED on CPUs it gates as contended), then the load alone
# for --phase-c seconds (the gate clears after pmu_contention_hold). Runs as the submitting user;
# needs no root.
#
# Usage:
#   contention_sentinel_job.sh --print-sbatch -w NODE [-p PARTITION] [-A ACCOUNT] [options]
#       prints the sbatch line for this job on NODE (time limit = phases + 10 min)
#   sbatch ... contention_sentinel_job.sh --monitor-dir DIR [options]
#
# Options:
#   --phase-a S | --phase-b S | --phase-c S  phase seconds (default 600, 600, 900)
#   --holder auto|task|system  auto (default): system (perf stat -a) when
#       kernel.perf_event_paranoid <= 0, task (perf stat -p on the load, user-space events) at 1-2
#   --holder-events LIST  perf events of the holder (default: 12 generic events, more than the
#       general counters of the x86 core PMUs)
#   --threads N           load threads (default: the CPUs this job may use, nproc)
#   --assume-reduced      proceed when neither the journal nor the conf shows the effective mode
#       (use it only when this node's verify-only visit printed `== auto mode: reduced auto ...`)
#   --out DIR             output directory (default $HOME/hps_sentinel/<host>_<jobid>)
#   --monitor-dir DIR     the checkout's monitor/ (default: from this script's path; an sbatch
#       copy of the script needs it)
#
# Before any load it refuses (exit 2) unless hpcperfstatsd is installed, its unit is active, the
# effective mode is reduced (the daemon's begin banner in the journal when the user can read it,
# else the installed conf, else --assume-reduced), phase B covers pmu_contention_window collects
# and phase C pmu_contention_hold (each + 2 collects; the journal Config line, else the packaged
# sample_freq 30 s and pmu_contention 10/0.90/600s), the kernel allows the holder and perf exists.
# The summary (stdout and <out>/sentinel_summary.txt) has the host, job id, UTC phase times, the
# load, the holder mode, whether perf's own events ran below 100% (it held counters) and until
# when the daemon must keep running. Exit 0 PASS, 1 FAIL (holder error or no multiplexing, load
# died, daemon restarted inside the job).
set -euo pipefail

UNIT=hpcperfstats
PKG=hpcperfstatsd
CONF="${HPCPERFSTATS_CONF:-/etc/hpcperfstats/hpcperfstats.conf}"
PARANOID_FILE="${HPCS_PARANOID_FILE:-/proc/sys/kernel/perf_event_paranoid}"
MARGIN_S=600
EVENTS="branches,branch-misses,cache-references,cache-misses,L1-dcache-loads"
EVENTS="${EVENTS},L1-dcache-load-misses,L1-icache-load-misses,dTLB-loads,dTLB-load-misses"
EVENTS="${EVENTS},iTLB-loads,iTLB-load-misses,stalled-cycles-frontend"
DEFAULT_EVENTS="${EVENTS}"

PHASE_A=600
PHASE_B=600
PHASE_C=900
HOLDER=auto
THREADS=""
ASSUME=0
OUT=""
MONITOR_DIR=""
PRINT=0
NODE=""
PARTITION=""
ACCOUNT=""

usage() {
  sed -n '2,35p' "$0" | sed 's/^# \{0,1\}//'
}

die() {
  echo "contention_sentinel_job: $*" >&2
  exit 2
}

stop() {
  echo "STOP: $*"
  exit 2
}

utc() {
  date -u +%Y-%m-%dT%H:%M:%SZ
}

is_uint() {
  case "$1" in
  '' | *[!0-9]*) return 1 ;;
  *) return 0 ;;
  esac
}

while [ $# -gt 0 ]; do
  case "$1" in
  --print-sbatch)
    PRINT=1
    shift
    ;;
  --assume-reduced)
    ASSUME=1
    shift
    ;;
  -h | --help)
    usage
    exit 0
    ;;
  --phase-a | --phase-b | --phase-c | --holder | --holder-events | --threads | --out | \
    --monitor-dir | -w | -p | -A)
    [ $# -ge 2 ] || die "$1 requires a value"
    case "$1" in
    --phase-a) PHASE_A="$2" ;;
    --phase-b) PHASE_B="$2" ;;
    --phase-c) PHASE_C="$2" ;;
    --holder) HOLDER="$2" ;;
    --holder-events) EVENTS="$2" ;;
    --threads) THREADS="$2" ;;
    --out) OUT="$2" ;;
    --monitor-dir) MONITOR_DIR="$2" ;;
    -w) NODE="$2" ;;
    -p) PARTITION="$2" ;;
    -A) ACCOUNT="$2" ;;
    esac
    shift 2
    ;;
  *) die "unknown option '$1'" ;;
  esac
done

for v in "${PHASE_A}" "${PHASE_B}" "${PHASE_C}"; do
  is_uint "${v}" || die "phase seconds must be non-negative integers"
done
case "${HOLDER}" in
auto | task | system) ;;
*) die "--holder must be auto, task or system (got '${HOLDER}')" ;;
esac
[ -z "${THREADS}" ] || { is_uint "${THREADS}" && [ "${THREADS}" -gt 0 ]; } ||
  die "--threads must be a positive integer"
[ -n "${EVENTS}" ] || die "--holder-events must not be empty"

SELF="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
[ -n "${MONITOR_DIR}" ] || MONITOR_DIR="$(cd "$(dirname "$0")/../.." && pwd)"

if [ "${PRINT}" = 1 ]; then
  [ -n "${NODE}" ] || die "--print-sbatch needs -w NODE (the node the visit left running)"
  limit_min=$(((PHASE_A + PHASE_B + PHASE_C + MARGIN_S + 59) / 60))
  line="sbatch -J hps_sentinel -N 1 -n 1 --exclusive"
  line="${line} -t $(printf '%02d:%02d:00' $((limit_min / 60)) $((limit_min % 60)))"
  line="${line} -o hps_sentinel_%j.out"
  [ -z "${PARTITION}" ] || line="${line} -p ${PARTITION}"
  [ -z "${ACCOUNT}" ] || line="${line} -A ${ACCOUNT}"
  line="${line} -w ${NODE} ${SELF} --monitor-dir ${MONITOR_DIR}"
  line="${line} --phase-a ${PHASE_A} --phase-b ${PHASE_B} --phase-c ${PHASE_C}"
  [ "${HOLDER}" = auto ] || line="${line} --holder ${HOLDER}"
  [ "${ASSUME}" = 0 ] || line="${line} --assume-reduced"
  [ -z "${THREADS}" ] || line="${line} --threads ${THREADS}"
  [ "${EVENTS}" = "${DEFAULT_EVENTS}" ] || line="${line} --holder-events ${EVENTS}"
  echo "${line}"
  exit 0
fi

JOB_START="$(utc)"
HOST="$(uname -n)"
HOST="${HOST%%.*}"
echo "== contention sentinel job start ${JOB_START} on ${HOST}"
[ -n "${SLURM_JOB_ID:-}" ] || stop "not inside a Slurm job (SLURM_JOB_ID unset); submit it with sbatch"

NVRA="$(rpm -q "${PKG}" 2>/dev/null)" || stop "${PKG} is not installed"

# Sets STATE, INV and SINCE from `systemctl show` (no root needed).
unit_snapshot() {
  local props
  props="$(systemctl show -p ActiveState -p InvocationID -p ActiveEnterTimestamp "${UNIT}" \
    2>/dev/null || true)"
  STATE="$(sed -n 's/^ActiveState=//p' <<<"${props}")"
  INV="$(sed -n 's/^InvocationID=//p' <<<"${props}")"
  SINCE="$(sed -n 's/^ActiveEnterTimestamp=//p' <<<"${props}")"
}
unit_snapshot
[ "${STATE}" = active ] || stop "${UNIT} is ${STATE:-unknown}, not active"
START_INV="${INV}"
DAEMON="${UNIT} invocation ${INV:-unknown} active since ${SINCE:-unknown}"

# This invocation's begin banner and Config line, when the user may read the journal.
JFILTER=(-q -o cat "_SYSTEMD_INVOCATION_ID=${INV}")
[ -n "${INV}" ] || JFILTER=(-q -o cat -b -u "${UNIT}")
JOURNAL="$(journalctl "${JFILTER[@]}" 2>/dev/null |
  grep -E 'core_perf: cpu_counter_mode=|Config: server=' || true)"
BANNER="$(grep 'core_perf: cpu_counter_mode=' <<<"${JOURNAL}" | tail -n 1 || true)"
CONFIG_LINE="$(grep 'Config: server=' <<<"${JOURNAL}" | tail -n 1 || true)"

# The begin banner decides the effective cpu_counter_mode, else the conf.
MODE=""
if [ -n "${BANNER}" ]; then
  eff="${BANNER#*cpu_counter_mode=}"
  eff="${eff%% *}"
  [ "${eff}" = reduced ] || stop "effective cpu_counter_mode is ${eff} (journal: ${BANNER})"
  MODE="reduced (journal: ${BANNER})"
else
  why="journal not readable as $(id -un) or no begin banner for invocation ${INV:-unknown}"
  if [ -r "${CONF}" ]; then
    cm="$(sed -n 's/^[[:space:]]*cpu_counter_mode[[:space:]]\{1,\}\([a-z]*\).*/\1/p' \
      "${CONF}" | tail -n 1)"
    case "${cm}" in
    reduced) MODE="reduced (conf: cpu_counter_mode reduced; ${why})" ;;
    full) stop "effective cpu_counter_mode is full (conf ${CONF})" ;;
    *) evidence="conf: cpu_counter_mode ${cm:-auto (not set)}" ;;
    esac
  else
    evidence="conf ${CONF} not readable"
  fi
  if [ -z "${MODE}" ]; then
    [ "${ASSUME}" = 1 ] || stop "cannot verify effective cpu_counter_mode reduced: ${evidence};" \
      "${why}; pass --assume-reduced when this node's verify-only visit printed" \
      "'== auto mode: reduced auto'"
    MODE="reduced (assumed: --assume-reduced; ${evidence}; ${why})"
  fi
fi

# A CPU gates after pmu_contention_window collects below the threshold and clears after
# pmu_contention_hold seconds above it; phase B and C each keep 2 collects of margin.
SF=30
SEND=300
PC="10/0.90/600"
CAD_SRC="packaged defaults: no journal Config line"
if [ -n "${CONFIG_LINE}" ]; then
  sf="$(sed -n 's/.* sample_freq=\([0-9]*\)[.0-9]*s .*/\1/p' <<<"${CONFIG_LINE}")"
  send="$(sed -n 's/.* send_freq=\([0-9]*\)[.0-9]*s .*/\1/p' <<<"${CONFIG_LINE}")"
  pc="$(sed -n 's/.* pmu_contention=\([0-9]*\/[0-9.]*\/[0-9]*\)s.*/\1/p' <<<"${CONFIG_LINE}")"
  if [ -n "${sf}" ] && [ -n "${send}" ] && [ -n "${pc}" ]; then
    SF="${sf}"
    SEND="${send}"
    PC="${pc}"
    CAD_SRC="journal Config line"
  fi
fi
[ "${SF}" -ge 1 ] || SF=1
WIN="${PC%%/*}"
HOLD="${PC##*/}"
CADENCE="sample_freq ${SF} s, send_freq ${SEND} s, pmu_contention ${PC}s (${CAD_SRC})"
need_b=$((WIN * SF + 2 * SF))
need_c=$((HOLD + 2 * SF))
[ "${PHASE_B}" -ge "${need_b}" ] || stop "phase B ${PHASE_B} s is shorter than ${need_b} s" \
  "(pmu_contention_window ${WIN} x sample_freq ${SF} s + 2 collects, ${CAD_SRC});" \
  "pass --phase-b ${need_b} or more"
[ "${PHASE_C}" -ge "${need_c}" ] || stop "phase C ${PHASE_C} s is shorter than ${need_c} s" \
  "(pmu_contention_hold ${HOLD} s + 2 collects, ${CAD_SRC}); pass --phase-c ${need_c} or more"

PARANOID="$(head -n 1 "${PARANOID_FILE}" 2>/dev/null || true)"
case "${PARANOID}" in
-[0-9]* | [0-9]*) is_uint "${PARANOID#-}" || PARANOID="" ;;
*) PARANOID="" ;;
esac
[ -n "${PARANOID}" ] || stop "holder: cannot read kernel.perf_event_paranoid (${PARANOID_FILE})"
if [ "${HOLDER}" = auto ]; then
  HOLDER=task
  [ "${PARANOID}" -gt 0 ] || HOLDER=system
fi
case "${HOLDER}" in
task)
  [ "${PARANOID}" -le 2 ] ||
    stop "holder: kernel.perf_event_paranoid=${PARANOID} allows no per-task perf as a user"
  HOLDER_EVENTS="${EVENTS//,/:u,}:u"
  HOLDER_DESC="task (perf stat -p on the load"
  ;;
system)
  [ "${PARANOID}" -le 0 ] ||
    stop "holder: perf stat -a needs kernel.perf_event_paranoid <= 0 (is ${PARANOID})"
  HOLDER_EVENTS="${EVENTS}"
  HOLDER_DESC="system (perf stat -a"
  ;;
esac
n_events="$(tr ',' '\n' <<<"${HOLDER_EVENTS}" | grep -c .)"
HOLDER_DESC="${HOLDER_DESC}, kernel.perf_event_paranoid=${PARANOID}) events=${n_events}"
command -v perf >/dev/null 2>&1 || stop "holder: perf is not on PATH"

GEMM="${MONITOR_DIR}/scripts/canary_gemm_load.sh"
[ -x "${GEMM}" ] || stop "no ${GEMM}: pass --monitor-dir <checkout>/monitor"
[ -n "${THREADS}" ] || THREADS="$(nproc)"
[ -n "${OUT}" ] || OUT="${HOME}/hps_sentinel/${HOST}_${SLURM_JOB_ID}"
mkdir -p "${OUT}"
SUMMARY="${OUT}/sentinel_summary.txt"
echo "== package ${NVRA}; ${DAEMON}"
echo "== mode ${MODE}"
echo "== holder ${HOLDER_DESC}"

LOAD_PIDS=()
LOAD_KIND=""
HOLDER_PID=""
FAILS=()

# Stops the load (idempotent): the GEMM loader's own stop, or TERM and reap for the busy loops.
stop_load() {
  local p
  case "${LOAD_KIND}" in
  gemm) "${GEMM}" stop --prefix "${OUT}/gemm" >>"${OUT}/load.log" 2>&1 || true ;;
  busy)
    kill "${LOAD_PIDS[@]}" 2>/dev/null || true
    for p in "${LOAD_PIDS[@]}"; do
      wait "${p}" 2>/dev/null || true
    done
    ;;
  esac
  LOAD_KIND=""
}

cleanup() {
  [ -z "${HOLDER_PID}" ] || kill "${HOLDER_PID}" 2>/dev/null || true
  stop_load
}
trap cleanup EXIT
trap 'exit 143' TERM INT

# Records a FAIL reason when any load process has exited.
check_load() {
  local p
  for p in "${LOAD_PIDS[@]}"; do
    if ! kill -0 "${p}" 2>/dev/null; then
      FAILS+=("load exited before $1")
      return
    fi
  done
}

# Waits $1 seconds in the background so a TERM trap runs at once.
pause() {
  sleep "$1" &
  wait "$!"
}

if "${GEMM}" install --prefix "${OUT}/gemm" >"${OUT}/gemm_install.log" 2>&1; then
  "${GEMM}" start --prefix "${OUT}/gemm" --threads "${THREADS}" --seconds 0 \
    >"${OUT}/load.log" 2>&1 || {
    cat "${OUT}/load.log"
    echo "STOP: the GEMM load did not start"
    exit 1
  }
  LOAD_KIND=gemm
  LOAD_PIDS=("$(cat "${OUT}/gemm/gemm_load.pid")")
  LOAD="gemm dp threads=${THREADS} (scripts/canary_gemm_load.sh, log ${OUT}/gemm/gemm_load.log)"
else
  LOAD_KIND=busy
  for _ in $(seq "${THREADS}"); do
    (while :; do :; done) &
    LOAD_PIDS+=("$!")
  done
  LOAD="busy-loop threads=${THREADS} (gemm build failed, see ${OUT}/gemm_install.log; no FP)"
fi
echo "== load ${LOAD}"

PHASE_A_START="$(utc)"
echo "== phase A start ${PHASE_A_START}: load for ${PHASE_A} s"
pause "${PHASE_A}"
check_load "phase B"

PHASE_B_START="$(utc)"
echo "== phase B start ${PHASE_B_START}: load + holder for ${PHASE_B} s"
TARGET=(-a)
if [ "${HOLDER}" = task ]; then
  TARGET=(-p "$(
    IFS=,
    echo "${LOAD_PIDS[*]}"
  )")
fi
HOLDER_CSV="${OUT}/holder_perf.csv"
perf stat -x, -o "${HOLDER_CSV}" -e "${HOLDER_EVENTS}" "${TARGET[@]}" -- sleep "${PHASE_B}" &
HOLDER_PID=$!
HOLDER_RC=0
wait "${HOLDER_PID}" || HOLDER_RC=$?
HOLDER_PID=""
check_load "phase C"

PHASE_C_START="$(utc)"
echo "== phase C start ${PHASE_C_START}: load for ${PHASE_C} s"
pause "${PHASE_C}"
check_load "its stop"
LOAD_STOP="$(utc)"
stop_load
echo "== load stopped ${LOAD_STOP}"

# perf -x, rows: value,unit,event,run_time,running percent,...; "<not counted>" and
# "<not supported>" rows hold nothing.
read -r counted below min_pct uncounted < <(awk -F, '
  $1 ~ /^[0-9][0-9.]*$/ { n++; p = $5 + 0; if (p < 100) b++; if (m == "" || p < m) m = p; next }
  $1 ~ /^</ { u++ }
  END { printf "%d %d %s %d\n", n, b, (m == "" ? "-" : sprintf("%.2f", m)), u }
' "${HOLDER_CSV}" 2>/dev/null || echo "0 0 - 0")
HOLDER_COUNTERS="${counted} counted, ${below} below 100% running (min ${min_pct}%),"
HOLDER_COUNTERS="${HOLDER_COUNTERS} ${uncounted} not counted"
if [ "${below}" -gt 0 ]; then
  HELD=yes
elif [ "${counted}" -eq 0 ]; then
  HELD="no (perf counted nothing; see ${HOLDER_CSV})"
else
  HELD="no (every event ran 100%: no multiplexing; add events with --holder-events)"
fi
[ "${HOLDER_RC}" = 0 ] || FAILS+=("holder perf stat rc=${HOLDER_RC}")
[ "${HELD}" = yes ] || FAILS+=("holder held no counters")

unit_snapshot
if [ "${STATE}" = active ] && [ "${INV}" = "${START_INV}" ]; then
  COVERED=yes
else
  COVERED="no (end: ActiveState=${STATE:-unknown} InvocationID=${INV:-unknown})"
  FAILS+=("daemon not active with the same invocation for the whole job")
fi

VERDICT=PASS
if [ "${#FAILS[@]}" -gt 0 ]; then
  VERDICT="$(printf '%s; ' "${FAILS[@]}")"
  VERDICT="FAIL (${VERDICT%; })"
fi
end_s="$(date -u +%s)"
JOB_END="$(date -u -d "@${end_s}" +%Y-%m-%dT%H:%M:%SZ)"
AFTER="$(date -u -d "@$((end_s + SEND + SF))" +%Y-%m-%dT%H:%M:%SZ)"
{
  echo "host=${HOST}"
  echo "slurm_job_id=${SLURM_JOB_ID}"
  echo "job_start_utc=${JOB_START}"
  echo "phase_a_start_utc=${PHASE_A_START}"
  echo "phase_b_start_utc=${PHASE_B_START}"
  echo "phase_c_start_utc=${PHASE_C_START}"
  echo "load_stop_utc=${LOAD_STOP}"
  echo "job_end_utc=${JOB_END}"
  echo "phase_seconds=${PHASE_A}/${PHASE_B}/${PHASE_C}"
  echo "package=${NVRA}"
  echo "daemon=${DAEMON}"
  echo "mode=${MODE}"
  echo "cadence=${CADENCE}"
  echo "load=${LOAD}"
  echo "holder=${HOLDER_DESC}"
  echo "holder_counters=${HOLDER_COUNTERS}"
  echo "holder_held=${HELD}"
  echo "daemon_covered=${COVERED}"
  echo "after_job=keep ${UNIT} running until ${AFTER} (job end + send_freq + sample_freq)"
  echo "verdict=${VERDICT}"
} >"${SUMMARY}"
echo "== summary ${SUMMARY}"
cat "${SUMMARY}"
[ "${VERDICT}" = PASS ]
