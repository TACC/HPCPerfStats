"""sync_smoke analyzer CLI end to end, without Django.

A tier dir is built the way ``tests/run_sync_timedb_smoke.sh`` leaves it:
``pipeline.log`` from the hpcperfstats02 calibration fixture (or the
synthetic Group E lines), ``facts.json`` from ``collect_facts.py`` run on a
temp archive tree, and ``log_capture_end``. ``python3 -m sync_smoke
analyze`` then writes ``summary.json``, ``report.json`` and ``report.md``,
prints ``sync-smoke: exit=<n> report=<path>`` last and exits with that
code.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from hpcperfstats.tests.sync_smoke_import import FIXTURES_DIR, HARNESS_PARENT
from hpcperfstats.tests.test_sync_smoke_collect_facts import (
  collect_tree,
  healthy_tree as facts_tree,
)

# isort: off
# sync_smoke resolves only after sync_smoke_import put it on sys.path.
import sync_smoke.__main__ as entry
from smoke_core import report as R
# isort: on

DEPLOY_ID = "20261130T192431Z-90722294517c"
FIXTURE_START = 1796067000  # 2026-11-30T19:30Z, just before the fixture
FIXTURE_END = 1796093000  # after the fixture's last line
PROBE = (
  "import runpy, sys\n"
  "sys.argv = ['sync_smoke', *sys.argv[1:]]\n"
  "try:\n"
  "  runpy.run_module('sync_smoke', run_name='__main__', alter_sys=True)\n"
  "finally:\n"
  "  bad = sorted(m for m in sys.modules\n"
  "    if m.split('.')[0] in ('django', 'jsonschema', 'requests'))\n"
  "  print('HEAVY=' + ','.join(bad), file=sys.stderr)\n"
)


def tier_dir(root: Path, tier: str, log: str, capture_end: int) -> Path:
  """A 0700 tier dir with the fixture log, collector facts, capture end."""
  deploy = root / "deploy" / DEPLOY_ID
  d = deploy / f"sync_{tier}"
  d.mkdir(parents=True)
  os.chmod(deploy, 0o700)
  os.chmod(d, 0o700)
  (d / "pipeline.log").write_bytes((FIXTURES_DIR / log).read_bytes())
  facts_root = root / f"facts_{tier}"
  facts_root.mkdir()
  facts_tree(facts_root)
  (d / "facts.json").write_text(json.dumps(collect_tree(facts_root)))
  (d / "log_capture_end").write_text(f"{capture_end}\n")
  return d


def analyze(
  d: Path, *extra: str, tier: str = "t0"
) -> subprocess.CompletedProcess:
  argv = [
    sys.executable,
    "-c",
    PROBE,
    "analyze",
    "--tier",
    tier,
    "--tier-dir",
    str(d),
    "--deploy-id",
    DEPLOY_ID,
    "--started-at",
    str(FIXTURE_START),
    *extra,
  ]
  env = {
    "PATH": os.environ.get("PATH", "/usr/bin"),
    "PYTHONPATH": str(HARNESS_PARENT),
    "PYTHONDONTWRITEBYTECODE": "1",
  }
  return subprocess.run(
    argv, capture_output=True, text=True, env=env, cwd=d.parent, timeout=120
  )


def report_of(res: subprocess.CompletedProcess, d: Path) -> dict:
  last = res.stdout.strip().splitlines()[-1]
  assert last == f"sync-smoke: exit={res.returncode} report={d}/report.json"
  return json.loads((d / "report.json").read_text())


def test_calibration_fixture_end_to_end_without_django(tmp_path):
  d = tier_dir(tmp_path, "t0", "hpcperfstats02_window.log", FIXTURE_END)
  res = analyze(d, "--web-build", "8a0d2e83")
  assert "HEAVY=\n" in res.stderr, res.stderr
  doc = report_of(res, d)
  assert res.returncode == doc["summary"]["exit_code"]
  assert R.validate_report(doc) == []
  assert doc["meta"]["sync_lines"] > 0 and doc["meta"]["group_e"] is False
  ids = {f["id"] for f in doc["findings"]}
  assert "SYNC-INDICATORS-ABSENT" in ids and "SYNC-T0-ROLES" in ids
  for name in ("summary.json", "report.json", "report.md"):
    assert (d / name).stat().st_mode & 0o077 == 0
  summary = json.loads((d / "summary.json").read_text())
  assert summary["last_census"]["tokens"]["total_completed"] == "15215"
  assert summary["deploy_id"] == DEPLOY_ID


def test_calibration_fixture_coverage_has_no_gap(tmp_path):
  for tier in ("t0", "t1", "t2"):
    d = tier_dir(tmp_path, tier, "hpcperfstats02_window.log", FIXTURE_END)
    doc = report_of(analyze(d, tier=tier), d)
    gaps = [
      f["id"] for f in doc["findings"] if f["id"].startswith("SYNC-COVERAGE-")
    ]
    assert gaps == [], tier
    assert doc["summary"]["coverage"]["missing"] == []
    assert doc["summary"]["coverage"]["required"] > 40


def test_synthetic_indicators_take_the_e_paths(tmp_path):
  d = tier_dir(tmp_path, "t0", "synthetic_indicators.log", 1796140000)
  res = analyze(d, "--web-build", "v572-240", "--now")
  doc = report_of(res, d)
  by_id = {f["id"]: f for f in doc["findings"]}
  assert by_id["SYNC-T0-BOOT-READY"]["severity"] == "info"
  assert by_id["SYNC-T0-PREVIOUS-EXIT"]["severity"] == "info"
  assert by_id["SYNC-DEPLOY-SKEW"]["severity"] == "info"
  assert by_id["SYNC-CODON"]["tags"][-1] == "known-issue"
  assert doc["meta"]["indicators"] == dict.fromkeys(
    ("E1", "E2", "E3", "E4", "E7"), True
  )
  assert doc["meta"]["now_flag"] is True
  fails = [
    f for f in doc["findings"] if f["severity"] == "fail" and f["log_window"]
  ]
  assert fails and all(f["log_excerpts"] for f in fails)
  md = (d / "report.md").read_text()
  assert "```bash" in md


def test_report_trend_carries_the_census_totals_and_restarts(tmp_path):
  d = tier_dir(tmp_path, "t0", "synthetic_indicators.log", 1796140000)
  trend = report_of(analyze(d, "--now"), d)["summary"]["trend"]
  assert {k: v for k, v in trend.items() if k.startswith("total_")} == {
    "total_ingested": 13148,
    "total_completed": 13148,
    "total_day_complete": 0,
    "total_tar_delete": 0,
    "total_dead_letter": 0,
    "total_gate_skip": 4,
    "total_ingest_handoff": 2,
  }
  assert (trend["restarts"], trend["previous_exit"]) == (0, "clean")


def test_summary_rates_carry_census_counter_rates(tmp_path):
  d = tier_dir(tmp_path, "t0", "synthetic_indicators.log", 1796140000)
  analyze(d, "--now")
  rates = json.loads((d / "summary.json").read_text())["rates"]
  assert rates["totals"]["total_completed"] == 13148
  window = rates["counter_window_s"]
  assert window > 0
  assert rates["per_h"]["total_completed"] == round(13148 * 3600 / window, 3)
  assert rates["gauges"] == {"ingest_queued": 0}


def test_summary_rates_count_the_ingest_file_lines(tmp_path):
  d = tier_dir(tmp_path, "t0", "hpcperfstats02_window.log", FIXTURE_END)
  analyze(d)
  counts = json.loads((d / "summary.json").read_text())["rates"]["counts"]
  assert (counts["ingest_files"], counts["db_skip_no"]) == (19, 19)
  assert (counts["ingest_files_wrote"], counts["stats_rows"]) == (19, 109825)


def test_t1_rebaselines_after_restart(tmp_path):
  t0 = tier_dir(tmp_path, "t0", "synthetic_indicators.log", 1796140000)
  analyze(t0, "--now")
  deploy = t0.parent
  t1 = deploy / "sync_t1"
  t1.mkdir(mode=0o700)
  for name in ("pipeline.log", "facts.json"):
    (t1 / name).write_bytes((t0 / name).read_bytes())
  (t1 / "log_capture_end").write_text("1796150000\n")
  res = analyze(
    t1,
    "--prev-tier-dir",
    str(t0),
    "--started-at",
    str(FIXTURE_START + 3600),
    tier="t1",
  )
  doc = report_of(res, t1)
  restart = next(
    f for f in doc["findings"] if f["id"] == "SYNC-RESTARTED-BETWEEN-TIERS"
  )
  assert restart["severity"] == "warn" and "StartedAt" in restart["message"]
  assert json.loads((t1 / "summary.json").read_text())["rebaselined"] is True
  assert doc["meta"]["restarted"]


def _restore_needed(d: Path, days: list[str]) -> None:
  facts = json.loads((d / "facts.json").read_text())
  facts["integrity"] = {**facts.get("integrity", {})}
  facts["integrity"].pop("skipped", None)
  facts["integrity"]["operator_restore_needed"] = days
  (d / "facts.json").write_text(json.dumps(facts))


def _ack_file(root: Path, items: list[dict]) -> Path:
  path = root / "acknowledged.json"
  path.write_text(json.dumps({"schema_version": 1, "items": items}))
  return path


ACK = {
  "host": "hpcperfstats01",
  "finding_id": "SYNC-INTEGRITY",
  "item": "2026-07-06",
  "reason": "no copy left",
  "expires": "2099-01-01",
}


def test_acknowledged_day_is_info_only_on_its_host(tmp_path):
  d = tier_dir(tmp_path, "t1", "hpcperfstats02_window.log", FIXTURE_END)
  _restore_needed(d, ["2026-07-06"])
  acks = _ack_file(tmp_path, [ACK])
  doc = report_of(
    analyze(
      d, "--host", "hpcperfstats01", "--acknowledged", str(acks), tier="t1"
    ),
    d,
  )
  rows = [f for f in doc["findings"] if f["id"] == "SYNC-INTEGRITY"]
  assert [f["severity"] for f in rows] == ["info"]
  assert "acknowledged" in rows[0]["tags"]
  doc = report_of(
    analyze(
      d, "--host", "hpcperfstats03", "--acknowledged", str(acks), tier="t1"
    ),
    d,
  )
  rows = [f for f in doc["findings"] if f["id"] == "SYNC-INTEGRITY"]
  assert "fail" in [f["severity"] for f in rows]


def test_malformed_acknowledged_file_is_a_harness_fail(tmp_path):
  d = tier_dir(tmp_path, "t1", "hpcperfstats02_window.log", FIXTURE_END)
  acks = _ack_file(tmp_path, [{**ACK, "expires": "soon"}])
  res = analyze(d, "--acknowledged", str(acks), tier="t1")
  doc = report_of(res, d)
  assert res.returncode == 3
  assert "SYNC-HARNESS-ACKNOWLEDGED" in {f["id"] for f in doc["findings"]}


def test_missing_facts_is_exit_3(tmp_path):
  d = tier_dir(tmp_path, "t0", "hpcperfstats02_window.log", FIXTURE_END)
  (d / "facts.json").unlink()
  res = analyze(d)
  doc = report_of(res, d)
  assert res.returncode == 3 == doc["summary"]["exit_code"]
  assert "SYNC-HARNESS-FACTS" in {f["id"] for f in doc["findings"]}


def test_missing_tier_dir_still_prints_the_contract_line(tmp_path):
  res = analyze(tmp_path / "nope")
  assert res.returncode == 3
  assert res.stdout.strip().splitlines()[-1].startswith("sync-smoke: exit=3 ")


def test_main_dispatches_suite_and_analyze(monkeypatch):
  import sync_smoke.analyze as analyze_mod
  import sync_smoke.suite as suite_mod

  seen: list = []
  monkeypatch.setattr(
    suite_mod, "main", lambda argv: seen.append(("s", argv)) or 4
  )
  monkeypatch.setattr(
    analyze_mod, "main", lambda argv: seen.append(("a", argv)) or 5
  )
  assert entry.main(["suite", "status", "--x"]) == 4
  assert entry.main(["analyze", "--tier", "t0"]) == 5
  assert seen == [("s", ["status", "--x"]), ("a", ["--tier", "t0"])]
  assert entry.main([]) == 2
  assert entry.main(["bogus"]) == 2
