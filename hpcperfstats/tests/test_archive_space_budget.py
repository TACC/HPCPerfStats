"""One space budget for the archive filesystem (archive-space-budget plan).

hpcperfstats02 filled its 110 TB archive filesystem twice: no writer saw the
others' reservations, the pressure line was a fixed 1T, the first seal asked
for tar/3 when days compress about 15x, and restored past-day tars (about
16 TB of unshared bytes) piled up. These tests pin the tier model, the
shared reservation ledger, the measured first-seal estimate, the
restored-tar cap and marker, and the byte ledger.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
from types import SimpleNamespace

import pytest

from hpcperfstats.dbload.lib import (
  archive_space_budget as asb,
  conf_parser as cfg,
  sync_timedb_archive_helpers as ah,
  sync_timedb_sealed_member_map as smm,
  sync_timedb_space_pressure as sp,
)

GIB = 1 << 30
TIB = 1 << 40
TB = 10**12


@pytest.fixture(autouse=True)
def _reset():
  sp.reset_for_tests()
  asb.reset_for_tests()
  yield
  sp.reset_for_tests()
  asb.reset_for_tests()


def test_tiers_for_110_tb_at_2_tb_per_day():
  """User decision 2026-12-23 example: 5% of 110 TB beats 2 days of 2 TB/day inflow."""
  t = asb.compute_tiers(110 * TB, 5, 2 * TB, 10 * GIB)
  assert t.pressure_line == 5_500_000_000_000
  assert t.resume == 11_000_000_000_000
  assert t.listend_floor == 3_300_000_000_000
  assert t.listend_resume == 4_300_000_000_000  # floor + half a day
  assert t.broker_limit == 1_100_000_000_000
  assert t.hard_reserve == 10 * GIB


@pytest.mark.parametrize("inflow", [None, 0.1 * TB, 2 * TB, 6 * TB])
def test_listend_resume_leaves_room_for_the_drain_burst(inflow):
  """A pause builds a backlog that arrives at once: a resume level that close
  to the floor pauses again (review finding, 0.55 TB against 2 TB/day)."""
  t = asb.compute_tiers(110 * TB, 5, inflow, 10 * GIB)
  burst = asb.LISTEND_RESUME_INFLOW_DAYS * (inflow or 0)
  assert t.listend_resume - t.listend_floor >= round(burst) - 1
  assert t.listend_floor < t.listend_resume < t.pressure_line


def test_inflow_raises_the_pressure_line_and_broker_floor():
  t = asb.compute_tiers(20 * TB, 5, 2 * TB, 0)
  assert t.pressure_line == 4 * TB  # 2 days of inflow > 1 TB
  assert t.broker_limit == 800_000_000_000  # 0.2 x 4 TB > 6 h of inflow
  slow = asb.compute_tiers(1 * TB, 5, 4 * TB, 0)
  assert slow.broker_limit == max(int(0.2 * slow.pressure_line), TB)


@pytest.mark.parametrize("size", [200 * 10**9, 2 * TB, 110 * TB])
@pytest.mark.parametrize("inflow", [None, 0.5 * TB, 5 * TB])
@pytest.mark.parametrize("headroom", [0, 300 * GIB])
def test_tier_order_is_clamped_and_resume_reachable(size, inflow, headroom):
  """User decision 2026-12-23: hard reserve + reclaim headroom < broker < listend
  floor < listend resume < line < resume <= size, on small and large
  filesystems; 5% of 200 GB sits below the 10 GiB hard reserve."""
  t = asb.compute_tiers(size, 5, inflow, 10 * GIB, reclaim_headroom=headroom)
  assert (
    t.hard_reserve + headroom
    < t.broker_limit
    < t.listend_floor
    < t.listend_resume
    < t.pressure_line
    < t.resume
  )
  step = max(asb.TIER_MIN_STEP_BYTES, asb.TIER_STEP_FRACTION * size)
  assert t.resume <= max(size, t.pressure_line + step)


def test_tiers_reads_ini_inflow_and_reclaim_headroom(monkeypatch, tmp_path):
  monkeypatch.setattr(cfg, "get_archive_space_low_pct", lambda: 5.0)
  monkeypatch.setattr(cfg, "get_archive_dir_path", lambda: str(tmp_path))
  monkeypatch.setattr(cfg, "get_sync_archive_min_free_bytes", lambda: GIB)
  usage = SimpleNamespace(total=110 * TB, used=0, free=50 * TB)
  monkeypatch.setattr(asb.shutil, "disk_usage", lambda _p: usage)
  assert asb.tiers(str(tmp_path)).pressure_line == 5_500_000_000_000
  asb.record_inflow_sample(str(tmp_path), 4 * TB)
  asb.reset_for_tests()
  t = asb.tiers(str(tmp_path))
  assert (t.pressure_line, t.inflow_per_day) == (8 * TB, 4 * TB)
  asb.record_reclaim_headroom(str(tmp_path), 2 * TB)
  asb.record_inflow_sample(str(tmp_path), 4 * TB)  # keeps the headroom
  asb.reset_for_tests()
  assert asb.tiers(str(tmp_path)).broker_limit > GIB + 2 * TB


def test_inflow_is_the_mean_of_hourly_samples_within_seven_days(tmp_path):
  d = str(tmp_path)
  asb.record_inflow_sample(d, 1 * TB, now=0.0)
  asb.record_inflow_sample(d, 9 * TB, now=1.0)  # same hour: replaces
  asb.record_inflow_sample(d, 3 * TB, now=7200.0)
  assert asb.inflow_per_day(d, now=7200.0) == 6 * TB
  late = 7200.0 + asb.INFLOW_WINDOW_S
  asb.record_inflow_sample(d, 2 * TB, now=late)
  asb.reset_for_tests()
  assert asb.inflow_per_day(d, now=late) == 2 * TB


def test_raw_walk_buckets_and_recent_bytes():
  now = 100 * asb.DAY_S
  recs = [
    SimpleNamespace(size=10, mtime=now - 60),
    SimpleNamespace(size=20, mtime=now - 1.5 * asb.DAY_S),
    SimpleNamespace(size=40, mtime=now - 10 * asb.DAY_S),
    SimpleNamespace(size=80, mtime=now - 40 * asb.DAY_S),
  ]
  n, buckets, recent = asb.summarize_raw_records(recs, now=now)
  assert (n, recent) == (4, 10)
  assert buckets == {
    "raw_lt1d": 10,
    "raw_1_2d": 20,
    "raw_2_7d": 0,
    "raw_7_30d": 40,
    "raw_gt30d": 80,
  }


def test_listend_pause_has_hysteresis(monkeypatch):
  t = asb.compute_tiers(100 * TB, 5, None, 0)  # floor 3 TB, resume 3.5 TB
  monkeypatch.setattr(asb, "tiers", lambda _p: t)
  for free, paused, want in (
    (3_100_000_000_000, False, False),
    (2_900_000_000_000, False, True),
    (3_400_000_000_000, True, True),
    (3_600_000_000_000, True, False),
  ):
    monkeypatch.setattr(asb, "free_bytes", lambda _p, f=free: f)
    assert asb.listend_should_pause("/a", paused) is want
  monkeypatch.setattr(asb, "free_bytes", lambda _p: None)
  assert asb.listend_should_pause("/a", True) is False


def test_pressure_measures_the_raw_archive_filesystem_too(monkeypatch):
  """The raw archive on its own filesystem enters pressure by its own size."""
  monkeypatch.setattr(asb, "pressure_paths", lambda _p="": ["/daily", "/raw"])
  lines = {"/daily": 10 * TB, "/raw": 2 * TB}
  free = {"/daily": 50 * TB, "/raw": 1 * TB}
  monkeypatch.setattr(
    asb,
    "tiers",
    lambda p: asb.Tiers(100 * TB, lines[p], 2 * lines[p], 0, 0, 0, 0, None),
  )
  monkeypatch.setattr(sp, "_free_bytes", lambda p: free[p])
  assert sp.under_pressure("/daily") is True
  free["/raw"] = 3 * TB  # above its line, below its resume (4 TB)
  assert sp.under_pressure("/daily") is True
  free["/raw"] = 4 * TB
  assert sp.under_pressure("/daily") is False


def _reserve_setup(monkeypatch, *, free: int):
  monkeypatch.setattr(ah, "free_bytes_for_path", lambda _p: free)
  monkeypatch.setattr(cfg, "get_sync_archive_min_free_bytes", lambda: GIB)


def test_two_concurrent_seals_share_one_reservation_ledger(monkeypatch):
  """Two seals each fit the free space alone; only one may hold it."""
  _reserve_setup(monkeypatch, free=GIB + 100 * GIB)
  with ah.archive_space_reserved(
    "/d/2026-09-01.tar", 60 * GIB, op="seal", log_fn=None
  ) as first:
    assert first is True
    assert sp.reserved_bytes() == 60 * GIB
    with ah.archive_space_reserved(
      "/d/2026-09-02.tar", 60 * GIB, op="seal", log_fn=None
    ) as second:
      assert second is False
  assert sp.reserved_bytes() == 0
  with ah.archive_space_reserved(
    "/d/2026-09-02.tar", 60 * GIB, op="seal", log_fn=None
  ) as again:
    assert again is True


def test_reservation_check_and_hold_are_atomic_across_threads(monkeypatch):
  _reserve_setup(monkeypatch, free=GIB + 100 * GIB)
  gate = threading.Barrier(2)
  release = threading.Event()
  results = []

  def seal(day):
    gate.wait()
    with ah.archive_space_reserved(
      f"/d/{day}.tar", 60 * GIB, op="seal", log_fn=None
    ) as ok:
      results.append(ok)
      release.wait(5)

  threads = [
    threading.Thread(target=seal, args=(d,)) for d in ("2026-09-01", "x")
  ]
  for th in threads:
    th.start()
  while len(results) < 2:
    pass
  release.set()
  for th in threads:
    th.join()
  assert sorted(results) == [False, True]


def test_reservation_is_released_when_the_operation_raises(monkeypatch):
  _reserve_setup(monkeypatch, free=100 * TIB)
  with pytest.raises(RuntimeError):
    with ah.archive_space_reserved("/d/x.tar", GIB, op="dedupe", log_fn=None):
      raise RuntimeError("boom")
  assert sp.reserved_bytes() == 0


def test_admit_counts_append_and_restore_reservations(monkeypatch):
  """archive_space_admit used to ignore fits_hard_reserve's ledger."""
  _reserve_setup(monkeypatch, free=GIB + 100 * GIB)
  sp.reserve("/d/2026-09-03.tar", 80 * GIB)
  assert ah.archive_space_admit("/d/x.tar", 30 * GIB, op="seal") is False
  sp.release("/d/2026-09-03.tar")
  assert ah.archive_space_admit("/d/x.tar", 30 * GIB, op="seal") is True


def _sealed_map(daily, day, *, zst_bytes, tar_bytes):
  zst = daily / f"{day}.tar.zst"
  zst.write_bytes(b"z" * zst_bytes)
  assert smm.write_sealed_member_map(
    str(zst), {f"h/{day}": tar_bytes}, source="seal"
  )


def test_first_seal_uses_the_sites_measured_ratio(tmp_path):
  """A first seal asks for tar x median(zst/tar) x 2, not tar / 3."""
  for day, z in (("2026-01-01", 10), ("2026-01-02", 20), ("2026-01-03", 40)):
    _sealed_map(tmp_path, day, zst_bytes=z, tar_bytes=300)
  assert smm.site_zst_tar_ratio(str(tmp_path)) == pytest.approx(20 / 300)
  tar = tmp_path / "2026-01-09.tar"
  tar.write_bytes(b"t" * 9000)
  need = ah._seal_admission_need(str(tar), f"{tar}.zst", None)
  assert need == 1200  # 9000 x 20/300 x SEAL_RATIO_MARGIN
  assert need < 9000 // ah.SEAL_OUTPUT_FRACTION


def test_first_seal_estimate_capped_at_tar_over_three(tmp_path):
  _sealed_map(tmp_path, "2026-01-01", zst_bytes=80, tar_bytes=300)
  tar = tmp_path / "2026-01-09.tar"
  tar.write_bytes(b"t" * 9000)
  assert ah._seal_admission_need(str(tar), f"{tar}.zst", None) == 3000


def test_first_seal_estimate_never_below_the_measured_ratio(tmp_path):
  """User decision 2026-12-23: a poorly compressing site (ratio above 1/3) asks for at
  least tar x ratio, never the tar / 3 cap below it."""
  _sealed_map(tmp_path, "2026-01-01", zst_bytes=150, tar_bytes=300)
  tar = tmp_path / "2026-01-09.tar"
  tar.write_bytes(b"t" * 9000)
  assert ah._seal_admission_need(str(tar), f"{tar}.zst", None) == 4500


def test_restored_tar_marker_follows_the_inode(tmp_path):
  tar = tmp_path / "2026-09-07.tar"
  tar.write_bytes(b"t")
  (tmp_path / "2026-09-07.tar.zst").write_bytes(b"z")
  assert asb.tar_is_restored(str(tar)) is False
  assert asb.tag_restored_tar(str(tar), f"{tar}.zst") is True
  assert asb.tar_is_restored(str(tar)) is True
  with tar.open("ab") as fh:
    fh.write(b"appended in place")
  assert asb.restored_tars(str(tmp_path)) == ([str(tar)], set())
  tar.unlink()  # tar drop after the reseal
  assert asb.restored_tars(str(tmp_path)) == ([], set())
  marker = tmp_path / asb.RESTORED_MARKER_DIRNAME / "2026-09-07.json"
  assert not marker.exists()


def test_rebuild_temp_tag_survives_the_rename_onto_the_tar(tmp_path):
  rebuild = tmp_path / "2026-09-07.tar.rebuild.tmp"
  rebuild.write_bytes(b"t")
  asb.tag_restored_tar(str(rebuild), str(tmp_path / "2026-09-07.tar.zst"))
  os.replace(rebuild, tmp_path / "2026-09-07.tar")
  assert asb.tar_is_restored(str(tmp_path / "2026-09-07.tar")) is True


def _tar_bytes(n: int) -> bytes:
  import io
  import tarfile

  buf = io.BytesIO()
  with tarfile.open(fileobj=buf, mode="w") as tf:
    info = tarfile.TarInfo("h/1")
    info.size = n
    tf.addfile(info, io.BytesIO(b"a" * n))
  return buf.getvalue()


def _sealed_day(daily, day):
  zst = daily / f"{day}.tar.zst"
  subprocess.run(
    ["zstd", "-q", "-o", str(zst)], input=_tar_bytes(1000), check=True
  )
  return daily / f"{day}.tar"


def test_a_restore_tags_the_tar_it_creates(tmp_path):
  tar = _sealed_day(tmp_path, "2026-09-07")
  assert ah.ensure_daily_tar_restored_for_append(
    str(tar), 1, space_gate="finish"
  )
  assert asb.tar_is_restored(str(tar)) is True


def test_intent_marker_tags_the_tar_before_the_restore_writes(tmp_path):
  """User decision 2026-12-23: the tag is written before a restore starts, so a restore
  whose last write fails at low disk still leaves its tar tagged."""
  tar = tmp_path / "2026-09-07.tar"
  (tmp_path / "2026-09-07.tar.zst").write_bytes(b"z")
  assert asb.tag_restored_tar(str(tar), f"{tar}.zst", intent=True)
  assert asb.scan_daily_dir(str(tmp_path))["restoring_n"] == 1
  tar.write_bytes(b"t")  # the restore's os.replace; no inode confirm
  assert asb.tar_is_restored(str(tar)) is True


def test_intent_marker_does_not_tag_an_older_tar(tmp_path):
  """A corrupt-tar rebuild writes its intent beside the old tar; the old
  tar is not restored until the rebuilt one replaces it."""
  tar = tmp_path / "2026-09-07.tar"
  tar.write_bytes(b"old")
  os.utime(tar, ns=(1, 1))
  asb.tag_restored_tar(
    str(tmp_path / "2026-09-07.tar.rebuild.tmp"), "z", intent=True
  )
  assert asb.tar_is_restored(str(tar)) is False


def test_restore_refused_when_its_marker_cannot_be_written(
  monkeypatch, tmp_path
):
  tar = _sealed_day(tmp_path, "2026-09-07")
  monkeypatch.setattr(asb, "tag_restored_tar", lambda *a, **k: False)
  assert not ah.ensure_daily_tar_restored_for_append(
    str(tar), 1, space_gate="finish"
  )
  assert not tar.exists()


@pytest.mark.parametrize(
  "suffix", [".decomp.tmp", ".rebuild.tmp", ".rebuild.tmp.decomp.tmp"]
)
def test_every_restore_temp_counts_as_restoring(tmp_path, suffix):
  (tmp_path / "2026-09-07.tar.zst").write_bytes(b"z")
  (tmp_path / f"2026-09-07.tar{suffix}").write_bytes(b"p")
  assert asb.scan_daily_dir(str(tmp_path))["restoring_n"] == 1


def test_backfill_tags_tars_holding_their_sealed_members(tmp_path):
  """User decision 2026-12-23: tars restored before markers existed are tagged when the
  zst's sealed member map lies fully inside the tar."""
  for day in ("2026-09-01", "2026-09-02", "2026-09-03"):
    (tmp_path / f"{day}.tar").write_bytes(b"t")
    _sealed_map(tmp_path, day, zst_bytes=10, tar_bytes=300)
  listing = {
    "2026-09-01": {"h/2026-09-01": 300, "h/x": 5},
    "2026-09-02": {"h/2026-09-02": 299},
    "2026-09-03": {},
  }
  seen = []

  def members(tar):
    seen.append(tar)
    return listing[os.path.basename(tar)[:10]]

  assert asb.backfill_restored_tags(str(tmp_path), member_map=members) == 1
  assert asb.tar_is_restored(str(tmp_path / "2026-09-01.tar"))
  assert not asb.tar_is_restored(str(tmp_path / "2026-09-02.tar"))
  assert asb.backfill_restored_tags(str(tmp_path), member_map=members) == 0
  assert len(seen) == 3  # each tar identity is listed once per process


def _restored(daily, day):
  tar = daily / f"{day}.tar"
  tar.write_bytes(b"t" * 10240)
  (daily / f"{day}.tar.zst").write_bytes(b"z")
  asb.tag_restored_tar(str(tar), f"{tar}.zst")


def test_third_restore_waits_for_the_restored_tar_cap(monkeypatch, tmp_path):
  """User decision 2026-12-23: at most two restored past-day tars on disk at once."""
  monkeypatch.setattr(ah, "free_bytes_for_path", lambda _p: 100 * TIB)
  monkeypatch.setattr(sp, "_free_bytes", lambda _p: 100 * TIB)
  third = _sealed_day(tmp_path, "2026-09-07")
  _restored(tmp_path, "2026-09-01")
  assert sp.admit_restore(str(third), "finish") is True
  _restored(tmp_path, "2026-09-02")
  assert sp.restored_tar_cap_reached(str(third)) is True
  assert sp.admit_restore(str(third), "growth") is False
  assert (
    ah.ensure_daily_tar_restored_for_append(str(third), 1, space_gate="finish")
    is sp.SPACE_DENIED
  )
  assert not third.exists()
  (tmp_path / "2026-09-01.tar").unlink()  # one restored day dropped
  assert sp.admit_restore(str(third), "finish") is True


def test_untagged_open_tars_never_count_against_the_cap(tmp_path):
  """Reflink open tars beside a zst cost little; only tagged tars count."""
  for day in ("2026-09-01", "2026-09-02", "2026-09-03"):
    (tmp_path / f"{day}.tar").write_bytes(b"t")
    (tmp_path / f"{day}.tar.zst").write_bytes(b"z")
  third = _sealed_day(tmp_path, "2026-09-07")
  assert sp.restored_tar_cap_reached(str(third)) is False


def test_ledger_reports_restored_bytes_as_their_own_category(
  tmp_path, monkeypatch
):
  monkeypatch.setattr(cfg, "get_data_dir_path", lambda: str(tmp_path))
  daily = tmp_path / "daily"
  daily.mkdir()
  (daily / "2026-09-01.tar").write_bytes(b"o" * (2 * GIB // 1024))
  _restored(daily, "2026-09-02")
  (daily / "2026-09-03.tar").write_bytes(b"d")
  (daily / "2026-09-03.tar.zst").write_bytes(b"z")
  (daily / "2026-09-04.tar.zst.corrupt.1").write_bytes(b"c")
  (daily / "2026-09-05.tar.zst.tmp").write_bytes(b"x")
  quarantine = tmp_path / "archive" / ah.SYNC_TIMEDB_UNPARSABLE_RAW_DIRNAME
  quarantine.mkdir(parents=True)
  (quarantine / "q").write_bytes(b"q")
  asb.note_raw_walk(str(tmp_path / "archive"), {"raw_lt1d": 3 * GIB}, 0)
  tok = asb.ledger_token(str(daily), str(tmp_path / "archive"), now=0.0)
  assert tok.startswith(" ledger=")
  cats = dict(
    kv.split(":") for kv in tok.split()[0].removeprefix("ledger=").split(",")
  )
  assert set(cats) >= {
    "open_tar",
    "restored",
    "dual",
    "zst",
    "temps",
    "corrupt",
    "quarantine",
    "raw_lt1d",
    "shared",
  }
  assert cats["raw_lt1d"] == "3.0G"
  assert " restored_n=1 restoring_n=0 restored_reseal_max=" in tok
  assert asb.ledger_token(str(daily), str(tmp_path), now=1.0) == ""
  later = asb.LEDGER_INTERVAL_S + 1.0
  assert asb.ledger_token(str(daily), str(tmp_path), now=later)


def _ledger(daily, archive, now=0.0):
  tok = asb.ledger_token(str(daily), str(archive), now=now, force=True)
  fields = dict(f.split("=", 1) for f in tok.split())
  return dict(kv.split(":") for kv in fields["ledger"].split(",")), fields[
    "never_removed"
  ]


@pytest.fixture
def site(tmp_path, monkeypatch):
  """One filesystem with a file of known size in every other category."""
  daily, archive = tmp_path / "daily", tmp_path / "archive"
  daily.mkdir()
  (daily / "2026-09-01.tar.zst").write_bytes(b"z")
  gib = {
    archive / "h1.x" / "current": 1,
    archive / "h2.x" / "1700000000": 90,
    archive / ah.SYNC_TIMEDB_UNPARSABLE_RAW_DIRNAME / "d" / "q": 2,
    archive / ".sync_timedb_migration_backup" / "v1" / "m": 3,
    tmp_path / "logs" / "current" / "h.log": 4,
    tmp_path / "logs" / "log_archive" / "s.tar.gz": 5,
    tmp_path / "broker" / "mnesia" / "quorum" / "seg": 6,
    daily / "2026-09-02.tar.corrupt.1": 7,
    daily / "2026-09-03.tar.pre-restore.1": 8,
  }
  for path, n in gib.items():
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
      fh.truncate(n * GIB)  # sparse: the ledger sums st_size
  monkeypatch.setattr(cfg, "get_data_dir_path", lambda: str(tmp_path))
  monkeypatch.setattr(asb, "BROKER_DATA_DIR", str(tmp_path / "broker"))
  monkeypatch.setattr(ah, "live_segment_idle_s", lambda: 3600.0)
  return SimpleNamespace(root=tmp_path, daily=daily, archive=archive)


def _used(monkeypatch, nbytes):
  usage = SimpleNamespace(total=1000 * GIB, used=nbytes, free=GIB)
  monkeypatch.setattr(asb, "_disk_usage", lambda _p: usage)


def test_ledger_counts_every_writer_on_the_filesystem(site, monkeypatch):
  _used(monkeypatch, 40 * GIB)
  cats, never_removed = _ledger(site.daily, site.archive)
  assert {
    k: cats[k]
    for k in (
      "raw_current",
      "quarantine",
      "migration_backup",
      "syslog",
      "syslog_archive",
      "broker",
      "corrupt",
      "temps",
    )
  } == {
    "raw_current": "1.0G",
    "quarantine": "2.0G",
    "migration_backup": "3.0G",
    "syslog": "4.0G",
    "syslog_archive": "5.0G",
    "broker": "6.0G",
    "corrupt": "7.0G",
    "temps": "8.0G",
  }
  assert never_removed == "17.0G"
  assert (cats["shared"], cats["unexplained"]) == ("0.0G", "4.0G")


def test_ledger_shared_and_unexplained_are_opposite_signs(site, monkeypatch):
  _used(monkeypatch, 30 * GIB)
  cats, _ = _ledger(site.daily, site.archive)
  assert (cats["shared"], cats["unexplained"]) == ("6.0G", "0.0G")


def test_an_idle_current_is_closed_raw_not_live(site, monkeypatch):
  monkeypatch.setattr(ah, "live_segment_idle_s", lambda: 0.0)
  assert _ledger(site.daily, site.archive)[0]["raw_current"] == "0.0G"


def test_unmounted_broker_and_unreadable_trees_print_unknown(site, monkeypatch):
  monkeypatch.setattr(asb, "BROKER_DATA_DIR", str(site.root / "absent"))
  cats, _ = _ledger(site.daily, site.archive)
  assert cats["broker"] == "unknown"
  assert cats["syslog"] == "4.0G"
  real = os.scandir

  def denied(path="."):
    if str(path).endswith(("log_archive", "archive")):
      raise PermissionError(13, "denied", str(path))
    return real(path)

  monkeypatch.setattr(asb.os, "scandir", denied)
  cats, never_removed = _ledger(site.daily, site.archive)
  assert cats["syslog_archive"] == cats["raw_current"] == "unknown"
  assert cats["quarantine"] == "2.0G"
  assert never_removed == "12.0G"


def test_a_file_removed_during_the_walk_is_not_unknown(site, monkeypatch):
  real = os.lstat

  def vanish(path, **kw):
    if str(path).endswith("seg"):
      raise FileNotFoundError(2, "gone", str(path))
    return real(path, **kw)

  monkeypatch.setattr(asb.os, "lstat", vanish)
  assert _ledger(site.daily, site.archive)[0]["broker"] == "0.0G"


def test_trees_on_another_filesystem_count_zero(site, monkeypatch):
  monkeypatch.setattr(asb, "_device", _other_device(asb._device, "broker"))
  cats, _ = _ledger(site.daily, site.archive)
  assert cats["broker"] == "0.0G"
  assert cats["syslog"] == "4.0G"


def _other_device(real, name):
  return lambda path: real(path) + (1 if path.endswith(name) else 0)


def test_startup_rejects_zero_and_warns_on_the_retired_key(monkeypatch, capsys):
  """User decision 2026-12-23: no off switch; the retired byte key is ignored with one
  warning."""
  monkeypatch.setattr(cfg, "_ini_has_option", lambda s, o: True)
  monkeypatch.setattr(cfg, "get_archive_space_low_pct", lambda: 5.0)
  assert cfg.validate_archive_space_settings() == 5.0
  out = capsys.readouterr().out
  assert "sync_archive_space_pressure_free_bytes is retired and ignored" in out
  monkeypatch.setattr(
    cfg,
    "get_archive_space_low_pct",
    lambda: cfg.archive_space_low_pct_from_ini("0"),
  )
  with pytest.raises(ValueError, match="no off switch"):
    cfg.validate_archive_space_settings()


def test_restored_days_claim_day_close_first(tmp_path):
  """User decision 2026-12-23: restored days seal first, then oldest day first."""
  from hpcperfstats.dbload.lib import sync_timedb_queue_orchestrator as qo

  _restored(tmp_path, "2026-09-05")
  ids = [str(tmp_path / f"2026-09-0{d}.tar") for d in (3, 5, 1)]
  ordered = sorted(ids, key=qo._day_close_identity_sort_key)
  assert [os.path.basename(i)[:10] for i in ordered] == [
    "2026-09-05",
    "2026-09-01",
    "2026-09-03",
  ]


def test_ledger_keeps_headroom_for_the_largest_seal_of_any_open_day(tmp_path):
  """User decision 2026-12-23: a full broker leaves room for the largest seal,
  also of a day that was never sealed (no restored tar on disk here)."""
  daily = tmp_path / "daily"
  archive = tmp_path / "archive"
  daily.mkdir()
  archive.mkdir()
  (daily / "2026-09-01.tar").write_bytes(b"a" * 3000)
  (daily / "2026-09-02.tar").write_bytes(b"b" * 9000)
  (daily / "2026-09-03.tar.zst").write_bytes(b"z" * 90_000)
  tok = asb.ledger_token(str(daily), str(archive), force=True)
  need = 9000 // ah.SEAL_OUTPUT_FRACTION
  doc = json.loads((archive / asb.BUDGET_SIDECAR).read_text())
  assert doc["reclaim_headroom"] == need
  assert " restored_reseal_max=0" in tok
