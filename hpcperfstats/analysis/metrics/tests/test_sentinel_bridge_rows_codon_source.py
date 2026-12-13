"""
Codon ``bridge_rows_c`` source equals the NumPy twin ``_np_bridge_rows``.

The compile unit (``codon/metrics_kernels.py``) runs under CPython here with
the Codon builtins it uses replaced by plain Python (``export`` is the
identity, ``u8`` / ``u64`` are ints, NumPy arrays stand in for ``Ptr``), so
the host suite proves the kernel's logic bit for bit. The baked ``.so`` runs
the same inputs in ``test_codon_kernels.py`` (dev container,
``HPCPERFSTATS_CODON_METRICS_REQUIRED=1``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest

from hpcperfstats.analysis.metrics.lib import sentinel_profile as sp
from hpcperfstats.analysis.metrics.lib.columnar import codon_bridge
from hpcperfstats.lib.monitor_sentinel import CATALOG, ROTATED_OUT_CODE

_UNIT = Path(__file__).resolve().parents[1] / "codon" / "metrics_kernels.py"
_U64 = (1 << 64) - 1
UNKNOWN_CODE = -200


class _PtrType:
  """Stand-in for Codon ``Ptr``: subscriptable, never called by bridge_rows."""

  def __class_getitem__(cls, _item: Any) -> type:
    return cls


def load_kernel_source() -> dict[str, Any]:
  """Execute the Codon compile unit under CPython and return its namespace."""
  ns: dict[str, Any] = {
    "__name__": "metrics_kernels_source",
    "export": lambda fn: fn,
    "u8": int,
    "u64": lambda x: int(x) & _U64,
    "i32": int,
    "float32": float,
    "Ptr": _PtrType,
  }
  exec(compile(_UNIT.read_text(encoding="utf-8"), str(_UNIT), "exec"), ns)
  return ns


_SRC = load_kernel_source()


def bridge_rows_inputs(
  rng: np.random.Generator, n: int, *, chains: int = 6, p_sentinel: float = 0.4
) -> tuple[np.ndarray, ...]:
  """
  Random ``(chain, code, vals, valid, eff)`` rows sorted by chain.

  Codes mix every catalog code, an unknown code and long ``ROTATED_OUT``
  runs; NULL / invalid rows carry NaN ``vals``.
  """
  chain = np.sort(rng.integers(0, chains, n)).astype(np.int64) << 20
  pool = np.array([*CATALOG, UNKNOWN_CODE, *[ROTATED_OUT_CODE] * 6])
  code = np.where(rng.random(n) < p_sentinel, rng.choice(pool, n), 0)
  code = code.astype(np.int64)
  vals = rng.normal(size=n) * 10.0 ** rng.integers(-6, 9, n)
  valid = (code == 0) & (rng.random(n) < 0.85)
  vals[~valid & (rng.random(n) < 0.5)] = np.nan
  vals[rng.random(n) < 0.02] = -0.0
  eff = np.where(valid, vals, 0.0)
  return chain, code, vals, valid, eff


def run_source(chain, code, vals, valid, eff) -> tuple[np.ndarray, ...]:
  """``bridge_rows_c`` source on copies: ``(bridged, code, valid, eff)``."""
  code, eff = code.copy(), eff.copy()
  valid_u8 = valid.astype(np.uint8)
  out = np.full(code.shape[0], 7, dtype=np.uint8)
  nb = _SRC["bridge_rows_c"](
    int(code.shape[0]), chain, code, vals, valid_u8, eff, out
  )
  bridged = out.view(np.bool_)
  assert nb == int(np.count_nonzero(bridged))
  return bridged, code, valid_u8.view(np.bool_), eff


def run_twin(chain, code, vals, valid, eff) -> tuple[np.ndarray, ...]:
  """``_np_bridge_rows`` on copies: ``(bridged, code, valid, eff)``."""
  code, valid, eff = code.copy(), valid.copy(), eff.copy()
  bridged = sp._np_bridge_rows(chain, code, vals, valid, eff)
  return bridged, code, valid, eff


def assert_bit_exact(got, want) -> None:
  """Same shapes, dtypes and bits (NaN payloads and -0.0 included)."""
  for g, w in zip(got, want, strict=True):
    g, w = np.asarray(g), np.asarray(w)
    assert g.dtype == w.dtype and g.shape == w.shape, (g.dtype, w.dtype)
    if w.dtype.kind == "f":
      assert g.view(np.int64).tolist() == w.view(np.int64).tolist()
    else:
      assert g.tolist() == w.tolist()


def edge_cases() -> dict[str, tuple[np.ndarray, ...]]:
  """Named hand-built inputs for the edges both sides must agree on."""

  def rows(chain, code, vals, valid):
    vals = np.asarray(vals, dtype=np.float64)
    valid = np.asarray(valid, dtype=bool)
    return (
      np.asarray(chain, dtype=np.int64),
      np.asarray(code, dtype=np.int64),
      vals,
      valid,
      np.where(valid, vals, 0.0),
    )

  nan = np.nan
  return {
    "empty": rows([], [], [], []),
    "no_sentinels": rows([0, 0, 1], [0, 0, 0], [1.0, 2.0, 3.0], [1, 1, 1]),
    "all_sentinels": rows([0, 0, 1], [-1, -14, -3], [nan] * 3, [0, 0, 0]),
    "trailing_sentinels": rows(
      [0, 0, 0], [0, -1, -1], [1.0, nan, nan], [1, 0, 0]
    ),
    "bridge": rows([0, 0], [-1, 0], [nan, 5.0], [0, 1]),
    "bridge_to_invalid_row_breaks": rows([0, 0], [-1, 0], [nan, nan], [0, 0]),
    "chain_boundary_never_bridges": rows(
      [0, 0, 1, 1], [0, -1, 0, 0], [1.0, nan, 4.0, 5.0], [1, 0, 1, 1]
    ),
    "run_spanning_two_chains": rows(
      [0, 0, 1, 1, 1],
      [0, -5, -1, -3, 0],
      [1.0, nan, nan, nan, 4.0],
      [1, 0, 0, 0, 1],
    ),
    "unknown_code_breaks": rows(
      [0, 0, 0], [UNKNOWN_CODE, 0, 0], [nan, 2.0, 3.0], [0, 1, 1]
    ),
    "non_bridgeable_breaks": rows([0, 0], [-5, 0], [nan, 2.0], [0, 1]),
    "mixed_run_last_break_names_code": rows(
      [0, 0, 0, 0, 0], [-6, -1, -11, -14, 0], [nan] * 4 + [9.0], [0] * 4 + [1]
    ),
    "rotated_out_runs": rows(
      [0] * 8,
      [-14, 0, -14, -14, 0, -14, -14, -14],
      [nan, 2.0, nan, nan, 3.0, nan, nan, nan],
      [0, 1, 0, 0, 1, 0, 0, 0],
    ),
    "negative_dev_chain_keys": rows(
      [-5, -5, 3], [-14, 0, 0], [nan, -0.0, 1.0], [0, 1, 1]
    ),
  }


def test_bridge_rows_bridgeable_literal_matches_catalog():
  literal = sorted(_SRC["SENTINEL_BRIDGEABLE_CODES"])
  assert literal == sorted(c for c, e in CATALOG.items() if e.bridge)
  assert ROTATED_OUT_CODE in literal
  assert UNKNOWN_CODE not in literal


@pytest.mark.parametrize("seed", [0, 1, 2, 3, 4, 5])
def test_bridge_rows_codon_source_matches_numpy_twin_randomized(seed):
  rng = np.random.default_rng(900 + seed)
  for n, chains, p in ((1, 1, 0.5), (50, 3, 0.4), (3_000, 40, 0.3)):
    args = bridge_rows_inputs(rng, n, chains=chains, p_sentinel=p)
    assert_bit_exact(run_source(*args), run_twin(*args))
  # Mostly-rotated rows: the self-rotated perf-group shape.
  args = bridge_rows_inputs(rng, 2_000, chains=8, p_sentinel=0.75)
  assert_bit_exact(run_source(*args), run_twin(*args))


@pytest.mark.parametrize("name", sorted(edge_cases()))
def test_bridge_rows_codon_source_edge_cases_match_numpy_twin(name):
  args = edge_cases()[name]
  got = run_source(*args)
  assert_bit_exact(got, run_twin(*args))
  bridged, code, valid, eff = got
  if name == "bridge":
    assert bridged.tolist() == [True, False] and eff.tolist() == [5.0, 5.0]
  if name == "mixed_run_last_break_names_code":
    assert bridged.tolist() == [False, True, False, True, False]
    assert code[-1] == -11 and not valid[-1]
  if name == "unknown_code_breaks":
    assert code.tolist() == [UNKNOWN_CODE, UNKNOWN_CODE, 0]
  if name == "chain_boundary_never_bridges":
    assert not bridged.any() and valid.tolist() == [True, False, True, True]


def test_bridge_rows_wrapper_with_source_kernel_end_to_end(monkeypatch):
  """The bridge wrapper's in-place views carry the kernel's writes back."""
  from hpcperfstats.analysis.metrics.tests.test_codon_kernels import (
    _assert_same_snapshot,
    _sentinel_profile_snapshot,
  )

  want = _sentinel_profile_snapshot()
  kernel = _SRC["bridge_rows_c"]
  calls = []

  def fake_call(name, *args):
    assert name == "bridge_rows"
    calls.append(args[0])
    return kernel(*args)

  monkeypatch.setattr(codon_bridge, "call", fake_call)
  monkeypatch.setattr(sp, "_np_bridge_rows", codon_bridge.bridge_rows)
  got = _sentinel_profile_snapshot()
  assert calls, "bridge_rows never reached the kernel"
  assert set(got) == set(want)
  for key, a in got.items():
    _assert_same_snapshot(a, want[key], key)


def test_bridge_rows_wrapper_refuses_a_copy_that_would_drop_the_update():
  chain, code, vals, valid, eff = edge_cases()["bridge"]
  with pytest.raises(codon_bridge.CodonKernelError, match="in-place"):
    codon_bridge.bridge_rows(chain, code.astype(np.int32), vals, valid, eff)
  with pytest.raises(codon_bridge.CodonKernelError, match="in-place"):
    codon_bridge.bridge_rows(chain, code, vals, valid, eff[::-1])
