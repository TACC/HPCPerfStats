"""A full filesystem defers (``env:ENOSPC``); it never fails or dead-letters.

hpcperfstats02 2026-12-22 (build 8689d556): the daily-archive filesystem
filled. Day close logged hundreds of ``day_close error day= err=OSError`` and
``stage_exit stage=reconcile_merge result=fail reason=OSError`` (both bump
attempts toward the dead-letter cooldown), and the append worker turned the
clone append's ``OSError(ENOSPC)`` into a bare ``False`` that
``_fail_append_batch`` counted per tar until whole batches were dead-lettered
and, at terminal, quarantined as ``exhausted`` (never restored). The census
``total_dead_letter`` went 0 -> 1209 in about 19 h. A space errno (ENOSPC,
EDQUOT) is the environment's fault: day close yields ``env:ENOSPC`` (yield
backoff, no attempt bump) and an append batch takes the space-deferral path
(space park under pressure, else ``env_defer`` with an ``env:ENOSPC`` reason).
Other errnos (EIO) keep failing as before.
"""

from __future__ import annotations

import errno
import gzip
import io
import shutil
import tarfile
from concurrent.futures import Future
from types import SimpleNamespace

import pytest

import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as ah
import hpcperfstats.dbload.sync_timedb as st
from hpcperfstats.dbload.lib import (
  sync_timedb_job_reconstruct as jr,
  sync_timedb_job_store as jq,
  sync_timedb_queue_orchestrator as qo,
  sync_timedb_space_pressure as sp,
)
from hpcperfstats.dbload.lib.archive_compress import (
  daily_tar_path_from_compressed,
)
from hpcperfstats.dbload.lib.sync_timedb_job_store import SyncTimedbJobStore
from hpcperfstats.dbload.lib.sync_timedb_negative_states import (
  is_space_error,
)

_NOOP = lambda *a, **k: None  # noqa: E731


def _enospc() -> OSError:
  return OSError(errno.ENOSPC, "No space left on device")


def _eio() -> OSError:
  return OSError(errno.EIO, "Input/output error")


def test_is_space_error_follows_the_exception_chain():
  """ENOSPC / EDQUOT anywhere in the chain; never EIO or a plain error."""
  assert is_space_error(_enospc())
  assert is_space_error(OSError(errno.EDQUOT, "Disk quota exceeded"))
  assert not is_space_error(_eio())
  assert not is_space_error(ValueError("bad line"))
  assert not is_space_error(None)
  try:
    try:
      raise _enospc()
    except OSError as inner:
      raise RuntimeError("tar append failed") from inner
  except RuntimeError as exc:
    assert is_space_error(exc)
  try:
    try:
      raise _enospc()
    except OSError:
      raise RuntimeError("cleanup after a full disk")  # noqa: B904
  except RuntimeError as exc:
    assert is_space_error(exc)
  try:
    try:
      raise _enospc()
    except OSError:
      raise RuntimeError("unrelated") from None
  except RuntimeError as exc:
    assert not is_space_error(exc)


def _day_close_env(tmp_path, monkeypatch, day, *, fail_stage, exc):
  """Day-close fixture whose ``fail_stage`` raises ``exc`` on every claim."""
  daily = tmp_path / "daily"
  daily.mkdir(exist_ok=True)
  (daily / f"{day}.tar").write_bytes(b"tar")
  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    qo, "_day_close_append_or_hot_active", lambda *a, **k: False
  )

  def _raise(*_a, **_k):
    raise exc

  reconciled = SimpleNamespace(
    reason="", success=True, action="noop", expected_members=None
  )
  monkeypatch.setattr(
    ah,
    "reconcile_open_tar_with_sealed_zst",
    _raise if fail_stage == "reconcile_merge" else lambda *a, **k: reconciled,
  )
  monkeypatch.setattr(
    ah,
    "dedupe_tar_keep_largest_file_per_member",
    _raise if fail_stage == "dedupe" else _NOOP,
  )
  monkeypatch.setattr(ah, "seal_dirty_daily_archives", _NOOP)

  class _Coord:
    def __init__(self, **_kw):
      pass

    def phase(self, _t):
      return "verification_complete"

    def run_pre_seal_verify_sync(self, _t, **_k):
      if fail_stage == "pre_seal_verify":
        raise exc
      return True

    def run_post_seal_verify_sync(self, _t):
      return False

    def apply_batch_delete(self, _t):
      if fail_stage == "raw_delete":
        raise exc
      return 0

    def has_closed_raw_on_disk(self, _t):
      return False

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  return daily


_STAGES = ("reconcile_merge", "dedupe", "pre_seal_verify", "raw_delete")


@pytest.mark.parametrize("stage", _STAGES)
def test_day_close_enospc_yields_and_never_dead_letters(
  tmp_path, monkeypatch, stage
):
  """Every claim yields env:ENOSPC; the drain never bumps or dead-letters."""
  monkeypatch.setattr(qo.cfg, "get_sync_noprogress_escalate_after", lambda: 2)
  day = "2020-01-14"
  daily = _day_close_env(
    tmp_path, monkeypatch, day, fail_stage=stage, exc=_enospc()
  )
  bumps = []
  monkeypatch.setattr(
    jq, "bump_job_attempt", lambda *a, **k: bumps.append(1) or 1
  )
  monkeypatch.setattr(jq, "requeue_job", _NOOP)
  ident = str(daily / f"{day}.tar")
  logs = []
  for _ in range(3 * jq.job_max_attempts()):
    out = qo._run_day_close_job(
      day,
      tgz_archive_dir=str(daily),
      archive_data_dir=str(tmp_path),
      log_fn=lambda msg, **_k: logs.append(str(msg)),
    )
    assert out == "yielded"
    fut: Future = Future()
    fut.set_result(out)
    qo._drain_day_close_ready(
      SyncTimedbJobStore(""),
      inflight={ident: fut},
      leases={
        ident: jq.ClaimedJob(
          kind=jq.JOB_KIND_DAY_CLOSE,
          identity=ident,
          owner_token="n:h:b:1",
          deadline=1.0,
          score=0.0,
        )
      },
      archive_data_dir=str(tmp_path),
      log_fn=_NOOP,
    )
  assert bumps == []
  assert jq._dead_letter_index(str(tmp_path)) == {}
  assert any(
    f"stage={stage} result=yielded reason=env:ENOSPC" in m for m in logs
  ), logs
  assert not any(
    "reason=OSError" in m or "day_close error" in m for m in logs
  ), logs


@pytest.mark.parametrize("stage", _STAGES)
def test_day_close_eio_still_fails(tmp_path, monkeypatch, stage):
  """EIO is not a space error: the stage fails and attempts are counted."""
  monkeypatch.setattr(qo.cfg, "get_sync_noprogress_escalate_after", lambda: 1)
  day = "2020-01-15"
  daily = _day_close_env(
    tmp_path, monkeypatch, day, fail_stage=stage, exc=_eio()
  )
  logs = []
  out = qo._run_day_close_job(
    day,
    tgz_archive_dir=str(daily),
    archive_data_dir=str(tmp_path),
    log_fn=lambda msg, **_k: logs.append(str(msg)),
  )
  assert out in ("error", "verify_failed")
  assert not any("reason=env:ENOSPC" in m for m in logs)


def _gz_only_day(tmp_path, monkeypatch, day="2020-02-11"):
  daily = tmp_path / "daily"
  daily.mkdir()
  buf = io.BytesIO()
  with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tf:
    info = tarfile.TarInfo("hpcperfstats/archive/c1/100")
    info.size = 3
    tf.addfile(info, io.BytesIO(b"abc"))
  gz = daily / f"{day}.tar.gz"
  gz.write_bytes(gzip.compress(buf.getvalue(), mtime=0))
  qo._LEGACY_GZ_NEGATIVE_CACHE.clear()
  qo._BOOT_FULL_DISCOVER_PENDING.clear()
  monkeypatch.setattr(
    qo, "_day_close_append_or_hot_active", lambda *a, **k: False
  )
  monkeypatch.setattr(qo.cfg, "get_archive_seal_parallel_workers", lambda: 2)
  monkeypatch.setattr(
    qo.cfg, "get_archive_keep_uncompressed_tar", lambda: False
  )
  monkeypatch.setattr(ah, "archive_space_admit", lambda *a, **k: True)
  return daily, gz, day


def _run_migrate(daily, day, logs):
  return qo._run_day_close_job(
    str(daily / f"{day}.tar"),
    tgz_archive_dir=str(daily),
    archive_data_dir=str(daily.parent),
    log_fn=lambda m, **k: logs.append(str(m)),
  )


@pytest.mark.parametrize("exc,want", [(_enospc, "yielded"), (_eio, "fail")])
def test_migrate_raw_oserror_space_yields(tmp_path, monkeypatch, exc, want):
  """An OSError leaving the migrate step: ENOSPC yields, EIO still fails."""
  daily, gz, day = _gz_only_day(tmp_path, monkeypatch)

  def _boom(*_a, **_k):
    raise exc()

  monkeypatch.setattr(ah, "migrate_one_daily_legacy_gz", _boom)
  logs = []
  out = _run_migrate(daily, day, logs)
  assert gz.exists()
  if want == "yielded":
    assert out == "yielded"
    assert any(
      "stage=migrate_legacy_gz result=yielded reason=env:ENOSPC" in m
      for m in logs
    ), logs
  else:
    assert out == "legacy_gz_fail"


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
@pytest.mark.parametrize("exc,want", [(_enospc, "yielded"), (_eio, "fail")])
def test_migrate_convert_step_space_error_yields(
  tmp_path, monkeypatch, exc, want
):
  """A convert step that hits ENOSPC yields; its temp goes, the gz stays."""
  daily, gz, day = _gz_only_day(tmp_path, monkeypatch)

  def _boom(*_a, **_k):
    raise exc()

  monkeypatch.setattr(ah, "stream_archive_member_digests", _boom)
  logs = []
  out = _run_migrate(daily, day, logs)
  assert gz.exists() and not list(daily.glob("*.tmp"))
  assert out == ("yielded" if want == "yielded" else "legacy_gz_fail")


def _empty_tar_batch(tmp_path, monkeypatch, exc):
  tmp_path.mkdir(exist_ok=True)
  archive_key = str(tmp_path / "2024-03-06.tar.zst")
  with tarfile.open(daily_tar_path_from_compressed(archive_key), "w"):
    pass
  raw = tmp_path / "1709209857"
  raw.write_text("1709209857 job2 cn002\n")
  monkeypatch.setattr(st, "log_print", _NOOP)
  monkeypatch.setattr(
    st, "filter_paths_head_ingested", lambda paths, **_: (list(paths), [])
  )
  monkeypatch.setattr(st, "verify_tar_archive_readable", lambda *_a, **_k: True)

  def _boom(*_a, **_k):
    raise exc

  monkeypatch.setattr(st, "_append_to_tar", _boom)
  ah.clear_mutable_tar_authority_members_cache()
  return st._archive_stats_files_body((archive_key, [str(raw)]))


def test_append_enospc_is_a_space_deferral_not_a_failed_batch(
  tmp_path, monkeypatch
):
  """The worker reports ENOSPC as a space soft requeue, EIO as False."""
  out = _empty_tar_batch(tmp_path, monkeypatch, _enospc())
  assert out is not False
  assert out.soft_requeue and out.space_deferred
  assert _empty_tar_batch(tmp_path / "x", monkeypatch, _eio()) is False


def _drain_failing_append(tmp_path, exc_or_result, rounds):
  """Drain ``rounds`` passes of one batch whose result is always the same."""

  class _Ready:
    def ready(self):
      return True

    def get(self, timeout=0):
      if isinstance(exc_or_result, BaseException):
        raise exc_or_result
      return exc_or_result

  client = SyncTimedbJobStore("")
  idents = [f"{tmp_path}/raw/h/{1792316014 + i}" for i in range(3)]
  for ident in idents:
    jq.enqueue_list_job(client, kind=jq.JOB_KIND_APPEND, identity=ident)
  tar = f"{tmp_path}/2026-10-18.tar"
  for _ in range(rounds):
    claims = [
      jq.claim_list_job(
        client,
        kind=jq.JOB_KIND_APPEND,
        owner_token=jq.make_lease_owner_token(),
      )
      for _ in idents
    ]
    claims = [c for c in claims if c is not None]
    if not claims:
      break
    qo._drain_append_ready(
      client,
      inflight={tar: _Ready()},
      claims={tar: claims},
      tgz_archive_dir=str(tmp_path),
      archive_data_dir=str(tmp_path),
      log_fn=_NOOP,
    )
  return jq._dead_letter_index(str(tmp_path))


@pytest.mark.parametrize("source", ["raise", "worker"])
def test_append_enospc_under_pressure_parks_never_terminal(
  tmp_path, monkeypatch, source
):
  """Repeated ENOSPC batches park as space entries; nothing is quarantined."""
  monkeypatch.setattr(sp, "under_pressure", lambda *_a, **_k: True)
  quarantined = []
  monkeypatch.setattr(
    qo,
    "_resolve_terminal_dead_letter",
    lambda *a, **k: quarantined.append(a),
  )
  result = (
    _enospc()
    if source == "raise"
    else st.ArchiveAppendOutcome(
      ok=False, soft_requeue=True, space_deferred=True
    )
  )
  index = _drain_failing_append(tmp_path, result, 5 * jq.job_max_attempts())
  assert quarantined == []
  assert index, "the batch parks"
  assert all(e.get("space") and not e["terminal"] for e in index.values())
  assert {e["reason"] for e in index.values()} == {sp.SPACE_DEFER_REASON}


def test_append_enospc_without_pressure_escalates_as_env_enospc(
  tmp_path, monkeypatch
):
  """Without pressure the env_defer bound escalates with an env reason."""
  monkeypatch.setattr(sp, "under_pressure", lambda *_a, **_k: False)
  monkeypatch.setattr(qo.cfg, "get_sync_noprogress_escalate_after", lambda: 2)
  index = _drain_failing_append(tmp_path, _enospc(), 2)
  assert index
  assert {e["reason"] for e in index.values()} == {sp.SPACE_DEFER_REASON}
  assert all(e.get("env") and not e["terminal"] for e in index.values())


def test_append_eio_still_counts_the_batch_failure(tmp_path, monkeypatch):
  """EIO keeps the DE-18 per-tar batch accounting."""
  seen = []
  monkeypatch.setattr(
    qo, "_fail_append_batch", lambda *a, **k: seen.append(k["reason"])
  )
  _drain_failing_append(tmp_path, _eio(), 1)
  assert seen == ["append_failed:OSError"]
