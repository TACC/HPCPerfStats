#!/usr/bin/env bash
set -euo pipefail

MONITOR_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TEST_ROOT="${MONITOR_ROOT}/tests"
BOOTSTRAP="${TEST_ROOT}/scripts/bootstrap_local_rabbitmq.sh"
VALIDATOR="${TEST_ROOT}/rmq_integration_validate.py"

REPO_ROOT="$(cd "${MONITOR_ROOT}/../.." && pwd)"
VENV_PY="${REPO_ROOT}/.venv/bin/python"
VENV_PIP="${REPO_ROOT}/.venv/bin/pip"
REQ_FILE="${TEST_ROOT}/requirements-rabbitmq-integration.txt"

# check_send_order BODIES_JSON DRAIN_START MIN_BACKLOG: the outage case's verdict over the
# message bodies in the order the queue delivered them. Every sample block header
# (<timestamp> <jobid> <host>) carries a timestamp that does not decrease, at least MIN_BACKLOG
# samples are older than DRAIN_START (the backlog the spool held), and a `$` sits after the last
# backlog sample and before the first sample of the daemon started at DRAIN_START (its startup
# schema goes out after the backlog).
check_send_order() {
  "${VENV_PY}" - "$@" <<'PY'
import json
import sys

bodies = json.load(open(sys.argv[1], encoding="utf-8"))
drain_start = float(sys.argv[2])
min_backlog = int(sys.argv[3])
events = []
for body in bodies:
    if body.startswith("$"):
        events.append(None)
        continue
    for line in body.splitlines():
        fields = line.split()
        try:
            ts = float(fields[0]) if len(fields) >= 3 else None
        except ValueError:
            ts = None
        if ts is not None:
            events.append(ts)
samples = [e for e in events if e is not None]
for prev, cur in zip(samples, samples[1:]):
    if cur < prev:
        sys.exit(f"send order: sample {cur} delivered after {prev}")
backlog = [i for i, e in enumerate(events) if e is not None and e < drain_start]
if len(backlog) < min_backlog:
    sys.exit(f"send order: {len(backlog)} backlog sample(s), need >= {min_backlog}")
first_new = next((i for i, e in enumerate(events) if e is not None and e >= drain_start),
                 len(events))
if None not in events[backlog[-1] + 1:first_new]:
    sys.exit("send order: no startup $ between the backlog and the new daemon's samples")
print(f"send order ok: {len(backlog)} backlog sample(s), then $, then "
      f"{len(samples) - len(backlog)} new sample(s)")
PY
}

# --order-selftest: the outage and memory-alarm verdicts on synthetic deliveries (no broker, no
# daemon): in order passes; a reversed backlog, or a startup $ ahead of the backlog, fails; every
# sample once with a merged body passes; a repeated sample header, a missing interval or no body
# with enough samples fails. make check runs it,
# on cluster nodes too, so without the workspace venv it uses python3 (3.6+), and skips (77)
# without one.
if [[ "${1:-}" == "--order-selftest" ]]; then
  if [[ ! -x "${VENV_PY}" ]]; then
    VENV_PY="$(command -v python3)" || {
      echo "SKIP: order self-test needs python3"
      exit 77
    }
  fi
  st="$(mktemp -d)"
  trap 'rm -rf "${st}"' EXIT
  "${VENV_PY}" - "${st}" <<'PY'
import json
import sys

d = sys.argv[1]
schema = "$hpcperfstats 3.1\nhostname h\n!host_mem used\n"
back = ["100.0 - h\nhost_mem - 1\n", "101.0 - h\nhost_mem - 1\n102.0 - h\nhost_mem - 1\n"]
new = ["200.0 - h\nhost_mem - 1\n"]
cases = {"ok": [schema] + back + [schema] + new,
         "reversed": [schema] + back[::-1] + [schema] + new,
         "dollar_first": [schema, schema] + back + new}
trail = "%spool v=1 t=105.0 left_s=60 bind=records\n"
cases["once_ok"] = [schema + "\n" + back[0] + trail, back[1] + trail]
cases["once_dup"] = cases["once_ok"] + [back[1] + trail]
cases["once_gap"] = [schema + "\n" + back[0], new[0]]
cases["once_unmerged"] = [schema + "\n" + back[0] + trail, back[0].replace("100.0", "101.0")]
for name, bodies in cases.items():
    json.dump(bodies, open(f"{d}/{name}.json", "w", encoding="utf-8"))
PY
  check_send_order "${st}/ok.json" 150 3
  for bad in reversed dollar_first; do
    if check_send_order "${st}/${bad}.json" 150 3 2>/dev/null; then
      echo "error: order self-test: ${bad} delivery passed" >&2
      exit 1
    fi
  done
  "${VENV_PY}" "${VALIDATOR}" exactly-once "${st}/once_ok.json" 5 2
  for bad in once_dup once_gap once_unmerged; do
    if "${VENV_PY}" "${VALIDATOR}" exactly-once "${st}/${bad}.json" 5 2 2>/dev/null; then
      echo "error: exactly-once self-test: ${bad} delivery passed" >&2
      exit 1
    fi
  done
  echo "order self-test passed"
  exit 0
fi

BUILD_DIR="${1:-${MONITOR_ROOT}/.build-static}"
DAEMON_BIN="${BUILD_DIR}/src/hpcperfstatsd"

if [[ ! -x "${DAEMON_BIN}" ]]; then
  echo "error: daemon binary not found: ${DAEMON_BIN}" >&2
  exit 1
fi
if [[ ! -x "${BOOTSTRAP}" ]]; then
  echo "error: bootstrap script not executable: ${BOOTSTRAP}" >&2
  exit 1
fi
if [[ ! -x "${VENV_PY}" || ! -x "${VENV_PIP}" ]]; then
  echo "error: missing python venv tools at ${REPO_ROOT}/.venv" >&2
  exit 1
fi

find_free_port() {
  "${VENV_PY}" - <<'PY'
import socket
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.bind(("127.0.0.1", 0))
print(s.getsockname()[1])
s.close()
PY
}

query_queue_depth() {
  "${VENV_PY}" - "$RMQ_PORT" "$QUEUE_NAME" "$RMQ_USER" "$RMQ_PASSWORD" "$RMQ_VHOST" <<'PY'
import sys
import pika

port = int(sys.argv[1])
queue = sys.argv[2]
user = sys.argv[3]
password = sys.argv[4]
vhost = sys.argv[5]
creds = pika.PlainCredentials(user, password)
params = pika.ConnectionParameters(
    host="127.0.0.1",
    port=port,
    virtual_host=vhost,
    credentials=creds,
    connection_attempts=2,
    retry_delay=0.5,
    socket_timeout=3,
    stack_timeout=5,
)
conn = pika.BlockingConnection(params)
ch = conn.channel()
q = ch.queue_declare(queue=queue, durable=True, passive=False)
print(q.method.message_count)
conn.close()
PY
}

TMP_BASE="$(mktemp -d)"
RMQ_PORT="$(find_free_port)"
RMQ_DIST_PORT="$(find_free_port)"
QUEUE_NAME="hpcperfstats-integration-$$"
RMQ_USER="${RMQ_USER:-hpcperfstats}"
RMQ_PASSWORD="${RMQ_PASSWORD:-hpcperfstats}"
RMQ_VHOST="${RMQ_VHOST:-/}"
RMQ_NODE_NAME="rabbitmq_monitor_${$}"

CONF_FILE="${TMP_BASE}/hpcperfstats.conf"
JOBID_FILE="${TMP_BASE}/jobid"
DUMP_DIR="${TMP_BASE}/dump"
RMQ_LOG_DIR="${TMP_BASE}/rmq-logs"
RMQ_DATA_DIR="${TMP_BASE}/rmq-data"
RMQ_ETC_DIR="${TMP_BASE}/rmq-etc"
MONITOR_LOG="${TMP_BASE}/monitor.log"
RMQ_MESSAGES_JSON="${TMP_BASE}/messages.json"
MON_PID=""
TEST_OK=0
MONITOR_FAILED_NO_MESSAGES=0

run_monitor_until_queue_depth() {
  local daemon_path="$1"
  local min_messages="$2"
  local queue_wait_timeout="$3"
  local queue_wait_poll="$4"
  local queue_depth=0
  local elapsed=0

  echo "Launching monitor daemon for RabbitMQ publish: ${daemon_path}"
  "${daemon_path}" -s "127.0.0.1" -p "${RMQ_PORT}" -q "${QUEUE_NAME}" -c "${CONF_FILE}" -t "${DUMP_DIR}" >"${MONITOR_LOG}" 2>&1 &
  MON_PID="$!"

  sleep "${MONITOR_INITIAL_SLEEP_SECONDS:-3}"

  echo "Waiting for queue depth >= ${min_messages}"
  while (( elapsed < queue_wait_timeout )); do
    if ! kill -0 "${MON_PID}" 2>/dev/null; then
      echo "error: monitor exited before queue populated" >&2
      echo "--- monitor log ---" >&2
      sed -n '1,220p' "${MONITOR_LOG}" >&2 || true
      return 1
    fi
    queue_depth="$(query_queue_depth || echo 0)"
    echo "queue depth=${queue_depth} elapsed=${elapsed}s"
    if [[ "${queue_depth}" =~ ^[0-9]+$ ]] && (( queue_depth >= min_messages )); then
      return 0
    fi
    sleep "${queue_wait_poll}"
    elapsed=$((elapsed + queue_wait_poll))
  done

  echo "error: queue did not reach ${min_messages} message(s), depth=${queue_depth}" >&2
  echo "--- monitor log ---" >&2
  sed -n '1,220p' "${MONITOR_LOG}" >&2 || true
  MONITOR_FAILED_NO_MESSAGES=1
  return 1
}

cleanup() {
  if [[ -n "${MON_PID}" ]]; then
    kill "${MON_PID}" 2>/dev/null || true
    if ! timeout 10 bash -c "while kill -0 ${MON_PID} 2>/dev/null; do sleep 0.2; done"; then
      kill -9 "${MON_PID}" 2>/dev/null || true
    fi
    wait "${MON_PID}" 2>/dev/null || true
  fi
  INSTALL_ROOT="${INSTALL_ROOT:-$HOME/.cache/hpcperfstats-rmq}" \
    ERLANG_HOME="${ERLANG_HOME:-}" \
    RABBITMQ_HOME="${RABBITMQ_HOME:-}" \
    RMQ_NODE_NAME="${RMQ_NODE_NAME}" \
    "${BOOTSTRAP}" stop || true
  if [[ "${TEST_OK}" -eq 1 || "${KEEP_RMQ_TEST_TMP:-0}" != "1" ]]; then
    rm -rf "${TMP_BASE}"
  else
    echo "preserving temp dir for debugging: ${TMP_BASE}" >&2
  fi
}
trap cleanup EXIT

mkdir -p "${DUMP_DIR}" "${RMQ_LOG_DIR}" "${RMQ_DATA_DIR}" "${RMQ_ETC_DIR}"
printf -- "-\n" >"${JOBID_FILE}"

cat >"${CONF_FILE}" <<EOF
server 127.0.0.1
port ${RMQ_PORT}
queue ${QUEUE_NAME}
user ${RMQ_USER}
password ${RMQ_PASSWORD}
jobid_file ${JOBID_FILE}
sample_freq 1
send_freq 1
buffer 64
EOF

if ! "${VENV_PY}" -c "import pika" >/dev/null 2>&1; then
  echo "Installing Python dependency pika into ${REPO_ROOT}/.venv"
  "${VENV_PIP}" install -r "${REQ_FILE}"
fi

echo "Starting local RabbitMQ bootstrap"
INSTALL_ROOT="${INSTALL_ROOT:-$HOME/.cache/hpcperfstats-rmq}" \
  ERLANG_HOME="${ERLANG_HOME:-}" \
  RABBITMQ_HOME="${RABBITMQ_HOME:-}" \
  RMQ_PORT="${RMQ_PORT}" \
  RMQ_NODE_NAME="${RMQ_NODE_NAME}" \
  RMQ_USER="${RMQ_USER}" \
  RMQ_PASSWORD="${RMQ_PASSWORD}" \
  RMQ_VHOST="${RMQ_VHOST}" \
  RMQ_DIST_PORT="${RMQ_DIST_PORT}" \
  RMQ_LOG_DIR="${RMQ_LOG_DIR}" \
  RMQ_DATA_DIR="${RMQ_DATA_DIR}" \
  RMQ_ETC_DIR="${RMQ_ETC_DIR}" \
  ERLANG_ARCHIVE_SHA256="${ERLANG_ARCHIVE_SHA256:-}" \
  RABBITMQ_ARCHIVE_SHA256="${RABBITMQ_ARCHIVE_SHA256:-}" \
  SKIP_DOWNLOAD="${SKIP_DOWNLOAD:-0}" \
  "${BOOTSTRAP}" start

MIN_MESSAGES="${MIN_MESSAGES:-2}"
QUEUE_WAIT_TIMEOUT_SECONDS="${QUEUE_WAIT_TIMEOUT_SECONDS:-45}"
QUEUE_WAIT_POLL_SECONDS="${QUEUE_WAIT_POLL_SECONDS:-1}"
if ! run_monitor_until_queue_depth "${DAEMON_BIN}" "${MIN_MESSAGES}" "${QUEUE_WAIT_TIMEOUT_SECONDS}" "${QUEUE_WAIT_POLL_SECONDS}"; then
  if [[ "${MONITOR_FAILED_NO_MESSAGES}" -eq 1 ]] && grep -q "mad_rpc_open_port" "${MONITOR_LOG}" 2>/dev/null; then
    echo "Retrying integration with monitor rebuilt --disable-infiniband"
    kill "${MON_PID}" 2>/dev/null || true
    wait "${MON_PID}" 2>/dev/null || true
    MON_PID=""
    (
      cd "${MONITOR_ROOT}" &&
      SKIP_DEPS=1 ./scripts/build_static_bundle.sh --disable-infiniband
    )
    if [[ ! -x "${DAEMON_BIN}" ]]; then
      echo "error: daemon binary missing after --disable-infiniband rebuild" >&2
      exit 1
    fi
    MONITOR_FAILED_NO_MESSAGES=0
    : >"${MONITOR_LOG}"
    run_monitor_until_queue_depth "${DAEMON_BIN}" "${MIN_MESSAGES}" "${QUEUE_WAIT_TIMEOUT_SECONDS}" "${QUEUE_WAIT_POLL_SECONDS}"
  else
    exit 1
  fi
fi

kill "${MON_PID}" 2>/dev/null || true
if ! timeout 15 bash -c "while kill -0 ${MON_PID} 2>/dev/null; do sleep 0.2; done"; then
  kill -9 "${MON_PID}" 2>/dev/null || true
fi
wait "${MON_PID}" 2>/dev/null || true
MON_PID=""

echo "Validating RabbitMQ messages"
"${VENV_PY}" -c "import pika; print('pika import ok')" >/dev/null
timeout "${VALIDATOR_TIMEOUT_SECONDS:-120}" \
"${VENV_PY}" "${VALIDATOR}" \
  --host "127.0.0.1" \
  --port "${RMQ_PORT}" \
  --queue "${QUEUE_NAME}" \
  --user "${RMQ_USER}" \
  --password "${RMQ_PASSWORD}" \
  --vhost "${RMQ_VHOST}" \
  --min-messages "${MIN_MESSAGES}" \
  --timeout-seconds "${VALIDATE_TIMEOUT_SECONDS:-20}" \
  --out-json "${RMQ_MESSAGES_JSON}"

# stop_monitor: SIGTERM the daemon (it spools its RAM ring at shutdown), SIGKILL after 15 s.
stop_monitor() {
  kill "${MON_PID}" 2>/dev/null || true
  if ! timeout 15 bash -c "while kill -0 ${MON_PID} 2>/dev/null; do sleep 0.2; done"; then
    kill -9 "${MON_PID}" 2>/dev/null || true
  fi
  wait "${MON_PID}" 2>/dev/null || true
  MON_PID=""
}

# rmq_ctl ARGS...: rabbitmqctl on the test broker.
rmq_ctl() {
  INSTALL_ROOT="${INSTALL_ROOT:-$HOME/.cache/hpcperfstats-rmq}" \
    ERLANG_HOME="${ERLANG_HOME:-}" \
    RABBITMQ_HOME="${RABBITMQ_HOME:-}" \
    RMQ_NODE_NAME="${RMQ_NODE_NAME}" \
    "${BOOTSTRAP}" ctl "$@"
}

# fetch_bodies QUEUE OUT_JSON: every message left on QUEUE, decoded, in delivery order.
fetch_bodies() {
  "${VENV_PY}" - "$RMQ_PORT" "$1" "$RMQ_USER" "$RMQ_PASSWORD" "$RMQ_VHOST" "$2" <<'PY'
import json
import sys

import pika

port, queue, user, password, vhost, out = sys.argv[1:7]
params = pika.ConnectionParameters(host="127.0.0.1", port=int(port), virtual_host=vhost,
                                   credentials=pika.PlainCredentials(user, password),
                                   connection_attempts=2, retry_delay=0.5, socket_timeout=3)
conn = pika.BlockingConnection(params)
ch = conn.channel()
bodies = []
while True:
    method, _, body = ch.basic_get(queue=queue, auto_ack=True)
    if method is None:
        break
    bodies.append(body.decode("utf-8"))
conn.close()
json.dump(bodies, open(out, "w", encoding="utf-8"))
print(f"fetched {len(bodies)} message(s) from {queue}")
PY
}

# Outage case (spool-first): a daemon whose broker port is closed runs past its RAM window, so
# samples spill to spool-*.sfs, and is stopped; a daemon on the live broker with the same dump
# dir must then deliver the backlog oldest first and its startup $ after it.
echo "Outage case: broker port closed, then restored"
OUT_QUEUE="${QUEUE_NAME}-outage"
OUT_DUMP="${TMP_BASE}/dump-outage"
CLOSED_PORT="$(find_free_port)"
mkdir -p "${OUT_DUMP}"
sed -e "s/^port .*/port ${CLOSED_PORT}/" -e "s/^queue .*/queue ${OUT_QUEUE}/" "${CONF_FILE}" \
  >"${TMP_BASE}/outage.conf"
sed -e "s/^queue .*/queue ${OUT_QUEUE}/" "${CONF_FILE}" >"${TMP_BASE}/drain.conf"
OUTAGE_SECONDS="${OUTAGE_SECONDS:-12}"
"${DAEMON_BIN}" -c "${TMP_BASE}/outage.conf" -t "${OUT_DUMP}" >"${MONITOR_LOG}" 2>&1 &
MON_PID="$!"
sleep "${OUTAGE_SECONDS}"
if ! compgen -G "${OUT_DUMP}/spool-*.sfs" >/dev/null; then
  echo "error: no spool segment after ${OUTAGE_SECONDS}s with the broker port closed" >&2
  sed -n '1,120p' "${MONITOR_LOG}" >&2 || true
  exit 1
fi
stop_monitor
ls "${OUT_DUMP}"

DRAIN_START="$(date +%s.%N)"
"${DAEMON_BIN}" -c "${TMP_BASE}/drain.conf" -t "${OUT_DUMP}" >"${MONITOR_LOG}" 2>&1 &
MON_PID="$!"
elapsed=0
while compgen -G "${OUT_DUMP}/spool-*.sfs" >/dev/null; do
  if (( elapsed >= QUEUE_WAIT_TIMEOUT_SECONDS )); then
    echo "error: spool not drained after ${elapsed}s: $(ls "${OUT_DUMP}")" >&2
    sed -n '1,120p' "${MONITOR_LOG}" >&2 || true
    exit 1
  fi
  sleep 1
  elapsed=$((elapsed + 1))
done
# A few samples of the new daemon follow its startup $.
sleep "${DRAIN_EXTRA_SECONDS:-4}"
stop_monitor
fetch_bodies "${OUT_QUEUE}" "${TMP_BASE}/outage.json"
# The conf's 1 s sample and send intervals give a RAM window of 6 samples; 7 backlog samples
# mean the outage daemon spilled past it.
check_send_order "${TMP_BASE}/outage.json" "${DRAIN_START}" 7

# Memory alarm case: a near-zero memory watermark makes the broker block publishers while the
# daemon keeps sampling at 1 s. During the alarm the daemon's one connection is blocked (it asked
# for connection.blocked); it stays the same connection throughout (a skipped send does not
# reconnect). After the alarm clears every sample arrives once: no repeated sample header and no
# interval over 5 s without a sample (none lost, no publish stalled the event loop), and the
# samples held during the block go out merged, at least 5 in one body (they were not written to
# the blocked socket one per send). The rmq_confirm_timeout clock stops while blocked, so no
# timeout fires and nothing is resent.
echo "Memory alarm case: broker blocks publishers, then unblocks"
ALARM_QUEUE="${QUEUE_NAME}-alarm"
ALARM_DUMP="${TMP_BASE}/dump-alarm"
mkdir -p "${ALARM_DUMP}"
sed -e "s/^queue .*/queue ${ALARM_QUEUE}/" "${CONF_FILE}" >"${TMP_BASE}/alarm.conf"
"${DAEMON_BIN}" -c "${TMP_BASE}/alarm.conf" -t "${ALARM_DUMP}" >"${MONITOR_LOG}" 2>&1 &
MON_PID="$!"
sleep "${ALARM_LEAD_SECONDS:-4}"
conn_before="$(rmq_ctl -q list_connections --no-table-headers name)"
rmq_ctl set_vm_memory_high_watermark 0.0000001
sleep "${ALARM_SECONDS:-15}"
alarm_state="$(rmq_ctl -q list_connections --no-table-headers name state)"
rmq_ctl set_vm_memory_high_watermark 0.4
sleep "${ALARM_DRAIN_SECONDS:-10}"
conn_after="$(rmq_ctl -q list_connections --no-table-headers name)"
stop_monitor
echo "connection during the alarm: ${alarm_state}"
if ! grep -q 'blocked$' <<<"${alarm_state}"; then
  echo "error: the daemon's connection was not blocked during the alarm" >&2
  exit 1
fi
if [[ -z "${conn_before}" || "${conn_before}" != "${conn_after}" ]]; then
  echo "error: connection changed across the alarm:" >&2
  echo "before: ${conn_before}; after: ${conn_after}" >&2
  exit 1
fi
fetch_bodies "${ALARM_QUEUE}" "${TMP_BASE}/alarm.json"
"${VENV_PY}" "${VALIDATOR}" exactly-once "${TMP_BASE}/alarm.json" 5 5

TEST_OK=1
echo "RabbitMQ integration test passed"
