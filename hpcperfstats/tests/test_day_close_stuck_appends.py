"""Clone appends keep flowing near a full disk, oldest day first.

A reflink probe that hits ENOSPC says nothing about whether the filesystem
can reflink. Reading it as "cannot" turned every append after a restart on a
full disk into a copy append that parked, so no day could finish and seal.
"""

from __future__ import annotations

import errno
from unittest import mock

import pytest

from hpcperfstats.dbload.lib import (
  sync_timedb_job_store as jq,
  sync_timedb_space_pressure as sp,
  sync_timedb_tar_clone_append as tca,
)

OLD_DAY_EPOCH = 1784549600
NEW_DAY_EPOCH = 1785500000


@pytest.fixture(autouse=True)
def _fresh_probe_cache(monkeypatch):
  monkeypatch.setattr(tca, "_CLONE_CAPABLE", {})
  monkeypatch.setattr(tca, "_PROBE_UNKNOWN_LOG_STATE", {})


def _clone_error(err):
  return mock.patch.object(tca, "_clone_range", side_effect=OSError(err, "x"))


@pytest.mark.parametrize("err", [errno.ENOSPC, errno.EDQUOT])
def test_full_disk_probe_keeps_the_clone_route(tmp_path, err):
  tar = str(tmp_path / "2026-07-31.tar")
  with _clone_error(err):
    assert tca.clone_capable(tar) is True
  assert tca._CLONE_CAPABLE == {}, "an unknown answer must not be cached"


@pytest.mark.parametrize("err", [errno.EMFILE, errno.EIO])
def test_other_unknown_probe_errors_stay_uncached_false(tmp_path, err):
  tar = str(tmp_path / "2026-07-31.tar")
  with mock.patch.object(tca.os, "open", side_effect=OSError(err, "x")):
    assert tca.clone_capable(tar) is False
  assert tca._CLONE_CAPABLE == {}


def test_known_not_reflink_stays_false_on_a_full_disk(tmp_path):
  tar = str(tmp_path / "2026-07-31.tar")
  with _clone_error(errno.EOPNOTSUPP):
    assert tca.clone_capable(tar) is False
  with _clone_error(errno.ENOSPC):
    assert tca.clone_capable(tar) is False


def _park(root, epoch, now):
  jq.upsert_queue_dead_letter(
    root,
    kind=jq.JOB_KIND_APPEND,
    identity=f"/a/c101/{epoch}",
    attempt=0,
    reason=sp.SPACE_DEFER_REASON,
    space=True,
    now=now,
  )


def test_space_parks_readmit_oldest_day_first(tmp_path, monkeypatch):
  """The newer day parked first; the oldest day must still come back first."""
  monkeypatch.setattr(sp, "under_pressure", lambda *_a: False)
  _park(str(tmp_path), NEW_DAY_EPOCH, 1000.0)
  _park(str(tmp_path), OLD_DAY_EPOCH, 1001.0)
  due = jq.due_dead_letter_readmissions(str(tmp_path), now=5000.0, limit=1)
  assert [e["identity"] for e in due] == [f"/a/c101/{OLD_DAY_EPOCH}"]


def test_space_parks_go_before_elapsed_cooldowns(tmp_path, monkeypatch):
  monkeypatch.setattr(sp, "under_pressure", lambda *_a: False)
  jq.upsert_queue_dead_letter(
    str(tmp_path),
    kind=jq.JOB_KIND_INGEST,
    identity=f"/a/c101/{OLD_DAY_EPOCH}",
    attempt=5,
    reason="boom",
    now=0.0,
  )
  _park(str(tmp_path), NEW_DAY_EPOCH, 90_000.0)
  due = jq.due_dead_letter_readmissions(str(tmp_path), now=100_000.0)
  assert [e["kind"] for e in due] == [jq.JOB_KIND_APPEND, jq.JOB_KIND_INGEST]
