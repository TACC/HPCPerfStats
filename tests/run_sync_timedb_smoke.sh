#!/usr/bin/env bash
# sync_timedb live smoke, one tier (t0, t1 or t2): read-only capture of the
# pipeline log and state facts, then analysis in a one-shot container on the
# running pipeline image. Run as root on the deploy host; bash, coreutils,
# flock and podman only (no host python or jq). Usually started by
# tests/run_deploy_smoke.sh, which owns the deploy dir and suite.json.
#
# The T0 start delay runs without the lock; the shared smoke lock covers
# capture and analysis only. A tier's pipeline.log starts at the previous
# tier's log_capture_end (pipeline StartedAt at T0), or is the tier-level
# capture tests/run_deploy_smoke.sh made once for every part
# (--pipeline-log). Non-root runs need the hidden --project (rootless
# self-test).
#
# Last stdout line: sync-smoke: exit=<n> tier=<t> report=<tier dir>/report.json
# Exit codes: 0 pass, 1 warn or skipped, 2 fail, 3 harness error.
#
# Test seams (production leaves them unset): HPC_SITE_SMOKE_LOCK,
# HPC_SYNC_SMOKE_T0_WAIT_SEC.
set -euo pipefail
umask 077
# shellcheck source=lib/deploy_smoke_common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/deploy_smoke_common.sh"

readonly FACTS_TIMEOUT_SEC=600
readonly ANALYZE_TIMEOUT_SEC=1800
T0_WAIT_SEC="${HPC_SYNC_SMOKE_T0_WAIT_SEC:-900}"

TIER=""
DEPLOY_DIR=""
PREV_TIER_DIR=""
PIPELINE_LOG=""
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
  --pipeline-log FILE        tier-level pipeline log capture in the deploy
                             dir (FILE_capture_end beside it) to use
                             instead of capturing here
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
      --pipeline-log)
        need_value "$@"
        PIPELINE_LOG="$2"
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

main() {
  parse_args "$@"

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
  facts_bundle_files sync
  local -a harness=(tests/sync_smoke/__main__.py "${FACTS_BUNDLE[@]}")
  for f in "${HARNESS_DIRS[@]}"; do
    harness+=("tests/${f}/__init__.py")
  done
  for f in "${harness[@]}"; do
    [[ -f "$f" ]] || die NO-HARNESS "${f} missing in ${checkout}"
  done
  local rc=0
  own_private_dir "$DEPLOY_DIR" || rc=$?
  ((rc != 1)) || die DEPLOY-DIR "${DEPLOY_DIR} is a symlink or cannot be created"
  ((rc != 2)) || die DEPLOY-DIR "${DEPLOY_DIR} is not owned by uid ${EUID}"
  DEPLOY_DIR="$OWNED_DIR"
  local deploy_id="${DEPLOY_DIR##*/}"
  local tier_dir="${DEPLOY_DIR}/sync_${TIER}"
  [[ -n "$PREV_TIER_DIR" ]] || default_prev_tier_dir sync
  local prev_name=""
  if [[ -n "$PREV_TIER_DIR" ]]; then
    [[ -d "$PREV_TIER_DIR" ]] || die USAGE "--prev-tier-dir ${PREV_TIER_DIR} not found"
    PREV_TIER_DIR="$(cd "$PREV_TIER_DIR" && pwd -P)"
    [[ "${PREV_TIER_DIR%/*}" == "$DEPLOY_DIR" ]] ||
      die USAGE "--prev-tier-dir must be inside ${DEPLOY_DIR}"
    prev_name="${PREV_TIER_DIR##*/}"
  fi

  compose_containers "$PROJECT" || die PODMAN-PS "podman ps failed"
  [[ -n "$PIPELINE" ]] ||
    die NO-PIPELINE "no running pipeline container in project ${PROJECT}"
  rc=0
  container_started_image "$PIPELINE" || rc=$?
  ((rc != 1)) || die PIPELINE-INSPECT "cannot read StartedAt of ${PIPELINE}"
  ((rc != 2)) || die PIPELINE-INSPECT "cannot read the image ID of ${PIPELINE}"

  # T0 start delay, before the lock so a manual site smoke can run meanwhile.
  if [[ "$TIER" == t0 ]] && ((!NOW)); then
    local remaining=$((STARTED + T0_WAIT_SEC - $(date +%s)))
    if ((remaining > 0)); then
      log "waiting ${remaining}s until pipeline StartedAt + ${T0_WAIT_SEC}s (--now skips)"
      sleep "$remaining"
    fi
  fi

  rc=0
  take_smoke_lock "$uid" || rc=$?
  ((rc != 1)) || die LOCK "cannot open ${LOCK_PATH}"
  ((rc != 2)) ||
    die BUSY "another smoke run still holds ${LOCK_PATH} after $((LOCK_WAIT_SEC / 60)) min"

  [[ ! -L "$tier_dir" ]] || die DEPLOY-DIR "${tier_dir} is a symlink"
  [[ -d "$tier_dir" ]] || mkdir -m 700 -- "$tier_dir"
  if [[ -n "$PIPELINE_LOG" ]]; then
    use_tier_capture "$PIPELINE_LOG" "$DEPLOY_DIR" "$tier_dir" ||
      die LOG-CAPTURE "--pipeline-log ${PIPELINE_LOG} is not a tier capture in ${DEPLOY_DIR}"
  else
    local since="$STARTED"
    if [[ -n "$PREV_TIER_DIR" && -f "${PREV_TIER_DIR}/log_capture_end" ]]; then
      if read_capture_end "${PREV_TIER_DIR}/log_capture_end"; then
        since="$CAPTURE_END"
      else
        log "WARN ${prev_name}/log_capture_end unreadable; log since StartedAt"
      fi
    fi
    log "capturing ${PIPELINE} log since ${since} into ${tier_dir}/pipeline.log"
    capture_pipeline_log "$PIPELINE" "$since" "${tier_dir}/pipeline.log" \
      "${tier_dir}/log_capture_end" ||
      die LOG-CAPTURE "podman logs ${PIPELINE} failed"
  fi
  rm -f -- "${tier_dir}/facts.json"
  if timeout "$FACTS_TIMEOUT_SEC" podman exec -i -u hpcperfstats "$PIPELINE" \
    python3 -I - < <(facts_bundle sync) \
    >"${tier_dir}/facts.json.tmp"; then
    mv -f -- "${tier_dir}/facts.json.tmp" "${tier_dir}/facts.json"
  else
    rm -f -- "${tier_dir}/facts.json.tmp"
    log "WARN facts collection in ${PIPELINE} failed; the analyzer reports it"
  fi

  selinux_bind_opt
  local mount_dir="${DEPLOY_MOUNT}/${deploy_id}"
  harness_run_argv "$checkout" "$BIND_OPT" "$DEPLOY_DIR" "$mount_dir"
  local -a argv=("${HARNESS_ARGV[@]}"
    "$IMAGE" -m sync_smoke analyze
    --tier "$TIER" --tier-dir "${mount_dir}/sync_${TIER}"
    --deploy-id "$deploy_id" --started-at "$STARTED"
    --deploy-kind "$DEPLOY_KIND" --host "${HOSTNAME%%.*}")
  [[ -z "$prev_name" ]] || argv+=(--prev-tier-dir "${mount_dir}/${prev_name}")
  local build
  build="$(web_build)"
  [[ -z "$build" ]] || argv+=(--web-build "$build")
  ((!NOW)) || argv+=(--now)
  log "analyzing ${TIER} on image ${IMAGE:0:12} (SELinux ${SELINUX_MODE})"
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
