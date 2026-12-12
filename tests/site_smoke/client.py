"""Per-role HTTP clients, the shared limiter and the proxy-IP transport.

Attributes:
  API_KEY_HEADER (str): Header that carries an API key (``api.py``).
  CONNECT_TIMEOUT_S (float): TCP/TLS connect timeout per request.
  RETRY_AFTER_MAX_S (float): Upper bound on a honoured ``Retry-After``.
  RETRY_DEFAULT_S (float): Back-off when no ``Retry-After`` was sent.
  RETRY_METHODS (frozenset[str]): Methods safe to send twice.
  GENERAL_RPS (float): Overall request rate, below the per-user throttle.
  THROTTLE_SLOWDOWN (float): Factor applied to the rates after repeated 429s.
  UNCHARGED_PATH_PREFIX (str): Path prefix nginx serves from RAM with
    immutable caching; those requests do no Django or DB work, so they take
    rate-limit tokens but are not charged to the request cap.
  _CACHE_DESC (re.Pattern[str]): ``cache;desc=hit|miss`` Server-Timing entry.
"""

from __future__ import annotations

import email.utils
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests
from requests.adapters import HTTPAdapter
from requests.structures import CaseInsensitiveDict

from site_smoke.config import RunConfig
from site_smoke.policy import load_budgets

API_KEY_HEADER = "X-API-Key"
CONNECT_TIMEOUT_S = 10.0
RETRY_AFTER_MAX_S = 30.0
RETRY_DEFAULT_S = 1.0
RETRY_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
GENERAL_RPS = 10.0
THROTTLE_SLOWDOWN = 0.5
UNCHARGED_PATH_PREFIX = "/static/"
_CACHE_DESC = re.compile(
  r"(?:^|,)\s*cache\s*;(?:[^,]*;)?\s*desc\s*=\s*\"?(hit|miss)\"?",
  re.IGNORECASE,
)


class CapExceeded(Exception):
  """The run's request cap is used up; the current check is ``skipped``.

  Subclasses ``Exception``; ``registry.run_checks`` stops running checks
  once it sees one.
  """


@dataclass
class SmokeResponse:
  """One HTTP exchange as the checks see it.

  Attributes:
    status (int): HTTP status.
    headers (Mapping[str, str]): Case-insensitive response headers.
    text (str): Decoded body.
    url (str): Final URL requested.
    elapsed_ms (float): Wall time of the attempt that produced it.
    request_id (str | None): ``X-Request-ID`` response header.
    retried (bool): True when this response came from the retry.
    cache (str | None): ``hit`` / ``miss`` from ``Server-Timing``.
    started_at (datetime | None): UTC start of the attempt (log windows).
    first_attempt (str | None): Outcome of the discarded first attempt of a
      retried request (``HTTP 503`` or the exception class name).
  """

  status: int
  headers: Mapping[str, str]
  text: str
  url: str
  elapsed_ms: float
  request_id: str | None
  retried: bool
  cache: str | None
  started_at: datetime | None = None
  first_attempt: str | None = None

  def json(self) -> Any:
    """Decode the body as JSON.

    Returns:
      Any: Parsed JSON value.

    Raises:
      ValueError: When the body is not JSON.

    Examples:
      >>> SmokeResponse(200, {}, '{"a": 1}', "/", 1.0, None, False, None).json()
      {'a': 1}
    """
    import json

    return json.loads(self.text)


def parse_server_timing_cache(value: str | None) -> str | None:
  """Extract the cache verdict from a ``Server-Timing`` header.

  Args:
    value (str | None): Raw header value.

  Returns:
    str | None: ``hit`` or ``miss`` (lower case), or None when absent.

  Examples:
    >>> parse_server_timing_cache('app;dur=3.1, cache;desc="HIT"')
    'hit'
    >>> parse_server_timing_cache("app;dur=1") is None
    True
  """
  if not value:
    return None
  match = _CACHE_DESC.search(value)
  return match.group(1).lower() if match else None


def parse_retry_after(value: str | None, now: float | None = None) -> float:
  """Return the back-off in seconds a ``Retry-After`` header asks for.

  Args:
    value (str | None): Delta seconds or an HTTP date.
    now (float | None): Current epoch seconds (tests); ``time.time()``.

  Returns:
    float: Seconds in ``[0, RETRY_AFTER_MAX_S]``; ``RETRY_DEFAULT_S`` when
    the header is absent or unparsable.

  Examples:
    >>> parse_retry_after("3")
    3.0
    >>> parse_retry_after("999")
    30.0
    >>> parse_retry_after(None)
    1.0
  """
  if not value:
    return RETRY_DEFAULT_S
  value = value.strip()
  if value.isdigit():
    seconds = float(value)
  else:
    try:
      when = email.utils.parsedate_to_datetime(value)
    except TypeError, ValueError:
      return RETRY_DEFAULT_S
    seconds = when.timestamp() - (time.time() if now is None else now)
  return max(0.0, min(RETRY_AFTER_MAX_S, seconds))


@dataclass(frozen=True)
class FailedRequest:
  """The request a network error belongs to, for the NETWORK finding.

  Attributes:
    method (str): HTTP method.
    url (str): Absolute URL including the query string.
    role (str | None): Role whose client sent it; ``None`` when unknown.
    elapsed_ms (float | None): Wall time of the failed attempt.
  """

  method: str
  url: str
  role: str | None = None
  elapsed_ms: float | None = None


def note_failed_request(
  exc: requests.RequestException,
  *,
  method: str,
  url: str,
  role: str,
  elapsed_ms: float,
) -> None:
  """Attach a ``FailedRequest`` to ``exc`` before ``RoleClient`` re-raises it.

  ``exc.request`` (set by ``requests`` on transport errors) wins for the
  method and URL because it carries the encoded query string.

  Args:
    exc (requests.RequestException): Error about to propagate.
    method (str): Method passed to ``RoleClient.request``.
    url (str): Resolved URL without the ``params`` query.
    role (str): Client role.
    elapsed_ms (float): Wall time of the failed attempt.

  Returns:
    None

  Examples:
    >>> err = requests.ReadTimeout("slow")
    >>> note_failed_request(
    ...   err, method="GET", url="https://h/", role="anon", elapsed_ms=1.04
    ... )
    >>> failed_request(err)
    FailedRequest(method='GET', url='https://h/', role='anon', elapsed_ms=1.0)
  """
  sent = getattr(exc, "request", None)
  exc.smoke_failed_request = FailedRequest(
    method=(getattr(sent, "method", None) or method).upper(),
    url=getattr(sent, "url", None) or url,
    role=role,
    elapsed_ms=round(elapsed_ms, 1),
  )


def failed_request(exc: requests.RequestException) -> FailedRequest | None:
  """Return the request a network error belongs to, when it is known.

  Uses what ``note_failed_request`` attached, else ``exc.request`` (no role
  or timing), else ``None``. The URL is never parsed out of the message.

  Args:
    exc (requests.RequestException): Network error from a check.

  Returns:
    FailedRequest | None: Request details, or ``None``.

  Examples:
    >>> failed_request(requests.ConnectionError("refused")) is None
    True
    >>> sent = requests.Request("GET", "https://h/x").prepare()
    >>> failed_request(requests.ReadTimeout(request=sent)).url
    'https://h/x'
  """
  noted = getattr(exc, "smoke_failed_request", None)
  if isinstance(noted, FailedRequest):
    return noted
  sent = getattr(exc, "request", None)
  if sent is None or not getattr(sent, "url", None):
    return None
  return FailedRequest(method=(sent.method or "GET").upper(), url=sent.url)


class Limiter:
  """Token-bucket rate limiter plus the run's total request cap.

  Two buckets: a general one at ``GENERAL_RPS`` and an expensive-read one at
  ``expensive_rps`` (capacity 1, so expensive reads are spaced). Every
  request, including browser sub-requests charged with ``charge``, counts
  against ``max_requests``.

  Attributes:
    max_requests (int): Total cap for the run.
    used (int): Requests counted so far.
    throttled (int): 429 responses seen.
    _rates (dict[str, float]): Tokens per second per bucket.
    _tokens (dict[str, float]): Current tokens per bucket.
    _stamp (dict[str, float]): Last refill time per bucket.
    _clock (Callable[[], float]): Monotonic clock.
    _sleep (Callable[[float], None]): Sleep function.
  """

  def __init__(
    self,
    max_requests: int,
    *,
    expensive_rps: float = 2.0,
    general_rps: float = GENERAL_RPS,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
  ) -> None:
    """Create full buckets.

    Args:
      max_requests (int): Total request cap.
      expensive_rps (float): Expensive-read rate.
      general_rps (float): Overall rate.
      clock (Callable[[], float]): Monotonic clock (tests inject a fake).
      sleep (Callable[[float], None]): Sleep (tests inject a fake).

    Returns:
      None

    Examples:
      >>> Limiter(300).max_requests
      300
    """
    self.max_requests = max_requests
    self.used = 0
    self.throttled = 0
    self._rates = {"general": general_rps, "expensive": expensive_rps}
    self._tokens = {"general": 1.0, "expensive": 1.0}
    now = clock()
    self._stamp = {"general": now, "expensive": now}
    self._clock = clock
    self._sleep = sleep

  @property
  def remaining(self) -> int:
    """Return how many requests the cap still allows.

    Returns:
      int: ``max_requests - used``, never below 0.

    Examples:
      >>> Limiter(5).remaining
      5
    """
    return max(0, self.max_requests - self.used)

  def charge(self, count: int = 1) -> None:
    """Count requests against the cap without rate limiting them.

    Used for browser sub-requests, which the browser issues itself.

    Args:
      count (int): Requests to add.

    Returns:
      None

    Raises:
      CapExceeded: When the cap would be exceeded (nothing is counted).

    Examples:
      >>> lim = Limiter(2)
      >>> lim.charge(2)
      >>> lim.used
      2
    """
    if self.used + count > self.max_requests:
      raise CapExceeded(
        f"request cap {self.max_requests} reached ({self.used} used)"
      )
    self.used += count

  def _take(self, bucket: str) -> None:
    """Wait until ``bucket`` has a token, then consume it.

    Args:
      bucket (str): ``general`` or ``expensive``.

    Returns:
      None

    Examples:
      >>> Limiter(1)._take("general")
    """
    rate = self._rates[bucket]
    now = self._clock()
    tokens = min(1.0, self._tokens[bucket] + (now - self._stamp[bucket]) * rate)
    if tokens < 1.0:
      self._sleep((1.0 - tokens) / rate)
      now = self._clock()
      tokens = 1.0
    self._tokens[bucket] = tokens - 1.0
    self._stamp[bucket] = now

  def acquire(self, *, expensive: bool = False, charged: bool = True) -> None:
    """Count one request and wait for its rate-limit tokens.

    Args:
      expensive (bool): Also take an expensive-read token.
      charged (bool): Count it against the cap; False for an
        ``UNCHARGED_PATH_PREFIX`` asset, which still takes rate tokens.

    Returns:
      None

    Raises:
      CapExceeded: When the cap is used up.

    Examples:
      >>> lim = Limiter(1)
      >>> lim.acquire()
      >>> lim.used
      1
    """
    if charged:
      self.charge(1)
    self._take("general")
    if expensive:
      self._take("expensive")

  def note_throttled(self) -> None:
    """Record a 429; from the second one on, slow both buckets down.

    Returns:
      None

    Examples:
      >>> lim = Limiter(1)
      >>> lim.note_throttled()
      >>> lim.throttled
      1
    """
    self.throttled += 1
    if self.throttled >= 2:
      for bucket in self._rates:
        self._rates[bucket] *= THROTTLE_SLOWDOWN

  def backoff(self, seconds: float) -> None:
    """Sleep for a retry back-off with the limiter's sleep function.

    Args:
      seconds (float): Seconds to wait.

    Returns:
      None

    Examples:
      >>> Limiter(1, sleep=lambda s: None).backoff(2.0)
    """
    if seconds > 0:
      self._sleep(seconds)


class HostResolverAdapter(HTTPAdapter):
  """``HTTPAdapter`` that connects to a fixed IP for one hostname.

  ``HTTPAdapter`` builds a urllib3 pool keyed by the URL host. This subclass
  swaps the pool's connect address for ``ip`` while passing the real
  hostname as TLS ``server_hostname`` (SNI) and ``assert_hostname``
  (certificate check) and sending it as ``Host``. URLs keep the real
  hostname, so cookies and redirects behave as on the public path.

  Attributes:
    hostname (str): Public hostname (lower case).
    ip (str): Address actually connected to.
  """

  def __init__(self, hostname: str, ip: str, **kwargs: Any) -> None:
    """Store the mapping and initialise the base adapter.

    Args:
      hostname (str): Public hostname to remap.
      ip (str): Proxy container IP.
      **kwargs (Any): ``HTTPAdapter`` keyword arguments (pool sizes).

    Returns:
      None

    Examples:
      >>> HostResolverAdapter("stats.example", "10.89.0.5").ip
      '10.89.0.5'
    """
    self.hostname = hostname.lower()
    self.ip = ip
    super().__init__(**kwargs)

  def build_connection_pool_key_attributes(
    self,
    request: requests.PreparedRequest,
    verify: bool | str,
    cert: Any = None,
  ) -> tuple[dict, dict]:
    """Return pool host params pointing at ``ip`` for the mapped host.

    Overrides ``HTTPAdapter.build_connection_pool_key_attributes`` (which
    derives the pool from the URL) by replacing ``host`` and adding the TLS
    hostname for certificate validation.

    Args:
      request (requests.PreparedRequest): Request being sent.
      verify (bool | str): TLS verify flag or CA bundle path.
      cert (Any): Client certificate option (unused by the harness).

    Returns:
      tuple[dict, dict]: ``(host_params, pool_kwargs)``.

    Examples:
      >>> HostResolverAdapter("h", "1.2.3.4")  # doctest: +ELLIPSIS
      <...HostResolverAdapter object at ...>
    """
    host_params, pool_kwargs = super().build_connection_pool_key_attributes(
      request, verify, cert
    )
    if (host_params.get("host") or "").lower() != self.hostname:
      return host_params, pool_kwargs
    host_params = {**host_params, "host": self.ip}
    if host_params.get("scheme") == "https":
      pool_kwargs = {
        **pool_kwargs,
        "server_hostname": self.hostname,
        "assert_hostname": self.hostname,
      }
    return host_params, pool_kwargs

  def add_headers(
    self, request: requests.PreparedRequest, **kwargs: Any
  ) -> None:
    """Send the real hostname as ``Host`` (urllib3 would send the IP).

    Overrides the no-op ``HTTPAdapter.add_headers`` hook.

    Args:
      request (requests.PreparedRequest): Request being sent.
      **kwargs (Any): ``HTTPAdapter.send`` keyword arguments (ignored).

    Returns:
      None

    Examples:
      >>> HostResolverAdapter("h", "1.2.3.4").add_headers(
      ...   requests.Request("GET", "https://h/").prepare()
      ... )
    """
    parts = urlsplit(request.url)
    if (parts.hostname or "").lower() == self.hostname:
      request.headers.setdefault("Host", parts.netloc.rsplit("@", 1)[-1])


class RoleClient:
  """HTTP client for one role with its own ``requests.Session`` jar.

  Attributes:
    role (str): ``anon``, ``operator``, ``nonstaff`` or ``oauth``.
    session (requests.Session): Session whose cookie jar belongs to this
      role only.
    config (RunConfig): Run configuration (base URL, TLS, proxy IP).
    limiter (Limiter): Shared limiter.
    hang_timeout_s (float): Read timeout from ``budgets.json``
      ``hang_timeout_s``; a request hanging longer fails.
  """

  def __init__(
    self,
    role: str,
    config: RunConfig,
    limiter: Limiter,
    *,
    adapter: requests.adapters.BaseAdapter | None = None,
  ) -> None:
    """Create the session with User-Agent, TLS verify and transport.

    Args:
      role (str): Role name.
      config (RunConfig): Run configuration.
      limiter (Limiter): Shared limiter.
      adapter (requests.adapters.BaseAdapter | None): Transport mounted for
        http and https (tests); otherwise ``HostResolverAdapter`` when
        ``config.proxy_ip`` is set, else the default adapter.

    Returns:
      None

    Examples:
      >>> RoleClient("anon", cfg, Limiter(300))  # doctest: +SKIP
    """
    self.role = role
    self.config = config
    self.limiter = limiter
    self.hang_timeout_s = float(load_budgets()["hang_timeout_s"])
    self.session = requests.Session()
    self.session.trust_env = False
    self.session.verify = config.ca_file or True
    self.session.headers["User-Agent"] = (
      f"hpcperfstats-site-smoke/{config.checkout_commit or 'unknown'}"
    )
    if adapter is None and config.proxy_ip:
      adapter = HostResolverAdapter(config.hostname, config.proxy_ip)
    if adapter is not None:
      self.session.mount("https://", adapter)
      self.session.mount("http://", adapter)

  def url_for(self, path: str) -> str:
    """Resolve a site path against ``config.base_url``.

    Args:
      path (str): Absolute URL or site path (``/api/session/``).

    Returns:
      str: Absolute URL.

    Examples:
      >>> RoleClient("anon", cfg, Limiter(1)).url_for("/x")  # doctest: +SKIP
      'https://stats.example/x'
    """
    if path.startswith(("http://", "https://")):
      return path
    return urljoin(self.config.base_url.rstrip("/") + "/", path.lstrip("/"))

  def request(
    self,
    method: str,
    path: str,
    *,
    headers: Mapping[str, str] | None = None,
    params: Mapping[str, Any] | None = None,
    data: Any = None,
    json: Any = None,
    expensive: bool = False,
    allow_redirects: bool = False,
    retry: bool = True,
    api_key: str | None = None,
  ) -> SmokeResponse:
    """Send one request under the limiter, retrying a transient failure once.

    A network error (not a TLS error), 429 or 5xx on an idempotent method is
    retried once after the ``Retry-After`` delay (``RETRY_DEFAULT_S`` for a
    network error); the second outcome is returned with ``retried=True``
    and the first one in ``first_attempt``.
    TLS errors are never retried.

    Args:
      method (str): HTTP method.
      path (str): Site path or absolute URL.
      headers (Mapping[str, str] | None): Extra request headers.
      params (Mapping[str, Any] | None): Query parameters.
      data (Any): Form body.
      json (Any): JSON body.
      expensive (bool): Take an expensive-read token too.
      allow_redirects (bool): Follow redirects.
      retry (bool): Allow the single transient retry.
      api_key (str | None): Value for the ``X-API-Key`` header on this
        request only.

    Returns:
      SmokeResponse: The final response.

    Raises:
      CapExceeded: When the request cap is used up.
      requests.RequestException: When the network fails again on retry,
        immediately on a TLS error, or when retry is off.

    Examples:
      >>> client.request("GET", "/api/session/")  # doctest: +SKIP
    """
    send_headers = dict(headers or {})
    if api_key:
      send_headers[API_KEY_HEADER] = api_key
    url = self.url_for(path)
    may_retry = retry and method.upper() in RETRY_METHODS
    first_attempt = None
    charged = not urlsplit(url).path.startswith(UNCHARGED_PATH_PREFIX)
    while True:
      self.limiter.acquire(expensive=expensive, charged=charged)
      started_at = datetime.now(UTC)
      started = time.perf_counter()
      try:
        resp = self.session.request(
          method,
          url,
          headers=send_headers,
          params=params,
          data=data,
          json=json,
          allow_redirects=allow_redirects,
          timeout=(CONNECT_TIMEOUT_S, self.hang_timeout_s),
        )
      except requests.exceptions.SSLError:
        # TLS errors are fatal; SSLError subclasses ConnectionError.
        raise
      except (requests.ConnectionError, requests.Timeout) as exc:
        if may_retry and first_attempt is None:
          first_attempt = type(exc).__name__
          self.limiter.backoff(RETRY_DEFAULT_S)
          continue
        note_failed_request(
          exc,
          method=method,
          url=url,
          role=self.role,
          elapsed_ms=(time.perf_counter() - started) * 1000.0,
        )
        raise
      elapsed_ms = (time.perf_counter() - started) * 1000.0
      if resp.status_code == 429:
        self.limiter.note_throttled()
      if (
        may_retry
        and first_attempt is None
        and (resp.status_code == 429 or resp.status_code >= 500)
      ):
        first_attempt = f"HTTP {resp.status_code}"
        self.limiter.backoff(parse_retry_after(resp.headers.get("Retry-After")))
        continue
      resp_headers = CaseInsensitiveDict(resp.headers)
      return SmokeResponse(
        status=resp.status_code,
        headers=resp_headers,
        text=resp.text,
        url=resp.url or url,
        elapsed_ms=round(elapsed_ms, 1),
        request_id=resp_headers.get("X-Request-ID"),
        retried=first_attempt is not None,
        cache=parse_server_timing_cache(resp_headers.get("Server-Timing")),
        started_at=started_at,
        first_attempt=first_attempt,
      )

  def get(self, path: str, **kw: Any) -> SmokeResponse:
    """Send a GET request (see ``request`` for the keyword arguments).

    Args:
      path (str): Site path or absolute URL.
      **kw (Any): Keyword arguments of ``request`` (``headers``,
        ``params``, ``expensive``, ``allow_redirects``, ``retry``,
        ``api_key``).

    Returns:
      SmokeResponse: The final response.

    Examples:
      >>> client.get("/api/home/", expensive=True)  # doctest: +SKIP
    """
    return self.request("GET", path, **kw)
