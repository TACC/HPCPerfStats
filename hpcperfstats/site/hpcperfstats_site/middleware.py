"""
Default Cache-Control, security-header and Server-Timing middleware.

Attributes:
  DEFAULT_COOP: Cross-Origin-Opener-Policy value applied by DefaultSecurityHeadersMiddleware.
  DEFAULT_CSP: Bokeh-relaxed HTML CSP (self scripts/styles + unsafe-eval; no unsafe-inline).
  DEFAULT_CSP_NO_ACTIVE: CSP for redirects, JSON, and empty non-HTML responses.
  DEFAULT_CSP_REPORT_ONLY: Report-only CSP used to stage further tightening.
  DEFAULT_CSP_STRICT: Strict HTML CSP without unsafe-eval for login shells.
  DEFAULT_PERMISSIONS_POLICY: Permissions-Policy value applied by DefaultSecurityHeadersMiddleware.
  _BOKEH_RELAXED_CSP_PREFIXES: Path prefixes that keep Bokeh unsafe-eval for HTML responses.
  _REDIRECT_STATUSES: HTTP redirect status codes treated as no-active-content responses.
  _SERVER_TIMING_CACHE_STATES: ``request._hpc_cache`` values reported as
    ``cache;desc=...`` (set by ``cache_middleware.dynamic_cache_page``).
  _SERVER_TIMING_PATH_PREFIX: Only responses under this path get Server-Timing.
"""

from __future__ import annotations

import time
from contextlib import ExitStack
from typing import Any

from django.db import connections
from django.http import HttpRequest, HttpResponse

DEFAULT_PERMISSIONS_POLICY = (
  "accelerometer=(), autoplay=(), bluetooth=(), camera=(), clipboard-read=(), "
  "clipboard-write=(), display-capture=(), encrypted-media=(), fullscreen=(), "
  "gamepad=(), geolocation=(), gyroscope=(), interest-cohort=(), magnetometer=(), "
  "microphone=(), midi=(), payment=(), picture-in-picture=(), "
  "publickey-credentials-get=(), screen-wake-lock=(), sync-xhr=(), usb=(), "
  "xr-spatial-tracking=()"
)

DEFAULT_COOP = "same-origin"

# Enforced CSP for HTML documents that embed Bokeh (direct Gunicorn defense-in-depth).
# Public nginx SPA policies are hash-based; this keeps unsafe-eval only, never unsafe-inline.
DEFAULT_CSP = (
  "default-src 'self'; "
  "base-uri 'self'; "
  "object-src 'none'; "
  "frame-ancestors 'self'; "
  "form-action 'self'; "
  "img-src 'self' data:; "
  "font-src 'self' data:; "
  "style-src 'self'; "
  # Bokeh embed on /machine/* and /pub/* may still require unsafe-eval.
  "script-src 'self' 'unsafe-eval'; "
  "connect-src 'self'; "
  "upgrade-insecure-requests; "
  "report-uri /csp-report/;"
)

# Strict CSP without unsafe-eval for non-Bokeh HTML shells (login).
DEFAULT_CSP_STRICT = (
  "default-src 'self'; "
  "base-uri 'self'; "
  "object-src 'none'; "
  "frame-ancestors 'self'; "
  "form-action 'self'; "
  "img-src 'self' data:; "
  "font-src 'self' data:; "
  "style-src 'self'; "
  "script-src 'self'; "
  "connect-src 'self'; "
  "upgrade-insecure-requests; "
  "report-uri /csp-report/;"
)

# No active content for redirects, JSON APIs, and empty non-HTML responses.
DEFAULT_CSP_NO_ACTIVE = (
  "default-src 'none'; "
  "base-uri 'none'; "
  "object-src 'none'; "
  "frame-ancestors 'self'; "
  "form-action 'none'; "
  "script-src 'none'; "
  "style-src 'none'; "
  "img-src 'none'; "
  "font-src 'none'; "
  "connect-src 'none'; "
  "upgrade-insecure-requests; "
  "report-uri /csp-report/;"
)

# Stricter report-only policy used to stage future tightening (no unsafe-eval / inline).
DEFAULT_CSP_REPORT_ONLY = (
  "default-src 'self'; "
  "base-uri 'self'; "
  "object-src 'none'; "
  "frame-ancestors 'self'; "
  "form-action 'self'; "
  "img-src 'self' data:; "
  "font-src 'self' data:; "
  "style-src 'self'; "
  "script-src 'self'; "
  "connect-src 'self'; "
  "upgrade-insecure-requests; "
  "report-uri /csp-report/;"
)

# Paths that embed Bokeh and keep relaxed script-src (unsafe-eval) for HTML documents.
_BOKEH_RELAXED_CSP_PREFIXES = (
  "/machine/",
  "/pub/",
  "/api/jobs/",
  "/api/host_plot/",
)

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

_SERVER_TIMING_PATH_PREFIX = "/api/"
_SERVER_TIMING_CACHE_STATES = frozenset({"hit", "miss"})


def _response_is_html(response: HttpResponse) -> bool:
  """
  Return True when the response is an HTML document that needs document CSP.

  Empty bodies (204), redirects, and non-HTML content types use no-active CSP.

  Args:
    response (HttpResponse): Django response object.

  Returns:
    bool: True when Content-Type contains text/html and status is not 204.

  Examples:
    >>> class _R:
    ...   status_code = 200
    ...
    ...   def get(self, key, default=""):
    ...     return (
    ...       "text/html; charset=utf-8" if key == "Content-Type" else default
    ...     )
    >>> _response_is_html(_R())
    True
  """
  if int(getattr(response, "status_code", 0) or 0) == 204:
    return False
  content_type = str(response.get("Content-Type", "") or "").lower()
  return "text/html" in content_type


def _csp_for_request(request: HttpRequest, response: HttpResponse) -> str:
  """
  Return enforced CSP for this path and response body type.

  Non-HTML and redirect responses use a no-active-content policy. HTML documents
  keep path-scoped policies without unsafe-inline; Bokeh HTML paths retain
  unsafe-eval only.

  Args:
    request (HttpRequest): Incoming Django request.
    response (HttpResponse): Response produced by the view/middleware chain.

  Returns:
    str: Content-Security-Policy header value.

  Examples:
    >>> from django.http import HttpResponse
    >>> class _Req:
    ...   path = "/api/jobs/"
    >>> _csp_for_request(
    ...   _Req(), HttpResponse(content_type="application/json")
    ... ) == DEFAULT_CSP_NO_ACTIVE
    True
  """
  if response.status_code in _REDIRECT_STATUSES or not _response_is_html(
    response
  ):
    return DEFAULT_CSP_NO_ACTIVE
  path = request.path or ""
  if any(path.startswith(prefix) for prefix in _BOKEH_RELAXED_CSP_PREFIXES):
    return DEFAULT_CSP
  return DEFAULT_CSP_STRICT


class DefaultCacheControlMiddleware:
  """
  Apply a consistent default cache policy.

  Views may still opt in by explicitly setting Cache-Control. nginx preserves
  application Cache-Control on proxied responses while owning transport security
  headers at the edge.

  Attributes:
    get_response: Next middleware/view callable in the Django stack.
  """

  def __init__(self, get_response: Any) -> None:
    """
    Store the next middleware callable for cache-control defaults.

    Args:
      get_response (Any): Next middleware or view callable.

    Returns:
      None

    Examples:
      >>> DefaultCacheControlMiddleware(
      ...   lambda request: HttpResponse("ok")
      ... ).get_response is not None
      True
    """
    self.get_response = get_response

  def __call__(self, request: HttpRequest) -> HttpResponse:
    """
    Ensure responses without Cache-Control receive a no-store default.

    Args:
      request (HttpRequest): Incoming request.

    Returns:
      HttpResponse: Downstream response, possibly with Cache-Control added.

    Examples:
      >>> mw = DefaultCacheControlMiddleware(lambda request: HttpResponse("ok"))
      >>> "Cache-Control" in mw(HttpRequest())  # doctest: +SKIP
      True
    """
    response = self.get_response(request)
    # If a view (or Django itself, e.g. some static handlers) has already set
    # Cache-Control, respect that decision.
    if "Cache-Control" not in response:
      response["Cache-Control"] = "no-store, no-cache"
    return response


class DefaultSecurityHeadersMiddleware:
  """
  Apply security headers that Django doesn't emit by default.

  nginx is the public enforcement layer for proxied traffic (duplicate upstream
  security headers are hidden). These Django defaults remain defense-in-depth for
  direct Gunicorn access and unit tests.

  Attributes:
    get_response: Next middleware/view callable in the Django stack.
  """

  def __init__(self, get_response: Any) -> None:
    """
    Store the next middleware callable for security-header defaults.

    Args:
      get_response (Any): Next middleware or view callable.

    Returns:
      None

    Examples:
      >>> DefaultSecurityHeadersMiddleware(
      ...   lambda request: HttpResponse("ok")
      ... ).get_response is not None
      True
    """
    self.get_response = get_response

  def __call__(self, request: HttpRequest) -> HttpResponse:
    """
    Attach Permissions-Policy, COOP, and path-aware CSP when not already set.

    Args:
      request (HttpRequest): Incoming request.

    Returns:
      HttpResponse: Downstream response with security headers applied.

    Examples:
      >>> mw = DefaultSecurityHeadersMiddleware(
      ...   lambda request: HttpResponse("{}")
      ... )
      >>> mw  # doctest: +SKIP
    """
    response = self.get_response(request)

    # Only set if not already explicitly set by a view.
    if "Permissions-Policy" not in response:
      response["Permissions-Policy"] = DEFAULT_PERMISSIONS_POLICY
    if "Cross-Origin-Opener-Policy" not in response:
      response["Cross-Origin-Opener-Policy"] = DEFAULT_COOP
    if "Content-Security-Policy" not in response:
      response["Content-Security-Policy"] = _csp_for_request(request, response)
    if "Content-Security-Policy-Report-Only" not in response:
      response["Content-Security-Policy-Report-Only"] = DEFAULT_CSP_REPORT_ONLY

    return response


class ServerTimingMiddleware:
  """
  Add ``Server-Timing`` to ``/api/`` responses for latency triage.

  The value is ``app;dur=<ms>`` (time spent in the rest of the Django stack),
  then ``db;dur=<ms>`` (summed SQL execute time over every configured
  database alias, timed with ``connection.execute_wrapper``) when at least
  one query ran, then ``cache;desc=hit|miss`` when ``dynamic_cache_page``
  set ``request._hpc_cache``. The header is always replaced, never
  appended: a DRF response is cached when it renders, after this middleware
  ran, so the stored entry can carry the miss's header, and a replayed hit
  must still report ``hit`` with its own durations. Durations exclude the
  time to stream a ``StreamingHttpResponse`` body.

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
      >>> ServerTimingMiddleware(print).get_response is print
      True
    """
    self.get_response = get_response

  def __call__(self, request: HttpRequest) -> HttpResponse:
    """
    Time the downstream stack and its SQL, then set ``Server-Timing``.

    Args:
      request (HttpRequest): Incoming request; non-``/api/`` paths pass
        through untouched.

    Returns:
      HttpResponse: Downstream response, with ``Server-Timing`` replaced on
      ``/api/`` paths.

    Examples:
      >>> from django.test import RequestFactory
      >>> mw = ServerTimingMiddleware(lambda r: HttpResponse("{}"))
      >>> mw(RequestFactory().get("/api/home/"))["Server-Timing"][:8]
      'app;dur='
    """
    if not request.path.startswith(_SERVER_TIMING_PATH_PREFIX):
      return self.get_response(request)
    db_seconds = 0.0
    db_queries = 0

    def time_query(
      execute: Any, sql: Any, params: Any, many: bool, context: dict
    ) -> Any:
      """
      Run one SQL execute and add its wall time to the request's db total.

      Args:
        execute (Any): Next callable in Django's execute-wrapper chain.
        sql (Any): SQL text (``str``) passed through unchanged.
        params (Any): Query parameters (sequence, mapping or ``None``).
        many (bool): True for ``executemany``.
        context (dict): Django wrapper context (``connection``, ``cursor``).

      Returns:
        Any: Whatever ``execute`` returns.

      Examples:
        >>> time_query(lambda *a: "row", "SELECT 1", (), False, {})
        'row'
      """
      nonlocal db_seconds, db_queries
      started = time.perf_counter()
      try:
        return execute(sql, params, many, context)
      finally:
        db_seconds += time.perf_counter() - started
        db_queries += 1

    started = time.perf_counter()
    with ExitStack() as stack:
      for connection in connections.all():
        stack.enter_context(connection.execute_wrapper(time_query))
      response = self.get_response(request)
    parts = [f"app;dur={(time.perf_counter() - started) * 1000:.1f}"]
    if db_queries:
      parts.append(f"db;dur={db_seconds * 1000:.1f}")
    cache_state = getattr(request, "_hpc_cache", None)
    if cache_state in _SERVER_TIMING_CACHE_STATES:
      parts.append(f"cache;desc={cache_state}")
    response["Server-Timing"] = ", ".join(parts)
    return response
