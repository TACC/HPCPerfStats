#!/usr/bin/env bash
# Full-stack image rebuild: podman build web, proxy, db (hpcperfstats-db:guard1);
# compose down + up -d --no-build. db_pg18 (profile pg18-migrate, legacy PG15 sites)
# is restarted only when it was running before the rebuild, then any PG18 copy or
# index-restore container that was running, with its recorded command.
# CPython bake uses --enable-optimizations only (no custom Clang host profiles).
# Leaves pipeline cgroup memory.high at the default (max); a value below
# memory.max throttles every new process in the pipeline cgroup.
# Never use podman-compose up --build here.
#
# Usage (from the git checkout that contains docker-compose.yaml):
#   ./scripts/rebuild_full_site.sh
#   ./scripts/rebuild_full_site.sh --dry-run
#   ./scripts/rebuild_full_site.sh --build-only
#   ./scripts/rebuild_full_site.sh --no-start
#   ./scripts/rebuild_full_site.sh --no-tests
set -euo pipefail

if [[ "${BASH_SOURCE[0]}" != "${0}" ]]; then
  echo "rebuild_full_site.sh: run ./scripts/rebuild_full_site.sh — do not source (.) this file; exit would close your shell" >&2
  # shellcheck disable=SC2317  # exit runs only when executed instead of sourced
  return 2 2>/dev/null || exit 2
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
# shellcheck source=lib/podman_runtime.sh
source "${SCRIPT_DIR}/lib/podman_runtime.sh"
# shellcheck source=lib/compose_frontend_helpers.sh
source "${SCRIPT_DIR}/lib/compose_frontend_helpers.sh"
# shellcheck source=lib/pipeline_supervisor_shutdown.sh
source "${SCRIPT_DIR}/lib/pipeline_supervisor_shutdown.sh"
# shellcheck source=lib/compose_bind_volume_guard.sh
source "${SCRIPT_DIR}/lib/compose_bind_volume_guard.sh"
# shellcheck source=lib/rabbitmq_disk_limit.sh
source "${SCRIPT_DIR}/lib/rabbitmq_disk_limit.sh"

DRY_RUN=0
BUILD_ONLY=0
NO_START=0
NO_TESTS=0

PG18_SERVICE=db_pg18
DB_IMAGE=hpcperfstats-db:guard1
# Tag of db images built before the guard existed; it must not stay startable.
UNGUARDED_DB_IMAGE=localhost/hpcperfstats-db:latest
LEGACY_OVERLAY=docker-compose.pg15-primary.yaml
DELETED_OVERLAY=docker-compose.pg18-primary.yaml
DB_LOCK_FILE=.hpc-server.lock
PG18_PRIMARY_MARKER=hpcperfstats-primary
PG15_RETIRED_FILE=hpcperfstats-retired
PG18_READY_TIMEOUT="${HPCPERFSTATS_PG18_READY_TIMEOUT:-3600}"
# Host paths of the PG15 (postgres_data) and PG18 (postgres_data_pg18) binds; set by preflight.
PG15_BIND_DEVICE=
PG18_BIND_DEVICE=
PG18_WAS_RUNNING=0
# PG18 migration one-shot containers (podman-compose run, restart off). down
# removes them, so a running one is recorded and stopped before the pipeline
# stops and started again with the same command once db_pg18 is ready; each
# resumes from its state file.
PG18_ONESHOT_CONTAINERS=(hpcperfstats_pg18_copy hpcperfstats_pg18_indexes)
PG18_ONESHOT_STOP_TIMEOUT=30
PG18_ONESHOT_START_ATTEMPTS=3
# container name -> shell-quoted "<PGPASSWORD> <service> <entrypoint> <scripts bind> <cmd...>"
declare -A PG18_ONESHOT_RECIPE=()
PG18_ONESHOT_UNRESTARTED=
# A pipeline task alive this long into stop pipeline outlived supervisord's
# SIGKILL (sync_timedb stopwaitsecs in services-conf/supervisord.conf).
STUCK_STOP_SAMPLE_AFTER_S=130
STUCK_STOP_SAMPLE_INTERVAL_S=30
# Roots the stuck-stop sampler reads (tests point them at a fake tree).
STUCK_STOP_CGROUP_ROOT=/sys/fs/cgroup
STUCK_STOP_PROC_ROOT=/proc

usage() {
  cat <<'EOF'
Usage: scripts/rebuild_full_site.sh [options]

Build default-stack images and the db image hpcperfstats-db:guard1, then tear
down the compose project (graceful stop, preserve volumes) and start the default
stack:

  podman-compose --profile pg18-migrate down --remove-orphans
  podman-compose up -d --no-build

db_pg18 (profile pg18-migrate, defined only by the legacy docker-compose.pg15-primary.yaml
include) is started again only when it was running before down. A PG18 copy or
index-restore container (hpcperfstats_pg18_copy, hpcperfstats_pg18_indexes)
that was running is stopped before the pipeline, then started again after
db_pg18 is ready with the same command and restart off; it resumes from its
state file. One that was stopped or exited stays down.

Preflight (before any build or stop; also under --dry-run) refuses, leaving the
stack running, when docker-compose.yaml still names docker-compose.pg18-primary.yaml
or defines db_pg18 itself, when the db data binds do not match the include line,
or when the merged compose wiring mounts PG15 data into a PG18 image (or back).
After down, every container on the host that mounts the PG15 or PG18 bind is
stopped (podman stop -t 3600) and both server lock files must be free before up.

The pipeline is stopped on its own first (its stop_grace_period), because down
stops every container at once and db / rabbitmq must outlive the pipeline drain.
While that stop runs, the pipeline's tasks are sampled every
STUCK_STOP_SAMPLE_INTERVAL_S. From the first sample STUCK_STOP_SAMPLE_AFTER_S
(sync_timedb's stopwaitsecs) after supervisorctl shutdown, each sample prints a
header with the elapsed seconds and the tasks seen / printed, then to stderr
  stuck_stop_task pid= tid= comm= state= wchan=
for each task not in plain sleep (state S) or whose line changed since the
previous sample, until the container stops or the stop returns. The sampler
only reads /proc files the invoking user can read (never /proc/<pid>/stack)
and sends no signal to the pipeline.
After that stop and before down, the old pipeline's evidence is saved read-only
in test_runs/previous_pipeline_capture/: pipeline_previous.log (podman logs
--timestamps --since PREVIOUS_PIPELINE_LOG_SINCE) and previous_last_exit/<daemon>.json
(podman cp of each daemon's .<daemon>_last_exit.json; archive_dir is read from the
pipeline before supervisorctl shutdown). A failure only warns. The deploy smoke
moves both into test_runs/deploy_smoke/<deploy_id>/ before T0.
Down uses each service stop_grace_period from compose (do not pass down -t; a global
timeout overrides longer db/rabbitmq/pg18 grace and risks SIGKILL mid-shutdown).
--profile pg18-migrate keeps db_pg18 in that graceful stop instead of orphan cleanup.
Any project container down leaves behind (one stuck stopping) aborts the rebuild
(stack left down): up would reuse it with its old image or fail on it.

Bind volume guard (scripts/lib/compose_bind_volume_guard.sh): between down and up,
missing o=bind volumes are created with their device: options and existing ones
without them abort the rebuild (stack left down). After up, each container's bind
mounts are checked by device:inode against the host path; on mismatch the
offending containers and the pipeline are stopped and the script fails.

Images bake ThinLTO + CPython --enable-optimizations (upstream mini profile path).
There is no custom Clang host-profile bake path and no legacy profile-phase flags.

Options:
  --dry-run        Print planned steps only
  --build-only     Build images only; do not up -d
  --no-start       Build images, skip up -d
  --no-tests       Do not run the deploy smoke (see below)
  -h, --help       Show this help

Deploy smoke (root only; skipped by --no-tests, --build-only, --no-start;
--dry-run prints the commands): after preflight, before the build,
tests/run_deploy_smoke.sh --pre-deploy stops earlier deploys' smoke timers
and units and, on a terminal, asks once for the operator API key to store
the non-staff test key. After the stack summary (never when up or its
checks failed), T0 runs as the systemd unit
hpcperfstats-deploy-smoke-<deploy_id>-t0 (it waits until about 15 min after
the pipeline start) and the rebuild follows its journal. Ctrl-C or an ssh
drop stops only the display; the unit finishes T0 and schedules T1 / T2.
Results: tests/run_deploy_smoke.sh --status. The exit status of this script
reflects the rebuild only, never the smoke.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --profile-phase | --pgo-*)
      echo "rebuild_full_site.sh: custom Clang host profiling was removed; unsupported option: $1" >&2
      echo "rebuild_full_site.sh: images always bake with CPython --enable-optimizations only" >&2
      usage >&2
      exit 2
      ;;
    --full-*)
      if [[ "${1#--full-}" == pgo ]]; then
        echo "rebuild_full_site.sh: custom Clang host profiling was removed; unsupported option: $1" >&2
        echo "rebuild_full_site.sh: images always bake with CPython --enable-optimizations only" >&2
        usage >&2
        exit 2
      fi
      echo "rebuild_full_site.sh: unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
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
    --no-tests)
      NO_TESTS=1
      shift
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      echo "rebuild_full_site.sh: unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

run_cmd() {
  printf '+'
  printf ' %q' "$@"
  printf '\n'
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[dry-run] (not executed) $*"
    return 0
  fi
  "$@"
}

preflight_refuse() {
  echo "rebuild_full_site.sh: refusing: $*" >&2
  echo "rebuild_full_site.sh: nothing was built or stopped; the stack is left as it was." >&2
  exit 1
}

# Print yes or no for a host path under a bind; print unreadable when the
# nearest existing parent cannot be listed (absence cannot be told apart).
preflight_probe() {
  # shellcheck disable=SC2016  # $1 expands in the probe shell
  compose_host_fs sh -c '
    p=$1
    d=$p
    while [ "$d" != / ]; do
      d=$(dirname "$d")
      [ -e "$d" ] && break
    done
    if [ -e "$p" ]; then
      if [ -r "$p" ]; then echo yes; else echo unreadable; fi
    elif [ -r "$d" ] && [ -x "$d" ]; then
      echo no
    else
      echo unreadable
    fi' sh "$1" || echo unreadable
}

# True when the path exists; refuses when it cannot be read.
preflight_exists() {
  local state
  state="$(preflight_probe "$1")"
  [[ "${state}" != unreadable ]] \
    || preflight_refuse "cannot read ${1} (unreadable counts as refuse)"
  [[ "${state}" == yes ]]
}

# Print the trimmed PG_VERSION under a data dir, or nothing when it is absent.
preflight_pg_version() {
  local file="$1/PG_VERSION" version
  preflight_exists "${file}" || return 0
  version="$(compose_host_fs cat "${file}")" \
    || preflight_refuse "cannot read ${file} (unreadable counts as refuse)"
  echo "${version//[[:space:]]/}"
}

# Read docker-compose.yaml alone: the merged config always has db_pg18 on legacy
# sites, so only the site file shows a stale db_pg18 stanza. Prints
# "<legacy include 0|1> <site defines db_pg18 0|1>".
preflight_site_file_facts() {
  local py
  py="$(compose_yaml_python)" || return 1
  LEGACY_OVERLAY="${LEGACY_OVERLAY}" "${py}" -c '
import os
import sys

import yaml


class Loader(yaml.SafeLoader):
    pass


def untagged(loader, suffix, node):
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    return loader.construct_scalar(node)


Loader.add_multi_constructor("!", untagged)
with open(sys.argv[1], encoding="utf-8") as fh:
    cfg = yaml.load(fh, Loader=Loader) or {}
paths = []
for entry in cfg.get("include") or []:
    if isinstance(entry, dict):
        entry = entry.get("path") or []
    paths.extend(entry if isinstance(entry, list) else [entry])
overlay = os.environ["LEGACY_OVERLAY"]
legacy = any(os.path.basename(str(p)) == overlay for p in paths)
print(int(legacy), int("db_pg18" in (cfg.get("services") or {})))
' "${REPO_ROOT}/docker-compose.yaml"
}

# Read the merged --profile pg18-migrate config on stdin. Prints
# "device <volume> <path>" for the o=bind postgres_data / postgres_data_pg18
# volumes and one "violation <text>" line per wiring that can put a server on
# the other major version's data or leave PG15 db without its mounts.
preflight_merged_wiring() {
  local py
  py="$(compose_yaml_python)" || return 1
  "${py}" -c '
import re
import sys

import yaml

cfg = yaml.safe_load(sys.stdin) or {}
for key in ("postgres_data", "postgres_data_pg18"):
    vol = (cfg.get("volumes") or {}).get(key) or {}
    opts = vol.get("driver_opts") or {}
    if "bind" in str(opts.get("o", "")).split(",") and opts.get("device"):
        print("device", key, opts["device"])


def mounts(svc):
    for vol in svc.get("volumes") or []:
        if isinstance(vol, dict):
            src, tgt = str(vol.get("source", "")), str(vol.get("target", ""))
        else:
            parts = str(vol).split(":")
            src, tgt = (parts[0], parts[1]) if len(parts) > 1 else ("", parts[0])
        yield src, tgt.rstrip("/") or "/"


pg18_image = re.compile(r"(^|/)hpcperfstats-db([:@]|$)")
pg15_image = re.compile(r"(^|/)timescale/timescaledb:[^/]*-pg15$")
required_pg15 = {
    "/run/postgresql": "the postgres_runtime socket",
    "/etc/postgresql/pg_hba.conf": "the pg_hba.conf",
    "/usr/local/bin/hpc-pg15-guard.sh": "the db-docker-pg15-guard.sh",
}
for name, svc in sorted((cfg.get("services") or {}).items()):
    image = str((svc or {}).get("image", ""))
    svc_mounts = list(mounts(svc or {}))
    if pg18_image.search(image):
        for src, tgt in svc_mounts:
            if src == "postgres_data" or tgt == "/var/lib/postgresql/data":
                print("violation", f"{name} ({image}) mounts {src or tgt} at {tgt}"
                      " (PG15 data in a PG18 image)")
    if pg15_image.search(image):
        for src, tgt in svc_mounts:
            if src == "postgres_data_pg18":
                print("violation", f"{name} ({image}) mounts postgres_data_pg18"
                      " (PG18 data in the PG15 image)")
        if name == "db":
            targets = {tgt for _, tgt in svc_mounts}
            for tgt, what in required_pg15.items():
                if tgt not in targets:
                    print("violation", f"PG15 db lacks {what} mount at {tgt}")
'
}

preflight() {
  local legacy site_db_pg18 config wiring kind key value pg15_version
  local -a violations=()
  podman_runtime_require
  if [[ ! -f "${REPO_ROOT}/docker-compose.defaults.yaml" ]]; then
    echo "rebuild_full_site.sh: docker-compose.defaults.yaml not found under ${REPO_ROOT}" >&2
    exit 1
  fi
  if [[ ! -f "${REPO_ROOT}/docker-compose.yaml" ]]; then
    echo "rebuild_full_site.sh: missing docker-compose.yaml (cp docker-compose.yaml.example docker-compose.yaml)" >&2
    exit 1
  fi
  cd "${REPO_ROOT}"
  # Before config: podman-compose crashes on an include file that no longer exists.
  if grep -v '^[[:space:]]*#' docker-compose.yaml | grep -Fq "${DELETED_OVERLAY}"; then
    preflight_refuse "docker-compose.yaml names the deleted ${DELETED_OVERLAY};" \
      "delete that include line (PG18 is the defaults db;" \
      "legacy PG15 sites include ${LEGACY_OVERLAY})"
  fi
  read -r legacy site_db_pg18 < <(preflight_site_file_facts || echo error) || true
  [[ "${legacy}" =~ ^[01]$ ]] || preflight_refuse "cannot parse docker-compose.yaml with PyYAML"
  if [[ "${site_db_pg18}" == 1 ]]; then
    preflight_refuse "docker-compose.yaml defines a db_pg18: service; delete that stanza" \
      "(db_pg18 comes from ${LEGACY_OVERLAY} on legacy PG15 sites only)"
  fi
  if ! "${PODMAN_COMPOSE[@]}" config >/dev/null 2>&1; then
    echo "rebuild_full_site.sh: compose parse failed (often invalid docker-compose.yaml)." >&2
    echo "rebuild_full_site.sh: paste whole optional blocks from docker-compose.yaml.example — do not uncomment lines inside a block partially." >&2
    "${PODMAN_COMPOSE[@]}" config 2>&1 | tail -25 >&2 || true
    exit 1
  fi
  config="$("${PODMAN_COMPOSE[@]}" --profile pg18-migrate config 2>/dev/null)" \
    || preflight_refuse "podman-compose --profile pg18-migrate config failed"
  wiring="$(preflight_merged_wiring <<<"${config}")" \
    || preflight_refuse "cannot parse the merged --profile pg18-migrate config"
  while read -r kind key value; do
    case "${kind}" in
      device)
        [[ "${key}" == postgres_data ]] && PG15_BIND_DEVICE="${value}"
        [[ "${key}" == postgres_data_pg18 ]] && PG18_BIND_DEVICE="${value}"
        ;;
      violation) violations+=("${key} ${value}") ;;
    esac
  done <<<"${wiring}"
  if [[ "${#violations[@]}" -gt 0 ]]; then
    printf 'rebuild_full_site.sh: merged compose wiring: %s\n' "${violations[@]}" >&2
    preflight_refuse "the merged --profile pg18-migrate config wires a db service to the" \
      "wrong data or drops a PG15 db mount (see above)"
  fi
  if [[ -z "${PG18_BIND_DEVICE}" ]]; then
    preflight_refuse "postgres_data_pg18 is not an o=bind volume with a device in" \
      "docker-compose.yaml (copy its block from docker-compose.yaml.example)"
  fi
  pg15_version=
  if [[ -n "${PG15_BIND_DEVICE}" ]]; then
    pg15_version="$(preflight_pg_version "${PG15_BIND_DEVICE}")" || exit 1
  fi
  if [[ "${legacy}" == 1 ]]; then
    if [[ "${pg15_version}" != 15 ]]; then
      preflight_refuse "docker-compose.yaml includes ${LEGACY_OVERLAY}, but postgres_data is" \
        "not an o=bind volume whose device holds PG_VERSION 15" \
        "(device '${PG15_BIND_DEVICE}', PG_VERSION '${pg15_version}')"
    fi
    return 0
  fi
  if preflight_exists "${PG18_BIND_DEVICE}/18/docker/PG_VERSION" \
    && ! preflight_exists "${PG18_BIND_DEVICE}/${PG18_PRIMARY_MARKER}"; then
    preflight_refuse "${PG18_BIND_DEVICE}/18/docker holds a PG18 cluster without the" \
      "${PG18_PRIMARY_MARKER} marker and docker-compose.yaml does not include" \
      "${LEGACY_OVERLAY}: an unpromoted PG18 copy must not start as db" \
      "(restore the include line until the cutover)"
  fi
  if [[ "${pg15_version}" == 15 ]] \
    && ! preflight_exists "${PG15_BIND_DEVICE}/${PG15_RETIRED_FILE}"; then
    preflight_refuse "postgres_data (${PG15_BIND_DEVICE}) holds the live PG15 cluster (no" \
      "${PG15_RETIRED_FILE}) and docker-compose.yaml does not include ${LEGACY_OVERLAY};" \
      "add it to include: after docker-compose.defaults.yaml"
  fi
}

run_stack_up_and_verify() {
  local rc=0
  PHASE=up
  compose_up_project_stack || return 1
  if [[ "${DRY_RUN}" -eq 0 ]]; then
    verify_default_stack_running || rc=1
    LAST_STEP="postgres socket check (web/pipeline see db socket)"
    if [[ "${rc}" -eq 0 ]]; then
      verify_postgres_socket_shared || rc=1
    fi
    # Runs even when a service failed to start: a running db on the wrong mount must stop.
    LAST_STEP="bind volume guard (post-up mount check)"
    compose_bind_volumes_verify_mounted || rc=1
    [[ "${rc}" -eq 0 ]] || return 1
  fi
  restart_db_pg18_if_it_was_running || return 1
  pg18_oneshot_restart_saved
  UP_COMPLETED=1
}

compose_build_web_image() {
  local git_commit
  LAST_STEP="podman build web"
  echo "rebuild_full_site.sh: ${LAST_STEP} ..."
  git_commit="${HPCPERFSTATS_GIT_COMMIT:-unknown}"
  if [[ "${git_commit}" == "unknown" ]] \
    && command -v git >/dev/null 2>&1 \
    && git -C "${REPO_ROOT}" rev-parse HEAD >/dev/null 2>&1; then
    git_commit="$(git -C "${REPO_ROOT}" rev-parse HEAD)"
  fi
  run_cmd "${PODMAN[@]}" build \
    -f "${REPO_ROOT}/services-conf/pipeline_web.Dockerfile" \
    -t hpcperfstats \
    --target hpcperfstats-full \
    --build-arg "HPCPERFSTATS_GIT_COMMIT=${git_commit}" \
    "${REPO_ROOT}"
}

compose_build_proxy_image() {
  LAST_STEP="podman build proxy"
  echo "rebuild_full_site.sh: ${LAST_STEP} ..."
  run_cmd "${PODMAN[@]}" build \
    -f "${REPO_ROOT}/services-conf/proxy.Dockerfile" \
    -t hpcperfstats-proxy \
    "${REPO_ROOT}"
}

compose_build_db_image() {
  local old_id users
  LAST_STEP="podman build db (${DB_IMAGE})"
  echo "rebuild_full_site.sh: ${LAST_STEP} ..."
  run_cmd "${PODMAN[@]}" build \
    -f "${REPO_ROOT}/services-conf/db.Dockerfile" \
    -t "${DB_IMAGE}" \
    "${REPO_ROOT}/services-conf" || return 1
  LAST_STEP="retire ${UNGUARDED_DB_IMAGE}"
  if ! "${PODMAN[@]}" image exists "${UNGUARDED_DB_IMAGE}" 2>/dev/null; then
    return 0
  fi
  # Old runbook commands and stale site stubs name :latest: remove it, or point it
  # at the guarded image while a container still holds the old one.
  old_id="$("${PODMAN[@]}" image inspect --format '{{.Id}}' "${UNGUARDED_DB_IMAGE}")" \
    || return 1
  users="$("${PODMAN[@]}" ps -a --no-trunc --format '{{.ImageID}}')" || return 1
  if grep -q "${old_id#sha256:}" <<<"${users}"; then
    run_cmd "${PODMAN[@]}" tag "${DB_IMAGE}" "${UNGUARDED_DB_IMAGE}"
  else
    run_cmd "${PODMAN[@]}" rmi "${UNGUARDED_DB_IMAGE}"
  fi
}

compose_build_all_images() {
  compose_build_web_image || return 1
  compose_build_proxy_image || return 1
  compose_build_db_image || return 1
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[dry-run] (not executed) compose_ensure_local_stack_image_tags"
    return 0
  fi
  compose_ensure_local_stack_image_tags
}

# Print pid, tid, comm, State and wchan of every task in a container cgroup and
# its child cgroups (podman puts the processes in a child "container" cgroup).
# Whitespace in comm becomes _; a task that exits mid-read is skipped.
stuck_stop_read_tasks() {
  local pid task stat comm wchan
  find "${STUCK_STOP_CGROUP_ROOT}$1" -name cgroup.procs -exec cat {} + 2>/dev/null \
    | while read -r pid; do
      for task in "${STUCK_STOP_PROC_ROOT}/${pid}/task/"*; do
        stat="$(cat "${task}/stat" 2>/dev/null)" || continue
        comm="$(cat "${task}/comm" 2>/dev/null)" || comm='?'
        wchan="$(cat "${task}/wchan" 2>/dev/null)" || wchan='?'
        stat="${stat##*) }"
        printf 'stuck_stop_task pid=%s tid=%s comm=%s state=%s wchan=%s\n' \
          "${pid}" "${task##*/}" "${comm//[[:space:]]/_}" "${stat%% *}" "${wchan:-?}"
      done
    done || true
}

# Read one sample of the tasks in cgroup $1 and keep it, by tid, in
# STUCK_STOP_PREV for the next call. When $2 is 1, print header $3 with the
# tasks seen and printed, then each task not in plain sleep (state S) or whose
# line differs from the previous sample (a task with no previous line counts).
stuck_stop_sample() {
  local line tid seen=0
  local -a shown=()
  local -A cur=()
  while IFS= read -r line; do
    tid="${line#* tid=}"
    tid="${tid%% *}"
    cur["${tid}"]="${line}"
    seen=$((seen + 1))
    if [[ "${line}" != *" state=S "* || "${STUCK_STOP_PREV[${tid}]:-}" != "${line}" ]]; then
      shown+=("${line}")
    fi
  done < <(stuck_stop_read_tasks "$1")
  STUCK_STOP_PREV=()
  for tid in "${!cur[@]}"; do
    STUCK_STOP_PREV["${tid}"]="${cur[${tid}]}"
  done
  [[ "$2" -eq 1 ]] || return 0
  echo "$3; tasks seen=${seen} printed=${#shown[@]}" >&2
  [[ "${#shown[@]}" -eq 0 ]] || printf '%s\n' "${shown[@]}" >&2
}

# Sample the pipeline's tasks every STUCK_STOP_SAMPLE_INTERVAL_S, printing from
# STUCK_STOP_SAMPLE_AFTER_S after supervisorctl shutdown ($2 is SECONDS when it
# was requested), until the container stops or this script exits. Earlier
# samples are the baseline for the first printed one. elapsed adds sleeps to the
# time already passed, so wall time is never shorter.
stuck_stop_sampler() {
  local name="$1" elapsed=$((SECONDS - $2)) cgroup
  declare -gA STUCK_STOP_PREV=()
  while kill -0 "$$" 2>/dev/null \
    && [[ "$("${PODMAN[@]}" inspect --format '{{.State.Running}}' "${name}" 2>/dev/null)" == true ]]; do
    cgroup="$("${PODMAN[@]}" inspect --format '{{.State.CgroupPath}}' "${name}" 2>/dev/null)" || cgroup=
    [[ -z "${cgroup}" ]] || stuck_stop_sample "${cgroup}" \
      "$((elapsed >= STUCK_STOP_SAMPLE_AFTER_S))" \
      "rebuild_full_site.sh: ${name} still stopping ${elapsed}s after supervisorctl shutdown"
    # An orphan sleep on the rebuild's stdout/stderr would hold a tee open.
    sleep "${STUCK_STOP_SAMPLE_INTERVAL_S}" >/dev/null 2>&1
    elapsed=$((elapsed + STUCK_STOP_SAMPLE_INTERVAL_S))
  done
}

# Run stop pipeline with the stuck-stop sampler beside it ($1: SECONDS at
# supervisorctl shutdown), so a stop stuck past supervisord's SIGKILL records
# what each task waits on. Nothing is sent to the pipeline (kill -0 only probes
# this script); the sampler is ended and reaped when the stop returns.
compose_stop_pipeline_with_capture() {
  local sampler_pid
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    run_cmd "${PODMAN_COMPOSE[@]}" stop pipeline
    return 0
  fi
  stuck_stop_sampler "$(compose_service_container_name pipeline)" "$1" &
  sampler_pid=$!
  run_cmd "${PODMAN_COMPOSE[@]}" stop pipeline || true
  kill "${sampler_pid}" 2>/dev/null || true
  wait "${sampler_pid}" 2>/dev/null || true
}

compose_down_project() {
  if [[ "$("${PODMAN[@]}" inspect --format '{{.State.Running}}' \
    "$(compose_service_container_name "${PG18_SERVICE}")" 2>/dev/null)" == true ]]; then
    PG18_WAS_RUNNING=1
  fi
  pg18_oneshot_stop_running || return 1
  LAST_STEP="pipeline supervisor shutdown"
  echo "rebuild_full_site.sh: ${LAST_STEP} ..."
  local shutdown_at="${SECONDS}"
  previous_pipeline_resolve_archive_dir
  pipeline_supervisor_shutdown
  # supervisorctl shutdown returns before its programs exit, and down stops every
  # container at once: stop pipeline first so db and rabbitmq outlive its drain.
  # A pipeline still stopping after its grace fails the leftover check below.
  LAST_STEP="podman-compose stop pipeline"
  echo "rebuild_full_site.sh: ${LAST_STEP} (stop_grace_period from compose) ..."
  compose_stop_pipeline_with_capture "${shutdown_at}"
  LAST_STEP="save previous pipeline log and last-exit records"
  echo "rebuild_full_site.sh: ${LAST_STEP} ..."
  previous_pipeline_capture
  LAST_STEP="podman-compose down --remove-orphans"
  echo "rebuild_full_site.sh: ${LAST_STEP} (volumes preserved; no -v; stop_grace_period from compose) ..."
  # db_pg18 sits behind profile pg18-migrate: without it, down stops db_pg18 as an
  # orphan at podman's default stop timeout and SIGKILLs its shutdown checkpoint.
  run_cmd "${PODMAN_COMPOSE[@]}" --profile pg18-migrate down --remove-orphans
  [[ "${DRY_RUN}" -eq 1 ]] && return 0
  # podman-compose down exits 0 even when a container is stuck stopping and
  # cannot be removed; up would then reuse it (old image) or fail on it.
  local left
  left="$("${PODMAN[@]}" ps -a --format '{{.Names}} {{.Status}}' \
    --filter "label=io.podman.compose.project=${HPCPERFSTATS_COMPOSE_PROJECT}")" || return 1
  [[ -z "${left}" ]] && return 0
  printf 'rebuild_full_site.sh: down left containers; wait until they exit, podman rm them, re-run:\n%s\n' \
    "${left}" >&2
  echo "rebuild_full_site.sh: refusing to start; stack left down (see down above)" >&2
  return 1
}

# Two servers on one data dir corrupt it, and PostgreSQL's postmaster.pid check
# cannot see a server in another container. After down, stop every container on
# this host (any project) whose mounts resolve to the PG15 or PG18 bind, then
# require both server lock files to be free.
db_bind_containers_stop() {
  local ctr kind name src dev resolved lock
  local -a binds=() hits=()
  for dev in "${PG15_BIND_DEVICE}" "${PG18_BIND_DEVICE}"; do
    [[ -n "${dev}" ]] && binds+=("$(realpath -m "${dev}")")
  done
  while IFS= read -r ctr; do
    [[ -n "${ctr}" ]] || continue
    while IFS='|' read -r kind name src; do
      resolved="${src}"
      if [[ "${kind}" == volume ]]; then
        resolved="$("${PODMAN[@]}" volume inspect --format '{{index .Options "device"}}' \
          "${name}" 2>/dev/null)"
        [[ -n "${resolved}" ]] || resolved="${src}"
      fi
      [[ -n "${resolved}" ]] || continue
      resolved="$(realpath -m "${resolved}")"
      for dev in "${binds[@]}"; do
        if [[ "${resolved}" == "${dev}" || "${resolved}" == "${dev}/"* ]]; then
          hits+=("${ctr}")
        fi
      done
    done < <("${PODMAN[@]}" inspect "${ctr}" \
      --format '{{range .Mounts}}{{.Type}}|{{.Name}}|{{.Source}}{{"\n"}}{{end}}')
  done < <("${PODMAN[@]}" ps -a --format '{{.Names}}')
  if [[ "${#hits[@]}" -gt 0 ]]; then
    mapfile -t hits < <(printf '%s\n' "${hits[@]}" | sort -u)
  fi
  for ctr in "${hits[@]}"; do
    if [[ "$("${PODMAN[@]}" inspect --format '{{.State.Running}}' "${ctr}")" == true ]]; then
      echo "rebuild_full_site.sh: ${ctr} mounts a db data bind; podman stop -t 3600 ${ctr}"
      "${PODMAN[@]}" stop -t 3600 "${ctr}" >/dev/null || true
    fi
    if [[ "$("${PODMAN[@]}" inspect --format '{{.State.Running}}' "${ctr}")" != false ]]; then
      echo "rebuild_full_site.sh: ${ctr} mounts a db data bind and is still running" >&2
      return 1
    fi
  done
  for dev in "${binds[@]}"; do
    lock="${dev}/${DB_LOCK_FILE}"
    [[ "$(preflight_probe "${lock}")" == no ]] && continue
    if ! compose_host_fs flock -n "${lock}" true; then
      echo "rebuild_full_site.sh: ${lock} is held (or unreadable): a server outside any" \
        "listed container still has this data dir open" >&2
      return 1
    fi
  done
}

compose_up_project_stack() {
  compose_down_project || return 1
  LAST_STEP="db bind container scan (stop -t 3600, lock files free)"
  echo "rebuild_full_site.sh: ${LAST_STEP} ..."
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[dry-run] (not executed) db_bind_containers_stop"
  elif ! db_bind_containers_stop; then
    echo "rebuild_full_site.sh: refusing to start; stack left down (see db bind scan above)" >&2
    return 1
  fi
  LAST_STEP="bind volume guard (pre-up volume options)"
  echo "rebuild_full_site.sh: ${LAST_STEP} ..."
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[dry-run] (not executed) compose_bind_volumes_preflight"
  elif ! compose_bind_volumes_preflight; then
    echo "rebuild_full_site.sh: refusing to start; stack left down (see bind volume guard above)" >&2
    return 1
  fi
  LAST_STEP="podman-compose up -d --no-build (default stack)"
  echo "rebuild_full_site.sh: ${LAST_STEP} ..."
  run_cmd "${PODMAN_COMPOSE[@]}" up -d --no-build || return 1
}

compose_service_container_name() {
  printf '%s_%s_1' "${HPCPERFSTATS_COMPOSE_PROJECT}" "$1"
}

wait_for_compose_service_running() {
  local svc="$1"
  local timeout="${2:-${HPCPERFSTATS_STACK_VERIFY_WAIT_TIMEOUT:-300}}"
  local name elapsed=0
  name="$(compose_service_container_name "${svc}")"
  while [[ "${elapsed}" -lt "${timeout}" ]]; do
    if [[ "$("${PODMAN[@]}" inspect --format '{{.State.Running}}' "${name}" 2>/dev/null)" == "true" ]]; then
      return 0
    fi
    sleep 2
    elapsed=$((elapsed + 2))
  done
  echo "rebuild_full_site.sh: timed out waiting for ${name} to run (${timeout}s)" >&2
  "${PODMAN[@]}" logs --tail 50 "${name}" 2>&1 || true
  return 1
}

verify_default_stack_running() {
  local svc
  local -a required=(web pipeline valkey proxy db rabbitmq)
  for svc in "${required[@]}"; do
    if ! compose_service_container_exists "${svc}"; then
      echo "rebuild_full_site.sh: required service container missing: ${svc}" >&2
      return 1
    fi
    wait_for_compose_service_running "${svc}" || return 1
  done
}

# web/pipeline connect to db over the Unix socket on the shared postgres_runtime
# tmpfs ([DEFAULT] host = /run/postgresql). "Running" is not enough: a container
# whose ini points at the socket but that does not share db's socket volume
# waits forever in its startup script and still shows as running.
verify_postgres_socket_shared() {
  local sock=/run/postgresql/.s.PGSQL.5432
  local timeout="${HPCPERFSTATS_STACK_VERIFY_WAIT_TIMEOUT:-300}"
  local svc name elapsed
  for svc in web pipeline; do
    name="$(compose_service_container_name "${svc}")"
    elapsed=0
    until "${PODMAN[@]}" exec "${name}" test -S "${sock}" 2>/dev/null; do
      if [[ "${elapsed}" -ge "${timeout}" ]]; then
        echo "rebuild_full_site.sh: ${svc} cannot see the db socket ${sock} after ${timeout}s;" \
          "db, web and pipeline must all mount postgres_runtime (recreate them together)" >&2
        "${PODMAN[@]}" logs --tail 20 "${name}" 2>&1 || true
        return 1
      fi
      sleep 2
      elapsed=$((elapsed + 2))
    done
  done
}

# Restart db_pg18 only when it ran before down and the site still defines it
# (legacy include). One-shot copy containers follow in pg18_oneshot_restart_saved.
restart_db_pg18_if_it_was_running() {
  local name elapsed=0 io_method services
  [[ "${PG18_WAS_RUNNING}" -eq 1 ]] || return 0
  LAST_STEP="restart ${PG18_SERVICE} (was running before down)"
  services="$("${PODMAN_COMPOSE[@]}" --profile pg18-migrate config --services 2>/dev/null)" \
    || return 1
  if ! grep -qx "${PG18_SERVICE}" <<<"${services}"; then
    echo "rebuild_full_site.sh: ${PG18_SERVICE} was running but is no longer defined; not restarted"
    return 0
  fi
  echo "rebuild_full_site.sh: ${LAST_STEP} ..."
  run_cmd "${PODMAN_COMPOSE[@]}" --profile pg18-migrate up -d --no-build "${PG18_SERVICE}" \
    || return 1
  [[ "${DRY_RUN}" -eq 0 ]] || return 0
  name="$(compose_service_container_name "${PG18_SERVICE}")"
  until "${PODMAN[@]}" exec "${name}" \
    pg_isready -U hpcperfstats -d postgres -h 127.0.0.1 -p 5432 >/dev/null 2>&1; do
    if [[ "${elapsed}" -ge "${PG18_READY_TIMEOUT}" ]]; then
      echo "rebuild_full_site.sh: ${name} not ready after ${PG18_READY_TIMEOUT}s" >&2
      "${PODMAN[@]}" logs --tail 50 "${name}" 2>&1 || true
      return 1
    fi
    sleep 5
    elapsed=$((elapsed + 5))
  done
  # shellcheck disable=SC2016  # expands inside the container
  io_method="$("${PODMAN[@]}" exec "${name}" sh -c 'PGPASSWORD="${POSTGRES_PASSWORD}" psql \
    -h 127.0.0.1 -U "${POSTGRES_USER}" -d postgres -Atc "SHOW io_method"')" || return 1
  echo "rebuild_full_site.sh: ${name} ready; io_method=${io_method}"
}

# Print the shell-quoted restart recipe of one-shot container $1 from podman
# inspect: PGPASSWORD (empty when unset), compose service, entrypoint, host
# source of the /migrate bind, then the command arguments.
pg18_oneshot_recipe() {
  local py
  py="$(compose_yaml_python)" || return 1
  "${PODMAN[@]}" inspect "$1" | "${py}" -c '
import json
import shlex
import sys

c = json.load(sys.stdin)[0]
cfg = c["Config"]
ep = cfg.get("Entrypoint") or ""
if isinstance(ep, list):
    ep = shlex.join(ep)
binds = [m["Source"] for m in c.get("Mounts") or []
         if m.get("Destination") == "/migrate"]
svc = (cfg.get("Labels") or {}).get("com.docker.compose.service", "")
if not (ep and binds and svc):
    sys.exit(sys.argv[1] + ": no entrypoint, /migrate bind or compose service")
pw = [e.split("=", 1)[1] for e in cfg.get("Env") or []
      if e.startswith("PGPASSWORD=")]
print(shlex.join([(pw or [""])[0], svc, ep, binds[0], *(cfg.get("Cmd") or [])]))
' "$1"
}

# Record every running PG18 one-shot container, then stop them (clients of db and
# db_pg18; a stop rolls back their open transactions). A recipe that cannot be
# read stops the rebuild before any container is stopped.
pg18_oneshot_stop_running() {
  local name
  for name in "${PG18_ONESHOT_CONTAINERS[@]}"; do
    [[ "$("${PODMAN[@]}" inspect --format '{{.State.Running}}' "${name}" 2>/dev/null)" \
      == true ]] || continue
    LAST_STEP="record ${name} (running PG18 one-shot)"
    PG18_ONESHOT_RECIPE["${name}"]="$(pg18_oneshot_recipe "${name}")" || return 1
  done
  for name in "${!PG18_ONESHOT_RECIPE[@]}"; do
    echo "rebuild_full_site.sh: ${name} is running; stopping it, restarted after ${PG18_SERVICE}"
    run_cmd "${PODMAN[@]}" stop -t "${PG18_ONESHOT_STOP_TIMEOUT}" "${name}" || return 1
  done
}

# Start each recorded one-shot container again with its recorded command, restart
# off, after db_pg18 is ready. A container that does not start is named in
# PG18_ONESHOT_UNRESTARTED and warned about; the rebuild goes on to its summary
# and deploy smoke (the copy state is intact; the operator restarts it).
pg18_oneshot_restart_saved() {
  local name attempt
  local -a f tail run shown
  for name in "${!PG18_ONESHOT_RECIPE[@]}"; do
    LAST_STEP="restart ${name} (was running before down)"
    if [[ "${PG18_WAS_RUNNING}" -ne 1 ]]; then
      echo "rebuild_full_site.sh: ${name} was running without ${PG18_SERVICE}; not restarted" >&2
      PG18_ONESHOT_UNRESTARTED+=" ${name}"
      continue
    fi
    eval "f=(${PG18_ONESHOT_RECIPE[${name}]})"
    run=("${PODMAN_COMPOSE[@]}" --profile pg18-migrate run -d --no-deps --name "${name}")
    shown=("${run[@]}")
    if [[ -n "${f[0]}" ]]; then
      run+=(-e "PGPASSWORD=${f[0]}")
      shown+=(-e "PGPASSWORD=<redacted>")
    fi
    tail=(-v "${f[3]}:/migrate:ro" --entrypoint "${f[2]}" "${f[1]}" "${f[@]:4}")
    run+=("${tail[@]}")
    shown+=("${tail[@]}")
    echo "rebuild_full_site.sh: ${LAST_STEP} ..."
    printf '+'
    printf ' %q' "${shown[@]}"
    printf '\n'
    [[ "${DRY_RUN}" -eq 0 ]] || continue
    for ((attempt = 1; attempt <= PG18_ONESHOT_START_ATTEMPTS; attempt++)); do
      "${PODMAN[@]}" rm -f "${name}" >/dev/null 2>&1 || true
      "${run[@]}" && break
      echo "rebuild_full_site.sh: ${name} start attempt ${attempt} failed" >&2
      sleep 10
    done
    if ((attempt > PG18_ONESHOT_START_ATTEMPTS)) \
      || ! "${PODMAN[@]}" update --restart=no "${name}"; then
      echo "rebuild_full_site.sh: ${name} not restarted; start it by hand" >&2
      PG18_ONESHOT_UNRESTARTED+=" ${name}"
    fi
  done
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

PHASE=preflight
UP_COMPLETED=0
LAST_STEP=

on_exit() {
  local ec=$?
  if [[ "${UP_COMPLETED}" -eq 0 && "${BUILD_ONLY}" -eq 0 && "${NO_START}" -eq 0 && "${DRY_RUN}" -eq 0 ]]; then
    echo "rebuild_full_site.sh: exited (code ${ec}) before podman-compose up finished (phase=${PHASE} last_step=${LAST_STEP:-unknown})." >&2
    if [[ "${PHASE}" == preflight ]]; then
      echo "rebuild_full_site.sh: preflight refused; nothing was built or stopped." >&2
    fi
    if [[ "${PHASE}" == build ]]; then
      echo "rebuild_full_site.sh: scroll above for the failing build step" \
        "(often proxy or db after hpcperfstats:latest tags)." >&2
      echo "rebuild_full_site.sh: retry in isolation: podman build -f ${REPO_ROOT}/services-conf/proxy.Dockerfile -t hpcperfstats-proxy ${REPO_ROOT}" >&2
    fi
    echo "rebuild_full_site.sh: collectstatic in Dockerfile output alone is NOT a successful full rebuild." >&2
  fi
}

print_stack_summary() {
  local net_id svc name
  echo ""
  echo "=== Stack summary: project=${HPCPERFSTATS_COMPOSE_PROJECT} network=${HPCPERFSTATS_NETWORK_NAME} ==="
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[dry-run] skipped stack summary"
    return 0
  fi
  net_id="$("${PODMAN[@]}" network inspect "${HPCPERFSTATS_NETWORK_NAME}" --format '{{.Id}}' 2>/dev/null || echo 'MISSING')"
  echo "Network ${HPCPERFSTATS_NETWORK_NAME} id=${net_id}"
  echo ""
  echo "--- podman-compose ps ---"
  "${PODMAN_COMPOSE[@]}" ps 2>/dev/null || true
  echo ""
  echo "--- Containers (name / container ID / image ID / status) ---"
  "${PODMAN[@]}" ps -a \
    --filter "label=io.podman.compose.project=${HPCPERFSTATS_COMPOSE_PROJECT}" \
    --format 'table {{.Names}}\t{{.ID}}\t{{.ImageID}}\t{{.Status}}' 2>/dev/null || true
  echo ""
  echo "--- Per-service inspect (container + image) ---"
  for svc in web pipeline valkey proxy db rabbitmq "${PG18_SERVICE}"; do
    name="${HPCPERFSTATS_COMPOSE_PROJECT}_${svc}_1"
    if "${PODMAN[@]}" container exists "${name}" 2>/dev/null; then
      "${PODMAN[@]}" inspect "${name}" --format "${svc}: container={{.Id}} image={{.Image}}" 2>/dev/null || true
    else
      echo "${svc}: (no container ${name})"
    fi
  done
}

run_compose_up_and_summary() {
  echo "=== rebuild_full_site.sh: starting podman-compose down + up (no --build) ==="
  run_stack_up_and_verify || exit 1
  rabbitmq_apply_disk_limit

  PHASE=summary
  print_stack_summary
  echo "Full-site rebuild complete (build + up)."
  if [[ -n "${PG18_ONESHOT_UNRESTARTED}" ]]; then
    echo "rebuild_full_site.sh: WARNING: not restarted, start by hand:${PG18_ONESHOT_UNRESTARTED}" >&2
  fi
  deploy_smoke_run_t0
}

main() {
  trap on_exit EXIT
  preflight
  deploy_smoke_decide
  deploy_smoke_pre_deploy

  PHASE=build
  echo "rebuild_full_site.sh: project=${HPCPERFSTATS_COMPOSE_PROJECT} DRY_RUN=${DRY_RUN} BUILD_ONLY=${BUILD_ONLY} NO_START=${NO_START}"
  if [[ "${BUILD_ONLY}" -eq 1 || "${NO_START}" -eq 1 || "${DRY_RUN}" -eq 1 ]]; then
    echo "NOTE: compose down + up runs only when all three flags above are 0." >&2
  fi
  compose_build_all_images

  if [[ "${BUILD_ONLY}" -eq 1 ]]; then
    echo "rebuild_full_site.sh: FINISHED BUILD ONLY — did not run podman-compose up (use without --build-only to recreate containers)." >&2
    UP_COMPLETED=1
    return 0
  fi

  if [[ "${NO_START}" -eq 1 ]]; then
    echo "rebuild_full_site.sh: FINISHED WITHOUT UP — did not run podman-compose up (use without --no-start to recreate containers)." >&2
    UP_COMPLETED=1
    return 0
  fi

  run_compose_up_and_summary
}

main "$@"
