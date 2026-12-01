"""site_smoke edge checks: header, cookie, TLS, robots, SPA asset predicates.

Pure predicates run on literals; the check bodies run against a scripted
``requests`` transport routed by path (no network).
"""

from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import urlsplit

import pytest

from hpcperfstats.tests.site_smoke_import import FakeAdapter, make_ctx

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke.checks import edge
# isort: on

RID = "0123456789abcdef0123456789abcdef"
EDGE_HEADERS = {
  "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "same-origin",
  "X-Frame-Options": "SAMEORIGIN",
  "X-Request-ID": RID,
}
API_CSP = (
  "default-src 'none'; frame-ancestors 'self'; script-src 'none'; "
  "report-uri /csp-report/;"
)
SPA_RO_CSP = (
  "default-src 'self'; frame-ancestors 'self'; style-src 'self' "
  "'unsafe-inline'; script-src 'self' {digest} 'unsafe-eval'; "
  "report-uri /csp-report/"
)
INLINE = (
  '(globalThis["TURBOPACK"]||[]).push({"otherChunks":["static/chunks/b.js"]})'
)


def _shell(*, inline: str = INLINE, allow: str | None = None) -> str:
  """Build a served SPA shell with a meta CSP hashing ``allow``."""
  digest = edge.csp_hash(inline if allow is None else allow)
  csp = (
    "default-src 'self'; frame-ancestors 'self'; style-src 'self' "
    f"'unsafe-inline'; script-src 'self' {digest} 'unsafe-eval'"
  )
  return (
    '<!DOCTYPE html><html><head><meta http-equiv="Content-Security-Policy" '
    f'content="{csp}"><link rel="stylesheet" '
    'href="/static/frontend/_next/static/chunks/s.css"/>'
    '<script src="/static/frontend/_next/static/chunks/a.js" async=""></script>'
    f'</head><body><main id="main-content"></main><script id="_R_">{inline}'
    "</script></body></html>"
  )


class RoutedAdapter(FakeAdapter):
  """FakeAdapter answering by request path; unknown paths get a 404."""

  def __init__(self, routes):
    super().__init__()
    self.routes = routes

  def send(self, request, **kwargs):
    path = urlsplit(request.url).path
    self.replies = [self.routes.get(path, (404, dict(EDGE_HEADERS), "nginx"))]
    return super().send(request, **kwargs)


def _ctx(tmp_path, routes, **cfg):
  adapter = RoutedAdapter(routes)
  return make_ctx(tmp_path, adapter_factory=lambda: adapter, **cfg), adapter


def _spa_headers(**extra):
  """Edge headers plus the SPA Report-Only CSP covering ``INLINE``."""
  ro = SPA_RO_CSP.format(digest=edge.csp_hash(INLINE))
  return {
    **EDGE_HEADERS,
    "Content-Security-Policy-Report-Only": ro,
    **extra,
  }


def test_header_problems_accepts_edge_headers_per_document_kind():
  api = {**EDGE_HEADERS, "Content-Security-Policy": API_CSP}
  assert edge.header_problems(api, "api") == []
  assert edge.header_problems(_spa_headers(), "spa", _shell()) == []


def test_header_problems_spa_requires_report_only_csp_with_report_uri():
  assert (
    "SPA shell has no Content-Security-Policy-Report-Only header"
    in edge.header_problems(EDGE_HEADERS, "spa", _shell())
  )
  no_uri = _spa_headers(
    **{
      "Content-Security-Policy-Report-Only": (
        f"script-src 'self' {edge.csp_hash(INLINE)} 'unsafe-eval'"
      )
    }
  )
  assert edge.header_problems(no_uri, "spa", _shell()) == [
    "Report-Only CSP has no report-uri"
  ]


def test_header_problems_spa_flags_stale_report_only_and_enforcing_header():
  stale = edge.header_problems(
    _spa_headers(), "spa", _shell(inline="x=1", allow="x=1")
  )
  assert stale == [
    "Report-Only script-src lacks 1 meta source(s) "
    "(stale proxy include: restart proxy)"
  ]
  enforcing = edge.header_problems(
    _spa_headers(**{"Content-Security-Policy": API_CSP}), "spa", _shell()
  )
  assert enforcing == [
    "SPA shell sends an enforcing CSP header (competes with the meta CSP)"
  ]


def test_header_problems_names_each_missing_or_weak_header():
  weak = {
    "Strict-Transport-Security": "max-age=600",
    "Referrer-Policy": "unsafe-url",
    "Content-Security-Policy": "default-src 'self'",
  }
  assert edge.header_problems(weak, "html") == [
    "HSTS max-age 600 < 31536000",
    "X-Content-Type-Options is not nosniff",
    "Referrer-Policy 'unsafe-url'",
    "CSP has no frame-ancestors",
  ]


def test_header_problems_spa_rejects_csp_header_unsafe_inline_and_no_framing():
  headers = {
    **EDGE_HEADERS,
    "X-Frame-Options": "",
    "Content-Security-Policy": API_CSP,
  }
  shell = _shell().replace("'unsafe-eval'", "'unsafe-inline'")
  problems = edge.header_problems(headers, "spa", shell)
  assert problems[0].startswith("SPA shell sends an enforcing CSP header")
  assert "meta CSP script-src allows 'unsafe-inline'" in problems
  assert any(p.startswith("X-Frame-Options 'missing'") for p in problems)


def test_split_set_cookie_keeps_expires_commas_and_parses_flags():
  folded = (
    "csrftoken=t; expires=Wed, 09 Jun 2027 10:00:00 GMT; Path=/; "
    "SameSite=Lax; Secure, sessionid=s; HttpOnly; Path=/; SameSite=Lax; Secure"
  )
  cookies = [edge.parse_cookie(c) for c in edge.split_set_cookie(folded)]
  assert [c["name"] for c in cookies] == ["csrftoken", "sessionid"]
  assert cookies[1] == {
    "name": "sessionid",
    "secure": True,
    "httponly": True,
    "samesite": "lax",
    "deleted": False,
  }
  assert edge.cookie_problems(cookies) == []


def test_cookie_problems_flags_missing_secure_httponly_and_samesite():
  cookies = [
    edge.parse_cookie("sessionid=s; Path=/; SameSite=None"),
    edge.parse_cookie("other=o; Path=/"),
    edge.parse_cookie("gone=; Max-Age=0; Path=/"),
  ]
  assert edge.cookie_problems(cookies) == [
    "sessionid: Secure missing",
    "sessionid: HttpOnly missing",
    "sessionid: SameSite 'none' (want 'lax')",
    "other: Secure missing",
    "other: SameSite missing",
  ]


@pytest.mark.parametrize(
  ("days", "severity"),
  [(-0.5, "fail"), (5.0, "warn"), (20.9, "warn"), (21, "info")],
)
def test_tls_severity_warns_under_21_days_and_fails_when_expired(
  days, severity
):
  assert edge.tls_severity(days) == severity


def test_tls_days_left_counts_from_not_after():
  now = datetime(2026, 11, 30, 12, tzinfo=UTC)
  assert edge.tls_days_left(datetime(2026, 12, 10, tzinfo=UTC), now) == 9.5


def test_robots_problems_require_allow_pub_and_final_disallow():
  good = (
    "User-agent: *\nAllow: /pub/\nAllow: /pub/cluster-dashboard\nDisallow: /\n"
  )
  assert edge.robots_problems(good) == []
  assert edge.robots_problems("Allow: /\n") == [
    "first line is not 'User-agent: *'",
    "no Allow: /pub/",
    "last line is not 'Disallow: /'",
  ]


def test_shell_assets_extracts_attribute_and_turbopack_chunk_names():
  assert edge.shell_assets(_shell()) == [
    "/static/frontend/_next/static/chunks/s.css",
    "/static/frontend/_next/static/chunks/a.js",
    "/static/frontend/_next/static/chunks/b.js",
  ]


def test_csp_hash_problems_match_and_miss_inline_scripts():
  assert edge.csp_hash_problems(_shell()) == []
  stale = _shell(allow="old inline body")
  problems = edge.csp_hash_problems(stale)
  assert problems == [
    f"inline script not allowed by meta CSP: {edge.csp_hash(INLINE)}"
  ]
  assert edge.csp_hash_problems("<html><script>x()</script></html>") == [
    "no meta Content-Security-Policy"
  ]


@pytest.mark.parametrize("end_tag", ["</script >", "</SCRIPT\t\n>"])
def test_csp_hash_problems_see_scripts_with_spaced_end_tags(end_tag):
  """CodeQL #60: an end tag with whitespace still closes the inline script."""
  doc = _shell() + f"<script>evil(){end_tag}"
  assert edge.csp_hash_problems(doc) == [
    f"inline script not allowed by meta CSP: {edge.csp_hash('evil()')}"
  ]


def test_content_type_ok_by_suffix():
  assert edge.content_type_ok("/a.js", "text/javascript; charset=utf-8")
  assert edge.content_type_ok("/a.css", "text/css")
  assert not edge.content_type_ok("/a.js", "text/html")
  assert edge.content_type_ok("/a.unknown", "text/html")


def test_bokeh_names_and_chunk_refs_from_chunk_bodies():
  body = 'let o="bokeh.3c640e5e2def9252.min.js",t=["static/chunks/0d.js"]'
  assert edge.bokeh_names([body]) == ["bokeh.3c640e5e2def9252.min.js"]
  assert edge.bokeh_names(['"vendor/bokeh.min.js"']) == []
  assert edge.chunk_refs(body) == ["/static/frontend/_next/static/chunks/0d.js"]


def test_healthz_hidden_requires_nginx_404_not_app_body():
  assert edge.healthz_hidden(404, "<center>nginx</center>")
  assert not edge.healthz_hidden(200, "ok")
  assert not edge.healthz_hidden(404, "ok\n")


def test_server_timing_ok_requires_app_duration():
  assert edge.server_timing_ok("app;dur=3.2, db;dur=1, cache;desc=miss")
  assert not edge.server_timing_ok("cache;desc=hit")
  assert not edge.server_timing_ok(None)


def test_edge_healthz_hidden_check_fails_when_app_answers(tmp_path):
  ctx, _ = _ctx(
    tmp_path,
    {"/healthz": (200, {"Content-Type": "text/plain"}, "ok")},
  )
  findings = list(edge.edge_healthz_hidden(ctx))
  assert [(f.id, f.severity) for f in findings] == [
    ("EDGE-HEALTHZ-HIDDEN", "fail"),
    ("EDGE-HEALTHZ-HIDDEN", "info"),
  ]
  assert findings[0].http_status == 200
  assert findings[0].log_window is not None


def test_edge_request_id_reports_h3_absent_when_no_response_has_one(tmp_path):
  bare = {k: v for k, v in EDGE_HEADERS.items() if k != "X-Request-ID"}
  ctx, _ = _ctx(
    tmp_path,
    dict.fromkeys(("/api/session/", "/pub/", "/nope"), (404, bare, "")),
  )
  findings = list(edge.edge_request_id(ctx))
  assert [(f.id, f.severity) for f in findings] == [("H3-ABSENT", "info")]


def test_edge_request_id_info_when_every_response_has_one(tmp_path):
  ctx, _ = _ctx(tmp_path, {})
  findings = list(edge.edge_request_id(ctx))
  assert [(f.id, f.severity) for f in findings] == [("EDGE-REQUEST-ID", "info")]


def test_edge_server_timing_h4_absent_then_present(tmp_path):
  ctx, _ = _ctx(
    tmp_path,
    {
      "/api/session/": (200, dict(EDGE_HEADERS), "{}"),
      "/api/pub/cluster-dashboard/": (200, dict(EDGE_HEADERS), "{}"),
    },
  )
  assert [f.id for f in edge.edge_server_timing(ctx)] == ["H4-ABSENT"]
  timed = {**EDGE_HEADERS, "Server-Timing": "app;dur=4.1, cache;desc=hit"}
  ctx2, _ = _ctx(
    tmp_path,
    {
      "/api/session/": (200, timed, "{}"),
      "/api/pub/cluster-dashboard/": (200, timed, "{}"),
    },
  )
  assert [(f.id, f.severity) for f in edge.edge_server_timing(ctx2)] == [
    ("EDGE-SERVER-TIMING", "info")
  ]


def test_edge_https_redirect_requires_301_to_same_https_url(tmp_path):
  want = "https://stats.example/pub/?hpc_smoke=redirect"
  ctx, adapter = _ctx(tmp_path, {"/pub/": (301, {"Location": want}, "")})
  findings = list(edge.edge_https_redirect(ctx))
  assert [(f.id, f.severity) for f in findings] == [
    ("EDGE-HTTPS-REDIRECT", "info")
  ]
  assert adapter.sent[0].url.startswith("http://stats.example/pub/")
  skipped = make_ctx(tmp_path, base_url="https://stats.example:8443")
  assert [f.severity for f in edge.edge_https_redirect(skipped)] == ["skipped"]


def test_edge_cookies_check_flags_session_cookie_without_httponly(tmp_path):
  ctx, _ = _ctx(
    tmp_path,
    {
      "/login/": (
        302,
        {"Set-Cookie": "sessionid=s; Path=/; SameSite=Lax; Secure"},
        "",
      ),
      "/api/session/": (200, {}, "{}"),
    },
  )
  findings = list(edge.edge_cookies(ctx))
  assert [(f.id, f.severity) for f in findings] == [("EDGE-COOKIES", "fail")]
  assert "sessionid: HttpOnly missing" in findings[0].message
  assert "anon" not in ctx.clients  # throwaway jar, not the shared anon one
  assert ctx.side_effects == [edge.COOKIES_SIDE_EFFECT]


def test_edge_spa_chunks_checks_assets_csp_and_bokeh_hashed_name(tmp_path):
  js = {**EDGE_HEADERS, "Content-Type": "application/javascript"}
  shell_headers = {**EDGE_HEADERS, "Content-Type": "text/html"}
  routes = {
    "/machine/": (200, shell_headers, _shell()),
    "/pub/": (200, shell_headers, _shell(allow="stale")),
    "/static/frontend/_next/static/chunks/s.css": (
      200,
      {**EDGE_HEADERS, "Content-Type": "text/css"},
      "",
    ),
    "/static/frontend/_next/static/chunks/a.js": (
      200,
      js,
      't=["static/chunks/lazy.js"]',
    ),
    "/static/frontend/_next/static/chunks/b.js": (200, shell_headers, ""),
    "/static/frontend/_next/static/chunks/lazy.js": (
      200,
      js,
      'o="bokeh.3c640e5e2def9252.min.js"',
    ),
    "/static/frontend/vendor/bokeh.3c640e5e2def9252.min.js": (200, js, ""),
  }
  ctx, _ = _ctx(tmp_path, routes)
  findings = list(edge.edge_spa_chunks(ctx))
  assert [(f.id, f.severity) for f in findings] == [
    ("EDGE-SPA-CHUNKS", "info"),
    ("EDGE-SPA-CHUNKS", "fail"),
    ("EDGE-SPA-CHUNKS", "fail"),
    ("EDGE-BOKEH-HASHED", "info"),
  ]
  assert "inline script not allowed" in findings[1].message
  assert findings[2].actual == [
    {
      "path": "/static/frontend/_next/static/chunks/b.js",
      "status": 200,
      "type": "text/html",
      "request_id": RID,
    }
  ]
  assert findings[3].actual == {
    "names": ["bokeh.3c640e5e2def9252.min.js"],
    "unhashed_status": 404,
  }


def test_edge_bokeh_hashed_fails_when_unhashed_vendor_file_is_served(tmp_path):
  js = {"Content-Type": "application/javascript"}
  ctx, _ = _ctx(
    tmp_path, {"/static/frontend/vendor/bokeh.min.js": (200, js, "")}
  )
  client = ctx.client_for("anon")
  findings = list(edge._bokeh_hashed(ctx, client, {"/a.js": ""}))
  assert [(f.id, f.severity) for f in findings] == [
    ("EDGE-BOKEH-HASHED", "fail")
  ]
  assert "vendor/bokeh.min.js answered 200" in findings[0].message


def test_edge_headers_checks_both_spa_shells(tmp_path):
  html_headers = {**EDGE_HEADERS, "Content-Security-Policy": API_CSP}
  routes = {
    "/machine/": (200, _spa_headers(), _shell()),
    "/pub/": (200, dict(EDGE_HEADERS), _shell()),
    "/api/pub/cluster-dashboard/": (200, html_headers, "{}"),
    "/login_prompt": (200, html_headers, "<html></html>"),
  }
  ctx, _ = _ctx(tmp_path, routes)
  findings = list(edge.edge_headers(ctx))
  assert [(f.message.split(":")[0], f.severity) for f in findings] == [
    ("spa /machine/", "info"),
    ("spa /pub/", "fail"),
    ("api /api/pub/cluster-dashboard/", "info"),
    ("html /login_prompt", "info"),
  ]
  assert "Content-Security-Policy-Report-Only header" in findings[1].message
  assert findings[1].actual["Content-Security-Policy-Report-Only"] is None


def test_edge_checks_register_routes_they_exercise():
  from site_smoke.registry import REGISTRY

  assert REGISTRY["EDGE-HEALTHZ-HIDDEN"].covers_routes == ("healthz",)
  assert {"login/", "api/session/"} <= set(
    REGISTRY["EDGE-COOKIES"].covers_routes
  )
  for check_id in (
    "EDGE-HTTPS-REDIRECT",
    "EDGE-HEADERS",
    "EDGE-TLS-EXPIRY",
    "EDGE-ROBOTS",
    "EDGE-SPA-CHUNKS",
    "EDGE-REQUEST-ID",
    "EDGE-SERVER-TIMING",
  ):
    assert REGISTRY[check_id].tiers == frozenset({"smoke", "deep"})
