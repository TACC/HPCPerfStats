#!/bin/bash
# Memory soak of one hpcperfstatsd binary under the shipped unit's cgroup memory cap, with a
# refused broker so every sample stays buffered (RAM window, then the disk spool). Base tools
# only (bash, awk, grep, find, dd, systemd-run): runs on el8 and el9 compute nodes.
set -u

MEM_HIGH=256M
MEM_MAX=512M
MEM_MAX_BYTES=536870912
MEM_CURRENT_LIMIT_BYTES=67108864
SLOPE_LIMIT_MIB_PER_H=0.1

usage() {
  cat <<EOF
Usage:
  run_memory_soak.sh --binary PATH --rss-max-kib KIB [options]
  run_memory_soak.sh --evaluate DIR [--baseline SEC] [--rss-max-kib KIB]

Runs PATH (an hpcperfstatsd build) in the foreground inside a transient scope:
  systemd-run [--user] --scope -p MemoryAccounting=yes -p MemoryHigh=${MEM_HIGH} -p MemoryMax=${MEM_MAX}
(system scope as root, user scope otherwise), with a generated conf whose broker is
127.0.0.1:<broker-port>, a port that must refuse connections. A logger started with
</dev/null appends one line every --interval seconds to samples.tsv:
  epoch rss_anon_kib memory_current_bytes events_high events_max oom_kill spool_files spool_bytes
(RssAnon from /proc/<pid>/status; the scope's memory.current and memory.events, or
memory.usage_in_bytes / memory.failcnt on cgroup v1, where events_high is NA; spool = regular
files in the dump dir). At the end the daemon gets SIGINT and verdict.txt is written.

Options:
  --binary PATH        hpcperfstatsd to run (required for a run)
  --rss-max-kib KIB    RssAnon bound: H x slot + 4 MiB for the build (required for a run)
  --duration T         run length; N, Ns, Nm or Nh (default 6h)
  --sample-freq N      conf sample_freq in seconds (default 2)
  --send-freq N        conf send_freq in seconds (default 30)
  --interval N         logger period in seconds (default 10)
  --baseline SEC       slope window starts SEC after start (default 600)
  --broker-port N      refused TCP port on 127.0.0.1 (default 1)
  --dump-dir DIR       daemon dump/spool dir, -t (default OUT/dump)
  --dd-load            loop dd writes of --dd-mib MiB on the dump dir's filesystem
  --dd-mib N           size of each dd write (default 1024)
  --dd-dir DIR         where dd writes (default the dump dir's parent)
  --out DIR            logs and verdict (default <workspace>/test_runs/mmr/soak/<UTC stamp>)
  --evaluate DIR       only evaluate DIR/samples.tsv (and DIR/run.meta) and write DIR/verdict.txt
  -h, --help           this text

Pass criteria (verdict.txt line 1 is SOAK_PASS or SOAK_FAIL):
  RssAnon least-squares slope over samples at or after start + baseline < ${SLOPE_LIMIT_MIB_PER_H} MiB/h
  max RssAnon <= --rss-max-kib
  max memory.current < ${MEM_CURRENT_LIMIT_BYTES} bytes (64 MiB, anon + file)
  memory.events high and max stay 0 (high is n/a on cgroup v1)
  the daemon ran to the end (run.meta end_reason=completed) under the cap

Broker return (manual; not run by this script): copy OUT/soak.conf, point server/port at a
live broker, and start the same binary with -c <that conf> -t <the same dump dir>. Check
that the RAM window is sent first, the spool drains oldest-first (spool.cursor advances), and
each spool-*.sfs segment is unlinked once sent (ls the dump dir until only spool.cursor is
left).

Exit status: 0 SOAK_PASS, 1 SOAK_FAIL or run error, 2 usage error.
EOF
}

die() {
  echo "run_memory_soak: $*" >&2
  exit 1
}

usage_err() {
  echo "run_memory_soak: $*" >&2
  echo "Try run_memory_soak.sh --help" >&2
  exit 2
}

is_uint() {
  case "$1" in
    '' | *[!0-9]*) return 1 ;;
  esac
  return 0
}

# N, Ns, Nm or Nh -> seconds.
parse_duration() {
  local n="${1%[smh]}" unit="${1##*[0-9]}"
  is_uint "${n}" || return 1
  case "${unit}" in
    '' | s) echo "${n}" ;;
    m) echo $((n * 60)) ;;
    h) echo $((n * 3600)) ;;
    *) return 1 ;;
  esac
}

meta_get() {
  [ -f "$1/run.meta" ] || return 0
  awk -F= -v k="$2" '$1 == k { v = substr($0, length(k) + 2) } END { if (v != "") print v }' \
    "$1/run.meta"
}

# Writes DIR/verdict.txt from DIR/samples.tsv (numeric-timestamp lines only) and DIR/run.meta.
evaluate() {
  local dir="$1" baseline="$2" rss_max="$3" start end_reason cap
  [ -f "${dir}/samples.tsv" ] || die "no ${dir}/samples.tsv"
  start="$(meta_get "${dir}" start_epoch)"
  end_reason="$(meta_get "${dir}" end_reason)"
  cap="$(meta_get "${dir}" cap_applied)"
  [ -n "${rss_max}" ] || rss_max="$(meta_get "${dir}" rss_max_kib)"
  is_uint "${rss_max}" || die "no RssAnon bound: pass --rss-max-kib or set rss_max_kib in run.meta"
  awk -v start="${start}" -v baseline="${baseline}" -v rss_max="${rss_max}" \
    -v mc_limit="${MEM_CURRENT_LIMIT_BYTES}" -v slope_limit="${SLOPE_LIMIT_MIB_PER_H}" \
    -v end_reason="${end_reason}" -v cap="${cap}" '
    function verdict(name, ok, text) {
      lines = lines sprintf("%s %s %s\n", name, text, ok ? "PASS" : "FAIL")
      if (!ok) failed = 1
    }
    $1 !~ /^[0-9]+$/ { next }
    {
      if (start == "") start = $1
      n++
      if ($2 ~ /^[0-9]+$/) { if ($2 > rss_hi) rss_hi = $2; rss_n++ }
      if ($3 ~ /^[0-9]+$/) { if ($3 > mc_hi) mc_hi = $3; mc_n++ }
      if ($4 ~ /^[0-9]+$/) { if ($4 > high_hi) high_hi = $4; high_n++ }
      if ($5 ~ /^[0-9]+$/) { if ($5 > max_hi) max_hi = $5; max_n++ }
      if ($1 - start >= baseline && $2 ~ /^[0-9]+$/) {
        x = ($1 - start) / 3600.0; y = $2 / 1024.0
        k++; sx += x; sy += y; sxx += x * x; sxy += x * y
        if (k == 1) x0 = x
        x1 = x
      }
    }
    END {
      lines = sprintf("samples %d after_baseline %d baseline_s %d span_after_baseline_h %.3f\n",
                      n, k, baseline, k ? x1 - x0 : 0)
      d = k * sxx - sx * sx
      if (k >= 2 && d > 0) {
        slope = (k * sxy - sx * sy) / d
        verdict("rss_anon_slope_mib_per_h", slope < slope_limit,
                sprintf("%.4f (limit < %s)", slope, slope_limit))
      } else {
        verdict("rss_anon_slope_mib_per_h", 0, "NOT_MEASURED (fewer than 2 samples after baseline)")
      }
      if (rss_n) verdict("rss_anon_max_kib", rss_hi <= rss_max, sprintf("%d (limit <= %d)", rss_hi, rss_max))
      else verdict("rss_anon_max_kib", 0, "NOT_MEASURED")
      if (mc_n) verdict("memory_current_max_bytes", mc_hi < mc_limit, sprintf("%d (limit < %d)", mc_hi, mc_limit))
      else verdict("memory_current_max_bytes", 0, "NOT_MEASURED")
      if (high_n) verdict("memory_events_high", high_hi == 0, sprintf("%d (limit 0)", high_hi))
      else lines = lines "memory_events_high n/a (no memory.events, cgroup v1)\n"
      if (max_n) verdict("memory_events_max", max_hi == 0, sprintf("%d (limit 0)", max_hi))
      else verdict("memory_events_max", 0, "NOT_MEASURED")
      if (end_reason != "") verdict("daemon_end", end_reason == "completed", end_reason)
      if (cap != "") verdict("memory_cap_applied", cap == "yes", cap)
      printf "%s\n%s", failed ? "SOAK_FAIL" : "SOAK_PASS", lines
      exit failed
    }
  ' "${dir}/samples.tsv" >"${dir}/verdict.txt"
  local rc=$?
  cat "${dir}/verdict.txt"
  return "${rc}"
}

# The memory cgroup directory of PID: "v2 <dir>" or "v1 <dir>".
cgroup_dir() {
  local rel
  rel="$(awk -F: '$1 == "0" && $2 == "" { print $3 }' "/proc/$1/cgroup")"
  if [ -n "${rel}" ] && [ -f /sys/fs/cgroup/cgroup.controllers ]; then
    echo "v2 /sys/fs/cgroup${rel}"
    return
  fi
  rel="$(awk -F: '$2 ~ /(^|,)memory(,|$)/ { print $3 }' "/proc/$1/cgroup")"
  [ -n "${rel}" ] && echo "v1 /sys/fs/cgroup/memory${rel}"
}

read_or_na() {
  local v
  v="$(cat "$1" 2>/dev/null)"
  if is_uint "${v}"; then echo "${v}"; else echo NA; fi
}

# One samples.tsv line per INTERVAL until PID exits or STOP_FILE appears.
log_samples() {
  local pid="$1" cgv="$2" cg="$3" dump="$4" interval="$5" stop="$6"
  local now rss mc ev high max oomk spool
  echo "# epoch rss_anon_kib memory_current_bytes events_high events_max oom_kill spool_files spool_bytes"
  while [ ! -e "${stop}" ]; do
    now="$(date +%s)"
    rss="$(awk '$1 == "RssAnon:" { print $2 }' "/proc/${pid}/status" 2>/dev/null)"
    [ -n "${rss}" ] || {
      echo "# ${now} daemon pid ${pid} gone"
      return
    }
    if [ "${cgv}" = v2 ]; then
      mc="$(read_or_na "${cg}/memory.current")"
      ev="$(awk '{ e[$1] = $2 } END { printf "%s %s %s", \
        ("high" in e) ? e["high"] : "NA", ("max" in e) ? e["max"] : "NA", \
        ("oom_kill" in e) ? e["oom_kill"] : "NA" }' "${cg}/memory.events" 2>/dev/null)"
    else
      mc="$(read_or_na "${cg}/memory.usage_in_bytes")"
      ev="NA $(read_or_na "${cg}/memory.failcnt") NA"
    fi
    read -r high max oomk <<<"${ev:-NA NA NA}"
    spool="$(find "${dump}" -maxdepth 1 -type f -printf '%s\n' 2>/dev/null |
      awk '{ n++; b += $1 } END { printf "%d %d", n, b }')"
    echo "${now} ${rss} ${mc} ${high} ${max} ${oomk} ${spool}"
    sleep "${interval}"
  done
}

dd_loop() {
  local file="$1" mib="$2" stop="$3"
  while [ ! -e "${stop}" ]; do
    dd if=/dev/zero of="${file}" bs=1M count="${mib}" 2>/dev/null
    rm -f "${file}"
    sleep 1
  done
}

BINARY=""
RSS_MAX=""
DURATION=6h
SAMPLE_FREQ=2
SEND_FREQ=30
INTERVAL=10
BASELINE=600
BROKER_PORT=1
DUMP=""
DD_LOAD=0
DD_MIB=1024
DD_DIR=""
OUT=""
EVAL_DIR=""

need_arg() {
  if [ -z "${2:-}" ]; then
    usage_err "$1 needs a value"
  fi
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    -h | --help)
      usage
      exit 0
      ;;
    --binary) need_arg "$@"; BINARY="$2"; shift 2 ;;
    --rss-max-kib) need_arg "$@"; RSS_MAX="$2"; shift 2 ;;
    --duration) need_arg "$@"; DURATION="$2"; shift 2 ;;
    --sample-freq) need_arg "$@"; SAMPLE_FREQ="$2"; shift 2 ;;
    --send-freq) need_arg "$@"; SEND_FREQ="$2"; shift 2 ;;
    --interval) need_arg "$@"; INTERVAL="$2"; shift 2 ;;
    --baseline) need_arg "$@"; BASELINE="$2"; shift 2 ;;
    --broker-port) need_arg "$@"; BROKER_PORT="$2"; shift 2 ;;
    --dump-dir) need_arg "$@"; DUMP="$2"; shift 2 ;;
    --dd-load) DD_LOAD=1; shift ;;
    --dd-mib) need_arg "$@"; DD_MIB="$2"; shift 2 ;;
    --dd-dir) need_arg "$@"; DD_DIR="$2"; shift 2 ;;
    --out) need_arg "$@"; OUT="$2"; shift 2 ;;
    --evaluate) need_arg "$@"; EVAL_DIR="$2"; shift 2 ;;
    *) usage_err "unknown argument: $1" ;;
  esac
done

is_uint "${BASELINE}" || usage_err "--baseline must be whole seconds"
[ -z "${RSS_MAX}" ] || is_uint "${RSS_MAX}" || usage_err "--rss-max-kib must be a whole number"

if [ -n "${EVAL_DIR}" ]; then
  evaluate "${EVAL_DIR}" "${BASELINE}" "${RSS_MAX}"
  exit $?
fi

[ -n "${BINARY}" ] || usage_err "--binary is required"
[ -x "${BINARY}" ] || usage_err "not executable: ${BINARY}"
[ -n "${RSS_MAX}" ] || usage_err "--rss-max-kib is required (H x slot + 4 MiB for this build)"
DUR_S="$(parse_duration "${DURATION}")" || usage_err "bad --duration: ${DURATION}"
for v in SAMPLE_FREQ SEND_FREQ INTERVAL BROKER_PORT DD_MIB; do
  if ! is_uint "${!v}" || [ "${!v}" -eq 0 ]; then
    opt="${v,,}"
    usage_err "--${opt//_/-} must be a positive integer"
  fi
done
command -v systemd-run >/dev/null || die "systemd-run not found"
if (exec 3<>"/dev/tcp/127.0.0.1/${BROKER_PORT}") 2>/dev/null; then
  die "127.0.0.1:${BROKER_PORT} accepts connections; pick a refused --broker-port"
fi

BINARY="$(cd "$(dirname "${BINARY}")" && pwd)/$(basename "${BINARY}")"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
if [ -z "${OUT}" ]; then
  WS="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"
  [ -d "${WS}/HPCPerfStats" ] || WS="${PWD}"
  OUT="${WS}/test_runs/mmr/soak/${STAMP}"
fi
mkdir -p "${OUT}" || die "cannot create ${OUT}"
OUT="$(cd "${OUT}" && pwd)"
[ -n "${DUMP}" ] || DUMP="${OUT}/dump"
mkdir -p "${DUMP}" || die "cannot create ${DUMP}"
DUMP="$(cd "${DUMP}" && pwd)"
[ -n "${DD_DIR}" ] || DD_DIR="$(dirname "${DUMP}")"
STOP="${OUT}/.stop"
rm -f "${STOP}"

cat >"${OUT}/soak.conf" <<EOF
server 127.0.0.1
port ${BROKER_PORT}
sample_freq ${SAMPLE_FREQ}
send_freq ${SEND_FREQ}
jobid_file ${OUT}/jobid
EOF

SCOPE_ARGS=(--scope --quiet --unit="hpcperfstats-soak-${STAMP}-$$"
  -p MemoryAccounting=yes -p "MemoryHigh=${MEM_HIGH}" -p "MemoryMax=${MEM_MAX}")
[ "$(id -u)" -eq 0 ] || SCOPE_ARGS=(--user "${SCOPE_ARGS[@]}")

DAEMON=""
LOGGER=""
# The dd loop is not killed: a killed loop would orphan a running dd that recreates the file.
cleanup() {
  touch "${STOP}"
  [ -z "${LOGGER}" ] || kill "${LOGGER}" 2>/dev/null
  if [ -n "${DAEMON}" ] && kill -0 "${DAEMON}" 2>/dev/null; then
    kill -INT "${DAEMON}" 2>/dev/null
    for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22 23 24 25 26 27 28 29 30; do
      kill -0 "${DAEMON}" 2>/dev/null || break
      sleep 1
    done
    kill -KILL "${DAEMON}" 2>/dev/null
  fi
  wait 2>/dev/null
  rm -f "${DD_DIR}/soak-ddload.$$.bin" "${STOP}"
}

finish() {
  echo "end_reason=$1" >>"${OUT}/run.meta"
  cleanup
  trap - EXIT INT TERM
  evaluate "${OUT}" "${BASELINE}" "${RSS_MAX}"
  exit $?
}
trap cleanup EXIT
trap 'finish interrupted' INT TERM

START="$(date +%s)"
systemd-run "${SCOPE_ARGS[@]}" -- "${BINARY}" -c "${OUT}/soak.conf" -t "${DUMP}" \
  </dev/null >"${OUT}/daemon.log" 2>&1 &
DAEMON=$!
sleep 2
kill -0 "${DAEMON}" 2>/dev/null || die "daemon exited at start; see ${OUT}/daemon.log"
read -r CGV CG <<<"$(cgroup_dir "${DAEMON}")"
CAP=no
if [ "${CGV:-}" = v2 ]; then
  [ "$(cat "${CG}/memory.max" 2>/dev/null)" = "${MEM_MAX_BYTES}" ] && CAP=yes
elif [ "${CGV:-}" = v1 ]; then
  [ "$(cat "${CG}/memory.limit_in_bytes" 2>/dev/null)" = "${MEM_MAX_BYTES}" ] && CAP=yes
fi

{
  echo "start_epoch=${START}"
  echo "binary=${BINARY}"
  echo "binary_sha256=$(sha256sum "${BINARY}" | awk '{ print $1 }')"
  echo "host=$(hostname -s) kernel=$(uname -r)"
  echo "duration_s=${DUR_S} sample_freq=${SAMPLE_FREQ} send_freq=${SEND_FREQ} interval_s=${INTERVAL}"
  echo "broker=127.0.0.1:${BROKER_PORT} dump_dir=${DUMP} dd_load=${DD_LOAD}"
  echo "scope=hpcperfstats-soak-${STAMP}-$$ cgroup=${CGV:-none}:${CG:-none}"
  echo "rss_max_kib=${RSS_MAX}"
  echo "cap_applied=${CAP}"
} >"${OUT}/run.meta"

log_samples "${DAEMON}" "${CGV:-none}" "${CG:-/nonexistent}" "${DUMP}" "${INTERVAL}" "${STOP}" \
  </dev/null >"${OUT}/samples.tsv" 2>"${OUT}/logger.err" &
LOGGER=$!
if [ "${DD_LOAD}" -eq 1 ]; then
  dd_loop "${DD_DIR}/soak-ddload.$$.bin" "${DD_MIB}" "${STOP}" </dev/null >/dev/null 2>&1 &
fi
echo "run_memory_soak: pid ${DAEMON}, ${DUR_S} s, logs in ${OUT}"

END=$((START + DUR_S))
while [ "$(date +%s)" -lt "${END}" ]; do
  if ! kill -0 "${DAEMON}" 2>/dev/null; then
    wait "${DAEMON}"
    echo "daemon_status=$?" >>"${OUT}/run.meta"
    finish daemon_exited
  fi
  sleep 1
done
finish completed
