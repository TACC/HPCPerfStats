"""
Carry the nginx request id (``X-Request-ID``) into Django log records.

nginx sets ``X-Request-ID`` to its ``$request_id`` on every proxied request
(``services-conf/nginx-django-proxy-common.inc``) and echoes it in the
response, so a client-visible id matches the nginx access line and every
Django log line written while that request runs. ``RequestIdMiddleware``
stores the id in a context variable for the duration of the request and
``RequestIdLogFilter`` (on the console handler in ``settings.LOGGING``)
stamps it on each record as ``request_id``. Only a bounded
``[A-Za-z0-9-]`` token is accepted; anything else is dropped from
``request.META`` and logged as ``NO_REQUEST_ID``, so a client cannot inject
text into log lines through this header (direct Gunicorn access bypasses
nginx).

Attributes:
  NO_REQUEST_ID: Placeholder logged outside a request or for an invalid id.
  REQUEST_ID_MAX_LEN: Longest accepted id; nginx ``$request_id`` is 32 hex
    characters.
  REQUEST_ID_META: ``request.META`` key Django uses for ``X-Request-ID``.
  _REQUEST_ID_RE: Full-match pattern for an accepted id.
  _current_request_id: Context variable holding the active request's id.
"""

from __future__ import annotations

import logging
import re
from contextvars import ContextVar
from typing import Any

from django.http import HttpRequest, HttpResponse

NO_REQUEST_ID = "-"
REQUEST_ID_MAX_LEN = 64
REQUEST_ID_META = "HTTP_X_REQUEST_ID"
_REQUEST_ID_RE = re.compile(rf"[A-Za-z0-9-]{{1,{REQUEST_ID_MAX_LEN}}}")
_current_request_id: ContextVar[str] = ContextVar(
  "hpc_request_id", default=NO_REQUEST_ID
)


def sanitize_request_id(value: str | None) -> str | None:
  """
  Return ``value`` when it is an acceptable request id, else ``None``.

  Accepted: 1 to ``REQUEST_ID_MAX_LEN`` ASCII letters, digits or hyphens.

  Args:
    value (str | None): Raw ``X-Request-ID`` header value, or ``None`` when
      the header is absent.

  Returns:
    str | None: The unchanged id, or ``None`` when absent or malformed.

  Examples:
    >>> sanitize_request_id("3f2a9c0d4b6e8f1a2c3d4e5f60718293")
    '3f2a9c0d4b6e8f1a2c3d4e5f60718293'
    >>> sanitize_request_id("bad id\\n") is None
    True
  """
  if value and _REQUEST_ID_RE.fullmatch(value):
    return value
  return None


class RequestIdLogFilter(logging.Filter):
  """
  Logging filter that stamps the active request id on every record.

  ``logging.Filter`` decides whether a record passes; this subclass always
  passes it and sets ``record.request_id`` (``NO_REQUEST_ID`` outside a
  request) so a formatter can use ``%(request_id)s``.
  """

  def filter(self, record: logging.LogRecord) -> bool:
    """
    Set ``record.request_id`` from the context variable and keep the record.

    Args:
      record (logging.LogRecord): Record about to be handled.

    Returns:
      bool: Always ``True``.

    Examples:
      >>> rec = logging.LogRecord("x", logging.INFO, "f", 1, "m", None, None)
      >>> RequestIdLogFilter().filter(rec), rec.request_id
      (True, '-')
    """
    record.request_id = _current_request_id.get()
    return True


class RequestIdMiddleware:
  """
  Django middleware that exposes ``X-Request-ID`` to logging for one request.

  Placed first in ``MIDDLEWARE`` so every later middleware and the view log
  with the id. An invalid header is removed from ``request.META``. The
  context variable is reset when the response (or exception) leaves.

  Attributes:
    get_response: Next middleware/view callable in the Django stack.
  """

  def __init__(self, get_response: Any) -> None:
    """
    Store the next middleware callable.

    Args:
      get_response (Any): Next middleware or view callable.

    Returns:
      None

    Examples:
      >>> RequestIdMiddleware(print).get_response is print
      True
    """
    self.get_response = get_response

  def __call__(self, request: HttpRequest) -> HttpResponse:
    """
    Run the rest of the stack with the request id set for logging.

    Args:
      request (HttpRequest): Incoming request; ``HTTP_X_REQUEST_ID`` is read
        and removed from ``META`` when malformed.

    Returns:
      HttpResponse: Downstream response, unchanged.

    Examples:
      >>> from django.test import RequestFactory
      >>> mw = RequestIdMiddleware(
      ...   lambda r: HttpResponse(r.META.get(REQUEST_ID_META, "none"))
      ... )
      >>> mw(RequestFactory().get("/", HTTP_X_REQUEST_ID="a b")).content
      b'none'
    """
    request_id = sanitize_request_id(request.META.get(REQUEST_ID_META))
    if request_id is None:
      request.META.pop(REQUEST_ID_META, None)
    token = _current_request_id.set(request_id or NO_REQUEST_ID)
    try:
      return self.get_response(request)
    finally:
      _current_request_id.reset(token)
