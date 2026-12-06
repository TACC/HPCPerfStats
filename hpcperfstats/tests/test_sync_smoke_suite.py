"""Unit tests for ``tests/sync_smoke/suite.py`` (deploy smoke suite state).

``suite.py`` runs inside a one-shot container on the pipeline image; here it
is imported from the checkout (``<checkout>/tests`` on ``sys.path``) and its
``main`` is driven with the same arguments ``tests/run_deploy_smoke.sh``
passes. ``suite.json`` is validated against ``suite_schema.json`` with the
host ``jsonschema`` (the pipeline image has none).

Attributes:
  HARNESS_PARENT (Path): ``<checkout>/tests``.
  SCHEMA (dict): Parsed ``suite_schema.json``.
  IMAGE (str): Pipeline image ID used by the tests.
  STARTED (int): Pipeline ``StartedAt`` (unix) used by the tests.
  DEPLOY_ID (str): Deploy id matching ``STARTED`` and ``IMAGE``.
  PARTS (tuple[str, ...]): Parts ``tests/run_deploy_smoke.sh`` records per
    tier, in order.
"""

from __future__ import annotations

import json
import multiprocessing
import sys
from datetime import UTC, datetime
from pathlib import Path

import jsonschema
import pytest

HARNESS_PARENT = Path(__file__).resolve().parents[2] / "tests"
if str(HARNESS_PARENT) not in sys.path:
  sys.path.insert(0, str(HARNESS_PARENT))

from sync_smoke import suite  # noqa: E402

SCHEMA = json.loads(
  (HARNESS_PARENT / "sync_smoke" / "suite_schema.json").read_text()
)
IMAGE = "0123456789ab" + "c" * 52
STARTED = int(datetime(2026, 11, 30, 12, 0, 0, tzinfo=UTC).timestamp())
DEPLOY_ID = "20261130T120000Z-0123456789ab"
PARTS = ("site", "sync", "listend", "metrics")


def _begin(deploy_dir: Path, tier: str = "t0", *extra: str) -> int:
  """Run ``suite begin`` for the test deploy.

  Args:
    deploy_dir (Path): Deploy dir.
    tier (str): Tier to mark running.
    *extra (str): More ``begin`` options (``--deploy-kind``, ``--note``).

  Returns:
    int: ``main`` return code.
  """
  return suite.main(
    [
      "begin",
      "--deploy-dir",
      str(deploy_dir),
      "--tier",
      tier,
      "--deploy-id",
      DEPLOY_ID,
      "--pipeline-image",
      IMAGE,
      "--started-at",
      str(STARTED),
      *extra,
    ]
  )


def _record(deploy_dir: Path, tier: str, *extra: str) -> int:
  """Run ``suite record`` for one tier.

  Args:
    deploy_dir (Path): Deploy dir.
    tier (str): Tier.
    *extra (str): Result options.

  Returns:
    int: ``main`` return code.
  """
  return suite.main(
    ["record", "--deploy-dir", str(deploy_dir), "--tier", tier, *extra]
  )


def _record_ok(deploy_dir: Path, tier: str, sync_exit: str = "0") -> int:
  """Record a tier with a copied site report (exit 0) and a sync exit.

  Args:
    deploy_dir (Path): Deploy dir.
    tier (str): Tier.
    sync_exit (str): Sync part exit code.

  Returns:
    int: ``main`` return code.
  """
  site = deploy_dir / f"site_{tier}"
  site.mkdir()
  (site / "report.json").write_text("{}\n")
  (site / "report.md").write_text("# site\n")
  return _record(
    deploy_dir,
    tier,
    "--part",
    f"site=0,{site.name}",
    "--part",
    f"sync={sync_exit}",
  )


def _state(deploy_dir: Path) -> dict:
  """Read and schema-validate ``suite.json``.

  Args:
    deploy_dir (Path): Deploy dir.

  Returns:
    dict: The document.
  """
  doc = json.loads((deploy_dir / "suite.json").read_text())
  jsonschema.validate(doc, SCHEMA)
  return doc


def _status(deploy_dir: Path) -> int:
  """Run ``suite status``.

  Args:
    deploy_dir (Path): Deploy dir.

  Returns:
    int: ``main`` return code.
  """
  return suite.main(["status", "--deploy-dir", str(deploy_dir)])


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
  """Pin ``suite``'s clock 20 minutes after ``STARTED``; skip fsync.

  ``os.fsync`` costs about half a second per call on the dev host's
  filesystem; the atomic replace is still exercised.

  Args:
    monkeypatch (pytest.MonkeyPatch): pytest monkeypatch fixture.

  Returns:
    None
  """
  monkeypatch.setattr(suite.time, "time", lambda: STARTED + 1200)
  monkeypatch.setattr(suite.os, "fsync", lambda fd: None)


@pytest.fixture
def deploy_dir(tmp_path: Path) -> Path:
  """Provide an empty deploy dir.

  Args:
    tmp_path (Path): pytest temporary directory.

  Returns:
    Path: ``<tmp>/deploy_smoke/<DEPLOY_ID>``.
  """
  path = tmp_path / "deploy_smoke" / DEPLOY_ID
  path.mkdir(parents=True)
  return path


def test_begin_creates_schema_valid_state_per_deploy_kind(
  deploy_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
  assert _begin(deploy_dir, "t0", "--deploy-kind", "pool") == 0
  assert capsys.readouterr().out.splitlines()[-1] == "suite: exit=0"
  doc = _state(deploy_dir)
  assert doc["deploy_id"] == DEPLOY_ID
  assert doc["pipeline_image"] == IMAGE
  assert doc["started_at"] == "2026-11-30T12:00:00Z"
  assert doc["deploy_kind"] == "pool"
  assert [doc[t]["status"] for t in suite.TIERS] == [
    "running",
    "scheduled",
    "skipped",
  ]
  assert doc["t1"]["due_at"] == "2026-11-30T16:00:00Z"
  assert (deploy_dir / "suite.md").is_file()


def test_interpreter_kind_runs_t0_only(deploy_dir: Path) -> None:
  _begin(deploy_dir, "t0", "--deploy-kind", "interpreter")
  doc = _state(deploy_dir)
  assert doc["t1"]["status"] == doc["t2"]["status"] == "skipped"


def test_exit_is_max_of_parts_and_tiers(deploy_dir: Path) -> None:
  _begin(deploy_dir)
  assert _record_ok(deploy_dir, "t0", sync_exit="2") == 0
  doc = _state(deploy_dir)
  assert doc["t0"]["status"] == "done"
  assert doc["t0"]["exit"] == 2
  assert doc["exit"] == 2
  assert doc["t0"]["parts"] == {
    "site": suite.part_entry(0, "site_t0"),
    "sync": suite.part_entry(2),
  }


def test_reentry_merges_tiers(deploy_dir: Path) -> None:
  _begin(deploy_dir)
  _record_ok(deploy_dir, "t0")
  _begin(deploy_dir, "t1")
  _record_ok(deploy_dir, "t1", sync_exit="1")
  doc = _state(deploy_dir)
  assert doc["t0"]["status"] == doc["t1"]["status"] == "done"
  assert doc["t0"]["exit"] == 0
  assert doc["t1"]["exit"] == 1
  assert doc["t2"]["status"] == "scheduled"
  assert doc["exit"] == 1
  md = (deploy_dir / "suite.md").read_text()
  assert f"test_runs/deploy_smoke/{DEPLOY_ID}/site_t1/report.md" in md
  assert f"test_runs/deploy_smoke/{DEPLOY_ID}/site_t0/report.md" in md
  assert "sync_t1/report.md" not in md
  assert "- Overall exit: 1" in md


def test_begin_rejects_another_deploy_in_the_dir(
  deploy_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
  _begin(deploy_dir)
  doc = json.loads((deploy_dir / "suite.json").read_text())
  doc["deploy_id"] = "20261129T000000Z-0123456789ab"
  (deploy_dir / "suite.json").write_text(json.dumps(doc))
  assert _begin(deploy_dir, "t1") == 3
  assert "holds deploy" in capsys.readouterr().out


def test_site_report_copy_missing_is_harness_error(deploy_dir: Path) -> None:
  _begin(deploy_dir)
  (deploy_dir / "site_t0").mkdir()
  _record(deploy_dir, "t0", "--part", "site=0,site_t0", "--part", "sync=0")
  doc = _state(deploy_dir)
  assert doc["t0"]["parts"]["site"]["exit"] == 3
  assert doc["t0"]["parts"]["sync"]["exit"] == 0
  assert doc["exit"] == 3
  assert any("site report.json missing" in n for n in doc["notes"])


def test_tier_without_parts_is_harness_error(deploy_dir: Path) -> None:
  _begin(deploy_dir)
  _record(deploy_dir, "t0")
  doc = _state(deploy_dir)
  assert doc["t0"]["parts"] == {}
  assert doc["t0"]["exit"] == 3


def test_missing_key_skips_site_part_as_warn(deploy_dir: Path) -> None:
  _begin(deploy_dir, "t1")
  reason = "no stored non-staff key; run tests/run_site_smoke.sh --mint-only"
  _record(deploy_dir, "t1", "--part", f"site=skip:{reason}", "--part", "sync=0")
  doc = _state(deploy_dir)
  assert doc["t1"]["parts"]["site"] == suite.part_entry(None, None, reason)
  assert doc["t1"]["exit"] == 1
  assert f"site=skipped ({reason})" in (deploy_dir / "suite.md").read_text()


def test_schedule_records_unit_and_due_time(deploy_dir: Path) -> None:
  _begin(deploy_dir)
  unit = f"hpcperfstats-deploy-smoke-{DEPLOY_ID}-t2"
  args = ["schedule", "--deploy-dir", str(deploy_dir), "--tier", "t2"]
  due = str(STARTED + 24 * 3600)
  assert suite.main([*args, "--due-at", due, "--unit", unit]) == 0
  doc = _state(deploy_dir)
  assert doc["t2"]["unit"] == unit
  assert doc["t2"]["due_at"] == "2026-12-01T12:00:00Z"
  assert doc["t2"]["status"] == "scheduled"


def test_schedule_skip_reason_and_bad_args(
  deploy_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
  _begin(deploy_dir)
  args = ["schedule", "--deploy-dir", str(deploy_dir), "--tier", "t1"]
  assert suite.main([*args, "--skip-reason", "no systemd"]) == 0
  doc = _state(deploy_dir)
  assert doc["t1"]["status"] == "skipped"
  assert "t1: not scheduled: no systemd" in doc["notes"]
  assert suite.main([*args, "--due-at", "5"]) == 3
  assert "needs --unit" in capsys.readouterr().out


def test_status_marks_overdue_tier(
  deploy_dir: Path,
  monkeypatch: pytest.MonkeyPatch,
  capsys: pytest.CaptureFixture[str],
) -> None:
  _begin(deploy_dir)
  _record_ok(deploy_dir, "t0")
  late = STARTED + 4 * 3600 + suite.OVERDUE_GRACE_S + 60
  monkeypatch.setattr(suite.time, "time", lambda: late)
  capsys.readouterr()
  assert _status(deploy_dir) == 0
  out = capsys.readouterr().out
  assert "SUITE-TIER-OVERDUE: t1" in out
  assert out.splitlines()[-1] == "suite: exit=1"
  doc = _state(deploy_dir)
  assert doc["t1"]["status"] == "overdue"
  assert doc["t2"]["status"] == "scheduled"
  assert doc["exit"] == 1


def test_tier_within_grace_is_not_overdue(
  deploy_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
  _begin(deploy_dir)
  soon = STARTED + 4 * 3600 + suite.OVERDUE_GRACE_S - 60
  monkeypatch.setattr(suite.time, "time", lambda: soon)
  _status(deploy_dir)
  assert _state(deploy_dir)["t1"]["status"] == "scheduled"


def test_superseded_marker_closes_open_tiers_once(deploy_dir: Path) -> None:
  _begin(deploy_dir)
  _record_ok(deploy_dir, "t0")
  (deploy_dir / "SUPERSEDED").write_text(
    "pipeline image replaced by fedcba987654\n"
  )
  _status(deploy_dir)
  doc = _state(deploy_dir)
  assert doc["t0"]["status"] == "done"
  assert doc["t1"]["status"] == doc["t2"]["status"] == "superseded"
  assert doc["notes"] == ["superseded: pipeline image replaced by fedcba987654"]
  _status(deploy_dir)
  assert len(_state(deploy_dir)["notes"]) == 1


def test_superseded_tier_never_counts_as_overdue(
  deploy_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
  _begin(deploy_dir)
  (deploy_dir / "SUPERSEDED").write_text("newer deploy\n")
  monkeypatch.setattr(suite.time, "time", lambda: STARTED + 10 * 86400)
  _status(deploy_dir)
  doc = _state(deploy_dir)
  assert {doc[t]["status"] for t in suite.TIERS} == {"superseded"}
  assert doc["exit"] == 0


def test_record_after_supersede_keeps_superseded(deploy_dir: Path) -> None:
  _begin(deploy_dir, "t1")
  (deploy_dir / "SUPERSEDED").write_text("pre-deploy\n")
  _record_ok(deploy_dir, "t1")
  assert _state(deploy_dir)["t1"]["status"] == "superseded"


def test_begin_clears_a_stale_superseded_marker(deploy_dir: Path) -> None:
  _begin(deploy_dir)
  (deploy_dir / "SUPERSEDED").write_text("pre-deploy\n")
  _status(deploy_dir)
  _begin(deploy_dir, "t0")
  doc = _state(deploy_dir)
  assert not (deploy_dir / "SUPERSEDED").exists()
  assert doc["t0"]["status"] == "running"
  assert doc["t1"]["status"] == "superseded"


def test_begin_records_restart_note(deploy_dir: Path) -> None:
  _begin(deploy_dir, "t1", "--note", "pipeline restarted")
  assert _state(deploy_dir)["notes"] == ["t1: pipeline restarted"]


def test_record_without_begin_fails(
  deploy_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
  assert _record(deploy_dir, "t0", "--part", "sync=0") == 3
  assert "run begin first" in capsys.readouterr().out


def test_missing_deploy_dir_fails(tmp_path: Path) -> None:
  assert _record(tmp_path / "absent", "t0", "--part", "sync=0") == 3


def test_corrupt_state_fails(
  deploy_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
  (deploy_dir / "suite.json").write_text('{"schema_version": 9}\n')
  assert _status(deploy_dir) == 3
  assert "not a schema_version 1 or 2" in capsys.readouterr().out


@pytest.mark.parametrize(
  "args",
  [
    ["--part", "site=0,../../etc"],
    ["--part", "site=0,sync_t0"],
    ["--part", "sync=4"],
    ["--part", "Sync=0"],
    ["--part", "sync"],
    ["--part", "site=skip:"],
    ["--source-dir", "site=/etc"],
    ["--source-dir", "site=test_runs/../etc"],
  ],
)
def test_bad_options_are_usage_errors(deploy_dir: Path, args: list) -> None:
  _begin(deploy_dir)
  with pytest.raises(SystemExit):
    _record(deploy_dir, "t0", *args)


def test_bad_deploy_id_is_a_usage_error(deploy_dir: Path) -> None:
  with pytest.raises(SystemExit):
    suite.main(
      [
        "begin",
        "--deploy-dir",
        str(deploy_dir),
        "--tier",
        "t0",
        "--deploy-id",
        "2026-11-30",
        "--pipeline-image",
        IMAGE,
        "--started-at",
        "0",
      ]
    )


def test_prune_keeps_newest_twenty_and_current(
  tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
  root = tmp_path / "deploy_smoke"
  root.mkdir()
  ids = [f"202611{day:02d}T000000Z-0123456789ab" for day in range(1, 26)]
  for deploy_id in ids:
    (root / deploy_id).mkdir()
  (root / "notes").mkdir()
  link = root / "20261127T000000Z-fedcba987654"
  link.symlink_to(tmp_path)
  assert suite.main(["prune", "--root", str(root), "--current", ids[0]]) == 0
  out = capsys.readouterr().out.splitlines()
  assert out[-1] == "suite: exit=0"
  assert out[0] == f"suite: pruned test_runs/deploy_smoke/{ids[1]}"
  left = {p.name for p in root.iterdir()}
  assert ids[0] in left
  assert not left & set(ids[1:5])
  assert set(ids[5:]) <= left
  assert {"notes", link.name} <= left
  assert len(left & set(ids)) == suite.KEEP_DEPLOY_DIRS + 1


def test_files_are_private_and_written_atomically(deploy_dir: Path) -> None:
  _begin(deploy_dir)
  for name in ("suite.json", "suite.md"):
    assert (deploy_dir / name).stat().st_mode & 0o777 == 0o600
  assert not list(deploy_dir.glob(".*.tmp"))


def _concurrent_rounds(deploy_dir: str, tier: str) -> int:
  """Begin and record one tier repeatedly in a child process.

  Args:
    deploy_dir (str): Deploy dir.
    tier (str): Tier.

  Returns:
    int: Highest ``main`` return code seen.
  """
  path = Path(deploy_dir)
  worst = 0
  for _ in range(10):
    worst = max(worst, _begin(path, tier))
    worst = max(
      worst,
      _record(path, tier, "--part", "sync=0"),
    )
  return worst


def test_concurrent_writers_serialize_on_suite_lock(deploy_dir: Path) -> None:
  _begin(deploy_dir)
  ctx = multiprocessing.get_context("fork")
  with ctx.Pool(3) as pool:
    codes = pool.starmap(
      _concurrent_rounds, [(str(deploy_dir), t) for t in suite.TIERS]
    )
  assert codes == [0, 0, 0]
  doc = _state(deploy_dir)
  assert [doc[t]["status"] for t in suite.TIERS] == ["done"] * 3
  assert (deploy_dir / "suite.lock").exists()


def test_schema_rejects_unknown_status(deploy_dir: Path) -> None:
  _begin(deploy_dir)
  doc = _state(deploy_dir)
  doc["t1"]["status"] = "lost"
  with pytest.raises(jsonschema.ValidationError):
    jsonschema.validate(doc, SCHEMA)


def test_schema_enums_match_module() -> None:
  tier = SCHEMA["$defs"]["tier"]["properties"]["status"]["enum"]
  assert tuple(tier) == suite.TIER_STATUSES
  assert set(SCHEMA["properties"]["deploy_kind"]["enum"]) == set(
    suite.DEPLOY_KIND_TIERS
  )


def _report_dir(deploy_dir: Path, name: str) -> str:
  """Create ``<deploy dir>/<name>/report.json`` and return the dir name.

  Args:
    deploy_dir (Path): Deploy dir.
    name (str): Part dir name (``<part>_t<N>``).

  Returns:
    str: ``name``.
  """
  (deploy_dir / name).mkdir()
  (deploy_dir / name / "report.json").write_text("{}\n")
  return name


def test_all_four_parts_are_recorded_and_listed(deploy_dir: Path) -> None:
  _begin(deploy_dir)
  dirs = {p: _report_dir(deploy_dir, f"{p}_t0") for p in PARTS}
  assert (
    _record(
      deploy_dir,
      "t0",
      "--part",
      f"site=0,{dirs['site']}",
      "--part",
      f"sync=1,{dirs['sync']}",
      "--part",
      f"listend=2,{dirs['listend']}",
      "--part",
      f"metrics=0,{dirs['metrics']}",
      "--source-dir",
      "site=test_runs/site_smoke/20261130T121500Z",
    )
    == 0
  )
  doc = _state(deploy_dir)
  parts = doc["t0"]["parts"]
  assert list(parts) == list(PARTS)
  assert parts["listend"] == suite.part_entry(2, "listend_t0")
  assert parts["site"]["source_dir"] == "test_runs/site_smoke/20261130T121500Z"
  assert doc["t0"]["exit"] == doc["exit"] == 2
  md = (deploy_dir / "suite.md").read_text()
  assert "site=exit=0 sync=exit=1 listend=exit=2 metrics=exit=0" in md
  for name in PARTS:
    assert f"  - {name}: test_runs/deploy_smoke/{DEPLOY_ID}/{name}_t0/" in md


def test_unknown_part_needs_no_suite_change(deploy_dir: Path) -> None:
  _begin(deploy_dir)
  _record(deploy_dir, "t0", "--part", "valkey=1")
  doc = _state(deploy_dir)
  assert doc["t0"]["parts"] == {"valkey": suite.part_entry(1)}
  assert "valkey=exit=1" in (deploy_dir / "suite.md").read_text()


def test_skipped_daemon_part_counts_as_warn(deploy_dir: Path) -> None:
  _begin(deploy_dir)
  _record(deploy_dir, "t0", "--part", "metrics=skip:no pipeline log")
  assert _state(deploy_dir)["t0"]["exit"] == 1


def test_daemon_report_missing_is_harness_error(deploy_dir: Path) -> None:
  _begin(deploy_dir)
  (deploy_dir / "listend_t0").mkdir()
  _record(deploy_dir, "t0", "--part", "listend=0,listend_t0")
  doc = _state(deploy_dir)
  assert doc["t0"]["parts"]["listend"]["exit"] == 3
  assert "t0: listend report.json missing in listend_t0" in doc["notes"]


@pytest.mark.parametrize(
  "args",
  [
    ["--part", "sync=0", "--part", "sync=1"],
    ["--part", "sync=0,sync_t1"],
    ["--part", "sync=0", "--source-dir", "site=test_runs/site_smoke/x"],
  ],
)
def test_inconsistent_parts_are_refused(
  deploy_dir: Path, args: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
  _begin(deploy_dir)
  capsys.readouterr()
  assert _record(deploy_dir, "t0", *args) == 3
  assert capsys.readouterr().out.startswith("suite: ")
  assert _state(deploy_dir)["t0"]["status"] == "running"


def test_begin_records_checkout_commit(deploy_dir: Path) -> None:
  _begin(deploy_dir, "t0", "--checkout-commit", "c0ffee1")
  assert _state(deploy_dir)["checkout_commit"] == "c0ffee1"
  _begin(deploy_dir, "t1")
  assert _state(deploy_dir)["checkout_commit"] == "c0ffee1"
  _begin(deploy_dir, "t2", "--checkout-commit", "abcdef0123")
  assert _state(deploy_dir)["checkout_commit"] == "abcdef0123"
  assert (
    "- Checkout commit: abcdef0123" in (deploy_dir / "suite.md").read_text()
  )


@pytest.mark.parametrize(
  ("kind", "note"),
  [
    ("pool", "pool deploys skip t2"),
    ("interpreter", "interpreter deploys skip t1, t2"),
    ("full", None),
  ],
)
def test_suite_md_notes_tiers_a_kind_does_not_schedule(
  deploy_dir: Path, kind: str, note: str | None
) -> None:
  _begin(deploy_dir, "t0", "--deploy-kind", kind)
  md = (deploy_dir / "suite.md").read_text()
  if note is None:
    assert "- Not scheduled:" not in md
  else:
    assert f"- Not scheduled: {note}; checks" in md
    assert "reported not scheduled (info)" in md


def _schema1_doc() -> dict:
  """Return a schema 1 ``suite.json`` an older checkout wrote after T0.

  Returns:
    dict: Document with T0 done (site skipped, sync exit 1) and T1 / T2
    scheduled.
  """
  idle_site = {"exit": None, "report_dir": None, "skipped_reason": None}
  idle_sync = {"exit": None, "report_dir": None}
  doc = {
    "schema_version": 1,
    "deploy_id": DEPLOY_ID,
    "pipeline_image": IMAGE,
    "started_at": "2026-11-30T12:00:00Z",
    "deploy_kind": "full",
    "created_at": "2026-11-30T12:00:05Z",
    "exit": 1,
    "notes": [],
  }
  for tier, due in (
    ("t1", "2026-11-30T16:00:00Z"),
    ("t2", "2026-12-01T12:00:00Z"),
  ):
    doc[tier] = {
      "status": "scheduled",
      "due_at": due,
      "started_at": None,
      "finished_at": None,
      "unit": None,
      "site": dict(idle_site),
      "sync": dict(idle_sync),
      "exit": None,
    }
  doc["t0"] = {
    "status": "done",
    "due_at": "2026-11-30T12:15:00Z",
    "started_at": "2026-11-30T12:00:05Z",
    "finished_at": "2026-11-30T12:16:00Z",
    "unit": None,
    "site": {"exit": None, "report_dir": None, "skipped_reason": "no key"},
    "sync": {"exit": 1, "report_dir": "sync_t0"},
    "exit": 1,
  }
  return doc


def test_schema1_state_loads_and_is_saved_as_schema2(deploy_dir: Path) -> None:
  (deploy_dir / "suite.json").write_text(json.dumps(_schema1_doc()))
  assert _begin(deploy_dir, "t1", "--checkout-commit", "c0ffee1") == 0
  _report_dir(deploy_dir, "listend_t1")
  _record(
    deploy_dir, "t1", "--part", "sync=0", "--part", "listend=0,listend_t1"
  )
  doc = _state(deploy_dir)
  assert doc["schema_version"] == 2
  assert doc["checkout_commit"] == "c0ffee1"
  assert doc["t0"]["parts"] == {
    "site": suite.part_entry(None, None, "no key"),
    "sync": suite.part_entry(1, "sync_t0"),
  }
  assert doc["t1"]["parts"]["listend"]["exit"] == 0
  assert doc["t2"]["parts"] == {}
  assert doc["exit"] == 1


def test_schema1_state_status_renders(
  deploy_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
  (deploy_dir / "suite.json").write_text(json.dumps(_schema1_doc()))
  assert _status(deploy_dir) == 0
  out = capsys.readouterr().out
  assert "site=skipped (no key) sync=exit=1" in out
  assert "- Checkout commit: -" in out
  assert _state(deploy_dir)["schema_version"] == 2
