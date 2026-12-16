"""Dead scratch files beside the daily archives are swept, nothing else is.

hpcperfstats04 2026-10-29: ``2026-08-07.tar.merge.tmp`` (36 GB, Aug 29),
``2026-08-09.tar.merge.tmp`` (36 GB) and ``2026-08-23.tar.merge.tmp`` (22 GB,
Sep 3) were still on disk. A union rebuild writes ``<tar>.merge.tmp`` and
removes it at the end or at the start of its next attempt; when the process
died and that day later closed another way, nothing ever removed it.
"""

from __future__ import annotations

import os
import time

import pytest

from hpcperfstats.dbload.lib import (
  conf_parser as cfg,
  sync_timedb_archive_scratch as scratch,
  sync_timedb_queue_orchestrator as qo,
)
from hpcperfstats.dbload.lib.file_locking import file_write_lock

DAY = "2026-08-07"
OLD = 48 * 3600


@pytest.fixture(autouse=True)
def _defaults(monkeypatch):
  monkeypatch.setattr(
    cfg, "get_sync_archive_scratch_max_idle_hours", lambda: 24
  )
  monkeypatch.setattr(scratch, "effective_remediation_mode", lambda: "apply")


def _file(daily, name, *, age_s=OLD, size=8):
  path = daily / name
  path.write_bytes(b"x" * size)
  stamp = time.time() - age_s
  os.utime(path, (stamp, stamp))
  return path


def _sweep(daily, logs=None, archive=None):
  sink = logs if logs is not None else []
  return scratch.sweep_dead_archive_scratch(
    str(daily),
    archive_dir=str(archive) if archive else "",
    log_fn=lambda msg, **_k: sink.append(msg),
  )


@pytest.mark.parametrize(
  "suffix", ["merge.tmp", "dedupe.tmp", "repair.tmp", "decomp.tmp", "zst.tmp"]
)
def test_old_scratch_file_is_removed(tmp_path, suffix):
  path = _file(tmp_path, f"{DAY}.tar.{suffix}")
  assert _sweep(tmp_path) == 1
  assert not path.exists()


def test_removal_is_logged_with_size_and_idle(tmp_path):
  _file(tmp_path, f"{DAY}.tar.merge.tmp", size=1234)
  logs: list[str] = []
  _sweep(tmp_path, logs)
  line = next(m for m in logs if "archive scratch removed" in m)
  assert f"{DAY}.tar.merge.tmp" in line and "bytes=1234" in line


def test_recently_written_scratch_is_kept(tmp_path):
  path = _file(tmp_path, f"{DAY}.tar.merge.tmp", age_s=60)
  assert _sweep(tmp_path) == 0
  assert path.exists()


def test_safety_copies_and_real_archives_are_never_touched(tmp_path):
  keep = [
    _file(tmp_path, f"{DAY}.tar"),
    _file(tmp_path, f"{DAY}.tar.zst"),
    _file(tmp_path, f"{DAY}.tar.corrupt.1788000000"),
    _file(tmp_path, f"{DAY}.tar.pre-restore.1788000000"),
    _file(tmp_path, f"{DAY}.tar.zst.corrupt.1788000000"),
    _file(tmp_path, f"{DAY}.tar.fnctl.lock"),
    _file(tmp_path, ".sync_timedb_sealed_integrity.json"),
    _file(tmp_path, "notes.merge.tmp"),
    _file(tmp_path, f"{DAY}.tar.merge.tmp.bak"),
  ]
  assert _sweep(tmp_path) == 0
  assert all(p.exists() for p in keep)


def test_symlink_named_like_scratch_is_not_followed(tmp_path):
  target = _file(tmp_path, "real-data.bin")
  link = tmp_path / f"{DAY}.tar.merge.tmp"
  link.symlink_to(target)
  stamp = time.time() - OLD
  os.utime(link, (stamp, stamp), follow_symlinks=False)
  assert _sweep(tmp_path) == 0
  assert target.exists() and link.is_symlink()


def test_scratch_is_kept_while_the_day_tar_lock_is_held(tmp_path):
  path = _file(tmp_path, f"{DAY}.tar.merge.tmp")
  with file_write_lock(str(tmp_path / f"{DAY}.tar")):
    assert _sweep(tmp_path) == 0
  assert path.exists()
  assert _sweep(tmp_path) == 1


def test_scratch_is_kept_while_the_restore_lock_is_held(tmp_path):
  path = _file(tmp_path, f"{DAY}.tar.decomp.tmp")
  with file_write_lock(str(tmp_path / f"{DAY}.tar.decomp")):
    assert _sweep(tmp_path) == 0
  assert path.exists()


@pytest.mark.parametrize(
  "busy",
  ["archive_append_inflight_for_day", "daily_tar_restore_in_progress_for_day"],
)
def test_scratch_is_kept_while_the_day_is_busy(tmp_path, monkeypatch, busy):
  path = _file(tmp_path, f"{DAY}.tar.merge.tmp")
  monkeypatch.setattr(scratch, busy, lambda _day: True)
  assert _sweep(tmp_path) == 0
  assert path.exists()


def test_report_mode_logs_and_removes_nothing(tmp_path, monkeypatch):
  monkeypatch.setattr(scratch, "effective_remediation_mode", lambda: "report")
  path = _file(tmp_path, f"{DAY}.tar.merge.tmp")
  logs: list[str] = []
  assert _sweep(tmp_path, logs) == 0
  assert path.exists()
  assert any("archive scratch would remove" in m for m in logs)


def test_zero_idle_hours_disables_the_sweep(tmp_path, monkeypatch):
  monkeypatch.setattr(cfg, "get_sync_archive_scratch_max_idle_hours", lambda: 0)
  path = _file(tmp_path, f"{DAY}.tar.merge.tmp")
  assert _sweep(tmp_path) == 0
  assert path.exists()


def test_missing_directory_is_a_noop():
  assert scratch.sweep_dead_archive_scratch("/nonexistent/daily") == 0


EXTRACT = "hps_union_extract_ab12cd34"


def _extract_dir(daily, name=EXTRACT, *, age_s=OLD, files=3):
  """Build a union-extract staging dir whose whole tree is ``age_s`` old."""
  root = daily / name
  nested = root / "hpcperfstats" / "archive" / "c1-001"
  nested.mkdir(parents=True)
  for i in range(files):
    (nested / f"17880000{i}").write_bytes(b"y" * 100)
  stamp = time.time() - age_s
  for dirpath, dirnames, filenames in os.walk(root, topdown=False):
    for entry in (*filenames, *dirnames):
      os.utime(os.path.join(dirpath, entry), (stamp, stamp))
  os.utime(root, (stamp, stamp))
  return root


def test_old_union_extract_dir_is_removed_with_its_contents(tmp_path):
  root = _extract_dir(tmp_path, files=3)
  logs: list[str] = []
  assert _sweep(tmp_path, logs) == 1
  assert not root.exists()
  line = next(m for m in logs if "archive scratch removed" in m)
  assert EXTRACT in line and "bytes=300" in line


def test_union_extract_dir_with_a_recent_file_inside_is_kept(tmp_path):
  root = _extract_dir(tmp_path)
  fresh = next(root.rglob("17880000*"))
  os.utime(fresh, None)
  assert _sweep(tmp_path) == 0
  assert root.exists() and fresh.exists()


def test_recent_union_extract_dir_is_kept(tmp_path):
  root = _extract_dir(tmp_path, age_s=60)
  assert _sweep(tmp_path) == 0
  assert root.exists()


@pytest.mark.parametrize(
  "name",
  [
    "hps_union_extract_ab12cd34",
    "hps_pax_convert_ab12cd34",
    "hps_tar_repair_ab12cd34",
  ],
)
def test_every_staging_dir_family_is_removed(tmp_path, name):
  root = _extract_dir(tmp_path, name)
  assert _sweep(tmp_path) == 1
  assert not root.exists()


def test_other_directories_are_never_removed(tmp_path):
  keep = [
    _extract_dir(tmp_path, ".sync_timedb_sealed_members"),
    _extract_dir(tmp_path, ".sync_timedb_tar_salvage"),
    _extract_dir(tmp_path, ".sync_timedb_unparsable_raw"),
    _extract_dir(tmp_path, ".sync_timedb_migration_backup"),
    _extract_dir(tmp_path, "hps_union_extract_"),
    _extract_dir(tmp_path, "hps_pax_convert_ab12cd34.bak"),
    _extract_dir(tmp_path, "hps_other_ab12cd34"),
  ]
  assert _sweep(tmp_path) == 0
  assert all(p.exists() for p in keep)


@pytest.mark.parametrize(
  "name",
  [
    ".sync_timedb_sealed_integrity.json.tmp",
    "2026-08-22.json.tmp",
    ".atomic.k3j2h1g0.sync_timedb_job_store.json",
    ".atomic.k3j2h1g0sync_timedb_state.json",
  ],
)
def test_old_sidecar_write_temps_are_removed(tmp_path, name):
  path = _file(tmp_path, name)
  assert _sweep(tmp_path) == 1
  assert not path.exists()


def test_recent_sidecar_write_temp_is_kept(tmp_path):
  path = _file(tmp_path, ".atomic.k3j2h1g0.sync_timedb_state.json", age_s=60)
  assert _sweep(tmp_path) == 0
  assert path.exists()


def test_real_sidecars_and_data_files_are_never_removed(tmp_path):
  keep = [
    _file(tmp_path, ".sync_timedb_state.json"),
    _file(tmp_path, ".sync_timedb_job_store.json"),
    _file(tmp_path, ".sync_timedb_sealed_integrity.json"),
    _file(tmp_path, ".atomic.short.json"),
    _file(tmp_path, "atomic.k3j2h1g0.sync_timedb_state.json"),
    _file(tmp_path, "notes.json.tmp.bak"),
  ]
  assert _sweep(tmp_path) == 0
  assert all(p.exists() for p in keep)


def test_archive_dir_and_its_sidecar_dirs_are_swept_too(tmp_path):
  daily = tmp_path / "daily"
  archive = tmp_path / "archive"
  members = archive / ".sync_timedb_archive_members"
  salvage = daily / ".sync_timedb_tar_salvage"
  sealed = daily / ".sync_timedb_sealed_members"
  for d in (daily, archive, members, salvage, sealed):
    d.mkdir(parents=True, exist_ok=True)
  dead = [
    _file(archive, ".atomic.k3j2h1g0.sync_timedb_job_store.json"),
    _file(members, ".atomic.k3j2h1g0.2026-08-22.json"),
    _file(salvage, "2026-08-22.json.tmp"),
    _file(sealed, ".atomic.k3j2h1g0.2026-08-22.json"),
    _file(daily, f"{DAY}.tar.merge.tmp"),
  ]
  keep = [
    _file(members, "2026-08-22.json"),
    _file(archive, ".sync_timedb_job_store.json"),
  ]
  assert _sweep(daily, archive=archive) == len(dead)
  assert not any(p.exists() for p in dead)
  assert all(p.exists() for p in keep)


def test_unparsable_raw_and_migration_backup_dirs_are_never_entered(tmp_path):
  archive = tmp_path / "archive"
  protected = [
    archive / ".sync_timedb_unparsable_raw",
    archive / ".sync_timedb_migration_backup",
  ]
  keep = []
  for d in protected:
    d.mkdir(parents=True)
    keep.append(_file(d, ".atomic.k3j2h1g0.anything.json"))
  assert _sweep(tmp_path / "missing-daily", archive=archive) == 0
  assert all(p.exists() for p in keep)


def test_same_dir_for_daily_and_archive_is_not_swept_twice(tmp_path):
  _file(tmp_path, f"{DAY}.tar.merge.tmp")
  assert _sweep(tmp_path, archive=tmp_path) == 1


def test_symlink_named_like_an_extract_dir_is_not_followed(tmp_path):
  target = _extract_dir(tmp_path, "real-staging")
  link = tmp_path / EXTRACT
  link.symlink_to(target, target_is_directory=True)
  assert _sweep(tmp_path) == 0
  assert target.exists() and link.is_symlink()
  assert any(target.rglob("17880000*"))


def test_union_extract_dir_report_mode_and_disabled_remove_nothing(
  tmp_path, monkeypatch
):
  root = _extract_dir(tmp_path)
  monkeypatch.setattr(scratch, "effective_remediation_mode", lambda: "report")
  logs: list[str] = []
  assert _sweep(tmp_path, logs) == 0
  assert root.exists()
  assert any("archive scratch would remove" in m for m in logs)
  monkeypatch.setattr(scratch, "effective_remediation_mode", lambda: "apply")
  monkeypatch.setattr(cfg, "get_sync_archive_scratch_max_idle_hours", lambda: 0)
  assert _sweep(tmp_path) == 0
  assert root.exists()


def test_idle_hours_getter_reads_the_ini_and_floors_at_zero(monkeypatch):
  monkeypatch.undo()
  monkeypatch.setattr(cfg, "_ensure_cfg_loaded", lambda: None)
  monkeypatch.setattr(cfg, "_pipeline_getint", lambda _k: -5)
  assert cfg.get_sync_archive_scratch_max_idle_hours() == 0
  monkeypatch.setattr(cfg, "_pipeline_getint", lambda _k: 12)
  assert cfg.get_sync_archive_scratch_max_idle_hours() == 12


def test_idle_reconstruct_pass_runs_the_sweep():
  import inspect

  src = inspect.getsource(qo._idle_reconstruct_pass)
  assert "sweep_dead_archive_scratch" in src
  assert "archive_dir=archive_dir" in src


# --- clone-append journals: recovered (never plain-deleted), then gone ---


def _journal_for(tar_path, *, old_end=None, garbage=b""):
  import json

  from hpcperfstats.dbload.lib import sync_timedb_tar_clone_append as tca

  fd = os.open(tar_path, os.O_RDWR)
  try:
    st = os.fstat(fd)
    end = tca.logical_end(fd, st.st_size) if old_end is None else old_end
    journal = {
      "v": 1,
      "old_end": end,
      "old_size": st.st_size,
      "st_dev": st.st_dev,
      "st_ino": st.st_ino,
      "tail_sha256": tca._tail_sha256(fd, end),
    }
    if garbage:
      os.pwrite(fd, garbage, end)
  finally:
    os.close(fd)
  tca._write_durable(
    tca.journal_path(str(tar_path)), json.dumps(journal).encode()
  )
  return tca.journal_path(str(tar_path))


def _day_tar(daily):
  import subprocess

  member = daily / "raw" / "m"
  member.parent.mkdir(parents=True, exist_ok=True)
  member.write_bytes(b"x" * 3000)
  tar = daily / f"{DAY}.tar"
  subprocess.run(
    [
      "tar",
      "-c",
      "--posix",
      "-C",
      "/",
      "-f",
      str(tar),
      str(member).lstrip("/"),
    ],
    check=True,
  )
  return tar


def test_sweep_recovers_then_removes_append_journal(tmp_path):
  tar = _day_tar(tmp_path)
  before = tar.read_bytes()
  journal = _journal_for(tar, garbage=b"half a member" * 500)
  assert tar.read_bytes() != before
  logs: list[str] = []
  assert _sweep(tmp_path, logs) == 1
  assert tar.read_bytes() == before
  assert not os.path.exists(journal)
  assert any(
    "recovered journal" in m and "outcome=recovered" in m for m in logs
  )


def test_sweep_recovers_a_fresh_journal_without_waiting_for_idle_age(tmp_path):
  tar = _day_tar(tmp_path)
  journal = _journal_for(tar, garbage=b"g" * 4096)
  stamp = time.time()  # brand new, far younger than the idle limit
  os.utime(journal, (stamp, stamp))
  assert _sweep(tmp_path) == 1
  assert not os.path.exists(journal)


def test_sweep_keeps_journal_while_the_tar_lock_is_held(tmp_path):
  tar = _day_tar(tmp_path)
  journal = _journal_for(tar, garbage=b"g" * 4096)
  with file_write_lock(str(tar)):
    assert _sweep(tmp_path) == 0
  assert os.path.exists(journal)


@pytest.mark.parametrize(
  "busy",
  ["archive_append_inflight_for_day", "daily_tar_restore_in_progress_for_day"],
)
def test_sweep_keeps_journal_while_the_day_is_busy(tmp_path, monkeypatch, busy):
  tar = _day_tar(tmp_path)
  journal = _journal_for(tar, garbage=b"g" * 4096)
  monkeypatch.setattr(scratch, busy, lambda _day: True)
  assert _sweep(tmp_path) == 0
  assert os.path.exists(journal)


def test_sweep_removes_orphan_journal_without_tar(tmp_path):
  tar = _day_tar(tmp_path)
  journal = _journal_for(tar)
  tar.unlink()
  assert _sweep(tmp_path) == 1
  assert not os.path.exists(journal)


def test_sweep_report_mode_only_logs_journal(tmp_path, monkeypatch):
  monkeypatch.setattr(scratch, "effective_remediation_mode", lambda: "report")
  tar = _day_tar(tmp_path)
  journal = _journal_for(tar, garbage=b"g" * 4096)
  after = tar.read_bytes()
  logs: list[str] = []
  assert _sweep(tmp_path, logs) == 0
  assert os.path.exists(journal) and tar.read_bytes() == after
  assert any("would recover journal" in m for m in logs)


def test_old_journal_write_temp_is_removed_and_corrupt_journal_kept(tmp_path):
  temp = _file(tmp_path, f".atomic.abcdefgh{DAY}.tar.append_journal")
  kept = _file(tmp_path, f"{DAY}.tar.append_journal.corrupt.1730000000")
  assert _sweep(tmp_path) == 1
  assert not temp.exists() and kept.exists()


# --- boot sweep (hpcperfstats01 2026-11-11) -------------------------------
# A restart kills in-flight seals; their ``<day>.tar.zst.tmp`` (219 GB on 01)
# were minutes old, so the 24 h idle rule kept them for a day on a full disk.
# At boot this process holds the orchestrator's archive-dir flock, so no
# earlier sync_timedb is writing them: day-scoped scratch goes now (its day
# locks still required); day-less temps keep the idle age.


def _boot_sweep(daily, logs=None):
  sink = logs if logs is not None else []
  return scratch.sweep_dead_archive_scratch(
    str(daily), log_fn=lambda msg, **_k: sink.append(msg), boot=True
  )


@pytest.mark.parametrize(
  "suffix", ["merge.tmp", "dedupe.tmp", "repair.tmp", "decomp.tmp", "zst.tmp"]
)
def test_boot_sweep_removes_fresh_day_scratch(tmp_path, suffix):
  path = _file(tmp_path, f"{DAY}.tar.{suffix}", age_s=60)
  assert _sweep(tmp_path) == 0  # the idle pass keeps it
  assert _boot_sweep(tmp_path) == 1
  assert not path.exists()


def test_boot_sweep_still_needs_the_day_locks(tmp_path):
  path = _file(tmp_path, f"{DAY}.tar.zst.tmp", age_s=60)
  with file_write_lock(str(tmp_path / f"{DAY}.tar")):
    assert _boot_sweep(tmp_path) == 0
  assert path.exists()


@pytest.mark.parametrize(
  "name",
  [".atomic.abcd1234state.json", "x.json.tmp", "hps_tar_repair_abcd1234"],
)
def test_boot_sweep_keeps_fresh_day_less_temps(tmp_path, name):
  path = tmp_path / name
  if name.startswith("hps_"):
    path.mkdir()
  else:
    path.write_bytes(b"x")
  assert _boot_sweep(tmp_path) == 0
  assert path.exists()


def test_boot_sweep_honours_disabled_and_report_mode(tmp_path, monkeypatch):
  path = _file(tmp_path, f"{DAY}.tar.zst.tmp", age_s=60)
  monkeypatch.setattr(cfg, "get_sync_archive_scratch_max_idle_hours", lambda: 0)
  assert _boot_sweep(tmp_path) == 0
  monkeypatch.setattr(
    cfg, "get_sync_archive_scratch_max_idle_hours", lambda: 24
  )
  monkeypatch.setattr(scratch, "effective_remediation_mode", lambda: "report")
  logs: list[str] = []
  assert _boot_sweep(tmp_path, logs) == 0
  assert path.exists()
  assert any("archive scratch would remove" in m for m in logs)


def test_orchestrator_startup_runs_the_boot_sweep_after_journal_recovery():
  import inspect

  src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  recover = src.index("recover_all_interrupted_appends(tgz_archive_dir")
  sweep = src.index("sweep_dead_archive_scratch(")
  assert recover < sweep < src.index("populate.start(")
  assert "boot=True" in src[sweep : sweep + 200]


def test_ingest_spool_extract_dirs_are_swept(tmp_path):
  """Sealed ingest extracts into the spool root, which the sweep skipped."""
  spool = tmp_path / ".sync_archive_ingest_spool"
  spool.mkdir()
  dead = _extract_dir(spool)
  fresh = _extract_dir(spool, "hps_union_extract_zz99yy88", age_s=60)
  member_dir = spool / "c1-001"
  member_dir.mkdir()
  spooled = _file(member_dir, "1788000000")
  assert _sweep(tmp_path) == 1
  assert not dead.exists()
  assert fresh.exists() and spooled.exists()


# Legacy gz migrate temps are the stage convert / merge outputs and the
# offline .sh temp, which runs only with the pipeline stopped.

_GZ_TEMPS = ["zst.gz2zst.tmp", "zst.gzmerge.tmp", "zst.offline.tmp"]


@pytest.mark.parametrize("suffix", _GZ_TEMPS)
def test_boot_sweep_removes_gz2zst_and_gzmerge_tmp(tmp_path, suffix):
  """Migrate temps are swept like other day scratch; the gz, zst and kept
  tar are never touched."""
  path = _file(tmp_path, f"{DAY}.tar.{suffix}", age_s=60)
  keep = [
    _file(tmp_path, f"{DAY}.tar.gz", age_s=OLD),
    _file(tmp_path, f"{DAY}.tar.zst", age_s=OLD),
    _file(tmp_path, f"{DAY}.tar", age_s=OLD),
  ]
  assert _sweep(tmp_path) == 0, "the idle pass keeps a fresh temp"
  assert _boot_sweep(tmp_path) == 1
  assert not path.exists()
  assert all(p.exists() for p in keep)


@pytest.mark.parametrize("suffix", _GZ_TEMPS)
def test_idle_sweep_removes_old_gz_migrate_tmp(tmp_path, suffix):
  path = _file(tmp_path, f"{DAY}.tar.{suffix}")
  assert _sweep(tmp_path) == 1
  assert not path.exists()


def test_boot_sweep_covers_offline_tmp(tmp_path):
  """The offline .sh temp needs the same day locks as every day temp."""
  path = _file(tmp_path, f"{DAY}.tar.zst.offline.tmp", age_s=60)
  with file_write_lock(str(tmp_path / f"{DAY}.tar")):
    assert _boot_sweep(tmp_path) == 0
  assert path.exists()
  assert _boot_sweep(tmp_path) == 1
  assert not path.exists()


# A restore partial with a valid resume sidecar survives a restart so the
# next restore resumes it (hpcperfstats02 2026-12-14 lost 66 GB of a
# restore to the boot sweep); the idle sweep still removes it once idle.

_PARTIALS = ["decomp.tmp", "rebuild.tmp.decomp.tmp"]


def _resumable(daily, suffix, *, age_s=60):
  import json

  zst = _file(daily, f"{DAY}.tar.zst", age_s=OLD)
  partial = _file(daily, f"{DAY}.tar.{suffix}", age_s=age_s, size=64)
  st = zst.stat()
  side = daily / f"{DAY}.tar.{suffix.removesuffix('.tmp')}.resume.json"
  side.write_text(
    json.dumps(
      {
        "version": 1,
        "zst": {
          "size": st.st_size,
          "mtime_ns": st.st_mtime_ns,
          "ino": st.st_ino,
        },
        "partial_ino": partial.stat().st_ino,
        "durable_offset": 64,
      }
    )
  )
  stamp = time.time() - age_s
  os.utime(side, (stamp, stamp))
  return partial, side, zst


@pytest.mark.parametrize("suffix", _PARTIALS)
def test_boot_sweep_keeps_a_resumable_restore_partial(tmp_path, suffix):
  partial, side, zst = _resumable(tmp_path, suffix)
  assert _boot_sweep(tmp_path) == 0
  assert partial.exists() and side.exists() and zst.exists()


@pytest.mark.parametrize("suffix", _PARTIALS)
def test_boot_sweep_removes_a_partial_whose_sidecar_is_stale(tmp_path, suffix):
  partial, side, _zst = _resumable(tmp_path, suffix)
  side.write_text('{"version": 1, "durable_offset": 64}')
  assert _boot_sweep(tmp_path) == 1
  assert not partial.exists() and not side.exists()


@pytest.mark.parametrize("suffix", _PARTIALS)
def test_idle_sweep_removes_an_idle_resumable_partial_and_its_sidecar(
  tmp_path, suffix
):
  partial, side, zst = _resumable(tmp_path, suffix, age_s=OLD)
  assert _sweep(tmp_path) == 1
  assert not partial.exists() and not side.exists()
  assert zst.exists()


def test_idle_sweep_keeps_a_young_resumable_partial(tmp_path):
  partial, side, _zst = _resumable(tmp_path, "decomp.tmp")
  assert _sweep(tmp_path) == 0
  assert partial.exists() and side.exists()


@pytest.mark.parametrize(
  "name",
  [
    f"{DAY}.tar.decomp.resume.json",
    f"{DAY}.tar.rebuild.tmp.decomp.resume.json",
  ],
)
def test_orphan_resume_sidecar_is_removed_at_once(tmp_path, name):
  side = _file(tmp_path, name, age_s=60)
  assert _sweep(tmp_path) == 1
  assert not side.exists()


def test_orphan_resume_sidecar_is_kept_while_the_day_tar_lock_is_held(tmp_path):
  side = _file(tmp_path, f"{DAY}.tar.decomp.resume.json", age_s=60)
  with file_write_lock(str(tmp_path / f"{DAY}.tar")):
    assert _sweep(tmp_path) == 0
  assert side.exists()


def test_old_corrupt_tar_rebuild_target_is_removed(tmp_path):
  path = _file(tmp_path, f"{DAY}.tar.rebuild.tmp")
  assert _sweep(tmp_path) == 1
  assert not path.exists()
