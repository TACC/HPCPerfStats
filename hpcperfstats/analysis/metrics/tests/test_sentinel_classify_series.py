"""SentinelProfile / classify_series: clean, transient and static series.

A host series is clean without sentinel samples, transient when its covered
share (valid plus bridged samples) is at least ``metrics_sentinel_min_coverage``,
and static below the floor or when a static-kind code (counter not present,
not built, permission denied) is all it has.
"""

from __future__ import annotations

import pytest

from hpcperfstats.analysis.metrics.lib.sentinel_profile import (
  CLEAN,
  STATIC,
  TRANSIENT,
  SentinelConfig,
  SentinelProfile,
  classify_series,
)


def test_no_sentinel_samples_is_clean():
  assert classify_series(SentinelProfile(10, 0, 0, {}), 0.5) == CLEAN


@pytest.mark.parametrize(
  ("valid", "gap", "expected"),
  [(5, 5, TRANSIENT), (49, 51, STATIC), (50, 50, TRANSIENT), (1, 0, CLEAN)],
)
def test_coverage_floor_boundary(valid, gap, expected):
  """Exactly at the floor is transient; just under it is static."""
  prof = SentinelProfile(valid, 0, gap, {-3: gap} if gap else {})
  assert classify_series(prof, 0.5) == expected


def test_bridged_samples_count_as_covered():
  """Bridged samples recover the activity: 2 valid + 8 bridged = 100 %."""
  prof = SentinelProfile(2, 8, 0, {-3: 8})
  assert prof.valid_frac == 1.0
  assert classify_series(prof, 0.5) == TRANSIENT


@pytest.mark.parametrize("code", [-2, -4, -10])
def test_static_kind_code_without_valid_samples_is_static(code):
  """A static-kind code with no covered sample is static even at floor 0."""
  assert classify_series(SentinelProfile(0, 0, 3, {code: 3}), 0.0) == STATIC


def test_transient_code_without_valid_samples_static_only_by_floor():
  """READ_FAILED alone is static through coverage, not through its kind."""
  prof = SentinelProfile(0, 0, 3, {-3: 3})
  assert classify_series(prof, 0.0) == TRANSIENT
  assert classify_series(prof, 0.5) == STATIC


def test_static_kind_code_with_valid_samples_is_transient():
  prof = SentinelProfile(8, 0, 2, {-2: 2})
  assert classify_series(prof, 0.5) == TRANSIENT


def test_config_defaults_match_ini_registry():
  """The fold defaults and the INI registry defaults are the same values."""
  import hpcperfstats.dbload.lib.conf_parser as cfg

  d = SentinelConfig()
  for key, want in (
    ("metrics_sentinel_min_coverage", d.min_coverage),
    ("metrics_sentinel_partial_device_max_frac", d.partial_device_max_frac),
    ("metrics_sentinel_fill_max_gap_s", d.fill_max_gap_s),
    ("metrics_sentinel_fill_max_frac", d.fill_max_frac),
  ):
    assert float(cfg.INI_OPTION_DEFAULTS[key]) == want
  assert cfg.INI_OPTION_DEFAULTS["metrics_sentinel_scale_partial_sums"] == "no"
  assert d.scale_partial_sums is False


def _bridge_rows_loop(f, rows, code, vals, valid, eff):
  """Row-at-a-time reference of ``sentinel_profile._bridge_rows``."""
  import numpy as np

  from hpcperfstats.lib.monitor_sentinel import lookup

  n = rows.shape[0]
  bridged = np.zeros(n, dtype=bool)
  chain = list(
    zip(f.series_id[rows], f.host_id[rows], f.dev_id[rows], strict=True)
  )
  broken: dict[int, int] = {}
  for i in np.flatnonzero(code != 0).tolist():
    j = next((k for k in range(i, n) if code[k] == 0), n)
    if j >= n or chain[j] != chain[i]:
      continue
    if valid[j] and lookup(int(code[i])).bridge:
      bridged[i] = True
      eff[i] = vals[j]
    else:
      broken[j] = int(code[i])
  for j, c in broken.items():
    code[j] = c
    valid[j] = False
  return bridged


@pytest.mark.parametrize("seed", range(6))
def test_rotated_out_bridge_rows_vectorized_matches_row_loop(seed):
  """ROTATED_OUT (-14) puts most rows of a rotated key on the bridge path;
  the vectorized ``_bridge_rows`` keeps the row loop's states exactly
  (bridged rows, effective rates, the code a chain break hands on)."""
  import numpy as np

  from hpcperfstats.analysis.metrics.lib.columnar.jobframe import JobFrame
  from hpcperfstats.analysis.metrics.lib.sentinel_profile import _bridge_rows

  rng = np.random.default_rng(seed)
  recs = []
  for h in range(3):
    for dev in (None, "1"):
      for t in range(40):
        code = rng.choice([0, 0, -14, -14, -3, -2, -13, -99])
        arc = None if code or rng.random() < 0.1 else float(rng.random())
        recs.append(
          (
            t * 1_000_000,
            f"h{h}",
            "host_cpu_hw",
            "e",
            dev,
            1,
            float(code) if code else 5.0,
            arc,
            None,
          )
        )
  f = JobFrame.from_records("1", recs)
  rows = np.arange(f.time_us.size)
  code = f.sentinel[rows].astype(np.int64)
  vals = f.arc[rows].astype(np.float64)
  valid = (code == 0) & ~np.isnan(vals)
  eff = np.where(valid, vals, 0.0)
  want = [code.copy(), valid.copy(), eff.copy()]
  want_b = _bridge_rows_loop(f, rows, want[0], vals, want[1], want[2])
  got_b = _bridge_rows(f, rows, code, vals, valid, eff)
  assert got_b.tolist() == want_b.tolist()
  assert code.tolist() == want[0].tolist()
  assert valid.tolist() == want[1].tolist()
  assert np.array_equal(eff, want[2], equal_nan=True)
  assert got_b.any() and (code[(f.sentinel[rows] == 0)] != 0).any()
