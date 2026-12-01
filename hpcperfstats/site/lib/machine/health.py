"""
Liveness and readiness endpoints for the web service.

``/healthz`` is the shallow liveness probe for the compose ``web``
healthcheck: plain ``ok``, no auth, no database, no session. nginx has no
location for it, so through the proxy it is answered by the catch-all 404;
only in-container and compose-network clients reach it.

``/api/health/ready/`` is staff-only and checks each dependency (database,
Valkey, RabbitMQ AMQP port, the XALT database when configured, unapplied
migrations, SPA shells on the static tree nginx serves). Checks run in
parallel on a small thread pool, each bounded by
``HEALTH_CHECK_TIMEOUT_SECONDS``; the response is 200 when every check passes
and 503 otherwise. Failure details never carry exception messages (only the
class name); the full exception is logged server-side.

Attributes:
  CheckFn: Readiness check signature, returning ``(ok, detail)``.
  HEALTH_CHECK_TIMEOUT_SECONDS: Wall-clock budget per readiness check, also
    the AMQP socket connect timeout.
  RABBITMQ_AMQP_PORT: AMQP port probed on the INI ``rmq_server`` host.
  _READY_POOL_WORKERS: Thread pool size for readiness checks; a hung check
    holds one worker until its client gives up.
  _ready_pool: Shared readiness thread pool (threads start lazily).
  logger: Module logger for failed readiness checks.
"""

from __future__ import annotations

import logging
import os
import socket
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db import connections
from django.db.migrations.executor import MigrationExecutor
from django.http import HttpRequest, HttpResponse
from django.views.decorators.http import require_safe
from rest_framework import status
from rest_framework.decorators import api_view, throttle_classes
from rest_framework.response import Response

import hpcperfstats.dbload.lib.conf_parser as cfg
from hpcperfstats.site.lib.staticfiles_ram_publish import (
  REQUIRED_STATIC_RELPATHS,
)

from .api import _require_staff
from .cache_utils import get_valkey_client
from .openapi_schema import HEALTH_READY_SCHEMA
from .throttles import ExpensiveReadThrottle

logger = logging.getLogger(__name__)

HEALTH_CHECK_TIMEOUT_SECONDS = 3.0
RABBITMQ_AMQP_PORT = 5672
_READY_POOL_WORKERS = 8
_ready_pool = ThreadPoolExecutor(
  max_workers=_READY_POOL_WORKERS, thread_name_prefix="health-ready"
)

CheckFn = Callable[[], tuple[bool, str]]


@require_safe
def healthz(request: HttpRequest) -> HttpResponse:
  """
  Answer the shallow liveness probe with ``ok``.

  Touches neither the database nor the session, so it stays 200 while
  Gunicorn serves requests even when a dependency is down (readiness is
  ``health_ready``). GET and HEAD only; other methods get 405.

  Args:
    request (HttpRequest): Incoming probe request (unused beyond routing).

  Returns:
    HttpResponse: 200 ``text/plain`` body ``ok`` with ``no-store``.

  Examples:
    >>> from django.test import RequestFactory
    >>> healthz(RequestFactory().get("/healthz")).content
    b'ok'
  """
  response = HttpResponse("ok", content_type="text/plain; charset=utf-8")
  response["Cache-Control"] = "no-store"
  return response


def check_database(alias: str) -> tuple[bool, str]:
  """
  Run ``SELECT 1`` on a database alias and close the thread's connection.

  Called on a readiness worker thread, where Django opens a thread-local
  connection; closing it keeps idle Postgres slots from accumulating.

  Args:
    alias (str): ``DATABASES`` alias such as ``default`` or ``xalt``.

  Returns:
    tuple[bool, str]: ``(True, "SELECT 1 ok")`` on success.

  Examples:
    >>> check_database("default")  # doctest: +SKIP
    (True, 'SELECT 1 ok')
  """
  conn = connections[alias]
  try:
    with conn.cursor() as cursor:
      cursor.execute("SELECT 1")
      cursor.fetchone()
  finally:
    conn.close()
  return True, "SELECT 1 ok"


def check_valkey() -> tuple[bool, str]:
  """
  Ping the Valkey server behind the Django cache.

  Returns:
    tuple[bool, str]: ``(True, "ping ok")``, or ``(False, ...)`` when the
      cache backend has no Valkey client or the ping returns false.

  Examples:
    >>> check_valkey()  # doctest: +SKIP
    (True, 'ping ok')
  """
  client = get_valkey_client()
  if client is None:
    return False, "no Valkey client"
  if not client.ping():
    return False, "ping returned false"
  return True, "ping ok"


def check_rabbitmq() -> tuple[bool, str]:
  """
  Open and close a TCP connection to the RabbitMQ AMQP port.

  A TCP connect needs no credentials and proves the broker accepts
  connections; queue health stays on the Admin Monitor RabbitMQ section.

  Returns:
    tuple[bool, str]: ``(True, "AMQP port open")`` when the connect succeeds.

  Examples:
    >>> check_rabbitmq()  # doctest: +SKIP
    (True, 'AMQP port open')
  """
  sock = socket.create_connection(
    (cfg.get_rmq_server(), RABBITMQ_AMQP_PORT),
    timeout=HEALTH_CHECK_TIMEOUT_SECONDS,
  )
  sock.close()
  return True, "AMQP port open"


def check_migrations() -> tuple[bool, str]:
  """
  Report unapplied migrations of every installed app.

  Returns:
    tuple[bool, str]: ``(True, "no unapplied migrations")``, or ``(False,
      "<n> unapplied migrations")``.

  Examples:
    >>> check_migrations()  # doctest: +SKIP
    (True, 'no unapplied migrations')
  """
  conn = connections["default"]
  try:
    executor = MigrationExecutor(conn)
    plan = executor.migration_plan(executor.loader.graph.leaf_nodes())
  finally:
    conn.close()
  if plan:
    return False, f"{len(plan)} unapplied migrations"
  return True, "no unapplied migrations"


def check_spa_shell() -> tuple[bool, str]:
  """
  Check that the SPA shells exist on the static tree nginx serves.

  Reads ``STATICFILES_RAM_ROOT`` (the published tmpfs in compose), falling
  back to ``STATIC_ROOT`` when that is unset. Missing shells are named by
  their relative path only.

  Returns:
    tuple[bool, str]: ``(True, "SPA shells present")`` or ``(False,
      "missing: ...")``.

  Examples:
    >>> check_spa_shell()  # doctest: +SKIP
    (True, 'SPA shells present')
  """
  root = Path(
    os.environ.get("STATICFILES_RAM_ROOT") or str(settings.STATIC_ROOT)
  )
  missing = [
    rel for rel in REQUIRED_STATIC_RELPATHS if not (root / rel).is_file()
  ]
  if missing:
    return False, "missing: " + ", ".join(missing)
  return True, "SPA shells present"


def ready_checks() -> tuple[tuple[str, CheckFn], ...]:
  """
  Return the readiness checks for this site, in response order.

  The XALT database check is included only when ``xalt_user`` is set in the
  INI (the same switch the Admin Monitor XALT section uses).

  Returns:
    tuple[tuple[str, CheckFn], ...]: ``(name, check)`` pairs.

  Examples:
    >>> [name for name, _fn in ready_checks()][:2]  # doctest: +SKIP
    ['db', 'valkey']
  """
  checks: list[tuple[str, CheckFn]] = [
    ("db", lambda: check_database("default")),
    ("valkey", check_valkey),
    ("rabbitmq", check_rabbitmq),
  ]
  if cfg.get_xalt_user() != "":
    checks.append(("xalt", lambda: check_database("xalt")))
  checks += [("migrations", check_migrations), ("spa_shell", check_spa_shell)]
  return tuple(checks)


def _guarded(name: str, fn: CheckFn) -> tuple[bool, str]:
  """
  Run one check, turning an exception into a failed result.

  Args:
    name (str): Check name, used in the server log line.
    fn (CheckFn): Check returning ``(ok, detail)``.

  Returns:
    tuple[bool, str]: The check result, or ``(False, <exception class>)``.

  Examples:
    >>> _guarded("x", lambda: (True, "fine"))
    (True, 'fine')
  """
  try:
    return fn()
  except Exception as exc:
    logger.warning("health ready check %s failed: %s", name, exc, exc_info=True)
    return False, type(exc).__name__


def run_checks(
  checks: Sequence[tuple[str, CheckFn]], *, timeout_s: float
) -> list[dict[str, Any]]:
  """
  Run checks in parallel and collect results within one deadline.

  A check still running at the deadline is reported as timed out; its
  thread keeps running until its own client times out.

  Args:
    checks (Sequence[tuple[str, CheckFn]]): ``(name, check)`` pairs.
    timeout_s (float): Seconds to wait for all checks together.

  Returns:
    list[dict[str, Any]]: ``{"name", "ok", "detail"}`` per check, in input
      order.

  Examples:
    >>> run_checks((("db", lambda: (True, "fine")),), timeout_s=1.0)
    [{'name': 'db', 'ok': True, 'detail': 'fine'}]
  """
  futures = [_ready_pool.submit(_guarded, name, fn) for name, fn in checks]
  wait(futures, timeout=timeout_s)
  results = []
  for (name, _fn), future in zip(checks, futures, strict=True):
    if future.done():
      ok, detail = future.result()
    else:
      ok, detail = False, f"timed out after {timeout_s}s"
    results.append({"name": name, "ok": bool(ok), "detail": str(detail)})
  return results


@HEALTH_READY_SCHEMA
@api_view(["GET"])
@throttle_classes([ExpensiveReadThrottle])
def health_ready(request: Any) -> Any:
  """
  Staff-only readiness: per-dependency checks, 200 when all pass else 503.

  Args:
    request (Any): DRF request from an authenticated staff session or key.

  Returns:
    Any: ``Response`` ``{"ok": bool, "checks": [...]}`` (200 or 503), or the
      401/403 error from ``_require_staff``.

  Examples:
    >>> health_ready(None)  # doctest: +SKIP
  """
  err = _require_staff(request)
  if err is not None:
    return err
  checks = run_checks(ready_checks(), timeout_s=HEALTH_CHECK_TIMEOUT_SECONDS)
  ok = all(check["ok"] for check in checks)
  return Response(
    {"ok": ok, "checks": checks},
    status=status.HTTP_200_OK if ok else status.HTTP_503_SERVICE_UNAVAILABLE,
  )
