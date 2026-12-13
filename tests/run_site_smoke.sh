#!/usr/bin/env bash
# Deployed-site smoke test: host wrapper around the one-shot site_smoke
# container (compose service site_smoke, profile smoke). Run as root from
# the checkout base directory on the deploy host. Bash, podman and base
# tools only (no python, jq or bc on the host).
#
# Steps: refuse unless root in the checkout base dir; flock; discover web,
# db and proxy with podman ps; build hpcperfstats-site-smoke:<web image
# ID[:12]> FROM the running web image when its label differs; create the
# private report dir and check the key dir mode; read secrets with read -s and
# send them as stdin frames (never argv or env); run the container; store a
# minted non-staff key 0600; merge podman logs for the failure windows;
# exit with the container's code.
#
# --mint-only (run by the rebuild's deploy smoke when no key is stored):
# prompt on the terminal for the operator API key, run preflight and the
# auth bootstrap only, store the minted (or, when an active non-staff key
# exists but no file, rotated) non-staff key 0600, run no checks. Without
# a terminal it prints one WARN and exits 1. The staff key is never stored.
#
# --non-interactive (the deploy suite): with profile full, mint a
# short-lived staff key for site-smoke-staff in the web container (manage.py
# site_smoke_staff_key), keep it in a shell variable, send it as the
# OPERATOR_KEY frame and revoke it from the EXIT trap; the key also expires.
# When minting fails the run falls back to profile non-staff (INFO note).
#
# --part tools (the deploy suite's tools part): runs only the layer tools
# checks (the hpcperfstats-tools CLIs) with --non-interactive --profile
# non-staff (no prompt, no staff key), reports under test_runs/tools_smoke/
# with its own --keep, and prints a tools-smoke: exit line.
#
# Exit codes: 0 pass, 1 warn or skipped, 2 fail, 3 harness error (refusal,
# lock busy, image build, timeout, no exit line, bad usage).
#
# Non-root runs are allowed only with the hidden --project flag: the repo
# workflows (the self-test against hpcperfstats-test) run rootless Podman.
# Hidden flags (self-test only): --project NAME, --ca-file PATH,
# --allow-foreign-host, --no-oauth.
#
# Test seams (production leaves them unset): HPC_SITE_SMOKE_KEY_DIR,
# HPC_SITE_SMOKE_LOCK, HPC_SITE_SMOKE_TIMEOUT_SEC.
set -euo pipefail
umask 077

readonly SMOKE_REPO=hpcperfstats-site-smoke
readonly REPORTS_MOUNT=/srv/site_smoke_reports
readonly SMOKE_IMAGES_KEPT=2
readonly DISK_WARN_GB=20
readonly LOCK_WAIT_SEC=600
readonly INTERRUPT_GRACE_SEC=60
readonly LOG_EXCERPT_MAX_LINES=2000
readonly ISO_RE='^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$'
readonly TS_RE='^[0-9]{8}T[0-9]{6}Z$'
TIMEOUT_SEC="${HPC_SITE_SMOKE_TIMEOUT_SEC:-7200}"
# The minted staff key outlives the run's wall clock limit by this margin.
readonly STAFF_KEY_TTL_MARGIN_SEC=900
readonly STAFF_KEY_EXEC_TIMEOUT_SEC=120
readonly STAFF_KEY_LINE_RE='^([0-9a-f]{64}) ([0-9a-f]{64})$'

PART=site
TIER=smoke
PROFILE=full
PREFLIGHT=0
REMINT=0
MINT_ONLY=0
ALLOW_WRITES=0
SEED=""
NON_INTERACTIVE=0
BASE_URL=""
KEEP=0
PROJECT=""
CA_FILE=""
ALLOW_FOREIGN_HOST=0
NO_OAUTH=0

NOTES=()
declare -A CONTAINER=()
report_dir=""
tmp_dir=""
run_name=""
run_pid=""
staff_key_id=""

usage() {
  cat <<'EOF'
Deployed-site smoke test (run as root from the checkout base directory).

Usage:
  tests/run_site_smoke.sh [options]

Options:
  --part site|tools          site (default) or tools: the hpcperfstats-tools
                             CLIs only, non-interactive, profile non-staff,
                             reports in test_runs/tools_smoke/
  --tier smoke|deep          smoke (default, about 5 min) or everything
  --profile full|non-staff   full (default) or non-staff (staff checks n/a)
  --preflight                run the wrapper and container preflight only
  --remint                   rotate the stored non-staff test key
  --mint-only                prompt for the operator API key, store the
                             non-staff test key, run no checks (terminal
                             only; rotates an active key with no file)
  --allow-writes             also run side-effect routes
  --seed N                   sampler seed (replays a run)
  --non-interactive          no prompts: the stored test key plus a staff
                             key minted for this run only (revoked at exit,
                             never stored); profile non-staff if the mint
                             fails
  --base-url URL             https://<server>; default: first [DEFAULT]
                             server in ./hpcperfstats.ini
  --keep N                   keep only the newest N report dirs
  -h, --help                 show this help

Exit: 0 pass, 1 warn/skipped, 2 fail, 3 harness error.
EOF
}

log() {
  printf 'run_site_smoke: %s\n' "$*" >&2
}

# Record a wrapper note; it is printed now and appended to report.md.
note() {
  NOTES+=("$1")
  log "$1"
}

die() {
  local finding="$1"
  shift
  log "HARNESS-${finding}: $*"
  if [[ -n "$report_dir" && -d "$report_dir" ]]; then
    NOTES+=("HARNESS-${finding}: $*")
    append_notes
  fi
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
      --part)
        need_value "$@"
        [[ "$2" == site || "$2" == tools ]] || die USAGE "--part site|tools"
        PART="$2"
        shift
        ;;
      --tier)
        need_value "$@"
        [[ "$2" == smoke || "$2" == deep ]] || die USAGE "--tier smoke|deep"
        TIER="$2"
        shift
        ;;
      --profile)
        need_value "$@"
        [[ "$2" == full || "$2" == non-staff ]] ||
          die USAGE "--profile full|non-staff"
        PROFILE="$2"
        shift
        ;;
      --seed)
        need_value "$@"
        [[ "$2" =~ ^[0-9]{1,10}$ ]] || die USAGE "--seed needs an integer"
        SEED="$2"
        shift
        ;;
      --base-url)
        need_value "$@"
        [[ "$2" =~ ^https://[^[:space:]/]+(/[^[:space:]]*)?$ ]] ||
          die USAGE "--base-url must be https://<host>"
        BASE_URL="$2"
        shift
        ;;
      --keep)
        need_value "$@"
        [[ "$2" =~ ^[1-9][0-9]{0,4}$ ]] || die USAGE "--keep needs N >= 1"
        KEEP="$2"
        shift
        ;;
      --project)
        need_value "$@"
        [[ "$2" =~ ^[a-z0-9][a-z0-9_-]{0,62}$ ]] ||
          die USAGE "--project must be a compose project name"
        PROJECT="$2"
        shift
        ;;
      --ca-file)
        need_value "$@"
        CA_FILE="$2"
        shift
        ;;
      --preflight) PREFLIGHT=1 ;;
      --remint) REMINT=1 ;;
      --mint-only) MINT_ONLY=1 ;;
      --allow-writes) ALLOW_WRITES=1 ;;
      --non-interactive) NON_INTERACTIVE=1 ;;
      --allow-foreign-host) ALLOW_FOREIGN_HOST=1 ;;
      --no-oauth) NO_OAUTH=1 ;;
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
}

# Refuse a path that is a symlink, has another mode, or is not owned by
# this process's effective uid.
require_private() {
  local path="$1" want="$2" got
  [[ ! -L "$path" ]] || die KEY-DIR-MODE "$path is a symlink"
  got="$(stat -c '%a %u' -- "$path")"
  [[ "$got" == "$want $EUID" ]] ||
    die KEY-DIR-MODE "$path is mode/owner '$got'; need $want owned by uid $EUID"
}

# Read one secret: hidden prompt on a terminal, else one line of stdin.
read_secret() {
  local prompt="$1" var="$2" value=""
  if [[ -t 0 ]]; then
    IFS= read -rs -p "${prompt}: " value || true
    printf '\n' >&2
  else
    IFS= read -r value || true
  fi
  printf -v "$var" '%s' "${value%$'\r'}"
}

# First line of a key file (CR stripped), or empty.
read_key_file() {
  local file="$1" value=""
  if [[ -f "$file" ]]; then
    IFS= read -r value <"$file" || true
  fi
  printf '%s' "${value%$'\r'}"
}

ini_first_server() {
  [[ -f hpcperfstats.ini ]] || return 0
  awk '
    /^[[:space:]]*\[/ { section = $0; gsub(/[[:space:]]/, "", section) }
    section == "[DEFAULT]" && /^[[:space:]]*server[[:space:]]*=/ {
      sub(/^[^=]*=[[:space:]]*/, "")
      split($0, servers, ",")
      gsub(/[[:space:]]/, "", servers[1])
      print servers[1]
      exit
    }
  ' hpcperfstats.ini
}

discover_containers() {
  local listing name service
  listing="$(podman ps \
    --filter "label=com.docker.compose.project=${PROJECT}" \
    --format '{{.Names}} {{index .Labels "com.docker.compose.service"}}')" ||
    die PODMAN-PS "podman ps failed"
  while read -r name service; do
    case "$service" in
      web | db | proxy)
        [[ -n "${CONTAINER[$service]:-}" ]] || CONTAINER[$service]="$name"
        ;;
    esac
  done <<<"$listing"
  [[ -n "${CONTAINER[web]:-}" ]] ||
    die NO-WEB "no running web container in project ${PROJECT}"
  local role
  for role in db proxy; do
    [[ -n "${CONTAINER[$role]:-}" ]] ||
      note "WARN PREFLIGHT-NO-${role^^}: no running ${role} container in project ${PROJECT}"
  done
}

image_label() {
  podman image inspect --format '{{index .Labels "hpcperfstats.web_image"}}' \
    "$1" 2>/dev/null || true
}

# Keep the current smoke tag plus the newest others, SMOKE_IMAGES_KEPT total.
prune_smoke_images() {
  local current="$1" listing ref kept=1
  listing="$(podman images --filter "reference=${SMOKE_REPO}" \
    --format '{{.CreatedAt}}|{{.Repository}}:{{.Tag}}' 2>/dev/null |
    sort -r)" || return 0
  while IFS='|' read -r _ ref; do
    [[ -n "$ref" && "$ref" != *':<none>' ]] || continue
    [[ "$ref" == "$current" || "$ref" == */"$current" ]] && continue
    if ((kept < SMOKE_IMAGES_KEPT)); then
      kept=$((kept + 1))
      continue
    fi
    podman rmi "$ref" >/dev/null 2>&1 ||
      note "WARN could not remove old smoke image ${ref}"
  done <<<"$listing"
}

check_free_disk() {
  local graph_root free_kb
  graph_root="$(podman info --format '{{.Store.GraphRoot}}' 2>/dev/null)" || true
  [[ -n "$graph_root" ]] || {
    note "WARN PREFLIGHT-DISK: podman storage root unknown"
    return 0
  }
  free_kb="$(df -Pk -- "$graph_root" 2>/dev/null | awk 'NR == 2 { print $4 }')" || true
  [[ "$free_kb" =~ ^[0-9]+$ ]] || {
    note "WARN PREFLIGHT-DISK: free space under ${graph_root} unknown"
    return 0
  }
  if ((free_kb < DISK_WARN_GB * 1024 * 1024)); then
    note "WARN PREFLIGHT-DISK-LOW: $((free_kb / 1024 / 1024)) GB free under ${graph_root} (warn under ${DISK_WARN_GB} GB)"
  else
    log "free disk under ${graph_root}: $((free_kb / 1024 / 1024)) GB"
  fi
}

store_minted_key() {
  local key="$1" tmp target="${KEY_DIR}/nonstaff.key"
  if [[ ! "$key" =~ ^[A-Za-z0-9._~-]{16,512}$ ]]; then
    note "WARN minted key has an unexpected shape; not stored"
    return 0
  fi
  tmp="$(mktemp "${KEY_DIR}/.nonstaff.key.XXXXXX")"
  printf '%s\n' "$key" >"$tmp"
  chmod 600 "$tmp"
  mv -f -- "$tmp" "$target"
  if [[ -t 2 ]]; then
    printf 'Minted non-staff test key (shown once; stored 0600 at %s):\n%s\n' \
      "$target" "$key" >&2
  else
    log "minted non-staff test key stored 0600 at ${target} (not shown: no terminal)"
  fi
}

staff_key_command() {
  timeout "$STAFF_KEY_EXEC_TIMEOUT_SEC" podman exec "${CONTAINER[web]}" \
    /usr/local/bin/python3 hpcperfstats/site/manage.py \
    site_smoke_staff_key "$@" </dev/null
}

# Mint this run's staff key into operator_key (memory only). The command
# prints "<key id> <raw key>" as its last stdout line; its audit line goes
# to stderr. Returns 1 with an INFO note when no key could be minted.
mint_staff_key() {
  local out line rc=0
  out="$(staff_key_command mint --ttl-seconds \
    "$((TIMEOUT_SEC + STAFF_KEY_TTL_MARGIN_SEC))")" || rc=$?
  line="${out##*$'\n'}"
  if [[ "$line" =~ $STAFF_KEY_LINE_RE ]]; then
    staff_key_id="${BASH_REMATCH[1]}"
    ((rc == 0)) && operator_key="${BASH_REMATCH[2]}"
  fi
  if [[ -z "$operator_key" ]]; then
    note "INFO SITE-STAFF-KEY-UNAVAILABLE: ${CONTAINER[web]} minted no staff key (status ${rc}); running profile non-staff"
    revoke_staff_key
    return 1
  fi
  log "minted this run's staff key id=${staff_key_id:0:12}"
}

# Revoke the minted staff key once (main path and EXIT trap); a failure is
# a warning because the key still expires on its own.
revoke_staff_key() {
  [[ -n "$staff_key_id" ]] || return 0
  local id="$staff_key_id"
  staff_key_id=""
  staff_key_command revoke --key-id "$id" >&2 ||
    note "WARN SITE-STAFF-KEY-REVOKE-FAILED: staff key id=${id:0:12} was not revoked; it expires on its own"
}

handle_protocol_line() {
  local line="$1"
  case "$line" in
    "HPC-SMOKE minted-key "*) store_minted_key "${line#HPC-SMOKE minted-key }" ;;
    "HPC-SMOKE report "*) report_rel="${line#HPC-SMOKE report }" ;;
    "HPC-SMOKE exit "*) container_exit="${line#HPC-SMOKE exit }" ;;
    # Never echoed: a stray line could carry a secret.
    *) log "ignored a non-protocol stdout line from the container" ;;
  esac
}

# Bash skips the EXIT trap when an untrapped signal kills it; exiting from
# the handler runs cleanup (container removal, staff key revoke).
trap_exit_on_signals() {
  trap 'exit 130' INT
  trap 'exit 143' TERM
}

# shellcheck disable=SC2317,SC2329  # invoked by the INT/TERM trap
on_interrupt() {
  if ((interrupted)); then
    return 0
  fi
  interrupted=1
  log "interrupted: asking the container to write its partial report"
  podman kill --signal INT "$run_name" >/dev/null 2>&1 || true
  if ((deadline > SECONDS + INTERRUPT_GRACE_SEC)); then
    deadline=$((SECONDS + INTERRUPT_GRACE_SEC))
  fi
}

# Run the container; stdout carries only protocol lines, read live from a
# FIFO so the wall clock limit and Ctrl-C can stop it.
run_container() {
  local fifo="${tmp_dir}/stdout" line rc
  mkfifo -m 600 "$fifo"
  (
    set +o pipefail
    printf 'OPERATOR_KEY %s\nSESSIONID %s\nTEST_KEY %s\nEND\n' \
      "$operator_key" "$sessionid" "$test_key" |
      env "${COMPOSE_ENV[@]}" podman-compose -p "$PROJECT" --profile smoke \
        run --rm -T --no-deps --name "$run_name" site_smoke "${CLI_ARGS[@]}"
  ) >"$fifo" &
  run_pid=$!
  exec 8<"$fifo"
  deadline=$((SECONDS + TIMEOUT_SEC))
  interrupted=0
  timed_out=0
  trap on_interrupt INT TERM
  while :; do
    if ((SECONDS >= deadline)); then
      if ((interrupted)); then
        note "WRAPPER-INTERRUPTED: container did not stop within ${INTERRUPT_GRACE_SEC}s; removed"
      else
        timed_out=1
        note "HARNESS-TIMEOUT: wall clock limit ${TIMEOUT_SEC}s reached; container removed"
      fi
      podman rm -f "$run_name" >/dev/null 2>&1 || true
      break
    fi
    line=""
    rc=0
    IFS= read -r -t "$((deadline - SECONDS))" -u 8 line || rc=$?
    if ((rc == 0)); then
      handle_protocol_line "$line"
    elif ((rc > 128)); then
      continue
    else
      [[ -z "$line" ]] || handle_protocol_line "$line"
      break
    fi
  done
  run_rc=0
  wait "$run_pid" || run_rc=$?
  run_pid=""
  exec 8<&-
  trap_exit_on_signals
  if ((interrupted)); then
    note "WRAPPER-INTERRUPTED: run stopped by a signal; the report is partial"
  fi
}

# The container wrote into the report dir as root: never follow a symlink it
# may have left there when the wrapper writes as root afterwards.
writable_target() {
  [[ ! -L "$1" ]] || {
    note "WARN refused to write through symlink ${1##*/}"
    return 1
  }
}

merge_logs() {
  local tsv="${report_dir}/log_windows.tsv" n since until rid fid role cname out
  [[ -s "$tsv" ]] || return 0
  writable_target "${report_dir}/logs" || return 0
  [[ -d "${report_dir}/logs" ]] || mkdir -m 700 "${report_dir}/logs"
  while IFS=$'\t' read -r n since until rid fid; do
    if [[ ! "$n" =~ ^[0-9]{1,6}$ || ! "$since" =~ $ISO_RE ||
          ! "$until" =~ $ISO_RE ]] ||
       [[ "$rid" != - && ! "$rid" =~ ^[A-Za-z0-9._:-]{1,128}$ ]]; then
      note "WARN skipped a malformed log_windows.tsv line"
      continue
    fi
    for role in web proxy; do
      cname="${CONTAINER[$role]:-}"
      out="${report_dir}/logs/${n}-${role}.log"
      writable_target "$out" || continue
      if [[ -z "$cname" ]]; then
        printf 'no %s container was discovered\n' "$role" >"$out"
        continue
      fi
      {
        printf '# %s %s..%s request_id=%s finding=%s\n' \
          "$cname" "$since" "$until" "$rid" "$fid"
        if [[ "$rid" == - ]]; then
          podman logs --since "$since" --until "$until" "$cname" 2>&1 |
            head -n "$LOG_EXCERPT_MAX_LINES" || true
        else
          podman logs --since "$since" --until "$until" "$cname" 2>&1 |
            grep -F -- "$rid" | head -n "$LOG_EXCERPT_MAX_LINES" || true
        fi
      } >"$out"
    done
  done <"$tsv"
}

check_deploy_skew() {
  local json="${report_dir}/report.json" deployed="" reason=""
  if [[ -f "$json" ]]; then
    deployed="$(sed -n \
      's/^[[:space:]]*"deployed_commit": "\([0-9a-f]\{7,40\}\)",\{0,1\}$/\1/p' \
      "$json" | head -n 1)" || true
    # The container's own DEPLOY-SKEW message says why the commit is unknown.
    reason="$(awk '
      /"id": "DEPLOY-SKEW"/ { found = 1 }
      found && /"message": / {
        sub(/^[[:space:]]*"message": "/, ""); sub(/",?$/, ""); print; exit
      }' "$json" | tr -cd '[:print:]')" || true
  fi
  if [[ -z "$deployed" || "$checkout_commit" == unknown ]]; then
    deploy_skew=unknown
    reason="${reason:-no DEPLOY-SKEW finding in report.json}"
    note "INFO DEPLOY-SKEW unknown: checkout ${checkout_commit}, ${deployed:+deployed }${deployed:-$reason}, profile ${PROFILE}"
  elif [[ "$checkout_commit" == "$deployed"* || "$deployed" == "$checkout_commit"* ]]; then
    deploy_skew=ok
  else
    deploy_skew=warn
    note "WARN DEPLOY-SKEW: checkout HEAD ${checkout_commit} differs from deployed commit ${deployed}"
  fi
}

append_notes() {
  [[ ${#NOTES[@]} -gt 0 && -n "$report_dir" && -d "$report_dir" ]] || return 0
  writable_target "${report_dir}/report.md" || return 0
  {
    printf '\n## Wrapper notes\n\n'
    printf -- '- %s\n' "${NOTES[@]}"
  } >>"${report_dir}/report.md"
  NOTES=()
}

prune_reports() {
  ((KEEP > 0)) || return 0
  local path name names=() i
  for path in "${reports_root}"/*; do
    name="${path##*/}"
    [[ -d "$path" && ! -L "$path" && "$name" =~ $TS_RE ]] && names+=("$name")
  done
  for ((i = 0; i < ${#names[@]} - KEEP; i++)); do
    [[ "${names[$i]}" == "$ts" ]] && continue
    rm -rf -- "${reports_root:?}/${names[$i]}"
  done
}

# shellcheck disable=SC2317,SC2329  # invoked by the EXIT trap
cleanup() {
  # run_pid is cleared after a normal wait, so it is set only when the
  # wrapper exits while the container still runs: remove that container too.
  if [[ -n "$run_pid" ]]; then
    kill "$run_pid" 2>/dev/null || true
    [[ -z "$run_name" ]] || podman rm -f "$run_name" >/dev/null 2>&1 || true
  fi
  revoke_staff_key
  [[ -z "$tmp_dir" ]] || rm -rf -- "$tmp_dir"
}

main() {
  parse_args "$@"
  if [[ "$PART" == tools ]]; then
    ((!MINT_ONLY && !REMINT)) ||
      die USAGE "--part tools cannot be combined with --mint-only or --remint"
    NON_INTERACTIVE=1
    PROFILE=non-staff
  fi
  if ((MINT_ONLY)); then
    ((!NON_INTERACTIVE && !PREFLIGHT)) ||
      die USAGE "--mint-only cannot be combined with --non-interactive or --preflight"
    if [[ ! -t 0 ]]; then
      log "WARN MINT-NO-TTY: --mint-only reads the operator API key from a terminal; run it as root from the checkout base directory in an interactive shell: tests/run_site_smoke.sh --mint-only"
      exit 1
    fi
    PROFILE=non-staff
  fi

  # 1. Root, checkout base directory, compose file.
  UID_NUM="$(id -u)"
  local checkout
  checkout="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
  if [[ "$UID_NUM" != 0 ]]; then
    [[ -n "$PROJECT" && "$PROJECT" != hpcperfstats ]] ||
      die NOT-ROOT "run as root (non-root only with --project for the rootless self-test)"
  fi
  PROJECT="${PROJECT:-hpcperfstats}"
  [[ "$(pwd -P)" == "$checkout" ]] ||
    die WRONG-DIR "run from the checkout base directory ${checkout}"
  [[ -f docker-compose.yaml ]] ||
    die NO-COMPOSE "docker-compose.yaml missing (cp docker-compose.yaml.example docker-compose.yaml)"
  [[ -f services-conf/site_smoke.Dockerfile ]] ||
    die NO-DOCKERFILE "services-conf/site_smoke.Dockerfile missing"
  if [[ -z "$BASE_URL" ]]; then
    local server
    server="$(ini_first_server)"
    [[ -n "$server" ]] ||
      die NO-BASE-URL "pass --base-url (no [DEFAULT] server in ./hpcperfstats.ini)"
    BASE_URL="https://${server}"
  fi
  if [[ -n "$CA_FILE" ]]; then
    [[ -f "$CA_FILE" ]] || die USAGE "--ca-file ${CA_FILE} not found"
  fi
  local help_text
  help_text="$(podman-compose --help 2>&1)" || true
  [[ "$help_text" == *--profile* ]] ||
    die NO-PROFILE "podman-compose has no --profile support"

  # 2. Serialise runs (unattended, manual, --remint).
  local lock
  if [[ "$UID_NUM" == 0 ]]; then
    lock="${HPC_SITE_SMOKE_LOCK:-/run/hpcperfstats-site-smoke.lock}"
  else
    lock="${HPC_SITE_SMOKE_LOCK:-${XDG_RUNTIME_DIR:-/run/user/${UID_NUM}}/hpcperfstats-site-smoke.lock}"
  fi
  exec 9>>"$lock" || die LOCK "cannot open ${lock}"
  if ! flock -n 9; then
    log "another smoke run holds ${lock}; waiting up to $((LOCK_WAIT_SEC / 60)) min"
    flock -w "$LOCK_WAIT_SEC" 9 ||
      die BUSY "another smoke run still holds ${lock} after $((LOCK_WAIT_SEC / 60)) min"
  fi

  # 3. Containers, running web image, checkout commit; host facts.
  discover_containers
  web_image="$(podman inspect -f '{{.Image}}' "${CONTAINER[web]}" 2>/dev/null)" || true
  [[ "$web_image" =~ ^[0-9a-f]{64}$ ]] ||
    die WEB-IMAGE "cannot read the image ID of ${CONTAINER[web]}"
  checkout_commit="$(git -c "safe.directory=${checkout}" rev-parse HEAD 2>/dev/null)" ||
    checkout_commit=""
  if [[ ! "$checkout_commit" =~ ^[0-9a-f]{40}$ ]]; then
    checkout_commit=unknown
    note "WARN git rev-parse HEAD failed; checkout commit unknown"
  fi
  check_free_disk
  local selinux=Disabled bind_opt=rbind
  if command -v getenforce >/dev/null 2>&1; then
    selinux="$(getenforce 2>/dev/null)" || selinux=unknown
  fi
  case "$selinux" in
    Enforcing | Permissive) bind_opt=z ;;
  esac

  # 4. Smoke image FROM the running web image (rebuilt on label mismatch).
  local tag="${SMOKE_REPO}:${web_image:0:12}" label="" image_match=mismatch
  if podman image exists "$tag"; then
    label="$(image_label "$tag")"
  fi
  if [[ "$label" != "$web_image" ]]; then
    log "building ${tag} FROM ${web_image:0:12}"
    podman build --pull=never --build-arg "WEB_IMAGE=${web_image}" \
      -t "$tag" -f services-conf/site_smoke.Dockerfile services-conf >&2 ||
      die IMAGE-BUILD "podman build of ${tag} failed"
    label="$(image_label "$tag")"
  fi
  [[ "$label" == "$web_image" ]] && image_match=match
  prune_smoke_images "$tag"

  # 5. Private report dir and key dir mode.
  reports_rel="test_runs/${PART}_smoke"
  reports_root="${checkout}/${reports_rel}"
  # Root chmods, writes and prunes under this path: never via a symlink, and
  # only in a directory this uid owns.
  local part
  for part in "${checkout}/test_runs" "$reports_root"; do
    [[ ! -L "$part" ]] || die REPORT-DIR "${part} is a symlink"
  done
  mkdir -p "$reports_root"
  [[ "$(stat -c '%u' -- "$reports_root")" == "$EUID" ]] ||
    die REPORT-DIR "${reports_root} is not owned by uid ${EUID}"
  chmod 700 "$reports_root"
  ts="$(date -u +%Y%m%dT%H%M%SZ)"
  if ! mkdir -m 700 "${reports_root}/${ts}" 2>/dev/null; then
    sleep 1
    ts="$(date -u +%Y%m%dT%H%M%SZ)"
    mkdir -m 700 "${reports_root}/${ts}" || die REPORT-DIR "cannot create ${reports_root}/${ts}"
  fi
  report_dir="${reports_root}/${ts}"
  local key_default="${HOME}/.config/hpcperfstats-site-smoke"
  [[ "$UID_NUM" != 0 ]] || key_default=/root/.config/hpcperfstats-site-smoke
  KEY_DIR="${HPC_SITE_SMOKE_KEY_DIR:-$key_default}"
  # Parents get the 077 umask; the mode check below covers the leaf.
  # shellcheck disable=SC2174
  [[ -e "$KEY_DIR" ]] || mkdir -p -m 700 -- "$KEY_DIR"
  require_private "$KEY_DIR" 700
  # The key dir is mounted into the container: only the non-staff test key
  # may live there, so a staff key can never sit on disk next to it.
  local entry
  for entry in "$KEY_DIR"/* "$KEY_DIR"/.[!.]* "$KEY_DIR"/..?*; do
    [[ -e "$entry" || -L "$entry" ]] || continue
    [[ "${entry##*/}" == nonstaff.key ]] ||
      die KEY-DIR-EXTRA "$entry: only nonstaff.key may be in ${KEY_DIR};" \
        "staff and operator keys are never stored"
  done
  [[ ! -e "${KEY_DIR}/nonstaff.key" ]] ||
    require_private "${KEY_DIR}/nonstaff.key" 600
  log "preflight: uid ${UID_NUM}, checkout ${checkout}, project ${PROJECT}"
  log "preflight: web=${CONTAINER[web]} db=${CONTAINER[db]:-none} proxy=${CONTAINER[proxy]:-none}"
  log "preflight: smoke image ${tag} label ${label:0:12} (${image_match}); SELinux ${selinux}; key dir ${KEY_DIR} ok; lock ${lock} held"

  # 6. Secrets: in memory only, sent as stdin frames.
  operator_key=""
  sessionid=""
  test_key="$(read_key_file "${KEY_DIR}/nonstaff.key")"
  if ((NON_INTERACTIVE)); then
    if [[ "$PROFILE" == full ]] && ((!PREFLIGHT && !REMINT)); then
      mint_staff_key || PROFILE=non-staff
    else
      PROFILE=non-staff
    fi
  else
    read_secret "Operator API key" operator_key
    if ((!NO_OAUTH && !PREFLIGHT && !MINT_ONLY)); then
      read_secret "Browser sessionid cookie for the OAuth check (empty skips)" sessionid
    fi
  fi

  # 7. Run the container.
  local containers_arg="web=${CONTAINER[web]}" role
  for role in db proxy; do
    [[ -z "${CONTAINER[$role]:-}" ]] || containers_arg+=",${role}=${CONTAINER[$role]}"
  done
  CLI_ARGS=(python3 -m site_smoke.cli
    --base-url "$BASE_URL"
    --report-dir "${REPORTS_MOUNT}/${ts}"
    --tier "$TIER" --profile "$PROFILE"
    --checkout-commit "$checkout_commit"
    --web-image-id "$web_image" --image-match "$image_match"
    --containers "$containers_arg")
  [[ "$PART" == site ]] || CLI_ARGS+=(--part "$PART")
  [[ -z "$SEED" ]] || CLI_ARGS+=(--seed "$SEED")
  ((!PREFLIGHT)) || CLI_ARGS+=(--preflight)
  ((!REMINT)) || CLI_ARGS+=(--remint)
  ((!MINT_ONLY)) || CLI_ARGS+=(--mint-only)
  ((!ALLOW_WRITES)) || CLI_ARGS+=(--allow-writes)
  ((!NON_INTERACTIVE)) || CLI_ARGS+=(--non-interactive)
  ((!ALLOW_FOREIGN_HOST)) || CLI_ARGS+=(--allow-foreign-host)
  ((!NO_OAUTH)) || CLI_ARGS+=(--no-oauth)
  if [[ -n "$CA_FILE" ]]; then
    cp -- "$CA_FILE" "${report_dir}/ca-file.pem"
    CLI_ARGS+=(--ca-file "${REPORTS_MOUNT}/${ts}/ca-file.pem")
  fi
  local network=hpcperfstats_net
  [[ "$PROJECT" == hpcperfstats ]] || network="${PROJECT}_net"
  COMPOSE_ENV=(
    "HPC_SITE_SMOKE_TAG=${tag}"
    "HPC_SITE_SMOKE_KEY_DIR=${KEY_DIR}"
    "HPC_SITE_SMOKE_BIND_OPT=${bind_opt}"
    "HPC_SITE_SMOKE_REPORTS_DIR=${reports_root}"
    "HPCPERFSTATS_NETWORK_NAME=${network}"
  )
  run_name="${PROJECT}_site_smoke_run"
  if podman container exists "$run_name" 2>/dev/null; then
    note "WARN removed a stale ${run_name} container"
    podman rm -f "$run_name" >/dev/null 2>&1 || true
  fi
  tmp_dir="$(mktemp -d)"
  report_rel=""
  container_exit=""
  log "running site_smoke part ${PART} (${TIER}, ${PROFILE}) against ${BASE_URL}"
  run_container
  revoke_staff_key
  operator_key=""
  sessionid=""
  test_key=""

  local code=3
  if ((timed_out)); then
    if writable_target "${report_dir}/HARNESS-TIMEOUT"; then
      : >"${report_dir}/HARNESS-TIMEOUT"
    fi
  elif [[ "$container_exit" =~ ^[0-3]$ ]]; then
    code="$container_exit"
  else
    note "HARNESS-NO-EXIT: container ended (status ${run_rc}) without an exit line"
  fi
  if ((MINT_ONLY && code < 2)) && [[ ! -s "${KEY_DIR}/nonstaff.key" ]]; then
    note "HARNESS-MINT-NO-KEY: --mint-only finished without a stored ${KEY_DIR}/nonstaff.key"
    code=3
  fi
  if [[ -n "$report_rel" && "$report_rel" != "${ts}/report.json" ]]; then
    note "WARN container reported ${report_rel}, expected ${ts}/report.json"
  fi

  # 8. Logs for the failure windows, deploy skew, notes, retention.
  merge_logs
  deploy_skew=unknown
  check_deploy_skew
  append_notes
  prune_reports
  printf 'Report: %s/report.md\n' "$report_dir"
  printf '%s-smoke: exit=%s tier=%s profile=%s image=%s deploy_skew=%s report=%s/%s/report.json\n' \
    "$PART" "$code" "$TIER" "$PROFILE" "$image_match" "$deploy_skew" \
    "$reports_rel" "$ts"
  exit "$code"
}

trap cleanup EXIT
trap_exit_on_signals
main "$@"
