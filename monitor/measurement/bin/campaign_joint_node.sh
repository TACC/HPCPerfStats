#!/usr/bin/env bash
# One joint-campaign visit: correctness (DEBUG RPM), then the overhead run (release RPM).
#
#   measurement/bin/campaign_joint_node.sh stampede3|ls6|vista|horizon     (root, any cwd)
#
# Runs scripts/campaign_verify_node.sh for the cluster (horizon -> gb200; on x86_64 with
# CPU_COUNTER_MODE=full for the second, full-mode verify pass). Only when that run erased the
# debug RPM does it exec measurement/bin/campaign_node_run.sh, which builds the release RPM and
# launches the detached overhead run. The allocation must cover correctness, the overhead run and
# the post-run, so the gate (21 h x86_64, 23 h aarch64) is five (x86_64, two verify passes) or
# four hours above campaign_node_run.sh's MIN_HOURS, and the verify erases the debug RPM only
# while MIN_HOURS plus 30 min still remain (HPCS_ERASE_DEADLINE). The
# first launch relaunches itself under setsid nohup with its output in <log>/joint.log and prints
# the tail -f line, so a dropped session cannot kill the visit. The child holds
# ~/hps_campaign/campaign.lock (the lock campaign_node_run.sh takes) from after --check through
# the verify; the node runner takes it again. Before anything is built it runs
# campaign_node_run.sh --check (last line CHECK OK) and stops otherwise. HPCS_RELEASE (default
# 2.v31fit) sets the Release of both RPMs. With HPCS_COMMIT set, the child first checks it out
# (packaged conf and spec reset, fetch, detached checkout) and re-execs the pinned script, stopping
# with STOP: cannot check out HPCS_COMMIT when HEAD cannot match; the verify pins again.
# Everything runs inside main, called on the script's last line, which bash has read before a
# checkout can rewrite this file.
# The allocation left comes from HPCS_ALLOC_LEFT (squeue %L form or seconds), else squeue, else
# the end time of the one job scontrol lists on the node (exported as HPCS_ALLOC_LEFT for the
# node runner). A node without a cpufreq interface gets HPCS_GOVERNORS=none (overhead law 12).
# A Grace node with an unbound CoreSight PMU stops first (overhead law 17).
# HPCS_LOG_DIR, HPCS_CPUFREQ and HPCS_PLATFORM_DEVICES are for the tests.

CPUFREQ=/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor

# Seconds to the end time of the one job scontrol lists on this node (Horizon c122-018: squeue -w
# does not list it), empty when there is not exactly one.
scontrol_left() {
  local jobs end
  jobs="$(scontrol listpids 2>/dev/null | awk 'NR > 1 && $2 ~ /^[0-9]+$/ {print $2}' | sort -u)"
  test "$(echo "${jobs}" | grep -c .)" = 1 || return 0
  end="$(scontrol show job "${jobs}" 2>/dev/null | grep -o 'EndTime=[^ ]*' | cut -d= -f2)"
  end="$(date -d "${end}" +%s 2>/dev/null)" || return 0
  echo "allocation from scontrol job ${jobs} EndTime" >&2
  echo $((end - $(date +%s)))
}

# Overhead law 17: a CoreSight PMU device without a driver drops a Grace collector, and the harness
# refuses the node only after the debug RPM is gone, so the visit checks it before anything runs.
unbound_cs_pmus() {
  local d all=0 bad=()
  for d in "${HPCS_PLATFORM_DEVICES:-/sys/bus/platform/devices}"/arm-cs-arch-pmu.*; do
    test -e "${d}" || continue
    all=$((all + 1))
    test -e "${d}/driver" || bad+=("${d##*/}")
  done
  test "${#bad[@]}" = 0 && return 0
  echo "STOP: ${#bad[@]} of ${all} CoreSight PMU devices have no driver (${bad[*]});" \
    "check dmesg | grep arm-cs"
  return 1
}

alloc_seconds() {
  echo "$1" | awk -F'[-:]' '{split("1 60 3600 86400", m, " ")
    for (i = NF; i >= 1 && NF - i < 4; i--) s += $i * m[NF - i + 1]} END {print s + 0}'
}

# HPCS_COMMIT set and HEAD not at it: reset the packaged conf and spec (as campaign_verify_node.sh
# does), fetch, check out the pin detached, and exec the pinned copy of this script
# (HPCS_JOINT_CHILD stays set, so it does not relaunch). Returns 0 when HEAD already matches, 1
# when it cannot be made to match.
pin_checkout() {
  local mon="$1" head
  shift
  head="$(git -C "${mon}" rev-parse HEAD 2>/dev/null)"
  case "${head}" in "${HPCS_COMMIT}"*) return 0 ;; esac
  git -C "${mon}" checkout -- src/hpcperfstats.conf hpcperfstats.spec \
    && git -C "${mon}" fetch -q origin \
    && git -C "${mon}" checkout -q --detach "${HPCS_COMMIT}" \
    && head="$(git -C "${mon}" rev-parse HEAD 2>/dev/null)"
  case "${head}" in
    "${HPCS_COMMIT}"*) echo "== checked out pin ${head}" ;;
    *)
      echo "STOP: cannot check out HPCS_COMMIT ${HPCS_COMMIT}"
      return 1
      ;;
  esac
  exec bash "${mon}/measurement/bin/${0##*/}" "$@"
}

main() {
  local cluster="${1:-}" prof need full
  case "${cluster}" in
    stampede3 | ls6 | vista) prof="${cluster}" ;;
    horizon) prof=gb200 ;;
    *)
      echo "usage: $0 stampede3|ls6|vista|horizon" >&2
      return 2
      ;;
  esac
  local mon n log left secs crc
  mon="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  n="$(hostname -s)"
  log="${HPCS_LOG_DIR:-${mon}/../test_runs/joint/${n}}"
  mkdir -p "${log}" "${HOME}/hps_campaign"
  if test -z "${HPCS_JOINT_CHILD:-}"; then
    HPCS_JOINT_CHILD=1 setsid nohup bash "${mon}/measurement/bin/${0##*/}" "${cluster}" \
      </dev/null >"${log}/joint.log" 2>&1 &
    echo "== detached; follow with: tail -f ${log}/joint.log"
    return 0
  fi
  test -z "${HPCS_COMMIT:-}" || pin_checkout "${mon}" "${cluster}" || return 1
  # need: the gate in hours; run: campaign_node_run.sh's MIN_HOURS for this arch.
  case "$(uname -m)" in
    x86_64) need=21 run=16 full=full ;;
    *) need=23 run=19 full="" ;;
  esac
  left="${HPCS_ALLOC_LEFT:-$(squeue -h -w "${n}" -o %L | head -n 1)}"
  test -n "${left}" || {
    left="$(scontrol_left)"
    test -z "${left}" || export HPCS_ALLOC_LEFT="${left}"
  }
  secs="$(alloc_seconds "${left}")"
  echo "== joint ${n} cluster=${cluster} profile=${prof} full=${full:-no}" \
    "left=${left:-unknown} $(date -u +%FT%TZ)"
  test "${secs}" -ge $((need * 3600)) || {
    echo "STOP: need >= ${need} h left for correctness, the overhead run and the post-run" \
      "(set HPCS_ALLOC_LEFT when Slurm cannot tell)"
    return 1
  }
  unbound_cs_pmus || return 1
  test -n "${HPCS_GOVERNORS:-}" || test -e "${HPCS_CPUFREQ:-${CPUFREQ}}" || {
    echo "NOTE: no cpufreq interface; HPCS_GOVERNORS=none (overhead law 12)"
    export HPCS_GOVERNORS=none
  }

  # The node runner's own gates first, before its lock is taken here: --check takes it too.
  export HPCS_CAMPAIGN=v31fit HPCS_RELEASE="${HPCS_RELEASE:-2.v31fit}"
  "${mon}/measurement/bin/campaign_node_run.sh" --check "${cluster}" </dev/null \
    >"${log}/check.log" 2>&1
  crc=$?
  grep -E '^(STOP|CHECK OK)' "${log}/check.log" | cut -c1-120
  test "$(tail -n 1 "${log}/check.log")" = "CHECK OK" || crc="${crc}, no CHECK OK"
  test "${crc}" = 0 || {
    echo "STOP: campaign_node_run.sh --check failed (rc=${crc}, ${log}/check.log)"
    return 1
  }
  exec 9>"${HOME}/hps_campaign/campaign.lock"
  flock -n 9 || {
    echo "STOP: another campaign script is running on this node (campaign.lock)"
    return 1
  }

  HPCS_ERASE_DEADLINE=$(($(date +%s) + secs - run * 3600 - 1800)) \
    CPU_COUNTER_MODE="${full}" "${mon}/scripts/campaign_verify_node.sh" "${prof}" 9>&- \
    </dev/null >"${log}/correctness.log" 2>&1
  echo "== correctness rc=$? log=${log}/correctness.log"
  grep -E '^(== |json=|PASS|FAIL|NOT_RUN|STOP)' "${log}/correctness.log" | cut -c1-120
  if ! grep -q '^== erasing debug RPM' "${log}/correctness.log" \
    || rpm -q hpcperfstatsd >/dev/null 2>&1; then
    echo "STOP: the debug RPM was not erased; overhead run not launched"
    return 1
  fi

  # The overhead gate reads the allocation again; a value given by hand is now stale.
  test -n "${HPCS_ALLOC_LEFT:-}" && export HPCS_ALLOC_LEFT=$((secs - SECONDS))
  echo "== overhead run $(date -u +%FT%TZ)"
  exec 9>&-
  exec "${mon}/measurement/bin/campaign_node_run.sh" "${cluster}"
}

main "$@"; exit $?
