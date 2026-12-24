"""Waits that had no bound: day counters, one seal worker, timeouts, discover."""

from __future__ import annotations

import shutil

import pytest

from hpcperfstats.dbload.lib import (
  sync_timedb_append_day_lists as adl,
  sync_timedb_job_store as jq,
  sync_timedb_queue_orchestrator as qo,
)
from hpcperfstats.dbload.lib.sync_timedb_job_store import SyncTimedbJobStore
from hpcperfstats.tests.test_sync_timedb_legacy_gz_migrate import (
  ROWS,
  _gz,
  _paths,
  _run,
  daily,  # noqa: F401 - fixture
)

RAW = "/a/c101/1784549600"
DAY = adl.remainder_day_for_identity(RAW)


@pytest.fixture(autouse=True)
def _clean_counters():
  adl.reset_day_remainder_for_tests()
  yield
  adl.reset_day_remainder_for_tests()


def test_leaked_day_counter_is_corrected_after_two_passes():
  """A lost decrement kept its day ``append_pending`` until a restart."""
  store = SyncTimedbJobStore("")
  adl.note_day_remainder("append", DAY, 3)
  assert adl.correct_day_remainders(store) == []
  assert adl.day_remainder("append", DAY) == 3, "one sighting may be a race"
  assert adl.correct_day_remainders(store) == [("append", DAY, 3, 0)]
  assert adl.day_remainder("append", DAY) == 0


def test_day_counter_that_moves_between_passes_is_left_alone():
  store = SyncTimedbJobStore("")
  adl.note_day_remainder("append", DAY, 3)
  adl.correct_day_remainders(store)
  adl.note_day_remainder("append", DAY, -1)
  assert adl.correct_day_remainders(store) == []
  assert adl.day_remainder("append", DAY) == 2


def test_recount_sees_queued_and_claimed_jobs():
  store = SyncTimedbJobStore("")
  jq.enqueue_list_job(store, kind=jq.JOB_KIND_APPEND, identity=RAW)
  jq.enqueue_list_job(store, kind=jq.JOB_KIND_APPEND, identity=RAW + "1")
  jq.claim_list_job(store, kind=jq.JOB_KIND_APPEND, owner_token="o")
  adl.note_day_remainder("append", DAY, 1)
  other = adl.remainder_day_for_identity(RAW + "1")
  adl.correct_day_remainders(store)
  assert adl.correct_day_remainders(store) == [("append", other, 0, 1)]
  assert adl.day_remainder("append", DAY) == 1


def test_idle_pass_recounts_and_logs_the_correction(monkeypatch):
  monkeypatch.setattr(
    qo, "correct_day_remainders", lambda _s: [("append", DAY, 3, 0)]
  )
  lines = []
  qo._correct_day_remainders(None, lambda m, **_k: lines.append(str(m)))
  assert lines == [
    f"WARN: queue_orchestrator day_remainder corrected day={DAY} kind=append "
    "was=3 now=0"
  ]
  import inspect

  assert "_correct_day_remainders(" in inspect.getsource(
    qo._idle_reconstruct_pass
  )


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_one_seal_worker_migrates_a_gz_day(daily, monkeypatch):  # noqa: F811
  _tar, gz, zst = _paths(daily)
  _gz(gz, ROWS)
  monkeypatch.setattr(qo.cfg, "get_archive_seal_parallel_workers", lambda: 1)
  lines = []
  assert _run(daily, lines) != "yielded", lines
  assert zst.exists() and not gz.exists()


def test_escaped_ingest_timeouts_reach_the_dead_letter(tmp_path, monkeypatch):
  """A timeout raised out of the worker was requeued forever, uncounted."""
  monkeypatch.setattr(jq, "job_max_attempts", lambda: 3)
  raw = tmp_path / "1784549600"
  raw.write_text("x")
  store = SyncTimedbJobStore("")
  exc = TimeoutError("stalled")
  exc.stage = "write"
  exc.elapsed_s = 1.0

  class _Result:
    def ready(self):
      return True

    def get(self, timeout=0):
      raise exc

  letters = []
  monkeypatch.setattr(
    qo,
    "_dead_letter_claim",
    lambda *_a, **k: letters.append(k["reason"]) or "dead_letter",
  )
  monkeypatch.setattr(jq, "requeue_job", lambda *_a, **_k: True)
  claim = jq.ClaimedJob(
    kind=jq.JOB_KIND_INGEST,
    identity=str(raw),
    owner_token="n:h:b:1",
    deadline=1.0,
    score=0.0,
  )
  for n in range(1, 4):
    qo._drain_ingest_ready(
      store,
      inflight={str(raw): _Result()},
      claims={str(raw): claim},
      tgz_archive_dir=str(tmp_path),
      archive_data_dir=str(tmp_path),
      log_fn=lambda *_a, **_k: None,
    )
    assert len(letters) == (1 if n == 3 else 0)
  assert letters[0].startswith("timeout:")


def test_forced_discover_clears_the_boot_flag_when_it_raises(monkeypatch):
  def boom(*_a, **_k):
    raise RuntimeError("walk failed")

  monkeypatch.setattr(qo, "_boot_stream_discover", boom)
  qo._BOOT_FULL_DISCOVER_PENDING.set()
  try:
    with pytest.raises(RuntimeError, match="walk failed"):
      qo._idle_reconstruct_pass(
        SyncTimedbJobStore(""),
        "/nope",
        tgz_archive_dir="/nope",
        force=True,
        mtime_days=None,
      )
    assert not qo._BOOT_FULL_DISCOVER_PENDING.is_set()
  finally:
    qo._BOOT_FULL_DISCOVER_PENDING.clear()
