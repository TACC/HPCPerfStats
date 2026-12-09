#!/usr/bin/env bash
# Pipeline ingest E2E (RabbitMQ -> archive -> sync_timedb -> update_metrics).
# Browser/navigation phase and the sync smoke self-test are included unless
# explicitly skipped.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"
# shellcheck source=compose_test_cmd.sh
. "$(dirname "${BASH_SOURCE[0]}")/compose_test_cmd.sh"

export HPCPERFSTATS_HTTP_PORT=18080
export HPCPERFSTATS_HTTPS_PORT=18443
export HPCPERFSTATS_AMQP_PORT=15673
export HPCPERFSTATS_SYSLOG_PORT=15514

KEEP_ENV=0
SKIP_BUILD=0
SKIP_PLAYWRIGHT_INSTALL=0
WITH_BROWSER=1
WITH_SYNC_SMOKE=1
# Seconds to wait for the test pipeline's first sync_timedb census line.
readonly SYNC_SMOKE_CENSUS_WAIT_SEC=600
HOST_PYTHON="${HPCPERFSTATS_HOST_PYTHON:-${ROOT_DIR}/../.venv/bin/python3}"

usage() {
  cat <<'EOF'
Run pipeline E2E workflow with rootless Podman.

Usage:
  tests/run_pipeline_e2e_workflow.sh [options]

Options:
  --keep-env                     Keep compose services/volumes after run
  --skip-build                   Skip docker compose build web
  --skip-playwright-install      Skip Playwright browser install in phase 2 container
  --skip-browser                 Skip phase 2 browser/navigation/API matrix tests
  --skip-sync-smoke              Skip phase 3 sync/deploy smoke wrapper self-test
  -h, --help                     Show this help

Environment:
  HPCPERFSTATS_PIPELINE_E2E      Set to 1 inside container by this script (gate for pytest).
Prerequisites:
  docker-compose.yaml plus tests/docker-compose.test-overlay.yaml (named /hpcperfstats volume).
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --keep-env)
      KEEP_ENV=1
      ;;
    --skip-build)
      SKIP_BUILD=1
      ;;
    --skip-playwright-install)
      SKIP_PLAYWRIGHT_INSTALL=1
      ;;
    --skip-browser)
      WITH_BROWSER=0
      ;;
    --skip-sync-smoke)
      WITH_SYNC_SMOKE=0
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage
      exit 2
      ;;
  esac
  shift
done

podman_runtime_require

cleanup() {
  compose_cleanup_bind_mount
  if [[ "$KEEP_ENV" -eq 1 ]]; then
    echo "Keeping compose environment (--keep-env)."
    return
  fi
  podman_compose_teardown "${COMPOSE_TEST[@]}"
}
trap cleanup EXIT

export COMPOSE_BIND_MOUNT_SKIP_BUILD="$SKIP_BUILD"
compose_prepare_bind_mount

echo "Resetting test project state and volumes..."
compose_test down -v --remove-orphans

if [[ "$SKIP_BUILD" -eq 0 ]]; then
  echo "Rebuilding web image..."
  compose_test build web
fi

echo "Starting db, valkey, rabbitmq..."
compose_test_ensure_db_image
compose_test up -d db valkey rabbitmq

echo "Waiting for healthy db, valkey, rabbitmq..."
db_health=""
valkey_health=""
rmq_health=""
for _ in $(seq 1 60); do
  db_id="$(compose_service_container_id db 2>/dev/null || true)"
  valkey_id="$(compose_service_container_id valkey 2>/dev/null || true)"
  rmq_id="$(compose_service_container_id rabbitmq 2>/dev/null || true)"

  if [[ -n "$db_id" && -n "$valkey_id" && -n "$rmq_id" ]]; then
    db_health="$(compose_container_health "$db_id" 2>/dev/null || true)"
    valkey_health="$(compose_container_health "$valkey_id" 2>/dev/null || true)"
    rmq_health="$(compose_container_health "$rmq_id" 2>/dev/null || true)"
    if [[ "$db_health" == "healthy" && "$valkey_health" == "healthy" && "$rmq_health" == "healthy" ]]; then
      echo "db, valkey, and rabbitmq are healthy."
      break
    fi
  fi
  sleep 2
done

if [[ "$db_health" != "healthy" || "$valkey_health" != "healthy" || "$rmq_health" != "healthy" ]]; then
  echo "Timed out waiting for service health." >&2
  compose_test ps
  exit 1
fi

echo "Running migrations..."
compose_test run --rm web python3 hpcperfstats/site/manage.py migrate --noinput

echo "Running pipeline ingest pytest (phase 1)..."
compose_web_repo_bind_mount_args
compose_test run --rm \
  -e HPCPERFSTATS_PIPELINE_E2E=1 \
  -e HPCPERFSTATS_COMPOSE_NETWORK=1 \
  "${compose_web_repo_bind_mount_args[@]}" \
  --entrypoint bash \
  web -lc 'cd /home/hpcperfstats && if ! python3 -m pip install -q -e ".[test]"; then echo "python3 -m pip install -e failed; using PYTHONPATH fallback for pipeline e2e."; export PYTHONPATH=/home/hpcperfstats; source tests/pip_compose_test_extras_fallback.sh; pip_compose_test_extras_fallback; python3 -m pip install -q pika; fi; python3 -m pytest -q tests/pipeline_e2e/test_full_ingest_pipeline.py'

if [[ "$WITH_BROWSER" -eq 1 ]]; then
  echo "Seeding live DB records for browser/API phase..."
  compose_test run --rm \
    --entrypoint bash \
    web -lc "python3 hpcperfstats/site/manage.py shell -c \"from datetime import timedelta; from django.utils import timezone; from hpcperfstats.site.lib.machine.job_list_performance import refresh_job_performance_rank; from hpcperfstats.site.lib.machine.models import ApiKey, job_data; pipeline_key = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'; pipeline_jid = 'pipeline_e2e_j01'; pipeline_user = 'pipeline_e2e_user'; pipeline_host = 'node001'; key_hash = ApiKey.hash_raw_key(pipeline_key); ApiKey.objects.update_or_create(key=key_hash, defaults={'key_prefix': pipeline_key[:12], 'username': pipeline_user, 'is_staff': True, 'is_active': True}); now = timezone.now(); start = now - timedelta(hours=4); end = now - timedelta(hours=2); job_data.objects.update_or_create(jid=pipeline_jid, defaults={'submit_time': start, 'start_time': start, 'end_time': end, 'runtime': 7200.0, 'node_hrs': 16.0, 'nhosts': 1, 'ncores': 4, 'username': pipeline_user, 'account': 'pipeline', 'queue': 'debug', 'state': 'COMPLETED', 'host_list': [pipeline_host], 'metrics_distinct_time_count': 1}); refresh_job_performance_rank([pipeline_jid]); print('Seeded API key and job_data for browser phase.')\""

  echo "Starting web and proxy for browser phase..."
  compose_test up -d web proxy

  echo "Waiting for web to accept connections..."
  web_up=0
  for _ in $(seq 1 60); do
    if compose_test exec -T web python3 -c 'import urllib.error
import urllib.request
try:
  urllib.request.urlopen("http://127.0.0.1:8000/", timeout=3).read(8)
except urllib.error.HTTPError as exc:
  if exc.code >= 500:
    raise' >/dev/null 2>&1; then
      web_up=1
      echo "web is up."
      break
    fi
    sleep 2
  done
  if [[ "$web_up" -ne 1 ]]; then
    echo "Timed out waiting for web inside container." >&2
    compose_test logs --tail=80 web >&2 || true
    exit 1
  fi

  echo "Waiting for proxy health..."
  proxy_health=""
  for _ in $(seq 1 60); do
    proxy_id="$(compose_service_container_id proxy)"
    if [[ -n "$proxy_id" ]]; then
      proxy_health="$(compose_container_health "$proxy_id" 2>/dev/null || true)"
      if [[ "$proxy_health" == "healthy" ]]; then
        echo "proxy is healthy."
        break
      fi
    fi
    sleep 2
  done
  if [[ "$proxy_health" != "healthy" ]]; then
    echo "Timed out waiting for proxy health." >&2
    compose_test logs --tail=80 proxy >&2 || true
    exit 1
  fi

  mkdir -p "$PLAYWRIGHT_BROWSERS_PATH"
  PLAYWRIGHT_SETUP=""
  if [[ "$SKIP_PLAYWRIGHT_INSTALL" -eq 0 ]]; then
    PLAYWRIGHT_SETUP="python3 -m playwright install --with-deps chromium && "
  fi

  echo "Running browser + endpoint matrix pytest (phase 2)..."
  compose_web_repo_bind_mount_args
  compose_test run --rm \
    -e HPCPERFSTATS_PIPELINE_E2E=1 \
    -e HPCPERFSTATS_COMPOSE_NETWORK=1 \
    -e HPCPERFSTATS_PIPELINE_E2E_BASE_URL=https://servername.domain.edu \
    -e "PLAYWRIGHT_BROWSERS_PATH=${PLAYWRIGHT_BROWSERS_PATH}" \
    -v "${PLAYWRIGHT_BROWSERS_PATH}:${PLAYWRIGHT_BROWSERS_PATH}:rw" \
    "${compose_web_repo_bind_mount_args[@]}" \
    --entrypoint bash \
    web -lc "cd /home/hpcperfstats && if ! python3 -m pip install -q -e '.[test]'; then echo 'python3 -m pip install -e failed; using PYTHONPATH fallback for pipeline browser phase.'; export PYTHONPATH=/home/hpcperfstats; source tests/pip_compose_test_extras_fallback.sh; pip_compose_test_extras_fallback; python3 -m pip install -q 'playwright>=1.60.0'; fi; ${PLAYWRIGHT_SETUP}python3 -m pytest -q tests/pipeline_e2e/test_job_detail_browser.py tests/pipeline_e2e/test_all_endpoints_browser.py tests/pipeline_e2e/test_spa_navigation_overlays_browser.py tests/pipeline_e2e/test_a11y_axe_browser.py"

  # The site smoke self-test drives podman (the real wrapper, the
  # site_smoke image and compose profile), so it runs from the host
  # against the stack above, not inside a container.
  echo "Running the deployed-site smoke self-test from the host (phase 2)..."
  HPCPERFSTATS_PIPELINE_E2E=1 "$HOST_PYTHON" -m pytest -q -p no:cacheprovider \
    tests/pipeline_e2e/test_site_smoke_selftest.py
fi

if [[ "$WITH_SYNC_SMOKE" -eq 1 ]]; then
  # tests/run_sync_timedb_smoke.sh and tests/run_deploy_smoke.sh drive
  # podman (test_sync_smoke_selftest.py runs both), so they run from the
  # host with the hidden --project flag (rootless: no systemd timers, T1
  # and T2 are recorded skipped) against the pipeline on the archive and
  # DB phase 1 seeded.
  echo "Starting the pipeline for the sync smoke self-test (phase 3)..."
  compose_test up -d pipeline
  echo "Waiting for the first sync_timedb census line..."
  census=0
  for _ in $(seq 1 $((SYNC_SMOKE_CENSUS_WAIT_SEC / 5))); do
    pipeline_id="$(compose_service_container_id pipeline 2>/dev/null || true)"
    if [[ -n "$pipeline_id" ]] &&
      "${PODMAN[@]}" logs "$pipeline_id" 2>&1 |
      grep -q 'queue_orchestrator census'; then
      census=1
      break
    fi
    sleep 5
  done
  if [[ "$census" -ne 1 ]]; then
    echo "No sync_timedb census line within ${SYNC_SMOKE_CENSUS_WAIT_SEC}s." >&2
    compose_test logs --tail=80 pipeline >&2 || true
    exit 1
  fi
  mkdir -p test_runs
  sync_smoke_log="test_runs/sync_smoke_selftest_$(date -u +%Y%m%d-%H%M%S).log"
  echo "Running the sync/deploy smoke self-test from the host (phase 3); log ${sync_smoke_log}"
  if ! HPCPERFSTATS_PIPELINE_E2E=1 "$HOST_PYTHON" -m pytest -q \
    -p no:cacheprovider tests/pipeline_e2e/test_sync_smoke_selftest.py \
    2>&1 | tee "$sync_smoke_log"; then
    echo "SYNC-SMOKE-SELFTEST-FAILED (log ${sync_smoke_log})" | tee -a "$sync_smoke_log" >&2
    exit 1
  fi
  echo "SYNC-SMOKE-SELFTEST-OK" | tee -a "$sync_smoke_log"
fi

phases="phase 1"
[[ "$WITH_BROWSER" -eq 0 ]] || phases+=" + phase 2"
[[ "$WITH_SYNC_SMOKE" -eq 0 ]] || phases+=" + phase 3"
echo "Pipeline E2E workflow completed (${phases})."
