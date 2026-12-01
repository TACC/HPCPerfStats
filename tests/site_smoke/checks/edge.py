"""Edge checks: what nginx and TLS actually serve on the public hostname.

Every check talks to the real front door (``https://<server>``, or the
proxy IP with the real hostname kept for SNI and Host when preflight fell
back), so it sees nginx, the TLS certificate and the deployed SPA tree.

Attributes:
  HSTS_MIN_MAX_AGE (int): Smallest acceptable HSTS ``max-age`` (seconds).
  REFERRER_POLICIES (frozenset[str]): Acceptable ``Referrer-Policy``
    values.
  FRAME_OPTIONS (frozenset[str]): Acceptable ``X-Frame-Options`` values.
  TLS_WARN_DAYS (int): Certificate lifetime left below which to warn.
  COOKIE_EXPECT (dict[str, dict[str, Any]]): Required flags per cookie;
    other cookies need ``Secure`` and a ``SameSite`` value.
  COOKIES_SIDE_EFFECT (str): Report-header line for the session row that
    ``EDGE-COOKIES`` creates.
  EDGE_DOCS (tuple[tuple[str, str], ...]): ``(path, kind)`` documents whose
    headers ``EDGE-HEADERS`` checks.
  SHELL_PATHS (tuple[str, ...]): SPA shells whose assets are checked.
  NEXT_PREFIX (str): URL prefix of the Next static export assets.
  CHUNK_CRAWL_MAX (dict[str, int]): Extra lazy chunks fetched per tier
    while looking for the Bokeh vendor file name.
  CONTENT_TYPES (dict[str, tuple[str, ...]]): Accepted media types by
    asset suffix.
  REQUEST_ID_RE (re.Pattern[str]): nginx ``$request_id`` shape.
  _INLINE_SCRIPT_RE (re.Pattern[str]): Inline ``<script>`` without
    ``src`` (same pattern ``copy-next-export.mjs`` hashes).
  _META_CSP_RE (re.Pattern[str]): ``<meta http-equiv=CSP>`` tag.
  _ATTR_ASSET_RE (re.Pattern[str]): ``src``/``href`` asset under
    ``NEXT_PREFIX``.
  _BARE_CHUNK_RE (re.Pattern[str]): Prefix-relative chunk names inside
    inline scripts and chunk bodies.
  _BOKEH_RE (re.Pattern[str]): Hashed Bokeh vendor file name.
  _COOKIE_SPLIT_RE (re.Pattern[str]): Boundary between cookies in a
    folded ``Set-Cookie`` header.
"""

from __future__ import annotations

import base64
import hashlib
import html
import re
import socket
import ssl
from collections.abc import Iterable, Iterator, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from site_smoke.client import RoleClient, SmokeResponse
from site_smoke.finding import BODY_EXCERPT_MAX, Finding, log_window_around
from site_smoke.registry import check

if TYPE_CHECKING:
  from site_smoke.config import RunContext

HSTS_MIN_MAX_AGE = 31_536_000
REFERRER_POLICIES = frozenset(
  {
    "same-origin",
    "strict-origin",
    "strict-origin-when-cross-origin",
    "no-referrer",
  }
)
FRAME_OPTIONS = frozenset({"sameorigin", "deny"})
TLS_WARN_DAYS = 21
COOKIE_EXPECT: dict[str, dict[str, Any]] = {
  "sessionid": {"secure": True, "httponly": True, "samesite": "lax"},
  "csrftoken": {"secure": True, "samesite": "lax"},
}
COOKIES_SIDE_EFFECT = (
  "EDGE-COOKIES: GET /login/ in a throwaway jar creates one anonymous "
  "session row (OAuth state)"
)
EDGE_DOCS = (
  ("/machine/", "spa"),
  ("/pub/", "spa"),
  ("/api/pub/cluster-dashboard/", "api"),
  ("/login_prompt", "html"),
)
SHELL_PATHS = ("/machine/", "/pub/")
NEXT_PREFIX = "/static/frontend/_next/"
CHUNK_CRAWL_MAX = {"smoke": 30, "deep": 60}
CONTENT_TYPES = {
  ".js": ("application/javascript", "text/javascript"),
  ".mjs": ("application/javascript", "text/javascript"),
  ".css": ("text/css",),
  ".woff2": ("font/woff2",),
  ".woff": ("font/woff", "application/font-woff"),
  ".json": ("application/json",),
  ".svg": ("image/svg+xml",),
  ".png": ("image/png",),
}
REQUEST_ID_RE = re.compile(r"[0-9a-f]{32}")
_INLINE_SCRIPT_RE = re.compile(
  r"<script\b(?![^>]*\bsrc\s*=)[^>]*>(.*?)</script\b[^>]*>",
  re.IGNORECASE | re.DOTALL,
)
_META_CSP_RE = re.compile(
  r"<meta\s+http-equiv=(['\"])Content-Security-Policy\1[^>]*>", re.IGNORECASE
)
_ATTR_ASSET_RE = re.compile(
  r"""\b(?:src|href)\s*=\s*["'](/static/frontend/_next/[^"'?#]+)"""
)
_BARE_CHUNK_RE = re.compile(r"(?<![\w/.-])static/(?:chunks|media|css)/[\w.~-]+")
_BOKEH_RE = re.compile(r"\bbokeh\.([0-9a-f]{16})\.min\.js")
_COOKIE_SPLIT_RE = re.compile(r",\s*(?=[A-Za-z0-9_.-]+=)")


def parse_csp(policy: str | None) -> dict[str, list[str]]:
  """Split a CSP string into directives.

  Args:
    policy (str | None): Policy text.

  Returns:
    dict[str, list[str]]: Lower-case directive name to its source list
    (first occurrence wins, as in browsers).

  Examples:
    >>> parse_csp("default-src 'self'; frame-ancestors 'self'")
    {'default-src': ["'self'"], 'frame-ancestors': ["'self'"]}
  """
  out: dict[str, list[str]] = {}
  for part in (policy or "").split(";"):
    tokens = part.split()
    if tokens and tokens[0].lower() not in out:
      out[tokens[0].lower()] = tokens[1:]
  return out


def hsts_max_age(value: str | None) -> int | None:
  """Return the ``max-age`` of a ``Strict-Transport-Security`` header.

  Args:
    value (str | None): Header value.

  Returns:
    int | None: Seconds, None when absent or malformed.

  Examples:
    >>> hsts_max_age("max-age=31536000; includeSubDomains")
    31536000
    >>> hsts_max_age(None) is None
    True
  """
  match = re.search(r"max-age\s*=\s*\"?(\d+)", value or "", re.IGNORECASE)
  return int(match.group(1)) if match else None


def meta_csp(document: str) -> str | None:
  """Return the policy of the document's ``<meta http-equiv=CSP>`` tag.

  Args:
    document (str): HTML.

  Returns:
    str | None: Unescaped ``content``, None without a meta CSP.

  Examples:
    >>> meta_csp(
    ...   '<head><meta http-equiv="Content-Security-Policy" '
    ...   'content="script-src &#39;self&#39;"></head>'
    ... )
    "script-src 'self'"
  """
  tag = _META_CSP_RE.search(document)
  if not tag:
    return None
  content = re.search(r"""\bcontent\s*=\s*(["'])(.*?)\1""", tag.group(0), re.S)
  return html.unescape(content.group(2)) if content else None


def header_problems(
  headers: Mapping[str, str], kind: str, document: str = ""
) -> list[str]:
  """List the security-header defects of one response.

  Args:
    headers (Mapping[str, str]): Case-insensitive response headers.
    kind (str): ``spa`` (static shell: enforcing CSP in a meta tag, no
      enforcing CSP header, a ``Content-Security-Policy-Report-Only``
      header with ``report-uri`` whose ``script-src`` covers the meta's,
      framing via ``X-Frame-Options``), ``api`` or ``html`` (CSP header
      with ``frame-ancestors``).
    document (str): Body, for the ``spa`` meta CSP.

  Returns:
    list[str]: Human problems; empty when the headers are right.

  Examples:
    >>> ok = {
    ...   "Strict-Transport-Security": "max-age=31536000",
    ...   "X-Content-Type-Options": "nosniff",
    ...   "Referrer-Policy": "same-origin",
    ...   "X-Frame-Options": "SAMEORIGIN",
    ...   "Content-Security-Policy": "default-src 'none'; "
    ...   "frame-ancestors 'self'",
    ... }
    >>> header_problems(ok, "api")
    []
    >>> header_problems({}, "api")[0]
    'Strict-Transport-Security missing'
  """
  out: list[str] = []
  age = hsts_max_age(headers.get("Strict-Transport-Security"))
  if age is None:
    out.append("Strict-Transport-Security missing")
  elif age < HSTS_MIN_MAX_AGE:
    out.append(f"HSTS max-age {age} < {HSTS_MIN_MAX_AGE}")
  if (headers.get("X-Content-Type-Options") or "").lower() != "nosniff":
    out.append("X-Content-Type-Options is not nosniff")
  referrer = (headers.get("Referrer-Policy") or "").lower()
  if referrer not in REFERRER_POLICIES:
    out.append(f"Referrer-Policy {referrer or 'missing'!r}")
  header_csp = headers.get("Content-Security-Policy")
  frame = (headers.get("X-Frame-Options") or "").lower()
  if kind == "spa":
    if header_csp:
      out.append(
        "SPA shell sends an enforcing CSP header (competes with the meta CSP)"
      )
    report_only = parse_csp(headers.get("Content-Security-Policy-Report-Only"))
    if not report_only:
      out.append("SPA shell has no Content-Security-Policy-Report-Only header")
    elif "report-uri" not in report_only:
      out.append("Report-Only CSP has no report-uri")
    policy = parse_csp(meta_csp(document))
    if not policy:
      out.append("SPA shell has no meta Content-Security-Policy")
    elif "'unsafe-inline'" in policy.get("script-src", []):
      out.append("meta CSP script-src allows 'unsafe-inline'")
    stale = set(policy.get("script-src", [])) - set(
      report_only.get("script-src", [])
    )
    if policy and report_only and stale:
      out.append(
        f"Report-Only script-src lacks {len(stale)} meta source(s) "
        "(stale proxy include: restart proxy)"
      )
    if frame not in FRAME_OPTIONS:
      out.append(
        f"X-Frame-Options {frame or 'missing'!r} (a meta CSP cannot carry "
        "frame-ancestors)"
      )
  else:
    policy = parse_csp(header_csp)
    if not policy:
      out.append("Content-Security-Policy header missing")
    elif "frame-ancestors" not in policy:
      out.append("CSP has no frame-ancestors")
  return out


def split_set_cookie(value: str | None) -> list[str]:
  """Split a folded ``Set-Cookie`` header into one string per cookie.

  ``requests`` joins repeated headers with ``", "``; a comma inside an
  ``Expires`` date is not followed by ``name=`` and is kept.

  Args:
    value (str | None): Folded header value.

  Returns:
    list[str]: One ``name=value; attr...`` string per cookie.

  Examples:
    >>> split_set_cookie("a=1; expires=Wed, 09 Jun 2027 10:00:00 GMT, b=2")
    ['a=1; expires=Wed, 09 Jun 2027 10:00:00 GMT', 'b=2']
  """
  return [p.strip() for p in _COOKIE_SPLIT_RE.split(value or "") if p.strip()]


def parse_cookie(raw: str) -> dict[str, Any]:
  """Parse one ``Set-Cookie`` string into its name and flags.

  Args:
    raw (str): ``name=value; Secure; HttpOnly; SameSite=Lax`` ...

  Returns:
    dict[str, Any]: ``name``, ``secure`` (bool), ``httponly`` (bool),
    ``samesite`` (lower case or None), ``deleted`` (bool, Max-Age=0).

  Examples:
    >>> parse_cookie("sessionid=x; HttpOnly; Path=/; SameSite=Lax; Secure")
    {'name': 'sessionid', 'secure': True, 'httponly': True, 'samesite': 'lax', \
'deleted': False}
  """
  parts = [p.strip() for p in raw.split(";")]
  name = parts[0].split("=", 1)[0].strip()
  attrs: dict[str, str] = {}
  for part in parts[1:]:
    key, _, value = part.partition("=")
    attrs[key.strip().lower()] = value.strip()
  return {
    "name": name,
    "secure": "secure" in attrs,
    "httponly": "httponly" in attrs,
    "samesite": (attrs.get("samesite") or "").lower() or None,
    "deleted": attrs.get("max-age") == "0",
  }


def cookie_problems(cookies: Iterable[Mapping[str, Any]]) -> list[str]:
  """List cookie flag defects against ``COOKIE_EXPECT``.

  Deletions (``Max-Age=0``) are skipped; they carry no session.

  Args:
    cookies (Iterable[Mapping[str, Any]]): ``parse_cookie`` results.

  Returns:
    list[str]: Problems; empty when every cookie is flagged as expected.

  Examples:
    >>> cookie_problems(
    ...   [
    ...     {
    ...       "name": "sessionid",
    ...       "secure": True,
    ...       "httponly": False,
    ...       "samesite": "lax",
    ...       "deleted": False,
    ...     }
    ...   ]
    ... )
    ['sessionid: HttpOnly missing']
    >>> cookie_problems(
    ...   [
    ...     {
    ...       "name": "csrftoken",
    ...       "secure": True,
    ...       "httponly": False,
    ...       "samesite": "lax",
    ...       "deleted": False,
    ...     }
    ...   ]
    ... )
    []
  """
  out: list[str] = []
  for cookie in cookies:
    if cookie.get("deleted"):
      continue
    name = cookie["name"]
    want = COOKIE_EXPECT.get(name, {"secure": True})
    if want.get("secure") and not cookie.get("secure"):
      out.append(f"{name}: Secure missing")
    if want.get("httponly") and not cookie.get("httponly"):
      out.append(f"{name}: HttpOnly missing")
    expected_site = want.get("samesite")
    got_site = cookie.get("samesite")
    if expected_site and got_site != expected_site:
      out.append(f"{name}: SameSite {got_site!r} (want {expected_site!r})")
    elif not expected_site and not got_site:
      out.append(f"{name}: SameSite missing")
  return out


def tls_days_left(not_after: datetime, now: datetime) -> float:
  """Return the days until a certificate expires.

  Args:
    not_after (datetime): Certificate ``notAfter`` (aware).
    now (datetime): Current time (aware).

  Returns:
    float: Days left, one decimal (negative when expired).

  Examples:
    >>> tls_days_left(
    ...   datetime(2026, 12, 21, tzinfo=UTC), datetime(2026, 11, 30, tzinfo=UTC)
    ... )
    21.0
  """
  return round((not_after - now).total_seconds() / 86400.0, 1)


def tls_severity(days: float) -> str:
  """Map days of certificate lifetime left to a severity.

  Args:
    days (float): ``tls_days_left`` result.

  Returns:
    str: ``fail`` when expired, ``warn`` below ``TLS_WARN_DAYS``, else
    ``info``.

  Examples:
    >>> tls_severity(20.9), tls_severity(21.0), tls_severity(-1)
    ('warn', 'info', 'fail')
  """
  if days <= 0:
    return "fail"
  return "warn" if days < TLS_WARN_DAYS else "info"


def peer_not_after(
  hostname: str,
  *,
  port: int = 443,
  connect_ip: str | None = None,
  ca_file: str | None = None,
) -> datetime:
  """Read the verified server certificate's ``notAfter``.

  Args:
    hostname (str): Public hostname (SNI and the name verified).
    port (int): TLS port.
    connect_ip (str | None): Address to connect to (proxy-IP fallback).
    ca_file (str | None): CA bundle; the system store when None.

  Returns:
    datetime: Expiry in UTC.

  Raises:
    ssl.SSLError: When the chain or hostname does not verify.
    OSError: When the connection fails.

  Examples:
    >>> peer_not_after("stats.example")  # doctest: +SKIP
  """
  context = ssl.create_default_context(cafile=ca_file)
  context.minimum_version = ssl.TLSVersion.TLSv1_2
  with socket.create_connection(
    (connect_ip or hostname, port), timeout=10
  ) as s:
    with context.wrap_socket(s, server_hostname=hostname) as tls:
      cert = tls.getpeercert()
  stamp = ssl.cert_time_to_seconds(cert["notAfter"])
  return datetime.fromtimestamp(stamp, UTC)


def robots_problems(text: str) -> list[str]:
  """Check the robots.txt body shape (``generate-robots-txt.mjs``).

  Args:
    text (str): Body.

  Returns:
    list[str]: Problems; empty for ``User-agent: *``, ``Allow:`` lines
    including ``/pub/``, then a final ``Disallow: /``.

  Examples:
    >>> robots_problems("User-agent: *\\nAllow: /pub/\\nDisallow: /\\n")
    []
    >>> robots_problems("User-agent: *\\nDisallow: /\\n")
    ['no Allow: /pub/']
  """
  lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
  out: list[str] = []
  if not lines or lines[0] != "User-agent: *":
    out.append("first line is not 'User-agent: *'")
  if "Allow: /pub/" not in lines:
    out.append("no Allow: /pub/")
  if not lines or lines[-1] != "Disallow: /":
    out.append("last line is not 'Disallow: /'")
  return out


def csp_hash(body: str) -> str:
  """Return the CSP source expression for an inline script body.

  Args:
    body (str): Script text between the tags.

  Returns:
    str: ``'sha256-<base64>'`` of the UTF-8 bytes.

  Examples:
    >>> csp_hash("")
    "'sha256-47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU='"
  """
  digest = hashlib.sha256(body.encode("utf-8")).digest()
  return f"'sha256-{base64.b64encode(digest).decode('ascii')}'"


def csp_hash_problems(document: str) -> list[str]:
  """Check that the meta CSP allows every inline script the shell serves.

  Args:
    document (str): Served SPA shell HTML.

  Returns:
    list[str]: Problems: a missing meta CSP, or each inline script whose
    hash is not in ``script-src``.

  Examples:
    >>> body = "<script>a()</script>"
    >>> doc = (
    ...   '<meta http-equiv="Content-Security-Policy" '
    ...   f'content="script-src {csp_hash("a()")}">{body}'
    ... )
    >>> csp_hash_problems(doc)
    []
    >>> csp_hash_problems(doc + "<script>b()</script>")[0].startswith(
    ...   "inline script not allowed"
    ... )
    True
  """
  policy = parse_csp(meta_csp(document))
  if not policy:
    return ["no meta Content-Security-Policy"]
  allowed = set(policy.get("script-src") or policy.get("default-src") or [])
  out: list[str] = []
  for match in _INLINE_SCRIPT_RE.finditer(document):
    digest = csp_hash(match.group(1))
    if digest not in allowed:
      out.append(f"inline script not allowed by meta CSP: {digest}")
  return out


def shell_assets(document: str) -> list[str]:
  """Return every ``_next`` asset path a served shell references.

  Covers ``src``/``href`` attributes and the prefix-relative chunk names
  Turbopack lists inside inline scripts.

  Args:
    document (str): Shell HTML.

  Returns:
    list[str]: Unique site paths in first-seen order.

  Examples:
    >>> shell_assets('<script src="/static/frontend/_next/static/chunks/a.js">'
    ...   '</script><script>x({"otherChunks":["static/chunks/b.js"]})</script>')
    ['/static/frontend/_next/static/chunks/a.js', \
'/static/frontend/_next/static/chunks/b.js']
  """
  found = [m.group(1) for m in _ATTR_ASSET_RE.finditer(document)]
  found += [NEXT_PREFIX + m.group(0) for m in _BARE_CHUNK_RE.finditer(document)]
  return list(dict.fromkeys(found))


def chunk_refs(body: str) -> list[str]:
  """Return the chunk paths a JS chunk body refers to.

  Args:
    body (str): Chunk JavaScript.

  Returns:
    list[str]: Unique ``NEXT_PREFIX`` paths of ``.js`` chunks.

  Examples:
    >>> chunk_refs('t=["static/chunks/0d_1.js"];u="/static/frontend/_next/'
    ...   'static/chunks/x.js"')
    ['/static/frontend/_next/static/chunks/0d_1.js', \
'/static/frontend/_next/static/chunks/x.js']
  """
  bare = [NEXT_PREFIX + m.group(0) for m in _BARE_CHUNK_RE.finditer(body)]
  prefixed = re.findall(r"/static/frontend/_next/static/chunks/[\w.~-]+", body)
  return [p for p in dict.fromkeys(bare + prefixed) if p.endswith(".js")]


def content_type_ok(path: str, content_type: str | None) -> bool:
  """Say whether an asset was served with a media type matching its suffix.

  Args:
    path (str): Asset path.
    content_type (str | None): ``Content-Type`` header.

  Returns:
    bool: True when the suffix is unknown or the type matches.

  Examples:
    >>> content_type_ok("/a.js", "application/javascript; charset=utf-8")
    True
    >>> content_type_ok("/a.css", "text/html")
    False
  """
  suffix = "." + path.rsplit(".", 1)[-1].lower() if "." in path else ""
  allowed = CONTENT_TYPES.get(suffix)
  if allowed is None:
    return True
  media = (content_type or "").split(";")[0].strip().lower()
  return media in allowed


def bokeh_names(bodies: Iterable[str]) -> list[str]:
  """Return the hashed Bokeh vendor file names referenced by JS bodies.

  Args:
    bodies (Iterable[str]): Chunk bodies.

  Returns:
    list[str]: Unique ``bokeh.<16 hex>.min.js`` names.

  Examples:
    >>> bokeh_names(['o="bokeh.3c640e5e2def9252.min.js"'])
    ['bokeh.3c640e5e2def9252.min.js']
  """
  names = [
    f"bokeh.{m.group(1)}.min.js" for b in bodies for m in _BOKEH_RE.finditer(b)
  ]
  return list(dict.fromkeys(names))


def healthz_hidden(status: int, body: str) -> bool:
  """Say whether ``/healthz`` got the nginx catch-all 404, not the app.

  Args:
    status (int): HTTP status.
    body (str): Body.

  Returns:
    bool: True for a 404 whose body is not the app's ``ok``.

  Examples:
    >>> healthz_hidden(404, "<html><center>nginx</center></html>")
    True
    >>> healthz_hidden(200, "ok"), healthz_hidden(404, "ok")
    (False, False)
  """
  return status == 404 and body.strip() != "ok"


def server_timing_ok(value: str | None) -> bool:
  """Say whether a ``Server-Timing`` header carries the app duration.

  Args:
    value (str | None): Header value.

  Returns:
    bool: True when an ``app;dur=<number>`` entry is present.

  Examples:
    >>> server_timing_ok("app;dur=12.3, db;dur=4, cache;desc=miss")
    True
    >>> server_timing_ok("cache;desc=hit")
    False
  """
  return bool(
    re.search(r"(?:^|,)\s*app\s*;[^,]*\bdur\s*=\s*[\d.]+", value or "")
  )


def _edge(
  finding_id: str,
  severity: str,
  message: str,
  resp: SmokeResponse | None = None,
  **kw: Any,
) -> Finding:
  """Build an edge finding, filled from a response when one is given.

  Args:
    finding_id (str): Finding id.
    severity (str): Severity.
    message (str): Message.
    resp (SmokeResponse | None): Response the verdict is about.
    **kw (Any): Extra ``Finding`` fields (``expected``, ``actual``,
      ``covers``, ``suspect_files``, ``tags``, ``url``).

  Returns:
    Finding: ``layer=edge``, ``why_live=edge``, anon role; fail/warn get a
    log window.

  Examples:
    >>> _edge("EDGE-ROBOTS", "info", "ok").layer
    'edge'
  """
  kw.setdefault("suspect_files", ["services-conf/nginx-static-files.conf"])
  if resp is not None:
    kw.setdefault("url", resp.url)
    kw.setdefault("http_status", resp.status)
    kw.setdefault("request_id", resp.request_id)
    kw.setdefault("timing_ms", resp.elapsed_ms)
    if severity in ("fail", "warn"):
      kw.setdefault("body_excerpt", resp.text[:BODY_EXCERPT_MAX])
  finding = Finding(
    id=finding_id,
    severity=severity,
    layer="edge",
    why_live="edge",
    message=message,
    role="anon",
    **kw,
  )
  if severity in ("fail", "warn"):
    started = resp.started_at if resp and resp.started_at else datetime.now(UTC)
    finding.log_window = log_window_around(started)
  return finding


def _throwaway(ctx: RunContext) -> RoleClient:
  """Return a fresh anonymous client whose jar no other check shares.

  Args:
    ctx (RunContext): Run context (config, limiter, test transport).

  Returns:
    RoleClient: Client with an empty jar.

  Examples:
    >>> _throwaway(ctx).role  # doctest: +SKIP
    'anon'
  """
  adapter = ctx.adapter_factory() if ctx.adapter_factory else None
  return RoleClient("anon", ctx.config, ctx.limiter, adapter=adapter)


@check("EDGE-HTTPS-REDIRECT", layer="edge", why_live="edge", order=200)
def edge_https_redirect(ctx: RunContext) -> Iterator[Finding]:
  """Plain HTTP must answer 301 to the same URL over HTTPS.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: ``EDGE-HTTPS-REDIRECT``.

  Examples:
    >>> list(edge_https_redirect(ctx))  # doctest: +SKIP
  """
  base = urlsplit(ctx.config.base_url)
  if base.port not in (None, 443):
    yield _edge(
      "EDGE-HTTPS-REDIRECT",
      "skipped",
      f"base URL uses port {base.port}; the HTTP port is unknown",
    )
    return
  path = "/pub/?hpc_smoke=redirect"
  resp = ctx.client_for("anon").get(f"http://{ctx.config.hostname}{path}")
  want = f"https://{ctx.config.hostname}{path}"
  got = resp.headers.get("Location")
  ok = resp.status == 301 and got == want
  yield _edge(
    "EDGE-HTTPS-REDIRECT",
    "info" if ok else "fail",
    f"http -> {resp.status} {got}",
    resp,
    expected={"status": 301, "location": want},
    actual={"status": resp.status, "location": got},
    suspect_files=["services-conf/nginx.conf"],
  )


@check(
  "EDGE-HEADERS",
  layer="edge",
  why_live="edge",
  covers_routes=("login_prompt", "api/pub/cluster-dashboard/"),
  order=200,
)
def edge_headers(ctx: RunContext) -> Iterator[Finding]:
  """Check HSTS, CSP, nosniff, Referrer-Policy and framing per document kind.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: ``EDGE-HEADERS`` per document.

  Examples:
    >>> list(edge_headers(ctx))  # doctest: +SKIP
  """
  client = ctx.client_for("anon")
  for path, kind in EDGE_DOCS:
    resp = client.get(path, expensive=kind == "api")
    problems = header_problems(resp.headers, kind, resp.text)
    yield _edge(
      "EDGE-HEADERS",
      "fail" if problems else "info",
      f"{kind} {path}: " + ("; ".join(problems) or "headers ok"),
      resp,
      expected=(
        "HSTS, nosniff, Referrer-Policy, CSP with frame-ancestors "
        "(spa: meta CSP + Report-Only header with report-uri)"
      ),
      actual={
        name: resp.headers.get(name)
        for name in (
          "Strict-Transport-Security",
          "X-Content-Type-Options",
          "Referrer-Policy",
          "X-Frame-Options",
          "Content-Security-Policy",
          "Content-Security-Policy-Report-Only",
        )
      },
      suspect_files=[
        "services-conf/nginx-edge-security-headers.inc",
        "services-conf/nginx-static-files.conf",
        "hpcperfstats/site/frontend/scripts/copy-next-export.mjs",
      ],
    )


@check(
  "EDGE-COOKIES",
  layer="edge",
  why_live="edge",
  covers_routes=("login/", "api/session/"),
  order=200,
)
def edge_cookies(ctx: RunContext) -> Iterator[Finding]:
  """Check Secure / HttpOnly / SameSite on the cookies the site sets.

  A throwaway jar requests ``/api/session/`` and ``/login/`` (which starts
  an OAuth flow and sets the session cookie); the redirect is not followed.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: ``EDGE-COOKIES``.

  Examples:
    >>> list(edge_cookies(ctx))  # doctest: +SKIP
  """
  if COOKIES_SIDE_EFFECT not in ctx.side_effects:
    ctx.side_effects.append(COOKIES_SIDE_EFFECT)
  client = _throwaway(ctx)
  try:
    cookies: list[dict[str, Any]] = []
    last: SmokeResponse | None = None
    for path in ("/api/session/", "/login/"):
      last = client.get(path)
      cookies += [
        parse_cookie(raw)
        for raw in split_set_cookie(last.headers.get("Set-Cookie"))
      ]
  finally:
    client.session.close()
  if not cookies:
    yield _edge(
      "EDGE-COOKIES",
      "warn",
      "no Set-Cookie seen on /api/session/ or /login/",
      last,
      suspect_files=["hpcperfstats/site/hpcperfstats_site/settings.py"],
    )
    return
  problems = cookie_problems(cookies)
  yield _edge(
    "EDGE-COOKIES",
    "fail" if problems else "info",
    "; ".join(problems) or f"{len(cookies)} cookie(s) flagged as expected",
    last,
    expected=COOKIE_EXPECT,
    actual=cookies,
    suspect_files=["hpcperfstats/site/hpcperfstats_site/settings.py"],
  )


@check("EDGE-TLS-EXPIRY", layer="edge", why_live="edge", order=200)
def edge_tls_expiry(ctx: RunContext) -> Iterator[Finding]:
  """Warn when the served certificate expires within ``TLS_WARN_DAYS``.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: ``EDGE-TLS-EXPIRY``.

  Examples:
    >>> list(edge_tls_expiry(ctx))  # doctest: +SKIP
  """
  cfg = ctx.config
  port = urlsplit(cfg.base_url).port or 443
  try:
    not_after = peer_not_after(
      cfg.hostname, port=port, connect_ip=cfg.proxy_ip, ca_file=cfg.ca_file
    )
  except (OSError, ssl.SSLError) as exc:
    yield _edge(
      "EDGE-TLS-EXPIRY",
      "fail",
      f"TLS handshake or verification failed: {exc}",
      url=cfg.base_url,
      suspect_files=["services-conf/nginx.conf"],
    )
    return
  days = tls_days_left(not_after, datetime.now(UTC))
  yield _edge(
    "EDGE-TLS-EXPIRY",
    tls_severity(days),
    f"certificate expires in {days} days ({not_after.isoformat()})",
    url=cfg.base_url,
    expected=f">= {TLS_WARN_DAYS} days",
    actual=days,
    suspect_files=["services-conf/nginx.conf"],
  )


@check("EDGE-ROBOTS", layer="edge", why_live="edge", order=200)
def edge_robots(ctx: RunContext) -> Iterator[Finding]:
  """robots.txt is served as text and allows only the public pages.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: ``EDGE-ROBOTS``.

  Examples:
    >>> list(edge_robots(ctx))  # doctest: +SKIP
  """
  resp = ctx.client_for("anon").get("/robots.txt")
  problems = [] if resp.status == 200 else [f"status {resp.status}"]
  if resp.status == 200:
    problems += robots_problems(resp.text)
    if not (resp.headers.get("Content-Type") or "").startswith("text/plain"):
      problems.append(f"Content-Type {resp.headers.get('Content-Type')!r}")
  yield _edge(
    "EDGE-ROBOTS",
    "fail" if problems else "info",
    "; ".join(problems) or "robots.txt ok",
    resp,
    suspect_files=[
      "hpcperfstats/site/frontend/scripts/generate-robots-txt.mjs",
      "services-conf/nginx-static-files.conf",
    ],
  )


@check("EDGE-SPA-CHUNKS", layer="edge", why_live="deploy-skew", order=210)
def edge_spa_chunks(ctx: RunContext) -> Iterator[Finding]:
  """Every shell asset is served; the meta CSP allows the inline scripts;
  Bokeh is loaded under its hashed vendor name.

  Fetches the ``/machine/`` and ``/pub/`` shells, every ``_next`` asset
  they reference, then up to ``CHUNK_CRAWL_MAX[tier]`` lazily loaded
  chunks until the Bokeh vendor name is found.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: ``EDGE-SPA-CHUNKS`` (assets and CSP hashes) and
    ``EDGE-BOKEH-HASHED``.

  Examples:
    >>> list(edge_spa_chunks(ctx))  # doctest: +SKIP
  """
  client = ctx.client_for("anon")
  spa_files = [
    "hpcperfstats/site/frontend/scripts/copy-next-export.mjs",
    "services-conf/nginx-static-files.conf",
  ]
  assets: list[str] = []
  for path in SHELL_PATHS:
    shell = client.get(path)
    problems = [] if shell.status == 200 else [f"status {shell.status}"]
    problems += csp_hash_problems(shell.text)
    yield _edge(
      "EDGE-SPA-CHUNKS",
      "fail" if problems else "info",
      f"shell {path}: " + ("; ".join(problems[:5]) or "meta CSP covers inline"),
      shell,
      actual=problems,
      suspect_files=spa_files,
    )
    assets += shell_assets(shell.text)
  assets = list(dict.fromkeys(assets))
  bodies: dict[str, str] = {}
  bad: list[dict[str, Any]] = []
  for path in assets:
    resp = client.get(path)
    if resp.status != 200 or not content_type_ok(
      path, resp.headers.get("Content-Type")
    ):
      bad.append(
        {
          "path": path,
          "status": resp.status,
          "type": resp.headers.get("Content-Type"),
          "request_id": resp.request_id,
        }
      )
    elif path.endswith(".js"):
      bodies[path] = resp.text
  yield _edge(
    "EDGE-SPA-CHUNKS",
    "fail" if bad else "info",
    f"{len(bad)} of {len(assets)} shell asset(s) not served correctly",
    expected="200 with the suffix's content type",
    actual=bad[:20] or len(assets),
    request_id=next((b["request_id"] for b in bad if b["request_id"]), None),
    suspect_files=spa_files,
  )
  yield from _bokeh_hashed(ctx, client, bodies)


def _bokeh_hashed(
  ctx: RunContext, client: RoleClient, bodies: dict[str, str]
) -> Iterator[Finding]:
  """Find the Bokeh vendor name in the chunks and check both vendor URLs.

  Args:
    ctx (RunContext): Run context (tier for the crawl bound).
    client (RoleClient): Anonymous client.
    bodies (dict[str, str]): Chunk path to body; lazily loaded chunks are
      added while crawling.

  Yields:
    Finding: ``EDGE-BOKEH-HASHED``.

  Examples:
    >>> list(_bokeh_hashed(ctx, client, {}))  # doctest: +SKIP
  """
  budget = CHUNK_CRAWL_MAX.get(ctx.config.tier, 0)
  queue = [p for body in bodies.values() for p in chunk_refs(body)]
  while not bokeh_names(bodies.values()) and queue and budget > 0:
    path = queue.pop(0)
    if path in bodies:
      continue
    budget -= 1
    resp = client.get(path)
    bodies[path] = resp.text if resp.status == 200 else ""
    queue += chunk_refs(bodies[path])
  names = bokeh_names(bodies.values())
  files = [
    "hpcperfstats/site/frontend/scripts/sync-bokeh-vendor.mjs",
    "hpcperfstats/site/frontend/src/config/bokeh-vendor.ts",
  ]
  unhashed = client.get("/static/frontend/vendor/bokeh.min.js")
  problems: list[str] = []
  if unhashed.status != 404:
    problems.append(f"vendor/bokeh.min.js answered {unhashed.status}")
  if len(names) > 1:
    problems.append(f"several Bokeh names referenced: {names}")
  hashed = None
  if names:
    hashed = client.get(f"/static/frontend/vendor/{names[0]}")
    if hashed.status != 200 or not content_type_ok(
      names[0], hashed.headers.get("Content-Type")
    ):
      problems.append(f"{names[0]} answered {hashed.status}")
  severity = "fail" if problems else ("info" if names else "warn")
  message = "; ".join(problems) or (
    f"Bokeh loads as {names[0]}"
    if names
    else "hashed Bokeh name not found in the crawled chunks"
  )
  yield _edge(
    "EDGE-BOKEH-HASHED",
    severity,
    message,
    hashed or unhashed,
    expected="bokeh.<16 hex>.min.js 200; vendor/bokeh.min.js 404",
    actual={"names": names, "unhashed_status": unhashed.status},
    suspect_files=files,
  )


@check(
  "EDGE-HEALTHZ-HIDDEN",
  layer="edge",
  why_live="edge",
  covers_routes=("healthz",),
  order=200,
)
def edge_healthz_hidden(ctx: RunContext) -> Iterator[Finding]:
  """``/healthz`` is internal only: the public edge answers nginx's 404.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: ``EDGE-HEALTHZ-HIDDEN`` per path.

  Examples:
    >>> list(edge_healthz_hidden(ctx))  # doctest: +SKIP
  """
  client = ctx.client_for("anon")
  for path in ("/healthz", "/healthz/"):
    resp = client.get(path)
    ok = healthz_hidden(resp.status, resp.text)
    yield _edge(
      "EDGE-HEALTHZ-HIDDEN",
      "info" if ok else "fail",
      f"{path} -> {resp.status}",
      resp,
      expected="nginx 404",
      actual=resp.status,
    )


@check(
  "EDGE-REQUEST-ID",
  layer="edge",
  why_live="edge",
  covers_routes=("api/session/",),
  order=200,
)
def edge_request_id(ctx: RunContext) -> Iterator[Finding]:
  """Every proxied response carries nginx's ``X-Request-ID``.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: ``EDGE-REQUEST-ID``, or ``H3-ABSENT`` when no response has
    one (request ids not deployed).

  Examples:
    >>> list(edge_request_id(ctx))  # doctest: +SKIP
  """
  client = ctx.client_for("anon")
  seen = {
    path: client.get(path) for path in ("/api/session/", "/pub/", "/nope")
  }
  ids = {path: resp.request_id for path, resp in seen.items()}
  valid = {p: bool(i and REQUEST_ID_RE.fullmatch(i)) for p, i in ids.items()}
  if not any(ids.values()):
    yield _edge(
      "H3-ABSENT",
      "info",
      "no X-Request-ID on any response; logs match by time window only",
      actual=ids,
      suspect_files=["services-conf/nginx-edge-security-headers.inc"],
    )
    return
  missing = sorted(p for p, ok in valid.items() if not ok)
  yield _edge(
    "EDGE-REQUEST-ID",
    "warn" if missing else "info",
    f"X-Request-ID missing or malformed on {missing}"
    if missing
    else "X-Request-ID on every response",
    expected="32 hex characters",
    actual=ids,
    suspect_files=[
      "services-conf/nginx-edge-security-headers.inc",
      "services-conf/nginx-django-proxy-common.inc",
    ],
  )


@check(
  "EDGE-SERVER-TIMING",
  layer="edge",
  why_live="edge",
  covers_routes=("api/pub/cluster-dashboard/",),
  order=200,
)
def edge_server_timing(ctx: RunContext) -> Iterator[Finding]:
  """API responses carry ``Server-Timing`` with the app duration.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: ``EDGE-SERVER-TIMING``, or ``H4-ABSENT`` when no API
    response has the header.

  Examples:
    >>> list(edge_server_timing(ctx))  # doctest: +SKIP
  """
  client = ctx.client_for("anon")
  seen = [
    client.get("/api/session/"),
    client.get("/api/pub/cluster-dashboard/", expensive=True),
  ]
  values = {urlsplit(r.url).path: r.headers.get("Server-Timing") for r in seen}
  if not any(values.values()):
    yield _edge(
      "H4-ABSENT",
      "info",
      "no Server-Timing on API responses; cache hit/miss is inferred",
      seen[-1],
      actual=values,
      suspect_files=["hpcperfstats/site/hpcperfstats_site/middleware.py"],
    )
    return
  bad = sorted(p for p, v in values.items() if not server_timing_ok(v))
  yield _edge(
    "EDGE-SERVER-TIMING",
    "warn" if bad else "info",
    f"Server-Timing without app;dur on {bad}" if bad else "Server-Timing ok",
    seen[-1],
    expected="app;dur=<ms>[, db;dur=<ms>], cache;desc=hit|miss",
    actual=values,
    suspect_files=["hpcperfstats/site/hpcperfstats_site/middleware.py"],
  )
