"""site_smoke container preflight: own host, public path, callback, commit."""

from __future__ import annotations

import pytest
import requests

from hpcperfstats.tests.test_site_smoke_auth import OPERATOR, site_ctx

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke import preflight
from site_smoke.finding import HarnessError
# isort: on


@pytest.fixture
def own_host(monkeypatch):
  monkeypatch.setattr(preflight, "ini_server_name", lambda: "stats.example")


def ids(ctx):
  return {f.id: f for f in ctx.findings}


def test_foreign_host_refused_before_any_request(tmp_path, monkeypatch):
  monkeypatch.setattr(preflight, "ini_server_name", lambda: "other.example")
  site, ctx = site_ctx(tmp_path)
  with pytest.raises(HarnessError) as err:
    preflight.run_preflight(ctx)
  assert err.value.finding_id == "PREFLIGHT-FOREIGN-HOST"
  assert site.log == []


def test_foreign_host_allowed_with_flag(tmp_path, monkeypatch):
  monkeypatch.setattr(preflight, "ini_server_name", lambda: "other.example")
  _, ctx = site_ctx(tmp_path, allow_foreign_host=True)
  preflight.run_preflight(ctx)
  assert ids(ctx)["PREFLIGHT-OWN-HOST"].severity == "info"


def test_unreadable_ini_is_a_harness_error(tmp_path, monkeypatch):
  def broken():
    raise OSError("no ini")

  monkeypatch.setattr(preflight, "ini_server_name", broken)
  site, ctx = site_ctx(tmp_path)
  with pytest.raises(HarnessError) as err:
    preflight.run_preflight(ctx)
  assert err.value.finding_id == "PREFLIGHT-INI"
  assert site.log == []


@pytest.mark.usefixtures("own_host")
def test_reachable_public_path_records_info_and_no_edge_warning(tmp_path):
  _, ctx = site_ctx(tmp_path)
  preflight.run_preflight(ctx)
  found = ids(ctx)
  assert found["PREFLIGHT-PUBLIC-URL"].severity == "info"
  assert "EDGE-PATH-NOT-TESTED" not in found
  assert ctx.config.proxy_ip is None


@pytest.mark.usefixtures("own_host")
def test_unreachable_public_path_falls_back_to_proxy_ip(tmp_path, monkeypatch):
  site, ctx = site_ctx(tmp_path)
  site.down = True
  asked = []

  def resolve(name):
    asked.append(name)
    if name == "hpcperfstats_proxy_1":
      raise OSError("no such host")
    site.down = False
    return "10.89.0.5"

  monkeypatch.setattr(preflight, "resolve_host", resolve)
  preflight.run_preflight(ctx)
  assert asked == ["hpcperfstats_proxy_1", "proxy"]
  assert ctx.config.proxy_ip == "10.89.0.5"
  found = ids(ctx)
  assert found["EDGE-PATH-NOT-TESTED"].severity == "warn"
  assert "10.89.0.5" in found["PREFLIGHT-PUBLIC-URL"].message


@pytest.mark.usefixtures("own_host")
def test_unresolvable_proxy_is_a_harness_error(tmp_path, monkeypatch):
  site, ctx = site_ctx(tmp_path)
  site.down = True

  def resolve(name):
    raise OSError("nxdomain")

  monkeypatch.setattr(preflight, "resolve_host", resolve)
  with pytest.raises(HarnessError) as err:
    preflight.run_preflight(ctx)
  assert err.value.finding_id == "PREFLIGHT-UNREACHABLE"


@pytest.mark.usefixtures("own_host")
def test_proxy_still_unreachable_is_a_harness_error(tmp_path, monkeypatch):
  site, ctx = site_ctx(tmp_path)
  site.down = True
  monkeypatch.setattr(preflight, "resolve_host", lambda name: "10.89.0.5")
  with pytest.raises(HarnessError) as err:
    preflight.run_preflight(ctx)
  assert err.value.finding_id == "PREFLIGHT-UNREACHABLE"


@pytest.mark.usefixtures("own_host")
def test_preset_proxy_ip_is_used_and_flagged(tmp_path):
  _, ctx = site_ctx(tmp_path, proxy_ip="10.89.0.9")
  preflight.run_preflight(ctx)
  assert ids(ctx)["EDGE-PATH-NOT-TESTED"].severity == "warn"


@pytest.mark.usefixtures("own_host")
def test_tls_error_is_fatal_and_never_falls_back(tmp_path, monkeypatch):
  site, ctx = site_ctx(tmp_path)

  def tls(req):
    raise requests.exceptions.SSLError("bad cert")

  site.overrides[("GET", "/")] = tls
  monkeypatch.setattr(
    preflight, "resolve_host", lambda n: pytest.fail("no fallback on TLS")
  )
  with pytest.raises(HarnessError) as err:
    preflight.run_preflight(ctx)
  assert err.value.finding_id == "PREFLIGHT-TLS"


@pytest.mark.parametrize(
  ("status", "location", "severity"),
  [
    (301, "https://stats.example/oauth_callback/", "info"),
    (302, "/oauth_callback/", "info"),
    (404, None, "fail"),
    (200, None, "warn"),
    (301, "/elsewhere/", "warn"),
  ],
)
def test_oauth_callback_classification(status, location, severity):
  finding = preflight.oauth_callback_finding(status, location)
  assert finding.id == "PREFLIGHT-OAUTH-CALLBACK"
  assert finding.severity == severity
  assert finding.actual == {"status": status, "location": location}


@pytest.mark.usefixtures("own_host")
def test_slashless_callback_404_is_recorded_not_fatal(tmp_path):
  _, ctx = site_ctx(tmp_path)
  preflight.run_preflight(ctx)
  assert ids(ctx)["PREFLIGHT-OAUTH-CALLBACK"].severity == "fail"


@pytest.mark.parametrize(
  ("a", "b", "want"),
  [
    ("8a0d2e83", "8a0d2e83" + "f" * 32, True),
    ("8A0D2E83", "8a0d2e83", True),
    ("8a0d2e83", "1a0d2e83", False),
    ("", "8a0d2e83", None),
    ("8a0d", "8a0d2e83", None),
    (None, None, None),
  ],
)
def test_commits_match(a, b, want):
  assert preflight.commits_match(a, b) is want


@pytest.mark.usefixtures("own_host")
def test_deploy_skew_from_staff_session_build(tmp_path):
  site, ctx = site_ctx(tmp_path, checkout_commit="deadbeef1")
  preflight.run_preflight(ctx)
  skew = ids(ctx)["DEPLOY-SKEW"]
  assert skew.severity == "warn"
  assert skew.actual == site.build["commit"]
  assert ctx.session_identity["operator"]["is_staff"] is True
  first = ctx.client_for("operator").session.get_adapter("https://x/").sent[0]
  assert first["headers"]["X-API-Key"] == OPERATOR


@pytest.mark.usefixtures("own_host")
def test_deploy_skew_unknown_without_operator_or_h1(tmp_path):
  _site, ctx = site_ctx(tmp_path, operator=False)
  preflight.run_preflight(ctx)
  assert "no staff session" in ids(ctx)["DEPLOY-SKEW"].message
  site2, ctx2 = site_ctx(tmp_path)
  site2.build = {"commit": None}
  preflight.run_preflight(ctx2)
  assert "H1" in ids(ctx2)["DEPLOY-SKEW"].message
  assert ids(ctx2)["DEPLOY-SKEW"].severity == "info"


@pytest.mark.usefixtures("own_host")
def test_non_staff_profile_never_opens_operator_session(tmp_path):
  _, ctx = site_ctx(tmp_path, profile="non-staff")
  preflight.run_preflight(ctx)
  assert "operator" not in ctx.clients


def test_proxy_ip_candidates_dedupe():
  assert preflight.proxy_ip_candidates({"proxy": "proxy"}) == ["proxy"]
