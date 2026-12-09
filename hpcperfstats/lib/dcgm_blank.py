"""
NVIDIA DCGM blank-family sentinels (mirror ``dcgm_structs.h``).

Each family is four exact values: ``*_BLANK``, ``*_NOT_FOUND`` (+1),
``*_NOT_SUPPORTED`` (+2) and ``*_NOT_PERMISSIONED`` (+3). Those values are
missing telemetry, not a real watt, percent, FLOP count or bitmask, so
analysis and ingest reject them before sum/mean/max/OR. The match is exact,
not a cutoff: real NVIDIA values pass the FP64 base (GB200 tensor work is
about 1.5e15 FLOP/s per GPU, and the cumulative ``gpu_flops`` counter passes
2**47 within minutes).

A sum of 1..``DCGM_BLANK_SUM_MAX_TERMS`` family bases plus a residual in
``[0, DCGM_BLANK_SUM_MAX_RESIDUAL]`` is also a blank: legacy node-aggregate
rows added blank devices to a few real gauges (e.g. 3 x FP64 blank + 250 W).
The residual bound covers summed real power, utilization, temperature and
clock readings and the family offsets, and is about 1e-8 of 2**47, so real
large values (1.5e15, 2**47 + 1e9, 4.2e14) stay data. Float matching allows
one float64 rounding step (``_FLOAT_REL_TOL``) below the sum of bases: every
INT64 family member stored as float64 rounds to 2**63.

Attributes:
  DCGM_FP64_BLANK: Base of the FP64 blank family (2**47).
  DCGM_INT64_BLANK: Base of the INT64 blank family.
  DCGM_BLANK_SUM_MAX_TERMS: Most family bases a blank sum may hold.
  DCGM_BLANK_SUM_MAX_RESIDUAL: Largest real residual a blank sum may carry
    above its bases.
  _FAMILY_BASES: Lowest member (base) of each family as int.
  _FLOAT_REL_TOL: Relative float64 tolerance (2**-52) of a float match.
"""

from __future__ import annotations

from typing import Any

import numpy as np

# From monitor/third_party/nvidia-dcgm/dcgm_structs.h (DCGM_BLANK_VALUES).
DCGM_INT64_BLANK = 0x7FFFFFFFFFFFFFF0
DCGM_FP64_BLANK = 140737488355328.0
DCGM_BLANK_SUM_MAX_TERMS = 4096
DCGM_BLANK_SUM_MAX_RESIDUAL = 1.0e6
_FAMILY_BASES = (int(DCGM_FP64_BLANK), DCGM_INT64_BLANK)
_FLOAT_REL_TOL = 2.0**-52


def _family_match(value: Any, base: int) -> bool:
  """
  True when ``value`` is k x ``base`` plus a small real residual.

  ``k = round(value / base)`` must lie in 1..``DCGM_BLANK_SUM_MAX_TERMS``
  and the residual ``value - k * base`` in ``[0,
  DCGM_BLANK_SUM_MAX_RESIDUAL]``. Ints match exactly; floats may sit one
  float64 rounding step (``_FLOAT_REL_TOL``) below ``k * base``.

  Args:
    value (Any): Int, float or numpy scalar; None and strings never match.
    base (int): Lowest member of the family.

  Returns:
    bool: True when the value is a (summed) family member.

  Examples:
    >>> _family_match(3 * 2**47 + 250, _FAMILY_BASES[0])
    True
    >>> _family_match(1.5e15, _FAMILY_BASES[0])
    False
  """
  if isinstance(value, (int, np.integer)) and not isinstance(value, bool):
    v = int(value)
    k = (v + base // 2) // base
    return (
      1 <= k <= DCGM_BLANK_SUM_MAX_TERMS
      and 0 <= v - k * base <= DCGM_BLANK_SUM_MAX_RESIDUAL
    )
  try:
    v = float(value)
  except TypeError, ValueError, OverflowError:
    return False
  if not np.isfinite(v):
    return False
  k = float(np.floor(v / base + 0.5))
  r = v - k * base
  return (
    1.0 <= k <= DCGM_BLANK_SUM_MAX_TERMS
    and -abs(v) * _FLOAT_REL_TOL <= r <= DCGM_BLANK_SUM_MAX_RESIDUAL
  )


def is_dcgm_fp64_blank(value: Any) -> bool:
  """
  True when ``value`` is an FP64 blank-family member (or a sum of members).

  Args:
    value (Any): Value to inspect (typically a numeric scalar).

  Returns:
    bool: True for k x 2**47 plus a small residual (blank-family members
    and their sums), else False.

  Examples:
    >>> is_dcgm_fp64_blank(DCGM_FP64_BLANK + 2.0), is_dcgm_fp64_blank(1.5e15)
    (True, False)
  """
  return _family_match(value, _FAMILY_BASES[0])


def is_dcgm_int64_blank(value: Any) -> bool:
  """
  True when ``value`` is an INT64 blank-family member (or a sum of members).

  Accepts int or float storage (archives often promote i64 gauges to
  float64, where every member rounds to 2**63).

  Args:
    value (Any): Value to inspect (typically a numeric scalar).

  Returns:
    bool: True for k x ``DCGM_INT64_BLANK`` plus a small residual, else
    False.

  Examples:
    >>> is_dcgm_int64_blank(DCGM_INT64_BLANK + 1), is_dcgm_int64_blank(100)
    (True, False)
  """
  return _family_match(value, _FAMILY_BASES[1])


def is_dcgm_numeric_blank(value: Any) -> bool:
  """
  True when ``value`` is FP64- or INT64-blank family (either implies missing).

  Args:
    value (Any): Value to inspect (typically a numeric scalar).

  Returns:
    bool: True or False for this check.

  Examples:
    >>> is_dcgm_numeric_blank(float(DCGM_INT64_BLANK))
    True
    >>> is_dcgm_numeric_blank(2.0**47 + 1e9)
    False
  """
  return is_dcgm_fp64_blank(value) or is_dcgm_int64_blank(value)


def dcgm_blank_mask(values: Any) -> np.ndarray:
  """
  Vectorized :func:`is_dcgm_numeric_blank` over float64 storage.

  Args:
    values (Any): Numeric series or ndarray of DCGM telemetry; never mutated.

  Returns:
    np.ndarray: Boolean mask, True at blank-family entries (NaN is False).

  Examples:
    >>> dcgm_blank_mask([1.5e15, DCGM_FP64_BLANK, float("nan")]).tolist()
    [False, True, False]
  """
  v = np.asarray(values, dtype=np.float64)
  mask = np.zeros(v.shape, dtype=bool)
  tol = np.abs(v) * _FLOAT_REL_TOL
  with np.errstate(invalid="ignore", over="ignore"):
    for base in _FAMILY_BASES:
      k = np.floor(v / base + 0.5)
      r = v - k * base
      mask |= (
        (k >= 1.0)
        & (k <= DCGM_BLANK_SUM_MAX_TERMS)
        & (r >= -tol)
        & (r <= DCGM_BLANK_SUM_MAX_RESIDUAL)
      )
  return mask


def nan_out_dcgm_numeric_blanks(values: Any) -> np.ndarray:
  """
  Replace DCGM blank-family entries with NaN on a float64 copy.

  Args:
    values (Any): Numeric series or ndarray of DCGM telemetry; never mutated.

  Returns:
    np.ndarray: Float64 array with blank-family entries set to NaN.

  Examples:
    >>> nan_out_dcgm_numeric_blanks([1.0, DCGM_FP64_BLANK, 1.5e15]).tolist()
    [1.0, nan, 1500000000000000.0]
    >>> nan_out_dcgm_numeric_blanks([]).tolist()
    []
  """
  out = np.array(values, dtype=np.float64, copy=True)
  out[dcgm_blank_mask(out)] = np.nan
  return out
