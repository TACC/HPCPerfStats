#!/usr/bin/env bash
# Rebuild the shared hpcperfstats image (Python/pipeline; no npm), then recreate
# web + pipeline. Leaves db, db_pg18, valkey, rabbitmq alone. Does NOT rebuild the proxy
# image — proxy is taken down, then restored via ``up -d web proxy pipeline``.
#
# Flow (minimize downtime — build while old containers keep running):
#   1. Preserve live STATIC_ROOT/frontend into the build context (web still up)
#   2. Build --target hpcperfstats-pipeline-refresh (stack still up on old image)
#   3. Stop pipeline (then save its log and last-exit records) + web; down proxy
#   4. Remove web + pipeline (+ proxy) containers
#   5. docker compose up -d web proxy pipeline  (new image)
#   6. Deploy smoke T0 (root, unless --no-tests): tests/run_deploy_smoke.sh
#      in a systemd-run unit the rebuild follows (--pre-deploy runs first,
#      before the build)
#
# Usage (from the git checkout that contains docker-compose.yaml):
#   ./scripts/rebuild_pipeline.sh
#   ./scripts/rebuild_pipeline.sh --dry-run
#   ./scripts/rebuild_pipeline.sh --build-only
#   ./scripts/rebuild_pipeline.sh --no-start
#   ./scripts/rebuild_pipeline.sh --no-tests
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
# shellcheck source=lib/compose_frontend_helpers.sh
source "${SCRIPT_DIR}/lib/compose_frontend_helpers.sh"
# shellcheck source=lib/pipeline_supervisor_shutdown.sh
source "${SCRIPT_DIR}/lib/pipeline_supervisor_shutdown.sh"
# shellcheck source=lib/rabbitmq_disk_limit.sh
source "${SCRIPT_DIR}/lib/rabbitmq_disk_limit.sh"

PIPELINE_BUILD_TARGET="hpcperfstats-pipeline-refresh"
PRESERVE_FRONTEND_DIR="${REPO_ROOT}/.build/pipeline-rebuild-frontend"
FRONTEND_BACKUP_TAR=""
FRONTEND_RESTORE_DIR=""
_PIPELINE_REBUILD_CLEANUP_DONE=0
PIPELINE_STOP_TIMEOUT="${HPCPERFSTATS_PIPELINE_STOP_TIMEOUT:-480}"
WEB_STOP_TIMEOUT="${HPCPERFSTATS_WEB_STOP_TIMEOUT:-30}"
PROXY_STOP_TIMEOUT="${HPCPERFSTATS_PROXY_STOP_TIMEOUT:-30}"
WEB_WAIT_TIMEOUT="${HPCPERFSTATS_WEB_WAIT_TIMEOUT:-600}"

DRY_RUN=0
BUILD_ONLY=0
NO_START=0
SKIP_FRONTEND_VERIFY=0
NO_TESTS=0

usage() {
  cat <<'EOF'
Usage: scripts/rebuild_pipeline.sh [options]

Rebuild the shared hpcperfstats image (Python only, no npm) while the stack
stays up, then cut over: down proxy / web / pipeline and

  docker compose up -d web proxy pipeline

Leaves db / db_pg18 / valkey / rabbitmq running. Does not rebuild the proxy image.
It restarts web and pipeline, which write to db: during a PostgreSQL 18 migration,
a run after the relational copy makes scripts/pg18_write_primary_marker.sh refuse
the cutover until the copy is redone.
Leaves pipeline cgroup memory.high at the default (max).

After the pipeline stop and before its container is removed, the old pipeline's
evidence is saved read-only in test_runs/previous_pipeline_capture/:
pipeline_previous.log (podman logs --timestamps --since PREVIOUS_PIPELINE_LOG_SINCE)
and previous_last_exit/<daemon>.json (podman cp of each daemon's
.<daemon>_last_exit.json; archive_dir is read from the pipeline before
supervisorctl shutdown). A failure only warns. The deploy smoke moves both
into test_runs/deploy_smoke/<deploy_id>/ before T0.

IMPORTANT: This does NOT ship SPA/OpenAPI/Orval fixes. After frontend changes run:
  ./scripts/rebuild_frontend.sh

Options:
  --dry-run                 Print planned steps only
  --build-only              Preserve frontend + build image; do not stop/start
  --no-start                Build + stop; skip compose up
  --skip-frontend-verify    Skip live SPA shell / fingerprint checks (dev only)
  --no-tests                Do not run the deploy smoke (see below)
  --pipeline-stop-timeout S Timeout for compose stop pipeline (default 480)
  Env HPCPERFSTATS_WEB_STOP_TIMEOUT    Grace for stop web (default 30)
  Env HPCPERFSTATS_PROXY_STOP_TIMEOUT  Grace for proxy down (default 30)
  -h, --help                Show this help

Deploy smoke (root only; skipped by --no-tests, --build-only, --no-start;
--dry-run prints the commands): before the build,
tests/run_deploy_smoke.sh --pre-deploy stops earlier deploys' smoke timers
and units and, on a terminal, asks once for the operator API key to store
the non-staff test key. After the stack is up, T0 runs as the systemd unit
hpcperfstats-deploy-smoke-<deploy_id>-t0 (it waits until about 15 min after
the pipeline start) and the rebuild follows its journal. Ctrl-C or an ssh
drop stops only the display; the unit finishes T0 and schedules T1 / T2.
Results: tests/run_deploy_smoke.sh --status. The exit status of this script
reflects the rebuild only, never the smoke.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --build-only)
      BUILD_ONLY=1
      shift
      ;;
    --no-start)
      NO_START=1
      shift
      ;;
    --no-web)
      echo "rebuild_pipeline.sh: --no-web removed; web must be cycled with the shared image" >&2
      exit 2
      ;;
    --skip-frontend-verify)
      SKIP_FRONTEND_VERIFY=1
      shift
      ;;
    --no-tests)
      NO_TESTS=1
      shift
      ;;
    --pipeline-stop-timeout)
      shift
      PIPELINE_STOP_TIMEOUT="${1:?--pipeline-stop-timeout requires seconds}"
      shift
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      echo "rebuild_pipeline.sh: unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

run_cmd() {
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[dry-run] $*"
    return 0
  fi
  "$@"
}

preflight() {
  podman_runtime_require
  if [[ ! -f "${REPO_ROOT}/docker-compose.yaml" ]]; then
    echo "rebuild_pipeline.sh: docker-compose.yaml not found under ${REPO_ROOT}" >&2
    exit 1
  fi
  if [[ ! -f "${REPO_ROOT}/services-conf/pipeline_web.Dockerfile" ]]; then
    echo "rebuild_pipeline.sh: pipeline_web.Dockerfile not found under ${REPO_ROOT}" >&2
    exit 1
  fi
  cd "${REPO_ROOT}"
  local svc
  for svc in web pipeline; do
    if ! "${PODMAN_COMPOSE[@]}" config --services 2>/dev/null | grep -qx "${svc}"; then
      echo "rebuild_pipeline.sh: compose stack has no ${svc} service" >&2
      exit 1
    fi
  done
}

capture_live_frontend_fingerprint() {
  LIVE_FRONTEND_FINGERPRINT="$(
    fingerprint_in_container web "${CONTAINER_STATIC_ROOT_FRONTEND}/machine/index.html"
  )"
  echo "Live STATIC_ROOT fingerprint (pre-rebuild): ${LIVE_FRONTEND_FINGERPRINT}"
  [[ "${LIVE_FRONTEND_FINGERPRINT}" =~ ^[0-9a-f]{64}$ ]] || {
    echo "rebuild_pipeline.sh: cannot fingerprint live frontend; drift restore would be a no-op" >&2
    exit 1
  }
}

verify_live_frontend_ready() {
  if [[ "${SKIP_FRONTEND_VERIFY}" -eq 1 ]]; then
    echo "WARN: skipping live frontend verification (--skip-frontend-verify)" >&2
    return 0
  fi
  if ! web_service_running; then
    echo "rebuild_pipeline.sh: web is not running; cannot preserve live frontend" >&2
    echo "Start web first, or pass --skip-frontend-verify." >&2
    exit 1
  fi
  verify_spa_shells_via_compose \
    "${CONTAINER_STATIC_ROOT_FRONTEND}" \
    "STATIC_ROOT/frontend (pre-rebuild)"
  capture_live_frontend_fingerprint
}

backup_live_frontend_volume() {
  FRONTEND_BACKUP_TAR="$(mktemp "${TMPDIR}/hps-pipeline-frontend-backup.XXXXXX.tar")"
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[dry-run] would backup ${CONTAINER_STATIC_ROOT_FRONTEND} to ${FRONTEND_BACKUP_TAR}"
    return 0
  fi
  echo "Backing up live frontend volume to ${FRONTEND_BACKUP_TAR} ..."
  "${PODMAN_COMPOSE[@]}" exec -T web bash -lc \
    "tar -C '${CONTAINER_STATIC_ROOT_FRONTEND}' -cf /run/hps-pipeline-frontend-backup.tar ."
  local container_ref
  container_ref="$(web_container_ref)"
  if podman_cli_available; then
    "${PODMAN[@]}" cp "${container_ref}":/run/hps-pipeline-frontend-backup.tar "${FRONTEND_BACKUP_TAR}"
  else
    echo "rebuild_pipeline.sh: cannot backup frontend volume from web container" >&2
    exit 1
  fi
  "${PODMAN_COMPOSE[@]}" exec -T web bash -lc "rm -f /run/hps-pipeline-frontend-backup.tar" || true
}

preserve_frontend_for_build() {
  echo "Extracting live frontend into ${PRESERVE_FRONTEND_DIR} for Podman build ..."
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[dry-run] would populate ${PRESERVE_FRONTEND_DIR} from web:${CONTAINER_STATIC_ROOT_FRONTEND}"
    return 0
  fi
  extract_container_dir_to_host \
    "${CONTAINER_STATIC_ROOT_FRONTEND}" \
    "${PRESERVE_FRONTEND_DIR}"
  verify_spa_shells "${PRESERVE_FRONTEND_DIR}" "pipeline-rebuild preserve dir"
}

restore_frontend_volume_if_drifted() {
  if [[ "${SKIP_FRONTEND_VERIFY}" -eq 1 ]]; then
    return 0
  fi
  if [[ -z "${FRONTEND_BACKUP_TAR:-}" || ! -f "${FRONTEND_BACKUP_TAR}" ]]; then
    return 0
  fi
  local post_fp
  post_fp="$(fingerprint_in_container web "${CONTAINER_STATIC_ROOT_FRONTEND}/machine/index.html")"
  if [[ "${post_fp}" == "${LIVE_FRONTEND_FINGERPRINT}" ]]; then
    echo "Post-start frontend fingerprint unchanged (${post_fp})"
    return 0
  fi
  echo "WARN: collectstatic changed frontend fingerprint (${LIVE_FRONTEND_FINGERPRINT} -> ${post_fp}); restoring backup volume ..."
  FRONTEND_RESTORE_DIR="$(mktemp -d "${TMPDIR}/hps-pipeline-frontend-restore.XXXXXX")"
  tar -xf "${FRONTEND_BACKUP_TAR}" -C "${FRONTEND_RESTORE_DIR}"
  copy_tree_into_container_from_dir \
    "${FRONTEND_RESTORE_DIR}" \
    "${CONTAINER_STATIC_ROOT_FRONTEND}" \
    "${FRONTEND_RESTORE_DIR}/machine/index.html"
  rm -rf "${FRONTEND_RESTORE_DIR}"
  FRONTEND_RESTORE_DIR=""
  post_fp="$(fingerprint_in_container web "${CONTAINER_STATIC_ROOT_FRONTEND}/machine/index.html")"
  if [[ "${post_fp}" != "${LIVE_FRONTEND_FINGERPRINT}" ]]; then
    echo "rebuild_pipeline.sh: frontend restore failed (expected ${LIVE_FRONTEND_FINGERPRINT}, got ${post_fp})" >&2
    return 1
  fi
  echo "Restored live frontend volume fingerprint: ${post_fp}"
}

wait_for_web_ready() {
  # Host does not publish web:8000 by default (proxy :80/:443 only).
  # Probe via compose network DNS from inside the web container.
  wait_for_web_http "http://web:8000/" "${WEB_WAIT_TIMEOUT}"
}

build_pipeline_image() {
  echo "Building image target=${PIPELINE_BUILD_TARGET} (no npm; no proxy rebuild) ..."
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[dry-run] would build image target=${PIPELINE_BUILD_TARGET}"
    return 0
  fi
  build_web_image_with_target "${PIPELINE_BUILD_TARGET}"
}

# Stop/rm pipeline + web; always down proxy (no proxy image rebuild).
# Never touch db / valkey / rabbitmq.
stop_and_remove_web_pipeline() {
  echo "Leaving db / valkey / rabbitmq running. Not rebuilding proxy image."
  echo "Shutting down pipeline supervisord ..."
  previous_pipeline_resolve_archive_dir
  pipeline_supervisor_shutdown
  echo "Stopping pipeline (grace ${PIPELINE_STOP_TIMEOUT}s) ..."
  run_cmd "${PODMAN_COMPOSE[@]}" stop -t "${PIPELINE_STOP_TIMEOUT}" pipeline || true
  echo "Saving the previous pipeline log and last-exit records ..."
  previous_pipeline_capture
  echo "Stopping web (grace ${WEB_STOP_TIMEOUT}s) ..."
  run_cmd "${PODMAN_COMPOSE[@]}" stop -t "${WEB_STOP_TIMEOUT}" web || true

  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[dry-run] would down proxy, then rm web+pipeline+proxy"
    return 0
  fi

  echo "Taking proxy down ..."
  "${PODMAN_COMPOSE[@]}" stop -t "${PROXY_STOP_TIMEOUT}" proxy >/dev/null 2>&1 || true
  compose_podman_rm_service_containers proxy

  echo "Removing web + pipeline containers ..."
  compose_podman_rm_service_containers web pipeline
}

# Proxy is already down. One detached up for web, proxy, and pipeline.
start_web_proxy_pipeline() {
  echo "Starting web, proxy, and pipeline: docker compose up -d web proxy pipeline"
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[dry-run] docker compose up -d web proxy pipeline"
    return 0
  fi
  cd "${REPO_ROOT}"
  "${PODMAN_COMPOSE[@]}" up -d web proxy pipeline
}

# Deploy smoke (tests/run_deploy_smoke.sh). Only that script is called; it
# runs the site, sync_timedb, listend and update_metrics parts itself.
DEPLOY_SMOKE="${REPO_ROOT}/tests/run_deploy_smoke.sh"
DEPLOY_SMOKE_ID_RE='^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}$'
# Lets journald hand the unit's last lines to the follower before it is killed.
DEPLOY_SMOKE_JOURNAL_DRAIN_S=2
DEPLOY_SMOKE_STATE=off
DEPLOY_SMOKE_UNIT=""
DEPLOY_SMOKE_ID=""
DEPLOY_SMOKE_FOLLOW_PID=""
DEPLOY_SMOKE_INTERRUPTED=0
DEPLOY_SMOKE_ARGV=()
# Evidence of how the replaced pipeline ended: saved after its stop and before
# its container is removed (removal deletes its log; the new daemons overwrite
# the last-exit records at boot), staged here and moved into the new deploy dir
# before T0. PREVIOUS_PIPELINE_CAPTURED marks a stage this run wrote.
PREVIOUS_PIPELINE_STAGE="${REPO_ROOT}/test_runs/previous_pipeline_capture"
PREVIOUS_PIPELINE_CAPTURED=0
PREVIOUS_PIPELINE_LOG_SINCE=30m
PREVIOUS_PIPELINE_CAPTURE_TIMEOUT_S=300
PREVIOUS_PIPELINE_DAEMONS=(sync_timedb listend update_metrics)
PREVIOUS_PIPELINE_ARCHIVE_DIR=

# Decide once, before the build, whether the deploy smoke runs (state run,
# dry-run or off). A missing precondition prints its one WARN here.
deploy_smoke_decide() {
  local tool
  if [[ "${NO_TESTS}" -eq 1 || "${BUILD_ONLY}" -eq 1 || "${NO_START}" -eq 1 ]]; then
    DEPLOY_SMOKE_STATE=off
    return 0
  fi
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    DEPLOY_SMOKE_STATE=dry-run
    return 0
  fi
  if [[ "$(id -u)" != 0 ]]; then
    echo "WARN: deploy smoke skipped: not root (run tests/run_deploy_smoke.sh as root later)" >&2
    return 0
  fi
  if [[ ! -x "${DEPLOY_SMOKE}" ]]; then
    echo "WARN: deploy smoke skipped: ${DEPLOY_SMOKE} is missing or not executable" >&2
    return 0
  fi
  for tool in systemd-run journalctl setsid; do
    if ! command -v "${tool}" >/dev/null 2>&1; then
      echo "WARN: deploy smoke skipped: ${tool} not found on PATH" >&2
      return 0
    fi
  done
  DEPLOY_SMOKE_STATE=run
}

# Before the build, while the old stack still serves: stop earlier deploys'
# smoke timers and units and mint the non-staff test key when none is stored
# (asks for the operator API key on a terminal).
deploy_smoke_pre_deploy() {
  local rc=0
  case "${DEPLOY_SMOKE_STATE}" in
    dry-run)
      echo "[dry-run] ${DEPLOY_SMOKE} --pre-deploy"
      return 0
      ;;
    run) ;;
    *) return 0 ;;
  esac
  echo "Deploy smoke: stopping earlier deploys' smoke units (run_deploy_smoke.sh --pre-deploy) ..."
  "${DEPLOY_SMOKE}" --pre-deploy || rc=$?
  if [[ "${rc}" -ne 0 ]]; then
    echo "WARN: run_deploy_smoke.sh --pre-deploy exited ${rc}; the rebuild continues" >&2
  fi
}

deploy_smoke_set_t0_argv() {
  DEPLOY_SMOKE_UNIT="hpcperfstats-deploy-smoke-$1-t0"
  DEPLOY_SMOKE_ARGV=(
    systemd-run --wait --collect -p User=root --setenv=HOME=/root
    "--setenv=PATH=${PATH}" "--unit=${DEPLOY_SMOKE_UNIT}"
    "${DEPLOY_SMOKE}" --from-rebuild --deploy-id "$1"
  )
}

deploy_smoke_stop_follow() {
  if [[ -n "${DEPLOY_SMOKE_FOLLOW_PID}" ]]; then
    kill "${DEPLOY_SMOKE_FOLLOW_PID}" 2>/dev/null || true
    wait "${DEPLOY_SMOKE_FOLLOW_PID}" 2>/dev/null || true
    DEPLOY_SMOKE_FOLLOW_PID=""
  fi
}

deploy_smoke_print_status_hint() {
  echo "Deploy smoke results (root): tests/run_deploy_smoke.sh --status --deploy-id ${DEPLOY_SMOKE_ID}"
  echo "Suite summary: ${REPO_ROOT}/test_runs/deploy_smoke/${DEPLOY_SMOKE_ID}/suite.md"
}

# While the old pipeline still runs: its archive_dir from the baked INI, where
# the daemons keep .<daemon>_last_exit.json (empty when the exec fails).
previous_pipeline_resolve_archive_dir() {
  local name="${HPCPERFSTATS_COMPOSE_PROJECT}_pipeline_1"
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[dry-run] (not executed) podman exec ${name} python3 -c <conf_parser.get_archive_dir_path()>"
    return 0
  fi
  PREVIOUS_PIPELINE_ARCHIVE_DIR="$(timeout "${PREVIOUS_PIPELINE_CAPTURE_TIMEOUT_S}" \
    "${PODMAN[@]}" exec "${name}" python3 -c \
    'from hpcperfstats.dbload.lib.conf_parser import get_archive_dir_path as g; print(g())' \
    2>/dev/null)" || PREVIOUS_PIPELINE_ARCHIVE_DIR=
}

# After the old pipeline stopped, before its container is removed: read-only
# copies of its last PREVIOUS_PIPELINE_LOG_SINCE of log (timestamped) and the
# daemons' last-exit records into PREVIOUS_PIPELINE_STAGE (replacing an earlier
# one). Evidence only: every failure is a WARN and the rebuild continues.
previous_pipeline_capture() {
  local name="${HPCPERFSTATS_COMPOSE_PROJECT}_pipeline_1" stage="${PREVIOUS_PIPELINE_STAGE}" daemon
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[dry-run] (not executed) podman logs --timestamps --since ${PREVIOUS_PIPELINE_LOG_SINCE} ${name} > ${stage}/pipeline_previous.log"
    echo "[dry-run] (not executed) podman cp ${name}:<archive_dir>/.<daemon>_last_exit.json ${stage}/previous_last_exit/<daemon>.json (${PREVIOUS_PIPELINE_DAEMONS[*]})"
    return 0
  fi
  rm -rf -- "${stage}"
  PREVIOUS_PIPELINE_CAPTURED=1
  if ! "${PODMAN[@]}" container exists "${name}" 2>/dev/null; then
    echo "${0##*/}: no ${name} container; no previous pipeline evidence to save"
    return 0
  fi
  if ! mkdir -p -- "${stage}" || ! chmod 700 -- "${stage}" \
    || ! mkdir -- "${stage}/previous_last_exit"; then
    echo "WARN: cannot create ${stage}; previous pipeline evidence not saved" >&2
    return 0
  fi
  if ! timeout "${PREVIOUS_PIPELINE_CAPTURE_TIMEOUT_S}" "${PODMAN[@]}" logs --timestamps \
    --since "${PREVIOUS_PIPELINE_LOG_SINCE}" "${name}" >"${stage}/pipeline_previous.log" 2>&1; then
    echo "WARN: podman logs ${name} failed; ${stage}/pipeline_previous.log not saved" >&2
    rm -f -- "${stage}/pipeline_previous.log"
  fi
  if [[ -z "${PREVIOUS_PIPELINE_ARCHIVE_DIR}" ]]; then
    echo "WARN: archive_dir of ${name} unknown; last-exit records not saved" >&2
  else
    for daemon in "${PREVIOUS_PIPELINE_DAEMONS[@]}"; do
      timeout "${PREVIOUS_PIPELINE_CAPTURE_TIMEOUT_S}" "${PODMAN[@]}" cp \
        "${name}:${PREVIOUS_PIPELINE_ARCHIVE_DIR}/.${daemon}_last_exit.json" \
        "${stage}/previous_last_exit/${daemon}.json" >/dev/null 2>&1 \
        || echo "WARN: podman cp of ${name} .${daemon}_last_exit.json failed; not saved" >&2
    done
  fi
  echo "${0##*/}: previous pipeline evidence in ${stage} (a part not saved is warned above)"
}

# Before T0: move this run's PREVIOUS_PIPELINE_STAGE into the new deploy dir
# (mode 700, made as run_deploy_smoke.sh makes it) so the digest lists it.
# Failures warn and leave the files in the stage.
deploy_smoke_adopt_previous_pipeline() {
  local dir="${REPO_ROOT}/test_runs/deploy_smoke/${DEPLOY_SMOKE_ID}" entry
  [[ "${PREVIOUS_PIPELINE_CAPTURED}" -eq 1 && -d "${PREVIOUS_PIPELINE_STAGE}" ]] || return 0
  if ! mkdir -p -- "${dir%/*}" || { [[ ! -d "${dir}" ]] && ! mkdir -m 700 -- "${dir}"; }; then
    echo "WARN: cannot create ${dir}; previous pipeline evidence stays in ${PREVIOUS_PIPELINE_STAGE}" >&2
    return 0
  fi
  for entry in pipeline_previous.log previous_last_exit; do
    [[ -e "${PREVIOUS_PIPELINE_STAGE}/${entry}" ]] || continue
    mv -T -- "${PREVIOUS_PIPELINE_STAGE}/${entry}" "${dir}/${entry}" \
      || echo "WARN: cannot move ${PREVIOUS_PIPELINE_STAGE}/${entry} into ${dir}" >&2
  done
  rmdir -- "${PREVIOUS_PIPELINE_STAGE}" 2>/dev/null || true
}

# INT / HUP while following: stop the display only. systemd-run runs in its
# own session, so neither it nor the unit sees the signal.
deploy_smoke_on_interrupt() {
  DEPLOY_SMOKE_INTERRUPTED=1
  deploy_smoke_stop_follow
  echo ""
  echo "Stopped following ${DEPLOY_SMOKE_UNIT}; the unit keeps running T0 and then schedules T1 / T2."
  deploy_smoke_print_status_hint
}

# After the stack is up: run T0 as a systemd unit and follow its journal.
# Always returns 0: the rebuild's exit status reflects the deploy only.
deploy_smoke_run_t0() {
  local rc=0 run_pid
  case "${DEPLOY_SMOKE_STATE}" in
    dry-run)
      deploy_smoke_set_t0_argv '<deploy_id>'
      echo "[dry-run] ${DEPLOY_SMOKE} --print-deploy-id"
      echo "[dry-run] ${DEPLOY_SMOKE_ARGV[*]}"
      return 0
      ;;
    run) ;;
    *)
      echo "Deploy smoke not run. Run it later (root): tests/run_deploy_smoke.sh"
      return 0
      ;;
  esac
  DEPLOY_SMOKE_ID="$("${DEPLOY_SMOKE}" --print-deploy-id)" || DEPLOY_SMOKE_ID=""
  if [[ ! "${DEPLOY_SMOKE_ID}" =~ ${DEPLOY_SMOKE_ID_RE} ]]; then
    echo "WARN: deploy smoke skipped: run_deploy_smoke.sh --print-deploy-id gave no deploy id (is the pipeline running?)" >&2
    return 0
  fi
  deploy_smoke_set_t0_argv "${DEPLOY_SMOKE_ID}"
  deploy_smoke_adopt_previous_pipeline
  echo "Deploy smoke T0 runs as systemd unit ${DEPLOY_SMOKE_UNIT} (it waits until about 15 min after the pipeline start)."
  echo "Following its journal; Ctrl-C stops only the display."
  journalctl -fu "${DEPLOY_SMOKE_UNIT}" &
  DEPLOY_SMOKE_FOLLOW_PID=$!
  trap deploy_smoke_on_interrupt INT HUP
  setsid -w "${DEPLOY_SMOKE_ARGV[@]}" &
  run_pid=$!
  wait "${run_pid}" || rc=$?
  if [[ "${DEPLOY_SMOKE_INTERRUPTED}" -eq 1 ]]; then
    trap - INT HUP
    return 0
  fi
  sleep "${DEPLOY_SMOKE_JOURNAL_DRAIN_S}"
  deploy_smoke_stop_follow
  trap - INT HUP
  echo "Deploy smoke T0 finished (systemd-run exit ${rc}; the rebuild exit status ignores it)."
  deploy_smoke_print_status_hint
}

cleanup() {
  if [[ "${_PIPELINE_REBUILD_CLEANUP_DONE}" -eq 1 ]]; then
    return 0
  fi
  _PIPELINE_REBUILD_CLEANUP_DONE=1
  cleanup_pipeline_rebuild_scratch \
    "${PRESERVE_FRONTEND_DIR:-}" \
    "${FRONTEND_BACKUP_TAR:-}" \
    "${FRONTEND_RESTORE_DIR:-}"
}

main() {
  preflight
  deploy_smoke_decide
  deploy_smoke_pre_deploy

  # Keep running containers up through the (long) image build.
  verify_live_frontend_ready
  backup_live_frontend_volume
  preserve_frontend_for_build
  build_pipeline_image

  if [[ "${BUILD_ONLY}" -eq 1 ]]; then
    echo "Skipping stop/start (--build-only). New image is tagged; containers still on old image."
    return 0
  fi

  stop_and_remove_web_pipeline

  if [[ "${NO_START}" -eq 1 ]]; then
    echo "Skipping container start (--no-start). Stack is down; up when ready:"
    echo "  docker compose up -d web proxy pipeline"
    return 0
  fi

  start_web_proxy_pipeline

  if [[ "${DRY_RUN}" -eq 0 ]]; then
    wait_for_web_ready || \
      echo "WARN: web wait failed; containers may still be starting" >&2
    restore_frontend_volume_if_drifted || \
      echo "WARN: frontend restore skipped/failed" >&2
    if [[ "${SKIP_FRONTEND_VERIFY}" -eq 0 ]]; then
      verify_spa_shells_via_compose \
        "${CONTAINER_STATIC_ROOT_FRONTEND}" \
        "STATIC_ROOT/frontend (post-rebuild)" || true
    fi
  fi
  rabbitmq_apply_disk_limit

  echo "Rebuild complete (built while up → cut over to new image). Status:"
  if [[ "${DRY_RUN}" -eq 0 ]]; then
    "${PODMAN_COMPOSE[@]}" ps 2>/dev/null | grep -E 'web|pipeline|proxy' || true
  fi
  echo "If you changed frontend/OpenAPI, also run: ./scripts/rebuild_frontend.sh"
  deploy_smoke_run_t0
}

trap cleanup EXIT
main "$@"
