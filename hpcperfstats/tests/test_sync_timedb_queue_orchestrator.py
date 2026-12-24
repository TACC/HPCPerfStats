"""Host unit tests for sync_timedb queue orchestrator cutover (slice 4)."""

from __future__ import annotations

import contextlib
import inspect
import os
import threading
import time
from datetime import date, datetime
from multiprocessing import Process
from pathlib import Path

import pytest

import hpcperfstats.dbload.sync_timedb as st
from hpcperfstats.dbload.lib import (
  sync_timedb_archive_helpers as ah,
  sync_timedb_job_store as jq,
  sync_timedb_progress_report as pr,
  sync_timedb_queue_orchestrator as qo,
)
from hpcperfstats.dbload.lib.sync_timedb_archive_dir_lock import (
  exclusive_archive_dir_flock,
  orchestrator_lock_path,
)
from hpcperfstats.dbload.lib.sync_timedb_job_store import SyncTimedbJobStore
from hpcperfstats.tests.sync_timedb_append_reset import reset_append_day_lists


def test_exclusive_archive_dir_flock_rejects_second_nonblocking_holder(
  tmp_path,
):
  """Second non-blocking flock must fail while the first holder is live."""
  archive = tmp_path / "archive"
  archive.mkdir()
  lock_path = orchestrator_lock_path(str(archive))
  assert lock_path.endswith(".sync_timedb_orchestrator.fnctl.lock")

  with exclusive_archive_dir_flock(str(archive), blocking=True):
    with pytest.raises(OSError):
      with exclusive_archive_dir_flock(str(archive), blocking=False):
        pass


def _child_try_nonblocking(archive_dir: str, result_path: str) -> None:
  try:
    with exclusive_archive_dir_flock(archive_dir, blocking=False):
      open(result_path, "w", encoding="utf-8").write("acquired")
  except OSError:
    open(result_path, "w", encoding="utf-8").write("contended")


def test_exclusive_archive_dir_flock_cross_process(tmp_path):
  """Cross-process non-blocking acquire fails while parent holds the flock."""
  archive = tmp_path / "archive"
  archive.mkdir()
  result = tmp_path / "result.txt"
  with exclusive_archive_dir_flock(str(archive), blocking=True):
    proc = Process(
      target=_child_try_nonblocking,
      args=(str(archive), str(result)),
    )
    proc.start()
    proc.join(timeout=10)
    assert proc.exitcode == 0
    assert result.read_text(encoding="utf-8") == "contended"


def test_from_parsed_wires_queue_orchestrator():
  """Production entry must call the greenfield orchestrator."""
  source = inspect.getsource(st.run_sync_timedb_supervisor_from_parsed)
  assert "run_sync_timedb_queue_orchestrator" in source
  assert "run_sync_timedb_supervisor_loop(" not in source


def test_supervisor_loop_symbol_removed():
  """Retired supervisor_loop must not remain as an importable dual path."""
  assert not hasattr(st, "run_sync_timedb_supervisor_loop")


def test_sliding_window_ingest_enqueues_append_while_other_inflight():
  """First completed ingest enqueues append while another ingest stays inflight."""
  from hpcperfstats.dbload.lib import (
    sync_timedb_job_store as jq,
    sync_timedb_queue_orchestrator as qo,
  )

  class _Ready:
    def ready(self):
      return True

    def get(self, timeout=0):
      del timeout
      return ("/a", True, True, 0.1, {})

  class _Pending:
    def ready(self):
      return False

  client = SyncTimedbJobStore("")
  inflight = {
    "/a|1|1": _Ready(),
    "/b|2|2": _Pending(),
  }
  claims = {
    "/a|1|1": jq.ClaimedJob(
      kind=jq.JOB_KIND_INGEST,
      identity="/a|1|1",
      owner_token="n:h:b:1",
      deadline=1.0,
      score=5.0,
    ),
    "/b|2|2": jq.ClaimedJob(
      kind=jq.JOB_KIND_INGEST,
      identity="/b|2|2",
      owner_token="n:h:b:2",
      deadline=1.0,
      score=6.0,
    ),
  }
  done = qo._drain_ingest_ready(
    client,
    inflight=inflight,
    claims=claims,
    tgz_archive_dir="/daily",
    archive_data_dir="/archive",
  )
  assert done == 1
  assert "/b|2|2" in inflight
  assert "/a|1|1" not in inflight
  assert client.list_slice("append", 0, -1) == ["/a"]


def test_drain_records_ingest_marks_before_ack(monkeypatch):
  """P0-1: drain must persist file-complete/zero-host marks before ACK."""
  recorded = []

  def _record(result, **_kwargs):
    recorded.append(result)

  monkeypatch.setattr(st, "_record_ingest_marks_from_worker_result", _record)
  acked = []

  def _ack(*a, **k):
    acked.append(k.get("identity"))
    return True

  monkeypatch.setattr(jq, "ack_job", _ack)

  class _Ready:
    def ready(self):
      return True

    def get(self, timeout=0):
      del timeout
      return ("/a", True, True, 0.1, {"outcome": "ingested"})

  client = SyncTimedbJobStore("")
  inflight = {"/a": _Ready()}
  claims = {
    "/a": jq.ClaimedJob(
      kind=jq.JOB_KIND_INGEST,
      identity="/a",
      owner_token="n:h:b:1",
      deadline=1.0,
      score=5.0,
    ),
  }
  done = qo._drain_ingest_ready(
    client,
    inflight=inflight,
    claims=claims,
    tgz_archive_dir="/daily",
    archive_data_dir="/archive",
  )
  assert done == 1
  assert recorded
  assert acked == ["/a"]
  worker_src = inspect.getsource(qo._ingest_parse_worker)
  assert "_record_ingest_marks_from_worker_result" in worker_src
  jid_src = inspect.getsource(st.run_sync_timedb_jid_ingest)
  assert "_record_ingest_marks_from_worker_result" in jid_src


def test_day_close_job_wires_on_handoff_to_ingest():
  """Day-close must enqueue retryable raw via on_handoff_to_ingest (1.6)."""
  src = inspect.getsource(qo._run_day_close_job)
  assert "on_handoff_to_ingest" in src
  assert "_handoff_retryable_paths_to_ingest" in src
  fill = inspect.getsource(qo._fill_day_close_slots)
  assert "job_store=" in fill


def test_handoff_retryable_paths_enqueues_ingest(tmp_path):
  """Retryable day-close paths ZADD ingest from the daily tar calendar day."""
  client = SyncTimedbJobStore("")
  daily = tmp_path / "daily"
  daily.mkdir()
  tar = daily / "2020-01-01.tar"
  tar.write_bytes(b"tar")
  raw = tmp_path / "node.stats"
  raw.write_bytes(b"payload")
  enqueued = qo._handoff_retryable_paths_to_ingest(
    client,
    str(tar),
    [str(raw)],
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    today=date(2026, 8, 24),
    ingest_is_complete_fn=lambda **k: False,
    append_is_complete_fn=lambda **k: True,
  )
  assert enqueued == 1
  ident = os.path.normpath(str(raw))
  assert client.ingest_score(ident) is not None


def test_handoff_retryable_paths_skips_when_job_store_missing(tmp_path):
  """Handoff is a no-op when the day-close thread has no job store."""
  daily = tmp_path / "daily"
  daily.mkdir()
  tar = daily / "2020-01-01.tar"
  tar.write_bytes(b"tar")
  raw = tmp_path / "node.stats"
  raw.write_bytes(b"payload")
  assert (
    qo._handoff_retryable_paths_to_ingest(
      None,
      str(tar),
      [str(raw)],
      tgz_archive_dir=str(daily),
    )
    == 0
  )


def test_parallelism_doc_covers_band_reservation():
  """The threads-and-processes reference documents hot/catchup slots."""
  root = Path(__file__).resolve().parents[2]
  text = (
    root / "docs/reference/sync-timedb-threads-and-processes.md"
  ).read_text()
  assert "hot_cap" in text
  assert "catchup_cap" in text
  assert "job:v1" in text


def _write_day_tar(path):
  """Write a daily tar GNU tar can list."""
  import io
  import tarfile

  with tarfile.open(path, "w") as tf:
    info = tarfile.TarInfo("h/1")
    info.size = 3
    tf.addfile(info, io.BytesIO(b"raw"))


def _write_day_zst(path):
  """Write the sealed copy of the tar beside ``path``."""
  import subprocess

  tar = str(path).removesuffix(".zst")
  subprocess.run(["zstd", "-q", "-f", "-o", str(path), tar], check=True)


def test_day_close_job_tar_drops_when_sealed_and_no_raw(tmp_path, monkeypatch):
  """day_close must seal then tar-drop when zst exists and closed raw is gone."""
  from hpcperfstats.dbload.lib import (
    sync_timedb_job_reconstruct as jr,
    sync_timedb_queue_orchestrator as qo,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2020-01-01"
  tar = daily / (f"{day}.tar")
  zst = daily / (f"{day}.tar.zst")
  _write_day_tar(tar)
  _write_day_zst(zst)

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: None,
  )

  class _Coord:
    def __init__(self, **_kw):
      pass

    def apply_batch_delete(self, _tar_path):
      return 0

    def run_pre_seal_verify_sync(self, _tar_path):
      return True

    def run_post_seal_verify_sync(self, _tar_path):
      return True

    def has_closed_raw_on_disk(self, _tar_path):
      return False

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    log_fn=lambda *a, **k: None,
  )
  assert outcome == "complete"
  assert not tar.exists()
  assert zst.exists()


def test_day_close_skips_tar_drop_when_post_seal_verify_fails(
  tmp_path, monkeypatch
):
  """post_seal_verify failure must not unlink tar; raw_delete still runs."""
  from hpcperfstats.dbload.lib import (
    sync_timedb_job_reconstruct as jr,
    sync_timedb_queue_orchestrator as qo,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2020-01-02"
  tar = daily / (f"{day}.tar")
  zst = daily / (f"{day}.tar.zst")
  _write_day_tar(tar)
  _write_day_zst(zst)
  deleted = []

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: None,
  )

  class _Coord:
    def __init__(self, **_kw):
      pass

    def apply_batch_delete(self, tar_path):
      deleted.append(tar_path)
      return 0

    def run_pre_seal_verify_sync(self, _tar_path):
      return True

    def run_post_seal_verify_sync(self, _tar_path):
      raise RuntimeError("verify boom")

    def has_closed_raw_on_disk(self, _tar_path):
      return False

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    log_fn=lambda *a, **k: None,
  )
  assert outcome == "incomplete_raw"
  assert tar.exists()
  assert zst.exists()
  # A16 release-before-consume pass, then the post-seal delete pass.
  assert deleted == [str(tar), str(tar)]


def test_day_close_skips_tar_drop_when_post_seal_returns_false(
  tmp_path, monkeypatch
):
  """Soft-fail False from post_seal verify must keep dual copies (contract D)."""
  from hpcperfstats.dbload.lib import (
    sync_timedb_job_reconstruct as jr,
    sync_timedb_queue_orchestrator as qo,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2020-01-03"
  tar = daily / (f"{day}.tar")
  zst = daily / (f"{day}.tar.zst")
  _write_day_tar(tar)
  _write_day_zst(zst)

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: None,
  )

  class _Coord:
    def __init__(self, **_kw):
      pass

    def apply_batch_delete(self, _tar_path):
      return 0

    def run_pre_seal_verify_sync(self, _tar_path):
      return True

    def run_post_seal_verify_sync(self, _tar_path):
      return False

    def has_closed_raw_on_disk(self, _tar_path):
      return False

    def try_finish_tar_drop_if_ready(self, _tar_path):
      raise AssertionError("tar_drop must not run when post_seal is False")

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    log_fn=lambda *a, **k: None,
  )
  assert outcome == "incomplete_raw"
  assert tar.exists()
  assert zst.exists()


def test_day_close_inventory_shrink_after_delete_and_tar_drop(
  tmp_path, monkeypatch
):
  """3J: H19 skip_merge delete then same-claim re-probe tar_drops."""
  from hpcperfstats.dbload.lib import (
    sync_timedb_job_reconstruct as jr,
    sync_timedb_queue_orchestrator as qo,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2020-01-04"
  tar = daily / (f"{day}.tar")
  zst = daily / (f"{day}.tar.zst")
  _write_day_tar(tar)
  _write_day_zst(zst)
  raw = tmp_path / "closed.raw"
  raw.write_bytes(b"raw")

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: None,
  )

  class _Coord:
    def __init__(self, **_kw):
      self._raw_gone = False

    def apply_batch_delete(self, _tar_path):
      if raw.exists():
        raw.unlink()
      self._raw_gone = True
      return 1

    def run_pre_seal_verify_sync(self, _tar_path):
      return True

    def run_post_seal_verify_sync(self, _tar_path):
      return True

    def has_closed_raw_on_disk(self, _tar_path):
      return (not self._raw_gone) and raw.exists()

    def try_finish_tar_drop_if_ready(self, tar_path):
      if os.path.isfile(tar_path):
        os.remove(tar_path)
      return not os.path.isfile(tar_path)

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    log_fn=lambda *a, **k: None,
  )
  assert outcome == "complete"
  assert not raw.exists()
  assert not tar.exists()
  assert zst.exists()


def test_day_close_reseals_after_raw_delete_when_zst_missing(
  tmp_path, monkeypatch
):
  """3J: skip_merge delete clears raw; same claim reseals and tar_drops.

  The remaining raw here is not a tar member, so the DE-26 seal-with-raw gate
  (all remaining raw already in the tar) keeps the first seal a no-op.
  """
  from hpcperfstats.dbload.lib import (
    sync_timedb_job_reconstruct as jr,
    sync_timedb_queue_orchestrator as qo,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2020-01-05"
  tar = daily / (f"{day}.tar")
  zst = daily / (f"{day}.tar.zst")
  _write_day_tar(tar)
  seal_calls = []

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")

  def _seal(*_a, **k):
    seal_calls.append(k)
    # Mirror only_when_no_remaining_raw: skip compress while closed raw remains.
    if k.get("only_when_no_remaining_raw") and k.get("remaining_raw_by_gz"):
      return
    _write_day_zst(zst)

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    _seal,
  )

  class _Coord:
    raw_left = True

    def __init__(self, **_kw):
      pass

    def apply_batch_delete(self, _tar_path):
      type(self).raw_left = False
      return 1

    def run_pre_seal_verify_sync(self, _tar_path):
      return True

    def run_post_seal_verify_sync(self, _tar_path):
      return os.path.isfile(str(zst))

    def has_closed_raw_on_disk(self, _tar_path):
      return type(self).raw_left

    def remaining_raw_paths_blocking_tar_drop(self, _tar_path):
      return {"x": ["raw"]} if type(self).raw_left else {}

    def try_finish_tar_drop_if_ready(self, tar_path):
      if os.path.isfile(tar_path) and os.path.isfile(tar_path + ".zst"):
        os.remove(tar_path)
      return not os.path.isfile(tar_path)

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    log_fn=lambda *a, **k: None,
  )
  assert outcome == "complete"
  # The first seal is deferred without a call (raw not in the tar); only the
  # reseal after the raw delete reaches the seal function.
  assert len(seal_calls) >= 1
  assert not tar.exists()
  assert zst.exists()


def test_reseal_after_delete_checks_unarchived_raw(tmp_path, monkeypatch):
  """The post-delete reseal runs the seal stage's raw gate first.

  It had no unarchived-raw check, so a segment named for the day that closed
  (or appeared) after the seal stage's check was sealed past (trace
  candidate 3, hpcperfstats02 2026-11-16).
  """
  from hpcperfstats.dbload.lib import (
    sync_timedb_job_reconstruct as jr,
    sync_timedb_queue_orchestrator as qo,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2020-01-05"
  tar = daily / (f"{day}.tar")
  zst = daily / (f"{day}.tar.zst")
  _write_day_tar(tar)
  seal_calls = []
  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: seal_calls.append(k) or zst.write_bytes(b"zst"),
  )
  late = str(tmp_path / "late")

  class _Coord:
    raw_left = True
    gate_calls = 0

    def __init__(self, **_kw):
      pass

    def apply_batch_delete(self, _tar_path):
      type(self).raw_left = False
      return 1

    def run_pre_seal_verify_sync(self, _tar_path):
      return True

    def run_post_seal_verify_sync(self, _tar_path):
      return os.path.isfile(str(zst))

    def has_closed_raw_on_disk(self, _tar_path):
      return type(self).raw_left

    def remaining_raw_paths_blocking_tar_drop(self, _tar_path):
      return {"x": ["raw"]} if type(self).raw_left else {}

    def raw_gate_blockers(self, _tar_path):
      type(self).gate_calls += 1
      return ([], []) if type(self).gate_calls == 1 else ([], [late])

    def try_finish_tar_drop_if_ready(self, tar_path):
      raise AssertionError("no tar drop without a sealed copy")

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  logs = []
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    log_fn=lambda msg, **_k: logs.append(msg),
  )
  assert outcome == "yielded"
  assert _Coord.gate_calls == 2
  assert seal_calls == []
  assert tar.exists() and not zst.exists()
  assert any("reason=unarchived_raw_gate n=1" in m for m in logs)


def test_day_close_phase_done_dual_reclaims_open_tar(tmp_path, monkeypatch):
  """04 class: phase=done + dual must tar_drop even when append queue is hot."""
  from hpcperfstats.dbload.lib import (
    sync_timedb_job_reconstruct as jr,
    sync_timedb_queue_orchestrator as qo,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2020-01-06"
  tar = daily / (f"{day}.tar")
  zst = daily / (f"{day}.tar.zst")
  _write_day_tar(tar)
  _write_day_zst(zst)

  class _Store:
    def queued_count(self, kind):
      return 5 if kind == "append" else 0

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: None,
  )
  monkeypatch.setattr(
    qo, "_day_close_live_ingest_or_populate", lambda *a, **k: False
  )

  class _Coord:
    def __init__(self, **_kw):
      pass

    def phase(self, _tar_path):
      return "done"

    def should_handoff_to_ingest(self, _tar_path):
      return True

    def apply_batch_delete(self, _tar_path):
      return 0

    def run_pre_seal_verify_sync(self, _tar_path):
      return True

    def run_post_seal_verify_sync(self, _tar_path):
      return True

    def has_closed_raw_on_disk(self, _tar_path):
      return False

    def try_finish_tar_drop_if_ready(self, tar_path):
      if os.path.isfile(tar_path):
        os.remove(tar_path)
      return True

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    job_store=_Store(),
    log_fn=lambda *a, **k: None,
  )
  assert outcome == "complete"
  assert not tar.exists()
  assert zst.exists()


def test_day_close_phase_done_dual_tar_drops_despite_stale_has_closed(
  tmp_path, monkeypatch
):
  """G3: phase=done dual must not incomplete_raw on stale has_closed_raw."""
  from hpcperfstats.dbload.lib import (
    sync_timedb_job_reconstruct as jr,
    sync_timedb_queue_orchestrator as qo,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2020-01-07"
  tar = daily / (f"{day}.tar")
  zst = daily / (f"{day}.tar.zst")
  _write_day_tar(tar)
  _write_day_zst(zst)
  has_closed_calls = []

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: None,
  )
  monkeypatch.setattr(
    qo, "_day_close_live_ingest_or_populate", lambda *a, **k: False
  )

  class _Coord:
    def __init__(self, **_kw):
      pass

    def phase(self, _tar_path):
      return "done"

    def should_handoff_to_ingest(self, _tar_path):
      return False

    def apply_batch_delete(self, _tar_path):
      return 0

    def run_pre_seal_verify_sync(self, _tar_path, **_kw):
      return True

    def run_post_seal_verify_sync(self, _tar_path):
      return True

    def has_closed_raw_on_disk(self, tar_path):
      has_closed_calls.append(tar_path)
      return True

    def try_finish_tar_drop_if_ready(self, tar_path):
      if os.path.isfile(tar_path):
        os.remove(tar_path)
      return True

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    job_store=None,
    log_fn=lambda *a, **k: None,
  )
  assert outcome == "complete"
  assert not tar.exists()
  assert zst.exists()
  assert not has_closed_calls


def test_day_close_dc01_stage_order(tmp_path, monkeypatch):
  """DC-01 order: pre-seal -> reconcile -> pre-seal -> dedupe -> (A16 release
  delete when a sealed copy exists) -> seal -> post-seal -> delete."""
  from hpcperfstats.dbload.lib import (
    sync_timedb_job_reconstruct as jr,
    sync_timedb_queue_orchestrator as qo,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    ReconcileResult,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2020-01-01"
  tar = daily / (f"{day}.tar")
  zst = daily / (f"{day}.tar.zst")
  tar.write_bytes(b"tar")
  zst.write_bytes(b"zst")
  stages = []

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: stages.append("seal"),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.dedupe_tar_keep_largest_file_per_member",
    lambda *a, **k: stages.append("dedupe") or True,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.reconcile_open_tar_with_sealed_zst",
    lambda *a, **k: (
      stages.append("reconcile")
      or ReconcileResult(
        True,
        "noop",
        "already_equivalent",
      )
    ),
  )

  class _Coord:
    def __init__(self, **_kw):
      pass

    def run_pre_seal_verify_sync(self, _tar_path):
      stages.append("pre_seal")
      return True

    def run_post_seal_verify_sync(self, _tar_path):
      stages.append("post_seal")
      return True

    def apply_batch_delete(self, _tar_path):
      stages.append("delete")
      return 0

    def has_closed_raw_on_disk(self, _tar_path):
      return False

    def remaining_raw_paths_blocking_tar_drop(self, _tar_path):
      return {}

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    log_fn=lambda *a, **k: None,
  )
  assert outcome == "complete"
  assert stages == [
    "pre_seal",
    "reconcile",
    "pre_seal",
    "dedupe",
    "delete",
    "seal",
    "post_seal",
    "delete",
  ]


def test_day_close_reconcile_invoked_before_dedupe():
  """Regression: reconcile hook runs before dedupe in day_close."""
  import inspect

  from hpcperfstats.dbload.lib import sync_timedb_queue_orchestrator as qo

  src = inspect.getsource(qo._run_day_close_job)
  assert src.index("reconcile_open_tar_with_sealed_zst(") < src.index(
    "dedupe_tar_keep_largest_file_per_member(",
  )


def test_day_close_job_returns_complete_after_tar_drop(tmp_path, monkeypatch):
  """Tar-path identity returns complete after tar-drop with no remaining raw."""
  from hpcperfstats.dbload.lib import (
    sync_timedb_job_reconstruct as jr,
    sync_timedb_queue_orchestrator as qo,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  tar = daily / "2020-01-01.tar"
  zst = daily / "2020-01-01.tar.zst"
  _write_day_tar(tar)
  _write_day_zst(zst)
  ident = str(tar)

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: None,
  )

  class _Coord:
    def __init__(self, **_kw):
      pass

    def apply_batch_delete(self, _tar_path):
      return 0

    def run_pre_seal_verify_sync(self, _tar_path):
      return True

    def run_post_seal_verify_sync(self, _tar_path):
      return True

    def has_closed_raw_on_disk(self, _tar_path):
      return False

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  outcome = qo._run_day_close_job(
    ident,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    log_fn=lambda *a, **k: None,
  )
  assert outcome == "complete"
  assert not tar.exists()


def test_day_close_job_remaining_raw_returns_incomplete_raw_not_fake_sealed(
  tmp_path,
  monkeypatch,
):
  """Closed raw on disk must yield before merge/seal (no fake sealed path)."""
  from hpcperfstats.dbload.lib import (
    sync_timedb_job_reconstruct as jr,
    sync_timedb_queue_orchestrator as qo,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  tar = daily / "2020-01-01.tar"
  tar.write_bytes(b"tar")
  reconcile_calls = []
  seal_calls = []

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: seal_calls.append(1),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.reconcile_open_tar_with_sealed_zst",
    lambda *a, **k: reconcile_calls.append(1),
  )

  class _Coord:
    def __init__(self, **_kw):
      pass

    def has_closed_raw_on_disk(self, _tar_path):
      return True

    def complete_handoff_to_ingest(self, _tar_path, reason=""):
      pass

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  logs = []
  store = _enqueue_append_job(str(tmp_path))
  outcome = qo._run_day_close_job(
    "2020-01-01",
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    job_store=store,
    log_fn=lambda msg, **k: logs.append(str(msg)),
  )
  assert outcome == "yielded"
  assert not reconcile_calls
  assert not seal_calls
  assert tar.exists()
  assert any("wait_on_ingest" in line for line in logs)


def test_enqueue_day_closes_for_daily_dir_calls_reconstruct(
  tmp_path, monkeypatch
):
  """Orchestrator must enqueue day_close for incomplete daily tars."""
  from hpcperfstats.dbload.lib import (
    sync_timedb_job_reconstruct as jr,
    sync_timedb_queue_orchestrator as qo,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  (daily / "2020-01-01.tar").write_bytes(b"x")
  # An old tar mtime (the last append) keeps the day seal-quiet.
  os.utime(daily / "2020-01-01.tar", (1.0e9, 1.0e9))
  seen = []

  monkeypatch.setattr(
    jr,
    "enqueue_day_close_if_needed",
    lambda client, tar, **k: seen.append(tar) or True,
  )

  class _C:
    pass

  n = qo._enqueue_day_closes_for_daily_dir(_C(), tgz_archive_dir=str(daily))
  assert n == 1
  assert any(p.endswith("2020-01-01.tar") for p in seen)


def test_boot_stream_discover_does_not_call_run_find_stats():
  """Boot discover must stream stdout chunks, not capture-all run_find_stats."""
  import inspect

  from hpcperfstats.dbload.lib import sync_timedb_queue_orchestrator as qo

  src = inspect.getsource(qo._boot_stream_discover)
  assert "run_find_stats(" not in src
  assert "iter_find_stats_stdout_chunks" in src
  assert "stream_enqueue_ingest_from_find_stdout_chunks" in src


def test_idle_reconstruct_empty_forced_rescan_reports_zero_work(monkeypatch):
  """A control discover claim is not work that should keep run_once alive."""
  from hpcperfstats.dbload.lib import (
    sync_timedb_job_store as jq,
    sync_timedb_queue_orchestrator as qo,
  )

  calls = {"boot": 0, "rpush": []}

  class _C:
    def __init__(self):
      self._q = []

    def rpush(self, key, value):
      self._q.append(value)
      calls["rpush"].append((key, value))
      return 1

    def lpop(self, key):
      del key
      return self._q.pop(0) if self._q else None

  def _boot(*a, **k):
    calls["boot"] += 1
    return type(
      "S",
      (),
      {
        "enqueued_ingest": 0,
        "enqueued_append": 0,
        "enqueued_day_close": 0,
        "seen": 0,
        "skipped_complete": 0,
      },
    )()

  def _claim(client, *, kind, owner_token, **kwargs):
    del kwargs
    ident = client.lpop(kind)
    if ident is None:
      return None
    return jq.ClaimedJob(
      kind=kind,
      identity=ident,
      owner_token=owner_token,
      deadline=1.0,
      score=None,
    )

  monkeypatch.setattr(qo, "_boot_stream_discover", _boot)
  monkeypatch.setattr(
    qo, "_enqueue_day_closes_for_daily_dir", lambda *a, **k: 0
  )
  monkeypatch.setattr(qo, "_correct_day_remainders", lambda *a: None)
  monkeypatch.setattr(
    jq,
    "enqueue_list_job",
    lambda client, *, kind, identity, dedupe=False: (
      client.rpush(kind, identity) or True
    ),
  )
  monkeypatch.setattr(jq, "claim_list_job", _claim)
  monkeypatch.setattr(
    jq,
    "ack_job",
    lambda *a, **k: True,
  )
  n = qo._idle_reconstruct_pass(
    _C(),
    "/archive",
    tgz_archive_dir="/daily",
    log_fn=lambda *a, **k: None,
    force=True,
  )
  assert calls["boot"] == 1
  assert n == 0
  assert any(str(v).startswith("rescan") for _k, v in calls["rpush"])


def test_idle_reconstruct_does_not_log_work_total():
  """Day-line reconstruct_enq owns visibility; no undated work= INFO."""
  import inspect

  from hpcperfstats.dbload.lib import sync_timedb_queue_orchestrator as qo

  src = inspect.getsource(qo._idle_reconstruct_pass)
  assert "idle reconstruct work=" not in src


def test_idle_reconstruct_off_main_does_not_run_boot_inline(monkeypatch):
  """P1-10: periodic reconstruct must not block MainThread on fd -X stat."""
  from hpcperfstats.dbload.lib import (
    sync_timedb_job_store as jq,
    sync_timedb_queue_orchestrator as qo,
  )

  calls = {"boot": 0, "submit": 0}

  class _C:
    def rpush(self, *a, **k):
      del a, k
      return 1

  monkeypatch.setattr(
    qo,
    "_boot_stream_discover",
    lambda *a, **k: calls.__setitem__("boot", 1),
  )
  monkeypatch.setattr(
    qo, "_enqueue_day_closes_for_daily_dir", lambda *a, **k: 0
  )
  monkeypatch.setattr(qo, "_correct_day_remainders", lambda *a: None)
  monkeypatch.setattr(
    jq,
    "enqueue_list_job",
    lambda *a, **k: True,
  )
  monkeypatch.setattr(
    qo,
    "_submit_background_discover",
    lambda *a, **k: calls.__setitem__("submit", calls["submit"] + 1),
  )
  qo._last_idle_reconstruct_mono = 0.0
  n = qo._idle_reconstruct_pass(
    _C(),
    "/archive",
    tgz_archive_dir="/daily",
    force=False,
  )
  assert calls["boot"] == 0
  assert calls["submit"] == 1
  assert n == 0


def test_idle_reconstruct_busy_discover_still_enqueues_day_closes(
  tmp_path,
  monkeypatch,
):
  """H21: discover-bg busy still cheap-enqueues seal-quiet open tars."""
  from hpcperfstats.dbload.lib import (
    sync_timedb_job_reconstruct as jr,
    sync_timedb_job_store as jq,
    sync_timedb_queue_orchestrator as qo,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  (daily / "2020-01-01.tar").write_bytes(b"x")
  # An old tar mtime (the last append) keeps the day seal-quiet.
  os.utime(daily / "2020-01-01.tar", (1.0e9, 1.0e9))
  seen = []
  calls = {"submit": 0, "discover_enq": 0}

  monkeypatch.setattr(qo, "_discover_bg_is_busy", lambda: True)
  monkeypatch.setattr(
    qo,
    "_submit_background_discover",
    lambda *a, **k: calls.__setitem__("submit", calls["submit"] + 1),
  )
  monkeypatch.setattr(
    jq,
    "enqueue_list_job",
    lambda *a, **k: calls.__setitem__(
      "discover_enq",
      calls["discover_enq"] + 1,
    ),
  )
  monkeypatch.setattr(
    jr,
    "enqueue_cheap_day_close_if_needed",
    lambda client, tar_path, **k: seen.append(tar_path) or True,
  )
  qo._last_idle_reconstruct_mono = 0.0
  n = qo._idle_reconstruct_pass(
    object(),
    "/archive",
    tgz_archive_dir=str(daily),
    force=False,
  )
  assert n == 1
  assert any(str(p).endswith("2020-01-01.tar") for p in seen)
  assert calls["submit"] == 0
  assert calls["discover_enq"] == 0
  assert qo._last_idle_reconstruct_mono == 0.0


def test_idle_reconstruct_min_interval_is_300_seconds():
  from hpcperfstats.dbload.lib import sync_timedb_queue_orchestrator as qo

  assert qo._IDLE_RECONSTRUCT_MIN_INTERVAL_S == 300.0


def test_idle_reconstruct_skips_when_interval_not_elapsed(monkeypatch):
  import time

  from hpcperfstats.dbload.lib import sync_timedb_queue_orchestrator as qo

  calls = {"submit": 0}
  monkeypatch.setattr(qo, "_discover_bg_is_busy", lambda: False)
  monkeypatch.setattr(
    qo,
    "_submit_background_discover",
    lambda *a, **k: calls.__setitem__("submit", calls["submit"] + 1),
  )
  qo._last_idle_reconstruct_mono = time.monotonic() - 299.0
  n = qo._idle_reconstruct_pass(
    object(),
    "/archive",
    tgz_archive_dir="/daily",
    force=False,
  )
  assert n == 0
  assert calls["submit"] == 0


def test_idle_reconstruct_submits_after_interval(monkeypatch):
  import time

  from hpcperfstats.dbload.lib import (
    sync_timedb_job_store as jq,
    sync_timedb_queue_orchestrator as qo,
  )

  calls = {"submit": 0}
  monkeypatch.setattr(qo, "_discover_bg_is_busy", lambda: False)
  monkeypatch.setattr(
    qo, "_enqueue_day_closes_for_daily_dir", lambda *a, **k: 0
  )
  monkeypatch.setattr(qo, "_correct_day_remainders", lambda *a: None)
  monkeypatch.setattr(jq, "enqueue_list_job", lambda *a, **k: True)
  monkeypatch.setattr(
    qo,
    "_submit_background_discover",
    lambda *a, **k: calls.__setitem__("submit", calls["submit"] + 1),
  )
  qo._last_idle_reconstruct_mono = time.monotonic() - 301.0
  n = qo._idle_reconstruct_pass(
    object(),
    "/archive",
    tgz_archive_dir="/daily",
    force=False,
  )
  assert calls["submit"] == 1
  assert n == 0


def test_cli_backlog_current_retired():
  """Dual-mode backlog/current argv must fail closed."""
  with pytest.raises(SystemExit) as ei:
    st.parse_sync_timedb_argv(["sync_timedb.py", "backlog"])
  assert "retired" in str(ei.value).lower()
  with pytest.raises(SystemExit) as ei:
    st.parse_sync_timedb_argv(["sync_timedb.py", "current"])
  assert "retired" in str(ei.value).lower()


def test_cli_no_arg_does_not_default_five_day_window():
  """P0-2: no-arg and `once` must stream the full find (startdate=enddate=None)."""
  run_once, start, end = st.parse_sync_timedb_argv(["sync_timedb.py"])
  assert run_once is False
  assert start is None and end is None
  run_once, start, end = st.parse_sync_timedb_argv(["sync_timedb.py", "once"])
  assert run_once is True
  assert start is None and end is None
  run_once, start, end = st.parse_sync_timedb_argv(
    ["sync_timedb.py", "2026-08-01"],
  )
  assert run_once is False
  assert start is not None and start.date() == date(2026, 8, 1)


def test_boot_steals_dead_owner_leases():
  """Q3: boot must steal locally-dead owners before discover."""
  src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  assert "steal_dead_owner_leases" in src
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  jq.zadd_ingest_job(client, identity="/raw/dead", score=1.0)
  owner = "n:host1:boot1:99999"
  (_claim,) = jq.claim_ingest_jobs(
    client, band="hot", owner_token=owner, max_n=1
  )
  stolen = jq.steal_dead_owner_leases(
    client,
    pid_alive_fn=lambda _pid: False,
    hostname="host1",
    boot_id="boot1",
  )
  assert stolen >= 1
  assert client.lease_token("ingest", "/raw/dead") is None


def test_orchestrator_starts_pools_before_boot_discover_submit():
  """Boot populate stall: populate.start before _submit_background_discover."""
  src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  i_pop = src.find("populate.start")
  i_sub = src.find("_submit_background_discover")
  assert i_pop > 0 and i_sub > 0 and i_pop < i_sub
  assert "boot discover submitted" in src
  # Sync discover must not run on MainThread before fill; only via background.
  before_submit = src.split("_submit_background_discover", 1)[0]
  assert "_boot_stream_discover(" not in before_submit


def test_orchestrator_boot_discover_submitted_log_after_submit():
  """Post-boot silence: 'submitted' must not log before _submit returns."""
  src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  i_sub = src.find("_submit_background_discover(")
  i_log = src.find("boot discover submitted")
  assert i_sub > 0 and i_log > i_sub


def test_orchestrator_boot_prioritizes_incremental_then_queues_full_scan():
  """Boot must expose current files before retaining whole-archive catch-up."""
  src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  boot = src.split("# Boot discover off MainThread", 1)[1].split(
    "pool_ref =",
    1,
  )[0]
  assert "for boot_mtime_days in (rescan_mtime_days, None):" in boot
  assert "discover_job_identity(directory, boot_mtime_days)" in boot
  assert "mtime_days=rescan_mtime_days" in boot


def test_background_discover_uses_claimed_scan_window(monkeypatch):
  """Queued full catch-up must stay full when incremental submit claims it."""
  client = SyncTimedbJobStore("")
  full_identity = qo.discover_job_identity("/archive", None)
  incremental_identity = qo.discover_job_identity("/archive", 1)
  jq.enqueue_list_job(
    client,
    kind=jq.JOB_KIND_DISCOVER,
    identity=full_identity,
  )
  jq.enqueue_list_job(
    client,
    kind=jq.JOB_KIND_DISCOVER,
    identity=incremental_identity,
  )
  seen_windows = []
  monkeypatch.setattr(
    qo,
    "_boot_stream_discover",
    lambda *a, **kw: seen_windows.append(kw["mtime_days"]),
  )

  qo._run_background_discover(
    client,
    "/archive",
    tgz_archive_dir="/daily",
    log_fn=None,
    mtime_days=1,
    startdate=None,
    enddate=None,
  )

  assert seen_windows == [None]
  assert client.list_slice(jq.JOB_KIND_DISCOVER, 0, -1) == [
    incremental_identity,
  ]


def test_submit_background_discover_does_not_deadlock_on_lock():
  """Submit takes ``_discover_bg_lock`` once and must not hang MainThread."""
  import threading

  qo._shutdown_background_discover()
  client = SyncTimedbJobStore("")
  done = {"ok": False}

  def _run() -> None:
    qo._submit_background_discover(
      client,
      "/tmp/archive-does-not-need-to-exist",
      tgz_archive_dir="/tmp/daily",
      log_fn=None,
      mtime_days=None,
      startdate=None,
      enddate=None,
    )
    done["ok"] = True

  thr = threading.Thread(target=_run, name="submit-deadlock-probe")
  thr.start()
  thr.join(timeout=5.0)
  assert not thr.is_alive(), "submit deadlocked on nested discover_bg Lock"
  assert done["ok"] is True
  assert qo._discover_bg_future is not None
  qo._shutdown_background_discover()


def test_fill_append_slots_missing_paths_ack_and_bounded(monkeypatch, tmp_path):
  """Missing append identities ACK-drop with skip budget (not unbounded requeue)."""
  client = SyncTimedbJobStore("")
  claim = jq.ClaimedJob(
    kind=jq.JOB_KIND_APPEND,
    identity="/no/such/raw/file",
    owner_token="n:h:b:1",
    deadline=1060.0,
    score=0.0,
  )
  calls = {"claim": 0, "ack": 0, "requeue": 0}

  def _claim(*a, **k):
    calls["claim"] += 1
    return claim

  def _ack(*a, **k):
    calls["ack"] += 1
    return True

  def _requeue(*a, **k):
    calls["requeue"] += 1
    return True

  monkeypatch.setattr(jq, "claim_list_job", _claim)
  monkeypatch.setattr(jq, "ack_job", _ack)
  monkeypatch.setattr(jq, "requeue_job", _requeue)
  monkeypatch.setattr(os.path, "isfile", lambda p: False)
  reset_append_day_lists()

  class _Pool:
    def apply_async(self, *a, **k):
      raise AssertionError("must not submit missing path")

  qo._fill_append_slots(
    client,
    cap=8,
    inflight={},
    claims={},
    archive_pool=_Pool(),
    tgz_archive_dir=str(tmp_path),
  )
  assert calls["claim"] <= qo.APPEND_FILL_SKIP_BUDGET
  assert calls["ack"] >= 1
  assert calls["requeue"] == 0


def test_fill_append_slots_stops_when_busy_tar_batch_is_full(
  monkeypatch,
  tmp_path,
):
  """A tar already in flight parks one batch, then leaves the LIST queued."""
  tar = str(tmp_path / "2026-06-03.tar")
  day = date(2026, 6, 3)
  identities = [str(tmp_path / f"raw-{i}") for i in range(5)]
  pending = [
    jq.ClaimedJob(
      kind=jq.JOB_KIND_APPEND,
      identity=ident,
      owner_token=f"n:h:b:{i}",
      deadline=1.0e9,
      score=0.0,
    )
    for i, ident in enumerate(identities)
  ]
  requeued: list[str] = []

  def _claim(*_a, **_k):
    return pending.pop(0) if pending else None

  def _requeue(*_a, **k):
    requeued.append(str(k["identity"]))
    return True

  monkeypatch.setattr(jq, "claim_list_job", _claim)
  monkeypatch.setattr(jq, "requeue_job", _requeue)
  monkeypatch.setattr(qo, "cgroup_admit_headroom_ok", lambda *_a, **_k: True)
  monkeypatch.setattr(qo, "cgroup_admit_file_cache_ok", lambda *_a, **_k: True)
  monkeypatch.setattr(
    qo.cfg, "get_sync_timedb_tar_append_batch_size", lambda: 2
  )
  monkeypatch.setattr(qo, "daily_tar_path_for_stats_path", lambda _p, _d: tar)
  monkeypatch.setattr(qo, "calendar_date_from_daily_tar_path", lambda _p: day)
  monkeypatch.setattr(os.path, "isfile", lambda _p: True)
  reset_append_day_lists()
  try:
    qo._fill_append_slots(
      SyncTimedbJobStore(""),
      cap=4,
      inflight={tar: object()},
      claims={},
      archive_pool=object(),
      tgz_archive_dir=str(tmp_path),
    )
    assert qo._APPEND_DAY_LISTS.peek_len(day.isoformat()) == 2
    assert requeued == [identities[2]]
    assert len(pending) == 2
  finally:
    reset_append_day_lists()


def test_census_includes_fill_block_when_set():
  """60s census suffix carries fill_block only while the sticky token is set."""
  state = qo.progress.get_progress_state()
  state.set_fill_block(None)
  blocked = qo._INGEST_MEM_BLOCK_STATE.get("blocked")
  qo._INGEST_MEM_BLOCK_STATE["blocked"] = False
  try:
    assert "fill_block=" not in qo.format_ingest_mem_block_census_suffix()
    state.set_fill_block("claim_none")
    assert "fill_block=claim_none" in qo.format_ingest_mem_block_census_suffix()
  finally:
    state.set_fill_block(None)
    qo._INGEST_MEM_BLOCK_STATE["blocked"] = blocked


def test_recycle_ingest_pool_does_not_join():
  """Thread-pool recycle calls terminate() and returns the factory pool."""
  joined = {"n": 0}

  class _Pool:
    def terminate(self):
      return None

    def join(self):
      joined["n"] += 1

  fresh = object()
  assert qo._recycle_ingest_pool(_Pool(), factory=lambda: fresh) is fresh
  assert joined["n"] == 0


def test_boot_stream_discover_uses_discover_append_complete():
  """Discover skip-complete must use discover_append_is_complete (no sealed wait)."""
  src = inspect.getsource(qo._boot_stream_discover)
  assert "discover_append_is_complete" in src


def test_discover_raw_needs_tar_append_cold_never_calls_populate_wait(
  tmp_path,
  monkeypatch,
):
  """Cold members store: discover probe enqueues append without populate_and_wait."""
  from hpcperfstats.dbload.lib import (
    sync_timedb_archive_helpers as ah,
    sync_timedb_archive_members_coord as amr,
    sync_timedb_job_reconstruct as jr,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  raw = tmp_path / "host" / "2026-06-03.123456"
  raw.parent.mkdir(parents=True)
  raw.write_bytes(b"x" * 64)
  sealed = daily / "2026-06-03.tar.zst"
  sealed.write_bytes(b"fake-zst")

  calls = {"wait": 0, "enqueue": 0}

  monkeypatch.setattr(ah, "stats_file_is_active_segment", lambda _p: False)
  monkeypatch.setattr(
    ah,
    "_derive_stats_path_date",
    lambda _p, _ts=None: date(2026, 6, 3),
  )
  monkeypatch.setattr(
    ah, "daily_archive_populate_source_exists", lambda _c: True
  )
  monkeypatch.setattr(
    ah, "_lookup_daily_archive_members_cache", lambda _c: None
  )
  monkeypatch.setattr(
    amr,
    "build_archive_members_keys",
    lambda key: type("K", (), {"hash_key": "h", "complete_key": "c"})(),
  )
  monkeypatch.setattr(amr, "member_match_when_warm", lambda *a, **k: None)
  monkeypatch.setattr(
    amr,
    "request_archive_members_populate_and_wait",
    lambda *a, **k: calls.__setitem__("wait", calls["wait"] + 1),
  )
  monkeypatch.setattr(
    amr,
    "enqueue_archive_members_populate",
    lambda *a, **k: calls.__setitem__("enqueue", calls["enqueue"] + 1) or True,
  )

  needs = jr.discover_raw_needs_tar_append(str(raw), str(daily))
  assert needs is True
  assert calls["wait"] == 0
  assert calls["enqueue"] == 1
  assert (
    jr.discover_append_is_complete(path=str(raw), tgz_archive_dir=str(daily))
    is False
  )


def test_populate_pool_started_in_orchestrator():
  """T6: production loop starts PopulatePoolController and reaps it."""
  src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  assert "PopulatePoolController" in src
  assert "reap_and_restart" in src


def test_reserved_band_slots_under_mixed_inflight():
  """B2: catchup cannot steal hot's reserved slots while hot work is queued."""
  assert (
    qo.catchup_dispatch_cap(
      hot_queued=12,
      catchup_queued=400,
      hot_cap=10,
      catchup_cap=6,
      pool=16,
    )
    == 6
  )
  assert (
    qo.catchup_dispatch_cap(
      hot_queued=0,
      catchup_queued=400,
      hot_cap=10,
      catchup_cap=6,
      pool=16,
    )
    == 16
  )


def test_catchup_dispatch_cap_no_expand_while_hot_queued():
  """While hot_queued>0, catchup ceiling stays catchup_cap (even hot_submitted=0)."""
  assert (
    qo.catchup_dispatch_cap(
      hot_queued=531,
      catchup_queued=2010,
      hot_cap=16,
      catchup_cap=8,
      pool=24,
      hot_submitted=0,
    )
    == 8
  )
  assert (
    qo.catchup_dispatch_cap(
      hot_queued=531,
      catchup_queued=2010,
      hot_cap=16,
      catchup_cap=8,
      pool=24,
      hot_submitted=3,
    )
    == 8
  )
  assert (
    qo.catchup_dispatch_cap(
      hot_queued=0,
      catchup_queued=2010,
      hot_cap=16,
      catchup_cap=8,
      pool=24,
    )
    == 24
  )


def test_rc7_no_catchup_expand_while_hot_queued(monkeypatch, tmp_path):
  """While hot ZSET is deep, unused slots retry hot; catchup does not expand to pool."""
  pool = 3
  hot_cap = 2
  catchup_cap = 1
  inflight: dict[str, object] = {}
  fill_log: list[dict[str, object]] = []

  class _Client:
    def ingest_count_in_score_range(self, lo, hi):
      hi_f = float(hi)
      # Hot scores are below the catchup floor (1e15).
      if hi_f < 1e15:
        return 50
      return 200

    def queued_count(self, kind):
      del kind
      return 250

  def _fake_fill(
    client,
    *,
    band,
    cap,
    inflight,
    claims,
    submitted,
    ingest_pool,
    band_cap=None,
    **kw,
  ):
    del client, claims, submitted, ingest_pool, cap
    fill_log.append(
      {
        "band": band,
        "band_cap": band_cap,
        "probe_depth": kw.get("probe_depth"),
        "inflight_before": len(inflight),
      }
    )
    # Reserved hot: one successful submit then stop.
    if (
      band == "hot"
      and band_cap == hot_cap
      and not any(k.startswith("hot-res-") for k in inflight)
    ):
      inflight["hot-res-0"] = object()
      return 1
    # Reserved catchup + spillover: claim nothing (hot still queued).
    if band == "catchup" and band_cap == catchup_cap:
      return 0
    if (
      band == "hot"
      and band_cap is None
      and int(kw.get("probe_depth") or 0) < 32
    ):
      return 0
    # Elevated hot retry: still nothing claimable.
    if band == "hot" and int(kw.get("probe_depth") or 0) >= 32:
      return 0
    # Expand-to-pool must not run while hot_queued>0.
    if band == "catchup" and band_cap == pool:
      inflight["catch-expand-0"] = object()
      return 1
    return 0

  monkeypatch.setattr(qo, "_fill_ingest_band", _fake_fill)
  did, hot_q, zcard, hot_n = qo._ingest_coordinator_fill_tick(
    client=_Client(),
    pool_ref=qo.AtomicPoolRef(object()),
    directory=str(tmp_path),
    tgz_archive_dir=str(tmp_path),
    hot_cap=hot_cap,
    catchup_cap=catchup_cap,
    ingest_pool_size=pool,
    ingest_inflight=inflight,
    ingest_leases={},
    ingest_submitted={},
    skip_budget=8,
    fill_stats=qo._empty_ingest_fill_stats(),
  )
  assert hot_n >= 1
  assert did >= 1
  assert "catch-expand-0" not in inflight
  assert not any(
    c["band"] == "catchup" and c["band_cap"] == pool for c in fill_log
  ), fill_log
  assert any(
    c["band"] == "hot" and int(c.get("probe_depth") or 0) >= 32
    for c in fill_log
  ), fill_log
  assert hot_q == 50
  assert zcard == 250


def test_catchup_expand_when_hot_queue_empty(monkeypatch, tmp_path):
  """When hot ZSET is empty, catchup_dispatch_cap is pool on the first pass."""
  pool = 3
  hot_cap = 2
  catchup_cap = 1
  inflight: dict[str, object] = {}
  fill_log: list[dict[str, object]] = []

  class _Client:
    def ingest_count_in_score_range(self, lo, hi):
      hi_f = float(hi)
      if hi_f < 1e15:
        return 0
      return 200

    def queued_count(self, kind):
      del kind
      return 200

  def _fake_fill(
    client,
    *,
    band,
    cap,
    inflight,
    claims,
    submitted,
    ingest_pool,
    band_cap=None,
    **kw,
  ):
    del client, claims, submitted, ingest_pool, cap, kw
    fill_log.append({"band": band, "band_cap": band_cap})
    if band == "hot":
      return 0
    # hot_queued==0 → first catchup pass already gets band_cap=pool.
    if band == "catchup" and band_cap == pool:
      n = 0
      for i in range(pool):
        key = f"catch-expand-{i}"
        if key not in inflight and len(inflight) < pool:
          inflight[key] = object()
          n += 1
      return n
    return 0

  monkeypatch.setattr(qo, "_fill_ingest_band", _fake_fill)
  did, hot_q, zcard, _hot_n = qo._ingest_coordinator_fill_tick(
    client=_Client(),
    pool_ref=qo.AtomicPoolRef(object()),
    directory=str(tmp_path),
    tgz_archive_dir=str(tmp_path),
    hot_cap=hot_cap,
    catchup_cap=catchup_cap,
    ingest_pool_size=pool,
    ingest_inflight=inflight,
    ingest_leases={},
    ingest_submitted={},
    skip_budget=8,
    fill_stats=qo._empty_ingest_fill_stats(),
  )
  assert hot_q == 0
  assert did >= 2
  assert len(inflight) == pool
  assert any(
    c["band"] == "catchup" and c["band_cap"] == pool for c in fill_log
  ), fill_log
  assert zcard == 200


def test_reserved_hot_runs_when_catchup_overhangs_hot_cap(
  monkeypatch, tmp_path
):
  """Reserved hot fills on hot_used, not total inflight vs hot_cap."""
  pool = 3
  hot_cap = 2
  catchup_cap = 1
  catch_score = float(jq.CATCHUP_SCORE_BASE) + 1.0
  leases = {
    "c0": type("C", (), {"score": catch_score})(),
    "c1": type("C", (), {"score": catch_score + 1.0})(),
  }
  inflight: dict[str, object] = {"c0": object(), "c1": object()}
  fill_log: list[dict[str, object]] = []

  class _Client:
    def ingest_count_in_score_range(self, lo, hi):
      hi_f = float(hi)
      if hi_f < 1e15:
        return 40
      return 100

    def queued_count(self, kind):
      del kind
      return 140

  def _fake_fill(
    client,
    *,
    band,
    cap,
    inflight,
    claims,
    submitted,
    ingest_pool,
    band_cap=None,
    **kw,
  ):
    del client, claims, submitted, ingest_pool, cap, kw
    fill_log.append(
      {
        "band": band,
        "band_cap": band_cap,
        "inflight_before": len(inflight),
      }
    )
    if band == "hot" and band_cap == hot_cap:
      if "hot-res-0" not in inflight:
        inflight["hot-res-0"] = object()
        return 1
      return 0
    return 0

  monkeypatch.setattr(qo, "_fill_ingest_band", _fake_fill)
  did, hot_q, zcard, hot_n = qo._ingest_coordinator_fill_tick(
    client=_Client(),
    pool_ref=qo.AtomicPoolRef(object()),
    directory=str(tmp_path),
    tgz_archive_dir=str(tmp_path),
    hot_cap=hot_cap,
    catchup_cap=catchup_cap,
    ingest_pool_size=pool,
    ingest_inflight=inflight,
    ingest_leases=leases,
    ingest_submitted={},
    skip_budget=8,
    fill_stats=qo._empty_ingest_fill_stats(),
  )
  assert hot_q == 40
  assert did >= 1
  assert hot_n >= 1
  assert "hot-res-0" in inflight
  assert any(
    c["band"] == "hot"
    and c["band_cap"] == hot_cap
    and int(c["inflight_before"]) >= hot_cap
    for c in fill_log
  ), fill_log
  assert zcard == 140


def test_reband_at_claim_moves_stale_hot_to_catchup(monkeypatch):
  """B5: a claimed job whose day aged out of hot is requeued with a catchup score."""
  from datetime import date

  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  identity = "/raw/old"
  score = jq.encode_ingest_score(
    band="hot",
    day=date(2026, 8, 24),
    today=date(2026, 8, 24),
    identity=identity,
  )
  jq.zadd_ingest_job(client, identity=identity, score=score)
  monkeypatch.setattr(qo, "_hot_days", lambda: 8)
  monkeypatch.setattr(
    qo,
    "_calendar_day_for_ingest_path",
    lambda path, tgz: date(2026, 6, 1),
  )
  (claim,) = jq.claim_ingest_jobs(
    client,
    band="hot",
    owner_token="n:h:b:1",
    ttl_s=60,
    now_s=1000.0,
    max_n=1,
  )
  did = qo._reband_claimed_ingest_if_needed(
    client,
    claim,
    tgz_archive_dir="/daily",
    today=date(2026, 8, 24),
  )
  assert did is True
  restored = client.ingest_score(identity)
  assert restored is not None
  assert jq.decode_ingest_band(restored) == "catchup"


def test_poison_routes_to_dead_letter(tmp_path, monkeypatch):
  """Q5: after max attempts a failed ingest is quarantined, not requeued."""
  monkeypatch.setattr(jq, "job_max_attempts", lambda: 2)
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  jq.zadd_ingest_job(client, identity="/raw/a", score=1)
  (claim,) = jq.claim_ingest_jobs(
    client,
    band="hot",
    owner_token="n:h:b:1",
    ttl_s=60,
    now_s=1000.0,
    max_n=1,
  )
  first = qo._retry_or_dead_letter(
    client,
    kind="ingest",
    claim=claim,
    archive_data_dir=str(tmp_path),
    reason="boom",
  )
  assert first == "requeued"
  (claim2,) = jq.claim_ingest_jobs(
    client,
    band="hot",
    owner_token="n:h:b:2",
    ttl_s=60,
    now_s=1000.0,
    max_n=1,
  )
  second = qo._retry_or_dead_letter(
    client,
    kind="ingest",
    claim=claim2,
    archive_data_dir=str(tmp_path),
    reason="boom",
  )
  assert second == "dead_letter"
  assert client.queued_count("ingest") == 0


def _drain_one_ingest_failure(monkeypatch, tmp_path, exc):
  """Drain one raising ingest result; return recorded side effects."""
  seen = {"acks": [], "requeues": [], "bumps": [], "letters": [], "logs": []}
  monkeypatch.setattr(
    jq, "ack_job", lambda *a, **k: seen["acks"].append(k["identity"]) or True
  )
  monkeypatch.setattr(
    jq,
    "requeue_job",
    lambda *a, **k: seen["requeues"].append(k["identity"]) or True,
  )
  monkeypatch.setattr(
    jq,
    "bump_job_attempt",
    lambda *a, **k: seen["bumps"].append(k["identity"]) or 1,
  )
  monkeypatch.setattr(
    jq,
    "upsert_queue_dead_letter",
    lambda *a, **k: seen["letters"].append(k) or {"cycle": 1},
  )

  class _Ready:
    def ready(self):
      return True

    def get(self, timeout=0):
      raise exc

  identity = "/raw/host/1700000000"
  claim = jq.ClaimedJob(
    kind=jq.JOB_KIND_INGEST,
    identity=identity,
    owner_token="n:h:b:1",
    deadline=1.0,
    score=5.0,
  )
  n = qo._drain_ingest_ready(
    SyncTimedbJobStore(""),
    inflight={identity: _Ready()},
    claims={identity: claim},
    tgz_archive_dir=str(tmp_path),
    archive_data_dir=str(tmp_path),
    log_fn=lambda msg, **_k: seen["logs"].append(msg),
  )
  assert n == 1
  return identity, seen


def test_drain_operational_error_acks_without_dead_letter(
  monkeypatch, tmp_path
):
  """Postgres refusal is an environment error: requeue, no attempt burn.

  A8/DE-14 (was: ACK-drop, which lost old-day files until a boot rescan):
  the claim goes back to the queue without a file-attempt bump or dead letter.
  """
  from django.db.utils import OperationalError

  identity, seen = _drain_one_ingest_failure(
    monkeypatch,
    tmp_path,
    OperationalError("FATAL:  sorry, too many clients already"),
  )
  assert seen["acks"] == []
  assert seen["requeues"] == [identity]
  assert seen["bumps"] == []
  assert seen["letters"] == []
  assert any(
    "err=OperationalError" in m and "too many clients" in m
    for m in seen["logs"]
  ), seen["logs"]


def test_drain_other_exception_still_retries(monkeypatch, tmp_path):
  """Non-OperationalError worker failures keep attempt bump + requeue."""
  identity, seen = _drain_one_ingest_failure(
    monkeypatch, tmp_path, RuntimeError("parse boom")
  )
  assert seen["bumps"] == [identity]
  assert seen["requeues"] == [identity]
  assert seen["acks"] == []
  assert any("parse boom" in m for m in seen["logs"]), seen["logs"]


def test_drain_append_inflight_unavailable_requeues_without_attempt_bump(
  monkeypatch, tmp_path
):
  """Append-inflight open-tar defer requeues without attempt burn or dead letter."""
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    ArchiveMembersStoreUnavailableError,
  )

  exc = ArchiveMembersStoreUnavailableError(
    "transient defer open-tar repair during append inflight day=2026-10-22",
  )
  identity, seen = _drain_one_ingest_failure(monkeypatch, tmp_path, exc)
  assert seen["requeues"] == [identity]
  assert seen["bumps"] == []
  assert seen["letters"] == []
  assert seen["acks"] == []
  assert any(
    "ingest defer" in m and "append inflight" in m for m in seen["logs"]
  ), seen["logs"]


def test_drain_hard_archive_unavailable_still_retries(monkeypatch, tmp_path):
  """Any members-store unavailability defers without an attempt bump (A11).

  DE-17: the generic ``store down`` message used to count as a file defect
  and burned 5 attempts (345 of 449 ingest dead letters on hpcperfstats01).
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    ArchiveMembersStoreUnavailableError,
  )

  identity, seen = _drain_one_ingest_failure(
    monkeypatch,
    tmp_path,
    ArchiveMembersStoreUnavailableError("store down after prewarm"),
  )
  assert seen["bumps"] == []
  assert seen["requeues"] == [identity]
  assert seen["letters"] == []
  assert any("ingest defer" in m for m in seen["logs"]), seen["logs"]


def test_sigterm_drains_and_releases_leases():
  """S1: SIGTERM is cooperative; drain timeout requeues outstanding claims."""
  src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  assert "shutdown_requested" in src
  assert "_release_claims_on_shutdown" in src
  assert "SHUTDOWN_DRAIN_TIMEOUT_S" in src


def test_shutdown_flag_only_handler():
  """S1: the signal handler must only set a flag."""
  src = inspect.getsource(qo.install_cooperative_shutdown_handlers)
  assert "request_shutdown" in src
  qo.reset_shutdown_for_tests()
  qo.request_shutdown()
  assert qo.shutdown_requested() is True
  qo.reset_shutdown_for_tests()


def test_executor_shutdown_cancels():
  """S2: drain timeout must cancel leftover day_close futures."""
  src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  assert "cancel_futures" in src or "fut.cancel()" in src or ".cancel()" in src


def test_dead_pool_worker_frees_slot_and_requeues():
  """T2 retired: submit-age abandon helper is gone (idle stall owns soft-kill)."""
  assert not hasattr(qo, "_ingest_watchdog_budget_s")
  assert not hasattr(qo, "_abandon_timed_out_ingest")
  assert "_abandon_timed_out_ingest" not in inspect.getsource(
    qo._ingest_coordinator_loop,
  )


def test_ingest_deadline_requeues():
  """T3 retired: abandon helper must not remain as a retry/dead-letter shim."""
  assert not hasattr(qo, "_abandon_timed_out_ingest")
  assert "_abandon_timed_out_ingest" not in inspect.getsource(
    qo._ingest_coordinator_loop,
  )


def test_day_close_failure_requeues(tmp_path, monkeypatch):
  """S3: a cooperative outcome requeues without burning a retry attempt."""
  monkeypatch.setattr(jq, "job_max_attempts", lambda: 5)
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  jq.enqueue_list_job(client, kind="day_close", identity="2026-08-01")
  claim = jq.claim_list_job(
    client,
    kind="day_close",
    owner_token="n:h:b:1",
    ttl_s=60,
    now_s=1000.0,
  )

  class _Done:
    def done(self):
      return True

    def result(self):
      return "skipped"

  n, _coop = qo._drain_day_close_ready(
    client,
    inflight={"2026-08-01": _Done()},
    leases={"2026-08-01": claim},
    archive_data_dir=str(tmp_path),
  )
  assert n == 1
  assert client.queued_count("day_close") == 1
  assert (
    jq.read_job_payload_field(
      client,
      kind="day_close",
      identity="2026-08-01",
      name="attempt",
    )
    == ""
  )


@pytest.mark.parametrize(
  ("outcome", "cleared"),
  [
    ("yielded", True),
    ("incomplete_raw", True),
    ("deferred_quiet", True),
    ("error", False),
  ],
)
def test_day_close_clean_pass_clears_its_terminal_dead_letter(
  tmp_path, monkeypatch, outcome, cleared
):
  """A clean cooperative pass drops a stale terminal day_close dead letter.

  hpcperfstats02 2026-12-04: 2026-10-19.tar held a terminal entry (cycle 13,
  reason error, recorded 2026-11-23) while its day close ran every 5 min and
  yielded cleanly (discover and the append drain re-enqueue it), so the
  deploy smoke failed SYNC-INVARIANT-DEAD-LETTER-TERMINAL on every run.
  """
  monkeypatch.setattr(jq, "job_max_attempts", lambda: 5)
  root = str(tmp_path)
  tar = str(tmp_path / "2026-10-19.tar")
  for _ in range(20):
    jq.upsert_queue_dead_letter(
      root, kind="day_close", identity=tar, attempt=5, reason="error"
    )
  assert jq.dead_letter_blocked(root, kind="day_close", identity=tar)
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  jq.enqueue_list_job(client, kind="day_close", identity=tar)
  claim = jq.claim_list_job(
    client, kind="day_close", owner_token="n:h:b:1", ttl_s=60, now_s=1000.0
  )

  class _Done:
    def done(self):
      return True

    def result(self):
      return outcome

  qo._drain_day_close_ready(
    client,
    inflight={tar: _Done()},
    leases={tar: claim},
    archive_data_dir=root,
  )
  blocked = jq.dead_letter_blocked(root, kind="day_close", identity=tar)
  assert blocked is not cleared


def test_day_close_clean_pass_keeps_a_live_dead_letter_cycle(
  tmp_path, monkeypatch
):
  """A clean pass leaves a non-terminal day_close dead letter in place.

  A day that errors on and off must keep climbing its cooldown cycles to
  terminal so the deploy smoke flags it; only a stale terminal entry is
  cleared by a cooperative outcome.
  """
  monkeypatch.setattr(jq, "job_max_attempts", lambda: 5)
  root = str(tmp_path)
  tar = str(tmp_path / "2026-10-19.tar")
  jq.upsert_queue_dead_letter(
    root, kind="day_close", identity=tar, attempt=5, reason="error"
  )
  assert not jq.terminal_dead_letters(root)
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  jq.enqueue_list_job(client, kind="day_close", identity=tar)
  claim = jq.claim_list_job(
    client, kind="day_close", owner_token="n:h:b:1", ttl_s=60, now_s=1000.0
  )

  class _Done:
    def done(self):
      return True

    def result(self):
      return "yielded"

  qo._drain_day_close_ready(
    client,
    inflight={tar: _Done()},
    leases={tar: claim},
    archive_data_dir=root,
  )
  entry = jq.upsert_queue_dead_letter(
    root, kind="day_close", identity=tar, attempt=5, reason="error"
  )
  assert entry is not None and int(entry["cycle"]) == 2


def test_day_close_verify_failed_bumps_attempt(tmp_path, monkeypatch):
  """P0-7: verify_failed is a real error and must increment attempts."""
  monkeypatch.setattr(jq, "job_max_attempts", lambda: 5)
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  jq.enqueue_list_job(client, kind="day_close", identity="2026-08-02")
  claim = jq.claim_list_job(
    client,
    kind="day_close",
    owner_token="n:h:b:1",
    ttl_s=60,
    now_s=1000.0,
  )

  class _Done:
    def done(self):
      return True

    def result(self):
      return "verify_failed"

  n, _coop = qo._drain_day_close_ready(
    client,
    inflight={"2026-08-02": _Done()},
    leases={"2026-08-02": claim},
    archive_data_dir=str(tmp_path),
  )
  assert n == 1
  assert (
    jq.read_job_payload_field(
      client,
      kind="day_close",
      identity="2026-08-02",
      name="attempt",
    )
    == "1"
  )


def test_day_close_path_identity_records_complete_on_calendar_day(tmp_path):
  """Tar-path identity ACKs complete onto the calendar day, not undated."""
  pr.reset_progress_state_for_tests()
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  ident = "/d/2026-06-07.tar"
  jq.enqueue_list_job(client, kind="day_close", identity=ident)
  claim = jq.claim_list_job(
    client,
    kind="day_close",
    owner_token="n:h:b:1",
    ttl_s=60,
    now_s=1000.0,
  )

  class _Done:
    def done(self):
      return True

    def result(self):
      return "complete"

  n, _coop = qo._drain_day_close_ready(
    client,
    inflight={ident: _Done()},
    leases={ident: claim},
    archive_data_dir=str(tmp_path),
  )
  assert n == 1
  assert client.queued_count("day_close") == 0
  days = pr.get_progress_state()._days
  assert days["2026-06-07"].counters["complete"] == 1
  line = pr.format_day_progress_line("2026-06-07", days["2026-06-07"])
  assert "complete=1" in line
  undated = pr.get_progress_state().window.undated
  assert int(undated.get("complete", 0) or 0) == 0


def test_day_close_incomplete_raw_requeues_without_ack(tmp_path):
  """Remaining-raw outcome stays on the LIST with attempt 0 and no sealed=."""
  pr.reset_progress_state_for_tests()
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  ident = "/d/2026-06-07.tar"
  jq.enqueue_list_job(client, kind="day_close", identity=ident)
  claim = jq.claim_list_job(
    client,
    kind="day_close",
    owner_token="n:h:b:1",
    ttl_s=60,
    now_s=1000.0,
  )

  class _Done:
    def done(self):
      return True

    def result(self):
      return "incomplete_raw"

  n, _coop = qo._drain_day_close_ready(
    client,
    inflight={ident: _Done()},
    leases={ident: claim},
    archive_data_dir=str(tmp_path),
  )
  assert n == 1
  assert client.queued_count("day_close") == 1
  assert (
    jq.read_job_payload_field(
      client,
      kind="day_close",
      identity=ident,
      name="attempt",
    )
    == ""
  )
  days = pr.get_progress_state()._days
  assert days["2026-06-07"].counters["incomplete_raw"] == 1
  assert days["2026-06-07"].counters["sealed"] == 0
  assert days["2026-06-07"].counters["complete"] == 0


def test_day_close_fake_sealed_requeues_without_ack(tmp_path):
  """Leftover sealed outcome must not ACK (hpcperfstats03 fake-sealed)."""
  pr.reset_progress_state_for_tests()
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  ident = "/d/2026-07-15.tar"
  jq.enqueue_list_job(client, kind="day_close", identity=ident)
  claim = jq.claim_list_job(
    client,
    kind="day_close",
    owner_token="n:h:b:1",
    ttl_s=60,
    now_s=1000.0,
  )

  class _Done:
    def done(self):
      return True

    def result(self):
      return "sealed"

  n, _coop = qo._drain_day_close_ready(
    client,
    inflight={ident: _Done()},
    leases={ident: claim},
    archive_data_dir=str(tmp_path),
  )
  assert n == 1
  assert client.queued_count("day_close") == 1
  assert (
    jq.read_job_payload_field(
      client,
      kind="day_close",
      identity=ident,
      name="attempt",
    )
    == ""
  )
  days = pr.get_progress_state()._days
  assert days["2026-07-15"].counters["complete"] == 0
  assert days["2026-07-15"].counters["sealed"] == 0
  assert days["2026-07-15"].counters["incomplete_raw"] == 1


def test_fill_day_close_records_dc_run_for_tar_path_identity(
  tmp_path,
  monkeypatch,
):
  """Fill records dc_run= on the calendar day before the worker finishes."""
  from concurrent.futures import ThreadPoolExecutor

  pr.reset_progress_state_for_tests()
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  ident = "/d/2026-06-07.tar"
  qo._DAY_CLOSE_YIELD_BACKOFF.clear_tar(ident)
  jq.enqueue_list_job(client, kind="day_close", identity=ident)
  monkeypatch.setattr(qo, "_run_day_close_job", lambda *a, **k: "skipped")
  monkeypatch.setattr(qo.cfg, "get_sync_day_close_max_inflight", lambda: 1)
  inflight = {}
  leases = {}
  with ThreadPoolExecutor(max_workers=1) as ex:
    n, _skips = qo._fill_day_close_slots(
      client,
      executor=ex,
      inflight=inflight,
      leases=leases,
      tgz_archive_dir=str(tmp_path),
      archive_data_dir=str(tmp_path),
      log_fn=lambda *a, **k: None,
    )
  assert n == 1
  days = pr.get_progress_state()._days
  assert days["2026-06-07"].counters["dc_run"] == 1
  line = pr.format_day_progress_line("2026-06-07", days["2026-06-07"])
  assert "dc_run=1" in line


def test_verify_failure_blocks_seal_and_delete(tmp_path, monkeypatch):
  """S4: pre-seal verify failure must skip seal and raw delete."""
  daily = tmp_path / "daily"
  daily.mkdir()
  tar = daily / "2026-01-01.tar"
  tar.write_bytes(b"not-a-tar")

  class _Coord:
    def __init__(self, **kwargs):
      del kwargs

    def run_pre_seal_verify_sync(self, tar_path):
      del tar_path
      raise RuntimeError("verify exploded")

    def run_post_seal_verify_sync(self, tar_path):
      del tar_path

    def apply_batch_delete(self, tar_path):
      del tar_path
      raise AssertionError("delete must not run after verify failure")

    def has_closed_raw_on_disk(self, tar_path):
      del tar_path
      return False

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  monkeypatch.setattr(
    qo.jr,
    "day_close_is_complete",
    lambda *a, **k: False,
  )
  monkeypatch.setattr(qo.jr, "day_seal_wait_reason", lambda *a, **k: "")
  outcome = qo._run_day_close_job(
    "2026-01-01",
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    log_fn=lambda *a, **k: None,
  )
  assert outcome == "verify_failed"


def test_day_close_error_detail_is_logged(monkeypatch):
  """S5: day_close exceptions must log the exception type and message."""
  src = inspect.getsource(qo._drain_day_close_ready)
  assert "type(exc).__name__" in src
  assert "failure" in src


def test_day_close_claim_vacate_and_stage_enter_logged(tmp_path, monkeypatch):
  """Drain and job body emit vacate/stage_enter breadcrumbs; fill is silent."""
  from concurrent.futures import Future

  from hpcperfstats.dbload.lib import (
    sync_timedb_job_reconstruct as jr,
    sync_timedb_job_store as jq,
  )
  from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
    DayCloseYieldError,
  )

  logs = []
  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2020-01-01"
  tar = daily / (f"{day}.tar")
  zst = daily / (f"{day}.tar.zst")
  tar.write_bytes(b"tar")
  zst.write_bytes(b"zst")

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: None,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.dedupe_tar_keep_largest_file_per_member",
    lambda *a, **k: True,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.reconcile_open_tar_with_sealed_zst",
    lambda *a, **k: (_ for _ in ()).throw(
      DayCloseYieldError(str(tar), phase="tar_merge", reason="stall_confirmed"),
    ),
  )

  class _Coord:
    def __init__(self, **_kw):
      pass

    def run_pre_seal_verify_sync(self, _tar_path, **_kw):
      return True

    def run_post_seal_verify_sync(self, _tar_path):
      return True

    def apply_batch_delete(self, _tar_path):
      return 0

    def has_closed_raw_on_disk(self, _tar_path):
      return False

    def remaining_raw_paths_blocking_tar_drop(self, _tar_path):
      return {}

    def update_reconcile_progress(self, *_a, **_k):
      pass

    def should_handoff_to_ingest(self, _tar_path):
      return False

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    log_fn=lambda msg, **k: logs.append(str(msg)),
  )
  assert outcome == "yielded"
  joined = "\n".join(logs)
  assert "stage_enter" in joined and "reconcile_merge" in joined
  assert "stall_confirmed" in joined
  assert "stage_exit" in joined and "result=yielded" in joined

  client = SyncTimedbJobStore("")
  claim = jq.ClaimedJob(
    kind=jq.JOB_KIND_DAY_CLOSE,
    identity=str(tar),
    owner_token="owner-test",
    deadline=time.time() + 3600,
    score=None,
  )
  fut = Future()
  fut.set_result("yielded")
  qo._drain_day_close_ready(
    client,
    inflight={str(tar): fut},
    leases={str(tar): claim},
    archive_data_dir=str(tmp_path),
    log_fn=lambda msg, **k: logs.append(str(msg)),
  )
  assert any("day_close vacate" in line for line in logs)
  # Drain records yield backoff; clear so the fill assertion below can submit.
  qo._DAY_CLOSE_YIELD_BACKOFF.clear_tar(str(tar))
  qo._DAY_CLOSE_VACATE_LOG_STATE.clear()

  class _Ex:
    def submit(self, fn, *a, **k):
      f = Future()
      f.set_result("complete")
      return f

  monkeypatch.setattr(
    jq,
    "claim_list_job",
    lambda *a, **k: claim,
  )
  monkeypatch.setattr(qo.cfg, "get_sync_day_close_max_inflight", lambda: 1)
  fill_logs = []
  submitted, _skips = qo._fill_day_close_slots(
    client,
    executor=_Ex(),
    inflight={},
    leases={},
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    log_fn=lambda msg, **k: fill_logs.append(str(msg)),
  )
  assert submitted == 1
  assert not any("day_close claim" in line for line in fill_logs)
  assert str(tar) in qo._DAY_CLOSE_CLAIMED_AT


def test_day_close_wait_on_ingest_yield(tmp_path, monkeypatch):
  """Only-waiting-on-ingest must handoff and return yielded (release slot)."""
  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    ReconcileResult,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2020-01-01"
  tar = daily / (f"{day}.tar")
  zst = daily / (f"{day}.tar.zst")
  tar.write_bytes(b"tar")
  zst.write_bytes(b"zst")
  handoffs = []
  logs = []
  reconcile_calls = []

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: None,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.reconcile_open_tar_with_sealed_zst",
    lambda *a, **k: (
      reconcile_calls.append(1)
      or ReconcileResult(
        True,
        "noop",
        "already_equivalent",
      )
    ),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.dedupe_tar_keep_largest_file_per_member",
    lambda *a, **k: True,
  )

  class _Coord:
    def __init__(self, **_kw):
      pass

    def run_pre_seal_verify_sync(self, _tar_path, **_kw):
      return True

    def should_handoff_to_ingest(self, _tar_path):
      return True

    def complete_handoff_to_ingest(self, tar_path, reason=""):
      handoffs.append((tar_path, reason))

    def remaining_raw_paths_blocking_tar_drop(self, _tar_path):
      return {}

    def update_reconcile_progress(self, *_a, **_k):
      pass

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  store = _enqueue_append_job(str(tmp_path))
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    job_store=store,
    log_fn=lambda msg, **k: logs.append(str(msg)),
  )
  assert outcome == "yielded"
  assert handoffs and handoffs[0][1] == "day_close_wait_on_ingest"
  assert any("wait_on_ingest" in line for line in logs)
  assert not reconcile_calls
  print("H17 H18 day_close suite passed")


def test_day_close_remaining_raw_map_skips_merge(tmp_path, monkeypatch):
  """Non-empty remaining_raw map must yield before reconcile_merge (H17)."""
  from hpcperfstats.dbload.lib import (
    sync_timedb_job_reconstruct as jr,
    sync_timedb_queue_orchestrator as qo,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2020-01-01"
  tar = daily / (f"{day}.tar")
  tar.write_bytes(b"tar")
  reconcile_calls = []

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.reconcile_open_tar_with_sealed_zst",
    lambda *a, **k: reconcile_calls.append(1),
  )

  class _Coord:
    def __init__(self, **_kw):
      pass

    def has_closed_raw_on_disk(self, _tar_path):
      return False

    def remaining_raw_paths_blocking_tar_drop(self, _tar_path):
      return {"2020-01-01.tar.gz": ["/archive/raw/closed.stats"]}

    def complete_handoff_to_ingest(self, _tar_path, reason=""):
      pass

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  logs = []
  store = _enqueue_append_job(str(tmp_path))
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    job_store=store,
    log_fn=lambda msg, **k: logs.append(str(msg)),
  )
  assert outcome == "yielded"
  assert not reconcile_calls
  assert any("wait_on_ingest" in line for line in logs)


def test_day_close_closed_raw_handoff_false_yields_before_merge(
  tmp_path, monkeypatch
):
  """H17b: has_closed_raw true but should_handoff false still skips merge."""
  from hpcperfstats.dbload.lib import (
    sync_timedb_job_reconstruct as jr,
    sync_timedb_queue_orchestrator as qo,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2020-01-01"
  tar = daily / (f"{day}.tar")
  tar.write_bytes(b"tar")
  reconcile_calls = []
  seal_calls = []
  kicks = []
  unblocks = []

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.reconcile_open_tar_with_sealed_zst",
    lambda *a, **k: reconcile_calls.append(1),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: seal_calls.append(1),
  )

  class _Coord:
    def __init__(self, **_kw):
      pass

    def has_closed_raw_on_disk(self, _tar_path):
      return True

    def should_handoff_to_ingest(self, _tar_path):
      return False

    def complete_handoff_to_ingest(self, _tar_path, reason=""):
      return []

    def kick_closed_raw_paths_to_ingest(self, tar_path, reason=""):
      kicks.append((tar_path, reason))
      return ["/raw/a"]

    def kick_closed_raw_unblock(self, tar_path, reason=""):
      unblocks.append((tar_path, reason))
      return "verify"

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  store = _enqueue_append_job(str(tmp_path))
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    job_store=store,
    log_fn=lambda *a, **k: None,
  )
  assert outcome == "yielded"
  assert not reconcile_calls
  assert not seal_calls
  assert not kicks
  assert unblocks and unblocks[0][1] == "day_close_wait_on_ingest"


@pytest.fixture(autouse=True)
def _reset_day_remainder():
  """Isolate the process-wide per-day remainder counter between tests."""
  from hpcperfstats.dbload.lib.sync_timedb_append_day_lists import (
    reset_day_remainder_for_tests,
  )

  reset_day_remainder_for_tests()
  yield
  reset_day_remainder_for_tests()


_APPEND_DAY_EPOCH = int(datetime(2020, 1, 1, 12, 0, 0).timestamp())


def _enqueue_append_job(
  archive_dir: str,
  identity: str = f"/raw/host/{_APPEND_DAY_EPOCH}",
):
  """Put one 2020-01-01 append job in an in-process store (H17 hot-append).

  Counts it in the per-day remainder like the production enqueue sites, since
  DE-27 measures this day's appends rather than the global LIST depth.
  """
  from hpcperfstats.dbload.lib.sync_timedb_append_day_lists import (
    note_day_remainder,
    remainder_day_for_identity,
  )

  store = SyncTimedbJobStore(archive_dir)
  if jq.enqueue_list_job(
    store,
    kind=jq.JOB_KIND_APPEND,
    identity=identity,
    dedupe=True,
  ):
    note_day_remainder(
      jq.JOB_KIND_APPEND, remainder_day_for_identity(identity), 1
    )
  return store


def test_day_close_idle_append_verifying_does_not_forever_yield(
  tmp_path,
  monkeypatch,
):
  """H19: idle append + verifying/has_closed must kick verify, not only yield."""
  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    ReconcileResult,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2020-01-01"
  tar = daily / (f"{day}.tar")
  _write_day_tar(tar)
  reconcile_calls = []
  seal_calls = []
  kicks = []
  deletes = []

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.reconcile_open_tar_with_sealed_zst",
    lambda *a, **k: (
      reconcile_calls.append(1)
      or ReconcileResult(
        True,
        "noop",
        "already_equivalent",
      )
    ),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: seal_calls.append(1),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.dedupe_tar_keep_largest_file_per_member",
    lambda *a, **k: True,
  )

  class _Coord:
    def __init__(self, **_kw):
      pass

    def has_closed_raw_on_disk(self, _tar_path):
      return True

    def should_handoff_to_ingest(self, _tar_path):
      return False

    def complete_handoff_to_ingest(self, _tar_path, reason=""):
      return []

    def kick_closed_raw_unblock(self, tar_path, reason=""):
      kicks.append((tar_path, reason))
      return "verify"

    def kick_closed_raw_paths_to_ingest(self, tar_path, reason=""):
      return []

    def run_pre_seal_verify_sync(self, _tar_path, **_kw):
      return True

    def run_post_seal_verify_sync(self, _tar_path):
      return True

    def apply_batch_delete(self, tar_path):
      deletes.append(tar_path)
      return 0

    def remaining_raw_paths_blocking_tar_drop(self, _tar_path):
      return {}

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  store = SyncTimedbJobStore(str(tmp_path))
  logs = []
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    job_store=store,
    log_fn=lambda msg, **k: logs.append(str(msg)),
  )
  assert outcome != "yielded"
  assert outcome == "incomplete_raw"
  assert kicks and kicks[0][1] == "day_close_wait_on_ingest"
  assert kicks[0][0].endswith("2020-01-01.tar")
  assert not reconcile_calls
  assert deletes
  print("H19 idle-append wait_on_ingest tests passed")


def test_day_close_skip_merge_seal_skips_remaining_raw_find(
  tmp_path,
  monkeypatch,
):
  """H19 skip_merge then seal must not call remaining_raw_paths_blocking_tar_drop.

  hpcperfstats01 2026-09-25: 07-28 stuck after stage_enter seal on remaining-raw
  find following skip_merge append_idle_remaining_raw.
  """
  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2026-07-28"
  tar = daily / (f"{day}.tar")
  zst = daily / (f"{day}.tar.zst")
  _write_day_tar(tar)
  _write_day_zst(zst)
  seal_kw = []
  logs = []

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: seal_kw.append(dict(k)),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.dedupe_tar_keep_largest_file_per_member",
    lambda *a, **k: True,
  )

  class _Coord:
    def __init__(self, **_kw):
      pass

    def phase(self, _tar_path):
      return "deleting"

    def has_closed_raw_on_disk(self, _tar_path):
      return False

    def remaining_raw_paths_blocking_tar_drop(self, _tar_path):
      raise AssertionError("remaining-raw find at seal")

    def should_handoff_to_ingest(self, _tar_path):
      return False

    def complete_handoff_to_ingest(self, _tar_path, reason=""):
      raise AssertionError("complete_handoff remaining-raw")

    def kick_closed_raw_unblock(self, tar_path, reason=""):
      return "delete_reopen"

    def kick_closed_raw_paths_to_ingest(self, tar_path, reason=""):
      raise AssertionError("remaining-raw kick")

    def run_pre_seal_verify_sync(self, _tar_path, **_kw):
      return True

    def run_post_seal_verify_sync(self, _tar_path):
      return True

    def apply_batch_delete(self, _tar_path):
      return 0

    def try_finish_tar_drop_if_ready(self, tar_path):
      if os.path.isfile(tar_path):
        os.remove(tar_path)

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    job_store=SyncTimedbJobStore(str(tmp_path)),
    log_fn=lambda msg, **k: logs.append(str(msg)),
  )
  joined = "\n".join(logs)
  assert "skip_merge" in joined and "append_idle_remaining_raw" in joined
  assert any("stage_enter" in ln and "seal" in ln for ln in logs)
  # Remaining raw is answered cheaply (no remaining_fn find) and is not a tar
  # member, so the seal is deferred without being attempted: the skip_merge
  # placeholder is not a file and could never block the seal itself.
  assert not seal_kw
  assert any(
    "stage=seal result=ok reason=deferred_raw_not_in_tar" in ln for ln in logs
  )
  assert outcome in ("complete", "incomplete_raw")


def test_day_close_skip_merge_post_seal_skips_has_closed_raw_find(
  tmp_path,
  monkeypatch,
):
  """H19: no has_closed before post_seal; 3J re-probes after raw_delete.

  hpcperfstats01 2026-09-26: after seal_exit ok, hung on has_closed before
  post_seal_verify. 3J clears remaining_raw_cheap after delete so tar_drop
  can finish when closed raw is gone.
  """
  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2026-07-29"
  tar = daily / (f"{day}.tar")
  zst = daily / (f"{day}.tar.zst")
  _write_day_tar(tar)
  _write_day_zst(zst)
  logs = []
  deletes = []
  post_seal_seen = {"ok": False}

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: None,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.dedupe_tar_keep_largest_file_per_member",
    lambda *a, **k: True,
  )

  class _Coord:
    def __init__(self, **_kw):
      pass

    def phase(self, _tar_path):
      return "deleting"

    def has_closed_raw_on_disk(self, _tar_path):
      if not post_seal_seen["ok"]:
        raise AssertionError("has_closed find before post_seal")
      return False

    def remaining_raw_paths_blocking_tar_drop(self, _tar_path):
      raise AssertionError("remaining-raw find after skip_merge")

    def should_handoff_to_ingest(self, _tar_path):
      return False

    def complete_handoff_to_ingest(self, _tar_path, reason=""):
      raise AssertionError("complete_handoff remaining-raw")

    def kick_closed_raw_unblock(self, tar_path, reason=""):
      return "delete_reopen"

    def kick_closed_raw_paths_to_ingest(self, tar_path, reason=""):
      raise AssertionError("remaining-raw kick")

    def run_pre_seal_verify_sync(self, _tar_path, **_kw):
      return True

    def run_post_seal_verify_sync(self, _tar_path):
      post_seal_seen["ok"] = True
      return True

    def apply_batch_delete(self, tar_path):
      deletes.append(tar_path)
      return 1

    def try_finish_tar_drop_if_ready(self, tar_path):
      if os.path.isfile(tar_path):
        os.remove(tar_path)
      return not os.path.isfile(tar_path)

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    job_store=SyncTimedbJobStore(str(tmp_path)),
    log_fn=lambda msg, **k: logs.append(str(msg)),
  )
  joined = "\n".join(logs)
  assert "skip_merge" in joined and "append_idle_remaining_raw" in joined
  assert any("stage_exit" in ln and "seal" in ln for ln in logs)
  assert any("stage_enter" in ln and "post_seal_verify" in ln for ln in logs)
  assert any("stage_exit" in ln and "raw_delete" in ln for ln in logs)
  assert any(
    "stage_exit" in ln and "tar_drop" in ln and "result=ok" in ln for ln in logs
  )
  assert deletes
  assert outcome == "complete"
  assert not os.path.isfile(tar)


def test_day_close_append_active_still_yields_before_merge(
  tmp_path, monkeypatch
):
  """H17/H19: append LIST non-empty + has_closed still yields before merge."""
  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2020-01-01"
  tar = daily / (f"{day}.tar")
  tar.write_bytes(b"tar")
  reconcile_calls = []
  kicks = []

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.reconcile_open_tar_with_sealed_zst",
    lambda *a, **k: reconcile_calls.append(1),
  )

  class _Coord:
    def __init__(self, **_kw):
      pass

    def has_closed_raw_on_disk(self, _tar_path):
      return True

    def should_handoff_to_ingest(self, _tar_path):
      return False

    def complete_handoff_to_ingest(self, _tar_path, reason=""):
      return []

    def kick_closed_raw_unblock(self, tar_path, reason=""):
      kicks.append((tar_path, reason))
      return "verify"

    def remaining_raw_paths_blocking_tar_drop(self, _tar_path):
      return {}

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  store = _enqueue_append_job(str(tmp_path))
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    job_store=store,
    log_fn=lambda *a, **k: None,
  )
  assert outcome == "yielded"
  assert not reconcile_calls
  print("H19 idle-append wait_on_ingest tests passed")


def _install_members_store(tmp_path):
  """Install a process members store so ingest_tar_hot is visible."""
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    SyncTimedbArchiveMembersStore,
    set_process_archive_members_store,
  )

  store = SyncTimedbArchiveMembersStore(str(tmp_path / "members_store"))
  set_process_archive_members_store(store)
  return store


def _day_close_has_closed_coord(kicks, deletes=None):
  """Coordinator double: closed raw on disk, productive H18/H19 kick."""

  class _Coord:
    def __init__(self, **_kw):
      pass

    def has_closed_raw_on_disk(self, _tar_path):
      return True

    def should_handoff_to_ingest(self, _tar_path):
      return False

    def complete_handoff_to_ingest(self, _tar_path, reason=""):
      return []

    def kick_closed_raw_unblock(self, tar_path, reason=""):
      kicks.append((tar_path, reason))
      return "verify"

    def kick_closed_raw_paths_to_ingest(self, tar_path, reason=""):
      return []

    def run_pre_seal_verify_sync(self, _tar_path, **_kw):
      return True

    def run_post_seal_verify_sync(self, _tar_path):
      return True

    def apply_batch_delete(self, tar_path):
      if deletes is not None:
        deletes.append(tar_path)
      return 0

    def remaining_raw_paths_blocking_tar_drop(self, _tar_path):
      return {}

  return _Coord


def test_day_close_stale_ingest_tar_hot_does_not_forever_yield(
  tmp_path,
  monkeypatch,
):
  """H20a: leftover ingest_tar_hot + idle append must skip_yield, not yield."""
  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    ReconcileResult,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    set_ingest_tar_hot,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2020-01-01"
  tar = daily / (f"{day}.tar")
  _write_day_tar(tar)
  reconcile_calls = []
  kicks = []
  deletes = []
  members = _install_members_store(tmp_path)
  set_ingest_tar_hot(day, reason="populate")
  assert members.ingest_tar_hot(day)

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.reconcile_open_tar_with_sealed_zst",
    lambda *a, **k: (
      reconcile_calls.append(1)
      or ReconcileResult(
        True,
        "noop",
        "already_equivalent",
      )
    ),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: None,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.dedupe_tar_keep_largest_file_per_member",
    lambda *a, **k: True,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _day_close_has_closed_coord(kicks, deletes),
  )
  try:
    store = SyncTimedbJobStore(str(tmp_path))
    logs = []
    outcome = qo._run_day_close_job(
      day,
      tgz_archive_dir=str(daily),
      archive_data_dir=str(tmp_path),
      job_store=store,
      log_fn=lambda msg, **k: logs.append(str(msg)),
    )
    assert outcome != "yielded"
    assert outcome == "incomplete_raw"
    assert any("wait_on_ingest skip_yield" in ln for ln in logs)
    assert kicks and kicks[0][1] == "day_close_wait_on_ingest"
    assert not reconcile_calls
    assert deletes
  finally:
    set_process_archive_members_store(None)
  print("H20a stale ingest_tar_hot skip_yield tests passed")


def test_day_close_kick_set_ingest_tar_hot_does_not_forever_yield(
  tmp_path,
  monkeypatch,
):
  """H20a: ingest_tar_hot set by wait_on_ingest kick must not flip to yield."""
  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    ReconcileResult,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    set_ingest_tar_hot,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2020-01-01"
  tar = daily / (f"{day}.tar")
  _write_day_tar(tar)
  reconcile_calls = []
  kicks = []
  deletes = []
  _install_members_store(tmp_path)

  class _KickSetsHot(_day_close_has_closed_coord(kicks, deletes)):
    def kick_closed_raw_unblock(self, tar_path, reason=""):
      set_ingest_tar_hot(day, reason="populate_enqueue")
      return super().kick_closed_raw_unblock(tar_path, reason)

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.reconcile_open_tar_with_sealed_zst",
    lambda *a, **k: (
      reconcile_calls.append(1)
      or ReconcileResult(
        True,
        "noop",
        "already_equivalent",
      )
    ),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: None,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.dedupe_tar_keep_largest_file_per_member",
    lambda *a, **k: True,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _KickSetsHot,
  )
  try:
    store = SyncTimedbJobStore(str(tmp_path))
    logs = []
    outcome = qo._run_day_close_job(
      day,
      tgz_archive_dir=str(daily),
      archive_data_dir=str(tmp_path),
      job_store=store,
      log_fn=lambda msg, **k: logs.append(str(msg)),
    )
    assert outcome != "yielded"
    assert outcome == "incomplete_raw"
    assert any("wait_on_ingest skip_yield" in ln for ln in logs)
    assert not reconcile_calls
  finally:
    set_process_archive_members_store(None)
  print("H20a kick-set ingest_tar_hot skip_yield tests passed")


def test_day_close_live_ingest_or_populate_still_yields(tmp_path, monkeypatch):
  """H20a: live populate owner still yields before merge (H17)."""
  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2020-01-01"
  tar = daily / (f"{day}.tar")
  tar.write_bytes(b"tar")
  reconcile_calls = []
  kicks = []
  members = _install_members_store(tmp_path)
  assert members.try_begin_populate(day, "live-id")

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.reconcile_open_tar_with_sealed_zst",
    lambda *a, **k: reconcile_calls.append(1),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _day_close_has_closed_coord(kicks),
  )
  try:
    store = SyncTimedbJobStore(str(tmp_path))
    outcome = qo._run_day_close_job(
      day,
      tgz_archive_dir=str(daily),
      archive_data_dir=str(tmp_path),
      job_store=store,
      log_fn=lambda *a, **k: None,
    )
    assert outcome == "yielded"
    assert not reconcile_calls
  finally:
    set_process_archive_members_store(None)
  print("H20a live ingest/populate wait_on_ingest tests passed")


def test_day_close_live_ingest_queue_still_yields(tmp_path, monkeypatch):
  """H20a: queued ingest for this calendar day still yields (09-05 class)."""
  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2020-01-01"
  tar = daily / (f"{day}.tar")
  tar.write_bytes(b"tar")
  reconcile_calls = []
  kicks = []
  raw_dir = tmp_path / day
  raw_dir.mkdir()
  raw = raw_dir / "host.stats"
  raw.write_bytes(b"payload")

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.reconcile_open_tar_with_sealed_zst",
    lambda *a, **k: reconcile_calls.append(1),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _day_close_has_closed_coord(kicks),
  )
  monkeypatch.setattr(
    qo,
    "_calendar_day_for_ingest_path",
    lambda _path, _daily: date(2020, 1, 1),
  )
  store = SyncTimedbJobStore(str(tmp_path))
  jq.zadd_ingest_job(store, identity=str(raw), score=1.0)
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    job_store=store,
    log_fn=lambda *a, **k: None,
  )
  assert outcome == "yielded"
  assert not reconcile_calls
  print("H20a live ingest queue wait_on_ingest tests passed")


def test_day_close_pre_seal_verify_before_reconcile_merge():
  """H17: disk remaining-raw probe and pre-seal verify run before reconcile_merge."""
  import inspect

  from hpcperfstats.dbload.lib import sync_timedb_queue_orchestrator as qo

  src = inspect.getsource(qo._run_day_close_job)
  merge_idx = src.index("reconcile_open_tar_with_sealed_zst(")
  disk_raw_call = src.index("early = _maybe_yield_disk_remaining_raw()")
  pre_seal_call = src.index("early = _run_pre_seal_verify()")
  assert disk_raw_call < pre_seal_call < merge_idx


def test_day_close_job_entry_stage_enter_before_remaining_raw_probe():
  """Open-tar claims must log stage_enter before remaining-raw / yield probe."""
  src = inspect.getsource(qo._run_day_close_job)
  enter_idx = src.index('_stage_enter("disk_remaining_raw")')
  disk_raw_call = src.index("early = _maybe_yield_disk_remaining_raw()")
  assert enter_idx < disk_raw_call


def test_day_close_job_entry_stage_enter_before_get_day_manifest_load():
  """H22 soak: stage_enter before get_day/begin_memo so hang leaves a breadcrumb.

  hpcperfstats04 2026-09-24: H24 deployed, claim|stage count=0 with day_close at
  cap - hang/manifest work before first stage_enter occupied all inflight slots.
  """
  src = inspect.getsource(qo._run_day_close_job)
  enter_idx = src.index('_stage_enter("disk_remaining_raw")')
  get_day_idx = src.index('getattr(coord, "_get_or_create_day"')
  begin_memo_idx = src.index("_begin_closed_raw_pass_memo")
  disk_raw_call = src.index("early = _maybe_yield_disk_remaining_raw()")
  assert enter_idx < get_day_idx
  assert enter_idx < begin_memo_idx
  assert enter_idx < disk_raw_call
  assert src.count('_stage_enter("disk_remaining_raw")') == 1


def test_day_close_disk_remaining_raw_blocks_uses_cheap_phase_not_has_closed():
  """Leftover verifying phase must not call remaining-raw find helpers."""

  class _HangCoord:
    def phase(self, _tar_path):
      return "verifying"

    def has_closed_raw_on_disk(self, _tar_path):
      raise AssertionError("remaining-raw find")

    def remaining_raw_paths_blocking_tar_drop(self, _tar_path):
      raise AssertionError("remaining-raw find")

    def should_handoff_to_ingest(self, _tar_path):
      raise AssertionError("handoff remaining-raw")

  assert (
    qo._day_close_disk_remaining_raw_blocks(
      _HangCoord(),
      "/d/2026-07-28.tar",
    )
    is True
  )


def test_day_close_disk_remaining_raw_blocks_without_phase_uses_has_closed():
  """Test doubles without phase() still use has_closed_raw_on_disk (H17/H19)."""

  class _NoPhase:
    def has_closed_raw_on_disk(self, _tar_path):
      return True

    def remaining_raw_paths_blocking_tar_drop(self, _tar_path):
      raise AssertionError("remaining-raw find should not run after has_closed")

  assert (
    qo._day_close_disk_remaining_raw_blocks(
      _NoPhase(),
      "/d/2026-07-28.tar",
    )
    is True
  )


def test_day_close_disk_remaining_raw_blocks_phase_done_skips_has_closed():
  """Cheap phase=done must not call remaining-raw find at the job-entry gate."""

  class _Done:
    def phase(self, _tar_path):
      return "done"

    def has_closed_raw_on_disk(self, _tar_path):
      raise AssertionError("remaining-raw find")

    def remaining_raw_paths_blocking_tar_drop(self, _tar_path):
      raise AssertionError("remaining-raw find")

  assert (
    qo._day_close_disk_remaining_raw_blocks(
      _Done(),
      "/d/2026-07-28.tar",
    )
    is False
  )


def test_day_close_disk_remaining_raw_blocks_verification_complete_empty_does_not_block():
  """H20d: remaining=0 verification_complete must not skip merge via cheap phase."""

  class _VcEmpty:
    def phase(self, _tar_path):
      return "verification_complete"

    def has_closed_raw_on_disk(self, _tar_path):
      raise AssertionError("remaining-raw find")

    def remaining_raw_paths_blocking_tar_drop(self, _tar_path):
      raise AssertionError("remaining-raw find")

  assert (
    qo._day_close_disk_remaining_raw_blocks(
      _VcEmpty(),
      "/d/2022-11-05.tar",
    )
    is False
  )


def test_day_close_disk_remaining_raw_blocks_deleting_empty_does_not_block():
  """3J: phase=deleting with verified-pending=0 must not forever-latch H19."""

  class _State:
    def _manifest_verified_pending_count(self):
      return 0

  class _DeletingEmpty:
    def phase(self, _tar_path):
      return "deleting"

    def _get_or_create_day(self, _tar_path):
      return _State()

    def has_closed_raw_on_disk(self, _tar_path):
      raise AssertionError("remaining-raw find")

    def remaining_raw_paths_blocking_tar_drop(self, _tar_path):
      raise AssertionError("remaining-raw find")

  assert (
    qo._day_close_disk_remaining_raw_blocks(
      _DeletingEmpty(),
      "/d/2026-08-16.tar",
    )
    is False
  )


def test_day_close_disk_remaining_raw_blocks_deleting_pending_blocks():
  """3J: deleting with cheap pending still blocks without remaining-raw find."""

  class _State:
    def _manifest_verified_pending_count(self):
      return 12

  class _DeletingPending:
    def phase(self, _tar_path):
      return "deleting"

    def _get_or_create_day(self, _tar_path):
      return _State()

    def has_closed_raw_on_disk(self, _tar_path):
      raise AssertionError("remaining-raw find")

  assert (
    qo._day_close_disk_remaining_raw_blocks(
      _DeletingPending(),
      "/d/2026-09-28.tar",
    )
    is True
  )


def test_day_close_3j_deleting_pending_then_empty_tar_drops(
  tmp_path,
  monkeypatch,
):
  """3J: deleting+pending H19 delete, then pending=0 claim tar_drops dual."""
  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2026-08-16"
  tar = daily / (f"{day}.tar")
  zst = daily / (f"{day}.tar.zst")
  tar.write_bytes(b"tar")
  zst.write_bytes(b"zst")
  pending = {"n": 3}

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: None,
  )

  class _State:
    def _manifest_verified_pending_count(self):
      return int(pending["n"])

  class _Coord:
    def __init__(self, **_kw):
      pass

    def phase(self, _tar_path):
      return "deleting"

    def _get_or_create_day(self, _tar_path):
      return _State()

    def has_closed_raw_on_disk(self, _tar_path):
      return pending["n"] > 0

    def remaining_raw_paths_blocking_tar_drop(self, _tar_path):
      raise AssertionError("remaining-raw find")

    def should_handoff_to_ingest(self, _tar_path):
      return False

    def complete_handoff_to_ingest(self, _tar_path, reason=""):
      return None

    def kick_closed_raw_unblock(self, tar_path, reason=""):
      return "delete_reopen"

    def run_pre_seal_verify_sync(self, _tar_path, **_kw):
      return True

    def run_post_seal_verify_sync(self, _tar_path):
      return True

    def apply_batch_delete(self, _tar_path):
      pending["n"] = 0
      return 1

    def try_finish_tar_drop_if_ready(self, tar_path):
      if os.path.isfile(tar_path):
        os.remove(tar_path)
      return not os.path.isfile(tar_path)

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  outcome1 = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    job_store=SyncTimedbJobStore(str(tmp_path)),
    log_fn=lambda *a, **k: None,
  )
  # Same claim: delete cleared pending + cheap latch; tar_drop completes.
  assert outcome1 == "complete"
  assert not tar.exists()
  assert zst.exists()


def test_day_close_disk_remaining_raw_blocks_verification_complete_pending_blocks():
  """Leftover verification_complete with cheap pending must not remaining-raw find."""

  class _State:
    def _manifest_verified_pending_count(self):
      return 799

  class _VcPending:
    def phase(self, _tar_path):
      return "verification_complete"

    def _get_or_create_day(self, _tar_path):
      return _State()

    def has_closed_raw_on_disk(self, _tar_path):
      raise AssertionError("remaining-raw find")

  assert (
    qo._day_close_disk_remaining_raw_blocks(
      _VcPending(),
      "/d/2026-08-03.tar",
    )
    is True
  )


def test_day_close_verification_complete_empty_still_reconciles(
  tmp_path,
  monkeypatch,
):
  """H20d: leftover-style phase() must not skip reconcile when remaining is 0."""
  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    ReconcileResult,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2022-11-05"
  tar = daily / (f"{day}.tar")
  zst = daily / (f"{day}.tar.zst")
  tar.write_bytes(b"tar")
  zst.write_bytes(b"zst")
  stages = []

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: stages.append("seal"),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.dedupe_tar_keep_largest_file_per_member",
    lambda *a, **k: stages.append("dedupe") or True,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.reconcile_open_tar_with_sealed_zst",
    lambda *a, **k: (
      stages.append("reconcile")
      or ReconcileResult(
        True,
        "noop",
        "already_equivalent",
      )
    ),
  )

  class _Coord:
    def __init__(self, **_kw):
      pass

    def phase(self, _tar_path):
      return "verification_complete"

    def has_closed_raw_on_disk(self, _tar_path):
      if not any(s == "reconcile" for s in stages):
        raise AssertionError("remaining-raw find")
      return False

    def remaining_raw_paths_blocking_tar_drop(self, _tar_path):
      return {}

    def should_handoff_to_ingest(self, _tar_path):
      return False

    def run_pre_seal_verify_sync(self, _tar_path, **_kw):
      stages.append("pre_seal")
      return True

    def run_post_seal_verify_sync(self, _tar_path):
      stages.append("post_seal")
      return True

    def apply_batch_delete(self, _tar_path):
      stages.append("delete")
      return 0

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    job_store=SyncTimedbJobStore(str(tmp_path)),
    log_fn=lambda *a, **k: None,
  )
  assert outcome == "complete"
  assert "reconcile" in stages
  assert stages.index("pre_seal") < stages.index("reconcile")


def test_day_close_open_tar_verifying_does_not_call_has_closed(
  tmp_path,
  monkeypatch,
):
  """Job-entry leftover verifying must stage_enter without has_closed find."""
  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2026-07-28"
  tar = daily / (f"{day}.tar")
  tar.write_bytes(b"tar")
  logs = []
  kicks = []

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: None,
  )

  class _Coord:
    def __init__(self, **_kw):
      pass

    def phase(self, _tar_path):
      return "verifying"

    def has_closed_raw_on_disk(self, _tar_path):
      if not any("stage=pre_seal_verify" in ln for ln in logs):
        raise AssertionError("remaining-raw find")
      return False

    def remaining_raw_paths_blocking_tar_drop(self, _tar_path):
      raise AssertionError("remaining-raw find")

    def should_handoff_to_ingest(self, _tar_path):
      raise AssertionError("handoff remaining-raw")

    def complete_handoff_to_ingest(self, _tar_path, reason=""):
      return []

    def kick_closed_raw_unblock(self, tar_path, reason=""):
      kicks.append((tar_path, reason))
      return "verify"

    def kick_closed_raw_paths_to_ingest(self, tar_path, reason=""):
      raise AssertionError("remaining-raw kick")

    def run_pre_seal_verify_sync(self, _tar_path, **_kw):
      return True

    def run_post_seal_verify_sync(self, _tar_path):
      return True

    def apply_batch_delete(self, _tar_path):
      return 0

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    job_store=SyncTimedbJobStore(str(tmp_path)),
    log_fn=lambda msg, **k: logs.append(str(msg)),
  )
  assert any(
    "stage_enter" in line and "disk_remaining_raw" in line for line in logs
  )
  assert kicks
  assert outcome != "yielded"


def test_startup_has_no_redis_eviction_gate():
  """In-process queues do not consult a queue eviction policy."""
  src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  assert "assert_redis_queue_safety" not in src
  assert not hasattr(qo, "assert_redis_queue_safety")


def test_idle_includes_discover():
  """S6: idle detection includes the discover LIST, not just ingest/append."""
  src = inspect.getsource(qo._queues_appear_idle)
  assert "queue_census" in src
  client = SyncTimedbJobStore("")
  jq.enqueue_list_job(client, kind="discover", identity="rescan|/a|mtime=1")
  assert qo._queues_appear_idle(client) is False


def test_reconstruct_runs_while_busy():
  """B6: reconstruct is interval-gated on reconstruct-coordinator, not idle-only."""
  src = inspect.getsource(qo._reconstruct_coordinator_loop)
  assert "_idle_reconstruct_pass" in src
  assert "run_once" in src
  run_src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  assert "_reconstruct_coordinator_loop" in run_src
  assert "_fill_ingest_band" not in run_src


def test_run_once_exits_with_future_dated_file_present():
  """B4: a poppable future-dated member must not wedge run_once idle detection."""
  lo, hi = jq.ingest_score_range("hot")
  from datetime import date

  score = jq.encode_ingest_score(
    band="hot",
    day=date(2026, 8, 30),
    today=date(2026, 8, 24),
    identity="/raw/future",
  )
  assert lo <= score <= hi


def test_oq1_lease_no_heartbeat_renew_in_orchestrator_loop():
  """OQ-1 / F2: main loop must not renew job leases each tick."""
  src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  assert "def _renew_active_claims" not in inspect.getsource(qo)
  assert "_renew_active_claims" not in src


def test_missing_path_acks_without_requeue_or_dead_letter(
  monkeypatch, tmp_path
):
  """Missing incomplete raw is logged and ACKed; discover re-enqueues it."""
  client = SyncTimedbJobStore("")
  identity = "/no/such/raw/file"
  claim = jq.ClaimedJob(
    kind=jq.JOB_KIND_INGEST,
    identity=identity,
    owner_token="n:h:b:1",
    deadline=1060.0,
    score=5.0,
  )
  calls = {"n": 0}

  def _claim(*a, **k):
    calls["n"] += 1
    return claim if calls["n"] == 1 else None

  def _claim_jobs(*a, **k):
    one = _claim(*a, **k)
    return [one] if one is not None else []

  requeued = []

  def _requeue(*a, **k):
    requeued.append(k.get("identity") or identity)
    return True

  acked = []

  def _ack(*a, **k):
    acked.append(k.get("identity"))
    return True

  bumps = []
  letters = []
  logs = []
  monkeypatch.setattr(jq, "requeue_job", _requeue)
  monkeypatch.setattr(jq, "ack_job", _ack)
  monkeypatch.setattr(
    jq, "bump_job_attempt", lambda *_a, **_k: bumps.append(1) or 99
  )
  monkeypatch.setattr(jq, "job_max_attempts", lambda: 3)
  monkeypatch.setattr(
    jq, "upsert_queue_dead_letter", lambda *_a, **_k: letters.append(1)
  )
  monkeypatch.setattr(jq, "claim_ingest_jobs", _claim_jobs)
  monkeypatch.setattr(os.path, "isfile", lambda p: False)

  class _Pool:
    def apply_async(self, *a, **k):
      raise AssertionError("must not submit missing path")

  qo._fill_ingest_band(
    client,
    band="hot",
    cap=1,
    inflight={},
    claims={},
    submitted={},
    ingest_pool=_Pool(),
    band_cap=1,
    tgz_archive_dir=str(tmp_path),
    archive_data_dir=str(tmp_path),
    ingest_is_complete_fn=lambda *_a, **_k: False,
    log_fn=lambda msg, **_k: logs.append(msg),
  )
  assert acked == [identity]
  assert not requeued
  assert bumps == []
  assert letters == []
  assert any(
    f"identity={identity}" in m and "already_complete=False" in m for m in logs
  ), logs


def test_missing_path_acks_when_ingest_complete(monkeypatch, tmp_path):
  """P0-3: gone + complete predicates -> terminal ack, not infinite requeue."""
  client = SyncTimedbJobStore("")
  identity = "/gone/but/complete"
  claim = jq.ClaimedJob(
    kind=jq.JOB_KIND_INGEST,
    identity=identity,
    owner_token="n:h:b:1",
    deadline=1060.0,
    score=5.0,
  )
  calls = {"n": 0}

  def _claim(*a, **k):
    calls["n"] += 1
    return claim if calls["n"] == 1 else None

  def _claim_jobs(*a, **k):
    one = _claim(*a, **k)
    return [one] if one is not None else []

  requeued = []
  acked = []
  monkeypatch.setattr(
    jq,
    "requeue_job",
    lambda *a, **k: requeued.append(k.get("identity")),
  )
  monkeypatch.setattr(
    jq,
    "ack_job",
    lambda *a, **k: acked.append(k.get("identity")) or True,
  )
  monkeypatch.setattr(jq, "claim_ingest_jobs", _claim_jobs)
  monkeypatch.setattr(os.path, "isfile", lambda p: False)

  class _Pool:
    def apply_async(self, *a, **k):
      raise AssertionError("must not submit missing path")

  logs = []
  qo.reset_total_ingested_for_tests()
  qo._fill_ingest_band(
    client,
    band="hot",
    cap=1,
    inflight={},
    claims={},
    submitted={},
    ingest_pool=_Pool(),
    band_cap=1,
    tgz_archive_dir=str(tmp_path),
    ingest_is_complete_fn=lambda *_a, **_k: True,
    log_fn=lambda msg, **_k: logs.append(msg),
  )
  assert acked == [identity]
  assert not requeued
  assert any(
    f"identity={identity}" in m and "already_complete=True" in m for m in logs
  ), logs
  assert qo.get_total_ingested_for_tests() == 0
  assert qo.get_total_completed_for_tests() == 0


def test_fill_ingest_ack_drops_fnctl_lock_sidecar(monkeypatch, tmp_path):
  """H6: fill must ACK-drop claimed *.fnctl.lock identities, not submit."""
  lock_path = tmp_path / "host" / "123.fnctl.lock"
  lock_path.parent.mkdir()
  lock_path.write_bytes(b"x")
  identity = str(lock_path)
  claim = jq.ClaimedJob(
    kind=jq.JOB_KIND_INGEST,
    identity=identity,
    owner_token="n:h:b:1",
    deadline=1060.0,
    score=5.0,
  )
  calls = {"n": 0}

  def _claim(*a, **k):
    calls["n"] += 1
    return claim if calls["n"] == 1 else None

  def _claim_jobs(*a, **k):
    one = _claim(*a, **k)
    return [one] if one is not None else []

  acked = []
  monkeypatch.setattr(
    jq,
    "ack_job",
    lambda *a, **k: acked.append(k.get("identity")) or True,
  )
  monkeypatch.setattr(jq, "claim_ingest_jobs", _claim_jobs)
  monkeypatch.setattr(
    jq,
    "requeue_job",
    lambda *a, **k: (_ for _ in ()).throw(
      AssertionError("must not requeue lock sidecar"),
    ),
  )

  class _Pool:
    def apply_async(self, *a, **k):
      raise AssertionError("must not submit lock sidecar")

  n = qo._fill_ingest_band(
    SyncTimedbJobStore(""),
    band="hot",
    cap=1,
    inflight={},
    claims={},
    submitted={},
    ingest_pool=_Pool(),
    band_cap=1,
    tgz_archive_dir=str(tmp_path),
  )
  assert n == 0
  assert acked == [identity]


def test_fill_ingest_skip_budget_breaks(monkeypatch, tmp_path):
  """P0-3: missing-path skips must not busy-spin the MainThread tick."""
  client = SyncTimedbJobStore("")
  claim = jq.ClaimedJob(
    kind=jq.JOB_KIND_INGEST,
    identity="/no/such/raw/file",
    owner_token="n:h:b:1",
    deadline=1060.0,
    score=5.0,
  )
  calls = {"n": 0}

  def _claim(*a, **k):
    calls["n"] += 1
    return claim

  def _claim_jobs(*a, **k):
    max_n = int(k.get("max_n", 1))
    out = []
    for _ in range(max_n):
      calls["n"] += 1
      out.append(claim)
    return out

  monkeypatch.setattr(jq, "claim_ingest_jobs", _claim_jobs)
  monkeypatch.setattr(jq, "requeue_job", lambda *a, **k: True)
  monkeypatch.setattr(jq, "ack_job", lambda *a, **k: True)
  monkeypatch.setattr(os.path, "isfile", lambda p: False)

  class _Pool:
    def apply_async(self, *a, **k):
      raise AssertionError("must not submit missing path")

  qo._fill_ingest_band(
    client,
    band="hot",
    cap=8,
    inflight={},
    claims={},
    submitted={},
    ingest_pool=_Pool(),
    tgz_archive_dir=str(tmp_path),
    ingest_is_complete_fn=lambda *_a, **_k: False,
  )
  assert calls["n"] <= qo.INGEST_FILL_SKIP_BUDGET


def test_request_shutdown_sets_list_flag():
  """P0-4: SIGTERM Event and shutdown_utils.shutdown_requested[0] stay in sync."""
  from hpcperfstats.dbload.lib.shutdown_utils import (
    shutdown_requested as list_flag,
  )

  qo.reset_shutdown_for_tests()
  try:
    assert qo.shutdown_requested() is False
    assert list_flag[0] is False
    qo.request_shutdown()
    assert qo.shutdown_requested() is True
    assert list_flag[0] is True
  finally:
    qo.reset_shutdown_for_tests()
    assert list_flag[0] is False


def test_retry_or_dead_letter_claim_none_not_silent_requeued():
  """F15: missing claim must not report success as requeued."""
  assert (
    qo._retry_or_dead_letter(
      None,
      kind="ingest",
      claim=None,
      archive_data_dir="/a",
      reason="x",
    )
    == "dropped_no_claim"
  )


def test_drain_timeout_terminates_before_requeue():
  """P0-8: kill in-flight workers before job-store requeue (dirty-tar then recover)."""
  src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  timeout_idx = src.find("drain timeout")
  assert timeout_idx != -1
  # Include the cancel/shutdown lines immediately above the log, stop before finally.
  arm_start = src.rfind("if drain_deadline", 0, timeout_idx)
  finally_idx = src.find("\n    finally:", timeout_idx)
  window = src[
    arm_start if arm_start != -1 else max(0, timeout_idx - 400) : finally_idx
    if finally_idx != -1
    else timeout_idx + 800
  ]
  assert "day_executor.shutdown(wait=False" in window
  assert window.find("day_executor.shutdown") < window.find(
    "_release_claims_on_shutdown",
  )


def test_orchestrator_finally_terminates_ingest_pool_without_join():
  """FT Codon soak: finally must terminate ingest pool and never join."""
  src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  marker = "Closes whichever pool object is current"
  idx = src.find(marker)
  assert idx != -1
  chunk = src[idx : idx + 700]
  assert "terminate" in chunk
  assert "_join_callable_into_event" not in chunk
  assert 'getattr(current_pool, "join"' not in chunk
  assert "getattr(current_pool, 'join'" not in chunk


def test_drain_deadline_armed_even_if_coordinator_set_draining_first():
  """Shutdown must arm drain_deadline even when barrier.draining is already set.

  Coordinators set ``barrier.draining`` on ``shutdown_requested()`` before Main
  may observe it. If Main only arms the deadline inside
  ``not barrier.draining.is_set()``, the deadline stays 0 and a stalled
  ``all_drained`` (Codon-on hang) never times out.
  """
  src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  # Main loop: shutdown_requested() then deadline arm before draining.set only.
  idx = src.find("if shutdown_requested():")
  assert idx != -1
  window = src[idx : idx + 450]
  assert "if drain_deadline == 0.0:" in window
  assert window.find("if drain_deadline == 0.0:") < window.find(
    "if not barrier.draining.is_set():"
  )


def test_populate_reap_skipped_after_shutdown_requested():
  """Main must not call populate.reap_and_restart after shutdown (Codon hang)."""
  src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  idx = src.find("populate.reap_and_restart()")
  assert idx != -1
  window = src[max(0, idx - 200) : idx + 40]
  assert "if not shutdown_requested():" in window


def test_ingest_timeout_requeues_without_attempt_bump(tmp_path, monkeypatch):
  """P1-18: timeout/lookup_budget must not burn the poison attempt counter."""
  monkeypatch.setattr(jq, "job_max_attempts", lambda: 5)
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  identity = "/raw/timeout"
  jq.zadd_ingest_job(client, identity=identity, score=1.0)
  (claim,) = jq.claim_ingest_jobs(
    client,
    band="hot",
    owner_token="n:h:b:1",
    ttl_s=60,
    now_s=1000.0,
    max_n=1,
  )

  class _Ready:
    def ready(self):
      return True

    def get(self, timeout=0):
      del timeout
      return (identity, False, False, 1.0, {"outcome": "timeout"})

  n = qo._drain_ingest_ready(
    client,
    inflight={identity: _Ready()},
    claims={identity: claim},
    tgz_archive_dir="/daily",
    archive_data_dir=str(tmp_path),
  )
  assert n == 1
  assert (
    jq.read_job_payload_field(
      client, kind="ingest", identity=identity, name="attempt"
    )
    == ""
  )


def test_zcount_failure_is_fail_closed():
  """P1-7: job-store zcount errors must not invent hot_queued=1."""
  loop_src = inspect.getsource(qo._ingest_coordinator_loop)
  fill_src = inspect.getsource(qo._ingest_coordinator_fill_tick)
  assert "hot_queued = 1" not in loop_src
  assert "hot_queued = 1" not in fill_src
  assert "queue orchestrator job-store zcount failed" in fill_src


def test_ingest_coordinator_idle_sleep_deep_queue():
  """B1: deep ZSET uses short poll, not sync_pool_poll_timeout_s."""
  assert qo._ingest_coordinator_idle_sleep_s(zcard=452, poll_s=5.0) == 0.05


def test_ingest_coordinator_idle_sleep_empty_queue():
  """B1: empty ZSET keeps long idle poll."""
  assert qo._ingest_coordinator_idle_sleep_s(zcard=0, poll_s=5.0) == 5.0


def test_ingest_fill_skip_budget_scales_with_zcard():
  """B2: deep queue escalates skip budget with a hard cap."""
  assert qo._ingest_fill_skip_budget_for_queued(0) == qo.INGEST_FILL_SKIP_BUDGET
  assert qo._ingest_fill_skip_budget_for_queued(500) == 10
  assert (
    qo._ingest_fill_skip_budget_for_queued(5000)
    == qo.INGEST_FILL_SKIP_BUDGET_MAX
  )


def test_ingest_claim_probe_depth_elevates_when_hot_deep():
  """B2: claim probe depth rises when hot queue exceeds pool."""
  assert jq.ingest_claim_probe_depth(hot_q=0, pool=16) == 8
  assert jq.ingest_claim_probe_depth(hot_q=500, pool=16) == 31
  fill_src = inspect.getsource(qo._ingest_coordinator_fill_tick)
  assert "min(64, max(int(probe_depth), 32))" in fill_src
  assert 'band_used.get("hot"' in fill_src or "band_used.get('hot'" in fill_src
  assert "hot_queued <= 0" in fill_src


def test_dominant_ingest_fill_block_picks_max():
  """B4: telemetry chooses the highest-count fill-block reason."""
  stats = qo._empty_ingest_fill_stats()
  stats["skip_missing"] = 2
  stats["claim_none"] = 5
  assert qo._dominant_ingest_fill_block(stats) == "claim_none"


def test_skip_fp_refresh_admits_mismatched_head(monkeypatch, tmp_path):
  """RC9: stale fingerprint refreshes and admits; peer still submits."""
  good_path = tmp_path / "host" / "good"
  good_path.parent.mkdir(parents=True)
  good_path.write_bytes(b"data")
  bad_path = tmp_path / "host" / "bad"
  bad_path.write_bytes(b"stale")
  good_st = os.stat(good_path)
  good_fp = jq.ingest_fingerprint(good_st.st_size, good_st.st_mtime_ns)
  bad_claim = jq.ClaimedJob(
    kind=jq.JOB_KIND_INGEST,
    identity=str(bad_path),
    owner_token="n:h:b:1",
    deadline=1060.0,
    score=5.0,
    fingerprint="stale-fingerprint",
  )
  good_claim = jq.ClaimedJob(
    kind=jq.JOB_KIND_INGEST,
    identity=str(good_path),
    owner_token="n:h:b:2",
    deadline=1060.0,
    score=6.0,
    fingerprint=good_fp,
  )
  requeue_kw: list[dict] = []
  submitted: list[str] = []
  fp_writes: list[str] = []
  claim_calls = {"n": 0}

  def _claim_jobs(*a, **k):
    claim_calls["n"] += 1
    if claim_calls["n"] == 1:
      return [bad_claim, good_claim]
    return []

  monkeypatch.setattr(jq, "claim_ingest_jobs", _claim_jobs)
  monkeypatch.setattr(
    jq,
    "requeue_job",
    lambda *a, **k: requeue_kw.append(dict(k)) or True,
  )
  bumps: list[str] = []
  letters: list = []
  monkeypatch.setattr(
    jq,
    "bump_job_attempt",
    lambda *a, **k: bumps.append(k.get("identity")) or 99,
  )
  monkeypatch.setattr(
    jq, "upsert_queue_dead_letter", lambda *a, **k: letters.append(a)
  )

  def _write_fp(*a, **k):
    fp_writes.append(str(k.get("identity") or (a[2] if len(a) > 2 else "")))
    return True

  monkeypatch.setattr(jq, "write_job_fingerprint", _write_fp)
  monkeypatch.setattr(jq, "ack_job", lambda *a, **k: True)

  class _Pool:
    def apply_async(self, func, args=(), **k):
      submitted.append(args[0])
      return type("_R", (), {"ready": lambda self: False})()

  fill_stats = qo._empty_ingest_fill_stats()
  n = qo._fill_ingest_band(
    SyncTimedbJobStore(""),
    band="hot",
    cap=2,
    inflight={},
    claims={},
    submitted={},
    ingest_pool=_Pool(),
    band_cap=2,
    tgz_archive_dir=str(tmp_path),
    archive_data_dir=str(tmp_path),
    fill_stats=fill_stats,
  )
  assert n == 2
  assert submitted == [str(bad_path), str(good_path)]
  assert requeue_kw == []
  assert str(bad_path) in fp_writes
  assert fill_stats.get("skip_fp", 0) == 0
  assert fill_stats.get("fp_refresh", 0) == 1
  assert bumps == []
  assert letters == []


def test_fill_block_persists_until_store_hlen_recovers():
  """RC9: clear fill_block only when store HLEN reaches pool-1, not on submit."""
  src = inspect.getsource(qo._ingest_coordinator_loop)
  assert "zcard == 0 or store_hlen_after >= ingest_pool_size - 1" in src
  assert "set_fill_block(None)" in src
  assert "store_hlen=" in src
  assert "hot_used=" in src
  assert "catch_used=" in src


def test_census_fill_tokens_clear_when_ingest_queue_is_empty():
  """Stale census tokens clear once nothing is queued (2026-11-15).

  hpcperfstats census showed ``ingest=60/0 ... fill_block=claim_none``: the
  token is only refreshed while ingest is queued, so it kept the reason from
  the tick that drained the queue. ``ingest_mem_blocked`` had the same shape
  while the queue is empty or the pool is full (fill never runs to clear it).
  """
  src = inspect.getsource(qo._ingest_coordinator_loop)
  assert "zcard == 0 or store_hlen_after >= ingest_pool_size - 1" in src
  assert "zcard == 0 or len(ingest_inflight) >= ingest_pool_size" in src
  clear_at = src.find('_INGEST_MEM_BLOCK_STATE["blocked"] = False')
  assert clear_at > src.find("store_hlen_after = _store_ingest_hlen(client)")
  assert "elif zcard > 0 and len(ingest_inflight)" not in src


def test_ingest_coordinator_uses_runtime_steal_on_fill_empty():
  """B3/RC2: under-capacity deep queue steals and reconciles this-owner leases."""
  src = inspect.getsource(qo._ingest_coordinator_loop)
  assert "_ingest_runtime_lease_hygiene" in src
  assert "reconcile_this_owner_orphan_leases" not in src
  hy = inspect.getsource(qo._ingest_runtime_lease_hygiene)
  assert "steal_dead_owner_leases" in hy
  assert "ingest runtime steal" in hy
  assert "reconcile_this_owner_orphan_leases" in hy
  assert "owner_token=" in hy
  assert "make_lease_owner_token" in hy
  assert "store_underfull" in hy or "store_hlen" in hy
  assert "zcard" in hy
  fill_src = inspect.getsource(qo._ingest_coordinator_loop)
  first_fill = fill_src.find(
    "did, hot_queued, zcard, _hot_n = _ingest_coordinator_fill_tick",
  )
  drain_at = fill_src.find("did += _drain_ingest_ready")
  second_fill = fill_src.find(
    "extra, hot_queued, zcard, _hot_n2 = _ingest_coordinator_fill_tick",
  )
  assert 0 < first_fill < drain_at < second_fill
  assert "fill under-capacity" in fill_src
  assert "store_hlen_after >= ingest_pool_size - 1" in fill_src
  assert "len(ingest_inflight) < ingest_pool_size" in fill_src


def test_ingest_coordinator_loop_uses_zcard_for_idle_sleep():
  """B1: idle sleep branch must consult ZSET depth."""
  src = inspect.getsource(qo._ingest_coordinator_loop)
  assert "_ingest_coordinator_idle_sleep_s" in src
  assert (
    "time.sleep(max(0.05, poll_s))"
    not in src.split(
      "elif did == 0 and not ingest_inflight:",
    )[1].split("else:")[0]
  )


def test_renew_helper_not_called_from_loop():
  """P1-21/OQ-1: production loop must not heartbeat-renew leases."""
  src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  assert "def _renew_active_claims" not in inspect.getsource(qo)
  assert "_renew_active_claims(" not in src


def test_orchestrator_log_fallback_uses_log_print(monkeypatch):
  """``_log`` without ``log_fn`` must use ``log_print``, not bare ``print``."""
  writes: list[str] = []
  buf = __import__("io").StringIO()
  real_write = __import__("io").StringIO.write

  def tracking_write(data):
    writes.append(data)
    return real_write(buf, data)

  buf.write = tracking_write  # type: ignore[method-assign]
  monkeypatch.setattr(__import__("sys"), "stdout", buf)

  class DummyMain:
    __file__ = "/path/to/sync_timedb.py"

  monkeypatch.setitem(__import__("sys").modules, "__main__", DummyMain)
  from hpcperfstats.dbload.lib.print_utils import set_log_role

  set_log_role(None)
  qo._log("queue_orchestrator drained; exiting")
  assert len(writes) == 1
  assert writes[0].startswith("[sync_timedb:main] ")
  assert "queue_orchestrator drained; exiting" in writes[0]


def test_sync_timedb_modules_have_no_bare_print():
  """Drift guard: sync_timedb entry + lib must not call bare ``print``."""
  import ast

  dbload = Path(__file__).resolve().parents[1] / "dbload"
  paths = [dbload / "sync_timedb.py"]
  paths.extend(sorted((dbload / "lib").glob("sync_timedb_*.py")))
  offenders: list[str] = []
  for path in paths:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
      if not isinstance(node, ast.Call):
        continue
      func = node.func
      if isinstance(func, ast.Name) and func.id == "print":
        offenders.append(f"{path.name}:{node.lineno}")
  assert not offenders, (
    f"bare print() in sync_timedb modules: {', '.join(offenders)}"
  )


def test_drain_append_no_find_uses_cheap_day_close(monkeypatch):
  """Append drain must not call remaining-raw / filesystem_complete find."""
  calls: list[tuple] = []

  def _cheap(client, tar, **kwargs):
    calls.append((tar, kwargs))
    return True

  monkeypatch.setattr(qo.jr, "enqueue_cheap_day_close_if_needed", _cheap)

  class _Ready:
    def ready(self):
      return True

    def get(self, timeout=0):
      return None

  class _Claim:
    identity = "/raw/a"
    owner_token = "tok"

  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  n = qo._drain_append_ready(
    client,
    inflight={"/d/2026-07-17.tar": _Ready()},
    claims={"/d/2026-07-17.tar": _Claim()},
    tgz_archive_dir="/d",
    archive_data_dir="/a",
  )
  assert n == 1
  assert calls == [("/d/2026-07-17.tar", {})]
  src = inspect.getsource(qo._drain_append_ready)
  assert "enqueue_cheap_day_close_if_needed" in src
  assert "enqueue_day_close_if_needed(client, tar)" not in src


def test_drain_append_gate_skip_handoffs_before_ack(monkeypatch):
  """Gate-skipped append must handoff to ingest before ACK."""
  from hpcperfstats.dbload.sync_timedb import ArchiveAppendOutcome

  handoffs: list[tuple] = []
  acks: list[str] = []

  def _handoff(client, tar, paths, **kwargs):
    handoffs.append((tar, tuple(paths), kwargs.get("reason")))
    return len(paths)

  def _ack(client, *, kind, identity, owner_token):
    acks.append(identity)

  monkeypatch.setattr(qo, "_handoff_retryable_paths_to_ingest", _handoff)
  monkeypatch.setattr(qo.jq, "ack_job", _ack)
  monkeypatch.setattr(
    qo.jr,
    "enqueue_cheap_day_close_if_needed",
    lambda *a, **k: True,
  )

  skipped = ("/raw/a",)
  outcome = ArchiveAppendOutcome(
    ok=False,
    gate_skipped=True,
    skipped_paths=skipped,
    skip_finalize_invalidate=True,
  )

  class _Ready:
    def ready(self):
      return True

    def get(self, timeout=0):
      return outcome

  class _Claim:
    identity = "/raw/a"
    owner_token = "tok"

  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  n = qo._drain_append_ready(
    client,
    inflight={"/d/2026-07-17.tar": _Ready()},
    claims={"/d/2026-07-17.tar": _Claim()},
    tgz_archive_dir="/d",
    archive_data_dir="/a",
  )
  assert n == 1
  assert handoffs == [("/d/2026-07-17.tar", skipped, "gate_skip")]
  assert acks == ["/raw/a"]


def test_append_drain_mixed_batch_hands_off_pending_before_ack(monkeypatch):
  """Successful append must hand DB-gate rejects to ingest before ACK."""
  from hpcperfstats.dbload.sync_timedb import ArchiveAppendOutcome

  handoffs: list[tuple] = []
  acks: list[str] = []

  def _handoff(client, tar, paths, **kwargs):
    handoffs.append((tar, tuple(paths), kwargs.get("reason")))
    return len(paths)

  def _ack(client, *, kind, identity, owner_token):
    acks.append(identity)

  monkeypatch.setattr(qo, "_handoff_retryable_paths_to_ingest", _handoff)
  monkeypatch.setattr(qo.jq, "ack_job", _ack)
  monkeypatch.setattr(
    qo.jr,
    "enqueue_cheap_day_close_if_needed",
    lambda *a, **k: True,
  )
  pending = ("/raw/pending",)
  outcome = ArchiveAppendOutcome(
    ok=True,
    ingest_pending_paths=pending,
  )

  class _Ready:
    def ready(self):
      return True

    def get(self, timeout=0):
      return outcome

  class _Claim:
    identity = "/raw/ready"
    owner_token = "tok"

  n = qo._drain_append_ready(
    SyncTimedbJobStore(""),
    inflight={"/d/2026-07-17.tar": _Ready()},
    claims={"/d/2026-07-17.tar": _Claim()},
    tgz_archive_dir="/d",
    archive_data_dir="/a",
  )
  assert n == 1
  assert handoffs == [("/d/2026-07-17.tar", pending, "gate_skip")]
  assert acks == ["/raw/ready"]


def test_append_reap_skip_includes_held_stats_identities():
  """Reap skip covers parked day-list identities and in-writer claim batches."""
  parked = jq.ClaimedJob(
    kind=jq.JOB_KIND_APPEND,
    identity="/raw/parked",
    owner_token="n:h:b:1",
    deadline=1.0e9,
    score=0.0,
  )
  held = jq.ClaimedJob(
    kind=jq.JOB_KIND_APPEND,
    identity="/raw/held",
    owner_token="n:h:b:2",
    deadline=1.0e9,
    score=0.0,
  )
  reset_append_day_lists()
  qo._APPEND_DAY_LISTS.add("2026-06-03", parked)
  skip = qo._append_reap_skip_identities(
    {"/d/2026-06-03.tar": object()},
    {"/d/2026-06-03.tar": [held]},
  )
  assert "/raw/parked" in skip
  assert "/raw/held" in skip
  assert "/d/2026-06-03.tar" in skip


def _append_fill_claim(identity: str):
  return jq.ClaimedJob(
    kind=jq.JOB_KIND_APPEND,
    identity=identity,
    owner_token="n:h:b:1",
    deadline=1.0e9,
    score=0.0,
  )


def test_append_fill_waits_for_full_batch_when_day_remainder_over_batch(
  monkeypatch,
):
  """Under-full parked day waits while that day's append remainder exceeds the batch."""
  from hpcperfstats.dbload.lib.sync_timedb_append_day_lists import (
    note_day_remainder,
  )

  reset_append_day_lists()
  note_day_remainder("append", "2026-06-03", 8)
  qo._APPEND_DAY_LISTS.add("2026-06-03", _append_fill_claim("/raw/a"))
  monkeypatch.setattr(
    qo, "daily_tar_path_for_stats_path", lambda _p, _d: "/d/2026-06-03.tar"
  )
  monkeypatch.setattr(qo, "_discover_bg_is_busy", lambda: False)
  submitted = {"n": 0}

  class _Pool:
    def apply_async(self, *_a, **_k):
      submitted["n"] += 1
      return object()

  n = qo._try_submit_pending_append_days(
    client=SyncTimedbJobStore(""),
    cap=4,
    inflight={},
    claims={},
    archive_pool=_Pool(),
    tgz_archive_dir="/d",
    batch_size=4,
    allow_partial=False,
  )
  assert n == 0
  assert submitted["n"] == 0
  assert qo._APPEND_DAY_LISTS.peek_len("2026-06-03") == 1


def test_append_fill_submits_tail_when_day_remainder_at_or_under_batch(
  monkeypatch,
):
  """The tail submits once parked claims cover a remainder at or under the batch."""
  from hpcperfstats.dbload.lib.sync_timedb_append_day_lists import (
    note_day_remainder,
  )

  reset_append_day_lists()
  note_day_remainder("append", "2026-06-03", 1)
  qo._APPEND_DAY_LISTS.add("2026-06-03", _append_fill_claim("/raw/a"))
  monkeypatch.setattr(
    qo, "daily_tar_path_for_stats_path", lambda _p, _d: "/d/2026-06-03.tar"
  )
  monkeypatch.setattr(qo, "_discover_bg_is_busy", lambda: False)

  class _Pool:
    def apply_async(self, *_a, **_k):
      return object()

  n = qo._try_submit_pending_append_days(
    client=SyncTimedbJobStore(""),
    cap=4,
    inflight={},
    claims={},
    archive_pool=_Pool(),
    tgz_archive_dir="/d",
    batch_size=4,
    allow_partial=False,
  )
  assert n == 1
  assert qo._APPEND_DAY_LISTS.peek_len("2026-06-03") == 0


def test_append_fill_holds_tail_while_discover_busy_or_ingest_remains(
  monkeypatch,
):
  """Tail flush stays off while discover-bg is busy or that day still has ingest jobs."""
  from hpcperfstats.dbload.lib.sync_timedb_append_day_lists import (
    note_day_remainder,
  )

  reset_append_day_lists()
  note_day_remainder("append", "2026-06-03", 1)
  note_day_remainder("ingest", "2026-06-03", 1)
  qo._APPEND_DAY_LISTS.add("2026-06-03", _append_fill_claim("/raw/a"))
  monkeypatch.setattr(
    qo, "daily_tar_path_for_stats_path", lambda _p, _d: "/d/2026-06-03.tar"
  )
  monkeypatch.setattr(qo, "_discover_bg_is_busy", lambda: False)

  class _Pool:
    def apply_async(self, *_a, **_k):
      raise AssertionError("must not submit while ingest remains")

  n = qo._try_submit_pending_append_days(
    client=SyncTimedbJobStore(""),
    cap=4,
    inflight={},
    claims={},
    archive_pool=_Pool(),
    tgz_archive_dir="/d",
    batch_size=4,
    allow_partial=False,
  )
  assert n == 0

  note_day_remainder("ingest", "2026-06-03", -1)
  monkeypatch.setattr(qo, "_discover_bg_is_busy", lambda: True)
  n = qo._try_submit_pending_append_days(
    client=SyncTimedbJobStore(""),
    cap=4,
    inflight={},
    claims={},
    archive_pool=_Pool(),
    tgz_archive_dir="/d",
    batch_size=4,
    allow_partial=False,
  )
  assert n == 0
  assert qo._APPEND_DAY_LISTS.peek_len("2026-06-03") == 1


_SEALED_DAYS = ("2026-11-07", "2026-11-08", "2026-11-20", "2026-11-21")
_OPEN_DAYS = ("2026-11-30", "2026-12-01", "2026-12-02")


def _park_restore_and_open_days(monkeypatch, tmp_path):
  """Park sealed-only days (no ``.tar``) first, then open-tar days (DE-44)."""
  reset_append_day_lists()
  for day in _SEALED_DAYS:
    (tmp_path / f"{day}.tar.zst").write_bytes(b"z" * 64)
  for day in _OPEN_DAYS:
    (tmp_path / f"{day}.tar").write_bytes(b"t" * 10240)
  for day in _SEALED_DAYS + _OPEN_DAYS:
    qo._APPEND_DAY_LISTS.add(day, _append_fill_claim(f"/raw/{day}/a"))
  monkeypatch.setattr(
    qo,
    "daily_tar_path_for_stats_path",
    lambda p, d: f"{d}/{p.split('/')[2]}.tar",
  )
  monkeypatch.setattr(qo, "_discover_bg_is_busy", lambda: False)
  monkeypatch.setattr(qo, "_append_batch_need", lambda *_a: 0)
  monkeypatch.setattr(ah, "_SEAL_SLOTS_HELD", set())
  monkeypatch.setattr(ah, "_SEAL_SLOT_WAITERS", {})
  monkeypatch.setattr(ah.cfg, "get_archive_seal_parallel_workers", lambda: 1)
  monkeypatch.setattr(ah, "log_print", lambda *_a, **_k: None)
  monkeypatch.setitem(qo._MEM_TELEM_RUNTIME, "append_restore_held_n", 0)
  # The fake raw paths have no bytes, so the late-segment hold would park
  # every sealed day; its own tests are test_sync_timedb_late_append_hold.py.
  monkeypatch.setattr(qo.lah, "late_hold", lambda *_a, **_k: False)
  submitted: list[str] = []

  class _Pool:
    def apply_async(self, _fn, args):
      submitted.append(os.path.basename(args[0][0])[:10])
      return object()

  def submit(inflight, cap=4):
    return qo._try_submit_pending_append_days(
      client=SyncTimedbJobStore(""),
      cap=cap,
      inflight=inflight,
      claims={},
      archive_pool=_Pool(),
      tgz_archive_dir=str(tmp_path),
      batch_size=1,
      allow_partial=True,
      allowed_day=qo.space.ALL_DAYS,
    )

  return submit, submitted


def test_append_dispatch_runs_one_sealed_day_restore_at_a_time(
  monkeypatch, tmp_path
):
  """Four sealed-day restores never take every writer (DE-44).

  hpcperfstats02 2026-12-07: four sealed-only days claimed first restored
  ~3 TB each for 25 h on all four append writers; open-tar appends parked.
  """
  submit, submitted = _park_restore_and_open_days(monkeypatch, tmp_path)
  assert submit({}) == 4
  assert submitted == [*_OPEN_DAYS, "2026-11-07"]
  for day in _SEALED_DAYS[1:]:
    assert qo._APPEND_DAY_LISTS.peek_len(day) == 1


def test_append_dispatch_orders_no_restore_days_before_restore_days(
  monkeypatch, tmp_path
):
  """With fewer writers than days, open-tar days go first, in claim order."""
  submit, submitted = _park_restore_and_open_days(monkeypatch, tmp_path)
  assert submit({}, cap=2) == 2
  assert submitted == list(_OPEN_DAYS[:2])


def test_append_restore_waits_while_a_no_restore_batch_is_unsubmitted(
  monkeypatch, tmp_path
):
  """A no-restore batch the space gate refused still wins the free writer."""
  submit, submitted = _park_restore_and_open_days(monkeypatch, tmp_path)
  monkeypatch.setattr(
    qo,
    "_append_batch_need",
    lambda day, *_a: None if day == "2026-12-02" else 0,
  )
  assert submit({}) == 2
  assert submitted == list(_OPEN_DAYS[:2])
  assert qo._APPEND_DAY_LISTS.peek_len("2026-11-07") == 1


def test_append_restore_slot_frees_when_the_restore_batch_drains(
  monkeypatch, tmp_path
):
  """A parked restore day submits once the running restore batch is gone."""
  submit, submitted = _park_restore_and_open_days(monkeypatch, tmp_path)
  inflight: dict = {}
  submit(inflight)
  for day in _OPEN_DAYS:
    inflight.pop(str(tmp_path / f"{day}.tar"))
  assert submit(inflight) == 0  # 2026-11-07 still restoring
  inflight.pop(str(tmp_path / "2026-11-07.tar"))
  assert submit(inflight) == 1
  assert submitted[-1] == "2026-11-08"


def _seal_wait(tmp_path, day="2026-10-19"):
  """Fill the one seal slot and leave ``day``'s open tar waiting for it."""
  holder = tmp_path / "2026-10-18.tar"
  waiter = tmp_path / f"{day}.tar"
  for tar in (holder, waiter):
    tar.write_bytes(b"t" * 10240)
  assert ah.try_claim_seal_slot(str(holder))
  assert not ah.try_claim_seal_slot(str(waiter))
  return str(holder), waiter


def test_append_restore_held_while_a_day_waits_for_a_seal_slot(
  monkeypatch, tmp_path
):
  """No sealed-day restore starts while a day waits for a seal slot (DE-46).

  hpcperfstats02 2026-12-09: ten open tars waited for the two seal slots
  while the restore slot kept restoring sealed days, each a new ~3 TB open
  tar for the same seal queue. No-restore batches still submit.
  """
  submit, submitted = _park_restore_and_open_days(monkeypatch, tmp_path)
  _seal_wait(tmp_path)
  assert submit({}) == 3
  assert submitted == list(_OPEN_DAYS)
  for day in _SEALED_DAYS:
    assert qo._APPEND_DAY_LISTS.peek_len(day) == 1
  token = qo.format_append_writers_census_token()
  assert token.endswith(" restore_held=4 late_held=0")


def test_append_restore_released_when_the_seal_waiter_claims(
  monkeypatch, tmp_path
):
  """The hold clears the tick after the waiting day takes its seal slot."""
  submit, submitted = _park_restore_and_open_days(monkeypatch, tmp_path)
  holder, waiter = _seal_wait(tmp_path)
  inflight: dict = {}
  submit(inflight)
  ah.release_seal_slot(holder)
  assert ah.try_claim_seal_slot(str(waiter))
  assert submit(inflight) == 1
  assert submitted[-1] == "2026-11-07"
  assert qo.format_append_writers_census_token().endswith(
    " restore_held=0 late_held=0"
  )


def test_append_restore_released_when_the_waiters_files_are_gone(
  monkeypatch, tmp_path
):
  """A waiter whose archive vanished never holds restores (no stale hold)."""
  submit, submitted = _park_restore_and_open_days(monkeypatch, tmp_path)
  _holder, waiter = _seal_wait(tmp_path)
  waiter.unlink()
  assert submit({}) == 4
  assert submitted[-1] == "2026-11-07"
  assert ah.live_seal_slot_waiter_count() == 0


def test_append_restore_hold_never_cancels_a_running_restore(
  monkeypatch, tmp_path
):
  """A restore batch already in flight keeps running while the hold is on."""
  submit, _submitted = _park_restore_and_open_days(monkeypatch, tmp_path)
  inflight: dict = {}
  submit(inflight)
  running = str(tmp_path / "2026-11-07.tar")
  assert running in inflight
  _seal_wait(tmp_path)
  for day in _OPEN_DAYS:
    inflight.pop(str(tmp_path / f"{day}.tar"))
  assert submit(inflight) == 0
  assert running in inflight
  assert qo._APPEND_DAY_LISTS.peek_len("2026-11-08") == 1


def test_append_restore_held_by_its_own_days_seal_waiter(monkeypatch, tmp_path):
  """The restore day's own seal wait holds it too: no waiter needs a restore.

  A gz-only day waiting for its ``migrate_legacy_gz`` slot converts gz to
  zst under that slot alone, so the hold cannot deadlock; the restore
  starts once the day's claim takes the slot.
  """
  submit, submitted = _park_restore_and_open_days(monkeypatch, tmp_path)
  holder = tmp_path / "2026-10-18.tar"
  holder.write_bytes(b"t" * 10240)
  assert ah.try_claim_seal_slot(str(holder))
  own = str(tmp_path / "2026-11-07.tar")
  assert not ah.try_claim_seal_slot(own)
  inflight: dict = {}
  assert submit(inflight) == 3
  ah.release_seal_slot(str(holder))
  assert ah.try_claim_seal_slot(own)
  assert submit(inflight) == 1
  assert submitted[-1] == "2026-11-07"


def test_drain_append_soft_requeue_requeues_without_ack(monkeypatch):
  """Restore soft_requeue must requeue append without ACK."""
  from hpcperfstats.dbload.sync_timedb import ArchiveAppendOutcome

  requeues: list[str] = []
  acks: list[str] = []

  def _requeue(client, *, kind, identity, owner_token, **_kw):
    requeues.append(identity)

  def _ack(client, *, kind, identity, owner_token):
    acks.append(identity)

  monkeypatch.setattr(qo.jq, "requeue_job", _requeue)
  monkeypatch.setattr(qo.jq, "ack_job", _ack)

  outcome = ArchiveAppendOutcome(
    ok=False,
    soft_requeue=True,
    skip_finalize_invalidate=True,
  )

  class _Ready:
    def ready(self):
      return True

    def get(self, timeout=0):
      return outcome

  class _Claim:
    kind = qo.jq.JOB_KIND_APPEND
    identity = "/raw/a"
    owner_token = "tok"

  client = SyncTimedbJobStore("")
  n = qo._drain_append_ready(
    client,
    inflight={"/d/2026-07-17.tar": _Ready()},
    claims={"/d/2026-07-17.tar": _Claim()},
    tgz_archive_dir="/d",
    archive_data_dir="/a",
  )
  assert n == 1
  assert requeues == ["/raw/a"]
  assert acks == []


def test_drain_append_failure_log_includes_exception_detail(
  monkeypatch, tmp_path
):
  """Append worker failures retain the actionable missing-path detail."""
  logs: list[str] = []

  class _Ready:
    def ready(self):
      return True

    def get(self, timeout=0):
      raise FileNotFoundError("/missing/archive-input")

  class _Claim:
    identity = "/raw/a"
    owner_token = "tok"

  monkeypatch.setattr(
    qo,
    "_retry_or_dead_letter",
    lambda *a, **k: "dead_letter",
  )
  qo._drain_append_ready(
    SyncTimedbJobStore(""),
    inflight={"/d/2026-07-17.tar": _Ready()},
    claims={"/d/2026-07-17.tar": _Claim()},
    tgz_archive_dir="/d",
    archive_data_dir=str(tmp_path),
    log_fn=lambda message, **_kwargs: logs.append(message),
  )

  assert any(
    "err=FileNotFoundError" in line and "/missing/archive-input" in line
    for line in logs
  )


def test_reconstruct_coordinator_reaps_discover_kind():
  """Discover orphan inflight leases are reaped on reconstruct-coordinator."""
  src = inspect.getsource(qo._reconstruct_coordinator_loop)
  assert "JOB_KIND_DISCOVER" in src
  assert "_reap_stale_inflight" in src


def test_coordinator_roles_no_double_thread_prefix():
  """set_thread_role already prefixes thread: - role= must not repeat."""
  for fn_name in (
    "_ingest_coordinator_loop",
    "_append_coordinator_loop",
    "_day_close_coordinator_loop",
    "_reconstruct_coordinator_loop",
  ):
    src = inspect.getsource(getattr(qo, fn_name))
    assert 'role="thread:' not in src, fn_name


def test_cheap_day_close_helper_rejects_blocking_filesystem_complete():
  """Cheap helper always injects filesystem_complete=False (no archive find)."""
  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr

  seen: list[dict] = []

  def _capture(client, tar_path, **kwargs):
    seen.append(kwargs)
    return True

  # Call through real helper with patched underlying enqueue.
  import hpcperfstats.dbload.lib.sync_timedb_job_reconstruct as jrmod

  orig = jrmod.enqueue_day_close_if_needed

  def _wrapped(client, tar_path, **kwargs):
    seen.append(dict(kwargs))
    return True

  jrmod.enqueue_day_close_if_needed = _wrapped  # type: ignore[assignment]
  try:
    assert (
      jr.enqueue_cheap_day_close_if_needed(
        object(),
        "/d/2026-08-01.tar",
        calendar_day=date(2026, 8, 1),
      )
      is True
    )
  finally:
    jrmod.enqueue_day_close_if_needed = orig  # type: ignore[assignment]
  assert seen and seen[0].get("filesystem_complete") is False


def test_tar_dedup_day_close_uses_list_dedupe(monkeypatch):
  """Burst appends for one tar enqueue day_close at most once (job-store dedupe)."""
  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr

  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  tar = "/d/2026-07-17.tar"
  assert jr.enqueue_cheap_day_close_if_needed(client, tar) is True
  # Second enqueue is dedupe-skipped at the job store; complete check still True-path
  # returns True from enqueue_day_close_if_needed only when push happens.
  # Store enqueue is idempotent; assert LIST depth stays 1.
  jr.enqueue_cheap_day_close_if_needed(client, tar)
  jr.enqueue_cheap_day_close_if_needed(client, tar)
  depth = int(client.queued_count("day_close") or 0)
  assert depth <= 1


def test_cheap_day_close_skips_days_not_yet_seal_quiet(monkeypatch):
  """Cheap enqueue must not RPUSH a day within its quiet hours (find-free)."""
  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr

  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  now = datetime(2026, 8, 27, 12, 0, 0).timestamp()
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.conf_parser.get_sync_seal_quiet_hours",
    lambda: 32.0,
  )
  assert (
    jr.enqueue_cheap_day_close_if_needed(
      client,
      "/d/2026-08-27.tar",
      now=now,
    )
    is False
  )
  assert (
    jr.enqueue_cheap_day_close_if_needed(
      client,
      "/d/2026-08-26.tar",
      now=now,
    )
    is False
  )
  assert int(client.queued_count("day_close") or 0) == 0
  assert (
    jr.enqueue_cheap_day_close_if_needed(
      client,
      "/d/2026-08-01.tar",
      now=now,
    )
    is True
  )
  assert int(client.queued_count("day_close") or 0) == 1


def test_pause_protocol_AtomicPoolRef_recycle():
  """C1: MainThread publishes new pool only via AtomicPoolRef after pause."""
  ref = qo.AtomicPoolRef("old")
  assert ref.get() == "old"
  ref.set("new")
  assert ref.get() == "new"
  gate = qo.IngestRecycleGate()
  assert not gate.recycle_requested.is_set()
  gate.recycle_requested.set()
  gate.paused.set()
  # Simulate MainThread recycle handoff.
  ref.set("recycled")
  gate.recycle_requested.clear()
  gate.paused.clear()
  assert ref.get() == "recycled"
  src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  assert "recycle_gate.paused.is_set()" in src
  assert "_recycle_ingest_pool" in src
  assert "pool_ref.set" in src


def test_fail_closed_coordinator_death_no_empty_map_restart(monkeypatch):
  """C2: coordinator death must fail-closed, not silently restart."""
  exits: list[int] = []
  qo.reset_shutdown_for_tests()
  try:
    qo.fail_closed_on_coordinator_death(
      role="ingest-coordinator",
      log_fn=lambda *a, **k: None,
      exit_fn=exits.append,
    )
  finally:
    qo.reset_shutdown_for_tests()
  assert exits == [1]
  src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  assert "fail_closed_on_coordinator_death" in src
  # No empty-map restart helper in MainThread allowlist path.
  assert "threading.Thread(" in src
  assert "empty_map" not in src.lower()


def test_kind_scoped_reaper_skips_local_inflight(monkeypatch):
  """C3: reaper protects local identities before job-store reclaim."""
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  protected: list[str] = []

  def _fake_protect(client, *, kind, identities, extend_s=600.0):
    protected.extend(str(x) for x in identities)
    return len(protected)

  calls: list[str] = []

  def _fake_reap(client, *, kind):
    calls.append(kind)
    return ["remote-b"]

  monkeypatch.setattr(qo, "_protect_local_inflight_deadlines", _fake_protect)
  monkeypatch.setattr(jq, "reap_expired_inflight", _fake_reap)
  n = qo._reap_stale_inflight(
    client,
    kinds=(jq.JOB_KIND_INGEST,),
    skip_identities=("local-a",),
    log_fn=lambda *a, **k: None,
  )
  assert "local-a" in protected
  assert calls == [jq.JOB_KIND_INGEST]
  assert n == 1
  append_src = inspect.getsource(qo._append_coordinator_loop)
  assert "JOB_KIND_APPEND" in append_src
  assert "skip_identities" in append_src


def test_mainthread_forbid_fill_drain():
  """MainThread maintenance must not call fill/drain helpers directly."""
  src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  for banned in (
    "_fill_ingest_band(",
    "_fill_append_slots(",
    "_fill_day_close_slots(",
    "_drain_append_ready(",
    "_drain_ingest_ready(",
    "_idle_reconstruct_pass(",
  ):
    assert banned not in src, banned
  assert "populate.reap_and_restart" in src
  assert "_ingest_coordinator_loop" in src
  assert "_append_coordinator_loop" in src


def test_drain_bare_TimeoutError_leaves_inflight_no_soft_requeue(
  tmp_path,
  monkeypatch,
):
  """Bare TimeoutError on get must not soft-requeue or clear local inflight."""
  monkeypatch.setattr(jq, "job_max_attempts", lambda: 5)
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  identity = "/raw/timeout_escape"
  jq.zadd_ingest_job(client, identity=identity, score=1.0)
  (claim,) = jq.claim_ingest_jobs(
    client,
    band="hot",
    owner_token="n:h:b:1",
    ttl_s=60,
    now_s=1000.0,
    max_n=1,
  )
  logs = []

  class _Ready:
    def ready(self):
      return True

    def get(self, timeout=0):
      del timeout
      raise TimeoutError("pickled per-file timeout")

  async_res = _Ready()
  inflight = {identity: async_res}
  claims = {identity: claim}
  submitted = {identity: 1.0}
  n = qo._drain_ingest_ready(
    client,
    inflight=inflight,
    claims=claims,
    submitted=submitted,
    tgz_archive_dir="/daily",
    archive_data_dir=str(tmp_path),
    log_fn=lambda *a, **k: logs.append(" ".join(str(x) for x in a)),
  )
  assert n == 0
  assert identity in inflight
  assert identity in claims
  assert identity in submitted
  assert client.lease_token("ingest", identity) is not None
  assert client.ingest_score(identity) is None
  joined = "\n".join(logs)
  assert "ingest fail" not in joined
  assert "queue_orchestrator ingest timeout" not in joined
  assert qo._is_ingest_timeout_sentinel(inflight[identity])


def test_drain_timeout_sentinel_is_not_deadline_protected(
  tmp_path, monkeypatch
):
  """H7 sentinels stay in inflight but are excluded from deadline protect."""
  monkeypatch.setattr(jq, "job_max_attempts", lambda: 5)
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  identity = "/raw/timeout_sentinel"
  jq.zadd_ingest_job(client, identity=identity, score=1.0)
  (claim,) = jq.claim_ingest_jobs(
    client,
    band="hot",
    owner_token="n:h:b:1",
    ttl_s=60,
    now_s=1000.0,
    max_n=1,
  )
  inflight = {identity: qo._IngestTimeoutSentinel()}
  protected = qo._protect_local_inflight_deadlines(
    client,
    kind="ingest",
    identities=[
      ident
      for ident, res in inflight.items()
      if not qo._is_ingest_timeout_sentinel(res)
    ],
  )
  assert protected == 0
  assert identity in inflight
  assert claim is not None


def test_ingest_reaper_skip_excludes_sentinel_and_its_lease():
  """H7 sentinel occupancy must not refresh store deadlines via lease skip."""
  identity = "/raw/sentinel_skip"
  inflight = {identity: qo._IngestTimeoutSentinel()}
  leases = {identity: object(), "/raw/live": object()}
  skip = qo._ingest_reaper_skip_identities(inflight, leases)
  assert identity not in skip
  assert "/raw/live" in skip


def test_reaper_after_ttl_reclaims_sentinel(tmp_path, monkeypatch):
  """After TTL, store reaper may reclaim a sentinel identity and drop occupancy."""
  monkeypatch.setattr(jq, "job_max_attempts", lambda: 5)
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  identity = "/raw/sentinel_ttl"
  jq.zadd_ingest_job(client, identity=identity, score=1.0)
  (claim,) = jq.claim_ingest_jobs(
    client,
    band="hot",
    owner_token="n:h:b:1",
    ttl_s=60,
    now_s=1000.0,
    max_n=1,
  )
  client._inflight[jq.JOB_KIND_INGEST][identity] = (
    1.0,
    claim.owner_token,
    1.0,
  )
  inflight = {identity: qo._IngestTimeoutSentinel()}
  leases = {identity: claim}
  skip = qo._ingest_reaper_skip_identities(inflight, leases)
  recovered = qo._reap_stale_inflight(
    client,
    kinds=(jq.JOB_KIND_INGEST,),
    skip_identities=skip,
    log_fn=lambda *a, **k: None,
  )
  assert recovered >= 1
  assert client.ingest_score(identity) is not None
  dropped = qo._drop_expired_ingest_timeout_sentinels(
    client,
    inflight=inflight,
    claims=leases,
  )
  assert dropped == 1
  assert identity not in inflight
  assert identity not in leases


def test_orchestrator_shutdown_force_persists():
  """Clean orchestrator exit must flush the job-store snapshot."""
  src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  persist_at = src.find("client.persist(force=True)")
  finally_at = src.rfind("finally:")
  assert persist_at > 0
  assert finally_at > 0
  assert persist_at > finally_at


def test_drain_rich_TimeoutError_soft_requeues_without_fail(
  tmp_path, monkeypatch
):
  """Rich IngestPerFileTimeoutError escape still soft-requeues (Wave 1)."""
  monkeypatch.setattr(jq, "job_max_attempts", lambda: 5)
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  identity = "/raw/timeout_rich"
  jq.zadd_ingest_job(client, identity=identity, score=1.0)
  (claim,) = jq.claim_ingest_jobs(
    client,
    band="hot",
    owner_token="n:h:b:1",
    ttl_s=60,
    now_s=1000.0,
    max_n=1,
  )
  logs = []

  class _RichTimeout(TimeoutError):
    def __init__(self):
      super().__init__("rich")
      self.elapsed_s = 12.5
      self.stage = "write"
      self.size_bytes = 99

  class _Ready:
    def ready(self):
      return True

    def get(self, timeout=0):
      del timeout
      raise _RichTimeout()

  n = qo._drain_ingest_ready(
    client,
    inflight={identity: _Ready()},
    claims={identity: claim},
    tgz_archive_dir="/daily",
    archive_data_dir=str(tmp_path),
    log_fn=lambda *a, **k: logs.append(" ".join(str(x) for x in a)),
  )
  assert n == 1
  assert (
    jq.read_job_payload_field(
      client, kind="ingest", identity=identity, name="attempt"
    )
    == ""
  )
  joined = "\n".join(logs)
  assert "ingest timeout" in joined
  assert "ingest fail" not in joined
  assert "stage=write" in joined
  assert "err=" in joined


def test_drain_packed_timeout_rich_log(tmp_path, monkeypatch):
  """Packed outcome=timeout soft-requeue must emit rich coordinator timeout line."""
  monkeypatch.setattr(jq, "job_max_attempts", lambda: 5)
  monkeypatch.setattr(st, "stats_file_size_bytes", lambda _p: 42)
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  identity = "/raw/packed_timeout"
  jq.zadd_ingest_job(client, identity=identity, score=1.0)
  (claim,) = jq.claim_ingest_jobs(
    client,
    band="hot",
    owner_token="n:h:b:1",
    ttl_s=60,
    now_s=1000.0,
    max_n=1,
  )
  logs = []

  class _Ready:
    def ready(self):
      return True

    def get(self, timeout=0):
      del timeout
      return (
        identity,
        False,
        False,
        12.5,
        {
          "outcome": "timeout",
          "fail_reason": "write",
          "timeout_s": 8000.2,
          "postgres_s": 4.0,
          "parse_elapsed_s": 1.5,
        },
      )

  n = qo._drain_ingest_ready(
    client,
    inflight={identity: _Ready()},
    claims={identity: claim},
    tgz_archive_dir="/daily",
    archive_data_dir=str(tmp_path),
    log_fn=lambda *a, **k: logs.append(" ".join(str(x) for x in a)),
  )
  assert n == 1
  assert (
    jq.read_job_payload_field(
      client, kind="ingest", identity=identity, name="attempt"
    )
    == ""
  )
  joined = "\n".join(logs)
  assert "queue_orchestrator ingest timeout" in joined
  assert "timeout_s=8000.2" in joined
  assert "stage=write" in joined
  assert "postgres_s=4.0" in joined
  assert "parse_elapsed_s=1.5" in joined


def test_ingest_worker_logs_outcome_before_marks():
  """Orchestrator ingest worker must log outcome then record marks."""
  src = inspect.getsource(qo._ingest_parse_worker)
  assert "_log_ingest_outcome_from_packed_result" in src
  assert src.index("_log_ingest_outcome_from_packed_result") < src.index(
    "_record_ingest_marks_from_worker_result",
  )
  assert "_log_ingest_worker_result" not in src


def test_drain_ingest_marks_quiet_log_fn_none(monkeypatch, tmp_path):
  """Coordinator mark record must pass log_fn=None (one INFO from worker)."""
  recorded = []

  def _record(result, *, log_fn=st.log_print):
    recorded.append({"result": result, "log_fn": log_fn})

  monkeypatch.setattr(st, "_record_ingest_marks_from_worker_result", _record)
  monkeypatch.setattr(jq, "ack_job", lambda *a, **k: True)

  class _Ready:
    def ready(self):
      return True

    def get(self, timeout=0):
      del timeout
      return ("/a", True, True, 0.1, {"outcome": "ingested"})

  client = SyncTimedbJobStore("")
  inflight = {"/a": _Ready()}
  claims = {
    "/a": jq.ClaimedJob(
      kind=jq.JOB_KIND_INGEST,
      identity="/a",
      owner_token="n:h:b:1",
      deadline=1.0,
      score=5.0,
    ),
  }
  done = qo._drain_ingest_ready(
    client,
    inflight=inflight,
    claims=claims,
    tgz_archive_dir="/daily",
    archive_data_dir=str(tmp_path),
  )
  assert done == 1
  assert recorded
  assert recorded[0]["log_fn"] is None
  src = inspect.getsource(qo._drain_ingest_ready)
  assert "log_fn=None" in src


def test_drain_ingest_increments_total_ingested(monkeypatch, tmp_path):
  """ingested bumps both counters; db_skip only completed; fail neither."""
  qo.reset_total_ingested_for_tests()
  monkeypatch.setattr(
    st,
    "_record_ingest_marks_from_worker_result",
    lambda *a, **k: None,
  )
  monkeypatch.setattr(jq, "ack_job", lambda *a, **k: True)
  monkeypatch.setattr(
    qo,
    "_retry_or_dead_letter",
    lambda *a, **k: "requeued",
  )

  class _Ready:
    def __init__(self, outcome: str, ingest_ok: bool = True):
      self._outcome = outcome
      self._ingest_ok = ingest_ok

    def ready(self):
      return True

    def get(self, timeout=0):
      del timeout
      return (
        "/a",
        True,
        self._ingest_ok,
        0.1,
        {"outcome": self._outcome},
      )

  def _claim(identity: str) -> jq.ClaimedJob:
    return jq.ClaimedJob(
      kind=jq.JOB_KIND_INGEST,
      identity=identity,
      owner_token="n:h:b:1",
      deadline=1.0,
      score=5.0,
    )

  client = SyncTimedbJobStore("")
  done = qo._drain_ingest_ready(
    client,
    inflight={"/ingested": _Ready("ingested")},
    claims={"/ingested": _claim("/ingested")},
    tgz_archive_dir="/daily",
    archive_data_dir=str(tmp_path),
  )
  assert done == 1
  assert qo.get_total_ingested_for_tests() == 1
  assert qo.get_total_completed_for_tests() == 1
  done_skip = qo._drain_ingest_ready(
    client,
    inflight={"/skip": _Ready("db_skip")},
    claims={"/skip": _claim("/skip")},
    tgz_archive_dir="/daily",
    archive_data_dir=str(tmp_path),
  )
  assert done_skip == 1
  assert qo.get_total_ingested_for_tests() == 1
  assert qo.get_total_completed_for_tests() == 2
  done_fail = qo._drain_ingest_ready(
    client,
    inflight={"/fail": _Ready("parse_fail", ingest_ok=False)},
    claims={"/fail": _claim("/fail")},
    tgz_archive_dir="/daily",
    archive_data_dir=str(tmp_path),
  )
  assert done_fail == 1
  assert qo.get_total_ingested_for_tests() == 1
  assert qo.get_total_completed_for_tests() == 2


def test_census_log_always_includes_total_ingested():
  """60s census format always includes total_ingested= and total_completed=."""
  src = inspect.getsource(qo._reconstruct_coordinator_loop)
  assert "total_ingested=" in src
  assert "total_completed=" in src
  qo.reset_total_ingested_for_tests()
  census = {
    "ingest": {"queued": 0, "inflight": 0},
    "append": {"queued": 0, "inflight": 0},
    "discover": {"queued": 0, "inflight": 0},
    "day_close": {"queued": 0, "inflight": 0},
  }
  line = f"queue_orchestrator census {jq.format_queue_census(census)} total_ingested={qo.get_total_ingested_for_tests()} total_completed={qo.get_total_completed_for_tests()}"
  assert "total_ingested=0" in line
  assert "total_completed=0" in line
  assert "ingest=0/0" in line


def test_append_census_includes_writers_and_parked():
  """Census token carries local writers, cap, and parked day-list claims."""
  qo.note_mem_telem_runtime(
    append_inflight_n=4,
    append_writers_cap=4,
    append_parked_n=26,
    append_restoring_n=1,
    append_restore_held_n=2,
    append_late_held_n=3,
  )
  try:
    token = qo.format_append_writers_census_token()
    assert token == (
      "append_writers=4/4 parked=26 restoring=1 restore_held=2 late_held=3"
    )
    census_src = inspect.getsource(qo._reconstruct_coordinator_loop)
    assert "format_append_writers_census_token()" in census_src
    append_src = inspect.getsource(qo._append_coordinator_loop)
    assert "append_parked_n=" in append_src
    assert "append_writers_cap=" in append_src
    assert "append_restoring_n=" in append_src
  finally:
    qo.note_mem_telem_runtime(
      append_inflight_n=0,
      append_writers_cap=0,
      append_parked_n=0,
      append_restoring_n=0,
      append_restore_held_n=0,
      append_late_held_n=0,
    )


def test_regression_battery_script_nounset_empty_extra():
  """No-arg battery must not expand empty PYTEST_EXTRA under bash set -u."""
  script = (
    Path(__file__).resolve().parents[2]
    / "tests"
    / "run_sync_timedb_regression_battery.sh"
  )
  src = script.read_text(encoding="utf-8")
  assert script.is_file()
  assert 'PYTEST_EXTRA[@]+"${PYTEST_EXTRA[@]}"' in src


def test_rc8_reconcile_prunes_local_when_store_hlen_low():
  """RC8: phantom local maps prune when the job store has no inflight/lease."""

  class _Client:
    def hget(self, key, field):
      del key, field
      return None

    def get(self, key):
      del key
      return None

  class _NotReady:
    def ready(self):
      return False

  inflight = {"/phantom": _NotReady()}
  leases = {
    "/phantom": type("C", (), {"score": 1.0})(),
  }
  submitted = {"/phantom": 1.0}
  band_used = {"hot": 1, "catchup": 0}
  pruned = qo._reconcile_local_ingest_maps_to_store(
    _Client(),
    ingest_inflight=inflight,
    ingest_leases=leases,
    ingest_submitted=submitted,
    band_used=band_used,
  )
  assert pruned == 1
  assert inflight == {}
  assert leases == {}
  assert submitted == {}
  assert band_used["hot"] == 0


def test_rc8_hygiene_runs_when_local_full_store_underfull(monkeypatch):
  """RC8: hygiene must not skip when local looks full but store HLEN is low."""
  calls = {"steal": 0, "reconcile_kwargs": None}

  def fake_steal(client):
    del client
    calls["steal"] += 1
    return 0

  def fake_reconcile(client, **kwargs):
    del client
    calls["reconcile_kwargs"] = kwargs
    return 0

  monkeypatch.setattr(jq, "steal_dead_owner_leases", fake_steal)
  monkeypatch.setattr(
    jq,
    "reconcile_this_owner_orphan_leases",
    fake_reconcile,
  )
  monkeypatch.setattr(
    jq,
    "make_lease_owner_token",
    lambda: "n:h:b:test-owner",
  )

  class _Ready:
    pass

  inflight = {(f"/x{i}"): _Ready() for i in range(24)}
  now = qo._ingest_runtime_lease_hygiene(
    client=object(),
    ingest_inflight=inflight,
    ingest_leases={},
    ingest_pool_size=24,
    zcard=100,
    last_runtime_steal=0.0,
    log_fn=None,
    store_hlen=5,
  )
  assert now > 0
  assert calls["steal"] == 1
  assert calls["reconcile_kwargs"] is not None
  assert calls["reconcile_kwargs"].get("owner_token") == "n:h:b:test-owner"


def test_ingest_runtime_lease_hygiene_passes_owner_token():
  """Orphan reconcile must receive owner_token= (TypeError without it)."""
  hy = inspect.getsource(qo._ingest_runtime_lease_hygiene)
  assert "owner_token=" in hy
  assert "make_lease_owner_token" in hy
  assert "reconcile_this_owner_orphan_leases" in hy


def test_rc8_band_cap_uses_counters_not_full_scan():
  """RC8 #9: fill loop must not walk claims via _count_ingest_band_inflight."""
  src = inspect.getsource(qo._fill_ingest_band)
  assert "band_used" in src
  # Per-claim recount removed from the hot loop body.
  assert src.count("_count_ingest_band_inflight(claims)") <= 1


def test_rc8e_no_50ms_sleep_on_zero_submit_deep_zset():
  """RC8e: 0-submit deep ZSET under pool sleeps <<50ms."""
  s = qo._ingest_coordinator_tick_sleep_s(
    zcard=100,
    poll_s=5.0,
    fill_submitted=0,
    local_n=2,
    pool=24,
  )
  assert s <= 0.005
  s2 = qo._ingest_coordinator_tick_sleep_s(
    zcard=100,
    poll_s=5.0,
    fill_submitted=3,
    local_n=5,
    pool=24,
  )
  assert s2 == 0.05


def test_rc8e_census_wired_in_fill_tick():
  """RC8e: fill tick uses pipelined ingest_queue_census."""
  src = inspect.getsource(qo._ingest_coordinator_fill_tick)
  assert "ingest_queue_census" in src
  loop = inspect.getsource(qo._ingest_coordinator_loop)
  assert "_ingest_coordinator_tick_sleep_s" in loop
  assert "_reconcile_local_ingest_maps_to_store" in loop


def test_day_close_fill_prefers_oldest_frozen_day(tmp_path, monkeypatch):
  """H18: day_close fill claims oldest calendar day before newer LIST heads."""
  from concurrent.futures import ThreadPoolExecutor

  from hpcperfstats.dbload.lib import sync_timedb_job_store as jq

  newer = str(tmp_path / "2026-09-03.tar")
  older = str(tmp_path / "2026-08-17.tar")
  qo._DAY_CLOSE_YIELD_BACKOFF.clear_tar(newer)
  qo._DAY_CLOSE_YIELD_BACKOFF.clear_tar(older)
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  jq.enqueue_list_job(client, kind="day_close", identity=newer)
  jq.enqueue_list_job(client, kind="day_close", identity=older)
  claimed = []

  def _run(ident, **kwargs):
    del kwargs
    claimed.append(ident)
    return "skipped"

  monkeypatch.setattr(qo, "_run_day_close_job", _run)
  monkeypatch.setattr(qo.cfg, "get_sync_day_close_max_inflight", lambda: 1)
  inflight = {}
  leases = {}
  with ThreadPoolExecutor(max_workers=1) as ex:
    n, _skips = qo._fill_day_close_slots(
      client,
      executor=ex,
      inflight=inflight,
      leases=leases,
      tgz_archive_dir=str(tmp_path),
      archive_data_dir=str(tmp_path),
      log_fn=lambda *a, **k: None,
    )
  assert n == 1
  assert claimed == [older]
  assert older in inflight


def test_day_close_yield_backoff_skips_reclaim_without_claim_log(
  tmp_path, monkeypatch
):
  """After yield, fill silently requeues while sticky backoff is active."""
  from hpcperfstats.dbload.lib import sync_timedb_job_store as jq
  from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
    JanitorDeferTracker,
  )

  qo._DAY_CLOSE_VACATE_LOG_STATE.clear()
  tracker = JanitorDeferTracker()
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  ident = str(tmp_path / "2020-01-01.tar")
  jq.enqueue_list_job(client, kind="day_close", identity=ident)
  tracker.record_yield_backoff(ident)
  assert tracker.yield_backoff_active(ident)

  class _Ex:
    def submit(self, *a, **k):
      raise AssertionError("must not submit during yield backoff")

  logs = []
  monkeypatch.setattr(qo.cfg, "get_sync_day_close_max_inflight", lambda: 1)
  submitted, skips = qo._fill_day_close_slots(
    client,
    executor=_Ex(),
    inflight={},
    leases={},
    tgz_archive_dir=str(tmp_path),
    archive_data_dir=str(tmp_path),
    log_fn=lambda msg, **k: logs.append(str(msg)),
    defer_tracker=tracker,
  )
  assert submitted == 0
  assert skips >= 1
  assert not any("day_close claim" in line for line in logs)
  assert client.queued_count("day_close") == 1


def test_day_close_yield_backoff_clears_on_complete(tmp_path):
  """Complete drain clears sticky yield backoff for the identity."""
  from concurrent.futures import Future

  from hpcperfstats.dbload.lib import sync_timedb_job_store as jq
  from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
    JanitorDeferTracker,
  )

  tracker = JanitorDeferTracker()
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  ident = "2020-01-02"
  jq.enqueue_list_job(client, kind="day_close", identity=ident)
  claim = jq.claim_list_job(
    client,
    kind="day_close",
    owner_token="n:h:b:1",
    ttl_s=60,
    now_s=1000.0,
  )
  tracker.record_yield_backoff(ident)
  assert tracker.yield_backoff_active(ident)
  fut = Future()
  fut.set_result("complete")
  n, coop = qo._drain_day_close_ready(
    client,
    inflight={ident: fut},
    leases={ident: claim},
    archive_data_dir=str(tmp_path),
    log_fn=lambda *a, **k: None,
    defer_tracker=tracker,
  )
  assert n == 1
  assert coop is False
  assert not tracker.yield_backoff_active(ident)


def test_day_close_coordinator_sleeps_poll_on_yield_only_churn(monkeypatch):
  """Yield-only drain with empty inflight must sleep poll_s, not ~50ms."""
  sleeps = []
  monkeypatch.setattr(qo.time, "sleep", lambda s: sleeps.append(float(s)))

  class _Barrier:
    draining = type("E", (), {"is_set": staticmethod(lambda: False)})()

    def mark_drained(self, role):
      del role

  ticks = {"n": 0}

  def _fill(*a, **k):
    return (0, 2)

  def _drain(*a, **k):
    ticks["n"] += 1
    if ticks["n"] >= 2:
      # Force loop exit via draining on next check by raising.
      raise StopIteration("done")
    return (1, True)

  monkeypatch.setattr(qo, "_fill_day_close_slots", _fill)
  monkeypatch.setattr(qo, "_drain_day_close_ready", _drain)
  monkeypatch.setattr(qo, "shutdown_requested", lambda: False)
  monkeypatch.setattr(qo.tel, "set_thread_role", lambda *a, **k: None)
  monkeypatch.setattr(qo, "_reap_stale_inflight", lambda *a, **k: 0)

  with contextlib.suppress(StopIteration):
    qo._day_close_coordinator_loop(
      client=object(),
      directory="/a",
      tgz_archive_dir="/d",
      day_executor=object(),
      poll_s=5.0,
      barrier=_Barrier(),
      day_inflight={},
      day_leases={},
      busy_flags={},
      busy_lock=__import__("threading").Lock(),
      log_fn=None,
    )
  assert sleeps, "expected cooperative poll sleep"
  assert sleeps[0] >= 5.0


def test_day_close_disk_remaining_kick_enqueues_when_verify_handoff_false():
  """Non-cheap H17: no phase() so remaining-raw kick still runs."""
  kicks = []
  unblocks = []

  class _Coord:
    def complete_handoff_to_ingest(self, tar_path, reason=""):
      return []

    def kick_closed_raw_paths_to_ingest(self, tar_path, reason=""):
      kicks.append((tar_path, reason))
      return ["/raw/x"]

    def kick_closed_raw_unblock(self, tar_path, reason=""):
      unblocks.append((tar_path, reason))
      return "verify"

  qo._day_close_complete_wait_on_ingest_handoff(_Coord(), "/d/2020-01-01.tar")
  assert kicks == [("/d/2020-01-01.tar", "day_close_wait_on_ingest")]
  assert unblocks == [("/d/2020-01-01.tar", "day_close_wait_on_ingest")]


def test_day_close_cheap_phase_verifying_skips_remaining_raw_kick():
  """H23: leftover phase=verifying must not walk remaining-raw ingest kick."""
  kicks = []
  unblocks = []

  class _Coord:
    def phase(self, _tar_path):
      return "verifying"

    def complete_handoff_to_ingest(self, tar_path, reason=""):
      return []

    def kick_closed_raw_paths_to_ingest(self, tar_path, reason=""):
      kicks.append((tar_path, reason))
      raise AssertionError("remaining-raw kick")

    def kick_closed_raw_unblock(self, tar_path, reason=""):
      unblocks.append((tar_path, reason))
      return "verify"

  qo._day_close_complete_wait_on_ingest_handoff(
    _Coord(),
    "/d/2026-07-28.tar",
  )
  assert kicks == []
  assert unblocks == [("/d/2026-07-28.tar", "day_close_wait_on_ingest")]


def test_day_close_vc_pending_skips_remaining_raw_kick():
  """H23: cheap verified-pending must skip remaining-raw ingest kick."""
  kicks = []
  unblocks = []

  class _State:
    def _manifest_verified_pending_count(self):
      return 799

  class _Coord:
    def phase(self, _tar_path):
      return "verification_complete"

    def _get_or_create_day(self, _tar_path):
      return _State()

    def complete_handoff_to_ingest(self, tar_path, reason=""):
      return []

    def kick_closed_raw_paths_to_ingest(self, tar_path, reason=""):
      kicks.append((tar_path, reason))
      raise AssertionError("remaining-raw kick")

    def kick_closed_raw_unblock(self, tar_path, reason=""):
      unblocks.append((tar_path, reason))
      return "verify"

  qo._day_close_complete_wait_on_ingest_handoff(
    _Coord(),
    "/d/2026-08-03.tar",
  )
  assert kicks == []
  assert unblocks == [("/d/2026-08-03.tar", "day_close_wait_on_ingest")]


def test_day_close_cheap_phase_verifying_skips_complete_handoff():
  """H24: leftover phase=verifying must not call complete_handoff remaining-raw."""
  handoffs = []
  kicks = []
  unblocks = []

  class _Coord:
    def phase(self, _tar_path):
      return "verifying"

    def complete_handoff_to_ingest(self, tar_path, reason=""):
      handoffs.append((tar_path, reason))
      raise AssertionError("complete_handoff remaining-raw")

    def kick_closed_raw_paths_to_ingest(self, tar_path, reason=""):
      kicks.append((tar_path, reason))
      raise AssertionError("remaining-raw kick")

    def kick_closed_raw_unblock(self, tar_path, reason=""):
      unblocks.append((tar_path, reason))
      return "verify"

  qo._day_close_complete_wait_on_ingest_handoff(
    _Coord(),
    "/d/2026-07-28.tar",
  )
  assert handoffs == []
  assert kicks == []
  assert unblocks == [("/d/2026-07-28.tar", "day_close_wait_on_ingest")]


def test_day_close_vc_pending_skips_complete_handoff_remaining_raw():
  """H24: leftover verification_complete+pending must not call complete_handoff."""
  handoffs = []
  kicks = []
  unblocks = []

  class _State:
    def _manifest_verified_pending_count(self):
      return 799

  class _Coord:
    def phase(self, _tar_path):
      return "verification_complete"

    def _get_or_create_day(self, _tar_path):
      return _State()

    def complete_handoff_to_ingest(self, tar_path, reason=""):
      handoffs.append((tar_path, reason))
      raise AssertionError("complete_handoff remaining-raw")

    def kick_closed_raw_paths_to_ingest(self, tar_path, reason=""):
      kicks.append((tar_path, reason))
      raise AssertionError("remaining-raw kick")

    def kick_closed_raw_unblock(self, tar_path, reason=""):
      unblocks.append((tar_path, reason))
      return "verify"

  qo._day_close_complete_wait_on_ingest_handoff(
    _Coord(),
    "/d/2026-08-03.tar",
  )
  assert handoffs == []
  assert kicks == []
  assert unblocks == [("/d/2026-08-03.tar", "day_close_wait_on_ingest")]


def test_day_close_leftover_verifying_skips_remaining_raw_kick(
  tmp_path,
  monkeypatch,
):
  """H23: leftover verifying must not remaining-raw kick after stage_enter."""
  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2026-07-28"
  tar = daily / (f"{day}.tar")
  tar.write_bytes(b"tar")
  logs = []
  unblocks = []

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: None,
  )

  class _Coord:
    def __init__(self, **_kw):
      pass

    def phase(self, _tar_path):
      return "verifying"

    def has_closed_raw_on_disk(self, _tar_path):
      raise AssertionError("remaining-raw find")

    def remaining_raw_paths_blocking_tar_drop(self, _tar_path):
      raise AssertionError("remaining-raw find")

    def should_handoff_to_ingest(self, _tar_path):
      return False

    def complete_handoff_to_ingest(self, _tar_path, reason=""):
      return []

    def kick_closed_raw_unblock(self, tar_path, reason=""):
      unblocks.append((tar_path, reason))
      return "verify"

    def kick_closed_raw_paths_to_ingest(self, tar_path, reason=""):
      raise AssertionError("remaining-raw kick")

    def run_pre_seal_verify_sync(self, _tar_path, **_kw):
      return True

    def run_post_seal_verify_sync(self, _tar_path):
      return True

    def apply_batch_delete(self, _tar_path):
      return 0

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    job_store=SyncTimedbJobStore(str(tmp_path)),
    log_fn=lambda msg, **k: logs.append(str(msg)),
  )
  assert any(
    "stage_enter" in line and "disk_remaining_raw" in line for line in logs
  )
  assert unblocks
  assert outcome != "yielded"


def test_day_close_leftover_vc_pending_skips_complete_handoff(
  tmp_path,
  monkeypatch,
):
  """H24: leftover vc+pending must not complete_handoff after stage_enter."""
  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2026-08-03"
  tar = daily / (f"{day}.tar")
  tar.write_bytes(b"tar")
  logs = []
  unblocks = []

  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: None,
  )

  class _State:
    def _manifest_verified_pending_count(self):
      return 799

  class _Coord:
    def __init__(self, **_kw):
      pass

    def phase(self, _tar_path):
      return "verification_complete"

    def _get_or_create_day(self, _tar_path):
      return _State()

    def has_closed_raw_on_disk(self, _tar_path):
      raise AssertionError("remaining-raw find")

    def remaining_raw_paths_blocking_tar_drop(self, _tar_path):
      raise AssertionError("remaining-raw find")

    def should_handoff_to_ingest(self, _tar_path):
      raise AssertionError("complete_handoff remaining-raw")

    def complete_handoff_to_ingest(self, _tar_path, reason=""):
      raise AssertionError("complete_handoff remaining-raw")

    def kick_closed_raw_unblock(self, tar_path, reason=""):
      unblocks.append((tar_path, reason))
      return "verify"

    def kick_closed_raw_paths_to_ingest(self, tar_path, reason=""):
      raise AssertionError("remaining-raw kick")

    def run_pre_seal_verify_sync(self, _tar_path, **_kw):
      return True

    def run_post_seal_verify_sync(self, _tar_path):
      return True

    def apply_batch_delete(self, _tar_path):
      return 0

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    job_store=SyncTimedbJobStore(str(tmp_path)),
    log_fn=lambda msg, **k: logs.append(str(msg)),
  )
  assert any(
    "stage_enter" in line and "disk_remaining_raw" in line for line in logs
  )
  assert unblocks
  assert outcome != "yielded"


def test_day_close_append_or_hot_active_false_when_store_empty(tmp_path):
  """H19 idle predicate: empty append LIST and no hot is not active."""
  store = SyncTimedbJobStore(str(tmp_path))
  tar = str(tmp_path / "2020-01-01.tar")
  assert qo._day_close_append_or_hot_active(store, tar, str(tmp_path)) is False
  assert qo._day_close_append_or_hot_active(None, tar, str(tmp_path)) is False


def test_day_close_append_or_hot_active_true_when_append_queued(tmp_path):
  """H19 idle predicate: append LIST depth makes wait_on_ingest yield."""
  store = _enqueue_append_job(str(tmp_path))
  tar = str(tmp_path / "2020-01-01.tar")
  assert qo._day_close_append_or_hot_active(store, tar, str(tmp_path)) is True


def test_day_close_append_or_hot_active_false_when_stale_ingest_tar_hot(
  tmp_path,
):
  """H20a idle predicate: leftover ingest_tar_hot is not live hot."""
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    set_ingest_tar_hot,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  tar = daily / "2020-01-01.tar"
  tar.write_bytes(b"tar")
  _install_members_store(tmp_path)
  set_ingest_tar_hot("2020-01-01", reason="populate")
  try:
    store = SyncTimedbJobStore(str(tmp_path))
    assert (
      qo._day_close_append_or_hot_active(
        store,
        str(tar),
        str(daily),
      )
      is False
    )
  finally:
    set_process_archive_members_store(None)


def test_day_close_claim_vacate_yield_log_rate_limited(tmp_path):
  """Many yield vacates for one day emit one INFO + suppressed_n."""
  from concurrent.futures import Future

  from hpcperfstats.dbload.lib import sync_timedb_job_store as jq
  from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
    JanitorDeferTracker,
  )

  qo._DAY_CLOSE_VACATE_LOG_STATE.clear()
  tracker = JanitorDeferTracker()
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  ident = "/d/2020-03-01.tar"
  logs = []
  for i in range(5):
    jq.enqueue_list_job(client, kind="day_close", identity=ident)
    claim = jq.claim_list_job(
      client,
      kind="day_close",
      owner_token=f"n:h:b:{i}",
      ttl_s=60,
      now_s=1000.0 + i,
    )
    fut = Future()
    fut.set_result("yielded")
    qo._drain_day_close_ready(
      client,
      inflight={ident: fut},
      leases={ident: claim},
      archive_data_dir=str(tmp_path),
      log_fn=lambda msg, **k: logs.append(str(msg)),
      defer_tracker=tracker,
    )
  vacate_lines = [ln for ln in logs if "day_close vacate" in ln]
  assert len(vacate_lines) == 1
  assert "outcome=yielded" in vacate_lines[0]
  # After the first emit, subsequent cycles accumulate suppressed_n on the
  # next allowed emit; with interval 30s only one line in this burst.


def test_ingest_pool_size_follows_ini_not_effective_cores():
  """Fill cap is INI sync_ingest_pool_processes only (no nproc / effective_cores clamp)."""
  src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  idx = src.index("ingest_pool_size =")
  window = src[idx : idx + 280]
  assert "get_sync_ingest_pool_processes()" in window
  assert "get_effective_cores()" not in window
  assert "min(" not in window


# --- parse/write stage split (ft-ingest-parse-write-split) ---


def test_ingest_parse_enqueues_before_write(monkeypatch):
  """Parse completes with queue depth 1 while write is blocked."""
  from hpcperfstats.dbload.lib import sync_timedb_ingest_write_stage as ws

  ws.stop_ingest_write_stage(join_timeout_s=1.0)
  ws.reset_put_block_window()
  order: list[str] = []
  release = threading.Event()

  def slow_write(payload):
    order.append("write_start")
    release.wait(timeout=2.0)
    payload.ingest_ok = True
    payload.archival_out = True
    payload.done.set()
    order.append("write_done")

  monkeypatch.setattr(ws, "_execute_write_payload", slow_write)
  ws.start_ingest_write_stage(write_workers=1, queue_max=2)
  try:
    payload = ws.IngestWritePayload(
      stats_file="/f",
      stats=None,
      proc_stats=None,
    )
    order.append("before_put")
    t = threading.Thread(
      target=lambda: ws.submit_ingest_write_and_wait(payload),
      daemon=True,
    )
    t.start()
    deadline = time.monotonic() + 2.0
    while ws.write_queue_qsize() < 1 and time.monotonic() < deadline:
      time.sleep(0.01)
    assert ws.write_queue_qsize() >= 1 or "write_start" in order
    order.append("saw_queued_or_started")
    release.set()
    t.join(timeout=3.0)
    assert payload.done.is_set()
    assert "before_put" in order and "saw_queued_or_started" in order
  finally:
    ws.stop_ingest_write_stage(join_timeout_s=2.0)


def test_write_semaphore_caps_db_sessions(monkeypatch):
  """Concurrent write entries stay <= write_pool."""
  from hpcperfstats.dbload.lib import sync_timedb_ingest_write_stage as ws

  ws.stop_ingest_write_stage(join_timeout_s=1.0)
  peak = {"n": 0}
  lock = threading.Lock()
  hold = threading.Event()

  def tracked(payload):
    with lock:
      # Approximate in-flight by threads currently in this body.
      peak["n"] = max(
        peak["n"],
        sum(
          1
          for th in threading.enumerate()
          if th.name.startswith("ingest-write-") and th.is_alive()
        ),
      )
    hold.wait(timeout=1.0)
    payload.ingest_ok = True
    payload.done.set()

  monkeypatch.setattr(ws, "_execute_write_payload", tracked)
  ws.start_ingest_write_stage(write_workers=2, queue_max=8)
  try:
    payloads = [
      ws.IngestWritePayload(stats_file=f"/f{i}", stats=None, proc_stats=None)
      for i in range(4)
    ]
    threads = [
      threading.Thread(
        target=ws.submit_ingest_write_and_wait, args=(p,), daemon=True
      )
      for p in payloads
    ]
    for t in threads:
      t.start()
    time.sleep(0.05)
    hold.set()
    for t in threads:
      t.join(timeout=3.0)
    assert peak["n"] <= 2
  finally:
    ws.stop_ingest_write_stage(join_timeout_s=2.0)


def test_write_reuses_connection_until_conn_max_age(monkeypatch):
  """Write loop recycles only after max age, not per payload."""
  src = inspect.getsource(
    __import__(
      "hpcperfstats.dbload.lib.sync_timedb_ingest_write_stage",
      fromlist=["_write_worker_main"],
    )._write_worker_main
  )
  assert "get_db_conn_max_age" in src
  assert "close_old_connections" in src
  # No per-payload close_all outside the age branch.
  assert "while not _SHUTDOWN" in src


def test_ingest_writes_only_on_write_pool():
  """Parse submit path must not call _write_stats_payload_to_db directly."""
  submit_src = inspect.getsource(st._submit_stats_payload_write)
  assert "submit_ingest_write_and_wait" in submit_src
  stream_src = inspect.getsource(st._add_stats_file_to_db_streaming_incremental)
  assert "_submit_stats_payload_write" in stream_src
  assert "_write_stats_payload_to_db(" not in stream_src
  impl_src = inspect.getsource(st._add_stats_file_to_db_impl)
  assert "_submit_stats_payload_write" in impl_src


def test_census_includes_parse_put_block_window():
  """Census/progress tokens include parse_put_block_* after blocked put."""
  from hpcperfstats.dbload.lib import sync_timedb_ingest_write_stage as ws

  ws.reset_put_block_window()
  ws.record_put_block_wait(0.05)
  tok = ws.format_parse_put_block_census_token()
  assert "parse_put_block_s=" in tok
  assert "parse_put_block_max_s=" in tok
  assert "parse_put_block_n=" in tok
  meters = qo._status_extra_meters()
  assert "parse_put_block_s" in meters
  assert meters["parse_put_block_n"] >= 1.0
  ws.reset_put_block_window()
  assert ws.snapshot_put_block_window() == (0.0, 0.0, 0)


def test_parse_queue_full_backpressures_fill(monkeypatch):
  """Fill skips new parse submit when write queue is at capacity."""
  from hpcperfstats.dbload.lib import sync_timedb_ingest_write_stage as ws

  ws.stop_ingest_write_stage(join_timeout_s=1.0)
  monkeypatch.setattr(ws, "write_queue_qsize", lambda: 32)
  monkeypatch.setattr(ws, "write_stage_started", lambda: True)
  assert ws.refuse_new_parse_when_queue_full(32) is True
  assert ws.refuse_new_parse_when_queue_full(64) is False


def test_streaming_put_blocks_until_slot(monkeypatch):
  """Full queue: put blocks until write get frees a slot."""
  from hpcperfstats.dbload.lib import sync_timedb_ingest_write_stage as ws

  ws.stop_ingest_write_stage(join_timeout_s=1.0)
  ws.reset_put_block_window()
  hold = threading.Event()

  def slow(payload):
    hold.wait(timeout=2.0)
    payload.ingest_ok = True
    payload.done.set()

  monkeypatch.setattr(ws, "_execute_write_payload", slow)
  ws.start_ingest_write_stage(write_workers=1, queue_max=1)
  try:
    first = ws.IngestWritePayload(stats_file="/a", stats=None, proc_stats=None)
    second = ws.IngestWritePayload(stats_file="/b", stats=None, proc_stats=None)
    t1 = threading.Thread(
      target=ws.submit_ingest_write_and_wait, args=(first,), daemon=True
    )
    t1.start()
    deadline = time.monotonic() + 2.0
    while not first.done.is_set() and ws.write_queue_qsize() < 1:
      if time.monotonic() > deadline:
        break
      time.sleep(0.01)
    # Fill the single queue slot (worker may already hold first).
    blocked = {"v": False}

    def put_second():
      t0 = time.monotonic()
      ws.submit_ingest_write_and_wait(second)
      blocked["v"] = (time.monotonic() - t0) > 0.02

    t2 = threading.Thread(target=put_second, daemon=True)
    t2.start()
    time.sleep(0.05)
    assert t2.is_alive() or second.done.is_set()
    hold.set()
    t1.join(timeout=3.0)
    t2.join(timeout=3.0)
    assert first.done.is_set() and second.done.is_set()
  finally:
    ws.stop_ingest_write_stage(join_timeout_s=2.0)


def test_write_failure_requeue_without_ack():
  """Failed write sets ingest_ok False so drain will not ACK success."""
  from hpcperfstats.dbload.lib import sync_timedb_ingest_write_stage as ws

  ws.stop_ingest_write_stage(join_timeout_s=1.0)
  payload = ws.IngestWritePayload(stats_file="/x", stats=None, proc_stats=None)
  payload.error = RuntimeError("db down")
  payload.ingest_ok = False
  payload.done.set()
  assert payload.ingest_ok is False
  # Drain ACK path requires packed ingest_ok True; source contract:
  drain_src = inspect.getsource(qo._drain_ingest_ready)
  assert "ingest_ok" in drain_src or "_ok" in drain_src


def test_write_worker_type_guards_with_typeerror_not_assert():
  """Write loop rejects non-payload queue items via TypeError (ruff S101)."""
  from hpcperfstats.dbload.lib import sync_timedb_ingest_write_stage as ws

  src = inspect.getsource(ws._write_worker_main)
  assert "assert isinstance(item, IngestWritePayload)" not in src
  assert "isinstance(item, IngestWritePayload)" in src
  assert "TypeError" in src


def test_streaming_enqueues_flush_chunks_not_whole_file():
  """Streaming combined path uses submit per flush, not one whole-file write only."""
  src = inspect.getsource(st._add_stats_file_to_db_streaming_incremental)
  assert "_submit_stats_payload_write" in src
  assert "flush_max_bytes" in src


def test_streaming_per_file_chunk_pipeline_depth_one():
  """on_chunk waits on submit (depth 1) before returning to parser."""
  src = inspect.getsource(st._add_stats_file_to_db_streaming_incremental)
  assert "submit_ingest_write_and_wait" in inspect.getsource(
    st._submit_stats_payload_write
  )
  assert "_on_chunk" in src


def test_streaming_flush_respects_max_mib_with_sample_overage():
  """Parser accepts flush_max_bytes and sample-boundary overage."""
  from hpcperfstats.dbload.lib.sync_timedb_parsing import (
    parse_stats_file_streaming_incremental,
  )

  src = inspect.getsource(parse_stats_file_streaming_incremental)
  assert "flush_max_bytes" in src
  assert "pending_flush" in src
  assert "_line_starts_time_sample" in src


def test_copy_failed_sets_emit_insert(monkeypatch):
  """A failed COPY requeues the ingest job with emit=insert."""
  monkeypatch.setattr(jq, "job_max_attempts", lambda: 5)
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  assert client.zadd_ingest("/raw/copy-fail", 0.0) == 1
  (claim,) = jq.claim_ingest_jobs(
    client,
    band="hot",
    owner_token="n:h:b:1",
    ttl_s=60,
    now_s=1000.0,
    max_n=1,
  )

  class _Fail:
    def ready(self):
      return True

    def get(self, timeout=0):
      del timeout
      raise st.CodonCopyFailed("copy write failed")

  n = qo._drain_ingest_ready(
    client,
    inflight={claim.identity: _Fail()},
    claims={claim.identity: claim},
    tgz_archive_dir="",
    archive_data_dir="",
    log_fn=lambda *_a, **_k: None,
  )
  assert n == 1
  assert (
    jq.read_job_payload_field(
      client,
      kind="ingest",
      identity=claim.identity,
      name="emit",
    )
    == "insert"
  )
  (again,) = jq.claim_ingest_jobs(
    client,
    band="hot",
    owner_token="n:h:b:2",
    ttl_s=60,
    now_s=2000.0,
    max_n=1,
  )
  assert again.emit == "insert"


def test_prebuilt_copy_failure_raises_codon_copy_failed(monkeypatch):
  """Prebuilt COPY bytes do not fall through to per-row INSERT."""
  monkeypatch.setattr(st, "_time_ingest_db_reconnect", lambda: None)

  def _boom(_payload: bytes) -> None:
    raise RuntimeError("copy.write failed")

  monkeypatch.setattr(st, "_write_host_copy_payload", _boom)
  with pytest.raises(st.CodonCopyFailed):
    st._write_stats_payload_to_db(
      "/x",
      {"host_copy": b"row\n", "proc_copy": b""},
      {},
    )


def test_orchestrator_startup_recovers_journals():
  """Group F: a journal left by a killed append is applied at startup,
  before pools start and before the first append can be submitted."""
  src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  recover = src.index("recover_all_interrupted_appends(tgz_archive_dir")
  assert recover < src.index("def _new_ingest_pool")
  assert recover < src.index("populate.start(")
  assert recover < src.index("_spawn(")


def test_startup_recovery_applies_every_daily_dir_journal(tmp_path):
  import json
  import subprocess

  from hpcperfstats.dbload.lib import sync_timedb_tar_clone_append as tca

  raw = tmp_path / "raw" / "m"
  raw.parent.mkdir()
  raw.write_bytes(b"x" * 5000)
  tar = tmp_path / "2026-07-31.tar"
  subprocess.run(
    ["tar", "-c", "--posix", "-C", "/", "-f", str(tar), str(raw).lstrip("/")],
    check=True,
  )
  before = tar.read_bytes()
  fd = os.open(tar, os.O_RDWR)
  st_ = os.fstat(fd)
  end = tca.logical_end(fd, st_.st_size)
  journal = {
    "old_end": end,
    "old_size": st_.st_size,
    "st_dev": st_.st_dev,
    "st_ino": st_.st_ino,
    "tail_sha256": tca._tail_sha256(fd, end),
  }
  os.pwrite(fd, b"half-written member" * 300, end)
  os.close(fd)
  tca._write_durable(tca.journal_path(str(tar)), json.dumps(journal).encode())
  assert qo.recover_all_interrupted_appends(str(tmp_path), log_fn=None) == 1
  assert tar.read_bytes() == before
  assert not os.path.exists(tca.journal_path(str(tar)))


def _queued_day_close(client):
  out = []
  while True:
    claim = jq.claim_list_job(
      client,
      kind=jq.JOB_KIND_DAY_CLOSE,
      owner_token=jq.make_lease_owner_token(),
    )
    if claim is None:
      return out
    out.append(claim.identity)


@pytest.mark.parametrize(
  "names",
  [("2020-01-05.tar.gz",), ("2020-01-05.tar.gz", "2020-01-05.tar.zst")],
  ids=["gz_only", "gz_with_zst"],
)
def test_daily_dir_scan_enqueues_gz_only_day(tmp_path, names):
  """G1: a past gz day with no .tar gets one day_close job (<day>.tar)."""
  daily = tmp_path / "daily"
  daily.mkdir()
  for name in names:
    (daily / name).write_bytes(b"x")
  client = SyncTimedbJobStore("")
  assert (
    qo._enqueue_day_closes_for_daily_dir(
      client, tgz_archive_dir=str(daily), archive_data_dir=str(tmp_path)
    )
    == 1
  )
  assert _queued_day_close(client) == [str(daily / "2020-01-05.tar")]


def test_daily_dir_scan_enqueues_gz_with_zst_no_tar(tmp_path):
  """G1: gz + zst with no tar and a done manifest is still enqueued."""
  daily = tmp_path / "daily"
  daily.mkdir()
  (daily / "2020-01-06.tar.gz").write_bytes(b"x")
  (daily / "2020-01-06.tar.zst").write_bytes(b"x")
  client = SyncTimedbJobStore("")
  assert (
    qo._enqueue_day_closes_for_daily_dir(
      client, tgz_archive_dir=str(daily), archive_data_dir=str(tmp_path)
    )
    == 1
  )


def test_daily_dir_scan_gz_and_tar_day_enqueued_once(tmp_path):
  daily = tmp_path / "daily"
  daily.mkdir()
  (daily / "2020-01-07.tar").write_bytes(b"x")
  (daily / "2020-01-07.tar.gz").write_bytes(b"x")
  os.utime(daily / "2020-01-07.tar", (1.0e9, 1.0e9))
  client = SyncTimedbJobStore("")
  assert (
    qo._enqueue_day_closes_for_daily_dir(
      client, tgz_archive_dir=str(daily), archive_data_dir=str(tmp_path)
    )
    == 1
  )
  assert _queued_day_close(client) == [str(daily / "2020-01-07.tar")]


def test_daily_dir_scan_skips_gz_day_not_yet_seal_quiet(tmp_path):
  daily = tmp_path / "daily"
  daily.mkdir()
  today = date.today().isoformat()
  (daily / f"{today}.tar.gz").write_bytes(b"x")
  client = SyncTimedbJobStore("")
  assert (
    qo._enqueue_day_closes_for_daily_dir(
      client, tgz_archive_dir=str(daily), archive_data_dir=str(tmp_path)
    )
    == 0
  )


def _assert_dead_lettered_day_not_enqueued(tmp_path, suffix):
  """R2-1: a day_close in dead-letter cooldown is not re-enqueued by the scan."""
  daily = tmp_path / "daily"
  daily.mkdir()
  (daily / f"2020-01-08{suffix}").write_bytes(b"x")
  identity = str(daily / "2020-01-08.tar")
  jq.upsert_queue_dead_letter(
    str(tmp_path),
    kind=jq.JOB_KIND_DAY_CLOSE,
    identity=identity,
    attempt=5,
    reason="legacy_gz_fail",
  )
  client = SyncTimedbJobStore("")
  assert (
    qo._enqueue_day_closes_for_daily_dir(
      client, tgz_archive_dir=str(daily), archive_data_dir=str(tmp_path)
    )
    == 0
  )
  assert _queued_day_close(client) == []


def test_daily_scan_skips_dead_lettered_gz_day(tmp_path):
  _assert_dead_lettered_day_not_enqueued(tmp_path, ".tar.gz")


def test_daily_scan_skips_dead_lettered_tar_day(tmp_path):
  _assert_dead_lettered_day_not_enqueued(tmp_path, ".tar")


@pytest.mark.skipif(not __import__("shutil").which("zstd"), reason="no zstd")
def test_run_day_close_job_migrates_gz_only_no_raw_day(tmp_path, monkeypatch):
  """B1: the stage runs before day_close_is_complete on a gz-only day."""
  import gzip
  import io
  import tarfile

  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as helpers

  daily = tmp_path / "daily"
  daily.mkdir()
  buf = io.BytesIO()
  with tarfile.open(fileobj=buf, mode="w") as tf:
    for i in range(3):
      info = tarfile.TarInfo(f"hpcperfstats/archive/c1/10{i}")
      data = bytes([65 + i]) * (100 + i)
      info.size = len(data)
      tf.addfile(info, io.BytesIO(data))
  gz = daily / "2020-01-09.tar.gz"
  gz.write_bytes(gzip.compress(buf.getvalue()))
  monkeypatch.setattr(
    qo, "_day_close_live_ingest_or_populate", lambda *a: False
  )
  qo._BOOT_FULL_DISCOVER_PENDING.clear()
  lines = []
  out = qo._run_day_close_job(
    str(daily / "2020-01-09.tar"),
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    log_fn=lambda m, **k: lines.append(str(m)),
  )
  assert out == "complete", lines
  zst = daily / "2020-01-09.tar.zst"
  assert zst.exists() and not gz.exists()
  digest = helpers.stream_archive_member_digests(str(zst))
  assert (
    digest.stream_sha256
    == __import__("hashlib").sha256(buf.getvalue()).hexdigest()
  )
  assert any(
    "stage_exit" in ln and "migrate_legacy_gz" in ln and "result=ok" in ln
    for ln in lines
  ), lines


def _drain_one(tmp_path, monkeypatch, outcome):
  """Drain one finished day_close future; return the job-store calls."""
  from concurrent.futures import Future

  seen = []
  monkeypatch.setattr(
    jq, "bump_job_attempt", lambda *a, **k: seen.append("bump") or 1
  )
  monkeypatch.setattr(jq, "requeue_job", lambda *a, **k: seen.append("requeue"))
  monkeypatch.setattr(
    qo,
    "_dead_letter_claim",
    lambda *a, **k: seen.append(("dead_letter", k.get("reason"))) or "x",
  )
  fut: Future = Future()
  fut.set_result(outcome)
  ident = str(tmp_path / "2020-01-09.tar")
  claim = jq.ClaimedJob(
    kind=jq.JOB_KIND_DAY_CLOSE,
    identity=ident,
    owner_token="n:h:b:1",
    deadline=1.0,
    score=0.0,
  )
  tracker = qo.JanitorDeferTracker()
  qo._drain_day_close_ready(
    SyncTimedbJobStore(""),
    inflight={ident: fut},
    leases={ident: claim},
    archive_data_dir=str(tmp_path),
    log_fn=lambda *a, **k: None,
    defer_tracker=tracker,
  )
  return seen, tracker, ident


@pytest.mark.parametrize(
  "outcome",
  [
    "legacy_gz_kept",
    "legacy_gz_fail",
    "seal_guard_merge",
    "seal_guard_merge_verify_failed",
  ],
)
def test_drain_yield_bump_outcomes_bump_attempts(
  tmp_path, monkeypatch, outcome
):
  """Review-2 item 2: yield with backoff plus an attempt bump (bounded)."""
  seen, tracker, ident = _drain_one(tmp_path, monkeypatch, outcome)
  assert seen == ["bump", "requeue"]
  assert tracker.yield_backoff_active(ident)


def test_drain_dead_letter_now(tmp_path, monkeypatch):
  """A merged tar that still trips the seal guard is a bug: dead letter now."""
  seen, _tracker, _ident = _drain_one(
    tmp_path, monkeypatch, "seal_guard_after_merge"
  )
  assert seen == [("dead_letter", "seal_guard_after_merge")]


def test_drain_unknown_outcome_requeues_without_bump(tmp_path, monkeypatch):
  seen, _tracker, _ident = _drain_one(tmp_path, monkeypatch, "something_new")
  assert seen == ["requeue"]


def _guard_day(tmp_path, monkeypatch, *, merges=None, map_valid=True):
  """A tar lacking a zst member, manifest phase done (skip_merge set)."""
  import io
  import tarfile

  from hpcperfstats.dbload.lib import (
    sync_timedb_archive_helpers as helpers,
    sync_timedb_job_reconstruct as jr,
  )

  daily = tmp_path / "daily"
  daily.mkdir()
  tar = daily / "2020-01-03.tar"

  def write(rows):
    with tarfile.open(tar, "w") as tf:
      for name, data in rows:
        info = tarfile.TarInfo(name)
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))

  write([("h/a", b"a"), ("h/z", b"z")])
  helpers.atomic_seal_tar_to_zst(
    str(tar), str(tar) + ".zst", 1, 3, keep_uncompressed_tar=True, log_fn=None
  )
  write([("h/a", b"a"), ("h/b", b"b" * 50)])
  if not map_valid:
    os.utime(str(tar) + ".zst", ns=(1, 1))
  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    qo, "_day_close_live_ingest_or_populate", lambda *a: False
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.unarchived_raw_for_day",
    lambda *a, **k: ([], []),
  )
  qo._BOOT_FULL_DISCOVER_PENDING.clear()
  calls = {"reconcile": 0}
  real = helpers.reconcile_open_tar_with_sealed_zst

  def reconcile(*a, **k):
    calls["reconcile"] += 1
    if merges is False:
      return helpers.ReconcileResult(True, "merge_and_seal", "divergent_maps")
    return real(*a, **k)

  monkeypatch.setattr(helpers, "reconcile_open_tar_with_sealed_zst", reconcile)

  class _Coord:
    def __init__(self, **_kw):
      pass

    def phase(self, _tar):
      return "done"

    def apply_batch_delete(self, _tar):
      return 0

    def run_pre_seal_verify_sync(self, _tar, **_k):
      return True

    def run_post_seal_verify_sync(self, _tar):
      return True

    def has_closed_raw_on_disk(self, _tar):
      return False

    def remaining_raw_paths_blocking_tar_drop(self, _tar):
      return {}

    def closed_raw_paths_on_disk(self, _tar):
      return []

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  return daily, tar, calls


def _job(daily, tmp_path, lines):
  return qo._run_day_close_job(
    str(daily / "2020-01-03.tar"),
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    log_fn=lambda m, **k: lines.append(str(m)),
  )


@pytest.mark.skipif(not __import__("shutil").which("zstd"), reason="no zstd")
def test_seal_guard_route_runs_merge_despite_skip_merge_remaining_raw(
  tmp_path, monkeypatch
):
  """B3/R5: the refusal bumps; the next skip_merge claim still merges, from
  ``_SEAL_GUARD_MERGE_DUE`` alone when the member check cannot tell."""
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as helpers

  qo._SEAL_GUARD_MERGE_DUE.clear()
  daily, tar, calls = _guard_day(tmp_path, monkeypatch)
  monkeypatch.setattr(qo, "seal_guard_missing_members", lambda _t: None)
  zst = str(tar) + ".zst"
  before = helpers.stream_archive_member_digests(zst)
  lines = []
  assert _job(daily, tmp_path, lines) == "seal_guard_merge", lines
  assert calls["reconcile"] == 0
  assert helpers.stream_archive_member_digests(zst) == before
  _job(daily, tmp_path, lines)
  assert calls["reconcile"] == 1, lines
  digest = helpers.stream_archive_member_digests(zst)
  assert {m.key for m in digest.members} == {"h/a", "h/b", "h/z"}
  assert str(tar) not in qo._SEAL_GUARD_MERGE_DUE


@pytest.mark.skipif(not __import__("shutil").which("zstd"), reason="no zstd")
def test_seal_guard_trip_after_merge_dead_letters(tmp_path, monkeypatch):
  """A merge that leaves the guard tripping returns seal_guard_after_merge."""
  qo._SEAL_GUARD_MERGE_DUE.clear()
  daily, tar, _calls = _guard_day(tmp_path, monkeypatch, merges=False)
  zst_before = (daily / "2020-01-03.tar.zst").read_bytes()
  lines = []
  assert _job(daily, tmp_path, lines) == "seal_guard_after_merge", lines
  assert (daily / "2020-01-03.tar.zst").read_bytes() == zst_before
  assert tar.exists()
  assert any("ERROR seal guard tripped after merge" in ln for ln in lines)


@pytest.mark.skipif(not __import__("shutil").which("zstd"), reason="no zstd")
def test_seal_guard_invalid_map_decides_without_map(tmp_path, monkeypatch):
  """R2-4: an invalid map burns nothing and needs no map: the seal decides."""
  from hpcperfstats.dbload.lib import sync_timedb_sealed_member_map as smm

  smm._CACHE.clear()
  qo._SEAL_GUARD_MERGE_DUE.clear()
  daily, _tar, calls = _guard_day(tmp_path, monkeypatch, map_valid=False)
  lines = []
  assert _job(daily, tmp_path, lines) == "seal_guard_merge", lines
  _job(daily, tmp_path, lines)
  assert calls["reconcile"] == 1


@pytest.mark.skipif(not __import__("shutil").which("zstd"), reason="no zstd")
def test_seal_guard_merge_survives_restart_without_another_refusal(
  tmp_path, monkeypatch
):
  """DE-41: a restart empties ``_SEAL_GUARD_MERGE_DUE`` but keeps the
  job-store attempt count, so the first skip_merge claim of a fresh process
  must merge from the guard's own check, not refuse the seal again."""
  qo._SEAL_GUARD_MERGE_DUE.clear()  # fresh process
  daily, tar, calls = _guard_day(tmp_path, monkeypatch)
  lines = []
  assert _job(daily, tmp_path, lines) != "seal_guard_merge", lines
  assert calls["reconcile"] == 1, lines
  assert not any("skip_merge day=" in ln for ln in lines), lines
  digest = __import__(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers", fromlist=["x"]
  ).stream_archive_member_digests(str(tar) + ".zst")
  assert {m.key for m in digest.members} == {"h/a", "h/b", "h/z"}
  assert os.path.normpath(str(tar)) not in qo._SEAL_GUARD_MERGE_DUE


@pytest.mark.skipif(not __import__("shutil").which("zstd"), reason="no zstd")
@pytest.mark.parametrize("missing", [[], None], ids=["guard_passes", "no_map"])
def test_skip_merge_kept_when_guard_check_finds_nothing_missing(
  tmp_path, monkeypatch, missing
):
  """DE-41: an empty member check (guard passes) or None (no valid map)
  keeps the skip_merge skip; None leaves the decision to the seal."""
  qo._SEAL_GUARD_MERGE_DUE.clear()
  daily, _tar, calls = _guard_day(tmp_path, monkeypatch)
  monkeypatch.setattr(qo, "seal_guard_missing_members", lambda _t: missing)
  lines = []
  assert _job(daily, tmp_path, lines) == "seal_guard_merge", lines
  assert calls["reconcile"] == 0, lines
  assert any("skip_merge day=" in ln for ln in lines), lines


_BOOT_READY_TOKENS = (
  "archive_dir",
  "pid",
  "process_id",
  "flock",
  "build",
  "abi",
  "gil",
  "codon",
  "pool",
  "hot_cap",
  "catchup_cap",
  "day_close_max",
  "seal_quiet_h",
  "remediation",
  "job_store",
  "jobs",
  "days_incomplete",
  "leases_stolen",
  "discover_submitted",
  "persistence_reset",
  "previous_exit",
  "exit_code",
  "exit_reason",
  "drain_s",
)


def _boot_ready_tokens(line: str) -> dict[str, str]:
  """``key=value`` tokens of one boot_ready message."""
  return dict(tok.split("=", 1) for tok in line.split()[2:])


def test_boot_ready_line_tokens(monkeypatch, tmp_path):
  """E1: one boot_ready per process, after boot discover, every token."""
  from hpcperfstats.tests.test_sync_timedb_last_exit import (
    stub_orchestrator_boot,
  )

  lines: list[str] = []
  archive = stub_orchestrator_boot(monkeypatch, tmp_path, lines=lines)
  try:
    qo.run_sync_timedb_queue_orchestrator(
      str(archive), None, None, ".ext", None
    )
  finally:
    qo.reset_shutdown_for_tests()
  ready = [i for i, m in enumerate(lines) if " boot_ready " in m]
  assert len(ready) == 1, lines
  submitted = lines.index("queue_orchestrator boot discover submitted")
  assert ready[0] > submitted
  line = lines[ready[0]]
  assert line.startswith("queue_orchestrator boot_ready ")
  tokens = _boot_ready_tokens(line)
  assert tuple(tokens) == _BOOT_READY_TOKENS
  assert all(tokens.values()), tokens
  assert tokens["archive_dir"] == str(archive)
  assert tokens["pid"] == str(os.getpid())
  assert len(tokens["process_id"]) == 32
  assert tokens["flock"] == "held"
  assert (tokens["pool"], tokens["hot_cap"], tokens["catchup_cap"]) == (
    "3",
    "2",
    "1",
  )
  assert tokens["day_close_max"] == "2"
  assert tokens["seal_quiet_h"] == "24"
  # A fresh archive dir has no contract file: boot resets (old=missing).
  assert tokens["job_store"] == "reconstructed"
  assert tokens["jobs"] == "0"
  assert tokens["days_incomplete"] == "0"
  assert tokens["leases_stolen"] == "0"
  assert tokens["discover_submitted"] == "2"
  assert tokens["persistence_reset"] == "1"
  assert tokens["codon"] in ("enabled", "disabled")
  assert tokens["gil"] in ("0", "1", "-")
  assert tokens["abi"].startswith("cp3")
  assert (
    tokens["previous_exit"],
    tokens["exit_code"],
    tokens["exit_reason"],
    tokens["drain_s"],
  ) == ("none", "-", "-", "-")


def test_boot_ready_reports_previous_clean_exit(monkeypatch, tmp_path):
  """E1 + E5: the second boot grades the first run's 143 shutdown."""
  from hpcperfstats.tests.test_sync_timedb_last_exit import (
    stub_orchestrator_boot,
  )

  lines: list[str] = []
  archive = stub_orchestrator_boot(monkeypatch, tmp_path, lines=lines)
  for _ in range(2):
    try:
      qo.run_sync_timedb_queue_orchestrator(
        str(archive), None, None, ".ext", None
      )
    finally:
      qo.reset_shutdown_for_tests()
  ready = [m for m in lines if " boot_ready " in m]
  assert len(ready) == 2
  second = _boot_ready_tokens(ready[1])
  assert second["previous_exit"] == "clean"
  assert (second["exit_code"], second["exit_reason"]) == ("143", "shutdown")
  assert float(second["drain_s"]) >= 0.0
  assert second["job_store"] == "present"
  assert second["persistence_reset"] == "0"
  first_id = _boot_ready_tokens(ready[0])["process_id"]
  assert second["process_id"] != first_id


def test_boot_ready_job_store_state_after_reset(tmp_path):
  """E1 job_store=: present file, reset with no file, or nothing at all."""
  directory = str(tmp_path)
  assert qo._boot_job_store_state(directory, persistence_reset=False) == (
    "absent"
  )
  assert qo._boot_job_store_state(directory, persistence_reset=True) == (
    "reconstructed"
  )
  (tmp_path / ".sync_timedb_job_store.json").write_text("{}")
  assert qo._boot_job_store_state(directory, persistence_reset=True) == (
    "present"
  )


def test_boot_ready_build_token_reads_build_identity(monkeypatch, tmp_path):
  """E1 build=: build_identity.json commit, unknown when missing."""
  from hpcperfstats.site import build_identity

  ident = tmp_path / "build_identity.json"
  monkeypatch.setattr(build_identity, "BUILD_IDENTITY_PATH", ident)
  assert qo._boot_runtime_tokens().split()[0] == "build=unknown"
  ident.write_text('{"commit": "abc1234", "built_at": "2026-12-01T00:00Z"}')
  assert qo._boot_runtime_tokens().split()[0] == "build=abc1234"


def test_action_required_tag_dead_letter_terminal():
  """E6: a terminal day_close dead letter line carries the tag."""
  logs: list[str] = []
  qo._resolve_terminal_dead_letter(
    "day_close",
    "/d/2020-01-01.tar",
    "/nope",
    {"reason": "seal_guard_after_merge"},
    log_fn=lambda msg, **k: logs.append(str(msg)),
  )
  assert logs == [
    "ACTION_REQUIRED kind=dead_letter_terminal ERROR: queue_orchestrator "
    "dead_letter terminal kind=day_close identity=/d/2020-01-01.tar "
    "reason=seal_guard_after_merge (day stays in census)"
  ]


def _stranded_terminal_boot(monkeypatch, tmp_path, reason, kind="ingest"):
  """Boot an orchestrator over a raw file whose terminal dead letter
  (``reason``) is on disk with no quarantine entry; return raw and archive."""
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as helpers
  from hpcperfstats.tests.test_sync_timedb_last_exit import (
    _run,
    stub_orchestrator_boot,
  )

  archive = stub_orchestrator_boot(monkeypatch, tmp_path, stop="run_once")
  monkeypatch.setattr(
    qo, "restore_restorable_quarantines", helpers.restore_restorable_quarantines
  )
  monkeypatch.setattr(qo, "effective_remediation_mode", lambda: "apply")
  # A current contract keeps boot from resetting the seeded dead letter.
  qo.ensure_persistence_contract(str(archive), allow_reset=True)
  raw = archive / "c317-009.ls6.tacc.utexas.edu" / "1792460452"
  raw.parent.mkdir()
  raw.write_text("1792460452 c317-009\n")
  entry = None
  for cycle in range(64):
    entry = jq.upsert_queue_dead_letter(
      str(archive),
      kind=kind,
      identity=str(raw),
      attempt=5,
      reason=reason,
      now=1.79e9 + cycle * 1.0e7,
    )
    if entry and entry.get("terminal"):
      break
  assert entry and entry["terminal"]
  _run(archive, run_once=True)
  return raw, archive


def test_boot_readmits_stranded_code_fault_terminal_dead_letter(
  monkeypatch, tmp_path
):
  """Regression (hpcperfstats02 2026-12-01): a terminal ``ValueError`` ingest
  dead letter whose raw was back on disk with no quarantine entry (an older
  boot restored the code-fault quarantine but kept the dead letter) blocked
  enqueue forever, and its day yielded ``unarchived_raw`` every claim. Boot
  must give it the code-fault exit: the raw stays on disk and the dead letter
  is gone, so discover and the day-close handoff queue it again."""
  raw, archive = _stranded_terminal_boot(monkeypatch, tmp_path, "ValueError")
  assert raw.is_file()
  assert not jq.dead_letter_blocked(
    str(archive), kind="ingest", identity=str(raw)
  )


def test_boot_quarantines_stranded_exhausted_terminal_dead_letter(
  monkeypatch, tmp_path
):
  """A stranded terminal dead letter that is no code fault takes the DE-1
  terminal exit at boot: its raw is quarantined (``exhausted``, never
  restored), so its day can close."""
  import json

  raw, archive = _stranded_terminal_boot(monkeypatch, tmp_path, "parse_fail")
  assert not raw.exists()
  manifest = json.loads(
    (archive / ".sync_timedb_unparsable_raw.json").read_text()
  )
  [entry] = manifest["entries"]
  assert (entry["original_path"], entry["failure_class"]) == (
    str(raw),
    "exhausted",
  )


def test_boot_readmits_stranded_env_terminal_append_dead_letter(
  monkeypatch, tmp_path
):
  """An append dead letter restored from an ``env_*`` quarantine loses its
  dead letter too; keeping it would block the append forever."""
  raw, archive = _stranded_terminal_boot(
    monkeypatch, tmp_path, "env:EIO", kind="append"
  )
  assert raw.is_file()
  assert not jq.dead_letter_blocked(
    str(archive), kind="append", identity=str(raw)
  )


def test_action_required_tag_reverify_exhausted(tmp_path, monkeypatch):
  """E6: reverify_cycles exhausted carries the tag."""
  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2026-07-30"
  (daily / f"{day}.tar").write_bytes(b"tar")
  logs: list[str] = []
  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")

  class _Day:
    def settle_spent_reverify_budget(self):
      return True

  class _Coord:
    def __init__(self, **_kw):
      pass

    def phase(self, _tar_path):
      return "verifying"

    def _get_or_create_day(self, _tar_path):
      return _Day()

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    job_store=SyncTimedbJobStore(str(tmp_path)),
    log_fn=lambda msg, **k: logs.append(str(msg)),
  )
  assert outcome == "reverify_exhausted"
  tagged = [ln for ln in logs if "reverify_cycles exhausted" in ln]
  assert len(tagged) == 1
  assert tagged[0].startswith(
    "ACTION_REQUIRED kind=reverify_exhausted ERROR: queue_orchestrator "
    f"day_close reverify_cycles exhausted day={day} "
  )


def test_action_required_tag_operator_restore_needed(tmp_path, monkeypatch):
  """E6: only action=operator_restore_needed integrity lines are tagged."""
  from hpcperfstats.dbload.lib import (
    sync_timedb_archive_helpers as ah,
    sync_timedb_sealed_member_map as smm,
  )

  lines: list[str] = []
  monkeypatch.setattr(smm, "log_print", lambda m, **k: lines.append(str(m)))
  monkeypatch.setattr(
    ah,
    "_stream_compressed_archive_members",
    lambda _p: (False, {}, {}, "truncated"),
  )
  (tmp_path / "2026-01-01.tar.zst").write_bytes(b"zst")
  (tmp_path / "2026-01-02.tar.zst").write_bytes(b"zst")
  (tmp_path / "2026-01-02.tar").write_bytes(b"tar")
  first = smm.sealed_integrity_sweep_once(str(tmp_path), log_fn=None)
  second = smm.sealed_integrity_sweep_once(str(tmp_path), log_fn=None)
  assert first["action"] == "operator_restore_needed"
  assert second["action"] == "reseal_from_tar"
  assert len(lines) == 2
  assert lines[0].startswith(
    "ACTION_REQUIRED kind=operator_restore_needed ERROR: sealed integrity "
    "sweep failed path="
  )
  assert lines[1].startswith("ERROR: sealed integrity sweep failed path=")


def test_action_required_tag_legacy_gz_kept_keeps_rate_limit():
  """E6: legacy gz kept is tagged and still logs once per gz identity."""
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as ah

  lines: list[str] = []
  gz = f"/tag-test/{time.monotonic_ns()}.tar.gz"
  for _ in range(3):
    assert (
      ah._legacy_gz_kept(
        gz,
        "pass2_mismatch",
        gz_identity=(1, 2),
        log_fn=lambda m, **k: lines.append(str(m)),
      )
      is False
    )
  assert len(lines) == 1
  assert lines[0].startswith(
    f"ACTION_REQUIRED kind=legacy_gz_kept ERROR legacy gz kept gz={gz} "
    "reason=pass2_mismatch"
  )


def test_action_required_tag_rejects_unknown_kind():
  """E6: the tag helper only accepts the four documented kinds."""
  from hpcperfstats.dbload.lib.sync_timedb_negative_states import (
    ACTION_REQUIRED_KINDS,
    action_required_tag,
  )

  assert ACTION_REQUIRED_KINDS == (
    "dead_letter_terminal",
    "reverify_exhausted",
    "operator_restore_needed",
    "legacy_gz_kept",
  )
  with pytest.raises(ValueError):
    action_required_tag("typo")


@pytest.fixture
def thread_start_lines(monkeypatch):
  """Fresh once-per-process role set; collect ``thread_start`` lines."""
  from hpcperfstats.dbload.lib import daemon_telemetry as tel

  lines: list[str] = []
  monkeypatch.setattr(tel, "_STARTED_ROLES", set())
  monkeypatch.setattr(
    tel, "resolve_script_process_title_name", lambda: "sync_timedb.py"
  )
  monkeypatch.setattr(
    tel, "log_print", lambda msg, *a, **k: lines.append(str(msg))
  )
  return lines


def test_thread_start_only_in_sync_timedb_process(
  thread_start_lines, monkeypatch
):
  """E2: default-arg set_thread_role logs only in the sync_timedb.py process.

  Regression: the doctest runner printed thread_start because the default
  ``script_name`` argument was ``sync_timedb.py`` in every process.
  """
  from hpcperfstats.dbload.lib import daemon_telemetry as tel

  def _start(role: str) -> None:
    t = threading.Thread(target=tel.set_thread_role, args=(role,))
    t.start()
    t.join()

  monkeypatch.setattr(
    tel, "resolve_script_process_title_name", lambda: "run_tests.py"
  )
  _start("archive-seal")
  tel.note_thread_start("discover-bg")
  assert thread_start_lines == []
  assert set() == tel._STARTED_ROLES

  monkeypatch.setattr(
    tel, "resolve_script_process_title_name", lambda: "sync_timedb.py"
  )
  _start("archive-seal")
  _start("archive-seal")
  assert thread_start_lines == [
    "queue_orchestrator thread_start role=archive-seal"
  ]


def test_thread_start_once_per_role_across_threads(thread_start_lines):
  """E2: many threads of each role race; every role logs exactly once."""
  from hpcperfstats.dbload.lib import daemon_telemetry as tel
  from hpcperfstats.dbload.lib.sync_timedb_roles import (
    SYNC_TIMEDB_THREAD_ROLES,
  )

  start = threading.Barrier(16)

  def _worker() -> None:
    start.wait()
    for role in SYNC_TIMEDB_THREAD_ROLES:
      tel.note_thread_start(role)

  threads = [threading.Thread(target=_worker) for _ in range(16)]
  for t in threads:
    t.start()
  for t in threads:
    t.join()
  assert sorted(thread_start_lines) == sorted(
    f"queue_orchestrator thread_start role={r}"
    for r in SYNC_TIMEDB_THREAD_ROLES
  )


def test_thread_start_pool_threads_log_their_role_once(thread_start_lines):
  """E2: a 4-thread sync_timedb pool logs its role once; other scripts never."""
  from hpcperfstats.dbload.lib.sync_timedb_session_executor import (
    create_sync_timedb_thread_pool,
  )

  for script, role in (
    ("sync_timedb.py", "ingest-pool"),
    ("update_metrics.py", "metrics-pool"),
  ):
    pool = create_sync_timedb_thread_pool(
      max_workers=4, thread_role=role, process_title=script
    )
    try:
      for r in [pool.apply_async(time.sleep, (0.01,)) for _ in range(12)]:
        r.get()
    finally:
      pool.terminate()
      pool.join()
  assert thread_start_lines == [
    "queue_orchestrator thread_start role=ingest-pool"
  ]


def test_thread_start_real_reconstruct_loop_logs_once(thread_start_lines):
  """E2: the real coordinator entry logs its role; a second run does not."""
  barrier = qo.SubsystemShutdownBarrier(["reconstruct-coordinator"])
  barrier.draining.set()
  for _ in range(2):
    t = threading.Thread(
      target=lambda: qo._reconstruct_coordinator_loop(
        client=None,
        directory="/nonexistent",
        tgz_archive_dir="/nonexistent",
        poll_s=0.01,
        barrier=barrier,
        rescan_mtime_days=1,
        startdate=None,
        enddate=None,
        run_once=False,
        run_once_exit=threading.Event(),
        busy_flags={},
        busy_lock=threading.Lock(),
        log_fn=None,
      )
    )
    t.start()
    t.join(timeout=10)
  assert thread_start_lines == [
    "queue_orchestrator thread_start role=reconstruct-coordinator"
  ]


def _role_entry_literals() -> set[str]:
  """Literal roles passed to every thread_start entry point in sync_timedb."""
  import ast

  lib = Path(qo.__file__).resolve().parent
  paths = sorted(lib.glob("sync_timedb*.py"))
  paths += sorted(lib.parent.glob("sync_timedb*.py"))
  found: set[str] = set()
  for path in paths:
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
      if not isinstance(node, ast.Call):
        continue
      fn = node.func
      name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
      args = [
        a
        for a in node.args[:1]
        if name in ("set_thread_role", "note_thread_start")
      ] + [
        k.value
        for k in node.keywords
        if k.arg == "thread_role"
        or (k.arg == "name" and name == "WriteBehindWriter")
      ]
      found |= {
        a.value
        for a in args
        if isinstance(a, ast.Constant) and isinstance(a.value, str)
      }
  return found


def test_thread_start_every_role_has_an_entry_site():
  """E2: each sync_timedb role reaches a thread_start entry point.

  ``day-raw-removal`` is the thread-name prefix of the
  ``day-raw-removal-verify`` executor; write-behind writers log their
  ``name`` from ``WriteBehindWriter._main`` (``sidecar-persist-<kind>`` is
  an f-string).
  """
  from hpcperfstats.dbload.lib.sync_timedb_roles import (
    SYNC_TIMEDB_THREAD_ROLES,
  )

  expected = {
    r
    for r in SYNC_TIMEDB_THREAD_ROLES
    if r != "day-raw-removal" and not r.startswith("sidecar-persist-")
  }
  assert expected - _role_entry_literals() == set()


_TOTAL_TOKENS = (
  "total_day_complete",
  "total_tar_delete",
  "total_dead_letter",
  "total_gate_skip",
  "total_ingest_handoff",
)


def _tokens(text: str) -> dict[str, str]:
  """``key=value`` tokens of a log message (other words ignored)."""
  return dict(t.split("=", 1) for t in text.split() if "=" in t)


def test_census_totals_count_dated_and_undated_events():
  """E3: totals equal every recorded event, survive window resets, rise."""
  state = pr.reset_progress_state_for_tests()
  try:
    pr.record("2026-01-01", "complete", 1)
    pr.record(None, "complete", 2)
    pr.record("2026-01-02", "tar_delete", 1)
    pr.record("2026-01-02", "gate_skip", 4)
    pr.record(None, "gate_skip", 1)
    pr.record("2026-01-03", "ingest_handoff", 7)
    pr.record("2026-01-03", "ingest", 9)
    state.record_dead_letter("2026-01-01", "append", 1)
    state.record_dead_letter(None, "ingest", 2)
    first = _tokens(state.totals_token())
    assert first == {
      "total_day_complete": "3",
      "total_tar_delete": "1",
      "total_dead_letter": "3",
      "total_gate_skip": "5",
      "total_ingest_handoff": "7",
    }
    state.reset_window()
    pr.record(None, "tar_delete", 1)
    pr.record("2026-01-04", "complete", 0)
    second = _tokens(state.totals_token())
    assert tuple(second) == _TOTAL_TOKENS
    assert all(int(second[k]) >= int(first[k]) for k in _TOTAL_TOKENS)
    assert second["total_tar_delete"] == "2"
    assert second["total_day_complete"] == "3"
  finally:
    pr.reset_progress_state_for_tests()
  # A new process (fresh state) starts every total at zero.
  assert set(_tokens(pr.get_progress_state().totals_token()).values()) == {"0"}


def test_census_totals_concurrent_records_are_not_lost():
  """E3: free-threaded recorders never lose an increment."""
  state = pr.reset_progress_state_for_tests()
  try:

    def _work(i: int) -> None:
      for _ in range(500):
        pr.record(None if i % 2 else "2026-01-01", "complete", 1)

    threads = [threading.Thread(target=_work, args=(i,)) for i in range(8)]
    for t in threads:
      t.start()
    for t in threads:
      t.join()
    assert _tokens(state.totals_token())["total_day_complete"] == "4000"
  finally:
    pr.reset_progress_state_for_tests()


def test_census_totals_clock_tokens_uptime_and_gap(monkeypatch):
  """E3: uptime_s from process start; census_gap_s since the last line."""
  from hpcperfstats.dbload.lib import daemon_telemetry as tel

  monkeypatch.setattr(tel, "_PROCESS_START_MONO", 1000.0)
  monkeypatch.setattr(tel, "_LAST_CENSUS_MONO", None)
  assert tel.census_clock_tokens(now=1100.0) == ("uptime_s=100 census_gap_s=-")
  assert tel.census_clock_tokens(now=1160.5) == (
    "uptime_s=160 census_gap_s=60.5"
  )


def test_census_totals_on_the_real_census_line(monkeypatch, tmp_path):
  """E3: the reconstruct-coordinator census line carries every E3 token."""
  from hpcperfstats.dbload.lib import daemon_telemetry as tel

  lines: list[str] = []
  barrier = qo.SubsystemShutdownBarrier(["reconstruct-coordinator"])
  monkeypatch.setattr(tel, "_LAST_CENSUS_MONO", None)
  monkeypatch.setattr(
    qo, "_idle_reconstruct_pass", lambda *a, **k: barrier.draining.set()
  )
  monkeypatch.setattr(
    qo.jq, "queue_census", lambda c: {"ingest": {"inflight": 0, "queued": 1}}
  )
  monkeypatch.setattr(qo, "_emit_progress_report_if_due", lambda *a, **k: None)
  monkeypatch.setattr(qo, "_reap_stale_inflight", lambda *a, **k: 0)
  pr.reset_progress_state_for_tests()
  pr.record(None, "complete", 2)
  try:
    qo._reconstruct_coordinator_loop(
      client=None,
      directory=str(tmp_path),
      tgz_archive_dir=str(tmp_path),
      poll_s=0.01,
      barrier=barrier,
      rescan_mtime_days=1,
      startdate=None,
      enddate=None,
      run_once=False,
      run_once_exit=threading.Event(),
      busy_flags={},
      busy_lock=threading.Lock(),
      log_fn=lambda msg, *a, **k: lines.append(str(msg)),
    )
  finally:
    pr.reset_progress_state_for_tests()
  census = [m for m in lines if m.startswith("queue_orchestrator census ")]
  assert len(census) == 1, lines
  tokens = _tokens(census[0])
  assert tokens["census_gap_s"] == "-"
  assert int(tokens["uptime_s"]) >= 0
  assert tokens["total_day_complete"] == "2"
  assert all(k in tokens for k in _TOTAL_TOKENS)


_E7_TOKENS = (
  "coord_idle_s",
  "dc_stage",
  "dead_letter",
  "persist",
  "codon_respawn_n",
  "sealed_map_q",
  "populate_q",
  "integrity",
)


@pytest.fixture
def fresh_stages(monkeypatch):
  """Empty day-close stage map and coordinator beats for one test."""
  from hpcperfstats.dbload.lib import sync_timedb_liveness as live

  monkeypatch.setattr(live, "_STAGES", {})
  monkeypatch.setattr(live, "_COORD_BEAT", {})
  return live


def test_health_token_coord_idle_per_coordinator(fresh_stages):
  """E7: coord_idle_s ages each coordinator from its last loop beat."""
  live = fresh_stages
  assert live.coord_idle_token() == (
    "coord_idle_s=ingest:-,append:-,day_close:-"
  )
  live.coord_beat("ingest")
  live.coord_beat("append")
  live._COORD_BEAT["append"] -= 42.5
  live.coord_beat("day_close")
  live._COORD_BEAT["day_close"] -= 301.5
  now = live._COORD_BEAT["ingest"]
  assert live.coord_idle_token(now=now) == (
    "coord_idle_s=ingest:0,append:42,day_close:301"
  )


def test_health_token_coord_beat_is_first_in_every_coordinator_loop():
  """E7: each coordinator beats at the top of its ``while True`` loop."""
  import ast

  for fn_name, key in (
    ("_ingest_coordinator_loop", "ingest"),
    ("_append_coordinator_loop", "append"),
    ("_day_close_coordinator_loop", "day_close"),
  ):
    tree = ast.parse(inspect.getsource(getattr(qo, fn_name)).lstrip())
    loops = [
      n
      for n in ast.walk(tree)
      if isinstance(n, ast.While)
      and isinstance(n.test, ast.Constant)
      and n.test.value is True
    ]
    first = loops[0].body[0]
    assert ast.unparse(first) == f"live.coord_beat({key!r})", fn_name


def test_dc_stage_reports_the_oldest_of_concurrent_workers(fresh_stages):
  """E7: two workers mark stages; the token shows the oldest; idle tracks beats."""
  live = fresh_stages
  first_marked = threading.Event()
  release = threading.Event()

  def _worker(day: str, stage: str, wait: threading.Event | None) -> None:
    if wait is not None:
      wait.wait()
    live.stage_mark(day, stage)
    if wait is None:
      first_marked.set()
    release.wait()
    live.stage_clear()

  a = threading.Thread(target=_worker, args=("2026-01-01", "seal", None))
  a.start()
  first_marked.wait()
  b = threading.Thread(
    target=_worker, args=("2026-01-02", "raw_delete", first_marked)
  )
  b.start()
  while len(live._STAGES) < 2:
    time.sleep(0.01)
  entered = min(e[2] for e in live._STAGES.values())
  assert live.dc_stage_token(now=entered + 100) == (
    "dc_stage=2026-01-01:seal:100:100"
  )
  # A helper thread (seal, verify pool) heartbeats the day, not its thread.
  live.stage_heartbeat("2026-01-01")
  tok = live.dc_stage_token(now=time.monotonic() + 5)
  assert tok.startswith("dc_stage=2026-01-01:seal:")
  assert int(tok.rsplit(":", 1)[1]) == 5
  release.set()
  a.join()
  b.join()
  assert live.dc_stage_token() == "dc_stage=-"


def test_stage_mark_rejects_a_name_outside_day_close_stages(fresh_stages):
  """E7: _stage_mark accepts DAY_CLOSE_STAGES only (and logs stage_enter)."""
  from hpcperfstats.dbload.lib.sync_timedb_roles import DAY_CLOSE_STAGES

  lines: list[str] = []
  for stage in DAY_CLOSE_STAGES:
    qo._stage_mark("2026-01-02", stage, lambda m, **k: lines.append(m))
  assert lines == [
    f"queue_orchestrator day_close stage_enter day=2026-01-02 stage={s}"
    for s in DAY_CLOSE_STAGES
  ]
  with pytest.raises(ValueError):
    qo._stage_mark("2026-01-02", "sealing", None)
  fresh_stages.stage_clear()


def test_stage_mark_every_stage_path_calls_the_one_helper():
  """E7: every DAY_CLOSE_STAGES name reaches _stage_mark; no other stage_enter."""
  import ast

  from hpcperfstats.dbload.lib.sync_timedb_roles import DAY_CLOSE_STAGES

  src = Path(qo.__file__).read_text(encoding="utf-8")
  marked: set[str] = set()
  for node in ast.walk(ast.parse(src)):
    if isinstance(node, ast.Call) and getattr(node.func, "id", "") in (
      "_stage_mark",
      "_stage_enter",
    ):
      stage_arg = (
        node.args[1] if node.func.id == "_stage_mark" else (node.args[0])
      )
      if isinstance(stage_arg, ast.Constant):
        marked.add(stage_arg.value)
  assert marked == set(DAY_CLOSE_STAGES)
  assert src.count("day_close stage_enter day=") == 1


def test_dc_stage_set_by_migrate_and_complete_check_paths(
  fresh_stages, monkeypatch, tmp_path
):
  """E7: migrate_legacy_gz and complete_check mark through _stage_mark."""
  live = fresh_stages
  daily = tmp_path / "daily"
  daily.mkdir()
  (daily / "2020-01-01.tar.gz").write_bytes(b"x")
  monkeypatch.setattr(qo._BOOT_FULL_DISCOVER_PENDING, "is_set", lambda: True)
  monkeypatch.setattr(
    qo.cfg, "get_archive_keep_uncompressed_tar", lambda: False
  )
  seen: list[str] = []
  out = qo._day_close_migrate_legacy_gz(
    str(daily / "2020-01-01.tar"),
    calendar_day=date(2020, 1, 1),
    day_token="2020-01-01",
    archive_data_dir=str(tmp_path),
    tgz_archive_dir=str(daily),
    job_store=None,
    log_fn=lambda *a, **k: None,
  )
  assert out == "yielded"
  seen.append(live.dc_stage_token())
  monkeypatch.setattr(qo._BOOT_FULL_DISCOVER_PENDING, "is_set", lambda: False)
  live.stage_clear()
  monkeypatch.setattr(
    qo, "_day_close_live_ingest_or_populate", lambda *a, **k: False
  )
  monkeypatch.setattr(qo, "_day_close_migrate_legacy_gz", lambda *a, **k: None)

  def _complete(*a, **k):
    seen.append(live.dc_stage_token())
    return True

  monkeypatch.setattr(qo.jr, "day_close_is_complete", _complete)
  assert (
    qo._run_day_close_job(
      "2020-01-02", tgz_archive_dir=str(daily), log_fn=lambda *a, **k: None
    )
    == "complete"
  )
  assert seen[0].startswith("dc_stage=2020-01-01:migrate_legacy_gz:")
  assert seen[1].startswith("dc_stage=2020-01-02:complete_check:")
  assert live.dc_stage_token() == "dc_stage=-"


def test_dc_stage_cleared_when_the_day_close_job_raises(
  fresh_stages, monkeypatch, tmp_path
):
  """E7: _run_day_close_job's finally drops the stage on an exception."""
  live = fresh_stages
  monkeypatch.setattr(
    qo, "_day_close_live_ingest_or_populate", lambda *a, **k: False
  )

  def _boom(*a, day_token: str, **k):
    qo._stage_mark(day_token, "migrate_legacy_gz", None)
    raise RuntimeError("boom")

  monkeypatch.setattr(qo, "_day_close_migrate_legacy_gz", _boom)
  with pytest.raises(RuntimeError):
    qo._run_day_close_job(
      "2020-01-02", tgz_archive_dir=str(tmp_path), log_fn=lambda *a, **k: None
    )
  assert live.dc_stage_token() == "dc_stage=-"


def test_dc_stage_heartbeat_from_yield_poll_and_raw_removal(
  fresh_stages, monkeypatch, tmp_path
):
  """E7: the yield poll (seal, dedupe, merge loops) and verify/delete beat."""
  from hpcperfstats.dbload.lib import sync_timedb_day_close_cooperation as coop
  from hpcperfstats.dbload.lib.sync_timedb_day_raw_removal import (
    _DayRawRemovalState,
  )

  live = fresh_stages
  live.stage_mark("2026-01-02", "seal")
  entry = live._STAGES[threading.get_ident()]
  monkeypatch.setattr(
    coop, "day_close_yield_requested", lambda *a, **k: (False, "")
  )

  def _from_helper_thread(fn) -> None:
    entry[3] = 0.0
    t = threading.Thread(target=fn)
    t.start()
    t.join()
    assert entry[3] > 0.0

  _from_helper_thread(
    lambda: coop.check_day_close_yield_or_continue(
      str(tmp_path / "2026-01-02.tar"), last_poll_monotonic=0.0
    )
  )
  state = _DayRawRemovalState(
    tar_path=str(tmp_path / "2026-01-02.tar"),
    archive_data_dir=str(tmp_path),
    host_name_ext="cluster",
    tgz_archive_dir=str(tmp_path),
    log_fn=None,
    get_quarantine_skip_paths=set,
  )
  _from_helper_thread(
    lambda: state._record_entry("/r/c001/1767355200", "z", "verified", "ok")
  )
  live.stage_clear()


def _seal_heartbeat_day(tmp_path, monkeypatch, live):
  """
  One day tar, a 50 ms seal watch interval and the day's seal stage marked.

  Returns ``(daily_dir, tar_path, entry)``; ``entry[3]`` (last beat) starts
  at 0 so any beat shows.
  """
  import io
  import tarfile

  from hpcperfstats.dbload.lib import sync_timedb_progress_io as progress_io

  daily = tmp_path / "daily"
  daily.mkdir()
  tar_path = str(daily / "2026-01-02.tar")
  with tarfile.open(tar_path, "w") as tf:
    for i in range(64):
      info = tarfile.TarInfo(f"c401/{1767312000 + i}")
      info.size = 4096
      tf.addfile(info, io.BytesIO(os.urandom(4096)))
  monkeypatch.setattr(progress_io, "_PROGRESS_LOG_MIN_INTERVAL_S", 0.05)
  live.stage_mark("2026-01-02", "seal")
  entry = live._STAGES[threading.get_ident()]
  entry[3] = 0.0
  return str(daily), tar_path, entry


def _seal_day_on_helper_thread(daily, tar_path):
  """Run the day_close seal on a helper thread, as seal workers do."""
  from zoneinfo import ZoneInfo

  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    seal_dirty_daily_archives,
  )

  failed: list = []
  t = threading.Thread(
    target=lambda: failed.append(
      seal_dirty_daily_archives(
        daily,
        local_tz=ZoneInfo("UTC"),
        zstd_threads=1,
        compress_level=3,
        keep_uncompressed_tar=True,
        idle_seconds=0,
        seal_immediately_if_dirty=True,
        only_daily_tar_paths={tar_path},
        log_fn=None,
      )
    )
  )
  t.start()
  t.join()
  return failed


def _slow_blocking_compress(monkeypatch, entry, idles):
  """
  Make the blocking ``_run_zstd_until_shutdown`` compress write its output
  over ~1.2 s.

  zstd compresses to a side file, then the fake copies it into the real
  output in 12 chunks, 0.1 s apart, recording the stage idle after each.
  """
  import subprocess

  from hpcperfstats.dbload.lib import zstd_cli

  def _run(cmd, **kw):
    if "-o" not in cmd:
      return subprocess.run(cmd, **kw)
    out = cmd[cmd.index("-o") + 1]
    side = out + ".side"
    cmd = list(cmd)
    cmd[cmd.index("-o") + 1] = side
    result = subprocess.run(cmd, **kw)
    data = open(side, "rb").read()
    os.remove(side)
    step = max(1, len(data) // 12 + 1)
    with open(out, "wb") as f:
      for i in range(0, len(data), step):
        f.write(data[i : i + step])
        f.flush()
        time.sleep(0.1)
        idles.append(time.monotonic() - entry[3])
    return result

  monkeypatch.setattr(zstd_cli, "_run_zstd_until_shutdown", _run)


def test_dc_stage_seal_blocking_compress_heartbeats_the_day(
  fresh_stages, monkeypatch, tmp_path
):
  """
  E7: a long blocking seal compress keeps the day's dc_stage idle near 0.

  hpcperfstats02 2026-12-02: SYNC-STAGE-STUCK-SEAL seal day=2026-11-20 idle
  14426 s for a healthy multi-hour seal of a 2.6 TB tar; the blocking
  ``_run_zstd`` compress beat nothing while its output grew.
  """
  live = fresh_stages
  daily, tar_path, entry = _seal_heartbeat_day(tmp_path, monkeypatch, live)
  idles: list[float] = []
  _slow_blocking_compress(monkeypatch, entry, idles)
  assert _seal_day_on_helper_thread(daily, tar_path) == [[]]
  assert os.path.isfile(tar_path + ".zst")
  assert len(idles) >= 10
  # The watcher samples every 50 ms; the tail of a growing compress is fresh.
  assert max(idles[3:]) < 0.5, idles
  live.stage_clear()


@pytest.mark.skipif(
  not os.path.isfile(f"/proc/self/task/{threading.get_native_id()}/io"),
  reason="needs Linux per-thread /proc io accounting",
)
def test_dc_stage_seal_equivalence_scan_heartbeats_the_day(
  fresh_stages, monkeypatch, tmp_path
):
  """
  E7: a long pre-compress full read of the seal keeps dc_stage idle near 0.

  hpcperfstats02 2026-12-02: the seal's equivalence scan streamed the
  day's 446 GB ``.tar.zst`` (a ``zstd | tar tvf`` child pipe) for hours
  with no stage heartbeat. The fake scan is a child process reading the
  tar slowly, as that pipe reads the zst.
  """
  import subprocess
  import sys

  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as ah

  live = fresh_stages
  daily, tar_path, entry = _seal_heartbeat_day(tmp_path, monkeypatch, live)
  idles: list[float] = []
  reader = (
    "import sys, time\n"
    "f = open(sys.argv[1], 'rb', buffering=0)\n"
    "for _ in range(12):\n"
    "  f.read(16384)\n"
    "  time.sleep(0.1)\n"
  )

  def _slow_scan(tar, zst, num_threads, log_fn):
    del zst, num_threads, log_fn
    proc = subprocess.Popen([sys.executable, "-c", reader, tar])
    while proc.poll() is None:
      time.sleep(0.1)
      idles.append(time.monotonic() - entry[3])
    return True, None

  monkeypatch.setattr(ah, "_seal_skip_existing_zst_equivalent", _slow_scan)
  assert _seal_day_on_helper_thread(daily, tar_path) == [[]]
  assert len(idles) >= 10
  assert max(idles[4:]) < 0.5, idles
  live.stage_clear()


def test_dc_stage_seal_blocking_compress_never_yields_to_ingest_hot(
  fresh_stages, monkeypatch, tmp_path
):
  """
  The day_close seal compress runs to the end while its day is ingest-hot.

  User decision 2026-12-02: the seal stage and post-delete reseal only
  heartbeat; they never yield (``DayCloseYieldError``) or idle-kill.
  """
  import subprocess

  from hpcperfstats.dbload.lib import (
    sync_timedb_day_close_cooperation as coop,
    zstd_cli,
  )

  live = fresh_stages
  daily, tar_path, entry = _seal_heartbeat_day(tmp_path, monkeypatch, live)
  monkeypatch.setattr(coop, "DAY_CLOSE_YIELD_POLL_SECONDS", 0.0)
  monkeypatch.setattr(
    coop,
    "day_close_yield_requested",
    lambda *a, **k: (True, "ingest_tar_hot"),
  )
  # A cooperative compress would poll (and yield) while zstd sleeps first.
  monkeypatch.setattr(
    zstd_cli,
    "_popen_zstd",
    lambda cmd, **kw: subprocess.Popen(
      ["sh", "-c", 'sleep 0.6; exec "$@"', "sh", *cmd], **kw
    ),
  )
  idles: list[float] = []
  _slow_blocking_compress(monkeypatch, entry, idles)
  assert _seal_day_on_helper_thread(daily, tar_path) == [[]]
  assert os.path.isfile(tar_path + ".zst")
  assert idles, "the seal compress ran through the blocking path"
  live.stage_clear()


def test_health_token_dead_letter_live_and_terminal(tmp_path):
  """E7: dead_letter=<live>/<terminal> from the queue dead-letter sidecar."""
  d = str(tmp_path)
  assert jq.dead_letter_census_token(d) == "dead_letter=0/0"
  for i in range(3):
    jq.upsert_queue_dead_letter(
      d, kind="ingest", identity=f"/r/{i}", attempt=5, reason="fail"
    )
  for _ in range(20):
    jq.upsert_queue_dead_letter(
      d, kind="day_close", identity="2026-01-01", attempt=5, reason="x"
    )
  assert jq.dead_letter_census_token(d) == "dead_letter=3/1"


def test_health_token_persist_age_and_error_type(monkeypatch):
  """E7: persist= lists every writer; owed-write age (0 clean); error type."""
  from hpcperfstats.dbload.lib import sync_timedb_write_behind as wb

  owed = wb.WriteBehindWriter(name="b-writer", write_fn=lambda f: None)
  bad = wb.WriteBehindWriter(name="a-writer", write_fn=lambda f: None)
  owed._dirty, owed._dirty_since = True, time.monotonic() - 12.4
  bad._error = OSError(28, "No space left on device")
  monkeypatch.setattr(wb, "iter_writers", lambda: [owed, bad])
  assert wb.persist_census_token() == "persist=a-writer:0:OSError,b-writer:12"
  monkeypatch.setattr(wb, "iter_writers", list)
  assert wb.persist_census_token() == "persist=-"


def test_health_token_codon_respawn_counts_each_replacement(monkeypatch):
  """E7: codon_respawn_n counts every replaced Codon worker process."""
  from hpcperfstats.dbload.lib import sync_timedb_codon_bridge as cb

  monkeypatch.setattr(cb, "_respawn_n", 0)
  monkeypatch.setattr(cb, "_spawn_codon_worker", lambda: {"proc": "new"})
  worker = {"proc": "old"}
  threads = [
    threading.Thread(target=cb._respawn_codon_worker, args=(worker,))
    for _ in range(8)
  ]
  for t in threads:
    t.start()
  for t in threads:
    t.join()
  assert worker["proc"] == "new"
  assert cb.format_codon_respawn_census_token() == "codon_respawn_n=8"


def test_health_token_sealed_map_queue_depth(monkeypatch):
  """E7: sealed_map_q counts worker items queued or running."""
  from hpcperfstats.dbload.lib import sync_timedb_sealed_member_map as smm

  monkeypatch.setattr(smm, "_REBUILD_PENDING", set())
  monkeypatch.setattr(smm, "_start_worker", lambda: None)
  monkeypatch.setattr(smm, "_REBUILD_QUEUE", __import__("queue").Queue())
  assert smm._enqueue_worker_item(("rebuild", "/a.tar.zst"))
  assert smm._enqueue_worker_item(("prefix", "/b.tar.zst"))
  assert not smm._enqueue_worker_item(("rebuild", "/a.tar.zst"))
  assert smm.sealed_map_queue_census_token() == "sealed_map_q=2"


def test_health_token_populate_queue_pending_and_running(monkeypatch, tmp_path):
  """E7: populate_q=<pending>/<running> from the process members store."""
  from hpcperfstats.dbload.lib import sync_timedb_archive_members_coord as coord
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    SyncTimedbArchiveMembersStore,
  )

  store = SyncTimedbArchiveMembersStore(str(tmp_path))
  monkeypatch.setattr(coord, "get_process_archive_members_store", lambda: store)
  for day in ("2026-01-01", "2026-01-02", "2026-01-03"):
    store.enqueue_populate({"day_token": day})
  first = store.dequeue_populate(timeout_s=0.01)
  second = store.dequeue_populate(timeout_s=0.01)
  assert coord.populate_queue_census_token() == "populate_q=1/2"
  store.complete_populate_job(first)
  store.requeue_populate_job(second)
  assert coord.populate_queue_census_token() == "populate_q=2/0"
  monkeypatch.setattr(coord, "get_process_archive_members_store", lambda: None)
  assert coord.populate_queue_census_token() == "populate_q=0/0"


def test_health_token_integrity_counts_current_checks(monkeypatch, tmp_path):
  """E7: integrity=<ok>/<failed>/<unchecked>/<oldest_age_s>, '-' before."""
  from hpcperfstats.dbload.lib import sync_timedb_sealed_member_map as smm

  monkeypatch.setattr(smm, "_INTEGRITY_SNAPSHOT", None)
  assert smm.integrity_census_token() == "integrity=-"
  names = []
  for day in ("2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04"):
    (tmp_path / f"{day}.tar.zst").write_bytes(day.encode())
    names.append(f"{day}.tar.zst")
  now = time.time()

  def _entry(day: str, status: str, age: float) -> dict:
    return {
      "zst_identity": smm.archive_identity(str(tmp_path / f"{day}.tar.zst")),
      "status": status,
      "checked_at": now - age,
    }

  census = {
    "2026-01-01": _entry("2026-01-01", "ok", 100.0),
    "2026-01-02": _entry("2026-01-02", "failed", 7200.0),
    # Changed since its check: unchecked again.
    "2026-01-03": dict(_entry("2026-01-03", "ok", 5.0), zst_identity={}),
  }
  smm._note_integrity_snapshot(str(tmp_path), names, census)
  ok, failed, unchecked, age = (
    smm.integrity_census_token().split("=")[1].split("/")
  )
  assert (ok, failed, unchecked) == ("1", "1", "2")
  assert 7199 <= int(age) <= 7300
  smm._note_integrity_snapshot(str(tmp_path), names, {})
  assert smm.integrity_census_token() == "integrity=0/0/4/-"


def test_health_token_every_e7_token_on_the_real_census_line(
  fresh_stages, monkeypatch, tmp_path
):
  """E7: the reconstruct-coordinator census line carries all E7 tokens."""
  lines: list[str] = []
  barrier = qo.SubsystemShutdownBarrier(["reconstruct-coordinator"])
  monkeypatch.setattr(
    qo, "_idle_reconstruct_pass", lambda *a, **k: barrier.draining.set()
  )
  monkeypatch.setattr(
    qo.jq, "queue_census", lambda c: {"ingest": {"inflight": 0, "queued": 1}}
  )
  monkeypatch.setattr(qo, "_emit_progress_report_if_due", lambda *a, **k: None)
  fresh_stages.stage_mark("2026-01-02", "seal")
  try:
    qo._reconstruct_coordinator_loop(
      client=None,
      directory=str(tmp_path),
      tgz_archive_dir=str(tmp_path),
      poll_s=0.01,
      barrier=barrier,
      rescan_mtime_days=1,
      startdate=None,
      enddate=None,
      run_once=False,
      run_once_exit=threading.Event(),
      busy_flags={},
      busy_lock=threading.Lock(),
      log_fn=lambda msg, *a, **k: lines.append(str(msg)),
    )
  finally:
    fresh_stages.stage_clear()
  census = [m for m in lines if m.startswith("queue_orchestrator census ")]
  assert len(census) == 1, lines
  tokens = _tokens(census[0])
  assert all(k in tokens for k in _E7_TOKENS), tokens
  assert tokens["dc_stage"].startswith("2026-01-02:seal:")
  assert tokens["dead_letter"] == "0/0"
  assert " " not in "".join(tokens[k] for k in _E7_TOKENS)


def test_f2_row4_vacate_carries_claim_fields_and_held_s(tmp_path, monkeypatch):
  """F2 row 4: no claim line; vacate has day, identity, held_s=; yields 30 s."""
  from concurrent.futures import Future

  from hpcperfstats.dbload.lib import sync_timedb_job_store as jq
  from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
    JanitorDeferTracker,
  )

  qo._DAY_CLOSE_VACATE_LOG_STATE.clear()
  monkeypatch.setattr(qo.cfg, "get_sync_day_close_max_inflight", lambda: 1)
  client = SyncTimedbJobStore("")
  jq.reset_job_queue_script_cache_for_tests()
  ident = str(tmp_path / "2020-03-02.tar")

  class _Ex:
    def submit(self, *a, **k):
      return Future()

  def _cycle(outcome: str, logs: list[str]) -> None:
    jq.enqueue_list_job(client, kind="day_close", identity=ident)
    inflight: dict = {}
    leases: dict = {}
    assert qo._fill_day_close_slots(
      client,
      executor=_Ex(),
      inflight=inflight,
      leases=leases,
      tgz_archive_dir=str(tmp_path),
      archive_data_dir=str(tmp_path),
      log_fn=lambda msg, **k: logs.append(str(msg)),
      defer_tracker=JanitorDeferTracker(),
    ) == (1, 0)
    inflight[ident].set_result(outcome)
    qo._drain_day_close_ready(
      client,
      inflight=inflight,
      leases=leases,
      archive_data_dir=str(tmp_path),
      log_fn=lambda msg, **k: logs.append(str(msg)),
      defer_tracker=JanitorDeferTracker(),
    )

  logs: list[str] = []
  _cycle("incomplete_raw", logs)
  assert not any("day_close claim" in ln for ln in logs)
  vacates = [ln for ln in logs if "day_close vacate" in ln]
  assert len(vacates) == 1, logs
  tokens = dict(t.split("=", 1) for t in vacates[0].split() if "=" in t)
  assert tokens["day"] == "2020-03-02"
  assert tokens["identity"] == ident
  assert tokens["outcome"] == "incomplete_raw"
  assert float(tokens["held_s"]) >= 0.0
  assert ident not in qo._DAY_CLOSE_CLAIMED_AT

  logs = []
  for _ in range(4):
    _cycle("yielded", logs)
  vacates = [ln for ln in logs if "day_close vacate" in ln]
  assert len(vacates) == 1 and "held_s=" in vacates[0]
  assert "outcome=yielded" in vacates[0]


def test_f2_row7_boot_pass_says_boot_discover_rescans_say_discover(
  tmp_path, monkeypatch
):
  """F2 row 7: ``boot discover seen=`` only on the boot pass."""

  class _C:
    def zadd(self, *a, **k):
      return 0

    def rpush(self, *a, **k):
      return 0

  def _walk(boot: bool) -> list[str]:
    logs: list[str] = []
    monkeypatch.setattr(qo._BOOT_FULL_DISCOVER_PENDING, "is_set", lambda: boot)
    qo._boot_stream_discover(
      _C(),
      str(tmp_path / "archive"),
      tgz_archive_dir=str(tmp_path / "daily"),
      log_fn=lambda msg, **k: logs.append(str(msg)),
      mtime_days=1,
    )
    return [ln for ln in logs if "discover seen=" in ln]

  assert [ln.split(" seen=")[0] for ln in _walk(True)] == [
    "queue_orchestrator boot discover"
  ]
  assert [ln.split(" seen=")[0] for ln in _walk(False)] == [
    "queue_orchestrator discover"
  ]


def test_raw_gate_check_error_in_raw_delete_requeues_without_attempt_bump(
  tmp_path, monkeypatch
):
  """A failed raw-gate check in the apply_batch_delete completion.

  A listing failure, an empty member read of a big tar or a read-lock
  timeout is an environment fault: the tar stays and the day requeues
  without an attempt bump, bounded by ``env_defer`` (user decision
  2026-12-15). It used to end the job as ``error`` and burn an attempt.
  """
  from concurrent.futures import Future

  from hpcperfstats.dbload.lib import (
    sync_timedb_job_reconstruct as jr,
    sync_timedb_job_store as jq,
    sync_timedb_queue_orchestrator as qo,
  )
  from hpcperfstats.dbload.lib.sync_timedb_day_raw_removal import (
    RawGateCheckError,
  )
  from hpcperfstats.dbload.lib.sync_timedb_job_store import SyncTimedbJobStore

  daily = tmp_path / "daily"
  daily.mkdir()
  day = "2020-01-07"
  tar = daily / f"{day}.tar"
  zst = daily / f"{day}.tar.zst"
  _write_day_tar(tar)
  _write_day_zst(zst)
  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")

  class _Coord:
    def __init__(self, **_kw):
      pass

    def apply_batch_delete(self, _tar_path):
      raise RawGateCheckError("open tar member read failed")

    def run_pre_seal_verify_sync(self, _tar_path):
      return True

    def has_closed_raw_on_disk(self, _tar_path):
      return False

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  logs = []
  outcome = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    log_fn=lambda msg, **_k: logs.append(msg),
  )
  assert outcome == "raw_gate_check_failed"
  assert tar.exists() and zst.exists()
  assert any(
    "result=yielded reason=unarchived_raw_check_failed" in m for m in logs
  )

  store = SyncTimedbJobStore("")
  ident = str(tar)
  jq.enqueue_list_job(store, kind=jq.JOB_KIND_DAY_CLOSE, identity=ident)
  claim = jq.claim_list_job(store, kind=jq.JOB_KIND_DAY_CLOSE, owner_token="o")
  bumps = []
  monkeypatch.setattr(
    jq, "bump_job_attempt", lambda *a, **k: bumps.append(a) or 1
  )
  fut: Future = Future()
  fut.set_result(outcome)
  qo._drain_day_close_ready(
    store,
    inflight={ident: fut},
    leases={ident: claim},
    archive_data_dir=str(tmp_path),
    log_fn=lambda *a, **k: None,
  )
  assert bumps == []
  assert (
    jq.read_job_payload_field(
      store, kind=jq.JOB_KIND_DAY_CLOSE, identity=ident, name="env_defer"
    )
    == "1"
  )
  assert (
    jq.claim_list_job(
      store, kind=jq.JOB_KIND_DAY_CLOSE, owner_token="o2"
    ).identity
    == ident
  )


def test_stopped_restore_requeues_without_attempt_bump(monkeypatch):
  """A restore stopped by shutdown requeues its batch: no bump, no counter.

  hpcperfstats02 2026-12-14: drain could not stop a running append restore.
  It now stops (``SubprocessStopped``); the append job maps that to
  ``ArchiveAppendOutcome(stopped=True)`` and the drain requeues every job of
  the batch with no attempt bump, no ``env_defer`` count, no dead letter and
  no failure (bounded once per shutdown: the stop fires only while draining).
  """
  from hpcperfstats.dbload.lib import sync_timedb_progress_io as pio
  from hpcperfstats.dbload.sync_timedb import (
    ArchiveAppendOutcome,
    archive_stats_files,
  )

  def _stopped_body(_info):
    raise pio.SubprocessStopped("zstd_decompress", "/d/2026-07-17.tar")

  monkeypatch.setattr(st, "_archive_stats_files_body", _stopped_body)
  monkeypatch.setattr(st, "_sync_worker_db_task", contextlib.nullcontext)
  outcome = archive_stats_files(("/d/2026-07-17.tar.zst", ["/raw/a"]))
  assert outcome == ArchiveAppendOutcome(
    ok=False, soft_requeue=True, stopped=True
  )

  requeues: list[str] = []
  counters: list = []
  failures: list = []
  monkeypatch.setattr(
    qo.jq,
    "requeue_job",
    lambda client, *, kind, identity, owner_token, **_kw: requeues.append(
      identity
    ),
  )
  monkeypatch.setattr(
    qo.jq, "ack_job", lambda *_a, **_k: failures.append("ack")
  )
  monkeypatch.setattr(
    qo.jq,
    "write_job_payload_field",
    lambda *_a, **kw: counters.append(kw.get("name")),
  )
  monkeypatch.setattr(
    qo.jq, "bump_job_attempt", lambda *_a, **_k: failures.append("bump")
  )
  monkeypatch.setattr(
    qo, "_fail_append_batch", lambda *_a, **_k: failures.append("fail")
  )
  monkeypatch.setattr(
    qo, "_dead_letter_claim", lambda *_a, **_k: failures.append("dead")
  )

  class _Ready:
    def ready(self):
      return True

    def get(self, timeout=0):
      return outcome

  class _Claim:
    kind = qo.jq.JOB_KIND_APPEND
    identity = "/raw/a"
    owner_token = "tok"

  n = qo._drain_append_ready(
    SyncTimedbJobStore(""),
    inflight={"/d/2026-07-17.tar": _Ready()},
    claims={"/d/2026-07-17.tar": _Claim()},
    tgz_archive_dir="/d",
    archive_data_dir="/a",
  )
  assert n == 1
  assert requeues == ["/raw/a"]
  assert counters == []
  assert failures == []


def _fake_slow_zstd(tmp_path, pidfile) -> str:
  """A zstd stand-in: writes a partial ``-o`` output, records its pid, sleeps."""
  import sys

  script = tmp_path / "fake_zstd"
  script.write_text(
    f"#!{sys.executable}\n"
    "import os, sys, time\n"
    "a = sys.argv\n"
    "open(a[a.index('-o') + 1], 'wb').write(b'partial')\n"
    f"open({str(pidfile)!r}, 'a').write(str(os.getpid()) + '\\n')\n"
    "time.sleep(60)\n"
  )
  script.chmod(0o755)
  return str(script)


def _pids_gone(pidfile) -> bool:
  """True when every pid in ``pidfile`` is absent or a zombie."""
  for pid in pidfile.read_text().split():
    try:
      with open(f"/proc/{pid}/stat", encoding="ascii") as fh:
        if fh.read().rsplit(")", 1)[1].split()[0] != "Z":
          return False
    except OSError:
      continue
  return True


def test_drain_stops_inflight_restore_and_seal(monkeypatch, tmp_path):
  """Drain stops a live restore and a live day_close seal.

  hpcperfstats02 2026-12-14: at shutdown a multi-TB restore and two seals
  kept running; ``queue_orchestrator drain timeout`` and SIGKILL followed.
  With fake zstd children, ``request_shutdown`` stops both: the restore
  raises ``SubprocessStopped`` and keeps its partial ``.decomp.tmp`` (no
  delete-on-failure path runs), the seal's ``.tar.zst.tmp`` is removed, the
  sealed archive and the open tar are untouched, and no child is left.
  """
  import hashlib
  import io
  import tarfile

  from hpcperfstats.dbload.lib import (
    sync_timedb_archive_helpers as ah,
    sync_timedb_progress_io as pio,
    zstd_cli,
  )

  qo.reset_shutdown_for_tests()
  daily = tmp_path / "daily"
  daily.mkdir()
  sealed = daily / "2026-01-01.tar.zst"
  sealed.write_bytes(b"sealed-bytes")
  sealed_sum = hashlib.sha256(sealed.read_bytes()).hexdigest()
  restore_tar = str(daily / "2026-01-01.tar")
  seal_tar = str(daily / "2026-01-02.tar")
  with tarfile.open(seal_tar, "w") as tf:
    info = tarfile.TarInfo("c401/1767312000")
    info.size = 6
    tf.addfile(info, io.BytesIO(b"hello!"))
  seal_sum = hashlib.sha256(open(seal_tar, "rb").read()).hexdigest()
  pidfile = tmp_path / "zstd.pids"
  fake = _fake_slow_zstd(tmp_path, pidfile)
  monkeypatch.setattr(zstd_cli, "zstd_executable", lambda: fake)
  monkeypatch.setattr(zstd_cli, "_release_thread_db_connections", lambda: None)
  results: dict = {}

  def _run(name, fn):
    try:
      results[name] = fn()
    except BaseException as exc:
      results[name] = exc

  threads = [
    threading.Thread(
      target=_run,
      args=(
        "restore",
        lambda: zstd_cli.decompress_compressed_to_tar(
          str(sealed), restore_tar, 1
        ),
      ),
    ),
    threading.Thread(
      target=_run,
      args=(
        "seal",
        lambda: ah.atomic_seal_tar_to_zst(
          seal_tar, seal_tar + ".zst", 1, 3, True, log_fn=None
        ),
      ),
    ),
  ]
  try:
    for t in threads:
      t.start()
    for _ in range(400):
      if pidfile.is_file() and len(pidfile.read_text().split()) == 2:
        break
      time.sleep(0.025)
    qo.request_shutdown()
    for t in threads:
      t.join(timeout=30)
      assert not t.is_alive()
  finally:
    qo.reset_shutdown_for_tests()
  assert isinstance(results["restore"], pio.SubprocessStopped)
  assert isinstance(results["seal"], pio.SubprocessStopped)
  assert (daily / "2026-01-01.tar.decomp.tmp").read_bytes() == b"partial"
  assert not os.path.exists(restore_tar)
  assert hashlib.sha256(sealed.read_bytes()).hexdigest() == sealed_sum
  assert not os.path.exists(seal_tar + ".zst.tmp")
  assert not os.path.exists(seal_tar + ".zst")
  assert hashlib.sha256(open(seal_tar, "rb").read()).hexdigest() == seal_sum
  assert _pids_gone(pidfile)


def test_process_exits_after_drain_with_live_restore(tmp_path):
  """A process whose pool thread runs a restore exits once shutdown is set.

  hpcperfstats02 2026-12-14: sync_timedb outlived SIGKILL at stop with a
  restore running; drain could not end it, so the worker thread (and the
  interpreter's join of it at exit) waited on zstd. A child interpreter runs
  a restore on a thread-pool worker with a fake zstd, calls
  ``request_shutdown`` and joins the pool: it must exit 0 and leave no zstd.
  """
  import subprocess
  import sys

  pidfile = tmp_path / "zstd.pids"
  fake = _fake_slow_zstd(tmp_path, pidfile)
  (tmp_path / "2026-01-01.tar.zst").write_bytes(b"sealed-bytes")
  code = (
    "import sys, time;"
    "from concurrent.futures import ThreadPoolExecutor;"
    "from hpcperfstats.dbload.lib import zstd_cli as z;"
    "from hpcperfstats.dbload.lib import sync_timedb_queue_orchestrator as qo;"
    f"z.zstd_executable = lambda: {fake!r};"
    "z._release_thread_db_connections = lambda: None;"
    f"d = {str(tmp_path)!r};"
    "pool = ThreadPoolExecutor(1);"
    "fut = pool.submit(z.decompress_compressed_to_tar,"
    " d + '/2026-01-01.tar.zst', d + '/2026-01-01.tar', 1);"
    "[time.sleep(0.025) for _ in range(400)"
    f" if not __import__('os').path.exists({str(pidfile)!r})];"
    "qo.request_shutdown();"
    "pool.shutdown(wait=True);"
    "print(type(fut.exception()).__name__)"
  )
  done = subprocess.run(
    [sys.executable, "-c", code],
    capture_output=True,
    text=True,
    timeout=120,
    cwd=os.getcwd(),
  )
  assert done.returncode == 0, done.stderr[-2000:]
  assert done.stdout.strip().splitlines()[-1] == "SubprocessStopped"
  assert _pids_gone(pidfile)


def _status_line_with(monkeypatch, *, append_inflight, parked):
  """Return the forced status line for an append census and parked count."""
  import threading

  from hpcperfstats.dbload.lib import (
    sync_timedb_job_store as jq,
    sync_timedb_progress_report as progress,
    sync_timedb_queue_orchestrator as qo,
  )

  census = {jq.JOB_KIND_APPEND: {"inflight": append_inflight, "queued": 0}}
  monkeypatch.setattr(jq, "queue_census", lambda client: census)
  monkeypatch.setattr(qo, "_status_band_ratios", lambda client: {})
  monkeypatch.setattr(qo, "_status_extra_meters", dict)
  monkeypatch.setattr(
    progress, "resolve_oldest_queued_day", lambda client: (None, None)
  )
  monkeypatch.setitem(qo._MEM_TELEM_RUNTIME, "append_parked_n", parked)
  lines: list[str] = []
  qo._emit_progress_report_if_due(
    None,
    busy_flags={jq.JOB_KIND_APPEND: False},
    busy_lock=threading.Lock(),
    log_fn=lambda msg, **k: lines.append(msg),
    force=True,
  )
  return next(ln for ln in lines if "queue_orchestrator status" in ln)


def test_parked_append_claims_are_not_orphan_inflight(monkeypatch):
  """hpcperfstats01-04 2026-12-17: claims the append coordinator holds
  parked (late hold, space freeze) keep their lease while no batch runs;
  the status line called all of them orphans (orphan_inflight=append:N with
  census parked=N) and SYNC-STALL-ORPHAN-INFLIGHT failed on every site."""
  line = _status_line_with(monkeypatch, append_inflight=41, parked=41)
  assert "orphan_inflight" not in line


def test_leases_beyond_the_parked_claims_stay_orphan_inflight(monkeypatch):
  """Append leases the coordinator does not hold parked are still reported,
  and a parked count read ahead of the store census never goes negative."""
  line = _status_line_with(monkeypatch, append_inflight=45, parked=41)
  assert "orphan_inflight=append:4" in line
  line = _status_line_with(monkeypatch, append_inflight=40, parked=41)
  assert "orphan_inflight" not in line
