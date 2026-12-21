"""Archive free-space pressure: appends and restores yield to day close.

With ``sync_archive_space_pressure_free_bytes`` = X set, pressure starts when
the archive filesystem has less than X free and lasts until it has 2X free.
Under pressure nothing grows the disk but a seal and a reflink clone append
that cannot grow the filesystem (open tar or new tar): appends that would
restore a sealed day or copy raw bytes stay parked, every restore (append,
day close, ingest) is refused, and dedupe, union rebuild, salvage and repair
wait. Without pressure restores and appends keep the hard reserve.
"""

from __future__ import annotations

import inspect
import io
import os
import subprocess
import tarfile

import pytest

from hpcperfstats.dbload.lib import (
  conf_parser as cfg,
  sync_timedb_archive_helpers as ah,
  sync_timedb_job_store as jq,
  sync_timedb_queue_orchestrator as qo,
  sync_timedb_space_pressure as sp,
)
from hpcperfstats.dbload.lib.sync_timedb_job_store import SyncTimedbJobStore
from hpcperfstats.tests.sync_timedb_append_reset import reset_append_day_lists

GIB = 1 << 30
TIB = 1 << 40


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
  sp.reset_for_tests()
  monkeypatch.setattr(cfg, "get_sync_archive_min_free_bytes", lambda: GIB)
  # tmp_path is on a reflink filesystem; these tests measure raw-byte
  # (copying) appends. test_append_batch_need_clone_capable covers cloning.
  monkeypatch.setattr(qo.tca, "clone_capable", lambda *_a, **_k: False)
  yield
  sp.reset_for_tests()


@pytest.mark.parametrize(
  ("capable", "expected"),
  [(True, 7 + 3 * qo.tca.CLONE_HEADER_BYTES), (False, 7 + 3 * 1000)],
)
def test_append_batch_need_clone_capable(
  monkeypatch, tmp_path, capable, expected
):
  """A cloned append writes headers, not data: reserve per-member bytes."""
  reset_append_day_lists()
  for i in range(3):
    raw = tmp_path / f"raw{i}"
    raw.write_bytes(b"r" * 1000)
    qo._APPEND_DAY_LISTS.add("2026-09-01", _claim(str(raw)))
  seen = []

  def _capable(tar, sample):
    seen.append((tar, sample))
    return capable

  monkeypatch.setattr(qo.tca, "clone_capable", _capable)
  monkeypatch.setattr(sp, "restore_bytes_estimate", lambda _t: 7)
  _set(monkeypatch, threshold=TIB, free=3 * TIB)
  tar = str(tmp_path / "2026-09-01.tar")
  assert qo._append_batch_need("2026-09-01", tar, 3) == expected
  assert seen == [(tar, str(tmp_path / "raw0"))]
  reset_append_day_lists()


def test_append_batch_need_unknown_day_reserves_raw_bytes(
  monkeypatch, tmp_path
):
  reset_append_day_lists()
  monkeypatch.setattr(sp, "restore_bytes_estimate", lambda _t: 0)
  _set(monkeypatch, threshold=TIB, free=TIB // 2)
  calls = []
  monkeypatch.setattr(
    qo.tca, "clone_capable", lambda *a: calls.append(a) or True
  )
  assert qo._append_batch_need("2026-09-02", str(tmp_path / "x.tar"), 2) == 0
  assert calls == []


def _set(monkeypatch, *, threshold: int, free: int):
  monkeypatch.setattr(
    cfg, "get_sync_archive_space_pressure_free_bytes", lambda: threshold
  )
  monkeypatch.setattr(sp, "_free_bytes", lambda _p: free)


@pytest.mark.parametrize(
  ("raw", "expected"),
  [
    ("0", 0),
    ("", 0),
    ("10737418240", 10737418240),
    ("4T", 4 << 40),
    ("500G", 500 << 30),
    ("1.5t", int(1.5 * (1 << 40))),
    ("64m", 64 << 20),
  ],
)
def test_byte_size_setting_accepts_suffixes(raw, expected):
  assert cfg.parse_byte_size(raw) == expected


def test_default_pressure_threshold_is_one_tib():
  raw = cfg.INI_OPTION_DEFAULTS["sync_archive_space_pressure_free_bytes"]
  assert cfg.parse_byte_size(raw) == 1 << 40


def test_gate_off_never_pressure(monkeypatch):
  _set(monkeypatch, threshold=0, free=0)
  assert not sp.under_pressure("/d")
  assert qo._select_append_day("/d") is sp.ALL_DAYS
  assert sp.census_token("/d") == ""


def test_pressure_starts_below_x_and_ends_at_2x(monkeypatch):
  _set(monkeypatch, threshold=TIB, free=TIB + 1)
  assert not sp.under_pressure("/d")
  _set(monkeypatch, threshold=TIB, free=TIB - 1)
  assert sp.under_pressure("/d")
  _set(monkeypatch, threshold=TIB, free=int(1.9 * TIB))
  assert sp.under_pressure("/d")
  _set(monkeypatch, threshold=TIB, free=2 * TIB)
  assert not sp.under_pressure("/d")


def _statfs(monkeypatch, *, free=None, error=None):
  def disk_usage(_path):
    if error:
      raise error
    return type("U", (), {"free": free})()

  monkeypatch.setattr(sp.shutil, "disk_usage", disk_usage)


def test_statfs_error_is_unknown_not_a_full_disk(monkeypatch, tmp_path):
  """F6: EIO on statfs used to read as 0 free and turn pressure on."""
  monkeypatch.setattr(
    cfg, "get_sync_archive_space_pressure_free_bytes", lambda: TIB
  )
  _statfs(monkeypatch, error=OSError(5, "EIO"))
  assert not sp.under_pressure(str(tmp_path))
  _statfs(monkeypatch, free=TIB // 2)
  assert sp.under_pressure(str(tmp_path))
  _statfs(monkeypatch, error=OSError(5, "EIO"))
  assert sp.under_pressure(str(tmp_path))  # unknown keeps the state
  assert not sp.fits_hard_reserve(str(tmp_path), 1)
  assert "free=unknown" in sp.census_token(str(tmp_path))


def test_missing_archive_dir_is_not_measured_on_a_parent(monkeypatch, tmp_path):
  """F7: a lost mount must not be measured on the filesystem beneath it."""
  missing = tmp_path / "mnt" / "daily"
  assert sp._free_bytes(str(missing / "2026-09-07.tar")) is None
  assert sp._free_bytes(str(missing)) is None
  missing.mkdir(parents=True)
  assert sp._free_bytes(str(missing / "2026-09-07.tar")) > 0


def test_fill_under_pressure_claims_then_submits_every_clone_day(
  monkeypatch, tmp_path
):
  """End to end through _fill_append_slots: copying days wait, clones go."""
  from hpcperfstats.dbload.lib.sync_timedb_append_day_lists import (
    note_day_remainder,
  )

  reset_append_day_lists()
  client = SyncTimedbJobStore("")
  for day in ("2026-09-02", "2026-09-01"):
    raw = tmp_path / f"raw-{day}"
    raw.write_bytes(b"r")
    note_day_remainder("append", day, 1)
    jq.enqueue_list_job(client, kind=jq.JOB_KIND_APPEND, identity=str(raw))
  monkeypatch.setattr(
    qo,
    "daily_tar_path_for_stats_path",
    lambda p, d: f"{d}/{p.rsplit('raw-', 1)[1]}.tar",
  )
  monkeypatch.setattr(qo, "_discover_bg_is_busy", lambda: False)
  monkeypatch.setattr(qo, "cgroup_admit_headroom_ok", lambda _m: True)
  monkeypatch.setattr(qo, "cgroup_admit_file_cache_ok", lambda _m: True)
  monkeypatch.setattr(sp, "restore_bytes_estimate", lambda _t: 0)
  _set(monkeypatch, threshold=TIB, free=TIB // 2)
  submitted = []

  class _Pool:
    def apply_async(self, fn, args):
      submitted.append(args[0][0].rsplit("/", 1)[1])
      return object()

  kwargs = {
    "cap": 4,
    "claims": {},
    "archive_pool": _Pool(),
    "tgz_archive_dir": str(tmp_path),
  }
  qo._fill_append_slots(client, inflight={}, **kwargs)
  qo._fill_append_slots(client, inflight={}, **kwargs)
  assert submitted == []  # copying site: nothing may grow the disk
  monkeypatch.setattr(qo.tca, "clone_capable", lambda *_a, **_k: True)
  qo._fill_append_slots(client, inflight={}, **kwargs)
  assert sorted(submitted) == ["2026-09-01.tar", "2026-09-02.tar"]


def test_hard_reserve_check_leaves_room_for_the_reseal(monkeypatch):
  _set(monkeypatch, threshold=TIB, free=100 * GIB)
  # 100G - (40G restore + 10G raw) - 20G (reseal of the restore) = 30G.
  assert sp.fits_hard_reserve("/d/x.tar", 50 * GIB, restore_need=40 * GIB)
  assert not sp.fits_hard_reserve("/d/x.tar", 90 * GIB, restore_need=60 * GIB)


def test_census_token(monkeypatch):
  _set(monkeypatch, threshold=TIB, free=int(3.2 * TIB))
  assert sp.census_token("/d") == " space=ok free=3.2T pressure_below=1.0T"
  _set(monkeypatch, threshold=4 * TIB, free=int(3.2 * TIB))
  assert sp.census_token("/d") == " space=pressure free=3.2T resume_at=8.0T"


# --- reflink era: only sealed-day restores and copies are gated ----------


def _parked_days(monkeypatch, tmp_path, *, days):
  """Park one raw file per day; ``days`` maps day -> 'open'|'sealed'|'new'."""
  reset_append_day_lists()
  daily = tmp_path / "daily"
  daily.mkdir(exist_ok=True)
  for day, kind in days.items():
    raw = tmp_path / f"raw-{day}"
    raw.write_bytes(b"r" * 100)
    qo._APPEND_DAY_LISTS.add(day, _claim(str(raw)))
    tar = daily / f"{day}.tar"
    if kind == "open":
      tar.write_bytes(b"t" * 10240)
    if kind in ("open", "sealed"):
      (daily / f"{day}.tar.zst").write_bytes(b"z")
  monkeypatch.setattr(
    qo,
    "daily_tar_path_for_stats_path",
    lambda p, d: f"{d}/{p.rsplit('raw-', 1)[1]}.tar",
  )
  monkeypatch.setattr(
    sp,
    "restore_bytes_estimate",
    lambda t: 0 if os.path.isfile(t) or not os.path.isfile(t + ".zst") else GIB,
  )
  return str(daily)


def test_clone_days_append_under_pressure(monkeypatch, tmp_path):
  """Under pressure a clone append to an open tar never waits (cannot grow)."""
  _set(monkeypatch, threshold=TIB, free=TIB // 2)
  monkeypatch.setattr(qo.tca, "clone_capable", lambda *_a, **_k: True)
  daily = _parked_days(
    monkeypatch,
    tmp_path,
    days={"2026-09-01": "open", "2026-09-02": "new", "2026-09-03": "sealed"},
  )
  got = qo._select_append_day(daily)
  assert got == frozenset({"2026-09-01", "2026-09-02"})  # sealed day waits
  reset_append_day_lists()


def test_no_pressure_allows_every_day(monkeypatch, tmp_path):
  _set(monkeypatch, threshold=TIB, free=3 * TIB)
  daily = _parked_days(monkeypatch, tmp_path, days={"2026-09-03": "sealed"})
  assert qo._select_append_day(daily) is sp.ALL_DAYS
  reset_append_day_lists()


def test_append_restore_waits_for_pressure_to_end(monkeypatch, tmp_path):
  _set(monkeypatch, threshold=5 * TIB, free=4 * TIB)
  held = tmp_path / "2026-09-03.tar"
  monkeypatch.setattr(sp, "restore_bytes_estimate", lambda _t: GIB)
  reset_append_day_lists()
  raw = tmp_path / "raw"
  raw.write_bytes(b"r")
  qo._APPEND_DAY_LISTS.add("2026-09-04", _claim(str(raw)))
  tar = str(tmp_path / "2026-09-04.tar")
  assert qo._append_batch_need("2026-09-04", tar, 1) is None
  assert not held.exists()
  _set(monkeypatch, threshold=5 * TIB, free=11 * TIB)
  assert qo._append_batch_need("2026-09-04", tar, 1) == GIB + 1
  reset_append_day_lists()


def _tar_bytes(n: int) -> bytes:
  buf = io.BytesIO()
  with tarfile.open(fileobj=buf, mode="w") as tf:
    info = tarfile.TarInfo("h/1")
    info.size = n
    tf.addfile(info, io.BytesIO(b"a" * n))
  return buf.getvalue()


def test_restore_estimate_reads_zst_frame_content_size(tmp_path):
  raw = _tar_bytes(300000)
  src = tmp_path / "src.tar"
  src.write_bytes(raw)
  zst = tmp_path / "2026-09-07.tar.zst"
  subprocess.run(["zstd", "-q", "-o", str(zst), str(src)], check=True)
  tar = str(tmp_path / "2026-09-07.tar")
  assert sp.restore_bytes_estimate(tar) == len(raw)


def test_restore_estimate_without_content_size_is_conservative(tmp_path):
  raw = _tar_bytes(300000)
  zst = tmp_path / "2026-09-07.tar.zst"
  subprocess.run(["zstd", "-q", "-o", str(zst)], input=raw, check=True)
  est = sp.restore_bytes_estimate(str(tmp_path / "2026-09-07.tar"))
  assert est == zst.stat().st_size * sp.UNKNOWN_RATIO


def test_restore_estimate_zero_when_tar_open_or_nothing_sealed(tmp_path):
  tar = tmp_path / "2026-09-07.tar"
  assert sp.restore_bytes_estimate(str(tar)) == 0
  tar.write_bytes(_tar_bytes(10))
  (tmp_path / "2026-09-07.tar.zst").write_bytes(b"x" * 100)
  assert sp.restore_bytes_estimate(str(tar)) == 0


def _sealed_day(tmp_path):
  tar = tmp_path / "2026-09-07.tar"
  zst = tmp_path / "2026-09-07.tar.zst"
  subprocess.run(
    ["zstd", "-q", "-o", str(zst)], input=_tar_bytes(1000), check=True
  )
  return tar, zst


def test_growth_restore_denied_under_pressure(monkeypatch, tmp_path):
  tar, zst = _sealed_day(tmp_path)
  before = zst.read_bytes()
  _set(monkeypatch, threshold=TIB, free=TIB // 2)
  assert (
    ah.ensure_daily_tar_restored_for_append(str(tar), 1, space_gate="growth")
    is sp.SPACE_DENIED
  )
  assert not tar.exists()
  assert zst.read_bytes() == before


def test_day_close_restore_denied_under_pressure(monkeypatch, tmp_path):
  tar, zst = _sealed_day(tmp_path)
  before = zst.read_bytes()
  _set(monkeypatch, threshold=TIB, free=TIB // 2)
  assert (
    ah.ensure_daily_tar_restored_for_append(str(tar), 1, space_gate="finish")
    is sp.SPACE_DENIED
  )
  assert not tar.exists()
  assert zst.read_bytes() == before
  _set(monkeypatch, threshold=TIB, free=3 * TIB)
  assert ah.ensure_daily_tar_restored_for_append(
    str(tar), 1, space_gate="finish"
  )
  assert tar.stat().st_size > 0


def test_finish_restore_still_keeps_hard_reserve(monkeypatch, tmp_path):
  tar, _zst = _sealed_day(tmp_path)
  _set(monkeypatch, threshold=TIB, free=GIB)
  assert (
    ah.ensure_daily_tar_restored_for_append(str(tar), 1, space_gate="finish")
    is sp.SPACE_DENIED
  )
  assert not tar.exists()


def test_space_gate_is_required():
  """F13: a new caller must choose a mode, not inherit the strictest."""
  param = inspect.signature(ah.ensure_daily_tar_restored_for_append).parameters[
    "space_gate"
  ]
  assert param.default is inspect.Parameter.empty


def test_space_denied_open_tar_restore_is_a_transient_defer(
  monkeypatch, tmp_path
):
  """F13: a denied repair restore is env:ENOSPC, not repair_failed."""
  tar, _zst = _sealed_day(tmp_path)
  _set(monkeypatch, threshold=TIB, free=GIB)
  got = ah.ensure_open_daily_tar_readable(str(tar), caller="test")
  assert (got.readable, got.transient, got.transient_reason) == (
    False,
    True,
    "env:ENOSPC",
  )


def test_space_denied_restore_never_sets_day_skip(monkeypatch, tmp_path):
  """F13: the ingest lookup used to set a sticky open_tar_gnu_tvf_failed."""
  from hpcperfstats.dbload.lib import sync_timedb_archive_members_coord as mc

  tar, zst = _sealed_day(tmp_path)
  _set(monkeypatch, threshold=TIB, free=GIB)
  skipped = []
  monkeypatch.setattr(
    mc, "set_archive_day_ingest_skip", lambda *a, **k: skipped.append(a)
  )
  with pytest.raises(mc.ArchiveMembersStoreUnavailableError) as exc:
    ah._ensure_open_tar_readable_for_ingest_lookup(
      str(tar), caller="ingest_membership", compressed_canonical=str(zst)
    )
  assert not isinstance(exc.value, mc.ArchiveDayIngestSkipError)
  assert "ENOSPC" in str(exc.value)
  assert skipped == []


def test_append_path_restore_is_not_regated(monkeypatch, tmp_path):
  """The append path is gated at dispatch, so its restore is not re-gated."""
  tar, _zst = _sealed_day(tmp_path)
  _set(monkeypatch, threshold=TIB, free=0)
  assert ah.ensure_daily_tar_restored_for_append(str(tar), 1, space_gate="off")
  assert tar.stat().st_size > 0


def _claim(identity: str):
  return jq.ClaimedJob(
    kind=jq.JOB_KIND_APPEND,
    identity=identity,
    owner_token="n:h:b:1",
    deadline=1.0e9,
    score=0.0,
  )


def _submit(
  monkeypatch, tmp_path, days, *, free: int, restore=0, restore_for=None
):
  from hpcperfstats.dbload.lib.sync_timedb_append_day_lists import (
    note_day_remainder,
  )

  reset_append_day_lists()
  for day in days:
    raw = tmp_path / f"raw-{day}"
    raw.write_bytes(b"r" * 1000)
    note_day_remainder("append", day, 1)
    qo._APPEND_DAY_LISTS.add(day, _claim(str(raw)))
  monkeypatch.setattr(
    qo,
    "daily_tar_path_for_stats_path",
    lambda p, d: f"{d}/{p.rsplit('raw-', 1)[1]}.tar",
  )
  monkeypatch.setattr(qo, "_discover_bg_is_busy", lambda: False)
  monkeypatch.setattr(
    sp,
    "restore_bytes_estimate",
    lambda t: (restore_for or {}).get(t.rsplit("/", 1)[1][:10], restore),
  )
  _set(monkeypatch, threshold=TIB, free=free)
  submitted = []

  class _Pool:
    def apply_async(self, fn, args):
      submitted.append(args[0][0])
      return object()

  qo._try_submit_pending_append_days(
    client=SyncTimedbJobStore(""),
    cap=4,
    inflight={},
    claims={},
    archive_pool=_Pool(),
    tgz_archive_dir=str(tmp_path),
    batch_size=4,
    allow_partial=False,
  )
  return [p.rsplit("/", 1)[1] for p in submitted]


def test_submit_without_pressure_feeds_every_day(monkeypatch, tmp_path):
  got = _submit(monkeypatch, tmp_path, ["2026-09-01", "2026-09-02"], free=TIB)
  assert got == ["2026-09-01.tar", "2026-09-02.tar"]


def test_submit_under_pressure_feeds_no_copying_day(monkeypatch, tmp_path):
  got = _submit(
    monkeypatch, tmp_path, ["2026-09-02", "2026-09-01"], free=TIB // 2
  )
  assert got == []
  assert qo._APPEND_DAY_LISTS.peek_len("2026-09-01") == 1
  assert qo._APPEND_DAY_LISTS.peek_len("2026-09-02") == 1


def test_submit_skips_day_whose_restore_breaks_hard_reserve(
  monkeypatch, tmp_path
):
  got = _submit(
    monkeypatch, tmp_path, ["2026-09-01"], free=100 * GIB, restore=90 * GIB
  )
  assert got == []
  assert qo._APPEND_DAY_LISTS.peek_len("2026-09-01") == 1


@pytest.mark.parametrize(
  ("raw", "expected"),
  [("2T", 2 << 40), ("0", 0), ("1 TiB please", 1 << 40), ("", 0)],
)
def test_bad_ini_value_falls_back_to_default(raw, expected):
  """Review #3: a typo must not raise on the append/census/seal threads."""
  assert cfg.space_pressure_bytes_from_ini(raw) == expected


def test_reservations_count_against_the_hard_reserve(monkeypatch):
  """Review #4: concurrent admissions see each other's bytes."""
  _set(monkeypatch, threshold=TIB, free=100 * GIB)
  assert sp.fits_hard_reserve("/d/x.tar", 60 * GIB)
  sp.reserve("/d/y.tar", 50 * GIB)
  assert not sp.fits_hard_reserve("/d/x.tar", 60 * GIB)
  sp.release("/d/y.tar")
  assert sp.reserved_bytes() == 0


def test_submitted_batch_holds_a_reservation(monkeypatch, tmp_path):
  got = _submit(
    monkeypatch, tmp_path, ["2026-09-01"], free=3 * TIB, restore=5 * GIB
  )
  assert got == ["2026-09-01.tar"]
  assert sp.reserved_bytes() == 5 * GIB + 1000


def test_reservation_shrinks_as_its_tar_grows(tmp_path):
  """F9: free already reflects written bytes; do not count them twice."""
  tar = tmp_path / "2026-09-07.tar"
  sp.reserve("k", 1000, tar_path=str(tar))
  assert sp.reserved_bytes() == 1000
  tmp = tmp_path / "2026-09-07.tar.decomp.tmp"
  tmp.write_bytes(b"x" * 300)
  assert sp.reserved_bytes() == 700
  tmp.replace(tar)  # the restore's os.replace keeps the count
  assert sp.reserved_bytes() == 700
  with tar.open("ab") as fh:
    fh.write(b"y" * 900)
  assert sp.reserved_bytes() == 0
  sp.reserve("plain", 50)
  assert sp.reserved_bytes() == 50


def test_reservation_ignores_a_tar_that_shrank(tmp_path):
  tar = tmp_path / "2026-09-07.tar"
  tar.write_bytes(b"x" * 500)
  sp.reserve("k", 100, tar_path=str(tar))
  tar.write_bytes(b"x" * 10)  # e.g. a rollback; never more than reserved
  assert sp.reserved_bytes() == 100


def _one_parked_day(monkeypatch, tmp_path, *, restore):
  reset_append_day_lists()
  raw = tmp_path / "raw-2026-09-01"
  raw.write_bytes(b"r")
  qo._APPEND_DAY_LISTS.add("2026-09-01", _claim(str(raw)))
  monkeypatch.setattr(
    qo,
    "daily_tar_path_for_stats_path",
    lambda p, d: f"{d}/{p.rsplit('raw-', 1)[1]}.tar",
  )
  monkeypatch.setattr(qo, "_discover_bg_is_busy", lambda: False)
  monkeypatch.setattr(sp, "restore_bytes_estimate", lambda _t: restore)
  _set(monkeypatch, threshold=TIB, free=3 * TIB)
  return lambda pool: qo._try_submit_pending_append_days(
    client=SyncTimedbJobStore(""),
    cap=4,
    inflight={},
    claims={},
    archive_pool=pool,
    tgz_archive_dir=str(tmp_path),
    batch_size=1,
    allow_partial=True,
  )


def test_batch_is_reserved_before_the_worker_can_write(monkeypatch, tmp_path):
  submit = _one_parked_day(monkeypatch, tmp_path, restore=GIB)
  at_submit = []

  class _Pool:
    def apply_async(self, fn, args):
      at_submit.append(sp.reserved_bytes())
      return object()

  assert submit(_Pool()) == 1
  assert at_submit == [GIB + 1]


def test_failed_submit_releases_its_reservation(monkeypatch, tmp_path):
  submit = _one_parked_day(monkeypatch, tmp_path, restore=GIB)

  class _Pool:
    def apply_async(self, fn, args):
      raise RuntimeError("pool closed")

  with pytest.raises(RuntimeError):
    submit(_Pool())
  assert sp.reserved_bytes() == 0


def test_parked_raw_sizes_are_read_once(monkeypatch, tmp_path):
  """F10: the gate asked for every parked file's size on every tick."""
  from hpcperfstats.dbload.lib import sync_timedb_append_day_lists as adl

  lists = adl.AppendDayClaimLists()
  for i in range(3):
    raw = tmp_path / f"r{i}"
    raw.write_bytes(b"x" * (i + 1))
    lists.add("2026-09-01", _claim(str(raw)))
  reads = []
  real = adl.os.path.getsize
  monkeypatch.setattr(
    adl.os.path, "getsize", lambda p: reads.append(p) or real(p)
  )
  assert lists.batch_bytes("2026-09-01", 3) == 6
  assert lists.batch_bytes("2026-09-01", 3) == 6
  assert len(reads) == 3
  lists.pop_batch("2026-09-01", 1)
  assert lists.batch_bytes("2026-09-01", 5) == 5
  assert len(reads) == 3
  assert set(lists._sizes) == {str(tmp_path / "r1"), str(tmp_path / "r2")}


def test_append_drain_releases_the_reservation():
  src = inspect.getsource(qo._drain_append_ready)
  assert "space.release(" in src


def test_day_close_restore_holds_a_reservation(monkeypatch, tmp_path):
  tar, _zst = _sealed_day(tmp_path)
  seen = []
  real = ah.decompress_compressed_to_tar

  def spy(*a, **k):
    seen.append(sp.reserved_bytes())
    return real(*a, **k)

  monkeypatch.setattr(ah, "decompress_compressed_to_tar", spy)
  _set(monkeypatch, threshold=TIB, free=3 * TIB)
  assert ah.ensure_daily_tar_restored_for_append(
    str(tar), 1, space_gate="finish"
  )
  assert seen and seen[0] > 0
  assert sp.reserved_bytes() == 0


def test_try_submit_none_means_blocked(monkeypatch, tmp_path):
  """Review #8: None passed in is 'appends wait', not 'compute here'."""
  reset_append_day_lists()
  raw = tmp_path / "raw-2026-09-01"
  raw.write_bytes(b"r")
  qo._APPEND_DAY_LISTS.add("2026-09-01", _claim(str(raw)))
  _set(monkeypatch, threshold=0, free=TIB)

  class _Pool:
    def apply_async(self, fn, args):
      raise AssertionError("submitted while blocked")

  assert (
    qo._try_submit_pending_append_days(
      client=SyncTimedbJobStore(""),
      cap=4,
      inflight={},
      claims={},
      archive_pool=_Pool(),
      tgz_archive_dir=str(tmp_path),
      batch_size=1,
      allow_partial=True,
      allowed_day=None,
    )
    == 0
  )


# --- Freeze under pressure (hpcperfstats01 2026-11-11) ---------------------
# Clearing 2T ended pressure (2X), parallel append restores expanded eight
# sealed days (~1.7T) within hours, and pressure came back with every append
# refused (restore slot busy). Under pressure nothing may grow the disk but a
# seal and a reflink clone append into a tar that already exists.


def _dup_tar(path, sizes):
  with tarfile.open(path, "w") as tf:
    for n in sizes:
      info = tarfile.TarInfo("h/dup")
      info.size = n
      tf.addfile(info, io.BytesIO(b"a" * n))


@pytest.mark.parametrize("mode", ["finish", "growth"])
def test_pressure_refuses_every_day_close_and_ingest_restore(
  monkeypatch, tmp_path, mode
):
  """No restore slot under pressure: day-close (finish) restores wait too."""
  _set(monkeypatch, threshold=TIB, free=TIB // 2)
  monkeypatch.setattr(sp, "restore_bytes_estimate", lambda _t: GIB)
  tar = str(tmp_path / "2026-09-04.tar")
  assert sp.admit_restore(tar, mode) is False
  _set(monkeypatch, threshold=TIB, free=3 * TIB)  # pressure over
  assert sp.admit_restore(tar, mode) is True


def test_pressure_refuses_every_append_restore(monkeypatch, tmp_path):
  _set(monkeypatch, threshold=TIB, free=TIB // 2)
  monkeypatch.setattr(sp, "restore_bytes_estimate", lambda _t: GIB)
  reset_append_day_lists()
  raw = tmp_path / "raw"
  raw.write_bytes(b"r")
  qo._APPEND_DAY_LISTS.add("2026-09-04", _claim(str(raw)))
  tar = str(tmp_path / "2026-09-04.tar")
  assert qo._append_batch_need("2026-09-04", tar, 1) is None
  reset_append_day_lists()


def test_pressure_selects_only_clone_appends_to_existing_tars(
  monkeypatch, tmp_path
):
  """Restore and copying days never get a slot under pressure."""
  _set(monkeypatch, threshold=TIB, free=TIB // 2)
  monkeypatch.setattr(
    qo.tca, "clone_capable", lambda tar, raw: "09-01" in tar or "09-02" in tar
  )
  daily = _parked_days(
    monkeypatch,
    tmp_path,
    days={
      "2026-09-01": "open",  # clone into open tar: allowed
      "2026-09-02": "new",  # clone into a new tar: allowed
      "2026-09-03": "sealed",  # restore: refused
      "2026-09-04": "open",  # copying site: refused
    },
  )
  assert qo._select_append_day(daily) == frozenset({"2026-09-01", "2026-09-02"})
  reset_append_day_lists()


def test_pressure_with_only_gated_days_claims_nothing_new_to_submit(
  monkeypatch, tmp_path
):
  _set(monkeypatch, threshold=TIB, free=TIB // 2)
  daily = _parked_days(monkeypatch, tmp_path, days={"2026-09-03": "sealed"})
  assert qo._select_append_day(daily) == frozenset()
  reset_append_day_lists()


@pytest.mark.parametrize(
  "op",
  [
    "union_rebuild",
    "tar_salvage",
    "restore_corrupt_tar",
    "repair_extract_recreate",
    "dedupe",
  ],
)
def test_pressure_refuses_tar_rewrites_but_not_the_seal(monkeypatch, op):
  monkeypatch.setattr(ah, "free_bytes_for_path", lambda _p: 100 * TIB)
  _set(monkeypatch, threshold=TIB, free=TIB // 2)
  assert ah.archive_space_admit("/d/2026-09-01.tar", GIB, op=op) is False
  assert ah.archive_space_admit("/d/2026-09-01.tar", GIB, op="seal") is True
  _set(monkeypatch, threshold=TIB, free=3 * TIB)
  assert ah.archive_space_admit("/d/2026-09-01.tar", GIB, op=op) is True


def test_pressure_skips_the_dedupe_rewrite(monkeypatch, tmp_path):
  tar = tmp_path / "2026-09-01.tar"
  _dup_tar(tar, [10, 20])
  before = tar.read_bytes()
  _set(monkeypatch, threshold=TIB, free=TIB // 2)
  assert (
    ah.dedupe_tar_keep_largest_file_per_member(str(tar), log_fn=None) is False
  )
  assert tar.read_bytes() == before
  assert not (tmp_path / "2026-09-01.tar.dedupe.tmp").exists()
  _set(monkeypatch, threshold=TIB, free=3 * TIB)
  monkeypatch.setattr(ah, "free_bytes_for_path", lambda _p: 100 * TIB)
  assert ah.dedupe_tar_keep_largest_file_per_member(str(tar), log_fn=None)
  with tarfile.open(tar) as tf:
    assert [m.size for m in tf.getmembers()] == [20]


def test_dedupe_rewrite_keeps_the_hard_reserve(monkeypatch, tmp_path):
  """A duplicate-carrying tar is copied only when the copy fits (A16)."""
  tar = tmp_path / "2026-09-01.tar"
  _dup_tar(tar, [10, 20])
  before = tar.read_bytes()
  _set(monkeypatch, threshold=0, free=0)
  monkeypatch.setattr(ah, "free_bytes_for_path", lambda _p: GIB)  # = reserve
  assert (
    ah.dedupe_tar_keep_largest_file_per_member(str(tar), log_fn=None) is False
  )
  assert tar.read_bytes() == before


def test_pressure_defers_open_tar_repair_without_touching_it(
  monkeypatch, tmp_path
):
  tar = tmp_path / "2026-09-01.tar"
  tar.write_bytes(_tar_bytes(4096)[:2048])  # truncated
  before = tar.read_bytes()
  monkeypatch.setattr(
    ah, "probe_tar_archive_readability", lambda _t: ah.CORRUPT
  )
  for name in (
    "_salvage_open_tar_for_ensure",
    "repair_truncated_daily_tar_in_place",
    "replace_corrupt_tar_from_compressed_backup",
  ):
    monkeypatch.setattr(
      ah, name, lambda *a, _n=name, **k: pytest.fail(f"{_n} under pressure")
    )
  _set(monkeypatch, threshold=TIB, free=TIB // 2)
  got = ah.ensure_open_daily_tar_readable(str(tar), caller="test", log_fn=None)
  assert (got.readable, got.transient, got.transient_reason) == (
    False,
    True,
    "env:ENOSPC",
  )
  assert tar.read_bytes() == before


def test_pressure_off_still_keeps_the_hard_reserve(monkeypatch, tmp_path):
  """Pressure off (X=0) used to admit every append batch unmeasured.

  Only the pressure freeze switches off: a restore-bearing batch still has
  to keep ``sync_archive_min_free_bytes`` net of other reservations.
  """
  reset_append_day_lists()
  raw = tmp_path / "raw"
  raw.write_bytes(b"r")
  qo._APPEND_DAY_LISTS.add("2026-09-05", _claim(str(raw)))
  monkeypatch.setattr(sp, "restore_bytes_estimate", lambda _t: 2 * GIB)
  tar = str(tmp_path / "2026-09-05.tar")
  _set(monkeypatch, threshold=0, free=3 * GIB)
  assert qo._append_batch_need("2026-09-05", tar, 1) is None
  _set(monkeypatch, threshold=0, free=10 * GIB)
  assert qo._append_batch_need("2026-09-05", tar, 1) == 2 * GIB + 1
  sp.reserve("other", 7 * GIB)
  assert qo._append_batch_need("2026-09-05", tar, 1) is None
  reset_append_day_lists()


def test_pressure_off_breach_parks_the_batch_without_submit(
  monkeypatch, tmp_path
):
  submit = _one_parked_day(monkeypatch, tmp_path, restore=4 * GIB)
  _set(monkeypatch, threshold=0, free=5 * GIB)

  class _Pool:
    def apply_async(self, fn, args):
      raise AssertionError("a batch that breaks the reserve is not submitted")

  assert submit(_Pool()) == 0
  assert qo._APPEND_DAY_LISTS.peek_first("2026-09-01") is not None
  assert sp.reserved_bytes() == 0
  reset_append_day_lists()


def _resume_pair(tmp_path, offset, zst_bytes=1000):
  import json

  tar = tmp_path / "2026-09-07.tar"
  zst = tmp_path / "2026-09-07.tar.zst"
  zst.write_bytes(b"z" * zst_bytes)
  partial = tmp_path / "2026-09-07.tar.decomp.tmp"
  partial.write_bytes(b"p" * offset)
  st = zst.stat()
  (tmp_path / "2026-09-07.tar.decomp.resume.json").write_text(
    json.dumps(
      {
        "version": 1,
        "zst": {
          "size": st.st_size,
          "mtime_ns": st.st_mtime_ns,
          "ino": st.st_ino,
        },
        "partial_ino": partial.stat().st_ino,
        "durable_offset": offset,
      }
    )
  )
  return str(tar)


def test_restore_estimate_subtracts_a_resumable_partial(tmp_path, monkeypatch):
  """A resumed restore writes only what its durable prefix lacks."""
  monkeypatch.setattr(sp, "_zst_frame_content_size", lambda _p: 5000)
  tar = _resume_pair(tmp_path, 1200)
  assert sp.restore_bytes_estimate(tar) == 5000 - 1200


def test_restore_estimate_with_a_partial_never_reads_as_no_restore(
  tmp_path, monkeypatch
):
  """The estimate also classifies a batch as a restore (> 0): never 0."""
  monkeypatch.setattr(sp, "_zst_frame_content_size", lambda _p: 1000)
  tar = _resume_pair(tmp_path, 1000)
  assert sp.restore_bytes_estimate(tar) == 1


def test_restore_estimate_ignores_a_partial_without_a_valid_sidecar(
  tmp_path, monkeypatch
):
  monkeypatch.setattr(sp, "_zst_frame_content_size", lambda _p: 5000)
  tar = _resume_pair(tmp_path, 1200)
  (tmp_path / "2026-09-07.tar.decomp.resume.json").write_text("{}")
  assert sp.restore_bytes_estimate(tar) == 5000


def _space_parked_day(monkeypatch, tmp_path, *, pressure: bool):
  """Park one claim of 2026-09-01 behind the space gate, then set pressure.

  Returns the parked raw path. The append remainder counts the claim, so
  only the published space park can release the day's seal-quiet hold.
  """
  got = _submit(monkeypatch, tmp_path, ["2026-09-01"], free=TIB // 2)
  assert got == []
  monkeypatch.setattr(sp, "under_pressure", lambda *_a, **_k: pressure)
  return str(tmp_path / "raw-2026-09-01")


def test_space_gate_publishes_the_claims_it_parks(monkeypatch, tmp_path):
  """The append dispatch reports each day it refused under pressure."""
  _space_parked_day(monkeypatch, tmp_path, pressure=True)
  assert sp.parked_claims("2026-09-01") == 1
  assert sp.parked_claims("2026-09-02") == 0
  monkeypatch.setattr(sp, "under_pressure", lambda *_a, **_k: False)
  assert sp.parked_claims("2026-09-01") == 0
  # A day that gets its batch drops out of the next published map.
  _submit(monkeypatch, tmp_path, ["2026-09-01"], free=3 * TIB)
  monkeypatch.setattr(sp, "under_pressure", lambda *_a, **_k: True)
  assert sp.parked_claims("2026-09-01") == 0
  reset_append_day_lists()


@pytest.mark.parametrize("pressure", [True, False])
def test_space_parked_claims_stop_holding_seal_quiet_only_under_pressure(
  monkeypatch, tmp_path, pressure
):
  """hpcperfstats02 2026-12-21: 68 KB free, every open day logged
  ``seal_quiet_wait reason=append_pending`` because its parked claims held
  the seal, so pressure could never free space. Under pressure a day whose
  only work is space-parked seals; without pressure it still waits.
  """
  from datetime import date

  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr

  monkeypatch.setattr(cfg, "get_sync_seal_quiet_hours", lambda: 24.0)
  _space_parked_day(monkeypatch, tmp_path, pressure=pressure)
  day = date(2026, 9, 1)
  now = jr.day_end_epoch(day) + 48 * 3600
  want = "" if pressure else "append_pending"
  assert jr.day_seal_wait_reason(day, now=now) == want
  assert qo._day_close_append_or_hot_active(
    None, str(tmp_path / "2026-09-01.tar"), str(tmp_path)
  ) is (not pressure)
  reset_append_day_lists()


def test_queued_and_claimed_work_still_holds_the_seal_under_pressure(
  monkeypatch, tmp_path
):
  """Only space-parked claims are released: queued ingest or append work,
  and a live dead letter that is not a space park, keep the day unquiet."""
  from datetime import date

  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr
  from hpcperfstats.dbload.lib.sync_timedb_append_day_lists import (
    note_day_remainder,
  )

  monkeypatch.setattr(cfg, "get_sync_seal_quiet_hours", lambda: 24.0)
  raw = _space_parked_day(monkeypatch, tmp_path, pressure=True)
  day = date(2026, 9, 1)
  now = jr.day_end_epoch(day) + 48 * 3600
  for kind in (jq.JOB_KIND_APPEND, jq.JOB_KIND_INGEST):
    note_day_remainder(kind, "2026-09-01", 1)
    assert jr.day_seal_wait_reason(day, now=now) == "append_pending"
    note_day_remainder(kind, "2026-09-01", -1)
  store = SyncTimedbJobStore(str(tmp_path / "archive"))
  ident = str(tmp_path / str(int(jr.day_end_epoch(day)) - 3600))
  for space_park, want in ((True, ""), (False, "append_pending")):
    jq.upsert_queue_dead_letter(
      store.archive_dir,
      kind=jq.JOB_KIND_INGEST,
      identity=ident,
      attempt=1,
      reason="x",
      space=space_park,
    )
    assert jr.day_seal_wait_reason(day, job_store=store, now=now) == want
    jq.remove_queue_dead_letter(
      store.archive_dir, kind=jq.JOB_KIND_INGEST, identity=ident
    )
  assert qo._space_parked_paths(
    str(tmp_path / "2026-09-01.tar"), store.archive_dir
  ) == frozenset({raw})
  store.close()
  reset_append_day_lists()


def test_seal_with_raw_accepts_space_parked_raw_missing_from_the_tar(
  monkeypatch, tmp_path
):
  """A remaining raw file not in the open tar defers the seal, unless its
  append is parked by the space gate (it stays on disk, outside the seal)."""
  tar = tmp_path / "2026-09-01.tar"
  tar.write_bytes(b"\0" * 1024)
  late = str(tmp_path / "late")
  monkeypatch.setattr(ah, "get_mutable_tar_authority_member_map", lambda _t: {})
  remaining = {str(tar) + ".zst": [late]}
  assert not qo._remaining_raw_all_in_open_tar(None, str(tar), remaining, False)
  assert qo._remaining_raw_all_in_open_tar(
    None, str(tar), remaining, False, parked=frozenset({late})
  )
