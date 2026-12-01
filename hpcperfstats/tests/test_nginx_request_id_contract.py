"""nginx request id contract: generated id goes to Django, the client and the log."""

import re
from pathlib import Path

_SERVICES = Path(__file__).resolve().parents[2] / "services-conf"

_RESPONSE_HEADER = "add_header X-Request-ID $request_id always;"


def _directives(name):
  """Non-comment, stripped directive lines of one services-conf nginx file."""
  text = (_SERVICES / name).read_text(encoding="utf-8")
  return [
    ln.strip()
    for ln in text.splitlines()
    if ln.strip() and not ln.strip().startswith("#")
  ]


def _location_bodies(conf_text):
  """Map each top-level ``location ...`` head to its body."""
  bodies = {}
  for match in re.finditer(r"^location\s+([^{]+)\{", conf_text, re.M):
    end = conf_text.index("\n}", match.end())
    bodies[match.group(1).strip()] = conf_text[match.end() : end]
  return bodies


def test_django_proxy_forwards_nginx_request_id_and_drops_upstream_copy():
  common = _directives("nginx-django-proxy-common.inc")
  assert "proxy_set_header X-Request-ID $request_id;" in common
  assert "proxy_hide_header X-Request-ID;" in common
  assert "include /etc/nginx/nginx-edge-security-headers.inc;" in common


def test_edge_headers_echo_request_id_on_every_response():
  """The edge include is in every location, so the header reaches all of them."""
  assert _RESPONSE_HEADER in _directives("nginx-edge-security-headers.inc")


def test_every_static_files_location_carries_the_edge_headers():
  """A location's own add_header drops inherited ones: each must include edge."""
  text = (_SERVICES / "nginx-static-files.conf").read_text(encoding="utf-8")
  bodies = _location_bodies(text)
  assert len(bodies) >= 15
  for head, body in bodies.items():
    assert (
      "nginx-edge-security-headers.inc" in body
      or "nginx-django-proxy-common.inc" in body
    ), head


def test_every_api_allowlist_location_uses_the_proxy_common_include():
  text = (_SERVICES / "nginx-api-route-allowlist.inc").read_text(
    encoding="utf-8"
  )
  bodies = _location_bodies(text)
  assert bodies
  for head, body in bodies.items():
    assert "nginx-django-proxy-common.inc" in body, head


def test_server_level_request_id_covers_raw_uri_guard_404():
  """The raw-URI guard returns before any location, so the server level sets it."""
  text = (_SERVICES / "nginx-static-files.conf").read_text(encoding="utf-8")
  guard = text.index("if ($request_uri")
  assert _RESPONSE_HEADER in text[:guard]


def test_port_80_servers_echo_request_id():
  text = (_SERVICES / "nginx.conf").read_text(encoding="utf-8")
  servers = [
    block
    for block in re.split(r"^server\s*\{", text, flags=re.M)[1:]
    if re.search(r"^\s*listen 80\b", block, re.M)
  ]
  assert len(servers) == 2
  for block in servers:
    assert _RESPONSE_HEADER in block


def test_access_log_format_is_combined_plus_request_id():
  main = (_SERVICES / "nginx-main.conf").read_text(encoding="utf-8")
  match = re.search(r"^\s*log_format\s+(\w+)\s+([^;]+);", main, re.M)
  assert match, "missing log_format"
  name, body = match.group(1), match.group(2)
  assert name != "combined"
  fields = re.findall(r"\$\w+", body)
  assert fields == [
    "$remote_addr",
    "$remote_user",
    "$time_local",
    "$request",
    "$status",
    "$body_bytes_sent",
    "$http_referer",
    "$http_user_agent",
    "$request_id",
  ]
  assert f"access_log /dev/stdout {name};" in _directives("nginx-main.conf")
