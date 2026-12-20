#!/usr/bin/env bash
# One campaign node run: gates, fleet release RPM build, harness-built conf, detached launch.
#
#   measurement/bin/campaign_node_run.sh [--check] [--verify-only] stampede3|ls6|vista|horizon
#                                                                           (root, any cwd)
#
# --check runs every gate before the build and exits: last line `CHECK OK` and rc 0, or STOP
# lines and rc 1. It stops no harness and builds, installs and launches nothing, so a caller
# can gate a step that removes our package (law 19) before running it.
#
# --verify-only (the verification-only visit, after campaign_verify_node.sh ran the spool step on
# the debug daemon and erased it) builds the same release RPM, then writes no campaign conf and
# runs no harness and no release window: it installs the RPM (rpm -Uvh --replacepkgs) and runs
# campaign_post_node.sh --verify-only (the visit's run directory, verdict and archive), whose exit
# is this script's. On every exit path (EXIT trap) the site conf and the unit's enabled and active
# state return to the joint visit's pre-visit record, or, without one, to what was found after the
# debug RPM erase (the release RPM's conf stays when there was none); the release RPM stays
# installed. The last line is the visit's verdict (== verify-only visit: <the post-run's
# verdict>, or FAIL / NOT_RUN with the exit status).
# Its MIN_HOURS (1) covers the release build (7-14 min on the v31fit nodes, 30 min budgeted), the
# install, the conf and unit restore and the pack (10 min budgeted).
#
# Replaces the long operator paste: a paste over 4 KB loses lines while a command runs
# (c313-031 2026-11-23: the tty buffer dropped the allocation check). Every gate runs before
# the build where it can; any STOP means nothing was installed or launched. Campaign settings
# are fixed here (.claude/rules/monitor/monitor-overhead-measurement.md law 16); only the broker keys are per site.
# HPCS_CAMPAIGN (default v315; letters, digits, . _ -) names the run: measurement/results/
# <campaign>_<host>_<UTC> and test_runs/overhead/<campaign>_<host>.log. HPCS_RELEASE (default
# 5.v315, the joint visit's; set it empty for the spec's Release) is the RPM Release.
# The overhead run stops RESERVE_S before the allocation end, which leaves the post-run
# (rotation check, spool drain, journal check, pack) its time; MIN_HOURS is the arch's largest
# harness plan plus that reserve (test_min_hours_cover_the_largest_plan_and_the_reserve).
# HPCS_ETC_CONF / HPCS_SYSCONFIG / HPCS_DROPIN_DIR override system paths for the tests.
set -u

CHECK=0
VERIFY=0
while :; do
  case "${1:-}" in
    --check) CHECK=1 ;;
    --verify-only) VERIFY=1 ;;
    *) break ;;
  esac
  shift
done
CLUSTER="${1:-}"
case "${CLUSTER}" in
  stampede3 | ls6 | horizon) PREP="prepare_rpmbuild_${CLUSTER}.sh" ;;
  vista) PREP="prepare_rpmbuild_dirs.sh" ;;
  *)
    echo "usage: $0 [--check] [--verify-only] stampede3|ls6|vista|horizon" >&2
    exit 2
    ;;
esac
CAMPAIGN="${HPCS_CAMPAIGN:-v315}"
HPCS_RELEASE="${HPCS_RELEASE-5.v315}"
RESERVE_S=3600
case "${CAMPAIGN}" in
  "" | *[!A-Za-z0-9._-]* | .*)
    echo "HPCS_CAMPAIGN '${CAMPAIGN}' must be letters, digits, '.', '_' or '-'" >&2
    exit 2
    ;;
esac

MONITOR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "${MONITOR}" || exit 1
# shellcheck source=../lib/pre_visit.sh
. measurement/lib/pre_visit.sh
N="$(hostname -s)"
SITE=site/hpcperfstats.site.conf
ETC="${HPCS_ETC_CONF:-/etc/hpcperfstats/hpcperfstats.conf}"
SC="${HPCS_SYSCONFIG:-/etc/sysconfig/hpcperfstatsd}"
DI="${HPCS_DROPIN_DIR:-/etc/systemd/system/hpcperfstats.service.d}"
L="${MONITOR}/../test_runs/overhead"
D="${HOME}/hps_campaign"
C="${D}/measure.conf"
QF='%{VERSION}-%{RELEASE}'
OK=1
mkdir -p "${L}" "${D}/py"

stop() {
  OK=0
  echo "STOP: $*"
}

# Restores the site conf and the unit state release_install chose, removes the pre-visit record
# once the release RPM is installed, then prints the visit's verdict as the last line: the
# post-run's verdict line, else FAIL (NOT_RUN on exit 0) with the exit status.
# shellcheck disable=SC2317,SC2329  # invoked via trap
restore_unit() {
  local rc=$? v=FAIL
  if pre_visit_apply "${UNIT_ENABLE}" "${UNIT_RUN}" "${D}/site_conf.saved" "${ETC}"; then
    rm -f "${D}/site_conf.saved"
  else
    echo "kept the release RPM's conf (no prior site conf)"
  fi
  test "${INSTALLED}" = 0 || pre_visit_clear "${D}"
  echo "== end state: $(rpm -q hpcperfstatsd 2>&1), unit ${UNIT_RUN} / ${UNIT_ENABLE}d"
  test "${rc}" = 0 && v=NOT_RUN
  v="${v} (exit ${rc}, no post-run verdict)"
  v="$(sed -n 's/^== verify-only verdict: //p' "${D}/post_verify.log" 2>/dev/null | tail -n 1 \
    | grep . || echo "${v}")"
  echo "== verify-only visit: ${v}"
}

# --verify-only: install the release RPM, then the verification-only post-run; returns the
# post-run's exit. The end state is the joint visit's pre-visit record (~/hps_campaign/
# pre_visit_unit and pre_visit.conf, taken before the debug RPM install) when there is one, else
# the unit state and conf found now, after the debug RPM erase; HPCS_UNIT_STATE tells the post-run
# which, for the verdict file.
release_install() {
  local src="post-erase record, no pre-visit record" pv
  INSTALLED=0 UNIT_ENABLE=disable UNIT_RUN=stop
  systemctl is-enabled -q hpcperfstats 2>/dev/null && UNIT_ENABLE=enable
  systemctl is-active -q hpcperfstats 2>/dev/null && UNIT_RUN=restart
  rm -f "${D}/site_conf.saved" "${D}/post_verify.log"
  test -f "${ETC}" && install -m 600 "${ETC}" "${D}/site_conf.saved"
  if pv="$(pre_visit_read "${D}")"; then
    read -r UNIT_ENABLE UNIT_RUN <<<"${pv}"
    src="pre-visit record"
    test -f "${D}/pre_visit.conf" && install -m 600 "${D}/pre_visit.conf" "${D}/site_conf.saved"
  fi
  trap restore_unit EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  echo "== install ${RPM} (end state: unit ${UNIT_RUN} / ${UNIT_ENABLE}d, ${src})"
  rpm -Uvh --replacepkgs "${RPM}" 9>&- || {
    echo "STOP: rpm -Uvh ${RPM} failed"
    return 1
  }
  INSTALLED=1
  HPCS_UNIT_STATE="${UNIT_ENABLE} ${UNIT_RUN} (${src})" HPCS_CAMPAIGN="${CAMPAIGN}" \
    "${MONITOR}/measurement/bin/campaign_post_node.sh" --verify-only </dev/null 9>&- \
    | tee "${D}/post_verify.log"
  return "${PIPESTATUS[0]}"
}

# One copy per node: two copies building the same ../.build tree delete each other's configure
# files (c460-220 2026-11-24: libev "C compiler cannot create executables"). The harness is
# launched without the lock fd, so a later copy can still stop an old harness below. Build and
# test steps run without it too: a test helper left running kept the lock on c317-016
# 2026-11-24 after the script had been stopped.
exec 9>"${D}/campaign.lock"
if ! flock -n 9; then
  echo "STOP: another campaign_node_run.sh is running on this node (${D}/campaign.lock)"
  exit 1
fi

if test "${CHECK}" = 0; then
  pkill -TERM -f overhead_profile.py
  while pgrep -f overhead_profile.py >/dev/null; do sleep 5; done
fi
unset HPCS_BUNDLE_FLEET LIBS CPPFLAGS LDFLAGS CFLAGS CC

# CCM is the campaign conf's cpu_counter_mode line: the reduced set on x86, the full set on Grace.
case "$(uname -m)" in
  x86_64) BACKEND=x86 MIN_HOURS=17 CCM="cpu_counter_mode reduced" ;;
  aarch64) BACKEND=arm MIN_HOURS=20 CCM="cpu_counter_mode full" ;;
  *) stop "unsupported arch $(uname -m)" ;;
esac
test "${VERIFY}" = 0 || MIN_HOURS=1

# Harness and build scripts need Python 3.9+; LS6 (EL8) system python3 is 3.6.
P3=""
for p in python3.13 python3.12 python3.11 python3.10 python3.9 python3; do
  cand="$(command -v "${p}")" || continue
  "${cand}" -c 'import sys; sys.exit(sys.version_info < (3, 9))' && P3="${cand}" && break
done
test -n "${P3}" || stop "no python 3.9+"
ln -sf "${P3}" "${D}/py/python3"
export PATH="${D}/py:${PATH}" HPCPERFSTATS_PYTHON="${P3}"
CM="$(printf '%s\n' /opt/apps/cmake/*/bin | sort -V | tail -1)"
command -v cmake >/dev/null || export PATH="${PATH}:${CM}"
for t in gcc make autoreconf rpmbuild cmake; do
  command -v "${t}" >/dev/null || stop "no ${t}"
done
echo "cluster=${CLUSTER} host=${N} arch=$(uname -m) cpus=$(nproc) python=${P3}"

# The harness preflight refuses a governor the node cannot set; catch it before the build
# (LS6 c313-031: no cpufreq, frequency is firmware-controlled). HPCS_CPUFREQ is for the tests.
GOV="${HPCS_GOVERNORS:-performance}"
CPUFREQ="${HPCS_CPUFREQ:-/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor}"
echo "governors=${GOV} cpufreq=$(cat "${CPUFREQ}" 2>/dev/null || echo none)"
if test "${GOV}" != none && test ! -e "${CPUFREQ}"; then
  stop "no cpufreq governor on this node; rerun with HPCS_GOVERNORS=none if accepted"
fi

# Broker keys: the site conf unless it is the repo-default localhost, then the node's conf, or,
# when the debug RPM erase removed that, the joint visit's pre-visit copy of it.
SRC="${SITE}"
declare -A B
case "$(awk '$1=="server"{print $2; exit}' "${SITE}" 2>/dev/null)" in
  "" | localhost | 127.*) SRC="${ETC}" ;;
esac
test "${SRC}" != "${ETC}" || test -f "${ETC}" || test ! -f "${D}/pre_visit.conf" \
  || SRC="${D}/pre_visit.conf"
for k in server queue user password; do
  v="$(awk -v k="${k}" '$1==k{print $2; exit}' "${SRC}" 2>/dev/null)"
  test -n "${v}" || stop "no ${k} in ${SRC}"
  B[${k}]="${v}"
done
case "${B[server]}" in localhost | 127.*) stop "${SRC} broker is ${B[server]}" ;; esac
echo "broker=${B[server]} queue=${B[queue]} from ${SRC}"

# Leftovers from fault injection or a manual unit override change what is measured.
E='^[[:space:]]*(#|$)'
if grep -qvE "${E}" "${SC}" 2>/dev/null; then
  stop "${SC} has settings:"
  grep -vE "${E}" "${SC}"
fi
if ls "${DI}"/* >/dev/null 2>&1; then
  stop "unit drop-ins in ${DI}:"
  ls "${DI}"
fi
# xpum.service's 60 s start wait eats every leg's settle; only Intel GPU nodes need it.
if test "$(systemctl is-active xpum 2>/dev/null)" = active \
  && ! lspci -d 8086::0380 2>/dev/null | grep -q .; then
  stop "xpum.service active on a node without an Intel GPU"
fi
FREE="$(df -Pk . | awk 'NR==2{print int($4/1048576)}')"
test "${FREE}" -ge 20 || stop "${FREE} GB free here, need 20"

# Cluster manager pushes its RPM over an older or missing one (law 19): build above it.
# An empty HPCS_RELEASE builds the spec's Release, the fleet's current one.
INST="$(rpm -q --qf "${QF}" hpcperfstatsd 2>/dev/null)" || INST=""
REL_DEF=()
test -z "${HPCS_RELEASE:-}" || REL_DEF=(--define "hpc_release ${HPCS_RELEASE}")
EXP="$(rpmspec -q ${REL_DEF[@]+"${REL_DEF[@]}"} --qf "${QF}\n" hpcperfstats.spec 2>/dev/null \
  | head -1)"
test -n "${EXP}" || stop "cannot read Version-Release from hpcperfstats.spec (rpmspec)"
echo "installed=${INST:-none} will build=${EXP:-unknown}"
if test -n "${INST}" && test -n "${EXP}" \
  && test "$(printf '%s\n%s\n' "${EXP}" "${INST}" | sort -V | tail -1)" = "${INST}"; then
  stop "installed ${INST} sorts >= ${EXP}: rerun with HPCS_RELEASE=<higher>"
fi

# HPCS_ALLOC_LEFT (squeue %L, e.g. 23:10:00) when squeue on the node does not list the job
# (c122-018 2026-11-23). Fields are read right to left, so an empty or short value is 0 or
# seconds, never a field -1 read.
LEFT="${HPCS_ALLOC_LEFT:-$(squeue -h -w "${N}" -o %L | head -1)}"
SECS="$(echo "${LEFT}" | awk -F'[-:]' '{split("1 60 3600 86400", m, " ")
  for (i = NF; i >= 1 && NF - i < 4; i--) s += $i * m[NF - i + 1]} END {print s + 0}')"
echo "allocation left: ${LEFT:-unknown} (${SECS} s)"
test "${SECS}" -ge $((MIN_HOURS * 3600)) || stop "need >= ${MIN_HOURS} h left"

if test "${CHECK}" = 1; then
  test "${OK}" = 1 || exit 1
  echo "CHECK OK"
  exit 0
fi

if test "${OK}" = 1; then
  rm -f scripts/fleet/*.force
  test -f Makefile && make distclean >/dev/null 2>&1 9>&-
  ./scripts/build_static_bundle.sh >"${L}/${N}_31_bundle.log" 2>&1 9>&-
  BRC=$?
  echo "bundle rc=${BRC}"
  if test "${BRC}" != 0; then
    stop "static bundle build failed (${L}/${N}_31_bundle.log), last lines:"
    grep -n -iE 'error' "${L}/${N}_31_bundle.log" | tail -6
  fi
fi
if test "${OK}" = 1; then
  make -C .build-static check >"${L}/${N}_31_check.log" 2>&1 9>&-
  CRC=$?
  echo "check rc=${CRC}"
  grep -E '^# (TOTAL|PASS|SKIP|FAIL)' "${L}/${N}_31_check.log"
  grep -E '^(FAIL|ERROR):' "${L}/${N}_31_check.log"
  # check-local scripts fail without a FAIL: line (c313-031), so show the log's end.
  if test "${CRC}" != 0; then
    stop "make check failed (${L}/${N}_31_check.log), last lines:"
    tail -12 "${L}/${N}_31_check.log"
  fi
  make -C .build-static distclean >/dev/null 2>&1 9>&-
fi
if test "${OK}" = 1; then
  rm -rf rpmbuild
  # The campaign conf replaces the packaged one, so the packaged localhost broker is irrelevant.
  if HPCS_ALLOW_DEFAULT_BROKER=1 "./scripts/${PREP}" >"${L}/${N}_31_prepare.log" 2>&1 9>&-; then
    rpmbuild -ba --define "_topdir ${PWD}/rpmbuild" ${REL_DEF[@]+"${REL_DEF[@]}"} \
      "${PWD}/rpmbuild/SPECS/hpcperfstats.spec" >"${L}/${N}_31_rpmbuild.log" 2>&1 9>&-
    echo "rpmbuild rc=$?"
  else
    stop "${PREP} failed (${L}/${N}_31_prepare.log)"
  fi
fi
if test "${OK}" = 1; then
  # The glob cannot match hpcperfstatsd-debuginfo-*.
  RPM="$(compgen -G 'rpmbuild/RPMS/*/hpcperfstatsd-3.1-*.rpm' | head -1)"
  test -n "${RPM}" || stop "no 3.1 release RPM"
  NT="$(compgen -G 'rpmbuild/SOURCES/hpcperfstats-*.tar.gz' | wc -l)"
  test "${NT}" = 1 || stop "${NT} dist tarballs in rpmbuild/SOURCES"
  grep -q "\"cpu_backend\": *\"${BACKEND}\"" rpmbuild/build-info/monitor-build-capabilities.json \
    2>/dev/null || stop "build capabilities are not cpu_backend ${BACKEND}"
  echo "new=$(rpm -qp --qf "${QF}" "${RPM}" 2>/dev/null) rpm=${RPM}"
fi
if test "${OK}" = 1 && test "${VERIFY}" = 1; then
  release_install
  exit $?
fi
if test "${OK}" = 1; then
  (
    umask 077
    # shellcheck disable=SC2086 # CCM is two words: key and value
    printf '%s %s\n' server "${B[server]}" queue "${B[queue]}" port 5672 \
      user "${B[user]}" password "${B[password]}" buffer_hours 6 sample_freq 30 \
      sample_freq_slow 600 send_freq 300 enable_slow_tier 1 ${CCM} >"${C}"
  )
  sed 's/^password .*/password REDACTED/' "${C}"
fi
if test "${OK}" = 1; then
  OUT="measurement/results/${CAMPAIGN}_${N}_$(date -u +%Y%m%dT%H%MZ)"
  setsid nohup timeout --signal=TERM $((SECS - RESERVE_S)) ./measurement/bin/run_overhead_profile.sh \
    --governors "${GOV}" --profile-collectors --leg-seconds 1800 --settle-seconds 60 \
    --fwq-seconds 300 --blocks 3 --max-hours 20 --cadence-sweep 60 \
    --allocation-user sharrell --conf "${C}" --rpm "${RPM}" \
    --build-info rpmbuild/build-info --out "${OUT}" >"${L}/${CAMPAIGN}_${N}.log" 2>&1 </dev/null 9>&- &
  echo "launched out=${OUT} log=${L}/${CAMPAIGN}_${N}.log; stops by $((SECS - RESERVE_S)) s"
  sleep 90
  pgrep -af overhead_profile | head -2
  tail -4 "${L}/${CAMPAIGN}_${N}.log" | cut -c1-150
else
  echo "NOT launched"
  exit 1
fi
