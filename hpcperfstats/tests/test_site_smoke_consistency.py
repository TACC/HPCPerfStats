"""site_smoke consistency checks: C/T predicates and their thin I/O wrappers."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from hpcperfstats.tests.site_smoke_import import FakeAdapter, make_ctx
from hpcperfstats.tests.urlconf_route_catalog import EXPECTED_ROUTE_TEMPLATES

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke import registry
from site_smoke.checks import consistency as cons
from site_smoke.fault_layer import ApiError, CacheState
from site_smoke.samples import JobSample, Samples
from site_smoke.truth_db import TruthError
# isort: on

CHECK_IDS = {
  "C1",
  "C3",
  "C4",
  "C5",
  "C6",
  "C7",
  "C9",
  "C10",
  "C11",
  "C13",
  "C14",
  "C15",
  "T1",
  "T2",
  "T3",
  "T4",
}


def test_every_consistency_check_is_registered_with_real_routes() -> None:
  """Exact ids are registered and every covered route exists."""
  registered = {
    cid: chk
    for cid, chk in registry.REGISTRY.items()
    if chk.fn.__module__ == cons.__name__
  }
  assert set(registered) == CHECK_IDS
  for chk in registered.values():
    assert chk.covers_routes
    assert set(chk.covers_routes) <= EXPECTED_ROUTE_TEMPLATES
    assert "operator" in chk.needs_roles
  assert registered["C3"].tiers == frozenset({"deep"})
  assert registered["C5"].tiers == frozenset({"deep"})


def test_c1_listed_day_with_jobs_passes() -> None:
  assert cons.c1_day_listed("2026-01-02", 3, True, 3) is None


def test_c1_day_missing_from_date_list() -> None:
  f = cons.c1_day_listed("2026-01-02", 3, False, 3)
  assert (f.id, f.fault_layer) == ("C1", "api")
  assert f.expected == {"day": "2026-01-02", "listed": True}
  assert f.actual == {"day": "2026-01-02", "listed": False}


def test_c1_listed_day_with_zero_nj() -> None:
  f = cons.c1_day_listed("2026-01-02", 3, True, 0)
  assert (f.id, f.expected, f.actual) == ("C1", ">= 1", 0)
  assert f.truth == {"db": 3, "api": 0}


def test_c1_list_error_is_api_error() -> None:
  f = cons.c1_day_listed("2026-01-02", 3, True, ApiError(503))
  assert f.fault_layer == "api_error"


def test_t1_count_equal_and_mismatch() -> None:
  assert cons.t1_count("day", "2026-01-02", 4, 4) is None
  f = cons.t1_count("month", "2026-01", 40, 39)
  assert (f.id, f.expected, f.actual, f.fault_layer) == ("T1", 40, 39, "api")
  stale = cons.t1_count("day", "d", 4, 3, CacheState(True))
  assert stale.fault_layer == "api_stale_cache"


def test_c3_parts_sum_to_total() -> None:
  assert cons.c3_sum("month", "2026-01", {"a": 1, "b": 2}, 3, {}, 3) is None
  f = cons.c3_sum("month", "2026-01", {"a": 1}, 3, {"a": 1, "b": 2}, 3)
  assert (f.id, f.expected, f.actual, f.fault_layer) == ("C3", 3, 1, "api")
  err = cons.c3_sum("year", "2026", {"2026-01": ApiError(500)}, 3, {}, 3)
  assert err.fault_layer == "api_error"


def test_c4_nj_agree_names_odd_endpoint() -> None:
  ok = {"list": 2, "histogram": 2, "batch": 2}
  assert cons.c4_nj_agree("d", ok, 2) is None
  f = cons.c4_nj_agree("d", {"list": 2, "histogram": 2, "batch": 1}, 2)
  assert f.id == "C4"
  assert f.expected == {"list": 2, "histogram": 2, "batch": 2}
  assert f.actual == {"list": 2, "histogram": 2, "batch": 1}
  assert "odd: batch" in f.message


def test_c4_endpoints_agreeing_with_each_other_pass() -> None:
  """C4 is endpoint agreement; a shared DB difference is T1's finding."""
  assert (
    cons.c4_nj_agree("d", {"list": 3, "histogram": 3, "batch": 3}, 2) is None
  )


def test_c5_page_sums() -> None:
  rows = [{"node_hrs": 1.0}, {"node_hrs": 2.0}]
  assert cons.c5_page_sums("d", 2, 3.0, rows) is None
  f = cons.c5_page_sums("d", 3, 3.5, rows)
  assert f.id == "C5"
  assert f.expected == {"rows": 3, "node_hours": 3.5}
  assert f.actual == {"rows": 2, "node_hours": 3.0}


def test_c6_row_matches() -> None:
  row = {"jid": "1", "nhosts": 2, "username": "u"}
  assert cons.c6_row_matches("1", row, dict(row)) is None
  f = cons.c6_row_matches("1", row, {**row, "nhosts": 3})
  assert (f.id, f.expected, f.actual) == ("C6", {"nhosts": 3}, {"nhosts": 2})
  assert cons.c6_row_matches("1", None, row).id == "C6"


def test_c7_type_and_plots() -> None:
  assert (
    cons.c7_type("1", "cpu", {"status": "ready", "stats_data": [1]}) is None
  )
  assert cons.c7_type("1", "cpu", {"status": "loading"}) is None
  f = cons.c7_type("1", "cpu", {"status": "ready", "stats_data": []})
  assert (f.id, f.actual) == ("C7", "empty")
  assert cons.c7_type("1", "cpu", ApiError(500)).fault_layer == "api_error"
  assert cons.c7_plots("1", [202, 200], {}) is None
  slow = cons.c7_plots("1", [202, 202, 202], {"loading_plots": ["roofline"]})
  assert (slow.id, slow.severity, slow.expected, slow.actual) == (
    "C7",
    "warn",
    200,
    202,
  )
  assert cons.c7_plots("1", [500], None).fault_layer == "api_error"


def test_c9_monitor_total() -> None:
  assert cons.c9_monitor_total("u", 4, 4, None) is None
  f = cons.c9_monitor_total("u", 4, 5, None)
  assert (f.id, f.expected, f.actual) == ("C9", 5, 4)


def test_c10_out_of_range_and_finding() -> None:
  out = cons.c10_out_of_range(
    ["2025-12", "2026-01"], ["2024", "2026"], ["2026-01"]
  )
  assert out == ["2024", "2025-12"]
  assert cons.c10_finding([], []) is None
  f = cons.c10_finding(out, ["2024"])
  assert f.id == "C10" and f.actual == out and f.fault_layer == "api"
  assert cons.c10_finding(["2024"], ["2024"]).fault_layer == "data"


def test_c11_machine_names() -> None:
  assert cons.c11_machine_names({"home": "ls6", "pub": "ls6"}) is None
  f = cons.c11_machine_names({"home": "ls6", "pub": "vista"})
  assert (f.id, f.actual) == ("C11", {"home": "ls6", "pub": "vista"})


def test_c13_hosts() -> None:
  assert cons.c13_hosts("1", ["a", "b"], 2, ["a", "b"], 2) is None
  f = cons.c13_hosts("1", ["a"], 2, ["a"], 2)
  assert (f.id, f.fault_layer) == ("C13", "data")
  assert cons.c13_hosts("1", ["a"], 1, ["a", "b"], 2).fault_layer == "api"


def test_c14_host_plot() -> None:
  assert cons.c14_host_plot("h", {"plot_item": {"a": 1}}, None, None) is None
  assert (
    cons.c14_host_plot("h", {"plot_unavailable_reason": "r"}, 0, None) is None
  )
  assert (
    cons.c14_host_plot("h", {"plot_item": None}, None, None).severity == "fail"
  )
  warn = cons.c14_host_plot("h", {"plot_unavailable_reason": "r"}, 3, None)
  assert (warn.id, warn.severity, warn.expected, warn.actual) == (
    "C14",
    "warn",
    "plot_item",
    "r",
  )


def test_t2_years() -> None:
  assert cons.t2_years([2026, 2025], [2025, 2026]) is None
  f = cons.t2_years([2026, 2025], [2026])
  assert (f.id, f.expected, f.actual) == ("T2", [2025, 2026], [2026])


def test_t3_row_compares_instants_across_offsets() -> None:
  db = {"nhosts": 1, "end_time": datetime(2026, 1, 2, 9, tzinfo=UTC)}
  api = {"nhosts": 1, "end_time": "2026-01-02T03:00:00-06:00"}
  assert cons.t3_row("1", db, api) is None
  f = cons.t3_row("1", db, {**api, "nhosts": 2})
  assert (f.id, f.expected, f.actual) == ("T3", {"nhosts": 1}, {"nhosts": 2})
  assert cons.t3_row("1", None, api).id == "T3"


def test_t4_newest() -> None:
  none = cons.t4_newest(None, None)
  assert (none.id, none.severity, none.fault_layer) == ("T4", "warn", "data")
  assert (
    cons.t4_newest({"time": 1, "host": "h"}, {"plot_item": {"x": 1}}) is None
  )
  f = cons.t4_newest({"time": 1, "host": "h"}, {"plot_item": None})
  assert (f.id, f.expected, f.fault_layer) == ("T4", "plot_item", "api")


class FakeTruth:
  """DB truth stand-in for the check I/O wrappers."""

  tz = "UTC"

  def __init__(self, count=5, fail=False) -> None:
    self.count = count
    self.fail = fail

  def _rec(self, record, name):
    if record is not None:
      record.append({"template": name, "params": {}})

  def range_count(self, lo, hi, record=None):
    self._rec(record, "T1_RANGE_COUNT")
    if self.fail:
      raise TruthError("T1_RANGE_COUNT", "canceled", timeout=True)
    return self.count

  def drill_day(self, day, _api_jids, limit, record):
    self._rec(record, "S_DAY_PAGE")
    record[-1]["diff"] = {"only_db": ["9"], "only_api": []}

  def newest_host_data(self, record=None):
    self._rec(record, "T4_NEWEST_HOST_DATA")

  def user_window_count(self, username, since, until, record=None):
    self._rec(record, "C9_USER_WINDOW_COUNT")
    self.window_args = (username, since, until)
    return self.count

  def drill_facet(self, _facet, value, record):
    self._rec(record, "S_FACET_PAGE")
    return self.count

  def power_day_bucket(self, day, cap, record=None):
    self._rec(record, "C15_POWER_DAY_BUCKET")
    self.power_args = (day, cap)
    if self.fail:
      raise TruthError("C15_POWER_DAY_BUCKET", "canceled", timeout=True)
    return {"jobs": 3, "node_hours": 12.5}


def _ctx(tmp_path, replies, **overrides):
  """Context with scripted HTTP replies, FakeTruth and one sampled day."""
  adapter = FakeAdapter(replies)
  ctx = make_ctx(tmp_path, adapter_factory=lambda: adapter, **overrides)
  ctx.limiter._sleep = lambda s: None
  ctx.truth = FakeTruth()
  ctx.samples = Samples(
    seed=7,
    days=["2026-01-02"],
    random_days=[],
    month=None,
    year=None,
    jobs=[JobSample("1", "2026-01-02", "first", "u", "a", "q", ["h"], [])],
    users=["u"],
    accounts=["a"],
    queues=["q"],
  )
  return ctx, adapter


def _jobs_body(nj: int) -> str:
  return json.dumps({"nj": nj, "job_list": [{"jid": "1"}]})


def test_t1_check_mismatch_carries_truth_drilldown_and_response(
  tmp_path,
) -> None:
  """A count mismatch is one T1 fail with db_queries, diff and URL."""
  ctx, _ = _ctx(tmp_path, [(200, {"X-Request-ID": "r1"}, _jobs_body(4))])
  findings = cons.check_t1(ctx)
  assert [f.severity for f in findings] == ["fail"]
  f = findings[0]
  assert (f.id, f.expected, f.actual, f.fault_layer) == ("T1", 5, 4, "api")
  assert f.request_id == "r1" and f.http_status == 200
  assert "end_time__date=2026-01-02" in f.url
  assert [q["template"] for q in f.db_queries] == [
    "T1_RANGE_COUNT",
    "S_DAY_PAGE",
  ]
  assert f.db_queries[-1]["diff"]["only_db"] == ["9"]
  assert f.log_window is not None
  f.validate()


def test_t1_check_cache_hit_blames_stale_cache(tmp_path) -> None:
  """A mismatching Server-Timing cache hit is api_stale_cache."""
  headers = {"Server-Timing": 'cache;desc="hit"'}
  ctx, _ = _ctx(tmp_path, [(200, headers, _jobs_body(4))])
  f = cons.check_t1(ctx)[0]
  assert (f.fault_layer, f.severity, f.tags) == (
    "api_stale_cache",
    "warn",
    ["stale-cache"],
  )


def test_t1_check_agreement_is_one_info_summary(tmp_path) -> None:
  """Agreement yields one info finding."""
  ctx, _ = _ctx(tmp_path, [(200, {}, _jobs_body(5))])
  findings = cons.check_t1(ctx)
  assert [(f.id, f.severity) for f in findings] == [("T1", "info")]


def test_db_timeout_makes_item_skipped(tmp_path) -> None:
  """A DB truth timeout gives a skipped finding, not a crash."""
  ctx, _ = _ctx(tmp_path, [(200, {}, _jobs_body(5))])
  ctx.truth = FakeTruth(fail=True)
  findings = cons.check_t1(ctx)
  assert [(f.id, f.severity) for f in findings] == [("T1", "skipped")]


def test_checks_skip_without_samples(tmp_path) -> None:
  """No samples: skipped, never a silent pass."""
  ctx, _ = _ctx(tmp_path, [(200, {}, "{}")])
  ctx.samples = None
  assert [f.severity for f in cons.check_c1(ctx)] == ["skipped"]


def test_c5_off_by_default_is_na(tmp_path) -> None:
  """C5 runs only with --max-pages > 0."""
  ctx, adapter = _ctx(tmp_path, [(200, {}, "{}")])
  assert [(f.id, f.severity) for f in cons.check_c5(ctx)] == [("C5", "n/a")]
  assert adapter.sent == []


def test_c7_plot_polling_warns_when_still_loading(tmp_path) -> None:
  """Plots answering 202 for every poll end as a C7 warn."""
  detail = json.dumps({"schema": {}, "job_data": {}})
  loading = json.dumps({"status": "loading", "retry_after_seconds": 2})
  ctx, adapter = _ctx(tmp_path, [(200, {}, detail), (202, {}, loading)])
  ctx.truth.drill_jid = lambda jid, q: q.append({"template": "DD_JOB_DATA"})
  findings = cons.check_c7(ctx)
  assert [(f.id, f.severity) for f in findings] == [("C7", "warn")]
  assert len(adapter.sent) == 1 + cons.PLOT_POLLS
  assert findings[0].db_queries == [{"template": "DD_JOB_DATA"}]


def test_c7_polls_only_plot_poll_jobs(tmp_path) -> None:
  """With plot_poll_jobs=0 no plot request is sent."""
  detail = json.dumps({"schema": {}, "job_data": {}})
  ctx, adapter = _ctx(tmp_path, [(200, {}, detail)], plot_poll_jobs=0)
  cons.check_c7(ctx)
  assert all("/plots/" not in r.url for r in adapter.sent)


def test_api_error_response_is_api_error_fault(tmp_path) -> None:
  """A failing list read is a fail with fault api_error and a body excerpt."""
  ctx, _ = _ctx(tmp_path, [(404, {}, "nope")])
  f = cons.check_t1(ctx)[0]
  assert (f.severity, f.fault_layer, f.http_status) == (
    "fail",
    "api_error",
    404,
  )
  assert f.body_excerpt == "nope"


def test_api_reads_are_memoised_per_run(tmp_path) -> None:
  """C1 and T1 share the day's job list read."""
  home = json.dumps({"date_list": [["2026-01", [["2026-01-02", "2"]]]]})
  ctx, adapter = _ctx(tmp_path, [(200, {}, home), (200, {}, _jobs_body(5))])
  cons.check_c1(ctx)
  sent = len(adapter.sent)
  cons.check_t1(ctx)
  assert len(adapter.sent) == sent


def test_t4_check_without_recent_host_data_warns_data(tmp_path) -> None:
  """No host_data in 7 days is a T4 warn with fault data."""
  ctx, adapter = _ctx(tmp_path, [(200, {}, "{}")])
  f = cons.check_t4(ctx)[0]
  assert (f.id, f.severity, f.fault_layer) == ("T4", "warn", "data")
  assert adapter.sent == []


def test_no_smoke_tier_check_runs_a_whole_table_template() -> None:
  """Templates without a WHERE clause on job_data stay out of the smoke tier.

  Every deploy and its T1/T2 follow-ups run the smoke tier; a full scan
  there would add database load to each of those runs (S_DAY_COUNTS and
  T2_YEARS are deep-only).
  """
  from site_smoke import registry, truth_db

  unbounded = {
    name
    for name, sql in truth_db.TEMPLATES.items()
    if "FROM job_data" in sql
    and "WHERE" not in sql.split("FROM job_data", 1)[1]
  }
  assert {"S_DAY_COUNTS", "T2_YEARS"} <= unbounded
  checks = registry.load_all_checks()
  assert "smoke" not in checks["T2"].tiers
  assert "smoke" in checks["T1"].tiers


def test_c15_closed_bucket_is_oldest_full_day() -> None:
  rows = [
    {"label": "2026-12-01", "partial": True},
    {"label": "2026-12-02", "partial": False},
    {"label": "2026-12-03", "partial": False},
    {"label": "2026-12-08", "partial": True},
  ]
  assert cons.c15_closed_bucket({"bucket": "day", "rows": rows}) == rows[1]
  assert cons.c15_closed_bucket({"bucket": "day", "rows": rows[:1]}) is None
  assert cons.c15_closed_bucket({"bucket": "week", "rows": rows}) is None
  assert cons.c15_closed_bucket(None) is None


def test_c15_power_bucket_agrees_within_tolerance() -> None:
  db = {"jobs": 3, "node_hours": 12.5}
  assert cons.c15_power_bucket("d", db, {"jobs": 3, "node_hours": 12.5}) is None
  assert (
    cons.c15_power_bucket("d", db, {"jobs": 3, "node_hours": 12.509}) is None
  )
  big = {"jobs": 9, "node_hours": 200000.0}
  # On a large day the relative tolerance outweighs the absolute floor.
  assert (
    cons.c15_power_bucket("d", big, {"jobs": 9, "node_hours": 200000.15})
    is None
  )


def test_c15_power_bucket_mismatches() -> None:
  db = {"jobs": 3, "node_hours": 12.5}
  jobs = cons.c15_power_bucket(
    "2026-12-02", db, {"jobs": 4, "node_hours": 12.5}
  )
  assert (jobs.id, jobs.severity, jobs.fault_layer) == ("C15", "fail", "api")
  assert jobs.expected == {"jobs": 3, "node_hours": 12.5}
  assert jobs.actual == {"jobs": 4, "node_hours": 12.5}
  assert jobs.why_live == "cross-layer"
  assert "2026-12-02" in jobs.message
  hours = cons.c15_power_bucket("d", db, {"jobs": 3, "node_hours": 12.52})
  assert hours.id == "C15"
  assert cons.c15_power_bucket("d", db, {"jobs": 3}).severity == "fail"
  assert "late ingest" not in jobs.message


def test_c15_db_ahead_on_both_values_warns_late_ingest() -> None:
  """A DB at or above the API on jobs and node-hours is a warn."""
  db = {"jobs": 3, "node_hours": 12.5}
  both = cons.c15_power_bucket("d", db, {"jobs": 2, "node_hours": 9.0})
  assert (both.id, both.severity, both.fault_layer) == ("C15", "warn", "api")
  assert "late ingest of a long job" in both.message
  assert both.expected == {"jobs": 3, "node_hours": 12.5}
  jobs_only = cons.c15_power_bucket("d", db, {"jobs": 2, "node_hours": 12.5})
  assert jobs_only.severity == "warn"
  hours_only = cons.c15_power_bucket("d", db, {"jobs": 3, "node_hours": 11.0})
  assert hours_only.severity == "warn"


def test_c15_mixed_direction_fails() -> None:
  """DB jobs higher but API node-hours higher is a fail, not late ingest."""
  db = {"jobs": 3, "node_hours": 12.5}
  f = cons.c15_power_bucket("d", db, {"jobs": 2, "node_hours": 13.0})
  assert (f.id, f.severity) == ("C15", "fail")
  assert "late ingest" not in f.message


def _power_body(jobs: int, node_hours: float) -> str:
  return json.dumps(
    {
      "section": "machine_use",
      "bucket": "day",
      "window_end": "2026-12-08T10:00:00-06:00",
      "rows": [
        {"label": "2026-12-01", "partial": True, "jobs": 1},
        {
          "label": "2026-12-02",
          "partial": False,
          "jobs": jobs,
          "node_hours": node_hours,
        },
        {"label": "2026-12-08", "partial": True, "jobs": 7},
      ],
    }
  )


def test_c15_check_agreement_reads_closed_day_capped_at_window_end(
  tmp_path,
) -> None:
  ctx, adapter = _ctx(tmp_path, [(200, {}, _power_body(3, 12.5))])
  findings = cons.check_c15(ctx)
  assert [(f.id, f.severity) for f in findings] == [("C15", "info")]
  (req,) = adapter.sent
  assert "/api/power_efficiency/" in req.url
  assert "section=machine_use" in req.url and "days=7" in req.url
  day, cap = ctx.truth.power_args
  assert day.isoformat() == "2026-12-02"
  assert cap == datetime.fromisoformat("2026-12-08T10:00:00-06:00")


def test_c15_check_mismatch_carries_db_query_and_response(tmp_path) -> None:
  ctx, _ = _ctx(tmp_path, [(200, {"X-Request-ID": "r9"}, _power_body(4, 13.0))])
  (f,) = cons.check_c15(ctx)
  assert (f.id, f.severity, f.request_id) == ("C15", "fail", "r9")
  assert f.truth == {
    "db": {"jobs": 3, "node_hours": 12.5},
    "api": {"jobs": 4, "node_hours": 13.0},
  }
  assert [q["template"] for q in f.db_queries] == ["C15_POWER_DAY_BUCKET"]
  f.validate()


def test_c15_check_db_ahead_is_one_warn(tmp_path) -> None:
  ctx, _ = _ctx(tmp_path, [(200, {}, _power_body(2, 9.0))])
  (f,) = cons.check_c15(ctx)
  assert (f.id, f.severity) == ("C15", "warn")
  assert f.db_queries[0]["template"] == "C15_POWER_DAY_BUCKET"
  f.validate()


def test_c15_check_skips_without_full_bucket_or_on_db_timeout(
  tmp_path,
) -> None:
  partial_only = json.dumps(
    {"bucket": "day", "window_end": "2026-12-08T10:00:00-06:00", "rows": []}
  )
  ctx, _ = _ctx(tmp_path, [(200, {}, partial_only)])
  assert [f.severity for f in cons.check_c15(ctx)] == ["skipped"]
  ctx, _ = _ctx(tmp_path, [(200, {}, _power_body(3, 12.5))])
  ctx.truth = FakeTruth(fail=True)
  assert [f.severity for f in cons.check_c15(ctx)] == ["skipped"]


def test_c15_check_api_error_fails(tmp_path) -> None:
  ctx, _ = _ctx(tmp_path, [(503, {}, '{"error": "retry"}')])
  (f,) = cons.check_c15(ctx)
  assert (f.id, f.severity, f.fault_layer) == ("C15", "fail", "api_error")


def _monitor_body(total: int) -> str:
  return json.dumps(
    {
      "window_days": 30,
      "start_time": "2026-11-16T15:29:41+00:00",
      "end_time": "2026-12-16T15:29:41+00:00",
      "results": [{"username": "u", "total_jobs": total}],
    }
  )


def test_c9_counts_the_db_only_up_to_the_monitor_window_end(tmp_path) -> None:
  """hpcperfstats04 2026-12-16 T0: C9 warned 3200 != 3203 because the DB
  count ran to now while job_monitor (cached for the page timeout) counted
  to its own end_time; jobs that ended in between were counted only once.
  The DB count is bounded by the response's end_time."""
  ctx, _ = _ctx(tmp_path, [(200, {}, _monitor_body(5))])
  findings = cons.check_c9(ctx)
  assert [(f.id, f.severity) for f in findings] == [("C9", "info")]
  user, since, until = ctx.truth.window_args
  assert user == "u"
  assert since.isoformat() == "2026-11-16T15:29:41+00:00"
  assert until.isoformat() == "2026-12-16T15:29:41+00:00"


def test_c9_skips_a_monitor_response_without_its_window(tmp_path) -> None:
  """No end_time in the response: skipped, never compared to an open window."""
  body = json.loads(_monitor_body(5))
  del body["end_time"]
  ctx, _ = _ctx(tmp_path, [(200, {}, json.dumps(body))])
  assert [f.severity for f in cons.check_c9(ctx)] == ["skipped"]


def _monitor_urls(adapter) -> list[str]:
  return [r.url for r in adapter.sent if "/api/job_monitor/" in r.url]


def test_c9_reads_a_fresh_monitor_answer_past_the_page_cache(tmp_path) -> None:
  """hpcperfstats04 T0: C9 warned 629 != 634 on every deploy. job_monitor
  is page-cached and the cache is not dropped when sync_acct inserts jobs,
  so jobs that ended before a cached answer's end_time but were ingested
  after it (the accounting backlog caught up at each deploy) were counted
  by the DB only. C9 reads a nonce URL (its own cache key), so the API
  answer is computed when C9 asks and both sides count the same rows."""
  ctx, adapter = _ctx(tmp_path, [(200, {}, _monitor_body(5))])
  assert [(f.id, f.severity) for f in cons.check_c9(ctx)] == [("C9", "info")]
  (url,) = _monitor_urls(adapter)
  assert "smoke_nonce=" in url


def test_c9_confirms_a_mismatch_on_a_second_fresh_read(tmp_path) -> None:
  """Jobs ingested between the API answer and the DB count make the DB
  higher once; a second fresh read that agrees passes."""
  replies = [(200, {}, _monitor_body(4)), (200, {}, _monitor_body(5))]
  ctx, adapter = _ctx(tmp_path, replies)
  assert [(f.id, f.severity) for f in cons.check_c9(ctx)] == [("C9", "info")]
  first, second = _monitor_urls(adapter)
  assert first != second


def test_c9_fails_a_mismatch_that_holds_on_both_fresh_reads(tmp_path) -> None:
  """A fresh answer that still disagrees is a real API fault, not a warn."""
  ctx, adapter = _ctx(tmp_path, [(200, {}, _monitor_body(4))])
  (f,) = cons.check_c9(ctx)
  assert (f.id, f.severity, f.fault_layer) == ("C9", "fail", "api")
  assert (f.expected, f.actual) == (5, 4)
  assert len(_monitor_urls(adapter)) == 2
