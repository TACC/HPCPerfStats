#!/usr/bin/env bash
# One joint-campaign visit: correctness (DEBUG RPM), then the overhead run (release RPM).
#
#   measurement/bin/campaign_joint_node.sh stampede3|ls6|vista|horizon     (root, any cwd)
#
# Runs scripts/campaign_verify_node.sh for the cluster (horizon -> gb200; on x86_64 with
# CPU_COUNTER_MODE=full for the second, full-mode verify pass). Only when that run erased the
# debug RPM does it exec measurement/bin/campaign_node_run.sh, which builds the release RPM and
# launches the detached overhead run. The allocation must cover both phases, so the gate is two
# hours above campaign_node_run.sh's own, and the verify erases the debug RPM only while that
# gate still holds (HPCS_ERASE_DEADLINE). The first launch relaunches itself under setsid nohup
# with its output in <log>/joint.log and prints the tail -f line, so a dropped session cannot
# kill the visit. The child holds ~/hps_campaign/campaign.lock (the lock campaign_node_run.sh
# takes) until it execs the overhead run. Before anything is built it runs
# campaign_node_run.sh --check (last line CHECK OK) and stops otherwise. HPCS_RELEASE (default
# 2.v31fit) sets the Release of both RPMs; HPCS_COMMIT passes through to the verify's pin.
# Everything runs inside main, which bash has parsed before the verify's `git pull` can rewrite
# this file.
# HPCS_ALLOC_LEFT (squeue %L form) when squeue on the node does not list the job; HPCS_LOG_DIR
# overrides the log directory for the tests.

alloc_seconds() {
  echo "$1" | awk -F'[-:]' '{split("1 60 3600 86400", m, " ")
    for (i = NF; i >= 1 && NF - i < 4; i--) s += $i * m[NF - i + 1]} END {print s + 0}'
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
  case "$(uname -m)" in
    x86_64) need=18 full=full ;;
    *) need=21 full="" ;;
  esac
  left="${HPCS_ALLOC_LEFT:-$(squeue -h -w "${n}" -o %L | head -n 1)}"
  secs="$(alloc_seconds "${left}")"
  echo "== joint ${n} cluster=${cluster} profile=${prof} full=${full:-no}" \
    "left=${left:-unknown} $(date -u +%FT%TZ)"
  test "${secs}" -ge $((need * 3600)) || {
    echo "STOP: need >= ${need} h left for correctness and the overhead run"
    return 1
  }

  HPCS_ERASE_DEADLINE=$(($(date +%s) + secs - (need - 2) * 3600)) \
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

main "$@"
exit $?
