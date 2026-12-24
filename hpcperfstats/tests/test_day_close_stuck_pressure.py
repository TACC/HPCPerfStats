"""Clone appends run on a nearly full disk, after sealed raw is released.

A parked append waited for pressure to end even when it needed 8 KiB, and
below the hard reserve nothing deleted the raw of days already sealed, because
such a day waits for its own parked appends before it may close.
"""

from __future__ import annotations

import os
import threading
from datetime import datetime

import pytest

from hpcperfstats.dbload.lib import (
  conf_parser as cfg,
  sync_timedb_job_store as jq,
  sync_timedb_queue_orchestrator as qo,
  sync_timedb_space_pressure as sp,
  sync_timedb_tar_clone_append as tca,
)
from hpcperfstats.dbload.lib.sync_timedb_job_store import SyncTimedbJobStore
from hpcperfstats.tests.sync_timedb_append_reset import reset_append_day_lists
from hpcperfstats.tests.test_sync_timedb_day_raw_removal import (
  _append_member,
  _make_coordinator,
  _seal_day_segments,
  _two_segments,
  _verified_ready_state,
)

GIB = 1 << 30
RESERVE = 10 * GIB


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
  monkeypatch.setattr(cfg, "get_sync_archive_min_free_bytes", lambda: RESERVE)
  monkeypatch.setattr(sp, "_PARK_FIT_CACHE", {})
  monkeypatch.setattr(qo, "_SPACE_RELEASE_STATE", {"at": None})


def _free(monkeypatch, nbytes):
  monkeypatch.setattr(sp, "_free_bytes", lambda _p: nbytes)


def _parked_append(tmp_path, monkeypatch, *, kind="append", tar="open"):
  daily = tmp_path / "daily"
  daily.mkdir()
  raw = tmp_path / "c101" / "1784549600"
  raw.parent.mkdir()
  raw.write_text("raw")
  path = daily / "2026-07-20.tar"
  if tar == "open":
    path.write_bytes(b"t" * 10240)
  elif tar == "sealed":
    path.with_name(path.name + ".zst").write_bytes(b"zst")
  monkeypatch.setattr(cfg, "get_daily_archive_dir_path", lambda: str(daily))
  monkeypatch.setattr(sp, "under_pressure", lambda *_a: True)
  monkeypatch.setattr(tca, "clone_capable", lambda *_a: True)
  _free(monkeypatch, RESERVE + GIB)
  jq.upsert_queue_dead_letter(
    str(tmp_path),
    kind=kind,
    identity=str(raw),
    attempt=0,
    reason=sp.SPACE_DEFER_REASON,
    space=True,
    now=100.0,
  )
  return raw


def _due(tmp_path):
  return [
    e["identity"]
    for e in jq.due_dead_letter_readmissions(str(tmp_path), now=200.0)
  ]


@pytest.mark.parametrize("tar", ["open", "none"])
def test_parked_clone_append_is_released_during_pressure(
  tmp_path, monkeypatch, tar
):
  raw = _parked_append(tmp_path, monkeypatch, tar=tar)
  assert _due(tmp_path) == [str(raw)]
  assert not jq.dead_letter_blocked(
    str(tmp_path), kind="append", identity=str(raw)
  )


@pytest.mark.parametrize("why", ["restore", "copy", "no_room", "ingest"])
def test_other_parks_wait_for_pressure_to_end(tmp_path, monkeypatch, why):
  _parked_append(
    tmp_path,
    monkeypatch,
    kind="ingest" if why == "ingest" else "append",
    tar="sealed" if why == "restore" else "open",
  )
  if why == "copy":
    monkeypatch.setattr(tca, "clone_capable", lambda *_a: False)
  if why == "no_room":
    _free(monkeypatch, RESERVE // 2)
  assert _due(tmp_path) == []


def test_clone_append_may_use_the_fixed_headroom(monkeypatch):
  _free(monkeypatch, RESERVE - sp.CLONE_APPEND_HEADROOM_BYTES + (1 << 20))
  assert not sp.fits_hard_reserve("/d", 8192)
  assert sp.fits_hard_reserve(
    "/d", 8192, headroom=sp.CLONE_APPEND_HEADROOM_BYTES
  )
  _free(monkeypatch, RESERVE - sp.CLONE_APPEND_HEADROOM_BYTES)
  assert not sp.fits_hard_reserve(
    "/d", 8192, headroom=sp.CLONE_APPEND_HEADROOM_BYTES
  )


def test_headroom_never_empties_a_small_reserve(monkeypatch):
  monkeypatch.setattr(cfg, "get_sync_archive_min_free_bytes", lambda: 1 << 20)
  _free(monkeypatch, 1 << 18)
  assert not sp.fits_hard_reserve(
    "/d", 1, headroom=sp.CLONE_APPEND_HEADROOM_BYTES
  )


@pytest.mark.parametrize("clone", [True, False])
def test_only_clone_batches_get_the_headroom(tmp_path, monkeypatch, clone):
  reset_append_day_lists()
  raw = tmp_path / "raw"
  raw.write_bytes(b"r" * 100)
  qo._APPEND_DAY_LISTS.add(
    "2026-07-20",
    jq.ClaimedJob(
      kind="append",
      identity=str(raw),
      owner_token="n:h:b:1",
      deadline=1.0,
      score=0.0,
    ),
  )
  monkeypatch.setattr(qo.tca, "clone_capable", lambda *_a: clone)
  _free(monkeypatch, RESERVE - GIB // 2)
  need = qo._append_batch_need(
    "2026-07-20", str(tmp_path / "2026-07-20.tar"), 1
  )
  reset_append_day_lists()
  assert need == (tca.CLONE_HEADER_BYTES if clone else None)


def _full_disk(tmp_path, monkeypatch, *, late_raw):
  """A sealed, verified day on a disk below the reserve.

  ``late_raw`` adds a raw file only the open tar holds.
  """
  day = datetime(2026, 7, 20)
  segs = _two_segments(tmp_path, day)
  sealed = segs[:1] if late_raw else segs
  tar_path, zst = _seal_day_segments(tmp_path, sealed, day)
  if late_raw:
    _append_member(tar_path, segs[1])
  coord = _make_coordinator(tmp_path, log_fn=None)
  _verified_ready_state(coord, tar_path, zst, segs)
  monkeypatch.setattr(sp, "under_pressure", lambda *_a: True)
  monkeypatch.setattr(sp, "below_hard_reserve", lambda *_a: True)
  monkeypatch.setattr(
    qo, "_day_removal_coordinator", lambda *_a, **_k: coord, raising=False
  )
  return tar_path, zst, segs


def _release(tmp_path, lines=None):
  store = SyncTimedbJobStore(str(tmp_path))
  try:
    qo._release_sealed_space(
      store,
      str(tmp_path / "daily"),
      log_fn=lambda m, **_k: None if lines is None else lines.append(str(m)),
    )
  finally:
    store.close()


def test_full_disk_releases_sealed_raw_and_its_tar(tmp_path, monkeypatch):
  tar_path, zst, segs = _full_disk(tmp_path, monkeypatch, late_raw=False)
  lines = []
  _release(tmp_path, lines)
  assert not any(seg.exists() for seg in segs)
  assert not os.path.exists(tar_path) and os.path.exists(zst)
  [line] = [ln for ln in lines if "space_release" in ln]
  assert "raw_deleted=2 tars_dropped=1" in line


def test_full_disk_never_touches_unsealed_raw(tmp_path, monkeypatch):
  tar_path, _zst, segs = _full_disk(tmp_path, monkeypatch, late_raw=True)
  _release(tmp_path)
  assert not segs[0].exists() and segs[1].exists()
  assert os.path.exists(tar_path)


def test_release_skips_a_day_its_day_close_holds(tmp_path, monkeypatch):
  _tar, _zst, segs = _full_disk(tmp_path, monkeypatch, late_raw=False)
  monkeypatch.setattr(SyncTimedbJobStore, "inflight_contains", lambda *_a: True)
  _release(tmp_path)
  assert all(seg.exists() for seg in segs)


def test_appends_wait_for_the_release_and_only_when_full(tmp_path, monkeypatch):
  """The pass runs on its own thread; the coordinator never blocks in it."""
  order = []
  full = {"on": False}
  go = threading.Event()
  monkeypatch.setattr(sp, "below_hard_reserve", lambda *_a: full["on"])
  monkeypatch.setattr(qo, "_space_release_thread", None)

  def release(*_a, **k):
    assert k["log_fn"] is qo.log_print, "deletes must be logged"
    go.wait(10)
    order.append("release")

  monkeypatch.setattr(qo, "_release_sealed_space", release)
  monkeypatch.setattr(
    qo,
    "_select_append_day",
    lambda *_a: order.append("select") or frozenset(),
  )
  monkeypatch.setattr(qo, "cgroup_admit_headroom_ok", lambda *_a: True)
  monkeypatch.setattr(qo, "cgroup_admit_file_cache_ok", lambda *_a: True)

  def fill():
    return qo._fill_append_slots(
      SyncTimedbJobStore(""),
      cap=1,
      inflight={},
      claims={},
      archive_pool=None,
      tgz_archive_dir=str(tmp_path),
    )

  fill()
  assert order == ["select"]
  full["on"] = True
  order.clear()
  assert fill() == 0 and fill() == 0
  assert order == [], "no dispatch while the release runs"
  go.set()
  qo._space_release_thread.join(10)
  fill()
  fill()
  assert order == ["release", "select", "select"], "one pass per interval"


@pytest.mark.parametrize(
  "free,expected", [(RESERVE - 1, True), (RESERVE, False), (None, False)]
)
def test_below_hard_reserve(monkeypatch, free, expected):
  _free(monkeypatch, free)
  assert sp.below_hard_reserve("/d") is expected
