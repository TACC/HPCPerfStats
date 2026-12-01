#!/usr/bin/env bash
# sync_timedb live smoke, one tier (t0, t1 or t2): read-only capture of the
# pipeline log and state facts, then analysis in a one-shot container on the
# running pipeline image. Run as root on the deploy host; bash, coreutils,
# flock and podman only (no host python or jq). Usually started by
# tests/run_deploy_smoke.sh, which owns the deploy dir and suite.json.
#
# Steps: refuse unless root (non-root only with the hidden --project for the
# rootless self-test); discover the pipeline (and web) containers with
# podman ps; read the pipeline StartedAt and image ID; at T0 wait until
# StartedAt + T0_WAIT_SEC unless --now, without the lock; take the shared
# smoke lock (flock -n, then flock -w LOCK_WAIT_SEC, else HARNESS-BUSY) for
# capture and analysis only; write <tier dir>/pipeline.log (podman logs
# --timestamps --since StartedAt at T0, else the previous tier's capture
# end), <tier dir>/log_capture_end and <tier dir>/facts.json (podman exec
# collect_facts.py); run python3 -m sync_smoke analyze with tests/sync_smoke
# and tests/site_smoke bind-mounted read-only and the deploy dir read-write.
#
# Last stdout line: sync-smoke: exit=<n> tier=<t> report=<tier dir>/report.json
# Exit codes: 0 pass, 1 warn or skipped, 2 fail, 3 harness error.
#
# Test seams (production leaves them unset): HPC_SITE_SMOKE_LOCK,
# HPC_SYNC_SMOKE_T0_WAIT_SEC.
set -euo pipefail
umask 077

readonly LOCK_WAIT_SEC=600
readonly FACTS_TIMEOUT_SEC=600
readonly ANALYZE_TIMEOUT_SEC=1800
readonly HARNESS_MOUNT=/srv/sync_smoke_harness
readonly DEPLOY_MOUNT=/srv/deploy_smoke
readonly BUILD_IDENTITY=/home/hpcperfstats/hpcperfstats/site/build_identity.json
T0_WAIT_SEC="${HPC_SYNC_SMOKE_T0_WAIT_SEC:-900}"

TIER=""
DEPLOY_DIR=""
PREV_TIER_DIR=""
DEPLOY_KIND=full
NOW=0
PROJECT=""

usage() {
  cat <<'EOF'
sync_timedb live smoke, one tier (run as root on the deploy host).

Usage:
  tests/run_sync_timedb_smoke.sh --tier t0|t1|t2 --deploy-dir DIR [options]

Options:
  --tier t0|t1|t2            tier to check
  --deploy-dir DIR           deploy dir (test_runs/deploy_smoke/<deploy_id>);
                             results go to DIR/sync_<tier>/
  --prev-tier-dir DIR        previous sync tier dir inside the deploy dir
                             (default: sync_t1 or sync_t0 when present)
  --deploy-kind KIND         full (default), interpreter or pool
  --now                      do not wait for the T0 start delay
  -h, --help                 show this help

Exit: 0 pass, 1 warn/skipped, 2 fail, 3 harness error.
EOF
}

log() {
  printf 'run_sync_timedb_smoke: %s\n' "$*" >&2
}

die() {
  local finding="$1"
  shift
  log "HARNESS-${finding}: $*"
  exit 3
}

need_value() {
  if [[ $# -lt 2 || -z "$2" ]]; then
    log "option $1 needs a value"
    usage >&2
    exit 3
  fi
}

parse_args() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --tier)
        need_value "$@"
        [[ "$2" =~ ^t[012]$ ]] || die USAGE "--tier t0|t1|t2"
        TIER="$2"
        shift
        ;;
      --deploy-dir)
        need_value "$@"
        DEPLOY_DIR="$2"
        shift
        ;;
      --prev-tier-dir)
        need_value "$@"
        PREV_TIER_DIR="$2"
        shift
        ;;
      --deploy-kind)
        need_value "$@"
        [[ "$2" =~ ^(full|interpreter|pool)$ ]] ||
          die USAGE "--deploy-kind full|interpreter|pool"
        DEPLOY_KIND="$2"
        shift
        ;;
      --project)
        need_value "$@"
        [[ "$2" =~ ^[a-z0-9][a-z0-9_-]{0,62}$ ]] ||
          die USAGE "--project must be a compose project name"
        PROJECT="$2"
        shift
        ;;
      --now) NOW=1 ;;
      -h | --help)
        usage
        exit 0
        ;;
      *)
        log "unknown option: $1"
        usage >&2
        exit 3
        ;;
    esac
    shift
  done
  [[ -n "$TIER" ]] || die USAGE "--tier is required"
  [[ -n "$DEPLOY_DIR" ]] || die USAGE "--deploy-dir is required"
}

discover_containers() {
  local listing name service
  listing="$(podman ps \
    --filter "label=com.docker.compose.project=${PROJECT}" \
    --format '{{.Names}} {{index .Labels "com.docker.compose.service"}}')" ||
    die PODMAN-PS "podman ps failed"
  pipeline=""
  web=""
  while read -r name service; do
    case "$service" in
      pipeline) [[ -n "$pipeline" ]] || pipeline="$name" ;;
      web) [[ -n "$web" ]] || web="$name" ;;
    esac
  done <<<"$listing"
  [[ -n "$pipeline" ]] ||
    die NO-PIPELINE "no running pipeline container in project ${PROJECT}"
}

# Commit recorded in the web image's build_identity.json, or empty.
web_build() {
  [[ -n "$web" ]] || return 0
  podman exec "$web" cat "$BUILD_IDENTITY" 2>/dev/null |
    sed -n 's/.*"commit": *"\([0-9a-f]\{7,40\}\)".*/\1/p' | head -n 1 || true
}

# Previous sync tier dir when --prev-tier-dir is not given: sync_t0 for t1,
# sync_t1 (else sync_t0) for t2.
default_prev_tier_dir() {
  local name
  case "$TIER" in
    t1) set -- sync_t0 ;;
    t2) set -- sync_t1 sync_t0 ;;
    *) return 0 ;;
  esac
  for name in "$@"; do
    if [[ -d "${DEPLOY_DIR}/${name}" ]]; then
      PREV_TIER_DIR="${DEPLOY_DIR}/${name}"
      return 0
    fi
  done
}

main() {
  parse_args "$@"

  # 1. Root, checkout, harness files, deploy dir.
  local uid checkout
  uid="$(id -u)"
  checkout="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
  if [[ "$uid" != 0 ]]; then
    [[ -n "$PROJECT" && "$PROJECT" != hpcperfstats ]] ||
      die NOT-ROOT "run as root (non-root only with --project for the rootless self-test)"
  fi
  PROJECT="${PROJECT:-hpcperfstats}"
  cd "$checkout"
  local f
  for f in tests/sync_smoke/__main__.py tests/sync_smoke/collect_facts.py \
    tests/site_smoke/__init__.py; do
    [[ -f "$f" ]] || die NO-HARNESS "${f} missing in ${checkout}"
  done
  [[ ! -L "$DEPLOY_DIR" ]] || die DEPLOY-DIR "${DEPLOY_DIR} is a symlink"
  mkdir -p -- "$DEPLOY_DIR"
  DEPLOY_DIR="$(cd "$DEPLOY_DIR" && pwd -P)"
  [[ "$(stat -c '%u' -- "$DEPLOY_DIR")" == "$EUID" ]] ||
    die DEPLOY-DIR "${DEPLOY_DIR} is not owned by uid ${EUID}"
  chmod 700 "$DEPLOY_DIR"
  local deploy_id="${DEPLOY_DIR##*/}"
  local tier_dir="${DEPLOY_DIR}/sync_${TIER}"
  [[ -n "$PREV_TIER_DIR" ]] || default_prev_tier_dir
  local prev_name=""
  if [[ -n "$PREV_TIER_DIR" ]]; then
    [[ -d "$PREV_TIER_DIR" ]] || die USAGE "--prev-tier-dir ${PREV_TIER_DIR} not found"
    PREV_TIER_DIR="$(cd "$PREV_TIER_DIR" && pwd -P)"
    [[ "${PREV_TIER_DIR%/*}" == "$DEPLOY_DIR" ]] ||
      die USAGE "--prev-tier-dir must be inside ${DEPLOY_DIR}"
    prev_name="${PREV_TIER_DIR##*/}"
  fi

  # 2. Pipeline container, StartedAt, image.
  discover_containers
  local inspect started image
  inspect="$(podman inspect -f '{{.State.StartedAt.Unix}} {{.Image}}' \
    "$pipeline" 2>/dev/null)" || true
  read -r started image <<<"$inspect" || true
  [[ "$started" =~ ^[0-9]{9,11}$ ]] ||
    die PIPELINE-INSPECT "cannot read StartedAt of ${pipeline}"
  [[ "$image" =~ ^[0-9a-f]{64}$ ]] ||
    die PIPELINE-INSPECT "cannot read the image ID of ${pipeline}"

  # 3. T0 start delay, without the lock (a manual site smoke may run).
  if [[ "$TIER" == t0 ]] && ((!NOW)); then
    local remaining=$((started + T0_WAIT_SEC - $(date +%s)))
    if ((remaining > 0)); then
      log "waiting ${remaining}s until pipeline StartedAt + ${T0_WAIT_SEC}s (--now skips)"
      sleep "$remaining"
    fi
  fi

  # 4. Shared smoke lock for capture and analysis.
  local lock
  if [[ "$uid" == 0 ]]; then
    lock="${HPC_SITE_SMOKE_LOCK:-/run/hpcperfstats-site-smoke.lock}"
  else
    lock="${HPC_SITE_SMOKE_LOCK:-${XDG_RUNTIME_DIR:-/run/user/${uid}}/hpcperfstats-site-smoke.lock}"
  fi
  exec 9>>"$lock" || die LOCK "cannot open ${lock}"
  if ! flock -n 9; then
    log "another smoke run holds ${lock}; waiting up to $((LOCK_WAIT_SEC / 60)) min"
    flock -w "$LOCK_WAIT_SEC" 9 ||
      die BUSY "another smoke run still holds ${lock} after $((LOCK_WAIT_SEC / 60)) min"
  fi

  # 5. Capture: full log stream since the window start, then facts.
  [[ ! -L "$tier_dir" ]] || die DEPLOY-DIR "${tier_dir} is a symlink"
  [[ -d "$tier_dir" ]] || mkdir -m 700 -- "$tier_dir"
  local since="$started" prev_end=""
  if [[ -n "$PREV_TIER_DIR" && -f "${PREV_TIER_DIR}/log_capture_end" ]]; then
    IFS= read -r prev_end <"${PREV_TIER_DIR}/log_capture_end" || true
    if [[ "$prev_end" =~ ^[0-9]{9,11}$ ]]; then
      since="$prev_end"
    else
      log "WARN ${prev_name}/log_capture_end unreadable; log since StartedAt"
    fi
  fi
  local capture_end
  capture_end="$(date +%s)"
  log "capturing ${pipeline} log since ${since} into ${tier_dir}/pipeline.log"
  podman logs --timestamps --since "$since" "$pipeline" \
    >"${tier_dir}/pipeline.log" 2>&1 ||
    die LOG-CAPTURE "podman logs ${pipeline} failed"
  chmod 600 "${tier_dir}/pipeline.log"
  printf '%s\n' "$capture_end" >"${tier_dir}/log_capture_end"
  rm -f -- "${tier_dir}/facts.json"
  if timeout "$FACTS_TIMEOUT_SEC" podman exec -i -u hpcperfstats "$pipeline" \
    python3 -I - <tests/sync_smoke/collect_facts.py \
    >"${tier_dir}/facts.json.tmp"; then
    mv -f -- "${tier_dir}/facts.json.tmp" "${tier_dir}/facts.json"
  else
    rm -f -- "${tier_dir}/facts.json.tmp"
    log "WARN facts collection in ${pipeline} failed; the analyzer reports it"
  fi

  # 6. Analysis in a one-shot container on the running pipeline image.
  local selinux=Disabled bind_opt=rbind
  if command -v getenforce >/dev/null 2>&1; then
    selinux="$(getenforce 2>/dev/null)" || selinux=unknown
  fi
  case "$selinux" in
    Enforcing | Permissive) bind_opt=z ;;
  esac
  local mount_dir="${DEPLOY_MOUNT}/${deploy_id}"
  local -a argv=(podman run --rm --network none --entrypoint python3 --user 0
    -e "PYTHONPATH=${HARNESS_MOUNT}" -e PYTHONDONTWRITEBYTECODE=1
    -v "${checkout}/tests/sync_smoke:${HARNESS_MOUNT}/sync_smoke:ro,${bind_opt}"
    -v "${checkout}/tests/site_smoke:${HARNESS_MOUNT}/site_smoke:ro,${bind_opt}"
    -v "${DEPLOY_DIR}:${mount_dir}:${bind_opt}"
    "$image" -m sync_smoke analyze
    --tier "$TIER" --tier-dir "${mount_dir}/sync_${TIER}"
    --deploy-id "$deploy_id" --started-at "$started"
    --deploy-kind "$DEPLOY_KIND")
  [[ -z "$prev_name" ]] || argv+=(--prev-tier-dir "${mount_dir}/${prev_name}")
  local build
  build="$(web_build)"
  [[ -z "$build" ]] || argv+=(--web-build "$build")
  ((!NOW)) || argv+=(--now)
  log "analyzing ${TIER} on image ${image:0:12} (SELinux ${selinux})"
  local out rc=0
  out="$(timeout "$ANALYZE_TIMEOUT_SEC" "${argv[@]}")" || rc=$?
  [[ -z "$out" ]] || printf '%s\n' "$out" >&2
  local last code=3
  last="$(grep -E '^sync-smoke: exit=[0-3] ' <<<"$out" | tail -n 1)" || true
  if [[ "$last" =~ ^sync-smoke:\ exit=([0-3])\  ]]; then
    code="${BASH_REMATCH[1]}"
  else
    log "HARNESS-NO-EXIT: analyzer ended (status ${rc}) without a sync-smoke exit line"
  fi
  printf 'Report: %s/report.md\n' "$tier_dir"
  printf 'sync-smoke: exit=%s tier=%s report=%s/report.json\n' \
    "$code" "$TIER" "$tier_dir"
  exit "$code"
}

main "$@"
