"""site_smoke browser and a11y checks: predicates plus real headless Chromium.

Pure predicates (ready signal, h1, rendered vs API, web vitals, keyboard and
landmark checks, suspect files, console allow-list, cookies, launch args)
run on literals. The Chromium tests serve fixtures through ``page.route``
with an enforced CSP (no network), and a local TLS server proves the
``--ca-file`` SPKI pin accepts only the verified certificate.
"""

from __future__ import annotations

import datetime as dt
import http.cookiejar
import http.server
import json
import ssl
import threading
from urllib.parse import urlsplit

import pytest
import requests

from hpcperfstats.tests.site_smoke_import import FakeAdapter, make_ctx

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke import browser as smoke_browser
from site_smoke.checks import a11y, browser as checks
from site_smoke import policy as smoke_browser_policy
from site_smoke.config import load_page_map
from site_smoke.finding import HarnessError
from site_smoke.samples import JobSample, Samples
from site_smoke.truth_db import TYPED_SCAN_ROWS
# isort: on

PAGE_MAP = load_page_map()
DONE = PAGE_MAP["ready_signal"]["done_states"]


def _job(jid="101", types=("cpu", "mem"), hosts=("c1", "c2")):
  return JobSample(
    jid=jid,
    day="2026-11-29",
    kind="first",
    user="alice",
    account="A-1",
    queue="normal",
    hosts=list(hosts),
    schema_types=list(types),
  )


def _samples(jobs):
  return Samples(
    seed=7,
    days=["2026-11-29", "2026-11-28"],
    random_days=["2026-02-03"],
    month="2026-11",
    year="2026",
    jobs=jobs,
    users=["alice"],
    accounts=["A-1"],
    queues=["normal"],
  )


def test_combine_page_states_prefers_error_then_loading_then_empty():
  assert smoke_browser.combine_page_states(["ready", "error"], DONE) == "error"
  assert smoke_browser.combine_page_states(["loading", "ready"], DONE) == (
    "loading"
  )
  assert smoke_browser.combine_page_states(["ready", "empty"], DONE) == "empty"
  assert smoke_browser.combine_page_states(["ready"], DONE) == "ready"
  assert smoke_browser.combine_page_states([], DONE) is None


def test_classify_ready_h7_fallback_terminal_and_timeout():
  h7 = smoke_browser.classify_ready(
    {"mode": "h7", "states": ["ready"]}, DONE, 9
  )
  assert (h7.mode, h7.page_state, h7.ok, h7.h7_absent) == (
    "h7",
    "ready",
    True,
    False,
  )
  fallback = smoke_browser.classify_ready({"mode": "fallback"}, DONE, 9)
  assert (fallback.ok, fallback.h7_absent, fallback.page_state) == (
    True,
    True,
    None,
  )
  error = smoke_browser.classify_ready(
    {"mode": "h7", "states": ["error"]}, DONE, 9
  )
  assert not error.ok
  timeout = smoke_browser.classify_ready(None, DONE, 60000)
  assert (timeout.mode, timeout.ok) == ("timeout", False)
  terminal = smoke_browser.classify_ready({"mode": "terminal"}, DONE, 9)
  assert terminal.h7_absent


def test_combine_plot_states():
  assert smoke_browser.combine_plot_states([]) == "none"
  assert smoke_browser.combine_plot_states(["rendered", "error"]) == "error"
  assert smoke_browser.combine_plot_states(["loading", "rendered"]) == "loading"
  assert smoke_browser.combine_plot_states(["rendered"]) == "rendered"


@pytest.mark.parametrize(
  ("h1s", "expected", "expect", "problem"),
  [
    (["Page error"], None, "render", "error boundary h1 'Page error'"),
    (
      ["Dashboard error"],
      None,
      "render",
      "error boundary h1 'Dashboard error'",
    ),
    (
      ["Page not found"],
      None,
      "render",
      "h1 'Page not found' on a routed view",
    ),
    (["Page not found"], None, "page_not_found", None),
    (
      ["Browse jobs by time"],
      None,
      "page_not_found",
      ("expected h1 'Page not found'"),
    ),
    (["Job  101 /\nType cpu"], "Job 101 / Type cpu", "render", None),
    (
      ["Dashboard"],
      "Job failure monitor",
      "render",
      ("h1 ['Dashboard'] is not 'Job failure monitor'"),
    ),
    ([], None, "disabled_in_production", None),
  ],
)
def test_h1_problem(h1s, expected, expect, problem):
  assert (
    checks.h1_problem(h1s, expected=expected, expect=expect, page_map=PAGE_MAP)
    == problem
  )


def test_compare_job_list_detects_each_field():
  api = {"qname": "2026-11-29", "nj": 2, "job_list": [{"jid": 7}, {"jid": 8}]}
  ok = {
    "h1s": ["2026-11-29"],
    "nj": 2,
    "rows": 2,
    "firstJid": "7",
    "empty": False,
  }
  assert checks.compare_job_list(ok, api) == []
  bad = {"h1s": ["x"], "nj": 3, "rows": 1, "firstJid": "8", "empty": True}
  assert [m["field"] for m in checks.compare_job_list(bad, api)] == [
    "h1",
    "nj",
    "rows",
    "first_jid",
    "empty",
  ]
  empty_api = {"qname": "q", "nj": 0, "job_list": []}
  empty_page = {
    "h1s": ["q"],
    "nj": 0,
    "rows": 0,
    "firstJid": None,
    "empty": True,
  }
  assert checks.compare_job_list(empty_page, empty_api) == []
  assert checks.compare_job_list(None, api)[0]["field"] == "rendered"


def test_compare_hosts_and_plot_availability():
  assert checks.compare_hosts(["c1", "c2"], ["c1", "c2"]) == []
  assert checks.compare_hosts(None, []) == []
  assert checks.compare_hosts(["c2", "c1"], ["c1", "c2"]) == [
    {"field": "hosts", "page": ["c2", "c1"], "api": ["c1", "c2"]}
  ]
  item = {"plot_item": {"doc": 1}, "plot_unavailable_reason": None}
  reason = {"plot_item": None, "plot_unavailable_reason": "no samples"}
  keys = ("plot_item", "plot_unavailable_reason")
  assert checks.compare_plot(item, *keys, "rendered", "") == []
  assert checks.compare_plot(reason, *keys, "unavailable", "") == []
  assert (
    checks.compare_plot(reason, *keys, "none", checks.PLOT_UNAVAILABLE_TEXT)
    == []
  )
  assert checks.compare_plot(item, *keys, "unavailable", "")[0]["field"] == (
    "plot_available"
  )
  assert checks.compare_plot(reason, *keys, "none", "a rendered plot")[0][
    "api"
  ] == {"available": False, "reason": "no samples"}


def test_pub_period_keys_and_grouping_compare():
  bundle = {
    "sections": {
      "expansion_factor": {
        "monthly_period_keys": ["2026-10", "2026-11"],
        "yearly_weekly_histograms": {"2025": {}, "2026": {}},
      }
    }
  }
  assert checks.pub_period_keys(bundle, "monthly") == ["2026-11", "2026-10"]
  assert checks.pub_period_keys(bundle, "yearly") == ["2026", "2025"]
  assert checks.pub_period_keys({}, "yearly") == []
  assert checks.compare_pub_grouping("yearly", ["2026"], "Yearly 2026") == []
  assert checks.compare_pub_grouping("yearly", [], checks.PUB_EMPTY_TEXT) == []
  assert (
    checks.compare_pub_grouping("monthly", ["2026-11"], None)[0]["field"]
    == "monthly"
  )


def test_recent_days_and_plan_visits_smoke():
  date_list = [
    ["2026-11", [["2026-11-29", "29"], ["2026-11-03", "3"]]],
    ["2026-10", [["2026-10-31", "31"]]],
  ]
  assert checks.recent_days(date_list, 2) == ["2026-11-29", "2026-11-03"]
  visits, na, nosample = checks.plan_visits(
    PAGE_MAP, _samples([_job()]), tier="smoke", role="operator", staff=True
  )
  assert na == {} and nosample == []
  by_view = {}
  for visit in visits:
    by_view.setdefault(visit.view, []).append(visit)
  assert set(by_view) == set(PAGE_MAP["views"])
  assert all(len(v) == 1 for v in by_view.values())
  assert by_view["pubClusterDashboard"][0].role == "anon"
  assert by_view["search"][0].role == "operator"
  type_visit = by_view["typeDetail"][0]
  assert type_visit.path == "/machine/job/101/cpu/"
  assert type_visit.expected_h1 == "Job 101 / Type cpu"
  assert by_view["hostDetail"][0].expected_h1 == "c1 utilization"
  assert by_view["notFound"][0].expected_h1 == "Page not found"
  assert by_view["pageTestLogin"][0].allowed == {"/api/test-login/": (403, 404)}


class QueryAdapter(FakeAdapter):
  """FakeAdapter answering by path plus query string."""

  def __init__(self, routes):
    super().__init__()
    self.routes = routes

  def send(self, request, **kwargs):
    parts = urlsplit(request.url)
    key = parts.path + (f"?{parts.query}" if parts.query else "")
    self.replies = [self.routes.get(key, (404, {}, "{}"))]
    return super().send(request, **kwargs)


def test_derive_samples_walks_recent_days_until_a_job_is_visible(tmp_path):
  home = {
    "date_list": [["2026-11", [["2026-11-29", "29"], ["2026-11-28", "28"]]]]
  }
  row = {"jid": 55, "username": "bob", "account": "B", "queue": "gpu"}
  detail = {"host_list": ["g1"], "schema": {"gpu": {}, "cpu": {}}}
  adapter = QueryAdapter(
    {
      "/api/home/": (200, {}, json.dumps(home)),
      "/api/jobs/?end_time__date=2026-11-29": (200, {}, '{"job_list": []}'),
      "/api/jobs/?end_time__date=2026-11-28": (
        200,
        {},
        json.dumps({"job_list": [row]}),
      ),
      "/api/jobs/55/": (200, {}, json.dumps(detail)),
    }
  )
  ctx = make_ctx(tmp_path, adapter_factory=lambda: adapter)
  samples = checks.derive_samples(ctx, "nonstaff")
  assert samples.days == ["2026-11-28"]
  job = samples.jobs[0]
  assert (job.jid, job.user, job.hosts, job.schema_types) == (
    "55",
    "bob",
    ["g1"],
    ["cpu", "gpu"],
  )
  assert ctx.limiter.used == 4


def test_derive_samples_prefers_a_job_with_schema_types(tmp_path):
  """T1 2026-12-06: the non-staff deploy smoke derives its one job from
  the API and took row 0, which had no schema, so typeDetail was skipped
  on three sites although later jobs of the day had one."""
  home = {"date_list": [["2026-12", [["2026-12-06", "6"]]]]}
  rows = [{"jid": 1, "username": "a"}, {"jid": 2, "username": "b"}]
  adapter = QueryAdapter(
    {
      "/api/home/": (200, {}, json.dumps(home)),
      "/api/jobs/?end_time__date=2026-12-06": (
        200,
        {},
        json.dumps({"job_list": rows}),
      ),
      "/api/jobs/1/": (200, {}, json.dumps({"schema": {}})),
      "/api/jobs/2/": (200, {}, json.dumps({"schema": {"cpu": {}}})),
    }
  )
  ctx = make_ctx(tmp_path, adapter_factory=lambda: adapter)
  job = checks.derive_samples(ctx, "nonstaff").jobs[0]
  assert (job.jid, job.user, job.schema_types) == ("2", "b", ["cpu"])
  visits, _, nosample = checks.plan_visits(
    PAGE_MAP,
    checks.derive_samples(ctx, "nonstaff"),
    tier="smoke",
    role="nonstaff",
    staff=False,
  )
  assert "typeDetail" not in nosample
  assert "/machine/job/2/cpu/" in {v.path for v in visits}


def test_derive_samples_keeps_row_zero_when_no_job_has_a_schema(tmp_path):
  home = {"date_list": [["2026-12", [["2026-12-06", "6"]]]]}
  rows = [{"jid": n} for n in range(1, 9)]
  routes = {
    "/api/home/": (200, {}, json.dumps(home)),
    "/api/jobs/?end_time__date=2026-12-06": (
      200,
      {},
      json.dumps({"job_list": rows}),
    ),
  }
  for n in range(1, 9):
    routes[f"/api/jobs/{n}/"] = (200, {}, json.dumps({"schema": {}}))
  routes["/api/jobs/2/"] = (429, {}, "{}")
  ctx = make_ctx(tmp_path, adapter_factory=lambda: QueryAdapter(routes))
  notes: list[str] = []
  job = checks.derive_samples(ctx, "nonstaff", notes=notes).jobs[0]
  assert (job.jid, job.schema_types) == ("1", [])
  assert ctx.limiter.used == 2 + checks.DERIVE_DETAIL_MAX + 1
  assert notes == [
    "API derive as nonstaff: days 2026-12-06, 6 job details "
    "(HTTP 200 x5, 429 x1), none with schema types"
  ]


def test_derive_samples_tries_older_days_when_the_newest_has_no_schema(
  tmp_path,
):
  """T0 2026-12-07: on hpcperfstats01/03 the newest day's first jobs had
  no schema yet, so typeDetail was skipped although the day before had
  jobs with one."""
  home = {
    "date_list": [["2026-12", [["2026-12-07", "7"], ["2026-12-06", "6"]]]]
  }
  routes = {
    "/api/home/": (200, {}, json.dumps(home)),
    "/api/jobs/?end_time__date=2026-12-07": (
      200,
      {},
      json.dumps({"job_list": [{"jid": 7, "username": "new"}]}),
    ),
    "/api/jobs/?end_time__date=2026-12-06": (
      200,
      {},
      json.dumps({"job_list": [{"jid": 6, "username": "old"}]}),
    ),
    "/api/jobs/7/": (200, {}, json.dumps({"schema": {}})),
    "/api/jobs/6/": (200, {}, json.dumps({"schema": {"cpu": {}}})),
  }
  ctx = make_ctx(tmp_path, adapter_factory=lambda: QueryAdapter(routes))
  samples = checks.derive_samples(ctx, "nonstaff")
  job = samples.jobs[0]
  assert (job.jid, job.user, job.schema_types) == ("6", "old", ["cpu"])
  assert samples.days == ["2026-12-06"]


def test_derive_samples_none_without_dates(tmp_path):
  adapter = QueryAdapter({"/api/home/": (200, {}, '{"date_list": []}')})
  ctx = make_ctx(tmp_path, adapter_factory=lambda: adapter)
  assert checks.derive_samples(ctx, "operator") is None


class StubSession:
  def __init__(self, cookie):
    self.cookie = cookie

  def has_session_cookie(self, role):
    return self.cookie


def test_visit_plan_without_key_renders_only_pub_and_skips_machine(
  tmp_path, monkeypatch
):
  ctx = make_ctx(tmp_path)
  monkeypatch.setattr(smoke_browser, "session", lambda c: StubSession(True))
  visits, gaps = checks.visit_plan(ctx)
  assert [v.view for v in visits] == ["pubClusterDashboard"]
  assert {g.severity for g in gaps} == {"skipped"}
  assert sorted(c for g in gaps for c in g.covers) == sorted(
    v for v in PAGE_MAP["views"] if v != "pubClusterDashboard"
  )


def test_visit_plan_non_staff_profile_marks_staff_views_na(
  tmp_path, monkeypatch
):
  from site_smoke.config import Secrets

  adapter = QueryAdapter({})
  ctx = make_ctx(
    tmp_path,
    secrets=Secrets(test_key="k" * 64),
    adapter_factory=lambda: adapter,
    profile="non-staff",
  )
  monkeypatch.setattr(smoke_browser, "session", lambda c: StubSession(True))
  visits, gaps = checks.visit_plan(ctx)
  assert {v.role for v in visits if v.view == "search"} == {"nonstaff"}
  by_view = {g.covers[0]: g.severity for g in gaps}
  assert (
    by_view["adminMonitor"]
    == by_view["jobMonitor"]
    == by_view["powerEfficiency"]
    == "n/a"
  )
  assert by_view["jobDetail"] == "skipped"  # home 404: no derived sample


@pytest.mark.parametrize(
  ("role", "allow_writes", "planned"),
  [
    ("operator", False, True),
    ("nonstaff", False, True),
    ("oauth", False, False),
    ("anon", False, False),
    ("oauth", True, True),
  ],
)
def test_plan_visits_key_page_only_for_key_identity_roles(
  role, allow_writes, planned
):
  visits, na, _ = checks.plan_visits(
    PAGE_MAP,
    None,
    tier="smoke",
    role=role,
    staff=role == "operator",
    allow_writes=allow_writes,
  )
  assert ("pageApiKey" in {v.view for v in visits}) is planned
  if planned:
    assert "pageApiKey" not in na
  else:
    assert na["pageApiKey"] == checks.MINT_KEY_REASON


def test_note_side_effect_records_each_write_once(tmp_path):
  ctx = make_ctx(tmp_path)
  checks.note_side_effect(ctx, checks.BROWSER_SIDE_EFFECT)
  checks.note_side_effect(ctx, checks.BROWSER_SIDE_EFFECT)
  assert ctx.side_effects == [checks.BROWSER_SIDE_EFFECT]


def test_plan_visits_deep_fans_out_and_non_staff_drops_staff_views():
  jobs = [_job(str(n)) for n in range(5)]
  visits, na, _ = checks.plan_visits(
    PAGE_MAP, _samples(jobs), tier="deep", role="nonstaff", staff=False
  )
  assert sorted(na) == ["adminMonitor", "jobMonitor", "powerEfficiency"]
  paths = [v.path for v in visits if v.view == "jobList"]
  assert "/machine/date/2026-02-03/" in paths  # random calendar day
  assert "/machine/username/alice/" in paths
  assert "/machine/host/c1/" in paths
  assert "/machine/year/2026/" in paths
  details = [v for v in visits if v.view == "jobDetail"]
  assert len(details) == checks.DEEP_MAX_JOBS
  assert all(v.view not in na for v in visits)


def test_plan_visits_without_sample_reports_job_bound_views():
  visits, _, nosample = checks.plan_visits(
    PAGE_MAP, None, tier="smoke", role="operator", staff=True
  )
  assert nosample == ["hostDetail", "jobDetail", "jobList", "typeDetail"]
  assert {v.view for v in visits}.isdisjoint(nosample)


def test_type_detail_uses_the_first_sampled_job_with_a_schema():
  """The one smoke job (first of page 1) had no host_data schema, so
  typeDetail was skipped although a later sampled job had one."""
  jobs = [_job("1", types=()), _job("2", types=("gpu",))]
  visits, _, nosample = checks.plan_visits(
    PAGE_MAP, _samples(jobs), tier="smoke", role="operator", staff=True
  )
  assert nosample == []
  by_view = {v.view: v for v in visits}
  assert by_view["jobDetail"].path == "/machine/job/1/"
  assert by_view["typeDetail"].path == "/machine/job/2/gpu/"


def test_visit_plan_adds_a_derived_typed_job_when_no_sampled_job_has_one(
  tmp_path, monkeypatch
):
  """T0 2026-12-07 (hpcperfstats01/03): the smoke sampler keeps one job
  (the first of page 1), which had no schema yet, so typeDetail was skipped
  although the API listed jobs with one; derive_samples ran only when the
  sampler produced nothing."""
  from site_smoke.config import Secrets

  home = {"date_list": [["2026-12", [["2026-12-06", "6"]]]]}
  routes = {
    "/api/home/": (200, {}, json.dumps(home)),
    "/api/jobs/?end_time__date=2026-12-06": (
      200,
      {},
      json.dumps({"job_list": [{"jid": 6, "username": "old"}]}),
    ),
    "/api/jobs/6/": (200, {}, json.dumps({"schema": {"cpu": {}}})),
  }
  ctx = make_ctx(
    tmp_path,
    secrets=Secrets(operator_key="k" * 64),
    adapter_factory=lambda: QueryAdapter(routes),
  )
  ctx.samples = _samples([_job("7", types=())])
  monkeypatch.setattr(smoke_browser, "session", lambda c: StubSession(True))
  visits, gaps = checks.visit_plan(ctx)
  by_view = {v.view: v for v in visits}
  assert by_view["jobDetail"].path == "/machine/job/7/"
  assert by_view["typeDetail"].path == "/machine/job/6/cpu/"
  assert not [g for g in gaps if g.covers == ["typeDetail"]]


def test_type_detail_skip_names_the_sampled_jids(tmp_path, monkeypatch):
  from site_smoke.config import Secrets

  ctx = make_ctx(
    tmp_path,
    secrets=Secrets(operator_key="k" * 64),
    adapter_factory=lambda: QueryAdapter({}),
  )
  ctx.samples = _samples([_job("7", types=()), _job("8", types=())])
  monkeypatch.setattr(smoke_browser, "session", lambda c: StubSession(True))
  _, gaps = checks.visit_plan(ctx)
  (gap,) = [g for g in gaps if g.covers == ["typeDetail"]]
  assert gap.severity == "skipped"
  assert gap.message == (
    "typeDetail: no sampled job has host_data schema types (DB sample "
    "7 first, 8 first; DB has no typed job among the first "
    f"{TYPED_SCAN_ROWS} jobs with samples of 2026-11-29, 2026-11-28; "
    "API derive as operator: /api/home/ HTTP 404)"
  )


@pytest.mark.parametrize(
  ("profile", "severity", "lead"),
  [
    (
      "non-staff",
      "n/a",
      "covered by the operator pass; no job visible to nonstaff",
    ),
    ("full", "skipped", "no sampled job"),
  ],
)
def test_type_detail_without_schema_is_na_only_under_profile_non_staff(
  tmp_path, monkeypatch, profile, severity, lead
):
  """hpcperfstats01/03 deploy smoke 2026-12-08: the non-staff pass skipped
  typeDetail because no job visible to the test account has schema types,
  although the operator pass renders it; operator decision: n/a for the
  non-staff profile, still skipped where no operator pass covers it."""
  from site_smoke.config import Secrets

  home = {"date_list": [["2026-12", [["2026-12-07", "7"]]]]}
  routes = {
    "/api/home/": (200, {}, json.dumps(home)),
    "/api/jobs/?end_time__date=2026-12-07": (
      200,
      {},
      json.dumps({"job_list": [{"jid": 7, "username": "u"}]}),
    ),
    "/api/jobs/7/": (200, {}, json.dumps({"schema": {}})),
  }
  ctx = make_ctx(
    tmp_path,
    secrets=Secrets(test_key="k" * 64),
    adapter_factory=lambda: QueryAdapter(routes),
    profile=profile,
  )
  monkeypatch.setattr(smoke_browser, "session", lambda c: StubSession(True))
  visits, gaps = checks.visit_plan(ctx)
  assert "jobDetail" in {v.view for v in visits}
  (gap,) = [g for g in gaps if g.covers == ["typeDetail"]]
  assert (gap.severity, gap.message) == (
    severity,
    f"typeDetail: {lead} has host_data schema types (API derive as "
    "nonstaff: days 2026-12-07, 1 job details (HTTP 200 x1), none with "
    "schema types)",
  )


@pytest.mark.parametrize(
  ("metric", "value", "klass"),
  [
    ("lcp_ms", 2500.0, "good"),
    ("lcp_ms", 2500.1, "needs-improvement"),
    ("lcp_ms", 4000.1, "poor"),
    ("cls", 0.1, "good"),
    ("cls", 0.26, "poor"),
    ("long_task_ms", 300.0, "needs-improvement"),
    ("lcp_ms", None, "unknown"),
  ],
)
def test_vital_class(metric, value, klass):
  assert checks.vital_class(metric, value) == klass


def test_vitals_finding_maps_classes_and_record_only():
  poor = {"lcp_ms": 5000.0, "cls": 0.0, "long_task_ms": 0.0}
  assert checks.vitals_finding(poor, record_only_on=False)[:2] == ("fail", [])
  assert checks.vitals_finding(poor, record_only_on=True)[:2] == (
    "info",
    ["record-only"],
  )
  meh = {"lcp_ms": 100.0, "cls": 0.2, "long_task_ms": 0.0}
  assert checks.vitals_finding(meh, record_only_on=False)[0] == "warn"
  good = {"lcp_ms": None, "cls": 0.0, "long_task_ms": 0.0}
  assert checks.vitals_finding(good, record_only_on=False) is None
  assert checks.vitals_from_record(
    {"lcp": 812.44, "cls": 0.012345, "longTaskMs": 51.26, "longTasks": 1}
  ) == {"lcp_ms": 812.4, "cls": 0.0123, "long_task_ms": 51.3, "long_tasks": 1.0}


def test_console_allow_list_and_csp_lines():
  assert (
    smoke_browser.console_problem(
      "Failed to load resource: the server responded with a status of 403 ()"
    )
    is None
  )
  assert smoke_browser.console_problem("Refused to load the script x") == "csp"
  assert (
    smoke_browser.console_problem(
      "Loading the image 'https://x/y.png' violates the following Content "
      "Security Policy directive: \"img-src 'self'\"."
    )
    == "csp"
  )
  assert (
    smoke_browser.console_problem("Uncaught TypeError: a is null") == "error"
  )


def test_subrequest_problems_classifies_and_honours_expected_statuses():
  records = [
    {"url": "https://h/api/jobs/1/", "status": 500, "failure": None},
    {"url": "https://h/api/test-login/user/", "status": 404, "failure": None},
    {"url": "https://h/static/a.js", "status": 404, "failure": None},
    {"url": "https://cdn.jsdelivr.net/x.js", "status": 200, "failure": None},
    {"url": "https://h/api/x/", "status": None, "failure": "net::ERR_ABORTED"},
    {"url": "https://h/api/y/", "status": None, "failure": "net::ERR_FAILED"},
    {"url": "data:image/png;base64,xx", "status": 200, "failure": None},
  ]
  problems = smoke_browser.subrequest_problems(
    records, "h", {"/api/test-login/": (404,)}
  )
  assert [(p["url"].rsplit("/", 2)[-2], p["problem"]) for p in problems] == [
    ("1", "http-5xx"),
    ("static", "http-4xx"),
    ("cdn.jsdelivr.net", "third-party"),
    ("y", "failed"),
  ]


def test_record_findings_turn_events_into_ids():
  records = {
    "requests": [
      {"url": "https://h/api/a/", "status": 502, "request_id": "r1"},
      {"url": "https://unpkg.com/x.js", "status": 200},
    ],
    "console_errors": ["boom"],
    "refused": [],
    "page_errors": ["TypeError: x"],
    "csp": [{"directive": "script-src-elem", "disposition": "enforce"}],
  }
  out = checks.record_findings(records, "h", {})
  assert [(fid, sev) for fid, sev, _, _ in out] == [
    ("BROWSER-CSP-VIOLATION", "fail"),
    ("BROWSER-THIRD-PARTY", "fail"),
    ("BROWSER-SUBREQUEST", "fail"),
    ("BROWSER-PAGE-ERROR", "fail"),
    ("BROWSER-CONSOLE-ERROR", "warn"),
  ]
  assert checks.first_request_id(out[2][3]) == "r1"
  only_4xx = checks.record_findings(
    {"requests": [{"url": "https://h/api/b/", "status": 404}]}, "h", {}
  )
  assert [r[:2] for r in only_4xx] == [("BROWSER-SUBREQUEST", "warn")]
  report_only = {"csp": [{"directive": "x", "disposition": "report"}]}
  assert [r[:2] for r in checks.record_findings(report_only, "h", {})] == [
    ("BROWSER-CSP-REPORT-ONLY", "warn")
  ]


def test_suspect_files_from_page_map():
  files = checks.suspect_files_for(PAGE_MAP, "typeDetail")
  assert files == PAGE_MAP["views"]["typeDetail"]["suspect_files"]
  with_api = checks.suspect_files_for(PAGE_MAP, "search", api=True)
  assert with_api[0] == "hpcperfstats/site/lib/machine/api.py"
  assert len(with_api) == len(set(with_api))
  assert checks.suspect_files_for(PAGE_MAP, "noSuchView") == []


def test_login_redirect_denied_state_and_test_login_predicates():
  assert checks.login_redirect_ok(
    "/login_prompt", "?next=%2Fmachine%2Fjobs%2F", "/machine/jobs/"
  )
  assert checks.login_redirect_ok("/login_prompt", "", "/machine/")
  assert not checks.login_redirect_ok(
    "/login_prompt", "?next=%2Fmachine%2Fjob%2F1%2F", "/machine/jobs/"
  )
  assert not checks.login_redirect_ok("/machine/jobs/", "", "/machine/jobs/")
  assert checks.denied_visible(
    {"pageStates": [], "alerts": ["Error: no"]}, [403]
  )
  assert not checks.denied_visible({"pageStates": ["error"]}, [200])
  assert not checks.denied_visible(
    {"pageStates": ["ready"], "alerts": []}, [403]
  )
  assert checks.test_login_disabled(checks.TEST_LOGIN_DISABLED_TEXT, None)
  assert not checks.test_login_disabled("Create test user", 200)


def test_a11y_landmark_focus_and_keyboard_predicates():
  assert a11y.landmark_problems({"mains": 1, "h1s": ["x"]}) == []
  assert a11y.landmark_problems({"mains": 2, "h1s": ["a", "b"]}) == [
    "2 <main> elements",
    "2 h1 elements",
  ]
  assert a11y.focus_on_heading({"tag": "h1"})
  assert a11y.focus_on_heading({"tag": "div", "id": "main-content"})
  assert not a11y.focus_on_heading({"tag": "button", "id": "x", "role": ""})
  assert a11y.focus_returned(
    {"controls": a11y.EXTENDED_SEARCH_PANEL}, a11y.EXTENDED_SEARCH_PANEL
  )
  assert not a11y.focus_returned({"controls": ""}, a11y.EXTENDED_SEARCH_PANEL)
  size = {"width": 20, "height": 10}
  assert a11y.focus_indicator_visible(
    {
      **size,
      "outlineStyle": "none",
      "outlineWidth": 0,
      "boxShadow": "rgb(0, 0, 0) 0px 0px 0px 3px",
    }
  )
  assert not a11y.focus_indicator_visible(
    {**size, "outlineStyle": "solid", "outlineWidth": 0, "boxShadow": "none"}
  )
  assert not a11y.focus_indicator_visible(
    {"width": 0, "height": 0, "outlineStyle": "solid", "outlineWidth": 2}
  )


def test_axe_buckets_map_impacts_to_severities():
  violations = [
    {"id": "color-contrast", "impact": "serious", "nodes": [{"target": ["p"]}]},
    {"id": "region", "impact": "moderate", "nodes": []},
    {"id": "x", "impact": None, "nodes": [{"target": "div"}]},
  ]
  buckets = a11y.axe_buckets(violations)
  assert [v["id"] for v in buckets["fail"]] == ["color-contrast"]
  assert [v["id"] for v in buckets["warn"]] == ["region"]
  assert buckets["info"][0]["targets"] == ["div"]


def test_cookies_for_browser_copies_host_cookies_with_flags():
  jar = requests.cookies.RequestsCookieJar()
  jar.set_cookie(
    http.cookiejar.Cookie(
      0,
      "sessionid",
      "s1",
      None,
      False,
      "stats.example",
      False,
      False,
      "/",
      True,
      True,
      None,
      False,
      None,
      None,
      {"HttpOnly": None, "SameSite": "Lax"},
    )
  )
  jar.set("other", "x", domain="elsewhere.example", path="/")
  cookies = smoke_browser.cookies_for_browser(jar, "Stats.Example")
  assert cookies == [
    {
      "name": "sessionid",
      "value": "s1",
      "domain": "stats.example",
      "path": "/",
      "secure": True,
      "httpOnly": True,
      "sameSite": "Lax",
      "expires": -1,
    }
  ]
  pasted = smoke_browser.cookies_for_browser(
    requests.cookies.RequestsCookieJar(), "stats.example", sessionid="p"
  )
  assert [(c["name"], c["value"], c["httpOnly"]) for c in pasted] == [
    ("sessionid", "p", True)
  ]


def test_launch_args_map_host_and_pin_only_when_configured(tmp_path):
  ctx = make_ctx(tmp_path)
  assert smoke_browser.launch_args(ctx.config) == []
  ctx.config.proxy_ip = "10.89.0.5"
  assert smoke_browser.launch_args(ctx.config, ["PIN="]) == [
    "--host-resolver-rules=MAP stats.example 10.89.0.5",
    "--ignore-certificate-errors-spki-list=PIN=",
  ]


def test_browser_checks_cover_every_page_map_view():
  from site_smoke.registry import REGISTRY

  assert set(REGISTRY["BROWSER-PAGES"].covers_views) == set(PAGE_MAP["views"])
  assert set(REGISTRY["A11Y-PAGES"].covers_views) == set(PAGE_MAP["views"])
  assert REGISTRY["A11Y-PAGES"].tiers == frozenset({"deep"})
  assert "login_prompt" in REGISTRY["ACCESS-PAGE-MATRIX"].covers_routes


def test_close_is_idempotent_without_a_session(tmp_path):
  ctx = make_ctx(tmp_path)
  smoke_browser.close(ctx)
  smoke_browser.close(ctx)
  assert ctx.browser is None


FIXTURE = (
  "<!doctype html><html><head>{meta}</head><body>"
  '<main data-page-state="{state}"><h1>Fixture</h1></main>'
  "<script>window.ran = 1</script>"
  '<img src="https://cdn.example/x.png" alt=""></body></html>'
)
POLICY = "default-src 'self'; script-src 'self'; img-src 'self'"


def _serve(rec, *, meta: bool, state: str = "ready"):
  """Answer every request of the page from a fixture with an enforced CSP."""

  def handle(route):
    if route.request.url.endswith("/fixture/"):
      headers = {"Content-Type": "text/html"}
      if not meta:
        headers["Content-Security-Policy"] = POLICY
      tag = (
        f'<meta http-equiv="Content-Security-Policy" content="{POLICY}">'
        if meta
        else ""
      )
      route.fulfill(
        status=200, headers=headers, body=FIXTURE.format(meta=tag, state=state)
      )
    else:
      route.fulfill(status=404, body="")

  rec.page.route("**/*", handle)


@pytest.mark.parametrize("meta", [False, True], ids=["header-csp", "meta-csp"])
def test_chromium_records_csp_violations_under_enforced_csp(tmp_path, meta):
  ctx = make_ctx(tmp_path)
  sess = smoke_browser.BrowserSession(ctx)
  try:
    with sess.open_page("anon", "fixture") as rec:
      _serve(rec, meta=meta)
      assert rec.goto("/fixture/") == 200
      ready = rec.wait_ready(PAGE_MAP, "search")
      assert (ready.mode, ready.page_state) == ("h7", "ready")
      assert rec.page.evaluate("() => window.ran") is None  # CSP blocked it
      record = rec.collect()
      directives = sorted(v["directive"] for v in record["csp"])
      assert directives == ["img-src", "script-src-elem"]
      assert len(rec.refused) == 2 and rec.console_errors == []
      shot = rec.screenshot("anon", "fixture")
    assert shot == "artifacts/anon-fixture.png"
    assert (ctx.config.report_dir / shot).stat().st_size > 0
    assert ctx.limiter.used >= 1
    found = checks.record_findings(
      {
        "requests": rec.requests,
        "console_errors": rec.console_errors,
        "refused": rec.refused,
        "page_errors": rec.page_errors,
        "csp": record["csp"],
      },
      ctx.config.hostname,
      {},
    )
    assert [f[0] for f in found] == [
      "BROWSER-CSP-VIOLATION",
      "BROWSER-THIRD-PARTY",
    ]
  finally:
    sess.close()
    sess.close()


def test_chromium_ready_falls_back_without_h7(tmp_path):
  ctx = make_ctx(tmp_path)
  sess = smoke_browser.BrowserSession(ctx)
  try:
    with sess.open_page("anon", "fallback") as rec:

      def handle(route):
        route.fulfill(
          status=200,
          headers={"Content-Type": "text/html"},
          body="<main id='main-content'><h1>Browse jobs by time</h1></main>",
        )

      rec.page.route("**/*", handle)
      rec.goto("/machine/")
      ready = rec.wait_ready(PAGE_MAP, "search")
      observed = rec.observe()
    assert (ready.mode, ready.h7_absent, ready.ok) == ("fallback", True, True)
    assert observed["h1s"] == ["Browse jobs by time"]
    assert a11y.landmark_problems(observed) == []
    with sess.open_page("anon", "disabled") as rec:

      def banner(route):
        route.fulfill(
          status=200,
          headers={"Content-Type": "text/html"},
          body="<main id='main-content'><div role='alert'>"
          f"Error: {checks.TEST_LOGIN_DISABLED_TEXT}</div></main>",
        )

      rec.page.route("**/*", banner)
      rec.goto("/machine/test-login/")
      ready = rec.wait_ready(PAGE_MAP, "pageTestLogin")
      text = rec.observe()["mainText"]
    assert ready.mode == "fallback"
    assert checks.test_login_disabled(text, None)
  finally:
    sess.close()


def _tls_material(tmp_path):
  """Write a CA and a leaf for stats.example signed by it; return paths."""
  from cryptography import x509
  from cryptography.hazmat.primitives import hashes, serialization
  from cryptography.hazmat.primitives.asymmetric import ec
  from cryptography.x509.oid import NameOID

  now = dt.datetime.now(dt.UTC)
  ca_key = ec.generate_private_key(ec.SECP256R1())
  ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "smoke ca")])
  ca = (
    x509.CertificateBuilder()
    .subject_name(ca_name)
    .issuer_name(ca_name)
    .public_key(ca_key.public_key())
    .serial_number(1)
    .not_valid_before(now - dt.timedelta(days=1))
    .not_valid_after(now + dt.timedelta(days=30))
    .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
    .add_extension(
      x509.KeyUsage(
        digital_signature=False,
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
    .subject_name(
      x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "stats.example")])
    )
    .issuer_name(ca_name)
    .public_key(key.public_key())
    .serial_number(2)
    .not_valid_before(now - dt.timedelta(days=1))
    .not_valid_after(now + dt.timedelta(days=30))
    .add_extension(
      x509.SubjectAlternativeName([x509.DNSName("stats.example")]), False
    )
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
  tmp_path.mkdir(parents=True, exist_ok=True)
  (tmp_path / "ca.pem").write_bytes(ca.public_bytes(pem))
  (tmp_path / "leaf.pem").write_bytes(leaf.public_bytes(pem))
  (tmp_path / "key.pem").write_bytes(
    key.private_bytes(
      pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
  )
  return tmp_path / "ca.pem", tmp_path / "leaf.pem", tmp_path / "key.pem"


@pytest.fixture
def tls_server(tmp_path):
  ca, leaf, key = _tls_material(tmp_path)

  class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
      self.send_response(200)
      self.send_header("Content-Type", "text/html")
      self.end_headers()
      self.wfile.write(
        b"<main data-page-state='ready'><h1>Dashboard</h1></main>"
      )

    def log_message(self, *args):
      pass

  server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
  context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
  context.minimum_version = ssl.TLSVersion.TLSv1_2
  context.load_cert_chain(leaf, key)
  server.socket = context.wrap_socket(server.socket, server_side=True)
  thread = threading.Thread(target=server.serve_forever, daemon=True)
  thread.start()
  yield server.server_address[1], str(ca)
  server.shutdown()
  server.server_close()


def test_chromium_trusts_ca_file_via_verified_spki_pin_only(
  tmp_path, tls_server
):
  from playwright.sync_api import Error as PlaywrightError

  port, ca_file = tls_server
  base = f"https://stats.example:{port}"
  trusted = make_ctx(
    tmp_path / "t", base_url=base, ca_file=ca_file, proxy_ip="127.0.0.1"
  )
  try:
    sess = smoke_browser.session(trusted)
    with sess.open_page("anon", "tls") as rec:
      assert rec.goto("/pub/") == 200
      assert rec.wait_ready(PAGE_MAP, "pubClusterDashboard").page_state == (
        "ready"
      )
  finally:
    smoke_browser.close(trusted)
  assert trusted.browser is None
  untrusted = make_ctx(tmp_path / "u", base_url=base, proxy_ip="127.0.0.1")
  try:
    sess = smoke_browser.session(untrusted)
    with (
      sess.open_page("anon", "tls") as rec,
      pytest.raises(PlaywrightError, match="ERR_CERT_AUTHORITY_INVALID"),
    ):
      rec.goto("/pub/")
  finally:
    smoke_browser.close(untrusted)


def test_spki_pin_refuses_a_server_that_fails_ca_verification(
  tmp_path, tls_server
):
  port, _ = tls_server
  other_ca, _, _ = _tls_material(tmp_path / "other")
  ctx = make_ctx(
    tmp_path,
    base_url=f"https://stats.example:{port}",
    ca_file=str(other_ca),
    proxy_ip="127.0.0.1",
  )
  with pytest.raises(HarnessError) as err:
    smoke_browser.session(ctx)
  assert err.value.finding_id == "PREFLIGHT-CHROMIUM-CA"
  smoke_browser.close(ctx)


JOB_LIST_PAGE = """<!doctype html><html><body>
<main id="main-content"><div data-page-state="ready">
<h1>2026-11-29</h1><h2 data-testid="job-list-total" data-nj="3">Jobs = 3</h2>
<table><tbody data-testid="job-list-rows">
<tr data-testid="job-list-row"><td data-testid="job-row-jid">
<a href="/machine/job/7/">7</a></td></tr>
<tr data-testid="job-list-row"><td data-testid="job-row-jid">
<a href="/machine/job/8/">8</a></td></tr>
</tbody></table></div></main>
<script>
fetch('/api/jobs/?end_time__date=2026-11-29');
fetch('/api/jobs/histograms/batch/');
</script></body></html>"""


def test_render_visit_reports_rendered_api_mismatch_and_failed_subrequest(
  tmp_path,
):
  ctx = make_ctx(tmp_path)
  sess = smoke_browser.BrowserSession(ctx)
  api = {"qname": "2026-11-29", "nj": 2, "job_list": [{"jid": 7}, {"jid": 8}]}

  def handle(route):
    path = urlsplit(route.request.url).path
    if path == "/api/jobs/":
      route.fulfill(status=200, json=api, headers={"X-Request-ID": "r" * 32})
    elif path.startswith("/api/"):
      route.fulfill(status=500, body="boom", headers={"X-Request-ID": "e" * 32})
    else:
      route.fulfill(
        status=200, headers={"Content-Type": "text/html"}, body=JOB_LIST_PAGE
      )

  visit = checks.Visit(
    view="jobList",
    path="/machine/date/2026-11-29/",
    role="anon",
    api_path=r"/api/jobs/",
  )
  try:
    sess.context_for("anon").route("**/*", handle)
    findings = checks.render_visit(
      ctx, sess, visit, screenshot=True, h7_absent=set()
    )
  finally:
    sess.close()
  by_id = {f.id: f for f in findings}
  mismatch = by_id["BROWSER-RENDERED-API"]
  assert (mismatch.severity, mismatch.fault_layer) == ("fail", "frontend")
  assert mismatch.expected == {"nj": 2} and mismatch.actual == {"nj": 3}
  sub = by_id["BROWSER-SUBREQUEST"]
  assert sub.severity == "fail" and sub.request_id == "e" * 32
  assert sub.suspect_files[0] == "hpcperfstats/site/lib/machine/api.py"
  assert sub.artifacts and sub.log_window is not None
  page = by_id["BROWSER-PAGE"]
  assert page.actual["ready"] == "h7"
  assert "artifacts/anon-joblist.png" in page.artifacts
  assert all(f.covers == ["jobList"] for f in findings)


TABS_PAGE = """<!doctype html><html><body><main>
<div role="tablist">
<button role="tab" aria-selected="true">Metrics</button>
<button role="tab" aria-selected="false">Hosts</button>
<button role="tab" aria-selected="false" disabled>Device</button>
</div>
<div data-testid="admin-monitor-host-time-section" data-section-state="collapsed">
<button>Host time</button></div>
<div data-testid="admin-monitor-cache-stats-section" data-section-state="collapsed">
<button>Cache</button></div>
<div data-testid="admin-monitor-off-section" data-section-state="collapsed">
<button disabled>Off</button></div>
</main><script>
document.querySelectorAll('[role=tab]').forEach((t) => t.addEventListener(
  'click', () => document.querySelectorAll('[role=tab]').forEach(
    (o) => o.setAttribute('aria-selected', String(o === t)))));
document.querySelectorAll('[data-section-state] button').forEach((b) =>
  b.addEventListener('click', () => {
    const root = b.parentElement;
    root.setAttribute('data-section-state', 'loading');
    setTimeout(() => root.setAttribute('data-section-state',
      root.dataset.testid.includes('cache') ? 'error' : 'ready'), 300);
  }));
</script></body></html>"""


def test_iter_tabs_and_expand_sections_skip_disabled_controls(tmp_path):
  ctx = make_ctx(tmp_path)
  sess = smoke_browser.BrowserSession(ctx)
  try:
    with sess.open_page("anon", "tabs") as rec:
      rec.page.route(
        "**/*",
        lambda route: route.fulfill(
          status=200, headers={"Content-Type": "text/html"}, body=TABS_PAGE
        ),
      )
      rec.goto("/machine/job/1/")
      tabs = list(smoke_browser.iter_tabs(rec))
      states = smoke_browser.expand_sections(rec)
  finally:
    sess.close()
  assert tabs == [("Metrics", True), ("Hosts", True)]
  assert {k: v.state for k, v in states.items()} == {
    "admin-monitor-host-time-section": "ready",
    "admin-monitor-cache-stats-section": "error",
    "admin-monitor-off-section": "collapsed",
  }


_COMMIT = "Current github commit: 830c0a7"


@pytest.mark.parametrize(
  "commit, lines, problems",
  [
    (_COMMIT, ["Version 2.4 +3327 commits", "3.0 candidate"], []),
    (_COMMIT, ["Version 2.4 +1 commit"], []),
    (_COMMIT, ["Version 2.4"], []),
    (None, [], []),
    (_COMMIT, [], ["commit link shown with no Version line under it"]),
    (None, ["Version 2.4"], ["build lines shown without a commit link"]),
    (_COMMIT, ["2.4 +3 commits"], ["first build line is not 'Version <tag>'"]),
    (_COMMIT, ["Version 2.4 +0 commits"], ["malformed commit count"]),
    (_COMMIT, ["Version 2.4 +1 commits"], ["malformed commit count"]),
    (_COMMIT, ["Version 2.4 +2 commit"], ["malformed commit count"]),
    (_COMMIT, ["Version 2.4", "3.0 maybe"], ["unexpected build lines"]),
    (
      _COMMIT,
      ["Version 2.4", "3.0 candidate", "extra"],
      ["unexpected build lines"],
    ),
  ],
)
def test_staff_build_line_problems(commit, lines, problems):
  """A commit link with no version line (a build that lost its tags) and
  any line of another shape fail; well-formed lines pass."""
  got = checks.staff_build_line_problems(commit, lines)
  assert [sev for sev, _ in got] == ["fail"] * len(problems)
  assert all(
    msg.startswith(want) for (_, msg), want in zip(got, problems, strict=True)
  )


STAFF_MENU_PAGE = """<!doctype html><html><body><main
data-page-state="ready"><h1>Search</h1>
<button aria-haspopup="menu">Staff actions</button></main><script>
document.querySelector('button').addEventListener('click', () => {
  const menu = document.createElement('div');
  menu.setAttribute('role', 'menu');
  const lines = window.LINES.map(
    (t) => '<span data-testid="staff-build-line">' + t + '</span>');
  menu.innerHTML = '<a role="menuitem" href="#">Current github commit: '
    + 'abc1234</a><div>' + lines.join('') + '</div>';
  document.body.append(menu);
  document.addEventListener('keydown', () => menu.remove(), {once: true});
});
</script></body></html>"""


@pytest.mark.parametrize(
  "lines, severity",
  [(["Version 2.4 +3 commits", "3.0 candidate"], "info"), ([], "fail")],
)
def test_staff_build_lines_handler_opens_the_operator_menu(
  tmp_path, lines, severity
):
  """The operator search visit opens Staff actions, grades the build lines
  under the commit link (a missing version line fails) and closes the menu."""
  ctx = make_ctx(tmp_path)
  sess = smoke_browser.BrowserSession(ctx)
  page = STAFF_MENU_PAGE.replace(
    "<script>", f"<script>window.LINES = {json.dumps(lines)};", 1
  )
  visit = checks.Visit(view="search", path="/machine/", role="operator")
  try:
    with sess.open_page("operator", "search") as rec:
      rec.page.route(
        "**/*",
        lambda route: route.fulfill(
          status=200, headers={"Content-Type": "text/html"}, body=page
        ),
      )
      rec.goto("/machine/")
      run = checks.VisitRun(ctx, rec, visit)
      checks.VIEW_HANDLERS["search"](run)
      menu_closed = rec.page.locator("[role=menu]").count() == 0
  finally:
    sess.close()
  found = [f for f in run.findings if f.id == "BROWSER-STAFF-BUILD-LINES"]
  assert [f.severity for f in found] == [severity]
  assert found[0].actual["commit"] == "Current github commit: abc1234"
  assert menu_closed


def test_staff_build_lines_handler_skips_the_nonstaff_role(tmp_path):
  visit = checks.Visit(view="search", path="/machine/", role="nonstaff")
  run = checks.VisitRun(make_ctx(tmp_path), None, visit)
  checks.VIEW_HANDLERS["search"](run)
  assert run.findings == []


def _settled(state, elapsed_ms=900, bound_ms=30_000):
  return smoke_browser.SectionSettle(state, elapsed_ms, bound_ms)


class _SectionsPage:
  """Fake page: each section turns ``ready`` at its own fake time (None:
  never) after its trigger is clicked; ``wait_for_timeout`` advances the
  clock the harness reads."""

  def __init__(self, ready_at_s):
    self.now = 0.0
    self.ready_at_s = ready_at_s
    self.clicked = set()

  def clock(self):
    return self.now

  def wait_for_timeout(self, ms):
    self.now += ms / 1000

  def _collapsed(self):
    return [t for t in self.ready_at_s if t not in self.clicked]

  def locator(self, _selector):
    page = self

    class _First:
      def click(self):
        page.clicked.add(page._collapsed()[0])

    class _Locator:
      first = _First()

      def count(self):
        return len(page._collapsed())

    return _Locator()

  def evaluate(self, js):
    assert js == smoke_browser.SECTIONS_JS
    out = {}
    for testid, ready_at in self.ready_at_s.items():
      if testid not in self.clicked:
        out[testid] = ["collapsed", True]
      elif ready_at is not None and self.now >= ready_at:
        out[testid] = ["ready", False]
      else:
        out[testid] = ["loading", True]
    return out


def _expand_admin(slow_ready_at_s):
  """All nine sections; those not in ``slow_ready_at_s`` load in 0.5 s."""
  page = _SectionsPage(
    {
      f"admin-monitor-{s}-section": slow_ready_at_s.get(s, 0.5)
      for s in checks.ADMIN_SECTIONS
    }
  )
  rec = type("Rec", (), {"page": page})()
  bounds = {
    f"admin-monitor-{s}-section": ms
    for s, ms in checks.ADMIN_SECTION_WAIT_MS.items()
  }
  return smoke_browser.expand_sections(rec, bounds, clock=page.clock)


def test_expand_sections_waits_for_a_slow_section_within_its_bound():
  """Deploy 461ddfeb: telemetry-health took longer than the one shared
  settle wait, so BROWSER-ADMIN-SECTIONS warned on every host; each section
  now waits up to its own server bound plus margin."""
  states = _expand_admin({"telemetry-health": 40.0})
  assert checks.admin_section_problems(states) == []
  slow = states["admin-monitor-telemetry-health-section"]
  assert slow.state == "ready"
  assert 40_000 <= slow.elapsed_ms < 40_000 + smoke_browser.SECTION_POLL_MS
  assert slow.bound_ms == checks.ADMIN_SECTION_WAIT_MS["telemetry-health"]
  fast = states["admin-monitor-cache-stats-section"]
  assert (fast.state, fast.bound_ms) == (
    "ready",
    smoke_browser.SETTLE_TIMEOUT_MS,
  )
  assert fast.elapsed_ms < 1_000
  detail = checks.section_detail(states)
  assert detail["admin-monitor-telemetry-health-section"] == {
    "state": "ready",
    "settle_ms": slow.elapsed_ms,
    "bound_ms": slow.bound_ms,
  }


def test_expand_sections_warns_past_the_bound_naming_section_and_time():
  """A section still loading past its own bound is the only warn, and the
  message names it with its elapsed time and bound."""
  bound = checks.ADMIN_SECTION_WAIT_MS["telemetry-health"]
  states = _expand_admin({"telemetry-health": None})
  slow = states["admin-monitor-telemetry-health-section"]
  assert slow.state == "loading"
  assert bound <= slow.elapsed_ms < bound + smoke_browser.SECTION_POLL_MS
  warns = [p for p in checks.admin_section_problems(states) if p[1] == "warn"]
  assert warns == [
    (
      "BROWSER-ADMIN-SECTIONS",
      "warn",
      "admin-monitor-telemetry-health-section still loading after"
      f" {slow.elapsed_ms} ms (bound {bound} ms)",
    )
  ]


def test_admin_section_problems_and_job_monitor_compare():
  states = {
    f"admin-monitor-{s}-section": _settled("ready")
    for s in checks.ADMIN_SECTIONS
  }
  assert len(checks.ADMIN_SECTIONS) == 9
  assert checks.admin_section_problems(states) == []
  states["admin-monitor-cache-stats-section"] = _settled("error")
  del states["admin-monitor-host-time-section"]
  del states["admin-monitor-data-quality-section"]
  assert [p[:2] for p in checks.admin_section_problems(states)] == [
    ("H8-ABSENT", "info"),
    ("BROWSER-ADMIN-SECTIONS", "fail"),
    ("BROWSER-ADMIN-SECTIONS", "warn"),
  ]
  api = {"results": [{"username": "a"}, {"username": "b"}]}
  assert checks.compare_job_monitor({"rows": 2, "empty": False}, api) == []
  assert [
    m["field"]
    for m in checks.compare_job_monitor({"rows": 0, "empty": True}, api)
  ] == ["rows", "empty"]
  assert checks.compare_job_monitor({"rows": 0, "empty": True}, {}) == []
  assert checks.compare_job_monitor(None, api)[0]["field"] == "rendered"


def test_power_efficiency_sections_and_summary_compare():
  """A missing or failed chart section and a summary card that disagrees
  with the API are findings; a ready page with matching cards is clean."""
  states = {
    f"power-efficiency-{s}-section": _settled("ready")
    for s in checks.POWER_EFFICIENCY_SECTIONS
  }
  assert checks.section_state_problems("X", [], states) == []
  states["power-efficiency-indicators-section"] = _settled("error")
  assert checks.section_state_problems("X", ["precision"], states) == [
    ("X", "fail", "sections missing: ['precision']"),
    (
      "X",
      "warn",
      "power-efficiency-indicators-section shows an error after 900 ms",
    ),
  ]
  api = {"totals": {"jobs": 1204}}
  ok = {"cards": checks.POWER_EFFICIENCY_CARDS, "jobs": "1,204"}
  assert checks.compare_power_efficiency(ok, api) == []
  assert [
    m["field"]
    for m in checks.compare_power_efficiency({"cards": 3, "jobs": "12"}, api)
  ] == ["cards", "jobs"]
  assert (
    checks.compare_power_efficiency(
      {"cards": checks.POWER_EFFICIENCY_CARDS, "jobs": "0"},
      {"totals": {"jobs": 0}},
    )
    == []
  )
  assert checks.compare_power_efficiency(None, api)[0]["field"] == "rendered"


def test_power_efficiency_summary_picks_the_summary_section_response():
  rec = smoke_browser.PageRecorder(None, "operator", "pe", None)
  base = "/api/power_efficiency/?days=30&bucket=auto"
  rec.api_responses = [
    _FakeResp(f"{base}&section=summary", {"totals": {"jobs": 1}}),
    _FakeResp(f"{base}&section=energy_efficiency", {"rows": []}),
  ]
  url, status, body = checks.power_efficiency_summary(rec)
  assert status == 200 and body == {"totals": {"jobs": 1}}
  assert "section=summary" in url
  rec.api_responses = [_FakeResp(f"{base}&section=machine_use", {})]
  assert checks.power_efficiency_summary(rec) == (None, None, None)


def test_client_gated_staff_page_counts_as_denied_without_a_request():
  """Power efficiency refuses non-staff in the client and sends no API
  request, so the 403-only rule would always fail it."""
  err = {"pageStates": ["error"], "alerts": []}
  assert checks.denied_visible(err, [], client_gated=True)
  assert checks.denied_visible(err, [403], client_gated=True)
  assert not checks.denied_visible(err, [200], client_gated=True)
  assert not checks.denied_visible(err, [])
  assert not checks.denied_visible(
    {"pageStates": ["ready"], "alerts": []}, [], client_gated=True
  )
  assert checks.STAFF_DENIED_VIEWS["powerEfficiency"] == (
    r"/api/power_efficiency/"
  )
  assert {
    v for v, cfg in PAGE_MAP["views"].items() if cfg.get("staff_only")
  } == set(checks.STAFF_DENIED_VIEWS)


def _cdp(rid: str, url: str, **resp: object) -> dict:
  return {"requestId": rid, "response": {"url": url, **resp}}


def test_static_responses_are_recorded_but_not_charged_to_the_cap() -> None:
  """Immutable /static/ assets do no Django work, so the cap skips them."""
  rec = smoke_browser.PageRecorder(None, "operator", "probe", None)
  base = "https://stats.example"
  rec._on_cdp_response(_cdp("1", f"{base}/machine/"))
  rec._on_cdp_response(_cdp("2", f"{base}/api/session/"))
  rec._on_cdp_response(_cdp("3", f"{base}/static/frontend/_next/a.js"))
  rec._on_cdp_response(_cdp("4", f"{base}/static/vendor/bokeh.x.min.js"))
  rec._on_cdp_response(_cdp("5", f"{base}/media/logo.png"))
  rec._on_cdp_response(_cdp("6", f"{base}/api/home/", fromDiskCache=True))
  assert rec.static_ids == {"3", "4"}
  assert rec.network_count() == 3


class _FakeResp:
  def __init__(self, path: str, body: object, status: int = 200) -> None:
    self.url = f"https://stats.example{path}"
    self.status = status
    self._body = body

  def json(self) -> object:
    if isinstance(self._body, Exception):
      raise self._body
    return self._body


def test_api_json_skips_a_response_whose_body_was_lost() -> None:
  """A client-side redirect drops the first body; the next match is used."""
  rec = smoke_browser.PageRecorder(None, "anon", "pub", None)
  path = "/api/pub/cluster-dashboard/"
  rec.api_responses = [
    _FakeResp(path, RuntimeError("No resource with given identifier")),
    _FakeResp(path, {"status": "ready"}),
  ]
  assert rec.api_json(path, first=True)[2] == {"status": "ready"}


def test_api_json_reports_an_unreadable_match_and_none_when_absent() -> None:
  rec = smoke_browser.PageRecorder(None, "anon", "pub", None)
  path = "/api/pub/cluster-dashboard/"
  rec.api_responses = [_FakeResp(path, ValueError("not json"), status=200)]
  url, status, body = rec.api_json(path, first=True)
  assert (status, body) == (200, None) and url.endswith(path)
  assert rec.api_json("/api/jobs/") is None


def test_example_url_views_are_compared_with_their_api_response() -> None:
  """Without an api_path the pub check could never see the dashboard
  bundle and always warned "dashboard API response not observed"."""
  visits, _na, _nosample = checks.plan_visits(
    PAGE_MAP, None, tier="smoke", role="operator", staff=True
  )
  by_view = {v.view: v for v in visits}
  assert by_view["pubClusterDashboard"].api_path == (
    r"/api/pub/cluster-dashboard/"
  )
  assert by_view["jobMonitor"].api_path == r"/api/job_monitor/"
  assert by_view["powerEfficiency"].api_path == r"/api/power_efficiency/"


LAZY_JS = """<script>
const io = new IntersectionObserver((entries) => {
  for (const e of entries) {
    if (!e.isIntersecting || e.target.dataset.stuck) continue;
    io.unobserve(e.target);
    setTimeout(() => {
      e.target.innerHTML = "<div data-plot-state='rendered'>plot</div>";
    }, 50);
  }
}, {rootMargin: "120px 0px"});
document.querySelectorAll(".card").forEach((c) => io.observe(c));
</script>"""


def _lazy_card(key: str, *, stuck: bool = False) -> str:
  """A period card that shows ``Loading`` until scrolled into view."""
  mark = " data-stuck='1'" if stuck else ""
  return (
    f"<div class='card'{mark} style='height:600px'>"
    f"<div role='status'>Loading {key}...</div></div>"
  )


def _grade_lazy_monthly(tmp_path, cards: list[str]) -> tuple[list, int]:
  """Grade a lazy Monthly list; return finding ids and cards still loading."""
  import functools

  body = (
    "<!doctype html><html><body><main data-page-state='ready'>"
    "<div id='pub-dashboard-monthly'><h3>Monthly</h3>"
    + "".join(cards)
    + "</div></main>"
    + LAZY_JS
    + "</body></html>"
  )
  ctx = make_ctx(tmp_path)
  sess = smoke_browser.BrowserSession(ctx)
  visit = checks.Visit(view="pubClusterDashboard", path="/pub/", role="anon")
  try:
    with sess.open_page("anon", "pub") as rec:
      rec.page.set_viewport_size({"width": 1280, "height": 720})
      rec.page.route(
        "**/*",
        lambda route: route.fulfill(
          status=200, headers={"Content-Type": "text/html"}, body=body
        ),
      )
      rec.goto("/pub/")
      rec.settle = functools.partial(type(rec).settle, rec, 1500)
      run = checks.VisitRun(ctx, rec, visit)
      checks._plot_state(run, "monthly period")
      left = rec.page.evaluate(
        "() => document.querySelectorAll('.card [role=status]').length"
      )
  finally:
    sess.close()
  return [f.id for f in run.findings], left


def test_pub_monthly_walks_every_lazy_card(tmp_path):
  """T0 2026-12-06: lazy Monthly cards below the fold were never scrolled
  to, so the pub dashboard timed out on every site; every card is graded."""
  cards = [_lazy_card(f"2026-{n:02d}") for n in range(1, 13)]
  assert _grade_lazy_monthly(tmp_path, cards) == ([], 0)


def test_pub_older_card_stuck_in_view_times_out(tmp_path):
  """An older month that stays loading once scrolled into view is reported."""
  cards = [_lazy_card(f"2026-{n:02d}") for n in range(1, 7)]
  cards[4] = _lazy_card("2026-05", stuck=True)
  ids, left = _grade_lazy_monthly(tmp_path, cards)
  assert ids == ["BROWSER-PLOT-TIMEOUT"]
  assert left >= 1


ADMIN_PAGE_JS = """<script>
document.querySelectorAll('[data-section-state] button').forEach((b) =>
  b.addEventListener('click', () => {
    const root = b.parentElement;
    root.setAttribute('data-section-state', 'loading');
    root.insertAdjacentHTML('beforeend', "<div role='status'>Loading</div>");
    if (root.dataset.testid.includes('telemetry')) return;
    setTimeout(() => {
      root.querySelector('[role=status]').remove();
      root.setAttribute('data-section-state', 'ready');
    }, 100);
  }));
</script>"""


def _grade_admin_monitor(tmp_path, monkeypatch, extra: str = ""):
  """Run ``_admin_monitor`` on a page whose telemetry-health section never
  loads (short bounds); return the findings."""
  import functools

  sections = "".join(
    f"<div data-testid='admin-monitor-{s}-section'"
    f" data-section-state='collapsed'><button>{s}</button></div>"
    for s in checks.ADMIN_SECTIONS
  )
  body = (
    "<!doctype html><html><body><main data-page-state='ready'>"
    f"<h1>Admin Monitor</h1>{sections}{extra}</main>{ADMIN_PAGE_JS}"
    "</body></html>"
  )
  monkeypatch.setattr(
    checks, "ADMIN_SECTION_WAIT_MS", {"telemetry-health": 1500}
  )
  monkeypatch.setattr(smoke_browser, "SETTLE_TIMEOUT_MS", 3000)
  ctx = make_ctx(tmp_path)
  cache = smoke_browser_policy.admin_section_route("cache")
  ctx.budgets["routes"][cache] = {"warn_ms": 1, "fail_ms": 2}
  sess = smoke_browser.BrowserSession(ctx)
  visit = checks.Visit(
    view="adminMonitor", path="/machine/admin_monitor/", role="anon"
  )
  try:
    with sess.open_page("anon", "admin") as rec:
      rec.page.route(
        "**/*",
        lambda route: route.fulfill(
          status=200, headers={"Content-Type": "text/html"}, body=body
        ),
      )
      rec.goto(visit.path)
      rec.settle = functools.partial(type(rec).settle, rec, 1500)
      run = checks.VisitRun(ctx, rec, visit)
      checks._admin_monitor(run)
  finally:
    sess.close()
  return run.findings


def test_stuck_admin_section_is_not_also_a_plot_timeout(tmp_path, monkeypatch):
  """Deploy 461ddfeb: a section still loading past its wait was reported by
  BROWSER-ADMIN-SECTIONS and again as 'sections: plot still loading'; the
  stuck section is reported once, and settled sections get their route
  budget graded (the stuck one does not)."""
  findings = _grade_admin_monitor(tmp_path, monkeypatch)
  problems = [
    (f.id, f.severity, f.message)
    for f in findings
    if f.severity != "info" or f.id.startswith("LOAD-")
  ]
  assert [p[:2] for p in problems] == [
    ("BROWSER-ADMIN-SECTIONS", "warn"),
    ("LOAD-BUDGET-ROUTE", "info"),
  ]
  assert problems[0][2].startswith(
    "adminMonitor: admin-monitor-telemetry-health-section still loading after"
  )
  budget = next(f for f in findings if f.id == "LOAD-BUDGET-ROUTE")
  assert budget.covers == [smoke_browser_policy.admin_section_route("cache")]


class _Resp:
  """Recorded ``/api/`` response stand-in (``url`` and ``json()``)."""

  def __init__(self, url, body):
    self.url = url
    self._body = body

  def json(self):
    if isinstance(self._body, Exception):
      raise self._body
    return self._body


def test_partial_telemetry_scan_answer_warns_naming_the_section():
  """Admin Monitor 2026-12-12: telemetry health answers a partial scan at
  its budget instead of a 504; the smoke reports it, naming the section."""
  base = "https://h/api/admin_monitor/?section="
  note = "Telemetry health scan stopped after 100 s at its 100 s budget"
  responses = [
    _Resp(base + "cache", {"cache": {"scan_incomplete": True}}),
    _Resp(
      base + "telemetry_health",
      {
        "telemetry_health": {
          "scan_incomplete": True,
          "scan_incomplete_note": note,
        }
      },
    ),
    _Resp(base + "hosts", RuntimeError("body gone")),
    _Resp("https://h/api/home/", {"scan_incomplete": True}),
  ]
  problems = checks.admin_scan_incomplete_problems(responses)
  assert problems == [
    (
      "BROWSER-ADMIN-SCAN-INCOMPLETE",
      "warn",
      "section=cache answered with a partial scan: no note",
    ),
    (
      "BROWSER-ADMIN-SCAN-INCOMPLETE",
      "warn",
      f"section=telemetry_health answered with a partial scan: {note}",
    ),
  ]
  complete = _Resp(
    base + "telemetry_health", {"telemetry_health": {"scan_incomplete": False}}
  )
  assert checks.admin_scan_incomplete_problems([complete]) == []


def test_plot_loading_outside_a_stuck_section_is_still_a_plot_timeout(
  tmp_path, monkeypatch
):
  """Skipping the stuck section does not hide a plot stuck elsewhere."""
  findings = _grade_admin_monitor(
    tmp_path, monkeypatch, "<div data-plot-state='loading'>plot</div>"
  )
  ids = [f.id for f in findings if f.severity == "warn"]
  assert ids == ["BROWSER-PLOT-TIMEOUT", "BROWSER-ADMIN-SECTIONS"]
