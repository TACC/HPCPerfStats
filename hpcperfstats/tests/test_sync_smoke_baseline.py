"""sync_smoke baseline.py: deploy dir modes, deploy id, summary, rebaseline.

The deploy and tier dirs must be 0700 and every tier file 0600 (looser
files are tightened, a loose dir also warns); the deploy id is
``YYYYMMDDTHHMMSSZ-<12 hex>`` and names the deploy dir; a pipeline restart
between tiers is detected from StartedAt, the main start time, an E3
``uptime_s`` drop or a ``boot_ready`` line, and the tier then diffs
in-memory counters against its own first census.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from hpcperfstats.tests.test_sync_smoke_tiers import BASE, census, make_ctx

# isort: off
# sync_smoke resolves only after sync_smoke_import put it on sys.path.
from smoke_core import baseline as B
from sync_smoke import suite as S
from sync_smoke.profile import PROFILE
# isort: on

DEPLOY_ID = "20261130T062431Z-90722294517c"


def mode(path: Path) -> int:
  return stat.S_IMODE(os.stat(path).st_mode)


def tier_dir(root: Path, deploy_id: str = DEPLOY_ID) -> Path:
  d = root / deploy_id / "sync_t0"
  d.mkdir(parents=True)
  os.chmod(d.parent, 0o700)
  os.chmod(d, 0o700)
  return d


@pytest.mark.parametrize(
  ("deploy_id", "ok"),
  [
    (DEPLOY_ID, True),
    ("20261130T062431Z-90722294517C", False),
    ("20261130T062431-90722294517c", False),
    ("20261130T062431Z-90722294517", False),
    ("x/../20261130T062431Z-90722294517c", False),
  ],
)
def test_deploy_id_shape(tmp_path, deploy_id, ok):
  d = tier_dir(tmp_path)
  out = B.check_deploy_id(deploy_id, d, PROFILE)
  assert (out == []) is ok
  if not ok:
    assert out[0].severity == "fail" and out[0].layer == "harness"
  assert bool(S.DEPLOY_ID_RE.match(deploy_id)) is ok


def test_deploy_id_must_name_the_deploy_dir(tmp_path):
  d = tier_dir(tmp_path, "20261201T000000Z-aaaaaaaaaaaa")
  (f,) = B.check_deploy_id(DEPLOY_ID, d, PROFILE)
  assert f.severity == "warn"


def test_modes_ok(tmp_path):
  d = tier_dir(tmp_path)
  for name in (B.LOG_NAME, B.FACTS_NAME):
    (d / name).write_text("x")
    os.chmod(d / name, 0o600)
  (f,) = B.check_modes(d, PROFILE)
  assert (f.severity, f.tags) == ("info", [])
  assert "0700" in f.message


def test_modes_tighten_wrapper_files(tmp_path):
  d = tier_dir(tmp_path)
  for name in (B.LOG_NAME, B.FACTS_NAME, B.CAPTURE_END_NAME):
    (d / name).write_text("1")
    os.chmod(d / name, 0o644)
  (f,) = B.check_modes(d, PROFILE)
  assert f.severity == "info" and "facts.json=0o644" in f.message
  assert {mode(d / n) for n in (B.LOG_NAME, B.FACTS_NAME)} == {0o600}


def test_modes_loose_dir_warns_and_is_fixed(tmp_path):
  d = tier_dir(tmp_path)
  os.chmod(d.parent, 0o755)
  (f,) = B.check_modes(d, PROFILE)
  assert f.severity == "warn"
  assert mode(d.parent) == 0o700 and mode(d) == 0o700


def test_modes_missing_dir_or_symlink_fails(tmp_path):
  (f,) = B.check_modes(tmp_path / "nope" / "sync_t0", PROFILE)
  assert (f.severity, f.layer) == ("fail", "harness")
  d = tier_dir(tmp_path)
  (tmp_path / "real.log").write_text("x")
  (d / B.LOG_NAME).symlink_to(tmp_path / "real.log")
  (f,) = B.check_modes(d, PROFILE)
  assert f.severity == "fail" and "symlink" in f.message


def test_summary_written_0600_and_reloaded(tmp_path):
  d = tier_dir(tmp_path)
  doc = B.build_summary(
    tier="t0",
    deploy_id=DEPLOY_ID,
    started_at=BASE,
    capture_end=BASE + 900,
    main_start=BASE + 1,
    first_census=None,
    last_census={"ts": BASE + 800, "tokens": {"uptime_s": "799"}},
    last_status=None,
    boot={"hot_cap": "4"},
    group_e=True,
    counts={"gate_rate": 1.0},
    restarted=None,
    log_first=BASE,
    log_last=BASE + 899,
  )
  path = B.write_summary(d, doc)
  assert mode(path) == 0o600
  assert json.loads(path.read_text())["boot"] == {"hot_cap": "4"}
  (d / B.CAPTURE_END_NAME).write_text(f"{int(BASE + 900)}\n")
  (d / B.FACTS_NAME).write_text('{"schema_version": 1}')
  prev = B.load_previous(d)
  assert prev.summary["rebaselined"] is False and prev.problems == []
  assert prev.capture_end == BASE + 900 and prev.facts == {"schema_version": 1}


def test_load_previous_problems(tmp_path):
  d = tier_dir(tmp_path)
  (d / B.SUMMARY_NAME).write_text('{"schema_version": 99}')
  prev = B.load_previous(d)
  assert prev.summary is None
  assert any("schema" in p for p in prev.problems)
  assert any("facts.json missing" in p for p in prev.problems)
  assert B.load_previous(None).problems == []


def summary_at(**kw: object) -> dict:
  doc = {"schema_version": 1, "started_at": BASE, "main_start_unix": BASE + 1}
  doc["last_census"] = {"ts": BASE + 900, "tokens": {"uptime_s": "899"}}
  doc.update(kw)
  return doc


@pytest.mark.parametrize(
  ("kw", "want"),
  [
    ({}, None),
    ({"started_at": BASE + 3600}, "StartedAt changed"),
    ({"main_start": BASE + 500}, "main start moved"),
    ({"uptimes": [100.0]}, "uptime_s fell"),
    ({"uptimes": [1000.0, 5000.0, 30.0]}, "uptime_s fell"),
    ({"boot_ready_seen": True}, "boot_ready"),
  ],
)
def test_detect_restart(kw, want):
  args = {
    "tier": "t1",
    "prev_summary": summary_at(),
    "started_at": BASE,
    "main_start": BASE + 1,
    "uptimes": [1000.0, 1060.0],
    "boot_ready_seen": False,
    "slack_s": 2.0,
    "daemon": "sync_timedb",
  }
  args.update(kw)
  got = B.detect_restart(**args)
  assert (got is None) if want is None else (want in got)


def test_detect_restart_t0_and_no_previous():
  common = {
    "started_at": BASE,
    "main_start": None,
    "uptimes": [1.0],
    "boot_ready_seen": True,
    "slack_s": 2.0,
    "daemon": "sync_timedb",
  }
  assert (
    B.detect_restart(tier="t0", prev_summary=summary_at(), **common) is None
  )
  assert B.detect_restart(tier="t1", prev_summary=None, **common) is None


def test_rebaseline_on_restart_uses_this_window():
  prev = summary_at(
    last_census={"ts": BASE, "tokens": {"total_completed": "5000"}}
  )
  lines = [census(10, total_completed=20), census(70, total_completed=40)]
  same = make_ctx(lines, tier="t1", prev_summary=prev)
  assert same.baseline_census["total_completed"] == "5000"
  moved = make_ctx(lines, tier="t1", prev_summary=prev, restarted="x")
  assert moved.baseline_census["total_completed"] == "20"
  assert moved.boot == {}
  one = make_ctx(lines[:1], tier="t1", prev_summary=prev, restarted="x")
  assert one.baseline_census is None


def test_main_start_unix():
  row = {"role": "main", "jid_run": False, "start_unix": 5.0}
  jid = {"role": "main", "jid_run": True, "start_unix": 9.0}

  def start(facts: dict | None) -> float | None:
    return B.main_start_unix(facts, PROFILE)

  assert start({"processes": {"sync_timedb": [row, jid]}}) == 5.0
  assert start({"processes": {"sync_timedb": [row, row]}}) is None
  assert start({"processes": {"skipped": "x"}}) is None
  assert start(None) is None
