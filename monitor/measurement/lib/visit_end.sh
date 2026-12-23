# shellcheck shell=bash
# How a campaign visit ends (.claude/rules/monitor/monitor-operator-node-testing.md, user
# decision 2026-12-22): no script removes our package, a conf or the spool. On LS6, Vista and
# Horizon the node keeps hpcperfstats on the release RPM the visit built (keep_release); a
# Stampede3 node is handed back by hand, and the visit's last line points there.

# shellcheck disable=SC2034 # read by the scripts that source this file
HANDBACK_POINTER="== Stampede3: hand the node back by hand (measurement/RUNBOOK.md, Hand a Stampede3 node back)"

# drop_campaign_keys: deletes the broker key copies a visit keeps under ~/hps_campaign
# (broker.conf from the full visit's --check, measure.conf the overhead harness ran on); the
# one thing a visit end deletes (user decision 2026-12-22), never the package, a conf under
# /etc or the spool.
drop_campaign_keys() {
  rm -f -- "${HOME}/hps_campaign/broker.conf" "${HOME}/hps_campaign/measure.conf"
}

# release_fail WHY: the release step's last line, "== release FAIL: WHY; <rpm -q hpcperfstatsd>",
# so the line says whether the node still has a package of ours.
release_fail() {
  echo "== release FAIL: $1; $(rpm -q hpcperfstatsd 2>&1 | head -n 1)"
}

# keep_release MONITOR: installs the release RPM under MONITOR/rpmbuild/RPMS with its packaged conf
# (rpm_debug_shm_verify.sh install_main_daemon_rpm with PACKAGED_CONF=1: the conf the RPM was built
# with, site overlay included, replaces HPCPERFSTATS_CONF, default
# /etc/hpcperfstats/hpcperfstats.conf, whose directory it creates first), enables and restarts
# hpcperfstats, then waits up to HPCS_RELEASE_WAIT seconds (default 120) for an active unit whose
# journal since the install has the daemon's startup Config line (checked, never printed: it
# names the broker). Last line: "== release installed: <NVRA> active" and status 0, or a
# release_fail line and status 1. A failure removes nothing.
keep_release() {
  local mon="$1" rpm t0 wait="${HPCS_RELEASE_WAIT:-120}"
  rpm="$(compgen -G "${mon}/rpmbuild/RPMS/*/hpcperfstatsd-[0-9]*.rpm" | head -n 1)"
  test -n "${rpm}" || {
    release_fail "no release RPM in ${mon}/rpmbuild/RPMS"
    return 1
  }
  t0="$(date +%s)"
  # Sourced in a subshell for install_main_daemon_rpm only (its set -euo pipefail and globals
  # stay there); not followed, since its variables would shadow this function's.
  # shellcheck source=/dev/null
  (cd "${mon}" && . scripts/rpm_debug_shm_verify.sh \
    && PACKAGED_CONF=1 install_main_daemon_rpm "${mon}/rpmbuild") || {
    release_fail "rpm -Uvh ${rpm##*/} with its packaged conf failed"
    return 1
  }
  systemctl enable hpcperfstats
  systemctl restart hpcperfstats
  until test "$(systemctl is-active hpcperfstats)" = active \
    && journalctl -u hpcperfstats --since "@${t0}" -o cat --no-pager 2>/dev/null \
    | grep -q 'Config: '; do
    test "$(date +%s)" -lt $((t0 + wait)) || {
      release_fail "unit not active with a Config line within ${wait} s"
      return 1
    }
    sleep 2
  done
  echo "== release installed: $(rpm -q hpcperfstatsd) active"
}
