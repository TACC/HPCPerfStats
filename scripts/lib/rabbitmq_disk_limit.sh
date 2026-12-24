#!/usr/bin/env bash
# Give RabbitMQ a disk_free_limit from the archive space tiers.
# Source from scripts/rebuild_full_site.sh and scripts/rebuild_pipeline.sh
# (not executed directly).
#
# rabbitmq_apply_disk_limit measures the filesystem that holds the broker's
# data, asks the pipeline container for the limit
# (hpcperfstats.dbload.lib.rabbitmq_disk_limit), writes it to
# services-conf/rabbitmq_site/disk_limit.conf for the next broker start and
# sets it on the running broker. It never fails a rebuild: every problem is a
# WARN, and the broker keeps the limit it has.
#
# Requires PODMAN, REPO_ROOT, DRY_RUN and HPCPERFSTATS_COMPOSE_PROJECT.

RABBITMQ_DISK_LIMIT_WAIT_TIMEOUT="${HPCPERFSTATS_RABBITMQ_DISK_LIMIT_WAIT_TIMEOUT:-300}"

rabbitmq_disk_limit_warn() {
  echo "WARN: broker disk limit not applied: $*" >&2
}

# An exec before the first boot finished can create the Erlang cookie with the
# wrong owner, so nothing runs in the broker until it is healthy.
rabbitmq_wait_healthy() {
  local name="$1" deadline=$((SECONDS + RABBITMQ_DISK_LIMIT_WAIT_TIMEOUT)) state
  while :; do
    state="$("${PODMAN[@]}" inspect --format \
      '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "${name}" 2>/dev/null)" || state=
    [[ "${state}" == healthy ]] && return 0
    if [[ "${state}" != starting || "${SECONDS}" -ge "${deadline}" ]]; then
      rabbitmq_disk_limit_warn "${name} health is '${state:-unknown}'"
      return 1
    fi
    sleep 2
  done
}

rabbitmq_apply_disk_limit() {
  local broker="${HPCPERFSTATS_COMPOSE_PROJECT}_rabbitmq_1"
  local pipeline="${HPCPERFSTATS_COMPOSE_PROJECT}_pipeline_1"
  local conf="${REPO_ROOT}/services-conf/rabbitmq_site/disk_limit.conf"
  local dev size_kib limit
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[dry-run] would set the RabbitMQ disk_free_limit on ${broker}"
    return 0
  fi
  rabbitmq_wait_healthy "${broker}" || return 0
  dev="$("${PODMAN[@]}" exec "${broker}" stat -c %d /var/lib/rabbitmq 2>/dev/null)" || dev=
  size_kib="$("${PODMAN[@]}" exec "${broker}" df -P -k /var/lib/rabbitmq 2>/dev/null \
    | awk 'NR == 2 { print $2 }')" || size_kib=
  if [[ ! "${dev}" =~ ^[0-9]+$ || ! "${size_kib}" =~ ^[1-9][0-9]*$ ]]; then
    rabbitmq_disk_limit_warn "cannot measure /var/lib/rabbitmq in ${broker}"
    return 0
  fi
  limit="$("${PODMAN[@]}" exec "${pipeline}" python3 -m \
    hpcperfstats.dbload.lib.rabbitmq_disk_limit \
    --broker-dev "${dev}" --broker-size "$((size_kib * 1024))" | tail -n 1)" || limit=
  if [[ ! "${limit}" =~ ^[1-9][0-9]*$ ]]; then
    rabbitmq_disk_limit_warn "${pipeline} returned '${limit}'"
    return 0
  fi
  if ! { printf 'disk_free_limit.absolute = %s\n' "${limit}" >"${conf}.tmp" \
    && chmod 644 "${conf}.tmp" && mv -f "${conf}.tmp" "${conf}"; }; then
    rm -f "${conf}.tmp"
    echo "WARN: cannot write ${conf}; the limit lasts until the broker restarts" >&2
  fi
  # The health check (ping) passes before the rabbit app is up, and the command
  # needs the app (exit 64 without it).
  if ! "${PODMAN[@]}" exec "${broker}" rabbitmqctl await_startup \
    --timeout "${RABBITMQ_DISK_LIMIT_WAIT_TIMEOUT}" >/dev/null \
    || ! "${PODMAN[@]}" exec "${broker}" rabbitmqctl set_disk_free_limit "${limit}" >/dev/null; then
    rabbitmq_disk_limit_warn "rabbitmqctl set_disk_free_limit ${limit} failed"
    return 0
  fi
  echo "RabbitMQ disk_free_limit set to ${limit} bytes on ${broker}"
}
