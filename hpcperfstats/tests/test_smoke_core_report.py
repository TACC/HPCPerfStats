"""smoke_core report writer on a non-sync profile: title, paste block, schema.

The title, the paste block's log prefix, the component table and the
``<part>_lines`` meta key all come from the ``DaemonProfile``; a sync-only
meta key is optional, and the sync title or prefix never leaks in.
"""

from __future__ import annotations

import json
from dataclasses import replace

from hpcperfstats.tests.test_smoke_core_logparse import FAKE, LOG

# isort: off
# smoke_core resolves only after sync_smoke_import put tests/ on sys.path.
from site_smoke.report import PASTE_WIDTH
from smoke_core import report as R
from smoke_core.checks import CheckSpec, TierContext, finding, run_checks
from smoke_core.logparse import daemon_records, parse_lines
# isort: on


def meta(**kw: object) -> dict:
  doc = {
    "tier": "t1",
    "deploy_id": "20261201T080000Z-0123456789ab",
    "deploy_kind": "full",
    "deploy_kind_tiers": ["t0", "t1", "t2"],
    "started_at": "2026-12-01T08:00:00Z",
    "capture_end": "2026-12-01T09:00:00Z",
    "analyzed_at": "2026-12-01T09:00:05Z",
    "now_flag": False,
    "web_build": None,
    "pipeline_build": None,
    "tier_dir": "/srv/deploy_smoke/x/fake_t1",
    "prev_tier_dir": None,
    "log_lines": 6,
    "fake_lines": 4,
    "unparsed_lines": 1,
    "log_first": None,
    "log_last": None,
    "restarted": None,
    "checks_run": ["FAKE-ALIVE"],
  }
  doc.update(kw)
  return doc


def _records():
  return daemon_records(parse_lines(LOG, FAKE.line_signatures), FAKE.name)


def _fail():
  bad = [r for r in _records() if r.kind == "forbidden"]
  return finding(
    "FAKE-QUEUE-FULL", "fail", "queue full seen", evidence=bad, covers=[]
  )


def test_markdown_title_comes_from_the_profile():
  doc = R.build_report([_fail()], meta(), [], FAKE)
  md = R.render_markdown(doc, FAKE)
  assert md.startswith(
    "# fakedaemon smoke t1 (deploy 20261201T080000Z-0123456789ab)"
  )
  assert "sync_timedb" not in md and "Group E" not in md


def test_paste_block_greps_the_profile_daemon_within_paste_width():
  doc = R.build_report([_fail()], meta(), [], FAKE)
  block = doc["findings"][0]["paste_block"]
  assert "grep -F '[fakedaemon'" in block.replace("\\\n  ", "")
  assert "sync_timedb" not in block
  assert all(len(x) <= PASTE_WIDTH for x in block.splitlines())
  assert "```bash" in R.render_markdown(doc, FAKE)


def test_no_paste_block_for_a_pass():
  ok = finding("FAKE-ALIVE", "info", "ok", evidence=_records()[:1])
  doc = R.build_report([ok], meta(), [], FAKE)
  assert doc["findings"][0]["paste_block"] is None


def test_components_table_uses_the_profile_registry():
  ok = finding("FAKE-ALIVE", "info", "ok", covers=["role:main"])
  doc = R.build_report([ok], meta(), ["role:main", "role:late"], FAKE)
  assert [c["name"] for c in doc["components"]] == [
    "role:main",
    "role:late",
    "role:t2only",
  ]
  assert doc["components"][0]["worst"] == "info"
  assert doc["summary"]["coverage"] == {
    "required": 2,
    "covered": 1,
    "missing": ["role:late"],
  }


def test_written_report_validates_against_the_core_schema(tmp_path):
  tier = tmp_path / "fake_t1"
  path, code = R.write_report(tier, [_fail()], meta(), [], FAKE, _records())
  assert code == 2
  doc = json.loads(path.read_text())
  assert R.validate_report(doc) == []
  excerpt = (tier / doc["findings"][0]["log_excerpts"][0]).read_text()
  assert "queue full depth=12" in excerpt and "listend" not in excerpt


def test_write_excerpts_keeps_evidence_lines_not_window_noise(tmp_path):
  """Regression: excerpts dumped the window's first records, not evidence.

  ``SYNC-COMPONENT-ERROR-SUBSYSTEM-SPACE-ADMISSION`` counted WARNING lines
  but its excerpt printed the routine lines that opened the window. A
  finding without evidence lines still gets the window dump.
  """
  noise = [
    f"2026-12-01T08:00:{s:02d}Z [fakedaemon:main] heartbeat done={s}\n"
    for s in range(30)
  ]
  hits = [
    "2026-12-01T08:00:20Z [fakedaemon:main] ERROR: queue full depth=3\n",
    "2026-12-01T08:00:25Z [fakedaemon:main] ERROR: queue full depth=4\n",
  ]
  records = daemon_records(
    parse_lines(sorted(noise + hits), FAKE.line_signatures), FAKE.name
  )
  bad = [r for r in records if r.kind == "forbidden"]
  with_ev = finding("FAKE-QUEUE-FULL", "fail", "x2", evidence=bad, covers=[])
  bare = replace(with_ev, id="FAKE-BARE", body_excerpt=None)
  (tmp_path / "logs").mkdir()
  R.write_excerpts(tmp_path, [with_ev, bare], records)
  ev_lines = (tmp_path / with_ev.log_excerpts[0]).read_text().splitlines()
  assert ev_lines == [h.rstrip("\n") for h in hits]
  window = (tmp_path / bare.log_excerpts[0]).read_text()
  assert "heartbeat done=0" in window and "depth=3" in window


def test_schema_rejects_an_unknown_meta_key():
  doc = R.build_report([], meta(bogus=1), [], FAKE)
  assert R.validate_report(doc)


def _rows(doc: dict) -> dict[str, dict]:
  return {f["id"]: f for f in doc["findings"]}


def test_every_row_leads_with_a_doc_tag_by_lookup_order():
  found = [
    finding("FAKE-HEARTBEAT-STALL", "warn", "w", covers=[]),
    finding("FAKE-T0-READY", "info", "ok", covers=[]),
    finding("FAKE-OTHER", "info", "ok", covers=[]),
    finding("FAKE-CHECKED-SUB", "fail", "f", covers=[]),
    finding("FAKE-OWN", "info", "ok", covers=[], tags=["doc:own.md#x"]),
  ]
  doc = R.build_report(
    found, meta(), [], FAKE, check_anchors={"FAKE-CHECKED": "c.md#sub"}
  )
  tags = {k: v["tags"] for k, v in _rows(doc).items()}
  assert tags["FAKE-HEARTBEAT-STALL"][0] == (
    "doc:docs/reference/fake.md#heartbeat"
  )
  assert tags["FAKE-T0-READY"][0] == "doc:docs/reference/fake.md#ready"
  assert tags["FAKE-OTHER"][0] == "doc:docs/reference/fake.md"
  assert tags["FAKE-CHECKED-SUB"][0] == "doc:c.md#sub"
  assert [t for t in tags["FAKE-OWN"] if t.startswith("doc:")] == [
    "doc:own.md#x"
  ]
  assert R.validate_report(doc) == []
  assert "- doc: `c.md#sub`" in R.render_markdown(doc, FAKE)


def test_trend_compares_failing_ids_with_the_previous_report():
  prev = R.build_report(
    [
      finding("FAKE-GONE", "fail", "x", covers=[]),
      finding("FAKE-STAYS", "warn", "x", covers=[]),
    ],
    meta(tier="t0"),
    [],
    FAKE,
  )
  now = [
    finding("FAKE-STAYS", "fail", "x", covers=[]),
    finding("FAKE-NEW", "warn", "x", covers=[]),
    finding("FAKE-ALIVE", "info", "ok", covers=[]),
  ]
  trend = R.build_trend(now, prev, {"done_total": 7, "previous_exit": None})
  assert trend == {
    "fail": 1,
    "warn": 1,
    "failing_new": "FAKE-NEW",
    "failing_resolved": "FAKE-GONE",
    "failing_persisting": "FAKE-STAYS",
    "previous_tier": "t0",
    "done_total": 7,
  }
  doc = R.build_report(now, meta(), [], FAKE, trend=trend)
  assert doc["summary"]["trend"] == trend
  assert R.validate_report(doc) == []
  assert "## Trend" in R.render_markdown(doc, FAKE)


def test_trend_without_previous_report_counts_every_failing_id_as_new():
  trend = R.build_trend([finding("FAKE-X", "warn", "x", covers=[])], None)
  assert trend["failing_new"] == "FAKE-X"
  assert trend["previous_tier"] == "none"
  assert R.load_report(None) is None


def test_schema_keeps_trend_optional_and_flat():
  assert "trend" not in R.build_report([], meta(), [], FAKE)["summary"]
  nested = R.build_report([], meta(), [], FAKE, trend={"a": {"b": 1}})
  assert R.validate_report(nested)
  bad_key = R.build_report([], meta(), [], FAKE, trend={"Bad-Key": 1})
  assert R.validate_report(bad_key)


def test_load_report_survives_a_corrupt_previous_report(tmp_path):
  (tmp_path / R.REPORT_JSON).write_text("{not json")
  assert R.load_report(tmp_path) is None


def test_driver_writes_anchors_and_trend_against_the_previous_tier(
  tmp_path, capsys
):
  from hpcperfstats.tests.test_smoke_core_analyze import ANALYZER, run

  checks = tuple(
    replace(c, doc_anchor="docs/reference/fake.md#alive")
    if c.id == "FAKE-ALIVE"
    else c
    for c in ANALYZER.checks
  )
  analyzer = replace(ANALYZER, checks=checks, trend_tokens=("done",))
  run(tmp_path, capsys, "t0", analyzer=analyzer)
  prev = next(tmp_path.glob("*/fake_t0"))
  _code, doc, _last = run(
    tmp_path, capsys, "t1", "--prev-tier-dir", str(prev), analyzer=analyzer
  )
  assert R.validate_report(doc) == []
  assert _rows(doc)["FAKE-ALIVE"]["tags"][0] == (
    "doc:docs/reference/fake.md#alive"
  )
  trend = doc["summary"]["trend"]
  assert trend["previous_tier"] == "t0"
  assert trend["done"] == 4.0
  assert trend["restarts"] == 0
  assert all(r["tags"][0].startswith("doc:") for r in doc["findings"])


def test_driver_adds_the_trend_extra_values(tmp_path, capsys):
  from hpcperfstats.tests.test_smoke_core_analyze import ANALYZER, run

  analyzer = replace(
    ANALYZER, trend_extra=lambda ctx: {"backlog": 12, "unknown_pct": None}
  )
  _code, doc, _last = run(tmp_path, capsys, "t0", analyzer=analyzer)
  trend = doc["summary"]["trend"]
  assert trend["backlog"] == 12 and "unknown_pct" not in trend
  assert R.validate_report(doc) == []


def test_margin_records_the_worst_value_per_threshold():
  c = TierContext("t1", [], None, 0.0, 1.0)
  for v in (40.0, 90.5, None, 12.0):
    c.margin("FAKE-GAP", "GAP_FAIL_S", v, 100.0)
  for v in (97.0, 91.0, 99.0):
    c.margin("FAKE-COVER", "COVER_WARN_PCT", v, 95.0, below=True)
  c.margin("FAKE-NONE", "NONE_S", None, 5.0)
  got = {k: (f.actual, f.expected) for k, f in c.margins.items()}
  assert got == {
    "FAKE-GAP-MARGIN-GAP-FAIL-S": (90.5, 100.0),
    "FAKE-COVER-MARGIN-COVER-WARN-PCT": (91.0, 95.0),
  }
  f = c.margins["FAKE-GAP-MARGIN-GAP-FAIL-S"]
  assert (f.severity, f.tags, f.covers) == (
    "info",
    [R.THRESHOLD_MARGIN_TAG],
    [],
  )


def test_run_checks_emits_margins_after_each_check_and_resets():
  def gap(ctx):
    ctx.margin("FAKE-GAP", "GAP_FAIL_S", 80.0, 100.0)
    return [finding("FAKE-GAP", "info", "max gap 80s", covers=[])]

  def boom(ctx):
    ctx.margin("FAKE-BOOM", "BOOM_S", 3.0, 5.0)
    raise RuntimeError("x")

  def ok(ctx):
    return [finding("FAKE-OK", "info", "ok", covers=[])]

  c = TierContext("t1", [], None, 0.0, 1.0)
  specs = [
    CheckSpec("FAKE-GAP", ("t1",), gap),
    CheckSpec("FAKE-BOOM", ("t1",), boom),
    CheckSpec("FAKE-OK", ("t1",), ok),
  ]
  out = run_checks(c, specs, FAKE)
  assert [(f.id, f.severity) for f in out] == [
    ("FAKE-GAP", "info"),
    ("FAKE-GAP-MARGIN-GAP-FAIL-S", "info"),
    ("FAKE-HARNESS-CHECK-BOOM", "fail"),
    ("FAKE-BOOM-MARGIN-BOOM-S", "info"),
    ("FAKE-OK", "info"),
  ]
  assert c.margins == {}
  assert R.validate_report(R.build_report(out, meta(), [], FAKE)) == []
