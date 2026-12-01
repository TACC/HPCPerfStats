#!/usr/bin/env bash
# Static regression for scripts/rebuild_pipeline.sh (no compose required).
set -euo pipefail

: "${USER:?USER must identify the static-test account}"
: "${TMPDIR:=/data/user/${USER}/tmp}"
[[ "${TMPDIR}" == /data/* ]] || {
  echo "static rebuild tests require TMPDIR under /data" >&2
  exit 1
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PIPELINE_SCRIPT="${SCRIPT_DIR}/rebuild_pipeline.sh"
HELPERS="${SCRIPT_DIR}/lib/compose_frontend_helpers.sh"
FRONTEND_SCRIPT="${SCRIPT_DIR}/rebuild_frontend.sh"
RECREATE_SCRIPT="${SCRIPT_DIR}/recreate_web_pipeline.sh"
RUNTIME_ADAPTER="${SCRIPT_DIR}/lib/podman_runtime.sh"

if [[ ! -f "${PIPELINE_SCRIPT}" ]]; then
  echo "missing ${PIPELINE_SCRIPT}" >&2
  exit 1
fi

if [[ ! -f "${HELPERS}" ]]; then
  echo "missing ${HELPERS}" >&2
  exit 1
fi

if ! bash -n "${PIPELINE_SCRIPT}"; then
  echo "bash -n failed for rebuild_pipeline.sh" >&2
  exit 1
fi

if ! bash -n "${HELPERS}"; then
  echo "bash -n failed for compose_frontend_helpers.sh" >&2
  exit 1
fi

for script in "${FRONTEND_SCRIPT}" "${RECREATE_SCRIPT}"; do
  if ! bash -n "${script}"; then
    echo "bash -n failed for ${script}" >&2
    exit 1
  fi
done

if ! grep -q 'podman_runtime.sh' "${HELPERS}"; then
  echo "compose_frontend_helpers.sh must source podman_runtime.sh" >&2
  exit 1
fi
if ! grep -Eq 'HPCPERFSTATS_COMPOSE_PROJECT:=hpcperfstats([^-]|$)' "${HELPERS}"; then
  echo "rebuild helpers must default to the production compose project hpcperfstats" >&2
  exit 1
fi
if grep -Eq 'HPCPERFSTATS_COMPOSE_PROJECT:=hpcperfstats-(dev|test)' "${HELPERS}"; then
  echo "rebuild helpers must not default to isolated -dev/-test projects" >&2
  exit 1
fi
# shellcheck disable=SC2016  # literal $ text matched in script source
if ! grep -q '"${PODMAN_COMPOSE\[@\]}"' "${HELPERS}"; then
  echo "compose_frontend_helpers.sh must use the adapter PODMAN_COMPOSE command" >&2
  exit 1
fi
# shellcheck disable=SC2016  # literal $ text matched in script source
if ! grep -q '${HPCPERFSTATS_COMPOSE_PROJECT}_${service}_1' "${HELPERS}"; then
  echo "container cleanup names must follow the selected compose project" >&2
  exit 1
fi
# shellcheck disable=SC2016  # literal $ text matched in script source
if ! grep -q '${HPCPERFSTATS_COMPOSE_PROJECT}_${service}_tmp' "${HELPERS}"; then
  echo "temporary container cleanup names must follow the selected compose project" >&2
  exit 1
fi

for script in "${PIPELINE_SCRIPT}" "${FRONTEND_SCRIPT}" "${RECREATE_SCRIPT}"; do
  if ! grep -q 'podman_runtime_require' "${script}"; then
    echo "${script} must call podman_runtime_require" >&2
    exit 1
  fi
done

if [[ ! -f "${RUNTIME_ADAPTER}" ]]; then
  echo "missing leaf-2 runtime adapter: ${RUNTIME_ADAPTER}" >&2
  exit 1
fi
if ! grep -q 'HPCPERFSTATS_LOCAL_DATA_CONTRACT' "${RUNTIME_ADAPTER}"; then
  echo "podman_runtime.sh must gate /data layout behind LOCAL_DATA_CONTRACT" >&2
  exit 1
fi
if ! grep -Fq 'hpcperfstats)' "${RUNTIME_ADAPTER}"; then
  echo "podman_runtime.sh must allow production project hpcperfstats" >&2
  exit 1
fi
if ! grep -q 'HPCPERFSTATS_NETWORK_NAME=hpcperfstats_net' "${RUNTIME_ADAPTER}"; then
  echo "podman_runtime.sh must map production project to hpcperfstats_net" >&2
  exit 1
fi

if grep -Eq 'mktemp[[:space:]]+(-d[[:space:]]+)?(/tmp|~|\$\{?HOME)' \
  "${PIPELINE_SCRIPT}" "${FRONTEND_SCRIPT}" "${RECREATE_SCRIPT}" "${HELPERS}" "${BASH_SOURCE[0]}"; then
  echo "owned rebuild scripts must place host scratch under TMPDIR" >&2
  exit 1
fi

if grep -Eq '"\$\{PODMAN_COMPOSE\[@\]\}" ps[[:space:]]+(web|pipeline|proxy|rabbitmq|valkey|db)([[:space:]]|$)' \
  "${PIPELINE_SCRIPT}" "${RECREATE_SCRIPT}" "${HELPERS}"; then
  echo "podman-compose ps must not receive positional service arguments" >&2
  exit 1
fi

if ! grep -q 'compose_frontend_helpers.sh' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh must source compose_frontend_helpers.sh" >&2
  exit 1
fi

# memory.high below memory.max throttled every new process in the pipeline cgroup
# (hpcperfstats04 2026-11-02: stat probe timed out, podman exec hung).
if grep -qE 'pipeline_memory_high|>[^#]*memory\.high' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh must leave pipeline memory.high at the default (max)" >&2
  exit 1
fi

if ! grep -q 'hpcperfstats-pipeline-refresh' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh must use hpcperfstats-pipeline-refresh build target" >&2
  exit 1
fi

if ! grep -q 'build_web_image_with_target' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh must build via build_web_image_with_target" >&2
  exit 1
fi

if ! grep -q 'stop_and_remove_web_pipeline' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh must define stop_and_remove_web_pipeline" >&2
  exit 1
fi

if ! grep -q 'start_web_proxy_pipeline' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh must define start_web_proxy_pipeline" >&2
  exit 1
fi

# Bring-up contract: one adapter command, no --no-deps.
if ! grep -qE '"\$\{PODMAN_COMPOSE\[@\]\}" up -d web proxy pipeline' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh must run the adapter compose command for web proxy pipeline" >&2
  exit 1
fi

if grep -q 'up -d web proxy pipeline' "${PIPELINE_SCRIPT}" \
  && grep -qE 'up -d web proxy pipeline.*--no-deps|--no-deps.*up -d web proxy pipeline' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh must not pass --no-deps on up -d web proxy pipeline" >&2
  exit 1
fi

# Must take proxy down before web recreate.
if ! awk '
  /^stop_and_remove_web_pipeline\(\)/ { in_fn=1; next }
  /^[a-zA-Z_][a-zA-Z0-9_]*\(\)/ { if (in_fn) exit 1 }
  in_fn && /compose_podman_rm_service_containers proxy/ { found=1 }
  END { exit found ? 0 : 1 }
' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh must take proxy down before replacing web" >&2
  exit 1
fi

# Never stop/rm db, valkey, rabbitmq.
if grep -Eiq 'docker compose stop.*(valkey|rabbitmq|db_pg18)|compose_podman_rm_service_containers.*(valkey|rabbitmq)' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh must not stop/rm db, valkey, or rabbitmq" >&2
  exit 1
fi

# Must not rebuild the proxy image.
if grep -qE 'compose build[[:space:]].*proxy|proxy\.Dockerfile|podman build.*proxy' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh must not rebuild the proxy image" >&2
  exit 1
fi

# Must wait via compose network (web is not published on host :8000 by default).
if grep -q 'Waiting for web on host' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh must not wait on host-published web:8000" >&2
  exit 1
fi
if ! grep -q 'wait_for_web_http "http://web:8000/"' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh must wait via wait_for_web_http http://web:8000/ (compose network)" >&2
  exit 1
fi

# Default stop grace for pipeline/web is 30s (matches compose stop_grace_period).
# shellcheck disable=SC2016  # literal $ text matched in script source
if ! grep -q 'PIPELINE_STOP_TIMEOUT="${HPCPERFSTATS_PIPELINE_STOP_TIMEOUT:-480}"' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh default PIPELINE_STOP_TIMEOUT must be 480" >&2
  exit 1
fi
if ! grep -q 'pipeline_supervisor_shutdown.sh' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh must source pipeline_supervisor_shutdown.sh" >&2
  exit 1
fi
shutdown_before_stop="$(awk '
  /^stop_and_remove_web_pipeline\(\)/ { in_fn = 1 }
  in_fn && /pipeline_supervisor_shutdown$/ { call = NR }
  in_fn && /stop -t/ && /pipeline/ { stop = NR; exit }
  END { if (call && stop && call < stop) print "yes" }
' "${PIPELINE_SCRIPT}")"
if [[ "${shutdown_before_stop}" != "yes" ]]; then
  echo "stop_and_remove_web_pipeline must call pipeline_supervisor_shutdown before stop -t pipeline" >&2
  exit 1
fi
# shellcheck disable=SC2016  # literal $ text matched in script source
if ! grep -q 'WEB_STOP_TIMEOUT="${HPCPERFSTATS_WEB_STOP_TIMEOUT:-30}"' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh default WEB_STOP_TIMEOUT must be 30" >&2
  exit 1
fi

COMPOSE_YAML="${SCRIPT_DIR}/../docker-compose.defaults.yaml"
if ! grep -q 'HPCPERFSTATS_PIPELINE_STOP_GRACE:-480s' "${COMPOSE_YAML}"; then
  echo "docker-compose.defaults.yaml pipeline stop_grace_period default must be 480s" >&2
  exit 1
fi
if ! grep -q 'HPCPERFSTATS_WEB_STOP_GRACE:-30s' "${COMPOSE_YAML}"; then
  echo "docker-compose.defaults.yaml web stop_grace_period default must be 30s" >&2
  exit 1
fi

# Build must happen before stop (stack stays up during image build).
build_call="$(awk '/^main\(\)/ {m=1} m && /build_pipeline_image/ {print NR; exit}' "${PIPELINE_SCRIPT}")"
stop_call="$(awk '/^main\(\)/ {m=1} m && /stop_and_remove_web_pipeline/ {print NR; exit}' "${PIPELINE_SCRIPT}")"
if [[ -z "${build_call}" || -z "${stop_call}" || "${build_call}" -ge "${stop_call}" ]]; then
  echo "rebuild_pipeline.sh main must build_pipeline_image before stop_and_remove_web_pipeline (build ${build_call:-?}, stop ${stop_call:-?})" >&2
  exit 1
fi

# Stop order: pipeline before web.
pipe_stop="$(grep -n 'stop -t.*pipeline' "${PIPELINE_SCRIPT}" | head -n 1 | cut -d: -f1)"
web_stop="$(grep -n 'stop -t.*web' "${PIPELINE_SCRIPT}" | head -n 1 | cut -d: -f1)"
if [[ -z "${pipe_stop}" || -z "${web_stop}" || "${pipe_stop}" -ge "${web_stop}" ]]; then
  echo "rebuild_pipeline.sh must stop pipeline before web" >&2
  exit 1
fi

if grep -Eiq '\bnpm ci\b|\bnpm run build\b' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh must not invoke npm" >&2
  exit 1
fi

if ! grep -q 'trap cleanup EXIT' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh must trap cleanup EXIT" >&2
  exit 1
fi

if ! grep -q 'cleanup_pipeline_rebuild_scratch' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh must call cleanup_pipeline_rebuild_scratch" >&2
  exit 1
fi

# Deploy smoke: --no-tests parsed; --pre-deploy before the build; the T0 unit
# after the post-rebuild frontend checks; never the site smoke directly.
if ! grep -qE '^    --no-tests\)$' "${PIPELINE_SCRIPT}" \
  || ! grep -q 'NO_TESTS=1' "${PIPELINE_SCRIPT}" \
  || ! grep -q -- '--no-tests  ' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh must parse and document --no-tests" >&2
  exit 1
fi
# shellcheck disable=SC2016  # literal $ text matched in script source
if ! grep -q 'DEPLOY_SMOKE="${REPO_ROOT}/tests/run_deploy_smoke.sh"' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh must call tests/run_deploy_smoke.sh" >&2
  exit 1
fi
if grep -q 'run_site_smoke.sh' "${PIPELINE_SCRIPT}" "${RECREATE_SCRIPT}"; then
  echo "rebuild_pipeline.sh / recreate_web_pipeline.sh must not reference run_site_smoke.sh (the deploy suite runs it)" >&2
  exit 1
fi
if ! grep -q 'tests/run_deploy_smoke.sh' "${RECREATE_SCRIPT}"; then
  echo "recreate_web_pipeline.sh must hint at tests/run_deploy_smoke.sh" >&2
  exit 1
fi
if ! grep -q -- '--pipeline-stop-timeout S Timeout for compose stop pipeline (default 480)' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh help must give the 480 s PIPELINE_STOP_TIMEOUT default" >&2
  exit 1
fi
smoke_order="$(awk '
  /^main\(\)/ { m = 1 }
  m && /^  preflight$/ { pre = NR }
  m && /^  deploy_smoke_decide$/ { dec = NR }
  m && /^  deploy_smoke_pre_deploy$/ { pd = NR }
  m && /^  build_pipeline_image$/ { b = NR }
  m && /STATIC_ROOT\/frontend \(post-rebuild\)/ { v = NR }
  m && /^  deploy_smoke_run_t0$/ { t0 = NR }
  m && /^}$/ { exit }
  END { if (pre < dec && dec < pd && pd < b && b < v && v < t0) print "yes" }
' "${PIPELINE_SCRIPT}")"
if [[ "${smoke_order}" != "yes" ]]; then
  echo "rebuild_pipeline.sh main must run preflight, deploy_smoke_decide, deploy_smoke_pre_deploy, the build, the post-rebuild frontend check, then deploy_smoke_run_t0" >&2
  exit 1
fi
if [[ "$(grep -c '^  deploy_smoke_run_t0$' "${PIPELINE_SCRIPT}")" != 1 ]]; then
  echo "rebuild_pipeline.sh must call deploy_smoke_run_t0 exactly once" >&2
  exit 1
fi
# shellcheck disable=SC2016  # literal $ text matched in script source
if ! grep -q 'setsid -w "${DEPLOY_SMOKE_ARGV\[@\]}" &' "${PIPELINE_SCRIPT}" \
  || ! grep -q 'trap deploy_smoke_on_interrupt INT HUP' "${PIPELINE_SCRIPT}"; then
  echo "rebuild_pipeline.sh must run systemd-run in its own session and trap INT/HUP while following" >&2
  exit 1
fi

if ! grep -q 'compose_frontend_helpers.sh' "${FRONTEND_SCRIPT}"; then
  echo "rebuild_frontend.sh must source compose_frontend_helpers.sh" >&2
  exit 1
fi

# shellcheck source=lib/compose_frontend_helpers.sh
source "${HELPERS}"
if ! declare -F build_web_image_with_target >/dev/null; then
  echo "build_web_image_with_target must be defined" >&2
  exit 1
fi
if ! declare -F cleanup_pipeline_rebuild_scratch >/dev/null; then
  echo "cleanup_pipeline_rebuild_scratch must be defined" >&2
  exit 1
fi

scratch_root="$(mktemp -d "${TMPDIR:?TMPDIR must be set}/hps-test-pipeline-rebuild-scratch.XXXXXX")"
scratch_cleanup() { rm -rf "${scratch_root}"; }
trap scratch_cleanup EXIT

mkdir -p "${scratch_root}/keep/.build/pipeline-rebuild-frontend/machine"
echo "spa" >"${scratch_root}/keep/.build/pipeline-rebuild-frontend/machine/index.html"
echo "monitor-prefix" >"${scratch_root}/keep/.build/keep-me"
touch "${scratch_root}/keep/backup.tar"
restore_dir="${scratch_root}/keep/restore-parent/hps-pipeline-frontend-restore.abc123"
mkdir -p "${restore_dir}"
echo "restore" >"${restore_dir}/file"

cleanup_pipeline_rebuild_scratch \
  "${scratch_root}/keep/.build/pipeline-rebuild-frontend" \
  "${scratch_root}/keep/backup.tar" \
  "${restore_dir}"

if [[ -e "${scratch_root}/keep/.build/pipeline-rebuild-frontend" ]]; then
  echo "cleanup must remove .build/pipeline-rebuild-frontend" >&2
  exit 1
fi
if [[ ! -f "${scratch_root}/keep/.build/keep-me" ]]; then
  echo "cleanup must keep sibling .build contents" >&2
  exit 1
fi

echo "test_rebuild_pipeline.sh: all checks passed"
