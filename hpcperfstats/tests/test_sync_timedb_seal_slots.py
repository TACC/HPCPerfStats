"""Seal slots go to the oldest waiting day (process-wide, in memory).

hpcperfstats02 2026-12-04: 2026-10-19 had 1507 verified raw files waiting on
a reseal and yielded ``seal_slot_busy`` 46 times while newer days kept taking
the two slots, because a freed slot went to whichever claim came first and a
yielded day sat in its 30-300 s backoff. A refused claim now records its day
as a waiter, and a free slot goes only to the oldest live waiter.
"""

from __future__ import annotations

import time
from concurrent.futures import Future, ThreadPoolExecutor

import pytest

from hpcperfstats.dbload.lib import (
  sync_timedb_archive_helpers as ah,
  sync_timedb_job_store as jq,
  sync_timedb_queue_orchestrator as qo,
)
from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
  JanitorDeferTracker,
)
from hpcperfstats.dbload.lib.sync_timedb_job_store import SyncTimedbJobStore


@pytest.fixture
def slots(tmp_path, monkeypatch):
  """Two slots, an empty registry, and one existing tar per day name."""
  monkeypatch.setattr(ah.cfg, "get_archive_seal_parallel_workers", lambda: 2)
  monkeypatch.setattr(ah, "_SEAL_SLOTS_HELD", set())
  monkeypatch.setattr(ah, "_SEAL_SLOT_WAITERS", {})
  lines: list[str] = []
  monkeypatch.setattr(ah, "log_print", lambda msg, **k: lines.append(msg))

  def tar(day: str) -> str:
    path = tmp_path / f"{day}.tar"
    path.write_bytes(b"")
    return str(path)

  tar.lines = lines
  return tar


def test_free_slot_goes_to_the_oldest_waiter(slots):
  """The 02 shape: 10-20 and 12-01 seal, 11-12 then 10-19 are refused; the
  first release goes to 10-19 even though 11-12 asks first."""
  held_a, held_b = slots("2026-10-20"), slots("2026-12-01")
  newer, oldest = slots("2026-11-12"), slots("2026-10-19")
  assert ah.try_claim_seal_slot(held_a)
  assert ah.try_claim_seal_slot(held_b)
  assert not ah.try_claim_seal_slot(newer)
  assert not ah.try_claim_seal_slot(oldest)
  ah.release_seal_slot(held_a)
  assert not ah.try_claim_seal_slot(newer)
  assert ah.try_claim_seal_slot(oldest)
  assert oldest not in ah._SEAL_SLOT_WAITERS
  ah.release_seal_slot(held_b)
  assert ah.try_claim_seal_slot(newer)
  assert not ah._SEAL_SLOT_WAITERS


def test_refusal_for_an_older_day_logs_once_per_pair(slots):
  """A newer day retrying while a free slot is reserved logs one line."""
  held = slots("2026-10-20")
  oldest, newer = slots("2026-10-19"), slots("2026-11-12")
  assert ah.try_claim_seal_slot(held)
  assert ah.try_claim_seal_slot(slots("2026-12-01"))
  assert not ah.try_claim_seal_slot(oldest)
  ah.release_seal_slot(held)
  for _ in range(20):
    assert not ah.try_claim_seal_slot(newer)
  reserved = [m for m in slots.lines if "seal_slot reserved_for=" in m]
  assert reserved == [
    f"INFO: seal_slot reserved_for=2026-10-19 refused={newer} waiters=2"
  ]


def test_holder_reclaims_its_slot_despite_older_waiters(slots):
  holder = slots("2026-11-12")
  assert ah.try_claim_seal_slot(holder)
  assert ah.try_claim_seal_slot(slots("2026-12-01"))
  assert not ah.try_claim_seal_slot(slots("2026-10-19"))
  assert ah.try_claim_seal_slot(holder)
  assert len(ah._SEAL_SLOTS_HELD) == 2


def test_claimant_older_than_every_waiter_takes_a_free_slot(slots):
  held = slots("2026-11-01")
  assert ah.try_claim_seal_slot(held)
  assert ah.try_claim_seal_slot(slots("2026-11-02"))
  newer = slots("2026-11-12")
  assert not ah.try_claim_seal_slot(newer)
  ah.release_seal_slot(held)
  assert ah.try_claim_seal_slot(slots("2026-10-01"))
  assert newer in ah._SEAL_SLOT_WAITERS


def test_waiter_whose_files_are_gone_does_not_block(slots, tmp_path):
  held = slots("2026-11-01")
  assert ah.try_claim_seal_slot(held)
  assert ah.try_claim_seal_slot(slots("2026-11-02"))
  gone = slots("2026-10-19")
  assert not ah.try_claim_seal_slot(gone)
  (tmp_path / "2026-10-19.tar").unlink()
  ah.release_seal_slot(held)
  assert ah.try_claim_seal_slot(slots("2026-11-12"))
  assert gone not in ah._SEAL_SLOT_WAITERS


def test_legacy_gz_day_without_a_tar_keeps_its_place(slots, tmp_path):
  """The migrate stage claims ``<day>.tar`` before that file exists."""
  held = slots("2026-11-01")
  assert ah.try_claim_seal_slot(held)
  assert ah.try_claim_seal_slot(slots("2026-11-02"))
  gz_day = str(tmp_path / "2026-10-19.tar")
  (tmp_path / "2026-10-19.tar.gz").write_bytes(b"")
  assert not ah.try_claim_seal_slot(gz_day)
  ah.release_seal_slot(held)
  assert not ah.try_claim_seal_slot(slots("2026-11-12"))
  assert ah.try_claim_seal_slot(gz_day)


def test_prefix_key_orders_by_its_archive_day(slots, tmp_path):
  """The DL-3 prefix worker claims ``<zst>#dl3_prefix``; it waits in day
  order like any day."""
  held = slots("2026-11-01")
  assert ah.try_claim_seal_slot(held)
  assert ah.try_claim_seal_slot(slots("2026-11-02"))
  zst = tmp_path / "2026-10-19.tar.zst"
  zst.write_bytes(b"")
  prefix = f"{zst}#dl3_prefix"
  assert not ah.try_claim_seal_slot(prefix)
  assert ah._SEAL_SLOT_WAITERS[prefix]["day"] == "2026-10-19"
  ah.release_seal_slot(held)
  assert not ah.try_claim_seal_slot(slots("2026-10-25"))
  assert ah.try_claim_seal_slot(prefix)


def test_waiter_leaves_only_when_its_claim_ends_without_a_new_refusal(slots):
  held = slots("2026-11-01")
  assert ah.try_claim_seal_slot(held)
  assert ah.try_claim_seal_slot(slots("2026-11-02"))
  claimed_at = time.monotonic()
  waiter = slots("2026-10-19")
  assert not ah.try_claim_seal_slot(waiter)
  ah.drop_seal_slot_waiter(waiter, refused_before=claimed_at)
  assert waiter in ah._SEAL_SLOT_WAITERS, "refused during this claim: kept"
  ah.drop_seal_slot_waiter(waiter, refused_before=time.monotonic())
  assert waiter not in ah._SEAL_SLOT_WAITERS


def test_waiters_have_no_age_expiry(slots):
  """No timer (sync-timedb-no-timers.md): a waiter refused long ago still
  holds its place until an event removes it."""
  held = slots("2026-11-01")
  assert ah.try_claim_seal_slot(held)
  assert ah.try_claim_seal_slot(slots("2026-11-02"))
  waiter = slots("2026-10-19")
  assert not ah.try_claim_seal_slot(waiter)
  ah._SEAL_SLOT_WAITERS[waiter]["refused_at"] = -1e12
  ah.release_seal_slot(held)
  assert not ah.try_claim_seal_slot(slots("2026-11-12"))
  assert ah.try_claim_seal_slot(waiter)


def test_census_token(slots):
  assert ah.seal_slot_census_token() == (
    "seal_slot_waiters=0 seal_slot_oldest_waiter=-"
  )
  assert ah.try_claim_seal_slot(slots("2026-11-01"))
  assert ah.try_claim_seal_slot(slots("2026-11-02"))
  assert not ah.try_claim_seal_slot(slots("2026-11-12"))
  assert not ah.try_claim_seal_slot(slots("2026-10-19"))
  assert ah.seal_slot_census_token() == (
    "seal_slot_waiters=2 seal_slot_oldest_waiter=2026-10-19"
  )
  assert "seal_slot_waiters=2" in qo._census_health_tokens("/nonexistent")


def _fill(store, tracker):
  with ThreadPoolExecutor(max_workers=1) as ex:
    inflight: dict[str, Future] = {}
    got = qo._fill_day_close_slots(
      store,
      executor=ex,
      inflight=inflight,
      leases={},
      tgz_archive_dir="/d",
      archive_data_dir="/a",
      defer_tracker=tracker,
    )
  return got, list(inflight)


def test_day_close_fill_runs_the_reserved_day_through_its_backoff(
  slots, monkeypatch
):
  """A release does not leave the slot idle for the oldest waiter's
  yield backoff: the fill claims it at once."""
  monkeypatch.setattr(qo, "_run_day_close_job", lambda *a, **k: "complete")
  monkeypatch.setattr(qo, "_day_close_held_for_discover", lambda _id: False)
  held = slots("2026-11-01")
  assert ah.try_claim_seal_slot(held)
  assert ah.try_claim_seal_slot(slots("2026-11-02"))
  oldest = slots("2026-10-19")
  assert not ah.try_claim_seal_slot(oldest)
  tracker = JanitorDeferTracker()
  tracker.record_yield_backoff(oldest)
  store = SyncTimedbJobStore("")
  store.enqueue_list(jq.JOB_KIND_DAY_CLOSE, oldest)
  assert _fill(store, tracker) == ((0, 1), []), "no free slot: backoff holds"
  ah.release_seal_slot(held)
  assert _fill(store, tracker) == ((1, 0), [oldest])


def _drain(store, identity, outcome, claimed_at):
  claim = jq.claim_list_job(
    store, kind=jq.JOB_KIND_DAY_CLOSE, owner_token=jq.make_lease_owner_token()
  )
  fut: Future = Future()
  fut.set_result(outcome)
  qo._DAY_CLOSE_CLAIMED_AT[identity] = claimed_at
  qo._drain_day_close_ready(
    store,
    inflight={identity: fut},
    leases={identity: claim},
    defer_tracker=JanitorDeferTracker(),
  )


@pytest.mark.parametrize("outcome", ["complete", "error", "yielded"])
def test_day_close_end_drops_a_waiter_not_refused_in_that_claim(slots, outcome):
  """A dead-lettered, finished, or otherwise-yielded day no longer blocks
  newer seals."""
  assert ah.try_claim_seal_slot(slots("2026-11-01"))
  assert ah.try_claim_seal_slot(slots("2026-11-02"))
  waiter = slots("2026-10-19")
  assert not ah.try_claim_seal_slot(waiter)
  store = SyncTimedbJobStore("")
  store.enqueue_list(jq.JOB_KIND_DAY_CLOSE, waiter)
  _drain(store, waiter, outcome, claimed_at=time.monotonic())
  assert waiter not in ah._SEAL_SLOT_WAITERS


def test_day_close_refused_in_its_claim_keeps_its_place(slots):
  assert ah.try_claim_seal_slot(slots("2026-11-01"))
  assert ah.try_claim_seal_slot(slots("2026-11-02"))
  waiter = slots("2026-10-19")
  claimed_at = time.monotonic()
  assert not ah.try_claim_seal_slot(waiter)
  store = SyncTimedbJobStore("")
  store.enqueue_list(jq.JOB_KIND_DAY_CLOSE, waiter)
  _drain(store, waiter, "yielded", claimed_at=claimed_at)
  assert waiter in ah._SEAL_SLOT_WAITERS
