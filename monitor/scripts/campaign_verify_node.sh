#!/usr/bin/env bash
# Correctness-campaign node verify: site conf, pull, gates, debug RPM verify, GPU steps, the
# second cpu_counter_mode pass, then the debug RPM erase or the package removal.
#
# Run by itself, the script ends without our package or conf on the node, pass or fail
# (.claude/rules/monitor/monitor-operator-node-testing.md): from the debug verify on, the last
# step and an EXIT trap (TERM, Ctrl-C) run remove_monitor_package (measurement/lib/
# remove_package.sh); a STOP before the verify (checkout, pin, prepare) removes nothing.
# HPCS_VISIT_REMOVES=1 (set by measurement/bin/campaign_joint_node.sh, which removes the package
# after its pack or its overhead run) instead erases only the debug RPM, and only when every step
# returned 0, so the overhead run keeps the broker keys; otherwise a KEEP line names the step rc
# values.
#
#   scripts/campaign_verify_node.sh ls6|stampede3|vista|gb200      (root, any cwd)
#
#   ls6        Lonestar6: Genoa (lscpu "EPYC 9xxx") needs the Genoa amd_umc commit.
#   stampede3  Stampede3 (SKX, ICX, SPR, PVC, H100, Turin).
#   vista      Vista Grace nodes (no fleet build: every fleet marker is removed).
#   gb200      Horizon GB200: needs the CC 10.0 peak row, then a short verify (standalone checks
#              off) and one tensor load (1004).
#
# The verify's dram_oracle check compares the daemon's AMD DRAM rows with perf on the same
# amd_umc_<N> / amd_df events (Genoa, Turin, Milan). ls6, stampede3 and vista run the GPU step
# the node has: four dcgmproftester loads when nvidia-smi lists a GPU, an xpumcli stress run when
# xpumcli lists a PVC device, else none.
# CPU_COUNTER_MODE names the second pass after a passing verify: a verify of the installed build
# with "cpu_counter_mode <MODE>" appended to the installed conf (restored, and the unit restarted,
# on every path), reports in test_runs/monitor/cpu_counter_mode_<MODE>/. The pass is the arch's
# other mode: full on x86_64 (packaged auto), reduced on aarch64 (packaged full); "other" picks
# it, another value is skipped with a line. gb200 runs it with its standalone checks off too.
# HPCS_COMMIT (sha or prefix): fetch and check out that commit (detached) instead of pulling
# master, and stop before the build unless HEAD then matches it.
# HPCS_ERASE_DEADLINE (epoch seconds, set by measurement/bin/campaign_joint_node.sh) fails the
# run when the erase would come too late to leave the overhead run its hours;
# HPCS_NEXT_STEP (default "overhead run") names the step the visit runs after the erase.
# HPCS_VERIFY_ONLY=1 (the joint script's --verify-only visit) adds the spool drain step before
# the erase deadline check and the erase (visit_steps).
# On x86_64 the first verify runs with the packaged `cpu_counter_mode auto`; a passing node must
# resolve it to reduced (mux interval at the kernel default), which the `$cpu_counter_mode` banner in
# the debug shm schema shows (`reduced auto rotated <G>`); any other mode fails the run.
#
# Replaces two operator paste blocks (6.2 KB / 4.1 KB): a paste over 4 KB loses lines on
# cluster nodes (c313-031 2026-11-23, see measurement/bin/campaign_node_run.sh). Everything runs
# inside main, which bash has parsed before the pull or pin checkout below can rewrite this file.
# HPCS_CONF_BAK_DIR / HPCS_TMP / HPCS_DEBUG_SHM / HPCS_CMAKE_ROOT / HPCS_ETC_CONF /
# HPCS_PMU_DEVICES override system paths for the tests (defaults /root, /tmp,
# /dev/shm/hpcperfstatsd-debug, /opt/apps/cmake, /etc/hpcperfstats/hpcperfstats.conf,
# /sys/bus/event_source/devices); HPCS_ETC_DIR / HPCS_SYSCONFIG / HPCS_DUMP_DIR those of the
# removal.
BAK="${HPCS_CONF_BAK_DIR:-/root}"
TMPD="${HPCS_TMP:-/tmp}"
D="${HPCS_DEBUG_SHM:-/dev/shm/hpcperfstatsd-debug}"
CMR="${HPCS_CMAKE_ROOT:-/opt/apps/cmake}"
ETC="${HPCS_ETC_CONF:-/etc/hpcperfstats/hpcperfstats.conf}"
PMU="${HPCS_PMU_DEVICES:-/sys/bus/event_source/devices}"
TY=nvidia_gpu
W='^(sm_active|fp64|fp32|fp16|tensor|integer|gpu_flops_rate)'

# Site conf from the packaged conf (broker keys only; values never printed), the given fleet
# markers removed, packaged files reset so the pull fast-forwards.
prepare_checkout() {
  echo "== $(hostname -f) $(date -u +%FT%TZ) in $PWD"
  echo "== 1. site conf, markers, pull, broker guard"
  cp -p src/hpcperfstats.conf "${BAK}/hps-conf.bak.$(date +%s)"
  git diff --stat src/hpcperfstats.conf hpcperfstats.spec
  mkdir -p site
  SF=site/hpcperfstats.site.conf
  K='^(server|queue|port|user|password)[[:space:]:=]'
  test -s "$SF" || grep -E "$K" src/hpcperfstats.conf >"$SF"
  chmod 600 "$SF"
  echo "site keys: $(cut -d' ' -f1 "$SF" | xargs)"
  ls -l scripts/fleet/*.force 2>/dev/null || echo "no markers"
  rm -f "${@/#/scripts/fleet/}"
  git checkout -- src/hpcperfstats.conf hpcperfstats.spec
  if test -n "${HPCS_COMMIT:-}"; then
    git fetch -q origin 2>&1 | tail -n 3
    git checkout -q --detach "$HPCS_COMMIT" 2>&1 | tail -n 3
  else
    git pull --ff-only 2>&1 | tail -n 3
  fi
  PIN=1
  H=$(git rev-parse HEAD)
  echo "== commit $H"
  case "$H" in
    "${HPCS_COMMIT:-}"*) ;;
    *) PIN=0 && echo "STOP: HEAD $H is not HPCS_COMMIT $HPCS_COMMIT" ;;
  esac
}

broker_guard() {
  export HPCS_BUNDLE_FLEET="$1"
  BK=1
  test "$G" = 1 && scripts/site_conf.sh fleet-guard . || BK=0
  test "$BK" = 0 && export HPCS_ALLOW_DEFAULT_BROKER=1
  test "$BK" = 0 && echo "NOTE localhost broker: no DB rows"
}

# Whole minutes (rounded) from epoch $1 to now.
minutes_since() { echo $((($(date +%s) - $1 + 30) / 60)); }

# $1 prepare script; the rest are extra environment assignments for rpm_debug_shm_verify.sh.
# Pass 1 (debug build and verify) sets PM1, its elapsed minutes.
verify_run() {
  local prep="$1"
  shift
  H=$(hostname -s)
  L="${TMPD}/hps-cc-$H"
  R=$PWD/../test_runs/monitor
  mkdir -p "$L"
  rm -f "$L/prep.log" "$L/verify.log"
  # One second back: find -newer is strict, so a report from the same second still counts.
  touch -d "@$(($(date +%s) - 1))" "$L/start"
  echo "== 2. verify start $(date -u +%FT%TZ)"
  local t0
  t0=$(date +%s)
  timeout 1800 "./scripts/${prep}" --debug-build >"$L/prep.log" 2>&1
  PRC=$?
  echo "== prep rc=$PRC"
  test "$PRC" -ne 0 && { tail -n 20 "$L/prep.log"; return 1; }
  trap end_run EXIT
  env "$@" RPM_BUILD=1 REPORT_DIR="$R" timeout 10800 \
    ./scripts/rpm_debug_shm_verify.sh </dev/null >"$L/verify.log" 2>&1
  VRC=$?
  echo "== verify rc=$VRC end $(date -u +%FT%TZ)"
  PM1=$(minutes_since "$t0")
  echo "== pass 1 elapsed $PM1 min"
  tail -n 5 "$L/verify.log" | cut -c1-160
  FR=$(find "$R" -maxdepth 1 -newer "$L/start" \
    -name "fault_inject_rpm_debug_*.txt" | head -n 1)
  P='^(FAIL|PASS|NOTE) fault_inject [a-z_]+[:@!]'
  test -n "$FR" && grep -E "$P" "$FR" | cut -c1-150
  test -n "$FR" && grep '^FAIL' "$FR" | cut -c1-110 | sort \
    | uniq -c | sort -rn | head -n 12
  show_json "$R"
  return 0
}

# Prints the newest correctness JSON for this host in $1 written after $L/start.
show_json() {
  J=$(find "$1" -maxdepth 1 -newer "$L/start" \
    -name "correctness_${H}_*.json" 2>/dev/null | sort | tail -n 1)
  echo "json=$J"
  test -n "$J" && python3 -c 'import json, sys; d = json.load(
      open(sys.argv[1])); print(d["overall"], d["counts"],
      d["capability_slug"]); print("\n".join("%-8s %-16s %s %s" % (
      c["status"], c["name"], "-" if c["ratio"] is None
      else "%.3f" % c["ratio"], (c["reason"] or "")[:80])
      for c in d["checks"]))' "$J"
}

# x86: the mode the daemon resolved `auto` to (the banner adds `rotated <G>`), with the mux
# interval and timer tick it compared; ARC 0 only for reduced (a daemon built before the rename
# prints fit).
auto_check() {
  test "$(uname -m)" = x86_64 || return 0
  AM=$(sed -n 's/^[$]cpu_counter_mode //p' "$D/schema" 2>/dev/null | head -n 1)
  MX=$(cat "$PMU/cpu/perf_event_mux_interval_ms" 2>/dev/null)
  # Python's time module has no CLOCK_MONOTONIC_COARSE name; the Linux clock id is 6.
  TK=$(python3 -c 'import time; print(time.clock_getres(getattr(
    time, "CLOCK_MONOTONIC_COARSE", 6)) * 1000)' 2>/dev/null)
  echo "== auto mode: ${AM:-none} (mux ${MX:-?} ms, tick ${TK:-?} ms)"
  ARC=1
  case "$AM" in "reduced auto" | "reduced auto rotated "* | "fit auto") ARC=0 ;; esac # legacy-fit
  test "$ARC" = 0 || echo "STOP auto did not pick reduced: mux interval must be the kernel default"
}

# Second verify of the installed build in the arch's other cpu_counter_mode (header); FRC its rc,
# PM2 its elapsed minutes. After each restart it waits for the restarted daemon's own full mirror,
# since the restart returns before the new daemon unlinks the previous daemon's mirrors.
# The arguments are extra environment assignments for rpm_debug_shm_verify.sh.
mode_run() {
  local m="${CPU_COUNTER_MODE:-}" other=full
  test "$(uname -m)" = x86_64 || other=reduced
  test "$m" = other && m=$other
  test -n "$m" && test "$VRC" = 0 || return 0
  test "$m" = "$other" || {
    echo "cpu_counter_mode $m: the $(uname -m) second pass is $other, skipped"
    return 0
  }
  FRC=x
  local t0
  t0=$(date +%s)
  cp -p "$ETC" "$TMPD/hps-etc-conf.bak" || return 1
  trap 'cp -p "$TMPD/hps-etc-conf.bak" "$ETC"; systemctl restart hpcperfstats; end_run' EXIT
  echo "cpu_counter_mode $m" >>"$ETC"
  systemctl restart hpcperfstats
  nc_wait_payload 300 "$(nc_mark)"
  RF="$R/cpu_counter_mode_$m"
  mkdir -p "$RF"
  env "$@" SKIP_INSTALL=1 REPORT_DIR="$RF" timeout 10800 \
    ./scripts/rpm_debug_shm_verify.sh </dev/null >"$L/verify_$m.log" 2>&1
  FRC=$?
  echo "== 2b. cpu_counter_mode $m verify rc=$FRC"
  PM2=$(minutes_since "$t0")
  echo "== pass 2 (cpu_counter_mode $m) elapsed $PM2 min"
  tail -n 5 "$L/verify_$m.log" | cut -c1-160
  show_json "$RF"
  cp -p "$TMPD/hps-etc-conf.bak" "$ETC"
  trap end_run EXIT
  systemctl restart hpcperfstats
  nc_wait_payload 300 "$(nc_mark)"
  test "$FRC" = 0
}

# One nvidia_gpu row set from the debug shm mirror ($1 fast|full), keys filtered by $W. A daemon
# restart unlinks fast/full until that tier's first tick: poll up to 60 s for the file.
snap() {
  local i=0
  while test ! -e "$D/$1" && test "$i" -lt 60; do sleep 1; i=$((i + 1)); done
  awk -v t="@$1" -v w="$W" -v ty="$TY" '
    FNR==NR { if ($1=="!" ty) { n=0
        for (i=2;i<=NF;i++) {
          if (t=="@fast" && $i ~ /,R=S/) continue
          n++; split($i,a,","); k[n]=a[1] } }
      next }
    !h && NF { print t, "ts", $1; h=1; next }
    $1==ty && $3==t { s="dev " $2
      for (j=1;j<=n;j++) if (k[j] ~ w) s=s " " k[j] "=" $(3+j)
      print s }
  ' "$D/schema" "$D/$1" | cut -c1-230
}

dg() {
  timeout 20 dcgmi dmon -e "$1" -c 3 -d 1000 2>&1 \
    | tail -n 2 | cut -c1-150
}

one() {
  echo "== load $1 $(date -u +%T)"
  timeout 260 "$T" --no-dcgm-validation -t "$1" -d 200 \
    >"${TMPD}/hps-gpu-$1.log" 2>&1 &
  BP=$!
  sleep 45; snap fast; snap full
  sleep 31; snap fast; sleep 31; snap fast; snap full
  sleep 31; snap fast
  dg 1002,1003,1004,1006; dg 1008,1013,1014; dg 1007; dg 1015,1016
  wait "$BP"
  echo "tester rc=$?"
  tail -n 3 "${TMPD}/hps-gpu-$1.log" | cut -c1-150
}

find_tester() {
  T=$(command -v dcgmproftester13 dcgmproftester12 | head -n 1)
}

gpu_run() {
  echo "== 3. GPU field response $(date -u +%FT%TZ)"
  GN=$(nvidia-smi -L 2>/dev/null | grep -c '^GPU ')
  test "$GN" -gt 0 || { pvc_run; return; }
  find_tester
  echo "tester=$T gpus=$GN"
  test -n "$T" || { echo "STOP no dcgmproftester"; return 1; }
  test -r "$D/schema" || { echo "STOP no debug shm"; return 1; }
  nvidia-smi --query-gpu=index,name,driver_version --format=csv
  "$T" --help 2>&1 | grep -E -A3 -- '-t <|-d ' | head -n 12
  echo "== idle"; snap fast; snap full
  one 1006; one 1007; one 1008; one 1004
  echo "== idle after"; sleep 65; snap fast; snap full
  GRC=0
}

# Intel PVC: intel_gpu rows idle and under a one-minute xpumcli stress of device 0.
pvc_run() {
  local TY=intel_gpu W='^(gpu_util|compute_engine_util|sm_active)'
  timeout 30 xpumcli discovery 2>/dev/null | grep -q 'Device ID' || {
    echo "no GPU: GPU step skipped"
    GRC=0
    return 0
  }
  echo "== 3. PVC field response $(date -u +%FT%TZ)"
  test -r "$D/schema" || { echo "STOP no debug shm"; return 1; }
  echo "== idle"; snap fast; snap full
  timeout 150 xpumcli diag -d 0 --stress --stresstime 1 \
    >"${TMPD}/hps-xpum.log" 2>&1 &
  BP=$!
  sleep 45; snap fast; sleep 31; snap fast; snap full
  wait "$BP"
  echo "stress rc=$?"
  tail -n 3 "${TMPD}/hps-xpum.log" | cut -c1-150
  GRC=0
}

tensor_run() {
  echo "== 3. tensor load 1004 $(date -u +%FT%TZ)"
  find_tester
  test -n "$T" || { echo "STOP no dcgmproftester"; return 1; }
  test -r "$D/schema" || { echo "STOP no debug shm"; return 1; }
  timeout 300 "$T" --no-dcgm-validation -t 1004 -d 120 \
    >"${TMPD}/hps-gpu-1004.log" 2>&1 &
  BP=$!
  sleep 70; snap fast; sleep 31; snap fast; snap full
  sleep 31; snap fast
  wait "$BP"
  TRC=$?
  echo "tester rc=$TRC"
}

# HPCS_VERIFY_ONLY=1: records the steps' verdict (correctness.rc, 0 when every step passed) and
# the passes' elapsed minutes (passes) in the node-local log dir, then, after passing steps, runs
# measurement/bin/spool_drain_check.sh against the installed debug daemon (spool_drain.txt, its rc
# in spool_drain.rc; SPOOL_CHECK=0 writes skipped). The spool verdict does not decide the erase.
visit_steps() {
  local l src
  l="${TMPD}/hps-cc-$(hostname -s)"
  mkdir -p "$l"
  rm -f "$l/spool_drain.txt" "$l/spool_drain.rc" "$l/passes"
  echo $((1 - OK)) >"$l/correctness.rc"
  test -z "${PM1:-}" || echo "pass 1 $PM1 min${PM2:+, pass 2 $PM2 min}" >"$l/passes"
  test "$OK" = 1 || return 0
  if test "${SPOOL_CHECK:-1}" = 0; then
    echo "== spool drain skipped (SPOOL_CHECK=0)"
    echo skipped >"$l/spool_drain.rc"
    return 0
  fi
  HPCS_DAEMON_CONF="$ETC" measurement/bin/spool_drain_check.sh </dev/null \
    >"$l/spool_drain.txt" 2>&1
  src=$?
  echo "$src" >"$l/spool_drain.rc"
  echo "== spool drain rc=$src $(tail -n 1 "$l/spool_drain.txt" | cut -c1-150)"
}

# Last step and EXIT trap from the debug verify on: a standalone run removes the package.
end_run() { test -n "${HPCS_VISIT_REMOVES:-}" || remove_monitor_package; }

# $1 header line, $2 the step rc values. The run passes when VRC, S2 (GPU / tester), FRC (second
# mode pass) and ARC (auto mode) are all 0 and the erase deadline has not passed.
cleanup() {
  echo "$1"
  OK=0
  test "$VRC" = 0 && test "$S2" = 0 && OK=1
  test "$FRC" = 0 || OK=0
  test "${ARC:-0}" = 0 || OK=0
  test "${HPCS_VERIFY_ONLY:-}" != 1 || visit_steps
  test "$(date +%s)" -le "${HPCS_ERASE_DEADLINE:-9999999999}" || {
    echo "STOP: allocation too short for the ${HPCS_NEXT_STEP:-overhead run}"
    OK=0
  }
  M="== FAIL: $2"
  test -z "${HPCS_VISIT_REMOVES:-}" || M="== KEEP debug RPM: $2"
  test "$OK" = 1 && M="== erasing debug RPM"
  echo "$M"
  if test -n "${HPCS_VISIT_REMOVES:-}" && test "$OK" = 1; then
    systemctl stop hpcperfstats
    timeout 120 rpm -e hpcperfstatsd
  fi
  test "$VRC" = x || end_run
  rpm -q hpcperfstatsd
  systemctl is-active hpcperfstats
  echo "== end $(date -u +%FT%TZ)"
}

# $1 profile ls6|stampede3|vista; $2 prepare script; $3 fleet ("" for none); the rest are the
# fleet markers to remove.
run_profile() {
  local prof="$1" prep="$2" fleet="$3"
  shift 3
  prepare_checkout "$@"
  G=$PIN
  grep -q job_gpu_assign_job_set src/job_shared_emit.c || G=0
  test -x scripts/site_conf.sh || G=0
  CPU=$(lscpu | sed -n 's/^Model name: *//p' | head -n 1)
  GEN=0
  test "$prof" = ls6 && echo "$CPU" | grep -qE 'EPYC 9[0-9]{3}' && GEN=1
  echo "cpu=$CPU genoa=$GEN"
  test "$GEN" = 1 && { grep -q 'genoa.*profile_umc' src/amd_x86_uncore_df.c || G=0; }
  M="== STOP: checkout too old (Genoa needs its commit)"
  test "$G" = 1 && M="== checkout ok"
  echo "$M"
  # EL8 system python3 is 3.6; put a 3.9+ python3 first on PATH.
  P3=$(command -v python3.12 python3.11 python3.9 | head -n 1)
  mkdir -p "${TMPD}/hps-py"
  test -n "$P3" && ln -sf "$P3" "${TMPD}/hps-py/python3"
  echo "python shim=$P3"
  export PATH="${TMPD}/hps-py:$PATH"
  CM=$(compgen -G "$CMR/*/bin" | sort -V | tail -n 1)
  command -v cmake >/dev/null || export PATH="$PATH:$CM"
  echo "cmake=$(command -v cmake)"
  broker_guard "$fleet"
  VRC=x GRC=x FRC=0 ARC=0
  test "$G" = 1 && verify_run "$prep" && auto_check && mode_run && gpu_run
  S2=$GRC
  cleanup "== 4. cleanup (only if verify, second mode, GPU and auto steps ok)" \
    "verify=$VRC gpu=$GRC mode2=$FRC auto=$ARC"
}

run_gb200() {
  prepare_checkout stampede3.force ls6.force
  G=$PIN
  grep -q job_gpu_assign_job_set src/job_shared_emit.c || G=0
  grep -q '{10, 0, 128, {128, 256, 512, 8192, 128}}' \
    src/nvidia_gpu_estimate.c || G=0
  test -x scripts/site_conf.sh || G=0
  M="== STOP: GB200 peak change not pulled yet"
  test "$G" = 1 && M="== checkout ok (GB200 peaks)"
  echo "$M"
  broker_guard horizon
  VRC=x TRC=x FRC=0
  local off=(PERF_RAW_FLOPS_CHECK=0 SCF_PERF_CHECK=0 PMU_SHARING_CHECK=0 FP_SLICES_CHECK=0)
  test "$G" = 1 && verify_run prepare_rpmbuild_horizon.sh "${off[@]}" && tensor_run &&
    mode_run "${off[@]}"
  S2=$TRC
  cleanup "== 4. cleanup (only if verify, tester and second mode rc=0)" \
    "verify=$VRC tester=$TRC mode2=$FRC"
}

main() {
  case "${1:-}" in
    ls6 | stampede3 | vista | gb200) ;;
    *)
      echo "usage: $0 ls6|stampede3|vista|gb200" >&2
      return 2
      ;;
  esac
  cd "$(dirname "${BASH_SOURCE[0]}")/.." || return 1
  NC_SHM="$D"
  # shellcheck source=lib/node_check_common.sh
  . scripts/lib/node_check_common.sh
  # shellcheck source=../measurement/lib/remove_package.sh
  . measurement/lib/remove_package.sh
  case "$1" in
    ls6) run_profile ls6 prepare_rpmbuild_ls6.sh ls6 stampede3.force horizon.force ;;
    stampede3)
      run_profile stampede3 prepare_rpmbuild_stampede3.sh stampede3 ls6.force horizon.force
      ;;
    vista)
      run_profile vista prepare_rpmbuild_dirs.sh "" stampede3.force ls6.force horizon.force
      ;;
    gb200) run_gb200 ;;
  esac
}

main "$@"; exit $?
