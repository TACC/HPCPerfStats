"""The A18 sealed integrity sweep runs off the reconstruct-coordinator thread.

Production signature (hpcperfstats01 2026-11-11): the coordinator ran
``sealed_integrity_sweep_once`` inline; one check of 2026-08-02 (``zstd -t``
plus a full member stream of a multi-TB day on a saturated volume) took 5.6 h,
and the 60 s census, idle reconstruct, day_close enqueue, dead-letter readmit
and the 600 s progress report all stopped for that long (census gap 20199 s
ending the second the integrity census recorded the day).
"""

from __future__ import annotations

import os
import threading
import time

import pytest

from hpcperfstats.dbload.lib import (
  sync_timedb_job_store as jq,
  sync_timedb_queue_orchestrator as qo,
)


@pytest.fixture
def _idle_pass_env(monkeypatch):
  monkeypatch.setattr(qo, "_last_idle_reconstruct_mono", 0.0)
  monkeypatch.setattr(qo, "_discover_bg_is_busy", lambda: False)
  monkeypatch.setattr(qo, "_submit_background_discover", lambda *a, **k: None)
  monkeypatch.setattr(qo, "_full_rediscover_due", lambda *a, **k: False)
  monkeypatch.setattr(
    qo, "_enqueue_day_closes_for_daily_dir", lambda *a, **k: 0
  )
  monkeypatch.setattr(qo, "_correct_day_remainders", lambda *a: None)
  monkeypatch.setattr(qo, "_readmit_due_dead_letters", lambda *a, **k: 0)
  monkeypatch.setattr(qo, "sweep_dead_archive_scratch", lambda *a, **k: 0)
  monkeypatch.setattr(jq, "enqueue_list_job", lambda *a, **k: True)
  monkeypatch.setattr(jq, "claim_list_job", lambda *a, **k: None)
  release = threading.Event()
  started = threading.Event()
  calls: list[str] = []

  def _slow_sweep(daily_dir, *, log_fn=None):
    calls.append(daily_dir)
    started.set()
    assert release.wait(10.0)
    return None

  monkeypatch.setattr(qo, "sealed_integrity_sweep_once", _slow_sweep)
  yield release, started, calls
  release.set()
  thr = qo._integrity_sweep_thread
  if thr is not None:
    thr.join(5.0)


def _pass(**kw):
  return qo._idle_reconstruct_pass(
    object(),
    "/archive",
    tgz_archive_dir="/daily",
    log_fn=lambda *a, **k: None,
    mtime_days=1,
    **kw,
  )


def test_slow_integrity_sweep_does_not_block_the_idle_pass(_idle_pass_env):
  release, started, calls = _idle_pass_env
  t0 = time.monotonic()
  _pass()
  assert time.monotonic() - t0 < 2.0, "idle pass waited on the sweep"
  assert started.wait(5.0)
  thr = qo._integrity_sweep_thread
  assert thr is not None and thr.is_alive() and thr.daemon
  # A second pass while the sweep runs does not start another check.
  qo._last_idle_reconstruct_mono = 0.0
  _pass()
  assert calls == ["/daily"]
  assert qo._integrity_sweep_thread is thr
  release.set()
  thr.join(5.0)
  assert not thr.is_alive()
  # Once it finished, the next pass starts the next check.
  qo._last_idle_reconstruct_mono = 0.0
  _pass()
  assert started.wait(5.0)
  qo._integrity_sweep_thread.join(5.0)
  assert calls == ["/daily", "/daily"]


def test_run_once_force_pass_waits_for_the_sweep(_idle_pass_env):
  release, _started, calls = _idle_pass_env
  threading.Timer(0.3, release.set).start()
  t0 = time.monotonic()
  _pass(force=True)
  assert time.monotonic() - t0 >= 0.25, "force pass must finish the sweep"
  assert calls == ["/daily"]
  assert not qo._integrity_sweep_thread.is_alive()


def test_sweep_error_is_logged_not_swallowed(monkeypatch):
  def _boom(daily_dir, *, log_fn=None):
    raise OSError("EIO reading census")

  monkeypatch.setattr(qo, "sealed_integrity_sweep_once", _boom)
  logs: list[str] = []
  thr = qo._start_background_integrity_sweep(
    "/daily", lambda msg, **_k: logs.append(msg)
  )
  thr.join(5.0)
  assert any(
    "sealed integrity sweep error" in m and "EIO reading census" in m
    for m in logs
  )


def test_integrity_sweep_reads_the_archive_once(monkeypatch, tmp_path):
  """The member stream verifies every zstd frame; no separate zstd -t pass.

  ``zstd -d -c | tar tvf`` fails on a bad checksum, truncation or trailing
  garbage exactly like ``zstd -t`` (rc=1 when zstd exits non-zero), so the
  second full read only doubled each multi-TB check.
  """
  from hpcperfstats.dbload.lib import (
    sync_timedb_archive_helpers as ah,
    sync_timedb_sealed_member_map as smm,
    zstd_cli,
  )

  (tmp_path / "2026-08-02.tar.zst").write_bytes(b"x")
  (tmp_path / "2026-08-03.tar.zst").write_bytes(b"y")
  monkeypatch.setattr(
    zstd_cli,
    "zstd_test",
    lambda *a, **k: pytest.fail("integrity sweep must not run zstd -t"),
  )
  streams: list[str] = []

  def _stream(path, *a, **k):
    streams.append(os.path.basename(path))
    if path.endswith("2026-08-03.tar.zst"):
      return (
        False,
        {},
        False,
        RuntimeError("zstd: Restored data doesn't match checksum"),
      )
    return True, {"h/1": 1}, False, None

  monkeypatch.setattr(ah, "_stream_compressed_archive_members", _stream)
  monkeypatch.setattr(smm, "sealed_members_lookup", lambda *a, **k: None)
  monkeypatch.setattr(smm, "write_sealed_member_map", lambda *a, **k: None)
  logs: list[str] = []
  monkeypatch.setattr(smm, "log_print", lambda msg, **_k: logs.append(msg))
  assert smm.sealed_integrity_sweep_once(str(tmp_path))["status"] == "ok"
  bad = smm.sealed_integrity_sweep_once(str(tmp_path))
  assert bad["status"] == "failed"
  assert streams == ["2026-08-02.tar.zst", "2026-08-03.tar.zst"]
  assert any("doesn't match checksum" in m for m in logs)


# --- Inconclusive checks never freeze a failed row ---
#
# Production signature (hpcperfstats01, 2026-12-02): the census held
# 2026-08-03 and 2026-08-04 as status=failed action=operator_restore_needed
# readable_members=0 while ``zstd -t`` passed on both (1.57 TB / 1.70 TB).
# A check that never judged the stream (a signal-killed child, a read-lock
# wait timeout) had been recorded as corruption, and the sweep skips every
# day whose identity is unchanged, so the rows stayed failed for good.


def _good_sealed_day(daily, day="2026-08-03", tail=b""):
  import io
  import shutil
  import subprocess
  import tarfile

  if not shutil.which("zstd"):
    pytest.skip("zstd not on PATH")
  daily.mkdir(exist_ok=True)
  tar_p = daily / f"{day}.tar"
  with tarfile.open(tar_p, "w", format=tarfile.GNU_FORMAT) as tf:
    for i in range(3):
      data = b"s" * (100 + i)
      info = tarfile.TarInfo(f"hpcperfstats/archive/c{i}.vista/17920068{i}")
      info.size = len(data)
      tf.addfile(info, io.BytesIO(data))
  with open(tar_p, "ab") as fh:
    fh.write(tail)
  zst_p = daily / f"{day}.tar.zst"
  subprocess.run(["zstd", "-q", "-f", str(tar_p), "-o", str(zst_p)], check=True)
  tar_p.unlink()
  return zst_p


@pytest.fixture
def _sweep(monkeypatch):
  from hpcperfstats.dbload.lib import sync_timedb_sealed_member_map as smm

  smm._CACHE.clear()
  monkeypatch.setattr(smm, "_INTEGRITY_INCONCLUSIVE", {})
  monkeypatch.setattr(smm, "_INTEGRITY_INCONCLUSIVE_LOG_STATE", {})
  logs: list[str] = []
  monkeypatch.setattr(smm, "log_print", lambda msg, **_k: logs.append(msg))
  yield smm, logs
  smm._CACHE.clear()


def _census(smm, daily):
  path = daily / smm.SEALED_INTEGRITY_CENSUS_BASENAME
  if not path.exists():
    return {}
  import json

  return json.loads(path.read_text())


def test_signal_killed_decompress_records_no_failed_row(
  monkeypatch, tmp_path, _sweep
):
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as ah

  smm, logs = _sweep
  daily = tmp_path / "daily"
  _good_sealed_day(daily)
  real_cmd = ah._gnu_sealed_decompress_cmd
  monkeypatch.setattr(
    ah,
    "_gnu_sealed_decompress_cmd",
    lambda *a, **k: ["sh", "-c", "kill -9 $$"],
  )
  res = smm.sealed_integrity_sweep_once(str(daily))
  assert res is not None and res["status"] == "inconclusive"
  assert "2026-08-03" not in _census(smm, daily), "never freeze a failed row"
  assert not any("sweep failed" in m for m in logs)
  assert any(
    m.startswith("WARN: sealed integrity sweep inconclusive") for m in logs
  )
  monkeypatch.setattr(ah, "_gnu_sealed_decompress_cmd", real_cmd)
  ok = smm.sealed_integrity_sweep_once(str(daily))
  assert ok["status"] == "ok" and ok["readable_members"] == 3
  assert _census(smm, daily)["2026-08-03"]["status"] == "ok"


def test_gnu_tvf_pipeline_rc_folding_matrix():
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as ah

  # tar exits 0 only after it parsed the end-of-archive marker, then closes
  # the pipe: a zstd SIGPIPE then means bytes followed that marker.
  assert ah._gnu_tvf_pipeline_rc(0, -13) == 0
  assert ah._gnu_tvf_pipeline_rc(2, -13) == 1, "tar failed reading the stream"
  assert ah._gnu_tvf_pipeline_rc(2, -9) == -9
  assert ah._gnu_tvf_pipeline_rc(0, -9) == -9
  assert ah._gnu_tvf_pipeline_rc(0, None) == -9, "never reaped counts killed"
  assert ah._gnu_tvf_pipeline_rc(-9, 0) == -9
  assert ah._gnu_tvf_pipeline_rc(-13, 0) == -13
  assert ah._gnu_tvf_pipeline_rc(0, 1) == 1
  assert ah._gnu_tvf_pipeline_rc(2, 0) == 1
  assert ah._gnu_tvf_pipeline_rc(0, 0) == 0


# Production signature (2026-12-02, after the inconclusive fix): GNU tar
# stops at the end-of-archive marker and exits 0 although bytes follow, and
# zstd, still writing, dies of SIGPIPE. That pair was folded to -SIGPIPE
# (inconclusive), so a day with a tail past the marker larger than the pipe
# buffer never got a census row and was decompressed again every
# SEALED_INTEGRITY_INCONCLUSIVE_RETRY_S.
_PAST_PIPE_BUFFER = 1 << 20


def _spy_pipeline_rc(monkeypatch):
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as ah

  seen: list[tuple[int, int | None]] = []
  real = ah._gnu_tvf_pipeline_rc

  def _spy(tar_rc, decomp_rc):
    seen.append((tar_rc, decomp_rc))
    return real(tar_rc, decomp_rc)

  monkeypatch.setattr(ah, "_gnu_tvf_pipeline_rc", _spy)
  return seen


def _tail_after_eoa():
  return b"\0" * _PAST_PIPE_BUFFER + b"\x5a\xa5garbage" * (
    _PAST_PIPE_BUFFER // 9
  )


def test_trailing_bytes_after_eoa_record_an_ok_row(
  monkeypatch, tmp_path, _sweep
):
  smm, logs = _sweep
  daily = tmp_path / "daily"
  zst = _good_sealed_day(daily, tail=_tail_after_eoa())
  seen = _spy_pipeline_rc(monkeypatch)
  res = smm.sealed_integrity_sweep_once(str(daily))
  assert seen == [(0, -13)], "the tail must make zstd die of SIGPIPE"
  assert res["status"] == "ok" and res["readable_members"] == 3
  assert res["expected_members"] is None
  assert _census(smm, daily)["2026-08-03"]["status"] == "ok"
  assert not any("inconclusive" in m or "sweep failed" in m for m in logs)
  assert len(smm.sealed_members_lookup(str(zst), request_rebuild=False)) == 3
  assert smm.sealed_integrity_sweep_once(str(daily)) is None, "not re-read"


def test_trailing_bytes_after_eoa_match_the_sealed_map(
  monkeypatch, tmp_path, _sweep
):
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as ah

  smm, _logs = _sweep
  daily = tmp_path / "daily"
  zst = _good_sealed_day(daily, tail=_tail_after_eoa())
  rows, _rc, _err = ah._run_gnu_tvf_file_members(str(zst))
  assert smm.write_sealed_member_map(str(zst), dict(rows), source="seal")
  _spy_pipeline_rc(monkeypatch)
  res = smm.sealed_integrity_sweep_once(str(daily))
  assert res["status"] == "ok"
  assert res["readable_members"] == res["expected_members"] == 3


def test_second_tar_past_eoa_fails_against_the_sealed_map(tmp_path, _sweep):
  import io
  import tarfile

  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as ah

  smm, logs = _sweep
  daily = tmp_path / "daily"
  second = io.BytesIO()
  name = "hpcperfstats/archive/c9.vista/179200689"
  with tarfile.open(fileobj=second, mode="w", format=tarfile.GNU_FORMAT) as tf:
    info = tarfile.TarInfo(name)
    info.size = 2 * _PAST_PIPE_BUFFER
    tf.addfile(info, io.BytesIO(b"t" * info.size))
  zst = _good_sealed_day(daily, tail=second.getvalue())
  rows, rc, _err = ah._run_gnu_tvf_file_members(str(zst))
  assert rc == 0 and len(rows) == 3, "tar lists only the first archive"
  expected = dict(rows) | {ah.get_tar_member_name(name): 2 * _PAST_PIPE_BUFFER}
  assert smm.write_sealed_member_map(str(zst), expected, source="seal")
  res = smm.sealed_integrity_sweep_once(str(daily))
  assert res["status"] == "failed"
  assert (res["readable_members"], res["expected_members"]) == (3, 4)
  assert res["action"] == "operator_restore_needed"
  assert any("sweep failed" in m for m in logs)


def test_read_lock_wait_timeout_records_no_failed_row(
  monkeypatch, tmp_path, _sweep
):
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as ah

  smm, logs = _sweep
  daily = tmp_path / "daily"
  _good_sealed_day(daily)

  class _timeout:
    def __init__(self, _path):
      pass

    def __enter__(self):
      raise TimeoutError("read lock wait exceeded 180 s")

    def __exit__(self, *_exc):
      return False

  monkeypatch.setattr(ah, "_archive_file_read_lock_wait", _timeout)
  res = smm.sealed_integrity_sweep_once(str(daily))
  assert res["status"] == "inconclusive"
  assert _census(smm, daily) == {}
  assert any("read lock wait exceeded" in m for m in logs)


def test_inconclusive_warn_is_rate_limited_with_suppressed_n(
  monkeypatch, tmp_path, _sweep
):
  smm, logs = _sweep
  daily = tmp_path / "daily"
  _good_sealed_day(daily)
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as ah

  monkeypatch.setattr(
    ah,
    "_stream_compressed_archive_members",
    lambda *a, **k: (False, {}, False, MemoryError()),
  )
  clock = [1_000_000.0]
  # smm.time is the time module, so the limiter sees the same clock.
  monkeypatch.setattr(smm.time, "monotonic", lambda: clock[0])
  for _ in range(5):
    smm.sealed_integrity_sweep_once(str(daily))
  warns = [m for m in logs if "sweep inconclusive" in m]
  assert len(warns) == 1
  clock[0] += smm.SEALED_INTEGRITY_INCONCLUSIVE_RETRY_S + 1
  smm.sealed_integrity_sweep_once(str(daily))
  warns = [m for m in logs if "sweep inconclusive" in m]
  assert len(warns) == 2 and "suppressed_n=4" in warns[1]


def test_inconclusive_day_goes_behind_other_due_days(
  monkeypatch, tmp_path, _sweep
):
  smm, _logs = _sweep
  daily = tmp_path / "daily"
  _good_sealed_day(daily, "2026-08-03")
  _good_sealed_day(daily, "2026-08-04")
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as ah

  real = ah._stream_compressed_archive_members
  seen: list[str] = []

  def _stream(path, *a, **k):
    seen.append(os.path.basename(path))
    if "2026-08-03" in path:
      return False, {}, False, TimeoutError("lock")
    return real(path, *a, **k)

  monkeypatch.setattr(ah, "_stream_compressed_archive_members", _stream)
  assert smm.sealed_integrity_sweep_once(str(daily))["status"] == (
    "inconclusive"
  )
  assert smm.sealed_integrity_sweep_once(str(daily))["status"] == "ok"
  # Only the inconclusive day is still due: it is retried, not dropped.
  assert smm.sealed_integrity_sweep_once(str(daily))["status"] == (
    "inconclusive"
  )
  assert seen == [
    "2026-08-03.tar.zst",
    "2026-08-04.tar.zst",
    "2026-08-03.tar.zst",
  ]


def test_truly_corrupt_zst_still_records_operator_restore_needed(
  tmp_path, _sweep
):
  smm, logs = _sweep
  daily = tmp_path / "daily"
  zst = _good_sealed_day(daily)
  data = zst.read_bytes()
  zst.write_bytes(data[: len(data) // 2])
  res = smm.sealed_integrity_sweep_once(str(daily))
  assert res["status"] == "failed"
  assert res["action"] == "operator_restore_needed"
  assert _census(smm, daily)["2026-08-03"]["status"] == "failed"
  assert any("sweep failed" in m for m in logs)


def test_garbled_zst_still_records_failed(tmp_path, _sweep):
  smm, _logs = _sweep
  daily = tmp_path / "daily"
  zst = _good_sealed_day(daily)
  data = bytearray(zst.read_bytes())
  for i in range(12, len(data) - 4):
    data[i] ^= 0x5A
  zst.write_bytes(bytes(data))
  res = smm.sealed_integrity_sweep_once(str(daily))
  assert res["status"] == "failed"
  assert res["action"] == "operator_restore_needed"


def _frozen_failed_row(smm, daily, zst, age_s):
  import json

  row = {
    "zst_identity": smm.archive_identity(str(zst)),
    "checked_at": time.time() - age_s,
    "status": "failed",
    "readable_members": 0,
    "expected_members": None,
    "tar_present": False,
    "action": "operator_restore_needed",
  }
  path = daily / smm.SEALED_INTEGRITY_CENSUS_BASENAME
  path.write_text(json.dumps({"2026-08-03": row}))


def test_stale_failed_row_with_unchanged_identity_is_rechecked(
  tmp_path, _sweep
):
  smm, _logs = _sweep
  daily = tmp_path / "daily"
  zst = _good_sealed_day(daily)
  _frozen_failed_row(
    smm, daily, zst, smm.SEALED_INTEGRITY_FAILED_RECHECK_S + 60
  )
  res = smm.sealed_integrity_sweep_once(str(daily))
  assert res is not None and res["status"] == "ok"
  row = _census(smm, daily)["2026-08-03"]
  assert row["status"] == "ok" and "action" not in row


def test_recent_failed_row_with_unchanged_identity_is_not_rechecked(
  tmp_path, _sweep
):
  smm, _logs = _sweep
  daily = tmp_path / "daily"
  zst = _good_sealed_day(daily)
  _frozen_failed_row(smm, daily, zst, 60)
  assert smm.sealed_integrity_sweep_once(str(daily)) is None
  assert _census(smm, daily)["2026-08-03"]["status"] == "failed"


def test_stale_failed_row_of_a_corrupt_file_stays_failed(tmp_path, _sweep):
  smm, _logs = _sweep
  daily = tmp_path / "daily"
  zst = _good_sealed_day(daily)
  zst.write_bytes(zst.read_bytes()[:40])
  _frozen_failed_row(
    smm, daily, zst, smm.SEALED_INTEGRITY_FAILED_RECHECK_S + 60
  )
  before = time.time()
  res = smm.sealed_integrity_sweep_once(str(daily))
  assert res["status"] == "failed"
  row = _census(smm, daily)["2026-08-03"]
  assert row["status"] == "failed" and row["checked_at"] >= before
  assert smm.sealed_integrity_sweep_once(str(daily)) is None
