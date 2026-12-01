"""site_smoke CACHE-CROSS-ROLE: nonce URL, request order, Vary detection."""

from __future__ import annotations

import re

from hpcperfstats.tests.site_smoke_import import CHECKOUT_ROOT
from hpcperfstats.tests.test_site_smoke_auth import TEST_KEY, site_ctx

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke import auth
from site_smoke.checks import access
from site_smoke.samples import JobSample, Samples
# isort: on

MACHINE = CHECKOUT_ROOT / "hpcperfstats" / "site" / "lib" / "machine"
JOB = JobSample(
  "4242",
  "2026-11-29",
  "first",
  "alice",
  "acct",
  "normal",
  ["c001.example"],
  ["cpu"],
)


def ready_ctx(tmp_path):
  site, ctx = site_ctx(tmp_path, test_key=TEST_KEY)
  auth.bootstrap(ctx)
  ctx.samples = Samples(7, ["2026-11-29"], [], None, None, [JOB], [], [], [])
  return site, ctx


def cached_views_in_source():
  source = (MACHINE / "api.py").read_text(encoding="utf-8")
  views = re.findall(
    r"^@dynamic_cache_page\(.*?\n(?:@.*\n)*def (\w+)\(", source, re.MULTILINE
  )
  urls = (MACHINE / "api_urls.py").read_text(encoding="utf-8")
  route = {
    fn: "api/" + path
    for path, fn in re.findall(r'path\("([^"]*)",\s*api\.(\w+)\)', urls)
  }
  return {route[v] for v in views}


def test_cached_routes_match_dynamic_cache_page_views():
  assert set(access.CACHED_ROUTES) == cached_views_in_source()


def test_nonce_param_is_not_a_metric_filter():
  assert not access.NONCE_PARAM.startswith("metrics")


def test_nonce_path_appends_and_replaces():
  assert access.nonce_path("/api/home/", "n", "1") == "/api/home/?n=1"
  assert (
    access.nonce_path("/api/jobs/?a=b&n=old", "n", "new")
    == "/api/jobs/?a=b&n=new"
  )


def test_vary_detection_is_case_insensitive():
  assert access.varies_on_identity({"Vary": "Cookie,X-HPC-CACHE-IDENTITY"})
  assert not access.varies_on_identity({"Vary": "Cookie, X-Hpc-Cache"})
  assert not access.varies_on_identity({})


def test_request_order_and_shared_nonce_url(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  findings = list(access.cache_cross_role(ctx))
  assert [f.severity for f in findings] == ["info"] * len(access.CACHED_ROUTES)
  roles = {
    id(ctx.clients[r].session.get_adapter("https://x/")): r
    for r in ("operator", "anon", "nonstaff")
  }
  nonce_reqs = [
    (roles.get(id(adapter), "logged-out"), req["url"])
    for adapter, req in site.log
    if access.NONCE_PARAM in req["url"]
  ]
  per_route = [nonce_reqs[i : i + 4] for i in range(0, len(nonce_reqs), 4)]
  assert len(per_route) == len(access.CACHED_ROUTES)
  nonces = set()
  for group in per_route:
    assert [r for r, _ in group] == [
      "operator",
      "anon",
      "nonstaff",
      "logged-out",
    ]
    assert len({u for _, u in group}) == 1
    nonces.add(re.search(r"smoke_nonce=([^&]+)", group[0][1]).group(1))
  assert len(nonces) == 1 and nonces.pop().startswith("7-")


def test_missing_vary_identity_fails_naming_s5(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  site.vary_identity = False
  found = {f.covers[0]: f for f in access.cache_cross_role(ctx)}
  assert found["api/home/"].severity == "fail"
  assert "S5" in found["api/home/"].message
  assert found["api/home/"].log_window is not None


def test_identity_blind_cache_leak_fails(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  site.leak_cache = True
  site.bodies["api/jobs/"] = lambda req, sess: {
    "job_list": [{"jid": "1", "sample_count": 9}] if sess["is_staff"] else [],
    "nj": 1,
  }
  found = {f.covers[0]: f for f in access.cache_cross_role(ctx)}
  message = found["api/jobs/"].message
  assert found["api/jobs/"].severity == "fail"
  assert "staff-only keys ['sample_count']" in message
  assert "cache hit" in message


def test_staff_route_nonstaff_must_get_403(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  site.overrides[("GET", "/api/job_monitor/")] = lambda req: (
    (200, {"ok": True}, {"Vary": "X-Hpc-Cache-Identity"})
    if req["sid"]
    else (401, {"detail": "x", "login_url": "/login_prompt"})
  )
  found = {f.covers[0]: f for f in access.cache_cross_role(ctx)}
  assert "expected 403" in found["api/job_monitor/"].message


def test_job_routes_skipped_without_sample(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  ctx.samples = None
  site.bodies["api/home/"] = {"date_list": []}
  found = {f.covers[0]: f for f in access.cache_cross_role(ctx)}
  assert found["api/host_plot/"].severity == "skipped"
  assert found["api/jobs/<str:jid>/<str:type_name>/"].severity == "skipped"
  assert found["api/home/"].severity == "info"
