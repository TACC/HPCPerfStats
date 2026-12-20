# shellcheck shell=bash
# The node's own monitor state from before a joint-campaign visit: the unit's enabled / active
# state (DIR/pre_visit_unit, "enable|disable restart|stop") and the site conf (DIR/pre_visit.conf,
# mode 600, never printed), recorded by campaign_joint_node.sh before the debug RPM install and
# put back after the release RPM's last use (campaign_node_run.sh --verify-only after its install,
# campaign_post_node.sh after the overhead run's post-run). DIR is ~/hps_campaign.

# pre_visit_record DIR CONF: records the unit state and copies CONF. A record a failed visit left
# (its debug RPM still installed) is kept for the rerun.
pre_visit_record() {
  local d="$1" conf="$2" en=disable run=stop note="no conf"
  if test -s "${d}/pre_visit_unit"; then
    echo "== pre-visit unit $(cat "${d}/pre_visit_unit") kept from the visit that installed" \
      "the debug RPM"
    return 0
  fi
  systemctl is-enabled -q hpcperfstats 2>/dev/null && en=enable
  systemctl is-active -q hpcperfstats 2>/dev/null && run=restart
  rm -f "${d}/pre_visit.conf"
  test -f "${conf}" && install -m 600 "${conf}" "${d}/pre_visit.conf" && note="conf saved"
  echo "${en} ${run}" >"${d}/pre_visit_unit"
  echo "== pre-visit unit ${en} ${run}, ${note}"
}

# pre_visit_read DIR: prints the recorded "enable|disable restart|stop"; status 1 without a
# valid record.
pre_visit_read() {
  local en run
  read -r en run <"$1/pre_visit_unit" 2>/dev/null || return 1
  case "${en}:${run}" in
    enable:restart | enable:stop | disable:restart | disable:stop) echo "${en} ${run}" ;;
    *) return 1 ;;
  esac
}

# pre_visit_apply ENABLE RUN CONF ETC: installs CONF over ETC when CONF exists (status 1 when it
# does not), then systemctl ENABLE and RUN on the unit.
pre_visit_apply() {
  local rc=1
  test -f "$3" && install -m 600 "$3" "$4" && rc=0
  systemctl "$1" hpcperfstats
  systemctl "$2" hpcperfstats
  return "${rc}"
}

# pre_visit_clear DIR: removes the record once the node has its pre-visit state back.
pre_visit_clear() { rm -f "$1/pre_visit_unit" "$1/pre_visit.conf"; }
