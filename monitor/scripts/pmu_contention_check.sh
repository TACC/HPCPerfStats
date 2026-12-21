#!/usr/bin/env bash
# pmu_contention check (rpm_debug_shm_verify.sh, PMU_CONTENTION_CHECK): the daemon's contention
# verdict (perf_util_contention) on the live node, with a short conf:
# `pmu_contention_window 2` and `pmu_contention_hold 60` are appended to the installed conf and
# the unit restarted; the conf is restored and the unit restarted on every exit path (EXIT trap).
# Runs as root on a node with the debug RPM; T below is the conf's sample_freq.
#
# No other perf_event holder (induced):
#  (a) window + 2 collects with no holder: no "PMU counters shared" in the journal.
#  (b) a pinned `perf stat -a` group of branch-instructions (generic, a general counter on Intel,
#      AMD and Grace) sized from the core begin line to leave the daemon fewer counters than its
#      active set: max(free - own + 1, ceil(free / 4)), at most free - 1, so the running share
#      drops under the 0.90 threshold and the holder budget stays >= 1. Held window + 3 collects:
#      the WARN names `perf`; effective reduced: the FLOP total (fp_ops_retired, Grace
#      arm_est_flops) reads -13 (PMU_CONTENDED) and the WARN says the core groups re-planned;
#      full: "keeps its counter plan" and no -13 on any collect.
#  (c) after the holder ends, within hold + 2 collects: "PMU counters free again" (reduced adds
#      "; FLOP keys publish again", then "no other perf_event holder found" within another hold);
#      the FLOP total lifetime per CPU is not below its value before the holder.
#  (d) a second episode in the same hour: no second WARN (one per hour).
# Only nvidia-powerd holds counters (GB200 / GH200, passive): after the restart, within
# window + 2 collects the WARN names nvidia-powerd; reduced: -13 from the first measured collect;
# full: no -13.
# Any other holder: NOT_RUN naming it. Exit 0 PASS, 1 FAIL, 2 NOT_RUN.
# Overrides: PMU_CONTENTION_CONF (default /etc/hpcperfstats/hpcperfstats.conf), NC_* (lib).
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib/node_check_common.sh
. "${HERE}/lib/node_check_common.sh"
CONF="${PMU_CONTENTION_CONF:-/etc/hpcperfstats/hpcperfstats.conf}"
WINDOW=2
HOLD=60
SHARED="PMU counters shared"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/pmu-contention.XXXXXX")" || exit 2
HOLDER=""
RC=0

# shellcheck disable=SC2317,SC2329  # invoked via trap
restore() {
  test -z "${HOLDER}" || kill "${HOLDER}" 2>/dev/null
  if test -f "${WORK}/conf.bak"; then
    cp -p "${WORK}/conf.bak" "${CONF}"
    timeout 120 systemctl restart "${NC_UNIT}"
    nc_wait_payload 900 "$(nc_mark)" ||
      echo "pmu_contention: WARN: no full payload within 900 s after restore"
  fi
  rm -rf "${WORK}"
}
trap restore EXIT
trap 'exit 130' INT TERM

say() { echo "pmu_contention: $*"; }
step() { # step ID PASS|FAIL TEXT
  say "$1 $2: $3"
  test "$2" = PASS || RC=1
}
# expect ID PASS_TEXT FAIL_TEXT CMD...: step ID PASS or FAIL by the status of CMD.
expect() {
  local id="$1" ok="$2" bad="$3"
  shift 3
  if "$@"; then step "${id}" PASS "${ok}"; else step "${id}" FAIL "${bad}"; fi
}
journal() { nc_journal_since "${SINCE}" "${WORK}/journal"; }
warn_count() { journal; grep -c "${SHARED}" "${WORK}/journal"; }
contended_cpus() { nc_flop_cells "${FLOP}" | awk '$2 == -13' | wc -l; }
# poll_journal PATTERN BOUND: status 0 once PATTERN is in the journal, 1 after BOUND seconds.
poll_journal() {
  local deadline=$(($(date +%s) + $2))
  until journal && grep -q -- "$1" "${WORK}/journal"; do
    test "$(date +%s)" -lt "${deadline}" || return 1
    sleep 1
  done
}
# hold_collects N: per-collect count of -13 CPUs while N collects pass (bounded), max in MAX13.
hold_collects() {
  local i=0 c
  MAX13=0
  while test "${i}" -lt "$1"; do
    nc_wait_collects 1 $((4 * T + 60)) || return 1
    c="$(contended_cpus)"
    test "${c}" -le "${MAX13}" || MAX13="${c}"
    i=$((i + 1))
  done
}
# start_holder SECONDS: the pinned perf stat -a group in the background (HOLDER is its pid).
start_holder() {
  local ev="branch-instructions" i=1
  while test "${i}" -lt "${H}"; do ev="${ev},branch-instructions"; i=$((i + 1)); done
  timeout $(($1 + 60)) perf stat -a -e "{${ev}}:D" -- sleep "$1" >"${WORK}/holder.log" 2>&1 &
  HOLDER=$!
}
lifetimes() { nc_flop_cells "${FLOP}" | awk '$2 >= 0'; }

for c in perf journalctl systemctl; do
  command -v "${c}" >/dev/null 2>&1 || { say "NOT_RUN: ${c} not installed"; exit 2; }
done
test -w "${CONF}" || { say "NOT_RUN: cannot write ${CONF}"; exit 2; }
pid="$(nc_daemon_pid)" || { say "FAIL: ${NC_UNIT} is not running"; exit 1; }
holders="$(nc_perf_holders "${pid}")"
PASSIVE=0
if test -n "${holders}"; then
  if test -z "$(tr ' ' '\n' <<<"${holders}" | grep -v '^nvidia-powerd(')"; then
    PASSIVE=1
  else
    say "NOT_RUN: other perf_event holder(s): ${holders}"
    exit 2
  fi
fi

cp -p "${CONF}" "${WORK}/conf.bak" || { say "NOT_RUN: cannot back up ${CONF}"; exit 2; }
printf 'pmu_contention_window %d\npmu_contention_hold %d\n' "${WINDOW}" "${HOLD}" >>"${CONF}"
SINCE="$(date +%s)"
timeout 120 systemctl restart "${NC_UNIT}" || { say "FAIL: restart with the short conf"; exit 1; }
nc_wait_payload 900 "$(nc_mark)" ||
  { say "FAIL: no full payload within 900 s of the restart"; exit 1; }
T="$(nc_conf_value sample_freq "${CONF}" 30)"
T="${T%.*}"
MODE="$(nc_banner_mode)"
FLOP=fp_ops_retired
test "$(uname -m)" = aarch64 && FLOP=arm_est_flops
say "short conf in force (window ${WINDOW}, hold ${HOLD} s), sample_freq ${T} s, effective mode" \
  "${MODE:-unknown}, FLOP total ${FLOP}"
case "${MODE}" in reduced | full) ;; *) say "NOT_RUN: no reduced / full banner"; exit 2 ;; esac

if test "${PASSIVE}" = 1; then
  say "passive: only nvidia-powerd holds perf_event fds (${holders})"
  hold_collects $((WINDOW + 2)) || { say "FAIL: daemon stopped writing samples"; exit 1; }
  journal
  if grep "${SHARED}" "${WORK}/journal" | grep -q 'nvidia-powerd ('; then
    step passive PASS "WARN names nvidia-powerd"
  else
    step passive FAIL "no '${SHARED}' WARN naming nvidia-powerd within $((WINDOW + 2)) collects"
  fi
  if test "${MODE}" = reduced; then
    expect passive "${FLOP} PMU_CONTENDED on ${MAX13} CPU(s)" \
      "reduced: ${FLOP} never read -13 beside nvidia-powerd" test "${MAX13}" -gt 0
  else
    expect passive "full: no -13" "full: ${FLOP} read -13 on ${MAX13} CPU(s)" test "${MAX13}" -eq 0
  fi
  say "$(test "${RC}" = 0 && echo PASS || echo FAIL): passive ${MODE}"
  exit "${RC}"
fi

# (a) no holder, no WARN.
hold_collects $((WINDOW + 2)) || { say "FAIL: daemon stopped writing samples"; exit 1; }
if test "$(warn_count)" -gt 0; then
  first="$(grep -m1 "${SHARED}" "${WORK}/journal" | cut -c1-200)"
  step "(a)" FAIL "'${SHARED}' with no holder: ${first}"
  exit 1
fi
step "(a)" PASS "no '${SHARED}' over $((WINDOW + 2)) collects without a holder"
test -z "$(nc_perf_holders "${pid}" "$(nc_daemon_pid)")" ||
  { say "NOT_RUN: a perf_event holder appeared during (a)"; exit 2; }

# (b) induced holder.
read -r free own <<<"$(nc_begin_budget "${WORK}/journal")"
test -n "${free:-}" || { journal; read -r free own <<<"$(nc_begin_budget "${WORK}/journal")"; }
test -n "${free:-}" || { say "NOT_RUN: no core begin line to size the holder"; exit 2; }
H=$((free - own + 1))
test "${H}" -ge $(((free + 3) / 4)) || H=$(((free + 3) / 4))
test "${H}" -lt "${free}" || H=$((free - 1))
test "${H}" -ge 1 || { say "NOT_RUN: ${free} free counter(s): no holder fits"; exit 2; }
lifetimes >"${WORK}/before"
start_holder $(((WINDOW + 3) * T))
say "(b) holder: pinned group of ${H} branch-instructions (free ${free}, daemon active ${own})"
hold_collects $((WINDOW + 2)) || { say "FAIL: daemon stopped writing samples"; exit 1; }
wait "${HOLDER}"
HOLDER=""
journal
w="$(grep "${SHARED}" "${WORK}/journal" | head -n 1)"
if ! grep -q 'possible holders:.* perf (' <<<"${w}"; then
  step "(b)" FAIL "no '${SHARED}' WARN naming perf while the holder ran${w:+: ${w:0:200}}"
  exit 1
fi
step "(b)" PASS "WARN names perf: ${w:0:160}"
if test "${MODE}" = reduced; then
  expect "(b)" "${FLOP} PMU_CONTENDED on ${MAX13} CPU(s)" \
    "reduced: ${FLOP} never read -13 under the holder" test "${MAX13}" -gt 0
  expect "(b)" "core groups re-planned" "reduced: no 're-planned' line for the holder budget" \
    grep -q 're-planned' "${WORK}/journal"
else
  expect "(b)" "full keeps its counter plan" "full: WARN lacks 'keeps its counter plan'" \
    grep -q 'keeps its counter plan' <<<"${w}"
  expect "(b)" "full: no -13" "full: ${FLOP} read -13 on ${MAX13} CPU(s)" test "${MAX13}" -eq 0
fi

# (c) release.
if poll_journal 'PMU counters free again' $((HOLD + 2 * T + 30)); then
  step "(c)" PASS "$(grep -m1 'PMU counters free again' "${WORK}/journal" | cut -c1-160)"
  if test "${MODE}" = reduced; then
    expect "(c)" "FLOP keys publish again" "reduced: release INFO lacks 'FLOP keys publish again'" \
      grep -q 'FLOP keys publish again' "${WORK}/journal"
    expect "(c)" "counters restored" \
      "reduced: no 'no other perf_event holder found' within a hold" \
      poll_journal 'no other perf_event holder found' $((HOLD + 2 * T + 30))
  fi
else
  step "(c)" FAIL "no 'PMU counters free again' within $((HOLD + 2 * T + 30)) s of the release"
fi
nc_wait_collects 1 $((4 * T + 60))
lifetimes >"${WORK}/after"
low="$(awk 'FNR == NR { a[$1] = $2; next } ($1 in a) && $2 < a[$1] { print $1 }' \
  "${WORK}/before" "${WORK}/after" | xargs)"
expect "(c)" "${FLOP} lifetimes did not decrease" "${FLOP} lifetime decreased on CPU(s) ${low}" \
  test -z "${low}"

# (d) second episode in the hour: no second WARN.
start_holder $(((WINDOW + 2) * T))
wait "${HOLDER}"
HOLDER=""
nc_wait_collects 1 $((4 * T + 60))
n="$(warn_count)"
expect "(d)" "second episode logged no second WARN" \
  "${n} '${SHARED}' WARN lines in the hour, want 1" \
  test "${n}" -eq 1
say "$(test "${RC}" = 0 && echo PASS || echo FAIL): induced ${MODE}, holder ${H} event(s)"
exit "${RC}"
