#!/usr/bin/env bash
# After a joint-campaign overhead run: counter rotation check, then one archive of the visit.
#
#   measurement/bin/campaign_post_node.sh [--verify-only]  (root, any cwd, after the run ended)
#
# --verify-only (run by campaign_joint_node.sh --verify-only after the verify, with
# HPCS_VERIFY_FAIL naming why when the verify did not erase the debug RPM) packs the
# verification-only visit instead: no rotation check, no daemon stop / start, no journal check and
# no spool step (campaign_verify_node.sh ran the spool step against the debug daemon before the
# erase). It judges what campaign_verify_node.sh recorded in /tmp/hps-cc-<host>/ (correctness.rc:
# 0 when every correctness step passed, with the passes' minutes from passes; spool_drain.rc: the
# spool step's exit, 77 NOT_RUN, or skipped; a missing file is NOT_RUN); HPCS_VERIFY_FAIL (the
# debug RPM was not erased, or the release step failed) makes it FAIL, and HPCS_VISIT_END (the
# release step's "release installed: <NVRA> active" off Stampede3) closes its parenthesis. When
# spool_drain.txt holds the site trailer check block (a daemon with the spool report), it prints
# the block and the verdict adds "site trailer check pending on the site host" as information
# only (the full post-run prints the block after the spool step the same way). The
# verdict goes to the verdict file of a new measurement/results/<campaign>_verify_<host>_<UTC>/;
# it packs /tmp/<campaign>_<host>_verify.tar.zst with that run directory,
# test_runs/joint/<host>/, this visit's release build logs (<host>_31_*.log newer than the
# correctness start), this visit's correctness reports and /tmp/hps-cc-<host>/ (spool_drain.txt,
# the recorded files and the verify's node-check logs), and prints the verdict after the scp line
# as the last line (== verify-only verdict: PASS|NOT_RUN|FAIL (...)); the exit is 1 on FAIL (a
# NOT_RUN or skipped step is not a failure), else 0.
#
# Refuses while the harness runs. Prints the package history (a foreign install during the run
# invalidates legs), stops the daemon if it is active, runs measurement/bin/counter_rotation_check.sh
# (with --daemon-rows when the script offers it), starts the daemon again only if it was
# active, saves the daemon's cpu_counter_mode, general-counter and PMU contention (WARN on
# entering, INFO on leaving) journal lines from the check window to
# /tmp/hps-cc-<host>/pmu_mode_journal.txt, runs scripts/lib/journal_check.py --all-runs over the
# release journal of the overhead run (from the epoch in the run directory's window_start, which
# the harness writes after its RPM install and conf write, to the rotation check;
# every leg's Config line and begin verdicts against ~/hps_campaign/measure.conf and the class's
# rotation table, HPCS_CLASS naming the class when the host is in no class row; forbidden lines;
# no hourly opa_mad_fail_delta above 0; /tmp/hps-cc-<host>/release_journal.txt and
# journal_check.txt; JOURNAL_CHECK=0 skips it), runs measurement/bin/spool_drain_check.sh
# (spool-first: the daemon behind a closed broker port spills to the disk spool and drains it
# oldest first once the conf is back; output in /tmp/hps-cc-<host>/spool_drain.txt;
# SPOOL_CHECK=0 skips it), then packs into /tmp/<campaign>_<host>.tar.zst (mode 644, nothing
# removed):
#   the newest measurement/results/<campaign>_<host>_*/ run directory and
#   counter_rotation_<host>_*.txt, test_runs/joint/<host>/, the overhead launch and release build
#   logs (test_runs/overhead/<campaign>_<host>.log, <host>_31_*.log), every test_runs/monitor
#   report for this host written after this visit's correctness start (auto in monitor/, full in
#   monitor/cpu_counter_mode_full/), and the node-local verify logs in /tmp/hps-cc-<host>/.
# Copy it as your own user, never as root: the scp line names HPCS_SCP_DEST (host:dir) as the
# target when set, else <WORKSPACE_ROOT>/paper_data/campaign_<campaign> on the dev host.
# Neither mode removes our package, a conf or the spool (user decision 2026-12-22,
# .claude/rules/monitor/monitor-operator-node-testing.md). After the scp line the full post-run
# reads the cluster from ~/hps_campaign/cluster (campaign_node_run.sh writes it): on Stampede3 it
# prints HANDBACK_POINTER (measurement/lib/visit_end.sh) and exits 0; elsewhere keep_release puts
# the release RPM the harness ran back on its packaged (site) conf (the harness leaves its campaign
# conf installed) with the unit enabled and running, and its status is the exit; without the
# record it prints the pointer and a STOP line and exits 1. Every exit after the harness check
# (an EXIT trap, so STOP lines, INT and TERM too) drops the broker key copies in ~/hps_campaign
# (drop_campaign_keys), after the journal check has read measure.conf.
# HPCS_CAMPAIGN (default v315) names the run directory and the archive; HPCS_TMP overrides /tmp
# for the tests.

# Newest entry of type $1 (d or f) named $2 directly under ${res}, by mtime.
newest() {
  find "${res}" -mindepth 1 -maxdepth 1 -type "$1" -name "$2" -printf '%T@ %p\n' 2>/dev/null \
    | sort -n | tail -n 1 | cut -d' ' -f2-
}

# step_verdict NAME RC NOT_RUN_RC: "NAME PASS rc=0", "NAME NOT_RUN rc=RC", "NAME skipped",
# "NAME NOT_RUN (no rc)" for an empty RC, or "NAME FAIL rc=RC".
step_verdict() {
  case "$2" in
    skipped) echo "$1 skipped" ;;
    0) echo "$1 PASS rc=0" ;;
    "") echo "$1 NOT_RUN (no rc)" ;;
    "$3") echo "$1 NOT_RUN rc=$2" ;;
    *) echo "$1 FAIL rc=$2" ;;
  esac
}

# site_check FILE: the site trailer check block spool_drain_check.sh wrote to FILE (nothing
# without one). Information only: the check runs on the site host after the visit.
site_check() {
  awk '/^== site trailer check/ {p = 1} p {print} /^== end site trailer check/ {p = 0}' \
    "$1" 2>/dev/null
}

# release_journal_check MON SINCE UNTIL DIR: journal_check.py --all-runs over the release journal
# from epoch SINCE to epoch UNTIL against the harness conf; writes DIR/release_journal.txt and
# DIR/journal_check.txt, returns its exit (2 NOT_RUN without the conf or SINCE).
release_journal_check() {
  local mon="$1" since="$2" until="$3" dir="$4" py out="$4/journal_check.txt"
  local conf="${HOME}/hps_campaign/measure.conf"
  local -a cls=()
  if test -z "${since}" || ! test -f "${conf}"; then
    echo "journal_check: NOT_RUN: no ${conf} or no window start" >"${out}"
    return 2
  fi
  py="${HOME}/hps_campaign/py/python3"
  test -x "${py}" || py=python3
  test -z "${HPCS_CLASS:-}" || cls=(--class "${HPCS_CLASS}")
  journalctl -u hpcperfstats --since "@${since}" --until "@${until}" --no-pager \
    >"${dir}/release_journal.txt" 2>&1
  "${py}" "${mon}/scripts/lib/journal_check.py" --all-runs --journal "${dir}/release_journal.txt" \
    --conf "${conf}" ${cls[@]+"${cls[@]}"} >"${out}" 2>&1
}

# rotation_check MON N TMPD: counter_rotation_check.sh (--daemon-rows when offered) with the
# daemon stopped, then the mode / contention journal lines of the check window into
# TMPD/hps-cc-N/pmu_mode_journal.txt. Sets the caller's t0 to the check's start epoch.
rotation_check() {
  local chk="$1/measurement/bin/counter_rotation_check.sh" jl="$3/hps-cc-$2/pmu_mode_journal.txt"
  local w crc
  local -a rows=()
  grep -q -- '--daemon-rows' "${chk}" && rows=(--daemon-rows)
  w="$(systemctl is-active hpcperfstats)"
  test "${w}" = active && systemctl stop hpcperfstats
  t0="$(date +%s)"
  "${chk}" "${rows[@]}"
  crc=$?
  test "${w}" = active && systemctl start hpcperfstats
  echo "== rotation check rc=${crc} ${rows[*]}"
  journalctl -u hpcperfstats --since "@${t0}" --no-pager 2>&1 \
    | grep -E 'cpu_counter_mode=|general counters per CPU|PMU counters (shared|free again)' \
    | tail -n 40 >"${jl}"
  echo "== counter-mode journal lines: $(grep -c . "${jl}") (${jl})"
}

main() {
  local mon top n tmpd res run rot start out camp t0 sd rc cc cl verify=0 kind="" verdict site
  local -a files=() logs=()
  if test "${1:-}" = --verify-only; then
    verify=1 kind=verify_
  fi
  mon="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  top="$(cd "${mon}/.." && pwd)"
  n="$(hostname -s)"
  tmpd="${HPCS_TMP:-/tmp}"
  res="${mon}/measurement/results"
  camp="${HPCS_CAMPAIGN:-v315}"
  out="${tmpd}/${camp}_${n}${kind:+_verify}.tar.zst"
  if pgrep -f '[o]verhead_profile.py' >/dev/null; then
    echo "STOP: the overhead harness is still running; run this after it ends"
    return 1
  fi
  # shellcheck source=../lib/visit_end.sh
  . "${mon}/measurement/lib/visit_end.sh"
  trap drop_campaign_keys EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  if test "${verify}" = 1; then
    run="${res}/${camp}_verify_${n}_$(date -u +%Y%m%dT%H%M%SZ)"
    mkdir -p "${run}"
  else
    run="$(newest d "${camp}_${n}_*")"
  fi
  test -n "${run}" || {
    echo "STOP: no run directory for ${n} under ${res}"
    return 1
  }
  echo "== ${n} run=${run##*/} $(date -u +%FT%TZ)"
  echo "== package history (a foreign install during the run invalidates legs)"
  rpm -qa --last 2>/dev/null | grep -i hpcperf | head -n 3

  mkdir -p "${tmpd}/hps-cc-${n}"
  if test "${verify}" = 1; then
    cc="${tmpd}/hps-cc-${n}"
    verdict="$(step_verdict correctness "$(cat "${cc}/correctness.rc" 2>/dev/null)" -)"
    test -s "${cc}/passes" && verdict="${verdict} ($(cat "${cc}/passes"))"
    verdict="${verdict}, $(step_verdict "spool drain" \
      "$(cat "${cc}/spool_drain.rc" 2>/dev/null)" 77)"
    if test -n "${HPCS_VERIFY_FAIL:-}"; then
      verdict="FAIL (${HPCS_VERIFY_FAIL}; ${verdict})"
    else
      case "${verdict}" in
        *FAIL*) verdict="FAIL (${verdict})" ;;
        *NOT_RUN* | *skipped*) verdict="NOT_RUN (${verdict})" ;;
        *) verdict="PASS (${verdict})" ;;
      esac
    fi
    test -z "${HPCS_VISIT_END:-}" || verdict="${verdict%)}, ${HPCS_VISIT_END})"
    site="$(site_check "${cc}/spool_drain.txt")"
    if test -n "${site}"; then
      echo "${site}"
      verdict="${verdict%)}, site trailer check pending on the site host)"
    fi
    echo "${verdict}" >"${run}/verdict"
  else
    rotation_check "${mon}" "${n}" "${tmpd}"
    sd="${tmpd}/hps-cc-${n}/spool_drain.txt"
    if test "${JOURNAL_CHECK:-1}" = 0; then
      echo "== journal check skipped (JOURNAL_CHECK=0)"
    else
      release_journal_check "${mon}" "$(cat "${run}/window_start" 2>/dev/null)" "${t0}" \
        "${tmpd}/hps-cc-${n}"
      rc=$?
      echo "== journal check rc=${rc}" \
        "$(tail -n 1 "${tmpd}/hps-cc-${n}/journal_check.txt" | cut -c1-150)"
    fi
    if test "${SPOOL_CHECK:-1}" = 0; then
      echo "== spool drain skipped (SPOOL_CHECK=0)"
    else
      "${mon}/measurement/bin/spool_drain_check.sh" </dev/null >"${sd}" 2>&1
      rc=$?
      echo "== spool drain rc=${rc} $(tail -n 1 "${sd}" | cut -c1-150)"
      site_check "${sd}"
    fi
  fi

  files=("${run#"${top}"/}")
  start="${tmpd}/hps-cc-${n}/start"
  if test "${verify}" = 0; then
    rot="$(newest f "counter_rotation_${n}_*.txt")"
    test -n "${rot}" && files+=("${rot#"${top}"/}")
    while IFS= read -r f; do files+=("${f}"); done < <(cd "${top}" && find test_runs/overhead \
      -maxdepth 1 -type f \( -name "${n}_31_*.log" -o -name "${camp}_${n}.log" \) 2>/dev/null \
      | sort)
  elif test -e "${start}"; then
    while IFS= read -r f; do files+=("${f}"); done < <(cd "${top}" && find test_runs/overhead \
      -maxdepth 1 -type f -name "${n}_31_*.log" -newer "${start}" 2>/dev/null | sort)
  fi
  test -d "${top}/test_runs/joint/${n}" && files+=("test_runs/joint/${n}")
  if test -e "${start}"; then
    while IFS= read -r f; do files+=("${f}"); done < <(cd "${top}" \
      && find test_runs/monitor -maxdepth 2 -type f -name "*${n}*" -newer "${start}" | sort)
  else
    echo "NOTE: no ${start}; correctness reports not packed"
  fi
  test -d "${tmpd}/hps-cc-${n}" && logs=(-C "${tmpd}" "hps-cc-${n}")
  printf '  %s\n' "${files[@]}" "${logs[@]:2}"
  tar -I 'zstd -q -T0' -cf "${out}" -C "${top}" "${files[@]}" \
    "${logs[@]}" || {
    echo "STOP: tar failed; ${out} is incomplete"
    return 1
  }
  chmod 644 "${out}"
  echo "== archive ${out} $(du -h "${out}" | cut -f1)"
  echo "As your own user: scp ${out}" \
    "${HPCS_SCP_DEST:-<DEV_HOST>:<WORKSPACE_ROOT>/paper_data/campaign_${camp}}/"
  if test "${verify}" = 1; then
    echo "== verify-only verdict: ${verdict}"
    test "${verdict%% *}" != FAIL
    return
  fi
  cl="$(cat "${HOME}/hps_campaign/cluster" 2>/dev/null)"
  case "${cl}" in
    stampede3) echo "${HANDBACK_POINTER}" ;;
    "")
      echo "${HANDBACK_POINTER}"
      echo "STOP: no cluster in ${HOME}/hps_campaign/cluster (campaign_node_run.sh writes it);" \
        "the release RPM stays as the harness left it"
      return 1
      ;;
    *) keep_release "${mon}" ;;
  esac
}

main "$@"
exit $?
