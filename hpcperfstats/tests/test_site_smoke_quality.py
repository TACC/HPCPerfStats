"""site_smoke Q1-Q4 predicates, record-only mode, H8 agreement, DEPLOY-MIGRATIONS."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from hpcperfstats.tests.site_smoke_import import FakeAdapter, make_ctx

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
import pytest
from site_smoke import policy, registry
from site_smoke.checks import deploy, quality
from site_smoke.config import Secrets
from site_smoke.truth_db import TruthError
# isort: on

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def test_q1_thresholds() -> None:
  assert quality.q1(NOW, NOW - timedelta(minutes=10)).severity == "info"
  assert quality.q1(NOW, NOW - timedelta(minutes=16)).severity == "warn"
  late = quality.q1(NOW, NOW - timedelta(hours=3))
  assert (late.severity, late.value) == ("fail", 180.0)
  assert quality.q1(NOW, None).severity == "fail"


def test_q2_q3_q4_thresholds() -> None:
  assert quality.q2(100, 96).severity == "info"
  assert quality.q2(100, 94).severity == "warn"
  assert quality.q2(0, 0).value is None
  assert quality.q3(40, [100, 100, 90]).severity == "info"
  assert quality.q3(20, [100, 100, 90]).severity == "warn"
  assert quality.q3(5, [0, 0]).value is None
  assert quality.q4(NOW, NOW - timedelta(hours=2)).severity == "info"
  assert quality.q4(NOW, NOW - timedelta(hours=25)).severity == "warn"
  assert quality.q4(NOW, None).severity == "fail"


def test_record_only_downgrades_breaches_to_info() -> None:
  """While thresholds are record-only a fail is info tagged record-only."""
  q = quality.q1(NOW, None)
  on = quality.quality_finding(q, True)
  assert (on.id, on.severity, on.tags, on.layer) == (
    "Q1",
    "info",
    ["record-only"],
    "quality",
  )
  off = quality.quality_finding(q, False)
  assert (off.severity, off.tags) == ("fail", [])
  ok = quality.quality_finding(quality.q2(10, 10), True)
  assert (ok.severity, ok.tags) == ("info", [])


class FakeTruth:
  """Answers the four Q templates by name."""

  tz = "UTC"

  def __init__(self, fail=False, fail_only=()) -> None:
    self.fail = fail
    self.fail_only = set(fail_only)
    self.names: list[str] = []

  def query(self, name, params, record=None):
    self.names.append(name)
    if record is not None:
      record.append({"template": name})
    if self.fail or name in self.fail_only:
      raise TruthError(name, "canceled", timeout=True)
    return {
      "Q1_INGEST_FRESHNESS": [
        {"now": NOW, "newest": NOW - timedelta(minutes=30)}
      ],
      "Q2_METRICS_COMPLETENESS": [{"total": 200, "with_metrics": 150}],
      "Q3_WEEKDAY_COUNTS": [{"n": n} for n in (50, 100, 100, 100)],
      "Q4_ACCOUNTING_FRESHNESS": [
        {"now": NOW, "newest": NOW - timedelta(hours=1)}
      ],
      "PERF_RANK_COVERAGE": [
        {"total": 200, "ranked": 199, "oldest_unranked": NOW}
      ],
    }[name]


def test_compute_quality_uses_only_q_templates() -> None:
  record: list[dict] = []
  now, values = quality.compute_quality(FakeTruth(), record)
  assert now == NOW
  assert [r["template"] for r in record] == [
    "Q1_INGEST_FRESHNESS",
    "Q2_METRICS_COMPLETENESS",
    "Q3_WEEKDAY_COUNTS",
    "Q4_ACCOUNTING_FRESHNESS",
  ]
  assert values["Q1"].value == 30.0
  assert values["Q2"].value == 75.0
  assert values["Q3"].value == 50.0
  assert values["Q4"].value == 1.0


def test_q_checks_are_record_only_and_computed_once(tmp_path) -> None:
  """Q1-Q4 share one computation; breaches are record-only info."""
  ctx = make_ctx(tmp_path)
  ctx.truth = FakeTruth()
  findings = [
    f
    for fn in (
      quality.check_q1,
      quality.check_q2,
      quality.check_q3,
      quality.check_q4,
    )
    for f in fn(ctx)
  ]
  assert [f.id for f in findings] == ["Q1", "Q2", "Q3", "Q4"]
  assert all(f.severity == "info" for f in findings)
  assert findings[0].tags == ["record-only"]
  assert len(ctx.truth.names) == 4


def test_q_check_timeout_is_skipped(tmp_path) -> None:
  ctx = make_ctx(tmp_path)
  ctx.truth = FakeTruth(fail=True)
  assert [(f.id, f.severity) for f in quality.check_q2(ctx)] == [
    ("Q2", "skipped")
  ]


def test_q1_timeout_leaves_q2_q4_measured_and_runs_q1_once(tmp_path) -> None:
  """Q1's statement timeout skipped Q2-Q4 with Q1's message, and every
  check (Q1-Q4, H8) reran the whole set from Q1."""
  ctx = make_ctx(tmp_path, secrets=Secrets(operator_key="k" * 64))
  ctx.truth = FakeTruth(fail_only={"Q1_INGEST_FRESHNESS"})
  checks = (
    quality.check_q1,
    quality.check_q2,
    quality.check_q3,
    quality.check_q4,
    quality.check_h8,
  )
  by_id = {f.id: f for fn in checks for f in fn(ctx)}
  assert by_id["Q1"].severity == "skipped"
  assert "Q1_INGEST_FRESHNESS" in by_id["Q1"].message
  assert [by_id[q].actual for q in ("Q2", "Q3", "Q4")] == [75.0, 50.0, 1.0]
  assert by_id["H8-DATA-QUALITY"].severity == "skipped"
  assert "Q1" in by_id["H8-DATA-QUALITY"].message
  assert ctx.truth.names.count("Q1_INGEST_FRESHNESS") == 1
  assert ctx.truth.names.count("Q4_ACCOUNTING_FRESHNESS") == 1


def test_host_data_templates_bind_literal_time_bounds() -> None:
  """``now() - make_interval(...)`` on host_data defeats Timescale
  plan-time chunk exclusion; Q1 timed out on two sites."""
  from site_smoke.truth_db import TEMPLATES, template_params

  for name in ("Q1_INGEST_FRESHNESS", "T4_NEWEST_HOST_DATA"):
    sql = TEMPLATES[name]
    assert "now() - make_interval" not in sql
    assert "now() + make_interval" not in sql
  assert template_params("Q1_INGEST_FRESHNESS") == {"lo", "hi"}
  assert template_params("T4_NEWEST_HOST_DATA") == {"lo"}


def test_t4_newest_sample_is_bounded_by_now() -> None:
  """hpcperfstats02/04 2026-12-12: a node whose clock runs ahead writes
  future host_data; T4 must not pick it as the newest sample."""
  from site_smoke.truth_db import TEMPLATES

  assert "AND time <= now()" in TEMPLATES["T4_NEWEST_HOST_DATA"]


def test_with_metrics_pick_reads_no_jsonb_and_follows_end_time() -> None:
  """T0 2026-12-06 (01): the with-metrics pick detoasted
  host_data_schema_json for every job of the day and timed out."""
  from site_smoke.truth_db import TEMPLATES

  pick = TEMPLATES["S_DAY_SPECIAL_JOBS"].split("AS failed, ")[1]
  assert "host_data_schema_json" not in pick
  assert "metrics_version IS NOT NULL" in pick
  assert "ORDER BY end_time" in pick


def test_every_special_job_pick_follows_the_end_time_index() -> None:
  """T0 / T1 2026-12-09 (01): ``ORDER BY jid LIMIT 1`` made the planner
  walk job_data_pkey with the day as a filter, so SAMPLER-EMPTY timed out
  at every tier; each pick must order by end_time first."""
  from site_smoke.truth_db import TEMPLATES

  picks = TEMPLATES["S_DAY_SPECIAL_JOBS"].split("(SELECT jid ")[1:]
  assert len(picks) == 4
  for pick in picks:
    assert "ORDER BY end_time, jid LIMIT 1" in pick, pick


def test_typed_job_pick_reads_jsonb_only_inside_a_bounded_scan() -> None:
  """The typed-job pick must not detoast every schema of a day (the
  2026-12-06 with-metrics timeout): the jsonb test runs on at most
  TYPED_SCAN_ROWS rows taken in end_time index order."""
  from site_smoke.truth_db import TEMPLATES, template_params

  sql = TEMPLATES["S_DAY_TYPED_JOB"]
  inner, outer = sql.split(") AS scanned ")
  assert "ORDER BY end_time, jid LIMIT %(scan)s" in inner
  assert "jsonb_typeof" not in inner and "<>" not in inner
  assert "host_data_schema_json <> '{}'::jsonb" in outer
  assert template_params("S_DAY_TYPED_JOB") == {"lo", "hi", "tz", "scan"}


def test_q1_bounds_are_computed_once_around_now() -> None:
  truth = FakeTruth()
  seen: list[dict] = []
  query = truth.query
  truth.query = lambda n, p, r=None: (seen.append(p), query(n, p, r))[1]
  quality.compute_quality(truth, [])
  span = seen[0]["hi"] - seen[0]["lo"]
  assert span == timedelta(
    days=quality.Q1_LOOKBACK_DAYS, minutes=quality.Q1_SKEW_MINUTES
  )


def test_q_checks_registered_without_roles() -> None:
  """Q1-Q4 need only the DB, so the non-staff unattended run keeps them."""
  for qid in ("Q1", "Q2", "Q3", "Q4"):
    chk = registry.REGISTRY[qid]
    assert (chk.layer, chk.why_live) == ("quality", "data-quality")
    assert not chk.needs_roles and not chk.staff_only
  h8 = registry.REGISTRY["H8-DATA-QUALITY"]
  assert h8.staff_only and h8.covers_routes == ("api/admin_monitor/",)


def _section(values: dict, computed_at: datetime) -> dict:
  return {
    "data_quality": {
      "checks": [{"id": k, "value": v} for k, v in values.items()],
      "computed_at": computed_at.isoformat(),
    }
  }


def test_h8_absent_when_section_missing() -> None:
  for status, body in ((400, None), (200, {"telemetry_health": {}})):
    f = quality.h8_findings({}, status, body, NOW)
    assert [(x.id, x.severity) for x in f] == [("H8-ABSENT", "info")]


def test_h8_agrees_after_shifting_cached_ages() -> None:
  """A 4-minute-old section agrees once Q1/Q4 ages are shifted."""
  _, harness = quality.compute_quality(FakeTruth(), [])
  body = _section(
    {"Q1": 26.0, "Q2": 75.0, "Q3": 50.0, "Q4": 1.0 - 4 / 60},
    NOW - timedelta(minutes=4),
  )
  f = quality.h8_findings(harness, 200, body, NOW)
  assert [(x.id, x.severity) for x in f] == [("H8-AGREE", "info")]


def test_h8_disagreement_fails_with_expected_actual() -> None:
  _, harness = quality.compute_quality(FakeTruth(), [])
  body = _section({"Q1": 30.0, "Q2": 60.0, "Q3": 50.0, "Q4": 1.0}, NOW)
  f = quality.h8_findings(harness, 200, body, NOW)[0]
  assert (f.id, f.severity) == ("H8-AGREE", "fail")
  assert f.expected == {"Q2": 75.0} and f.actual == {"Q2": 60.0}


def test_h8_check_reads_admin_monitor_section(tmp_path) -> None:
  _, harness = quality.compute_quality(FakeTruth(), [])
  body = _section({k: v.value for k, v in harness.items()}, NOW)
  adapter = FakeAdapter([(200, {}, json.dumps(body))])
  ctx = make_ctx(
    tmp_path,
    secrets=Secrets(operator_key="k" * 64),
    adapter_factory=lambda: adapter,
  )
  ctx.truth = FakeTruth()
  f = quality.check_h8(ctx)
  assert [(x.id, x.severity) for x in f] == [("H8-AGREE", "info")]
  assert "section=data_quality" in adapter.sent[0].url


def _section_budgets(section_limits: dict) -> dict:
  """Budgets whose generic Admin Monitor route fails every answer."""
  return {
    "record_only": False,
    "default": {"warn_ms": 1e9, "fail_ms": 2e9},
    "routes": {
      policy.ADMIN_ROUTE: {"warn_ms": 0, "fail_ms": 0},
      policy.admin_section_route("data_quality"): section_limits,
    },
    "views": {},
  }


def _h8_with_budgets(tmp_path, budgets: dict) -> list:
  _, harness = quality.compute_quality(FakeTruth(), [])
  body = _section({k: v.value for k, v in harness.items()}, NOW)
  ctx = make_ctx(
    tmp_path,
    secrets=Secrets(operator_key="k" * 64),
    adapter_factory=lambda: FakeAdapter([(200, {}, json.dumps(body))]),
  )
  ctx.truth = FakeTruth()
  ctx.budgets = budgets
  return quality.check_h8(ctx)


def test_h8_answer_is_graded_against_the_data_quality_section_budget(
  tmp_path,
) -> None:
  """Admin Monitor 2026-12-12: the direct data_quality call was not graded
  by its section budget. Past it warns naming the section route; within it
  nothing is reported, although the generic route budget would fail."""
  past = _h8_with_budgets(
    tmp_path, _section_budgets({"warn_ms": 0, "fail_ms": 1e9})
  )
  assert [(x.id, x.severity) for x in past] == [
    ("H8-AGREE", "info"),
    ("LOAD-BUDGET-ROUTE", "warn"),
  ]
  assert past[1].covers == [policy.admin_section_route("data_quality")]
  assert past[1].role == "operator" and "section=data_quality" in past[1].url
  within = _h8_with_budgets(
    tmp_path, _section_budgets({"warn_ms": 1e9, "fail_ms": 2e9})
  )
  assert [x.id for x in within] == ["H8-AGREE"]


def test_deploy_migrations_mapping() -> None:
  ok = deploy.migrations_findings([], 0, "No changes detected")
  assert [(f.id, f.severity) for f in ok] == [("DEPLOY-MIGRATIONS", "info")]
  bad = deploy.migrations_findings(["machine.0099_x"], 0, "")
  assert (bad[0].severity, bad[0].actual) == ("fail", ["machine.0099_x"])
  drift = deploy.migrations_findings([], 1, "Migrations for 'machine':")
  assert [(f.id, f.severity) for f in drift] == [
    ("DEPLOY-MIGRATIONS", "info"),
    ("DEPLOY-MIGRATIONS-MISSING", "fail"),
  ]
  assert "Migrations for" in drift[1].actual


def test_deploy_check_combines_plan_and_makemigrations(
  monkeypatch, tmp_path
) -> None:
  monkeypatch.setattr(
    deploy, "unapplied_migrations", lambda: ["machine.0099_x"]
  )
  monkeypatch.setattr(deploy, "makemigrations_check", lambda: (0, ""))
  f = deploy.check_deploy_migrations(make_ctx(tmp_path))
  assert [(x.id, x.severity) for x in f] == [("DEPLOY-MIGRATIONS", "fail")]
  assert registry.REGISTRY["DEPLOY-MIGRATIONS"].layer == "deploy"


def test_makemigrations_check_maps_system_exit(monkeypatch) -> None:
  """--check exiting 1 (changes) is captured, never raised."""
  import django.core.management as management

  def fake(*args, **kwargs):
    kwargs["stdout"].write("Migrations for 'machine':\n")
    raise SystemExit(1)

  monkeypatch.setattr(management, "call_command", fake)
  assert deploy.makemigrations_check() == (1, "Migrations for 'machine':\n")


def test_perf_rank_coverage_grades_unranked_recent_jobs() -> None:
  """Every recently ended job must carry a stored Performance rank."""
  assert quality.perf_rank_coverage(100, 100, None).severity == "info"
  assert quality.perf_rank_coverage(0, 0, None).value is None
  assert quality.perf_rank_coverage(1000, 995, NOW).severity == "warn"
  stuck = quality.perf_rank_coverage(100, 50, NOW)
  assert (stuck.severity, stuck.value) == ("fail", 50.0)
  assert NOW.isoformat() in stuck.detail


def test_perf_rank_check_fails_for_real_and_names_the_thread(tmp_path) -> None:
  """Not record-only: an unranked recent job is a real finding."""
  ctx = make_ctx(tmp_path)

  class _Truth(FakeTruth):
    def query(self, name, params, record=None):
      if name == "PERF_RANK_COVERAGE":
        if record is not None:
          record.append({"template": name})
        return [{"total": 10, "ranked": 2, "oldest_unranked": NOW}]
      return super().query(name, params, record)

  ctx.truth = _Truth()
  (f,) = quality.check_perf_rank_coverage(ctx)
  assert (f.id, f.severity, f.tags) == ("PERF-RANK-COVERAGE", "fail", [])
  assert f.db_queries == [{"template": "PERF_RANK_COVERAGE"}]
  assert any("performance_rank_refresher" in p for p in f.suspect_files)
  ctx.truth = FakeTruth(fail=True)
  assert [
    (f.id, f.severity) for f in quality.check_perf_rank_coverage(ctx)
  ] == [("PERF-RANK-COVERAGE", "skipped")]
  chk = registry.REGISTRY["PERF-RANK-COVERAGE"]
  assert not chk.needs_roles and not chk.staff_only


def test_q2_counts_only_jobs_update_metrics_lists() -> None:
  """Admin Monitor Q2 leaves out jobs shorter than METRICS_MIN_RUNTIME_S
  (update_metrics never lists them); the harness Q2 must match it for H8."""
  import re
  from pathlib import Path

  from site_smoke.truth_db import TEMPLATES, template_params

  src = (
    Path(__file__).resolve().parents[1] / "site/lib/machine/cache_utils.py"
  ).read_text()
  m = re.search(r"^METRICS_MIN_RUNTIME_S\s*=\s*(\d+)", src, re.M)
  assert m and int(m.group(1)) == quality.Q2_MIN_RUNTIME_S
  sql = TEMPLATES["Q2_METRICS_COMPLETENESS"]
  assert "runtime IS NULL OR runtime >= %(min_runtime)s" in sql
  assert "min_runtime" in template_params("Q2_METRICS_COMPLETENESS")
  seen: dict[str, dict] = {}

  class Recording(FakeTruth):
    def query(self, name, params, record=None):
      seen[name] = params
      return super().query(name, params, record)

  quality.compute_quality(Recording(), [])
  q2 = seen["Q2_METRICS_COMPLETENESS"]
  assert q2["min_runtime"] == quality.Q2_MIN_RUNTIME_S


def test_space_alert_severities_cover_every_forecast_kind() -> None:
  from hpcperfstats.dbload.lib.archive_space_forecast import (
    ARCHIVE_SPACE_ALERT_KINDS,
  )

  assert set(quality.SPACE_ALERT_SEVERITY) == set(ARCHIVE_SPACE_ALERT_KINDS)


@pytest.mark.parametrize(
  ("status", "body", "severity"),
  [
    (200, {"archive_space": {"alerts": []}}, "info"),
    (200, {"archive_space": {"alerts": ["sealed_archive_full"]}}, "warn"),
    (
      200,
      {
        "archive_space": {
          "alerts": ["archive_data_loss_near", "sealed_archive_full"]
        }
      },
      "fail",
    ),
    (200, {"archive_space": None}, "warn"),
    (200, {"host_stats": []}, "fail"),
    (500, None, "fail"),
  ],
)
def test_space_alert_check_grades_the_section(
  tmp_path, status, body, severity
) -> None:
  adapter = FakeAdapter([(status, {}, json.dumps(body))])
  ctx = make_ctx(
    tmp_path,
    secrets=Secrets(operator_key="k" * 64),
    adapter_factory=lambda: adapter,
  )
  (finding,) = quality.check_space_alert(ctx)
  assert (finding.id, finding.severity) == ("ARCHIVE-SPACE-ALERT", severity)
  assert "section=archive_space" in adapter.sent[0].url
