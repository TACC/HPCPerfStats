"""Regression tests for archive maintenance hints v2 (debt queue + day phases)."""

import json
import os

from hpcperfstats.dbload.lib.sync_timedb_archive_maint import (
  load_archive_maint_hints,
  maint_hints_path,
)
from hpcperfstats.dbload.lib.sync_timedb_persistence import (
  save_persistence_document,
)


def test_save_and_load_hints_v2_round_trip(tmp_path, monkeypatch):
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_maint.SYNC_ARCHIVE_MAINT_HINTS",
    lambda: True,
  )
  archive_dir = str(tmp_path / "archive")
  os.makedirs(archive_dir, exist_ok=True)
  tar_path = str(tmp_path / "2026-01-01.tar")
  open(tar_path, "wb").close()
  save_persistence_document(
    maint_hints_path(archive_dir),
    "archive_maint_hints",
    {
      "version": 2,
      "host_dirs": {"/host/a": {"mtime": 1, "file_count": 2}},
      "paths": {},
      "validated_days": {},
      "day_phases": {tar_path: "sealed"},
      "debt_queue": [{"kind": "raw_remove", "tar_path": "/tmp/2026-01-01.tar"}],
    },
  )
  loaded = load_archive_maint_hints(archive_dir)
  assert loaded is not None
  assert loaded["version"] == 2
  phase = loaded["day_phases"][tar_path]
  assert phase == "sealed" or phase.get("phase") == "sealed"
  assert loaded["debt_queue"][0]["kind"] == "raw_remove"


def test_load_hints_accepts_schema_version_without_legacy_version_key(
  tmp_path,
  monkeypatch,
):
  """Regression: save_persistence_document pops ``version`` for schema_version.

  load_archive_maint_hints must not reject the on-disk envelope (janitor debt
  restore / day_phases) when only ``schema_version`` is present.
  """
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_maint.SYNC_ARCHIVE_MAINT_HINTS",
    lambda: True,
  )
  archive_dir = str(tmp_path / "archive")
  os.makedirs(archive_dir, exist_ok=True)
  path = maint_hints_path(archive_dir)
  with open(path, "w", encoding="utf-8") as handle:
    json.dump(
      {
        "contract_version": 8,
        "schema_version": 2,
        "host_dirs": {},
        "paths": {},
        "validated_days": {},
        "day_phases": {},
        "debt_queue": [
          {"kind": "raw_remove", "tar_path": "/tmp/2026-01-01.tar"},
          {"kind": "tar_drop", "tar_path": "/tmp/2026-01-02.tar"},
        ],
      },
      handle,
    )
  loaded = load_archive_maint_hints(archive_dir)
  assert loaded is not None
  assert "version" not in json.load(open(path, encoding="utf-8"))
  assert loaded["version"] == 2
  assert loaded["schema_version"] == 2
  assert len(loaded["debt_queue"]) == 2


def test_load_hints_v1_still_supported(tmp_path, monkeypatch):
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_maint.SYNC_ARCHIVE_MAINT_HINTS",
    lambda: True,
  )
  archive_dir = str(tmp_path / "archive")
  os.makedirs(archive_dir, exist_ok=True)
  with open(maint_hints_path(archive_dir), "w", encoding="utf-8") as handle:
    json.dump(
      {
        "version": 1,
        "host_dirs": {},
        "paths": {},
        "validated_days": {},
      },
      handle,
    )
  loaded = load_archive_maint_hints(archive_dir)
  assert loaded is not None
  assert loaded["version"] == 1
