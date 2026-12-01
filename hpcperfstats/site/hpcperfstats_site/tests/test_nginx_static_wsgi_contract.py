"""Regression: WSGI must not answer STATIC_URL; nginx serves /static/ in production."""

import re
from pathlib import Path

from django.test import Client
from django.urls import reverse

_REPO_ROOT = Path(__file__).resolve().parents[4]
_SERVICES = _REPO_ROOT / "services-conf"

_EDGE_HEADER_MARKERS = (
  "Strict-Transport-Security",
  "X-Content-Type-Options",
  "Referrer-Policy",
  "Cross-Origin-Opener-Policy",
  "Permissions-Policy",
  "X-Frame-Options",
)

_UPSTREAM_HIDE_HEADERS = (
  "Strict-Transport-Security",
  "Content-Security-Policy",
  "Content-Security-Policy-Report-Only",
  "X-Frame-Options",
  "X-Content-Type-Options",
  "Referrer-Policy",
  "Cross-Origin-Opener-Policy",
  "Permissions-Policy",
)


def test_nginx_static_and_media_alias_srv_paths():
  """Nginx aliases stay /srv/static and /srv/media; compose retargets those mounts."""
  conf = (_SERVICES / "nginx-static-files.conf").read_text(encoding="utf-8")
  assert "alias /srv/static/;" in conf
  assert "alias /srv/media/;" in conf
  urls = (
    _REPO_ROOT / "hpcperfstats" / "site" / "hpcperfstats_site" / "urls.py"
  ).read_text(encoding="utf-8")
  settings = (
    _REPO_ROOT / "hpcperfstats" / "site" / "hpcperfstats_site" / "settings.py"
  ).read_text(encoding="utf-8")
  assert "from django.conf.urls.static" not in urls
  assert "static(settings.STATIC_URL" not in urls
  assert "import whitenoise" not in urls.lower()
  assert "WhiteNoiseMiddleware" not in settings


def test_wsgi_client_does_not_serve_static_url_prefix():
  """If Django adds static() routes or static middleware, this contract breaks."""
  client = Client()
  response = client.get("/static/frontend/__nginx_only_wsgi_contract__.txt")
  assert response.status_code == 404


def test_wsgi_client_does_not_serve_spa_shell_routes():
  """The SPA shell is nginx-owned; Django WSGI must not answer /machine/*."""
  client = Client()
  assert client.get("/machine/").status_code == 404
  assert client.get("/machine/jobs/").status_code == 404
  assert client.get("/pub/").status_code == 404


def test_wsgi_resolves_known_app_route():
  """Sanity: Client reaches urlpatterns (avoid false pass on generic 404)."""
  client = Client()
  response = client.get(reverse("csp_report"))
  assert response.status_code == 405


def test_wsgi_robots_txt_is_owned_by_nginx_not_wsgi():
  """Production serves /robots.txt from static files at the edge; Gunicorn must not answer it."""
  client = Client()
  assert client.get("/robots.txt").status_code == 404


def test_nginx_edge_security_headers_inc_covers_transport_and_framing():
  edge = (_SERVICES / "nginx-edge-security-headers.inc").read_text(
    encoding="utf-8"
  )
  for marker in _EDGE_HEADER_MARKERS:
    assert marker in edge
  assert "max-age=31536000" in edge
  assert "includeSubDomains" in edge
  hsts_lines = [
    ln for ln in edge.splitlines() if "Strict-Transport-Security" in ln
  ]
  assert hsts_lines, "missing Strict-Transport-Security add_header"
  assert "preload" not in hsts_lines[0].lower()
  assert "SAMEORIGIN" in edge
  assert (
    "frame-ancestors" not in edge
  )  # framing CSP lives in dedicated CSP includes


def test_nginx_static_files_conf_robots_txt_is_static_with_edge_headers():
  conf = (_SERVICES / "nginx-static-files.conf").read_text(encoding="utf-8")
  assert "location = /robots.txt" in conf
  assert "alias /srv/static/frontend/robots.txt" in conf
  assert "include /etc/nginx/nginx-edge-security-headers.inc" in conf


def test_nginx_static_files_conf_includes_edge_headers_on_every_owned_location():
  """Every nginx-owned location that can emit a body/status must carry edge headers."""
  conf = (_SERVICES / "nginx-static-files.conf").read_text(encoding="utf-8")
  for location in (
    "location = /favicon.ico",
    "location /static/",
    "location /static/frontend/_next/",
    "location /media/",
    "location = /machine",
    "location ^~ /machine/",
    "location = /pub",
    "location ^~ /pub/",
    "location = /robots.txt",
    "location / {",
  ):
    assert location in conf
  # Edge headers must appear at least once per owned location family (include count).
  assert conf.count("include /etc/nginx/nginx-edge-security-headers.inc") >= 9


def _spa_location_body(conf: str, seg: str) -> str:
  return conf.split(f"location ^~ /{seg}/ {{")[1].split("\n}")[0]


def test_nginx_spa_locations_send_report_only_csp_beside_edge_headers():
  """SPA shells report CSP violations (Report-Only) but never enforce a header.

  The include sits at location level beside the edge include, so the
  location's add_header set still carries X-Frame-Options, X-Request-ID
  and the other edge headers (a location-level add_header drops inherited
  server-level ones).
  """
  conf = (_SERVICES / "nginx-static-files.conf").read_text(encoding="utf-8")
  edge_inc = "include /etc/nginx/nginx-edge-security-headers.inc;"
  for seg in ("machine", "pub"):
    body = _spa_location_body(conf, seg)
    # One-file glob: an older proxy image (no Report-Only writer) must still
    # pass `nginx -t` instead of crash-looping on a missing include.
    ro_inc = f"include /etc/nginx/nginx-csp-{seg}-report-only.in[c];"
    assert body.count(ro_inc) == 1, seg
    assert edge_inc in body, seg
    assert "nginx-csp-no-active.inc" not in body
    assert "nginx-csp-django-html.inc" not in body
    assert f"include /etc/nginx/nginx-csp-{seg}.inc" not in body
    other = "pub" if seg == "machine" else "machine"
    assert f"nginx-csp-{other}-report-only.inc" not in body
  assert conf.count("-report-only.in[c];") == 2
  assert "-report-only.inc;" not in conf
  edge = (_SERVICES / "nginx-edge-security-headers.inc").read_text(
    encoding="utf-8"
  )
  assert "add_header X-Request-ID $request_id always;" in edge
  assert 'add_header X-Frame-Options "SAMEORIGIN" always;' in edge


def test_nginx_static_files_conf_spa_uses_document_csp_not_nginx_hash_header():
  conf = (_SERVICES / "nginx-static-files.conf").read_text(encoding="utf-8")
  # Hash CSP is embedded in HTML meta; nginx must not send a competing header.
  assert "include /etc/nginx/nginx-csp-machine.inc" not in conf
  assert "include /etc/nginx/nginx-csp-pub.inc" not in conf
  assert "include /srv/static/frontend/nginx-csp-machine.inc" not in conf
  assert "include /srv/static/frontend/nginx-csp-pub.inc" not in conf
  assert "location ^~ /machine/" in conf
  assert "include /etc/nginx/nginx-edge-security-headers.inc" in conf
  assert "include /etc/nginx/nginx-csp-no-active.inc" in conf


def test_nginx_static_files_conf_denies_non_web_static_suffixes():
  """Config/docs/source-map leftovers and direct sidecar URLs under /static/ must 404."""
  conf = (_SERVICES / "nginx-static-files.conf").read_text(encoding="utf-8")
  deny = r"location ~* ^/static/.*\.(inc|md|markdown|map|example|sh|py|toml|ini|ya?ml|br|gz|zst)$"
  assert deny in conf
  deny_idx = conf.index(deny)
  assert "return 404" in conf[deny_idx : deny_idx + 400]
  assert "location /static/frontend/_next/" in conf
  assert "location ^~ /static/frontend/_next/" not in conf
  next_loc = conf.split("location /static/frontend/_next/")[1].split(
    "location "
  )[0]
  assert "expires 1y;" in next_loc
  assert "max-age=31536000" in next_loc
  static_loc = conf.split("location /static/")[1].split("location ")[0]
  assert "expires 30d;" in static_loc
  assert "max-age=2592000" in static_loc


def test_proxy_entrypoint_writes_csp_only_under_etc_nginx():
  """CSP includes are regenerated into /etc/nginx from HTML; never under /srv/static."""
  entry = (_SERVICES / "proxy_entrypoint.sh").read_text(encoding="utf-8")
  assert "write_nginx_spa_csp_includes.py" in entry
  assert '--out-dir "${CSP_OUT_DIR}"' in entry
  assert 'CSP_OUT_DIR="${HPCPERFSTATS_PROXY_CSP_OUT_DIR:-/etc/nginx}"' in entry
  assert 'CSP_MACHINE="${CSP_OUT_DIR}/nginx-csp-machine.inc"' in entry
  assert "refusing CSP include under public static tree" in entry
  assert '--out-dir "${FRONTEND_STATIC_ROOT}"' not in entry
  assert (
    'CSP_MACHINE_RO="${CSP_OUT_DIR}/nginx-csp-machine-report-only.inc"' in entry
  )
  assert 'CSP_PUB_RO="${CSP_OUT_DIR}/nginx-csp-pub-report-only.inc"' in entry
  # write_spa_csp_includes() regenerates then validates; startup calls it
  # before `nginx -t` and the exec, and --refresh-csp before the reload.
  fn = entry.split("write_spa_csp_includes() {")[1].split("\n}\n")[0]
  assert fn.index("write_nginx_spa_csp_includes.py") < fn.index(
    'validate_csp_include "${CSP_PUB_RO}"'
  )
  startup = entry.split('if [ "${1:-}" = "--refresh-csp" ]; then')[1]
  refresh, rest = startup.split("\nfi\n", 1)
  assert refresh.index("write_spa_csp_includes") < refresh.index("nginx -t")
  assert refresh.index("nginx -t") < refresh.index("nginx -s reload")
  assert rest.index("\nwrite_spa_csp_includes\n") < rest.index("\nnginx -t\n")
  assert rest.index("\nnginx -t\n") < rest.index('exec nginx -g "daemon off;"')
  # Bokeh style-src 'unsafe-inline' is allowed; script-src 'unsafe-inline' is not.
  assert "script-src[^;]*unsafe-inline" in entry
  assert 'grep -q "unsafe-inline"' not in entry
  assert "script-src unsafe-inline" in entry


def test_proxy_csp_validate_rejects_only_script_src_unsafe_inline(tmp_path):
  """Regression: style-src 'unsafe-inline' must not fail proxy CSP validation."""
  import subprocess

  ok = tmp_path / "ok.inc"
  bad = tmp_path / "bad.inc"
  ok.write_text(
    "add_header Content-Security-Policy \"style-src 'self' 'unsafe-inline'; "
    "script-src 'self' 'sha256-abc=';\" always;\n",
    encoding="utf-8",
  )
  bad.write_text(
    "add_header Content-Security-Policy \"script-src 'self' 'unsafe-inline';\" "
    "always;\n",
    encoding="utf-8",
  )
  # Same predicate as proxy_entrypoint.sh validate_csp_include.
  ok_proc = subprocess.run(
    ["grep", "-E", "script-src[^;]*unsafe-inline", str(ok)],
    check=False,
    capture_output=True,
  )
  bad_proc = subprocess.run(
    ["grep", "-E", "script-src[^;]*unsafe-inline", str(bad)],
    check=False,
    capture_output=True,
  )
  assert ok_proc.returncode != 0, (
    "style-only unsafe-inline must pass validation"
  )
  assert bad_proc.returncode == 0, "script-src unsafe-inline must be detected"


def _run_validate_csp_include(path, label: str, header: str):
  import subprocess

  entry = (_SERVICES / "proxy_entrypoint.sh").read_text(encoding="utf-8")
  fn = (
    "validate_csp_include() {"
    + entry.split("validate_csp_include() {")[1].split("\n}\n")[0]
    + "\n}\n"
  )
  return subprocess.run(
    [
      "sh",
      "-c",
      fn + 'validate_csp_include "$1" "$2" "$3"',
      "sh",
      str(path),
      label,
      header,
    ],
    check=False,
    capture_output=True,
    text=True,
  )


def test_proxy_validate_csp_include_requires_header_kind_and_report_uri(
  tmp_path,
):
  """Report-Only includes must carry that header and report-uri."""
  from hpcperfstats.site.lib.spa_csp_meta import build_nginx_csp_include

  ro = tmp_path / "ro.inc"
  enf = tmp_path / "enf.inc"
  no_uri = tmp_path / "no_uri.inc"
  ro.write_text(build_nginx_csp_include(report_only=True), encoding="utf-8")
  enf.write_text(build_nginx_csp_include(), encoding="utf-8")
  no_uri.write_text(
    "add_header Content-Security-Policy-Report-Only "
    "\"script-src 'self'\" always;\n",
    encoding="utf-8",
  )
  ro_h = "Content-Security-Policy-Report-Only"
  enf_h = "Content-Security-Policy"
  assert _run_validate_csp_include(ro, "ro", ro_h).returncode == 0
  assert _run_validate_csp_include(enf, "enf", enf_h).returncode == 0
  wrong = _run_validate_csp_include(enf, "ro", ro_h)
  assert wrong.returncode != 0
  assert "lacks Content-Security-Policy-Report-Only" in wrong.stderr
  assert _run_validate_csp_include(ro, "enf", enf_h).returncode != 0
  missing = _run_validate_csp_include(no_uri, "ro", ro_h)
  assert missing.returncode != 0
  assert "lacks report-uri" in missing.stderr


def test_package_frontend_static_has_no_nginx_config_files():
  """Public package static/frontend must not ship nginx CSP includes."""
  frontend = Path(__file__).resolve().parents[1] / "static" / "frontend"
  if not frontend.is_dir():
    return
  leaked = sorted(frontend.rglob("*.inc"))
  assert leaked == [], (
    f"nginx config must not live under public static: {leaked}"
  )


def test_nginx_static_files_conf_returns_favicon_at_edge():
  """Production proxy answers /favicon.ico without involving Django (currently 404)."""
  conf = (_SERVICES / "nginx-static-files.conf").read_text(encoding="utf-8")
  assert "location = /favicon.ico" in conf
  assert "return 404" in conf


def test_nginx_static_files_conf_sets_html_types_on_spa_locations():
  """SPA shells get explicit HTML typing (not proxied to Django)."""
  conf = (_SERVICES / "nginx-static-files.conf").read_text(encoding="utf-8")
  assert conf.count("default_type text/html") == 2
  assert conf.count("charset utf-8") == 2


def test_nginx_static_files_conf_allowlists_django_prefixes_and_default_404():
  """Proxy must not forward unknown paths; Django routes are enumerated explicitly."""
  conf = (_SERVICES / "nginx-static-files.conf").read_text(encoding="utf-8")
  proxy_inc = "/etc/nginx/nginx-django-proxy-common.inc"
  assert proxy_inc in conf
  assert "try_files $uri $uri/ /pub/index.html =503" in conf
  assert "try_files $uri $uri/ /machine/index.html =503" in conf
  for needle in (
    "\nlocation = / {\n",
    "include /etc/nginx/nginx-api-route-allowlist.inc;",
    "\nlocation /api/ {\n",
    "location = /robots.txt",
    "location = /csp-report/",
    "location = /api-key/",
    "location = /admin_monitor/",
    "location = /login/",
    "location = /test-login/",
    "location = /login_prompt",
    "location = /logout",
    "location = /logout/",
    "location = /machine/logout",
    "location = /machine/logout/",
    "location = /oauth_callback/",
    "location / {",
    "return 404;",
  ):
    assert needle in conf
  # Nested API allowlist replaces the former blanket ^~ /api/ proxy.
  assert "location ^~ /api/ {" not in conf
  # Catch-all /api/ must 404 (scanner probes) after the include.
  api_catch = conf.split("location /api/ {", 1)[1].split("}", 1)[0]
  assert "return 404;" in api_catch


# A bare ``return`` logs only the access line; ``limit_except``/``deny`` also
# wrote an [error] "access forbidden by rule" line per scanner probe.
_GET_ONLY_GATE = "if ($request_method !~ ^(GET|HEAD)$) { return 405; }"

# Django views that only answer GET: nginx 405s other methods at the edge so
# scanner POSTs never reach Gunicorn (they used to trip Django CSRF 403s).
_GET_ONLY_DJANGO_LOCATIONS = (
  "location = / {",
  "location = /api-key/ {",
  "location = /admin_monitor/ {",
  "location = /login/ {",
  "location = /login_prompt {",
  "location = /logout/ {",
  "location = /oauth_callback/ {",
)

# Routes that legitimately accept POST must stay ungated.
_POST_DJANGO_LOCATIONS = (
  "location = /csp-report/ {",
  "location = /test-login/ {",
)

# Root routes deliberately without an nginx location: the proxy catch-all
# answers 404, only in-container / compose-network clients reach Django.
_INTERNAL_ONLY_DJANGO_ROUTES = ("healthz",)


def _nginx_location_body(conf, head):
  """Return the text of one top-level nginx location block (head to ``}``)."""
  assert conf.count(f"\n{head}\n") == 1, head
  return conf.split(f"\n{head}\n", 1)[1].split("\n}\n", 1)[0]


def test_nginx_get_only_django_locations_reject_other_methods_at_edge():
  """Regression: POST / from scanners reached Django and logged CSRF 403s."""
  conf = (_SERVICES / "nginx-static-files.conf").read_text(encoding="utf-8")
  for head in _GET_ONLY_DJANGO_LOCATIONS:
    body = _nginx_location_body(conf, head)
    assert _GET_ONLY_GATE in body, head
    assert "proxy_pass http://django_server;" in body, head
  for head in _POST_DJANGO_LOCATIONS:
    body = _nginx_location_body(conf, head)
    assert "$request_method" not in body, head
  allowlist = (_SERVICES / "nginx-api-route-allowlist.inc").read_text(
    encoding="utf-8"
  )
  assert "$request_method" not in allowlist
  active = [
    ln
    for ln in (conf + allowlist).splitlines()
    if not ln.strip().startswith("#")
  ]
  assert not [ln for ln in active if "limit_except" in ln]
  # Every gated, proxied location is enumerated above (no silent extras).
  assert conf.count(_GET_ONLY_GATE) == len(_GET_ONLY_DJANGO_LOCATIONS)


def _nginx_location_head_for_root_route(route):
  """Map a root ``urlpatterns`` route string to its nginx location header."""
  return f"location = /{route} {{"


def test_every_root_django_route_has_an_nginx_method_decision():
  """New root routes are not gated automatically: force a GET-only/POST choice.

  Add the route's exact nginx location to ``_GET_ONLY_DJANGO_LOCATIONS`` (with
  the ``$request_method`` 405 gate) or ``_POST_DJANGO_LOCATIONS``.
  Nested ``api/`` is covered by the generated allowlist and stays ungated.
  """
  from django.urls import get_resolver

  classified = set(_GET_ONLY_DJANGO_LOCATIONS) | set(_POST_DJANGO_LOCATIONS)
  assert not set(_GET_ONLY_DJANGO_LOCATIONS) & set(_POST_DJANGO_LOCATIONS)
  routes = [str(p.pattern) for p in get_resolver().url_patterns]
  assert "api/" in routes
  for internal in _INTERNAL_ONLY_DJANGO_ROUTES:
    assert internal in routes, f"stale internal-only route: {internal}"
  heads = {
    _nginx_location_head_for_root_route(r)
    for r in routes
    if r != "api/" and r not in _INTERNAL_ONLY_DJANGO_ROUTES
  }
  missing = sorted(heads - classified)
  stale = sorted(classified - heads)
  assert not missing, f"classify as GET-only or POST in this file: {missing}"
  assert not stale, f"remove locations for deleted Django routes: {stale}"


def test_internal_only_routes_have_no_nginx_location():
  """``/healthz`` stays internal: no proxy location may mention it."""
  for name in (
    "nginx-static-files.conf",
    "nginx.conf",
    "nginx-main.conf",
    "nginx-api-route-allowlist.inc",
    "nginx-django-proxy-common.inc",
  ):
    text = (_SERVICES / name).read_text(encoding="utf-8")
    for route in _INTERNAL_ONLY_DJANGO_ROUTES:
      assert route not in text, (name, route)


def test_wsgi_answers_internal_healthz():
  """Direct Gunicorn clients (compose healthcheck) get the shallow 200."""
  response = Client().get("/healthz", HTTP_HOST="127.0.0.1:8000")
  assert response.status_code == 200
  assert response.content == b"ok"


def test_get_only_django_views_have_no_post_handling():
  """The gated views must not read POST data, or the edge gate breaks them."""
  oauth2 = (
    _REPO_ROOT / "hpcperfstats" / "site" / "lib" / "machine" / "oauth2.py"
  ).read_text(encoding="utf-8")
  assert "request.POST" not in oauth2
  assert "request.method" not in oauth2


def test_nginx_django_proxy_common_hides_upstream_security_headers():
  """Nginx is the public security-header authority; hide duplicate Django headers."""
  common = (_SERVICES / "nginx-django-proxy-common.inc").read_text(
    encoding="utf-8"
  )
  assert "proxy_pass" not in common
  assert "proxy_set_header Host $host;" in common
  assert 'proxy_set_header Accept-Encoding "";' in common
  for header in _UPSTREAM_HIDE_HEADERS:
    assert f"proxy_hide_header {header};" in common
  assert "include /etc/nginx/nginx-edge-security-headers.inc" in common
  assert "nginx-csp-no-active.inc" not in common
  # Dynamic application headers must still pass through.
  assert "proxy_hide_header Access-Control-Allow-Origin" not in common
  assert "proxy_hide_header Set-Cookie" not in common
  assert "proxy_hide_header Cache-Control" not in common
  conf = (_SERVICES / "nginx-static-files.conf").read_text(encoding="utf-8")
  assert "include /etc/nginx/nginx-api-route-allowlist.inc;" in conf
  assert "location ^~ /api/ {" not in conf
  assert conf.count("include /etc/nginx/nginx-csp-no-active.inc") >= 5
  assert "include /etc/nginx/nginx-csp-django-html.inc" in conf
  allowlist = (_SERVICES / "nginx-api-route-allowlist.inc").read_text(
    encoding="utf-8"
  )
  assert "location = /api/jobs/ {" in allowlist
  assert "proxy_pass http://django_server;" in allowlist


def test_nginx_proxies_django_root_routes_by_exact_match_only():
  """Regression: ^~ /login/ forwarded /login/index.php etc. to Django (404 log spam)."""
  conf = (_SERVICES / "nginx-static-files.conf").read_text(encoding="utf-8")
  allowlist = (_SERVICES / "nginx-api-route-allowlist.inc").read_text(
    encoding="utf-8"
  )
  for text in (conf, allowlist):
    for block in text.split("\nlocation ")[1:]:
      head = block.split("{", 1)[0].strip()
      if "proxy_pass http://django_server;" in block.split("\n}\n", 1)[0]:
        assert head.startswith(("= ", "~ ^")), head
        assert not head.startswith("~ ^") or head.endswith("$"), head


_RAW_URI_GUARD = (
  'if ($request_uri ~ "^[^?]*(//|/\\.\\.?(/|\\?|$)|\\x5c|;|'
  '%(2[eEfF]|5[cC]|[01][0-9a-fA-F]|7[fF]))") {\n    return 404;\n}\n'
)


def test_nginx_rejects_non_normalized_raw_uris_before_location_match():
  """Regression: //oast.me//.. normalized to / and was proxied raw to Django."""
  conf = (_SERVICES / "nginx-static-files.conf").read_text(encoding="utf-8")
  assert _RAW_URI_GUARD in conf
  # Server-level: must precede every location so it runs before matching.
  assert conf.index(_RAW_URI_GUARD) < conf.index("\nlocation ")
  pattern = re.compile(_RAW_URI_GUARD.split('"', 2)[1].replace("\\x5c", "\\\\"))
  for probe in (
    "//",
    "///",
    "//oast.me//..",
    "/%5C%5Coast.me//..",
    "/%0ASet-Cookie:crlfinjection/..",
    "/actuator/prometheus;/../../",
    "/%3Cstyle%20onload=alert%60document.domain%60;%3E../../",
    "/login/./",
    "/api/jobs/%2e%2e/",
    "/a\\b",
  ):
    assert pattern.search(probe), probe
  for ok in (
    "/",
    "/?next=//evil",
    "/login/?next=/machine/",
    "/oauth_callback/?code=a;b&state=..",
    "/api/jobs/123/plots/",
    "/static/frontend/_next/static/chunks/app-1a2b.js",
    "/machine/job/123",
    "/.well-known/x",
  ):
    assert not pattern.search(ok), ok


def test_nginx_conf_completes_ocsp_stapling_contract():
  conf = (_SERVICES / "nginx.conf").read_text(encoding="utf-8")
  assert "ssl_stapling on;" in conf
  assert "ssl_stapling_verify on;" in conf
  assert "ssl_trusted_certificate" in conf
  assert "include /etc/nginx/nginx-resolver.inc;" in conf


def test_nginx_main_conf_http_tunables_and_rejects_hardcoded_workers():
  main = (_SERVICES / "nginx-main.conf").read_text(encoding="utf-8")
  assert "worker_processes auto;" in main
  assert "worker_cpu_affinity auto;" in main
  assert "sendfile on;" in main
  assert "tcp_nopush on;" in main
  assert "tcp_nodelay on;" in main
  assert "open_file_cache max=10000" in main
  assert "pcre_jit on;" in main
  assert "ssl_session_tickets off;" in main
  assert "worker_processes 20" not in main
  assert "api;" not in main
  assert "client_body_early_read" not in main


def test_nginx_logs_go_to_container_console_not_files():
  """Regression: access/error logs went to unrotated files podman never saw."""
  main = (_SERVICES / "nginx-main.conf").read_text(encoding="utf-8")
  directives = [
    ln.strip() for ln in main.splitlines() if not ln.strip().startswith("#")
  ]
  assert "error_log /dev/stderr warn;" in directives
  assert "access_log /dev/stdout combined_request_id;" in directives
  for name in ("nginx-main.conf", "nginx.conf", "nginx-static-files.conf"):
    text = (_SERVICES / name).read_text(encoding="utf-8")
    assert "/var/log/nginx" not in "\n".join(
      ln for ln in text.splitlines() if not ln.strip().startswith("#")
    ), name


def test_nginx_vhost_enables_http2_and_ssl_session_cache():
  conf = (_SERVICES / "nginx.conf").read_text(encoding="utf-8")
  assert "http2 on;" in conf
  assert "ssl_session_cache shared:SSL:10m;" in conf
  assert "ssl_session_timeout 1d;" in conf
  assert "api;" not in conf
  assert "client_body_early_read" not in conf


def test_spa_open_file_cache_off_on_machine_and_pub():
  """SPA heal replaces index.html; locations must not reuse cached fds."""
  conf = (_SERVICES / "nginx-static-files.conf").read_text(encoding="utf-8")
  machine = conf.split("location ^~ /machine/")[1].split("location ")[0]
  pub = conf.split("location ^~ /pub/")[1].split("location ")[0]
  assert "open_file_cache off;" in machine
  assert "open_file_cache off;" in pub


def test_proxy_dockerfile_wires_ocsp_trust_and_startup_helpers():
  dockerfile = (_SERVICES / "proxy.Dockerfile").read_text(encoding="utf-8")
  assert "ca-certificates" in dockerfile
  assert "write_nginx_resolver_include.py" in dockerfile
  assert "proxy_entrypoint.sh" in dockerfile
  assert 'CMD ["/usr/local/bin/proxy_entrypoint.sh"]' in dockerfile or (
    "ENTRYPOINT" in dockerfile and "proxy_entrypoint" in dockerfile
  )
  # Shared snippets are compose bind-mounts only - do not also COPY them into the image.
  for mount_only in (
    "nginx-edge-security-headers.inc",
    "nginx-csp-no-active.inc",
    "nginx-csp-django-html.inc",
    "nginx-static-files.conf",
    "nginx-django-proxy-common.inc",
    "nginx-compress-proxy.inc",
    "nginx-compress-static.inc",
  ):
    assert f"COPY services-conf/{mount_only}" not in dockerfile


def test_proxy_entrypoint_sh_is_tracked_not_gitignored():
  """Regression: *.sh gitignore must not hide services-conf/proxy_entrypoint.sh."""
  import shutil
  import subprocess

  repo_root = _SERVICES.parent
  git = shutil.which("git")
  if git is not None and (repo_root / ".git").exists():
    ignored = subprocess.run(
      [git, "check-ignore", "-v", "services-conf/proxy_entrypoint.sh"],
      cwd=repo_root,
      check=False,
      capture_output=True,
      text=True,
    )
    assert ignored.returncode != 0, ignored.stdout + ignored.stderr
  else:
    gitignore_lines = (repo_root / ".gitignore").read_text().splitlines()
    assert "!services-conf/proxy_entrypoint.sh" in gitignore_lines
  assert (_SERVICES / "proxy_entrypoint.sh").is_file()
  assert (_SERVICES / "proxy_entrypoint.sh").stat().st_mode & 0o111


def test_nginx_hybrid_compression_location_split():
  """Zstd on proxy/SPA; Brotli/Gzip sidecars on /static/; no CORS wildcard."""
  main = (_SERVICES / "nginx-main.conf").read_text(encoding="utf-8")
  vhost = (_SERVICES / "nginx.conf").read_text(encoding="utf-8")
  static_conf = (_SERVICES / "nginx-static-files.conf").read_text(
    encoding="utf-8"
  )
  common = (_SERVICES / "nginx-django-proxy-common.inc").read_text(
    encoding="utf-8"
  )
  proxy_inc = (_SERVICES / "nginx-compress-proxy.inc").read_text(
    encoding="utf-8"
  )
  static_inc = (_SERVICES / "nginx-compress-static.inc").read_text(
    encoding="utf-8"
  )
  assert "gzip off;" in main
  assert "brotli off;" in main
  assert "zstd off;" in main
  assert "gzip_min_length 256;" in main
  assert "brotli_min_length 256;" in main
  assert "zstd_min_length 256;" in main
  assert "gzip_vary on;" in main
  assert "gzip on;" not in vhost
  assert "brotli on;" not in vhost
  assert "zstd on;" in proxy_inc
  assert "zstd_comp_level 3;" in proxy_inc
  assert "brotli_comp_level 4;" in proxy_inc
  assert "brotli_static off;" in proxy_inc
  assert "gzip_static off;" in proxy_inc
  assert "zstd off;" in static_inc
  assert "brotli_static on;" in static_inc
  assert "gzip_static on;" in static_inc
  assert "include /etc/nginx/nginx-compress-proxy.inc;" in common
  machine = static_conf.split("location ^~ /machine/")[1].split("location ")[0]
  pub = static_conf.split("location ^~ /pub/")[1].split("location ")[0]
  assert "include /etc/nginx/nginx-compress-proxy.inc;" in machine
  assert "include /etc/nginx/nginx-compress-proxy.inc;" in pub
  assert "include /etc/nginx/nginx-compress-static.inc;" in static_conf
  assert "Access-Control-Allow-Origin *" not in static_conf
  assert "Access-Control-Allow-Origin *" not in static_inc
  assert "Access-Control-Allow-Origin *" not in proxy_inc
  media = static_conf.split("location /media/")[1].split("location ")[0]
  assert "nginx-compress-" not in media


def test_nginx_csp_no_active_inc_forbids_scripts_and_styles():
  csp = (_SERVICES / "nginx-csp-no-active.inc").read_text(encoding="utf-8")
  assert "Content-Security-Policy" in csp
  assert "script-src 'none'" in csp
  assert "style-src 'none'" in csp
  assert "unsafe-inline" not in csp
  assert "unsafe-eval" not in csp
