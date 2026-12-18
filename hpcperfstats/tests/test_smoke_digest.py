"""smoke_core.digest: the deploy smoke digest renderer on synthetic deploys.

A deploy dir here holds ``suite.json`` (schema 2 ``parts`` or schema 1
``site`` / ``sync`` keys) and ``<part>_t<N>/report.json`` reports built by
the shared report writer for site, sync, listend, metrics and an unknown
later part. The renderer must discover every part, group findings by part
and id across tiers, print doc anchors, coverage and trends, treat a
missing or corrupt report as a harness problem (exit 3), mark a lost
running tier ``running-stale``, keep its output printable and bounded,
and write the complete ``digest.md``.

Attributes:
  DEPLOY_ID (str): Synthetic deploy id.
  IMAGE (str): Synthetic pipeline image id.
  NOW (float): Render time (2026-12-02T09:00:00Z).
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from hpcperfstats.tests.test_smoke_core_logparse import FAKE
from hpcperfstats.tests.test_smoke_core_report import meta

# isort: off
# smoke_core resolves only after sync_smoke_import put tests/ on sys.path.
from smoke_core import digest as D
from smoke_core import report as R
from smoke_core.checks import finding
# isort: on

DEPLOY_ID = "20261201T080000Z-0123456789ab"
IMAGE = "0123456789ab" + "c" * 52
NOW = 1796202000.0


def tier(status: str, due: str | None, parts: dict, code: int | None) -> dict:
  return {
    "status": status,
    "due_at": due,
    "started_at": None,
    "finished_at": None,
    "unit": f"hpcperfstats-deploy-smoke-{DEPLOY_ID}-t1",
    "parts": parts,
    "exit": code,
  }


def part(code: int | None, rel: str | None) -> dict:
  return {
    "exit": code,
    "report_dir": rel,
    "skipped_reason": None,
    "source_dir": None,
  }


def suite(**tiers: dict) -> dict:
  doc = {
    "schema_version": 2,
    "deploy_id": DEPLOY_ID,
    "pipeline_image": IMAGE,
    "started_at": "2026-12-01T08:00:00Z",
    "deploy_kind": "full",
    "created_at": "2026-12-01T08:00:01Z",
    "checkout_commit": "abc1234",
    "exit": 0,
    "notes": [],
  }
  doc.update(tiers)
  return doc


def write_report(deploy: Path, rel: str, findings: list, trend=None) -> None:
  d = deploy / rel
  (d / "logs").mkdir(parents=True, exist_ok=True)
  doc = R.build_report(findings, meta(), ["role:main"], FAKE, trend=trend)
  (d / R.REPORT_JSON).write_text(json.dumps(doc))


def make_deploy(root: Path, *, extra_lines: int = 0) -> Path:
  """Build a done T0 + T1 deploy: site, sync, listend, metrics, zeta, tools.

  ``tools`` is listed last in ``suite.json``; the digest still puts it
  right after ``site`` (``PART_ORDER``).

  Args:
    root (Path): Suite root (``test_runs/deploy_smoke``).
    extra_lines (int): Fail findings added to sync t1 to grow the digest.

  Returns:
    Path: The deploy dir.
  """
  deploy = root / DEPLOY_ID
  deploy.mkdir(parents=True)
  names = ("site", "sync", "listend", "metrics", "zeta", "tools")
  t0 = {p: part(0, f"{p}_t0") for p in names}
  t1 = {p: part(0, f"{p}_t1") for p in names}
  t0["sync"]["exit"] = t1["sync"]["exit"] = 2
  t1["listend"]["exit"] = 1
  (deploy / "suite.json").write_text(
    json.dumps(
      suite(
        t0=tier("done", "2026-12-01T08:15:00Z", t0, 2),
        t1=tier("done", "2026-12-01T12:00:00Z", t1, 2),
        t2=tier("scheduled", "2026-12-02T08:00:00Z", {}, None),
        exit=2,
      )
    )
  )
  ok = finding("FAKE-ALIVE", "info", "ok", covers=["role:main"])
  for p in names:
    for t in ("t0", "t1"):
      write_report(deploy, f"{p}_{t}", [ok], trend={"done_total": 1})
  stall_t0 = finding("FAKE-STALL", "fail", "stuck at t0", covers=[])
  stall_t1 = finding("FAKE-STALL", "fail", "stuck at t1", covers=["role:main"])
  stall_t1.expected, stall_t1.actual = "progress", "none for 3600 s"
  stall_t1.log_excerpts = ["logs/1-pipeline.log"]
  more = [
    finding(f"FAKE-BULK-{n}", "fail", "bulk " + "x" * 400, covers=[])
    for n in range(extra_lines)
  ]
  write_report(deploy, "sync_t0", [ok, stall_t0], trend={"done_total": 1})
  write_report(
    deploy, "sync_t1", [ok, stall_t1, *more], trend={"done_total": 3}
  )
  (deploy / "sync_t1" / "logs" / "1-pipeline.log").write_text(
    "2026-12-01T12:00:00Z [fakedaemon:main] \x1b[31mstuck\x1b[0m\n"
  )
  near = finding("FAKE-MARGIN-NEAR", "info", "near", covers=[])
  near.tags, near.actual, near.expected = ["threshold-margin"], 95, 100
  far = finding("FAKE-MARGIN-FAR", "info", "far", covers=[])
  far.tags, far.actual, far.expected = ["threshold-margin"], 10, 100
  warn = finding("FAKE-WARN", "warn", "slow", covers=[])
  write_report(deploy, "listend_t1", [ok, near, far, warn])
  return deploy


def test_every_part_is_discovered_and_findings_grouped_across_tiers(
  tmp_path,
):
  deploy = make_deploy(tmp_path)
  text, code = D.render_deploy(deploy, NOW, None)
  assert code == 2
  assert (
    "| tier | status | due | site | tools | sync | listend | metrics | zeta |"
    in text
  )
  assert "### fail sync FAKE-STALL [t0 fail, t1 fail]" in text
  assert text.index("FAKE-STALL") < text.index("FAKE-WARN")
  assert "stuck at t1" in text and "stuck at t0" not in text
  assert "- expected: progress | actual: none for 3600 s" in text
  assert "- doc: docs/reference/fake.md" in text
  excerpt = f"test_runs/deploy_smoke/{DEPLOY_ID}/sync_t1/logs/1-pipeline.log"
  assert f"- excerpt: {excerpt}" in text and "  | " in text
  assert "Info findings (counts only): site 2" in text
  assert "- done_total: t0 1 -> t1 3" in text
  for p in ("site", "tools", "sync", "listend", "metrics", "zeta"):
    assert f"- {p} t1: 1/1 components" in text


def test_threshold_margin_findings_listed_only_near_the_limit(tmp_path):
  text, _ = D.render_deploy(make_deploy(tmp_path), NOW, None)
  assert "### near-threshold listend FAKE-MARGIN-NEAR" in text
  assert "FAKE-MARGIN-FAR" not in text


def test_corrupt_and_missing_reports_are_harness_problems(tmp_path):
  deploy = make_deploy(tmp_path)
  (deploy / "metrics_t1" / R.REPORT_JSON).write_text("{truncated")
  doc = json.loads((deploy / "suite.json").read_text())
  doc["t1"]["parts"]["later"] = part(0, "later_t1")
  (deploy / "suite.json").write_text(json.dumps(doc))
  text, code = D.render_deploy(deploy, NOW, 0)
  assert code == 3
  assert "DIGEST-REPORT-UNUSABLE: metrics_t1/report.json unreadable" in text
  assert "DIGEST-REPORT-UNUSABLE: later_t1/report.json report.json missing" in (
    text
  )


def test_report_without_summary_is_not_a_pass(tmp_path):
  deploy = make_deploy(tmp_path)
  (deploy / "zeta_t0" / R.REPORT_JSON).write_text('{"findings": []}')
  _text, code = D.render_deploy(deploy, NOW, 0)
  assert code == 3


def test_running_tier_with_its_unit_gone_is_running_stale(tmp_path):
  deploy = make_deploy(tmp_path)
  doc = json.loads((deploy / "suite.json").read_text())
  doc["t2"] = tier("running", "2026-12-02T07:00:00Z", {}, None)
  doc["exit"] = 0
  (deploy / "suite.json").write_text(json.dumps(doc))
  host = "checkout_commit=abc\nactive_units=\n## Scheduler\nno timers\n"
  (deploy / D.HOST_FACTS).write_text(host + "## Containers\np_1 running\n")
  text, code = D.render_deploy(deploy, NOW, 0)
  assert "| t2 | running-stale |" in text
  assert "no timers" in text and "p_1 running" in text
  assert code == 2
  unit = doc["t2"]["unit"]
  (deploy / D.HOST_FACTS).write_text(f"active_units={unit}\n")
  assert "| t2 | running |" in D.render_deploy(deploy, NOW, 0)[0]


def test_running_stale_alone_raises_the_exit_to_one(tmp_path):
  deploy = tmp_path / DEPLOY_ID
  deploy.mkdir()
  doc = suite(
    t0=tier("running", "2026-12-01T08:15:00Z", {}, None),
    t1=tier("skipped", None, {}, None),
    t2=tier("skipped", None, {}, None),
  )
  (deploy / "suite.json").write_text(json.dumps(doc))
  (deploy / D.HOST_FACTS).write_text("active_units=\n")
  assert D.render_deploy(deploy, NOW, 0)[1] == 1


def test_schema_1_suite_parts_are_read(tmp_path):
  deploy = tmp_path / DEPLOY_ID
  deploy.mkdir()
  t0 = {
    "status": "done",
    "due_at": None,
    "started_at": None,
    "finished_at": None,
    "unit": None,
    "site": {"exit": 0, "report_dir": "site_t0", "skipped_reason": None},
    "sync": {"exit": 1, "report_dir": "sync_t0"},
    "exit": 1,
  }
  doc = suite(t0=t0, t1=t0, t2=t0, schema_version=1, exit=1)
  (deploy / "suite.json").write_text(json.dumps(doc))
  ok = finding("FAKE-ALIVE", "info", "ok", covers=["role:main"])
  for rel in ("site_t0", "sync_t0"):
    write_report(deploy, rel, [ok])
  text, code = D.render_deploy(deploy, NOW, None)
  assert "| t0 | done | - | exit=0 | exit=1 |" in text
  assert code == 1


def test_missing_suite_json_is_exit_3(tmp_path):
  text, code = D.render_deploy(tmp_path / DEPLOY_ID, NOW, None)
  assert code == 3 and "DIGEST-SUITE-UNREADABLE" in text


def test_output_is_printable_lf_only_and_lines_are_capped(tmp_path):
  text, _ = D.render_deploy(make_deploy(tmp_path, extra_lines=3), NOW, None)
  assert "\x1b" not in text and "\r" not in text and "\t" not in text
  assert all(len(x) <= D.LINE_MAX for x in text.splitlines())
  assert any(x.endswith("[cut]") for x in text.splitlines())


def test_main_writes_complete_digest_and_prints_bounded(tmp_path, capsys):
  deploy = make_deploy(tmp_path, extra_lines=200)
  code = D.main(
    ["--deploy-dir", str(deploy), "--now", str(NOW), "--display-path", "dg"]
  )
  out = capsys.readouterr().out
  lines = out.splitlines()
  assert code == 2 and lines[-1] == "digest: exit=2"
  assert len(lines) <= D.MAX_LINES + 1
  assert len(out.encode()) <= D.MAX_BYTES + 100
  assert "complete digest dg (--full prints everything)" in lines[-2]
  written = deploy / D.DIGEST_MD
  assert stat.S_IMODE(os.stat(written).st_mode) == 0o600
  assert len(written.read_text().splitlines()) > D.MAX_LINES
  D.main(["--deploy-dir", str(deploy), "--now", str(NOW), "--full"])
  full = capsys.readouterr().out
  assert full == written.read_text() + "digest: exit=2\n"


def test_report_dir_mode_exit_is_the_report_exit(tmp_path, capsys):
  deploy = make_deploy(tmp_path)
  code = D.main(["--report-dir", str(deploy / "listend_t1")])
  out = capsys.readouterr().out
  assert code == 1 and out.splitlines()[-1] == "digest: exit=1"
  assert "### warn listend FAKE-WARN [t1 warn]" in out
  assert not (deploy / D.DIGEST_MD).exists()
  assert D.main(["--report-dir", str(tmp_path / "nothing_t0")]) == 3


def test_footer_names_reports_excerpts_and_paste_blocks(tmp_path):
  deploy = make_deploy(tmp_path)
  rows = json.loads((deploy / "sync_t1" / R.REPORT_JSON).read_text())
  rows["findings"][1]["paste_block"] = "podman logs x | tail -n 5"
  (deploy / "sync_t1" / R.REPORT_JSON).write_text(json.dumps(rows))
  text, _ = D.render_deploy(deploy, NOW, None)
  footer = text[text.index("## Send Claude next") :]
  assert f"test_runs/deploy_smoke/{DEPLOY_ID}/zeta_t1/report.json" in footer
  assert "sync_t1/logs/1-pipeline.log" in footer
  assert "```bash\npodman logs x | tail -n 5\n```" in footer


def test_footer_names_the_saved_previous_pipeline_evidence(tmp_path):
  """hpcperfstats01 2026-12-16: the old pipeline's shutdown left no log.

  rebuild_full_site.sh saves its last log lines and last-exit records into
  the deploy dir; the digest must hand them to Claude when present.
  """
  deploy = make_deploy(tmp_path)
  text, _ = D.render_deploy(deploy, NOW, None)
  assert D.PREVIOUS_PIPELINE_LOG not in text
  (deploy / D.PREVIOUS_PIPELINE_LOG).write_text("old pipeline\n")
  (deploy / D.PREVIOUS_LAST_EXIT_DIR).mkdir()
  for daemon in ("update_metrics", "sync_timedb"):
    (deploy / D.PREVIOUS_LAST_EXIT_DIR / f"{daemon}.json").write_text("{}")
  text, _ = D.render_deploy(deploy, NOW, None)
  footer = text[text.index("## Send Claude next") :]
  show = f"test_runs/deploy_smoke/{DEPLOY_ID}"
  assert f"- {show}/pipeline_previous.log" in footer
  assert f"- {show}/previous_last_exit/sync_timedb.json" in footer
  assert f"- {show}/previous_last_exit/update_metrics.json" in footer


PREV_DEPLOY = "20261130T080000Z-0123456789aa"


def rate_deploy(root: Path, completed_per_h: float) -> Path:
  """A done T0 sync deploy (exit 0) and an older one beside it.

  Args:
    root (Path): Suite root.
    completed_per_h (float): This deploy's ``total_completed`` rate; the
      previous deploy's is 1000 at the same backlog.

  Returns:
    Path: This deploy's dir.
  """
  deploy = root / DEPLOY_ID
  deploy.mkdir(parents=True)
  t0 = {"sync": part(0, "sync_t0")}
  (deploy / "suite.json").write_text(
    json.dumps(suite(t0=tier("done", "2026-12-01T08:15:00Z", t0, 0)))
  )
  ok = finding("FAKE-ALIVE", "info", "ok", covers=["role:main"])
  write_report(deploy, "sync_t0", [ok])
  for d, rate in ((deploy, completed_per_h), (root / PREV_DEPLOY, 1000.0)):
    (d / "sync_t0").mkdir(parents=True, exist_ok=True)
    rates = {"per_h": {"total_completed": rate}, "gauges": {"ingest_queued": 9}}
    (d / "sync_t0" / "summary.json").write_text(json.dumps({"rates": rates}))
  return deploy


def test_rate_slowdown_against_the_previous_deploy_warns(tmp_path):
  text, code = D.render_deploy(rate_deploy(tmp_path, 600.0), NOW, 0)
  assert f"## Compared with previous deploy {PREV_DEPLOY}" in text
  assert "- warn SYNC-RATE-VS-PREVIOUS: t0 total_completed:" in text
  assert text.index("## Trends") < text.index("## Compared with previous")
  assert text.index("## Compared with previous") < text.index("## Containers")
  assert code == 1


def test_small_rate_change_keeps_the_digest_exit(tmp_path):
  text, code = D.render_deploy(rate_deploy(tmp_path, 950.0), NOW, 0)
  assert "- info SYNC-RATE-VS-PREVIOUS:" in text
  assert code == 0
