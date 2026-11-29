"""JobTableHandoff bounds parked frames by bytes, not only by count.

Regression for hpcperfstats04 2026-11-02: the barrier batch path ran metrics
for a 169-job batch before its prewarm, every decoded table waited in
``HANDOFF`` (count cap 256 only), anon RSS reached 219 GB and the pipeline
cgroup OOM-killed update_metrics.
"""

import numpy as np

from hpcperfstats.analysis.metrics.lib.columnar.job_table import (
  HANDOFF,
  JobTableHandoff,
)
from hpcperfstats.analysis.metrics.tests.columnar_testing import (
  table_from_records,
)


def _table(jid, n_rows):
  rows = [
    (1_000_000 * (i + 1), "h1", "host_cpu", "user", None, float(i), 0.0, 0.0)
    for i in range(n_rows)
  ]
  return table_from_records(rows, jid=jid)


def _arrays_bytes(obj):
  return sum(v.nbytes for v in vars(obj).values() if isinstance(v, np.ndarray))


def _frame_bytes(table):
  return _arrays_bytes(table.frame) + _arrays_bytes(table.index)


def test_handoff_evicts_oldest_past_byte_cap():
  one = _frame_bytes(_table("a", 100))
  h = JobTableHandoff(max_entries=256, max_bytes=int(one * 2.5))
  for jid in ("a", "b", "c", "d"):
    h.put(_table(jid, 100))
  assert h.pop("a") is None
  assert h.pop("b") is None
  assert h.pop("c").jid == "c"
  assert h.pop("d").jid == "d"
  assert h._total_bytes == 0


def test_handoff_does_not_keep_a_table_larger_than_the_cap():
  h = JobTableHandoff(max_bytes=1)
  h.put(_table("big", 50))
  assert h.pop("big") is None
  assert h._total_bytes == 0 and not h._tables


def test_handoff_replace_and_discard_keep_byte_total_exact():
  h = JobTableHandoff()
  h.put(_table("x", 10))
  h.put(_table("x", 40))
  assert h._total_bytes == _frame_bytes(_table("x", 40))
  h.put(_table("y", 5))
  h.discard("x")
  assert h._total_bytes == _frame_bytes(_table("y", 5))
  assert h.pop("y").jid == "y"
  assert h._total_bytes == 0


def test_handoff_count_cap_still_applies():
  h = JobTableHandoff(max_entries=2)
  for jid in ("a", "b", "c"):
    h.put(_table(jid, 3))
  assert h.pop("a") is None
  assert sorted(h._tables) == ["b", "c"]


def test_process_handoff_has_a_byte_cap_below_node_memory():
  assert 0 < HANDOFF.max_bytes <= 32 << 30


def test_handoff_put_counts_frame_index_bytes():
  """Regression (hs04 OOM, 2026-11-21): ``put`` sized a table by its frame
  arrays only, so the FrameIndex copies (``owned``, time index, ...) were
  parked in the handoff uncounted against the byte cap.
  """
  t = _table("x", 1000)
  index_bytes = _arrays_bytes(t.index)
  assert index_bytes > 0
  h = JobTableHandoff()
  h.put(t)
  assert h._total_bytes == _arrays_bytes(t.frame) + index_bytes


def test_handoff_size_and_total_bytes_peek_without_taking():
  """Admission reads a finished job's frame rows and largest pivot grid from
  the handoff (its measured cost) without taking the table the prewarm
  still needs."""
  h = JobTableHandoff()
  t = _table("x", 25)
  h.put(t)
  assert h.total_bytes() == _frame_bytes(t)
  # 25 owned sample times on one host x 1 event x float64 x (value, arc).
  assert h.size("x") == (25, 25 * 1 * 8 * 2)
  assert h.size("missing") == (0, 0)
  assert h.pop("x") is t
  assert h.size("x") == (0, 0) and h.total_bytes() == 0


def _offset_hosts_table(jid, n_hosts, n_samples):
  """Hosts sampling every 60 s at distinct offsets (no shared tick), two
  events per sample."""
  rows = [
    (
      1_000_000 * (60 * k + h + 1),
      f"h{h}",
      "host_cpu",
      ev,
      None,
      float(k),
      0.0,
      0.0,
    )
    for h in range(n_hosts)
    for k in range(n_samples)
    for ev in ("user", "system")
  ]
  return table_from_records(rows, jid=jid)


def test_handoff_size_grid_is_linear_in_hosts_for_offset_samples():
  """Per-host pivots hold one row per (host, sample time) pair, so hosts at
  unaligned offsets cost hosts x samples, not hosts x the union axis
  (hosts squared): doubling hosts doubles the reported grid bytes."""
  h = JobTableHandoff()
  h.put(_offset_hosts_table("four", 4, 10))
  h.put(_offset_hosts_table("eight", 8, 10))
  four, eight = h.size("four")[1], h.size("eight")[1]
  assert four == 4 * 10 * 2 * 8 * 2
  assert eight == 2 * four
