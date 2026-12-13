"""site_smoke policy and client: tiers, caps, limiter, retry/flake, budgets."""

from __future__ import annotations

import datetime as dt
import http.server
import itertools
import ssl
import threading

import pytest
import requests

from hpcperfstats.tests.site_smoke_import import (
  FakeAdapter,
  make_config,
  make_ctx,
)

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke import cli, policy
from site_smoke.client import (
  CapExceeded,
  Limiter,
  RoleClient,
  parse_retry_after,
  parse_server_timing_cache,
)
from site_smoke.finding import Finding, HarnessError
# isort: on


class FakeClock:
  def __init__(self):
    self.now = 0.0
    self.sleeps: list[float] = []

  def __call__(self) -> float:
    return self.now

  def sleep(self, seconds: float) -> None:
    self.sleeps.append(round(seconds, 3))
    self.now += seconds


def _client(tmp_path, replies, limiter=None, **cfg):
  adapter = FakeAdapter(replies)
  clock = FakeClock()
  limiter = limiter or Limiter(
    100, clock=clock, sleep=clock.sleep, general_rps=1000.0
  )
  client = RoleClient(
    "operator", make_config(tmp_path, **cfg), limiter, adapter=adapter
  )
  return client, adapter, clock, limiter


def test_tier_caps_and_cli_defaults():
  assert policy.cap_for_tier("smoke") == 500
  assert policy.cap_for_tier("deep") == 2000
  with pytest.raises(ValueError):
    policy.cap_for_tier("weekly")
  smoke = cli.build_config(
    cli.build_parser().parse_args(
      ["--base-url", "https://h", "--report-dir", "/r"]
    )
  )
  deep = cli.build_config(
    cli.build_parser().parse_args(
      [
        "--base-url",
        "https://h",
        "--report-dir",
        "/r",
        "--tier",
        "deep",
        "--max-days",
        "2",
      ]
    )
  )
  assert (smoke.max_requests, smoke.max_days) == (500, 1)
  assert (deep.max_requests, deep.max_days, deep.max_jobs_per_day) == (
    2000,
    2,
    policy.TIER_SAMPLING["deep"]["max_jobs_per_day"],
  )
  assert smoke.expensive_rps == 2.0 and smoke.plot_poll_jobs == 2


def test_limiter_cap_counts_browser_subrequests():
  lim = Limiter(3, sleep=lambda s: None)
  lim.acquire()
  lim.charge(2)
  assert lim.remaining == 0
  with pytest.raises(CapExceeded):
    lim.acquire()
  with pytest.raises(CapExceeded):
    lim.charge(1)
  assert lim.used == 3


def test_expensive_reads_are_limited_to_two_per_second():
  clock = FakeClock()
  lim = Limiter(
    100, expensive_rps=2.0, general_rps=1000.0, clock=clock, sleep=clock.sleep
  )
  starts = []
  for _ in range(5):
    lim.acquire(expensive=True)
    starts.append(clock.now)
  gaps = [b - a for a, b in itertools.pairwise(starts)]
  assert all(gap >= 0.5 - 1e-9 for gap in gaps)
  assert sum(1 for t in starts if t < 1.0) <= 2


def test_repeated_429_slows_limiter():
  clock = FakeClock()
  lim = Limiter(100, general_rps=10.0, clock=clock, sleep=clock.sleep)
  lim.note_throttled()
  assert lim._rates["general"] == 10.0
  lim.note_throttled()
  assert lim._rates["general"] == 5.0
  assert policy.throttle_finding(lim.throttled).id == "LOAD-THROTTLED"
  assert policy.throttle_finding(1) is None


def test_retry_once_on_5xx_then_success_is_marked_retried(tmp_path):
  client, adapter, clock, lim = _client(
    tmp_path,
    [
      (503, {"Retry-After": "2"}, "busy"),
      (
        200,
        {"X-Request-ID": "rid-9", "Server-Timing": "cache;desc=hit"},
        '{"ok": true}',
      ),
    ],
  )
  resp = client.get("/api/home/")
  assert (resp.status, resp.retried, resp.request_id, resp.cache) == (
    200,
    True,
    "rid-9",
    "hit",
  )
  assert resp.json() == {"ok": True}
  assert len(adapter.sent) == 2 and lim.used == 2
  assert 2.0 in clock.sleeps
  assert adapter.sent[0].headers["User-Agent"] == (
    "hpcperfstats-site-smoke/8a0d2e83"
  )


def test_429_retry_honours_retry_after_and_counts_throttle(tmp_path):
  client, _, clock, lim = _client(
    tmp_path, [(429, {"Retry-After": "5"}, ""), (429, {}, "")]
  )
  resp = client.get("/api/jobs/")
  assert resp.status == 429 and resp.retried
  assert 5.0 in clock.sleeps
  assert lim.throttled == 2


def test_network_error_retried_once_then_raised(tmp_path):
  client, _, _, _ = _client(
    tmp_path, [requests.ConnectionError("down"), (200, {}, "ok")]
  )
  assert client.get("/").retried
  client, adapter, _, _ = _client(tmp_path, [requests.ConnectionError("down")])
  with pytest.raises(requests.ConnectionError):
    client.get("/")
  assert len(adapter.sent) == 2


def test_tls_error_post_and_retry_false_are_not_retried(tmp_path):
  client, adapter, _, _ = _client(tmp_path, [requests.exceptions.SSLError("x")])
  with pytest.raises(requests.exceptions.SSLError):
    client.get("/")
  assert len(adapter.sent) == 1
  client, adapter, _, _ = _client(tmp_path, [(502, {}, "")])
  assert client.request("POST", "/api/session/drop-staff/").status == 502
  assert client.get("/x", retry=False).retried is False
  assert len(adapter.sent) == 2


def test_api_key_header_only_on_that_request(tmp_path):
  client, adapter, _, _ = _client(tmp_path, [(200, {}, "")])
  client.get("/api/session/", api_key="k" * 64)
  client.get("/api/session/")
  assert adapter.sent[0].headers["X-API-Key"] == "k" * 64
  assert "X-API-Key" not in adapter.sent[1].headers


def test_role_jars_are_never_shared(tmp_path):
  ctx = make_ctx(
    tmp_path,
    adapter_factory=lambda: FakeAdapter(
      [(200, {"Set-Cookie": "sessionid=abc; Path=/"}, "")]
    ),
  )
  ctx.client_for("operator").get("/api/session/")
  assert ctx.client_for("operator").session.cookies.get("sessionid") == "abc"
  assert ctx.client_for("anon").session.cookies.get("sessionid") is None
  assert ctx.client_for("operator") is ctx.client_for("operator")
  with pytest.raises(ValueError):
    ctx.client_for("root")


def test_cap_exceeded_raised_by_client(tmp_path):
  lim = Limiter(1, sleep=lambda s: None)
  client, adapter, _, _ = _client(tmp_path, [(200, {}, "")], limiter=lim)
  client.get("/")
  with pytest.raises(CapExceeded):
    client.get("/")
  assert len(adapter.sent) == 1


@pytest.mark.parametrize(
  ("header", "expected"),
  [
    ("cache;desc=hit", "hit"),
    ('app;dur=12.5, db;dur=3, cache;desc="miss"', "miss"),
    ("cache;dur=0;desc=HIT", "hit"),
    ("app;dur=1", None),
    (None, None),
  ],
)
def test_server_timing_cache_parse(header, expected):
  assert parse_server_timing_cache(header) == expected


def test_retry_after_parse_bounds():
  assert parse_retry_after("0") == 0.0
  assert parse_retry_after("nonsense") == 1.0
  assert parse_retry_after("Thu, 01 Jan 1970 00:00:10 GMT", now=0.0) == 10.0
  assert parse_retry_after("Thu, 01 Jan 1970 00:00:10 GMT", now=100.0) == 0.0


def test_flake_policy_tags():
  passed = policy.apply_flake_policy(Finding("A", "info", "api", "edge"), True)
  assert (passed.severity, passed.tags) == ("warn", ["flaky"])
  failed = policy.apply_flake_policy(Finding("B", "fail", "api", "edge"), True)
  assert (failed.severity, failed.tags) == ("fail", ["retried"])
  clean = policy.apply_flake_policy(Finding("C", "info", "api", "edge"), False)
  assert (clean.severity, clean.tags) == ("info", [])
  na = policy.apply_flake_policy(Finding("D", "n/a", "api", "edge"), True)
  assert (na.severity, na.tags) == ("n/a", [])


def test_flaky_warn_names_the_first_attempt(tmp_path):
  """A retried probe was a warn whose message still read "as expected"."""
  client, _, _, _ = _client(tmp_path, [(502, {}, ""), (200, {}, "ok")])
  resp = client.get("/api/home/")
  assert (resp.retried, resp.first_attempt) == (True, "HTTP 502")
  client, _, _, _ = _client(
    tmp_path, [requests.ConnectionError("down"), (200, {}, "ok")]
  )
  assert client.get("/").first_attempt == "ConnectionError"
  client, _, _, _ = _client(tmp_path, [(200, {}, "ok")])
  assert client.get("/").first_attempt is None
  finding = policy.apply_flake_policy(
    Finding("API-NONSTAFF-MATRIX", "info", "api", "edge", "GET x: as expected"),
    resp.retried,
    resp.first_attempt,
  )
  assert finding.severity == "warn"
  assert finding.message == (
    "GET x: as expected; passed on retry; first attempt: HTTP 502"
  )


def _budgets(record_only: bool) -> dict:
  return {
    "record_only": record_only,
    "hang_timeout_s": 60,
    "default": {"warn_ms": 100, "fail_ms": 200},
    "routes": {"api/home/": {"warn_ms": 10, "fail_ms": 20}},
    "views": {},
  }


@pytest.mark.parametrize(
  ("ms", "klass", "severity"),
  [
    (5, "ok", "info"),
    (10, "warn", "warn"),
    (19.9, "warn", "warn"),
    (20, "fail", "fail"),
    (500, "fail", "fail"),
  ],
)
def test_budget_classes(ms, klass, severity):
  verdict = policy.classify_timing(_budgets(False), "routes", "api/home/", ms)
  assert (verdict.klass, verdict.severity, verdict.tags) == (
    klass,
    severity,
    (),
  )


def test_budget_default_and_record_only_mode():
  verdict = policy.classify_timing(_budgets(False), "views", "search", 150)
  assert (verdict.klass, verdict.warn_ms) == ("warn", 100.0)
  recorded = policy.budget_finding(_budgets(True), "routes", "api/home/", 50)
  assert recorded.severity == "info" and recorded.tags == ["record-only"]
  assert recorded.id == "LOAD-BUDGET-ROUTE" and recorded.layer == "load"
  assert policy.budget_finding(_budgets(True), "routes", "api/home/", 1) is None
  assert policy.record_only("skipped", True) == ("skipped", ())
  with pytest.raises(ValueError):
    policy.classify_timing(_budgets(False), "pages", "x", 1)


def test_committed_budgets_load_and_start_record_only(tmp_path):
  budgets = policy.load_budgets()
  assert budgets["record_only"] is True
  assert budgets["hang_timeout_s"] == 105
  bad = tmp_path / "budgets.json"
  bad.write_text(
    '{"record_only": true, "hang_timeout_s": 60, '
    '"default": {"warn_ms": 9, "fail_ms": 1}, '
    '"routes": {}, "views": {}}'
  )
  with pytest.raises(HarnessError, match="warn_ms > fail_ms"):
    policy.load_budgets(bad)


def test_admin_sections_get_their_server_bound_and_others_the_route():
  """Admin Monitor 2026-12-12: one 20 s route budget failed sections whose
  server bound is longer; a section with a documented bound gets it plus
  the margin, any other section falls back to the route entry."""
  budgets = policy.load_budgets()
  route = budgets["routes"][policy.ADMIN_ROUTE]
  margin = policy.SECTION_SETTLE_MARGIN_MS
  for section, bound in policy.ADMIN_SECTION_SERVER_BOUND_MS.items():
    name = policy.admin_section_route(section)
    assert budgets["routes"][name] == {
      "warn_ms": route["warn_ms"],
      "fail_ms": bound + margin,
    }
    assert policy.classify_timing(budgets, "routes", name, bound).klass == (
      "warn"
    )
  cache = policy.admin_section_route("cache")
  assert cache not in budgets["routes"]
  verdict = policy.classify_timing(budgets, "routes", cache, route["fail_ms"])
  assert (verdict.klass, verdict.fail_ms) == ("fail", route["fail_ms"])
  assert (
    policy.classify_timing(budgets, "routes", "api/nope/?section=x", 1).fail_ms
    == budgets["default"]["fail_ms"]
  )


def test_direct_admin_section_answer_is_graded_against_its_section_budget():
  """Admin Monitor 2026-12-12: direct API calls to
  ``/api/admin_monitor/?section=`` were not graded by their section's
  budget; a slow section within its server bound is a warn (the generic
  20 s route budget failed it), past the bound a fail."""
  budgets = policy.load_budgets()
  budgets["record_only"] = False
  url = "https://h/api/admin_monitor/?section=data_quality"
  bound = policy.ADMIN_SECTION_SERVER_BOUND_MS["data_quality"]
  route_fail = budgets["routes"][policy.ADMIN_ROUTE]["fail_ms"]
  assert route_fail < bound
  within = policy.admin_section_budget_finding(
    budgets, url, bound, role="operator"
  )
  assert (within.id, within.severity, within.role) == (
    "LOAD-BUDGET-ROUTE",
    "warn",
    "operator",
  )
  assert within.covers == [policy.admin_section_route("data_quality")]
  assert within.expected["fail_ms"] == bound + policy.SECTION_SETTLE_MARGIN_MS
  past = policy.admin_section_budget_finding(
    budgets, url, bound + policy.SECTION_SETTLE_MARGIN_MS
  )
  assert past.severity == "fail"
  assert policy.admin_section_budget_finding(budgets, url, 1) is None
  for other in (
    "https://h/api/admin_monitor/",
    "https://h/api/power_efficiency/?section=summary",
  ):
    assert policy.admin_section_budget_finding(budgets, other, 1e9) is None


def test_listed_admin_section_budget_wins_over_the_derived_one(tmp_path):
  path = tmp_path / "budgets.json"
  name = policy.admin_section_route("hosts")
  path.write_text(
    '{"record_only": true, "hang_timeout_s": 105, '
    '"default": {"warn_ms": 1, "fail_ms": 2}, '
    f'"routes": {{"{name}": {{"warn_ms": 3, "fail_ms": 4}}}}, "views": {{}}}}'
  )
  budgets = policy.load_budgets(path)
  assert budgets["routes"][name] == {"warn_ms": 3, "fail_ms": 4}
  telemetry = budgets["routes"][policy.admin_section_route("telemetry_health")]
  assert telemetry["warn_ms"] == 1


def test_client_read_timeout_is_the_budgets_hang_timeout(tmp_path):
  """``hang_timeout_s`` in budgets.json is the read timeout every request
  sends (it was a separate client constant the file did not change)."""

  class TimeoutAdapter(FakeAdapter):
    def send(self, request, **kwargs):
      self.timeouts = [*getattr(self, "timeouts", []), kwargs["timeout"]]
      return super().send(request, **kwargs)

  adapter = TimeoutAdapter()
  client = RoleClient(
    "anon", make_config(tmp_path), Limiter(10), adapter=adapter
  )
  client.get("/api/session/")
  hang = policy.load_budgets()["hang_timeout_s"]
  assert client.hang_timeout_s == hang
  assert adapter.timeouts[0][1] == hang


def _tls_material(tmp_path, hostname):
  x509 = pytest.importorskip("cryptography.x509")
  from cryptography.hazmat.primitives import hashes, serialization
  from cryptography.hazmat.primitives.asymmetric import ec
  from cryptography.x509.oid import NameOID

  def name(cn):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])

  now = dt.datetime.now(dt.UTC)
  ca_key = ec.generate_private_key(ec.SECP256R1())
  ca = (
    x509.CertificateBuilder()
    .subject_name(name("smoke test CA"))
    .issuer_name(name("smoke test CA"))
    .public_key(ca_key.public_key())
    .serial_number(1)
    .not_valid_before(now - dt.timedelta(days=1))
    .not_valid_after(now + dt.timedelta(days=1))
    .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
    .add_extension(
      x509.KeyUsage(
        digital_signature=True,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=True,
        crl_sign=True,
        encipher_only=False,
        decipher_only=False,
      ),
      True,
    )
    .add_extension(
      x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), False
    )
    .sign(ca_key, hashes.SHA256())
  )
  key = ec.generate_private_key(ec.SECP256R1())
  leaf = (
    x509.CertificateBuilder()
    .subject_name(name(hostname))
    .issuer_name(ca.subject)
    .public_key(key.public_key())
    .serial_number(2)
    .not_valid_before(now - dt.timedelta(days=1))
    .not_valid_after(now + dt.timedelta(days=1))
    .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), False)
    .add_extension(
      x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
      False,
    )
    .add_extension(
      x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), False
    )
    .sign(ca_key, hashes.SHA256())
  )
  pem = serialization.Encoding.PEM
  ca_file = tmp_path / "ca.pem"
  ca_file.write_bytes(ca.public_bytes(pem))
  chain = tmp_path / "leaf.pem"
  chain.write_bytes(
    leaf.public_bytes(pem)
    + key.private_bytes(
      pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
  )
  return ca_file, chain


def _serve_tls(chain):
  seen = {}

  class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
      seen["host"] = self.headers["Host"]
      seen["sni"] = getattr(self.connection, "smoke_sni", None)
      body = b"ok"
      self.send_response(200)
      self.send_header("Content-Length", str(len(body)))
      self.end_headers()
      self.wfile.write(body)

    def log_message(self, *args):
      return None

  server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
  ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
  ctx.minimum_version = ssl.TLSVersion.TLSv1_2
  ctx.load_cert_chain(chain)

  def remember_sni(sock, server_name, _ctx):
    sock.smoke_sni = server_name

  ctx.sni_callback = remember_sni
  server.socket = ctx.wrap_socket(server.socket, server_side=True)
  threading.Thread(target=server.serve_forever, daemon=True).start()
  return server, seen


def test_proxy_ip_mapping_keeps_host_sni_and_verifies_cert(tmp_path):
  hostname = "stats.smoke.invalid"
  ca_file, chain = _tls_material(tmp_path, hostname)
  server, seen = _serve_tls(chain)
  port = server.server_address[1]
  try:
    cfg = make_config(
      tmp_path,
      base_url=f"https://{hostname}:{port}",
      proxy_ip="127.0.0.1",
      ca_file=str(ca_file),
    )
    client = RoleClient("anon", cfg, Limiter(10))
    resp = client.get("/healthz")
    assert resp.status == 200 and resp.text == "ok"
    assert seen["host"] == f"{hostname}:{port}"
    assert seen["sni"] == hostname
    wrong = make_config(
      tmp_path,
      base_url=f"https://other.smoke.invalid:{port}",
      proxy_ip="127.0.0.1",
      ca_file=str(ca_file),
    )
    from site_smoke.client import HostResolverAdapter

    mismatched = RoleClient(
      "anon",
      wrong,
      Limiter(10),
      adapter=HostResolverAdapter("other.smoke.invalid", "127.0.0.1"),
    )
    with pytest.raises(requests.exceptions.SSLError):
      mismatched.get("/healthz")
  finally:
    server.shutdown()


def test_set_proxy_ip_rebuilds_clients_with_mapping(tmp_path):
  from site_smoke.client import HostResolverAdapter

  ctx = make_ctx(tmp_path)
  before = ctx.client_for("anon")
  ctx.set_proxy_ip("10.89.0.5")
  after = ctx.client_for("anon")
  assert after is not before
  adapter = after.session.get_adapter("https://stats.example/")
  assert isinstance(adapter, HostResolverAdapter)
  assert (adapter.hostname, adapter.ip) == ("stats.example", "10.89.0.5")


def test_static_assets_take_rate_tokens_but_not_the_request_cap(tmp_path):
  """nginx-served /static/ fetches (EDGE-SPA-CHUNKS) do no Django work."""
  client, adapter, _clock, limiter = _client(
    tmp_path, [(200, {}, "a"), (200, {}, "b"), (200, {}, "{}")]
  )
  client.get("/static/frontend/_next/static/chunks/a.js")
  client.get("/static/vendor/bokeh.0123456789abcdef.min.js")
  client.get("/api/session/")
  assert len(adapter.sent) == 3
  assert limiter.used == 1
