"""
Per-key bitwise OR: Codon ``bitwise_or_reduce_c`` equals the NumPy twin
``segments._np_bitwise_or_reduce``, and ``FrameIndex.bitwise_or_by_event``
ORs only usable bitmask rows.

The Codon cases need the baked ``.so`` (dev container, run with
``HPCPERFSTATS_CODON_METRICS_REQUIRED=1`` so a missing kernel fails); the
twin and FrameIndex cases run everywhere.
"""

from __future__ import annotations

import os

import numpy as np
import pytest

from hpcperfstats.analysis.metrics.lib.columnar import (
  codon_bridge,
  consumed_series as cs,
  kernels as kn,
  segments as sg,
)
from hpcperfstats.analysis.metrics.lib.columnar.jobframe import JobFrame
from hpcperfstats.lib.dcgm_blank import DCGM_FP64_BLANK, DCGM_INT64_BLANK

_REQUIRED = os.environ.get("HPCPERFSTATS_CODON_METRICS_REQUIRED") == "1"
_GPU = "nvidia_gpu"
_REASONS = "clocks_event_reasons"


@pytest.fixture(scope="module")
def kern():
  codon_bridge.reset_for_tests()
  mod = codon_bridge.kernels()
  if mod is None:
    if _REQUIRED:
      pytest.fail(
        f"Codon metrics kernel required: {codon_bridge._state.reason}"
      )
    pytest.skip(
      f"Codon metrics kernel unavailable: {codon_bridge._state.reason}"
    )
  return mod


def _brute_force(keys, values, mask):
  out: dict[int, int] = {}
  rows = zip(keys.tolist(), values.tolist(), mask.tolist(), strict=True)
  for k, v, m in rows:
    if m:
      out[k] = out.get(k, 0) | v
  return sorted(out), [out[k] for k in sorted(out)]


def _random_case(seed: int, n: int = 40_000):
  rng = np.random.default_rng(seed)
  keys = rng.integers(0, 1_500, size=n, dtype=np.int64) << 32
  keys |= rng.integers(0, 40, size=n, dtype=np.int64)
  # One random bit per row across the full int64 range (bit 63 included).
  values = np.left_shift(
    np.int64(1), rng.integers(0, 64, size=n, dtype=np.int64)
  )
  values |= rng.integers(0, 1 << 12, size=n, dtype=np.int64)
  mask = rng.random(n) < 0.8
  return keys, values, mask


def _assert_pair_equal(got, want):
  for g, w in zip(got, want, strict=True):
    assert g.dtype == np.int64 and w.dtype == np.int64
    assert g.tolist() == w.tolist()


@pytest.mark.parametrize("seed", [0, 1, 2])
@pytest.mark.usefixtures("kern")
def test_bitwise_or_reduce_codon_matches_numpy_twin(seed):
  keys, values, mask = _random_case(seed)
  _assert_pair_equal(
    codon_bridge.bitwise_or_reduce(keys, values, mask),
    sg._np_bitwise_or_reduce(keys, values, mask),
  )
  _assert_pair_equal(
    codon_bridge.bitwise_or_reduce(keys, values, None),
    sg._np_bitwise_or_reduce(keys, values, None),
  )
  # Negative keys take the sign-flipped radix pass.
  wide = keys * 4_096 - (1 << 40)
  _assert_pair_equal(
    codon_bridge.bitwise_or_reduce(wide, values, mask),
    sg._np_bitwise_or_reduce(wide, values, mask),
  )


@pytest.mark.usefixtures("kern")
def test_bitwise_or_reduce_codon_edge_cases_match_numpy_twin():
  e = np.empty(0, dtype=np.int64)
  cases = [
    (e, e, None),
    (np.array([5]), np.array([3]), None),
    (np.array([1, 2]), np.array([1, 2]), np.array([False, False])),
    (
      np.array([7, 7, 7]),
      np.array([1 << 62, -(1 << 63), DCGM_INT64_BLANK]),
      None,
    ),
    (np.array([3, 1, 3, 1]), np.array([1, 2, 4, 8]), np.array([1, 1, 0, 1])),
  ]
  for keys, values, mask in cases:
    _assert_pair_equal(
      codon_bridge.bitwise_or_reduce(keys, values, mask),
      sg._np_bitwise_or_reduce(keys, values, mask),
    )


@pytest.mark.usefixtures("kern")
def test_bitwise_or_reduce_pyext_rejects_short_buffers():
  n = 4
  keys = np.zeros(n, dtype=np.int64)
  values = np.zeros(n, dtype=np.int64)
  scratch = np.empty(4 * n + codon_bridge.RADIX_BUCKETS, dtype=np.int64)
  short = np.empty(n - 1, dtype=np.int64)
  with pytest.raises(codon_bridge.CodonKernelError, match="out_or"):
    codon_bridge.call(
      "bitwise_or_reduce",
      n,
      keys,
      values,
      False,
      np.empty(0, np.uint8),
      scratch,
      np.empty(n, np.int64),
      short,
    )


@pytest.mark.usefixtures("kern")
def test_frame_index_bitwise_or_codon_equals_numpy(monkeypatch):
  frame = _gpu_frame()
  got = kn.FrameIndex(frame).bitwise_or_by_event(_GPU, [_REASONS, "x"])
  monkeypatch.setattr(codon_bridge, "kernels", lambda: None)
  want = kn.FrameIndex(frame).bitwise_or_by_event(_GPU, [_REASONS, "x"])
  assert got == want == {_REASONS: 0x4 | 0x8 | 0x20, "x": 0x2}


def test_twin_empty_and_fully_masked_inputs_have_no_groups():
  e = np.empty(0, dtype=np.int64)
  for keys, values, mask in (
    (e, e, None),
    (e, e, np.empty(0, dtype=bool)),
    (np.array([1, 2]), np.array([4, 8]), np.array([False, False])),
  ):
    k, o = sg._np_bitwise_or_reduce(keys, values, mask)
    assert k.dtype == o.dtype == np.int64
    assert k.shape == o.shape == (0,)


def test_twin_masked_out_rows_open_no_group():
  keys = np.array([9, 3, 9, 5])
  values = np.array([1, 2, 4, 64])
  k, o = sg._np_bitwise_or_reduce(keys, values, np.array([1, 1, 1, 0], bool))
  assert k.tolist() == [3, 9]
  assert o.tolist() == [2, 5]


def test_twin_integer_mask_keeps_non_zero_rows_like_the_kernel():
  # A uint8 mask is a row filter (non-zero keeps), never fancy indexing.
  keys = np.array([3, 1, 3, 1])
  values = np.array([1, 2, 4, 8])
  for mask in (np.array([1, 1, 0, 1], np.uint8), np.array([2, 7, 0, 1])):
    k, o = sg._np_bitwise_or_reduce(keys, values, mask)
    assert k.tolist() == [1, 3] and o.tolist() == [10, 1]


def test_twin_single_row():
  k, o = sg._np_bitwise_or_reduce(np.array([-4]), np.array([0x80]), None)
  assert k.tolist() == [-4] and o.tolist() == [0x80]


def test_twin_keeps_high_bits_exact():
  values = np.array([1 << 62, 1, -(1 << 63), 1 << 40], dtype=np.int64)
  k, o = sg._np_bitwise_or_reduce(np.array([0, 0, 1, 1]), values, None)
  assert k.tolist() == [0, 1]
  assert o.tolist() == [(1 << 62) | 1, -(1 << 63) | (1 << 40)]


@pytest.mark.parametrize("seed", [0, 1])
def test_twin_matches_brute_force_or(seed):
  keys, values, mask = _random_case(seed, n=3_000)
  keys = keys % 97
  want_k, want_o = _brute_force(keys, values, mask)
  k, o = sg._np_bitwise_or_reduce(keys, values, mask)
  assert k.tolist() == want_k and o.tolist() == want_o


def test_dispatcher_uses_the_twin_without_a_kernel(monkeypatch):
  monkeypatch.setattr(codon_bridge, "kernels", lambda: None)
  k, o = sg.bitwise_or_reduce(np.array([2, 2, 1]), np.array([1, 2, 4]))
  assert k.tolist() == [1, 2] and o.tolist() == [4, 3]


def test_dispatcher_routes_to_codon_when_loaded(monkeypatch):
  seen = []

  def fake(keys, values, mask):
    seen.append(mask)
    return np.array([0]), np.array([7])

  monkeypatch.setattr(codon_bridge, "kernels", lambda: object())
  monkeypatch.setattr(codon_bridge, "bitwise_or_reduce", fake)
  _k, o = sg.bitwise_or_reduce(np.array([0]), np.array([7]))
  assert seen == [None] and o.tolist() == [7]


def _gpu_frame(jid: str = "j1") -> JobFrame:
  rec = []
  # GPU 0: 0x4, then 0x8; a DCGM FP64 blank and the INT64 blank family
  # (stored as float64), a NULL and a monitor value sentinel must not OR in.
  for t, v in (
    (1, 4.0),
    (2, 8.0),
    (3, DCGM_FP64_BLANK),
    (4, float(DCGM_INT64_BLANK)),
    (5, None),
    (6, -2.0),
  ):
    rec.append((t, "h1", _GPU, _REASONS, "0", 1, v, None, None))
  # GPU 1 on another host: 0x20; a row the job does not own (0x40) is out.
  rec.append((1, "h2", _GPU, _REASONS, "1", 1, 32.0, None, None))
  rec.append((2, "h2", _GPU, _REASONS, "1", 0, 64.0, None, None))
  rec.append((1, "h1", _GPU, "x", "0", 1, 2.0, None, None))
  return JobFrame.from_records(jid, rec)


def test_frame_index_or_skips_blank_null_sentinel_and_unowned_rows(
  monkeypatch,
):
  monkeypatch.setattr(codon_bridge, "kernels", lambda: None)
  got = kn.FrameIndex(_gpu_frame()).bitwise_or_by_event(
    _GPU, [_REASONS, "x", "absent"]
  )
  assert got == {_REASONS: 0x4 | 0x8 | 0x20, "x": 0x2}
  assert all(type(v) is int for v in got.values())


def test_frame_index_or_respects_gpu_affinity(monkeypatch):
  monkeypatch.setattr(codon_bridge, "kernels", lambda: None)
  index = kn.FrameIndex(_gpu_frame(), gpu_affinity_devs={"h2": ["9"]})
  assert index.bitwise_or_by_event(_GPU, [_REASONS]) == {_REASONS: 0x4 | 0x8}


def test_frame_index_or_with_only_unusable_rows_is_empty(monkeypatch):
  monkeypatch.setattr(codon_bridge, "kernels", lambda: None)
  frame = JobFrame.from_records(
    "j1",
    [
      (1, "h1", _GPU, _REASONS, "0", 1, DCGM_FP64_BLANK, None, None),
      (2, "h1", _GPU, _REASONS, "0", 1, -13.0, None, None),
    ],
  )
  assert kn.FrameIndex(frame).bitwise_or_by_event(_GPU, [_REASONS]) == {}
  empty = JobFrame.from_records("j1", [])
  assert kn.FrameIndex(empty).bitwise_or_by_event(_GPU, [_REASONS]) == {}


def test_frame_index_or_on_a_non_gpu_type_keeps_large_values(monkeypatch):
  monkeypatch.setattr(codon_bridge, "kernels", lambda: None)
  frame = JobFrame.from_records(
    "j1",
    [
      (1, "h1", "host_flags", "mask", None, 1, 2.0**50, None, None),
      (2, "h1", "host_flags", "mask", None, 1, 1.0, None, None),
    ],
  )
  got = kn.FrameIndex(frame).bitwise_or_by_event("host_flags", ["mask"])
  assert got == {"mask": (1 << 50) | 1}


def test_frame_index_or_records_consumed_series(monkeypatch):
  monkeypatch.setattr(codon_bridge, "kernels", lambda: None)
  cs.begin("j9")
  with cs.consumer_stage("metrics"):
    kn.FrameIndex(_gpu_frame("j9")).bitwise_or_by_event(
      _GPU, [_REASONS, "absent"]
    )
  assert set(cs.take("j9").get("metrics", [])) == {(_GPU, _REASONS)}
