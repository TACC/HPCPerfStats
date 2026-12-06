"""smoke_core analyze driver on a tiny fake daemon (no sync_timedb code).

The driver parses the tier log with the profile's table, keeps the
profile daemon's lines, runs the tier's checks, applies the coverage gate
(silent, too-early, not-scheduled), writes ``summary.json``,
``report.json`` and ``report.md``, and prints
``<stdout_tag>: exit=<n> report=<path>`` as its last stdout line.
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from hpcperfstats.tests.test_smoke_core_logparse import FAKE, LOG

# isort: off
# smoke_core resolves only after sync_smoke_import put tests/ on sys.path.
from site_smoke.finding import Finding
from smoke_core import analyze as core
from smoke_core import report as R
from smoke_core.checks import CheckSpec, TierContext, finding
from smoke_core.signature import TIERS
# isort: on

DEPLOY_ID = "20261201T075900Z-0123456789ab"
STARTED = datetime(2026, 12, 1, 7, 59, tzinfo=UTC).timestamp()
CAPTURE_END = datetime(2026, 12, 1, 8, 15, tzinfo=UTC).timestamp()


def check_alive(ctx: TierContext) -> list[Finding]:
  if ctx.census:
    return [finding("FAKE-ALIVE", "info", f"{len(ctx.census)} heartbeats")]
  return [finding("FAKE-ALIVE", "fail", "no heartbeat")]


def check_late(ctx: TierContext) -> list[Finding]:
  if ctx.tier == "t0":
    return []
  return [finding("FAKE-LATE", "info", "late role seen")]


def check_t2(ctx: TierContext) -> list[Finding]:
  return [finding("FAKE-T2", "info", "t2 only")]


def too_early(ctx: TierContext) -> dict[str, str]:
  return {"role:late": "first shown after T0"} if ctx.tier == "t0" else {}


ANALYZER = core.DaemonAnalyzer(
  profile=FAKE,
  prog="python3 -m fake_smoke analyze",
  checks=(
    CheckSpec("FAKE-ALIVE", TIERS, check_alive),
    CheckSpec("FAKE-LATE", TIERS, check_late),
    CheckSpec("FAKE-T2", ("t2",), check_t2),
  ),
  context_class=TierContext,
  restart_slack_s=2.0,
  summary_extra=lambda ctx: {"heartbeats": len(ctx.census)},
  too_early=too_early,
)


def tier_dir(root: Path, tier: str) -> Path:
  deploy = root / DEPLOY_ID
  d = deploy / f"fake_{tier}"
  d.mkdir(parents=True)
  os.chmod(deploy, 0o700)
  os.chmod(d, 0o700)
  (d / "pipeline.log").write_text("".join(LOG))
  (d / "facts.json").write_text('{"schema_version": 1}')
  (d / "log_capture_end").write_text(f"{int(CAPTURE_END)}\n")
  return d


def run(
  tmp_path: Path,
  capsys,
  tier: str = "t0",
  *extra: str,
  analyzer: core.DaemonAnalyzer = ANALYZER,
) -> tuple[int, dict, str]:
  d = tier_dir(tmp_path, tier)
  acks = tmp_path / "acknowledged.json"
  acks.write_text('{"schema_version": 1, "items": []}')
  argv = [
    "--tier",
    tier,
    "--tier-dir",
    str(d),
    "--deploy-id",
    DEPLOY_ID,
    "--started-at",
    str(STARTED),
    "--acknowledged",
    str(acks),
    *extra,
  ]
  code = core.main(argv, analyzer)
  last = capsys.readouterr().out.strip().splitlines()[-1]
  doc = json.loads((d / R.REPORT_JSON).read_text())
  return code, doc, last


def ids(doc: dict) -> dict[str, str]:
  return {f["id"]: f["severity"] for f in doc["findings"]}


def test_t0_contract_line_report_and_summary(tmp_path, capsys):
  code, doc, last = run(tmp_path, capsys)
  d = tmp_path / DEPLOY_ID / "fake_t0"
  assert last == f"fake-smoke: exit={code} report={d}/report.json"
  assert R.validate_report(doc) == []
  assert doc["meta"]["fake_lines"] == 4 and doc["meta"]["log_lines"] == 6
  assert doc["meta"]["unparsed_lines"] == 1
  assert ids(doc)["FAKE-ALIVE"] == "info"
  summary = json.loads((d / "summary.json").read_text())
  assert summary["heartbeats"] == 1
  assert summary["boot"] == {"version": "1"}


def test_too_early_component_is_skipped_not_a_harness_fail(tmp_path, capsys):
  code, doc, _ = run(tmp_path, capsys)
  (gap,) = [f for f in doc["findings"] if f["id"].startswith("FAKE-COVERAGE")]
  assert gap["id"] == "FAKE-COVERAGE-ROLE-LATE"
  assert gap["severity"] == "skipped" and "too-early" in gap["tags"]
  assert code == 1


def test_silent_component_without_too_early_is_exit_3(tmp_path, capsys):
  bare = replace(ANALYZER, too_early=lambda ctx: {})
  code, doc, last = run(tmp_path, capsys, analyzer=bare)
  assert ids(doc)["FAKE-COVERAGE-ROLE-LATE"] == "fail"
  assert code == 3 and last.startswith("fake-smoke: exit=3 ")


def test_pool_deploy_reports_unscheduled_checks_at_its_last_tier(
  tmp_path, capsys
):
  code, doc, _ = run(tmp_path, capsys, "t1", "--deploy-kind", "pool")
  (note,) = [
    f for f in doc["findings"] if f["id"] == "FAKE-COVERAGE-NOT-SCHEDULED"
  ]
  assert note["severity"] == "info" and "not-scheduled" in note["tags"]
  assert note["actual"] == {
    "checks": ["FAKE-T2"],
    "components": ["role:t2only"],
  }
  assert ids(doc)["FAKE-HARNESS-PREV"] == "warn" and code == 1


def test_full_deploy_and_early_pool_tier_report_no_unscheduled_note(
  tmp_path, capsys
):
  _, doc, _ = run(tmp_path / "full", capsys, "t1")
  assert "FAKE-COVERAGE-NOT-SCHEDULED" not in ids(doc)
  _, doc, _ = run(tmp_path / "pool", capsys, "t0", "--deploy-kind", "pool")
  assert "FAKE-COVERAGE-NOT-SCHEDULED" not in ids(doc)


def test_tier_outside_the_deploy_kind_is_noted(tmp_path, capsys):
  _, doc, _ = run(tmp_path, capsys, "t2", "--deploy-kind", "interpreter")
  assert ids(doc)["FAKE-DEPLOY-KIND-TIER"] == "n/a"


def test_raising_check_and_missing_tier_dir_are_harness_exit_3(
  tmp_path, capsys
):
  boom = CheckSpec("FAKE-ALIVE", TIERS, lambda ctx: 1 / 0)
  broken = replace(ANALYZER, checks=(boom,))
  code, doc, _ = run(tmp_path, capsys, analyzer=broken)
  assert ids(doc)["FAKE-HARNESS-CHECK-ALIVE"] == "fail" and code == 3
  missing = tmp_path / "nope" / "fake_t0"
  argv = ["--tier", "t0", "--tier-dir", str(missing)]
  argv += ["--deploy-id", DEPLOY_ID, "--started-at", "1"]
  assert core.main(argv, ANALYZER) == 3
  out = capsys.readouterr().out.strip().splitlines()[-1]
  assert out == f"fake-smoke: exit=3 report={missing}/report.json"
