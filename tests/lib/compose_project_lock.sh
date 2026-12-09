#!/usr/bin/env bash
# One compose workflow at a time per isolated Compose project (source, do not
# execute). Two workflows on one project collide: each teardown runs
# `down -v` and destroys the other's stack.
#
# Usage (after scripts/lib/podman_runtime.sh set HPCPERFSTATS_COMPOSE_PROJECT):
#   . tests/lib/compose_project_lock.sh
#   compose_project_lock_acquire || exit $?
#
# The lock is an exclusive flock on an fd this shell keeps open, so it is
# released when the workflow shell exits, however it exits. Child processes
# of the holder (run_all_compose_workflows.sh running each workflow) see
# HPCPERFSTATS_COMPOSE_LOCK_HELD and skip re-acquiring.
#
# Lock directory: ${HPCPERFSTATS_HOST_TMP}/compose-locks (default
# /data/user/$USER/tmp/compose-locks). It is per user, not per checkout, so
# every session, checkout and commit slot worktree of this user shares it,
# like the user's rootless Podman projects do; it sits in the /data host
# layout podman_runtime.sh requires for test/dev projects. The production
# project hpcperfstats never locks.
#
# Held lock: exit 75 (EX_TEMPFAIL) naming the holder pid, command, age and
# project. HPCPERFSTATS_COMPOSE_LOCK_WAIT_S (test/dev only, default 0) waits
# up to that many seconds instead, with a progress line once a minute.

_COMPOSE_PROJECT_LOCK_FD=""

_compose_project_lock_holder_text() {
  local holder_file="$1" pid="" started="" cmd="" age
  if [[ -r "$holder_file" ]]; then
    { read -r pid; read -r started; read -r cmd; } <"$holder_file" || true
  fi
  if [[ "$started" =~ ^[0-9]+$ ]]; then
    age="$(( $(date +%s) - started ))s"
  else
    age="unknown"
  fi
  # An exited holder means a process it started still has the lock fd open.
  local state="running"
  if [[ ! "$pid" =~ ^[0-9]+$ ]] || ! kill -0 "$pid" 2>/dev/null; then
    state="exited; a child it started still holds the lock"
  fi
  printf 'pid=%s (%s) age=%s command=%s' "${pid:-unknown}" "$state" \
    "$age" "${cmd:-unknown}"
}

_compose_project_lock_held_by_ancestor() {
  local held="${HPCPERFSTATS_COMPOSE_LOCK_HELD:-}" pid
  [[ "${held%%:*}" == "$HPCPERFSTATS_COMPOSE_PROJECT" ]] || return 1
  local holder="${held#*:}"
  [[ "$holder" =~ ^[0-9]+$ ]] || return 1
  pid="$BASHPID"
  while [[ "$pid" =~ ^[0-9]+$ && "$pid" -gt 1 ]]; do
    [[ "$pid" == "$holder" ]] && return 0
    pid="$(awk '/^PPid:/ {print $2}' "/proc/${pid}/status" 2>/dev/null)"
  done
  return 1
}

compose_project_lock_acquire() {
  local project="${HPCPERFSTATS_COMPOSE_PROJECT:?compose_project_lock_acquire: HPCPERFSTATS_COMPOSE_PROJECT is unset}"
  if [[ "$project" == "hpcperfstats" ]]; then
    return 0
  fi
  if [[ -n "$_COMPOSE_PROJECT_LOCK_FD" ]] ||
    _compose_project_lock_held_by_ancestor; then
    return 0
  fi
  local wait_s="${HPCPERFSTATS_COMPOSE_LOCK_WAIT_S:-0}"
  if [[ ! "$wait_s" =~ ^[0-9]+$ ]]; then
    echo "compose_project_lock: HPCPERFSTATS_COMPOSE_LOCK_WAIT_S must be a whole number of seconds, got '${wait_s}'" >&2
    return 64
  fi
  if ! command -v flock >/dev/null 2>&1; then
    echo "compose_project_lock: flock (util-linux) not found" >&2
    return 69
  fi
  local lock_dir="${HPCPERFSTATS_HOST_TMP:-/data/user/${USER}/tmp}/compose-locks"
  local lock_file="${lock_dir}/${project}.lock"
  local holder_file="${lock_dir}/${project}.holder"
  mkdir -p "$lock_dir" || return 73
  local fd
  exec {fd}>>"$lock_file" || return 73
  if ! flock -n "$fd"; then
    if [[ "$wait_s" -eq 0 ]]; then
      echo "compose_project_lock: project ${project} is in use by another workflow ($(_compose_project_lock_holder_text "$holder_file")); run one compose workflow per project at a time (set HPCPERFSTATS_COMPOSE_LOCK_WAIT_S to wait)" >&2
      exec {fd}>&-
      return 75
    fi
    local deadline=$(( $(date +%s) + wait_s )) remaining step
    while :; do
      remaining=$(( deadline - $(date +%s) ))
      if [[ "$remaining" -le 0 ]]; then
        echo "compose_project_lock: project ${project} still in use after ${wait_s}s ($(_compose_project_lock_holder_text "$holder_file"))" >&2
        exec {fd}>&-
        return 75
      fi
      echo "compose_project_lock: waiting for project ${project} (${remaining}s left; $(_compose_project_lock_holder_text "$holder_file"))" >&2
      step=$(( remaining < 60 ? remaining : 60 ))
      flock -w "$step" "$fd" && break
    done
  fi
  _COMPOSE_PROJECT_LOCK_FD="$fd"
  local cmd
  cmd="$(tr '\0' ' ' <"/proc/$$/cmdline" 2>/dev/null)" || cmd="$0"
  printf '%s\n%s\n%s\n' "$$" "$(date +%s)" "${cmd% }" >"$holder_file"
  export HPCPERFSTATS_COMPOSE_LOCK_HELD="${project}:$$"
}
