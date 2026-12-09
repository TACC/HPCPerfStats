"""Figure builders of the staff Power Usage and Efficiency page."""

from __future__ import annotations

import json

import pytest
from bokeh.embed import json_item
from bokeh.models import BasicTickFormatter, LinearAxis

from hpcperfstats.analysis.metrics.lib.plot import power_efficiency_plot as pep

LABELS = ["2026-12-01", "2026-12-02", "2026-12-03"]

ENERGY_ROWS = [
  {
    "label": LABELS[0],
    "energy_kwh": 12345678.5,
    "cpu_gflop_per_wh": 0.25,
    "gpu_gflop_per_wh": 120000.0,
    "cpu_allocation_use_pct": 61.0,
    "gpu_util_pct": 44.0,
  },
  {
    "label": LABELS[1],
    "energy_kwh": None,
    "cpu_gflop_per_wh": None,
    "gpu_gflop_per_wh": None,
    "cpu_allocation_use_pct": None,
    "gpu_util_pct": None,
  },
  {
    "label": LABELS[2],
    "energy_kwh": 0.00001,
    "cpu_gflop_per_wh": 0.5,
    "gpu_gflop_per_wh": 90.0,
    "cpu_allocation_use_pct": 70.0,
    "gpu_util_pct": 50.0,
  },
]

PRECISION_ROWS = [
  {
    "label": LABELS[0],
    "cpu_fp64_instr": 2.0,
    "cpu_fp32_instr": 1.0,
    "gpu_fp64_active": 4.0,
    "gpu_tensor_active": 10.0,
    "gpu_tensor_hmma_active": 6.0,
  },
  {"label": LABELS[1]},
]

MACHINE_ROWS = [
  {"label": LABELS[0], "machine_use_pct": 80.0, "distinct_hosts": 984},
  {"label": LABELS[1], "machine_use_pct": None, "distinct_hosts": 0},
]

FLAG_ROWS = [
  {"label": LABELS[0], "flag_label": "SW power cap", "jobs": 3},
  {
    "label": LABELS[2],
    "flag_label": "HW slowdown (temp/power/Pstate)",
    "jobs": 1,
  },
  {"label": LABELS[2], "flag_label": "SW power cap", "jobs": 2},
]


def _figures(model):
  return list(getattr(model, "children", None) or [model])


def _assert_no_scientific_ticks(model):
  for fig in _figures(model):
    axes = [*fig.left, *fig.right, *fig.below, *fig.above]
    linear = [a for a in axes if isinstance(a, LinearAxis)]
    assert linear, "figure has no linear axis"
    for axis in linear:
      assert isinstance(axis.formatter, BasicTickFormatter)
      assert axis.formatter.use_scientific is False


def _serialized(model) -> str:
  return json.dumps(json_item(model))


@pytest.mark.parametrize(
  "build",
  [
    pep.energy_efficiency_figure,
    pep.machine_use_figure,
    pep.precision_mix_figure,
  ],
)
def test_power_efficiency_plot_empty_rows_give_none(build):
  assert build([]) is None


def test_power_efficiency_plot_indicator_empty_gives_none():
  assert pep.indicator_figure(LABELS, []) is None
  assert pep.indicator_figure([], FLAG_ROWS) is None


def test_power_efficiency_plot_energy_full_rows():
  fig = pep.energy_efficiency_figure(ENERGY_ROWS)
  _assert_no_scientific_ticks(fig)
  assert set(fig.extra_y_ranges) == {"gflop_per_wh", "percent"}
  text = _serialized(fig)
  assert "12,345,678.50" in text
  assert "120,000.00" in text
  plain = fig.renderers[0].data_source.data["energy_kwh_plain"]
  assert plain == ["12,345,678.50", "-", "0.00"]


def test_power_efficiency_plot_energy_omits_series_without_values():
  rows = [{"label": LABELS[0], "energy_kwh": 1.0, "gpu_util_pct": 10.0}]
  fig = pep.energy_efficiency_figure(rows)
  assert set(fig.extra_y_ranges) == {"percent"}
  legend = [item.label["value"] for item in fig.legend[0].items]
  assert "GPU utilization % (per GPU)" in legend
  assert "CPU GFLOP/Wh" not in legend


def test_power_efficiency_plot_machine_use():
  fig = pep.machine_use_figure(MACHINE_ROWS)
  _assert_no_scientific_ticks(fig)
  assert fig.y_range.end == 100
  assert "984.00" in _serialized(fig)


def test_power_efficiency_plot_precision_mix_shares_and_tensor_remainder():
  layout = pep.precision_mix_figure(PRECISION_ROWS)
  figures = _figures(layout)
  assert [f.title.text for f in figures] == [
    "CPU instruction mix (energy-weighted)",
    "GPU pipe mix (energy-weighted)",
  ]
  _assert_no_scientific_ticks(layout)
  gpu = figures[1]
  source = gpu.renderers[0].data_source.data
  # fp64 4 + hmma 6 + unattributed tensor 10-6=4 -> 14 total.
  assert source["gpu_fp64_active"][0] == pytest.approx(400 / 14)
  assert source["gpu_tensor_unattributed_active"][0] == pytest.approx(400 / 14)
  assert source["gpu_tensor_hmma_active"][0] == pytest.approx(600 / 14)
  assert source["gpu_fp64_active"][1] == 0.0
  assert "gpu_fp32_active" not in source


def test_power_efficiency_plot_precision_without_values_is_none():
  assert pep.precision_mix_figure([{"label": LABELS[0]}]) is None


def test_power_efficiency_plot_indicator_stacks_jobs_per_flag():
  fig = pep.indicator_figure(LABELS, FLAG_ROWS)
  _assert_no_scientific_ticks(fig)
  data = fig.renderers[0].data_source.data
  assert data["flag_0"] == [3.0, 0.0, 2.0]
  assert data["flag_1"] == [0.0, 0.0, 1.0]
  legend = [item.label["value"] for item in fig.legend[0].items]
  assert legend == ["SW power cap", "HW slowdown (temp/power/Pstate)"]


def test_power_efficiency_plot_energy_draws_node_gflop_per_wh():
  rows = [
    {
      "label": LABELS[0],
      "energy_kwh": 5.0,
      "cpu_gflop_per_wh": None,
      "gpu_gflop_per_wh": None,
      "node_gflop_per_wh": 1234.5,
    }
  ]
  fig = pep.energy_efficiency_figure(rows)
  assert set(fig.extra_y_ranges) == {"gflop_per_wh"}
  legend = [item.label["value"] for item in fig.legend[0].items]
  assert "Node GFLOP/Wh (CPU + estimated GPU)" in legend
  assert "CPU GFLOP/Wh" not in legend
  assert "1,234.50" in _serialized(fig)
