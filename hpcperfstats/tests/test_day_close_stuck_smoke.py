"""The deploy smoke names every stuck day and every file that keeps failing."""

from __future__ import annotations

import json
import os

import pytest

import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
from hpcperfstats.tests.test_sync_smoke_collect_facts import (
  NOW,
  _epoch_on,
  collect_tree,
  healthy_tree,
  touch,
  write_json,
)
from hpcperfstats.tests.test_sync_smoke_tiers import line, make_ctx, run, sev

# isort: off
from sync_smoke import collect_facts as cf
from sync_smoke import invariants as inv
# isort: on

DAY_S = 86400.0


def _day(age_days: float) -> str:
  """Calendar day whose local end is about ``age_days`` before ``NOW``."""
  import time

  return time.strftime("%Y-%m-%d", time.localtime(NOW - (age_days + 1) * DAY_S))


def _invariant(facts, name, **ctx):
  hits = [
    f
    for f in inv.check_invariants(facts, inv.InvariantContext(**ctx))
    if f.id == inv.ID_PREFIX + name
  ]
  assert len(hits) == 1
  return hits[0]


@pytest.fixture
def tree(tmp_path):
  archive, daily = healthy_tree(tmp_path)
  return tmp_path, archive, daily


def _dead_letter(archive, raw, **fields):
  write_json(
    archive / ".sync_timedb_queue_dead_letter.json",
    {
      "contract_version": 9,
      "schema_version": 1,
      "entries": [
        {
          "kind": "ingest",
          "identity": str(raw),
          "attempt": 5,
          "reason": "OperationalError",
          "recorded_at": NOW - 3600,
          "first_recorded_at": NOW - 30 * 3600,
          "cycle": 2,
          "readmit_at": NOW + 3600,
          "terminal": False,
          "space": False,
          **fields,
        }
      ],
    },
  )


@pytest.mark.parametrize(
  "age,expected", [(2, "info"), (4, "warn"), (8, "fail")]
)
def test_old_open_tar_is_graded_by_its_age(tree, age, expected):
  root, _archive, daily = tree
  touch(daily / f"{_day(age)}.tar")
  f = _invariant(collect_tree(root), "OPEN-TAR-AGE")
  assert f.severity == expected, f.message
  if expected != "info":
    assert _day(age) in f.message


def test_old_day_that_still_receives_raw_only_warns(tree):
  """A backfill of old days has old open tars on a healthy site."""
  root, archive, daily = tree
  day = _day(20)
  touch(daily / f"{day}.tar")
  _dead_letter(archive, archive / "h1.cluster" / str(_epoch_on(day)), cycle=1)
  f = _invariant(collect_tree(root), "OPEN-TAR-AGE")
  assert f.severity == "warn" and day in f.message


def test_tagged_restored_tars_inside_the_cap_are_not_stuck(tree):
  root, _archive, daily = tree
  for n, age in enumerate((8, 9, 10)):
    tar = touch(daily / f"{_day(age)}.tar")
    if n < 2:
      write_json(
        daily / ".sync_timedb_restored_tars" / f"{_day(age)}.json",
        {"version": 1, "tar_ino": tar.stat().st_ino, "source": "x"},
      )
  facts = collect_tree(root)
  f = _invariant(facts, "OPEN-TAR-AGE")
  assert f.severity == "fail" and _day(10) in f.message
  assert _day(8) not in f.message and _day(9) not in f.message
  marker = daily / ".sync_timedb_restored_tars" / f"{_day(8)}.json"
  write_json(marker, {"version": 1, "tar_ino": 1, "source": "x"})
  f = _invariant(collect_tree(root), "OPEN-TAR-AGE")
  assert _day(8) in f.message, "a stale marker tags nothing"


@pytest.mark.parametrize(
  "hours,expected", [(20, "info"), (30, "warn"), (50, "fail")]
)
def test_append_pending_is_graded_by_its_oldest_dead_letter(
  tree, hours, expected
):
  root, archive, _daily = tree
  raw = touch(archive / "h1.cluster" / str(_epoch_on("2026-11-20")))
  _dead_letter(archive, raw, first_recorded_at=NOW - hours * 3600)
  f = _invariant(collect_tree(root), "APPEND-PENDING-AGE")
  assert f.severity == expected, f.message


def test_queued_append_seen_at_both_tiers_is_graded_from_the_first(tree):
  root, archive, _daily = tree
  raw = archive / "h1.cluster" / str(_epoch_on("2026-11-20"))
  store = archive / ".sync_timedb_job_store.json"
  doc = json.loads(store.read_text())
  doc["lists"]["append"] = doc["pending"]["append"] = [str(raw)]
  write_json(store, doc, mtime=NOW - 30)
  facts = collect_tree(root)
  assert _invariant(facts, "APPEND-PENDING-AGE").severity == "info"
  prev = json.loads(json.dumps(facts))
  prev["collected_at"] = facts["collected_at"] - 30 * 3600
  f = _invariant(facts, "APPEND-PENDING-AGE", prev_facts=prev)
  assert f.severity == "warn" and "2026-11-20" in f.message


@pytest.mark.parametrize(
  "cycles,expected", [(39, "info"), (40, "warn"), (50, "fail")]
)
def test_reverify_cycles_near_the_cap(tree, cycles, expected):
  root, archive, _daily = tree
  write_json(
    archive / ".sync_timedb_day_raw_removal" / "2026-11-20.json",
    {"version": 1, "phase": "verifying", "reverify_cycles": cycles},
  )
  facts = collect_tree(root)
  assert facts["stuck_days"]["reverify_cap"] == 50
  f = _invariant(facts, "REVERIFY-NEAR-CAP")
  assert f.severity == expected, f.message


def test_held_files_carry_what_a_diagnosis_needs(tree):
  root, archive, _daily = tree
  raw = touch(
    archive / "h1.cluster" / str(_epoch_on("2026-11-20")), data=b"x" * 77
  )
  _dead_letter(archive, raw)
  held = archive / "h2.cluster" / str(_epoch_on("2026-11-21"))
  write_json(
    archive / ".sync_timedb_unparsable_raw.json",
    {
      "contract_version": 9,
      "schema_version": 1,
      "entries": [
        {
          "original_path": str(held),
          "failure_class": "code_fault",
          "reason": "dead_letter_exhausted",
          "error_detail": "ValueError",
          "quarantined_at": NOW - 7200,
        },
        {"original_path": "/gone", "failure_class": "parse"},
      ],
    },
  )
  facts = collect_tree(root)
  rows = {r["path"]: r for r in facts["stuck_days"]["held_files"]}
  assert set(rows) == {str(raw), str(held)}
  row = rows[str(raw)]
  assert (row["day"], row["size"], row["source"]) == (
    "2026-11-20",
    77,
    "dead_letter",
  )
  assert (row["reason"], row["attempt"], row["cycle"]) == (
    "OperationalError",
    5,
    2,
  )
  assert row["first_recorded_at"] == NOW - 30 * 3600
  assert rows[str(held)]["failure_class"] == "code_fault"
  assert rows[str(held)]["error_detail"] == "ValueError"

  log = [
    line(1, "ingest", f"ingest fail path={raw} err=OperationalError: first"),
    line(9, "ingest", f"ingest fail path={raw} err=OperationalError: last"),
  ]
  [f] = run("SYNC-HELD-FILES", make_ctx(log, tier="t1", facts=facts))
  assert f.severity == "warn"
  assert "2026-11-20" in f.message and "2026-11-21" in f.message
  listed = {r["path"]: r for r in f.actual}
  assert listed[str(raw)]["last_error_line"].endswith("last")
  assert listed[str(raw)]["held_h"] == pytest.approx(30, abs=0.1)
  assert listed[str(held)]["last_error_line"] is None


@pytest.mark.parametrize(
  "fields", [{"cycle": 1}, {"space": True}, {"owner_day": "2026-11-20"}]
)
def test_first_cooldown_and_parks_are_not_held_files(tree, fields):
  root, archive, _daily = tree
  raw = touch(archive / "h1.cluster" / str(_epoch_on("2026-11-20")))
  _dead_letter(archive, raw, **fields)
  facts = collect_tree(root)
  assert facts["stuck_days"]["held_files"] == []
  assert sev(run("SYNC-HELD-FILES", make_ctx([], tier="t1", facts=facts))) == {
    "info"
  }


def test_stuck_days_is_skipped_without_an_archive_dir(monkeypatch):
  monkeypatch.setattr(
    cf, "_skipped", lambda why: {"skipped": why}, raising=False
  )
  assert "skipped" in cf.collect_stuck_days(None, None, None, 0.0)


def test_smaller_copy_append_is_reported(tmp_path, monkeypatch):
  raw = tmp_path / "h1" / "100"
  raw.parent.mkdir()
  raw.write_bytes(b"x" * 5)
  lines = []
  monkeypatch.setattr(helpers, "_SMALLER_COPY_LOG_STATE", {})
  monkeypatch.setattr(helpers, "log_print", lambda m, **_k: lines.append(m))
  tar = str(tmp_path / "2026-11-01.tar")
  for _ in range(3):
    assert helpers.filter_files_to_add_to_archive(
      [str(raw)], {"h1/100": 9}, archive_path=None
    ) == [str(raw)]
  helpers.filter_files_to_add_to_archive(
    [str(raw)], {"h1/100": 3}, archive_path=tar
  )
  assert len(lines) == 1
  assert "adds a smaller copy" in lines[0]
  assert "raw_size=5 archived_size=9" in lines[0]
  ctx = make_ctx([line(1, "archive-pool", lines[0])], tier="t1")
  assert sev(run("SYNC-APPEND-SMALLER-COPY", ctx)) == {"warn"}


def test_dual_day_with_an_open_manifest_is_reported(tree):
  """A dual day no longer needs ``phase=done`` to count as stuck."""
  root, _archive, daily = tree
  day = _day(5)
  tar = touch(daily / f"{day}.tar")
  touch(daily / f"{day}.tar.zst")
  facts = collect_tree(root)
  prev = json.loads(json.dumps(facts))
  f = _invariant(facts, "TAR-ZST-DUAL", prev_facts=prev)
  assert f.severity == "warn" and day in f.message
  write_json(
    daily / ".sync_timedb_restored_tars" / f"{day}.json",
    {"version": 1, "tar_ino": os.stat(tar).st_ino, "source": "x"},
  )
  facts = collect_tree(root)
  f = _invariant(facts, "TAR-ZST-DUAL", prev_facts=prev)
  assert f.severity == "info", "a tagged restored tar inside the cap"
