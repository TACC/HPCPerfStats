"""A refused seal says so: no refusal is recorded as ``sealed``.

``atomic_seal_tar_to_zst`` returned None for three refusals and the day close
read None as success, so the day logged ``seal result=ok`` and then failed the
post-seal parity on every claim. A full disk during the compress was a failed
seal, and during a restore a failed restore.
"""

from __future__ import annotations

import errno
import shutil
import subprocess

import pytest

import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
from hpcperfstats.dbload.lib import (
  sync_timedb_queue_orchestrator as qo,
  zstd_cli,
)
from hpcperfstats.dbload.lib.sync_timedb_negative_states import (
  is_space_error,
  negative_state_exit,
)
from hpcperfstats.tests.test_day_close_stuck_merge import _day, _write_tar
from hpcperfstats.tests.test_sync_timedb_queue_orchestrator import (
  _drain_one,
  _guard_day,
  _job,
)

pytestmark = pytest.mark.skipif(
  not shutil.which("zstd"), reason="zstd not on PATH"
)

ZSTD_FULL = (
  "zstd: error 70 : Write error : cannot write block : No space left on device"
)


def _superset_day(tmp_path):
  """The tar holds everything the zst does, plus one appended member."""
  return _day(tmp_path, [("h/a", b"a")], [("h/a", b"a"), ("h/b", b"b" * 5000)])


def _seal(tar, zst):
  return helpers.atomic_seal_tar_to_zst(
    str(tar), str(zst), 1, 3, keep_uncompressed_tar=True, log_fn=None
  )


def _exceeds(monkeypatch):
  real = helpers.sum_member_bytes
  monkeypatch.setattr(
    helpers,
    "sum_member_bytes",
    lambda members: real(members) + (0 if "h/b" in members else 10**9),
  )


def _unreadable(monkeypatch):
  monkeypatch.setattr(
    helpers, "verify_tar_archive_readable", lambda *_a, **_k: False
  )


def _transient(monkeypatch):
  monkeypatch.setattr(
    helpers,
    "_seal_skip_existing_zst_equivalent",
    lambda *_a, **_k: (False, None),
  )
  monkeypatch.setattr(
    helpers,
    "_scan_compressed_archive_members_and_readable",
    lambda _p: (False, {}),
  )
  monkeypatch.setattr(
    helpers, "probe_tar_archive_readability", lambda *_a, **_k: "transient"
  )


REFUSALS = {
  "zst_exceeds_tar": _exceeds,
  "tar_unreadable": _unreadable,
  "transient_zst_read": _transient,
}


@pytest.mark.parametrize("marker", REFUSALS)
def test_each_refusal_has_its_own_result(tmp_path, monkeypatch, marker):
  tar, zst = _superset_day(tmp_path)
  before = tar.read_bytes(), zst.read_bytes()
  REFUSALS[marker](monkeypatch)
  assert _seal(tar, zst) == marker
  assert (tar.read_bytes(), zst.read_bytes()) == before


def test_missing_tar_is_not_a_seal(tmp_path):
  tar, zst = _superset_day(tmp_path)
  tar.unlink()
  assert _seal(tar, zst) == "tar_missing"


def test_a_refusal_reaches_the_caller_and_is_not_a_failed_seal(
  tmp_path, monkeypatch
):
  tar, _zst = _superset_day(tmp_path)
  _exceeds(monkeypatch)
  refused = {}
  failed = helpers.seal_dirty_daily_archives(
    str(tmp_path),
    local_tz=None,
    zstd_threads=1,
    compress_level=1,
    keep_uncompressed_tar=True,
    idle_seconds=0,
    seal_immediately_if_dirty=True,
    only_daily_tar_paths={str(tar)},
    log_fn=None,
    refused_out=refused,
  )
  assert failed == []
  assert refused == {str(tar): "zst_exceeds_tar"}


def _sealable_day(tmp_path, monkeypatch):
  """A day whose tar covers its zst, so the job reaches the seal."""
  qo._SEAL_GUARD_MERGE_DUE.clear()
  daily, tar, _calls = _guard_day(tmp_path, monkeypatch)
  _write_tar(tar, [("h/a", b"a"), ("h/z", b"z"), ("h/b", b"b" * 50)])
  helpers.invalidate_mutable_tar_authority_members(str(tar))
  return daily, tar


def _seal_exits(lines):
  return [ln for ln in lines if "stage_exit" in ln and "stage=seal" in ln]


@pytest.mark.parametrize(
  "marker,outcome,line",
  [
    ("zst_exceeds_tar", "seal_refused", "result=fail reason=zst_exceeds_tar"),
    (
      "transient_zst_read",
      "seal_transient_read",
      "result=yielded reason=transient_zst",
    ),
    ("tar_missing", "yielded", "result=yielded reason=tar_missing"),
  ],
)
def test_day_close_reports_the_refusal(
  tmp_path, monkeypatch, marker, outcome, line
):
  daily, _tar = _sealable_day(tmp_path, monkeypatch)
  monkeypatch.setattr(
    helpers, "atomic_seal_tar_to_zst", lambda *_a, **_k: marker
  )
  lines = []
  assert _job(daily, tmp_path, lines) == outcome, lines
  exits = _seal_exits(lines)
  assert len(exits) == 1 and line in exits[0]
  assert not any("post_seal_verify" in ln for ln in lines)


@pytest.mark.parametrize(
  "ensure,outcome,line",
  [
    ({"readable": True}, "yielded", "result=yielded reason=tar_repaired"),
    (
      {
        "readable": False,
        "transient": True,
        "transient_reason": "env:ENOSPC",
      },
      "yielded",
      "result=yielded reason=env:ENOSPC",
    ),
    ({"readable": False}, "seal_refused", "result=fail reason=tar_unreadable"),
  ],
)
def test_unreadable_tar_takes_the_repair_path(
  tmp_path, monkeypatch, ensure, outcome, line
):
  daily, tar = _sealable_day(tmp_path, monkeypatch)
  monkeypatch.setattr(
    helpers, "atomic_seal_tar_to_zst", lambda *_a, **_k: "tar_unreadable"
  )
  repaired = []

  def repair(path, **_k):
    repaired.append(path)
    return helpers.OpenDailyTarEnsureResult(**ensure)

  monkeypatch.setattr(helpers, "ensure_open_daily_tar_readable", repair)
  lines = []
  assert _job(daily, tmp_path, lines) == outcome, lines
  assert repaired == [str(tar)]
  assert line in _seal_exits(lines)[0]


def test_seal_refused_backs_off_and_bumps(tmp_path, monkeypatch):
  seen, tracker, ident = _drain_one(tmp_path, monkeypatch, "seal_refused")
  assert seen == ["bump", "requeue"]
  assert tracker.yield_backoff_active(ident)
  assert (
    negative_state_exit("day_close_outcome", "seal_refused")
    == "yield_attempt_bump"
  )


def test_transient_zst_read_is_bounded_without_a_bump(tmp_path, monkeypatch):
  seen, tracker, ident = _drain_one(
    tmp_path, monkeypatch, "seal_transient_read"
  )
  assert seen == ["requeue"]
  assert tracker.yield_backoff_active(ident)
  assert (
    negative_state_exit("day_close_outcome", "seal_transient_read")
    == "env_requeue"
  )


def test_full_disk_during_the_post_seal_verify_yields(tmp_path, monkeypatch):
  daily, _tar = _sealable_day(tmp_path, monkeypatch)
  from hpcperfstats.dbload.lib import sync_timedb_day_raw_removal as drr

  def full(*_a):
    raise OSError(errno.ENOSPC, "full")

  monkeypatch.setattr(
    drr.DayRawRemovalCoordinator, "run_post_seal_verify_sync", full
  )
  lines = []
  assert _job(daily, tmp_path, lines) == "yielded", lines
  assert any(
    "stage=post_seal_verify result=yielded reason=env:ENOSPC" in ln
    for ln in lines
  )


def test_zstd_stderr_names_a_full_disk():
  exc = subprocess.CalledProcessError(70, ["zstd"], stderr=ZSTD_FULL)
  assert is_space_error(exc)
  exc = subprocess.CalledProcessError(1, ["zstd"], stderr="bad frame")
  assert not is_space_error(exc)


def test_full_disk_during_the_compress_yields(tmp_path, monkeypatch):
  daily, tar = _sealable_day(tmp_path, monkeypatch)
  zst = tar.with_name(tar.name + ".zst")
  before = zst.read_bytes()

  def full(*_a, **_k):
    raise subprocess.CalledProcessError(70, ["zstd"], stderr=ZSTD_FULL)

  monkeypatch.setattr(helpers, "zstd_compress_tar_to_file", full)
  lines = []
  assert _job(daily, tmp_path, lines) == "yielded", lines
  assert "result=yielded reason=env:ENOSPC" in _seal_exits(lines)[0]
  assert zst.read_bytes() == before


@pytest.mark.parametrize("space", [True, False])
def test_full_disk_during_a_restore_raises_and_drops_the_partial(
  tmp_path, monkeypatch, space
):
  tar, zst = _superset_day(tmp_path)
  tar.unlink()

  def fail(_src, out, *_a):
    with open(out, "wb") as fh:
      fh.write(b"partial")
    raise subprocess.CalledProcessError(
      70, ["zstd"], stderr=ZSTD_FULL if space else "bad frame"
    )

  monkeypatch.setattr(zstd_cli, "_decompress_to_path", fail)
  if space:
    with pytest.raises(OSError) as caught:
      helpers.ensure_daily_tar_restored_for_append(
        str(tar), 1, space_gate="off"
      )
    assert caught.value.errno == errno.ENOSPC
  else:
    assert not helpers.ensure_daily_tar_restored_for_append(
      str(tar), 1, space_gate="off"
    )
  assert zst.is_file() and not tar.exists()
  assert not list(tmp_path.glob("*.decomp.tmp"))


def test_repeated_post_seal_parity_failure_escalates(tmp_path, monkeypatch):
  """A parity that never passes consumes an attempt after the bound."""
  from hpcperfstats.dbload.lib import conf_parser as cfg

  monkeypatch.setattr(cfg, "get_sync_noprogress_escalate_after", lambda: 3)
  qo._DAY_CLOSE_STAGE_FAILS.clear()
  daily, _tar = _sealable_day(tmp_path, monkeypatch)
  coord = __import__(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal", fromlist=["x"]
  ).DayRawRemovalCoordinator
  monkeypatch.setattr(
    coord, "run_post_seal_verify_sync", lambda *_a: False, raising=True
  )
  outcomes = [_job(daily, tmp_path, []) for _ in range(3)]
  assert outcomes[:2] == ["incomplete_raw"] * 2
  assert outcomes[2] == "error"
