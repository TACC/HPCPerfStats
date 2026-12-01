"""site_smoke ACCESS-OBJECT-SCOPE and ACCESS-STAFF-403."""

from __future__ import annotations

import types

import pytest

from hpcperfstats.tests.test_site_smoke_auth import TEST_KEY, USER, site_ctx

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke import auth
from site_smoke.checks import access
# isort: on

OUTSIDE = "9999"


class Truth:
  def __init__(self, result=OUTSIDE):
    self.result = result
    self.asked = []

  def jid_outside_accounts(self, username):
    self.asked.append(username)
    return self.result


def ready_ctx(tmp_path, truth=None, jobs_nj=3):
  site, ctx = site_ctx(tmp_path, test_key=TEST_KEY)
  auth.bootstrap(ctx)
  ctx.truth = truth
  site.bodies["api/jobs/"] = {"job_list": [], "nj": jobs_nj}

  def scoped(req, sess):
    if OUTSIDE in req["path"] and not sess["is_staff"]:
      return 403, {"error": "Not allowed to view this job"}
    return {"ok": True}

  for template in access.SCOPE_TEMPLATES:
    site.bodies[template] = scoped
  return site, ctx


def test_outside_account_job_is_refused_on_every_job_route(tmp_path):
  truth = Truth()
  site, ctx = ready_ctx(tmp_path, truth)
  findings = list(access.access_object_scope(ctx))
  assert truth.asked == [USER]
  assert [f.severity for f in findings] == ["info"] * 3
  assert sorted(f.covers[0] for f in findings) == sorted(access.SCOPE_TEMPLATES)
  paths = [r["path"] for _, r in site.log if OUTSIDE in r["url"]]
  assert paths == [
    f"/api/jobs/{OUTSIDE}/",
    f"/api/jobs/{OUTSIDE}/cpu/",
    f"/api/jobs/{OUTSIDE}/plots/",
  ]


def test_host_plot_is_never_part_of_the_scope_check(tmp_path):
  site, ctx = ready_ctx(tmp_path, Truth())
  list(access.access_object_scope(ctx))
  assert "api/host_plot/" not in access.SCOPE_TEMPLATES
  assert not any("/api/host_plot/" in r["path"] for _, r in site.log)


def test_leaked_job_is_a_fail_and_404_a_warn(tmp_path):
  site, ctx = ready_ctx(tmp_path, Truth())
  site.bodies["api/jobs/<str:pk>/"] = {"jid": OUTSIDE}
  site.bodies["api/jobs/<str:pk>/plots/"] = (404, {"error": "Job not found"})
  found = {f.covers[0]: f for f in access.access_object_scope(ctx)}
  assert found["api/jobs/<str:pk>/"].severity == "fail"
  assert found["api/jobs/<str:pk>/plots/"].severity == "warn"
  assert found["api/jobs/<str:jid>/<str:type_name>/"].severity == "info"


def test_no_jobs_for_identity_warns_vacuous(tmp_path):
  _, ctx = ready_ctx(tmp_path, Truth(), jobs_nj=0)
  findings = list(access.access_object_scope(ctx))
  assert findings[0].severity == "warn"
  assert "vacuous" in findings[0].message


@pytest.mark.parametrize(
  ("truth", "needle"),
  [
    (None, "not open"),
    (types.SimpleNamespace(), "found no job"),
    (Truth(result=None), "found no job"),
  ],
)
def test_scope_skipped_without_truth_or_target(tmp_path, truth, needle):
  _, ctx = ready_ctx(tmp_path, truth)
  findings = list(access.access_object_scope(ctx))
  assert [f.severity for f in findings] == ["skipped"]
  assert needle in findings[0].message


@pytest.mark.parametrize(
  "value",
  [OUTSIDE, int(OUTSIDE), {"jid": OUTSIDE}, types.SimpleNamespace(jid=OUTSIDE)],
)
def test_outside_jid_accepts_truth_result_shapes(tmp_path, value):
  _, ctx = ready_ctx(tmp_path, Truth(result=value))
  assert access.outside_jid(ctx, USER) == OUTSIDE


def test_scope_verdict_table():
  assert access.scope_verdict(403)[0] == "info"
  assert access.scope_verdict(202)[0] == "fail"
  assert access.scope_verdict(500)[0] == "fail"


def test_staff_routes_as_nonstaff_all_403(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  findings = [
    f for f in access.access_staff_403(ctx) if f.id == "ACCESS-STAFF-403"
  ]
  assert findings and all(f.severity == "info" for f in findings)
  assert all(f.layer == "access" for f in findings)
  posts = [r for _, r in site.log if r["method"] == "POST"]
  assert {r["path"] for r in posts} == {
    "/api/session/drop-staff/",
    "/api/cache/invalidate-page/",
  }
  assert all("X-CSRFToken" in r["headers"] for r in posts)
  sid = ctx.client_for("nonstaff").session.cookies.get("sessionid")
  assert site.sessions[sid]["is_staff"] is False


def test_staff_route_open_to_nonstaff_fails(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  site.overrides[("GET", "/api/job_monitor/")] = (200, {"ok": True})
  found = {
    f.covers[0]: f
    for f in access.access_staff_403(ctx)
    if f.id == "ACCESS-STAFF-403"
  }
  assert found["api/job_monitor/"].severity == "fail"


def test_truth_query_error_is_skipped_not_crash(tmp_path):
  class Broken:
    def jid_outside_accounts(self, username):
      raise TimeoutError("statement timeout")

  _, ctx = ready_ctx(tmp_path, Broken())
  findings = list(access.access_object_scope(ctx))
  assert [f.severity for f in findings] == ["skipped"]
  assert "TimeoutError" in findings[0].message
