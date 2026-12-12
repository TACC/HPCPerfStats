"""DCGM blank detection: exact sentinels on both ingest engines.

GB200 tensor work reaches about 1.5e15 FLOP/s per GPU and the cumulative
``gpu_flops`` counter passes 2**47 within minutes, so a ``>= 2**47`` cutoff
stored real samples as NULL. Both engines must drop exactly the DCGM blank
family members (and their sums) and keep every other value, and a blank
reading opens no counter delta and no carry.
"""

from __future__ import annotations

import importlib.util
import math
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd
import pytest

from hpcperfstats.lib import dcgm_blank
from hpcperfstats.tests.test_codon_feed_delta_collapse_arc import (
  _SENTINEL_HDR,
  _assert_rows_match,
  _codon_rows,
  _cpython_oracle_rows,
)

FEED_COLLAPSE = (
  Path(__file__).resolve().parents[2]
  / "hpcperfstats"
  / "dbload"
  / "codon"
  / "feed_collapse.py"
)

B = dcgm_blank.DCGM_FP64_BLANK
I64 = dcgm_blank.DCGM_INT64_BLANK
REAL_ABOVE_BASE = [1.5e15, 2.0**47 + 1e9, B + 2e6, 4.2e14, 3.0e17]
BLANKS = [
  *(B, B + 1, B + 2, B + 3, float(I64), float(I64 + 3), 4 * B),
  *(3 * B + 250.0, 4 * B + 1.0, B + 4.0, 2 * B + 1e6, float(I64) + 4096),
]


def _load_feed_collapse():
  spec = importlib.util.spec_from_file_location(
    "feed_collapse_dcgm_blank_under_test", FEED_COLLAPSE
  )
  assert spec is not None and spec.loader is not None
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


def test_codon_dcgm_blank_literals_match_cpython() -> None:
  mod = _load_feed_collapse()
  want = [float(base) for base in dcgm_blank._FAMILY_BASES]
  assert want == mod.DCGM_BLANK_BASES
  assert mod.DCGM_BLANK_SUM_MAX_TERMS == dcgm_blank.DCGM_BLANK_SUM_MAX_TERMS
  assert (
    mod.DCGM_BLANK_SUM_MAX_RESIDUAL == dcgm_blank.DCGM_BLANK_SUM_MAX_RESIDUAL
  )
  assert mod.DCGM_BLANK_FLOAT_REL_TOL == dcgm_blank._FLOAT_REL_TOL


def test_codon_is_dcgm_blank_matches_numpy_mask() -> None:
  mod = _load_feed_collapse()
  corpus = [
    *REAL_ABOVE_BASE,
    *BLANKS,
    0.0,
    300.0,
    -B,
    B - 1,
    64 * B + 100,
    64 * B - 100,
    2 * B + 1e6 + 64,
    float("nan"),
    float("inf"),
  ]
  want = dcgm_blank.dcgm_blank_mask(corpus).tolist()
  assert [mod._is_dcgm_blank(v) for v in corpus] == want
  assert want == [dcgm_blank.is_dcgm_numeric_blank(v) for v in corpus]


def _gpu_corpus() -> list[str]:
  """Two GB200-class GPUs: dev 0 real above 2**47, dev 1 DCGM blanks."""
  lines = [
    "!nvidia_gpu gpu_flops_rate,W=64,U=1 gpu_flops,E,W=64,U=1 "
    "power_usage,W=64,U=1 clocks_event_reasons,W=64,U=1",
  ]
  blank_text = ["140737488355328", "140737488355331", "9223372036854775792"]
  for i in range(3):
    lines.append(f"{1000.0 + i} J1 hostA")
    counter = 2.0**47 + 1e9 + i * 1.5e15
    lines.append(f"nvidia_gpu 0 @full 1.5e15 {counter!r} 900.0 4.0")
    b = blank_text[i]
    lines.append(f"nvidia_gpu 1 @full {b} {b} {b} 9223372036854775795")
  return lines


def test_gpu_values_above_2_47_survive_and_blanks_drop_both_engines() -> None:
  mod = _load_feed_collapse()
  lines = _gpu_corpus()
  got = _codon_rows(mod, lines)
  want = _cpython_oracle_rows(lines)
  _assert_rows_match(got, want)
  by_key: dict[tuple[str, str], list[float]] = {}
  for (_h, _t, dev, event, _ts), (value, _d, _a) in want.items():
    by_key.setdefault((dev, event), []).append(value)
  assert by_key[("0", "gpu_flops_rate")] == [1.5e15] * 3
  assert all(v > 2.0**47 for v in by_key[("0", "gpu_flops")])
  assert len(by_key[("0", "gpu_flops")]) == 3
  assert by_key[("1", "clocks_event_reasons")] == [0.0] * 3
  for event in ("gpu_flops_rate", "gpu_flops", "power_usage"):
    assert all(math.isnan(v) for v in by_key.get(("1", event), []))
  deltas = [
    d
    for (_h, _t, dev, ev, _ts), (_v, d, _a) in want.items()
    if dev == "0" and ev == "gpu_flops" and not math.isnan(d)
  ]
  assert deltas and np.allclose(deltas, 1.5e15)


I64_TEXT = str(I64)
B_TEXT = "140737488355328"
_NV = "!nvidia_gpu gpu_flops,E,W=64,U=1"
_CCM = "!host_cpu_hw dcgm_cpu_power_util_w,W=64,U=1"
_COUNTER_COLS = [
  "time",
  "host",
  "jid",
  "type",
  "dev",
  "event",
  "value",
  "wid",
  "mult",
  "unit",
]


def _flush(schema: str, typ: str, samples, t0: int = 100) -> list[str]:
  """``samples`` holds per-sample ``[(dev, value text), ...]`` lists.

  Only the first flush (``t0`` 100) carries the ``$`` header: a header in a
  later flush is a monitor restart, which breaks every counter chain.
  """
  lines = [schema, *(_SENTINEL_HDR if t0 == 100 else [])]
  for i, devs in enumerate(samples):
    lines.append(f"{t0 + 10 * i} J1 hostA")
    lines += [f"{typ} {d} {v}" for d, v in devs]
  return lines


def _nv(values, t0: int = 100) -> list[str]:
  return _flush(_NV, "nvidia_gpu", [[("0", v)] for v in values], t0)


def _blank_delta_corpora() -> dict[str, list[list[str]]]:
  """Flush sequences with DCGM blanks next to counters, sentinels, flushes."""
  sockets = [
    ("100", "200", "300"),
    ("110", I64_TEXT, B_TEXT),
    ("120", "220", "320"),
  ]
  return {
    "int64_step_out": [_nv(["100", I64_TEXT, "300", "450"])],
    "int64_at_flush_end": [_nv(["100", I64_TEXT]), _nv(["300", "400"], 200)],
    "sentinel_then_blank": [_nv(["100", "200", "-3", I64_TEXT, "300", "400"])],
    "blank_then_sentinel": [_nv(["100", I64_TEXT, "300", "-3", "400"])],
    "sentinel_blank_flush_end": [
      _nv(["100", "-3", I64_TEXT]),
      _nv(["300", "400"], 200),
    ],
    "fp64_step_out": [_nv(["100", B_TEXT, "300", "350"])],
    "dcgm_cpu_power_socket_blank": [
      _flush(
        _CCM,
        "host_cpu_hw",
        [list(zip(("0", "1", "2"), s, strict=True)) for s in sockets],
      )
    ],
  }


def _carry_counters(raw: dict) -> dict[str, list[float]]:
  """Counter carry entries keyed like Codon (``\\0``-joined), reserved
  keys left out."""
  out: dict[str, list[float]] = {}
  for key, val in raw.items():
    if isinstance(key, tuple):
      key = "\0".join(str(k or "") for k in key)
    if not key.startswith("\0"):
      out[key] = [float(v) for v in val]
  return out


def _cpython_blank_run(flushes):
  from hpcperfstats.dbload.lib import sync_timedb_parsing as stp

  carry = stp.DeltaCarryState()
  parser = stp.IncrementalStatsParser(0, delta_carry=carry)
  rows: dict[tuple, tuple] = {}
  with mock.patch.object(
    stp, "_sentinel_bridge_max_missed_samples", return_value=3
  ):
    for lines in flushes:
      parser.feed_lines(list(lines))
      df = pd.DataFrame(
        stp.stats_payload_to_records(parser.take_stats_columns()),
        columns=_COUNTER_COLS,
      )
      out = stp.compute_deltas_and_arc_chunk(df, carry=carry)
      for _, r in out.iterrows():
        key = (r["host"], r["type"], str(r["dev"] or ""), r["event"])
        rows[(*key, float(r["time"]))] = (
          float(r["value"]),
          float(r["delta"]),
          float(r["arc"]),
        )
  return rows, _carry_counters(carry.raw)


def _codon_blank_run(mod, flushes):
  carry_raw: dict = {"\0cfg\0bridge_max": [3.0]}
  carry_arc: dict = {}
  rows: dict[tuple, tuple] = {}
  for lines in flushes:
    cols, _p, carry_raw, carry_arc, _m, _n = mod.feed_delta_collapse_arc(
      list(lines), carry_raw, carry_arc
    )
    times, hosts, _j, types, devs, events, _u, values, deltas, arcs = cols
    for i in range(len(times)):
      key = (hosts[i], types[i], devs[i], events[i], times[i])
      rows[key] = (values[i], deltas[i], arcs[i])
  return rows, _carry_counters(carry_raw)


def _same_or_both_nan(a: float, b: float) -> bool:
  return (math.isnan(a) and math.isnan(b)) or math.isclose(a, b, rel_tol=1e-9)


@pytest.mark.parametrize("name", sorted(_blank_delta_corpora()))
def test_counter_delta_blank_parity(name: str) -> None:
  mod = _load_feed_collapse()
  flushes = _blank_delta_corpora()[name]
  want, want_carry = _cpython_blank_run(flushes)
  got, got_carry = _codon_blank_run(mod, flushes)
  _assert_rows_match(got, want)
  assert set(got_carry) == set(want_carry)
  for key, wc in want_carry.items():
    gc = got_carry[key]
    assert len(gc) == len(wc), (key, gc, wc)
    assert all(_same_or_both_nan(g, w) for g, w in zip(gc, wc, strict=True)), (
      key,
      gc,
      wc,
    )
  stored = [d for _v, d, _a in want.values() if not math.isnan(d)]
  assert all(abs(d) < 1e12 for d in stored), (name, stored)
  arcs = [a for _v, _d, a in want.values() if not math.isnan(a)]
  assert all(abs(a) < 1e12 for a in arcs), (name, arcs)
