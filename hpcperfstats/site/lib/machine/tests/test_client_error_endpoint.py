"""``POST /api/client-error/``: authenticated, CSRF-checked, throttled,
4 KiB body cap, one sanitized log line, nothing stored."""

from __future__ import annotations

import json
import logging
from unittest.mock import patch

import pytest
from django.test import override_settings
from rest_framework.test import APIRequestFactory

from hpcperfstats.site.lib.machine import client_error

from .csrf_test_utils import csrf_headers

# databases=[]: any DB write (or read) raises, so "stores nothing" holds.
pytestmark = pytest.mark.django_db(databases=[])

_CACHES = {
  "default": {
    "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
    "LOCATION": "client-error-tests",
  }
}
_VALID = {
  "message": "TypeError: x is undefined",
  "digest": "1234567890",
  "path": "/machine/jobs/",
  "request_id": "abc123",
}


@pytest.fixture(autouse=True)
def _locmem_cache():
  from django.core.cache import cache

  with override_settings(CACHES=_CACHES):
    cache.clear()
    yield
    cache.clear()


def _post(body, *, csrf=True, session=None, content_type="application/json"):
  data = body if isinstance(body, bytes) else json.dumps(body).encode()
  request = APIRequestFactory().post(
    "/api/client-error/",
    data=data,
    content_type=content_type,
    **(csrf_headers() if csrf else {}),
  )
  request.session = (
    {"username": "alice", "is_staff": False, "access_token": "t"}
    if session is None
    else session
  )
  return client_error.client_error_report(request)


def _authed():
  return patch.object(client_error, "_require_auth", return_value=None)


def test_requires_authentication():
  response = _post(_VALID, session={})
  assert response.status_code == 401


def test_requires_csrf_header_for_session_post():
  with _authed():
    response = _post(_VALID, csrf=False)
  assert response.status_code == 403
  assert "CSRF" in response.data["detail"]


def test_valid_report_logs_one_line_and_returns_204(caplog):
  caplog.set_level(logging.WARNING, logger=client_error.logger.name)
  with _authed():
    response = _post(_VALID)
  assert response.status_code == 204
  assert not response.data
  lines = [r.getMessage() for r in caplog.records]
  assert len(lines) == 1
  assert "user='alice'" in lines[0]
  assert "path='/machine/jobs/'" in lines[0]
  assert "request_id='abc123'" in lines[0]
  assert "message='TypeError: x is undefined'" in lines[0]


def test_nullable_fields_accept_null():
  with _authed():
    response = _post({**_VALID, "digest": None, "request_id": None})
  assert response.status_code == 204


def test_oversized_body_is_413_before_parsing():
  big = {**_VALID, "message": "x" * (client_error.CLIENT_ERROR_MAX_BYTES)}
  with (
    _authed(),
    patch.object(client_error.json, "loads") as loads,
  ):
    response = _post(big)
  assert response.status_code == 413
  loads.assert_not_called()


def test_oversized_body_rejected_before_auth():
  big = {**_VALID, "message": "x" * (client_error.CLIENT_ERROR_MAX_BYTES)}
  with patch.object(client_error, "_require_auth") as auth:
    response = _post(big)
  assert response.status_code == 413
  auth.assert_not_called()


@pytest.mark.parametrize(
  "body",
  [
    b"not json",
    b"[1, 2]",
    b"",
    json.dumps({**_VALID, "message": 5}).encode(),
    json.dumps({**_VALID, "path": None}).encode(),
    json.dumps({**_VALID, "digest": ["x"]}).encode(),
    json.dumps({k: v for k, v in _VALID.items() if k != "message"}).encode(),
  ],
)
def test_invalid_body_is_400_without_reflection(body):
  with _authed():
    response = _post(body)
  assert response.status_code == 400
  assert response.data == {"detail": "Invalid client error report"}


def test_log_line_is_sanitized_and_truncated(caplog):
  caplog.set_level(logging.WARNING, logger=client_error.logger.name)
  hostile = {
    "message": "line1\nFAKE LOG\x1b[31m" + "m" * 1000,
    "digest": "d" * 500,
    "path": "/machine/\r\nx",
    "request_id": "r" * 500,
  }
  with _authed():
    response = _post(hostile)
  assert response.status_code == 204
  (line,) = [r.getMessage() for r in caplog.records]
  assert "\n" not in line and "\r" not in line and "\x1b" not in line
  assert "m" * (client_error._FIELD_LIMITS["message"] + 1) not in line
  assert "d" * (client_error._FIELD_LIMITS["digest"] + 1) not in line
  assert "r" * (client_error._FIELD_LIMITS["request_id"] + 1) not in line


def test_throttle_rate_is_set_in_code_and_returns_429():
  with (
    _authed(),
    patch.object(client_error, "CLIENT_ERROR_THROTTLE_RATE", "2/min"),
  ):
    statuses = [_post(_VALID).status_code for _ in range(3)]
  assert statuses == [204, 204, 429]


def test_throttle_identity_falls_back_to_key_then_ip():
  from rest_framework.request import Request

  throttle = client_error.ClientErrorThrottle()
  assert throttle.get_rate() == client_error.CLIENT_ERROR_THROTTLE_RATE
  factory = APIRequestFactory()
  user_req = factory.post("/api/client-error/")
  user_req.session = {"username": "alice"}
  key_req = factory.post("/api/client-error/", HTTP_X_API_KEY="k" * 64)
  key_req.session = {}
  ip_req = factory.post("/api/client-error/", REMOTE_ADDR="203.0.113.9")
  ip_req.session = {}
  user_key = throttle.get_cache_key(Request(user_req), None)
  key_key = throttle.get_cache_key(Request(key_req), None)
  ip_key = throttle.get_cache_key(Request(ip_req), None)
  assert user_key.endswith("user:alice")
  assert "api-key:" in key_key and "k" * 64 not in key_key
  assert ip_key.endswith("ip:203.0.113.9")


def test_request_serializer_matches_view_contract():
  from hpcperfstats.site.lib.machine.openapi_serializers import (
    ClientErrorReportSerializer,
  )

  assert ClientErrorReportSerializer(data=_VALID).is_valid()
  assert ClientErrorReportSerializer(
    data={**_VALID, "digest": None, "request_id": None}
  ).is_valid()
