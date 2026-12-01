"""Request id from nginx reaches Django log records, and only when well formed."""

import logging

import pytest
from django.conf import settings
from django.http import HttpResponse
from django.test import RequestFactory

from hpcperfstats.site.hpcperfstats_site.request_id_logging import (
  NO_REQUEST_ID,
  REQUEST_ID_MAX_LEN,
  RequestIdLogFilter,
  RequestIdMiddleware,
  sanitize_request_id,
)

pytestmark = pytest.mark.machine_unit_mock

_NGINX_ID = "3f2a9c0d4b6e8f1a2c3d4e5f60718293"


def _current_id():
  """request_id the filter stamps on a fresh record right now."""
  record = logging.LogRecord("t", logging.INFO, __file__, 1, "m", None, None)
  assert RequestIdLogFilter().filter(record) is True
  return record.request_id


@pytest.mark.parametrize(
  "raw, expected",
  [
    (_NGINX_ID, _NGINX_ID),
    ("abc-DEF-123", "abc-DEF-123"),
    ("a" * REQUEST_ID_MAX_LEN, "a" * REQUEST_ID_MAX_LEN),
    ("a" * (REQUEST_ID_MAX_LEN + 1), None),
    ("", None),
    (None, None),
    ("abc def", None),
    ("abc\nFAKE LOG LINE", None),
    ("abc\n", None),
    ("abc_def", None),
    ("<script>", None),
    ("abcé", None),
  ],
)
def test_sanitize_request_id_accepts_only_bounded_token(raw, expected):
  assert sanitize_request_id(raw) == expected


def test_filter_without_request_uses_placeholder():
  assert _current_id() == NO_REQUEST_ID


def test_middleware_exposes_id_to_log_records_during_the_request():
  seen = []

  def view(request):
    seen.append(_current_id())
    return HttpResponse("ok")

  request = RequestFactory().get("/api/x/", HTTP_X_REQUEST_ID=_NGINX_ID)
  response = RequestIdMiddleware(view)(request)

  assert response.status_code == 200
  assert seen == [_NGINX_ID]
  assert _current_id() == NO_REQUEST_ID


def test_middleware_drops_invalid_id_from_meta_and_logs():
  seen = []

  def view(request):
    seen.append((_current_id(), request.META.get("HTTP_X_REQUEST_ID")))
    return HttpResponse("ok")

  request = RequestFactory().get("/", HTTP_X_REQUEST_ID="x\r\nInjected: 1")
  RequestIdMiddleware(view)(request)

  assert seen == [(NO_REQUEST_ID, None)]


def test_middleware_resets_id_when_view_raises():
  def view(request):
    raise RuntimeError("boom")

  request = RequestFactory().get("/", HTTP_X_REQUEST_ID=_NGINX_ID)
  with pytest.raises(RuntimeError):
    RequestIdMiddleware(view)(request)
  assert _current_id() == NO_REQUEST_ID


def test_settings_wire_middleware_first_and_filter_on_console_handler():
  path = "hpcperfstats.site.hpcperfstats_site.request_id_logging"
  assert settings.MIDDLEWARE[0] == f"{path}.RequestIdMiddleware"
  logging_cfg = settings.LOGGING
  assert logging_cfg["filters"]["request_id"]["()"] == (
    f"{path}.RequestIdLogFilter"
  )
  assert "request_id" in logging_cfg["handlers"]["console"]["filters"]
  assert "%(request_id)s" in logging_cfg["formatters"]["default"]["format"]


def test_console_formatter_renders_request_id():
  fmt = settings.LOGGING["formatters"]["default"]["format"]

  def view(request):
    record = logging.LogRecord("t", logging.INFO, __file__, 1, "m", None, None)
    RequestIdLogFilter().filter(record)
    return HttpResponse(logging.Formatter(fmt).format(record))

  request = RequestFactory().get("/", HTTP_X_REQUEST_ID=_NGINX_ID)
  body = RequestIdMiddleware(view)(request).content.decode()
  assert f"req={_NGINX_ID}" in body
