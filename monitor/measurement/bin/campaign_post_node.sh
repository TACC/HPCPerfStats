#!/usr/bin/env bash
# After a joint-campaign overhead run: counter rotation check, then one archive of the visit.
#
#   measurement/bin/campaign_post_node.sh        (root, any cwd, after the overhead run ended)
#
# Refuses while the harness runs. Prints the package history (a foreign install during the run
# invalidates legs), stops the daemon if it is active, runs measurement/bin/counter_rotation_check.sh
# (with --daemon-rows when the script offers it), starts the daemon again only if it was
# active, saves the daemon's cpu_counter_mode, general-counter and PMU contention (WARN on
# entering, INFO on leaving) journal lines from the check window to
# /tmp/hps-cc-<host>/pmu_mode_journal.txt, then packs into
# /tmp/<campaign>_<host>.tar.zst (mode 644, nothing removed):
#   the newest measurement/results/<campaign>_<host>_*/ run directory and
#   counter_rotation_<host>_*.txt, test_runs/joint/<host>/, the overhead launch and release build
#   logs (test_runs/overhead/<campaign>_<host>.log, <host>_31_*.log), every test_runs/monitor
#   report for this host written after this visit's correctness start (auto in monitor/, full in
#   monitor/cpu_counter_mode_full/), and the node-local verify logs in /tmp/hps-cc-<host>/.
# Copy it as your own user, never as root: the last line prints the scp command, with HPCS_SCP_DEST
# (host:dir) as the target when set.
# HPCS_CAMPAIGN (default v31fit) names the run directory and the archive; HPCS_TMP overrides /tmp
# for the tests.

# Newest entry of type $1 (d or f) named $2 directly under ${res}, by mtime.
newest() {
  find "${res}" -mindepth 1 -maxdepth 1 -type "$1" -name "$2" -printf '%T@ %p\n' 2>/dev/null \
    | sort -n | tail -n 1 | cut -d' ' -f2-
}

main() {
  local mon top n tmpd res chk run rot start out w crc camp t0 jl
  local -a rows=() files=() logs=()
  mon="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  top="$(cd "${mon}/.." && pwd)"
  n="$(hostname -s)"
  tmpd="${HPCS_TMP:-/tmp}"
  res="${mon}/measurement/results"
  chk="${mon}/measurement/bin/counter_rotation_check.sh"
  camp="${HPCS_CAMPAIGN:-v31fit}"
  out="${tmpd}/${camp}_${n}.tar.zst"
  if pgrep -f '[o]verhead_profile.py' >/dev/null; then
    echo "STOP: the overhead harness is still running; run this after it ends"
    return 1
  fi
  run="$(newest d "${camp}_${n}_*")"
  test -n "${run}" || {
    echo "STOP: no run directory for ${n} under ${res}"
    return 1
  }
  echo "== ${n} run=${run##*/} $(date -u +%FT%TZ)"
  echo "== package history (a foreign install during the run invalidates legs)"
  rpm -qa --last 2>/dev/null | grep -i hpcperf | head -n 3

  grep -q -- '--daemon-rows' "${chk}" && rows=(--daemon-rows)
  w="$(systemctl is-active hpcperfstats)"
  test "${w}" = active && systemctl stop hpcperfstats
  t0="$(date +%s)"
  "${chk}" "${rows[@]}"
  crc=$?
  test "${w}" = active && systemctl start hpcperfstats
  echo "== rotation check rc=${crc} ${rows[*]}"
  mkdir -p "${tmpd}/hps-cc-${n}"
  jl="${tmpd}/hps-cc-${n}/pmu_mode_journal.txt"
  journalctl -u hpcperfstats --since "@${t0}" --no-pager 2>&1 \
    | grep -E 'cpu_counter_mode=|general counters per CPU|PMU counters (shared|free again)' \
    | tail -n 40 >"${jl}"
  echo "== counter-mode journal lines: $(grep -c . "${jl}") (${jl})"
  rot="$(newest f "counter_rotation_${n}_*.txt")"

  files=("${run#"${top}"/}")
  test -n "${rot}" && files+=("${rot#"${top}"/}")
  test -d "${top}/test_runs/joint/${n}" && files+=("test_runs/joint/${n}")
  while IFS= read -r f; do files+=("${f}"); done < <(cd "${top}" && find test_runs/overhead \
    -maxdepth 1 -type f \( -name "${camp}_${n}.log" -o -name "${n}_31_*.log" \) 2>/dev/null | sort)
  start="${tmpd}/hps-cc-${n}/start"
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
  echo "As your own user: scp ${out} ${HPCS_SCP_DEST:-<DEV_HOST>:<PAPER_DATA_DIR>}/"
}

main "$@"
exit $?
