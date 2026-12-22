#!/bin/sh
# Regression: rpm_debug_shm_verify.sh prefers debug-verify stash; BUILD optional.
set -e

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
verify="${ROOT}/scripts/rpm_debug_shm_verify.sh"
spec="${ROOT}/hpcperfstats.spec"
prepare="${ROOT}/scripts/prepare_rpmbuild_dirs.sh"

test -x "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must be executable" >&2; exit 1; }

tmpdir="$(mktemp -d /tmp/hps_rpm_debug_verify.XXXXXX)"
cleanup() { rm -rf "${tmpdir}"; }
trap cleanup EXIT

# Whole-script runs write a correctness summary; a stand-in workspace that shares the real
# venv keeps a missed REPORT_DIR out of the node's real test_runs/monitor.
ws_stub="${tmpdir}/ws"
mkdir -p "${ws_stub}"
ln -s "$(bash -c '. "$1"; resolve_workspace_root "$2"' _ "${verify}" "${ROOT}")/.venv" \
  "${ws_stub}/.venv"

# Missing stash + missing BUILD → clear stash error (not sole BUILD-tree dependency).
err="$(RPM_TOPDIR=/tmp/hps_missing_rpmbuild DIST_TOP=hpcperfstats-3.0 MONITOR_DIR="${ROOT}" \
  WORKSPACE_ROOT="${ws_stub}" REPORT_DIR="${tmpdir}/reports" \
  SKIP_INSTALL=1 SKIP_SHM_LS=1 WAIT_FULL_SECONDS=0 bash "${verify}" 2>&1)" || true
echo "${err}" | grep -Fe 'debug-verify stash missing' >/dev/null \
  || { echo "expected debug-verify stash missing error, got: ${err}" >&2; exit 1; }
echo "${err}" | grep -Fe 'RPM build tree missing' >/dev/null \
  && { echo "must not hard-require BUILD/.build-static: ${err}" >&2; exit 1; }

# Present stash + absent BUILD → past capabilities gate (Using stashed ...); may fail later on shm.
mkdir -p "${tmpdir}/debug-verify" "${tmpdir}/RPMS/aarch64"
printf '%s\n' '{"capability_slug":"fixture-slug","tier":"slowtier1"}' \
  > "${tmpdir}/debug-verify/monitor-build-capabilities.json"
touch "${tmpdir}/RPMS/aarch64/hpcperfstatsd-3.0-6.el10.aarch64.rpm"
stash_out="$(RPM_TOPDIR="${tmpdir}" DIST_TOP=hpcperfstats-3.0 MONITOR_DIR="${ROOT}" \
  WORKSPACE_ROOT="${ws_stub}" REPORT_DIR="${tmpdir}/reports" \
  SKIP_INSTALL=1 SKIP_SHM_LS=1 WAIT_FULL_SECONDS=0 bash "${verify}" 2>&1)" || true
echo "${stash_out}" | grep -Fe 'Using stashed capabilities' >/dev/null \
  || { echo "expected Using stashed capabilities with present stash, got: ${stash_out}" >&2; exit 1; }
echo "${stash_out}" | grep -Fe 'RPM build tree missing' >/dev/null \
  && { echo "stash path must not require BUILD tree: ${stash_out}" >&2; exit 1; }
echo "${stash_out}" | grep -Fe 'debug-verify stash missing' >/dev/null \
  && { echo "must not report stash missing when stash exists: ${stash_out}" >&2; exit 1; }
ls "${ws_stub}"/test_runs/monitor/correctness_* >/dev/null 2>&1 \
  && { echo "whole-script runs must not write summaries to the default report dir" >&2; exit 1; }
ls "${tmpdir}"/reports/correctness_*_unknown_*.json >/dev/null 2>&1 \
  || { echo "stash-missing run must write its summary to REPORT_DIR" >&2; exit 1; }
ls "${tmpdir}"/reports/correctness_*_fixture-slug_*.json >/dev/null 2>&1 \
  || { echo "stashed-caps run must write its summary to REPORT_DIR" >&2; exit 1; }

grep -q 'debug-verify' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must reference debug-verify stash" >&2; exit 1; }

grep -q 'ensure_capabilities_json' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must define ensure_capabilities_json" >&2; exit 1; }

grep -q '%{_topdir}/debug-verify' "${spec}" \
  || { echo "hpcperfstats.spec must stash caps under %{_topdir}/debug-verify" >&2; exit 1; }

grep -q 'debug-verify' "${prepare}" \
  || { echo "prepare_rpmbuild_dirs.sh must document debug-verify stash" >&2; exit 1; }

grep -q 'emit_build_capabilities.py' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must emit capabilities before expectations" >&2; exit 1; }

grep -q 'validate_shm_messages.py' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must run validate_shm_messages.py" >&2; exit 1; }

grep -q '\-\-live-spot-check' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must pass --live-spot-check for live shm" >&2; exit 1; }

grep -q '\-\-wait-shm-seconds' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must wait for shm payloads" >&2; exit 1; }

# The daemon deletes the previous run's fast/full at startup, so fast may not exist yet when
# the listing runs under errexit, and the freshness wait must cover one sample_freq of a
# production conf.
# shellcheck disable=SC2016  # literal $ text matched in script source
grep -q 'ls -la "\${shm_dir}"/{schema,fast,full} || true' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh shm listing must tolerate a missing fast" >&2; exit 1; }

grep -q '\-\-wait-shm-seconds 300' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must default the shm freshness wait to 300 s" >&2; exit 1; }

grep -q 'FULL=' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must define FULL for post-install sleep" >&2; exit 1; }

# shellcheck disable=SC2016  # literal $ text matched in script source
grep -q 'POST_INSTALL_SLEEP_SECONDS:-\${FULL}' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must default post-install sleep to FULL" >&2; exit 1; }

grep -q 'ensure_stress_ng' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must define ensure_stress_ng" >&2; exit 1; }

grep -q 'stress-ng --cpu 0' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must run stress-ng --cpu 0 for post-install soak" >&2; exit 1; }

# shellcheck disable=SC2016  # literal $ text matched in script source
grep -q '\-\-timeout "\${post_install_sleep}s"' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must timeout stress-ng with post_install_sleep" >&2; exit 1; }

grep -q 'dnf install -y stress-ng' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must dnf install stress-ng when missing" >&2; exit 1; }

if grep -E 'sleep "\$\{post_install_sleep\}"' "${verify}"; then
  echo "rpm_debug_shm_verify.sh must not bare-sleep post_install_sleep" >&2; exit 1
fi

grep -q 'hpcperfstatsd-\[0-9\]' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must install main hpcperfstatsd RPM only" >&2; exit 1; }

grep -q '\-\-replacepkgs \-\-replacefiles' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must reinstall with rpm --replacepkgs --replacefiles" >&2; exit 1; }

if grep -q 'systemctl restart' "${verify}"; then
  echo "rpm_debug_shm_verify.sh must not call systemctl restart (spec %post)" >&2; exit 1
fi

# perf_raw_flops reads <not counted> while the daemon holds the FP counters: stop before it,
# start and wait for fresh payloads after it.
canary_order="$(awk '/^run_canary_checks\(\)/,/^}/' "${verify}" \
  | grep -o 'systemctl stop hpcperfstats.service\|perf_raw_flops_check.sh\|systemctl start hpcperfstats.service\|wait_payloads' \
  | tr '\n' ' ')"
test "${canary_order}" = "systemctl stop hpcperfstats.service perf_raw_flops_check.sh systemctl start hpcperfstats.service wait_payloads " \
  || { echo "perf_raw_flops must run between service stop and start+wait_payloads: ${canary_order}" >&2; exit 1; }

grep -q 'RPM %post' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must not restart daemon (spec %post handles it)" >&2; exit 1; }

grep -q 'resolve_dist_top' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must default DIST_TOP from spec/configure" >&2; exit 1; }

grep -q 'CROSS_SAMPLE_CHECK' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must honor CROSS_SAMPLE_CHECK" >&2; exit 1; }

grep -q '\-\-cross-sample-check' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must pass --cross-sample-check" >&2; exit 1; }

grep -q 'CROSS_SAMPLE_CHECK:-1' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must default CROSS_SAMPLE_CHECK on" >&2; exit 1; }

grep -q 'STRICT_LIVE_SPOT_CHECK:-1' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must default STRICT_LIVE_SPOT_CHECK on" >&2; exit 1; }

grep -q 'STRICT_PLAUSIBILITY:-1' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must default STRICT_PLAUSIBILITY on" >&2; exit 1; }

grep -q 'is-active hpcperfstats.service' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must require active hpcperfstats.service after install" >&2; exit 1; }

grep -q 'refusing shm validate' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must refuse validate when service not active" >&2; exit 1; }

grep -Eq 'field group creation failed|nvidia_gpu: source|stage=6' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must hint NVML/DCGM source and FieldGroupCreate on validate fail" >&2; exit 1; }

grep -qF "grep -qF \"type 'nvidia_gpu': no rows\"" "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must print the nvidia_gpu HINT only when the failure names nvidia_gpu" >&2; exit 1; }

grep -Eq 'Driver/stack probe|libdcgm' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must mention Driver/stack probe libdcgm on validate fail" >&2; exit 1; }

grep -Eq 'field group creation failed|stage=6|libdcgm' "${ROOT}/scripts/lib/device_validate.py" \
  || { echo "device_validate.py must hint field group / libdcgm for nvidia_gpu no rows" >&2; exit 1; }

grep -q 'STRICT_CROSS_SAMPLE:-1' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must default STRICT_CROSS_SAMPLE on" >&2; exit 1; }

grep -q 'resolve_optin_golden_dir' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must resolve golden dir when opted in" >&2; exit 1; }

grep -q 'GOLDEN_CHECK' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must support GOLDEN_CHECK opt-in" >&2; exit 1; }

grep -q 'GOLDEN_CHECK:-0' "${verify}" \
  || { echo "rpm_debug_shm_verify.sh must keep golden opt-in (GOLDEN_CHECK default 0)" >&2; exit 1; }

# --- Behavior (functions sourced; main only runs under the script's own name) ---
fake="${tmpdir}/fake"
mkdir -p "${fake}/bin" "${fake}/ws" "${fake}/shm" "${fake}/top/SPECS" "${fake}/top/RPMS/x86_64"
# shellcheck disable=SC1090
run_fn() { (PATH="${fake}/bin:/usr/bin:/bin"; . "${verify}"; "$@"); }

# EL8: python3 is 3.6, so a python3.N on PATH wins over python3 when there is no repo venv.
# The fake is the first candidate: a host /usr/bin/python3.12 beat a fake 3.9 (LS6 c313-031).
printf '#!/bin/sh\n' > "${fake}/bin/python3.12"
printf '#!/bin/sh\n' > "${fake}/bin/python3"
chmod +x "${fake}/bin/python3.12" "${fake}/bin/python3"
got="$(run_fn resolve_python "${fake}/ws")"
test "${got}" = "${fake}/bin/python3.12" \
  || { echo "resolve_python picked ${got}, want python3.12 before python3" >&2; exit 1; }

# Same-NVR rebuild: install passes --replacefiles (rpm refused the files otherwise, #77).
printf '#!/bin/sh\necho "rpm $*" > "%s/rpm.args"\n' "${fake}" > "${fake}/bin/rpm"
printf '#!/bin/sh\nexec "$@"\n' > "${fake}/bin/sudo"
chmod +x "${fake}/bin/rpm" "${fake}/bin/sudo"
touch "${fake}/top/RPMS/x86_64/hpcperfstatsd-3.1-1.el9.x86_64.rpm"
run_fn install_main_daemon_rpm "${fake}/top" >/dev/null
grep -q -- '--replacepkgs --replacefiles' "${fake}/rpm.args" \
  || { echo "install must pass --replacefiles: $(cat "${fake}/rpm.args")" >&2; exit 1; }

# PACKAGED_CONF=1 (campaign visits, which restore the node's conf at the end): the debug RPM's
# own conf goes over the installed one before rpm -Uvh, so %post starts the daemon on the debug
# cadence and packaged cpu_counter_mode. %config(noreplace) kept a leftover campaign conf (the
# archived name of reduced, sample_freq_slow 600) and wrote .rpmnew (c317-016 / c318-005).
printf 'cpu_counter_mode full\nsample_freq_slow 600\n' > "${fake}/etc.conf"
printf '#!/bin/sh\ncp "%s/etc.conf" "%s/conf.at.install"\necho "rpm $*" > "%s/rpm.args"\n' \
  "${fake}" "${fake}" "${fake}" > "${fake}/bin/rpm"
printf '#!/bin/sh\necho "rpm2cpio $*" > "%s/rpm2cpio.args"; echo CPIO\n' "${fake}" \
  > "${fake}/bin/rpm2cpio"
printf '#!/bin/sh\ncat >/dev/null\necho "cpio $*" > "%s/cpio.args"\nprintf "%s"\n' "${fake}" \
  'sample_freq 30\nsample_freq_slow 60\ncpu_counter_mode auto\n' > "${fake}/bin/cpio"
chmod +x "${fake}/bin/rpm" "${fake}/bin/rpm2cpio" "${fake}/bin/cpio"
(PACKAGED_CONF=1 HPCPERFSTATS_CONF="${fake}/etc.conf" run_fn install_main_daemon_rpm \
  "${fake}/top" >"${fake}/pkgconf.log" 2>&1) \
  || { echo "packaged conf install failed: $(cat "${fake}/pkgconf.log")" >&2; exit 1; }
grep -q '^cpu_counter_mode auto$' "${fake}/conf.at.install" \
  || { echo "rpm -Uvh must see the packaged conf: $(cat "${fake}/conf.at.install")" >&2; exit 1; }
grep -q -- '--to-stdout ./etc/hpcperfstats/hpcperfstats.conf' "${fake}/cpio.args" \
  || { echo "packaged conf must come from the RPM payload: $(cat "${fake}/cpio.args")" >&2; exit 1; }
test "$(stat -c %a "${fake}/etc.conf")" = 600 \
  || { echo "packaged conf must be mode 600 (broker secrets)" >&2; exit 1; }
grep -q 'packaged conf' "${fake}/pkgconf.log" \
  || { echo "packaged conf install must say so: $(cat "${fake}/pkgconf.log")" >&2; exit 1; }
# The visits leave a node without /etc/hpcperfstats, so the dir is created at the spec %dir mode
# 755 under any umask and the conf at 600 (c492-081 2026-12-21: "cannot create regular file").
clean="${fake}/clean/etc/hpcperfstats"
printf '#!/bin/sh\ncp "%s/hpcperfstats.conf" "%s/conf.at.install"\necho "rpm $*" > "%s/rpm.args"\n' \
  "${clean}" "${fake}" "${fake}" > "${fake}/bin/rpm"
(umask 077; PACKAGED_CONF=1 HPCPERFSTATS_CONF="${clean}/hpcperfstats.conf" \
  run_fn install_main_daemon_rpm "${fake}/top" >"${fake}/pkgconf.log" 2>&1) \
  || { echo "packaged conf install on a clean node failed: $(cat "${fake}/pkgconf.log")" >&2; exit 1; }
test "$(stat -c %a "${clean}")" = 755 \
  || { echo "conf dir must get the spec mode 755, got $(stat -c %a "${clean}")" >&2; exit 1; }
test "$(stat -c %a "${clean}/hpcperfstats.conf")" = 600 \
  || { echo "packaged conf on a clean node must be mode 600" >&2; exit 1; }
grep -q '^cpu_counter_mode auto$' "${fake}/conf.at.install" \
  || { echo "rpm -Uvh must see the packaged conf on a clean node" >&2; exit 1; }
printf '#!/bin/sh\ncp "%s/etc.conf" "%s/conf.at.install"\necho "rpm $*" > "%s/rpm.args"\n' \
  "${fake}" "${fake}" "${fake}" > "${fake}/bin/rpm"
printf 'cpu_counter_mode full\n' > "${fake}/etc.conf"
(HPCPERFSTATS_CONF="${fake}/etc.conf" run_fn install_main_daemon_rpm "${fake}/top" >/dev/null)
grep -q '^cpu_counter_mode full$' "${fake}/etc.conf" \
  || { echo "without PACKAGED_CONF the node conf must stay" >&2; exit 1; }
printf '#!/bin/sh\ncat >/dev/null\nexit 2\n' > "${fake}/bin/cpio"
if (PACKAGED_CONF=1 HPCPERFSTATS_CONF="${fake}/etc.conf" run_fn install_main_daemon_rpm \
  "${fake}/top" >"${fake}/pkgconf.log" 2>&1); then
  echo "an unreadable packaged conf must fail the install step" >&2; exit 1
fi
grep -q '^cpu_counter_mode full$' "${fake}/etc.conf" \
  || { echo "a failed extraction must leave the node conf alone" >&2; exit 1; }
rm -f "${fake}/bin/rpm2cpio" "${fake}/bin/cpio"
printf '#!/bin/sh\necho "rpm $*" > "%s/rpm.args"\n' "${fake}" > "${fake}/bin/rpm"

# RPM_BUILD=1: stale daemon RPMs are removed before rpmbuild, so a failed build installs none.
printf 'Name: x\n' > "${fake}/top/SPECS/hpcperfstats.spec"
printf '#!/bin/sh\nexit 1\n' > "${fake}/bin/rpmbuild"
chmod +x "${fake}/bin/rpmbuild"
if run_fn build_debug_rpm "${fake}/top" >/dev/null 2>&1; then
  echo "build_debug_rpm must fail when rpmbuild fails" >&2; exit 1
fi
test ! -e "${fake}/top/RPMS/x86_64/hpcperfstatsd-3.1-1.el9.x86_64.rpm" \
  || { echo "build_debug_rpm must remove stale daemon RPMs first" >&2; exit 1; }
printf '#!/bin/sh\necho "$*" > "%s/rpmbuild.args"\n' "${fake}" > "${fake}/bin/rpmbuild"
run_fn build_debug_rpm "${fake}/top" >/dev/null \
  || { echo "build_debug_rpm must succeed when rpmbuild does" >&2; exit 1; }
grep -q 'hpc_debug_build 1' "${fake}/rpmbuild.args" \
  || { echo "build_debug_rpm must define hpc_debug_build 1" >&2; exit 1; }

# Slow-tier restart: shm files exist before the first full sample; wait for a metric row.
printf '\n1795000000.0 - h1\n' > "${fake}/shm/full"
if WAIT_FULL_POLL_SECONDS=1 run_fn wait_payloads "${fake}/shm" 2 0 >/dev/null 2>&1; then
  echo "wait_payloads must fail when full has no metric rows" >&2; exit 1
fi
printf 'host_cpu - 1 2 3\n' >> "${fake}/shm/full"
run_fn wait_payloads "${fake}/shm" 2 0 >/dev/null \
  || { echo "wait_payloads must pass once full has a metric row (slow tier off)" >&2; exit 1; }
run_fn wait_payloads "${fake}/shm/missing" 0 1 \
  || { echo "wait_payloads 0 must not wait" >&2; exit 1; }
# The daemon unlinks fast and full at startup and rewrites fast only at its first fast-tier tick
# (c122-018 2026-11-24: fast missing 89 s after the verify ended). Slow tier on: wait for both,
# bounded (timeout path names the missing file).
if WAIT_FULL_POLL_SECONDS=1 run_fn wait_payloads "${fake}/shm" 2 1 >"${fake}/wait.log" 2>&1; then
  echo "wait_payloads must fail while fast is missing with the slow tier on" >&2; exit 1
fi
grep -q "no metric rows in ${fake}/shm/fast after 2s" "${fake}/wait.log" \
  || { echo "wait_payloads timeout must name fast: $(cat "${fake}/wait.log")" >&2; exit 1; }
printf '\n1795000000.0 - h1\nhost_cpu - @fast 1 2\n' > "${fake}/shm/fast"
run_fn wait_payloads "${fake}/shm" 2 1 >/dev/null \
  || { echo "wait_payloads must pass once fast and full have metric rows" >&2; exit 1; }
# A restart (Type=simple) returns before the new daemon unlinks the old mirrors, so with the
# mark taken right after it (both headers 1795000000.0) the previous daemon's samples do not
# count: fault_inject capture ENOENT on full and canary "no fast or schema" on the v315 nodes
# came from waits that passed on them.
mark="1795000000.0 1795000000.0"
if WAIT_FULL_POLL_SECONDS=1 run_fn wait_payloads "${fake}/shm" 2 1 "${mark}" \
  >"${fake}/wait.log" 2>&1; then
  echo "wait_payloads must not take the previous daemon's mirrors after a restart" >&2; exit 1
fi
grep -q "no new metric rows in ${fake}/shm/full after 2s" "${fake}/wait.log" \
  || { echo "stale-mirror timeout must name full: $(cat "${fake}/wait.log")" >&2; exit 1; }
printf '\n1795000030.123456 - h1\nhost_cpu - @full 1 2 3\n' > "${fake}/shm/full"
if WAIT_FULL_POLL_SECONDS=1 run_fn wait_payloads "${fake}/shm" 2 1 "${mark}" >/dev/null 2>&1; then
  echo "wait_payloads must also want the restarted daemon's fast (slow tier on)" >&2; exit 1
fi
printf '\n1795000060.5 - h1\nhost_cpu - @fast 1 2\n' > "${fake}/shm/fast"
run_fn wait_payloads "${fake}/shm" 2 1 "${mark}" >/dev/null \
  || { echo "wait_payloads must pass on the restarted daemon's samples" >&2; exit 1; }

# run_canary_checks under the script's set -euo pipefail: on a non-x86 class (Grace) the x86
# test must not abort the run (c122-018 2026-11-21: every canary after counter accuracy came out
# "not reached" and verify exited 1 with no FAIL).
for cls in grace amd; do
  printf '#!/bin/sh\necho %s\n' "${cls}" > "${fake}/arch_py"
  chmod +x "${fake}/arch_py"
  : > "${fake}/canary_${cls}.tsv"
  # A plain statement, not an `if` / `||` condition: bash ignores set -e inside conditions,
  # which would hide exactly the abort this checks for.
  set +e
  (PERF_RAW_FLOPS_CHECK=0 PMU_SHARING_CHECK=0 FP_SLICES_CHECK=0 SCF_PERF_CHECK=0 \
    run_fn run_canary_checks "${fake}/arch_py" "${fake}/canary_${cls}.tsv" "${fake}/shm" 1 \
    >"${fake}/canary_${cls}.log" 2>&1)
  rc=$?
  set -e
  if test "${rc}" -ne 0; then
    echo "run_canary_checks aborted (rc ${rc}) for arch ${cls}" >&2
    cat "${fake}/canary_${cls}.log" >&2; exit 1
  fi
  grep -q 'fp_slices' "${fake}/canary_${cls}.tsv" \
    || { echo "run_canary_checks stopped before fp_slices for arch ${cls}" >&2; exit 1; }
done

# conf_mode without a conf file is auto, also where errexit reaches command substitutions (EL8
# /bin/sh, which check-local runs, is bash in posix mode): awk's exit 2 on the missing file
# aborted run_canary_checks there.
got="$(bash --posix -c 'set -e; . "$1"; conf_mode "$2"' _ "${verify}" "${fake}/no-such.conf")" \
  || got="aborted rc $?"
test "${got}" = auto \
  || { echo "conf_mode without a conf file under posix errexit: ${got}" >&2; exit 1; }

# fp_slices runs in the Grace full pass only: its own perf stat is a holder the reduced pass
# reacts to, so the reduced (and auto) pass records NOT_RUN naming the mode.
printf '#!/bin/sh\necho grace\n' > "${fake}/arch_py"
printf '#!/bin/sh\necho "fake check ok"\n' > "${fake}/bin/timeout"
chmod +x "${fake}/arch_py" "${fake}/bin/timeout"
for m in reduced full; do
  printf 'sample_freq 30\ncpu_counter_mode %s\n' "${m}" > "${fake}/fp_${m}.conf"
  : > "${fake}/fp_${m}.tsv"
  set +e
  (HPCPERFSTATS_CONF="${fake}/fp_${m}.conf" PERF_RAW_FLOPS_CHECK=0 PMU_SHARING_CHECK=0 \
    SCF_PERF_CHECK=0 run_fn run_canary_checks "${fake}/arch_py" "${fake}/fp_${m}.tsv" \
    "${fake}/shm" 1 >"${fake}/fp_${m}.log" 2>&1)
  set -e
done
grep -q 'NOT_RUN: fp_slices (.*full pass only.*mode reduced' "${fake}/fp_reduced.log" \
  || { echo "reduced pass ran fp_slices: $(cat "${fake}/fp_reduced.log")" >&2; exit 1; }
grep -q 'Running fp_slices' "${fake}/fp_full.log" \
  || { echo "full pass did not run fp_slices: $(cat "${fake}/fp_full.log")" >&2; exit 1; }
rm -f "${fake}/bin/timeout"

# After the perf_raw_flops stop/start the later canaries read fast (canary_counter_check.sh dies
# without it): the restart wait must cover fast with the slow tier on, and only then. The fake
# start is a restarted daemon that writes its first full a moment later.
printf '#!/bin/sh\necho amd\n' > "${fake}/arch_py"
cat > "${fake}/bin/systemctl" <<EOF
#!/bin/sh
echo "systemctl \$*" >> "${fake}/systemctl.log"
[ "\$1" = start ] || exit 0
(sleep 0.5; printf '\n%s - h1\nhost_cpu - @full 1 2 3\n' "\$(date +%s.%N)" > "${fake}/shm/full") &
EOF
printf '#!/bin/sh\necho "fake check ok"\n' > "${fake}/bin/timeout"
chmod +x "${fake}/arch_py" "${fake}/bin/systemctl" "${fake}/bin/timeout"
rm -f "${fake}/shm/fast"
for slow in 1 0; do
  set +e
  (WAIT_FULL_SECONDS=2 WAIT_FULL_POLL_SECONDS=1 PMU_SHARING_CHECK=0 FP_SLICES_CHECK=0 \
    SCF_PERF_CHECK=0 run_fn run_canary_checks "${fake}/arch_py" "${fake}/perf_raw.tsv" \
    "${fake}/shm" "${slow}" >"${fake}/perf_raw_${slow}.log" 2>&1)
  rc=$?
  set -e
  grep -q 'systemctl start hpcperfstats.service' "${fake}/systemctl.log" \
    || { echo "perf_raw_flops path must restart the service" >&2; exit 1; }
  if test "${slow}" = 1 && test "${rc}" = 0; then
    echo "post-perf_raw wait must fail while fast is missing (slow tier on)" >&2
    cat "${fake}/perf_raw_1.log" >&2; exit 1
  fi
  if test "${slow}" = 0 && test "${rc}" != 0; then
    echo "post-perf_raw wait must not need fast with the slow tier off (rc ${rc})" >&2
    cat "${fake}/perf_raw_0.log" >&2; exit 1
  fi
done
grep -q "no new metric rows in ${fake}/shm/fast" "${fake}/perf_raw_1.log" \
  || { echo "post-perf_raw wait must report the missing fast" >&2; exit 1; }
rm -f "${fake}/bin/systemctl" "${fake}/bin/timeout"

# fault_inject_verify.sh restarts the daemon last and exits without waiting, so the run used to
# end with fast missing. verify_node must wait for the republished mirrors after it, fail the run
# when they do not come back, and leave fault_inject's own result alone.
mkdir -p "${fake}/mon/scripts" "${fake}/work" "${fake}/reports"
cat > "${fake}/py" <<'EOF'
#!/bin/sh
case "$1" in -c) echo fixture-slug ;; esac
case "$*" in *" arch "*) echo grace ;; esac
exit 0
EOF
chmod +x "${fake}/py"
run_verify_node() {
  printf '#!/bin/sh\n%s\necho "fault_inject: PASS (fake)"\n' "$1" \
    > "${fake}/mon/scripts/fault_inject_verify.sh"
  chmod +x "${fake}/mon/scripts/fault_inject_verify.sh"
  printf '\n1795000000.0 - h1\nhost_cpu - @fast 1 2\n' > "${fake}/shm/fast"
  : > "${fake}/work/results.tsv"
  set +e
  (VERIFY_MONITOR_DIR="${fake}/mon" VERIFY_WS="${fake}/ws" VERIFY_PY="${fake}/py" \
    VERIFY_REPORT_DIR="${fake}/reports" VERIFY_WORK="${fake}/work" RPM_TOPDIR="${tmpdir}" \
    DIST_TOP=hpcperfstats-3.0 HPCPERFSTATS_DEBUG_SHM_DIR="${fake}/shm" ENABLE_SLOW_TIER="$2" \
    SKIP_INSTALL=1 SKIP_SHM_LS=1 COUNTER_CHECK=0 PERF_RAW_FLOPS_CHECK=0 SCF_PERF_CHECK=0 \
    PMU_SHARING_CHECK=0 FP_SLICES_CHECK=0 WAIT_FULL_SECONDS=2 WAIT_FULL_POLL_SECONDS=1 \
    ROTATION_PLAN_CHECK=0 JOURNAL_CHECK=0 OPA_PMA_CHECK=0 MUX_TIMER_CHECK=0 \
    DRAM_ORACLE_CHECK=0 PMU_CONTENTION_CHECK=0 \
    run_fn verify_node >"${fake}/verify_node.log" 2>&1)
  rc=$?
  set -e
}
# shellcheck disable=SC2016  # SHM_DIR expands in the fake fault_inject_verify.sh
run_verify_node 'rm -f "${SHM_DIR}/fast"' 1
test "${rc}" != 0 \
  || { echo "verify_node must fail when fast is not republished after fault_inject" >&2; exit 1; }
grep -q 'after the fault_inject restart' "${fake}/verify_node.log" \
  || { echo "verify_node must name the post-fault_inject wait: $(cat "${fake}/verify_node.log")" >&2; exit 1; }
grep -q "^fault_inject	PASS" "${fake}/work/results.tsv" \
  || { echo "a failed mirror wait must not overwrite fault_inject's result: $(cat "${fake}/work/results.tsv")" >&2; exit 1; }
# shellcheck disable=SC2016  # SHM_DIR expands in the fake fault_inject_verify.sh
run_verify_node 'rm -f "${SHM_DIR}/fast"' 0
test "${rc}" = 0 \
  || { echo "slow tier off: verify_node must not wait for fast (rc ${rc}): $(cat "${fake}/verify_node.log")" >&2; exit 1; }
# shellcheck disable=SC2016  # SHM_DIR expands in the fake fault_inject_verify.sh
run_verify_node 'printf "\n1.0 - h1\nhost_cpu - @fast 3 4\n" > "${SHM_DIR}/fast"' 1
test "${rc}" = 0 \
  || { echo "verify_node must pass once fast is republished (rc ${rc}): $(cat "${fake}/verify_node.log")" >&2; exit 1; }

grep -q "^rotation_plan	SKIP	-	ROTATION_PLAN_CHECK=0" "${fake}/work/results.tsv" \
  || { echo "verify_node must record the node checks: $(cat "${fake}/work/results.tsv")" >&2; exit 1; }
grep -q "^pmu_contention	SKIP" "${fake}/work/results.tsv" \
  || { echo "verify_node must record pmu_contention: $(cat "${fake}/work/results.tsv")" >&2; exit 1; }

# The node checks: each records one row; a node without the source is NOT_RUN with the reason
# (no banner, no host_opa type, no AMD DRAM PMU); the checks that stop or restart the daemon
# are switched off here (they have their own stubbed test, test_node_check_scripts.sh).
printf '!host_cpu user,E\n' > "${fake}/shm/schema"
printf '\n1.0 - h1\nhost_cpu - @full 1\n' > "${fake}/shm/full"
mkdir -p "${fake}/nopmu"
: > "${fake}/node.tsv"
set +e
# shellcheck disable=SC2016  # the bash -c program takes its values as "$@"
(MUX_TIMER_CHECK=0 PMU_CONTENTION_CHECK=0 JOURNAL_CHECK=0 NC_PMU_DEVICES="${fake}/nopmu" \
  WAIT_FULL_SECONDS=2 WAIT_FULL_POLL_SECONDS=1 HPCPERFSTATS_CONF="${fake}/none.conf" \
  run_fn bash -c '. "$1"; run_node_checks "$2" "$3" "$4" 0 "$5" && \
    run_late_node_checks "$2" "$3" "$4" 0' _ "${verify}" "${fake}/py" "${fake}/node.tsv" \
  "${fake}/shm" "${fake}/none.json" >"${fake}/node.log" 2>&1)
rc=$?
set -e
test "${rc}" = 0 || { echo "node checks aborted (rc ${rc}): $(cat "${fake}/node.log")" >&2; exit 1; }
for row in "rotation_plan	NOT_RUN	-	no \$cpu_counter_mode banner" "opa_pma	NOT_RUN	-	no host_opa type" \
  "dram_oracle	NOT_RUN	-	needs an AMD DRAM PMU" "journal_check	SKIP" "mux_timer	SKIP" \
  "pmu_contention	SKIP"; do
  grep -q "^${row}" "${fake}/node.tsv" \
    || { echo "node checks: no '${row}' row: $(cat "${fake}/node.tsv")" >&2; exit 1; }
done

# Milan / Rome have amd_df and no amd_umc_<N>: dram_oracle runs there (v315 c313-031 / c317-016
# recorded NOT_RUN "needs an AMD DRAM PMU" beside their amd_x86_uncore_df_milan rows).
mkdir -p "${fake}/milanpmu/amd_df"
: > "${fake}/milan.tsv"
printf '#!/bin/sh\necho "dram_oracle: PASS (fake)"\n' > "${fake}/oracle_py"
chmod +x "${fake}/oracle_py"
set +e
# shellcheck disable=SC2016  # the bash -c program takes its values as "$@"
(PMU_CONTENTION_CHECK=0 NC_PMU_DEVICES="${fake}/milanpmu" WAIT_FULL_SECONDS=0 \
  run_fn bash -c '. "$1"; run_late_node_checks "$2" "$3" "$4" 0' _ "${verify}" "${fake}/oracle_py" \
  "${fake}/milan.tsv" "${fake}/shm" >"${fake}/milan.log" 2>&1)
rc=$?
set -e
test "${rc}" = 0 || { echo "late node checks aborted (rc ${rc}): $(cat "${fake}/milan.log")" >&2; exit 1; }
grep -q "^dram_oracle	PASS" "${fake}/milan.tsv" \
  || { echo "amd_df alone must run dram_oracle: $(cat "${fake}/milan.tsv")" >&2; exit 1; }

echo "test_rpm_debug_shm_verify passed"
