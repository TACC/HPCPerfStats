# shellcheck shell=bash
# The last step of every campaign visit, pass or fail (.claude/rules/monitor/
# monitor-operator-node-testing.md): hpcperfstatsd and every conf of ours leave the node, so the
# sys admins' next fleet RPM install never meets a newer campaign Release.

# remove_monitor_package: stops the unit, erases hpcperfstatsd when it is installed, then removes
# HPCS_ETC_DIR (default /etc/hpcperfstats: the conf, *.rpmsave, *.rpmnew), HPCS_SYSCONFIG
# (default /etc/sysconfig/hpcperfstatsd) with its .rpmsave / .rpmnew, and the conf copies a visit
# keeps in ~/hps_campaign (broker keys, harness conf, and the pre-visit copies older checkouts
# wrote). Prints one last-step line: "== removed ..." and status 0, or a STOP line with the
# recovery command and status 1. A later call returns the first call's status and prints nothing.
remove_monitor_package() {
  test -z "${PACKAGE_REMOVED:-}" || return "${PACKAGE_REMOVED}"
  local etc="${HPCS_ETC_DIR:-/etc/hpcperfstats}" camp="${HOME}/hps_campaign" left=""
  local sc="${HPCS_SYSCONFIG:-/etc/sysconfig/hpcperfstatsd}"
  systemctl stop hpcperfstats 2>/dev/null
  rpm -q hpcperfstatsd >/dev/null 2>&1 && timeout 120 rpm -e hpcperfstatsd
  rm -rf -- "${etc}"
  rm -f -- "${sc}" "${sc}.rpmsave" "${sc}.rpmnew" "${camp}/broker.conf" "${camp}/measure.conf" \
    "${camp}/pre_visit.conf" "${camp}/pre_visit_unit" "${camp}/site_conf.saved"
  rpm -q hpcperfstatsd >/dev/null 2>&1 && left="hpcperfstatsd still installed"
  test -e "${etc}" && left="${left:+${left}, }${etc} still there"
  PACKAGE_REMOVED=0
  if test -n "${left}"; then
    PACKAGE_REMOVED=1
    echo "STOP: ${left}; as root: rpm -e hpcperfstatsd; rm -rf ${etc}"
  else
    echo "== removed hpcperfstatsd and ${etc} (rpm -q: not installed)"
  fi
  return "${PACKAGE_REMOVED}"
}
