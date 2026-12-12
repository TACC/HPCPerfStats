"""CPython ingest keeps NVIDIA values above 2**47 that are not DCGM blanks.

A ``>= 2**47`` cutoff NaN'd GB200 ``gpu_flops_rate`` (about 1.5e15 FLOP/s
per GPU) and the cumulative ``gpu_flops`` counter at collapse, so host_data
stored NULL. Blank detection is the exact sentinel family
(``hpcperfstats.lib.dcgm_blank``) on every collapse path.

A blank reading also opens no counter delta: the step out of an INT64 blank
was stored as a fake wrap of about 2**63, and a blank DCGM CPU power gauge
socket as a delta of about 1.4e14.
"""

from __future__ import annotations

import math
from unittest import mock

import numpy as np
import pandas as pd
import pytest

from hpcperfstats.dbload.lib import sync_timedb_parsing as stp
from hpcperfstats.dbload.lib.sync_timedb_parsing import (
  _COLLAPSE_GROUP_COLS_WITH_DEV,
  _apply_counter_deltas,
  _cluster_mean_sum_sorted,
  _collapse_nvidia_gpu_vectorized,
  _nvidia_nan_out_dcgm_blanks,
  compute_deltas_and_arc,
)
from hpcperfstats.lib.dcgm_blank import DCGM_FP64_BLANK, DCGM_INT64_BLANK

REAL = [1.5e15, 2.0**47 + 1e9, DCGM_FP64_BLANK + 2e6, 4.2e14, 3.0e17]
BLANKS = [
  DCGM_FP64_BLANK,
  DCGM_FP64_BLANK + 1.0,
  DCGM_FP64_BLANK + 2.0,
  DCGM_FP64_BLANK + 3.0,
  float(DCGM_INT64_BLANK),
  float(DCGM_INT64_BLANK + 3),
  3 * DCGM_FP64_BLANK + 250.0,  # legacy node sum: 3 blanks + 250 W
  4 * DCGM_FP64_BLANK + 1.0,
]


def _rows(event: str, values: list[float], *, same_dev: bool = False):
  return pd.DataFrame(
    [
      {
        "host": "h",
        "type": "nvidia_gpu",
        "dev": "0" if same_dev else str(i),
        "event": event,
        "unit": "#",
        "time": 100.0,
        "value": v,
        "delta": 1.0,
      }
      for i, v in enumerate(values)
    ]
  )


def test_nan_out_keeps_real_values_and_drops_every_blank_member():
  out = _nvidia_nan_out_dcgm_blanks(_rows("gpu_flops_rate", REAL + BLANKS))
  vals = out["value"].tolist()
  assert vals[: len(REAL)] == REAL
  assert all(pd.isna(v) for v in vals[len(REAL) :])


@pytest.mark.parametrize("event", ["gpu_flops_rate", "gpu_flops"])
def test_unique_key_collapse_keeps_gb200_flop_values(event):
  df = _rows(event, REAL + BLANKS)
  out = _collapse_nvidia_gpu_vectorized(df, _COLLAPSE_GROUP_COLS_WITH_DEV)
  by_dev = {str(r["dev"]): r["value"] for _, r in out.iterrows()}
  for i, v in enumerate(REAL):
    assert float(by_dev[str(i)]) == v
  for i in range(len(REAL), len(REAL) + len(BLANKS)):
    assert pd.isna(by_dev[str(i)])


def test_duplicate_key_sum_collapse_keeps_value_above_2_47():
  """Two copies of one device reading (shared-node payloads) take the max."""
  df = _rows("gpu_flops_rate", [1.5e15, 1.5e15, DCGM_FP64_BLANK], same_dev=True)
  out = _collapse_nvidia_gpu_vectorized(df, _COLLAPSE_GROUP_COLS_WITH_DEV)
  assert out["value"].tolist() == [1.5e15]


def test_or_collapse_drops_blanks_only():
  df = _rows("clocks_event_reasons", [5.0, float(DCGM_INT64_BLANK), 2.0])
  df["dev"] = "0"
  out = _collapse_nvidia_gpu_vectorized(df, _COLLAPSE_GROUP_COLS_WITH_DEV)
  assert out["value"].tolist() == [7.0]


def test_cluster_mean_drops_blank_members_but_not_large_real_values():
  assert _cluster_mean_sum_sorted([100.0, DCGM_FP64_BLANK + 2.0], 1.0) == 100.0
  got = _cluster_mean_sum_sorted([100.0, DCGM_FP64_BLANK + 1e9], 1.0)
  assert got == 100.0 + DCGM_FP64_BLANK + 1e9


I64 = float(DCGM_INT64_BLANK)
POWER = {"typ": "host_cpu_hw", "event": "dcgm_cpu_power_util_w"}


def _series(
  values: list[float],
  *,
  typ: str = "nvidia_gpu",
  event: str = "gpu_flops",
  dev: str = "0",
  t0: float = 100.0,
) -> pd.DataFrame:
  """One counter's readings, 10 s apart, in the raw pre-delta frame shape."""
  n = len(values)
  return pd.DataFrame(
    {
      "time": [t0 + 10.0 * i for i in range(n)],
      "host": ["h"] * n,
      "jid": ["J1"] * n,
      "type": [typ] * n,
      "dev": [dev] * n,
      "event": [event] * n,
      "value": [float(v) for v in values],
      "wid": [64] * n,
      "mult": [1.0] * n,
      "unit": ["#"] * n,
    }
  )


def _deltas(values: list[float], carry=None, **kw) -> list[float]:
  with mock.patch.object(
    stp, "_sentinel_bridge_max_missed_samples", return_value=3
  ):
    out = _apply_counter_deltas(_series(values, **kw), carry)
  return out.sort_values("time")["delta"].tolist()


def test_int64_blank_step_out_is_not_a_wrap():
  d = _deltas([100.0, I64, 300.0, 450.0])
  assert all(math.isnan(x) for x in d[:3]), d
  assert d[3] == 150.0


def test_int64_blank_at_flush_end_does_not_poison_next_flush():
  carry = stp.DeltaCarryState()
  _deltas([100.0, I64], carry)
  (carried,) = carry.raw.values()
  assert math.isnan(carried[0])
  d = _deltas([300.0, 400.0], carry, t0=200.0)
  assert math.isnan(d[0]), d
  assert d[1] == 100.0


@pytest.mark.parametrize(
  ("values", "step_out"),
  [
    ([100.0, 200.0, -3.0, I64, 300.0, 400.0], 4),
    ([100.0, I64, 300.0, -3.0, 400.0], 2),
  ],
)
def test_blank_next_to_value_sentinel(values, step_out):
  """The sentinel path (``_sentinel_deltas``) re-reads the frame's values."""
  d = _deltas(values)
  assert math.isnan(d[step_out]), d
  assert all(abs(x) < 1e12 for x in d if not math.isnan(x)), d


def test_blank_after_sentinel_at_flush_end_carries_nan():
  carry = stp.DeltaCarryState()
  _deltas([100.0, -3.0, I64], carry)
  (carried,) = carry.raw.values()
  assert math.isnan(carried[0])
  d = _deltas([300.0, 400.0], carry, t0=200.0)
  assert math.isnan(d[0]), d
  assert d[1] == 100.0


def test_dcgm_cpu_power_blank_opens_no_delta():
  """Sockets 1 and 2 report a blank DCGM CPU power gauge for one sample."""
  frames = [
    _series(vals, dev=dev, **POWER)
    for dev, vals in (
      ("0", [100.0, 110.0, 120.0]),
      ("1", [200.0, I64, 220.0]),
      ("2", [300.0, DCGM_FP64_BLANK, 320.0]),
    )
  ]
  out = compute_deltas_and_arc(pd.concat(frames, ignore_index=True))
  deltas = out["delta"].to_numpy(dtype=np.float64)
  assert len(out) == 3
  assert np.all(np.abs(deltas[np.isfinite(deltas)]) < 1e6), deltas.tolist()


def test_fp64_blank_and_real_large_values_unchanged():
  d = _deltas([100.0, DCGM_FP64_BLANK, 300.0, 350.0])
  assert math.isnan(d[1]) and math.isnan(d[2]) and d[3] == 50.0, d
  assert _deltas([1.5e15, 3.0e15, 4.5e15])[1:] == [1.5e15, 1.5e15]
  gauge = _deltas([2.0**47 + 1e9, 2.0**47 + 2e9], event="gpu_flops_rate")
  assert gauge[1] == 1e9


def test_non_blank_types_unchanged():
  """A blank-shaped value on a row that carries no DCGM blanks is data."""
  ib = _deltas([I64, 300.0], typ="host_ib", event="rx_bytes")
  assert ib[1] == 2.0**64 + 300.0 - I64
  hw = _deltas([100.0, DCGM_FP64_BLANK], typ="host_cpu_hw", event="cycles")
  assert hw[1] == DCGM_FP64_BLANK - 100.0
