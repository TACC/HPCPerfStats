"""metrics_smoke analyzer CLI end to end, without Django.

A tier dir is built the way the deploy smoke leaves it: ``pipeline.log``
(update_metrics lines from the checks-test builders), ``facts.json`` and
``log_capture_end``, all 0600 under 0700 dirs. ``python3 -m
metrics_smoke.analyze`` writes ``summary.json``, ``report.json`` and
``report.md``, prints ``metrics-smoke: exit=<n> report=<path>`` last and
exits with that code: 0 healthy, 2 on a calibration fault, 3 when a
required component has no finding.
"""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
from pathlib import Path

from hpcperfstats.tests.sync_smoke_import import HARNESS_PARENT
from hpcperfstats.tests.test_metrics_smoke_checks import (
  BASE,
  HOUR,
  census,
  censuses,
  facts,
  healthy_t0,
  ln,
)

# isort: off
# metrics_smoke resolves only after sync_smoke_import put it on sys.path.
from smoke_core import analyze as core, report as R
from metrics_smoke import analyze as A, checks as K, components as C
# isort: on

DEPLOY_ID = "20261204T180700Z-0123456789ab"
PROBE = (
  "import runpy, sys\n"
  "try:\n"
  "  runpy.run_module('metrics_smoke.analyze', run_name='__main__',"
  " alter_sys=True)\n"
  "finally:\n"
  "  bad = sorted(m for m in sys.modules\n"
  "    if m.split('.')[0] in ('django', 'jsonschema', 'requests'))\n"
  "  print('HEAVY=' + ','.join(bad), file=sys.stderr)\n"
)


def tier_dir(
  root: Path, tier: str, lines: list[str], facts_doc: dict, end: float
) -> Path:
  """A 0700 tier dir with 0600 log, facts and capture end."""
  deploy = root / "deploy" / DEPLOY_ID
  d = deploy / f"metrics_{tier}"
  d.mkdir(parents=True)
  os.chmod(deploy, 0o700)
  os.chmod(d, 0o700)
  for name, text in (
    ("pipeline.log", "\n".join(lines) + "\n"),
    ("facts.json", json.dumps(facts_doc)),
    ("log_capture_end", f"{BASE + end:.0f}\n"),
  ):
    (d / name).write_text(text)
    os.chmod(d / name, 0o600)
  return d


def argv(d: Path, tier: str, *extra: str) -> list[str]:
  return [
    "--tier",
    tier,
    "--tier-dir",
    str(d),
    "--deploy-id",
    DEPLOY_ID,
    "--started-at",
    str(BASE),
    *extra,
  ]


def analyze(d: Path, tier: str = "t0", *extra: str):
  env = {
    "PATH": os.environ.get("PATH", "/usr/bin"),
    "PYTHONPATH": str(HARNESS_PARENT),
    "PYTHONDONTWRITEBYTECODE": "1",
  }
  return subprocess.run(
    [sys.executable, "-c", PROBE, *argv(d, tier, *extra)],
    capture_output=True,
    text=True,
    env=env,
    cwd=d.parent,
    timeout=120,
  )


def report_of(res: subprocess.CompletedProcess, d: Path) -> dict:
  last = res.stdout.strip().splitlines()[-1]
  assert last == f"metrics-smoke: exit={res.returncode} report={d}/report.json"
  return json.loads((d / "report.json").read_text())


def bad(doc: dict) -> dict[str, str]:
  return {
    f["id"]: f["severity"]
    for f in doc["findings"]
    if f["severity"] in ("fail", "warn", "skipped")
  }


def test_healthy_t0_exits_0_with_a_valid_report_and_no_django(tmp_path):
  d = tier_dir(tmp_path, "t0", healthy_t0(), facts(), HOUR)
  res = analyze(d)
  assert "HEAVY=\n" in res.stderr, res.stderr
  doc = report_of(res, d)
  assert R.validate_report(doc) == []
  assert bad(doc) == {}
  assert res.returncode == doc["summary"]["exit_code"] == 0
  assert doc["meta"]["metrics_lines"] > 0
  assert doc["summary"]["coverage"]["missing"] == []
  for name in ("summary.json", "report.json", "report.md"):
    assert (d / name).stat().st_mode & 0o077 == 0
  summary = json.loads((d / "summary.json").read_text())
  assert summary["telemetry"] is True and summary["mode"] == "continuous"
  assert summary["boot"]["process_id"] == "ab"


def test_report_trend_carries_census_totals_and_facts(tmp_path):
  d = tier_dir(tmp_path, "t0", healthy_t0(), facts(), HOUR)
  trend = report_of(analyze(d), d)["summary"]["trend"]
  assert {
    k: trend[k]
    for k in (
      "done_total",
      "failed_total",
      "backfill_remaining",
      "fresh_coverage_pct",
      "restarts",
      "previous_exit",
    )
  } == {
    "done_total": 5 * (len(censuses(150.0, HOUR)) - 1),
    "failed_total": 0,
    "backfill_remaining": 600,
    "fresh_coverage_pct": 98.0,
    "restarts": 0,
    "previous_exit": "clean",
  }


def test_trend_extra_without_census_or_facts_is_all_unknown():
  assert K.trend_extra(
    K.TierContext("t0", [], None, 0.0, 1.0)
  ) == dict.fromkeys(
    ("done_total", "failed_total", "backfill_remaining", "fresh_coverage_pct")
  )


def test_trend_extra_counts_a_capped_backlog_by_the_planner_estimate():
  doc = facts(null=200000)
  doc["backfill"]["null"]["capped"] = True
  ctx = K.TierContext("t0", [], doc, 0.0, 1.0)
  assert K.trend_extra(ctx)["backfill_remaining"] == 200000


def test_t1_reads_the_t0_summary_and_facts(tmp_path):
  t0 = tier_dir(tmp_path, "t0", healthy_t0(), facts(), HOUR)
  report_of(analyze(t0), t0)
  lines = censuses(HOUR + 30, 2 * HOUR, 300)
  lines.append(
    ln(HOUR + 40, "performance rank: reconcile lap 3 done rewritten_total=9")
  )
  later_facts = facts(
    now=2 * HOUR, null=400, cursor_at="2026-12-04T20:00:00+00:00"
  )
  t1 = tier_dir(tmp_path, "t1", lines, later_facts, 2 * HOUR)
  res = analyze(t1, "t1", "--prev-tier-dir", str(t0))
  doc = report_of(res, t1)
  assert R.validate_report(doc) == []
  assert bad(doc) == {}
  assert res.returncode == 0
  by_id = {f["id"]: f for f in doc["findings"]}
  assert by_id["METRICS-BACKFILL-PROGRESS"]["severity"] == "info"


def test_calibration_faults_exit_2(tmp_path):
  lines = [
    *healthy_t0(),
    ln(
      600,
      "run_with_db_retry: database unavailable, exiting: server closed the"
      " connection unexpectedly",
      "metrics-pool",
    ),
    *(
      ln(
        at,
        "plot artifact prewarm failed: prewarm worker exceeded 900s"
        " without progress jid=7 last=none elapsed_s=900; killed",
        "metrics-pool",
      )
      for at in (700, 1700)
    ),
  ]
  d = tier_dir(tmp_path, "t0", lines, facts(), HOUR)
  res = analyze(d)
  doc = report_of(res, d)
  assert R.validate_report(doc) == []
  assert res.returncode == doc["summary"]["exit_code"] == 2
  failed = {i for i, s in bad(doc).items() if s == "fail"}
  assert {"METRICS-DB-UNAVAILABLE", "METRICS-PREWARM-KILLED"} <= failed


def test_skipped_facts_section_is_not_a_pass(tmp_path):
  t0 = tier_dir(tmp_path, "t0", healthy_t0(), facts(), HOUR)
  report_of(analyze(t0), t0)
  lines = censuses(HOUR + 30, 2 * HOUR, 300)
  doc_facts = facts(
    now=2 * HOUR,
    null=400,
    cursor_at="2026-12-04T20:00:00+00:00",
    fresh_coverage={"skipped": "db down"},
  )
  t1 = tier_dir(tmp_path, "t1", lines, doc_facts, 2 * HOUR)
  res = analyze(t1, "t1", "--prev-tier-dir", str(t0))
  doc = report_of(res, t1)
  assert bad(doc)["METRICS-FRESH-COVERAGE"] == "skipped"
  assert res.returncode == 1


def test_uncovered_component_exits_3(tmp_path, capsys):
  d = tier_dir(tmp_path, "t0", healthy_t0(), facts(), HOUR)
  silent = set(C.COMPONENTS["role:readiness-producer"].check_ids)
  checks = tuple(
    dataclasses.replace(s, fn=lambda ctx: []) if s.id in silent else s
    for s in A.ANALYZER.checks
  )
  analyzer = dataclasses.replace(A.ANALYZER, checks=checks)
  assert core.main(argv(d, "t0"), analyzer) == 3
  doc = json.loads((d / "report.json").read_text())
  ids = {f["id"] for f in doc["findings"]}
  assert "METRICS-COVERAGE-ROLE-READINESS-PRODUCER" in ids
  assert capsys.readouterr().out.strip().endswith(f"report={d}/report.json")


def test_too_early_t0_is_skipped_not_a_coverage_failure(tmp_path):
  d = tier_dir(tmp_path, "t0", [census(100, 0)], facts(now=120), 120)
  res = analyze(d)
  doc = report_of(res, d)
  assert res.returncode == 1
  assert not [
    f
    for f in doc["findings"]
    if f["id"].startswith("METRICS-COVERAGE-") and f["severity"] == "fail"
  ]
