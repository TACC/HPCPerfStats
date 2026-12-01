#!/usr/bin/env bash
# Deploy smoke suite: the deployed-site smoke (tests/run_site_smoke.sh) and
# the sync_timedb live smoke (tests/run_sync_timedb_smoke.sh) per tier, with
# T1 and T2 scheduled as systemd-run transient timers. Run as root on the
# deploy host; bash, coreutils, podman and systemd only (no host python or
# jq). State lives in test_runs/deploy_smoke/<deploy_id>/ (suite.json,
# suite.md, site_t<N>/, sync_t<N>/); suite.json is written by
# python3 -m sync_smoke suite in a one-shot container on the running
# pipeline image. No lock of its own: each part takes the shared smoke lock.
#
# deploy_id = <pipeline StartedAt as UTC YYYYMMDDTHHMMSSZ>-<image id 12>.
#
# Modes:
#   (default)          T0: wait until StartedAt + T0_WAIT_SEC (unless --now),
#                      site smoke, sync T0, schedule T1 / T2
#   --tier t1|t2       a scheduled tier (the timer units run this)
#   --from-rebuild     T0 as started by the rebuild scripts (site smoke
#                      non-staff, non-interactive)
#   --pre-deploy       before a build: stop earlier deploys' timers and
#                      units, mark their open tiers superseded, mint the
#                      non-staff key when missing (TTY only)
#   --print-deploy-id  print the running pipeline's deploy id
#   --status           print suite.md of the newest (or --deploy-id) deploy
#
# Last stdout line of a tier run:
#   deploy-smoke: exit=<n> tier=<t> deploy_id=<id> suite=<path>/suite.json
# Exit codes: 0 pass, 1 warn or skipped, 2 fail, 3 harness error (the
# suite exit: the highest tier exit so far, at least 1 while a tier is
# overdue). A tier whose deploy was replaced by a newer image exits 0.
#
# Hidden flag (self-test only): --project NAME (rootless; no timers).
# Test seams (production leaves them unset): HPC_SITE_SMOKE_KEY_DIR,
# HPC_DEPLOY_SMOKE_T0_WAIT_SEC.
set -euo pipefail
umask 077

readonly UNIT_PREFIX=hpcperfstats-deploy-smoke
readonly SITE_KEEP=48
readonly DEPLOY_DIRS_KEPT=20
readonly T1_OFFSET_SEC=$((4 * 3600))
readonly T2_OFFSET_SEC=$((24 * 3600))
readonly MIN_TIMER_LEAD_SEC=60
readonly SUITE_TIMEOUT_SEC=300
readonly HARNESS_MOUNT=/srv/sync_smoke_harness
readonly DEPLOY_MOUNT=/srv/deploy_smoke
readonly DEPLOY_ID_RE='^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}$'
readonly SITE_LINE_RE='^site-smoke: exit=([0-3]) .*report=(test_runs/site_smoke/[0-9]{8}T[0-9]{6}Z)/report\.json$'
readonly SYNC_LINE_RE='^sync-smoke: exit=([0-3]) tier='
readonly SUITE_LINE_RE='^suite: exit=([0-3])$'
T0_WAIT_SEC="${HPC_DEPLOY_SMOKE_T0_WAIT_SEC:-900}"

TIER=t0
DEPLOY_ID=""
FROM_REBUILD=0
MODE=tier
DEPLOY_KIND=full
NOW=0
SITE_TIER=smoke
SITE_PROFILE=full
PROJECT=""

usage() {
  cat <<'EOF'
Deploy smoke suite (run as root on the deploy host).

Usage:
  tests/run_deploy_smoke.sh [options]

Options:
  --tier t0|t1|t2            tier to run (default t0; t1/t2 normally run
                             from the timers T0 schedules)
  --deploy-id ID             deploy the tier belongs to (default: the
                             running pipeline's)
  --deploy-kind KIND         full (default: T0, T1, T2), pool (T0, T1) or
                             interpreter (T0 only)
  --now                      do not wait for the T0 start delay
  --site-tier smoke|deep     site smoke tier at a manual T0 (default smoke)
  --site-profile full|non-staff
                             site smoke profile at a manual T0 (default full)
  --from-rebuild             T0 started by the rebuild scripts (site smoke
                             --profile non-staff --non-interactive)
  --pre-deploy               stop earlier deploys' timers and units, mark
                             them superseded, mint the non-staff key if
                             missing (run by the rebuild before the build)
  --print-deploy-id          print the running pipeline's deploy id
  --status                   show suite.md of the newest deploy (or
                             --deploy-id) with overdue tiers marked
  -h, --help                 show this help

Exit: 0 pass, 1 warn/skipped, 2 fail, 3 harness error.
EOF
}

log() {
  printf 'run_deploy_smoke: %s\n' "$*" >&2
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

set_mode() {
  [[ "$MODE" == tier ]] ||
    die USAGE "--pre-deploy, --print-deploy-id and --status exclude each other"
  MODE="$1"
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
      --deploy-id)
        need_value "$@"
        [[ "$2" =~ $DEPLOY_ID_RE ]] ||
          die USAGE "--deploy-id must be <YYYYMMDDTHHMMSSZ>-<image id 12>"
        DEPLOY_ID="$2"
        shift
        ;;
      --deploy-kind)
        need_value "$@"
        [[ "$2" =~ ^(full|interpreter|pool)$ ]] ||
          die USAGE "--deploy-kind full|interpreter|pool"
        DEPLOY_KIND="$2"
        shift
        ;;
      --site-tier)
        need_value "$@"
        [[ "$2" == smoke || "$2" == deep ]] || die USAGE "--site-tier smoke|deep"
        SITE_TIER="$2"
        shift
        ;;
      --site-profile)
        need_value "$@"
        [[ "$2" == full || "$2" == non-staff ]] ||
          die USAGE "--site-profile full|non-staff"
        SITE_PROFILE="$2"
        shift
        ;;
      --project)
        need_value "$@"
        [[ "$2" =~ ^[a-z0-9][a-z0-9_-]{0,62}$ ]] ||
          die USAGE "--project must be a compose project name"
        PROJECT="$2"
        shift
        ;;
      --from-rebuild) FROM_REBUILD=1 ;;
      --pre-deploy) set_mode pre-deploy ;;
      --print-deploy-id) set_mode print-deploy-id ;;
      --status) set_mode status ;;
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
  if ((FROM_REBUILD)) && [[ "$TIER" != t0 ]]; then
    die USAGE "--from-rebuild runs T0 only"
  fi
}

# Running pipeline container -> PIPELINE, STARTED, IMAGE, RUNNING_ID.
# Returns 1 (no message) when there is none or inspect fails.
pipeline_identity() {
  local listing name service inspect
  PIPELINE=""
  listing="$(podman ps \
    --filter "label=com.docker.compose.project=${COMPOSE_PROJECT}" \
    --format '{{.Names}} {{index .Labels "com.docker.compose.service"}}' \
    2>/dev/null)" || return 1
  while read -r name service; do
    if [[ "$service" == pipeline && -z "$PIPELINE" ]]; then
      PIPELINE="$name"
    fi
  done <<<"$listing"
  [[ -n "$PIPELINE" ]] || return 1
  inspect="$(podman inspect -f '{{.State.StartedAt.Unix}} {{.Image}}' \
    "$PIPELINE" 2>/dev/null)" || return 1
  read -r STARTED IMAGE <<<"$inspect" || true
  [[ "$STARTED" =~ ^[0-9]{9,11}$ && "$IMAGE" =~ ^[0-9a-f]{64}$ ]] || return 1
  RUNNING_ID="$(date -u -d "@${STARTED}" +%Y%m%dT%H%M%SZ)-${IMAGE:0:12}"
}

require_pipeline() {
  pipeline_identity ||
    die NO-PIPELINE "no running pipeline container (or podman inspect failed) in project ${COMPOSE_PROJECT}"
}

# Unix StartedAt encoded in a deploy id.
deploy_id_started() {
  local id="$1"
  date -u -d "${id:0:4}-${id:4:2}-${id:6:2} ${id:9:2}:${id:11:2}:${id:13:2}" +%s
}

# Run python3 -m sync_smoke suite "$@" in a one-shot container on the
# running pipeline image (deploy root mounted read-write at DEPLOY_MOUNT).
# Sets SUITE_OUT (its stdout) and SUITE_EXIT; returns 1 when the output has
# no "suite: exit=" line.
run_suite() {
  local rc=0 last
  SUITE_OUT="$(timeout "$SUITE_TIMEOUT_SEC" podman run --rm --network none \
    --entrypoint python3 --user 0 \
    -e "PYTHONPATH=${HARNESS_MOUNT}" -e PYTHONDONTWRITEBYTECODE=1 \
    -v "${CHECKOUT}/tests/sync_smoke:${HARNESS_MOUNT}/sync_smoke:ro,${BIND_OPT}" \
    -v "${CHECKOUT}/tests/site_smoke:${HARNESS_MOUNT}/site_smoke:ro,${BIND_OPT}" \
    -v "${SUITE_ROOT}:${DEPLOY_MOUNT}:${BIND_OPT}" \
    "$IMAGE" -m sync_smoke suite "$@")" || rc=$?
  last="$(tail -n 1 <<<"$SUITE_OUT")"
  if [[ "$last" =~ $SUITE_LINE_RE ]]; then
    SUITE_EXIT="${BASH_REMATCH[1]}"
    return 0
  fi
  SUITE_EXIT=3
  [[ -z "$SUITE_OUT" ]] || printf '%s\n' "$SUITE_OUT" >&2
  log "WARN suite $1 failed (status ${rc})"
  return 1
}

# Like run_suite, echoing its output (minus the exit line) on stderr.
suite_step() {
  local rc=0
  run_suite "$@" || rc=$?
  ((rc)) || sed '$d' <<<"$SUITE_OUT" | sed '/^$/d' >&2
  return "$rc"
}

key_file() {
  local key_default="${HOME}/.config/hpcperfstats-site-smoke"
  [[ "$UID_NUM" != 0 ]] || key_default=/root/.config/hpcperfstats-site-smoke
  printf '%s/nonstaff.key' "${HPC_SITE_SMOKE_KEY_DIR:-$key_default}"
}

project_args() {
  [[ -z "$PROJECT" ]] || printf '%s\n' --project "$PROJECT"
}

# Systemd units are used only by root runs without --project.
use_systemd() {
  [[ "$UID_NUM" == 0 && -z "$PROJECT" ]]
}

pre_deploy() {
  if use_systemd; then
    local units unit
    units="$(systemctl list-units --all --plain --no-legend \
      --type=timer,service "${UNIT_PREFIX}-*" 2>/dev/null |
      awk '{ print $1 }')" || units=""
    for unit in $units; do
      [[ "$unit" =~ ^${UNIT_PREFIX}-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}-t[012]\.(timer|service)$ ]] ||
        continue
      log "stopping ${unit} (earlier deploy)"
      systemctl stop "$unit" >/dev/null 2>&1 || log "WARN could not stop ${unit}"
    done
  else
    log "no systemd units under --project or a non-root run"
  fi
  local dir reason
  reason="newer deploy started (pre-deploy $(date -u +%Y-%m-%dT%H:%M:%SZ))"
  for dir in "${SUITE_ROOT}"/*; do
    [[ -d "$dir" && ! -L "$dir" && "${dir##*/}" =~ $DEPLOY_ID_RE ]] || continue
    [[ -f "${dir}/suite.json" && ! -e "${dir}/SUPERSEDED" ]] || continue
    grep -qE '"status": "(scheduled|running|overdue)"' "${dir}/suite.json" ||
      continue
    printf '%s\n' "$reason" >"${dir}/SUPERSEDED"
    log "marked ${dir##*/} superseded"
  done
  local key
  key="$(key_file)"
  if [[ -f "$key" ]]; then
    log "non-staff test key present"
  elif [[ -t 0 ]]; then
    log "no stored non-staff test key: minting one now (operator API key)"
    local -a args
    mapfile -t args < <(project_args)
    tests/run_site_smoke.sh --mint-only "${args[@]}" ||
      log "WARN --mint-only failed; the site part will be skipped until a key exists"
  else
    log "WARN no stored non-staff test key and no TTY: the site part will be skipped; run tests/run_site_smoke.sh --mint-only once"
  fi
  exit 0
}

newest_deploy_id() {
  local dir newest=""
  for dir in "${SUITE_ROOT}"/*; do
    [[ -d "$dir" && ! -L "$dir" && "${dir##*/}" =~ $DEPLOY_ID_RE ]] || continue
    newest="${dir##*/}"
  done
  printf '%s' "$newest"
}

show_status() {
  local id="${DEPLOY_ID:-$(newest_deploy_id)}" code
  if [[ -z "$id" || ! -d "${SUITE_ROOT}/${id}" ]]; then
    log "no deploy smoke runs under ${SUITE_ROOT}"
    printf 'deploy-smoke: exit=0 tier=status deploy_id=none\n'
    exit 0
  fi
  if pipeline_identity && run_suite status --deploy-dir "${DEPLOY_MOUNT}/${id}"; then
    sed '$d' <<<"$SUITE_OUT"
    code="$SUITE_EXIT"
  elif [[ -f "${SUITE_ROOT}/${id}/suite.md" ]]; then
    log "WARN no pipeline image to run the suite on: overdue tiers not recomputed"
    cat -- "${SUITE_ROOT}/${id}/suite.md"
    code="$(sed -n 's/^- Overall exit: \([0-3]\)$/\1/p' \
      "${SUITE_ROOT}/${id}/suite.md" | head -n 1)"
    [[ -n "$code" ]] || code=3
  else
    log "no suite.md in ${SUITE_ROOT}/${id}"
    code=3
  fi
  if use_systemd; then
    printf '\n## Timers\n\n'
    systemctl list-timers --all --no-pager "${UNIT_PREFIX}-*" 2>/dev/null |
      head -n 40 || true
  fi
  printf 'deploy-smoke: exit=%s tier=status deploy_id=%s suite=%s/%s/suite.json\n' \
    "$code" "$id" "$SUITE_ROOT_REL" "$id"
  exit "$code"
}

# Schedule a later tier as a transient systemd timer at an absolute time.
schedule_tier() {
  local tier="$1" offset="$2" due unit now
  if [[ ! " ${KIND_TIERS} " == *" ${tier} "* ]]; then
    return 0
  fi
  if ! use_systemd; then
    suite_step schedule --deploy-dir "$MOUNT_DIR" --tier "$tier" \
      --skip-reason "no systemd timers under --project or a non-root run" || true
    return 0
  fi
  due=$((ID_STARTED + offset))
  unit="${UNIT_PREFIX}-${DEPLOY_ID}-${tier}"
  now="$(date +%s)"
  local -a when
  if ((due < now + MIN_TIMER_LEAD_SEC)); then
    due=$((now + MIN_TIMER_LEAD_SEC))
    when=(--on-active="${MIN_TIMER_LEAD_SEC}")
  else
    when=(--on-calendar="$(date -u -d "@${due}" '+%Y-%m-%d %H:%M:%S UTC')")
  fi
  systemctl stop "${unit}.timer" "${unit}.service" >/dev/null 2>&1 || true
  local cmd
  printf -v cmd 'cd %q && tests/run_deploy_smoke.sh --tier %s --deploy-id %s --deploy-kind %s' \
    "$CHECKOUT" "$tier" "$DEPLOY_ID" "$DEPLOY_KIND"
  if systemd-run --unit="$unit" "${when[@]}" --timer-property=AccuracySec=1s \
    --collect -p User=root --setenv=HOME=/root --setenv="PATH=${PATH}" \
    --description="HPCPerfStats deploy smoke ${tier} for ${DEPLOY_ID}" \
    /bin/bash -c "$cmd" >&2; then
    log "scheduled ${unit} at $(date -u -d "@${due}" +%Y-%m-%dT%H:%M:%SZ)"
    suite_step schedule --deploy-dir "$MOUNT_DIR" --tier "$tier" \
      --due-at "$due" --unit "$unit" || true
  else
    suite_step schedule --deploy-dir "$MOUNT_DIR" --tier "$tier" \
      --skip-reason "systemd-run failed" || true
  fi
}

# Site part: sets SITE_EXIT / SITE_DIR or SITE_SKIP.
run_site_part() {
  local -a args
  if [[ "$TIER" == t0 ]] && ((!FROM_REBUILD)); then
    args=(--tier "$SITE_TIER" --profile "$SITE_PROFILE")
  else
    args=(--tier smoke --profile non-staff --non-interactive)
  fi
  SITE_EXIT=3
  SITE_DIR=""
  SITE_SKIP=""
  if [[ " ${args[*]} " == *" --non-interactive "* && ! -f "$(key_file)" ]]; then
    SITE_SKIP="no stored non-staff key; run tests/run_site_smoke.sh --mint-only once"
    log "site part skipped: ${SITE_SKIP}"
    return 0
  fi
  local -a extra
  mapfile -t extra < <(project_args)
  local out rc=0 last
  log "site smoke: ${args[*]} --keep ${SITE_KEEP}"
  out="$(tests/run_site_smoke.sh "${args[@]}" --keep "$SITE_KEEP" "${extra[@]}")" ||
    rc=$?
  [[ -z "$out" ]] || printf '%s\n' "$out" >&2
  last="$(grep -E '^site-smoke: exit=' <<<"$out" | tail -n 1)" || true
  if [[ ! "$last" =~ $SITE_LINE_RE ]]; then
    log "HARNESS-SITE-NO-EXIT: run_site_smoke.sh ended (status ${rc}) without a site-smoke exit line"
    return 0
  fi
  SITE_EXIT="${BASH_REMATCH[1]}"
  local src="${CHECKOUT}/${BASH_REMATCH[2]}" dst="${DEPLOY_DIR}/site_${TIER}"
  [[ ! -L "$dst" ]] || die DEPLOY-DIR "${dst} is a symlink"
  rm -rf -- "$dst"
  mkdir -m 700 -- "$dst"
  local f
  for f in report.json report.md; do
    if [[ -f "${src}/${f}" && ! -L "${src}/${f}" ]]; then
      cp -- "${src}/${f}" "${dst}/${f}"
    fi
  done
  SITE_DIR="site_${TIER}"
}

# Sync part: sets SYNC_EXIT.
run_sync_part() {
  local -a args=(--tier "$TIER" --deploy-dir "$DEPLOY_DIR" --deploy-kind "$DEPLOY_KIND")
  ((!NOW)) || args+=(--now)
  local -a extra
  mapfile -t extra < <(project_args)
  local out rc=0 last
  out="$(tests/run_sync_timedb_smoke.sh "${args[@]}" "${extra[@]}")" || rc=$?
  [[ -z "$out" ]] || printf '%s\n' "$out" >&2
  SYNC_EXIT=3
  last="$(grep -E '^sync-smoke: exit=' <<<"$out" | tail -n 1)" || true
  if [[ "$last" =~ $SYNC_LINE_RE ]]; then
    SYNC_EXIT="${BASH_REMATCH[1]}"
  else
    log "HARNESS-SYNC-NO-EXIT: run_sync_timedb_smoke.sh ended (status ${rc}) without a sync-smoke exit line"
  fi
}

finish() {
  local code="$1"
  printf 'Suite: %s/%s/suite.md\n' "$SUITE_ROOT_REL" "$DEPLOY_ID"
  printf 'deploy-smoke: exit=%s tier=%s deploy_id=%s suite=%s/%s/suite.json\n' \
    "$code" "$TIER" "$DEPLOY_ID" "$SUITE_ROOT_REL" "$DEPLOY_ID"
  exit "$code"
}

run_tier() {
  require_pipeline
  local -a notes=()
  DEPLOY_ID="${DEPLOY_ID:-$RUNNING_ID}"
  DEPLOY_DIR="${SUITE_ROOT}/${DEPLOY_ID}"
  MOUNT_DIR="${DEPLOY_MOUNT}/${DEPLOY_ID}"
  if [[ "$DEPLOY_ID" != "$RUNNING_ID" ]]; then
    if [[ "${DEPLOY_ID#*-}" != "${IMAGE:0:12}" ]]; then
      log "deploy ${DEPLOY_ID} superseded: the pipeline now runs image ${IMAGE:0:12}"
      if [[ -d "$DEPLOY_DIR" && ! -L "$DEPLOY_DIR" ]]; then
        [[ -e "${DEPLOY_DIR}/SUPERSEDED" ]] ||
          printf 'pipeline image replaced by %s\n' "${IMAGE:0:12}" \
            >"${DEPLOY_DIR}/SUPERSEDED"
        [[ ! -f "${DEPLOY_DIR}/suite.json" ]] ||
          run_suite status --deploy-dir "$MOUNT_DIR" >/dev/null || true
      fi
      printf 'deploy-smoke: exit=0 tier=%s deploy_id=%s superseded\n' \
        "$TIER" "$DEPLOY_ID"
      exit 0
    fi
    if [[ -e "${DEPLOY_DIR}/SUPERSEDED" ]]; then
      log "deploy ${DEPLOY_ID} was superseded; nothing to run"
      printf 'deploy-smoke: exit=0 tier=%s deploy_id=%s superseded\n' \
        "$TIER" "$DEPLOY_ID"
      exit 0
    fi
    notes+=(--note "pipeline restarted: StartedAt now $(date -u -d "@${STARTED}" +%Y-%m-%dT%H:%M:%SZ)")
  fi
  [[ ! -L "$DEPLOY_DIR" ]] || die DEPLOY-DIR "${DEPLOY_DIR} is a symlink"
  [[ -d "$DEPLOY_DIR" ]] || mkdir -m 700 -- "$DEPLOY_DIR"
  [[ "$(stat -c '%u' -- "$DEPLOY_DIR")" == "$EUID" ]] ||
    die DEPLOY-DIR "${DEPLOY_DIR} is not owned by uid ${EUID}"
  ID_STARTED="$(deploy_id_started "$DEPLOY_ID")"
  case "$DEPLOY_KIND" in
    full) KIND_TIERS="t0 t1 t2" ;;
    pool) KIND_TIERS="t0 t1" ;;
    interpreter) KIND_TIERS="t0" ;;
  esac
  local unit=""
  [[ -z "${INVOCATION_ID:-}" ]] || unit="${UNIT_PREFIX}-${DEPLOY_ID}-${TIER}"
  local -a begin=(begin --deploy-dir "$MOUNT_DIR" --tier "$TIER"
    --deploy-id "$DEPLOY_ID" --pipeline-image "$IMAGE"
    --started-at "$ID_STARTED" --deploy-kind "$DEPLOY_KIND" "${notes[@]}")
  [[ -z "$unit" ]] || begin+=(--unit "$unit")
  suite_step "${begin[@]}" || die SUITE "cannot record the ${TIER} start in suite.json"

  if [[ "$TIER" == t0 ]] && ((!NOW)); then
    local remaining=$((STARTED + T0_WAIT_SEC - $(date +%s)))
    if ((remaining > 0)); then
      log "waiting ${remaining}s until pipeline StartedAt + ${T0_WAIT_SEC}s (--now skips)"
      sleep "$remaining"
    fi
  fi

  run_site_part
  run_sync_part
  local -a record=(record --deploy-dir "$MOUNT_DIR" --tier "$TIER"
    --sync-exit "$SYNC_EXIT" --sync-report-dir "sync_${TIER}")
  if [[ -n "$SITE_SKIP" ]]; then
    record+=(--site-skipped-reason "$SITE_SKIP")
  else
    record+=(--site-exit "$SITE_EXIT")
    [[ -z "$SITE_DIR" ]] || record+=(--site-report-dir "$SITE_DIR")
  fi
  suite_step "${record[@]}" || die SUITE "cannot record the ${TIER} result in suite.json"

  if [[ "$TIER" == t0 ]]; then
    schedule_tier t1 "$T1_OFFSET_SEC"
    schedule_tier t2 "$T2_OFFSET_SEC"
  fi
  suite_step prune --root "$DEPLOY_MOUNT" --keep "$DEPLOY_DIRS_KEPT" \
    --current "$DEPLOY_ID" || true
  suite_step status --deploy-dir "$MOUNT_DIR" ||
    die SUITE "cannot render suite.md"
  finish "$SUITE_EXIT"
}

main() {
  parse_args "$@"
  UID_NUM="$(id -u)"
  CHECKOUT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
  if [[ "$UID_NUM" != 0 ]]; then
    [[ -n "$PROJECT" && "$PROJECT" != hpcperfstats ]] ||
      die NOT-ROOT "run as root (non-root only with --project for the rootless self-test)"
  fi
  COMPOSE_PROJECT="${PROJECT:-hpcperfstats}"
  cd "$CHECKOUT"

  if [[ "$MODE" == print-deploy-id ]]; then
    require_pipeline
    printf '%s\n' "$RUNNING_ID"
    exit 0
  fi

  SUITE_ROOT_REL=test_runs/deploy_smoke
  SUITE_ROOT="${CHECKOUT}/${SUITE_ROOT_REL}"
  local part
  for part in "${CHECKOUT}/test_runs" "$SUITE_ROOT"; do
    [[ ! -L "$part" ]] || die DEPLOY-DIR "${part} is a symlink"
  done
  mkdir -p -- "$SUITE_ROOT"
  [[ "$(stat -c '%u' -- "$SUITE_ROOT")" == "$EUID" ]] ||
    die DEPLOY-DIR "${SUITE_ROOT} is not owned by uid ${EUID}"
  chmod 700 "$SUITE_ROOT"
  BIND_OPT=rbind
  if command -v getenforce >/dev/null 2>&1; then
    case "$(getenforce 2>/dev/null)" in
      Enforcing | Permissive) BIND_OPT=z ;;
    esac
  fi

  case "$MODE" in
    pre-deploy) pre_deploy ;;
    status) show_status ;;
    tier) run_tier ;;
  esac
}

main "$@"
