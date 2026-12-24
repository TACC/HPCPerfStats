#!/usr/bin/env bash
# Campaign pin gate: builds a campaign pin the way a node's visit builds it, offline on the dev
# host, before the pin (HPCS_COMMIT) goes to an operator
# (.claude/rules/monitor/monitor-operator-node-testing.md). No root needed.
#
#   scripts/campaign_pin_gate.sh [--commit REV] [--release REL] [--src-cache DIR] \
#     stampede3|ls6|vista|horizon
#
# The gate works on a git archive of the commit's monitor/ tree (default HEAD) under
# test_runs/pin_gate/<sha12>_<cluster>_<UTC>/tree, so the checkout, its uncommitted edits and
# its scripts/fleet/*.force markers stay untouched; the tree is removed on every exit and the
# step logs stay next to it. Steps:
#   1. no committed scripts/fleet/*.force marker (a marker changes every fleet's dist);
#   2. bash -n and shellcheck of the campaign scripts and contention_sentinel_job.sh (a commit
#      without one fails), and the usage smoke of campaign_joint_node.sh and
#      campaign_verify_node.sh (no argument: usage, exit 2) and contention_sentinel_job.sh
#      (--help: Usage:, exit 0);
#   3. the cluster's prepare (the verify's: prepare_rpmbuild_<fleet>.sh --debug-build, vista
#      prepare_rpmbuild_dirs.sh) with a site conf whose server is pin-gate.invalid: autoreconf,
#      configure, make dist with the embedded static prefix, built from the pinned tarballs in
#      --src-cache (HPC_BUNDLE_SRC_CACHE, no download; default <workspace_root>/.build/src-static;
#      a commit whose build_static_bundle.sh lacks HPC_BUNDLE_SRC_CACHE fails);
#   4. the debug rpmbuild -ba (hpc_debug_build 1, as rpm_debug_shm_verify.sh RPM_BUILD=1 runs it)
#      and the release rpmbuild -ba (as campaign_node_run.sh runs it), both with
#      --define "hpc_release REL" (REL default: campaign_joint_node.sh's HPCS_RELEASE default at
#      the commit; --release "" builds the spec Release);
#   5. per RPM: rpm -qlp lists the daemon, the conf, the sysconfig file and the unit; the Release
#      is REL; rpm2cpio | cpio extracts ./etc/hpcperfstats/hpcperfstats.conf (PACKAGED_CONF=1)
#      with the site server; debug: the debug cadence (sample_freq_slow 60) and the
#      debug-verify capabilities stash; release: build-info capabilities with debug false and
#      the host's cpu_backend.
# RPMs are built for this host's arch; an aarch64 cluster (vista, horizon) gets a NOTE and an
# x86_64 build of its dist (cross_compile_test.sh covers aarch64 compilation).
# Last line: PIN GATE PASS <sha> (exit 0) or PIN GATE FAIL: <step> (exit 1); usage errors exit 2.
set -uo pipefail

usage() {
  echo "usage: $0 [--commit REV] [--release REL] [--src-cache DIR] stampede3|ls6|vista|horizon" >&2
  exit 2
}

fail() {
  echo "PIN GATE FAIL: $*"
  exit 1
}

readonly SITE_SERVER=pin-gate.invalid
# The scripts a visit runs or sources, and the sentinel job an operator submits (paths in
# monitor/).
readonly CAMPAIGN_SCRIPTS=(
  measurement/bin/campaign_joint_node.sh
  measurement/bin/campaign_node_run.sh
  measurement/bin/campaign_post_node.sh
  measurement/lib/visit_end.sh
  scripts/campaign_verify_node.sh
  scripts/rpm_debug_shm_verify.sh
  scripts/prepare_rpmbuild_dirs.sh
  scripts/prepare_rpmbuild_stampede3.sh
  scripts/prepare_rpmbuild_ls6.sh
  scripts/prepare_rpmbuild_horizon.sh
  measurement/bin/contention_sentinel_job.sh
)

# check_rpm debug|release: the content checks the visits rely on, for the RPM just built.
check_rpm() {
  local kind="$1" rpm list f relv conf
  rpm="$(compgen -G "${top}/RPMS/*/hpcperfstatsd-[0-9]*.rpm" | head -n 1)"
  test -n "${rpm}" || fail "${kind} RPM not built"
  list="$(rpm -qlp "${rpm}" 2>/dev/null)"
  for f in /usr/sbin/hpcperfstatsd /etc/hpcperfstats/hpcperfstats.conf /etc/sysconfig/hpcperfstatsd; do
    grep -qxF -- "${f}" <<<"${list}" || fail "${kind} RPM lacks ${f}"
  done
  grep -qE '/systemd/system/hpcperfstats\.service$' <<<"${list}" \
    || fail "${kind} RPM lacks the hpcperfstats.service unit"
  relv="$(rpm -qp --qf '%{RELEASE}' "${rpm}" 2>/dev/null)"
  case "${relv}" in
    "${rel}" | "${rel}".*) ;;
    *) test -z "${rel}" || fail "${kind} RPM Release ${relv} is not ${rel}" ;;
  esac
  conf="$(rpm2cpio "${rpm}" | cpio -i --quiet --to-stdout ./etc/hpcperfstats/hpcperfstats.conf \
    2>/dev/null)"
  test -n "${conf}" || fail "${kind} RPM packaged conf (PACKAGED_CONF)"
  grep -qxE "server[[:space:]]+${SITE_SERVER//./\\.}" <<<"${conf}" \
    || fail "${kind} RPM site conf overlay"
  if test "${kind}" = debug; then
    grep -qxE 'sample_freq_slow[[:space:]]+60' <<<"${conf}" \
      || fail "debug RPM conf lacks the debug cadence (sample_freq_slow 60)"
    grep -qE '"debug": *true' "${top}/debug-verify/monitor-build-capabilities.json" 2>/dev/null \
      || fail "debug RPM capabilities stash (debug-verify)"
  else
    f="${top}/build-info/monitor-build-capabilities.json"
    if ! grep -qE '"debug": *false' "${f}" 2>/dev/null \
      || ! grep -qE "\"cpu_backend\": *\"${backend}\"" "${f}"; then
      fail "release RPM build-info capabilities (debug false, cpu_backend ${backend})"
    fi
  fi
  echo "== ${kind} RPM ok: ${rpm##*/} Release ${relv}"
}

main() {
  local commit=HEAD rel="" rel_set=0 cache="" cluster="" prep node_arch
  while test $# -gt 0; do
    case "$1" in
      --commit | --release | --src-cache)
        test $# -ge 2 || usage
        case "$1" in
          --commit) commit="$2" ;;
          --release) rel="$2" rel_set=1 ;;
          --src-cache) cache="$2" ;;
        esac
        shift 2
        ;;
      stampede3 | ls6 | vista | horizon)
        test -z "${cluster}" || usage
        cluster="$1"
        shift
        ;;
      *) usage ;;
    esac
  done
  case "${cluster}" in
    stampede3 | ls6 | horizon) prep="prepare_rpmbuild_${cluster}.sh" node_arch=x86_64 ;;
    vista) prep=prepare_rpmbuild_dirs.sh node_arch=aarch64 ;;
    *) usage ;;
  esac
  test "${cluster}" != horizon || node_arch=aarch64

  local t0 mon_dir repo sha run s out src
  t0="$(date +%s)"
  mon_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  repo="$(git -C "${mon_dir}" rev-parse --show-toplevel 2>/dev/null)" || fail "not a git checkout"
  cache="${cache:-${repo}/../.build/src-static}"
  sha="$(git -C "${repo}" rev-parse -q --verify "${commit}^{commit}" 2>/dev/null)" \
    || fail "commit ${commit}"
  run="${repo}/test_runs/pin_gate/${sha:0:12}_${cluster}_$(date -u +%Y%m%dT%H%M%SZ)"
  tree="${run}/tree"
  mkdir -p "${tree}" || fail "cannot create ${tree}"
  trap 'rm -rf "${tree}"' EXIT
  echo "== pin gate ${sha} cluster=${cluster} logs=${run}"
  local host_arch
  host_arch="$(uname -m)"
  test "${host_arch}" = "${node_arch}" || echo "NOTE: ${cluster} nodes are ${node_arch}; this" \
    "host builds ${host_arch} RPMs of the same dist (cross_compile_test.sh covers ${node_arch})"
  case "${host_arch}" in
    x86_64) backend=x86 ;;
    *) backend=arm ;;
  esac

  mkdir -p "${tree}/HPCPerfStats"
  git -C "${repo}" archive --format=tar "${sha}" monitor | tar -x -C "${tree}/HPCPerfStats" \
    || fail "git archive ${sha}"
  git -C "${repo}" show "${sha}:.shellcheckrc" >"${tree}/HPCPerfStats/.shellcheckrc" 2>/dev/null \
    || rm -f "${tree}/HPCPerfStats/.shellcheckrc"
  cd "${tree}/HPCPerfStats/monitor" || fail "no monitor/ at ${sha}"

  src="$(compgen -G 'scripts/fleet/*.force' | head -n 1)"
  test -z "${src}" || fail "committed fleet marker ${src}"
  if test "${rel_set}" = 0; then
    # shellcheck disable=SC2016 # the sed pattern matches a literal ${HPCS_RELEASE:-...}
    rel="$(sed -n 's/.*HPCS_RELEASE="\${HPCS_RELEASE:-\([^}]*\)}".*/\1/p' \
      measurement/bin/campaign_joint_node.sh 2>/dev/null | head -n 1)"
    test -n "${rel}" || fail "no HPCS_RELEASE default in campaign_joint_node.sh (use --release)"
  fi
  echo "== Release ${rel:-<spec>}"

  for s in "${CAMPAIGN_SCRIPTS[@]}"; do
    test -f "${s}" || fail "missing ${s}"
    bash -n "${s}" >>"${run}/syntax.log" 2>&1 || fail "bash -n ${s}"
  done
  command -v shellcheck >/dev/null || fail "shellcheck not installed"
  shellcheck "${CAMPAIGN_SCRIPTS[@]}" >"${run}/shellcheck.log" 2>&1 \
    || fail "shellcheck (${run}/shellcheck.log)"
  for s in measurement/bin/campaign_joint_node.sh scripts/campaign_verify_node.sh; do
    out="$(timeout 60 bash "${s}" </dev/null 2>&1)"
    if test $? != 2 || ! grep -q 'usage:' <<<"${out}"; then
      fail "usage smoke ${s##*/}"
    fi
  done
  if ! out="$(timeout 60 bash measurement/bin/contention_sentinel_job.sh --help </dev/null 2>&1)" \
    || ! grep -q '^Usage:' <<<"${out}"; then
    fail "usage smoke contention_sentinel_job.sh"
  fi
  echo "== scripts ok (bash -n, shellcheck, usage)"

  test -d "${cache}" || fail "source cache ${cache} missing (--src-cache)"
  # An older bundle would ignore the cache and download.
  grep -q HPC_BUNDLE_SRC_CACHE scripts/build_static_bundle.sh 2>/dev/null \
    || fail "commit predates HPC_BUNDLE_SRC_CACHE (no offline build)"
  mkdir -p site
  echo "server ${SITE_SERVER}" >site/hpcperfstats.site.conf
  env -u HPCS_BUNDLE_FLEET -u HPCS_ALLOW_DEFAULT_BROKER -u SKIP_DEPS \
    HPC_BUNDLE_SRC_CACHE="${cache}" HPCS_RELEASE="${rel}" "./scripts/${prep}" --debug-build \
    </dev/null >"${run}/prepare.log" 2>&1 || fail "prepare (make dist)"
  s="$(compgen -G 'rpmbuild/SOURCES/hpcperfstats-*.tar.gz' | wc -l)"
  test "${s}" = 1 || fail "${s} dist tarballs in rpmbuild/SOURCES"
  echo "== prepare ok (${prep} --debug-build, make dist)"

  top="${PWD}/rpmbuild"
  local spec="${top}/SPECS/hpcperfstats.spec" rel_def=()
  test -z "${rel}" || rel_def=(--define "hpc_release ${rel}")
  rpmbuild -ba --define "_topdir ${top}" ${rel_def[@]+"${rel_def[@]}"} \
    --define "hpc_debug_build 1" "${spec}" </dev/null >"${run}/rpmbuild_debug.log" 2>&1 \
    || fail "debug rpmbuild"
  check_rpm debug
  rm -f "${top}"/RPMS/*/hpcperfstatsd-*.rpm
  rpmbuild -ba --define "_topdir ${top}" ${rel_def[@]+"${rel_def[@]}"} "${spec}" \
    </dev/null >"${run}/rpmbuild_release.log" 2>&1 || fail "release rpmbuild"
  check_rpm release

  echo "== pin gate took $(($(date +%s) - t0)) s"
  echo "PIN GATE PASS ${sha}"
}

main "$@"
