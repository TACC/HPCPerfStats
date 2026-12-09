"""Unit tests for roofline plot diagnostics and fallbacks."""

import pandas as pd
import pytest

from hpcperfstats.analysis.metrics.lib.plot.roofline import (
  GPU_ROOFLINE_BW_AXIS_LINK,
  GPU_ROOFLINE_BW_AXIS_MEMORY,
  GPU_ROOFLINE_TITLE_LINK,
  GPU_ROOFLINE_TITLE_MEMORY,
  ROOFLINE_NOMINAL_PEAKS_INVALID_REASON,
  _build_roofline_figure,
  plot_and_reason_gpu_roofline_from_jid_table,
  plot_and_reason_roofline_from_jid_table,
)
from hpcperfstats.analysis.metrics.tests.columnar_testing import (
  MockJobTable,
  points_from_df,
)


def _agg_frame(rows, *, group_by_dev=False):
  """
  Build a mock aggregate DataFrame.

  ``rows`` may be ``(host, time, sum_val)`` or ``(host, time, dev, sum_val)``.
  When ``group_by_dev`` is True and rows omit ``dev``, fill ``dev`` with ``''``.
  """
  if not rows:
    cols = (
      ["host", "time", "dev", "sum_val"]
      if group_by_dev
      else ["host", "time", "sum_val"]
    )
    return pd.DataFrame(columns=cols)
  first = rows[0]
  if len(first) == 4:
    df = pd.DataFrame(rows, columns=["host", "time", "dev", "sum_val"])
  else:
    df = pd.DataFrame(rows, columns=["host", "time", "sum_val"])
  if group_by_dev and "dev" not in df.columns:
    df = df.copy()
    df.insert(2, "dev", "")
  return df


def _make_jt(base_rows, agg_map):
  """Create mock jid_table with host/time base rows and aggregate map keyed by (typ, val_col)."""

  def get_host_time_df():
    return pd.DataFrame(base_rows, columns=["host", "time"])

  def get_aggregate_df(typ, val_col, events, conv=1.0, group_by_dev=False):
    del events, conv
    rows = agg_map.get((typ, val_col), [])
    return _agg_frame(rows, group_by_dev=group_by_dev)

  jt = MockJobTable()
  jt.host_list = ["n1.cluster"]
  jt.get_host_time_df.side_effect = get_host_time_df
  jt.get_aggregate_df.side_effect = get_aggregate_df
  return jt


def test_roofline_reports_missing_counter_reason():
  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  jt = _make_jt([("n1.cluster", t0)], {})
  fig, reason = plot_and_reason_roofline_from_jid_table(jt)
  assert fig is None
  assert "Missing roofline counters in host_data" in reason
  assert "Attempted:" in reason


def test_roofline_reports_missing_reason_when_only_value_counters_exist():
  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  jt = _make_jt(
    [("n1.cluster", t0)],
    {
      ("amd64_pmc", "value"): [("n1.cluster", t0, 1000.0)],
      ("amd64_df", "value"): [("n1.cluster", t0, 100.0)],
    },
  )
  fig, reason = plot_and_reason_roofline_from_jid_table(jt)
  assert fig is None
  assert reason is not None
  assert "Missing roofline counters in host_data" in reason


def test_roofline_intel_succeeds_with_non_skx_imc_bandwidth():
  """Intel roofline uses first IMC type in INTEL_IMC_STATS_TYPES with CAS data (e.g. HSW)."""
  import pandas as pd

  from hpcperfstats.analysis.metrics.lib.plot.roofline import (
    plot_and_reason_roofline_from_jid_table,
  )
  from hpcperfstats.dbload.lib.monitor_naming.resolve import (
    imc_types_probe_order,
  )

  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  empty = pd.DataFrame(columns=["host", "time", "sum_val"])
  hsw_canon = "intel_x86_uncore_imc_hsw"
  hsw_legacy = "intel_hsw_imc"
  cas_pairs = (
    ("dram_cas_reads", "dram_cas_writes"),
    ("CAS_READS", "CAS_WRITES"),
  )
  core_pmcs = (
    "intel_x86_pmc_gpr8",
    "intel_8pmc3",
    "intel_4pmc3",
  )

  def get_aggregate_df(typ, val_col, events, conv=1.0, group_by_dev=False):
    del conv
    if val_col != "arc":
      return empty
    if typ in ("amd64_pmc", "amd64_df", "amd_x86_pmc", "amd_x86_uncore_df"):
      return empty
    if typ in core_pmcs:
      if len(events) > 3:
        return pd.DataFrame(
          [("n1.cluster", t0, 3.0)],
          columns=["host", "time", "sum_val"],
        )
      return empty
    if typ in (hsw_canon, hsw_legacy):
      ev = list(events)
      if any(ev == list(rw) for rw in cas_pairs):
        return pd.DataFrame(
          [("n1.cluster", t0, 0.5)],
          columns=["host", "time", "sum_val"],
        )
    return empty

  jt = MockJobTable()
  jt.host_list = ["n1.cluster"]
  jt.get_host_time_df.return_value = pd.DataFrame(
    [("n1.cluster", t0)], columns=["host", "time"]
  )
  jt.get_aggregate_df.side_effect = get_aggregate_df

  fig, reason = plot_and_reason_roofline_from_jid_table(jt)
  assert fig is not None
  assert reason is None
  assert hsw_canon in imc_types_probe_order()


def test_roofline_spr_hbm_cas_only_yields_bandwidth():
  """SPR with only hbm_cas_* still produces Intel roofline BW."""
  import pandas as pd

  from hpcperfstats.analysis.metrics.lib.columnar.roofline_series import (
    _intel_imc_bw as _intel_imc_bw_gb,
  )
  from hpcperfstats.analysis.metrics.lib.plot.roofline import (
    plot_and_reason_roofline_from_jid_table,
  )

  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  empty = pd.DataFrame(columns=["host", "time", "sum_val"])
  spr = "intel_x86_uncore_imc_spr"
  core_pmcs = ("intel_x86_pmc_gpr8", "intel_8pmc3", "intel_4pmc3")

  def get_aggregate_df(typ, val_col, events, conv=1.0, group_by_dev=False):
    del conv
    if val_col != "arc":
      return empty
    if typ in ("amd64_pmc", "amd64_df", "amd_x86_pmc", "amd_x86_uncore_df"):
      return empty
    if typ in core_pmcs:
      if len(events) > 3:
        return pd.DataFrame(
          [("n1.cluster", t0, 3.0)],
          columns=["host", "time", "sum_val"],
        )
      return empty
    if typ == spr and list(events) == ["hbm_cas_reads", "hbm_cas_writes"]:
      return pd.DataFrame(
        [("n1.cluster", t0, 0.75)], columns=["host", "time", "sum_val"]
      )
    return empty

  jt = MockJobTable()
  jt.host_list = ["n1.cluster"]
  jt.get_host_time_df.return_value = pd.DataFrame(
    [("n1.cluster", t0)], columns=["host", "time"]
  )
  jt.get_aggregate_df.side_effect = get_aggregate_df

  bw = _intel_imc_bw_gb(jt, [])
  assert bw is not None
  assert abs(float(bw.sum_val[0]) - 0.75) < 1e-12

  fig, reason = plot_and_reason_roofline_from_jid_table(jt)
  assert fig is not None
  assert reason is None


def test_roofline_spr_sums_dram_and_hbm_cas_bandwidth():
  """SPR with both CAS families sums DDR+HBM for measured BW."""
  import pandas as pd

  from hpcperfstats.analysis.metrics.lib.columnar.roofline_series import (
    _intel_imc_bw as _intel_imc_bw_gb,
  )

  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  empty = pd.DataFrame(columns=["host", "time", "sum_val"])
  spr = "intel_x86_uncore_imc_spr"

  def get_aggregate_df(typ, val_col, events, conv=1.0, group_by_dev=False):
    del conv, val_col
    if typ != spr:
      return empty
    if list(events) == ["dram_cas_reads", "dram_cas_writes"]:
      return pd.DataFrame(
        [("n1.cluster", t0, 1.0)], columns=["host", "time", "sum_val"]
      )
    if list(events) == ["hbm_cas_reads", "hbm_cas_writes"]:
      return pd.DataFrame(
        [("n1.cluster", t0, 2.0)], columns=["host", "time", "sum_val"]
      )
    return empty

  jt = MockJobTable()
  jt.get_aggregate_df.side_effect = get_aggregate_df
  bw = _intel_imc_bw_gb(jt, [])
  assert bw is not None
  assert abs(float(bw.sum_val[0]) - 3.0) < 1e-12


def test_roofline_succeeds_with_cpu_counter_metrics_flops_and_imc_bw():
  """Intel roofline FLOPS can come from cpu_counter_metrics (aligned with avg_flops)."""
  from hpcperfstats.dbload.lib.monitor_naming.canonical import (
    INTEL_FP_ARITH_ALL_EVENTS,
  )

  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  base = pd.DataFrame([("n1.cluster", t0)], columns=["host", "time"])
  empty = pd.DataFrame(columns=["host", "time", "sum_val"])
  hsw = "intel_hsw_imc"
  fp_events = list(INTEL_FP_ARITH_ALL_EVENTS)

  def get_aggregate_df(typ, val_col, events, conv=1.0, group_by_dev=False):
    del conv
    if val_col != "arc":
      return empty
    if typ in ("amd64_pmc", "amd64_df"):
      return empty
    if typ in ("intel_8pmc3", "intel_4pmc3"):
      return empty
    if typ == "cpu_counter_metrics" and list(events) == fp_events:
      return pd.DataFrame(
        [("n1.cluster", t0, 4.0)], columns=["host", "time", "sum_val"]
      )
    if typ == hsw and list(events) == ["CAS_READS", "CAS_WRITES"]:
      return pd.DataFrame(
        [("n1.cluster", t0, 0.5)], columns=["host", "time", "sum_val"]
      )
    return empty

  jt = MockJobTable()
  jt.host_list = ["n1.cluster"]
  jt.get_host_time_df.return_value = base
  jt.get_aggregate_df.side_effect = get_aggregate_df

  fig, reason = plot_and_reason_roofline_from_jid_table(jt)
  assert fig is not None
  assert reason is None


def test_roofline_succeeds_with_arm_dcgm_approx_metrics():
  """ARM fallback uses host_cpu_hw arm_est_flops + arm_dram_bw_bytes."""
  from hpcperfstats.dbload.lib.monitor_naming.resolve import (
    arm_dram_bw_event_names,
  )

  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  base = pd.DataFrame([("n1.cluster", t0)], columns=["host", "time"])
  empty = pd.DataFrame(columns=["host", "time", "sum_val"])
  dram_events = list(arm_dram_bw_event_names())

  def get_aggregate_df(typ, val_col, events, conv=1.0, group_by_dev=False):
    del conv
    if val_col != "arc":
      return empty
    if typ == "cpu_counter_metrics" and list(events) == ["ARM_EST_FLOPS"]:
      return pd.DataFrame(
        [("n1.cluster", t0, 6.0)], columns=["host", "time", "sum_val"]
      )
    if typ == "cpu_counter_metrics" and list(events) == dram_events:
      return pd.DataFrame(
        [("n1.cluster", t0, 2.0)], columns=["host", "time", "sum_val"]
      )
    return empty

  jt = MockJobTable()
  jt.host_list = ["n1.cluster"]
  jt.get_host_time_df.return_value = base
  jt.get_aggregate_df.side_effect = get_aggregate_df

  fig, reason = plot_and_reason_roofline_from_jid_table(jt)
  assert fig is not None
  assert reason is None


def test_roofline_succeeds_with_arm_dcgm_lowercase_dram_bw_only():
  """Live monitor KEY arm_dram_bw_bytes (no uppercase) still pairs with FLOPS."""
  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  base = pd.DataFrame([("n1.cluster", t0)], columns=["host", "time"])
  empty = pd.DataFrame(columns=["host", "time", "sum_val"])

  def get_aggregate_df(typ, val_col, events, conv=1.0, group_by_dev=False):
    del conv
    if val_col != "arc":
      return empty
    if typ in ("host_cpu_hw", "cpu_counter_metrics") and list(events) == [
      "arm_est_flops"
    ]:
      return pd.DataFrame(
        [("n1.cluster", t0, 6.0)], columns=["host", "time", "sum_val"]
      )
    if typ in (
      "host_cpu_hw",
      "cpu_counter_metrics",
    ) and "arm_dram_bw_bytes" in list(events):
      return pd.DataFrame(
        [("n1.cluster", t0, 2.0)], columns=["host", "time", "sum_val"]
      )
    # Monitor 3.1 direct-perf rows always carry the PMU enabled time.
    if typ == "host_cpu_hw" and list(events) == ["pmu_enabled_time"]:
      return pd.DataFrame(
        [("n1.cluster", t0, 72.0e9)], columns=["host", "time", "sum_val"]
      )
    return empty

  jt = MockJobTable()
  jt.host_list = ["n1.cluster"]
  jt.get_host_time_df.return_value = base
  jt.get_aggregate_df.side_effect = get_aggregate_df

  fig, reason = plot_and_reason_roofline_from_jid_table(jt)
  assert fig is not None
  assert reason is None


def test_roofline_uses_arm_imc_cas_bandwidth_when_present():
  """ARM path accepts arm_imc CAS counters for bandwidth."""
  from hpcperfstats.dbload.lib.monitor_naming.canonical import (
    INTEL_FP_ARITH_ALL_EVENTS,
  )

  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  base = pd.DataFrame([("n1.cluster", t0)], columns=["host", "time"])
  empty = pd.DataFrame(columns=["host", "time", "sum_val"])
  fp_events = list(INTEL_FP_ARITH_ALL_EVENTS)

  def get_aggregate_df(typ, val_col, events, conv=1.0, group_by_dev=False):
    del conv
    if val_col != "arc":
      return empty
    if typ == "cpu_counter_metrics" and list(events) == fp_events:
      return pd.DataFrame(
        [("n1.cluster", t0, 5.0)], columns=["host", "time", "sum_val"]
      )
    if typ == "arm_imc" and list(events) == ["CAS_READS", "CAS_WRITES"]:
      return pd.DataFrame(
        [("n1.cluster", t0, 0.75)], columns=["host", "time", "sum_val"]
      )
    return empty

  jt = MockJobTable()
  jt.host_list = ["n1.cluster"]
  jt.get_host_time_df.return_value = base
  jt.get_aggregate_df.side_effect = get_aggregate_df

  fig, reason = plot_and_reason_roofline_from_jid_table(jt)
  assert fig is not None
  assert reason is None


def test_gpu_roofline_succeeds_with_nvidia_arc_counters():
  """GPU roofline falls back to link arc when mem rate is absent."""
  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  jt = _make_jt([("n1.cluster", t0)], {})

  def get_aggregate_df(typ, val_col, events, conv=1.0, group_by_dev=False):
    del conv
    if (
      typ == "nvidia_gpu" and val_col == "arc" and list(events) == ["gpu_flops"]
    ):
      return _agg_frame([("n1.cluster", t0, 20.0)], group_by_dev=group_by_dev)
    if (
      typ == "nvidia_gpu"
      and val_col == "arc"
      and list(events) == ["gpu_io_link_total_bytes"]
    ):
      return _agg_frame([("n1.cluster", t0, 5.0)], group_by_dev=group_by_dev)
    return _agg_frame([], group_by_dev=group_by_dev)

  jt.get_aggregate_df.side_effect = get_aggregate_df
  fig, reason, bw_axis = plot_and_reason_gpu_roofline_from_jid_table(jt)
  assert fig is not None
  assert reason is None
  assert bw_axis == GPU_ROOFLINE_BW_AXIS_LINK
  assert fig.title.text == GPU_ROOFLINE_TITLE_LINK


def test_gpu_roofline_two_devices_yield_two_scatter_points():
  """Multi-GPU host: one roofline point per (host, dev, time), not a host sum."""
  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  jt = _make_jt([("n1.cluster", t0)], {})

  def get_aggregate_df(typ, val_col, events, conv=1.0, group_by_dev=False):
    del conv
    assert group_by_dev is True
    if (
      typ == "nvidia_gpu" and val_col == "arc" and list(events) == ["gpu_flops"]
    ):
      return _agg_frame(
        [
          ("n1.cluster", t0, "0", 10.0),
          ("n1.cluster", t0, "1", 30.0),
        ],
        group_by_dev=True,
      )
    if (
      typ == "nvidia_gpu"
      and val_col == "value"
      and list(events) == ["gpu_mem_bw_bytes_rate"]
    ):
      # Mock ignores ``conv``; return already-scaled GiB/s like link-path fixtures.
      return _agg_frame(
        [
          ("n1.cluster", t0, "0", 2.0),
          ("n1.cluster", t0, "1", 4.0),
        ],
        group_by_dev=True,
      )
    return _agg_frame([], group_by_dev=True)

  jt.get_aggregate_df.side_effect = get_aggregate_df
  fig, reason, bw_axis = plot_and_reason_gpu_roofline_from_jid_table(jt)
  assert fig is not None
  assert reason is None
  assert bw_axis == GPU_ROOFLINE_BW_AXIS_MEMORY
  job_source = fig.renderers[1].data_source.data
  assert sorted(job_source["dev"]) == ["0", "1"]
  # Per-device rates: AI = flops_gf / bw_gb -> 10/2=5 and 30/4=7.5 (not host sum 40/6).
  ai_vals = sorted(float(x) for x in job_source["ai"])
  assert ai_vals == pytest.approx([5.0, 7.5])
  perf_vals = sorted(float(x) for x in job_source["perf"])
  assert perf_vals == pytest.approx([10.0, 30.0])
  assert "0" in job_source["dev_display"] and "1" in job_source["dev_display"]


def test_gpu_roofline_blank_dev_still_one_point_per_host_time():
  """Legacy empty ``dev`` remains a single bucket per hostxtime."""
  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  jt = _make_jt([("n1.cluster", t0)], {})

  def get_aggregate_df(typ, val_col, events, conv=1.0, group_by_dev=False):
    del conv
    if (
      typ == "nvidia_gpu" and val_col == "arc" and list(events) == ["gpu_flops"]
    ):
      return _agg_frame(
        [("n1.cluster", t0, "", 20.0)], group_by_dev=group_by_dev
      )
    if (
      typ == "nvidia_gpu"
      and val_col == "value"
      and list(events) == ["gpu_mem_bw_bytes_rate"]
    ):
      return _agg_frame(
        [("n1.cluster", t0, "", 5.0)], group_by_dev=group_by_dev
      )
    return _agg_frame([], group_by_dev=group_by_dev)

  jt.get_aggregate_df.side_effect = get_aggregate_df
  fig, reason, _bw_axis = plot_and_reason_gpu_roofline_from_jid_table(jt)
  assert fig is not None
  assert reason is None
  job_source = fig.renderers[1].data_source.data
  assert len(job_source["dev"]) == 1
  assert job_source["dev"][0] == ""
  assert job_source["dev_display"][0] == "-"


def test_gpu_roofline_prefers_mem_bw_when_both_mem_and_link_present():
  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  jt = _make_jt([("n1.cluster", t0)], {})

  def get_aggregate_df(typ, val_col, events, conv=1.0, group_by_dev=False):
    del conv
    if (
      typ == "nvidia_gpu" and val_col == "arc" and list(events) == ["gpu_flops"]
    ):
      return _agg_frame([("n1.cluster", t0, 20.0)], group_by_dev=group_by_dev)
    if (
      typ == "nvidia_gpu"
      and val_col == "value"
      and list(events) == ["gpu_mem_bw_bytes_rate"]
    ):
      return _agg_frame(
        [("n1.cluster", t0, 5.0 * (1024**3))],
        group_by_dev=group_by_dev,
      )
    if (
      typ == "nvidia_gpu"
      and val_col == "arc"
      and list(events) == ["gpu_io_link_total_bytes"]
    ):
      return _agg_frame([("n1.cluster", t0, 8.0)], group_by_dev=group_by_dev)
    return _agg_frame([], group_by_dev=group_by_dev)

  jt.get_aggregate_df.side_effect = get_aggregate_df
  fig, reason, bw_axis = plot_and_reason_gpu_roofline_from_jid_table(jt)
  assert fig is not None
  assert reason is None
  assert bw_axis == GPU_ROOFLINE_BW_AXIS_MEMORY
  assert fig.title.text == GPU_ROOFLINE_TITLE_MEMORY


def test_gpu_roofline_uses_flops_rate_when_gpu_flops_arc_absent():
  """Horizon-style: gpu_flops_rate + mem BW without cumulative gpu_flops arc."""
  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  jt = _make_jt([("n1.cluster", t0)], {})

  def get_aggregate_df(typ, val_col, events, conv=1.0, group_by_dev=False):
    del conv
    if (
      typ == "nvidia_gpu"
      and val_col == "value"
      and list(events) == ["gpu_flops_rate"]
    ):
      return pd.DataFrame(
        [("n1.cluster", t0, 20.0e9)],
        columns=["host", "time", "sum_val"],
      )
    if (
      typ == "nvidia_gpu"
      and val_col == "value"
      and list(events) == ["gpu_mem_bw_bytes_rate"]
    ):
      return pd.DataFrame(
        [("n1.cluster", t0, 5.0 * (1024**3))],
        columns=["host", "time", "sum_val"],
      )
    return pd.DataFrame(columns=["host", "time", "sum_val"])

  jt.get_aggregate_df.side_effect = get_aggregate_df
  fig, reason, bw_axis = plot_and_reason_gpu_roofline_from_jid_table(jt)
  assert fig is not None
  assert reason is None
  assert bw_axis == GPU_ROOFLINE_BW_AXIS_MEMORY
  assert fig.title.text == GPU_ROOFLINE_TITLE_MEMORY


def test_gpu_roofline_falls_back_to_directional_link_when_aggregate_missing():
  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  jt = _make_jt([("n1.cluster", t0)], {})
  directional = [
    "gpu_pcie_tx_bytes",
    "gpu_pcie_rx_bytes",
    "gpu_nvlink_tx_bytes",
    "gpu_nvlink_rx_bytes",
  ]

  def get_aggregate_df(typ, val_col, events, conv=1.0, group_by_dev=False):
    del conv
    if (
      typ == "nvidia_gpu" and val_col == "arc" and list(events) == ["gpu_flops"]
    ):
      return pd.DataFrame(
        [("n1.cluster", t0, 20.0)], columns=["host", "time", "sum_val"]
      )
    if typ == "nvidia_gpu" and val_col == "arc" and list(events) == directional:
      return pd.DataFrame(
        [("n1.cluster", t0, 4.0)], columns=["host", "time", "sum_val"]
      )
    return pd.DataFrame(columns=["host", "time", "sum_val"])

  jt.get_aggregate_df.side_effect = get_aggregate_df
  fig, reason, bw_axis = plot_and_reason_gpu_roofline_from_jid_table(jt)
  assert fig is not None
  assert reason is None
  assert bw_axis == GPU_ROOFLINE_BW_AXIS_LINK


def test_gpu_roofline_amd_mem_only_path():
  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  jt = _make_jt([("n1.cluster", t0)], {})

  def get_aggregate_df(typ, val_col, events, conv=1.0, group_by_dev=False):
    del conv
    if typ == "amd_gpu" and val_col == "arc" and list(events) == ["gpu_flops"]:
      return pd.DataFrame(
        [("n1.cluster", t0, 15.0)], columns=["host", "time", "sum_val"]
      )
    if (
      typ == "amd_gpu"
      and val_col == "value"
      and list(events) == ["gpu_mem_bw_bytes_rate"]
    ):
      return pd.DataFrame(
        [("n1.cluster", t0, 3.0 * (1024**3))],
        columns=["host", "time", "sum_val"],
      )
    return pd.DataFrame(columns=["host", "time", "sum_val"])

  jt.get_aggregate_df.side_effect = get_aggregate_df
  fig, reason, bw_axis = plot_and_reason_gpu_roofline_from_jid_table(jt)
  assert fig is not None
  assert reason is None
  assert bw_axis == GPU_ROOFLINE_BW_AXIS_MEMORY


def test_gpu_roofline_reports_missing_reason_when_bw_missing():
  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  jt = _make_jt([("n1.cluster", t0)], {})

  def get_aggregate_df(typ, val_col, events, conv=1.0, group_by_dev=False):
    del conv
    if (
      typ == "nvidia_gpu" and val_col == "arc" and list(events) == ["gpu_flops"]
    ):
      return pd.DataFrame(
        [("n1.cluster", t0, 10.0)], columns=["host", "time", "sum_val"]
      )
    return pd.DataFrame(columns=["host", "time", "sum_val"])

  jt.get_aggregate_df.side_effect = get_aggregate_df
  fig, reason, bw_axis = plot_and_reason_gpu_roofline_from_jid_table(jt)
  assert fig is None
  assert "Missing strict GPU roofline counters in host_data" in reason
  assert bw_axis is None
  assert (
    "gpu_mem_bw_bytes_rate" in reason or "gpu_io_link_total_bytes" in reason
  )


def test_gpu_roofline_succeeds_for_nvidia_when_flops_and_link_arc_present():
  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  jt = _make_jt([("n1.cluster", t0)], {})

  def get_aggregate_df(typ, val_col, events, conv=1.0, group_by_dev=False):
    del conv
    if val_col != "arc":
      return pd.DataFrame(columns=["host", "time", "sum_val"])
    if typ == "nvidia_gpu" and list(events) == ["gpu_flops"]:
      return pd.DataFrame(
        [("n1.cluster", t0, 40.0)], columns=["host", "time", "sum_val"]
      )
    if typ == "nvidia_gpu" and list(events) == ["gpu_io_link_total_bytes"]:
      return pd.DataFrame(
        [("n1.cluster", t0, 8.0)], columns=["host", "time", "sum_val"]
      )
    return pd.DataFrame(columns=["host", "time", "sum_val"])

  jt.get_aggregate_df.side_effect = get_aggregate_df
  fig, reason, _bw_axis = plot_and_reason_gpu_roofline_from_jid_table(jt)
  assert fig is not None
  assert reason is None


def test_gpu_roofline_uses_inferred_peaks_when_explicit_args_missing(
  monkeypatch,
):
  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  jt = _make_jt([("n1.cluster", t0)], {})

  def get_aggregate_df(typ, val_col, events, conv=1.0, group_by_dev=False):
    del conv
    if val_col != "arc":
      return pd.DataFrame(columns=["host", "time", "sum_val"])
    if typ == "nvidia_gpu" and list(events) == ["gpu_flops"]:
      return pd.DataFrame(
        [("n1.cluster", t0, 40.0)], columns=["host", "time", "sum_val"]
      )
    if typ == "nvidia_gpu" and list(events) == ["gpu_io_link_total_bytes"]:
      return pd.DataFrame(
        [("n1.cluster", t0, 8.0)], columns=["host", "time", "sum_val"]
      )
    return pd.DataFrame(columns=["host", "time", "sum_val"])

  jt.get_aggregate_df.side_effect = get_aggregate_df

  monkeypatch.setattr(
    "hpcperfstats.analysis.metrics.lib.plot.roofline.infer_gpu_roofline_peak_flops_and_bw_gbps",
    lambda _jt, bw_axis=None: (321.0, 12.5),
  )
  fig, reason, _bw_axis = plot_and_reason_gpu_roofline_from_jid_table(jt)
  assert fig is not None, reason
  roof_renderer = fig.renderers[0]
  assert max(roof_renderer.data_source.data["perf"]) == 321.0


def test_gpu_roofline_explicit_peak_args_override_inferred_peaks(monkeypatch):
  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  jt = _make_jt([("n1.cluster", t0)], {})

  def get_aggregate_df(typ, val_col, events, conv=1.0, group_by_dev=False):
    del conv
    if val_col != "arc":
      return pd.DataFrame(columns=["host", "time", "sum_val"])
    if typ == "nvidia_gpu" and list(events) == ["gpu_flops"]:
      return pd.DataFrame(
        [("n1.cluster", t0, 40.0)], columns=["host", "time", "sum_val"]
      )
    if typ == "nvidia_gpu" and list(events) == ["gpu_io_link_total_bytes"]:
      return pd.DataFrame(
        [("n1.cluster", t0, 8.0)], columns=["host", "time", "sum_val"]
      )
    return pd.DataFrame(columns=["host", "time", "sum_val"])

  jt.get_aggregate_df.side_effect = get_aggregate_df
  monkeypatch.setattr(
    "hpcperfstats.analysis.metrics.lib.plot.roofline.infer_gpu_roofline_peak_flops_and_bw_gbps",
    lambda _jt, bw_axis=None: (321.0, 12.5),
  )
  fig, reason, _bw_axis = plot_and_reason_gpu_roofline_from_jid_table(
    jt, peak_flops_gf=111.0, peak_bw_gb=7.0
  )
  assert fig is not None, reason
  roof_renderer = fig.renderers[0]
  assert max(roof_renderer.data_source.data["perf"]) == pytest.approx(111.0)


def test_gpu_roofline_no_traceback_when_hw_peak_bw_is_zero():
  """Zero roofline_hw_peak BW must not raise in GPU roofline prewarm path."""
  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  jt = _make_jt([("n1.cluster", t0)], {})
  jt.schema = {"roofline_hw_peak": [], "nvidia_gpu": []}

  def get_aggregate_df(typ, val_col, events, conv=1.0, group_by_dev=False):
    del conv
    evl = list(events)
    if typ == "roofline_hw_peak" and val_col == "value":
      if evl == ["gpu_peak_fp64_flops_per_s"]:
        return pd.DataFrame(
          [("n1.cluster", t0, 4_000_000_000_000.0)],
          columns=["host", "time", "sum_val"],
        )
      if evl == ["gpu_peak_io_link_bw_bytes_per_s"]:
        return pd.DataFrame(
          [("n1.cluster", t0, 0.0)],
          columns=["host", "time", "sum_val"],
        )
      if evl == ["gpu_peak_mem_bw_bytes_per_s"]:
        return pd.DataFrame(
          [("n1.cluster", t0, 0.0)],
          columns=["host", "time", "sum_val"],
        )
    if (
      typ == "nvidia_gpu" and val_col == "arc" and list(events) == ["gpu_flops"]
    ):
      return pd.DataFrame(
        [("n1.cluster", t0, 20.0)], columns=["host", "time", "sum_val"]
      )
    if (
      typ == "nvidia_gpu"
      and val_col == "arc"
      and list(events) == ["gpu_io_link_total_bytes"]
    ):
      return pd.DataFrame(
        [("n1.cluster", t0, 5.0)], columns=["host", "time", "sum_val"]
      )
    return pd.DataFrame(columns=["host", "time", "sum_val"])

  jt.get_aggregate_df.side_effect = get_aggregate_df
  fig, reason, _bw_axis = plot_and_reason_gpu_roofline_from_jid_table(jt)
  assert fig is not None
  assert reason is None


def test_plot_and_reason_gpu_rejects_explicit_zero_peak_bw():
  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  jt = _make_jt([("n1.cluster", t0)], {})

  def get_aggregate_df(typ, val_col, events, conv=1.0, group_by_dev=False):
    del conv
    if (
      typ == "nvidia_gpu" and val_col == "arc" and list(events) == ["gpu_flops"]
    ):
      return pd.DataFrame(
        [("n1.cluster", t0, 20.0)], columns=["host", "time", "sum_val"]
      )
    if (
      typ == "nvidia_gpu"
      and val_col == "arc"
      and list(events) == ["gpu_io_link_total_bytes"]
    ):
      return pd.DataFrame(
        [("n1.cluster", t0, 5.0)], columns=["host", "time", "sum_val"]
      )
    return pd.DataFrame(columns=["host", "time", "sum_val"])

  jt.get_aggregate_df.side_effect = get_aggregate_df
  fig, reason, _bw_axis = plot_and_reason_gpu_roofline_from_jid_table(
    jt, peak_flops_gf=100.0, peak_bw_gb=0.0
  )
  assert fig is None
  assert reason == ROOFLINE_NOMINAL_PEAKS_INVALID_REASON


def test_plot_and_reason_cpu_rejects_explicit_zero_peak_bw():
  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  from hpcperfstats.dbload.lib.monitor_naming.canonical import (
    INTEL_FP_ARITH_ALL_EVENTS,
  )

  base = pd.DataFrame([("n1.cluster", t0)], columns=["host", "time"])
  empty = pd.DataFrame(columns=["host", "time", "sum_val"])
  hsw = "intel_hsw_imc"
  fp_events = list(INTEL_FP_ARITH_ALL_EVENTS)

  def get_aggregate_df(typ, val_col, events, conv=1.0, group_by_dev=False):
    del conv
    if val_col != "arc":
      return empty
    if typ in ("amd64_pmc", "amd64_df"):
      return empty
    if typ in ("intel_8pmc3", "intel_4pmc3"):
      return empty
    if typ == "cpu_counter_metrics" and list(events) == fp_events:
      return pd.DataFrame(
        [("n1.cluster", t0, 4.0)], columns=["host", "time", "sum_val"]
      )
    if typ == hsw and list(events) == ["CAS_READS", "CAS_WRITES"]:
      return pd.DataFrame(
        [("n1.cluster", t0, 0.5)], columns=["host", "time", "sum_val"]
      )
    return empty

  jt = MockJobTable()
  jt.host_list = ["n1.cluster"]
  jt.get_host_time_df.return_value = base
  jt.get_aggregate_df.side_effect = get_aggregate_df

  fig, reason = plot_and_reason_roofline_from_jid_table(
    jt, peak_flops_gf=500.0, peak_bw_gb=0.0
  )
  assert fig is None
  assert reason == ROOFLINE_NOMINAL_PEAKS_INVALID_REASON


def test_build_roofline_figure_returns_none_for_nonpositive_peaks():
  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  df = pd.DataFrame(
    {
      "host": ["n1.cluster"],
      "time": [t0],
      "flops_gf": [10.0],
      "bw_gb": [2.0],
    }
  )
  points = points_from_df(df)
  assert (
    _build_roofline_figure(
      points,
      peak_flops_gf=100.0,
      peak_bw_gb=0.0,
      title="t",
      help_plot_key="jobDetailPlot_roofline_cpu",
    )
    is None
  )
  assert (
    _build_roofline_figure(
      points,
      peak_flops_gf=float("nan"),
      peak_bw_gb=10.0,
      title="t",
      help_plot_key="jobDetailPlot_roofline_cpu",
    )
    is None
  )


def test_roofline_log_axes_use_plain_decimal_ticks():
  """Both log axes label ticks as plain decimals, never 10^n exponents."""
  from bokeh.models import BasicTickFormatter, LogAxis

  t0 = pd.Timestamp("2024-06-01 12:00:00+00:00")
  df = pd.DataFrame(
    {
      "host": ["n1.cluster"],
      "time": [t0],
      "flops_gf": [10.0],
      "bw_gb": [2.0],
    }
  )
  fig = _build_roofline_figure(
    points_from_df(df),
    peak_flops_gf=100.0,
    peak_bw_gb=10.0,
    title="t",
  )
  for axis in (fig.xaxis[0], fig.yaxis[0]):
    assert isinstance(axis, LogAxis)
    assert isinstance(axis.formatter, BasicTickFormatter)
    assert axis.formatter.use_scientific is False
    assert axis.formatter.precision >= 4
