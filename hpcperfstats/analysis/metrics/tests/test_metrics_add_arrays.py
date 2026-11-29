"""Tests for small pure helpers in metrics.py (no Django DB)."""

import numpy as np

from hpcperfstats.analysis.metrics.lib.metrics import _finite_amax


def test_finite_amax_returns_none_for_all_nan():
  assert _finite_amax([np.nan, np.nan]) is None


def test_finite_amax_ignores_nan():
  assert _finite_amax([np.nan, 5.0, np.nan]) == 5.0
