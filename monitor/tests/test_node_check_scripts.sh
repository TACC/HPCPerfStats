#!/usr/bin/env bash
# shellcheck disable=SC2016 # stub programs are single-quoted on purpose
# Regression (via check-local): the node checks scripts/mux_timer_check.sh and
# scripts/pmu_contention_check.sh against a fake node: stub systemctl / journalctl / perf on PATH,
# a fake /proc for the perf_event holder scan, a fake /proc/interrupts and a debug shm writer
# whose host_cpu_hw fp_ops_retired turns -13 while the stub perf holder runs under reduced. The
# writer keeps the daemon's mirror layout and timing: "%f" epoch headers (1797840082.123456), a
# slow tier at the 30 / 600 ratio (full on the first tick after a start, then every 20th), and
# a (re)start that gets a new MainPID and unlinks fast / full only after systemctl returned. The
# stub perf stat plays the daemon's journal side (the contention WARN once per hour, the release
# INFO lines). Locks: mux_timer PASS with no timer, FAIL on a perf_mux_hrtimer_handler expiry or
# on a LOC rise, NOT_RUN on a foreign holder, the timer expected when a begin verdict says opened,
# the unit started again; pmu_contention PASS for reduced (-13, re-plan, release lines, lifetime)
# and full (keeps its plan, no -13), FAIL on a WARN with no holder, a missing WARN or a second WARN
# in the hour, NOT_RUN on a foreign holder, the nvidia-powerd passive path, and the conf restored
# and the unit restarted on every path, failures included; each check returns only once the
# restarted daemon wrote its own full sample (the previous daemon's mirror does not count).
set -euo pipefail
set +o posix
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
T="$(mktemp -d "${TMPDIR:-/tmp}/hps-node-checks.XXXXXX")"
WPID="" LPID=""
cleanup() {
  for p in ${WPID} ${LPID}; do kill "${p}" 2>/dev/null || true; done
  rm -rf "${T}"
}
trap cleanup EXIT
fail() {
  echo "test_node_check_scripts: $*" >&2
  exit 1
}
command -v timeout >/dev/null 2>&1 || {
  echo "SKIP: no timeout(1)"
  exit 77
}
mkdir -p "${T}/bin" "${T}/shm" "${T}/proc/4242/fd" "${T}/proc/1/fd"
echo hpcperfstatsd >"${T}/proc/4242/comm"
echo systemd >"${T}/proc/1/comm"
ln -s 'anon_inode:[perf_event]' "${T}/proc/4242/fd/9"
echo active >"${T}/state"
echo 4242 >"${T}/pid"
echo 0 >"${T}/gen"

cat >"${T}/bin/systemctl" <<'EOF'
#!/usr/bin/env bash
T=$(dirname "$(dirname "$0")")
echo "$*" >>"$T/calls"
case $1 in
show)
  case $3 in
  MainPID) if [ "$(cat "$T/state")" = active ]; then cat "$T/pid"; else echo 0; fi ;;
  InvocationID) echo inv-1 ;;
  esac ;;
is-active) cat "$T/state"; [ "$(cat "$T/state")" = active ] ;;
stop) echo inactive >"$T/state" ;;
start | restart)
  # A new daemon process: new MainPID (its /proc entry holds the perf fds), and the writer runs
  # its startup unlink of fast / full a moment after this returns (Type=simple).
  old=$(cat "$T/pid"); new=$((old + 1)); rm -rf "$T/proc/$old"
  mkdir -p "$T/proc/$new/fd"; echo hpcperfstatsd >"$T/proc/$new/comm"
  ln -s 'anon_inode:[perf_event]' "$T/proc/$new/fd/9"; echo "$new" >"$T/pid"
  date +%s.%N >"$T/started_at"
  echo $(($(cat "$T/gen") + 1)) >"$T/gen"
  echo active >"$T/state"
  cp "$T/conf" "$T/conf.at.$(wc -l <"$T/calls")"
  cat "$T/begin" >"$T/journal"
  rm -f "$T/warned" ;;
esac
EOF
cat >"${T}/bin/journalctl" <<'EOF'
#!/usr/bin/env bash
cat "$(dirname "$(dirname "$0")")/journal"
EOF
# perf: record / script for mux_timer (FAKE_MUX_LINES expiries), stat for the contention holder.
cat >"${T}/bin/perf" <<'EOF'
#!/usr/bin/env bash
T=$(dirname "$(dirname "$0")")
case $1 in
record) out=""; while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; shift; done; : >"$out"; exit 0 ;;
script)
  echo "swapper 0 [000] 1.0: timer:hrtimer_expire_entry: hrtimer=0x2 function=tick_nohz_handler now=1"
  for _ in $(seq "${FAKE_MUX_LINES:-0}"); do
    echo "swapper 0 [001] 1.1: timer:hrtimer_expire_entry: hrtimer=0x1 function=perf_mux_hrtimer_handler now=2"
  done
  exit 0 ;;
stat)
  spec=""; while [ $# -gt 0 ] && [ "$1" != -- ]; do [ "$1" = -e ] && spec=$2; shift; done
  shift
  echo "$spec" >>"$T/holder_specs"
  touch "$T/holder"
  if [ "${FAKE_NO_WARN:-0}" != 1 ] && { [ ! -e "$T/warned" ] || [ "${FAKE_WARN_ALWAYS:-0}" = 1 ]; }; then
    note="cpu_counter_mode reduced: FLOP keys publish PMU_CONTENDED on contended CPUs; 5 of 8 counters left beside the holder: core groups re-planned"
    [ "$(cat "$T/banner_mode")" = full ] && note="cpu_counter_mode full: counters left as they are; cpu_counter_mode full keeps its counter plan beside the holder: the monitor shares counters with it and loses counter time"
    echo "x86_core_perf: PMU counters shared on 2 of 2 CPUs (running 62% of solo over 2 collects); possible holders: perf (2 perf fds); $note" >>"$T/journal"
    first=1
  fi
  touch "$T/warned"
  "$@"
  rm -f "$T/holder"
  if [ -n "${first:-}" ]; then
    tail="; FLOP keys publish again"; [ "$(cat "$T/banner_mode")" = full ] && tail=""
    echo "x86_core_perf: PMU counters free again (all CPUs at or above 90% of solo for 60 s)$tail" >>"$T/journal"
    [ "$(cat "$T/banner_mode")" = full ] ||
      echo "x86_core_perf: no other perf_event holder found: 8 counters restored, core groups re-planned" >>"$T/journal"
  fi
  exit 0 ;;
esac
exit 1
EOF
chmod +x "${T}/bin/"*
# Debug shm writer, one sample per second: full (every key) on the first tick after a start and
# every SLOW-th tick (sample_freq_slow / sample_freq = 600 / 30), fast (no R=S key) otherwise,
# with the daemon's "%f" epoch header. A (re)start (gen changes) unlinks fast and full half a
# second after systemctl returned, as the new daemon's stats_buffer_debug_shm_init does.
# fp_ops_retired +100 per tick, -13 while the holder runs under reduced (FAKE_PASSIVE: -13 from
# the first sample).
cat >"${T}/writer.sh" <<'EOF'
#!/usr/bin/env bash
T=$1; D=$T/shm; fp=0; gen=; n=0; SLOW=20
while :; do
  m=$(cat "$T/banner_mode")
  printf '$sentinels 4\n$cpu_counter_mode %s auto rotated 3\n!host_cpu_hw instr_retired,E,W=48 cpu_util_total_accum_us,E,R=S fp_ops_retired,E,W=64,U=FLOP\n' "$m" >"$D/schema.tmp"
  mv "$D/schema.tmp" "$D/schema"
  g=$(cat "$T/gen")
  if [ "$g" != "$gen" ]; then gen=$g; sleep 0.5; rm -f "$D/fast" "$D/full"; n=0; fi
  fp=$((fp + 100)); v=$fp
  if [ "$m" = reduced ] && { [ -e "$T/holder" ] || [ -e "$T/passive" ]; }; then v=-13; fi
  [ "$(cat "$T/state")" = active ] || { sleep 0.5; continue; }
  ts=$(date +%s.%N | cut -c1-17)
  if [ $((n % SLOW)) -eq 0 ]; then
    { printf '\n%s - host\n' "$ts"; for c in 0 1; do echo "host_cpu_hw $c @full 5 7 $v"; done; } >"$D/full.tmp"
    mv "$D/full.tmp" "$D/full"
  else
    { printf '\n%s - host\n' "$ts"; for c in 0 1; do echo "host_cpu_hw $c @fast 5 $v"; done; } >"$D/fast.tmp"
    mv "$D/fast.tmp" "$D/fast"
  fi
  n=$((n + 1))
  sleep 1
done
EOF
chmod +x "${T}/writer.sh"
echo reduced >"${T}/banner_mode"
printf 'x86_core_perf: cpu_counter_mode=reduced (requested auto, interval 1 ms, default 1 ms), 8 general slots needed, 8 counters, nmi_watchdog=1: rotated 3\n' >"${T}/begin"
cp "${T}/begin" "${T}/journal"
"${T}/writer.sh" "${T}" &
WPID=$!
printf 'server broker\nsample_freq 1\nsample_freq_slow 20\ncpu_counter_mode auto\n' >"${T}/conf"
cp "${T}/conf" "${T}/conf.orig"
# /proc/interrupts: LOC grows 2 per CPU per s while stopped, 2 + FAKE_LOC_EXTRA while active.
printf '           CPU0       CPU1\n  0:         10          0   IO-APIC   2-edge      timer\nLOC:       1000       1000   Local timer interrupts\n' >"${T}/interrupts"
loc_writer() {
  local v=1000 add
  while :; do
    add=2
    [ "$(cat "${T}/state")" = active ] && add=$((2 + ${FAKE_LOC_EXTRA:-0}))
    v=$((v + add))
    printf '           CPU0       CPU1\nLOC: %10d %10d   Local timer interrupts\n' "${v}" "${v}" >"${T}/interrupts.tmp"
    mv "${T}/interrupts.tmp" "${T}/interrupts"
    sleep 1
  done
}
for _ in $(seq 20); do [ -s "${T}/shm/full" ] && break; sleep 0.25; done

export PATH="${T}/bin:${PATH}" NC_PROC="${T}/proc" NC_SHM="${T}/shm" NC_INTERRUPTS="${T}/interrupts"
export PMU_CONTENTION_CONF="${T}/conf" MUX_SECONDS=1 MUX_LOC_SECONDS=2

# set_mode MODE: switch the writer's banner mode and wait (bounded, 10 s) until the schema names
# it and one sample written after that schema is in place, so no check reads the old mode.
set_mode() {
  local before
  echo "$1" >"${T}/banner_mode"
  for _ in $(seq 40); do grep -q "^\$cpu_counter_mode $1 " "${T}/shm/schema" && break; sleep 0.25; done
  grep -q "^\$cpu_counter_mode $1 " "${T}/shm/schema" || fail "writer never showed mode $1"
  before=$(newest_ts)
  for _ in $(seq 40); do [ "$(newest_ts)" != "${before}" ] && return 0; sleep 0.25; done
  fail "writer wrote no sample after switching to mode $1"
}
# newest_ts: the header timestamp of the newer mirror (each tick writes one of fast / full; a
# restart unlinks both, and awk's exit 2 on a missing one must not end the test under errexit).
newest_ts() {
  { awk 'FNR == 2 { print $1 }' "${T}/shm/fast" "${T}/shm/full" 2>/dev/null || true; } |
    sort -g | tail -n 1
}
# fresh_after WHAT: the full mirror is the restarted daemon's (header after the last start).
fresh_after() {
  local s f
  s=$(cat "${T}/started_at")
  f=$(awk 'FNR == 2 { print $1 }' "${T}/shm/full" 2>/dev/null || true)
  awk -v f="${f:-0}" -v s="${s}" 'BEGIN { exit !(f > s) }' ||
    fail "$1 returned on the previous daemon's mirror (full ${f:-missing}, started ${s})"
}
run() { # run WANT SCRIPT [ARGS]: output in $out
  local want=$1 rc
  shift
  set +e
  out="$(timeout 300 "${ROOT}/scripts/$1" "${@:2}" 2>&1)"
  rc=$?
  set -e
  [ "${rc}" -eq "${want}" ] || fail "$1 exit ${rc}, want ${want}: ${out}"
}
has() { grep -q -- "$1" <<<"${out}"; }

# --- mirror readers: the first collect after a start writes full only (fast comes at the next
# tick), and gawk stops at a missing input file, so the readers take the mirrors that exist ---
mkdir -p "${T}/only_full"
printf '!host_cpu_hw instr_retired,E cpu_util_total_accum_us,E,R=S fp_ops_retired,E\n' \
  >"${T}/only_full/schema"
printf '\n1797840082.123456 - host\nhost_cpu_hw 0 @full 5 7 9\n' >"${T}/only_full/full"
got="$(NC_SHM="${T}/only_full" bash -c '. "$1"; nc_sample_ts; nc_flop_cells fp_ops_retired' _ \
  "${ROOT}/scripts/lib/node_check_common.sh" | xargs)"
[ "${got}" = "1797840082.123456 0 9" ] || fail "mirror readers with only full: '${got}'"

# --- mux_timer ---
: >"${T}/calls"
run 0 mux_timer_check.sh
has '0 perf_mux_hrtimer_handler' || fail "mux_timer count line: ${out}"
grep -q '^stop hpcperfstats' "${T}/calls" || fail "mux_timer did not stop the unit: $(cat "${T}/calls")"
grep -q '^start hpcperfstats' "${T}/calls" || fail "mux_timer did not start the unit: $(cat "${T}/calls")"
[ "$(cat "${T}/state")" = active ] || fail "mux_timer left the unit stopped"
fresh_after mux_timer
FAKE_MUX_LINES=3 run 1 mux_timer_check.sh
has 'FAIL.*3 perf_mux_hrtimer_handler' || fail "mux timer expiries not failed: ${out}"
FAKE_LOC_EXTRA=500 loc_writer &
LPID=$!
sleep 1
run 1 mux_timer_check.sh
has 'LOC' || fail "LOC rise not reported: ${out}"
kill "${LPID}"
LPID=""
[ "$(cat "${T}/state")" = active ] || fail "mux_timer left the unit stopped after a FAIL"
mkdir -p "${T}/proc/777/fd"
echo vtune >"${T}/proc/777/comm"
ln -s 'anon_inode:[perf_event]' "${T}/proc/777/fd/4"
run 2 mux_timer_check.sh
has 'vtune(777)' || fail "foreign holder not named: ${out}"
rm -rf "${T}/proc/777"
# The stub restart rewrites the journal from begin: the opened verdict goes there.
printf 'amd_x86_uncore_df_milan: 8 row(s), 16 counter fd(s) open via direct perf; amd_df 8 events per CPU, 4 counters, mode auto, amd_df interval 4 ms, default 1 ms: opened\n' >>"${T}/begin"
cp "${T}/begin" "${T}/journal"
FAKE_MUX_LINES=4 run 0 mux_timer_check.sh
has 'expected' || fail "opened verdict did not expect the timer: ${out}"
run 1 mux_timer_check.sh
has 'but amd_x86_uncore_df_milan began opened' || fail "missing expected timer: ${out}"
sed -i '$d' "${T}/begin"
cp "${T}/begin" "${T}/journal"

# --- pmu_contention, reduced: WARN, -13, re-plan, release INFO, lifetime, one WARN per hour ---
check_restored() {
  cmp -s "${T}/conf" "${T}/conf.orig" || fail "$1: conf not restored: $(cat "${T}/conf")"
  [ "$(tail -n 1 "${T}/calls" | cut -d' ' -f1)" = restart ] || [ "$(grep -c restart "${T}/calls")" -ge 2 ] ||
    fail "$1: unit not restarted after restore: $(cat "${T}/calls")"
  [ "$(cat "${T}/state")" = active ] || fail "$1: unit left stopped"
}
: >"${T}/calls"
rm -f "${T}/holder_specs"
run 0 pmu_contention_check.sh
check_restored reduced
fresh_after pmu_contention
grep -q 'pmu_contention_window 2' "${T}"/conf.at.* || fail "short window not in force during the step"
grep -q 'pmu_contention_hold 60' "${T}"/conf.at.* || fail "short hold not in force during the step"
[ "$(head -n 1 "${T}/holder_specs")" = '{branch-instructions,branch-instructions}:D' ] ||
  fail "holder spec: $(cat "${T}/holder_specs")"
[ "$(wc -l <"${T}/holder_specs")" -eq 2 ] || fail "want two holder episodes: $(cat "${T}/holder_specs")"
for w in '(a) PASS' '(b) PASS' '(c) PASS' '(d) PASS' 'PMU_CONTENDED' 're-planned'; do
  has "${w}" || fail "reduced output lacks '${w}': ${out}"
done

# --- full: keeps its counter plan, no -13 ---
set_mode full
run 0 pmu_contention_check.sh
has 'keeps its counter plan' || fail "full: plan note not checked: ${out}"
check_restored full
set_mode reduced

# --- failures restore the conf and restart the unit too ---
: >"${T}/calls"
FAKE_NO_WARN=1 run 1 pmu_contention_check.sh
has '(b) FAIL' || fail "missing WARN not failed: ${out}"
check_restored no-warn
FAKE_WARN_ALWAYS=1 run 1 pmu_contention_check.sh
has '(d) FAIL' || fail "second WARN in the hour not failed: ${out}"
check_restored warn-always
printf '%s\n' "x86_core_perf: PMU counters shared on 2 of 2 CPUs (running 10% of solo over 2 collects); possible holders: none found" >>"${T}/begin"
run 1 pmu_contention_check.sh
has '(a) FAIL' || fail "WARN with no holder not failed: ${out}"
check_restored spurious
sed -i '$d' "${T}/begin"

# --- foreign holder: NOT_RUN; nvidia-powerd: passive ---
mkdir -p "${T}/proc/777/fd"
echo vtune >"${T}/proc/777/comm"
ln -s 'anon_inode:[perf_event]' "${T}/proc/777/fd/4"
run 2 pmu_contention_check.sh
has 'vtune(777)' || fail "contention foreign holder not named: ${out}"
echo nvidia-powerd >"${T}/proc/777/comm"
printf '%s\n' "arm_core_perf: PMU counters shared on 2 of 2 CPUs (running 20% of solo on the first measured collect after begin); possible holders: nvidia-powerd (44 perf fds); cpu_counter_mode reduced: FLOP keys publish PMU_CONTENDED on contended CPUs; the holder alone overflows the 6 counters: the kernel's rotation is the holder's, groups not re-planned" >>"${T}/begin"
touch "${T}/passive"
run 0 pmu_contention_check.sh
has 'passive' || fail "nvidia-powerd did not take the passive path: ${out}"
check_restored passive
[ "$(wc -l <"${T}/holder_specs")" -eq 7 ] || fail "passive path started a holder: $(cat "${T}/holder_specs")"
echo "test_node_check_scripts: OK"
