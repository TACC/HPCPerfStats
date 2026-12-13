"""site_smoke API layer: role expectations, OpenAPI shapes, edge statuses."""

from __future__ import annotations

import pytest

from hpcperfstats.tests.test_site_smoke_auth import TEST_KEY, site_ctx

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke import auth, policy, registry
from site_smoke.checks import access, api
from site_smoke.checks import auth as auth_checks
from site_smoke.client import SmokeResponse
from site_smoke.helpers import route_catalog
from site_smoke.samples import JobSample, Samples
# isort: on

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


def resp(status, body="", **headers):
  return SmokeResponse(
    status, headers, body, "https://h/x", 1.0, None, False, None
  )


@pytest.fixture
def no_shapes(monkeypatch):
  monkeypatch.setattr(api, "shape_doc", lambda: {"paths": {}})


def ready_ctx(tmp_path, **kw):
  site, ctx = site_ctx(tmp_path, test_key=TEST_KEY, **kw)
  auth.bootstrap(ctx)
  ctx.samples = Samples(7, ["2026-11-29"], [], None, None, [JOB], [], [], [])
  return site, ctx


def by_template(findings):
  return {f.covers[0]: f for f in findings if f.covers}


def test_every_catalog_template_is_covered_by_leaf_checks():
  covered = set()
  for module in (api, access, auth_checks):
    for chk in registry.REGISTRY.values():
      if chk.fn.__module__ == module.__name__:
        covered |= set(chk.covers_routes)
  assert covered == set(route_catalog().EXPECTED_ROUTE_TEMPLATES)


def test_route_tables_partition_api_templates():
  api_templates = {
    t for t in route_catalog().EXPECTED_ROUTE_TEMPLATES if t.startswith("api/")
  }
  tabled = set(api.ROUTE_ACCESS) | set(api.POST_ROUTES)
  assert not set(api.ROUTE_ACCESS) & set(api.POST_ROUTES)
  assert api_templates - tabled == {"api/sacct/ingest/", "api/test-login/user/"}


def test_anon_expectations():
  probes = {
    p.template: p for p in api.anon_probes(api.concrete_paths(api.PLACEHOLDER))
  }
  assert probes["api/schema/"].expect == {200}
  assert probes["api/pub/cluster-dashboard/"].expect == {200}
  assert probes["api/home/"].expect == {401} and probes["api/home/"].login_url
  assert probes["api/admin_monitor/"].expect == {401}
  assert probes[""].location == "/machine/"
  assert probes["api-key/"].location == "/machine/api-key"
  for template in api.POST_ROUTES:
    assert probes[template].method == "POST"
    assert probes[template].expect == {401, 403}
    assert not probes[template].csrf


def test_signed_in_expectations_per_role():
  paths = api.concrete_paths(api.PLACEHOLDER)
  public_auth = frozenset({"public", "auth"})
  nonstaff = {
    p.template: p.expect
    for p in api.role_probes(paths, "nonstaff", api.PLACEHOLDER, public_auth)
  }
  assert "api/admin_monitor/" not in nonstaff
  assert nonstaff["api/home/"] == {200}
  assert nonstaff["api/jobs/<str:pk>/"] == {200, 403}
  staff = {
    p.template: p.expect
    for p in api.role_probes(
      paths, "operator", api.PLACEHOLDER, public_auth | {"staff"}
    )
  }
  assert staff["api/jobs/<str:pk>/"] == {200}
  assert staff["api/jobs/<str:pk>/plots/"] == {200, 202}
  assert staff["api/health/ready/"] == {200, 503}
  assert staff["api/jobs/<str:jid>/<str:type_name>/"] == {200, 404}
  known = api.Target("1", "u", "h", "2026-01-01", "cpu", True)
  assert api._expected_ok(
    "api/jobs/<str:jid>/<str:type_name>/", "operator", known
  ) == {200}


def test_concrete_paths_use_sample_and_cheap_admin_section():
  target = api.Target(
    "4242", "alice", "c001.example", "2026-11-29", "gpu", True
  )
  paths = api.concrete_paths(target)
  assert paths["api/jobs/<str:pk>/"] == "/api/jobs/4242/"
  assert paths["api/jobs/<str:jid>/<str:type_name>/"] == "/api/jobs/4242/gpu/"
  assert "host=c001.example" in paths["api/host_plot/"]
  assert paths["api/admin_monitor/"] == "/api/admin_monitor/?section=cache"
  assert paths["api/job_monitor/gpu/"].endswith("username=alice")
  assert paths["api/power_efficiency/"] == (
    "/api/power_efficiency/?days=7&section=summary"
  )


def test_power_efficiency_is_a_throttled_staff_route():
  """The staff page's API must be probed as staff-only (401 anonymous,
  403 non-staff, 200 staff) under the expensive-read budget."""
  paths = api.concrete_paths(api.PLACEHOLDER)
  template = "api/power_efficiency/"
  assert api.ROUTE_ACCESS[template] == "staff"
  assert template in api.EXPENSIVE_TEMPLATES
  anon = {p.template: p for p in api.anon_probes(paths)}
  assert anon[template].expect == {401}
  public_auth = frozenset({"public", "auth"})
  nonstaff = {
    p.template
    for p in api.role_probes(paths, "nonstaff", api.PLACEHOLDER, public_auth)
  }
  assert template not in nonstaff
  staff = {
    p.template: p
    for p in api.role_probes(
      paths, "operator", api.PLACEHOLDER, public_auth | {"staff"}
    )
  }
  assert staff[template].expect == {200}
  assert staff[template].expensive
  denied = {p.template: p for p in access.staff_route_probes(paths)}
  assert denied[template].expect == {403}


def test_to_json_schema_resolves_refs_and_nullable():
  doc = {
    "components": {
      "schemas": {
        "Node": {
          "type": "object",
          "properties": {
            "name": {"type": "string", "nullable": True},
            "child": {"$ref": "#/components/schemas/Node"},
          },
          "required": ["name"],
        }
      }
    }
  }
  schema = api.to_json_schema({"$ref": "#/components/schemas/Node"}, doc)
  assert schema["properties"]["child"] == {}
  assert api.schema_errors(schema, {"name": None}) == []
  assert api.schema_errors(schema, {"name": 3})
  assert api.schema_errors(schema, {}) == ["$: 'name' is a required property"]


def test_real_openapi_session_shape():
  doc = api.load_openapi()
  schema = api.response_schema(doc, "api/session/", "GET", 200)
  good = {"logged_in": True, "username": "u", "is_staff": False}
  assert api.schema_errors(schema, good) == []
  assert api.schema_errors(schema, {"logged_in": "yes", "username": "u"})
  assert api.response_schema(doc, "api/jobs/<str:pk>/", "GET", 200)
  assert api.response_schema(doc, "api/session/", "GET", 418) is None


def test_evaluate_flags_shape_and_content_type():
  doc = api.load_openapi()
  probe = api.Probe("api/session/", "GET", "/api/session/", frozenset({200}))
  bad_shape = resp(
    200, '{"logged_in": 1}', **{"Content-Type": "application/json"}
  )
  out = api.evaluate(probe, "nonstaff", bad_shape, doc)
  assert not out.ok and any(p.startswith("shape:") for p in out.problems)
  html = resp(200, "<h1>", **{"Content-Type": "text/html"})
  assert (
    "content type" in api.evaluate(probe, "nonstaff", html, None).problems[0]
  )


def test_route_specific_rules():
  problems, _ = api.route_specific(
    "api/session/", "nonstaff", 200, {"build": {}}
  )
  assert problems == ["non-staff /api/session/ exposes build identity"]
  _, side = api.route_specific(
    "api/session/", "operator", 200, {"is_staff": True}
  )
  assert [f.id for f in side] == ["H1-ABSENT"]
  problems, _ = api.route_specific(
    "api/user-api-key/", "operator", 200, {"raw_key": "f" * 64}
  )
  assert "minted" in problems[0]
  problems, _ = api.route_specific(
    "api/jobs/", "nonstaff", 200, {"aggregates": {"queue_wait_mean_hours": 1}}
  )
  assert "staff-only" in problems[0]


def test_readiness_503_names_failing_checks():
  body = {
    "ok": False,
    "checks": [
      {"name": "db", "ok": False, "detail": "x"},
      {"name": "valkey", "ok": True, "detail": ""},
    ],
  }
  problems, side = api.route_specific(
    "api/health/ready/", "operator", 503, body
  )
  assert problems == []
  assert side[0].id == "API-HEALTH-READY" and "['db']" in side[0].message
  problems, _ = api.route_specific(
    "api/health/ready/", "operator", 200, {"ok": True}
  )
  assert problems == ["readiness body has no checks list"]


def test_user_api_key_failure_never_keeps_body(tmp_path):
  _, ctx = ready_ctx(tmp_path)
  probe = api.Probe(
    "api/user-api-key/", "GET", "/api/user-api-key/", frozenset({418})
  )
  findings = list(api.run_matrix(ctx, "X-T", "nonstaff", [probe]))
  main = next(f for f in findings if f.id == "X-T")
  assert main.severity == "fail" and main.body_excerpt is None


@pytest.mark.usefixtures("no_shapes")
@pytest.mark.parametrize(
  ("section_limits", "expected"),
  [({"warn_ms": 0, "fail_ms": 1e9}, ["warn"]), ({"warn_ms": 1e9}, [])],
)
def test_matrix_grades_admin_monitor_answers_by_section_budget(
  tmp_path, section_limits, expected
):
  """Admin Monitor 2026-12-12: a direct ``?section=`` call is graded
  against that section's budget, not the generic route budget (which here
  fails every answer)."""
  _, ctx = ready_ctx(tmp_path)
  name = policy.admin_section_route("cache")
  ctx.budgets = {
    "record_only": False,
    "default": {"warn_ms": 1e9, "fail_ms": 2e9},
    "routes": {
      policy.ADMIN_ROUTE: {"warn_ms": 0, "fail_ms": 0},
      name: {"fail_ms": 2e9, **section_limits},
    },
    "views": {},
  }
  probe = api.Probe(
    policy.ADMIN_ROUTE,
    "GET",
    "/api/admin_monitor/?section=cache",
    frozenset({200}),
  )
  findings = list(api.run_matrix(ctx, "X-T", "operator", [probe]))
  budget = [f for f in findings if f.id == "LOAD-BUDGET-ROUTE"]
  assert [f.severity for f in budget] == expected
  assert all(f.covers == [name] and f.role == "operator" for f in budget)


@pytest.mark.usefixtures("no_shapes")
def test_anon_matrix_all_pass_on_conforming_site(tmp_path):
  _, ctx = ready_ctx(tmp_path)
  findings = list(api.api_anon_matrix(ctx))
  bad = [f.message for f in findings if f.severity != "info"]
  assert bad == []
  assert set(by_template(findings)) == {
    *api.ROUTE_ACCESS,
    *api.ROOT_REDIRECTS,
    *api.POST_ROUTES,
  }


@pytest.mark.usefixtures("no_shapes")
def test_anon_matrix_fails_when_route_is_open(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  site.overrides[("GET", "/api/home/")] = (200, {"date_list": []})
  found = by_template(api.api_anon_matrix(ctx))
  assert found["api/home/"].severity == "fail"
  assert found["api/home/"].repro.startswith("curl")
  assert found["api/home/"].log_window is not None


@pytest.mark.usefixtures("no_shapes")
def test_nonstaff_and_staff_matrices_pass(tmp_path):
  _, ctx = ready_ctx(tmp_path)
  for fn in (api.api_nonstaff_matrix, api.api_staff_matrix):
    bad = [f.message for f in fn(ctx) if f.severity not in ("info",)]
    assert bad == [], fn.__name__


@pytest.mark.usefixtures("no_shapes")
def test_matrix_without_sample_skips_job_routes(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  ctx.samples = None
  site.bodies["api/home/"] = {"date_list": []}
  findings = list(api.api_nonstaff_matrix(ctx))
  skipped = [f for f in findings if f.severity == "skipped"]
  assert len(skipped) == 1
  assert set(skipped[0].covers) == api.JOB_TEMPLATES - {"api/job_monitor/gpu/"}


def test_sample_derived_from_newest_day(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  ctx.samples = None
  site.bodies["api/home/"] = {
    "date_list": [["2026-11", [["2026-11-02", "2"], ["2026-11-28", "28"]]]]
  }
  site.bodies["api/jobs/"] = lambda req, sess: {
    "job_list": [{"jid": "77", "username": "bob", "host_list": ["n1.example"]}]
    if req["query"].get("end_time__date") == ["2026-11-28"]
    else []
  }
  target = api.sample_target(ctx, "nonstaff")
  assert target == api.Target("77", "bob", "n1.example", "2026-11-28")


def test_400_405_and_404_cases(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  assert next(api.api_400_host_plot(ctx)).severity == "info"
  assert next(api.api_405_edge(ctx)).severity == "info"
  assert next(api.api_nginx_404(ctx)).severity == "info"
  site.overrides[("GET", "/api/nope/")] = (404, {"detail": "Not found"})
  assert next(api.api_nginx_404(ctx)).severity == "fail"
  site.overrides[("GET", f"/api/jobs/{api.MISSING_JID}/")] = (
    404,
    {"error": "Job not found"},
  )
  assert next(api.api_job_404(ctx)).severity == "info"


def test_joblist_503_and_404_known_date(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  site.bodies["api/home/"] = {
    "date_list": [["2026-11", [["2026-11-29", "29"]]]]
  }
  site.bodies["api/jobs/"] = (
    503,
    {"error": "Job search is temporarily unavailable"},
  )
  finding = next(api.api_joblist_503(ctx))
  assert finding.severity == "fail" and finding.fault_layer == "api_error"
  site.bodies["api/jobs/"] = (404, {"error": "none"})
  found = list(api.api_joblist_404_known_date(ctx))
  assert [f.severity for f in found] == ["fail"]
  assert "2026-11-29" in found[0].message
  site.bodies["api/jobs/"] = {"job_list": [], "nj": 0}
  assert next(api.api_joblist_503(ctx)).severity == "info"


def test_joblist_checks_skip_without_known_days(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  site.bodies["api/home/"] = {"date_list": []}
  assert next(api.api_joblist_503(ctx)).severity == "skipped"


def test_known_days_flatten_newest_first():
  home = {"date_list": [["2026-11", [["2026-11-01", "1"]]], ["bad"], 3]}
  assert api.known_days(home) == ["2026-11-01"]
  assert api.known_days(None) == []


def test_healthz_hidden_and_exposed(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  assert next(api.api_healthz_hidden(ctx)).severity == "info"
  site.overrides[("GET", "/healthz")] = (200, "ok")
  assert next(api.api_healthz_hidden(ctx)).severity == "fail"


def test_test_login_hidden_or_na(tmp_path, monkeypatch):
  _, ctx = ready_ctx(tmp_path)
  monkeypatch.setattr(api, "separate_test_login_on", lambda: False)
  assert [f.severity for f in api.api_test_login_hidden(ctx)] == [
    "info",
    "info",
  ]
  monkeypatch.setattr(api, "separate_test_login_on", lambda: True)
  assert [f.severity for f in api.api_test_login_hidden(ctx)] == ["n/a"]


def test_csp_report_and_sacct_never(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  assert [f.severity for f in api.api_csp_report(ctx)] == ["info", "info"]
  before = len(site.log)
  assert next(api.api_sacct_ingest_never(ctx)).severity == "n/a"
  assert len(site.log) == before


@pytest.mark.usefixtures("no_shapes")
def test_side_effects_gated_by_allow_writes(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  before = len(site.log)
  assert [f.severity for f in api.api_side_effects(ctx)] == ["n/a"]
  assert len(site.log) == before and ctx.side_effects == []


@pytest.mark.usefixtures("no_shapes")
def test_side_effects_with_allow_writes(tmp_path):
  site, ctx = ready_ctx(tmp_path, allow_writes=True)
  findings = list(api.api_side_effects(ctx))
  assert [f.severity for f in findings] == ["info", "info", "info", "n/a"]
  posts = [r for _, r in site.log if r["method"] == "POST"]
  assert {r["path"] for r in posts} >= {
    "/api/cache/invalidate-page/",
    "/api/client-error/",
  }
  assert all("X-CSRFToken" in r["headers"] for r in posts)
  assert not any(r["path"].endswith("/rotate/") for _, r in site.log)
  assert any("refresh=1" in r["url"] for _, r in site.log)
  assert len(ctx.side_effects) == 3


def test_repro_curl_never_inlines_a_key():
  line = api.repro_curl("GET", "https://h/api/home/", "operator")
  assert "$HPCPERFSTATS_API_KEY" in line and TEST_KEY not in line


def _power_findings(ctx):
  findings = list(api.api_power_efficiency_sections(ctx))
  main = [f for f in findings if f.id == "API-POWER-EFFICIENCY-SECTIONS"]
  return findings, main


def test_power_efficiency_check_registration():
  chk = registry.REGISTRY["API-POWER-EFFICIENCY-SECTIONS"]
  assert chk.covers_routes == (api.R_POWER,)
  assert chk.staff_only and chk.needs_roles == {"operator"}
  paths = [p.path for p in api.power_efficiency_probes()]
  assert paths == [
    f"/api/power_efficiency/?days=7&section={s}"
    for s in api.POWER_EFFICIENCY_SECTIONS
  ]
  assert all(p.expensive for p in api.power_efficiency_probes())


@pytest.mark.usefixtures("no_shapes")
def test_power_efficiency_sections_pass_as_staff(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  findings, main = _power_findings(ctx)
  assert [f.severity for f in findings] == ["info"] * 5
  sent_sections = [
    req["query"]["section"][0]
    for _, req in site.log
    if req["path"] == "/api/power_efficiency/"
  ]
  assert sent_sections == list(api.POWER_EFFICIENCY_SECTIONS)
  assert all(f.role == "operator" and f.covers == [api.R_POWER] for f in main)


@pytest.mark.usefixtures("no_shapes")
def test_power_efficiency_section_error_fails(tmp_path):
  site, ctx = ready_ctx(tmp_path)
  site.bodies[api.R_POWER] = lambda req, sess: (
    (503, {"error": "Section query failed; retry"})
    if req["query"]["section"] == ["precision"]
    else {"ok": True}
  )
  _, main = _power_findings(ctx)
  bad = [f for f in main if f.severity == "fail"]
  assert len(bad) == 1 and "section=precision" in bad[0].url
  assert bad[0].fault_layer == "api_error" and bad[0].http_status == 503


def test_power_efficiency_body_off_schema_fails(tmp_path):
  """Real OpenAPI document: a body without the section fields fails."""
  _, ctx = ready_ctx(tmp_path)
  _, main = _power_findings(ctx)
  assert len(main) == 5
  assert all(f.severity == "fail" for f in main)
  assert all("shape:" in f.message for f in main)


@pytest.mark.usefixtures("no_shapes")
def test_power_efficiency_slow_section_reports_route_budget(tmp_path):
  _, ctx = ready_ctx(tmp_path)
  ctx.budgets = {
    "record_only": False,
    "default": {"warn_ms": 1e9, "fail_ms": 2e9},
    "routes": {api.R_POWER: {"warn_ms": 0, "fail_ms": 1e9}},
    "views": {},
  }
  findings, _ = _power_findings(ctx)
  budget = [f for f in findings if f.id == "LOAD-BUDGET-ROUTE"]
  assert len(budget) == 5
  assert {f.severity for f in budget} == {"warn"}
  assert all(f.covers == [api.R_POWER] for f in budget)
