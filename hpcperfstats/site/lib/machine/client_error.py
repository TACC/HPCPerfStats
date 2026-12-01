"""
SPA client error beacon: ``POST /api/client-error/``.

The route error boundaries post one report per error per page load. The
view checks the body size (``CLIENT_ERROR_MAX_BYTES``, 413 before anything
is parsed or authenticated), the CSRF header for session posts, and
authentication (``_require_auth``), then writes one sanitized log line and
returns 204. Nothing is stored. Every logged field is truncated, stripped of
non-printable characters and quoted, so a report cannot forge log lines.

Attributes:
  CLIENT_ERROR_MAX_BYTES: Largest accepted request body in bytes.
  CLIENT_ERROR_THROTTLE_RATE: Per-identity report rate (DRF rate string);
    defined in code so the beacon budget ships with the endpoint.
  _FIELD_LIMITS: Longest logged length per report field.
  _NULLABLE_FIELDS: Report fields that may be JSON null.
  _UNPRINTABLE_RE: Characters replaced with ``?`` before logging.
  logger: Module logger that receives one line per accepted report.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from rest_framework import status
from rest_framework.decorators import api_view, throttle_classes
from rest_framework.response import Response
from rest_framework.throttling import SimpleRateThrottle

from .api import _require_auth, _require_csrf_for_session_post
from .openapi_schema import CLIENT_ERROR_SCHEMA
from .throttles import _request_api_key_fingerprint

logger = logging.getLogger(__name__)

CLIENT_ERROR_MAX_BYTES = 4096
CLIENT_ERROR_THROTTLE_RATE = "30/min"
_FIELD_LIMITS = {"message": 300, "digest": 64, "path": 200, "request_id": 64}
_NULLABLE_FIELDS = frozenset({"digest", "request_id"})
_UNPRINTABLE_RE = re.compile(r"[^\x20-\x7e]")


class ClientErrorThrottle(SimpleRateThrottle):
  """
  Rate-limit client error reports per user, API key or client IP.

  ``SimpleRateThrottle`` keeps a sliding request history per cache key and
  reads its rate from ``DEFAULT_THROTTLE_RATES[scope]``; this subclass
  returns ``CLIENT_ERROR_THROTTLE_RATE`` from code instead and keys on the
  session username, else the hashed API key, else the client address (so
  unauthenticated floods are throttled before the 401).
  """

  scope = "client_error"

  def get_rate(self) -> str:
    """
    Return the code-defined report rate.

    Returns:
      str: ``CLIENT_ERROR_THROTTLE_RATE``.

    Examples:
      >>> ClientErrorThrottle().get_rate()
      '30/min'
    """
    return CLIENT_ERROR_THROTTLE_RATE

  def get_cache_key(self, request: Any, view: Any) -> str | None:
    """
    Return the throttle cache key for this reporter.

    Args:
      request (Any): DRF request (session may be a dict in tests).
      view (Any): View being throttled (unused; DRF hook signature).

    Returns:
      str | None: ``throttle_client_error_<ident>``, or None when no
        identity can be derived.

    Examples:
      >>> from django.test import RequestFactory
      >>> from rest_framework.request import Request
      >>> req = RequestFactory().post("/", REMOTE_ADDR="203.0.113.7")
      >>> req.session = {}
      >>> ClientErrorThrottle().get_cache_key(Request(req), None)
      'throttle_client_error_ip:203.0.113.7'
    """
    session = getattr(request, "session", None) or {}
    username = str(session.get("username") or "").strip()
    if username:
      ident = f"user:{username}"
    elif key_hash := _request_api_key_fingerprint(request):
      ident = f"api-key:{key_hash}"
    elif client := self.get_ident(request):
      ident = f"ip:{client}"
    else:
      return None
    return self.cache_format % {"scope": self.scope, "ident": ident}


def _parse_report(body: bytes) -> dict[str, str | None] | None:
  """
  Parse and validate a report body.

  Args:
    body (bytes): Raw request body, already bounded by
      ``CLIENT_ERROR_MAX_BYTES``.

  Returns:
    dict[str, str | None] | None: ``message``, ``digest``, ``path`` and
      ``request_id``, or None when the body is not a JSON object of that
      shape (strings; ``digest`` and ``request_id`` may be null).

  Examples:
    >>> _parse_report(b'{"message": "m", "path": "/p", "digest": null}')
    {'message': 'm', 'digest': None, 'path': '/p', 'request_id': None}
    >>> _parse_report(b"[1]") is None
    True
  """
  try:
    raw = json.loads(body)
  except ValueError:
    return None
  if not isinstance(raw, dict):
    return None
  report: dict[str, str | None] = {}
  for field in _FIELD_LIMITS:
    value = raw.get(field)
    if value is None and field in _NULLABLE_FIELDS:
      report[field] = None
    elif isinstance(value, str):
      report[field] = value
    else:
      return None
  return report


def _log_value(value: str | None, limit: int) -> str | None:
  """
  Truncate a report field and replace non-printable characters.

  Args:
    value (str | None): Field value from the report.
    limit (int): Longest kept length.

  Returns:
    str | None: Printable ASCII text of at most ``limit`` characters, or
      None for a null field.

  Examples:
    >>> _log_value("a\\nb", 10)
    'a?b'
    >>> _log_value("abcdef", 3)
    'abc'
  """
  if value is None:
    return None
  return _UNPRINTABLE_RE.sub("?", value[:limit])


@CLIENT_ERROR_SCHEMA
@api_view(["POST"])
@throttle_classes([ClientErrorThrottle])
def client_error_report(request: Any) -> Any:
  """
  Accept one SPA client error report, log it, store nothing.

  Order: size cap (413), CSRF header for session posts (403), authentication
  (401), body shape (400), then one log line and 204.

  Args:
    request (Any): DRF POST request with a JSON body.

  Returns:
    Any: ``Response`` 204 with no body, or a 400/401/403/413 error.

  Examples:
    >>> client_error_report(None)  # doctest: +SKIP
  """
  django_request = request._request
  try:
    length = int(django_request.META.get("CONTENT_LENGTH") or 0)
  except ValueError:
    length = -1
  if length > CLIENT_ERROR_MAX_BYTES:
    return Response(
      {"detail": "Client error report too large"},
      status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
    )
  csrf_err = _require_csrf_for_session_post(request)
  if csrf_err is not None:
    return csrf_err
  err = _require_auth(request)
  if err is not None:
    return err
  report = _parse_report(django_request.body) if length >= 0 else None
  if report is None:
    return Response(
      {"detail": "Invalid client error report"},
      status=status.HTTP_400_BAD_REQUEST,
    )
  fields = {
    name: _log_value(report[name], limit)
    for name, limit in _FIELD_LIMITS.items()
  }
  logger.warning(
    "client_error user=%r path=%r digest=%r request_id=%r message=%r",
    _log_value(str(request.session.get("username") or ""), 64),
    fields["path"],
    fields["digest"],
    fields["request_id"],
    fields["message"],
  )
  return Response(status=status.HTTP_204_NO_CONTENT)
