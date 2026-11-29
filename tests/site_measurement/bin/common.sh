# Shared helpers for tests/site_measurement capture scripts.
# shellcheck shell=bash

log() {
  printf '%s\n' "$*" >&2
}

die() {
  log "ERROR: $*"
  exit 1
}

stamp_dir() {
  local root="$1"
  local label="${2:-capture}"
  local stamp
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  local out="${root}/results/${label}_${stamp}"
  mkdir -p "${out}"
  printf '%s\n' "${out}"
}
