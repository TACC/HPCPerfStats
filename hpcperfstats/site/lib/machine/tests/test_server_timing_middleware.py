"""Server-Timing header on /api/ responses: app, db (when measured), cache."""

import re

import pytest
from django.conf import settings
from django.db import connections
from django.http import HttpResponse
from django.test import RequestFactory

from hpcperfstats.site.hpcperfstats_site.middleware import (
  ServerTimingMiddleware,
)

pytestmark = pytest.mark.machine_unit_mock

_DUR = r"\d+(\.\d)?"


def _run_fake_queries(n):
  """Drive every installed execute wrapper like a real cursor would."""
  for _ in range(n):
    for conn in connections.all():
      wrappers = list(conn.execute_wrappers)

      def execute(sql, params, many, context):
        return None

      for wrapper in reversed(wrappers):
        execute = (lambda w, nxt: lambda s, p, m, c: w(nxt, s, p, m, c))(
          wrapper, execute
        )
      execute("SELECT 1", (), False, {})


def _call(path, view):
  return ServerTimingMiddleware(view)(RequestFactory().get(path))


def test_api_response_has_app_duration_and_no_db_when_no_queries():
  response = _call("/api/home/", lambda request: HttpResponse("ok"))
  assert re.fullmatch(rf"app;dur={_DUR}", response["Server-Timing"])


def test_api_response_reports_db_time_when_queries_ran():
  def view(request):
    _run_fake_queries(3)
    return HttpResponse("ok")

  value = _call("/api/home/", view)["Server-Timing"]
  assert re.fullmatch(rf"app;dur={_DUR}, db;dur={_DUR}", value), value


def test_execute_wrappers_removed_after_response():
  _call("/api/home/", lambda request: HttpResponse("ok"))
  assert all(not conn.execute_wrappers for conn in connections.all())


@pytest.mark.parametrize("state", ["hit", "miss"])
def test_cache_state_from_request_attribute(state):
  def view(request):
    request._hpc_cache = state
    return HttpResponse("ok")

  value = _call("/api/jobs/", view)["Server-Timing"]
  assert re.fullmatch(rf"app;dur={_DUR}, cache;desc={state}", value), value


def test_unknown_cache_state_is_not_reflected():
  def view(request):
    request._hpc_cache = "evil\r\nX: 1"
    return HttpResponse("ok")

  value = _call("/api/jobs/", view)["Server-Timing"]
  assert "cache" not in value


def test_existing_header_is_replaced_so_cached_value_cannot_leak():
  def view(request):
    response = HttpResponse("ok")
    response["Server-Timing"] = "cache;desc=miss"
    request._hpc_cache = "hit"
    return response

  value = _call("/api/jobs/", view)["Server-Timing"]
  assert value.endswith("cache;desc=hit")
  assert "miss" not in value


@pytest.mark.parametrize("path", ["/", "/login/", "/csp-report/", "/apix/"])
def test_non_api_paths_get_no_header(path):
  response = _call(path, lambda request: HttpResponse("ok"))
  assert "Server-Timing" not in response


def test_middleware_wired_right_after_request_id():
  assert settings.MIDDLEWARE[1] == (
    "hpcperfstats.site.hpcperfstats_site.middleware.ServerTimingMiddleware"
  )
