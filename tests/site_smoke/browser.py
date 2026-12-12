"""Headless Chromium sessions per role, page recording and wait helpers.

One ``BrowserSession`` per run (``ctx.browser``), created lazily by
``session(ctx)``. It launches headless Chromium once and opens one browser
context per role on demand. The browser stays realistic:

- the page Content-Security-Policy is enforced (``bypass_csp`` is never
  set);
- TLS errors are fatal (``ignore_https_errors`` is False). For the
  self-test only, ``--ca-file`` is honoured by verifying the server
  certificate chain and hostname in Python against that CA bundle, then
  launching Chromium with the verified leaf key in
  ``--ignore-certificate-errors-spki-list``: Chromium accepts that one key
  and still rejects every other certificate (no NSS database is needed);
- when preflight fell back to the proxy IP, Chromium gets
  ``--host-resolver-rules=MAP <host> <ip>`` so URLs, SNI, Host and cookies
  keep the real hostname.

Role contexts get the cookies of that role's ``requests`` jar (none for
``anon``; the session cookie after auth bootstrap for ``operator`` and
``nonstaff``; the pasted ``sessionid`` for ``oauth``). Every page opened
through ``BrowserSession.open_page`` records sub-request statuses, console
and page errors, ``securitypolicyviolation`` events, CSP block console
lines (``REFUSED_RE``), web vitals and screenshots, and charges the requests
that reached the network to ``ctx.limiter``.

Attributes:
  VIEWPORT (dict[str, int]): Browser viewport size.
  NAV_TIMEOUT_MS (int): Navigation timeout (the hang budget).
  READY_TIMEOUT_MS (int): Wait for a view to reach a ready signal.
  SETTLE_TIMEOUT_MS (int): Wait for tabs, sections and plots to settle.
  LOADING_TEXT_RE (str): JS regex source of the shell placeholder texts.
  CONSOLE_ALLOW (tuple[re.Pattern[str], ...]): Console error lines that are
    not findings (network failures are judged per request instead).
  REFUSED_RE (re.Pattern[str]): Console lines Chromium prints for CSP
    blocks: "Refused to ..." in older releases, "... violates the
    following Content Security Policy directive ..." in current ones.
  INIT_SCRIPT (str): Init script collecting CSP violations and web vitals.
  READY_JS (str): Page function resolving the first ready signal.
  DONE_JS (str): Page function waiting for H7 states to finish.
  REVEAL_ITEMS_MAX (int): Pending items one settle scrolls to and waits on.
  SECTIONS_JS (str): Page function mapping each ``data-section-state``
    section to ``[state, pending]``; pending while it is loading or still
    collapsed with an enabled trigger.
  SECTION_POLL_MS (int): Poll interval of ``expand_sections``.
  SETTLE_JS (str): Page function that is true once nothing is loading
    outside the skipped ``data-section-state`` sections.
  FIRST_LIVE_JS (str): Index of the first element outside the skipped
    sections, -1 when there is none.
  PENDING_SELECTOR (str): Loading plots and ``Loading ...`` status
    placeholders that ``settle`` scrolls to one at a time.
  ITEM_DONE_JS (str): Page function true once one pending element has
    rendered, errored or been replaced.
  OBSERVE_JS (str): Page function returning h1s, states and alerts.
  ARTIFACTS_DIR (str): Report-relative screenshot directory.
  TAB_SELECTOR (str): Enabled tabs inside ``main`` that ``iter_tabs``
    clicks.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import re
import socket
import ssl
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.cookiejar import CookieJar
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from site_smoke.client import UNCHARGED_PATH_PREFIX, CapExceeded
from site_smoke.finding import HarnessError

if TYPE_CHECKING:
  from site_smoke.config import RunConfig, RunContext

VIEWPORT = {"width": 1280, "height": 900}
NAV_TIMEOUT_MS = 60_000
READY_TIMEOUT_MS = 60_000
SETTLE_TIMEOUT_MS = 30_000
LOADING_TEXT_RE = r"Loading (session|page)|Redirecting to sign in"
CONSOLE_ALLOW = (
  re.compile(r"^Failed to load resource: the server responded with a status"),
  re.compile(r"Download the React DevTools"),
)
REFUSED_RE = re.compile(
  r"^Refused to |violates the following Content Security Policy directive"
)
ARTIFACTS_DIR = "artifacts"
REVEAL_ITEMS_MAX = 500
TAB_SELECTOR = 'main [role=tab]:not([disabled]):not([aria-disabled="true"])'

INIT_SCRIPT = """(() => {
  if (window.__hpcSmoke) return;
  const s = window.__hpcSmoke = {
    csp: [], lcp: null, cls: 0, longTasks: 0, longTaskMs: 0,
  };
  document.addEventListener('securitypolicyviolation', (e) => {
    s.csp.push({
      directive: e.effectiveDirective || e.violatedDirective || '',
      blocked: String(e.blockedURI || '').slice(0, 200),
      source: String(e.sourceFile || '').slice(0, 200),
      line: e.lineNumber || 0,
      disposition: e.disposition || 'enforce',
    });
  });
  const watch = (type, fn) => {
    try {
      new PerformanceObserver((list) => list.getEntries().forEach(fn))
        .observe({ type, buffered: true });
    } catch (err) { /* entry type unsupported */ }
  };
  watch('largest-contentful-paint', (e) => {
    s.lcp = e.renderTime || e.loadTime || e.startTime;
  });
  watch('layout-shift', (e) => { if (!e.hadRecentInput) s.cls += e.value; });
  watch('longtask', (e) => { s.longTasks += 1; s.longTaskMs += e.duration; });
})();"""

READY_JS = (
  """([fallback, terminal]) => {
  const els = [...document.querySelectorAll('[data-page-state]')];
  if (els.length) {
    return {mode: 'h7', states: els.map((e) => e.getAttribute('data-page-state'))};
  }
  const h1s = [...document.querySelectorAll('h1')].map((h) => h.innerText.trim());
  if (h1s.some((t) => terminal.includes(t))) return {mode: 'terminal', states: []};
  const main = document.getElementById('main-content') || document.querySelector('main');
  const text = main ? main.innerText : '';
  const fb = fallback ? document.querySelector(fallback) : null;
  if (fb && !/"""
  + LOADING_TEXT_RE
  + """/.test(text)) return {mode: 'fallback', states: []};
  return null;
}"""
)

DONE_JS = """(done) => {
  const states = [...document.querySelectorAll('[data-page-state]')]
    .map((e) => e.getAttribute('data-page-state'));
  if (!states.length) return null;
  if (states.includes('error') || states.every((s) => done.includes(s))) {
    return states;
  }
  return null;
}"""

SECTIONS_JS = """() => Object.fromEntries(
  [...document.querySelectorAll('main [data-section-state]')].map((e) => {
    const state = e.getAttribute('data-section-state');
    return [e.getAttribute('data-testid') || e.id || '?', [state,
      state === 'loading' || (state === 'collapsed'
        && !!e.querySelector('button:not([disabled])'))]];
  }))"""
SECTION_POLL_MS = 250

SETTLE_JS = """(skip) => {
  const live = (e) => !skip.includes(
    e.closest('[data-section-state]')?.getAttribute('data-testid'));
  const main = document.querySelector('main') || document.body;
  const busy = [...main.querySelectorAll('[role=status]')].some((e) => live(e)
    && e.offsetParent !== null && /^Loading/.test(e.innerText.trim()));
  return !busy && ![...document.querySelectorAll('[data-page-state=loading],'
    + ' [data-section-state=loading], [data-plot-state=loading]')].some(live);
}"""

PENDING_SELECTOR = (
  "[data-plot-state=loading], main [role=status]:text-matches('^\\\\s*Loading')"
)

FIRST_LIVE_JS = """(els, skip) => els.findIndex((e) => !skip.includes(
  e.closest('[data-section-state]')?.getAttribute('data-testid')))"""

ITEM_DONE_JS = """(e) => !e.isConnected || (
  e.hasAttribute('data-plot-state')
    ? e.getAttribute('data-plot-state') !== 'loading'
    : !/^Loading/.test(e.innerText.trim()))"""

OBSERVE_JS = """() => ({
  h1s: [...document.querySelectorAll('h1')].map((h) => h.innerText.trim()),
  pageStates: [...document.querySelectorAll('[data-page-state]')]
    .map((e) => e.getAttribute('data-page-state')),
  plotStates: [...document.querySelectorAll('[data-plot-state]')]
    .map((e) => e.getAttribute('data-plot-state')),
  alerts: [...document.querySelectorAll('[role=alert]')]
    .filter((e) => e.offsetParent !== null)
    .map((e) => e.innerText.trim()).filter(Boolean),
  mains: document.querySelectorAll('main').length,
  mainText: ((document.querySelector('main') || document.body).innerText || '')
    .slice(0, 20000),
  path: location.pathname,
  search: location.search,
})"""


def spki_sha256_b64(der_cert: bytes) -> str:
  """Return the base64 SHA-256 of a certificate's SubjectPublicKeyInfo.

  This is the hash format ``--ignore-certificate-errors-spki-list`` takes.

  Args:
    der_cert (bytes): DER-encoded X.509 certificate.

  Returns:
    str: Base64 digest (44 characters).

  Examples:
    >>> len(spki_sha256_b64(der))  # doctest: +SKIP
    44
  """
  from cryptography import x509
  from cryptography.hazmat.primitives import serialization

  cert = x509.load_der_x509_certificate(der_cert)
  spki = cert.public_key().public_bytes(
    serialization.Encoding.DER,
    serialization.PublicFormat.SubjectPublicKeyInfo,
  )
  return base64.b64encode(hashlib.sha256(spki).digest()).decode("ascii")


def verified_peer_der(
  hostname: str,
  *,
  port: int = 443,
  connect_ip: str | None = None,
  ca_file: str | None = None,
  timeout_s: float = 10.0,
) -> bytes:
  """Fetch the server leaf certificate after full chain and name checks.

  Args:
    hostname (str): Public hostname (SNI and the name verified).
    port (int): TLS port.
    connect_ip (str | None): Address to connect to instead of resolving
      ``hostname`` (the proxy-IP fallback).
    ca_file (str | None): CA bundle; the system store when None.
    timeout_s (float): Connect and handshake timeout.

  Returns:
    bytes: DER leaf certificate.

  Raises:
    ssl.SSLError: When the chain or hostname does not verify.
    OSError: When the connection fails.

  Examples:
    >>> verified_peer_der("stats.example")  # doctest: +SKIP
  """
  context = ssl.create_default_context(cafile=ca_file)
  context.minimum_version = ssl.TLSVersion.TLSv1_2
  with socket.create_connection(
    (connect_ip or hostname, port), timeout=timeout_s
  ) as sock:
    with context.wrap_socket(sock, server_hostname=hostname) as tls:
      return tls.getpeercert(binary_form=True)


def launch_args(config: RunConfig, spki_pins: Iterable[str] = ()) -> list[str]:
  """Build the Chromium command-line switches for this run.

  Args:
    config (RunConfig): Run config (``hostname``, ``proxy_ip``).
    spki_pins (Iterable[str]): Verified leaf key hashes to accept (self-test
      ``--ca-file`` only).

  Returns:
    list[str]: Switches for ``chromium.launch(args=...)``.

  Examples:
    >>> class C:
    ...   hostname, proxy_ip = "stats.example", "10.89.0.5"
    >>> launch_args(C())
    ['--host-resolver-rules=MAP stats.example 10.89.0.5']
  """
  args: list[str] = []
  if config.proxy_ip:
    args.append(
      f"--host-resolver-rules=MAP {config.hostname} {config.proxy_ip}"
    )
  pins = [p for p in spki_pins if p]
  if pins:
    args.append("--ignore-certificate-errors-spki-list=" + ",".join(pins))
  return args


def _same_site(cookie: Any) -> str:
  """Map a ``http.cookiejar`` cookie's SameSite attribute to Playwright's.

  Args:
    cookie (http.cookiejar.Cookie): Cookie from a ``requests`` jar.

  Returns:
    str: ``Strict``, ``Lax`` or ``None`` (``Lax`` when unset, the browser
    default).

  Examples:
    >>> import http.cookiejar
    >>> c = http.cookiejar.Cookie(
    ...   0,
    ...   "a",
    ...   "b",
    ...   None,
    ...   False,
    ...   "h",
    ...   False,
    ...   False,
    ...   "/",
    ...   True,
    ...   True,
    ...   None,
    ...   False,
    ...   None,
    ...   None,
    ...   {"SameSite": "strict"},
    ... )
    >>> _same_site(c)
    'Strict'
  """
  raw = ""
  for key, value in (getattr(cookie, "_rest", None) or {}).items():
    if key.lower() == "samesite":
      raw = (value or "").strip().lower()
  return {"strict": "Strict", "none": "None"}.get(raw, "Lax")


def _http_only(cookie: Any) -> bool:
  """Say whether a jar cookie carried the HttpOnly attribute.

  Args:
    cookie (http.cookiejar.Cookie): Cookie from a ``requests`` jar.

  Returns:
    bool: True when ``HttpOnly`` was set.

  Examples:
    >>> import http.cookiejar
    >>> c = http.cookiejar.Cookie(
    ...   0,
    ...   "a",
    ...   "b",
    ...   None,
    ...   False,
    ...   "h",
    ...   False,
    ...   False,
    ...   "/",
    ...   True,
    ...   True,
    ...   None,
    ...   False,
    ...   None,
    ...   None,
    ...   {"HttpOnly": None},
    ... )
    >>> _http_only(c)
    True
  """
  return any(
    key.lower() == "httponly" for key in (getattr(cookie, "_rest", None) or {})
  )


def cookies_for_browser(
  jar: CookieJar, hostname: str, *, sessionid: str | None = None
) -> list[dict]:
  """Convert a role's ``requests`` jar into Playwright ``add_cookies`` dicts.

  Only cookies whose domain matches ``hostname`` are copied. When
  ``sessionid`` is given and the jar has no ``sessionid`` cookie, one is
  added (the pasted OAuth session).

  Args:
    jar (CookieJar): Role jar (``RoleClient.session.cookies``).
    hostname (str): Site hostname.
    sessionid (str | None): Pasted session id for the ``oauth`` role.

  Returns:
    list[dict]: Cookie dicts with ``name``, ``value``, ``domain``,
    ``path``, ``secure``, ``httpOnly``, ``sameSite`` and ``expires``.

  Examples:
    >>> import requests
    >>> jar = requests.cookies.RequestsCookieJar()
    >>> jar.set("sessionid", "s1", domain="stats.example", path="/")
    ... # doctest: +ELLIPSIS
    Cookie(...)
    >>> [c["name"] for c in cookies_for_browser(jar, "stats.example")]
    ['sessionid']
  """
  host = hostname.lower()
  out: list[dict] = []
  for cookie in jar:
    domain = (cookie.domain or "").lower()
    bare = domain.lstrip(".")
    if not (bare == host or (domain.startswith(".") and host.endswith(domain))):
      continue
    out.append(
      {
        "name": cookie.name,
        "value": cookie.value or "",
        "domain": domain if domain.startswith(".") else host,
        "path": cookie.path or "/",
        "secure": bool(cookie.secure),
        "httpOnly": _http_only(cookie),
        "sameSite": _same_site(cookie),
        "expires": float(cookie.expires) if cookie.expires else -1,
      }
    )
  if sessionid and not any(c["name"] == "sessionid" for c in out):
    out.append(
      {
        "name": "sessionid",
        "value": sessionid,
        "domain": host,
        "path": "/",
        "secure": True,
        "httpOnly": True,
        "sameSite": "Lax",
        "expires": -1,
      }
    )
  return out


def console_problem(text: str) -> str | None:
  """Classify one console error line.

  Args:
    text (str): Console message text.

  Returns:
    str | None: ``csp`` for a CSP block line, ``error`` for any other
    line not in ``CONSOLE_ALLOW``, None for an allowed line.

  Examples:
    >>> console_problem("Refused to execute inline script because ...")
    'csp'
    >>> console_problem(
    ...   "Executing inline script violates the following "
    ...   "Content Security Policy directive 'script-src 'self''."
    ... )
    'csp'
    >>> console_problem(
    ...   "Failed to load resource: the server responded "
    ...   "with a status of 401 ()"
    ... ) is None
    True
    >>> console_problem("TypeError: x is undefined")
    'error'
  """
  if REFUSED_RE.search(text):
    return "csp"
  if any(p.search(text) for p in CONSOLE_ALLOW):
    return None
  return "error"


def combine_page_states(
  states: Iterable[str | None], done_states: Iterable[str]
) -> str | None:
  """Reduce every ``data-page-state`` value on a page to one state.

  Args:
    states (Iterable[str | None]): Attribute values in document order.
    done_states (Iterable[str]): States that end the wait
      (``page_map.ready_signal.done_states``).

  Returns:
    str | None: None without states; ``error`` when any is ``error``;
    ``loading`` while any is not done; else ``empty`` when any is
    ``empty``, otherwise ``ready``.

  Examples:
    >>> combine_page_states(["ready", "empty"], ["ready", "empty", "error"])
    'empty'
    >>> combine_page_states(["loading", "ready"], ["ready", "error"])
    'loading'
    >>> combine_page_states([], ["ready"]) is None
    True
  """
  values = [s or "" for s in states]
  if not values:
    return None
  done = set(done_states)
  if "error" in values:
    return "error"
  if any(v not in done for v in values):
    return "loading"
  return "empty" if "empty" in values else "ready"


def combine_plot_states(states: Iterable[str | None]) -> str:
  """Reduce every ``data-plot-state`` value on a page to one state.

  Args:
    states (Iterable[str | None]): Attribute values.

  Returns:
    str: ``none`` (no plots), ``error``, ``loading``, ``unavailable`` (some
    plot reported a reason) or ``rendered``.

  Examples:
    >>> combine_plot_states(["rendered", "unavailable"])
    'unavailable'
    >>> combine_plot_states([])
    'none'
  """
  values = [s or "" for s in states]
  if not values:
    return "none"
  for state in ("error", "loading", "unavailable"):
    if state in values:
      return state
  return "rendered"


@dataclass
class ReadyResult:
  """How a view's readiness was decided.

  Attributes:
    mode (str): ``h7`` (``data-page-state``), ``fallback`` (page_map
      selector, H7 absent), ``terminal`` (an error or not-found h1 showed
      first) or ``timeout``.
    page_state (str | None): Combined H7 state, None without H7.
    elapsed_ms (float): Time from the navigation start.
  """

  mode: str
  page_state: str | None
  elapsed_ms: float

  @property
  def h7_absent(self) -> bool:
    """Say whether the view showed no H7 ready signal.

    Returns:
      bool: True for the ``fallback`` and ``terminal`` modes.

    Examples:
      >>> ReadyResult("fallback", None, 1.0).h7_absent
      True
    """
    return self.mode in ("fallback", "terminal")

  @property
  def ok(self) -> bool:
    """Say whether the view reached a usable ready state.

    Returns:
      bool: False on timeout or an H7 ``error`` / still ``loading`` state.

    Examples:
      >>> ReadyResult("h7", "ready", 1.0).ok
      True
      >>> ReadyResult("h7", "error", 1.0).ok
      False
    """
    if self.mode == "timeout":
      return False
    return self.page_state not in ("error", "loading")


def classify_ready(
  raw: Mapping[str, Any] | None,
  done_states: Iterable[str],
  elapsed_ms: float,
) -> ReadyResult:
  """Turn the result of the ready wait into a ``ReadyResult``.

  Args:
    raw (Mapping[str, Any] | None): ``{"mode", "states"}`` from
      ``READY_JS`` / ``DONE_JS``, or None when the wait timed out.
    done_states (Iterable[str]): ``page_map.ready_signal.done_states``.
    elapsed_ms (float): Time since the navigation started.

  Returns:
    ReadyResult: The decision.

  Examples:
    >>> classify_ready({"mode": "h7", "states": ["ready"]}, ["ready"], 5).mode
    'h7'
    >>> classify_ready(None, ["ready"], 5).mode
    'timeout'
    >>> classify_ready({"mode": "fallback", "states": []}, [], 5).h7_absent
    True
  """
  if raw is None:
    return ReadyResult("timeout", None, elapsed_ms)
  mode = str(raw.get("mode") or "timeout")
  state = combine_page_states(raw.get("states") or [], done_states)
  return ReadyResult(mode, state, elapsed_ms)


def is_same_origin(url: str, origin_host: str) -> bool:
  """Say whether a request URL targets the site itself.

  Args:
    url (str): Request URL.
    origin_host (str): Site hostname.

  Returns:
    bool: True for the site host and for ``data:`` / ``blob:`` /
    ``about:`` URLs, which never leave the browser.

  Examples:
    >>> is_same_origin("https://stats.example/static/a.js", "stats.example")
    True
    >>> is_same_origin("https://cdn.jsdelivr.net/x.js", "stats.example")
    False
  """
  if url.startswith(("data:", "blob:", "about:")):
    return True
  return (urlsplit(url).hostname or "").lower() == origin_host.lower()


def subrequest_problems(
  records: Iterable[Mapping[str, Any]],
  origin_host: str,
  expected: Mapping[str, Iterable[int]] | None = None,
) -> list[dict]:
  """Pick the sub-requests of a page that indicate a defect.

  Args:
    records (Iterable[Mapping[str, Any]]): ``{"url", "status", "failure",
      "method", "type", "request_id"}`` per request; ``status`` is None
      for a request that failed before a response.
    origin_host (str): Site hostname.
    expected (Mapping[str, Iterable[int]] | None): Path prefix to statuses
      that are expected for this visit (``{"/api/session/": [401]}``).

  Returns:
    list[dict]: The record plus ``problem`` (``third-party``, ``failed``,
    ``http-5xx`` or ``http-4xx``). Aborted requests (``net::ERR_ABORTED``,
    a navigation or React cancel) are not problems.

  Examples:
    >>> subrequest_problems(
    ...   [{"url": "https://h/api/x/", "status": 500, "failure": None}], "h"
    ... )[0]["problem"]
    'http-5xx'
    >>> subrequest_problems(
    ...   [{"url": "https://h/api/session/", "status": 401}],
    ...   "h",
    ...   {"/api/session/": [401]},
    ... )
    []
  """
  allowed = {k: set(v) for k, v in (expected or {}).items()}
  out: list[dict] = []
  for rec in records:
    url = str(rec.get("url") or "")
    status = rec.get("status")
    failure = rec.get("failure")
    path = urlsplit(url).path
    if not is_same_origin(url, origin_host):
      problem = "third-party"
    elif status is None:
      if failure and "ERR_ABORTED" in str(failure):
        continue
      problem = "failed"
    elif status >= 500:
      problem = "http-5xx"
    elif status >= 400:
      problem = "http-4xx"
    else:
      continue
    if status is not None and any(
      path.startswith(prefix) and status in codes
      for prefix, codes in allowed.items()
    ):
      continue
    out.append({**rec, "problem": problem})
  return out


def safe_artifact_name(*parts: str) -> str:
  """Build a filesystem-safe screenshot basename from labels.

  Args:
    *parts (str): Labels such as role, view and sample index.

  Returns:
    str: Lower-case ``[a-z0-9-]`` name without extension.

  Examples:
    >>> safe_artifact_name("operator", "jobDetail", "tab Metrics")
    'operator-jobdetail-tab-metrics'
  """
  joined = "-".join(parts)
  return re.sub(r"[^a-z0-9]+", "-", joined.lower()).strip("-")[:120] or "page"


@dataclass
class PageRecorder:
  """One open page plus everything recorded while it was open.

  Attributes:
    session (BrowserSession): Owning session.
    role (str): Role whose context opened the page.
    label (str): Human label used for artifacts.
    page (Any): ``playwright.sync_api.Page``.
    requests (list[dict]): ``{"url", "method", "type", "status",
      "failure", "request_id"}`` per finished or failed request.
    api_responses (list[Any]): Playwright responses for same-origin
      ``/api/`` URLs, in arrival order (bodies are read later).
    console_errors (list[str]): Console error lines not allowed.
    refused (list[str]): CSP block console lines (``REFUSED_RE``).
    page_errors (list[str]): Uncaught page exceptions.
    network_ids (set[str]): CDP request ids that got a network response.
    cached_ids (set[str]): CDP request ids served from a browser cache.
    failed_ids (set[str]): CDP request ids that failed without response.
    static_ids (set[str]): CDP request ids under ``UNCHARGED_PATH_PREFIX``
      that reached the network (recorded, never charged).
    started_at (datetime): UTC time the page was opened.
    nav_started (float): ``perf_counter`` at the last ``goto``.
    artifacts (list[str]): Report-relative screenshots taken.
  """

  session: BrowserSession
  role: str
  label: str
  page: Any
  requests: list[dict] = field(default_factory=list)
  api_responses: list[Any] = field(default_factory=list)
  console_errors: list[str] = field(default_factory=list)
  refused: list[str] = field(default_factory=list)
  page_errors: list[str] = field(default_factory=list)
  network_ids: set[str] = field(default_factory=set)
  cached_ids: set[str] = field(default_factory=set)
  failed_ids: set[str] = field(default_factory=set)
  static_ids: set[str] = field(default_factory=set)
  started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
  nav_started: float = field(default_factory=time.perf_counter)
  artifacts: list[str] = field(default_factory=list)

  def attach(self) -> None:
    """Subscribe to the page and CDP events that feed the records.

    Returns:
      None

    Examples:
      >>> rec.attach()  # doctest: +SKIP
    """
    page = self.page
    host = self.session.config.hostname
    page.on("console", self._on_console)
    page.on("pageerror", lambda exc: self.page_errors.append(str(exc)[:500]))
    page.on("response", lambda resp: self._on_response(resp, host))
    page.on("requestfailed", self._on_failed)
    cdp = page.context.new_cdp_session(page)
    cdp.on("Network.responseReceived", self._on_cdp_response)
    cdp.on(
      "Network.requestServedFromCache",
      lambda ev: self.cached_ids.add(ev.get("requestId", "")),
    )
    cdp.on("Network.loadingFailed", self._on_cdp_failed)
    cdp.send("Network.enable")

  def _on_console(self, msg: Any) -> None:
    """Record a console error or CSP refusal line.

    Args:
      msg (Any): ``playwright.sync_api.ConsoleMessage``.

    Returns:
      None

    Examples:
      >>> rec._on_console(msg)  # doctest: +SKIP
    """
    if msg.type not in ("error", "warning"):
      return
    text = msg.text[:500]
    kind = console_problem(text)
    if kind == "csp":
      self.refused.append(text)
    elif kind == "error" and msg.type == "error":
      self.console_errors.append(text)

  def _on_response(self, resp: Any, host: str) -> None:
    """Record a response status; keep same-origin ``/api/`` responses.

    Args:
      resp (Any): ``playwright.sync_api.Response``.
      host (str): Site hostname.

    Returns:
      None

    Examples:
      >>> rec._on_response(resp, "stats.example")  # doctest: +SKIP
    """
    req = resp.request
    url = resp.url
    self.requests.append(
      {
        "url": url,
        "method": req.method,
        "type": req.resource_type,
        "status": resp.status,
        "failure": None,
        "request_id": resp.headers.get("x-request-id"),
      }
    )
    if is_same_origin(url, host) and urlsplit(url).path.startswith("/api/"):
      self.api_responses.append(resp)

  def _on_failed(self, req: Any) -> None:
    """Record a request that failed before any response arrived.

    Args:
      req (Any): ``playwright.sync_api.Request``.

    Returns:
      None

    Examples:
      >>> rec._on_failed(req)  # doctest: +SKIP
    """
    self.requests.append(
      {
        "url": req.url,
        "method": req.method,
        "type": req.resource_type,
        "status": None,
        "failure": req.failure,
        "request_id": None,
      }
    )

  def _on_cdp_response(self, event: Mapping[str, Any]) -> None:
    """Note a CDP response that came from the network, not a cache.

    Args:
      event (Mapping[str, Any]): ``Network.responseReceived`` params.

    Returns:
      None

    Examples:
      >>> rec._on_cdp_response({"requestId": "1", "response": {}})
      ... # doctest: +SKIP
    """
    resp = event.get("response") or {}
    url = str(resp.get("url") or "")
    if url.startswith(("data:", "blob:")):
      return
    if resp.get("fromDiskCache") or resp.get("fromPrefetchCache"):
      self.cached_ids.add(event.get("requestId", ""))
      return
    if urlsplit(url).path.startswith(UNCHARGED_PATH_PREFIX):
      self.static_ids.add(event.get("requestId", ""))
    self.network_ids.add(event.get("requestId", ""))

  def _on_cdp_failed(self, event: Mapping[str, Any]) -> None:
    """Note a CDP request that failed without being cancelled.

    Args:
      event (Mapping[str, Any]): ``Network.loadingFailed`` params.

    Returns:
      None

    Examples:
      >>> rec._on_cdp_failed({"requestId": "1", "canceled": False})
      ... # doctest: +SKIP
    """
    if not event.get("canceled"):
      self.failed_ids.add(event.get("requestId", ""))

  def network_count(self) -> int:
    """Return how many requests of this page count against the cap.

    Returns:
      int: Network responses plus uncancelled failures, minus cache hits
        and ``UNCHARGED_PATH_PREFIX`` responses.

    Examples:
      >>> rec.network_count()  # doctest: +SKIP
      12
    """
    hit = (
      (self.network_ids | self.failed_ids) - self.cached_ids - self.static_ids
    )
    return len(hit)

  def goto(self, path: str) -> int | None:
    """Navigate to a site path and return the document status.

    Args:
      path (str): Site path such as ``/machine/``.

    Returns:
      int | None: HTTP status of the document, None when Playwright
      returned no response.

    Raises:
      playwright.sync_api.Error: On a navigation failure (TLS included).

    Examples:
      >>> rec.goto("/machine/")  # doctest: +SKIP
      200
    """
    self.nav_started = time.perf_counter()
    resp = self.page.goto(
      self.session.url_for(path),
      wait_until="domcontentloaded",
      timeout=NAV_TIMEOUT_MS,
    )
    return resp.status if resp is not None else None

  def elapsed_ms(self) -> float:
    """Return milliseconds since the last ``goto`` started.

    Returns:
      float: Elapsed time, one decimal.

    Examples:
      >>> rec.elapsed_ms()  # doctest: +SKIP
    """
    return round((time.perf_counter() - self.nav_started) * 1000.0, 1)

  def wait_ready(self, page_map: Mapping[str, Any], view: str) -> ReadyResult:
    """Wait for the view's ready signal (H7 first, page_map fallback).

    A view expected to be disabled in production is also ready once a
    visible alert (its disabled banner) shows.

    Args:
      page_map (Mapping[str, Any]): Parsed ``page_map.json``.
      view (str): View name.

    Returns:
      ReadyResult: Decision and elapsed time since ``goto``.

    Examples:
      >>> rec.wait_ready(ctx.page_map, "search").mode  # doctest: +SKIP
      'h7'
    """
    signal = page_map.get("ready_signal", {})
    done = list(signal.get("done_states", ["ready", "empty", "error"]))
    cfg = page_map["views"][view]
    fallback = (cfg.get("ready") or {}).get("fallback_selector") or "main h1"
    if cfg.get("expect") == "disabled_in_production":
      fallback += ", [role=alert]"
    terminal = [*page_map.get("error_h1", []), page_map.get("not_found_h1", "")]
    raw = wait_js(self.page, READY_JS, [fallback, terminal], READY_TIMEOUT_MS)
    if raw is not None and raw.get("mode") == "h7":
      states = wait_js(self.page, DONE_JS, done, READY_TIMEOUT_MS)
      raw = {"mode": "h7", "states": states} if states is not None else None
    if raw is not None and raw.get("mode") == "fallback":
      self.settle()
    return classify_ready(raw, done, self.elapsed_ms())

  def settle(
    self, timeout_ms: int = SETTLE_TIMEOUT_MS, skip: Iterable[str] = ()
  ) -> bool:
    """Wait until no loading status, page, section or plot state remains.

    Lazy cards and Bokeh embeds deferred until visible stay ``loading`` off
    screen, so the first pending item (``PENDING_SELECTOR``) is scrolled
    into view and waited on, then the next, up to ``REVEAL_ITEMS_MAX``
    items: every card of a long lazy list is loaded and graded, and an item
    that stays loading in view ends the walk. Items inside the ``skip``
    sections are neither waited on nor counted.

    Args:
      timeout_ms (int): Upper bound per item and for the final wait.
      skip (Iterable[str]): ``data-testid`` of sections already reported as
        stuck.

    Returns:
      bool: False when something was still loading at the timeout.

    Examples:
      >>> rec.settle()  # doctest: +SKIP
      True
    """
    skip = list(skip)
    pending = self.page.locator(PENDING_SELECTOR)
    for _ in range(REVEAL_ITEMS_MAX):
      index = pending.evaluate_all(FIRST_LIVE_JS, skip)
      if index < 0:
        break
      try:
        item = pending.nth(index).element_handle(timeout=1_000)
      except Exception:  # replaced between the index and the lookup
        continue
      with contextlib.suppress(Exception):
        item.scroll_into_view_if_needed(timeout=5_000)
      if wait_js(self.page, ITEM_DONE_JS, item, timeout_ms) is None:
        return False
    return wait_js(self.page, SETTLE_JS, skip, timeout_ms) is not None

  def observe(self) -> dict:
    """Return h1s, page and plot states, visible alerts and main text.

    Returns:
      dict: Result of ``OBSERVE_JS``.

    Examples:
      >>> rec.observe()["h1s"]  # doctest: +SKIP
      ['Browse jobs by time']
    """
    return self.page.evaluate(OBSERVE_JS)

  def collect(self) -> dict:
    """Read the init-script record: CSP violations and web vitals.

    Returns:
      dict: ``{"csp": [...], "lcp", "cls", "longTasks", "longTaskMs"}``;
      empty values when the page has no record (navigation error page).

    Examples:
      >>> rec.collect()["cls"]  # doctest: +SKIP
      0.0
    """
    try:
      data = self.page.evaluate("() => window.__hpcSmoke || null")
    except Exception:  # page crashed or navigated away mid-evaluate
      data = None
    return data or {
      "csp": [],
      "lcp": None,
      "cls": 0,
      "longTasks": 0,
      "longTaskMs": 0,
    }

  def api_json(
    self, path_re: str, *, first: bool = False
  ) -> tuple[str, int, Any] | None:
    """Return the last (or first) recorded ``/api/`` response that matches.

    A response whose body is no longer readable (the page navigated away
    after it arrived) is passed over for the next match, so a client-side
    redirect does not hide the response the view actually renders.

    Args:
      path_re (str): Regex matched against the URL path with ``fullmatch``.
      first (bool): Take the earliest match (a page's initial bundle
        request) instead of the latest.

    Returns:
      tuple[str, int, Any] | None: ``(url, status, json)``; ``json`` is None
      when no matching body is readable JSON; None when nothing matched.

    Examples:
      >>> rec.api_json(r"/api/jobs/")  # doctest: +SKIP
    """
    pattern = re.compile(path_re)
    ordered = self.api_responses if first else reversed(self.api_responses)
    fallback = None
    for resp in ordered:
      if not pattern.fullmatch(urlsplit(resp.url).path):
        continue
      try:
        return resp.url, resp.status, resp.json()
      except Exception:  # body gone or not JSON; the status still counts
        fallback = fallback or (resp.url, resp.status, None)
    return fallback

  def screenshot(self, *parts: str) -> str | None:
    """Save a viewport screenshot under ``report_dir/artifacts``.

    Args:
      *parts (str): Labels for the file name.

    Returns:
      str | None: Report-relative path, None when the capture failed.

    Examples:
      >>> rec.screenshot("operator", "search")  # doctest: +SKIP
      'artifacts/operator-search.png'
    """
    rel = f"{ARTIFACTS_DIR}/{safe_artifact_name(*parts)}.png"
    target = Path(self.session.config.report_dir) / rel
    try:
      target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
      self.page.screenshot(path=str(target), timeout=15_000)
    except Exception:  # a failed capture must not fail the check
      return None
    if rel not in self.artifacts:
      self.artifacts.append(rel)
    return rel


def wait_js(page: Any, js: str, arg: Any, timeout_ms: int) -> Any:
  """Poll a page function until it returns a truthy value.

  Args:
    page (Any): ``playwright.sync_api.Page``.
    js (str): Page function source.
    arg (Any): JSON-serialisable argument or element handle.
    timeout_ms (int): Upper bound.

  Returns:
    Any: The function's JSON value, None on timeout.

  Examples:
    >>> wait_js(page, "() => true", None, 1000)  # doctest: +SKIP
    True
  """
  from playwright.sync_api import TimeoutError as PlaywrightTimeout

  try:
    handle = page.wait_for_function(
      js, arg=arg, timeout=timeout_ms, polling=250
    )
  except PlaywrightTimeout:
    return None
  return handle.json_value()


class BrowserSession:
  """The run's headless Chromium plus one browser context per role.

  Attributes:
    ctx (RunContext): Run context (config, secrets, role jars, limiter).
    config (RunConfig): Run configuration.
    _pw (Any): Started ``playwright`` driver, None until launch.
    _browser (Any): ``playwright.sync_api.Browser``.
    _contexts (dict[str, Any]): Browser context per role.
  """

  def __init__(self, ctx: RunContext) -> None:
    """Remember the context; nothing is launched yet.

    Args:
      ctx (RunContext): Run context.

    Returns:
      None

    Examples:
      >>> BrowserSession(ctx)  # doctest: +SKIP
    """
    self.ctx = ctx
    self.config = ctx.config
    self._pw: Any = None
    self._browser: Any = None
    self._contexts: dict[str, Any] = {}

  def url_for(self, path: str) -> str:
    """Resolve a site path against the base URL.

    Args:
      path (str): Absolute URL or site path.

    Returns:
      str: Absolute URL.

    Examples:
      >>> BrowserSession(ctx).url_for("/pub/")  # doctest: +SKIP
      'https://stats.example/pub/'
    """
    if path.startswith(("http://", "https://")):
      return path
    return self.config.base_url.rstrip("/") + "/" + path.lstrip("/")

  def _spki_pins(self) -> list[str]:
    """Verify the server against ``--ca-file`` and return its key pin.

    Returns:
      list[str]: One SPKI hash when ``ca_file`` is set, else empty.

    Raises:
      HarnessError: ``PREFLIGHT-CHROMIUM-CA`` when the chain, hostname or
        connection fails.

    Examples:
      >>> BrowserSession(ctx)._spki_pins()  # doctest: +SKIP
      []
    """
    cfg = self.config
    if not cfg.ca_file:
      return []
    port = urlsplit(cfg.base_url).port or 443
    try:
      der = verified_peer_der(
        cfg.hostname, port=port, connect_ip=cfg.proxy_ip, ca_file=cfg.ca_file
      )
    except (OSError, ssl.SSLError) as exc:
      raise HarnessError(
        "PREFLIGHT-CHROMIUM-CA",
        f"server certificate does not verify against --ca-file: {exc}",
      ) from exc
    return [spki_sha256_b64(der)]

  def launch(self) -> None:
    """Start Playwright and headless Chromium once.

    Returns:
      None

    Raises:
      HarnessError: ``PREFLIGHT-CHROMIUM`` when Playwright or Chromium
        cannot start; ``PREFLIGHT-CHROMIUM-CA`` from ``_spki_pins``.

    Examples:
      >>> BrowserSession(ctx).launch()  # doctest: +SKIP
    """
    if self._browser is not None:
      return
    args = launch_args(self.config, self._spki_pins())
    try:
      from playwright.sync_api import sync_playwright

      self._pw = sync_playwright().start()
      self._browser = self._pw.chromium.launch(headless=True, args=args)
    except Exception as exc:  # any launch failure blocks browser checks
      self.close()
      raise HarnessError(
        "PREFLIGHT-CHROMIUM",
        f"headless Chromium did not launch: {type(exc).__name__}: {exc}",
      ) from exc

  def context_for(self, role: str) -> Any:
    """Return the role's browser context, creating it with the role cookies.

    Args:
      role (str): ``anon``, ``operator``, ``nonstaff`` or ``oauth``.

    Returns:
      Any: ``playwright.sync_api.BrowserContext``.

    Examples:
      >>> BrowserSession(ctx).context_for("anon")  # doctest: +SKIP
    """
    self.launch()
    if role not in self._contexts:
      context = self._browser.new_context(
        ignore_https_errors=False,
        bypass_csp=False,
        viewport=VIEWPORT,
        locale="en-US",
        service_workers="block",
      )
      context.set_default_timeout(NAV_TIMEOUT_MS)
      context.add_init_script(INIT_SCRIPT)
      if role != "anon":
        jar = self.ctx.client_for(role).session.cookies
        sessionid = self.ctx.secrets.sessionid if role == "oauth" else None
        cookies = cookies_for_browser(
          jar, self.config.hostname, sessionid=sessionid
        )
        if cookies:
          context.add_cookies(cookies)
      self._contexts[role] = context
    return self._contexts[role]

  def has_session_cookie(self, role: str) -> bool:
    """Say whether the role's jar carries a session cookie to browse with.

    Args:
      role (str): Role name.

    Returns:
      bool: True for ``anon`` (needs none) and when a ``sessionid`` cookie
      (or the pasted one for ``oauth``) is available.

    Examples:
      >>> BrowserSession(ctx).has_session_cookie("anon")  # doctest: +SKIP
      True
    """
    if role == "anon":
      return True
    if role == "oauth" and self.ctx.secrets.sessionid:
      return True
    jar = self.ctx.client_for(role).session.cookies
    return any(
      c["name"] == "sessionid"
      for c in cookies_for_browser(jar, self.config.hostname)
    )

  @contextlib.contextmanager
  def open_page(self, role: str, label: str) -> Iterator[PageRecorder]:
    """Open a recorded page in the role's context; close and charge it.

    Requests that reached the network are charged to ``ctx.limiter`` when
    the page closes.

    Args:
      role (str): Role name.
      label (str): Human label for artifacts.

    Yields:
      PageRecorder: The open page and its records.

    Raises:
      CapExceeded: Before opening when the cap is used up, or when the
        page's requests exceed it.

    Examples:
      >>> with BrowserSession(ctx).open_page("anon", "pub") as rec:
      ...   rec.goto("/pub/")  # doctest: +SKIP
    """
    if self.ctx.limiter.remaining <= 0:
      raise CapExceeded("request cap reached before opening a page")
    page = self.context_for(role).new_page()
    rec = PageRecorder(self, role, label, page)
    try:
      rec.attach()
      yield rec
    finally:
      count = rec.network_count()
      with contextlib.suppress(Exception):
        page.close()
      self.ctx.limiter.charge(count)

  def close(self) -> None:
    """Close every context, the browser and the driver (idempotent).

    Returns:
      None

    Examples:
      >>> BrowserSession(ctx).close()
      ... # doctest: +SKIP
    """
    contexts, self._contexts = list(self._contexts.values()), {}
    browser, self._browser = self._browser, None
    driver, self._pw = self._pw, None
    try:
      for context in contexts:
        with contextlib.suppress(Exception):
          context.close()
      if browser is not None:
        browser.close()
    finally:
      if driver is not None:
        driver.stop()


def session(ctx: RunContext) -> BrowserSession:
  """Return the run's ``BrowserSession``, launching Chromium on first use.

  Preflight calls this to prove Chromium starts; checks call it to browse.

  Args:
    ctx (RunContext): Run context; ``ctx.browser`` caches the session.

  Returns:
    BrowserSession: The launched session.

  Raises:
    HarnessError: ``PREFLIGHT-CHROMIUM`` / ``PREFLIGHT-CHROMIUM-CA`` when
      the browser cannot start.

  Examples:
    >>> session(ctx).context_for("anon")  # doctest: +SKIP
  """
  if ctx.browser is None:
    ctx.browser = BrowserSession(ctx)
  ctx.browser.launch()
  return ctx.browser


def close(ctx: RunContext) -> None:
  """Close the run's browser session, if any (idempotent).

  Called by ``site_smoke.cli`` in its ``finally`` block.

  Args:
    ctx (RunContext): Run context.

  Returns:
    None

  Examples:
    >>> close(ctx)  # doctest: +SKIP
  """
  browser, ctx.browser = ctx.browser, None
  if browser is not None:
    browser.close()


def iter_tabs(rec: PageRecorder, limit: int = 20) -> Iterator[tuple[str, bool]]:
  """Click every enabled ``[role=tab]`` inside ``main`` and settle each.

  Args:
    rec (PageRecorder): Page whose tabs to walk.
    limit (int): Maximum tabs clicked.

  Yields:
    tuple[str, bool]: ``(tab name, settled)`` after each click; ``settled``
    is False when the tab was still loading at ``SETTLE_TIMEOUT_MS``.

  Examples:
    >>> [name for name, _ in iter_tabs(rec)]  # doctest: +SKIP
    ['Metrics', 'Summary plots']
  """
  tabs = rec.page.locator(TAB_SELECTOR)
  for index in range(min(tabs.count(), limit)):
    tab = tabs.nth(index)
    name = (tab.inner_text() or "").strip() or f"tab {index + 1}"
    tab.click()
    wait_js(
      rec.page,
      "([sel, i]) => document.querySelectorAll(sel)[i]"
      "?.getAttribute('aria-selected') === 'true'",
      [TAB_SELECTOR, index],
      SETTLE_TIMEOUT_MS,
    )
    yield name, rec.settle()


@dataclass(frozen=True)
class SectionSettle:
  """Outcome of one expanded ``data-section-state`` section.

  Attributes:
    state (str): Final ``data-section-state`` (``ready``, ``error``, or
      still ``loading`` / ``collapsed`` when the wait ran out).
    elapsed_ms (int): From the clicks to the first poll that saw the final
      state, or to the last poll while the section was still pending.
    bound_ms (int): How long the section was waited on.
  """

  state: str
  elapsed_ms: int
  bound_ms: int


def expand_sections(
  rec: PageRecorder,
  bounds_ms: Mapping[str, int] | None = None,
  clock: Callable[[], float] = time.monotonic,
) -> dict[str, SectionSettle]:
  """Expand every collapsed ``data-section-state`` section and let it load.

  Clicks the first button (the disclosure trigger) of each section whose
  state is ``collapsed``, all together, then polls every
  ``SECTION_POLL_MS`` until each section is settled or past its own bound:
  ``bounds_ms`` by ``data-testid``, ``SETTLE_TIMEOUT_MS`` for the rest. A
  slow section therefore gets the time its server may take, and the others
  are not held to it.

  Args:
    rec (PageRecorder): Page to expand.
    bounds_ms (Mapping[str, int] | None): Wait per section ``data-testid``.
    clock (Callable[[], float]): Monotonic seconds (tests pass a fake).

  Returns:
    dict[str, SectionSettle]: Section ``data-testid`` to its final state,
    settle time and bound.

  Examples:
    >>> expand_sections(rec)["x-section"].state  # doctest: +SKIP
    'ready'
  """
  bounds_ms = bounds_ms or {}
  collapsed = rec.page.locator(
    "main [data-section-state=collapsed] button:not([disabled])"
  )
  start = clock()
  for _ in range(collapsed.count()):
    if collapsed.count() == 0:
      break
    collapsed.first.click()
  settled: dict[str, SectionSettle] = {}
  while True:
    elapsed_ms = int((clock() - start) * 1000)
    waiting = False
    for testid, (state, pending) in rec.page.evaluate(SECTIONS_JS).items():
      bound = bounds_ms.get(testid, SETTLE_TIMEOUT_MS)
      prev = settled.get(testid)
      if pending or prev is None or prev.state != state:
        settled[testid] = SectionSettle(state, elapsed_ms, bound)
      waiting = waiting or (pending and elapsed_ms < bound)
    if not waiting:
      return settled
    rec.page.wait_for_timeout(SECTION_POLL_MS)
