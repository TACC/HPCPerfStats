"""smoke_core report.py with the sync profile: schema, exit, Markdown, logs.

``report.json`` validates against ``tests/smoke_core/report_schema.json``
(whose finding definition is site_smoke's); the exit code always equals
``site_smoke.report.compute_exit`` with ``harness_error`` set by a harness
fail; paste blocks fit ``PASTE_WIDTH`` and use no heredoc; fail and warn
findings with a log window get a 0600 excerpt of the tier's log.
"""

from __future__ import annotations

import itertools
import json
import os
import stat

import pytest

from hpcperfstats.tests.test_sync_smoke_tiers import BASE, census, line

# isort: off
# sync_smoke resolves only after sync_smoke_import put it on sys.path.
from site_smoke.finding import SEVERITIES, Finding
from site_smoke.report import PASTE_WIDTH, compute_exit
from smoke_core import report as R
from smoke_core.checks import finding
from smoke_core.logparse import daemon_records, parse_lines
from sync_smoke.profile import PROFILE
# isort: on

_SIGS = PROFILE.line_signatures


def meta(**kw: object) -> dict:
  doc = {
    "tier": "t0",
    "deploy_id": "20261130T062431Z-90722294517c",
    "deploy_kind": "full",
    "deploy_kind_tiers": ["t0", "t1", "t2"],
    "started_at": "2026-11-30T06:24:31Z",
    "capture_end": "2026-11-30T06:40:00Z",
    "analyzed_at": "2026-11-30T06:40:05Z",
    "now_flag": False,
    "web_build": None,
    "pipeline_build": None,
    "tier_dir": "/srv/deploy_smoke/x/sync_t0",
    "prev_tier_dir": None,
    "log_lines": 3,
    "sync_lines": 3,
    "unparsed_lines": 0,
    "log_first": None,
    "log_last": None,
    "indicators": {
      "E1": False,
      "E2": False,
      "E3": False,
      "E4": False,
      "E7": False,
    },
    "group_e": False,
    "restarted": None,
    "checks_run": ["SYNC-CENSUS-ALIVE"],
  }
  doc.update(kw)
  return doc


def evidence_finding(severity: str = "fail") -> Finding:
  recs = parse_lines([census(0), census(900)], _SIGS)
  return finding(
    "SYNC-CENSUS-ALIVE",
    severity,
    "census gap 900s > 300s",
    covers=["role:reconstruct-coordinator"],
    evidence=recs,
  )


def test_report_validates_against_schema():
  findings = [
    evidence_finding(),
    finding("SYNC-T0-ABI", "info", "ok", covers=["role:main"]),
    Finding("SYNC-HARNESS-FACTS", "fail", "harness", "real-data", message="x"),
  ]
  doc = R.build_report(findings, meta(), ["role:main", "stage:seal"], PROFILE)
  assert R.validate_report(doc) == []
  assert doc["summary"]["exit_code"] == 3
  assert doc["summary"]["coverage"] == {
    "required": 2,
    "covered": 1,
    "missing": ["stage:seal"],
  }
  main = next(c for c in doc["components"] if c["name"] == "role:main")
  assert main == {
    "name": "role:main",
    "kind": "role",
    "findings": 1,
    "worst": "info",
  }


def test_schema_rejects_bad_documents():
  doc = R.build_report([evidence_finding()], meta(), [], PROFILE)
  bad = json.loads(json.dumps(doc))
  bad["findings"][0]["severity"] = "pass"
  assert R.validate_report(bad)
  bad = json.loads(json.dumps(doc))
  bad["meta"]["tier"] = "t9"
  assert R.validate_report(bad)
  assert R.validate_report({})


@pytest.mark.parametrize(
  "severities",
  [
    *itertools.combinations(SEVERITIES, 1),
    *itertools.combinations(SEVERITIES, 2),
    (),
  ],
)
@pytest.mark.parametrize("harness", [False, True])
def test_exit_mapping_equals_compute_exit(severities, harness):
  layer = "harness" if harness else "data"
  findings = [Finding("SYNC-X", s, layer, "real-data") for s in severities]
  want = compute_exit(findings, harness_error=harness and "fail" in severities)
  assert R.exit_code(findings) == want
  doc = R.build_report(findings, meta(), [], PROFILE)
  assert doc["summary"]["exit_code"] == want


def test_paste_block_fits_and_has_no_heredoc():
  doc = R.build_report([evidence_finding()], meta(), [], PROFILE)
  block = doc["findings"][0]["paste_block"]
  assert block and "<<" not in block
  assert all(len(x) <= PASTE_WIDTH for x in block.splitlines())
  assert "--since 2026-" in block and "podman logs --timestamps" in block
  info = R.build_report([evidence_finding("info")], meta(), [], PROFILE)
  assert info["findings"][0]["paste_block"] is None


def test_write_report_excerpts_and_modes(tmp_path):
  tier = tmp_path / "sync_t0"
  tier.mkdir()
  log = [
    census(0),
    line(1, "listend", "other daemon", script="listend"),
    census(900),
    census(5000),
  ]
  f = evidence_finding()
  records = daemon_records(parse_lines(log, _SIGS), PROFILE.name)
  path, code = R.write_report(tier, [f], meta(), [], PROFILE, records)
  assert code == 2 and path == tier / "report.json"
  assert f.log_excerpts == ["logs/1-pipeline.log"]
  excerpt = (tier / "logs/1-pipeline.log").read_text().splitlines()
  assert len(excerpt) == 2 and "listend" not in "".join(excerpt)
  for p in (path, tier / "report.md", tier / "logs/1-pipeline.log"):
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
  assert stat.S_IMODE(os.stat(tier).st_mode) == 0o700
  doc = json.loads(path.read_text())
  assert R.validate_report(doc) == []
  assert doc["findings"][0]["log_excerpts"] == ["logs/1-pipeline.log"]


def test_markdown_sections():
  findings = [
    evidence_finding(),
    finding("SYNC-T0-ABI", "info", "ok", covers=[]),
    finding("SYNC-T0-DEADEND", "n/a", "none", covers=[]),
    finding(
      "SYNC-INDICATORS-ABSENT",
      "info",
      "absent: E3",
      covers=[],
      note=True,
    ),
  ]
  doc = R.build_report(findings, meta(restarted="moved"), [], PROFILE)
  md = R.render_markdown(doc, PROFILE)
  assert md.startswith("# sync_timedb smoke t0 (deploy 20261130T062431Z-")
  assert "## Fail (1)" in md and "### SYNC-CENSUS-ALIVE" in md
  assert "```bash" in md and "## Pass (1)" in md and "## n/a (1)" in md
  assert "## Info (1)" in md and "- restarted: moved" in md


def test_utc_iso():
  assert R.utc_iso(BASE) == "2026-12-01T04:40:00Z"
  assert R.utc_iso(None) is None
