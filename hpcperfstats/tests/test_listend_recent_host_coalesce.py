"""listend coalesces ``recent_host`` Valkey writes per host.

Every archived message asks for a ``recent_host:<fqdn>`` SET. One writer
thread does one SET per queued item, so on a busy site a per-message queue
fell tens of thousands of items behind and dropped on ``queue.Full``. The
queue holds at most one pending ``recent_host`` item per host; the SET
carries the newest message timestamp of that host.
"""

import queue
import threading
import time

import hpcperfstats.listend as ld


class _SlowValkey:
  """Records each SET after a short sleep, like a loaded Valkey."""

  def __init__(self) -> None:
    self.sets: list[tuple[str, str]] = []

  def set(self, key, value, ex=None):
    time.sleep(0.002)
    self.sets.append((key, value))


def _isolate(monkeypatch, maxsize: int = 100000) -> queue.Queue:
  q = queue.Queue(maxsize=maxsize)
  monkeypatch.setattr(ld, "_recent_host_queue", q)
  monkeypatch.setattr(ld, "_recent_host_pending", {}, raising=False)
  return q


def test_recent_host_backlog_is_one_item_per_host(monkeypatch):
  q = _isolate(monkeypatch)
  client = _SlowValkey()
  monkeypatch.setattr(ld, "_get_recent_host_valkey_client", lambda: client)
  clock = [1_700_000_000.0]
  monkeypatch.setattr(ld.time, "time", lambda: clock[0])
  hosts = [f"c{i:03d}.example.org" for i in range(10)]
  drops0 = ld._listend_totals["valkey_drop"]
  ld._recent_host_worker_stop_event.clear()
  worker = threading.Thread(target=ld._recent_host_worker, daemon=True)
  worker.start()
  max_depth = 0
  newest: dict[str, int] = {}
  try:
    for n in range(2000):
      clock[0] += 1
      host = hosts[n % len(hosts)]
      ld._enqueue_recent_host_update(host)
      newest[host] = int(clock[0])
      max_depth = max(max_depth, q.qsize())
    q.join()
  finally:
    ld._recent_host_worker_stop_event.set()
    worker.join(timeout=5)
    ld._recent_host_worker_stop_event.clear()
  assert max_depth <= len(hosts)
  assert ld._listend_totals["valkey_drop"] == drops0
  final = {}
  for key, value in client.sets:
    final[key] = value
  assert final == {f"recent_host:{h}": str(ts) for h, ts in newest.items()}
  assert len(client.sets) < 2000


def test_recent_host_full_queue_drop_does_not_strand_the_host(monkeypatch):
  q = _isolate(monkeypatch, maxsize=1)
  drops0 = ld._listend_totals["valkey_drop"]
  ld._enqueue_recent_host_update("a.example.org")
  ld._enqueue_recent_host_update("b.example.org")
  assert ld._listend_totals["valkey_drop"] == drops0 + 1
  assert q.get_nowait() == "a.example.org"
  ld._enqueue_recent_host_update("b.example.org")
  assert q.get_nowait() == "b.example.org"
