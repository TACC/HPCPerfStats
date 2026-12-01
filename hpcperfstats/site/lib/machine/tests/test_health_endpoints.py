"""``/healthz`` (shallow, internal only) and staff ``/api/health/ready/``."""

from __future__ import annotations

import threading
from unittest.mock import MagicMock, patch

import pytest
from django.test import Client, RequestFactory

from hpcperfstats.site.lib.machine import health

pytestmark = pytest.mark.django_db(databases=[])


def test_healthz_is_plain_ok_without_db_or_session():
  # databases=[] makes any DB access raise, proving the probe is shallow.
  response = Client().get("/healthz", HTTP_HOST="127.0.0.1:8000")
  assert response.status_code == 200
  assert response.content == b"ok"
  assert response["Content-Type"].startswith("text/plain")
  assert "Set-Cookie" not in response
  assert response["Cache-Control"] == "no-store"


def test_healthz_rejects_post():
  response = Client().post("/healthz", HTTP_HOST="127.0.0.1:8000")
  assert response.status_code == 405


def test_compose_healthcheck_host_is_allowed_by_settings():
  # The web healthcheck curls http://127.0.0.1:8000/healthz inside the
  # container; settings always append the loopback hosts.
  from django.conf import settings

  assert "127.0.0.1" in settings.ALLOWED_HOSTS or "*" in settings.ALLOWED_HOSTS


def _ready(session):
  request = RequestFactory().get("/api/health/ready/")
  request.session = session
  return health.health_ready(request)


def test_ready_requires_auth():
  response = _ready({})
  assert response.status_code == 401


def test_ready_requires_staff():
  with patch.object(health, "_require_staff") as staff:
    staff.return_value = health.Response({"error": "no"}, status=403)
    response = _ready({"username": "u", "is_staff": False})
  assert response.status_code == 403


def _ok(detail="fine"):
  return lambda: (True, detail)


def test_ready_all_ok_is_200():
  checks = (("db", _ok()), ("valkey", _ok()))
  with (
    patch.object(health, "_require_staff", return_value=None),
    patch.object(health, "ready_checks", return_value=checks),
  ):
    response = _ready({"is_staff": True})
  assert response.status_code == 200
  assert response.data == {
    "ok": True,
    "checks": [
      {"name": "db", "ok": True, "detail": "fine"},
      {"name": "valkey", "ok": True, "detail": "fine"},
    ],
  }


def test_ready_failing_dependency_is_503():
  checks = (("db", _ok()), ("rabbitmq", lambda: (False, "refused")))
  with (
    patch.object(health, "_require_staff", return_value=None),
    patch.object(health, "ready_checks", return_value=checks),
  ):
    response = _ready({"is_staff": True})
  assert response.status_code == 503
  assert response.data["ok"] is False
  assert response.data["checks"][1] == {
    "name": "rabbitmq",
    "ok": False,
    "detail": "refused",
  }


def test_raising_check_reports_class_name_not_message():
  def boom():
    raise RuntimeError("password=hunter2")

  results = health.run_checks((("db", boom),), timeout_s=2.0)
  assert results == [{"name": "db", "ok": False, "detail": "RuntimeError"}]


def test_hung_check_is_bounded_by_timeout():
  release = threading.Event()

  def hang():
    release.wait(5)
    return True, "late"

  try:
    results = health.run_checks(
      (("valkey", hang), ("db", _ok())), timeout_s=0.2
    )
  finally:
    release.set()
  assert results[0]["ok"] is False
  assert "timed out" in results[0]["detail"]
  assert results[1] == {"name": "db", "ok": True, "detail": "fine"}


def test_ready_checks_skip_xalt_when_not_configured():
  with patch.object(health.cfg, "get_xalt_user", return_value=""):
    names = [name for name, _fn in health.ready_checks()]
  assert names == ["db", "valkey", "rabbitmq", "migrations", "spa_shell"]
  with patch.object(health.cfg, "get_xalt_user", return_value="xalt"):
    names = [name for name, _fn in health.ready_checks()]
  assert "xalt" in names


def test_spa_shell_check(tmp_path, monkeypatch):
  monkeypatch.setenv("STATICFILES_RAM_ROOT", str(tmp_path))
  ok, detail = health.check_spa_shell()
  assert ok is False
  assert "frontend/machine/index.html" in detail
  assert str(tmp_path) not in detail
  for rel in ("frontend/machine/index.html", "frontend/pub/index.html"):
    (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / rel).write_text("<html></html>")
  assert health.check_spa_shell() == (True, "SPA shells present")


def test_valkey_check_without_client():
  with patch.object(health, "get_valkey_client", return_value=None):
    assert health.check_valkey() == (False, "no Valkey client")
  client = MagicMock()
  client.ping.return_value = True
  with patch.object(health, "get_valkey_client", return_value=client):
    assert health.check_valkey() == (True, "ping ok")


def test_rabbitmq_check_opens_and_closes_amqp_socket():
  sock = MagicMock()
  with (
    patch.object(health.cfg, "get_rmq_server", return_value="rabbitmq"),
    patch.object(
      health.socket, "create_connection", return_value=sock
    ) as connect,
  ):
    assert health.check_rabbitmq() == (True, "AMQP port open")
  connect.assert_called_once_with(
    ("rabbitmq", health.RABBITMQ_AMQP_PORT),
    timeout=health.HEALTH_CHECK_TIMEOUT_SECONDS,
  )
  sock.close.assert_called_once_with()


def test_migrations_check_counts_unapplied():
  executor = MagicMock()
  executor.migration_plan.return_value = [("m1", False), ("m2", False)]
  with (
    patch.object(health, "MigrationExecutor", return_value=executor),
    patch.object(health, "connections", MagicMock()),
  ):
    assert health.check_migrations() == (False, "2 unapplied migrations")
  executor.migration_plan.return_value = []
  with (
    patch.object(health, "MigrationExecutor", return_value=executor),
    patch.object(health, "connections", MagicMock()),
  ):
    assert health.check_migrations() == (True, "no unapplied migrations")


def test_db_check_runs_select_and_closes_thread_connection():
  conn = MagicMock()
  cursor = conn.cursor.return_value.__enter__.return_value
  cursor.fetchone.return_value = (1,)
  with patch.object(health, "connections", {"default": conn}):
    assert health.check_database("default") == (True, "SELECT 1 ok")
  cursor.execute.assert_called_once_with("SELECT 1")
  conn.close.assert_called_once_with()


def test_ready_wire_matches_openapi_serializer():
  from hpcperfstats.site.lib.machine.openapi_serializers import (
    HealthReadySerializer,
  )

  wire = {
    "ok": False,
    "checks": [
      {"name": "db", "ok": True, "detail": "SELECT 1 ok"},
      {"name": "valkey", "ok": False, "detail": "timed out after 3.0s"},
    ],
  }
  serializer = HealthReadySerializer(data=wire)
  assert serializer.is_valid(), serializer.errors
