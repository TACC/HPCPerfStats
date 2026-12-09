"""CPython ingest keeps NVIDIA values above 2**47 that are not DCGM blanks.

A ``>= 2**47`` cutoff NaN'd GB200 ``gpu_flops_rate`` (about 1.5e15 FLOP/s
per GPU) and the cumulative ``gpu_flops`` counter at collapse, so host_data
stored NULL. Blank detection is the exact sentinel family
(``hpcperfstats.lib.dcgm_blank``) on every collapse path.
"""

from __future__ import annotations

import pandas as pd
import pytest

from hpcperfstats.dbload.lib.sync_timedb_parsing import (
  _COLLAPSE_GROUP_COLS_WITH_DEV,
  _cluster_mean_sum_sorted,
  _collapse_nvidia_gpu_vectorized,
  _nvidia_nan_out_dcgm_blanks,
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
