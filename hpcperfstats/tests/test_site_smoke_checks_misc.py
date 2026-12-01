"""site_smoke AUTH-* checks, anonymous matrix, proxy mapping, profiles."""

from __future__ import annotations

import pytest
import requests

from hpcperfstats.tests.test_site_smoke_auth import OPERATOR, TEST_KEY, site_ctx

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke import auth, registry
from site_smoke.checks import api
from site_smoke.checks import auth as auth_checks
from site_smoke.client import HostResolverAdapter
# isort: on


def ready_ctx(tmp_path, **kw):
  site, ctx = site_ctx(tmp_path, test_key=TEST_KEY, **kw)
  auth.bootstrap(ctx)
  return site, ctx


def severities(findings):
  return [f.severity for f in findings]


def test_anon_401(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  assert severities(auth_checks.auth_anon_401(ctx)) == ["info"]
  site.overrides[("GET", "/api/session/")] = (401, {"detail": "x"})
  assert severities(auth_checks.auth_anon_401(ctx)) == ["fail"]


def test_oauth_cancel_redirects_to_logout(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  findings = list(auth_checks.auth_oauth_cancel(ctx))
  assert severities(findings) == ["info", "info"]
  callback = next(r for _, r in site.log if r["path"] == "/oauth_callback/")
  assert callback["query"] == {"state": ["st4te"], "error": ["access_denied"]}
  role_adapters = {
    id(c.session.get_adapter("https://x/")) for c in ctx.clients.values()
  }
  cancel_adapters = {
    id(a) for a, r in site.log if r["path"] in ("/login/", "/oauth_callback/")
  }
  assert not cancel_adapters & role_adapters


def test_oauth_cancel_500_names_missing_fix(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  site.overrides[("GET", "/oauth_callback/")] = (500, "<h1>err</h1>")
  last = list(auth_checks.auth_oauth_cancel(ctx))[-1]
  assert last.severity == "fail"
  assert "no-code fix not deployed" in last.message


def test_oauth_cancel_without_state_stops(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  site.overrides[("GET", "/login/")] = (302, {"Location": "https://t/a"})
  assert severities(auth_checks.auth_oauth_cancel(ctx)) == ["fail"]


@pytest.mark.parametrize(
  ("status", "location", "ok"),
  [
    (302, "/logout", True),
    (302, "https://stats.example/logout/", True),
    (302, "/", False),
    (500, None, False),
    (200, None, False),
  ],
)
def test_cancel_verdict(status, location, ok):
  assert auth_checks.cancel_verdict(status, location)[0] is ok


def test_oauth_state_extraction():
  assert auth_checks.oauth_state("https://t/a?redirect_uri=x&state=s1") == "s1"
  assert auth_checks.oauth_state(None) is None


def test_login_prompt_keeps_next(tmp_path):
  _, ctx = ready_ctx(tmp_path)
  assert severities(auth_checks.auth_login_prompt(ctx)) == ["info"]


def test_apikey_header_and_authz_use_fresh_jars(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  before = dict(ctx.clients)
  assert severities(auth_checks.auth_apikey_header(ctx)) == ["info"]
  assert severities(auth_checks.auth_apikey_authz(ctx)) == ["info", "info"]
  assert ctx.clients == before
  keyed = [r for _, r in site.log if "X-API-Key" in r["headers"]]
  assert {r["headers"]["X-API-Key"] for r in keyed} == {OPERATOR, TEST_KEY}


def test_apikey_authz_fails_when_nonstaff_key_reaches_staff_route(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  site.keys[TEST_KEY]["is_staff"] = True
  assert severities(auth_checks.auth_apikey_authz(ctx)) == ["info", "fail"]


def test_bad_key_401(tmp_path):
  _site, ctx = ready_ctx(tmp_path)
  finding = next(auth_checks.auth_bad_key_401(ctx))
  assert finding.severity == "info"
  assert finding.repro and auth_checks.BAD_KEY not in finding.repro


def test_logout_only_in_throwaway_jar(tmp_path):
  site, ctx = ready_ctx(tmp_path, sessionid="pasted1")
  sid = ctx.client_for("nonstaff").session.cookies.get("sessionid")
  assert severities(auth_checks.auth_logout(ctx)) == ["info"]
  assert sid in site.sessions
  logout_cookies = [r["sid"] for _, r in site.log if r["path"] == "/logout/"]
  assert "pasted1" not in logout_cookies and sid not in logout_cookies


def test_logout_that_keeps_session_fails(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  site.overrides[("GET", "/logout/")] = (302, {"Location": "/"})
  assert severities(auth_checks.auth_logout(ctx)) == ["fail"]


def test_oauth_callback_with_pasted_session(tmp_path):
  site, ctx = ready_ctx(tmp_path, sessionid="pasted1")
  site.sessions["pasted1"] = {
    "username": "u",
    "is_staff": False,
    "access_token": "tapis",
  }
  assert severities(auth_checks.auth_oauth_callback(ctx)) == ["info", "info"]
  assert ctx.session_identity["oauth"]["logged_in"] is True
  oauth_adapter = ctx.client_for("oauth").session.get_adapter("https://x/")
  assert all("X-API-Key" not in r["headers"] for r in oauth_adapter.sent)


def test_oauth_callback_with_expired_paste_fails(tmp_path):
  _, ctx = ready_ctx(tmp_path, sessionid="stale")
  found = list(auth_checks.auth_oauth_callback(ctx))
  assert found[0].severity == "fail" and "expired" in found[0].message


@pytest.mark.parametrize("flag", ["non_interactive", "no_oauth"])
def test_oauth_check_is_na_when_disabled(tmp_path, flag):
  site, ctx = ready_ctx(tmp_path, sessionid="pasted1", **{flag: True})
  before = len(site.log)
  chk = registry.REGISTRY["AUTH-OAUTH-CALLBACK"]
  registry.run_checks(ctx, {chk.id: chk})
  assert [(f.id, f.severity) for f in ctx.findings] == [
    ("AUTH-OAUTH-CALLBACK", "n/a")
  ]
  assert len(site.log) == before


def test_staff_checks_na_under_non_staff_profile(tmp_path):
  _site, ctx = ready_ctx(tmp_path, profile="non-staff")
  wanted = ("API-STAFF-MATRIX", "CACHE-CROSS-ROLE", "API-SIDE-EFFECTS")
  registry.run_checks(ctx, {i: registry.REGISTRY[i] for i in wanted})
  assert {f.id: f.severity for f in ctx.findings} == dict.fromkeys(
    wanted, "n/a"
  )
  assert "operator" not in ctx.clients


def test_nonstaff_bootstrap_reports_source(tmp_path):
  _, ctx = ready_ctx(tmp_path)
  finding = next(auth_checks.nonstaff_bootstrap(ctx))
  assert finding.severity == "info" and "stored test key" in finding.message
  ctx.session_identity["nonstaff"] = {"is_staff": True}
  assert next(auth_checks.nonstaff_bootstrap(ctx)).severity == "fail"


def test_anonymous_matrix_on_conforming_site(tmp_path, monkeypatch):
  monkeypatch.setattr(api, "shape_doc", lambda: {"paths": {}})
  _, ctx = ready_ctx(tmp_path)
  findings = list(api.api_anon_matrix(ctx))
  assert findings and all(f.severity == "info" for f in findings)
  assert all(f.role == "anon" for f in findings)


def test_proxy_ip_mapping_keeps_hostname_for_tls_and_host(tmp_path):
  _, ctx = site_ctx(tmp_path)
  ctx.adapter_factory = None
  ctx.set_proxy_ip("10.89.0.5")
  adapter = ctx.client_for("anon").session.get_adapter("https://stats.example/")
  assert isinstance(adapter, HostResolverAdapter)
  request = requests.Request("GET", "https://stats.example/api/home/").prepare()
  host_params, pool_kwargs = adapter.build_connection_pool_key_attributes(
    request, True
  )
  assert host_params["host"] == "10.89.0.5"
  assert pool_kwargs["server_hostname"] == "stats.example"
  assert pool_kwargs["assert_hostname"] == "stats.example"
  adapter.add_headers(request)
  assert request.headers["Host"] == "stats.example"
