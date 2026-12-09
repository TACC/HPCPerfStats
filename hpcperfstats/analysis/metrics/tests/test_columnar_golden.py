"""
Golden-corpus parity: columnar kernels vs the pandas path on real jobs.

Fixtures live outside git (``golden_corpus.metrics_golden_dir``):
``jobs/<jid>.frame.npz``
(the decoded JobFrame) and ``jobs/<jid>.golden.json.gz`` (pandas-path
metric rows, detail payloads, plot JSON and pre-Bokeh series). Tests skip
with a reason when the corpus is absent unless
``HPCPERFSTATS_METRICS_GOLDEN_REQUIRED=1``.

Tolerances: float64-only quantities must match at ``rtol=1e-9, atol=0``.
Quantities the pandas path obtained from PostgreSQL ``sum(real)`` carry
float4 accumulation noise (plan decision D34); their measured deviation is
written to ``test_runs/columnar_golden_deviation.json`` and checked against
``SQL_SUM_RTOL``.
"""

from __future__ import annotations

import gzip
import importlib.util
import json
import math
import os
import sys
from pathlib import Path

import numpy as np
import pytest

from hpcperfstats.analysis.metrics.lib.columnar import summary_series as ss
from hpcperfstats.analysis.metrics.lib.columnar.job_table import (
  ColumnarJobTable,
)
from hpcperfstats.analysis.metrics.lib.golden_corpus import metrics_golden_dir
from hpcperfstats.analysis.metrics.tests import (
  per_host_axis_fixtures as per_host_axis,
)
from hpcperfstats.analysis.metrics.tests.columnar_testing import (
  series_id_for,
  table_from_golden,
)
from hpcperfstats.dbload.lib.monitor_naming.resolve import type_probe_names

RTOL_EXACT = 1e-9
# Per-sample sums come from PostgreSQL ``sum(real)`` (float4 accumulation in
# scan order); 1e-5 relative bounds the observed noise on the corpus (D34).
SQL_SUM_RTOL = 1e-5
# Documented pandas-path defects the golden carries (plan D36 / D37):
# the Summary ``nv_gpu_link_gbs`` column was served the GiB/s aggregate of the
# roofline prefetch because the aggregate cache key omits ``conv``.
GOLDEN_SCALE_DEFECTS = {
  "nv_gpu_link_gbs": 1e9 / 1024**3,
  "nv_gpu_mem_bw_gbs": 1e9 / 1024**3,
}

# Metric rows the pandas path stored as NULL ("No host_data samples ...")
# because scheduler refs carried no ncores/nhosts; 4be445d4 reads them from
# job_data (METRICS_CONTRACT_VERSION 6). Where the golden row is NULL the
# value is checked against an independent pandas oracle of the documented
# formula instead (``_avg_cpuusage_oracle``), never skipped.
GOLDEN_NULL_DEFECTS = frozenset({"avg_cpuusage"})
# Summary columns renamed after the capture (APP_PLOT_ARTIFACT_SCHEMA_VERSION
# 29, when the column took Intel ``fp_ops_retired`` too): golden name ->
# current name. Names only; values are compared as captured.
GOLDEN_SUMMARY_COLUMN_RENAMES = {"amd_flops": "cpu_flops"}

# Catalog rows added after the capture (METRICS_CONTRACT_VERSION 8,
# cpu-precision Phase 1 O10): metric -> host_cpu_hw event. The golden has no
# row for them; each computed row is checked against ``job_arc`` on that event
# (a key the job never sampled must be NULL with a no-data reason).
POST_GOLDEN_METRIC_EVENTS = {
  "avg_fp64_instr": "arm_fp_dp_spec",
  "avg_fp32_instr": "arm_fp_sp_spec",
  "avg_fp16_instr": "arm_fp_hp_spec",
}
# Ratio rows added after the capture (METRICS_CONTRACT_VERSION 9, Phase 1b
# D6): metric -> (numerator, denominator) host_cpu_hw counter-time events,
# checked against an independent job_arc ratio (``_pmu_sharing_oracle``).
POST_GOLDEN_SHARING_METRICS = {
  "avg_pmu_running_pct": ("pmu_running_time", "pmu_enabled_time"),
  "avg_pmu_outside_pct": ("pmu_running_time", "pmu_solo_running_time"),
}
# GPU percent gauges added after the capture: metric -> (type, event),
# checked against an independent job_value_mean. Contract 14: nvidia_gpu
# pipe busy; contract 15: intel_gpu (PVC) compute engine busy.
POST_GOLDEN_GPU_GAUGE_METRICS = {
  "avg_integer_active": ("nvidia_gpu", "integer_active"),
  "avg_tensor_dmma_active": ("nvidia_gpu", "tensor_dmma_active"),
  "avg_compute_engine_util": ("intel_gpu", "compute_engine_util"),
}
# Power and efficiency rows added after the capture (contract 20, power
# usage and efficiency page): DCGM clock event reason bits of the five
# throttle time shares, written out here as an independent copy of the
# table. Every computed row is checked against ``_power_efficiency_oracle``.
POST_GOLDEN_THROTTLE_BITS = {
  "gpu_thr_sw_power_cap_pct": 0x4,
  "gpu_thr_hw_slowdown_pct": 0x8,
  "gpu_thr_sw_thermal_pct": 0x20,
  "gpu_thr_hw_thermal_pct": 0x40,
  "gpu_thr_hw_power_brake_pct": 0x80,
}
POST_GOLDEN_POWER_EFFICIENCY_METRICS = frozenset(
  {
    "cpu_gflop_per_wh",
    "gpu_gflop_per_wh",
    "node_gflop_per_wh",
    "gpu_clock_reasons_or",
    *POST_GOLDEN_THROTTLE_BITS,
    "gpu_pcie_replays",
    "cpu_flop_peak_pct",
    "gpu_mem_bw_peak_pct",
  }
)
# The capture converted the RAPL ``pkg_energy`` arcs (mJ/s of a running mJ
# total) to watts with a raw MSR energy unit (2^-16 J) instead of
# ``RAPL_MJ_RATE_TO_W``. The corpus is compared at the capture factor
# (``capture_golden_scales``); the watt conversion has its own unit tests.
GOLDEN_RAPL_CAPTURE_CONV = 0.00001526
# Capture factor: the capture converted AMD DF ``dram_chanN_bytes`` beats as
# one byte each, not ``AMD_DF_BYTES_PER_BEAT``, so ``avg_mbw`` / ``amd_mbw``
# are compared at that factor; test_amd_df_beat_bytes.py covers the real one.
GOLDEN_AMD_DF_CAPTURE_BYTES_PER_BEAT = 1
# Capture source and factor (contract 17): the capture built host_ib
# avg_packetsize / max_packetrate from MAD port_*_pkts and read port_*_data
# 4-byte words as bytes; test_ib_sysfs_packet_metrics.py covers the sysfs
# preference and the word conversion.
GOLDEN_IB_CAPTURE_PACKET_EVENT_PAIRS = (("port_xmit_pkts", "port_rcv_pkts"),)
GOLDEN_IB_CAPTURE_BYTES_PER_WORD = 1
# Units text changed on purpose after the capture (contract 8, O10):
# (metric, golden units) -> current units. Values are never mapped.
GOLDEN_UNITS_UPDATES = {
  ("avg_arm_int8_ops", "Gops"): "Ginstr/s",
  ("avg_arm_int16_ops", "Gops"): "Ginstr/s",
}
# Node imbalances the capture stored as NULL ("No usable ... telemetry")
# because their family lookup missed the current monitor keys
# (fp_ops_retired, lowercase FP_ARITH, arm_est_flops; avg_mbw's DRAM try
# order, ARM IMC and host_cpu_hw arm_dram_bw_bytes). They now resolve the
# family of the paired avg_* metric: metric -> (paired avg_* metric, jids).
# Oracle: ``_imbalance_oracle`` on the resolved family. One host has
# nothing to be imbalanced against, so exactly 0.0 with no reason (as
# node_imbalance already does) when a rate is positive; when every rate is
# 0 the row is None with ``ALL_HOSTS_ZERO_MSG``; without a rate, None with
# the generic reason.
# The golden row may carry the old fallback type ("imc"); the new row is
# keyed by the type the family resolved to.
GOLDEN_NULL_IMBALANCE_FAMILIES = {
  "flops_node_imbalance": (
    "avg_flops",
    frozenset(
      {
        "11877",
        "23538",
        "3339983",
        "3373492",
        "3391066",
        "3436068",
        "3437751",
        "3437797",
        "3438814",
        "3438818",
        "3439147",
        "3449555",
        "3478520",
        "5656",
        "6270",
        "6284",
        "6285",
        "9189",
        "edge_gpupoison",
        "edge_missinghost",
        "edge_multihost",
        "edge_rollover",
        "edge_shared_a",
        "edge_shared_b",
        "edge_single",
        "edge_small",
      }
    ),
  ),
  "dram_bw_node_imbalance": (
    "avg_mbw",
    frozenset(
      {
        "11877",
        "23538",
        "3437751",
        "3438814",
        "3438818",
        "5656",
        "6270",
        "6284",
        "6285",
        "9189",
      }
    ),
  ),
}
# Cluster peaks whose cluster-grid lookup used the metric's short type name
# ("net" for the max_fabricbw Ethernet fallback) while the union-axis grids
# were keyed by schema type (host_net), so the arc peak never ran and the
# capture stored the per-host value-difference fallback. The lookup now
# resolves through type_probe_names like get_type. Same for the
# max_packetrate Ethernet fallback. (row type, metric) ->
# (events, divisor, per-bin ceiling, peak above which the metric is NULL).
# Oracle: ``per_host_axis.cluster_arc_peak_oracle`` (mean arc over every
# (host, device) per bin, several arcs of one (host, device) in a bin
# weighted by their intervals, each host's first owned sample left out,
# summed over the events, peak / divisor).
#: Omni-Path rows of monitors since 98e260658 (2026-06-04) carry the
#: snake_case ``host_opa`` keys; the capture asked for the CamelCase names,
#: so on those jobs every fabric metric fell through to its Ethernet
#: (``net``) or NULL catalog row and the Summary had no ``ibbw`` panel
#: (metrics contract 20). Applies to every jid whose ``host_opa`` schema
#: holds ``port_xmit_data``. The golden row must not be an OPA row (stale
#: check); the new row, keyed by the OPA type, must equal
#: ``_opa_snake_case_oracle`` at ``rtol=1e-9``.
GOLDEN_OPA_SNAKE_CASE_METRICS = (
  "avg_ibbw",
  "avg_packetsize",
  "max_fabricbw",
  "max_packetrate",
  "fabric_node_imbalance",
  "avg_fabric_mb_per_gflops",
  "avg_fabric_mb_per_avg_tensor",
)
GOLDEN_CLUSTER_LOOKUP_DEVIATIONS = {
  ("net", "max_fabricbw"): (("tx_bytes", "rx_bytes"), 1024 * 1024, None, 1e6),
  ("net", "max_packetrate"): (("tx_packets", "rx_packets"), 1, 1e10, None),
}
# Cluster arc peaks the capture took at a host's first owned sample, whose
# ingest arc covers the interval before the job (it can hold the previous
# job's traffic). The cluster arc grid now leaves that sample out, so the
# peak moves to the largest in-job interval. (jid, row type, metric) ->
# (events, divisor, per-bin ceiling, peak above which the metric is NULL);
# events absent from the schema are skipped like the metric skips them.
# Same oracle as ``GOLDEN_CLUSTER_LOOKUP_DEVIATIONS``.
GOLDEN_FIRST_ARC_PEAK_DEVIATIONS = {
  ("3438818", "host_ib", "max_fabricbw"): (
    ("port_xmit_data", "port_rcv_data"),
    1024 * 1024,
    None,
    1e6,
  ),
  ("3449555", "host_numa", "max_numa_remote_rate"): (
    ("numa_miss", "numa_foreign", "other_node"),
    1.0,
    None,
    None,
  ),
}
# Single-host cluster arc peaks the capture took at a short extra sample
# (an interval under ``metrics._SHORT_INTERVAL_FRACTION`` periods): the
# sample now joins the host's preceding sample's bin, and their arcs enter
# as one interval-weighted rate (3439147: 12 s after a 120 s tick; 3478520:
# 0.32 s after 240 s; 5656: 2.1 s after 60 s). Stretches sampled at half the
# median period keep a bin per sample, so their peaks equal the capture.
# 3478520's ``net`` peaks moved the same way; they are
# ``GOLDEN_CLUSTER_LOOKUP_DEVIATIONS`` rows on the same oracle. (jid, row
# type, metric) -> as ``GOLDEN_FIRST_ARC_PEAK_DEVIATIONS``; same oracle; a
# listed row that no longer differs fails as stale.
_IB_PKTS = (("port_xmit_pkts", "port_rcv_pkts"), 1, 1e10, None)
_NUMA = (("numa_miss", "numa_foreign", "other_node"), 1.0, None, None)
GOLDEN_SINGLE_HOST_BIN_PEAK_DEVIATIONS = {
  ("3439147", "host_numa", "max_numa_remote_rate"): _NUMA,
  ("3439147", "host_ib", "max_packetrate"): _IB_PKTS,
  ("3478520", "host_numa", "max_numa_remote_rate"): _NUMA,
  ("5656", "host_ib", "max_packetrate"): _IB_PKTS,
}
# Node imbalances that differ from the capture. Multi-host jobs
# (edge_multihost): the capture took diff(value) / diff(t) on the union
# axis; they now compare the ingest arc rates per time bin
# (fabric_node_imbalance: the capture's 1.38e-5 is noise of near-equal value
# differences; the per-host arcs are equal, so the oracle is 0.0). Any host
# count: the capture stored 0.0 when every compared host read 0 (0/0); the
# row is now None with ``ALL_HOSTS_ZERO_MSG``. Oracle:
# ``per_host_axis.rate_imbalance_oracle`` / ``snapshot_imbalance_oracle`` on
# the ``EDGE_IMBALANCE_SPECS`` family events of the row's type; the FLOP /
# DRAM rows take the family their resolver picks (the family choice itself
# is checked against the paired avg_* metric), the oracle the rates.
GOLDEN_IMBALANCE_ORACLE_METRICS = frozenset(
  {
    "node_imbalance",
    "flops_node_imbalance",
    "dram_bw_node_imbalance",
    "lnet_node_imbalance",
    "fabric_node_imbalance",
    "gpu_util_node_imbalance",
    "tensor_node_imbalance",
  }
)

# GPU readers keep only the job's GPU affinity devices (contract 18): the
# capture summed and averaged every owned GPU row of edge_shared_a /
# edge_shared_b, whose affinity list is empty (no GPU granted). Their GPU
# metric rows, the node power estimate and the Summary GPU columns move.
# Oracle: the same job with the GPU rows outside the affinity removed from
# the frame and the affinity cleared (``_affinity_filtered_table``), so no
# reader gate is involved; compared at ``RTOL_EXACT`` on every row / column
# where it differs from the same job with the affinity cleared and every GPU
# row kept (the rows the affinity decides). A listed jid with no such row
# that also differs from the capture fails as stale.
GOLDEN_GPU_AFFINITY_JIDS = frozenset({"edge_shared_a", "edge_shared_b"})
# max_gpu_power is the peak of any one GPU (catalog: "across all GPUs and
# hosts"); the capture took the peak of each host's device mean. (jid, row
# type, metric); oracle ``_gpu_device_peak_oracle`` (max of the owned
# non-blank ``power_usage`` rows of the frame); stale check as above.
GOLDEN_GPU_DEVICE_PEAK_DEVIATIONS = frozenset(
  (jid, "nvidia_gpu", "max_gpu_power")
  for jid in ("11877", "23538", "5656", "6270", "6284", "6285", "9189")
)
# Summary GPU util y-axis top: the capture used the frame's summed
# ``gpu_count`` (each of 4 devices carries 4, so 1600 for 4 GPUs); the top
# is now the largest host's GPU count x 100. Oracle
# ``_gpu_util_y_top_oracle`` (distinct util devices or max gpu_count per
# host, from the frame); a listed jid whose capture equals it is stale.
GOLDEN_GPU_UTIL_Y_TOP_JIDS = frozenset(
  {"11877", "23538", "5656", "6270", "6284", "6285", "9189"}
)
_GPU_TYPES = ("nvidia_gpu", "amd_gpu", "intel_gpu")
# Monitor 3.0 jobs whose host_cpu_hw carries the never-measured constant-0
# arm_est_flops / arm_int8_ops / arm_int16_ops keys and no direct-perf rows
# (metrics contract 20). The capture stored avg_flops / avg_arm_int*_ops as
# 0.0, resolved flops_node_imbalance to that 0 family and plotted the Grace
# CPU roofline at 0 FLOP/s. Now the gated metrics are None with
# NOT_MEASURED_BY_MONITOR_BUILD_MSG, the imbalance finds no FLOP family and
# the Grace roofline reader yields no points. Oracle
# ``_frame_has_direct_perf_rows`` (raw frame scan: no owned host_cpu_hw
# pmu_enabled_time row has a positive arc) plus the capture itself: every
# replaced metric value and every replaced roofline FLOP point is 0 (a
# listed jid where either does not hold fails as stale).
GOLDEN_HARD_ZERO_CPU_FLOP_JIDS = frozenset(
  {
    "11877",
    "23538",
    "3339983",
    "3373492",
    "3391066",
    "3436068",
    "3437751",
    "3437797",
    "3438814",
    "3438818",
    "3439147",
    "3449555",
    "3478520",
    "5656",
    "6270",
    "6284",
    "6285",
    "9189",
  }
)


def _frame_has_direct_perf_rows(table):
  """True when an owned ``host_cpu_hw`` ``pmu_enabled_time`` row of the
  frame has a positive ``arc`` (read from the frame arrays directly)."""
  frame = table.frame
  sids = [
    sid
    for typ in type_probe_names("host_cpu_hw")
    if (sid := series_id_for(frame, typ, "pmu_enabled_time")) is not None
  ]
  rows = np.isin(frame.series_id, sids) & (frame.owned != 0)
  return bool(np.any(frame.arc[rows] > 0))


def _affinity_filtered_table(table, golden, *, drop=True):
  """Oracle table: GPU rows on devices outside the golden affinity list
  dropped from the frame (every row kept with ``drop=False``), affinity
  cleared."""
  import dataclasses

  f = table.frame
  allowed = table.gpu_affinity_devs
  assert isinstance(allowed, list), "golden affinity is one list"
  gpu = np.array([t in _GPU_TYPES for t, _e in f.series], dtype=bool)
  dev_names = np.array(f.devs, dtype=object)[np.abs(f.dev_id)]
  keep = ~gpu[f.series_id] | np.isin(dev_names, allowed) | (not drop)
  cols = ("time_us", "host_id", "series_id", "dev_id", "owned")
  cols += ("value", "arc", "delta", "sentinel")
  frame = dataclasses.replace(
    f,
    **{c: getattr(f, c)[keep] for c in cols},
    _time_axis=None,
    _time_index=None,
  )
  meta = dict(golden["jid_table"], gpu_affinity_devs=None)
  return table_from_golden(table.jid, frame, meta)


def _gpu_rows(table, typ, event):
  """Owned frame rows of one GPU series with a finite non-blank value."""
  f = table.frame
  sid = series_id_for(f, typ, event)
  if sid is None:
    return np.empty(0, dtype=np.int64)
  v = f.value
  rows = np.flatnonzero(
    (f.series_id == sid) & (f.owned == 1) & np.isfinite(v) & (v < 2.0**47)
  )
  return rows


def _gpu_device_peak_oracle(table, typ, event):
  """Largest owned non-blank sample of ``(typ, event)`` on any device."""
  assert table.gpu_affinity_devs is None, "oracle has no affinity gate"
  rows = _gpu_rows(table, typ, event)
  return float(table.frame.value[rows].max()) if rows.size else None


def _gpu_util_y_top_oracle(table):
  """Largest host GPU count (util devices or max gpu_count) x 100."""
  f = table.frame
  util = _gpu_rows(table, "nvidia_gpu", "gpu_util")
  count = _gpu_rows(table, "nvidia_gpu", "gpu_count")
  per_host = {}
  for h in set(f.host_id[util].tolist()):
    devs = set(f.dev_id[util][f.host_id[util] == h].tolist())
    gc = f.value[count][f.host_id[count] == h]
    per_host[h] = max(len(devs), round(gc.max()) if gc.size else 0)
  return 100.0 * max(per_host.values()) if per_host else None


def _per_host_axis_oracle(table, jid, key):
  """``(applies, oracle)`` of one metric row: the oracle of a
  ``GOLDEN_CLUSTER_LOOKUP_DEVIATIONS``, ``GOLDEN_FIRST_ARC_PEAK_DEVIATIONS``
  or ``GOLDEN_SINGLE_HOST_BIN_PEAK_DEVIATIONS`` row or of a
  ``GOLDEN_IMBALANCE_ORACLE_METRICS`` row (``ALL_HOSTS_ZERO``
  when every compared host read 0); ``(False, None)`` for every other row
  (compared to the golden)."""
  spec = (
    GOLDEN_CLUSTER_LOOKUP_DEVIATIONS.get(key)
    or GOLDEN_FIRST_ARC_PEAK_DEVIATIONS.get((jid, *key))
    or GOLDEN_SINGLE_HOST_BIN_PEAK_DEVIATIONS.get((jid, *key))
  )
  if spec is not None:
    events, divisor, max_sane, null_above = spec
    typ = next(t for t in type_probe_names(key[0]) if t in table.schema)
    peak = per_host_axis.cluster_arc_peak_oracle(
      table,
      typ,
      [e for e in events if e in table.schema[typ]],
      divisor,
      max_sane,
    )
    if peak is not None and null_above is not None and peak > null_above:
      return True, None
    return True, peak
  if key[1] in GOLDEN_IMBALANCE_ORACLE_METRICS:
    return _imbalance_oracle(table, *key)
  return False, None


_OPA_DATA = ("port_xmit_data", "port_rcv_data")
_OPA_PKTS = ("port_xmit_pkts", "port_rcv_pkts")
# OPA port data counts 8-byte flits (canonical.OPA_DATA_BYTES_PER_COUNT);
# MiB/s like host_ib.
_OPA_COUNTS_PER_MIB = per_host_axis.MIB / 8


def _opa_snake_case_job(table):
  """True when the job's ``host_opa`` rows use the snake_case keys."""
  return _OPA_DATA[0] in (table.schema.get("host_opa") or ())


def opa_snake_case_ibbw_explained(table, frame):
  """True when ``frame`` holds an ``ibbw`` column the capture lacked
  because it read only CamelCase OPA names (``GOLDEN_OPA_SNAKE_CASE_METRICS``):
  the job has snake_case ``host_opa`` rows and the column equals the OPA
  data rate per sample (8-byte flits in MiB/s, NaN-equal) at ``rtol=1e-9``."""
  if not _opa_snake_case_job(table) or "ibbw" not in frame.columns:
    return False
  opa = ss.agg_if_feasible(
    table, "host_opa", "arc", list(_OPA_DATA), 1.0 / _OPA_COUNTS_PER_MIB
  )
  if opa.empty:
    return False
  want = np.asarray(frame.join_values(opa), dtype=float)
  got = np.asarray(frame.columns["ibbw"], dtype=float)
  return bool(np.allclose(got, want, rtol=RTOL_EXACT, atol=0, equal_nan=True))


def _opa_snake_case_oracle(table, metric, got):
  """Independent value of a ``GOLDEN_OPA_SNAKE_CASE_METRICS`` row: the
  fabric metric read from the snake_case ``host_opa`` keys (endpoint,
  cluster-peak and imbalance oracles of ``per_host_axis``; the ratios use
  the job's ``avg_flops`` row, compared to the golden elsewhere, and its
  GPU tensor mean)."""
  from hpcperfstats.analysis.metrics.lib import metrics as metrics_mod

  m = metrics_mod.Metrics()
  ibbw = m.job_arc(
    table,
    typename="host_opa",
    events=list(_OPA_DATA),
    conv=1.0 / _OPA_COUNTS_PER_MIB,
    nonnegative_rate=True,
  )
  if metric == "avg_ibbw":
    return ibbw
  if metric == "avg_packetsize":
    return per_host_axis.avg_packetsize_oracle(
      table, "host_opa", _OPA_PKTS, _OPA_DATA, 8
    )
  if metric == "max_fabricbw":
    peak = per_host_axis.cluster_arc_peak_oracle(
      table, "host_opa", list(_OPA_DATA), _OPA_COUNTS_PER_MIB
    )
    return None if peak is not None and peak > 1e6 else peak
  if metric == "max_packetrate":
    return per_host_axis.cluster_arc_peak_oracle(
      table, "host_opa", list(_OPA_PKTS), 1, 1e10
    )
  if metric == "fabric_node_imbalance":
    return per_host_axis.rate_imbalance_oracle(
      table, "host_opa", [(e, 1.0) for e in _OPA_DATA]
    )
  if metric == "avg_fabric_mb_per_gflops":
    (gflops,) = [r["value"] for k, r in got.items() if k[1] == "avg_flops"]
    ok = ibbw is not None and gflops is not None and gflops > 0
    return ibbw / gflops if ok else None
  tensor = None
  for gpu_type in ("nvidia_gpu", "amd_gpu"):
    if tensor is None:
      tensor = m.job_value_mean(
        table,
        typename=gpu_type,
        events=["tensor_active"],
        conv=1.0,
        reject_dcgm_blank=True,
      )
  ok = ibbw is not None and tensor is not None and tensor > 1e-6
  return ibbw / tensor if ok else None


def _imbalance_oracle(table, row_type, metric):
  """``(applies, oracle)`` of a node imbalance row of ``row_type``: the
  rate / snapshot oracle on its family (FLOP / DRAM: the family the
  resolver picks), ``(False, None)`` when the family is absent."""
  from hpcperfstats.analysis.metrics.lib import metrics as metrics_mod
  from hpcperfstats.analysis.metrics.lib.gen.utils import utils

  kind, _typ, arg = per_host_axis.EDGE_IMBALANCE_SPECS[metric]
  if metric in ("flops_node_imbalance", "dram_bw_node_imbalance"):
    u = utils(table.metrics_view())
    resolver = (
      metrics_mod._flops_weighted_events_for_imbalance
      if metric == "flops_node_imbalance"
      else metrics_mod._dram_bw_weighted_events_for_imbalance
    )
    row_type, arg = resolver(u)[:2]
    if row_type is None:
      return False, None
  typ = next((t for t in type_probe_names(row_type) if t in table.schema), None)
  if typ is None:
    return False, None
  if kind == "rate":
    applies = all(e in table.schema[typ] for e, _w in arg)
    oracle = per_host_axis.rate_imbalance_oracle(table, typ, arg)
  else:
    applies = arg in table.schema[typ]
    oracle = per_host_axis.snapshot_imbalance_oracle(table, typ, arg)
  return applies, oracle if applies else None


def _assert_imbalance_row(row, oracle, generic_reason, where):
  """A node imbalance row against its oracle: a number with no reason,
  None with ``ALL_HOSTS_ZERO_MSG`` (``per_host_axis.ALL_HOSTS_ZERO``), or
  None with the metric's generic reason (oracle None)."""
  from hpcperfstats.analysis.metrics.lib import metrics as metrics_mod

  if oracle is None or oracle == per_host_axis.ALL_HOSTS_ZERO:
    assert row["value"] is None, f"{where}: {row['value']!r} vs {oracle!r}"
    want = generic_reason if oracle is None else metrics_mod.ALL_HOSTS_ZERO_MSG
    assert row.get("no_data_reason") == want, f"{where} reason"
    return
  assert row.get("no_data_reason") is None, f"{where} reason"
  assert row["value"] == pytest.approx(oracle, rel=RTOL_EXACT, abs=0), (
    f"{where}: {row['value']!r} vs oracle {oracle!r}"
  )


def capture_golden_scales(monkeypatch):
  """Make the RAPL watt, AMD DF bandwidth and IB packet columns use the
  capture's conversion factors and packet source."""
  from hpcperfstats.analysis.metrics.lib import metrics as metrics_mod
  from hpcperfstats.analysis.metrics.lib.columnar import detail_series
  from hpcperfstats.analysis.metrics.lib.plot import summaryplot
  from hpcperfstats.dbload.lib.monitor_naming import canonical

  monkeypatch.setattr(
    canonical, "AMD_DF_BYTES_PER_BEAT", GOLDEN_AMD_DF_CAPTURE_BYTES_PER_BEAT
  )
  monkeypatch.setattr(
    detail_series, "RAPL_MJ_RATE_TO_W", GOLDEN_RAPL_CAPTURE_CONV
  )
  monkeypatch.setattr(
    metrics_mod,
    "_HOST_IB_PACKET_EVENT_PAIRS",
    GOLDEN_IB_CAPTURE_PACKET_EVENT_PAIRS,
  )
  monkeypatch.setattr(
    metrics_mod, "_IB_DATA_BYTES_PER_WORD", GOLDEN_IB_CAPTURE_BYTES_PER_WORD
  )
  monkeypatch.setattr(
    summaryplot,
    "_SUMMARY_SINGLE_SPECS",
    [
      (*spec[:4], GOLDEN_RAPL_CAPTURE_CONV, spec[5])
      if spec[3] in ("watts", "amd_pkg_w")
      else spec
      for spec in summaryplot._SUMMARY_SINGLE_SPECS
    ],
  )


def _pmu_sharing_oracle(table, metric):
  """Independent D6 ratio: running % of enabled, or outside % of solo."""
  from hpcperfstats.analysis.metrics.lib import metrics as metrics_mod

  num_ev, den_ev = POST_GOLDEN_SHARING_METRICS[metric]
  m = metrics_mod.Metrics()
  num = m.job_arc(table, typename="host_cpu_hw", events=[num_ev], conv=1.0)
  den = m.job_arc(table, typename="host_cpu_hw", events=[den_ev], conv=1.0)
  if num is None or den is None or den <= 0:
    return None
  ratio = num / den
  if metric == "avg_pmu_running_pct":
    return 100.0 * ratio
  return 100.0 * min(1.0, max(0.0, 1.0 - ratio))


def _host_integral(frame, power):
  """Per-host trapezoid Wh and covered seconds, summed (explicit loop)."""
  wh = span = 0.0
  seen = False
  for h in np.unique(frame.host_id):
    sel = (frame.host_id == h) & np.isfinite(power)
    if sel.sum() < 2:
      continue
    order = np.argsort(frame.time_us[sel])
    t = frame.time_us[sel][order] / 1e6
    p = power[sel][order]
    wh += float(np.sum((p[1:] + p[:-1]) / 2.0 * np.diff(t))) / 3600.0
    span += float(t[-1] - t[0])
    seen = True
  return (wh, span) if seen else None


def _gpu_counter_total_oracle(table, event, conv):
  """
  Job counter total from the raw frame rows: owned rows of the job's GPUs
  (affinity mask), non-negative deltas summed per (host, time), each host's
  first sample time of the series left out.
  """
  f = table.frame
  sid = series_id_for(f, "nvidia_gpu", event)
  if sid is None:
    return None
  rows = np.flatnonzero((f.series_id == sid) & (f.owned == 1))
  rows = rows[table.index._dev_allowed_mask(rows)]
  total, seen = 0.0, False
  for h in np.unique(f.host_id[rows]):
    hr = rows[f.host_id[rows] == h]
    first = f.time_us[hr].min()
    later = hr[f.time_us[hr] > first]
    d = f.delta[later]
    if later.size:
      total += float(np.sum(d[np.isfinite(d) & (d >= 0)])) * conv
      seen = True
  return total if seen else None


def _power_efficiency_oracle(table, metric, rows_by_metric):
  """
  Independent expectation of one power / efficiency row: ``("value", v)``,
  ``("reason", text)`` (value None with that reason) or ``("none", None)``
  (value None, any reason).
  """
  from hpcperfstats.analysis.metrics.lib import metrics as metrics_mod
  from hpcperfstats.analysis.metrics.lib.columnar.detail_series import (
    node_power_est_frame,
  )
  from hpcperfstats.analysis.metrics.lib.columnar.roofline_series import (
    max_converted_sum_val,
  )
  from hpcperfstats.lib.gpu_clock_reasons import CLOCK_REASON_BLANK_THRESHOLD

  none = ("none", None)
  if metric in POST_GOLDEN_THROTTLE_BITS or metric == "gpu_clock_reasons_or":
    bits = np.empty(0, dtype=np.int64)
    for typ in type_probe_names("nvidia_gpu"):
      _h, _t, vals = table.raw_rows(typ, ["clocks_event_reasons"], "value")
      ok = (vals >= 0) & (vals < CLOCK_REASON_BLANK_THRESHOLD)
      bits = vals[ok].astype(np.int64)
      if bits.size:
        break
    if not bits.size:
      return none
    if metric == "gpu_clock_reasons_or":
      return ("value", float(np.bitwise_or.reduce(bits) & ~0x1))
    flag = POST_GOLDEN_THROTTLE_BITS[metric]
    return ("value", 100.0 * float(np.mean((bits & flag) != 0)))
  if metric == "gpu_pcie_replays":
    total = _gpu_counter_total_oracle(table, "gpu_pcie_replay_counter", 1.0)
    return none if total is None else ("value", total)

  def _rate(name):
    row = rows_by_metric[name]
    reason = row.get("no_data_reason")
    if row["value"] is None:
      if reason == metrics_mod.NOT_MEASURED_BY_MONITOR_BUILD_MSG:
        return ("reason", reason)
      return none
    return ("value", float(row["value"]))

  def _pct(rate, peak):
    if rate[0] != "value":
      return rate
    if peak is None or not peak > 0:
      return ("reason", metrics_mod.NO_ROOFLINE_PEAK_MSG)
    return ("value", 100.0 * rate[1] / peak)

  if metric == "cpu_flop_peak_pct":
    peak = max_converted_sum_val(table, "cpu_peak_fp64_flops_per_s", 1e-9)
    return _pct(_rate("avg_flops"), peak)
  if metric == "gpu_mem_bw_peak_pct":
    rate = _rate("avg_gpu_mem_bw_gbps")
    if rate[0] != "value":
      return rate
    counts = [
      round(r["mv"])
      for r in table.gpu_max_per_host("nvidia_gpu", "gpu_count")
      if r["mv"] > 0
    ] or list(table.gpu_count_by_host(("nvidia_gpu", "amd_gpu")).values())
    if not counts or not max(counts):
      return none
    peak = max_converted_sum_val(table, "gpu_peak_mem_bw_bytes_per_s", 1e-9)
    return _pct(rate, None if peak is None else peak / max(counts))
  frame = node_power_est_frame(table)
  cols = frame.columns

  def _gpu_gflop():
    rate = table.get_aggregate(
      "nvidia_gpu", "value", ["gpu_flops_rate"], 1e-9, fill=False
    )
    gflop = None
    for h in np.unique(rate.host_id):
      sel = rate.host_id == h
      order = np.argsort(rate.time_us[sel])
      t = rate.time_us[sel][order] / 1e6
      v = rate.sum_val[sel][order]
      ok = np.isfinite(v)
      t, v = t[ok], v[ok]
      if v.size >= 2:
        part = float(np.sum((v[1:] + v[:-1]) / 2.0 * np.diff(t)))
        gflop = part if gflop is None else gflop + part
    return gflop

  cpu = np.full(len(frame), np.nan)
  for name in ("sock_power_w", "dcg_cpu_power_w", "watts", "amd_pkg_w"):
    if name in cols:
      cpu = np.where(np.isnan(cpu), cols[name], cpu)
  gpu = cols.get("nv_power_w", np.full(len(frame), np.nan))
  module = np.full(len(frame), np.nan)
  for name in ("sock_module_power_w", "nv_module_power_w"):
    if name in cols:
      module = np.where(np.isnan(module) & (cols[name] > 0), cols[name], module)
  if metric == "node_gflop_per_wh":
    flops = _rate("avg_flops")
    gpu_gflop = _gpu_gflop()
    if flops[0] != "value" and gpu_gflop is None:
      return flops
    # Module reading alone, else the CPU + GPU sum (either may be missing).
    both = np.where(np.isfinite(cpu), cpu, 0.0) + np.where(
      np.isfinite(gpu), gpu, 0.0
    )
    summed = np.where(np.isfinite(cpu) | np.isfinite(gpu), both, np.nan)
    node = np.where(np.isfinite(module), module, summed)
    energy = None
    if np.isfinite(cpu).any():
      energy = _host_integral(frame, node)
    gflop = gpu_gflop or 0.0
    if flops[0] == "value" and energy is not None:
      gflop += flops[1] * energy[1]
  elif np.isfinite(module).any():
    return ("reason", metrics_mod.MODULE_POWER_NOT_SEPARABLE_MSG)
  elif metric == "cpu_gflop_per_wh":
    flops = _rate("avg_flops")
    if flops[0] != "value":
      return flops
    energy = _host_integral(frame, cpu)
    gflop = None if energy is None else flops[1] * energy[1]
  else:
    energy = _host_integral(frame, gpu)
    gflop = _gpu_gflop()
  if energy is None or gflop is None:
    return none
  if energy[0] < metrics_mod.MIN_ENERGY_WH_FOR_RATIO:
    return ("reason", metrics_mod.ENERGY_BELOW_MIN_FOR_RATIO_MSG)
  return ("value", gflop / energy[0])


def _schema_absence_reason_ok(table, row):
  """
  The generic no-sample reason of a metric whose type the job schema never
  carried maps to "<type> collector not found ..." (value None,
  ``no_data_codes.schema_absent``). True only when the row says so and the
  named type really is absent from the table schema; values never map.
  """
  from hpcperfstats.analysis.metrics.lib.sentinel_reasons import (
    schema_absence_reason,
  )

  codes = row.get("no_data_codes") or {}
  if row.get("value") is not None or not codes.get("schema_absent"):
    return False
  typ = str(row["no_data_reason"]).split(" ", 1)[0]
  return (
    row["no_data_reason"] == schema_absence_reason(typ)
    and typ not in table.schema
  )


_CPU_BUSY_EVENTS = ("user", "system", "nice")
_CPU_IDLE_EVENTS = ("idle", "iowait", "irq", "softirq")


def _avg_cpuusage_oracle(table, ncores, nhosts):
  """
  Independent pandas reference for ``avg_cpuusage`` (allocated busy cores).

  Per (host, time): ``busy`` / ``idle`` = Coalesce(SUM(arc)) over the busy /
  idle-family events of ``host_cpu``; ``util = clip(busy / (busy + idle))``
  (0 when the sum is 0) times ``ncores / nhosts``; then 5-minute bucket
  means, drop each host's first bucket when it has more than one, per-host
  mean, sum across hosts. Only row scoping is shared with the product
  (``FrameIndex.scoped_rows``); the arithmetic is written here from scratch.
  Returns None when there are no busy rows; the idle-less fallback is not
  modelled (the caller asserts it does not occur).
  """
  import pandas as pd

  f, idx = table.frame, table.index

  def _sums(events):
    sids = [
      i for i, (t, e) in enumerate(f.series) if t == "host_cpu" and e in events
    ]
    rows = idx.scoped_rows("host_cpu", idx.rows_for_series(sids))
    d = pd.DataFrame(
      {
        "h": f.host_id[rows],
        "t": f.time_us[rows],
        "v": f.arc[rows].astype(np.float64),
      }
    )
    return d.groupby(["h", "t"])["v"].sum()

  busy = _sums(_CPU_BUSY_EVENTS)
  if busy.empty:
    return None
  idle = _sums(_CPU_IDLE_EVENTS)
  assert not idle.empty, "oracle does not model the idle-less fallback"
  j = busy.to_frame("b").join(idle.rename("i"), how="left").fillna(0.0)
  denom = j["b"] + j["i"]
  util = (j["b"] / denom.where(denom > 0)).fillna(0.0).clip(0.0, 1.0)
  d = (util * (float(ncores) / float(nhosts))).rename("u").reset_index()
  d["bucket"] = d["t"] // (5 * 60 * 1_000_000)
  buckets = d.groupby(["h", "bucket"])["u"].mean().reset_index()
  keep = []
  for _h, g in buckets.groupby("h"):
    keep.append(g.iloc[1:] if len(g) > 1 else g)
  per_host = pd.concat(keep).groupby("h")["u"].mean()
  return float(per_host.sum())


_REPO = Path(__file__).resolve().parents[4]
_DEVIATION_REPORT = _REPO / "test_runs" / "columnar_golden_deviation.json"


def _corpus_dir() -> Path | None:
  path = metrics_golden_dir()
  if (path / "jobs").is_dir() and any((path / "jobs").glob("*.golden.json.gz")):
    return path
  if os.environ.get("HPCPERFSTATS_METRICS_GOLDEN_REQUIRED") == "1":
    pytest.fail(f"golden corpus required but absent at {path}")
  return None


def _load_corpus_module():
  spec = importlib.util.spec_from_file_location(
    "metrics_golden_corpus_golden_t",
    _REPO / "scripts" / "metrics_golden_corpus.py",
  )
  mod = importlib.util.module_from_spec(spec)
  sys.modules[spec.name] = mod
  spec.loader.exec_module(mod)
  return mod


def _jids() -> list[str]:
  d = _corpus_dir()
  if d is None:
    return []
  return sorted(
    p.name[: -len(".golden.json.gz")]
    for p in (d / "jobs").glob("*.golden.json.gz")
  )


_JIDS = _jids()
_DEVIATIONS: dict[str, dict[str, float]] = {}


def _record_deviation(section: str, column: str, rel: float) -> None:
  slot = _DEVIATIONS.setdefault(section, {})
  slot[column] = max(slot.get(column, 0.0), float(rel))


@pytest.fixture(scope="module")
def corpus_mod():
  return _load_corpus_module()


@pytest.fixture(scope="module")
def golden_jobs(corpus_mod):
  d = _corpus_dir()
  if d is None:
    pytest.skip("golden corpus absent (HPCPERFSTATS_METRICS_GOLDEN_DIR)")
  out = {}
  for jid in _JIDS:
    with gzip.open(
      d / "jobs" / f"{jid}.golden.json.gz", "rt", encoding="utf-8"
    ) as fh:
      golden = json.load(fh)
    frame = corpus_mod.load_frame_npz(d / "jobs" / f"{jid}.frame.npz")
    frame.check_contract()
    out[jid] = (
      table_from_golden(jid, frame, golden["jid_table"]),
      golden,
    )
  return out


def _rel_dev(a: np.ndarray, b: np.ndarray) -> float:
  """Max relative deviation over finite pairs; NaN patterns must match."""
  a_nan, b_nan = np.isnan(a), np.isnan(b)
  if not np.array_equal(a_nan, b_nan):
    return math.inf
  fin = ~a_nan
  if not fin.any():
    return 0.0
  denom = np.maximum(np.abs(b[fin]), np.finfo(float).tiny)
  return float(np.max(np.abs(a[fin] - b[fin]) / denom))


def _golden_frame_rows(columns: dict) -> dict[tuple[str, int], int]:
  hosts = columns["host"]
  times = columns["time"]
  return {
    (str(h), int(t)): i
    for i, (h, t) in enumerate(zip(hosts, times, strict=True))
  }


@pytest.mark.parametrize("jid", _JIDS or ["__no_corpus__"])
def test_summary_series_matches_golden(jid, golden_jobs, monkeypatch):
  if jid == "__no_corpus__":
    pytest.skip("golden corpus absent")
  capture_golden_scales(monkeypatch)
  table, golden = golden_jobs[jid]
  gs = golden["series"]["summary"]
  try:
    built = ss.build_summary_series(table)
  except (ValueError, KeyError) as exc:
    assert gs["reason"] is not None, (
      f"columnar raised {exc!r} but pandas built a frame"
    )
    assert str(exc) == gs["reason"] or str(exc) in gs["reason"]
    return
  assert gs["reason"] is None, (
    f"pandas failed ({gs['reason']}) but columnar built a frame"
  )
  gcols = {
    GOLDEN_SUMMARY_COLUMN_RENAMES.get(c, c): v for c, v in gs["columns"].items()
  }
  metric_cols_g = sorted(c for c in gcols if c not in ("index", "host", "time"))
  built_cols = sorted(built.frame.columns)
  missing = sorted(set(metric_cols_g) - set(built_cols))
  # D36: with full-coverage cycle counters the frequency cleanup deletes the
  # instruction column; pandas kept it only because its SQL chunk dropped
  # the cycle counters (NaN at an all-NULL sample).
  for col in list(missing):
    cycles = (
      ("amd_acycles", "amd_mcycles")
      if col == "amd_instr"
      else ("acycles", "mcycles")
    )
    if col in ("instr", "amd_instr") and not any(c in gcols for c in cycles):
      missing.remove(col)
      _record_deviation("summary_missing_columns", col, 1.0)
  oracle, unscoped = (
    (
      ss.build_summary_series(_affinity_filtered_table(table, golden)),
      ss.build_summary_series(
        _affinity_filtered_table(table, golden, drop=False)
      ),
    )
    if jid in GOLDEN_GPU_AFFINITY_JIDS
    else (None, None)
  )
  moved = 0
  for col in list(missing):
    if oracle is not None and col not in oracle.frame.columns:
      assert col in unscoped.frame.columns, f"jid={jid} {col}"
      missing.remove(col)
      moved += 1
      _record_deviation("summary_gpu_affinity_columns", col, 1.0)
  assert not missing, f"jid={jid} columns missing in columnar build: {missing}"
  # Rows keyed by (host, time): same key set.
  built_keys = list(
    zip(built.frame.host_names(), built.frame.time_us.tolist(), strict=True)
  )
  g_index = _golden_frame_rows(gcols)
  assert set(built_keys) == set(g_index), (
    "summary base (host, time) rows differ"
  )
  order = np.array([g_index[k] for k in built_keys])
  # D36: a column the pandas path dropped (all-NaN at an all-NULL sample in
  # its SQL chunk) may exist here with ``0`` at that sample.
  for col in sorted(set(built_cols) - set(metric_cols_g)):
    b = built.frame.columns[col]
    # ``freq`` is derived from such columns and is all-NaN when the cycle
    # counters are zero (0 / 0); it is never rendered in that state.
    if col == "ibbw" and opa_snake_case_ibbw_explained(table, built.frame):
      _record_deviation("summary_opa_snake_case_keys", col, 1.0)
      continue
    explained = bool((b == 0.0).any()) or (
      col == "freq" and ("acycles" not in gcols or "mcycles" not in gcols)
    )
    assert explained, f"jid={jid} unexplained extra column {col}"
    _record_deviation("summary_extra_columns", col, 1.0)
  for col in metric_cols_g:
    if col not in built.frame.columns:
      continue  # explained missing column (recorded above)
    g = np.array(
      [np.nan if v is None else float(v) for v in gcols[col]], dtype=float
    )[order]
    b = built.frame.columns[col].copy()
    if col in GOLDEN_SCALE_DEFECTS:
      b = b * GOLDEN_SCALE_DEFECTS[col]
    # D36: pandas NaN where the SQL chunk dropped an all-NULL group; the
    # columnar rule yields 0 there.
    coalesce_rows = np.isnan(g) & ~np.isnan(b) & (b == 0.0)
    if coalesce_rows.any():
      _record_deviation(
        "summary_coalesce_zero_rows", col, float(coalesce_rows.sum())
      )
      g = g[~coalesce_rows]
      b = b[~coalesce_rows]
    rel = _rel_dev(b, g)
    if oracle is not None and (
      _rel_dev(oracle.frame.columns[col], unscoped.frame.columns[col])
      > RTOL_EXACT
    ):
      o = oracle.frame.columns[col][~coalesce_rows]
      assert _rel_dev(b, o) <= RTOL_EXACT, f"jid={jid} {col} vs oracle"
      moved += rel > SQL_SUM_RTOL
      _record_deviation("summary_gpu_affinity", col, rel)
      continue
    if col == "ibbw" and rel > SQL_SUM_RTOL:
      # D36 cascade: pandas dropped the InfiniBand column (NaN at an
      # all-NULL sample) and filled ``ibbw`` from Omni-Path instead, at
      # the capture's 8-byte flit factor.
      opa = ss.agg_if_feasible(
        table, "opa", "arc", ["PortXmitData", "PortRcvData"], 1.0 / 125000.0
      )
      alt = (
        built.frame.join_values(opa)[~coalesce_rows] if not opa.empty else None
      )
      if alt is not None and _rel_dev(alt, g) <= SQL_SUM_RTOL:
        _record_deviation("summary_ibbw_source_switch", col, 1.0)
        continue
    _record_deviation("summary", col, rel)
    assert rel <= SQL_SUM_RTOL, f"jid={jid} column {col} rel dev {rel:.3e}"
  g_specs = [
    (GOLDEN_SUMMARY_COLUMN_RENAMES.get(r[0], r[0]), *r[1:])
    for r in gs["render_specs"]
  ]
  # Subplots of D36 extra / explained-missing columns follow from the
  # deterministic aggregate rule; compare the render list on common columns.
  common = set(built_cols) & set(metric_cols_g)
  b_specs = [
    (n, lab, None if y is None else float(y))
    for n, lab, y in built.render_specs
    if n in common
  ]
  g_specs = [
    (n, lab, None if y is None else float(y))
    for n, lab, y in g_specs
    if n in common
  ]
  assert [s[:2] for s in b_specs] == [s[:2] for s in g_specs]
  assert (oracle is None) or moved, f"jid={jid}: stale affinity deviation"
  for (n, _l, by), (_n, _gl, gy) in zip(b_specs, g_specs, strict=True):
    if n == "nv_gpu_util" and jid in GOLDEN_GPU_UTIL_Y_TOP_JIDS:
      assert by == _gpu_util_y_top_oracle(table), f"jid={jid} y_top {by}"
      assert not math.isclose(by, gy, rel_tol=SQL_SUM_RTOL), (
        f"jid={jid}: stale y_top deviation"
      )
      _record_deviation("summary_gpu_util_y_top", n, abs(by - gy) / gy)
      continue
    if by is None or gy is None:
      assert by is gy, f"y_top mismatch for {n}: {by} vs {gy}"
    else:
      assert math.isclose(by, gy, rel_tol=SQL_SUM_RTOL), (
        f"y_top {n}: {by} vs {gy}"
      )


def test_write_deviation_report():
  if not _DEVIATIONS:
    pytest.skip("no deviations recorded (corpus absent)")
  _DEVIATION_REPORT.parent.mkdir(parents=True, exist_ok=True)
  _DEVIATION_REPORT.write_text(
    json.dumps(_DEVIATIONS, indent=1, sort_keys=True)
  )


# -- K1: metrics rows ---------------------------------------------------------


def _golden_rows_by_key(rows):
  return {(str(r["type"]), str(r["metric"])): r for r in rows}


@pytest.mark.parametrize("jid", _JIDS or ["__no_corpus__"])
def test_metrics_rows_match_golden(jid, golden_jobs, monkeypatch):
  if jid == "__no_corpus__":
    pytest.skip("golden corpus absent")
  from types import SimpleNamespace

  from hpcperfstats.analysis.metrics.lib import metrics as metrics_mod

  table, golden = golden_jobs[jid]
  gm = golden["metrics"]
  capture_golden_scales(monkeypatch)
  monkeypatch.setattr(metrics_mod, "open_job_table", lambda job, **_kw: table)
  monkeypatch.setattr(
    metrics_mod,
    "_in_window_telemetry_bounds_for_job",
    lambda job: (gm["telemetry_first_time"], gm["telemetry_last_time"]),
  )
  job = SimpleNamespace(
    jid=jid,
    nhosts=golden["job"].get("nhosts"),
    ncores=golden["job"].get("ncores"),
    artifact_only=False,
  )
  payload = metrics_mod.Metrics().compute_metrics(job)
  rows = payload["rows"]
  got = _golden_rows_by_key(rows)
  exp = _golden_rows_by_key(gm["rows"])
  rounded_rows: dict | None = None

  def _rounded_value(key):
    """Metric value recomputed from text-rounded float4 inputs (D38)."""
    nonlocal rounded_rows
    if rounded_rows is None:
      monkeypatch.setattr(
        metrics_mod,
        "open_job_table",
        lambda job, **_kw: _text_rounded_table(table, golden),
      )
      rounded_rows = _golden_rows_by_key(
        metrics_mod.Metrics().compute_metrics(job)["rows"]
      )
    return rounded_rows[key]["value"]

  for metric, (paired, jids) in GOLDEN_NULL_IMBALANCE_FAMILIES.items():
    if jid not in jids:
      continue
    (old_key,) = [k for k in exp if k[1] == metric]
    (new_key,) = [k for k in got if k[1] == metric]
    (paired_key,) = [k for k in got if k[1] == paired]
    typ = new_key[0]
    assert exp.pop(old_key)["value"] is None, f"jid={jid} {old_key}"
    # A hard-zero 3.0 job resolves no FLOP family, so neither row has one.
    assert typ in type_probe_names(paired_key[0]) or (
      metric == "flops_node_imbalance" and jid in GOLDEN_HARD_ZERO_CPU_FLOP_JIDS
    ), f"jid={jid} {new_key}"
    hosts = per_host_axis.host_series(table, typ, table.schema[typ])
    if len(hosts) > 1:
      assert jid == "edge_multihost", f"jid={jid} {new_key}: no oracle"
    _applies, oracle = _imbalance_oracle(table, typ, metric)
    _assert_imbalance_row(
      got.pop(new_key),
      oracle,
      metrics_mod._COMPLEX_NO_DATA_REASONS[metric],
      f"jid={jid} {new_key}",
    )
    _record_deviation("metrics_null_imbalance_family_resolved", metric, 1.0)
  if _opa_snake_case_job(table):
    opa_types = set(type_probe_names("host_opa"))
    for metric in GOLDEN_OPA_SNAKE_CASE_METRICS:
      (old_key,) = [k for k in exp if k[1] == metric]
      (new_key,) = [k for k in got if k[1] == metric]
      where = f"jid={jid} {new_key}"
      assert old_key[0] not in opa_types, f"stale: jid={jid} {old_key}"
      exp.pop(old_key)
      assert new_key[0] in opa_types, where
      row = got.pop(new_key)
      oracle = _opa_snake_case_oracle(table, metric, got)
      if metric == "fabric_node_imbalance":
        _assert_imbalance_row(
          row,
          oracle,
          metrics_mod._COMPLEX_NO_DATA_REASONS[metric],
          where,
        )
      elif oracle is None:
        assert row["value"] is None, f"{where}: {row['value']!r}"
      else:
        assert row["value"] == pytest.approx(oracle, rel=RTOL_EXACT, abs=0), (
          f"{where}: {row['value']!r} vs oracle {oracle!r}"
        )
      _record_deviation("metrics_opa_snake_case_keys", metric, 1.0)
  if jid in GOLDEN_HARD_ZERO_CPU_FLOP_JIDS:
    assert not _frame_has_direct_perf_rows(table), f"stale: jid={jid}"
    for metric in metrics_mod._DIRECT_PERF_GATED_EVENTS:
      (old_key,) = [k for k in exp if k[1] == metric]
      if exp[old_key]["value"] is None:
        continue
      (new_key,) = [k for k in got if k[1] == metric]
      assert exp.pop(old_key)["value"] == 0.0, f"stale: jid={jid} {old_key}"
      row = got.pop(new_key)
      assert row["value"] is None, f"jid={jid} {new_key}: {row['value']!r}"
      assert (
        row["no_data_reason"] == metrics_mod.NOT_MEASURED_BY_MONITOR_BUILD_MSG
      ), f"jid={jid} {new_key} reason"
      _record_deviation("metrics_hard_zero_cpu_flop", metric, 1.0)
  post_golden = sorted(set(got) - set(exp))
  assert {k[1] for k in post_golden} == set(POST_GOLDEN_METRIC_EVENTS) | set(
    POST_GOLDEN_SHARING_METRICS
  ) | set(
    POST_GOLDEN_GPU_GAUGE_METRICS
  ) | POST_GOLDEN_POWER_EFFICIENCY_METRICS, (
    f"jid={jid} unexpected post-golden rows {post_golden}"
  )
  rows_by_metric = {r["metric"]: r for r in rows}
  for key in post_golden:
    row = got.pop(key)
    if key[1] in POST_GOLDEN_POWER_EFFICIENCY_METRICS:
      kind, want = _power_efficiency_oracle(table, key[1], rows_by_metric)
      where = f"jid={jid} {key}: {row!r} vs {kind} {want!r}"
      if kind == "value":
        assert row["value"] == pytest.approx(want, rel=RTOL_EXACT, abs=0), where
        assert row["no_data_reason"] is None, where
      else:
        assert row["value"] is None, where
        assert row["no_data_reason"], where
        assert kind == "none" or row["no_data_reason"] == want, where
      _record_deviation("metrics_post_golden_catalog", key[1], 1.0)
      continue
    if key[1] in POST_GOLDEN_SHARING_METRICS:
      oracle = _pmu_sharing_oracle(table, key[1])
    elif key[1] in POST_GOLDEN_GPU_GAUGE_METRICS:
      gauge_type, gauge_event = POST_GOLDEN_GPU_GAUGE_METRICS[key[1]]
      oracle = metrics_mod.Metrics().job_value_mean(
        table, typename=gauge_type, events=[gauge_event], conv=1.0
      )
    else:
      oracle = metrics_mod.Metrics().job_arc(
        table,
        typename="host_cpu_hw",
        events=[POST_GOLDEN_METRIC_EVENTS[key[1]]],
        conv=1e-9,
      )
    assert row["value"] == oracle, f"jid={jid} {key}: {row['value']!r}"
    if oracle is None:
      # No time-series job: every catalog row carries NO_TIME_SERIES_MSG.
      assert row["no_data_reason"] in (
        metrics_mod.NO_SIMPLE_SAMPLES_MSG,
        metrics_mod.NO_TIME_SERIES_MSG,
      ) or _schema_absence_reason_ok(table, row), f"jid={jid} {key} reason"
    _record_deviation("metrics_post_golden_catalog", key[1], 1.0)
  assert sorted(got) == sorted(exp), f"jid={jid} metric row keys differ"
  assert int(payload["distinct_time_count"]) == int(
    gm["distinct_time_count"] or 0
  )
  assert payload["host_data_schema"] == gm["host_data_schema"]

  def _rows_of(oracle_table):
    """Metric rows of the job computed on ``oracle_table``."""
    monkeypatch.setattr(
      metrics_mod, "open_job_table", lambda job, **_kw: oracle_table
    )
    return _golden_rows_by_key(
      metrics_mod.Metrics().compute_metrics(job)["rows"]
    )

  affinity_rows = unscoped_rows = None
  if jid in GOLDEN_GPU_AFFINITY_JIDS:
    affinity_rows = _rows_of(_affinity_filtered_table(table, golden))
    unscoped_rows = _rows_of(
      _affinity_filtered_table(table, golden, drop=False)
    )
  affinity_moved = 0
  for key in sorted(exp):
    g, b = exp[key], got[key]
    want_units = GOLDEN_UNITS_UPDATES.get(
      (key[1], str(g["units"])), str(g["units"])
    )
    assert str(b["units"]) == want_units, f"jid={jid} {key} units"
    o, n = (affinity_rows or {}).get(key), (unscoped_rows or {}).get(key)
    pair = (b["value"], b.get("no_data_reason"))
    # A moved row the affinity decides (the oracle differs from the
    # unscoped job) must equal the oracle; detail_gpu_count, already scoped
    # by the Job Detail GPU stats, keeps the capture.
    if (
      o is not None
      and pair != (g["value"], g.get("no_data_reason"))
      and (o["value"], o.get("no_data_reason"))
      != (n["value"], n.get("no_data_reason"))
    ):
      assert b.get("no_data_reason") == o.get("no_data_reason"), (
        f"jid={jid} {key} reason vs oracle"
      )
      want = o["value"]
      want = want if want is None else pytest.approx(want, rel=RTOL_EXACT)
      assert b["value"] == want, f"jid={jid} {key}: {b['value']!r} vs {o!r}"
      affinity_moved += 1
      _record_deviation("metrics_gpu_affinity", key[1], 1.0)
      continue
    if (jid, *key) in GOLDEN_GPU_DEVICE_PEAK_DEVIATIONS:
      oracle = _gpu_device_peak_oracle(table, key[0], "power_usage")
      assert b["value"] == pytest.approx(oracle, rel=RTOL_EXACT, abs=0), (
        f"jid={jid} {key}: {b['value']!r} vs oracle {oracle!r}"
      )
      gv = g["value"]
      assert gv is None or abs(oracle - gv) > SQL_SUM_RTOL * abs(gv), (
        f"jid={jid} {key}: stale deviation"
      )
      _record_deviation("metrics_gpu_device_peak", key[1], 1.0)
      continue
    applies, oracle = _per_host_axis_oracle(table, jid, key)
    if (jid, *key) in (
      GOLDEN_FIRST_ARC_PEAK_DEVIATIONS.keys()
      | GOLDEN_SINGLE_HOST_BIN_PEAK_DEVIATIONS.keys()
    ):
      # A listed row must still differ from the capture beyond the float4
      # capture noise (no stale entry).
      bv, gv = b["value"], g["value"]
      assert (bv is None) != (gv is None) or (
        gv is not None and abs(bv - gv) > SQL_SUM_RTOL * abs(gv)
      ), f"jid={jid} {key}: stale deviation"
    if applies and key[1] in GOLDEN_IMBALANCE_ORACLE_METRICS:
      if b["value"] != g["value"]:
        _assert_imbalance_row(
          b,
          oracle,
          metrics_mod._COMPLEX_NO_DATA_REASONS[key[1]],
          f"jid={jid} {key}",
        )
        _record_deviation("metrics_per_host_axis_oracle", key[1], 1.0)
        continue
    elif applies and b["value"] != g["value"]:
      want = oracle if oracle is None else pytest.approx(oracle, rel=RTOL_EXACT)
      assert b["value"] == want, (
        f"jid={jid} {key}: {b['value']!r} vs {oracle!r}"
      )
      if oracle is not None:
        assert b.get("no_data_reason") is None, f"jid={jid} {key} reason"
      _record_deviation("metrics_per_host_axis_oracle", key[1], 1.0)
      continue
    if (
      key[1] in GOLDEN_NULL_DEFECTS
      and g["value"] is None
      and b["value"] is not None
    ):
      oracle = _avg_cpuusage_oracle(
        table, golden["job"]["ncores"], golden["job"]["nhosts"]
      )
      assert oracle is not None, f"jid={jid} {key}: oracle found no rows"
      assert b.get("no_data_reason") is None, f"jid={jid} {key} reason"
      assert float(b["value"]) == pytest.approx(oracle, rel=1e-9), (
        f"jid={jid} {key}: {b['value']} vs oracle {oracle}"
      )
      _record_deviation("metrics_golden_null_defect", key[1], 1.0)
      continue
    if g.get(
      "no_data_reason"
    ) == metrics_mod.NO_SIMPLE_SAMPLES_MSG and _schema_absence_reason_ok(
      table, b
    ):
      assert g["value"] is None, f"jid={jid} {key}: golden had a value"
      _record_deviation("metrics_schema_absence_reason", key[1], 1.0)
      continue
    assert b.get("no_data_reason") == g.get("no_data_reason"), (
      f"jid={jid} {key} reason"
    )
    gv, bv = g["value"], b["value"]
    if gv is None or bv is None:
      assert gv is None and bv is None, f"jid={jid} {key}: {bv!r} vs {gv!r}"
      continue
    gv, bv = float(gv), float(bv)
    if math.isnan(gv) or math.isnan(bv):
      assert math.isnan(gv) and math.isnan(bv), f"jid={jid} {key}: {bv} vs {gv}"
      continue
    rel = abs(bv - gv) / max(abs(gv), np.finfo(float).tiny)
    if rel > SQL_SUM_RTOL:
      # D38: the pandas path saw text-rounded float4 values; prove the
      # kernel logic agrees when fed the same rounded inputs.
      rv = _rounded_value(key)
      assert rv is not None and not math.isnan(float(rv)), (
        f"jid={jid} {key} rounded None"
      )
      rel_r = abs(float(rv) - gv) / max(abs(gv), np.finfo(float).tiny)
      _record_deviation("metrics_float4_text_rounding", key[1], rel)
      assert rel_r <= SQL_SUM_RTOL, (
        f"jid={jid} {key}: exact {bv} rounded {rv} vs golden {gv} rel {rel_r:.3e}"
      )
      continue
    _record_deviation("metrics", key[1], rel)
  assert affinity_rows is None or affinity_moved, (
    f"jid={jid}: stale affinity deviation"
  )


def _text_rounded_table(
  table: ColumnarJobTable, golden: dict
) -> ColumnarJobTable:
  """
  Same job with ``value`` / ``arc`` / ``delta`` replaced by the shortest
  decimal text of each float4, as the pandas path received them from
  PostgreSQL's text protocol (plan D38).
  """
  import dataclasses

  f = table.frame

  def _pg_float4_text(v: float) -> float:
    """PostgreSQL ``float4out`` (Ryu shortest round-trip, ties excluded)."""
    v32 = np.float32(v)
    lo = float(np.nextafter(v32, np.float32(-np.inf)))
    hi = float(np.nextafter(v32, np.float32(np.inf)))
    for prec in range(1, 10):
      d = float(f"{float(v32):.{prec}g}")
      if np.float32(d) != v32:
        continue
      if d in ((float(v32) + lo) / 2, (float(v32) + hi) / 2):
        continue
      return d
    return float(v32)

  def _round(col: np.ndarray) -> np.ndarray:
    finite = np.isfinite(col)
    uniq, inverse = np.unique(col[finite], return_inverse=True)
    mapped = np.array(
      [_pg_float4_text(float(u)) for u in uniq], dtype=np.float64
    )
    # Decimal text is not float4: keep this oracle frame float64.
    out = col.astype(np.float64)
    out[finite] = mapped[inverse]
    return out

  frame = dataclasses.replace(
    f, value=_round(f.value), arc=_round(f.arc), delta=_round(f.delta)
  )
  return table_from_golden(table.jid, frame, golden["jid_table"])


# -- K2 / K3: detail payloads, type detail, roofline --------------------------


def _vals(seq):
  return np.array([np.nan if v is None else float(v) for v in seq], dtype=float)


@pytest.mark.parametrize("jid", _JIDS or ["__no_corpus__"])
def test_job_detail_fsio_gpu_match_golden(jid, golden_jobs):
  if jid == "__no_corpus__":
    pytest.skip("golden corpus absent")
  from hpcperfstats.analysis.metrics.lib.columnar import detail_series as ds
  from hpcperfstats.analysis.metrics.lib.gpu_job_detail_summary import (
    reduce_gpu_agg_to_util_stats,
  )

  table, golden = golden_jobs[jid]
  payload = golden["detail"]["job_detail"][""]["payload"]
  # FSIO: totals come from persisted metrics in the pandas path; peaks too.
  g_fsio = payload.get("fsio") or {}
  totals = ds.fsio_totals(table)
  assert sorted(totals) == sorted(g_fsio), (
    f"jid={jid} fsio families {sorted(totals)} vs {sorted(g_fsio)}"
  )
  for key, (r_mb, w_mb) in totals.items():
    g_r, g_w, g_pm, g_pi = (list(g_fsio[key]) + [None] * 4)[:4]
    for name, mine, theirs in (("read", r_mb, g_r), ("write", w_mb, g_w)):
      assert math.isclose(
        mine, float(theirs or 0.0), rel_tol=SQL_SUM_RTOL, abs_tol=0.0
      ), f"jid={jid} fsio {key} {name}: {mine} vs {theirs}"
    pm, pi = ds.fsio_peaks(table, key)
    for name, mine, theirs in (
      ("peak_mb_s", pm, g_pm),
      ("peak_iops", pi, g_pi),
    ):
      if theirs is None or mine is None:
        assert theirs is None and mine is None, (
          f"jid={jid} fsio {key} {name}: {mine} vs {theirs}"
        )
      else:
        rel = abs(mine - float(theirs)) / max(
          abs(float(theirs)), np.finfo(float).tiny
        )
        _record_deviation("detail_fsio", f"{key}_{name}", rel)
        assert rel <= SQL_SUM_RTOL, (
          f"jid={jid} fsio {key} {name}: {mine} vs {theirs}"
        )
  # GPU summary and inventory.
  active, vmax, vmean = reduce_gpu_agg_to_util_stats(ds.gpu_agg_rows(table))
  count = ds.gpu_count_total(table)
  for name, mine in (
    ("gpu_active", active),
    ("gpu_utilization_max", vmax),
    ("gpu_utilization_mean", vmean),
    ("gpu_count", count),
  ):
    theirs = payload.get(name)
    if theirs is None or mine is None:
      assert theirs is None and mine is None, (
        f"jid={jid} {name}: {mine} vs {theirs}"
      )
    else:
      assert math.isclose(float(mine), float(theirs), rel_tol=RTOL_EXACT), (
        f"jid={jid} {name}"
      )
  inv = ds.gpu_inventory(table)
  g_inv = payload.get("gpu_inventory") or []
  assert len(inv) == len(g_inv), (
    f"jid={jid} inventory length {len(inv)} vs {len(g_inv)}"
  )
  for mine, theirs in zip(inv, g_inv, strict=True):
    assert (mine["host"], mine["dev"], mine["type"]) == (
      theirs["host"],
      theirs["dev"],
      theirs["type"],
    )
    assert mine["sample_count"] == theirs["sample_count"]
    for k in ("util_max", "util_mean", "power_max_w"):
      a, b = mine.get(k), theirs.get(k)
      if a is None or b is None:
        assert a is None and b is None, f"jid={jid} inventory {k}: {a} vs {b}"
      else:
        assert math.isclose(float(a), float(b), rel_tol=RTOL_EXACT), (
          f"jid={jid} inventory {k}"
        )


@pytest.mark.parametrize("jid", _JIDS or ["__no_corpus__"])
def test_type_detail_series_match_golden(jid, golden_jobs):
  if jid == "__no_corpus__":
    pytest.skip("golden corpus absent")
  from hpcperfstats.analysis.metrics.lib.columnar import (
    type_detail_series as tds,
  )

  table, golden = golden_jobs[jid]
  g_types = golden["series"].get("type_detail") or {}
  g_payloads = golden["detail"].get("type_detail") or {}
  for type_name in sorted(table.schema):
    g = g_types.get(type_name)
    assert g is not None, (
      f"jid={jid} type {type_name} absent from golden series"
    )
    if g.get("error"):
      continue
    events_units = [tuple(x) for x in g["events_units"]]
    # Event (unit) pairs: same set (the ORM returned them in database order).
    mine_eu = tds.events_units_for_first_host(table, type_name, None)
    assert sorted(e for e, _u in mine_eu) == sorted(
      e for e, _u in events_units
    ), f"jid={jid} type {type_name} events differ"
    assert tds.type_list_for_first_host(table, type_name) == list(
      g["type_list"]
    )
    series = tds.build_type_detail_series(
      table, type_name, events_units, g["type_list"]
    )
    gcols = g["columns"]
    g_metric_cols = sorted(
      c for c in gcols if c not in ("index", "host", "time")
    )
    assert sorted(series.frame.columns) == g_metric_cols, (
      f"jid={jid} type {type_name} columns"
    )
    if not gcols:
      assert series.frame.empty
      continue
    g_index = _golden_frame_rows(gcols)
    keys = list(
      zip(series.frame.host_names(), series.frame.time_us.tolist(), strict=True)
    )
    assert set(keys) == set(g_index), (
      f"jid={jid} type {type_name} base rows differ"
    )
    order = np.array([g_index[k] for k in keys])
    for col in g_metric_cols:
      rel = _rel_dev(series.frame.columns[col], _vals(gcols[col])[order])
      _record_deviation("type_detail", f"{type_name}.{col}", rel)
      assert rel <= SQL_SUM_RTOL, (
        f"jid={jid} type {type_name} {col} rel {rel:.3e}"
      )
    # stats_data of the persisted artifact (per-dt means, pandas order).
    g_payload = g_payloads.get(type_name, {}).get("payload") or {}
    rows, cols = tds.stats_data_rows(series)
    assert cols == list(g_payload.get("schema") or []), (
      f"jid={jid} type {type_name} schema order"
    )
    g_rows = g_payload.get("stats_data") or []
    assert len(rows) == len(g_rows), f"jid={jid} type {type_name} stats rows"
    for (dt, vals), (g_dt, g_vals) in zip(rows, g_rows, strict=True):
      assert dt == g_dt, f"jid={jid} type {type_name} dt {dt} vs {g_dt}"
      rel = _rel_dev(np.array(vals, dtype=float), _vals(g_vals))
      assert rel <= SQL_SUM_RTOL, (
        f"jid={jid} type {type_name} stats {dt} rel {rel:.3e}"
      )


def _roofline_rows(points):
  if points is None:
    return {}
  devs = points.dev_names()
  return {
    (h, d, int(t)): (float(f), float(b))
    for h, d, t, f, b in zip(
      points.host_names(),
      devs,
      points.time_us.tolist(),
      points.flops_gf,
      points.bw_gb,
      strict=True,
    )
  }


def _golden_roofline_rows(cols):
  if not cols:
    return {}
  devs = cols.get("dev") or [""] * len(cols["host"])
  return {
    (h, "" if d is None else str(d), int(t)): (float(f), float(b))
    for h, d, t, f, b in zip(
      cols["host"],
      devs,
      cols["time"],
      cols["flops_gf"],
      cols["bw_gb"],
      strict=True,
    )
  }


@pytest.mark.parametrize("jid", _JIDS or ["__no_corpus__"])
def test_roofline_points_match_golden(jid, golden_jobs):
  if jid == "__no_corpus__":
    pytest.skip("golden corpus absent")
  from hpcperfstats.analysis.metrics.lib.columnar import roofline_series as rs

  table, golden = golden_jobs[jid]
  for section, fn in (
    ("roofline", rs.cpu_roofline_points),
    ("gpu_roofline", rs.gpu_roofline_points),
  ):
    g = golden["series"][section]
    out = fn(table)
    points, reason = out[0], out[1]
    if section == "gpu_roofline":
      assert out[2] == g.get("bw_axis"), (
        f"jid={jid} gpu bw axis {out[2]} vs {g.get('bw_axis')}"
      )
    if section == "roofline" and jid in GOLDEN_HARD_ZERO_CPU_FLOP_JIDS:
      flops = _golden_roofline_rows(g["columns"]).values()
      assert g["reason"] is None and flops, f"stale: jid={jid} {section}"
      assert all(f == 0.0 for f, _bw in flops), f"stale: jid={jid} {section}"
      assert not _frame_has_direct_perf_rows(table), f"stale: jid={jid}"
      assert points is None and reason, f"jid={jid} {section}: {reason}"
      _record_deviation(f"{section}_hard_zero_cpu_flop", "rows", 1.0)
      continue
    if g["reason"] is not None:
      assert points is None, (
        f"jid={jid} {section}: pandas had no points ({g['reason']})"
      )
      assert reason == g["reason"], (
        f"jid={jid} {section} reason differs:\n{reason}\n{g['reason']}"
      )
      continue
    assert points is not None and reason is None, (
      f"jid={jid} {section}: columnar reason {reason}"
    )
    mine = _roofline_rows(points)
    theirs = _golden_roofline_rows(g["columns"])
    # D36: the pandas inner join lacked all-NULL samples that the columnar
    # rule keeps as zero rows; the figure drops zero FLOPS / BW points anyway.
    extra = set(mine) - set(theirs)
    for key in extra:
      flops, bw = mine[key]
      assert flops == 0.0 or bw == 0.0, (
        f"jid={jid} {section} unexplained extra point {key}"
      )
      _record_deviation(f"{section}_zero_points", "rows", 1.0)
    assert set(theirs) <= set(mine), f"jid={jid} {section} point keys missing"
    for key in theirs:
      for idx, name in ((0, "flops_gf"), (1, "bw_gb")):
        a, b = mine[key][idx], theirs[key][idx]
        rel = (
          abs(a - b) / max(abs(b), np.finfo(float).tiny)
          if not (math.isnan(a) and math.isnan(b))
          else 0.0
        )
        _record_deviation(section, name, rel)
        assert rel <= SQL_SUM_RTOL, (
          f"jid={jid} {section} {key} {name}: {a} vs {b}"
        )
    peaks = (
      rs.max_converted_sum_val(table, "cpu_peak_fp64_flops_per_s", 1e-9)
      if section == "roofline"
      else None
    )
    del peaks  # peak inference is covered by test_roofline_peaks_match_golden


@pytest.mark.parametrize("jid", _JIDS or ["__no_corpus__"])
def test_roofline_peaks_match_golden(jid, golden_jobs):
  if jid == "__no_corpus__":
    pytest.skip("golden corpus absent")
  from hpcperfstats.analysis.metrics.lib.plot import roofline_peaks as rp

  table, golden = golden_jobs[jid]
  cpu = rp.infer_cpu_roofline_peak_flops_and_bw_gbps(table)
  gpu = rp.infer_gpu_roofline_peak_flops_and_bw_gbps(
    table, bw_axis=golden["series"]["gpu_roofline"].get("bw_axis")
  )
  for name, mine, theirs in (
    ("cpu", cpu, golden["series"]["roofline"]["peaks"]),
    ("gpu", gpu, golden["series"]["gpu_roofline"]["peaks"]),
  ):
    for a, b in zip(mine, theirs, strict=True):
      if a is None or b is None:
        assert a is None and b is None, (
          f"jid={jid} {name} peaks {mine} vs {theirs}"
        )
      else:
        rel = abs(float(a) - float(b)) / max(
          abs(float(b)), np.finfo(float).tiny
        )
        _record_deviation("roofline_peaks", name, rel)
        assert rel <= SQL_SUM_RTOL, f"jid={jid} {name} peaks {mine} vs {theirs}"


def test_avg_cpuusage_golden_null_rows_checked_against_oracle(
  golden_jobs, monkeypatch
):
  """
  The GOLDEN_NULL_DEFECTS path is exercised (not vacuous) and discriminates:
  at least one corpus job has a NULL golden avg_cpuusage, the columnar value
  equals the independent oracle, and a 1% error would fail the same check.
  """
  from types import SimpleNamespace

  from hpcperfstats.analysis.metrics.lib import metrics as metrics_mod

  if not golden_jobs:
    pytest.skip("golden corpus absent")
  checked = []
  for jid, (table, golden) in sorted(golden_jobs.items()):
    gm = golden["metrics"]
    gold = {r["metric"]: r for r in gm["rows"]}
    if gold.get("avg_cpuusage", {}).get("value") is not None:
      continue
    monkeypatch.setattr(
      metrics_mod, "open_job_table", lambda job, _t=table, **_kw: _t
    )
    monkeypatch.setattr(
      metrics_mod,
      "_in_window_telemetry_bounds_for_job",
      lambda job, _g=gm: (
        _g["telemetry_first_time"],
        _g["telemetry_last_time"],
      ),
    )
    job = SimpleNamespace(
      jid=jid,
      nhosts=golden["job"]["nhosts"],
      ncores=golden["job"]["ncores"],
      artifact_only=False,
    )
    rows = metrics_mod.Metrics().compute_metrics(job)["rows"]
    value = {r["metric"]: r for r in rows}["avg_cpuusage"]["value"]
    if value is None:
      continue
    oracle = _avg_cpuusage_oracle(
      table, golden["job"]["ncores"], golden["job"]["nhosts"]
    )
    assert float(value) == pytest.approx(oracle, rel=1e-9), jid
    wrong = float(value) * 1.01 + 0.01
    assert wrong != pytest.approx(oracle, rel=1e-9), jid
    checked.append((jid, float(value)))
  assert checked, "no corpus job exercises the avg_cpuusage oracle path"
  assert any(v > 0 for _j, v in checked), "only zero-valued jobs checked"
