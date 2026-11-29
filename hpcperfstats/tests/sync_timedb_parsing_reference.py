"""Test-only parity references for ``sync_timedb_parsing``.

Production collapses NVIDIA and DCGM CPU power groups with the vectorized
helpers and parses files through ``parse_stats_file_streaming_incremental``
(Codon-first). These row-wise and whole-file references are the oracles the
equivalence tests compare against; no production module imports them.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from hpcperfstats.dbload.lib import sync_timedb_parsing as parsing
from hpcperfstats.lib.dcgm_blank import (
  is_dcgm_numeric_blank,
  nan_out_dcgm_numeric_blanks,
)

_NVIDIA_GROUP_KEY_EVENT_INDEX = parsing._COLLAPSE_GROUP_COLS_WITH_DEV.index(
  "event"
)


def _collapse_dcg_cpu_power_gauge_group(group: Any) -> Any:
  """Row-wise ``groupby.apply`` reference for
  ``_collapse_dcg_cpu_power_vectorized``.
  """
  vals = group["value"].to_numpy(dtype=np.float64, copy=False)
  dvals = group["delta"].to_numpy(dtype=np.float64, copy=False)
  vtot = parsing._cluster_mean_sum_sorted(vals, 1.0)
  dtot = parsing._cluster_mean_sum_sorted(
    dvals, parsing._dcg_delta_gap_threshold(dvals)
  )
  return pd.Series({"value": vtot, "delta": dtot})


def _collapse_nvidia_gpu_group(group: Any) -> Any:
  """Row-wise ``groupby.apply`` reference for
  ``_collapse_nvidia_gpu_vectorized``.
  """
  # Prefer the event column so this works with/without ``dev`` in the group key.
  if "event" in group.columns and len(group):
    event_name = group["event"].iloc[0]
  else:
    key = group.name
    event_name = (
      key[_NVIDIA_GROUP_KEY_EVENT_INDEX] if isinstance(key, tuple) else key
    )
  group = group.copy()
  group["value"] = nan_out_dcgm_numeric_blanks(
    group["value"].to_numpy(dtype=np.float64)
  )
  if event_name in parsing._NVIDIA_GPU_MAX_EVENTS:
    return pd.Series(
      {
        "value": float(group["value"].max()),
        "delta": group["delta"].mean(),
      }
    )
  if event_name in parsing._NVIDIA_GPU_MEAN_EVENTS:
    return pd.Series(
      {
        "value": group["value"].mean(),
        "delta": group["delta"].mean(),
      }
    )
  if event_name in parsing._NVIDIA_GPU_OR_EVENTS:
    acc = 0
    mask64 = (1 << 64) - 1
    for v in group["value"]:
      if pd.notna(v) and not is_dcgm_numeric_blank(v):
        acc |= int(v) & mask64
    return pd.Series(
      {
        "value": float(acc & mask64),
        "delta": group["delta"].sum(min_count=1),
      }
    )
  # Sum class and unknown events: duplicates within one ``dev`` are copies
  # of one reading, so the value is their max; the delta still sums.
  return pd.Series(
    {
      "value": group["value"].max(),
      "delta": group["delta"].sum(min_count=1),
    }
  )


def parse_stats_file_streaming(
  stats_file: str,
  *,
  start_line_idx: int = 0,
  parse_start_idx: int = 0,
  batch_size: int = parsing.STREAM_PARSE_LINE_BATCH,
  exclude_types_list: Any | None = None,
) -> Any:
  """Parse a whole stats file in bounded batches with the CPython parser.

  Resume offsets feed the file prefix through the parser so ``!`` schema
  lines register; emission is gated by ``start_idx`` (same as
  ``parse_stats_lines``), never by fast-forwarding with ``readline()``.
  Returns ``(stats, proc)`` as ``IncrementalStatsParser.finish`` does, or
  ``([], [])`` for a missing file.
  """
  emission_start = max(int(start_line_idx or 0), int(parse_start_idx or 0))
  parser = parsing.IncrementalStatsParser(emission_start, exclude_types_list)
  from hpcperfstats.dbload.lib.monitor_mark_side_ingest import (
    flush_parser_side_marks,
  )
  from hpcperfstats.dbload.lib.zstd_cli import (
    advise_sequential_read_for_paths,
  )

  advise_sequential_read_for_paths(stats_file)
  try:
    with open(stats_file, "rb") as fd:
      while True:
        batch = parsing._read_stats_line_batch_decode_after_lock(
          fd,
          stats_file,
          batch_size,
        )
        if not batch:
          break
        parser.feed_lines(batch)
        del batch
  except FileNotFoundError:
    return [], []
  finished = parser.finish()
  flush_parser_side_marks(parser)
  return finished
