# shellcheck shell=bash
# Shared part of the deploy smoke wrappers (tests/run_deploy_smoke.sh,
# tests/run_sync_timedb_smoke.sh, tests/run_daemon_smoke.sh): pipeline
# identity, the SELinux bind option, the harness container argv, the
# pipeline log capture, the shared smoke lock and the suite.json helpers.
# Sourced, never run; bash, coreutils, flock and podman only. Callers
# define log(). Functions return results in the globals their comments name
# (SC2034) and read the callers' globals named there (SC2153).
# shellcheck disable=SC2034,SC2153

readonly HARNESS_MOUNT=/srv/sync_smoke_harness
readonly DEPLOY_MOUNT=/srv/deploy_smoke
# Harness packages under tests/, each mounted read-only at HARNESS_MOUNT.
readonly -a HARNESS_DIRS=(sync_smoke site_smoke smoke_core listend_smoke
  metrics_smoke)
readonly DEPLOY_ID_RE='^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}$'
readonly SUITE_LINE_RE='^suite: exit=([0-3])$'
readonly SUITE_TIMEOUT_SEC=300
readonly LOCK_WAIT_SEC=600
readonly BUILD_IDENTITY=/home/hpcperfstats/hpcperfstats/site/build_identity.json

# First pipeline, web and rabbitmq container of compose project $1 ->
# PIPELINE, WEB, RABBITMQ (empty when absent). Returns non-zero when podman
# ps fails. podman 6 renders .Labels in --format as a string, so each
# service is selected by label filter (podman ANDs label filters).
compose_containers() {
  local service names
  for service in pipeline web rabbitmq; do
    names="$(podman ps \
      --filter "label=com.docker.compose.project=$1" \
      --filter "label=com.docker.compose.service=${service}" \
      --format '{{.Names}}')" || return
    printf -v "${service^^}" '%s' "${names%%$'\n'*}"
  done
}

# Two space-separated fields of container $1 by inspect format $2 ->
# INSPECT_A, INSPECT_B (empty when inspect fails). The only podman inspect
# of the wrappers.
inspect_two() {
  local inspect
  inspect="$(podman inspect -f "$2" "$1" 2>/dev/null)" || true
  INSPECT_A=""
  INSPECT_B=""
  read -r INSPECT_A INSPECT_B <<<"$inspect" || true
}

# StartedAt (unix) and image ID of container $1 -> STARTED, IMAGE.
# Returns 1 when StartedAt is unreadable (inspect failed included), 2 when
# the image ID is.
container_started_image() {
  inspect_two "$1" '{{.State.StartedAt.Unix}} {{.Image}}'
  STARTED="$INSPECT_A"
  IMAGE="$INSPECT_B"
  [[ "$STARTED" =~ ^[0-9]{9,11}$ ]] || return 1
  [[ "$IMAGE" =~ ^[0-9a-f]{64}$ ]] || return 2
}

# Created time (unix) and RestartCount of container $1 -> CREATED, RESTARTS.
# Returns 1 when either is unreadable (inspect failed included).
container_created_restarts() {
  inspect_two "$1" '{{.Created.Unix}} {{.RestartCount}}'
  CREATED="$INSPECT_A"
  RESTARTS="$INSPECT_B"
  [[ "$CREATED" =~ ^[0-9]{9,11}$ && "$RESTARTS" =~ ^[0-9]+$ ]]
}

# Running pipeline of compose project $1 -> PIPELINE, WEB, STARTED, IMAGE
# and RUNNING_ID (<StartedAt as UTC YYYYMMDDTHHMMSSZ>-<image id 12>).
# Returns 1 (no message) when there is none or podman fails.
pipeline_identity() {
  PIPELINE=""
  compose_containers "$1" 2>/dev/null || return 1
  [[ -n "$PIPELINE" ]] || return 1
  container_started_image "$PIPELINE" || return 1
  RUNNING_ID="$(date -u -d "@${STARTED}" +%Y%m%dT%H%M%SZ)-${IMAGE:0:12}"
}

# SELINUX_MODE (getenforce output; Disabled without getenforce, unknown when
# it fails) and BIND_OPT (z under Enforcing or Permissive, else rbind).
selinux_bind_opt() {
  SELINUX_MODE=Disabled
  BIND_OPT=rbind
  if command -v getenforce >/dev/null 2>&1; then
    SELINUX_MODE="$(getenforce 2>/dev/null)" || SELINUX_MODE=unknown
  fi
  case "$SELINUX_MODE" in
    Enforcing | Permissive) BIND_OPT=z ;;
  esac
}

# HARNESS_ARGV: podman run argv of a one-shot harness container, up to the
# image: checkout $1, bind option $2, host dir $3 mounted read-write at $4.
harness_run_argv() {
  local dir
  HARNESS_ARGV=(podman run --rm --network none --entrypoint python3 --user 0
    -e "PYTHONPATH=${HARNESS_MOUNT}" -e PYTHONDONTWRITEBYTECODE=1)
  for dir in "${HARNESS_DIRS[@]}"; do
    HARNESS_ARGV+=(-v "$1/tests/${dir}:${HARNESS_MOUNT}/${dir}:ro,$2")
  done
  HARNESS_ARGV+=(-v "$3:$4:$2")
}

# FACTS_BUNDLE: the files (relative to the checkout) joined, in order, into
# the stdin program of facts collector $1 (sync, listend or metrics) that
# runs as python3 -I - in the pipeline. Returns 1 for another name.
facts_bundle_files() {
  FACTS_BUNDLE=(tests/smoke_core/collector_base.py)
  case "$1" in
    sync) ;;
    listend | metrics) FACTS_BUNDLE+=(tests/smoke_core/readonly_db.py) ;;
    *) return 1 ;;
  esac
  FACTS_BUNDLE+=("tests/$1_smoke/collect_facts.py")
}

# Print the stdin program of facts collector $1 (run from the checkout).
facts_bundle() {
  facts_bundle_files "$1" || return
  cat -- "${FACTS_BUNDLE[@]}"
}

# Create dir $1 for this uid -> OWNED_DIR (physical path), mode 700.
# Returns 1 when $1 is a symlink or cannot be created, 2 when another uid
# owns it.
own_private_dir() {
  [[ ! -L "$1" ]] && mkdir -p -- "$1" || return 1
  OWNED_DIR="$(cd "$1" && pwd -P)"
  [[ "$(stat -c '%u' -- "$OWNED_DIR")" == "$EUID" ]] || return 2
  chmod 700 "$OWNED_DIR"
}

# Previous tier dir of part $1 for TIER in DEPLOY_DIR -> PREV_TIER_DIR:
# <part>_t0 for t1, <part>_t1 (else <part>_t0) for t2; unchanged when none.
default_prev_tier_dir() {
  local name
  case "$TIER" in
    t1) set -- "$1_t0" ;;
    t2) set -- "$1_t1" "$1_t0" ;;
    *) return 0 ;;
  esac
  for name in "$@"; do
    if [[ -d "${DEPLOY_DIR}/${name}" ]]; then
      PREV_TIER_DIR="${DEPLOY_DIR}/${name}"
      return 0
    fi
  done
}

# Commit recorded in the web image's build_identity.json (container WEB),
# or empty.
web_build() {
  [[ -n "$WEB" ]] || return 0
  podman exec "$WEB" cat "$BUILD_IDENTITY" 2>/dev/null |
    sed -n 's/.*"commit": *"\([0-9a-f]\{7,40\}\)".*/\1/p' | head -n 1 || true
}

# Hold the shared smoke lock (the site smoke's lock file) on fd 9 for uid
# $1, waiting up to LOCK_WAIT_SEC -> LOCK_PATH. Returns 1 when the file
# cannot be opened, 2 when it is still held.
take_smoke_lock() {
  if [[ "$1" == 0 ]]; then
    LOCK_PATH="${HPC_SITE_SMOKE_LOCK:-/run/hpcperfstats-site-smoke.lock}"
  else
    LOCK_PATH="${HPC_SITE_SMOKE_LOCK:-${XDG_RUNTIME_DIR:-/run/user/$1}/hpcperfstats-site-smoke.lock}"
  fi
  exec 9>>"$LOCK_PATH" || return 1
  flock -n 9 && return 0
  log "another smoke run holds ${LOCK_PATH}; waiting up to $((LOCK_WAIT_SEC / 60)) min"
  flock -w "$LOCK_WAIT_SEC" 9 || return 2
}

# Unix time in capture-end file $1 -> CAPTURE_END. Returns 1 when the file
# is absent or holds no unix time.
read_capture_end() {
  CAPTURE_END=""
  [[ -f "$1" ]] || return 1
  IFS= read -r CAPTURE_END <"$1" || true
  [[ "$CAPTURE_END" =~ ^[0-9]{9,11}$ ]]
}

# Timestamped log of container $1 since unix $2 into $3, mode 600, and the
# time the capture started into $4 (the next tier's start). Returns 1 (and
# removes $3) when podman logs fails.
capture_pipeline_log() {
  local end
  end="$(date +%s)"
  if ! podman logs --timestamps --since "$2" "$1" >"$3" 2>&1; then
    rm -f -- "$3"
    return 1
  fi
  chmod 600 "$3"
  printf '%s\n' "$end" >"$4"
}

# Put the tier-level capture $1 (a regular file directly in deploy dir $2,
# its end time in "$1_capture_end") into part tier dir $3 as pipeline.log
# (hard link, else copy) and log_capture_end. Returns 1 when $1 is not such
# a capture.
use_tier_capture() {
  [[ "$(cd "${1%/*}" 2>/dev/null && pwd -P)" == "$2" ]] &&
    [[ -f "$1" && ! -L "$1" ]] && read_capture_end "$1_capture_end" ||
    return 1
  ln -f -- "$1" "$3/pipeline.log" 2>/dev/null ||
    cp -- "$1" "$3/pipeline.log" || return 1
  printf '%s\n' "$CAPTURE_END" >"$3/log_capture_end"
}

# Newest deploy dir name under suite root $1 (empty when none).
newest_deploy_id() {
  local dir newest=""
  for dir in "$1"/*; do
    [[ -d "$dir" && ! -L "$dir" && "${dir##*/}" =~ $DEPLOY_ID_RE ]] || continue
    newest="${dir##*/}"
  done
  printf '%s' "$newest"
}

# python3 -m sync_smoke suite "$@" in a one-shot container on IMAGE, with
# SUITE_ROOT at DEPLOY_MOUNT (reads CHECKOUT, BIND_OPT, SUITE_ROOT, IMAGE).
# Sets SUITE_OUT (its stdout) and SUITE_EXIT; returns 1 when the last stdout
# line is not "suite: exit=<n>".
run_suite() {
  local rc=0 last
  harness_run_argv "$CHECKOUT" "$BIND_OPT" "$SUITE_ROOT" "$DEPLOY_MOUNT"
  SUITE_OUT="$(timeout "$SUITE_TIMEOUT_SEC" "${HARNESS_ARGV[@]}" \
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

# Print suite.md of deploy $2 under SUITE_ROOT, refreshed (overdue tiers)
# on the running pipeline image of compose project $1, else the saved copy.
# Sets STATUS_CODE: the suite exit, 3 when there is no suite.md.
suite_status() {
  local id="$2"
  if pipeline_identity "$1" &&
    run_suite status --deploy-dir "${DEPLOY_MOUNT}/${id}"; then
    sed '$d' <<<"$SUITE_OUT"
    STATUS_CODE="$SUITE_EXIT"
  elif [[ -f "${SUITE_ROOT}/${id}/suite.md" ]]; then
    log "WARN no pipeline image to run the suite on: overdue tiers not recomputed"
    cat -- "${SUITE_ROOT}/${id}/suite.md"
    STATUS_CODE="$(sed -n 's/^- Overall exit: \([0-3]\)$/\1/p' \
      "${SUITE_ROOT}/${id}/suite.md" | head -n 1)"
    [[ -n "$STATUS_CODE" ]] || STATUS_CODE=3
  else
    log "no suite.md in ${SUITE_ROOT}/${id}"
    STATUS_CODE=3
  fi
}
