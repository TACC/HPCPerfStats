"""Under space pressure a proven tar goes even while covered raw waits.

Raw already inside the ``.tar.zst`` stays on disk until its samples are proven
in the DB. That kept the day's whole open tar, on a disk with no room left for
the ingest that would finish the proof.
"""

from __future__ import annotations

import os
import tarfile
from datetime import datetime

import pytest

import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
from hpcperfstats.dbload.lib import (
  sync_timedb_day_raw_removal as drr,
  sync_timedb_queue_orchestrator as qo,
  sync_timedb_space_pressure as sp,
)
from hpcperfstats.tests.test_sync_timedb_day_raw_removal import (
  _append_member,
  _make_coordinator,
  _seal_day_segments,
  _two_segments,
)

DAY = datetime(2026, 8, 20)


def _waiting_day(tmp_path, monkeypatch, *, pressure, sealed=2):
  """Two raw files in the tar, ``sealed`` of them in the zst, none in the DB."""
  monkeypatch.setattr(sp, "under_pressure", lambda *_a: pressure)
  segs = _two_segments(tmp_path, DAY)
  tar_path, zst = _seal_day_segments(tmp_path, segs[:sealed], DAY)
  for seg in segs[sealed:]:
    _append_member(tar_path, seg)
  coord = _make_coordinator(
    tmp_path, ingest_ready_fn=lambda _p: False, log_fn=None
  )
  coord._get_or_create_day(tar_path)._verify_body()
  assert coord.apply_batch_delete(tar_path) == 0
  return coord, tar_path, zst, segs


def test_pressure_drops_a_tar_whose_raw_is_all_sealed(tmp_path, monkeypatch):
  coord, tar_path, zst, segs = _waiting_day(
    tmp_path, monkeypatch, pressure=True
  )
  assert coord.try_finish_tar_drop_if_ready(tar_path)
  assert not os.path.exists(tar_path) and os.path.exists(zst)
  assert all(seg.is_file() for seg in segs), "the DB gate still owns the raw"
  assert coord.phase(tar_path) != drr.PHASE_DONE


def test_without_pressure_the_tar_waits_for_the_raw(tmp_path, monkeypatch):
  coord, tar_path, _zst, _segs = _waiting_day(
    tmp_path, monkeypatch, pressure=False
  )
  assert not coord.try_finish_tar_drop_if_ready(tar_path)
  assert os.path.exists(tar_path)


def test_raw_missing_from_the_zst_keeps_the_tar(tmp_path, monkeypatch):
  coord, tar_path, _zst, _segs = _waiting_day(
    tmp_path, monkeypatch, pressure=True, sealed=1
  )
  assert not coord.try_finish_tar_drop_if_ready(tar_path)
  assert os.path.exists(tar_path)


def test_raw_grown_past_its_sealed_copy_keeps_the_tar(tmp_path, monkeypatch):
  coord, tar_path, _zst, segs = _waiting_day(
    tmp_path, monkeypatch, pressure=True
  )
  with open(segs[0], "a") as fh:
    fh.write("one more line\n")
  assert not coord.try_finish_tar_drop_if_ready(tar_path)
  assert os.path.exists(tar_path)


def test_no_valid_sealed_map_keeps_the_tar(tmp_path, monkeypatch):
  coord, tar_path, _zst, _segs = _waiting_day(
    tmp_path, monkeypatch, pressure=True
  )
  monkeypatch.setattr(drr, "sealed_members_lookup", lambda *_a, **_k: None)
  assert not coord.try_finish_tar_drop_if_ready(tar_path)
  assert os.path.exists(tar_path)


@pytest.mark.parametrize("pressure", [True, False])
def test_tar_changed_after_its_validation_is_kept(
  tmp_path, monkeypatch, pressure
):
  """The drop re-checks the validated tar's identity under the write lock."""
  coord, tar_path, _zst, segs = _waiting_day(
    tmp_path, monkeypatch, pressure=pressure
  )
  if not pressure:
    for seg in segs:
      seg.unlink()
  real = helpers._iter_archive_validation_results_stream

  def append_after(*args, **kwargs):
    for row in real(*args, **kwargs):
      extra = tmp_path / "late"
      extra.write_text("late")
      with tarfile.open(tar_path, "a") as tf:
        tf.add(str(extra), arcname="n/late")
      yield row

  monkeypatch.setattr(
    helpers, "_iter_archive_validation_results_stream", append_after
  )
  coord.try_finish_tar_drop_if_ready(tar_path)
  assert os.path.exists(tar_path)


def test_journal_recovery_never_hides_a_committed_append(tmp_path, monkeypatch):
  """One append commits and the next is killed while the drop validates."""
  coord, tar_path, _zst, segs = _waiting_day(
    tmp_path, monkeypatch, pressure=False
  )
  for seg in segs:
    seg.unlink()
  real = helpers.recover_interrupted_append
  validated = []
  real_validate = helpers._iter_archive_validation_results_stream

  def validate(*args, **kwargs):
    for row in real_validate(*args, **kwargs):
      extra = tmp_path / "late"
      extra.write_text("late")
      with tarfile.open(tar_path, "a") as tf:
        tf.add(str(extra), arcname="n/late")
      validated.append(1)
      yield row

  monkeypatch.setattr(
    helpers, "_iter_archive_validation_results_stream", validate
  )
  monkeypatch.setattr(
    helpers,
    "recover_interrupted_append",
    lambda *a, **k: "recovered" if validated else real(*a, **k),
  )
  coord.try_finish_tar_drop_if_ready(tar_path)
  with tarfile.open(tar_path) as tf:
    assert "n/late" in tf.getnames()


@pytest.mark.parametrize("pressure", [True, False])
def test_day_close_offers_the_drop_under_pressure(
  tmp_path, monkeypatch, pressure
):
  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr

  coord, tar_path, zst, segs = _waiting_day(
    tmp_path, monkeypatch, pressure=pressure
  )
  monkeypatch.setattr(jr, "day_close_is_complete", lambda *_a, **_k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *_a, **_k: "")
  monkeypatch.setattr(drr, "DayRawRemovalCoordinator", lambda **_k: coord)
  monkeypatch.setattr(
    qo, "_day_close_append_or_hot_active", lambda *_a, **_k: False
  )
  lines = []
  outcome = qo._run_day_close_job(
    "2026-08-20",
    tgz_archive_dir=str(tmp_path / "daily"),
    archive_data_dir=str(tmp_path),
    log_fn=lambda m, **_k: lines.append(str(m)),
  )
  drops = [ln for ln in lines if "stage=tar_drop" in ln and "exit" in ln]
  assert os.path.exists(tar_path) is not pressure, lines
  assert os.path.exists(zst) and all(seg.is_file() for seg in segs)
  assert outcome != "complete"
  if pressure:
    assert "result=ok reason=raw_sealed_under_pressure" in drops[0]
