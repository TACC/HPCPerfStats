#!/usr/bin/env bash
# Static regression for scripts/rebuild_full_site.sh (no compose required).
set -euo pipefail

: "${USER:?USER must identify the static-test account}"
: "${TMPDIR:=/data/user/${USER}/tmp}"
[[ "${TMPDIR}" == /data/* ]] || {
  echo "static rebuild tests require TMPDIR under /data" >&2
  exit 1
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
FULL_SITE_SCRIPT="${SCRIPT_DIR}/rebuild_full_site.sh"
RUNTIME_ADAPTER="${SCRIPT_DIR}/lib/podman_runtime.sh"
HELPERS="${SCRIPT_DIR}/lib/compose_frontend_helpers.sh"
BAKE_FLAGS="${REPO_ROOT}/services-conf/bake_clang_flags.sh"

for path in "${FULL_SITE_SCRIPT}" "${RUNTIME_ADAPTER}" "${HELPERS}" "${BAKE_FLAGS}"; do
  if [[ ! -f "${path}" ]]; then
    echo "missing ${path}" >&2
    exit 1
  fi
done

if [[ -f "${SCRIPT_DIR}/pgo_lib.sh" ]]; then
  echo "pgo_lib.sh must be deleted (custom PGO removed)" >&2
  exit 1
fi
if [[ -f "${REPO_ROOT}/services-conf/pgo_clang_flags.sh" ]]; then
  echo "pgo_clang_flags.sh must be renamed/deleted (expect bake_clang_flags.sh)" >&2
  exit 1
fi

if ! bash -n "${FULL_SITE_SCRIPT}"; then
  echo "bash -n failed for rebuild_full_site.sh" >&2
  exit 1
fi
if ! bash -n "${BAKE_FLAGS}"; then
  echo "bash -n failed for bake_clang_flags.sh" >&2
  exit 1
fi
BIND_GUARD="${SCRIPT_DIR}/lib/compose_bind_volume_guard.sh"
if ! bash -n "${BIND_GUARD}"; then
  echo "bash -n failed for compose_bind_volume_guard.sh" >&2
  exit 1
fi
# shellcheck disable=SC2016  # literal $ text matched in script source
if ! grep -q 'source "${SCRIPT_DIR}/lib/compose_bind_volume_guard.sh"' "${FULL_SITE_SCRIPT}"; then
  echo "rebuild_full_site.sh must source compose_bind_volume_guard.sh" >&2
  exit 1
fi
if ! grep -q 'compose_bind_volumes_preflight' "${FULL_SITE_SCRIPT}" \
  || ! grep -q 'compose_bind_volumes_verify_mounted' "${FULL_SITE_SCRIPT}"; then
  echo "rebuild_full_site.sh must run the bind volume guard before and after up" >&2
  exit 1
fi

# PostgreSQL offenders must get their shutdown checkpoint, not podman's default-timeout SIGKILL.
# shellcheck disable=SC2016  # literal $ text matched in script source
if ! grep -q 'stop -t 3600 "${db_offenders\[@\]}"' "${BIND_GUARD}"; then
  echo "compose_bind_volumes_verify_mounted must stop db offenders with -t 3600" >&2
  exit 1
fi
# shellcheck disable=SC2016  # literal $ text matched in script source
if ! grep -q 'stop -t 3600 "${ctr}"' "${FULL_SITE_SCRIPT}" \
  || ! grep -q "ps -a --format '{{.Names}}')" "${FULL_SITE_SCRIPT}"; then
  echo "rebuild_full_site.sh must stop every host container on a db bind with -t 3600" >&2
  exit 1
fi
if grep -q 'hpcperfstats-db:latest .*_db_pg18' "${HELPERS}"; then
  echo "compose_ensure_local_stack_image_tags must alias hpcperfstats-db:guard1" >&2
  exit 1
fi

if ! grep -q '^verify_postgres_socket_shared() {' "${FULL_SITE_SCRIPT}" \
  || ! grep -q 'verify_postgres_socket_shared || rc=1' "${FULL_SITE_SCRIPT}" \
  || ! grep -q '/run/postgresql/.s.PGSQL.5432' "${FULL_SITE_SCRIPT}"; then
  echo "rebuild_full_site.sh must check web/pipeline see the shared db socket after up" >&2
  exit 1
fi

if ! grep -q 'podman_runtime.sh' "${FULL_SITE_SCRIPT}"; then
  echo "rebuild_full_site.sh must source podman_runtime.sh" >&2
  exit 1
fi
if grep -q 'pgo_lib.sh' "${FULL_SITE_SCRIPT}"; then
  echo "rebuild_full_site.sh must not source pgo_lib.sh" >&2
  exit 1
fi
if ! grep -q 'podman_runtime_require' "${FULL_SITE_SCRIPT}"; then
  echo "rebuild_full_site.sh must call podman_runtime_require" >&2
  exit 1
fi
# memory.high below memory.max throttled every new process in the pipeline cgroup
# (hpcperfstats04 2026-11-02: stat probe timed out, podman exec hung).
if grep -qE 'pipeline_memory_high|>[^#]*memory\.high' "${FULL_SITE_SCRIPT}"; then
  echo "rebuild_full_site.sh must leave pipeline memory.high at the default (max)" >&2
  exit 1
fi
if ! grep -q 'do not source' "${FULL_SITE_SCRIPT}"; then
  echo "rebuild_full_site.sh must refuse being sourced (exit kills login shell)" >&2
  exit 1
fi
if grep -q 'build_musl_gcc_toolchain_image' "${FULL_SITE_SCRIPT}"; then
  echo "rebuild_full_site.sh must not build musl GCC toolchain image" >&2
  exit 1
fi
if ! grep -q 'custom Clang host profiling was removed' "${FULL_SITE_SCRIPT}"; then
  echo "rebuild_full_site.sh must refuse legacy profile-phase / pgo flags" >&2
  exit 1
fi
if grep -qE 'PGO_PHASE|PGOROOT|pgo_profiles|LLVM_PROFILE_FILE' "${FULL_SITE_SCRIPT}"; then
  echo "rebuild_full_site.sh must not reference custom profile env/tokens" >&2
  exit 1
fi
if ! grep -q 'compose_ensure_local_stack_image_tags' "${FULL_SITE_SCRIPT}"; then
  echo "rebuild_full_site.sh must call compose_ensure_local_stack_image_tags" >&2
  exit 1
fi
if ! grep -q '^compose_ensure_local_stack_image_tags()' "${HELPERS}"; then
  echo "compose_frontend_helpers.sh must define compose_ensure_local_stack_image_tags" >&2
  exit 1
fi
if grep -A8 'compose_ensure_local_stack_image_tags()' "${HELPERS}" | grep -q 'IFS= read -r canonical alias'; then
  echo "compose_ensure_local_stack_image_tags: IFS= read with two vars merges canonical+alias (use read -r canonical alias)" >&2
  exit 1
fi
if grep -qE '"\$\{PODMAN_COMPOSE\[@\]\}" up -d --build|"\$\{PODMAN_COMPOSE\[@\]\}" up --build' "${FULL_SITE_SCRIPT}"; then
  echo "rebuild_full_site.sh must not use compose up --build" >&2
  exit 1
fi
if grep -qE '"\$\{PODMAN_COMPOSE\[@\]\}" up -d --force-recreate' "${FULL_SITE_SCRIPT}"; then
  echo "rebuild_full_site.sh must not use --force-recreate on up" >&2
  exit 1
fi
if ! grep -q 'up -d --no-build' "${FULL_SITE_SCRIPT}"; then
  echo "rebuild_full_site.sh must up -d --no-build after podman build" >&2
  exit 1
fi
if ! grep -q 'hpcperfstats_cpython_make_install' "${BAKE_FLAGS}"; then
  echo "bake_clang_flags.sh must define hpcperfstats_cpython_make_install" >&2
  exit 1
fi
if ! grep -q 'enable-optimizations' "${BAKE_FLAGS}"; then
  echo "bake_clang_flags.sh must keep --enable-optimizations helper" >&2
  exit 1
fi
if grep -qE 'fprofile-instr|PGO_PHASE|profile-opt|profile-gen-stamp' "${BAKE_FLAGS}"; then
  echo "bake_clang_flags.sh must not contain custom Clang PGO tokens" >&2
  exit 1
fi

# Deploy smoke: --no-tests parsed; --pre-deploy after preflight and before the
# build; the T0 unit after print_stack_summary and only past
# run_stack_up_and_verify || exit 1; never the site smoke directly.
if ! grep -qE '^    --no-tests\)$' "${FULL_SITE_SCRIPT}" \
  || ! grep -q 'NO_TESTS=1' "${FULL_SITE_SCRIPT}" \
  || ! grep -q -- '--no-tests  ' "${FULL_SITE_SCRIPT}"; then
  echo "rebuild_full_site.sh must parse and document --no-tests" >&2
  exit 1
fi
# shellcheck disable=SC2016  # literal $ text matched in script source
if ! grep -q 'DEPLOY_SMOKE="${REPO_ROOT}/tests/run_deploy_smoke.sh"' "${FULL_SITE_SCRIPT}"; then
  echo "rebuild_full_site.sh must call tests/run_deploy_smoke.sh" >&2
  exit 1
fi
if grep -q 'run_site_smoke.sh' "${FULL_SITE_SCRIPT}"; then
  echo "rebuild_full_site.sh must not reference run_site_smoke.sh (the deploy suite runs it)" >&2
  exit 1
fi
pre_order="$(awk '
  /^main\(\)/ { m = 1 }
  m && /^  preflight$/ { pre = NR }
  m && /^  deploy_smoke_decide$/ { dec = NR }
  m && /^  deploy_smoke_pre_deploy$/ { pd = NR }
  m && /^  compose_build_all_images$/ { b = NR }
  m && /^}$/ { exit }
  END { if (pre && pre < dec && dec < pd && pd < b) print "yes" }
' "${FULL_SITE_SCRIPT}")"
if [[ "${pre_order}" != "yes" ]]; then
  echo "rebuild_full_site.sh main must run preflight, deploy_smoke_decide, deploy_smoke_pre_deploy, then compose_build_all_images" >&2
  exit 1
fi
t0_order="$(awk '
  /^run_compose_up_and_summary\(\)/ { m = 1 }
  m && /^  run_stack_up_and_verify \|\| exit 1$/ { up = NR }
  m && /^  print_stack_summary$/ { sum = NR }
  m && /^  deploy_smoke_run_t0$/ { t0 = NR }
  m && /^}$/ { exit }
  END { if (up && up < sum && sum < t0) print "yes" }
' "${FULL_SITE_SCRIPT}")"
if [[ "${t0_order}" != "yes" ]]; then
  echo "rebuild_full_site.sh run_compose_up_and_summary must run deploy_smoke_run_t0 after run_stack_up_and_verify || exit 1 and print_stack_summary" >&2
  exit 1
fi
if [[ "$(grep -c '^  deploy_smoke_run_t0$' "${FULL_SITE_SCRIPT}")" != 1 ]]; then
  echo "rebuild_full_site.sh must call deploy_smoke_run_t0 exactly once" >&2
  exit 1
fi
# shellcheck disable=SC2016  # literal $ text matched in script source
if ! grep -q 'setsid -w "${DEPLOY_SMOKE_ARGV\[@\]}" &' "${FULL_SITE_SCRIPT}" \
  || ! grep -q 'trap deploy_smoke_on_interrupt INT HUP' "${FULL_SITE_SCRIPT}"; then
  echo "rebuild_full_site.sh must run systemd-run in its own session and trap INT/HUP while following" >&2
  exit 1
fi
# The two rebuild scripts carry the same deploy smoke block.
smoke_block() {
  awk '/^# Deploy smoke \(tests\/run_deploy_smoke.sh\)/ { on = 1 }
    on { print }
    on && /^deploy_smoke_run_t0\(\)/ { t0 = 1 }
    t0 && /^}$/ { exit }' "$1"
}
if [[ -z "$(smoke_block "${FULL_SITE_SCRIPT}")" ]] \
  || [[ "$(smoke_block "${FULL_SITE_SCRIPT}")" != "$(smoke_block "${SCRIPT_DIR}/rebuild_pipeline.sh")" ]]; then
  echo "rebuild_full_site.sh and rebuild_pipeline.sh deploy smoke blocks differ" >&2
  exit 1
fi

echo "test_rebuild_full_site.sh: All checks passed"
