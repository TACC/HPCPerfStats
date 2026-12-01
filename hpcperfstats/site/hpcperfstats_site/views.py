"""
Views for lightweight site endpoints.

Attributes:
  CSP_REPORT_BLOCKED_URI_MAX_CHARS: Longest blocked URI kept in a log line.
  CSP_REPORT_DOCUMENT_PATH_MAX_CHARS: Longest document path kept in a log line.
  CSP_REPORT_LOG_MAX_PER_WINDOW: Log lines allowed per process per window.
  CSP_REPORT_LOG_WINDOW_S: Rate-limit window length in seconds.
  CSP_REPORT_MAX_BODY_BYTES: Largest report body that is read and parsed.
  CSP_REPORT_MAX_REPORTS_PER_REQUEST: Reports logged from one batched body.
  logger: ``django.security.csp_report``; a child of the ``django`` logger so
    the console handler (with request id) writes it.
  _DIRECTIVE_RE: Full-match pattern for a CSP directive name.
  _UNSAFE_LOG_CHARS_RE: Characters replaced before a value is logged.
  _csp_log_limiter: Per-process rate limiter shared by every log line.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from django.http import HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

logger = logging.getLogger("django.security.csp_report")

CSP_REPORT_MAX_BODY_BYTES = 16 * 1024
CSP_REPORT_MAX_REPORTS_PER_REQUEST = 20
CSP_REPORT_BLOCKED_URI_MAX_CHARS = 200
CSP_REPORT_DOCUMENT_PATH_MAX_CHARS = 200
CSP_REPORT_LOG_MAX_PER_WINDOW = 60
CSP_REPORT_LOG_WINDOW_S = 60.0

_DIRECTIVE_RE = re.compile(r"[a-z][a-z-]{0,63}")
_UNSAFE_LOG_CHARS_RE = re.compile(r"[^\x21-\x7e]")


class _LogRateLimiter:
  """
  Fixed-window, per-process limit on CSP report log lines.

  At most ``CSP_REPORT_LOG_MAX_PER_WINDOW`` lines are written per
  ``CSP_REPORT_LOG_WINDOW_S``; the first line of the next window first
  reports how many were suppressed. Thread-safe.

  Attributes:
    _lock: Guards the window state.
    _window_start: ``time.monotonic()`` when the current window began.
    _count: Lines allowed in the current window.
    _suppressed: Lines dropped in the current window.
  """

  def __init__(self) -> None:
    """
    Start with an empty window that begins on the first ``allow`` call.

    Returns:
      None

    Examples:
      >>> _LogRateLimiter()._count
      0
    """
    self._lock = threading.Lock()
    self._window_start: float | None = None
    self._count = 0
    self._suppressed = 0

  def allow(self) -> tuple[bool, int]:
    """
    Decide whether one more line may be logged now.

    Returns:
      tuple[bool, int]: ``(allowed, suppressed_in_previous_window)``; the
      second item is non-zero only on the first call of a new window that
      follows a window with drops.

    Examples:
      >>> _LogRateLimiter().allow()
      (True, 0)
    """
    with self._lock:
      now = time.monotonic()
      previous_suppressed = 0
      if (
        self._window_start is None
        or now - self._window_start >= CSP_REPORT_LOG_WINDOW_S
      ):
        previous_suppressed = self._suppressed
        self._window_start = now
        self._count = 0
        self._suppressed = 0
      if self._count >= CSP_REPORT_LOG_MAX_PER_WINDOW:
        self._suppressed += 1
        return False, 0
      self._count += 1
      return True, previous_suppressed


_csp_log_limiter = _LogRateLimiter()


def _log_limited(message: str, *args: Any) -> None:
  """
  Write one rate-limited warning on the CSP report logger.

  Args:
    message (str): ``%``-style format string.
    *args (Any): Format arguments for ``message`` (already sanitized
      ``str`` values).

  Returns:
    None

  Examples:
    >>> _log_limited("csp report %s", "malformed")
  """
  allowed, suppressed = _csp_log_limiter.allow()
  if suppressed:
    logger.warning(
      "csp report log suppressed %d lines in the last window", suppressed
    )
  if allowed:
    logger.warning(message, *args)


def _clean(value: Any, max_chars: int) -> str:
  """
  Make a report field safe for one log line.

  Drops any query string or fragment, replaces whitespace, control and
  non-ASCII characters with ``_`` and truncates to ``max_chars``.

  Args:
    value (Any): Field value from the parsed report (``str`` expected; any
      other type logs as ``-``).
    max_chars (int): Longest result.

  Returns:
    str: Sanitized value, or ``-`` when missing or empty.

  Examples:
    >>> _clean("https://x.test/a.js?token=1", 200)
    'https://x.test/a.js'
    >>> _clean("a\\nb", 200)
    'a_b'
  """
  if not isinstance(value, str):
    return "-"
  value = value.split("?", 1)[0].split("#", 1)[0]
  return _UNSAFE_LOG_CHARS_RE.sub("_", value)[:max_chars] or "-"


def _report_fields(report: dict) -> tuple[str, str, str]:
  """
  Return ``(directive, blocked, document_path)`` ready to log.

  Reads the legacy ``application/csp-report`` keys (``effective-directive``,
  ``violated-directive``, ``blocked-uri``, ``document-uri``) and the
  Reporting API ``body`` keys (``effectiveDirective``, ``blockedURL``,
  ``documentURL``). Every other field is ignored.

  Args:
    report (dict): One report object (legacy ``csp-report`` value or a
      Reporting API ``body``).

  Returns:
    tuple[str, str, str]: Directive name or ``invalid``, sanitized blocked
    URI, and the document URL's path only.

  Examples:
    >>> _report_fields(
    ...   {
    ...     "effectiveDirective": "img-src",
    ...     "blockedURL": "data",
    ...     "documentURL": "https://s.test/p?q=1",
    ...   }
    ... )
    ('img-src', 'data', '/p')
  """
  directive = (
    report.get("effective-directive")
    or report.get("effectiveDirective")
    or report.get("violated-directive")
  )
  if not (isinstance(directive, str) and _DIRECTIVE_RE.fullmatch(directive)):
    directive = "invalid"
  blocked = report.get("blocked-uri", report.get("blockedURL"))
  document = report.get("document-uri", report.get("documentURL"))
  try:
    path = urlsplit(document).path if isinstance(document, str) else None
  except ValueError:
    path = None
  return (
    directive,
    _clean(blocked, CSP_REPORT_BLOCKED_URI_MAX_CHARS),
    _clean(path, CSP_REPORT_DOCUMENT_PATH_MAX_CHARS),
  )


def _reports_from_body(body: bytes) -> list[dict] | None:
  """
  Parse a report body into report dicts, or ``None`` when unrecognized.

  ``{"csp-report": {...}}`` (``application/csp-report``) yields one report;
  a JSON array (``application/reports+json``) yields the ``body`` of each
  ``csp-violation`` entry. Shape decides the format, not the Content-Type.

  Args:
    body (bytes): Request body, at most ``CSP_REPORT_MAX_BODY_BYTES``.

  Returns:
    list[dict] | None: Reports to log, or ``None`` for invalid JSON, wrong
    shapes, or an array without any ``csp-violation`` entry.

  Examples:
    >>> _reports_from_body(b'{"csp-report": {"blocked-uri": "eval"}}')
    [{'blocked-uri': 'eval'}]
    >>> _reports_from_body(b"{nope") is None
    True
  """
  try:
    parsed = json.loads(body)
  except ValueError:
    return None
  if isinstance(parsed, dict) and isinstance(parsed.get("csp-report"), dict):
    return [parsed["csp-report"]]
  if isinstance(parsed, list):
    reports = [
      entry["body"]
      for entry in parsed
      if isinstance(entry, dict)
      and entry.get("type") == "csp-violation"
      and isinstance(entry.get("body"), dict)
    ]
    return reports or None
  return None


@csrf_exempt
@require_POST
def csp_report(request: Any) -> Any:
  """
  Log a CSP violation report and return 204.

  Browsers POST ``application/csp-report`` or ``application/reports+json``
  without a Django CSRF token. At most ``CSP_REPORT_MAX_BODY_BYTES`` are
  read through ``request.read`` (never ``request.body``, so
  ``DATA_UPLOAD_MAX_MEMORY_SIZE`` cannot turn a report into a 400). A
  larger declared or actual body logs ``oversized`` without parsing; an
  unparsable one logs ``malformed``. Each report logs one line with its
  directive, blocked URI and document path (query strings, samples and
  policies are never logged), up to ``CSP_REPORT_MAX_REPORTS_PER_REQUEST``
  per body, under a per-process rate limit. Nothing is stored and the
  response is always 204.

  Args:
    request (Any): Django ``HttpRequest`` (POST only via ``require_POST``).

  Returns:
    Any: ``HttpResponse`` with status 204 and no body.

  Examples:
    >>> from django.test import RequestFactory
    >>> csp_report(
    ...   RequestFactory().post(
    ...     "/csp-report/", data=b"{}", content_type="application/csp-report"
    ...   )
    ... ).status_code
    204
  """
  try:
    declared = int(request.META.get("CONTENT_LENGTH") or 0)
  except ValueError:
    declared = 0
  limit = CSP_REPORT_MAX_BODY_BYTES
  # A declared oversize is never read; otherwise one byte past the limit
  # detects a body without (or understating) Content-Length.
  if declared > limit or len(body := request.read(limit + 1)) > limit:
    _log_limited("csp report oversized")
    return HttpResponse(status=204)
  reports = _reports_from_body(body)
  if reports is None:
    _log_limited("csp report malformed")
    return HttpResponse(status=204)
  for report in reports[:CSP_REPORT_MAX_REPORTS_PER_REQUEST]:
    _log_limited(
      "csp violation directive=%s blocked=%s document_path=%s",
      *_report_fields(report),
    )
  return HttpResponse(status=204)
