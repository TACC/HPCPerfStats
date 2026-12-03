"""Ingest never spins on a day's append: probe first, park on the owner.

hpcperfstats03 2026-12-01: c642-002/1796184598 deferred 50 times in 12 s
(``transient defer open-tar repair during append inflight``) while the 98 s
append of 2026-12-01 ran, then ``noprogress escalate ... counter=env_defer
n=50`` dead-lettered it for 6 h; the readmitted raw ingested fine
(``db_skip``). The lookup deferred before it even probed a readable tar, and
the drain requeued it at the same hot score about every 100 ms, so the G1
bound counted polls instead of lack of owner progress. Readmitted queue dead
letters whose raw file is gone (1106 July raws on hpcperfstats03) were never
removed and inflated the census ``dead_letter=`` count.
"""

from __future__ import annotations

import tarfile

import pytest

import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
import hpcperfstats.dbload.lib.sync_timedb_archive_members_coord as coord
from hpcperfstats.dbload.lib import (
  sync_timedb_job_store as jq,
  sync_timedb_queue_orchestrator as qo,
)
from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
  SyncTimedbArchiveMembersStore,
  set_process_archive_members_store,
)

DAY = "2026-12-01"
MEMBER = "c642-002.vista.tacc.utexas.edu/1796184598"


@pytest.fixture
def members_store(tmp_path):
  """A real process members store rooted under ``tmp_path``."""
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "members_store"))
  set_process_archive_members_store(store)
  helpers.invalidate_mutable_tar_authority_members(
    str(tmp_path / "daily" / f"{DAY}.tar")
  )
  try:
    yield store
  finally:
    set_process_archive_members_store(None)


def _open_tar(tmp_path, *, truncate: bool = False) -> tuple[str, int]:
  """Write ``<daily>/DAY.tar`` holding ``MEMBER``; return canonical, size."""
  daily = tmp_path / "daily"
  daily.mkdir(exist_ok=True)
  inner = tmp_path / "raw.txt"
  inner.write_text("1796184598 job1 c642-002\n" + "x" * 4000)
  tar_path = daily / f"{DAY}.tar"
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(inner), arcname=MEMBER)
  if truncate:
    tar_path.write_bytes(tar_path.read_bytes()[:700])
  return str(daily / f"{DAY}.tar.zst"), inner.stat().st_size


def _spy_repairs(monkeypatch) -> list[str]:
  """Record every salvage / in-place repair / sealed restore call."""
  calls: list[str] = []
  for name in (
    "_salvage_open_tar_for_ensure",
    "repair_truncated_daily_tar_in_place",
    "replace_corrupt_tar_from_compressed_backup",
  ):
    monkeypatch.setattr(
      helpers,
      name,
      lambda *_a, _n=name, **_k: calls.append(_n) or None,
    )
  return calls


def test_readable_open_tar_answers_member_while_append_inflight(
  tmp_path, monkeypatch, members_store
):
  """A readable tar needs no repair: the lookup answers during an append."""
  canonical, size = _open_tar(tmp_path)
  repairs = _spy_repairs(monkeypatch)
  coord.set_archive_append_inflight(DAY)
  assert helpers.daily_archive_has_member_with_size(canonical, MEMBER, size)
  assert not helpers.daily_archive_has_member_with_size(
    canonical, MEMBER, size + 1
  )
  assert repairs == []


def test_corrupt_open_tar_defers_to_append_without_repair(
  tmp_path, monkeypatch, members_store
):
  """Corrupt tar + append in flight: owner defer, never a concurrent repair."""
  canonical, size = _open_tar(tmp_path, truncate=True)
  repairs = _spy_repairs(monkeypatch)
  coord.set_archive_append_inflight(DAY)
  with pytest.raises(coord.ArchiveOwnerDeferredError) as info:
    helpers.daily_archive_has_member_with_size(canonical, MEMBER, size)
  assert info.value.day_token == DAY
  assert isinstance(info.value, coord.ArchiveMembersStoreUnavailableError)
  assert repairs == []


def _raw(tmp_path, epoch: str = "1796184598"):
  """A closed raw file whose basename epoch resolves to ``DAY``."""
  host = tmp_path / "archive" / "c642-002.vista.tacc.utexas.edu"
  host.mkdir(parents=True, exist_ok=True)
  raw = host / epoch
  raw.write_text(f"{epoch} job1 c642-002\n")
  return str(raw)


class _Raises:
  """Ready async result whose ``get`` raises ``exc``."""

  def __init__(self, exc: BaseException) -> None:
    self.exc = exc

  def ready(self) -> bool:
    return True

  def get(self, timeout: float = 0) -> None:
    raise self.exc


def _claim(store, identity: str):
  """Claim ``identity`` from whichever ingest band holds it."""
  for band in ("hot", "catchup"):
    claims = jq.claim_ingest_jobs(
      store, band=band, owner_token="n:h:b:1", max_n=5
    )
    if claims:
      assert [c.identity for c in claims] == [identity]
      return claims[0]
  return None


def _drain(store, root: str, identity: str, exc: BaseException, logs) -> None:
  """Claim ``identity`` and drain one raising ingest result."""
  claim = _claim(store, identity)
  assert claim is not None, "the identity must be queued for this round"
  qo._drain_ingest_ready(
    store,
    inflight={identity: _Raises(exc)},
    claims={identity: claim},
    tgz_archive_dir=root,
    archive_data_dir=root,
    log_fn=lambda msg, **_k: logs.append(msg),
  )


def _queue(store, identity: str) -> None:
  """Queue ``identity`` as a catchup ingest job."""
  assert jq.zadd_ingest_job(store, identity=identity, score=1.0, over_cap=True)


def test_owner_defers_park_on_the_append_and_never_escalate(
  tmp_path, monkeypatch, members_store
):
  """60 owner defers across advancing appends: parked, never escalated."""
  monkeypatch.setattr(qo, "effective_remediation_mode", lambda: "apply")
  root = str(tmp_path)
  identity = _raw(tmp_path)
  store = jq.SyncTimedbJobStore("")
  requeues: list[str] = []
  real_requeue = jq.requeue_job
  monkeypatch.setattr(
    jq,
    "requeue_job",
    lambda *a, **k: requeues.append(k["identity"]) or real_requeue(*a, **k),
  )
  logs: list[str] = []
  _queue(store, identity)
  coord.set_archive_append_inflight(DAY)
  for _ in range(60):
    _drain(
      store,
      root,
      identity,
      coord.ArchiveOwnerDeferredError("append defer", day_token=DAY),
      logs,
    )
    entry = jq._dead_letter_index(root)[(jq.JOB_KIND_INGEST, identity)]
    assert entry["owner_day"] == DAY and not entry["terminal"]
    assert int(entry["cycle"]) == 0
    assert jq.dead_letter_blocked(root, kind="ingest", identity=identity)
    # Same append still running: no readmit, nothing queued, no spin.
    assert qo._readmit_due_dead_letters(store, root) == 0
    assert _claim(store, identity) is None
    # The append job finishes and the next one starts: the owner advanced.
    coord.clear_archive_append_inflight(DAY)
    coord.set_archive_append_inflight(DAY)
    assert qo._readmit_due_dead_letters(store, root) == 1
  assert requeues == []
  assert not any("noprogress escalate" in m for m in logs), logs


def test_owner_park_readmits_when_the_owner_finishes(
  tmp_path, monkeypatch, members_store
):
  """No live owner left: the park is readmitted on the next pass."""
  monkeypatch.setattr(qo, "effective_remediation_mode", lambda: "apply")
  root = str(tmp_path)
  identity = _raw(tmp_path)
  store = jq.SyncTimedbJobStore("")
  _queue(store, identity)
  coord.set_archive_append_inflight(DAY)
  _drain(
    store,
    root,
    identity,
    coord.ArchiveOwnerDeferredError("append defer", day_token=DAY),
    [],
  )
  assert qo._readmit_due_dead_letters(store, root) == 0
  coord.clear_archive_append_inflight(DAY)
  assert not jq.dead_letter_blocked(root, kind="ingest", identity=identity)
  assert qo._readmit_due_dead_letters(store, root) == 1
  assert _claim(store, identity) is not None


def test_owner_defer_without_a_live_owner_escalates_at_the_bound(
  tmp_path, monkeypatch, members_store
):
  """No owner holds the day: the G1 ``env_defer`` bound escalates as before."""
  from hpcperfstats.dbload.lib import conf_parser as cfg

  monkeypatch.setattr(cfg, "get_sync_noprogress_escalate_after", lambda: 5)
  root = str(tmp_path)
  identity = _raw(tmp_path)
  store = jq.SyncTimedbJobStore("")
  logs: list[str] = []
  _queue(store, identity)
  for _ in range(5):
    _drain(
      store,
      root,
      identity,
      coord.ArchiveOwnerDeferredError("append defer", day_token=DAY),
      logs,
    )
  entry = jq._dead_letter_index(root)[(jq.JOB_KIND_INGEST, identity)]
  assert entry["env"] and int(entry["cycle"]) == 1 and not entry["owner_day"]
  assert any(
    "noprogress escalate" in m and "counter=env_defer n=5" in m for m in logs
  ), logs


def test_owner_park_has_an_exit_entry():
  """G2: both park kinds name their exit."""
  from hpcperfstats.dbload.lib.sync_timedb_negative_states import (
    SYNC_TIMEDB_NEGATIVE_STATE_EXITS as table,
  )

  assert set(table["dead_letter_park"]) == {"space", "owner"}


def test_readmit_pass_drops_dead_letters_whose_raw_is_gone(
  tmp_path, monkeypatch
):
  """Readmitted entries for deleted raw go; entries for raw on disk stay."""
  monkeypatch.setattr(qo, "effective_remediation_mode", lambda: "apply")
  root = str(tmp_path)
  kept_raw = _raw(tmp_path, "1796184598")
  gone_raw = _raw(tmp_path, "1796184599")
  due_gone_raw = _raw(tmp_path, "1796184600")
  for raw in (kept_raw, gone_raw, due_gone_raw):
    jq.upsert_queue_dead_letter(
      root, kind="ingest", identity=raw, attempt=5, reason="x", now=100.0
    )
  jq.mark_dead_letters_readmitted(
    root, [("ingest", kept_raw), ("ingest", gone_raw)], now=1e12
  )
  jq.upsert_queue_dead_letter(
    root,
    kind="ingest",
    identity="/gone/terminal",
    attempt=5,
    reason="x",
    now=100.0,
  )
  terminal = jq._load_dead_letter_entries(root)
  for e in terminal:
    if e["identity"] == "/gone/terminal":
      e["terminal"] = True
  jq._save_dead_letter_entries(root, terminal)
  import os

  os.remove(gone_raw)
  os.remove(due_gone_raw)
  qo._readmit_due_dead_letters(jq.SyncTimedbJobStore(""), root)
  left = {e["identity"] for e in jq._load_dead_letter_entries(root)}
  assert left == {kept_raw, "/gone/terminal"}
