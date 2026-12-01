"""site_smoke report: schema, exit codes, paste blocks, own host, dir mode."""

from __future__ import annotations

import io
import json
import stat
from datetime import UTC, datetime

import pytest

from hpcperfstats.tests.site_smoke_import import install_fake_stack, make_ctx

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke import cli, report
from site_smoke.config import enforce_own_host, own_host_matches
from site_smoke.finding import Finding, HarnessError, log_window_around
from site_smoke.samples import JobSample, Samples
# isort: on


def _f(severity: str, fid: str = "X-ONE") -> Finding:
  return Finding(fid, severity, "api", "real-data", message=severity)


@pytest.mark.parametrize(
  ("severities", "harness", "expected"),
  [
    ([], False, 0),
    (["info", "n/a"], False, 0),
    (["n/a"], False, 0),
    (["info", "skipped"], False, 1),
    (["warn"], False, 1),
    (["warn", "fail"], False, 2),
    (["info"], True, 3),
    (["fail"], True, 3),
  ],
)
def test_compute_exit_maps_severities(severities, harness, expected):
  findings = [_f(s) for s in severities]
  assert report.compute_exit(findings, harness_error=harness) == expected


def _populated_ctx(tmp_path):
  ctx = make_ctx(tmp_path)
  ctx.client_for("anon")
  ctx.samples = Samples(
    seed=7,
    days=["2026-11-29"],
    random_days=["2026-01-02"],
    month="2026-11",
    year="2026",
    jobs=[
      JobSample(
        "123", "2026-11-29", "first", "u", "a", "q", ["c1.example"], ["cpu"]
      )
    ],
    users=["u"],
    accounts=["a"],
    queues=["q"],
  )
  window = log_window_around(datetime(2026, 11, 30, 15, 0, tzinfo=UTC))
  ctx.emit(
    Finding(
      "API-JOBLIST-503",
      "fail",
      "api",
      "real-data",
      message="job list 503",
      url="https://stats.example/api/jobs/",
      role="operator",
      http_status=503,
      request_id="r" * 32,
      log_window=window,
      expected=200,
      actual=503,
      body_excerpt="x" * 5000,
      fault_layer="api_error",
      repro='curl -H "X-API-Key: $HPCPERFSTATS_API_KEY" '
      "https://stats.example/api/jobs/",
    )
  )
  ctx.emit(
    Finding(
      "EDGE-HSTS",
      "warn",
      "edge",
      "edge",
      message="short max-age",
      log_window=window,
      actual={"max-age": {1, 2}},
    )
  )
  ctx.emit(Finding("C4", "warn", "data", "cross-layer", message="no window"))
  ctx.emit(Finding("STAFF-ONLY", "n/a", "access", "real-auth"))
  ctx.emit(Finding("NOTE", "info", "edge", "edge", log_window=window))
  return ctx


def test_write_report_validates_schema_and_writes_all_files(tmp_path):
  ctx = _populated_ctx(tmp_path)
  path = report.write_report(ctx)
  doc = json.loads(path.read_text())
  assert report.validate_report(doc) == []
  assert doc["summary"]["exit_code"] == 2
  assert doc["summary"]["by_severity"] == {
    "fail": 1,
    "warn": 2,
    "info": 1,
    "n/a": 1,
  }
  assert doc["meta"]["report_dir"] == "test_runs/site_smoke/20261130T150000Z"
  assert doc["meta"]["web_image"] == "ace83d3d2014"
  assert doc["meta"]["roles"] == ["anon"]
  assert doc["samples"]["jobs"][0]["jid"] == "123"
  by_id = {f["id"]: f for f in doc["findings"]}
  assert len(by_id["API-JOBLIST-503"]["body_excerpt"]) == 2048
  assert "$HPCPERFSTATS_API_KEY" in by_id["API-JOBLIST-503"]["repro"]
  assert by_id["API-JOBLIST-503"]["log_excerpts"] == [
    "logs/1-web.log",
    "logs/1-proxy.log",
  ]
  assert by_id["EDGE-HSTS"]["log_excerpts"] == [
    "logs/2-web.log",
    "logs/2-proxy.log",
  ]
  assert (
    by_id["C4"]["log_excerpts"] == [] and by_id["C4"]["paste_block"] is None
  )
  assert by_id["NOTE"]["log_excerpts"] == []
  tsv = (path.parent / "log_windows.tsv").read_text().splitlines()
  assert tsv == [
    "1\t2026-11-30T14:59:30Z\t2026-11-30T15:00:30Z\t"
    + "r" * 32
    + "\tAPI-JOBLIST-503",
    "2\t2026-11-30T14:59:30Z\t2026-11-30T15:00:30Z\t-\tEDGE-HSTS",
  ]
  md = (path.parent / "report.md").read_text()
  assert (
    "Hand to Claude: Diagnose test_runs/site_smoke/20261130T150000Z/"
    "report.json" in md
  )
  assert md.index("### api") < md.index("## Warnings")
  assert "### edge" in md and "### data" in md


def test_report_dir_and_files_are_private(tmp_path):
  ctx = _populated_ctx(tmp_path)
  ctx.config.report_dir.mkdir(parents=True, mode=0o755)
  path = report.write_report(ctx)
  assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
  assert stat.S_IMODE((path.parent / "logs").stat().st_mode) == 0o700
  for name in ("report.json", "report.md", "log_windows.tsv"):
    assert stat.S_IMODE((path.parent / name).stat().st_mode) == 0o600


def test_schema_violation_still_writes_then_raises(tmp_path):
  ctx = make_ctx(tmp_path)
  ctx.emit(
    Finding(
      "BAD",
      "warn",
      "edge",
      "edge",
      log_window={"since": "yesterday", "until": "today"},
    )
  )
  with pytest.raises(HarnessError) as err:
    report.write_report(ctx)
  assert err.value.finding_id == "HARNESS-REPORT-SCHEMA"
  assert (ctx.config.report_dir / "report.json").exists()


def test_paste_blocks_fit_68_columns_and_never_use_heredoc(tmp_path):
  window = {"since": "2026-11-30T14:59:30Z", "until": "2026-11-30T15:00:30Z"}
  long_names = {
    "web": "hpcperfstats-production-web-container_1",
    "proxy": "hpcperfstats-production-proxy-container_1",
  }
  for rid in (None, "f" * 32):
    block = report.paste_block(window, rid, long_names)
    assert block is not None
    for line in block.splitlines():
      assert len(line) <= report.PASTE_WIDTH, line
      assert "<<" not in line
    assert block.count("podman logs") == 2
    assert ("grep -F" in block) == bool(rid)
  ctx = _populated_ctx(tmp_path)
  md = (report.write_report(ctx).parent / "report.md").read_text()
  fence = md.split("```bash", 1)[1].split("```", 1)[0]
  for line in fence.strip("\n").splitlines():
    assert len(line) <= report.PASTE_WIDTH
  assert "<<" not in md


def test_paste_block_none_when_a_name_cannot_fit():
  window = {"since": "2026-11-30T14:59:30Z", "until": "2026-11-30T15:00:30Z"}
  assert report.paste_block(window, None, {"web": "w" * 80}) is None


def test_shell_lines_rejects_oversized_token():
  with pytest.raises(ValueError):
    report.shell_lines(["x" * 70])


def test_own_host_predicate_and_foreign_host_refusal(tmp_path):
  assert own_host_matches("https://stats.example/", "stats.example")
  assert own_host_matches("https://STATS.example:443", "https://stats.example")
  assert not own_host_matches("https://other.example", "stats.example")
  assert not own_host_matches("https://stats.example", None)
  ctx = make_ctx(tmp_path, base_url="https://other.example")
  with pytest.raises(HarnessError) as err:
    enforce_own_host(ctx.config, "stats.example")
  assert err.value.finding_id == "PREFLIGHT-FOREIGN-HOST"
  allowed = make_ctx(
    tmp_path, base_url="https://other.example", allow_foreign_host=True
  )
  enforce_own_host(allowed.config, "stats.example")


def _main(report_dir, *extra, stdout=None):
  """Run ``cli.main`` on ``report_dir`` with ``END`` on stdin."""
  return cli.main(
    [
      "--base-url",
      "https://stats.example",
      "--report-dir",
      str(report_dir),
      *extra,
    ],
    stdin=io.StringIO("END\n"),
    stdout=io.StringIO() if stdout is None else stdout,
    stderr=io.StringIO(),
  )


def _report_doc(tmp_path):
  """Load the report.json a ``_main`` run wrote under ``tmp_path``."""
  return json.loads((tmp_path / "20261130T150000Z" / "report.json").read_text())


def test_profile_non_staff_clean_run_exits_zero(tmp_path, monkeypatch):
  from site_smoke import registry

  install_fake_stack(monkeypatch)
  registry.check(
    "STAFF-ONLY-PAGE",
    layer="access",
    why_live="real-auth",
    staff_only=True,
    registry=registry.REGISTRY,
  )(lambda ctx: [])
  out = io.StringIO()
  code = _main(
    tmp_path / "20261130T150000Z",
    "--profile",
    "non-staff",
    "--non-interactive",
    "--image-match",
    "match",
    "--seed",
    "1",
    stdout=out,
  )
  doc = _report_doc(tmp_path)
  severities = {f["id"]: f["severity"] for f in doc["findings"]}
  assert severities["STAFF-ONLY-PAGE"] == "n/a"
  assert doc["meta"]["profile"] == "non-staff"
  # The only non-pass finding is the fake urlconf's snapshot drift warn.
  assert severities["ROUTE-SNAPSHOT-DRIFT"] == "warn"
  assert code == 1
  assert {k: v for k, v in severities.items() if v in ("fail", "skipped")} == {}


def test_keyboard_interrupt_writes_incomplete_report(tmp_path, monkeypatch):
  def interrupt(ctx):
    raise KeyboardInterrupt

  install_fake_stack(monkeypatch, check_fn=interrupt)
  out = io.StringIO()
  code = _main(tmp_path / "20261130T150000Z", stdout=out)
  doc = _report_doc(tmp_path)
  assert doc["meta"]["incomplete"] is True
  assert code == 3 and doc["summary"]["exit_code"] == 3
  assert "HARNESS-INTERRUPTED" in {f["id"] for f in doc["findings"]}
  assert out.getvalue().splitlines()[-1] == "HPC-SMOKE exit 3"
  md = (tmp_path / "20261130T150000Z" / "report.md").read_text()
  assert "INCOMPLETE" in md


def test_preflight_only_stops_after_preflight(tmp_path, monkeypatch):
  calls = install_fake_stack(monkeypatch)
  code = _main(tmp_path / "20261130T150000Z", "--preflight")
  assert calls == ["run_preflight", "close"]
  assert code == 0


def test_preflight_harness_error_exits_3_with_named_finding(
  tmp_path, monkeypatch
):
  def blocked(ctx):
    raise HarnessError("PREFLIGHT-DB-UNREACHABLE", "socket missing")

  calls = install_fake_stack(monkeypatch, preflight=blocked)
  code = _main(tmp_path / "20261130T150000Z")
  assert code == 3
  assert calls == ["run_preflight", "close"]
  doc = _report_doc(tmp_path)
  assert [f["id"] for f in doc["findings"]] == ["PREFLIGHT-DB-UNREACHABLE"]


def test_full_run_calls_integration_points_in_contract_order(
  tmp_path, monkeypatch
):
  calls = install_fake_stack(monkeypatch)
  _main(tmp_path / "20261130T150000Z", "--tier", "deep")
  assert calls == [
    "run_preflight",
    "bootstrap",
    "open_truth",
    "build_samples",
    "close",
  ]
  doc = _report_doc(tmp_path)
  assert doc["meta"]["tier"] == "deep" and doc["meta"]["max_requests"] == 2000


def test_missing_integration_module_is_harness_error(tmp_path, monkeypatch):
  import sys

  install_fake_stack(monkeypatch)
  monkeypatch.setitem(sys.modules, "site_smoke.truth_db", None)
  code = _main(tmp_path / "20261130T150000Z")
  assert code == 3


def test_unwritable_report_dir_still_emits_protocol_exit_3(
  tmp_path, monkeypatch
):
  install_fake_stack(monkeypatch)
  blocker = tmp_path / "blocker"
  blocker.write_text("a file where the report parent should be")
  out = io.StringIO()
  code = _main(blocker / "20261130T150000Z", stdout=out)
  assert code == 3
  assert out.getvalue().splitlines()[-1] == "HPC-SMOKE exit 3"
