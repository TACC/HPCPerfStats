"""GPU readers keep real values above 2**47; only exact DCGM blanks drop.

GB200 tensor work reaches about 1.5e15 FLOP/s per GPU and the cumulative
``gpu_flops`` counter passes 2**47 within minutes. Readers that treated
every value at or above ``DCGM_FP64_BLANK`` as a blank dropped those
samples, so the GPU GFLOP estimate and the GPU roofline read low or empty.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np

from hpcperfstats.analysis.metrics.lib import metrics
from hpcperfstats.analysis.metrics.tests.columnar_testing import (
  table_from_records,
)
from hpcperfstats.lib.dcgm_blank import DCGM_FP64_BLANK, DCGM_INT64_BLANK

_T0 = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
_TIMES = [_T0 + timedelta(minutes=i) for i in range(5)]
RATE = 1.5e15


def _rate_table(dev1_value: float = RATE):
  recs = [
    (t, "a", "nvidia_gpu", "gpu_flops_rate", dev, v, None, None)
    for t in _TIMES
    for dev, v in (("0", RATE), ("1", dev1_value))
  ]
  return table_from_records(recs)


def test_summed_gpu_flop_rate_keeps_gb200_values():
  agg = _rate_table().get_aggregate(
    "nvidia_gpu", "value", ["gpu_flops_rate"], 1.0, fill=False
  )
  assert agg.sum_val.tolist() == [2 * RATE] * len(_TIMES)


def test_summed_gpu_flop_rate_still_drops_blank_devices():
  agg = _rate_table(DCGM_FP64_BLANK + 2.0).get_aggregate(
    "nvidia_gpu", "value", ["gpu_flops_rate"], 1.0, fill=False
  )
  assert agg.sum_val.tolist() == [RATE] * len(_TIMES)


def test_gpu_gflop_estimate_integrates_gb200_rates():
  got = metrics._gpu_gflop_estimate(_rate_table())
  span_s = (_TIMES[-1] - _TIMES[0]).total_seconds()
  assert got == 2 * RATE * 1e-9 * span_s


def test_pivot_keeps_values_above_2_47():
  piv = _rate_table().index.metrics_pivot("nvidia_gpu", ["gpu_flops_rate"])
  assert set(np.asarray(piv["value"]).ravel().tolist()) == {RATE}


def test_counter_arc_above_2_47_kept_and_blank_delta_dropped():
  """``gpu_flops`` arc: a 1.5e15 FLOP/s rate counts; a step whose delta is
  an INT64 blank (2**63 as float64) does not."""
  recs = []
  for i, t in enumerate(_TIMES):
    delta = float(DCGM_INT64_BLANK) if i == 2 else RATE * 60.0
    arc = delta / 60.0
    value = 2.0**47 + 1e9 + i * RATE * 60.0
    recs.append((t, "a", "nvidia_gpu", "gpu_flops", "0", value, arc, delta))
  agg = table_from_records(recs).get_aggregate(
    "nvidia_gpu", "arc", ["gpu_flops"], 1.0, fill=False
  )
  got = dict(zip(agg.time_us.tolist(), agg.sum_val.tolist(), strict=True))
  assert sorted(set(got.values()) - {0.0}) == [RATE]
  assert len([v for v in got.values() if v == RATE]) == len(_TIMES) - 1


def _counter_table(bad_value: float, event: str = "gpu_flops"):
  """One GPU counter whose sample 2 reads ``bad_value``; its delta and arc
  are the garbage step from the previous reading (not themselves blanks)."""
  recs, prev = [], None
  for i, t in enumerate(_TIMES):
    value = bad_value if i == 2 else 2.0**47 + 1e9 + i * RATE * 60.0
    delta = RATE * 60.0 if prev is None else value - prev
    if i == 2:
      delta = 3.0 * DCGM_FP64_BLANK - 7.0e16
    recs.append((t, "a", "nvidia_gpu", event, "0", value, delta / 60, delta))
    prev = value
  return table_from_records(recs)


def test_counter_arc_drops_row_whose_raw_value_is_a_blank_sum():
  """A legacy blank sum in the counter reading (3 x 2**47 + 250) makes the
  step's arc garbage even though the arc is not itself a blank."""
  agg = _counter_table(3 * DCGM_FP64_BLANK + 250.0).get_aggregate(
    "nvidia_gpu", "arc", ["gpu_flops"], 1.0, fill=False
  )
  assert _TIMES[2].timestamp() * 1e6 not in agg.time_us.tolist()
  assert max(agg.sum_val.tolist()) <= RATE


def test_counter_arc_drops_row_whose_raw_value_ingest_nanned():
  """Ingest NaNs a blank reading after it computed the delta."""
  agg = _counter_table(float("nan")).get_aggregate(
    "nvidia_gpu", "arc", ["gpu_flops"], 1.0, fill=False
  )
  assert _TIMES[2].timestamp() * 1e6 not in agg.time_us.tolist()
  assert max(agg.sum_val.tolist()) <= RATE


def test_gpu_pcie_replays_drops_step_of_a_blank_counter_reading():
  table = _counter_table(
    2 * DCGM_FP64_BLANK + 3.0, event="gpu_pcie_replay_counter"
  )
  table.acct_host_list = ["a"]
  got = metrics._gpu_pcie_replays(table)
  # Sample 0 is the host's first; the steps into (2) and out of (3) the
  # blank reading are garbage; samples 1 and 4 count.
  assert got == 2 * RATE * 60.0
