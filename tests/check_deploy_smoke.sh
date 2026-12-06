#!/usr/bin/env bash
# Deploy smoke digest: every part (site, sync, listend, metrics or any later
# part) of every tier of one deploy smoke, in one bounded text the operator
# pastes into Claude. Run as root on the deploy host from the checkout,
# after T2 or at any time; bash, coreutils, podman and systemd only.
#
# It refreshes the suite state (overdue tiers) the way --status of
# tests/run_deploy_smoke.sh does, writes the host facts the renderer cannot
# see (timers, journal lines of the tier units, container state, checkout
# commit) to <deploy dir>/digest_host.txt, and runs
# python3 -m smoke_core.digest in a one-shot container (--network none) on
# the running pipeline image, else on the deploy's recorded pipeline image.
# With neither it prints suite.md, the head of each <part>_t<N>/report.md
# and the host facts under a "renderer unavailable" header (exit 3).
# <deploy dir>/digest.md is always complete; stdout is cut at PRINT_LINES
# lines / PRINT_BYTES bytes unless --full.
#
# Last stdout line:
#   deploy-smoke-digest: exit=<n> deploy_id=<id> digest=<path>
# Exit codes: 0 pass, 1 warn, skipped, overdue or running-stale tier, 2 fail,
# 3 harness error, unreadable report or renderer unavailable. With
# --report-dir the exit is that report's exit_code. No deploy dirs: exit 0
# with deploy_id=none.
#
# Hidden flag (self-test only): --project NAME (rootless; no systemd).
set -euo pipefail
umask 077
# shellcheck source=lib/deploy_smoke_common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/deploy_smoke_common.sh"

readonly UNIT_PREFIX=hpcperfstats-deploy-smoke
readonly SUITE_ROOT_REL=test_runs/deploy_smoke
readonly REPORT_MOUNT=/srv/smoke_report
readonly DIGEST_LINE_RE='^digest: exit=([0-3])$'
readonly RENDER_TIMEOUT_SEC=300
readonly HOST_LINES=40
readonly PRINT_LINES=400
readonly PRINT_BYTES=40960
readonly LINE_CHARS=300

DEPLOY_ID=""
REPORT_DIR=""
FULL=0
PROJECT=""

usage() {
  cat <<'EOF'
Deploy smoke digest (run as root on the deploy host).

Usage:
  tests/check_deploy_smoke.sh [--deploy-id ID] [--full]
  tests/check_deploy_smoke.sh --report-dir DIR [--full]

Options:
  --deploy-id ID    deploy to digest (default: the newest under
                    test_runs/deploy_smoke)
  --report-dir DIR  digest one <part>_t<N> report dir on its own
                    (read-only; the exit is that report's exit_code)
  --full            print the whole digest (default: 400 lines / 40 KB;
                    digest.md in the deploy dir is always complete)
  -h, --help        this text
EOF
}

log() {
  printf 'check_deploy_smoke: %s\n' "$*" >&2
}

die() {
  log "HARNESS-DIGEST-$1: $2"
  printf 'deploy-smoke-digest: exit=3 deploy_id=%s digest=-\n' \
    "${DEPLOY_ID:-none}"
  exit 3
}

need_value() {
  [[ $# -ge 2 && -n "$2" ]] || die USAGE "option $1 needs a value"
}

use_systemd() {
  [[ "$UID_NUM" == 0 && -z "$PROJECT" ]]
}

# Printable output: no control characters, lines cut at LINE_CHARS.
sanitize() {
  tr -d '\000-\011\013-\037\177' | cut -c "1-${LINE_CHARS}"
}

# Bounded stdout copy of file $1 (whole file with --full).
print_digest() {
  if ((FULL)); then
    cat -- "$1"
  else
    head -n "$PRINT_LINES" -- "$1" | head -c "$PRINT_BYTES" || true
    if (($(wc -l <"$1") > PRINT_LINES || $(wc -c <"$1") > PRINT_BYTES)); then
      printf '\n... cut; complete digest %s (--full prints everything)\n' \
        "$2"
    fi
  fi
}

# First string value of key $2 in suite.json of deploy dir $1 (the
# top-level keys used here come before the tier entries).
suite_value() {
  { grep -o "\"$2\": *\"[^\"]*\"" "$1/suite.json" 2>/dev/null || true; } |
    head -n 1 | sed 's/.*: *"\(.*\)"$/\1/'
}

# digest_host.txt body for deploy $1 in dir $2 (key lines, ## sections).
host_facts() {
  local commit units unit rest started since
  commit="$(git -C "$CHECKOUT" rev-parse --short HEAD 2>/dev/null)" ||
    commit=unknown
  printf 'checkout_commit=%s\n' "$commit"
  if use_systemd; then
    units=""
    while read -r unit rest; do
      [[ -n "$unit" ]] || continue
      unit="${unit%.service}"
      units+="${unit%.timer} "
    done < <(systemctl list-units --all --plain --no-legend \
      --type=timer,service "${UNIT_PREFIX}-$1-*" 2>/dev/null || true)
    printf 'active_units=%s\n' "$units"
  fi
  printf '## Scheduler\n'
  if use_systemd; then
    SYSTEMD_COLORS=0 systemctl list-timers --all --no-pager \
      "${UNIT_PREFIX}-$1-*" 2>&1 | head -n "$HOST_LINES" || true
    started="$(suite_value "$2" started_at)"
    since="${started/T/ }"
    since="${since%Z} UTC"
    [[ -n "$started" ]] || since="-7d"
    SYSTEMD_COLORS=0 journalctl --no-pager -o short-iso \
      -u "${UNIT_PREFIX}-$1-t1.service" -u "${UNIT_PREFIX}-$1-t2.service" \
      --since "$since" 2>&1 |
      grep -E 'ERROR|[Ee]rror|HARNESS|Main process exited' |
      tail -n "$HOST_LINES" || true
  else
    printf 'no systemd timers (--project %s)\n' "$PROJECT"
  fi
  printf '## Containers\n'
  podman ps -a --filter "label=com.docker.compose.project=${COMPOSE_PROJECT}" \
    --format '{{.Names}} {{.State}} started={{.StartedAt}} restarts={{.Restarts}} {{.Status}}' \
    2>&1 | head -n "$HOST_LINES" || true
}

# RENDER_OUT / RENDER_EXIT from the renderer on image $1 with args $2..;
# returns 1 when its last line is not "digest: exit=<n>".
render_on() {
  local image="$1" rc=0 last
  shift
  RENDER_OUT="$(timeout "$RENDER_TIMEOUT_SEC" "${HARNESS_ARGV[@]}" \
    "$image" -m smoke_core.digest "$@")" || rc=$?
  last="$(tail -n 1 <<<"$RENDER_OUT")"
  if [[ "$last" =~ $DIGEST_LINE_RE ]]; then
    RENDER_EXIT="${BASH_REMATCH[1]}"
    RENDER_OUT="$(sed '$d' <<<"$RENDER_OUT")"
    return 0
  fi
  log "WARN renderer on image ${image:0:12} failed (status ${rc})"
  return 1
}

# IMAGES: the running pipeline image, then recorded image $1 when present.
candidate_images() {
  IMAGES=()
  if pipeline_identity "$COMPOSE_PROJECT"; then
    IMAGES+=("$IMAGE")
  fi
  if [[ "$1" =~ ^[0-9a-f]{64}$ && " ${IMAGES[*]} " != *" $1 "* ]] &&
    podman image exists "$1" 2>/dev/null; then
    IMAGES+=("$1")
  fi
}

# Run the renderer on the first image that works; returns 1 when none did.
render_any() {
  local image
  for image in "${IMAGES[@]}"; do
    render_on "$image" "$@" && return 0
  done
  return 1
}

check_report_dir() {
  local dir name
  [[ -d "$REPORT_DIR" && ! -L "$REPORT_DIR" ]] ||
    die REPORT-DIR "${REPORT_DIR} is not a directory"
  dir="$(cd "$REPORT_DIR" && pwd -P)"
  name="${dir##*/}"
  candidate_images ""
  harness_run_argv "$CHECKOUT" "$BIND_OPT" "$dir" "${REPORT_MOUNT}/${name}"
  HARNESS_ARGV[-1]="${dir}:${REPORT_MOUNT}/${name}:ro,${BIND_OPT}"
  local -a args=(--report-dir "${REPORT_MOUNT}/${name}"
    --display-path "$REPORT_DIR")
  ((!FULL)) || args+=(--full)
  if render_any "${args[@]}"; then
    printf '%s\n' "$RENDER_OUT"
    printf 'deploy-smoke-digest: exit=%s deploy_id=none digest=-\n' \
      "$RENDER_EXIT"
    exit "$RENDER_EXIT"
  fi
  printf '# Smoke report digest %s (renderer unavailable)\n\n' "$REPORT_DIR"
  if [[ -f "${dir}/report.md" ]]; then
    head -n "$PRINT_LINES" -- "${dir}/report.md" | sanitize
  fi
  printf 'deploy-smoke-digest: exit=3 deploy_id=none digest=-\n'
  exit 3
}

check_deploy() {
  local id="${DEPLOY_ID:-$(newest_deploy_id "$SUITE_ROOT")}"
  if [[ -z "$id" ]]; then
    log "no deploy smoke runs under ${SUITE_ROOT}"
    printf 'deploy-smoke-digest: exit=0 deploy_id=none digest=-\n'
    exit 0
  fi
  DEPLOY_ID="$id"
  [[ "$id" =~ $DEPLOY_ID_RE ]] || die DEPLOY-ID "bad deploy id ${id}"
  local dir="${SUITE_ROOT}/${id}"
  [[ -d "$dir" && ! -L "$dir" ]] || die DEPLOY-DIR "${dir} is not a directory"
  local shown="${SUITE_ROOT_REL}/${id}/digest.md"
  suite_status "$COMPOSE_PROJECT" "$id" >/dev/null
  host_facts "$id" "$dir" | sanitize >"${dir}/digest_host.txt"
  candidate_images "$(suite_value "$dir" pipeline_image)"
  harness_run_argv "$CHECKOUT" "$BIND_OPT" "$SUITE_ROOT" "$DEPLOY_MOUNT"
  local code=3
  local -a args=(--deploy-dir "${DEPLOY_MOUNT}/${id}"
    --suite-exit "$STATUS_CODE" --display-path "$shown")
  ((!FULL)) || args+=(--full)
  if render_any "${args[@]}"; then
    code="$RENDER_EXIT"
    printf '%s\n' "$RENDER_OUT"
  else
    {
      printf '# Deploy smoke digest %s (renderer unavailable)\n\n' "$id"
      printf -- '- suite exit: %s\n- digest exit: 3\n\n' "$STATUS_CODE"
      [[ ! -f "${dir}/suite.md" ]] || cat -- "${dir}/suite.md"
      local f
      for f in "$dir"/*_t[012]/report.md; do
        [[ -f "$f" && ! -L "$f" ]] || continue
        printf '\n## %s (head)\n\n' "${f#"${dir}"/}"
        head -n "$HOST_LINES" -- "$f"
      done
      printf '\n## Host facts\n\n'
      cat -- "${dir}/digest_host.txt"
    } | sanitize >"${dir}/digest.md"
    print_digest "${dir}/digest.md" "$shown"
  fi
  printf 'deploy-smoke-digest: exit=%s deploy_id=%s digest=%s\n' \
    "$code" "$id" "$shown"
  exit "$code"
}

main() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --deploy-id)
        need_value "$@"
        DEPLOY_ID="$2"
        shift 2
        ;;
      --report-dir)
        need_value "$@"
        REPORT_DIR="$2"
        shift 2
        ;;
      --project)
        need_value "$@"
        PROJECT="$2"
        shift 2
        ;;
      --full)
        FULL=1
        shift
        ;;
      -h | --help)
        usage
        exit 0
        ;;
      *)
        usage >&2
        die USAGE "unknown option $1"
        ;;
    esac
  done
  [[ -z "$DEPLOY_ID" || -z "$REPORT_DIR" ]] ||
    die USAGE "--deploy-id and --report-dir exclude each other"
  UID_NUM="$(id -u)"
  CHECKOUT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
  if [[ "$UID_NUM" != 0 ]]; then
    [[ -n "$PROJECT" && "$PROJECT" != hpcperfstats ]] ||
      die NOT-ROOT "run as root (non-root only with --project for the rootless self-test)"
  fi
  COMPOSE_PROJECT="${PROJECT:-hpcperfstats}"
  SUITE_ROOT="${CHECKOUT}/${SUITE_ROOT_REL}"
  cd "$CHECKOUT"
  selinux_bind_opt
  if [[ -n "$REPORT_DIR" ]]; then
    check_report_dir
  fi
  check_deploy
}

main "$@"
