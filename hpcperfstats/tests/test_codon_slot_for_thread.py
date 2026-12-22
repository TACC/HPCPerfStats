"""In-process Codon stripe slot choice spreads threads across every slot."""

from __future__ import annotations

import threading
from collections.abc import Iterator

import pytest

from hpcperfstats.dbload.lib import sync_timedb_codon_bridge as bridge


@pytest.fixture
def slot_pool_32() -> Iterator[None]:
  prev = bridge.codon_context_pool_size()
  bridge._configure_slot_pool(32)
  yield
  bridge._configure_slot_pool(prev)


def _run_in_threads(n: int, fn) -> list:
  results: list = [None] * n
  barrier = threading.Barrier(n)

  def body(i: int) -> None:
    barrier.wait()
    results[i] = fn()
    barrier.wait()

  threads = [threading.Thread(target=body, args=(i,)) for i in range(n)]
  for t in threads:
    t.start()
  for t in threads:
    t.join()
  return results


@pytest.mark.usefixtures("slot_pool_32")
def test_slot_for_thread_spreads_threads_across_all_slots() -> None:
  pairs = _run_in_threads(
    32, lambda: (bridge._slot_for_thread(), bridge._slot_for_thread())
  )
  assert all(first == second for first, second in pairs)
  assert len({first for first, _ in pairs}) == 32


@pytest.mark.usefixtures("slot_pool_32")
def test_slot_for_thread_honors_sticky_slot() -> None:
  def bound() -> int:
    bridge.bind_codon_worker_slot(37)
    return bridge._slot_for_thread()

  assert _run_in_threads(1, bound) == [5]
