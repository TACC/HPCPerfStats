"""The day-close union merge needs only the bytes the open tar lacks.

A merge refused for space used to be logged ``reconcile_merge result=ok``; the
seal guard then refused the seal, the attempts ran out and the day kept its
``.tar`` and ``.tar.zst`` forever. The merge also asked for the size of the
whole day, after digesting both archives.
"""

from __future__ import annotations

import errno
import io
import shutil
import tarfile

import pytest

import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
from hpcperfstats.dbload.lib import (
  sync_timedb_queue_orchestrator as qo,
  sync_timedb_tar_clone_append as tca,
)
from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
  DayCloseYieldError,
)
from hpcperfstats.dbload.lib.sync_timedb_negative_states import (
  negative_state_exit,
)
from hpcperfstats.tests.test_sync_timedb_queue_orchestrator import (
  _drain_one,
  _guard_day,
  _job,
)

pytestmark = pytest.mark.skipif(
  not shutil.which("zstd"), reason="zstd not on PATH"
)

BIG = 300_000


def _write_tar(path, rows):
  with tarfile.open(path, "w") as tf:
    for name, data in rows:
      info = tarfile.TarInfo(name)
      info.size = len(data)
      tf.addfile(info, io.BytesIO(data))


def _day(tmp_path, zst_rows, tar_rows):
  tar = tmp_path / "2023-07-01.tar"
  zst = tmp_path / "2023-07-01.tar.zst"
  _write_tar(tar, zst_rows)
  helpers.atomic_seal_tar_to_zst(
    str(tar), str(zst), 1, 3, keep_uncompressed_tar=True, log_fn=None
  )
  _write_tar(tar, tar_rows)
  return tar, zst


def _divergent_day(tmp_path):
  """The tar lacks ``h/z`` and holds ``h/a`` smaller than the zst."""
  return _day(
    tmp_path,
    [("h/a", b"A" * 30), ("h/z", b"zz")],
    [("h/a", b"A" * 10), ("h/b", b"b" * BIG)],
  )


def _reconcile(tar, lines=None):
  return helpers.reconcile_open_tar_with_sealed_zst(
    str(tar),
    zstd_threads=1,
    compress_level=3,
    remaining_raw_by_gz={},
    log_fn=None if lines is None else lambda m, **_k: lines.append(m),
    tgz_archive_dir=str(tar.parent),
    keep_uncompressed_tar=True,
    defer_seal=True,
  )


def _rows(tar):
  with tarfile.open(tar) as tf:
    return [(m.name, tf.extractfile(m).read()) for m in tf.getmembers()]


def _leftovers(tmp_path):
  return [
    p.name
    for p in tmp_path.iterdir()
    if p.name.startswith("hps_union") or p.suffix == ".tmp"
  ]


def test_merge_appends_only_what_the_tar_lacks(tmp_path):
  tar, _zst = _divergent_day(tmp_path)
  before = _rows(tar)
  inode = tar.stat().st_ino
  result = _reconcile(tar)
  assert result.success and result.action == "merge_and_seal"
  assert tar.stat().st_ino == inode, "the tar must be appended, not rewritten"
  after = _rows(tar)
  assert after[: len(before)] == before
  assert sorted(after[len(before) :]) == [("h/a", b"A" * 30), ("h/z", b"zz")]
  assert result.expected_members == {"h/a": 30, "h/z": 2, "h/b": BIG}
  assert _leftovers(tmp_path) == []


def test_merge_admission_asks_for_the_missing_bytes_only(tmp_path, monkeypatch):
  tar, _zst = _divergent_day(tmp_path)
  asked = []

  def admit(_path, need, *, op, log_fn=None):
    asked.append((op, need))
    return True

  monkeypatch.setattr(helpers, "archive_space_admit", admit)
  assert _reconcile(tar).success
  assert len(asked) == 1
  op, need = asked[0]
  assert op == "union_extract"
  assert 32 <= need < BIG


def test_refused_merge_yields_before_reading_either_archive(
  tmp_path, monkeypatch
):
  tar, zst = _divergent_day(tmp_path)
  before = tar.read_bytes(), zst.read_bytes()
  monkeypatch.setattr(helpers, "archive_space_admit", lambda *_a, **_k: False)

  def no_read(*_a, **_k):
    raise AssertionError("archive read before the space admission")

  monkeypatch.setattr(helpers, "stream_archive_member_digests", no_read)
  monkeypatch.setattr(helpers, "_extract_member_copies", no_read)
  with pytest.raises(DayCloseYieldError) as caught:
    _reconcile(tar)
  assert caught.value.reason == "env:ENOSPC"
  assert (tar.read_bytes(), zst.read_bytes()) == before


def test_full_disk_during_the_merge_append_rolls_back_and_raises(
  tmp_path, monkeypatch
):
  tar, _zst = _divergent_day(tmp_path)
  before = _rows(tar)

  def full(*_a, **_k):
    raise OSError(errno.ENOSPC, "No space left on device")

  monkeypatch.setattr(tca, "_write_members", full)
  with pytest.raises(OSError) as caught:
    _reconcile(tar)
  assert caught.value.errno == errno.ENOSPC
  assert _rows(tar) == before
  assert _leftovers(tmp_path) == []


def test_full_disk_during_the_extract_is_a_space_error(tmp_path, monkeypatch):
  tar, _zst = _divergent_day(tmp_path)

  def tar_hits_enospc(_src, _names, _out, stderr_path, **_k):
    with open(stderr_path, "w") as fh:
      fh.write("tar: h/z: Cannot write: No space left on device\n")
    return False

  monkeypatch.setattr(helpers, "_gnu_tar_extract_members", tar_hits_enospc)
  with pytest.raises(OSError) as caught:
    _reconcile(tar)
  assert caught.value.errno == errno.ENOSPC
  assert _leftovers(tmp_path) == []


def test_tar_changed_during_the_extract_yields(tmp_path, monkeypatch):
  tar, _zst = _divergent_day(tmp_path)
  real = helpers._extract_member_copies

  def append_meanwhile(*args, **kwargs):
    out = real(*args, **kwargs)
    with tarfile.open(tar, "a") as tf:
      info = tarfile.TarInfo("h/z")
      info.size = 9
      tf.addfile(info, io.BytesIO(b"z" * 9))
    return out

  monkeypatch.setattr(helpers, "_extract_member_copies", append_meanwhile)
  with pytest.raises(DayCloseYieldError) as caught:
    _reconcile(tar)
  assert caught.value.reason == "source_changed"
  assert _rows(tar)[-1] == ("h/z", b"z" * 9)


def test_failed_member_read_of_the_open_tar_merges_nothing(
  tmp_path, monkeypatch
):
  """An empty listing of a big tar is a failed read, not an empty tar."""
  tar, _zst = _divergent_day(tmp_path)
  before = tar.read_bytes()
  monkeypatch.setattr(
    helpers, "get_mutable_tar_authority_member_map", lambda _p: {}
  )
  with pytest.raises(DayCloseYieldError) as caught:
    helpers.rebuild_daily_tar_member_union_in_place(
      str(tar), str(tar) + ".zst", {"h/z": 2}, log_fn=None
    )
  assert caught.value.reason == "open_tar_members_unavailable"
  assert tar.read_bytes() == before


def test_corrupt_zst_member_read_is_merge_failed(tmp_path, monkeypatch):
  tar, _zst = _divergent_day(tmp_path)
  before = _rows(tar)
  monkeypatch.setattr(
    helpers, "_gnu_tar_extract_members", lambda *_a, **_k: False
  )
  result = _reconcile(tar)
  assert not result.success and result.reason == "merge_failed"
  assert _rows(tar) == before


def test_merged_tar_with_repeated_names_seals_the_largest_copies(tmp_path):
  tar, zst = _divergent_day(tmp_path)
  assert _reconcile(tar).success
  out = helpers.atomic_seal_tar_to_zst(
    str(tar), str(zst), 1, 3, keep_uncompressed_tar=True, log_fn=None
  )
  assert out == {"h/a": 30, "h/b": BIG, "h/z": 2}


def test_merge_finds_the_larger_copy_stored_before_a_smaller_one(tmp_path):
  """A plain extract leaves only the later copy of a repeated name."""
  tar, _zst = _day(
    tmp_path,
    [("h/a", b"L" * 30), ("h/a", b"s" * 5), ("h/z", b"zz")],
    [("h/b", b"b" * 50)],
  )
  assert _reconcile(tar).success
  rows = _rows(tar)
  assert ("h/a", b"L" * 30) in rows and ("h/z", b"zz") in rows
  assert ("h/a", b"s" * 5) not in rows
  assert _leftovers(tmp_path) == []


def test_day_close_yields_when_the_merge_is_refused(tmp_path, monkeypatch):
  qo._SEAL_GUARD_MERGE_DUE.clear()
  daily, tar, calls = _guard_day(tmp_path, monkeypatch)
  before = tar.read_bytes()
  monkeypatch.setattr(helpers, "archive_space_admit", lambda *_a, **_k: False)
  lines = []
  assert _job(daily, tmp_path, lines) == "yielded", lines
  assert calls["reconcile"] == 1
  exits = [ln for ln in lines if "stage_exit" in ln and "reconcile_merge" in ln]
  assert len(exits) == 1
  assert "result=yielded reason=env:ENOSPC" in exits[0]
  assert tar.read_bytes() == before


def test_day_close_never_reports_a_failed_merge_as_ok(tmp_path, monkeypatch):
  qo._SEAL_GUARD_MERGE_DUE.clear()
  daily, _tar, _calls = _guard_day(tmp_path, monkeypatch)
  monkeypatch.setattr(
    helpers, "_gnu_tar_extract_members", lambda *_a, **_k: False
  )
  lines = []
  assert _job(daily, tmp_path, lines) == "reconcile_merge_failed", lines
  exits = [ln for ln in lines if "stage_exit" in ln and "reconcile_merge" in ln]
  assert len(exits) == 1 and "result=fail reason=merge_failed" in exits[0]
  assert any(
    ln.startswith("ERROR: queue_orchestrator day_close merge_failed day=")
    for ln in lines
  )
  assert not any("stage=seal" in ln for ln in lines)


def test_failed_merge_requeues_without_an_attempt_bump(tmp_path, monkeypatch):
  seen, tracker, ident = _drain_one(
    tmp_path, monkeypatch, "reconcile_merge_failed"
  )
  assert seen == ["requeue"]
  assert tracker.yield_backoff_active(ident)
  assert (
    negative_state_exit("day_close_outcome", "reconcile_merge_failed")
    == "env_requeue"
  )
