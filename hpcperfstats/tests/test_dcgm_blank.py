"""Unit tests for DCGM blank-family helpers (match dcgm_structs.h)."""

from __future__ import annotations

import numpy as np
import pytest

from hpcperfstats.lib.dcgm_blank import (
  DCGM_BLANK_SUM_MAX_RESIDUAL,
  DCGM_FP64_BLANK,
  DCGM_INT64_BLANK,
  dcgm_blank_mask,
  is_dcgm_fp64_blank,
  is_dcgm_int64_blank,
  is_dcgm_numeric_blank,
  nan_out_dcgm_numeric_blanks,
)


def test_fp64_blank_base_and_family():
  assert is_dcgm_fp64_blank(DCGM_FP64_BLANK)
  assert is_dcgm_fp64_blank(DCGM_FP64_BLANK + 1.0)  # NOT_FOUND
  assert is_dcgm_fp64_blank(DCGM_FP64_BLANK + 2.0)  # NOT_SUPPORTED
  assert is_dcgm_fp64_blank(DCGM_FP64_BLANK + 3.0)  # NOT_PERMISSIONED
  assert not is_dcgm_fp64_blank(DCGM_FP64_BLANK - 1.0)
  assert not is_dcgm_fp64_blank(300.0)
  assert not is_dcgm_fp64_blank(0.0)
  assert not is_dcgm_fp64_blank(None)
  assert not is_dcgm_fp64_blank(float("nan"))


def test_int64_blank_base_and_family():
  assert is_dcgm_int64_blank(DCGM_INT64_BLANK)
  assert is_dcgm_int64_blank(DCGM_INT64_BLANK + 1)
  assert is_dcgm_int64_blank(float(DCGM_INT64_BLANK))
  assert not is_dcgm_int64_blank(100)
  assert not is_dcgm_int64_blank(0x6B48C000)  # garbage bitmask, not blank
  assert not is_dcgm_int64_blank(None)


def test_four_device_blank_sums_match_production_poison():
  """JID 3351747-class: 4 x FP64 blank power; 4 x INT64 blank util."""
  power_sum = 4 * DCGM_FP64_BLANK
  util_sum = 4 * float(DCGM_INT64_BLANK)
  assert is_dcgm_numeric_blank(power_sum)
  assert is_dcgm_numeric_blank(util_sum)
  assert power_sum == pytest.approx(562949950000000.0)


def test_nan_out_preserves_real_gpu_gauges():
  arr = np.array(
    [0.0, 42.5, 99.0, 300.0, DCGM_FP64_BLANK, float("nan")],
    dtype=np.float64,
  )
  out = nan_out_dcgm_numeric_blanks(arr)
  assert out[0] == 0.0
  assert out[1] == 42.5
  assert out[2] == 99.0
  assert out[3] == 300.0
  assert np.isnan(out[4])
  assert np.isnan(out[5])


@pytest.mark.parametrize(
  "value",
  [
    1.5e15,  # GB200 tensor FLOP/s per GPU
    2.0**47 + 1e9,  # cumulative gpu_flops a few minutes in
    4.2e14,
    DCGM_FP64_BLANK + DCGM_BLANK_SUM_MAX_RESIDUAL + 1.0,
    DCGM_FP64_BLANK - 1.0,
    2.5 * DCGM_FP64_BLANK,
    3.0e17,
    2**47 + int(DCGM_BLANK_SUM_MAX_RESIDUAL) + 1,
    DCGM_INT64_BLANK - 1,
  ],
)
def test_real_values_at_or_above_the_fp64_base_are_not_blank(value):
  """Ints next to the INT64 family are exact only as ints (float64 -> 2**63)."""
  assert not is_dcgm_numeric_blank(value)
  if isinstance(value, float):
    assert not dcgm_blank_mask([value])[0]
    assert nan_out_dcgm_numeric_blanks([value])[0] == value


# Blank, not found, not supported, not permissioned.
@pytest.mark.parametrize("offset", range(4))
def test_every_blank_family_member_is_blank_as_int_and_float(offset):
  for base in (int(DCGM_FP64_BLANK), DCGM_INT64_BLANK):
    member = base + offset
    assert is_dcgm_numeric_blank(member)
    assert is_dcgm_numeric_blank(float(member))
    assert is_dcgm_numeric_blank(np.int64(member))
    assert dcgm_blank_mask([float(member)])[0]
    assert np.isnan(nan_out_dcgm_numeric_blanks([float(member)])[0])


def test_int64_members_all_round_to_2_63_as_float64():
  members = {float(DCGM_INT64_BLANK + k) for k in range(4)}
  assert members == {2.0**63}


def test_mask_matches_scalar_on_a_mixed_corpus():
  corpus = [
    0.0,
    300.0,
    1.5e15,
    DCGM_FP64_BLANK,
    DCGM_FP64_BLANK + 3.0,
    4 * DCGM_FP64_BLANK + 12.0,
    4 * float(DCGM_INT64_BLANK),
    float(DCGM_INT64_BLANK),
    float("nan"),
    float("inf"),
    -DCGM_FP64_BLANK,
  ]
  want = [is_dcgm_numeric_blank(v) for v in corpus]
  assert dcgm_blank_mask(np.array(corpus)).tolist() == want


def test_nan_out_int64_blank_as_float():
  arr = np.array([50.0, float(DCGM_INT64_BLANK)], dtype=np.float64)
  out = nan_out_dcgm_numeric_blanks(arr)
  assert out[0] == 50.0
  assert np.isnan(out[1])


@pytest.mark.parametrize(
  "value",
  [
    3 * DCGM_FP64_BLANK + 250.0,  # 3 blank GPUs + one real 250 W reading
    4 * DCGM_FP64_BLANK + 1.0,
    2 * DCGM_FP64_BLANK + DCGM_BLANK_SUM_MAX_RESIDUAL,
    2**47 + 4,
    DCGM_INT64_BLANK + 250,
    2 * DCGM_INT64_BLANK + 99,
  ],
)
def test_blank_sums_with_small_real_readings_are_blank(value):
  """Legacy node rows sum k blanks with a few real gauges; all are blank."""
  assert is_dcgm_numeric_blank(value)
  assert dcgm_blank_mask([float(value)])[0]


def test_max_residual_is_tiny_next_to_the_fp64_base():
  assert 1e5 <= DCGM_BLANK_SUM_MAX_RESIDUAL <= DCGM_FP64_BLANK * 1e-6
