#!/usr/bin/env bash
# One joint-campaign visit: correctness (DEBUG RPM), then the overhead run (release RPM).
#
#   measurement/bin/campaign_joint_node.sh [--verify-only] stampede3|ls6|vista|horizon  (root)
#
# --verify-only replaces the overhead run: the verify runs with HPCS_VERIFY_ONLY=1 (spool drain
# step on the debug daemon before its erase deadline check). On LS6, Vista and Horizon, after the
# verify, pass or fail (a failed verify keeps the debug RPM and the release RPM replaces it),
# campaign_node_run.sh --verify-only builds the release RPM and keeps it installed with its
# packaged (site) conf, unit enabled and running (log <log>/release.log; its last line goes to
# the post-run as HPCS_VISIT_END, or is added to HPCS_VERIFY_FAIL when it failed). A Stampede3
# node gets no release RPM. Then campaign_post_node.sh --verify-only packs the visit
# (HPCS_VERIFY_FAIL names why when the debug RPM was not erased: correctness failed or the erase
# deadline passed). The gate is 3.75 h on Stampede3: 3.5 h for correctness (worst two-pass
# estimate 170 min: v31fit pass times plus the node-check windows those visits did not run) and
# the spool step (32 min bound at the packaged conf), plus 15 min for the pack, which the erase
# deadline keeps free. Elsewhere it is 4.5 h: the erase deadline also keeps 45 min free for the
# release build (7-14 min on the v31fit nodes, 30 min budgeted) and its install with the wait for
# the unit's Config line. The last line is == verify-only visit: <the post-run's verdict>
# (FAIL (exit N, no post-run verdict) without one), the exit the post-run's.
#
# No step removes our package, a conf or the spool (user decision 2026-12-22,
# .claude/rules/monitor/monitor-operator-node-testing.md): on Stampede3 a kept debug RPM stays, and
# every path after the verify that does not hand over to the overhead run ends with
# HANDBACK_POINTER (measurement/lib/visit_end.sh), the RUNBOOK section the operator follows by
# hand. From the verify on, every exit that does not hand over to a launched overhead run (an
# EXIT trap, so INT and TERM too) drops the broker key copies in ~/hps_campaign
# (drop_campaign_keys); campaign_post_node.sh drops them after a launched run. The verify runs
# with PACKAGED_CONF=1, which puts the debug RPM's own conf (debug cadence, packaged
# cpu_counter_mode) in place of the node's before the install, where %config(noreplace) would
# keep the node's.
#
# Runs scripts/campaign_verify_node.sh for the cluster (horizon -> gb200) with CPU_COUNTER_MODE
# set to the arch's other mode for the second verify pass (full on x86_64, reduced on aarch64).
# Only when that run erased the debug RPM does it exec measurement/bin/campaign_node_run.sh,
# which builds the release RPM and launches the detached overhead run. The allocation must cover
# correctness, the overhead run and the post-run, so the gate (22 h x86_64, 25 h aarch64) is five
# hours (two verify passes, with the long counter-accuracy windows) above campaign_node_run.sh's
# MIN_HOURS, which already holds the post-run reserve (RESERVE_S there); the verify erases the debug RPM
# only while MIN_HOURS plus 30 min still remain (HPCS_ERASE_DEADLINE; HPCS_NEXT_STEP names the
# overhead run, or the verify-only steps after the erase, in its "allocation too short" line). The
# first launch relaunches itself under setsid nohup with its output in <log>/joint.log and prints
# the tail -f line, so a dropped session cannot kill the visit. The child holds
# ~/hps_campaign/campaign.lock (the lock campaign_node_run.sh takes) from after --check through
# the verify; the node runner takes it again. Before anything is built it runs
# campaign_node_run.sh --check (last line CHECK OK) and stops otherwise. HPCS_RELEASE (default
# 5.v315) sets the Release of the debug RPM and, in the full visit, of the release RPM. With
# HPCS_COMMIT set, the child first checks it out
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
  local cluster prof need run other visit=full step="overhead run" vo="" rc end
  local what="the overhead run and the post-run"
  local -a flag=()
  if test "${1:-}" = --verify-only; then
    flag=(--verify-only) visit=verify step="release install and pack" vo=1
    what="the spool step, the release build and install and the pack"
    shift
  fi
  cluster="${1:-}"
  case "${cluster}" in
    stampede3 | ls6 | vista) prof="${cluster}" ;;
    horizon) prof=gb200 ;;
    *)
      echo "usage: $0 [--verify-only] stampede3|ls6|vista|horizon" >&2
      return 2
      ;;
  esac
  test -z "${vo}" || test "${cluster}" != stampede3 || {
    step=pack
    what="the spool step and the pack"
  }
  local mon n log left secs crc why
  mon="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  n="$(hostname -s)"
  log="${HPCS_LOG_DIR:-${mon}/../test_runs/joint/${n}}"
  mkdir -p "${log}" "${HOME}/hps_campaign"
  if test -z "${HPCS_JOINT_CHILD:-}"; then
    HPCS_JOINT_CHILD=1 setsid nohup bash "${mon}/measurement/bin/${0##*/}" "${flag[@]}" \
      "${cluster}" </dev/null >"${log}/joint.log" 2>&1 &
    echo "== detached; follow with: tail -f ${log}/joint.log"
    return 0
  fi
  test -z "${HPCS_COMMIT:-}" || pin_checkout "${mon}" "${flag[@]}" "${cluster}" || return 1
  # run: MIN_HOURS of campaign_node_run.sh for this arch and visit; corr: minutes of correctness
  # above it; slack: seconds the erase deadline leaves above run; need: the gate in minutes.
  local corr=300 slack=1800
  case "$(uname -m)" in
    x86_64) run=17 other=full ;;
    *) run=20 other=reduced ;;
  esac
  test "${visit}" = full || { run=0 slack=900 corr=225; }
  test "${visit}" = full || test "${cluster}" = stampede3 || { slack=3600 corr=270; }
  need=$((run * 60 + corr))
  left="${HPCS_ALLOC_LEFT:-$(squeue -h -w "${n}" -o %L | head -n 1)}"
  test -n "${left}" || {
    left="$(scontrol_left)"
    test -z "${left}" || export HPCS_ALLOC_LEFT="${left}"
  }
  secs="$(alloc_seconds "${left}")"
  echo "== joint ${n} cluster=${cluster} profile=${prof} other=${other} visit=${visit}" \
    "left=${left:-unknown} $(date -u +%FT%TZ)"
  test "${secs}" -ge $((need * 60)) || {
    echo "STOP: need >= $(awk -v m="${need}" 'BEGIN {print m / 60}') h left for correctness," \
      "${what} (set HPCS_ALLOC_LEFT when Slurm cannot tell)"
    return 1
  }
  unbound_cs_pmus || return 1
  test -n "${HPCS_GOVERNORS:-}" || test -e "${HPCS_CPUFREQ:-${CPUFREQ}}" || {
    echo "NOTE: no cpufreq interface; HPCS_GOVERNORS=none (overhead law 12)"
    export HPCS_GOVERNORS=none
  }

  # The node runner's own gates first, before its lock is taken here: --check takes it too.
  export HPCS_CAMPAIGN=v315 HPCS_RELEASE="${HPCS_RELEASE:-5.v315}"
  "${mon}/measurement/bin/campaign_node_run.sh" --check "${flag[@]}" "${cluster}" </dev/null \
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

  # shellcheck source=../lib/visit_end.sh
  . "${mon}/measurement/lib/visit_end.sh"
  trap drop_campaign_keys EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  HPCS_ERASE_DEADLINE=$(($(date +%s) + secs - run * 3600 - slack)) HPCS_NEXT_STEP="${step}" \
    HPCS_VERIFY_ONLY="${vo}" CPU_COUNTER_MODE="${other}" PACKAGED_CONF=1 \
    "${mon}/scripts/campaign_verify_node.sh" "${prof}" 9>&- </dev/null \
    >"${log}/correctness.log" 2>&1
  echo "== correctness rc=$? log=${log}/correctness.log"
  grep -E '^(== |json=|PASS|FAIL|NOT_RUN|STOP)' "${log}/correctness.log" | cut -c1-120
  why=""
  if ! grep -q '^== erasing debug RPM' "${log}/correctness.log" \
    || rpm -q hpcperfstatsd >/dev/null 2>&1; then
    why="correctness failed"
    grep -q '^STOP: allocation too short' "${log}/correctness.log" && why="erase deadline passed"
    test -n "${vo}" || {
      echo "STOP: the debug RPM was not erased; ${step} not started"
      test "${cluster}" != stampede3 || echo "${HANDBACK_POINTER}"
      return 1
    }
    echo "STOP: the debug RPM was not erased"
  fi
  exec 9>&-
  if test -n "${vo}"; then
    end=""
    if test "${cluster}" != stampede3; then
      "${mon}/measurement/bin/campaign_node_run.sh" --verify-only "${cluster}" </dev/null \
        >"${log}/release.log" 2>&1
      rc=$?
      grep -E '^(STOP|== release )' "${log}/release.log" | cut -c1-160
      end="$(sed -n 's/^== release //p' "${log}/release.log" | tail -n 1)"
      case "${rc} ${end}" in
        "0 installed: "*) end="release ${end}" ;;
        *" FAIL: "*) why="${why:+${why}; }release ${end}" end="" ;;
        *)
          why="${why:+${why}; }release step printed no result (exit ${rc}, release.log);"
          why="${why} $(rpm -q hpcperfstatsd 2>&1 | head -n 1)" end=""
          ;;
      esac
    fi
    HPCS_VERIFY_FAIL="${why}" HPCS_VISIT_END="${end}" \
      "${mon}/measurement/bin/campaign_post_node.sh" --verify-only </dev/null \
      | tee "${log}/post_verify.log"
    rc="${PIPESTATUS[0]}"
    why="$(sed -n 's/^== verify-only verdict: //p' "${log}/post_verify.log" | tail -n 1)"
    echo "== verify-only visit: ${why:-FAIL (exit ${rc}, no post-run verdict)}"
    test "${cluster}" != stampede3 || echo "${HANDBACK_POINTER}"
    return "${rc}"
  fi

  # The node runner's gate reads the allocation again; a value given by hand is now stale.
  test -n "${HPCS_ALLOC_LEFT:-}" && export HPCS_ALLOC_LEFT=$((secs - SECONDS))
  echo "== ${step} $(date -u +%FT%TZ)"
  "${mon}/measurement/bin/campaign_node_run.sh" "${cluster}"
  rc=$?
  if test "${rc}" = 0; then
    trap - EXIT
    return 0
  fi
  echo "STOP: the overhead run was not launched (campaign_node_run.sh rc=${rc})"
  test "${cluster}" != stampede3 || echo "${HANDBACK_POINTER}"
  return 1
}

main "$@"; exit $?
