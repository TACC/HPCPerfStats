"""H14/N5 removable-raw classify wrappers."""

from __future__ import annotations

from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
  _classify_removable_after_ok,
  classify_removable_raw_paths_for_daily_gz,
  classify_removable_raw_paths_for_open_tar,
  get_tar_member_name,
)


def test_classify_empty_paths_returns_empty():
  assert classify_removable_raw_paths_for_daily_gz("/a.tar.zst", []) == []
  assert classify_removable_raw_paths_for_open_tar("/a.tar", []) == []
  assert _classify_removable_after_ok([], True, {}) == []
  assert _classify_removable_after_ok(["/p"], True, None)[0][1] == (
    "skipped_seal_invalid"
  )
  assert _classify_removable_after_ok(["/p"], False, {"x": 1})[0][1] == (
    "skipped_seal_invalid"
  )


def test_classify_skip_when_validate_fails(monkeypatch):
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.validate_sealed_daily_archive_for_raw_removal",
    lambda *_a, **_k: (False, None),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.validate_open_tar_for_raw_removal",
    lambda *_a, **_k: (False, None),
  )
  paths = ["/raw/h/1"]
  gz = classify_removable_raw_paths_for_daily_gz("/a.tar.zst", paths)
  tar = classify_removable_raw_paths_for_open_tar("/a.tar", paths)
  assert gz == [("/raw/h/1", "skipped_seal_invalid", "seal_validation_failed")]
  assert tar == gz


def test_classify_with_provided_members_open_tar_vs_gz(tmp_path):
  raw = tmp_path / "host" / "1700000000"
  raw.parent.mkdir(parents=True)
  raw.write_bytes(b"abcd")
  path = str(raw)
  member = get_tar_member_name(path)
  members = {member: 4}
  gz = classify_removable_raw_paths_for_daily_gz(
    str(tmp_path / "2026-01-01.tar.zst"),
    [path],
    sealed_members=members,
  )
  tar = classify_removable_raw_paths_for_open_tar(
    str(tmp_path / "2026-01-01.tar"),
    [path],
    open_tar_members=members,
  )
  assert gz == [(path, "verified", "")]
  assert tar == gz


def test_classify_not_in_archive_and_size_mismatch(tmp_path):
  raw = tmp_path / "host" / "1700000001"
  raw.parent.mkdir(parents=True)
  raw.write_bytes(b"abcd")
  path = str(raw)
  member = get_tar_member_name(path)
  missing = classify_removable_raw_paths_for_open_tar(
    str(tmp_path / "x.tar"),
    [path],
    open_tar_members={"other": 4},
  )
  assert missing[0][1] == "skipped_not_in_archive"
  mismatch = classify_removable_raw_paths_for_daily_gz(
    str(tmp_path / "x.tar.zst"),
    [path],
    sealed_members={member: 99},
  )
  assert mismatch[0][1] == "skipped_size_mismatch"


def test_classify_ingest_ready_skip(tmp_path):
  raw = tmp_path / "host" / "1700000002"
  raw.parent.mkdir(parents=True)
  raw.write_bytes(b"x")
  path = str(raw)
  member = get_tar_member_name(path)
  out = classify_removable_raw_paths_for_open_tar(
    str(tmp_path / "x.tar"),
    [path],
    open_tar_members={member: 1},
    ingest_ready_fn=lambda _p: False,
  )
  assert out[0][1] == "skipped_not_head_tail_ingested"
