"""
Metric computation for jobs: simple metrics (job_arc/time_bucket) and complex
metrics (avg_freq, avg_ethbw, mem_hwm, etc.) via utils-compatible job view.
Results written to metrics_data.

DB access is thread-safe: the titled worker pool closes stale thread-local
connections around each task; writes are done by the draining parent thread.

Attributes:
  ALL_HOSTS_ZERO_MSG: no_data_reason of a node imbalance whose compared
    hosts all read 0 (no positive peak in any bin, so 0/0).
  ENERGY_BELOW_MIN_FOR_RATIO_MSG: no_data_reason of a FLOP per Wh metric
    whose device energy is below ``MIN_ENERGY_WH_FOR_RATIO``.
  INSUFFICIENT_DATA_FOR_METRICS_PROCESSING: Attribute.
  MIN_ENERGY_WH_FOR_RATIO: Smallest device energy (Wh) a FLOP per Wh ratio
    is stored for.
  MODULE_POWER_NOT_SEPARABLE_MSG: no_data_reason of a FLOP per Wh metric on
    a job whose node power came from module power (GH200).
  NO_ROOFLINE_PEAK_MSG: no_data_reason of a percent-of-peak metric without
    a positive ``host_roofline_peak`` value.
  METRICS_CONTRACT_VERSION: Metrics contract version stamped on job_data;
    bump on any metric semantics change (backfill lane recomputes).
  METRICS_FAILED_FINAL_REASON: no_data_reason for rows a backfill job never
    produced after the daily backoff step.
  METRICS_HOST_QUERY_BATCH: Attribute.
  METRIC_NOT_COMPUTED_YET: Attribute.
  NO_GPU_AGGREGATE_TELEMETRY: Attribute.
  NON_FINITE_RESULT_MSG: no_data_reason of a metric whose computed value
    was NaN or infinite (stored as None, never as NaN).
  NO_SIMPLE_SAMPLES_MSG: Attribute.
  NOT_MEASURED_BY_MONITOR_BUILD_MSG: Researcher-visible no_data_reason of a
    CPU FLOP / INT metric whose ``host_cpu_hw`` keys no host measured (no
    direct-perf rows: the monitor 3.0 constant 0).
  NO_TIME_SERIES_MSG: Attribute.
  STAFF_ONLY_JOB_METRICS: Catalog metrics computed for every job but shown
    to staff sessions only (PMU sharing diagnostics).
  _BIN_PHASE_MIN_RESULTANT: Mean resultant length below which the sample
    phases are spread over the bin period and the bin phase is 0.
  _COMPLEX_NO_DATA_REASONS: Attribute.
  _COMPLEX_PLACEHOLDER_TYPE_UNITS: Attribute.
  _DIRECT_PERF_GATED_EVENTS: Metric to the ``host_cpu_hw`` keys only a
    direct-perf reader measures; only ``direct_perf_hosts`` count for them.
  _GPU_JOB_DETAIL_CATALOG: Attribute.
  _GPU_PERCENT_GAUGE_SOURCES: GPU percent gauge metric to ``(event, vendor
    types tried in order)``; the job mean of the first type with samples.
  _GPU_THROTTLE_FLAG_METRICS: Time-share metric to its DCGM clock event
    reason bit (``gpu_clock_reasons.THROTTLE_SHARE_METRICS``).
  _POWER_EFFICIENCY_METRICS: Complex metrics computed by
    ``_power_efficiency_value`` (FLOP per Wh, GPU throttle reasons, PCIe
    replays, percent of roofline peak).
  _GPU_VALUE_REASON_TYPES: GPU types the vendor-ordered GPU gauge metrics
    read; none in the schema means no GPU collector.
  _HOST_DATA_ROWS_MEMO_MAX_TIME_IN: Attribute.
  _HOST_IB_PACKET_EVENT_PAIRS: host_ib ``(xmit, rcv)`` packet counter keys in
    preference order: kernel sysfs ``port_*_packets``, then the retired MAD
    ``port_*_pkts`` (history and legacy ``host_ib_ext``).
  _IB_DATA_BYTES_PER_WORD: Bytes per host_ib ``port_*_data`` count; the raw
    ``value`` is in 4-byte words (schema ``U=4B`` scales ``delta`` only).
  _MAX_FABRIC_BW_SANITY_MB_S: Attribute.
  _MAX_SANE_GPU_LINK_GBPS: Attribute.
  _MAX_SANE_PACKETRATE: Attribute.
  _NV_AMD_GPU_TYPES: Vendor order of the NVIDIA / AMD GPU gauge metrics.
  _PARENT_PERSIST_TIMEOUT_MARKERS: Attribute.
  _SHORT_INTERVAL_FRACTION: Fraction of the bin period below which an
    interval marks an extra sample that merges on the peak path.
  _TIME_IMBALANCE_MAX_SLICE_RATIO: Attribute.
  _US_PER_S: Microseconds per second (frame times are int64 us).
  _VECTOR_WIDTHS_32B: Single-precision PMC FP event to FLOP lanes per
    instruction (1 = scalar).
  _VECTOR_WIDTHS_64B: Double-precision PMC FP event to FLOP lanes per
    instruction (1 = scalar).
"""

from __future__ import annotations

import contextlib
import enum
import itertools
import json
import math
import sys
import threading
import time
import traceback
from collections.abc import Collection, Iterator, Mapping, Sequence
from typing import Any, NamedTuple

import numpy as np
from django.db import connections, transaction
from django.db.models import Max, Min
from django.db.utils import DatabaseError, OperationalError
from django.utils import timezone as django_timezone
from numpy import amax, diff, mean

import hpcperfstats.dbload.lib.conf_parser as cfg
from hpcperfstats.analysis.metrics.lib import phase_profile
from hpcperfstats.analysis.metrics.lib.beegfs_metadata_iops_events import (
  BEEGFS_METADATA_IOPS_EVENTS,
)
from hpcperfstats.analysis.metrics.lib.columnar import (
  consumed_series,
  segments as _columnar_sg,
)
from hpcperfstats.analysis.metrics.lib.columnar.detail_series import (
  gpu_summary_tuple,
  host_trapezoid_integral,
  job_cpu_gpu_watt_hours,
  job_device_energy,
  max_node_power_est_w,
  mean_node_power_est_w,
)
from hpcperfstats.analysis.metrics.lib.columnar.job_table import (
  direct_perf_hosts,
  open_job_table,
)
from hpcperfstats.analysis.metrics.lib.columnar.kernels import (
  MODE_ORM,
  bucketed_job_value,
)
from hpcperfstats.analysis.metrics.lib.columnar.roofline_series import (
  max_converted_sum_val,
)
from hpcperfstats.analysis.metrics.lib.db_retry import run_with_db_retry
from hpcperfstats.analysis.metrics.lib.gen import jid_table
from hpcperfstats.analysis.metrics.lib.gen.cpu_fp_events import (
  INTEL_FP_ARITH_ALL_LANES,
  INTEL_FP_ARITH_DOUBLE_LANES,
  INTEL_FP_ARITH_SINGLE_LANES,
)
from hpcperfstats.analysis.metrics.lib.gen.imc_cas_bw import (
  DDR_CAS_GIB,
  HBM_CAS_GIB,
  combine_cas_bw_scalars,
)
from hpcperfstats.analysis.metrics.lib.gen.utils import utils
from hpcperfstats.analysis.metrics.lib.job_detail_fsio import (
  compute_job_detail_fsio_metric_rows,
  fsio_job_detail_catalog,
)
from hpcperfstats.analysis.metrics.lib.llite_metadata_iops_events import (
  LLITE_METADATA_IOPS_EVENTS,
)
from hpcperfstats.analysis.metrics.lib.sentinel_profile import (
  pmu_contended_sample_times,
)
from hpcperfstats.analysis.metrics.lib.sentinel_reasons import (
  no_data_reason as sentinel_no_data_reason,
  quality_codes,
  quality_note,
  researcher_reason,
  researcher_visible,
)
from hpcperfstats.dbload.lib.db_unavailable import DatabaseUnavailableExit
from hpcperfstats.dbload.lib.monitor_naming.canonical import (
  AMD_DF_STATS_TYPES,
  AMD_FP_DP_OPS,
  FP_OPS_RETIRED,
  HOST_BLOCK_TYPE,
  HOST_CPU_HW_TYPE,
  HOST_CPU_TYPE,
  HOST_IB_TYPE,
  HOST_LNET_TYPE,
  HOST_MEM_JOB_TYPE,
  HOST_MEM_TYPE,
  HOST_NUMA_TYPE,
  HOST_OPA_TYPE,
  INTEL_FP_ARITH_ALL_EVENTS,
  INTEL_FP_ARITH_DOUBLE_EVENTS,
  INTEL_FP_ARITH_SINGLE_EVENTS,
  INTEL_GPU_COMPUTE_ENGINE_UTIL,
  INTEL_LEGACY_SSE_FLOP_EVENTS,
  LUSTRE_LLITE_TYPE,
  NVIDIA_GPU_INTEGER_ACTIVE,
  NVIDIA_GPU_TENSOR_DMMA_ACTIVE,
  OPA_DATA_BYTES_PER_COUNT,
)
from hpcperfstats.dbload.lib.monitor_naming.resolve import (
  amd_df_bw_event_conv_tries,
  amd_df_types_probe_order,
  amd_pmc_type_names,
  arm_dram_bw_event_names,
  arm_est_flops_event_names,
  arm_fp_dp_spec_event_names,
  arm_fp_hp_spec_event_names,
  arm_fp_sp_spec_event_names,
  arm_imc_types_probe_order,
  arm_int8_ops_event_names,
  arm_int16_ops_event_names,
  core_pmc_types_probe_order,
  dram_cas_read_write_pairs,
  event_probe_names_for_type,
  events_probe_names,
  grace_fp_scalar_double_event_names,
  grace_fp_scalar_single_event_names,
  hbm_cas_read_write_pairs,
  host_cpu_hw_type_names,
  host_mem_job_type_names,
  host_mem_type_names,
  imc_types_probe_order,
  pmu_sharing_event_names,
  resolve_get_type,
  type_probe_names,
)
from hpcperfstats.dbload.lib.print_utils import log_print
from hpcperfstats.dbload.lib.sync_timedb_session_executor import (
  SyncTimedbThreadPool,
)
from hpcperfstats.lib.dcgm_blank import (
  is_dcgm_numeric_blank,
  nan_out_dcgm_numeric_blanks,
)
from hpcperfstats.lib.gpu_clock_reasons import (
  CLOCK_REASON_BLANK_THRESHOLD,
  GPU_IDLE,
  THROTTLE_SHARE_METRICS,
)
from hpcperfstats.lib.monitor_sentinel import DISABLED_CODE
from hpcperfstats.site.lib.machine.job_list_performance import (
  refresh_job_performance_rank_on_commit,
)
from hpcperfstats.site.lib.machine.models import (
  host_data,
  job_data,
  metrics_data,
)

_PARENT_PERSIST_TIMEOUT_MARKERS = (
  "statement timeout",
  "lock timeout",
  "canceling statement due to statement timeout",
  "canceling statement due to lock timeout",
)


class MetricsRunWorkerStallError(TimeoutError):
  """
  Raised when ``Metrics.run`` makes no worker-result progress for too long.

  Attributes:
    partial_outcomes: Attribute.
    pending_jobs: Attribute.
    pool_reset_confirmed: Attribute.
    stalled_for_s: Attribute.
  """

  def __init__(
    self,
    stalled_for_s: Any,
    message: Any,
    pool_reset_confirmed: bool = False,
    *,
    partial_outcomes: Any | None = None,
    pending_jobs: Any | None = None,
  ) -> None:
    """
    Initialize a new instance.

    Args:
      stalled_for_s (Any): Stalled for s passed to this helper.
      message (Any): Message passed to this helper.
      pool_reset_confirmed (bool): Boolean flag for pool reset confirmed.
      partial_outcomes (Any | None): One of ``Any``, ``None``.
      pending_jobs (Any | None): One of ``Any``, ``None``.

    Returns:
      None

    Examples:
      >>> err = MetricsRunWorkerStallError(
      ...   "900", "metrics run stalled", pending_jobs=["101", "102"]
      ... )
      >>> err.stalled_for_s, err.pool_reset_confirmed, err.pending_jobs
      (900.0, False, ['101', '102'])
      >>> isinstance(err, TimeoutError), str(err), err.partial_outcomes
      (True, 'metrics run stalled', [])
    """
    super().__init__(message)
    self.stalled_for_s = float(stalled_for_s)
    self.pool_reset_confirmed = bool(pool_reset_confirmed)
    self.partial_outcomes = list(partial_outcomes or [])
    self.pending_jobs = list(pending_jobs or [])


def _metrics_jid_value(job_or_pk: Any) -> Any:
  """
  Stable jid string from either a job-like object or a raw primary key.

  Args:
    job_or_pk (Any): Job or pk passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _metrics_jid_value(None)  # doctest: +SKIP
  """
  return _coerce_metrics_identity_str(getattr(job_or_pk, "jid", job_or_pk))


def _metrics_run_outcome(
  jid: Any,
  *,
  ok: Any,
  status: Any,
  persisted_rows: int = 0,
  distinct_time_count: Any | None = None,
  persist_s: float = 0.0,
  error_type: Any | None = None,
  error_message: Any | None = None,
) -> Any:
  """
  Canonical per-jid outcome emitted by ``Metrics.run``.

  Args:
    jid (Any): Jid passed to this helper.
    ok (Any): Ok passed to this helper.
    status (Any): Status passed to this helper.
    persisted_rows (int): Integer value for persisted rows.
    distinct_time_count (Any | None): One of ``Any``, ``None``.
    persist_s (float): Floating-point value for persist s.
    error_type (Any | None): One of ``Any``, ``None``.
    error_message (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> out = _metrics_run_outcome(
    ...   "101", ok=1, status="ok", persisted_rows=42, persist_s=-1.0
    ... )
    >>> out["jid"], out["ok"], out["persisted_rows"], out["persist_s"]
    ('101', True, 42, 0.0)
    >>> out["error_type"] is None and out["distinct_time_count"] is None
    True
  """
  return {
    "jid": _metrics_jid_value(jid),
    "ok": bool(ok),
    "status": str(status),
    "persisted_rows": int(max(0, persisted_rows)),
    "distinct_time_count": distinct_time_count,
    "persist_s": float(max(0.0, persist_s)),
    "error_type": error_type,
    "error_message": error_message,
  }


def _is_parent_persist_timeout_error(exc: Any) -> Any:
  """
  Best-effort classification for bounded persist timeout/lock timeout failures.

  Args:
    exc (Any): Exception instance being classified or logged.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _is_parent_persist_timeout_error(None)  # doctest: +SKIP
  """
  text = str(exc or "").lower()
  return any(marker in text for marker in _PARENT_PERSIST_TIMEOUT_MARKERS)


def _log_exception_details(prefix: Any, exc: Any) -> None:
  """
  Emit type/repr and traceback lines for diagnostics-first scheduler logs.

  Args:
    prefix (Any): Prefix passed to this helper.
    exc (Any): Exception instance being classified or logged.

  Returns:
    None

  Examples:
    >>> _log_exception_details(None, None)  # doctest: +SKIP
  """
  et = type(exc).__name__
  log_print(
    f"{prefix}: exception_type={et} exception_repr={exc!r}",
    flush=True,
  )
  tb_lines = traceback.format_exception(type(exc), exc, exc.__traceback__)
  for raw in tb_lines:
    for line in str(raw).splitlines():
      if line.strip():
        log_print(f"{prefix}: traceback {line}", flush=True)
  cause = getattr(exc, "__cause__", None)
  if cause is not None:
    log_print(
      f"{prefix}: cause_type={type(cause).__name__} cause_repr={cause!r}",
      flush=True,
    )
  context = getattr(exc, "__context__", None)
  if context is not None and context is not cause:
    log_print(
      f"{prefix}: context_type={type(context).__name__} context_repr={context!r}",
      flush=True,
    )


def _coerce_metrics_identity_str(value: Any) -> Any:
  """
  Stable string for metrics_data keys and set/hash uses (never lists/dicts raw).

  Bad monitor/ingest payloads occasionally surface list-typed labels in
    host_data
  or schema-derived paths; using those in ``set`` membership, ``frozenset``, or
  ORM dedupe keys raises ``unhashable type: 'list'``.

  Args:
    value (Any): Value to inspect (typically a numeric scalar).

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _coerce_metrics_identity_str(None)  # doctest: +SKIP
  """
  if value is None:
    return ""
  if isinstance(value, str):
    return value
  if isinstance(value, (list, tuple, set)):
    return ",".join(str(v) for v in value)
  if isinstance(value, dict):
    try:
      return json.dumps(value, sort_keys=True, separators=(",", ":"))
    except TypeError:
      return str(value)
  return str(value)


def _hashable_metric_events_signature(events: Any) -> Any:
  """
  Tuple of stable strings for ``simple_metric_cache`` / ``rows_cache`` dict.

    keys.

  ``tuple(events)`` is unsafe when ingest/catalog corruption nests lists inside
  ``events`` - the tuple can contain a raw ``list``, which is unhashable and
  crashes ``cache_key in cache`` during ``job_arc`` / ``job_value_mean``.

  Args:
    events (Any): Events passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _hashable_metric_events_signature(None)  # doctest: +SKIP
  """
  if not events:
    return ()
  return tuple(_coerce_metrics_identity_str(e) for e in events)


def _flatten_event_names_for_host_data_query(
  events: Any,
  typ: Any | None = None,
) -> Any:
  """
  Expand nested sequences and legacy event aliases for ``event__in`` queries.

  Args:
    events (Any): Events passed to this helper.
    typ (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _flatten_event_names_for_host_data_query(None, None)  # doctest: +SKIP
  """
  return events_probe_names(events, typ=typ)


def _sanitize_metrics_compute_rows(rows: Any) -> Any:
  """
  Normalize type/metric/units on every worker-produced row before persist.

  Central non-finite guard: a real ``value`` (``float`` / NumPy floating;
  integers are always finite) that is NaN or infinite is stored as None with
  ``NON_FINITE_RESULT_MSG`` and ``{"codes": {}, "non_finite": True}``, so no
  metric can persist NaN or inf. A ``NoValue`` result is stored as None with
  its reason (``NoValue.ALL_HOSTS_ZERO``: ``ALL_HOSTS_ZERO_MSG`` and
  ``{"codes": {}, "all_hosts_zero": True}``;
  ``NoValue.NOT_MEASURED_BY_MONITOR_BUILD``: its message and
  ``{"codes": {}, "not_measured_by_monitor_build": True}``).

  Args:
    rows (Any): Iterable of row dicts (others and rows without ``jid`` are
      dropped).

  Returns:
    Any: list of normalized row dicts.

  Examples:
    >>> _sanitize_metrics_compute_rows(
    ...   [{"jid": "1", "metric": "m", "value": float("nan")}]
    ... )[0]["no_data_codes"]
    {'codes': {}, 'non_finite': True}
    >>> _sanitize_metrics_compute_rows(
    ...   [{"jid": "1", "metric": "m", "value": NoValue.ALL_HOSTS_ZERO}]
    ... )[0]["no_data_reason"]
    'all hosts read zero'
  """
  out = []
  for row in rows:
    if not isinstance(row, dict):
      continue
    jid = row.get("jid")
    if jid is None:
      continue
    value = row.get("value")
    if isinstance(value, NoValue):
      no_value = (value.value, value.name.lower())
    elif isinstance(value, (float, np.floating)) and not np.isfinite(value):
      no_value = (NON_FINITE_RESULT_MSG, "non_finite")
    else:
      no_value = None
    out.append(
      {
        "jid": jid,
        "type": _coerce_metrics_identity_str(row.get("type")),
        "metric": _coerce_metrics_identity_str(row.get("metric")),
        "units": _coerce_metrics_identity_str(row.get("units")),
        "value": None if no_value else value,
        "no_data_reason": no_value[0]
        if no_value
        else row.get("no_data_reason"),
        "no_data_codes": {"codes": {}, no_value[1]: True}
        if no_value
        else row.get("no_data_codes"),
      }
    )
  return out


def _finite_amax(values: Any, *, reject_dcgm_blank: bool = False) -> Any:
  """
  Return ``amax`` over finite entries, or ``None`` when none are finite.

  When ``reject_dcgm_blank`` is True, DCGM blank-family sentinels are excluded
  (GPU power / util / throttle gauges).

  Args:
    values (Any): Values passed to this helper.
    reject_dcgm_blank (bool): Boolean flag for reject dcgm blank.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _finite_amax(None, True)  # doctest: +SKIP
  """
  arr = np.asarray(values, dtype=np.float64)
  if arr.size == 0:
    return None
  if reject_dcgm_blank:
    arr = nan_out_dcgm_numeric_blanks(arr)
  fin = arr[np.isfinite(arr)]
  if fin.size == 0:
    return None
  return float(amax(fin))


def _coerced_metric_name_set(metric_names: Any) -> Any:
  """
  Return a hash-safe set of metric names from any iterable.

  Args:
    metric_names (Any): Metric names passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _coerced_metric_name_set(None)  # doctest: +SKIP
  """
  out = set()
  for name in metric_names or ():
    out.add(_coerce_metrics_identity_str(name))
  return out


# Skip time_imbalance slices where b/a is non-finite or absurd (near-zero "before"
# integral blows up the ratio); values above this are not meaningful as %.
_TIME_IMBALANCE_MAX_SLICE_RATIO = 1e9


def _time_imbalance_min_ratio_for_rate(rate: Any, tmid: Any) -> Any:
  """
  Minimum after/before mean CPU-rate ratio over mid timeline splits.

  Matches the historical ``time_imbalance`` loop (same split set, windows, and
  clamps) but uses prefix trapezoid segments so cost is ``O(n)`` in
  ``n = len(rate)`` instead of ``O(n^2)`` repeated ``trapz`` calls.

  ``rate`` / ``tmid`` are per-interval series (length ``nt - 1``). Returns the
  minimum finite ratio, or ``None`` when no slice qualifies.

  Args:
    rate (Any): Rate passed to this helper.
    tmid (Any): Tmid passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _time_imbalance_min_ratio_for_rate(None, None)  # doctest: +SKIP
  """
  rate = np.asarray(rate, dtype=np.float64)
  tmid = np.asarray(tmid, dtype=np.float64)
  n = int(rate.shape[0])
  if n < 4 or tmid.shape[0] != n:
    return None
  # Segment contributions between consecutive midpoint samples (numpy trapz).
  seg = 0.5 * (rate[:-1] + rate[1:]) * (tmid[1:] - tmid[:-1])
  # cum[k] == sum(seg[:k]) == trapz(rate[:k+1], tmid[:k+1]) for k>=1 with
  # cum[0]==0; trapz(rate[:i], tmid[:i]) == cum[i-1]; trapz(rate[i:], tmid[i:])
  # == total - cum[i] (excludes the segment that straddles i-1 -> i).
  cum = np.empty(n, dtype=np.float64)
  cum[0] = 0.0
  if n > 1:
    np.cumsum(seg, out=cum[1:])
  total = float(cum[n - 1])
  min_ratio = None
  # Historical loop: i in {2 .. nt-3} with nt = n+1 => i in {2 .. n-2}.
  for i in range(2, n - 1):
    before_window = float(tmid[i] - tmid[0])
    after_window = float(tmid[-1] - tmid[i])
    if before_window <= 0 or after_window <= 0:
      continue
    a = float(cum[i - 1]) / before_window
    if not (a > 0) or not np.isfinite(a):
      continue
    b = (total - float(cum[i])) / after_window
    if not np.isfinite(b):
      continue
    ratio = b / a
    if not np.isfinite(ratio) or ratio < 0:
      continue
    if ratio > _TIME_IMBALANCE_MAX_SLICE_RATIO:
      continue
    if min_ratio is None or ratio < min_ratio:
      min_ratio = ratio
  return min_ratio


# Default (type, units) for complex metrics when building the catalog / no-time-series rows.
# Types match the primary telemetry source for each metric (see compute_metric classes).
_COMPLEX_PLACEHOLDER_TYPE_UNITS = {
  "avg_freq": ("pmc", "GHz"),
  "avg_ethbw": ("net", "MB/s"),
  "avg_gpuutil": ("gpu", "%"),
  "avg_packetsize": (HOST_IB_TYPE, "MB"),
  "max_fabricbw": (HOST_IB_TYPE, "MB/s"),
  "max_lnetbw": (HOST_LNET_TYPE, "MB/s"),
  "max_mds": (LUSTRE_LLITE_TYPE, "iops"),
  "max_packetrate": (HOST_IB_TYPE, "#/s"),
  "max_opa_congestion_rate": (HOST_OPA_TYPE, "#/s"),
  "max_numa_remote_rate": (HOST_NUMA_TYPE, "#/s"),
  "flops_node_imbalance": ("pmc", "%"),
  "fabric_node_imbalance": (HOST_IB_TYPE, "%"),
  "dram_bw_node_imbalance": ("imc", "%"),
  "lnet_node_imbalance": ("lnet", "%"),
  "avg_tensor_active": ("nvidia_gpu", "%"),
  "avg_fp16_active": ("nvidia_gpu", "%"),
  "avg_fp32_active": ("nvidia_gpu", "%"),
  "avg_fp64_active": ("nvidia_gpu", "%"),
  "avg_gpu_mem_bw_gbps": ("nvidia_gpu", "GB/s"),
  "max_gpu_power": ("nvidia_gpu", "W"),
  "max_node_power_est_w": ("job", "W"),
  "avg_node_power_est_w": ("job", "W"),
  "job_cpu_gpu_watt_hours": ("job", "Wh"),
  "max_gpu_link_gbps": ("nvidia_gpu", "GB/s"),
  "max_gpu_clock_event_reasons": ("nvidia_gpu", "#"),
  "gpu_util_node_imbalance": ("nvidia_gpu", "%"),
  "tensor_node_imbalance": ("nvidia_gpu", "%"),
  "avg_fabric_mb_per_avg_tensor": (HOST_IB_TYPE, "MB/s"),
  "mem_hwm": (HOST_MEM_TYPE, "GiB"),
  "node_imbalance": (HOST_CPU_TYPE, "%"),
  "time_imbalance": (HOST_CPU_TYPE, "%"),
  "vecpercent_64b": ("pmc", "%"),
  "avg_vector_width_64b": ("pmc", "#"),
  "vecpercent_32b": ("pmc", "%"),
  "avg_vector_width_32b": ("pmc", "#"),
  "cpu_gflop_per_wh": ("job", "GF/Wh"),
  "gpu_gflop_per_wh": ("job", "GF/Wh"),
  "node_gflop_per_wh": ("job", "GF/Wh"),
  "gpu_clock_reasons_or": ("nvidia_gpu", "#"),
  "gpu_thr_sw_power_cap_pct": ("nvidia_gpu", "%"),
  "gpu_thr_hw_slowdown_pct": ("nvidia_gpu", "%"),
  "gpu_thr_sw_thermal_pct": ("nvidia_gpu", "%"),
  "gpu_thr_hw_thermal_pct": ("nvidia_gpu", "%"),
  "gpu_thr_hw_power_brake_pct": ("nvidia_gpu", "%"),
  "gpu_pcie_replays": ("nvidia_gpu", "#"),
  "cpu_flop_peak_pct": ("job", "%"),
  "gpu_mem_bw_peak_pct": ("job", "%"),
}

_COMPLEX_NO_DATA_REASONS = {
  "avg_freq": "No usable PMC telemetry for average CPU frequency",
  "avg_ethbw": "No usable network telemetry for average Ethernet bandwidth",
  "avg_gpuutil": "No usable GPU utilization telemetry",
  "avg_packetsize": "No usable InfiniBand/OPA telemetry for packet size",
  "max_fabricbw": "No usable fabric telemetry for peak bandwidth",
  "max_lnetbw": "No usable LNET telemetry for peak bandwidth",
  "max_mds": "No usable Lustre/NFS/BeeGFS telemetry for metadata/operation rate",
  "max_packetrate": "No usable fabric telemetry for peak packet rate",
  "max_opa_congestion_rate": "No usable OPA congestion telemetry",
  "max_numa_remote_rate": "No usable NUMA remote-access telemetry",
  "flops_node_imbalance": "No usable FLOPs telemetry for node imbalance",
  "fabric_node_imbalance": "No usable fabric telemetry for node imbalance",
  "dram_bw_node_imbalance": "No usable DRAM bandwidth telemetry for node imbalance",
  "lnet_node_imbalance": "No usable LNET byte telemetry for node imbalance",
  "avg_tensor_active": "No usable GPU tensor-activity telemetry",
  "avg_fp16_active": "No usable GPU FP16-activity telemetry",
  "avg_fp32_active": "No usable GPU FP32-activity telemetry",
  "avg_fp64_active": "No usable GPU FP64-activity telemetry",
  "avg_gpu_mem_bw_gbps": "No usable GPU memory bandwidth rate telemetry",
  "max_gpu_power": "No usable GPU power telemetry",
  "max_node_power_est_w": "No usable node power estimate telemetry",
  "avg_node_power_est_w": "No usable node power estimate telemetry",
  "job_cpu_gpu_watt_hours": (
    "No usable CPU power estimate for job energy (watt-hours)"
  ),
  "max_gpu_link_gbps": "No usable GPU PCIe/NVLink byte telemetry",
  "max_gpu_clock_event_reasons": "No usable GPU clock event reason telemetry",
  "gpu_util_node_imbalance": "No usable GPU utilization telemetry for imbalance",
  "tensor_node_imbalance": "No usable GPU tensor telemetry for imbalance",
  "avg_fabric_mb_per_avg_tensor": "No usable fabric and tensor telemetry for ratio",
  "mem_hwm": "No usable memory telemetry for high-water mark",
  "node_imbalance": "No usable CPU telemetry for node imbalance",
  "time_imbalance": "No usable CPU telemetry for time imbalance",
  "vecpercent_64b": "No usable PMC telemetry for 64b vector FLOP mix",
  "avg_vector_width_64b": "No usable PMC telemetry for 64b vector width",
  "vecpercent_32b": "No usable PMC telemetry for 32b vector FLOP mix",
  "avg_vector_width_32b": "No usable PMC telemetry for 32b vector width",
  "cpu_gflop_per_wh": (
    "No usable CPU FLOP rate or CPU power telemetry for GFLOP per Wh"
  ),
  "gpu_gflop_per_wh": (
    "No usable GPU FLOP rate (gpu_flops_rate) or GPU power for GFLOP per Wh"
  ),
  "node_gflop_per_wh": (
    "No usable CPU or GPU FLOP rate or node power estimate for GFLOP per Wh"
  ),
  "gpu_clock_reasons_or": "No usable GPU clock event reason telemetry",
  "gpu_thr_sw_power_cap_pct": "No usable GPU clock event reason telemetry",
  "gpu_thr_hw_slowdown_pct": "No usable GPU clock event reason telemetry",
  "gpu_thr_sw_thermal_pct": "No usable GPU clock event reason telemetry",
  "gpu_thr_hw_thermal_pct": "No usable GPU clock event reason telemetry",
  "gpu_thr_hw_power_brake_pct": "No usable GPU clock event reason telemetry",
  "gpu_pcie_replays": "No usable GPU PCIe replay counter telemetry",
  "cpu_flop_peak_pct": "No usable CPU FLOP rate for percent of peak",
  "gpu_mem_bw_peak_pct": (
    "No usable GPU memory bandwidth rate or GPU count for percent of peak"
  ),
}

NO_TIME_SERIES_MSG = "No time-series telemetry for this job"
NO_SIMPLE_SAMPLES_MSG = "No host_data samples for this metric in the job window"
NON_FINITE_RESULT_MSG = "non-finite result"
ALL_HOSTS_ZERO_MSG = "all hosts read zero"
NOT_MEASURED_BY_MONITOR_BUILD_MSG = (
  "Not measured by this monitor build "
  "(monitor 3.0 reports this counter as a constant 0)"
)
_DIRECT_PERF_GATED_EVENTS = {
  "avg_flops": arm_est_flops_event_names(),
  "avg_arm_int8_ops": arm_int8_ops_event_names(),
  "avg_arm_int16_ops": arm_int16_ops_event_names(),
}
# Device energy below which a FLOP per Wh ratio is not stored: a ratio
# over a near-zero denominator is noise, not efficiency.
MIN_ENERGY_WH_FOR_RATIO = 1.0
MODULE_POWER_NOT_SEPARABLE_MSG = "module power: CPU/GPU energy not separable"
ENERGY_BELOW_MIN_FOR_RATIO_MSG = (
  f"device energy below {MIN_ENERGY_WH_FOR_RATIO:g} Wh: no FLOP per Wh ratio"
)
NO_ROOFLINE_PEAK_MSG = "No host_roofline_peak telemetry for the peak"
_GPU_THROTTLE_FLAG_METRICS = {name: bit for bit, name in THROTTLE_SHARE_METRICS}
_POWER_EFFICIENCY_METRICS = (
  "cpu_gflop_per_wh",
  "gpu_gflop_per_wh",
  "node_gflop_per_wh",
  "gpu_clock_reasons_or",
  *_GPU_THROTTLE_FLAG_METRICS,
  "gpu_pcie_replays",
  "cpu_flop_peak_pct",
  "gpu_mem_bw_peak_pct",
)


class NoValue(enum.Enum):
  """
  Result a ``compute_metric`` returns in place of a number when the metric
  has no value for a known reason; ``_sanitize_metrics_compute_rows`` stores
  it as None with that reason.

  Examples:
    >>> NoValue.ALL_HOSTS_ZERO.value
    'all hosts read zero'
  """

  ALL_HOSTS_ZERO = ALL_HOSTS_ZERO_MSG
  NOT_MEASURED_BY_MONITOR_BUILD = NOT_MEASURED_BY_MONITOR_BUILD_MSG
  MODULE_POWER = MODULE_POWER_NOT_SEPARABLE_MSG
  ENERGY_BELOW_MIN = ENERGY_BELOW_MIN_FOR_RATIO_MSG
  NO_ROOFLINE_PEAK = NO_ROOFLINE_PEAK_MSG


METRIC_NOT_COMPUTED_YET = "Metric not computed"
INSUFFICIENT_DATA_FOR_METRICS_PROCESSING = (
  "Insufficient Data For Metrics Processing"
)
# Version of the metrics contract persisted as ``job_data.metrics_version``.
# Bump it whenever metric semantics change (catalog members, formulas,
# aggregation rules, units): every job whose stamp is older is recomputed by
# the update_metrics backfill lane, newest first, behind the fresh window.
# 2 (2026-11-01): jid_table large-job time thinning no longer runs when the
# window has <= n_buckets samples; its strided query timed out and fell back
# to a 3-point axis, so stored metrics / sample counts were wrong. The
# corrected sample count changes the plot fingerprint, so plots rebuild too.
# 3 (2026-11-01): long jobs thin to per-host time slots (every host keeps
# its own sample per slot) instead of one cross-host MAX(time) per bucket,
# which matched about one host per bucket.
# 4 (2026-11-02): on hosts a job holds alone (no job_affinity rows, no
# overlapping job_data), untagged host_data rows in the window count toward
# the job (horizon-idle-allocation-tagging: allocated-but-idle time after the
# job's steps ended on a node was dropped from every metric).
# 5 (2026-11-03): GPU affinity is scoped per host (a host with no
# job_affinity row keeps every GPU; shared GPU count sums each host's list),
# and the job schema includes every fetched type, not host_list[0]'s only
# (jid 79282: its one unmarked 4-GPU node showed no GPU metrics).
# 6 (2026-11-05): avg_cpuusage reads ncores/nhosts from job_data when the
# scheduler's jid-only ref lacks them (it was NULL on every scheduled job).
# 7 (2026-11-05): node power estimate reads the per-socket
# ``host_power_socket`` type (module sum if > 0, else socket sum + GPU;
# monitor round 2, D35). Rows with only the retired keys keep the old
# formula, so history values are unchanged; jobs ingested from a round-2
# monitor before this consumer had no CPU term and are recomputed.
# 8 (2026-11-13): CPU precision metrics are FP instruction rates (O10):
# new avg_fp64_instr / avg_fp32_instr / avg_fp16_instr (Ginstr/s) from Grace
# host_cpu_hw arm_fp_dp_spec / arm_fp_sp_spec / arm_fp_hp_spec (monitor 3.1),
# avg_arm_int8_ops / avg_arm_int16_ops units Gops -> Ginstr/s. A sampled 0 is
# stored as 0 with no no_data_reason (idle); only never-sampled keys keep
# NO_SIMPLE_SAMPLES_MSG (C4). avg_flops64b/32b stay for history but no
# longer feed the CPU Multiprecision Mix pie.
# 9 (2026-11-14): Grace PMU sharing (D6, monitor 3.1 Phase 1b): new avg_pmu_running_pct
# (100 x rate(pmu_running_time) / rate(pmu_enabled_time)) and
# avg_pmu_outside_pct (100 x (1 - running / pmu_solo_running_time), clamped
# 0-100) on host_cpu_hw. Jobs without the keys (monitor 3.1 and older) store
# NO_SIMPLE_SAMPLES_MSG for both.
# 10 (2026-11-16): monitor value sentinels. A metric without a value
# explains itself from the host_sentinel_summary runs ("<type>: <reason>
# (n/N hosts)") or, when the schema lacks the type, "collector not found";
# the codes are stored in metrics_data.no_data_codes for the Job Detail
# audience split. mem_hwm on host_mem_job falls back to the sampled mem_used
# maximum when mem_peak is absent or 0 (no memory.peak in the job cgroup).
# 11 (2026-11-17): a sentinel sample opens no per-sample aggregate group, so
# it no longer counts as a 0 in node power means and FSIO sums.
# 12 (2026-11-18): x86 direct-perf host_cpu_hw keys. avg_flops reads AMD
# fp_ops_retired (Zen3 / Zen4 / Zen5) and lane-weighted lowercase Intel
# FP_ARITH from host_cpu_hw; avg_fp64_instr / avg_fp32_instr (CPU pie) also
# take Zen5 FLOPs by precision (amd_fp_dp_ops, SP = total - DP) and Intel
# FP_ARITH instruction counts, avg_flops64b / avg_flops32b the matching
# FLOP rates. The PMU sharing metrics cover x86 rows. HBM CAS counts are
# HBM_CAS_BYTES each (was the DDR size), halving SPR Max HBM bandwidth.
# RAPL pkg_energy arcs (mJ/s of a running mJ total in every monitor era) are
# converted to watts with RAPL_MJ_RATE_TO_W instead of a raw MSR energy
# unit, which changes the node power estimate on x86 hosts.
# 13 (2026-11-18): AMD DF dram_chanN_bytes count 64-byte DRAM beats in every
# monitor era (AMD_DF_BYTES_PER_BEAT), so AMD avg_mbw, the roofline
# bandwidth points and the Summary amd_mbw series read 64x higher; the
# MBW_CHANNEL factor is unchanged.
# 14 (2026-11-18): avg_integer_active and avg_tensor_dmma_active from the
# nvidia_gpu integer_active / tensor_dmma_active pipe busy percents.
# 15 (2026-11-18): avg_compute_engine_util from the intel_gpu (PVC)
# compute_engine_util busy percent.
# 16 (2026-11-21): AMD DF rows are one chan<N> row per DRAM channel with
# dram_data_beats (Zen2 / Zen3) or dram_read_beats + dram_write_beats
# (Zen4 / Zen5); avg_mbw, the roofline bandwidth points and the Summary
# amd_mbw series sum them over every row (AMD_DF_BEAT_EVENTS), the old df
# row's dram_chanN_bytes still read. Milan DF bandwidth steps up about 2x at
# the monitor upgrade (channels 4-7 were never read); no backfill.
# 17 (2026-11-21): IB avg_packetsize / max_packetrate read the kernel sysfs
# host_ib port_xmit_packets / port_rcv_packets, falling back to the retired
# MAD port_xmit_pkts / port_rcv_pkts only on rows without them. Horizon values
# were built from PortCounters that fabric management resets (about 4x low).
# avg_packetsize also scales the raw port_*_data value from 4-byte words to
# bytes (_IB_DATA_BYTES_PER_WORD); IB packet sizes read 4x higher, and so does
# max_fabricbw on host_ib jobs that fall back from arc to value.
# 18 (2026-11-23): a persist deletes the job's row of a metric stored under
# another type, so each metric keeps one row; the failed-final fill skips
# metrics the job already has. Contract 17 left a NULL "imc"
# dram_bw_node_imbalance row beside the resolved family's value on every
# recomputed job; the recompute removes such rows. A node imbalance whose
# compared hosts all read 0 (no positive peak in any bin) is None with
# ALL_HOSTS_ZERO_MSG, not 0.0. The cluster arc grid behind the peak metrics
# averages a (host, device)'s several rates in one bin by their intervals,
# so a sub-second interval after a tick no longer counts like a full one
# (multi-host max_fabricbw read up to about 36x the IB line rate on hs04);
# only an extra sample (a short interval) merges, one host included, while a
# faster-cadence stretch keeps its readings; the per-host value-difference
# fallback peaks bin the same way.
# detail_gpu_count counts a host's util devices when its window holds no
# slow-tier gpu_count sample (e.g. a thinned large job), so
# detail_gpu_util_max no longer sums GPUs the count left out (hs04:
# 65,200 % out of 64,800). Every GPU reader (metrics pivot, gauge means,
# Summary sums, node power estimate) drops DCGM blanks and devices outside
# the per-host GPU affinity before a device mean or sum, so a blank no longer
# reaches avg_gpuutil / the GPU node imbalances and a co-tenant's GPU no
# longer counts for a shared job; avg_tensor_active and the other GPU percent
# gauges reject blanks. max_gpu_power is the peak of one GPU (the catalog
# definition), not the peak of a host's device mean. A legacy empty-dev GPU
# row beside per-device rows on one host no longer counts as another GPU.
# 19 (2026-12-05): x86 cpu_counter_mode. Intel host_cpu_hw fp_ops_retired
# feeds avg_flops, Summary cpu_flops (was amd_flops) and the Intel roofline;
# a DISABLED (-12) precision key makes avg_flops64b / avg_flops32b /
# avg_fp64_instr / avg_fp32_instr None with the researcher-visible "not
# collected" reason. Bumped with plot schema 29 and detail schema 19 so the
# backfill lane rebuilds jobs outside the fresh window.
# 20 (2026-12-07): cpu_counter_mode fit is named reduced (the DISABLED staff
# note says reduced) and Grace gets the mode too: a DISABLED (-12) Grace
# arm_fp_*_spec / arm_int*_ops key makes avg_fp*_instr / avg_arm_int*_ops
# None like the x86 precision keys. Sentinel PMU_CONTENDED (-13, catalog 3)
# is a transient gap: a partial-device -13 run never scales the other CPUs'
# sum (the sample and the one after it are gaps), and a shared-node run of
# another job's j:<jid> series no longer touches this job's samples. The
# Summary / roofline / Type Detail per-sample sums gap the same samples
# (plot schema 30, detail schema 20), flops_node_imbalance leaves them out
# of the host's series, and when -13 made avg_flops None its
# reason names host_cpu_hw and wins over the precision lanes' -12 reason.
# Same contract: host_opa metrics read the snake_case keys monitors emit
# since 2026-06-04 as well as the older CamelCase names (they were None on
# every newer Omni-Path job), and convert port_*_data 8-byte flits to MiB
# (OPA_DATA_BYTES_PER_COUNT) like host_ib instead of decimal MB. Same
# contract: host_cpu_hw arm_est_flops and
# arm_int8_ops / arm_int16_ops count only on hosts with direct-perf rows
# (pmu_enabled_time > 0); monitor 3.0 emits them as a never-measured constant
# 0, so avg_flops (Grace family), avg_arm_int*_ops, flops_node_imbalance and
# the Grace CPU roofline read no data there (NOT_MEASURED_BY_MONITOR_BUILD_MSG,
# researcher-visible) and a mixed 3.0 / 3.1 job averages its 3.1 hosts only;
# legacy cpu_counter_metrics rows are not gated. Same contract: power and
# efficiency metrics (power-usage-efficiency page): cpu_gflop_per_wh /
# gpu_gflop_per_wh (GF/Wh; avg_flops x the CPU-energy node-seconds, or the
# estimated gpu_flops_rate integral, over the CPU / GPU term energy of the
# node power estimate; None with MODULE_POWER_NOT_SEPARABLE_MSG on a job
# that read module power and ENERGY_BELOW_MIN_FOR_RATIO_MSG below
# MIN_ENERGY_WH_FOR_RATIO), node_gflop_per_wh (GF/Wh; avg_flops x the
# node-energy node-seconds plus the estimated GPU GFLOP, over the
# job_cpu_gpu_watt_hours energy of the whole node power estimate, module
# power included; same energy floor), gpu_clock_reasons_or (OR of the
# nvidia_gpu clocks_event_reasons samples without the GPU idle bit), five
# gpu_thr_*_pct (percent of GPU samples with a DCGM throttle flag),
# gpu_pcie_replays (gpu_pcie_replay_counter job total), cpu_flop_peak_pct
# (avg_flops, all precisions, over the node cpu_peak_fp64_flops_per_s) and
# gpu_mem_bw_peak_pct (per-GPU avg_gpu_mem_bw_gbps over the node
# gpu_peak_mem_bw_bytes_per_s per GPU; both None with NO_ROOFLINE_PEAK_MSG
# without host_roofline_peak). No existing metric changes.
METRICS_CONTRACT_VERSION = 20
# ``no_data_reason`` written for catalog rows a backfill job never produced
# after it exhausted the failure-memory backoff (daily step); the job is
# stamped with the current version so the sweep does not spin on it.
METRICS_FAILED_FINAL_REASON = "Metrics computation failed repeatedly"

# Persisted with ``compute_metrics`` (ORM GPU aggregates; same definition as job_detail).
_GPU_JOB_DETAIL_CATALOG = (
  ("detail_gpu_active", "gpu", "count"),
  ("detail_gpu_util_max", "gpu", "%"),
  ("detail_gpu_util_mean", "gpu", "%"),
  ("detail_gpu_count", "gpu", "count"),
)

NO_GPU_AGGREGATE_TELEMETRY = "No usable GPU aggregate telemetry for job detail"
_GPU_VALUE_REASON_TYPES = (
  *type_probe_names("nvidia_gpu"),
  *type_probe_names("amd_gpu"),
)
_NV_AMD_GPU_TYPES = ("nvidia_gpu", "amd_gpu")
_GPU_PERCENT_GAUGE_SOURCES: dict[str, tuple[str, tuple[str, ...]]] = {
  "avg_tensor_active": ("tensor_active", _NV_AMD_GPU_TYPES),
  "avg_tensor_imma_active": ("tensor_imma_active", _NV_AMD_GPU_TYPES),
  "avg_tensor_hmma_active": ("tensor_hmma_active", _NV_AMD_GPU_TYPES),
  "avg_tensor_dmma_active": (NVIDIA_GPU_TENSOR_DMMA_ACTIVE, _NV_AMD_GPU_TYPES),
  "avg_tensor_dfma_active": ("tensor_dfma_active", _NV_AMD_GPU_TYPES),
  "avg_fp16_active": ("fp16_active", _NV_AMD_GPU_TYPES),
  "avg_fp32_active": ("fp32_active", _NV_AMD_GPU_TYPES),
  "avg_fp64_active": ("fp64_active", _NV_AMD_GPU_TYPES),
  "avg_integer_active": (NVIDIA_GPU_INTEGER_ACTIVE, _NV_AMD_GPU_TYPES),
  "avg_compute_engine_util": (INTEL_GPU_COMPUTE_ENGINE_UTIL, ("intel_gpu",)),
}


def _metric_reason_fields(
  jt: Any,
  value: Any,
  types: Any,
  events: Any,
  legacy_reason: str,
  check_schema: bool,
) -> dict[str, Any]:
  """
  ``no_data_reason`` / ``no_data_codes`` of one metric row.

  A row without a value is explained by the schema-absence text or by its
  sentinel evidence: the job's ``host_sentinel_summary`` runs plus the hosts
  the fold excluded as static or found DISABLED (``jt.sentinel_sink``), else
  the coverage note of a fold under the floor; jobs without either keep
  ``legacy_reason`` and no codes. A valued row the sentinel rules touched
  carries the staff quality note and its codes; other valued rows carry
  neither (a DISABLED fold of a probe that did not win touches nothing).

  Args:
    jt (Any): ``ColumnarJobTable`` of the job.
    value (Any): Metric value, or None.
    types (Any): Probe-expanded type names (sequence of str); the first
      names the type in the reason.
    events (Any): Probe-expanded event names, or None / empty for every
      event of ``types``.
    legacy_reason (str): Generic reason without sentinel evidence.
    check_schema (bool): The metric reads only ``types``, so their absence
      from ``jt.schema`` means the collector is missing.

  Returns:
    dict[str, Any]: ``{"no_data_reason": str, "no_data_codes": dict | None}``.

  Examples:
    >>> from hpcperfstats.analysis.metrics.lib.columnar.job_table import (
    ...   ColumnarJobTable,
    ... )
    >>> from hpcperfstats.analysis.metrics.lib.columnar.jobframe import (
    ...   JobFrame,
    ... )
    >>> frame = JobFrame.from_records(
    ...   "1", [(1, "h", "host_cpu", "user", None, 1, 1.0, 1.0, None)]
    ... )
    >>> jt = ColumnarJobTable(
    ...   "1",
    ...   frame,
    ...   host_list=["h"],
    ...   acct_host_list=["h"],
    ...   schema=frame.schema(),
    ...   start_time=None,
    ...   end_time=None,
    ... )
    >>> _metric_reason_fields(jt, None, ["host_ib"], None, "x", True)[
    ...   "no_data_codes"
    ... ]
    {'codes': {}, 'schema_absent': True}
  """
  records = [q for q in jt.sentinel_sink if not q.clean]
  if value is not None:
    records = [q for q in records if not q.disabled]
    if not records:
      return {"no_data_reason": None, "no_data_codes": None}
    return {
      "no_data_reason": quality_note(records),
      "no_data_codes": quality_codes(records),
    }
  frame_histogram: dict[int, set[str]] = {}
  for q in records:
    host_codes = {**q.excluded, **dict.fromkeys(q.disabled, DISABLED_CODE)}
    for host, code in host_codes.items():
      frame_histogram.setdefault(code, set()).add(host)
  reason, codes = sentinel_no_data_reason(
    schema=getattr(jt, "schema", None),
    runs=jt.sentinel_runs(),
    types=list(types),
    events=events,
    n_hosts=len(jt.acct_host_list or jt.host_list),
    legacy_reason=legacy_reason,
    check_schema=check_schema,
    frame_histogram=frame_histogram,
  )
  if codes is None and records:
    reason = quality_note(records) or legacy_reason
    codes = quality_codes(records)
  return {"no_data_reason": reason, "no_data_codes": codes}


def _per_interval_rate(values: Any, t: Any) -> Any:
  """
  Compute diff(values) / diff(t) without divide-by-zero.

  Sample pairs with non-positive delta-t (duplicate timestamps) yield NaN so
  callers can use nan-aware reductions or substitute zeros for integration.

  Args:
    values (Any): Values passed to this helper.
    t (Any): T passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _per_interval_rate(None, None)  # doctest: +SKIP
  """
  dy = np.asarray(diff(values), dtype=np.float64)
  dt = np.asarray(diff(np.asarray(t, dtype=np.float64)), dtype=np.float64)
  out = np.full(dy.shape, np.nan, dtype=np.float64)
  np.divide(dy, dt, out=out, where=dt > 0)
  return out


# Reject counter-wrap poison (~2^63/dt or ~2^64/dt). Ceilings are far above any
# physical fabric/GPU-link rate but well below uint64-wrap /1e9 display poison.
_MAX_SANE_PACKETRATE = 1.0e10  # packets/s
_MAX_SANE_GPU_LINK_GBPS = 1.0e5  # GB/s

_HOST_IB_PACKET_EVENT_PAIRS = (
  ("port_xmit_packets", "port_rcv_packets"),
  ("port_xmit_pkts", "port_rcv_pkts"),
)
_IB_DATA_BYTES_PER_WORD = 4


def _host_ib_packet_indices(schema: Any) -> tuple[int, int] | None:
  """
  Column indices of the first host_ib packet counter pair ``schema`` carries.

  Args:
    schema (Any): host_ib ``_Schema``, or None when the job has no host_ib.

  Returns:
    tuple[int, int] | None: ``(xmit, rcv)`` indices from
    ``_HOST_IB_PACKET_EVENT_PAIRS`` (sysfs before MAD), or None when neither
    pair is complete.

  Examples:
    >>> _host_ib_packet_indices(_Schema(["port_xmit_pkts", "port_rcv_pkts"]))
    (0, 1)
    >>> _host_ib_packet_indices(None) is None
    True
  """
  for pair in _HOST_IB_PACKET_EVENT_PAIRS:
    if _schema_has_events(schema, *pair):
      return schema[pair[0]].index, schema[pair[1]].index
  return None


def _sane_peak_from_rates(
  rates: Any,
  *,
  divisor: float = 1.0,
  max_sane: Any | None = None,
) -> Any:
  """
  Return max positive finite rate after optional physical ceiling, else None.

  Args:
    rates (Any): Rates passed to this helper.
    divisor (float): Floating-point value for divisor.
    max_sane (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _sane_peak_from_rates(None, 0, None)  # doctest: +SKIP
  """
  fin = np.asarray(rates, dtype=np.float64)
  fin = fin[np.isfinite(fin)]
  if fin.size == 0:
    return None
  div = float(divisor) if divisor else 1.0
  scaled = fin / div
  positive = scaled[scaled > 0]
  if positive.size == 0:
    return None
  if max_sane is not None:
    positive = positive[positive <= float(max_sane)]
    if positive.size == 0:
      return None
  return float(positive.max())


_US_PER_S = 1_000_000
# Below this mean resultant length the sample phases are spread over the
# period and their circular mean says nothing; the bin phase is then 0.
_BIN_PHASE_MIN_RESULTANT = 0.5
# On the peak path an interval shorter than this fraction of the bin period
# is an extra sample and merges into its host's preceding sample; a longer
# one keeps its own bin. Golden corpus: extra samples sit at most 0.19
# periods after the previous sample, cadence changes at 0.45 or more, and 2
# of about 35000 intervals fall between 0.2 and 0.3.
_SHORT_INTERVAL_FRACTION = 0.25


class _BinGrid(NamedTuple):
  """
  Common time bins of one job and type, for comparing hosts that sample at
  different offsets.

  Attributes:
    period_us: Bin width (median of every host's own sample intervals).
    phase_us: Circular mean of the samples' ``t mod period`` (0 when the
      phases are spread out); samples sit at bin centres.
    raw_bins: Sorted distinct raw bin numbers that hold a sample (compacted
      bin ``k`` is ``raw_bins[k]``).
  """

  period_us: int
  phase_us: int
  raw_bins: np.ndarray

  def bin_of(self, t_us: np.ndarray) -> np.ndarray:
    """
    Compacted bin of each sample time (a time on an edge takes the later
    bin).

    Args:
      t_us (np.ndarray): int64 epoch-us sample times of the grid's samples.

    Returns:
      np.ndarray: int64 bin ids in ``[0, raw_bins.size)``.

    Examples:
      >>> g = _bin_grid([np.array([0, 60_000_000]), np.array([1_000_000])])
      >>> g.bin_of(np.array([0, 1_000_000, 60_000_000])).tolist()
      [0, 0, 1]
    """
    return np.searchsorted(self.raw_bins, self._raw(t_us)).astype(np.int64)

  def peak_bins(
    self, t_us: np.ndarray, offsets: np.ndarray
  ) -> tuple[np.ndarray, int]:
    """
    Bins of the peak path (cluster grids and per-host fallback peaks).

    A sample less than ``_SHORT_INTERVAL_FRACTION`` periods after its
    host's previous sample is an extra sample and takes the bin of the
    host's preceding sample with a longer interval (its anchor; a host's
    first sample is one). Each anchor takes its :meth:`bin_of` bin; a
    host's second or later anchor in one grid bin (a stretch sampled faster
    than the period) gets a bin of its own, shared with the other hosts'
    anchors of the same rank there. With one anchor per host and grid bin
    these are the :meth:`bin_of` bins.

    Args:
      t_us (np.ndarray): int64 epoch-us times, each host's distinct times
        ascending, hosts concatenated.
      offsets (np.ndarray): int64 host boundaries in ``t_us``
        (``n_hosts + 1``, every host non-empty).

    Returns:
      tuple[np.ndarray, int]: int64 bin of each sample (ascending in time
      within a host) and the bin count.

    Examples:
      >>> t = np.array([0, 60, 61, 120, 180, 210, 240, 300])
      >>> g = _bin_grid([t])
      >>> g.bin_of(t).tolist()
      [0, 1, 1, 2, 3, 4, 4, 5]
      >>> b, n = g.peak_bins(t, np.array([0, 8]))
      >>> b.tolist(), n
      ([0, 1, 1, 2, 3, 4, 5, 6], 7)
    """
    idx = np.arange(t_us.size)
    step = np.diff(t_us, prepend=t_us[:1])
    is_anchor = step >= _SHORT_INTERVAL_FRACTION * self.period_us
    is_anchor[offsets[:-1]] = True
    a = np.flatnonzero(is_anchor)
    grid_bin = self.bin_of(t_us[a])
    host = np.searchsorted(offsets, a, side="right") - 1
    host_bin = host * self.raw_bins.size + grid_bin
    pos = np.arange(a.size)
    new_run = np.r_[True, host_bin[1:] != host_bin[:-1]]
    rank = pos - np.maximum.accumulate(np.where(new_run, pos, 0))
    keys, sub = np.unique(
      grid_bin * (int(rank.max()) + 1) + rank, return_inverse=True
    )
    bins = np.empty(t_us.size, dtype=np.int64)
    bins[a] = sub
    return bins[np.maximum.accumulate(np.where(is_anchor, idx, 0))], keys.size

  def _raw(self, t_us: np.ndarray) -> np.ndarray:
    """
    Raw bin number ``floor((t - phase + period / 2) / period)``.

    Args:
      t_us (np.ndarray): int64 epoch-us times.

    Returns:
      np.ndarray: int64 raw bin numbers.

    Examples:
      >>> _BinGrid(60, 0, np.array([0]))._raw(np.array([29, 30])).tolist()
      [0, 1]
    """
    return np.floor_divide(
      np.asarray(t_us, dtype=np.int64) - self.phase_us + self.period_us // 2,
      self.period_us,
    )


def _bin_grid(times_by_host: Sequence[np.ndarray]) -> _BinGrid | None:
  """
  Bin grid of one job and type from every host's own sample times.

  The period is the median of the intervals between each host's distinct
  samples. The phase is the circular mean of ``t mod period``, so phases
  that straddle the period edge (59.9 s and 0.1 s) average to the edge, not
  to its opposite; when the mean resultant length is below
  ``_BIN_PHASE_MIN_RESULTANT`` the phases are spread over the period and
  the phase is 0. Samples sit at bin centres, so hosts that sample in the
  same second at different sub-second offsets share bins. Bins are
  compacted to the ones a sample falls in, so a stray far sample adds one
  bin, never a long run of empty ones.

  Args:
    times_by_host (Sequence[np.ndarray]): int64 epoch-us sample times per
      host (duplicates allowed).

  Returns:
    _BinGrid | None: The grid, or None when no host has two distinct
    samples (no period).

  Examples:
    >>> g = _bin_grid([np.array([0, 60, 120]), np.array([2, 62, 122])])
    >>> g.period_us, g.phase_us, g.raw_bins.tolist()
    (60, 1, [0, 1, 2])
    >>> _bin_grid([np.array([5]), np.array([9])]) is None
    True
  """
  uniq = [np.unique(np.asarray(t, dtype=np.int64)) for t in times_by_host]
  gaps = np.concatenate([np.diff(t) for t in uniq] or [np.empty(0, np.int64)])
  if gaps.size == 0:
    return None
  period = max(1, round(float(np.median(gaps))))
  all_t = np.concatenate(uniq)
  angle = (2 * np.pi / period) * np.mod(all_t, period).astype(np.float64)
  c, s = float(np.mean(np.cos(angle))), float(np.mean(np.sin(angle)))
  phase = (
    round(period / (2 * np.pi) * math.atan2(s, c))
    if math.hypot(c, s) >= _BIN_PHASE_MIN_RESULTANT
    else 0
  )
  grid = _BinGrid(period, phase, np.empty(0, dtype=np.int64))
  return grid._replace(raw_bins=np.unique(grid._raw(all_t)))


def _bin_ratio(
  bins: np.ndarray, num: np.ndarray, den: np.ndarray, n_bins: int
) -> np.ndarray:
  """
  Per-bin ``sum(num) / sum(den)`` over the entries with a finite ``num``.

  With ``num`` a rate times its interval (or a counter delta) and ``den``
  the interval, several intervals in one bin give their time-weighted mean
  rate, so a sub-second interval counts by its length. A bin with one
  entry gives ``num / den`` of that entry exactly.

  Args:
    bins (np.ndarray): int64 bin id in ``[0, n_bins)`` of each entry.
    num (np.ndarray): float64 numerators (NaN entries are skipped).
    den (np.ndarray): float64 positive weights, same shape.
    n_bins (int): Bin count.

  Returns:
    np.ndarray: float64 ``(n_bins,)`` ratios, NaN where a bin has no entry.

  Examples:
    >>> _bin_ratio(
    ...   np.array([0, 0, 2]),
    ...   np.array([60.0, 1.0, np.nan]),
    ...   np.array([60.0, 0.1, 1.0]),
    ...   3,
    ... ).round(4).tolist()
    [1.015, nan, nan]
  """
  fin = np.isfinite(num)
  s_num = np.bincount(bins[fin], weights=num[fin], minlength=n_bins)
  s_den = np.bincount(bins[fin], weights=den[fin], minlength=n_bins)
  out = np.full(n_bins, np.nan)
  np.divide(s_num, s_den, out=out, where=s_den > 0)
  return out


def _binned_imbalance_percent(
  sample_times: Sequence[np.ndarray],
  value_times: Sequence[np.ndarray],
  values: Sequence[np.ndarray],
  weights: Sequence[np.ndarray],
) -> float | NoValue | None:
  """
  Relative node imbalance (%) of per-host values compared per time bin.

  One host is compared with itself on its own samples (no binning), so the
  result is 0.0 there. Several hosts share :func:`_bin_grid` over their
  sample times; each value goes to the bin of its ``value_times`` entry,
  and a host's values in one bin are averaged with ``weights``. Per bin the
  peak is the max over the hosts present (and 0); per host the mean of
  ``(peak - v) / peak`` over its bins with a positive peak; the result is
  100 x the largest host mean (a host without such bins counts 0). With no
  positive peak in any bin every compared host read 0 and there is no
  ratio: ``NoValue.ALL_HOSTS_ZERO`` (one host included); with no finite
  value at all, None.

  Args:
    sample_times (Sequence[np.ndarray]): Each host's int64 us sample times
      (defines the grid).
    value_times (Sequence[np.ndarray]): Per host, the us time whose bin each
      value goes to.
    values (Sequence[np.ndarray]): Per host values (NaN skipped).
    weights (Sequence[np.ndarray]): Per host positive weights of the values
      in a bin's mean.

  Returns:
    float | NoValue | None: Imbalance percent; ``NoValue.ALL_HOSTS_ZERO``
    when every finite value is 0; None without hosts or finite values or,
    with several hosts, when no host has two distinct samples.

  Examples:
    >>> t = [np.array([0, 60]), np.array([1, 61])]
    >>> v = [np.array([4.0, 4.0]), np.array([2.0, 4.0])]
    >>> w = [np.ones(2), np.ones(2)]
    >>> _binned_imbalance_percent(t, t, v, w)
    25.0
    >>> _binned_imbalance_percent(t, t, [np.zeros(2)] * 2, w)
    <NoValue.ALL_HOSTS_ZERO: 'all hosts read zero'>
  """
  if not values:
    return None
  if len(values) == 1:
    bins = [np.arange(values[0].size)]
    n_bins = values[0].size
  else:
    grid = _bin_grid(sample_times)
    if grid is None:
      return None
    bins = [grid.bin_of(t) for t in value_times]
    n_bins = grid.raw_bins.size
  means = np.array(
    [
      _bin_ratio(b, np.where(np.isfinite(v), v, np.nan) * w, w, n_bins)
      for b, v, w in zip(bins, values, weights, strict=True)
    ]
  )
  peak = np.fmax(np.fmax.reduce(means, axis=0), 0.0)
  if not (peak > 0).any():
    return None if np.isnan(means).all() else NoValue.ALL_HOSTS_ZERO
  worst = 0.0
  for row in means:
    valid = np.isfinite(row) & (peak > 0)
    if valid.any():
      worst = max(worst, float(mean((peak[valid] - row[valid]) / peak[valid])))
  return 100 * worst


class _ClusterGrids(NamedTuple):
  """
  Cross-host means of one type per time bin (the cluster series).

  Attributes:
    t_s: Floored-second time of each bin's earliest sample.
    value: ``(n_bins, n_events)`` mean ``value`` over every
      ``(host, device)`` row in the bin.
    arc: ``(n_bins, n_events)`` mean ingest ``arc`` likewise.
    same_hosts: ``(n_bins - 1,)`` True where bins ``k`` and ``k + 1`` hold
      the same hosts, so a difference of their value means never mixes
      counters of different hosts.
  """

  t_s: np.ndarray
  value: np.ndarray
  arc: np.ndarray
  same_hosts: np.ndarray


def _cluster_grids(u: Any, typename: Any) -> _ClusterGrids | None:
  """
  Cluster grids of ``typename`` binned from the job's ragged pivot.

  The name resolves like ``get_type`` (``"lnet"`` reads ``host_lnet``).
  Every host of the type, one host included, is binned by
  :meth:`_BinGrid.peak_bins` on one :func:`_bin_grid`, so an extra sample
  a fraction of a period after a tick joins that tick's bin while a
  stretch sampled faster than the period keeps a bin per sample. On hosts
  that sample on the same ticks, one sample per tick, the bins are the
  ticks and the grids equal the old union-axis cluster grids, or for one
  host its per-sample grids.

  Args:
    u (Any): ``utils`` over a columnar metrics view (``u.job.pivots``).
    typename (Any): Type name or alias.

  Returns:
    _ClusterGrids | None: Grids, or None without pivots, without rows of
    the type, or when no host has two distinct samples.

  Examples:
    >>> _cluster_grids(None, "host_ib") is None
    True
  """
  pivots = getattr(getattr(u, "job", None), "pivots", None)
  typ = None if pivots is None else u.resolve_type(typename)
  hit = None if typ is None else pivots.get(typ)
  if hit is None:
    return None
  piv = hit[0]
  off, t_us = piv["host_offsets"], piv["times_us"]
  n_h = off.size - 1
  grid = _bin_grid([t_us[a:b] for a, b in itertools.pairwise(off)])
  if grid is None:
    return None
  bins, n_bins = grid.peak_bins(t_us, off)
  value, arc = pivots.binned(typ, bins, n_bins)
  first = np.full(n_bins, np.iinfo(np.int64).max)
  np.minimum.at(first, bins, t_us)
  # The sorted (bin, host) pairs list each bin's hosts in ascending order:
  # neighbouring bins hold the same hosts when their counts match and every
  # host equals the one ``count`` positions later (an exact set check).
  pair = np.unique(bins * n_h + np.repeat(np.arange(n_h), np.diff(off)))
  pbin, phost = pair // n_h, pair % n_h
  count = np.bincount(pbin, minlength=n_bins)
  same = count[:-1] == count[1:]
  i = np.flatnonzero(pbin < n_bins - 1)
  i = i[same[pbin[i]]]
  same[pbin[i[phost[i] != phost[i + count[pbin[i]]]]]] = False
  return _ClusterGrids(
    np.floor_divide(first, _US_PER_S).astype(np.float64), value, arc, same
  )


def _peak_interval_rate_from_cluster_mean(
  u: Any,
  typename: Any,
  column_indices: Any,
  divisor: Any,
  max_sane: Any | None = None,
  value_scale: float = 1.0,
) -> Any:
  """
  Peak rate from cluster means: prefer ``arc``, else dy/dt on ``value``.

  Reads :func:`_cluster_grids`. ``max_sane`` is in the same units as the
  returned peak (after ``divisor``). The ``value`` fallback differences
  only neighbouring bins that hold the same hosts (NaN otherwise), so it is
  never a difference of counters from different hosts. Returns None when
  only wrap-class poison remains.

  Args:
    u (Any): ``utils`` over the job's metrics view.
    typename (Any): Type name or alias (resolved like ``get_type``).
    column_indices (Any): Event columns summed (sequence of int).
    divisor (Any): Unit divisor applied to the summed rate.
    max_sane (Any | None): Physical ceiling after ``divisor``, or None.
    value_scale (float): Factor applied to the ``value`` fallback only, for
      counters whose raw ``value`` unit differs from ``arc`` (host_ib
      ``port_*_data`` words, ``_IB_DATA_BYTES_PER_WORD``).

  Returns:
    Any: float peak or None.

  Examples:
    >>> _peak_interval_rate_from_cluster_mean(None, "host_ib", [0], 1.0)
  """
  grids = _cluster_grids(u, typename)
  if grids is None or any(
    j < 0 or j >= grids.value.shape[1] for j in column_indices
  ):
    return None
  arc = np.zeros(grids.arc.shape[0], dtype=np.float64)
  value = np.zeros(grids.value.shape[0], dtype=np.float64)
  for j in column_indices:
    arc = arc + grids.arc[:, j]
    value = value + grids.value[:, j]
  arc_peak = _sane_peak_from_rates(arc, divisor=divisor, max_sane=max_sane)
  if arc_peak is not None:
    return arc_peak
  ratio = _per_interval_rate(value * value_scale, grids.t_s)
  ratio[~grids.same_hosts] = np.nan
  return _sane_peak_from_rates(ratio, divisor=divisor, max_sane=max_sane)


def _max_host_rate(
  stats: Any,
  column_indices: Sequence[int],
  *,
  divisor: float = 1.0,
  max_sane: float | None = None,
) -> float | None:
  """
  Largest positive per-interval rate of summed counter columns over hosts.

  Each host's rate is ``diff(sum of columns) / diff(t_s)`` on that host's
  own sample times (the per-host fallback of the peak metrics when the
  cluster grids give no peak), binned like the cluster grids: the host's
  own :meth:`_BinGrid.peak_bins`, each interval in the bin of its end
  sample, and several intervals in one bin as their summed delta over
  their summed seconds (:func:`_bin_ratio`), so a short extra sample's
  interval cannot be a peak on its own.

  Args:
    stats (Any): ``{host: HostSeries}`` from ``get_type``.
    column_indices (Sequence[int]): Event columns summed.
    divisor (float): Unit divisor applied to each rate.
    max_sane (float | None): Per-host ceiling after ``divisor``
      (``_sane_peak_from_rates``); None keeps every positive rate.

  Returns:
    float | None: Peak rate (counter units per second / ``divisor``), or
    None when no host has a positive finite rate.

  Examples:
    >>> from hpcperfstats.analysis.metrics.lib.columnar.kernels import (
    ...   HostSeries,
    ... )
    >>> v = np.array([[0.0, 0.0], [10.0, 20.0]])
    >>> s = HostSeries(np.array([0.0, 10.0]), np.array([0, 10]), v, v)
    >>> _max_host_rate({"h": s}, [0, 1])
    3.0
  """
  peaks = []
  for series in stats.values():
    grid = _bin_grid([series.t_us])
    if grid is None:
      continue
    total = np.zeros(series.shape[0], dtype=np.float64)
    for j in column_indices:
      total = total + series[:, j]
    bins, n_bins = grid.peak_bins(series.t_us, np.array([0, total.size]))
    dt = np.diff(series.t_s)
    rate = _bin_ratio(
      bins[1:], np.where(dt > 0, np.diff(total), np.nan), dt, n_bins
    )
    peak = _sane_peak_from_rates(rate, divisor=divisor, max_sane=max_sane)
    if peak is not None:
      peaks.append(peak)
  return max(peaks, default=None)


def _endpoint_deltas(
  series: Any, column_indices: Sequence[int]
) -> tuple[np.ndarray, float]:
  """
  Last minus first sample of each column over one host's common window.

  Counter totals over a job read the host's endpoints. The window runs from
  the first to the last sample at which every column that has a finite
  sample is finite, so every column and the span cover the same interval:
  a NaN first or last cell of one column must not put a ratio's numerator
  and denominator (or a byte delta and its span) over different windows.

  Args:
    series (Any): One host's ``(n_times, n_events)`` grid (``HostSeries``
      or ndarray).
    column_indices (Sequence[int]): Columns to difference.

  Returns:
    tuple[np.ndarray, float]: float64 delta per column (NaN for a column
    with no finite sample; all NaN without a common finite sample) and the
    window span in seconds (NaN without a common sample or ``t_s``).

  Examples:
    >>> g = np.array([[np.nan, 1.0], [2.0, 3.0], [5.0, 4.0], [6.0, np.nan]])
    >>> _endpoint_deltas(g, [0, 1])[0].tolist()
    [3.0, 1.0]
  """
  v = np.asarray(series[:, list(column_indices)], dtype=np.float64)
  fin = np.isfinite(v)
  present = fin.any(axis=0)
  common = np.flatnonzero(fin[:, present].all(axis=1) & present.any())
  if common.size == 0:
    return np.full(v.shape[1], np.nan), math.nan
  first, last = int(common[0]), int(common[-1])
  t = getattr(series, "t_s", None)
  span = math.nan if t is None else float(t[last] - t[first])
  return np.where(present, v[last] - v[first], np.nan), span


# PMC FP event -> FLOP lanes per instruction (1 = scalar), double and single.
_VECTOR_WIDTHS_64B = {
  "SSE_D_ALL": 1,
  "SIMD_D_256": 2,
  "FP_ARITH_INST_RETIRED_SCALAR_DOUBLE": 1,
  "FP_ARITH_INST_RETIRED_128B_PACKED_DOUBLE": 2,
  "FP_ARITH_INST_RETIRED_256B_PACKED_DOUBLE": 4,
  "FP_ARITH_INST_RETIRED_512B_PACKED_DOUBLE": 8,
  "SSE_DOUBLE_SCALAR": 1,
  "SSE_DOUBLE_PACKED": 2,
  "SIMD_DOUBLE_256": 4,
}
_VECTOR_WIDTHS_32B = {
  "FP_ARITH_INST_RETIRED_SCALAR_SINGLE": 1,
  "FP_ARITH_INST_RETIRED_128B_PACKED_SINGLE": 4,
  "FP_ARITH_INST_RETIRED_256B_PACKED_SINGLE": 8,
  "FP_ARITH_INST_RETIRED_512B_PACKED_SINGLE": 16,
}


def _host_vector_flops(
  stats: Any, schema: Any, widths: Mapping[str, int]
) -> tuple[float, float, float]:
  """
  One host's vector FLOPs, scalar FLOPs and FP instructions over the job.

  Each event of ``widths`` the schema carries contributes its endpoint
  delta (:func:`_endpoint_deltas`; events without a finite sample are
  skipped) times its lanes, to the vector total when it has more than one
  lane, else to the scalar total.

  Args:
    stats (Any): One host's series of the PMC type.
    schema (Any): ``_Schema`` of the PMC type.
    widths (Mapping[str, int]): Event -> lanes per instruction.

  Returns:
    tuple[float, float, float]: ``(vector FLOPs, scalar FLOPs,
    instructions)``.

  Examples:
    >>> g = np.array([[0.0, 0.0], [10.0, 5.0]])
    >>> _host_vector_flops(g, _Schema(["A", "B"]), {"A": 1, "B": 4})
    (20.0, 10.0, 15.0)
  """
  events = [e for e in schema if e in widths]
  deltas, _span = _endpoint_deltas(stats, [schema[e].index for e in events])
  vector = scalar = instr = 0.0
  for e, d in zip(events, deltas.tolist(), strict=True):
    if not math.isfinite(d):
      continue
    instr += d
    if widths[e] > 1:
      vector += d * widths[e]
    else:
      scalar += d * widths[e]
  return vector, scalar, instr


class _EventIndex:
  """
  Holds the integer index of an event in a schema. Used by _Schema.__getitem__.

  Attributes:
    index: Attribute.
  """

  def __init__(self, index: int) -> None:
    """
    Store the integer index for an event.

    Args:
      index (int): Integer value for index.

    Returns:
      None

    Examples:
      >>> _EventIndex(0)  # doctest: +SKIP
    """
    self.index = index


class _Schema:
  """
  Schema for a type: list of event names and a name->index mapping.

  Attributes:
    _index: Attribute.
    events: Attribute.
  """

  def __init__(self, events: Any) -> None:
    """
    Build event list and name->index mapping from event names.

    Args:
      events (Any): Events passed to this helper.

    Returns:
      None

    Examples:
      >>> _Schema(None)  # doctest: +SKIP
    """
    # Normalise event names to strings so that schema construction is robust
    # when upstream code passes non-string labels (e.g. pandas.Timestamp).
    self.events = [str(e) for e in events]
    self._index = {name: idx for idx, name in enumerate(self.events)}

  def __getitem__(self, name: Any) -> Any:
    """
    Return _EventIndex for the given event name.

    Args:
      name (Any): Name passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> __getitem__(None)  # doctest: +SKIP
    """
    return _EventIndex(self._index[name])

  def __contains__(self, name: Any) -> Any:
    """
    Membership check for event columns (partial schemas must not KeyError.

      complex metrics).

    Args:
      name (Any): Name passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> __contains__(None)  # doctest: +SKIP
    """
    return str(name) in self._index

  def __iter__(self) -> Any:
    """
    Iterate event names (required: without this, ``for x in schema`` uses.

      integer indices and breaks __getitem__).

    Returns:
      Any: Open return polymorphism from ``__iter__``: concrete type depends
      on inputs and branch (mapping, scalar, handle, or ``None``-like empty).

    Examples:
      >>> __iter__()  # doctest: +SKIP
    """
    return iter(self.events)


def _metric_type_events_feasible(schema: Any, typ: Any, events: Any) -> Any:
  """
  Return False when ``jt.schema`` is known and no requested event exists for.

    typ.

  Same contract as ``columnar.summary_series.feasible``: empty/unknown
  schema allows ORM; populated schema skips impossible type/event probes so
  cascading ``job_arc`` helpers do not burn the database statement budget on
  empty ``host_data`` scans.

  Args:
    schema (Any): Schema passed to this helper.
    typ (Any): Typ passed to this helper.
    events (Any): Events passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _metric_type_events_feasible(None, None, None)  # doctest: +SKIP
  """
  if not isinstance(schema, dict) or not schema:
    return True
  if not events:
    return any(t in schema for t in type_probe_names(typ))
  probed_events = set(events_probe_names(list(events), typ=typ))
  for t in type_probe_names(typ):
    if t not in schema:
      continue
    present = schema[t]
    if probed_events.intersection(present):
      return True
  return False


def _schema_has_events(schema: Any, *event_names: Any) -> Any:
  """
  True when ``schema`` defines every listed event (handles incomplete.

    ``mem``/fabric/net rows).

  Args:
    schema (Any): Schema passed to this helper.
    *event_names (Any): Extra positional values for ``event_names``; element
    types match the helper's documented protocol.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _schema_has_events(None)  # doctest: +SKIP
  """
  if schema is None:
    return False
  return all(name in schema for name in event_names)


def _schema_has_events_for_type(
  schema: Any,
  typ: Any,
  *event_names: Any,
) -> Any:
  """
  True when each event resolves via type-scoped dual-read into ``schema``.

  Args:
    schema (Any): Schema passed to this helper.
    typ (Any): Typ passed to this helper.
    *event_names (Any): Extra positional values for ``event_names``; element
    types match the helper's documented protocol.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _schema_has_events_for_type(None, None)  # doctest: +SKIP
  """
  if schema is None:
    return False
  for name in event_names:
    if not any(p in schema for p in event_probe_names_for_type(typ, name)):
      return False
  return True


def _schema_event_index(schema: Any, typ: Any, event_name: Any) -> Any:
  """
  Column index for ``event_name`` under ``typ``, preferring canonical probe.

    order.

  Args:
    schema (Any): Schema passed to this helper.
    typ (Any): Typ passed to this helper.
    event_name (Any): Event name passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Raises:
    KeyError: Raised when ``_schema_event_index`` hits a ``KeyError`` failure
    path.

  Examples:
    >>> _schema_event_index(None, None, None)  # doctest: +SKIP
  """
  for probe in event_probe_names_for_type(typ, event_name):
    if probe in schema:
      return schema[probe].index
  raise KeyError(event_name)


class _Host:
  """
  Minimal host container with a stats dict (typename -> dev -> array).

  Attributes:
    stats: Attribute.
  """

  def __init__(self) -> None:
    """
    Initialize empty stats dict.

    Returns:
      None

    Examples:
      >>> _Host()  # doctest: +SKIP
    """
    self.stats = {}


def _in_window_telemetry_bounds_for_job(job: Any) -> Any:
  """
  Return ``(telemetry_first_time, telemetry_last_time)`` for accounting hosts.

  Args:
    job (Any): Job record (Django ``job_data`` or job-like mapping).

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _in_window_telemetry_bounds_for_job(None)  # doctest: +SKIP
  """
  start_time = getattr(job, "start_time", None)
  end_time = getattr(job, "end_time", None)
  host_list = getattr(job, "host_list", None)
  if start_time is None or end_time is None or host_list is None:
    row = (
      job_data.objects.filter(jid=_metrics_jid_value(job))
      .values("start_time", "end_time", "host_list")
      .first()
    )
    if not row:
      return None, None
    start_time = row.get("start_time")
    end_time = row.get("end_time")
    host_list = row.get("host_list")
  suffix = "." + cfg.get_host_name_ext()
  hosts = []
  for host in host_list or []:
    h = str(host or "").strip()
    if not h:
      continue
    hosts.append(h if "." in h else (h + suffix))
  if not hosts or start_time is None or end_time is None:
    return None, None
  tkw = {"time__gte": start_time, "time__lte": end_time}
  slice_s = int(cfg.get_metrics_plot_aggregate_time_slice_s())
  overall_mn = None
  overall_mx = None

  def run(hosts_list: Any, tf_cur: Any) -> Any:
    """
    Min/Max telemetry time for one hostxtime chunk.

    Args:
      hosts_list (Any): Hostnames for this attempt.
      tf_cur (Any): Time filter dict.

    Returns:
      Any: Aggregate dict with ``mn`` / ``mx``.

    Examples:
      >>> True
      True
    """
    return host_data.objects.filter(
      host__in=hosts_list,
      **(tf_cur or {}),
    ).aggregate(mn=Min("time"), mx=Max("time"))

  def merge(left: Any, right: Any) -> Any:
    """
    Merge two Min/Max aggregate dicts.

    Args:
      left (Any): Left aggregate.
      right (Any): Right aggregate.

    Returns:
      Any: Combined ``mn`` / ``mx`` dict.

    Examples:
      >>> True
      True
    """
    left = left or {}
    right = right or {}
    mn_vals = [v for v in (left.get("mn"), right.get("mn")) if v is not None]
    mx_vals = [v for v in (left.get("mx"), right.get("mx")) if v is not None]
    return {
      "mn": min(mn_vals) if mn_vals else None,
      "mx": max(mx_vals) if mx_vals else None,
    }

  for host_chunk, tf in jid_table._iter_host_time_query_chunks(
    hosts,
    tkw,
    batch_size=METRICS_HOST_QUERY_BATCH,
    slice_s=slice_s,
  ):
    part = jid_table._run_with_host_time_timeout_retry(
      host_chunk,
      tf,
      run,
      merge,
      empty={"mn": None, "mx": None},
    )
    folded = merge({"mn": overall_mn, "mx": overall_mx}, part)
    overall_mn = folded.get("mn")
    overall_mx = folded.get("mx")
  return overall_mn, overall_mx


@contextlib.contextmanager
def _pg_session_statement_timeout_for_metrics_worker() -> Iterator[Any]:
  """
  Apply ``metrics_worker_statement_timeout_ms`` for thread compute, then restore.

  Restore is best-effort and swallows connection errors. The statement timeout
  bounds database work; the parent drain stall clock bounds batch progress.

  Yields:
    Iterator[Any]: Open return polymorphism from
    ``_pg_session_statement_timeout_for_metrics_worker``: concrete type
    depends on inputs and branch (mapping, scalar, handle, or ``None``-like
    empty).

  Examples:
    >>> _pg_session_statement_timeout_for_metrics_worker()  # doctest: +SKIP
  """
  try:
    conn = connections["default"]
  except Exception:
    yield
    return
  if getattr(conn, "vendor", None) != "postgresql":
    yield
    return
  timeout_ms = int(cfg.get_metrics_worker_statement_timeout_ms())
  restore_ms = cfg.get_db_statement_timeout_ms()
  with conn.cursor() as cursor:
    if timeout_ms <= 0:
      cursor.execute("SET statement_timeout = 0")
    else:
      cursor.execute("SET statement_timeout = %s", [timeout_ms])
  try:
    yield
  finally:
    try:
      with conn.cursor() as cursor:
        if restore_ms > 0:
          cursor.execute("SET statement_timeout = %s", [restore_ms])
        else:
          cursor.execute("SET statement_timeout = 0")
    except OperationalError, DatabaseError:
      pass


def _unwrap(args: Any) -> Any:
  """
  Compute one job in a titled worker thread for ``Metrics.run``.

  Args:
    args (Any): Args passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Raises:
    Exception: Raised when ``_unwrap`` hits a ``Exception`` failure path.

  Examples:
    >>> _unwrap(None)  # doctest: +SKIP
  """
  metrics_obj, job = args

  # Lost DB connections in worker threads can manifest as "lost
  # synchronization with server" DatabaseErrors. Retry once with a clean
  # thread-local connection; on repeated failure, skip this job.
  try:

    def _compute() -> Any:
      """
      Internal helper to compute.

      Returns:
        Any: Value produced by this call (type depends on inputs).

      Examples:
        >>> _compute()  # doctest: +SKIP
      """
      with (
        _pg_session_statement_timeout_for_metrics_worker(),
        phase_profile.phase("metrics_compute"),
        consumed_series.consumer_stage("metrics"),
      ):
        return metrics_obj.compute_metrics(job)

    compute_started_at = django_timezone.now()
    payload = run_with_db_retry(_compute, attempts=2)
    if not isinstance(payload, dict):
      payload = {}
    return {
      "jid": _metrics_jid_value(job),
      "status": "ok",
      "rows": payload.get("rows") or [],
      "distinct_time_count": payload.get("distinct_time_count"),
      "telemetry_first_time": payload.get("telemetry_first_time"),
      "telemetry_last_time": payload.get("telemetry_last_time"),
      "host_data_schema": payload.get("host_data_schema"),
      "compute_started_at": compute_started_at,
      # Readiness attaches hosts-covering / hosts-total to the candidate ref.
      "metrics_coverage": getattr(job, "metrics_coverage", None),
      "error_type": None,
      "error_message": None,
    }
  except DatabaseUnavailableExit:
    raise
  except (OperationalError, DatabaseError) as exc:
    log_print(
      f"Skipping metrics for jid {getattr(job, 'jid', '?')} after DB error in worker: {exc}"
    )
    return {
      "jid": _metrics_jid_value(job),
      "status": "worker_db_error",
      "rows": [],
      "distinct_time_count": None,
      "error_type": type(exc).__name__,
      "error_message": str(exc),
    }
  except Exception as exc:
    _log_exception_details(
      f"Skipping metrics for jid {getattr(job, 'jid', '?')} after compute error",
      exc,
    )
    return {
      "jid": _metrics_jid_value(job),
      "status": "worker_compute_error",
      "rows": [],
      "distinct_time_count": None,
      "error_type": type(exc).__name__,
      "error_message": str(exc),
    }


def _unwrap_and_persist(args: Any) -> Any:
  """
  Compute one job's metrics and persist them, both on the calling worker.

  ``_unwrap`` isolates compute errors; ``_persist_metrics_payload`` turns the
  payload (or a worker failure) into the per-jid outcome. Used by the
  sliding session so persistence does not run on the harvesting thread.

  Args:
    args (Any): ``(metrics_obj, job_ref)`` as for ``_unwrap``.

  Returns:
    Any: ``_metrics_run_outcome`` dict.

  Examples:
    >>> _unwrap_and_persist((Metrics(), job_ref))  # doctest: +SKIP
  """
  with phase_profile.job_scope(_metrics_jid_value(args[1]), "metrics"):
    return _persist_metrics_payload(_unwrap(args))


def _provenance_stamp_fields(metrics_coverage: Any | None) -> dict[str, Any]:
  """
  ``job_data`` fields every metrics persist writes for provenance.

  Args:
    metrics_coverage (Any | None): Hosts covering / hosts total at compute
      time, or None to leave the stored coverage unchanged.

  Returns:
    dict[str, Any]: ``update()`` kwargs: current ``metrics_version``,
    ``metrics_skipped_since`` cleared, and ``metrics_coverage`` when given.

  Examples:
    >>> _provenance_stamp_fields(None) == {
    ...   "metrics_version": METRICS_CONTRACT_VERSION,
    ...   "metrics_skipped_since": None,
    ... }
    True
    >>> _provenance_stamp_fields(0.5)["metrics_coverage"]
    0.5
  """
  fields: dict[str, Any] = {
    "metrics_version": METRICS_CONTRACT_VERSION,
    "metrics_skipped_since": None,
  }
  if metrics_coverage is not None:
    fields["metrics_coverage"] = max(0.0, min(1.0, float(metrics_coverage)))
  return fields


def record_backfill_skips(skips: Any, checked_at: Any) -> int:
  """
  Mark old jobs the backfill lane skipped because their host_data is partial.

  Sets ``metrics_skipped_since`` to now (restarting the quiescence clock),
  stores the measured coverage, and consumes a ``metrics_dirty_at`` stamp
  set before ``checked_at`` (readiness looked at that data and still found
  the job incomplete; a stamp set during the check stays).

  Args:
    skips (Any): Iterable of ``(jid, coverage_or_None)`` pairs.
    checked_at (Any): Aware datetime when readiness ran.

  Returns:
    int: ``job_data`` rows stamped.

  Examples:
    >>> record_backfill_skips([], None)
    0
  """
  by_coverage: dict[Any, list[str]] = {}
  for jid, coverage in skips or ():
    key = None if coverage is None else round(float(coverage), 6)
    by_coverage.setdefault(key, []).append(_metrics_jid_value(jid))
  if not by_coverage:
    return 0
  now = django_timezone.now()
  stamped = 0
  for coverage, jids in by_coverage.items():
    fields: dict[str, Any] = {"metrics_skipped_since": now}
    if coverage is not None:
      fields["metrics_coverage"] = max(0.0, min(1.0, coverage))
    stamped += job_data.objects.filter(pk__in=jids).update(**fields)
    if checked_at is not None:
      job_data.objects.filter(
        pk__in=jids, metrics_dirty_at__lte=checked_at
      ).update(metrics_dirty_at=None)
  return stamped


def persist_metrics_failed_final(jid: Any, error_text: Any = "") -> bool:
  """
  Close out a job that failed through the whole failure-memory backoff.

  Fills the catalog rows the job never produced with
  ``METRICS_FAILED_FINAL_REASON`` (existing rows, including real values, are
  kept) and stamps the current contract version so the backfill sweep stops
  listing it. A later ``metrics_dirty_at`` stamp (new host_data) lists it
  again and a successful compute overwrites these rows. The job's stored
  Performance rank is refreshed once the stamp commits.

  Args:
    jid (Any): Job id.
    error_text (Any): Last error, logged for operator forensics.

  Returns:
    bool: True when the job row exists and was stamped.

  Examples:
    >>> persist_metrics_failed_final("no-such-job")  # doctest: +SKIP
    False
  """
  jid = _metrics_jid_value(jid)
  if not jid or not job_data.objects.filter(pk=jid).exists():
    return False
  now = django_timezone.now()
  have = set(
    metrics_data.objects.filter(jid_id=jid).values_list("metric", flat=True)
  )
  rows = [
    metrics_data(
      jid_id=jid,
      type=entry["type"],
      metric=entry["metric"],
      units=entry["units"],
      value=None,
      no_data_reason=METRICS_FAILED_FINAL_REASON,
    )
    for entry in job_metrics_catalog_entries()
    if entry["metric"] not in have
  ]
  with transaction.atomic():
    if rows:
      metrics_data.objects.bulk_create(rows, ignore_conflicts=True)
    job_data.objects.filter(pk=jid).update(**_provenance_stamp_fields(None))
    job_data.objects.filter(pk=jid, metrics_dirty_at__lte=now).update(
      metrics_dirty_at=None
    )
    refresh_job_performance_rank_on_commit([jid])
  log_print(
    f"metrics backfill: jid={jid} failed_final version="
    f"{METRICS_CONTRACT_VERSION} last_error={str(error_text)[:200]!r}",
    flush=True,
  )
  return True


def _persist_metrics_batch(
  job_results: Any,
  distinct_time_count: int,
  telemetry_first_time: Any | None = None,
  telemetry_last_time: Any | None = None,
  host_data_schema: dict[str, Any] | None = None,
  compute_started_at: Any | None = None,
  metrics_coverage: Any | None = None,
) -> None:
  """
  Upsert metrics_data rows for job_results; set.

    job_data.metrics_distinct_time_count.

  Uses bulk_create(..., update_conflicts=...) so we do not rely on INSERT
    RETURNING
  row-count matching (Django asserts that for plain bulk_create on PostgreSQL;
  some stacks violate it). Dedupes (jid, type, metric) within the batch so
  ON CONFLICT does not hit the same row twice.
  Called in main process only. Every persist stamps
  ``job_data.metrics_version = METRICS_CONTRACT_VERSION`` and clears
  ``metrics_skipped_since`` (the provenance the backfill lane sweeps on), and
  refreshes the jobs' stored Performance rank once the transaction commits.

  Args:
    job_results (Any): Job results passed to this helper.
    distinct_time_count (int): Integer value for distinct time count.
    telemetry_first_time (Any | None): One of ``Any``, ``None``.
    telemetry_last_time (Any | None): One of ``Any``, ``None``.
    host_data_schema (dict[str, Any] | None): ``jid_table.schema`` from the
      worker, stored in ``job_data.host_data_schema_json`` in the same
      transaction; None leaves the column alone.
    compute_started_at (Any | None): When the worker started computing these
      rows; clears ``metrics_dirty_at`` stamps set before then (a stamp set
      during the compute stays, so that data is picked up next pass).
    metrics_coverage (Any | None): Hosts covering the window over hosts in
      the job, as readiness measured it (1.0 = every host reported); None
      leaves ``job_data.metrics_coverage`` alone.

  Returns:
    None

  Raises:
    Exception: Raised when ``_persist_metrics_batch`` hits a ``Exception``
    failure path.

  Examples:
    >>> _persist_metrics_batch(None, 0, None, None)  # doctest: +SKIP
  """
  conn = connections["default"]
  using = getattr(conn, "alias", None) or "default"
  with transaction.atomic(using=using):
    if conn.vendor == "postgresql":
      try:
        with conn.cursor() as cursor:
          cursor.execute(
            "SET LOCAL statement_timeout = %s",
            [
              max(
                1000,
                int(cfg.get_metrics_persist_statement_timeout_ms()),
              )
            ],
          )
          cursor.execute(
            "SET LOCAL lock_timeout = %s",
            [
              max(
                1000,
                int(cfg.get_metrics_persist_lock_timeout_ms()),
              )
            ],
          )
      except Exception as exc:
        # pytest-django ``django_db(databases=[])`` forbids cursors on the test wrapper.
        from django.test.testcases import DatabaseOperationForbidden

        if not isinstance(exc, DatabaseOperationForbidden):
          raise
    jids = list({_metrics_jid_value(item["jid"]) for item in job_results})
    by_key = {}
    for item in job_results:
      row_jid = _metrics_jid_value(item["jid"])
      row_type = _coerce_metrics_identity_str(item["type"])
      row_metric = _coerce_metrics_identity_str(item["metric"])
      key = (row_jid, row_type, row_metric)
      by_key[key] = item
    rows = [
      metrics_data(
        jid_id=_metrics_jid_value(item["jid"]),
        type=_coerce_metrics_identity_str(item["type"]),
        metric=_coerce_metrics_identity_str(item["metric"]),
        units=_coerce_metrics_identity_str(item["units"]),
        value=item["value"],
        no_data_reason=item.get("no_data_reason"),
        no_data_codes=item.get("no_data_codes"),
      )
      for item in by_key.values()
    ]
    wrote_metrics = bool(rows)
    # A metric's type can change between computes (its family resolves
    # differently); the row under the old type goes, one row per metric.
    new_type = {(j, m): t for j, t, m in by_key}
    stale = [
      pk
      for pk, j, t, m in metrics_data.objects.filter(
        jid_id__in=jids, metric__in={m for _j, m in new_type}
      ).values_list("pk", "jid_id", "type", "metric")
      if new_type.get((j, m), t) != t
    ]
    if stale:
      metrics_data.objects.filter(pk__in=stale).delete()
    if rows:
      metrics_data.objects.bulk_create(
        rows,
        update_conflicts=True,
        update_fields=["units", "value", "no_data_reason", "no_data_codes"],
        unique_fields=["jid", "type", "metric"],
      )
    if distinct_time_count is not None and jids:
      jobs_up = list(job_data.objects.filter(pk__in=jids))
      # Provenance rides the same statement as the sample count: the
      # contract version, a cleared backfill skip clock, and the coverage.
      stamp = _provenance_stamp_fields(metrics_coverage)
      update_fields = ["metrics_distinct_time_count", *stamp]
      for jo in jobs_up:
        jo.metrics_distinct_time_count = distinct_time_count
        for field, value in stamp.items():
          setattr(jo, field, value)
        if telemetry_first_time is not None:
          jo.telemetry_first_time = telemetry_first_time
        if telemetry_last_time is not None:
          jo.telemetry_last_time = telemetry_last_time
      if telemetry_first_time is not None:
        update_fields.append("telemetry_first_time")
      if telemetry_last_time is not None:
        update_fields.append("telemetry_last_time")
      job_data.objects.bulk_update(jobs_up, update_fields)
    if host_data_schema is not None and jids:
      job_data.objects.filter(pk__in=jids).update(
        host_data_schema_json=dict(host_data_schema)
      )
    if compute_started_at is not None and jids:
      job_data.objects.filter(
        pk__in=jids, metrics_dirty_at__lte=compute_started_at
      ).update(metrics_dirty_at=None)
    refresh_job_performance_rank_on_commit(jids, using=using)

  if wrote_metrics:
    try:
      from django.core.cache import cache as _job_detail_cache

      from hpcperfstats.site.lib.machine.cache_utils import (
        invalidate_metrics_distinct_cache,
        make_job_detail_cache_key,
      )

      invalidate_metrics_distinct_cache()
      for jid in jids:
        if jid:
          _job_detail_cache.delete(make_job_detail_cache_key(jid))
    except Exception:
      pass


def _persist_metrics_payload(payload: Any) -> Any:
  """
  Persist one worker payload and return a truthful per-jid outcome.

  Args:
    payload (Any): Value to inspect (typically a numeric scalar).

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _persist_metrics_payload(None)  # doctest: +SKIP
  """
  jid = _metrics_jid_value(payload.get("jid"))
  status = str(payload.get("status") or "ok")
  if status != "ok":
    log_print(
      f"Metrics.run worker outcome failed jid={jid} status={status} error_type={payload.get('error_type')} error={payload.get('error_message')!r}",
      flush=True,
    )
    return _metrics_run_outcome(
      jid,
      ok=False,
      status=status,
      persisted_rows=0,
      distinct_time_count=payload.get("distinct_time_count"),
      error_type=payload.get("error_type"),
      error_message=payload.get("error_message"),
    )
  job_rows = payload.get("rows") or []
  distinct_n = payload.get("distinct_time_count")
  telemetry_first_time = payload.get("telemetry_first_time")
  telemetry_last_time = payload.get("telemetry_last_time")
  host_data_schema = payload.get("host_data_schema")
  compute_started_at = payload.get("compute_started_at")
  metrics_coverage = payload.get("metrics_coverage")
  if not job_rows:
    # compute_metrics always emits the full catalog; an empty row list would
    # persist nothing and the listing would select the jid again every pass.
    return _metrics_run_outcome(
      jid,
      ok=False,
      status="empty_rows",
      distinct_time_count=distinct_n,
      error_type="EmptyRows",
      error_message="worker payload carried no metric rows",
    )
  persist_started_at = time.monotonic()
  try:
    with phase_profile.phase("persist"):
      run_with_db_retry(
        lambda: _persist_metrics_batch(
          job_rows,
          distinct_n,
          telemetry_first_time=telemetry_first_time,
          telemetry_last_time=telemetry_last_time,
          host_data_schema=host_data_schema,
          compute_started_at=compute_started_at,
          metrics_coverage=metrics_coverage,
        ),
        attempts=2,
      )
  except (OperationalError, DatabaseError) as exc:
    persist_elapsed = time.monotonic() - persist_started_at
    persist_status = (
      "parent_persist_timeout"
      if _is_parent_persist_timeout_error(exc)
      else "parent_persist_db_error"
    )
    log_print(
      f"Metrics.run parent persist failure jid={jid} status={persist_status} elapsed_s={persist_elapsed:.3f} "
      f"error_type={type(exc).__name__} error={exc!r}",
      flush=True,
    )
    return _metrics_run_outcome(
      jid,
      ok=False,
      status=persist_status,
      persisted_rows=0,
      distinct_time_count=distinct_n,
      persist_s=persist_elapsed,
      error_type=type(exc).__name__,
      error_message=str(exc),
    )
  persist_elapsed = time.monotonic() - persist_started_at
  return _metrics_run_outcome(
    jid,
    ok=True,
    status="ok",
    persisted_rows=len(job_rows),
    distinct_time_count=distinct_n,
    persist_s=persist_elapsed,
  )


def _drain_metrics_imap(
  active_pool: Any,
  tasks: Any,
  *,
  poll_timeout_s: Any,
  stall_timeout_s: Any,
  progress_callback: Any | None = None,
) -> Any:
  """
  Apply ``imap_unordered`` results from workers and persist metrics.

  ``imap_unordered`` can block forever when a worker wedges (driver deadlock,
  query hang, C-extension lock). Poll with timeout and fail fast on prolonged
  no-progress so scheduler code can recover the pool and continue.

  Parent persist runs before the stall progress clock advances. Optional
  ``progress_callback(phase=..., completed=..., total=...)`` supports
  mid-batch heartbeats.

  Args:
    active_pool (Any): Active pool passed to this helper.
    tasks (Any): Task payload for a worker (tuple/list per this helper's
    protocol).
    poll_timeout_s (Any): Poll timeout s passed to this helper.
    stall_timeout_s (Any): Stall timeout s passed to this helper.
    progress_callback (Any | None): Optional callable for mid-batch phase
    heartbeats; ignored when not callable.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Raises:
    Exception: Raised when ``_drain_metrics_imap`` hits a ``Exception``
    failure path.
    MetricsRunWorkerStallError: Raised when ``_drain_metrics_imap`` hits a
    ``MetricsRunWorkerStallError`` failure path.

  Examples:
    >>> _drain_metrics_imap(  # doctest: +SKIP
    ...   pool, tasks, poll_timeout_s=1.0, stall_timeout_s=900.0
    ... )
  """
  # Submit individual Futures so completion and memory release remain per job.
  submit_chunksize = 1
  iterator = active_pool.imap_unordered(
    _unwrap,
    tasks,
    chunksize=submit_chunksize,
  )
  iterator_next = getattr(iterator, "next", None)
  iterator_next_supports_timeout = callable(iterator_next)
  iterator_close = getattr(iterator, "close", None)
  total = len(tasks)
  done = 0
  last_progress_at = time.monotonic()
  last_heartbeat_log_at = 0.0
  completed_jids = set()
  outcomes = []

  def _emit_progress(phase: str) -> None:
    """
    Forward mid-batch phase progress to the optional heartbeat callback.

    Args:
      phase (str): Current drain phase (``metrics`` or ``persist``).

    Returns:
      None

    Examples:
      >>> _emit_progress("metrics")  # doctest: +SKIP
    """
    if not callable(progress_callback):
      return
    with contextlib.suppress(Exception):
      progress_callback(
        phase=phase,
        completed=done,
        total=total,
      )

  while done < total:
    try:
      if iterator_next_supports_timeout:
        payload = iterator_next(timeout=float(max(0.0, poll_timeout_s)))
      else:
        # Some pool adapters/tests return plain generators with ``__next__`` only.
        payload = next(iterator)
    except DatabaseUnavailableExit:
      if callable(iterator_close):
        iterator_close()
      raise
    except TimeoutError:
      stalled_for = time.monotonic() - last_progress_at
      if stalled_for >= max(0.0, float(stall_timeout_s)):
        if callable(iterator_close):
          iterator_close()
        pending_jobs = [
          job
          for _metrics_obj, job in tasks
          if _metrics_jid_value(job) not in completed_jids
        ]
        raise MetricsRunWorkerStallError(
          stalled_for_s=stalled_for,
          message=(
            f"Metrics.run worker stall: no completed jobs for {stalled_for:.1f}s "
            f"(tasks={total} chunksize={submit_chunksize} completed={done} pending={len(pending_jobs)})"
          ),
          pool_reset_confirmed=False,
          partial_outcomes=list(outcomes),
          pending_jobs=pending_jobs,
        ) from None
      now = time.monotonic()
      if now - last_heartbeat_log_at >= 60.0:
        last_heartbeat_log_at = now
        _emit_progress("metrics")
        log_print(
          f"Metrics.run drain heartbeat completed={done}/{total} stalled_for_s={stalled_for:.1f}",
          flush=True,
        )
      continue
    except StopIteration:
      if callable(iterator_close):
        iterator_close()
      break
    if not payload:
      outcomes.append(
        _metrics_run_outcome(
          "unknown",
          ok=False,
          status="empty_worker_payload",
          error_type="EmptyPayload",
          error_message="worker returned empty payload",
        )
      )
      done += 1
      last_progress_at = time.monotonic()
      _emit_progress("metrics")
      continue
    # Stall clock advances only after parent persist returns so a wedged
    # persist cannot look like worker progress (stall audit critical #1).
    _emit_progress("persist")
    outcomes.append(_persist_metrics_payload(payload))
    completed_jids.add(_metrics_jid_value(payload.get("jid")))
    done += 1
    last_progress_at = time.monotonic()
    _emit_progress("metrics")
  if callable(iterator_close):
    iterator_close()
  return outcomes


# Prefer hostxtime chunks sized like jid_table's default (16) so ~48-host jobs
# issue several bounded queries; pairs with metrics_worker_statement_timeout_ms
# so chunk-on-timeout split can fire before the batch stall budget. Equal to
# ``jid_table.JID_TABLE_HOST_QUERY_BATCH`` (drift-tested).
METRICS_HOST_QUERY_BATCH = 16


class CpuFlopFamily(NamedTuple):
  """
  One CPU FLOP counter family of ``Metrics.CPU_FLOP_FAMILIES``.

  Attributes:
    types: Type names probed in order (aliases resolve as in ``job_arc``).
    lanes: ``(event, weight)`` pairs; the weight turns a count into FLOPs.
    on_zero: What a measured 0 does: ``"stop"`` ends the probe with it
      (historical PMC types), ``"skip"`` probes on (SSE proxies),
      ``"fallback"`` keeps it in case no later family is positive
      (``host_cpu_hw``, the ``Metrics._pick_cpu_fp_source`` rule).
    pmu_gated: Read only hosts with direct-perf rows (``direct_perf_hosts``),
      the only reader that measures the lowercase Intel FP_ARITH events and
      Grace ``arm_est_flops``.

  Examples:
    >>> CpuFlopFamily(("host_cpu_hw",), (("fp_ops_retired", 1.0),), "skip")[2]
    'skip'
  """

  types: tuple[str, ...]
  lanes: tuple[tuple[str, float], ...]
  on_zero: str
  pmu_gated: bool = False


class MemBwFamily(NamedTuple):
  """
  One memory bandwidth family of ``Metrics.mem_bw_families``.

  Attributes:
    types: Type names probed in order (aliases resolve as in ``job_arc``).
    tries: ``(events, GiB per count)`` tries; the first with samples wins.
    hbm_tries: HBM CAS tries whose bytes add to the first family try (Intel
      IMC on SPR); a family with them needs a finite sum, not just samples.

  Examples:
    >>> MemBwFamily(("arm_imc",), ((("dram_cas_reads",), 1.0),)).hbm_tries
    ()
  """

  types: tuple[str, ...]
  tries: tuple[tuple[tuple[str, ...], float], ...]
  hbm_tries: tuple[tuple[tuple[str, ...], float], ...] = ()


class Metrics:
  """
  Computes simple and complex metrics for a list of jobs in parallel and writes.

  Attributes:
    _pool_lock: Reentrant lock guarding shared-pool replacement.
    _shared_pool: Attribute.
    _shared_pool_kind: Attribute.
    complex_metrics_list: Attribute.
    simple_metrics_list: Attribute.
  """

  def __init__(self) -> None:
    """
    Initialize simple_metrics_list and complex_metrics_list.

    Returns:
      None

    Examples:
      >>> Metrics()  # doctest: +SKIP
    """
    self.simple_metrics_list = {
      "avg_blockbw": {
        "typename": HOST_BLOCK_TYPE,
        "events": ["rd_sectors", "wr_sectors"],
        "conv": 1.0 / (1024**3),
        "units": "GB/s",
        "nonnegative_rate": True,
      },
      "avg_cpuusage": {
        "typename": HOST_CPU_TYPE,
        "events": ["user", "system", "nice"],
        "conv": 0.01,
        "units": "#cores",
      },
      "avg_sharedfs_iops": {
        "typename": LUSTRE_LLITE_TYPE,
        "events": list(LLITE_METADATA_IOPS_EVENTS),
        "conv": 1,
        "units": "iops",
      },
      "avg_sharedfs_bw": {
        "typename": LUSTRE_LLITE_TYPE,
        "events": ["vfs_read_bytes", "vfs_write_bytes"],
        "conv": 1.0 / (1024 * 1024),
        "units": "MB/s",
      },
      "avg_ibbw": {
        "typename": HOST_IB_TYPE,
        "events": ["port_xmit_data", "port_rcv_data"],
        "conv": 1.0 / (1024 * 1024),
        "units": "MB/s",
        "nonnegative_rate": True,
      },
      "avg_fabric_mb_per_gflops": {
        "typename": HOST_IB_TYPE,
        "events": [],
        "conv": 0.0,
        "units": "MB/GF",
      },
      "avg_tensor_active": {
        "typename": "nvidia_gpu",
        "events": ["tensor_active"],
        "conv": 0.0,
        "units": "%",
      },
      "avg_tensor_imma_active": {
        "typename": "nvidia_gpu",
        "events": ["tensor_imma_active"],
        "conv": 0.0,
        "units": "%",
      },
      "avg_tensor_hmma_active": {
        "typename": "nvidia_gpu",
        "events": ["tensor_hmma_active"],
        "conv": 0.0,
        "units": "%",
      },
      "avg_tensor_dmma_active": {
        "typename": "nvidia_gpu",
        "events": [NVIDIA_GPU_TENSOR_DMMA_ACTIVE],
        "conv": 0.0,
        "units": "%",
      },
      "avg_tensor_dfma_active": {
        "typename": "nvidia_gpu",
        "events": ["tensor_dfma_active"],
        "conv": 0.0,
        "units": "%",
      },
      "avg_fp16_active": {
        "typename": "nvidia_gpu",
        "events": ["fp16_active"],
        "conv": 0.0,
        "units": "%",
      },
      "avg_fp32_active": {
        "typename": "nvidia_gpu",
        "events": ["fp32_active"],
        "conv": 0.0,
        "units": "%",
      },
      "avg_fp64_active": {
        "typename": "nvidia_gpu",
        "events": ["fp64_active"],
        "conv": 0.0,
        "units": "%",
      },
      "avg_integer_active": {
        "typename": "nvidia_gpu",
        "events": [NVIDIA_GPU_INTEGER_ACTIVE],
        "conv": 0.0,
        "units": "%",
      },
      # PVC busy: the working signal while the EU metrics are NOT_PRESENT
      # below the XPU Manager GFX firmware minimum.
      "avg_compute_engine_util": {
        "typename": "intel_gpu",
        "events": [INTEL_GPU_COMPUTE_ENGINE_UTIL],
        "conv": 0.0,
        "units": "%",
      },
      "avg_flops64b": {
        "typename": "pmc",
        "events": list(INTEL_FP_ARITH_DOUBLE_EVENTS),
        "conv": 1e-9,
        "units": "GF",
      },
      "avg_flops32b": {
        "typename": "pmc",
        "events": list(INTEL_FP_ARITH_SINGLE_EVENTS),
        "conv": 1e-9,
        "units": "GF",
      },
      # CPU Multiprecision Mix inputs by precision. FP64 / FP32 come from
      # _job_cpu_fp_instr_rate (Grace FP instructions, AMD Zen5 FLOPs, Intel
      # FP_ARITH instructions; events list every key it reads). A sampled 0
      # stays 0 (idle); keys the job never sampled give None.
      "avg_fp64_instr": {
        "typename": HOST_CPU_HW_TYPE,
        "events": [
          arm_fp_dp_spec_event_names()[0],
          AMD_FP_DP_OPS,
          *(ev for ev, _lanes in INTEL_FP_ARITH_DOUBLE_LANES),
        ],
        "conv": 1e-9,
        "units": "Ginstr/s",
      },
      "avg_fp32_instr": {
        "typename": HOST_CPU_HW_TYPE,
        "events": [
          arm_fp_sp_spec_event_names()[0],
          FP_OPS_RETIRED,
          AMD_FP_DP_OPS,
          *(ev for ev, _lanes in INTEL_FP_ARITH_SINGLE_LANES),
        ],
        "conv": 1e-9,
        "units": "Ginstr/s",
      },
      "avg_fp16_instr": {
        "typename": HOST_CPU_HW_TYPE,
        "events": [arm_fp_hp_spec_event_names()[0]],
        "conv": 1e-9,
        "units": "Ginstr/s",
      },
      "avg_arm_int8_ops": {
        "typename": HOST_CPU_HW_TYPE,
        "events": [arm_int8_ops_event_names()[0]],
        "conv": 1e-9,
        "units": "Ginstr/s",
      },
      "avg_arm_int16_ops": {
        "typename": HOST_CPU_HW_TYPE,
        "events": [arm_int16_ops_event_names()[0]],
        "conv": 1e-9,
        "units": "Ginstr/s",
      },
      # PMU sharing on host_cpu_hw (Grace and direct-perf x86): ratios of
      # counter-time rates, computed by _job_pmu_sharing_pct (events list the
      # keys each needs).
      "avg_pmu_running_pct": {
        "typename": HOST_CPU_HW_TYPE,
        "events": list(pmu_sharing_event_names()[:2]),
        "conv": 1.0,
        "units": "%",
      },
      "avg_pmu_outside_pct": {
        "typename": HOST_CPU_HW_TYPE,
        "events": list(pmu_sharing_event_names()[1:]),
        "conv": 1.0,
        "units": "%",
      },
      "avg_gpu_mem_bw_gbps": {
        "typename": "nvidia_gpu",
        "events": ["gpu_mem_bw_bytes_rate"],
        "conv": 1e-9,
        "units": "GB/s",
      },
      "avg_fabric_mb_per_avg_tensor": {
        "typename": HOST_IB_TYPE,
        "events": [],
        "conv": 0.0,
        "units": "MB/s",
      },
      "avg_flops": {
        "typename": "amd_x86_pmc",
        "events": ["fp_ops_retired"],
        "conv": 1e-9,
        "units": "GF",
      },
      "avg_mbw": {
        "typename": "amd_x86_uncore_df",
        "events": [
          ev for events, _ in amd_df_bw_event_conv_tries() for ev in events
        ],
        # _job_arc_avg_mbw applies each key family's own factor from
        # amd_df_bw_event_conv_tries; this is the DF beat factor.
        "conv": amd_df_bw_event_conv_tries()[0][1],
        "units": "GB/s",
      },
    }

    self.complex_metrics_list = [
      "avg_freq",
      "avg_ethbw",
      "avg_packetsize",
      "max_fabricbw",
      "max_lnetbw",
      "max_mds",
      "max_packetrate",
      "max_opa_congestion_rate",
      "max_numa_remote_rate",
      "max_gpu_power",
      "max_node_power_est_w",
      "avg_node_power_est_w",
      "job_cpu_gpu_watt_hours",
      "max_gpu_link_gbps",
      "max_gpu_clock_event_reasons",
      "mem_hwm",
      "node_imbalance",
      "time_imbalance",
      "flops_node_imbalance",
      "fabric_node_imbalance",
      "dram_bw_node_imbalance",
      "lnet_node_imbalance",
      "gpu_util_node_imbalance",
      "tensor_node_imbalance",
      "vecpercent_64b",
      "avg_vector_width_64b",
      "vecpercent_32b",
      "avg_vector_width_32b",
      *_POWER_EFFICIENCY_METRICS,
    ]
    self._shared_pool = None
    self._shared_pool_kind = None
    self._pool_lock = threading.RLock()

  def _worker_thread_count(self) -> int:
    """
    Return the configured in-process metrics worker count.

    Returns:
      int: Absolute thread count.

    Examples:
      >>> Metrics()._worker_thread_count() > 0
      True
    """
    return max(1, int(cfg.get_metrics_pool_processes()))

  def ensure_pool(self, pool_kind: str = "metrics-pool") -> Any:
    """
    Create and retain a titled in-process worker pool.

    Args:
      pool_kind (str): Stable role label for thread titles
      (``metrics-pool`` or ``public-ef-pool``).

    Returns:
      Any: Live ``SyncTimedbThreadPool`` retained on this instance.

    Examples:
      >>> Metrics().ensure_pool("metrics-pool")  # doctest: +SKIP
    """
    configured = self._worker_thread_count()
    with self._pool_lock:
      if (
        self._shared_pool is not None
        and self._shared_pool_kind == pool_kind
        and bool(getattr(self._shared_pool, "is_active", False))
      ):
        return self._shared_pool
      if self._shared_pool is not None:
        self.close_pool()
      self._shared_pool_kind = pool_kind
      self._shared_pool = SyncTimedbThreadPool(
        max_workers=configured,
        thread_role=pool_kind,
        process_title="update_metrics.py",
      )
      log_print(
        f"INFO: metrics thread pool created pool_kind={pool_kind} configured={configured}",
        flush=True,
      )
      return self._shared_pool

  def close_pool(self) -> None:
    """
    Gracefully close the retained thread pool (idempotent).

    Returns:
      None

    Examples:
      >>> Metrics().close_pool()  # doctest: +SKIP
    """
    with self._pool_lock:
      pool = self._shared_pool
      self._shared_pool = None
      self._shared_pool_kind = None
    if pool is not None:
      pool.close()
      pool.join()

  def reset_pool_hard(self) -> None:
    """
    Detach the retained pool and cancel work that has not started.

    Python cannot kill a running thread. The old executor is therefore shut
    down without waiting; a subsequent ``ensure_pool`` creates a fresh bounded
    executor while any already-running call unwinds naturally.

    Returns:
      None

    Examples:
      >>> Metrics().reset_pool_hard()  # doctest: +SKIP
    """
    with self._pool_lock:
      pool = self._shared_pool
      self._shared_pool = None
      self._shared_pool_kind = None
    if pool is not None:
      pool.terminate()

  # Compute metrics in parallel (Shared memory only)
  def run(
    self,
    job_list: Any,
    pool: Any | None = None,
    progress_callback: Any | None = None,
  ) -> Any:
    """
    Compute jobs in titled in-process threads and persist in the caller.

    Args:
      job_list (Any): Job list passed to this helper.
      pool (Any | None): One of ``Any``, ``None``.
      progress_callback (Any | None): Optional mid-batch heartbeat callback
      forwarded to ``_drain_metrics_imap``.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Raises:
      Exception: Raised when ``run`` hits a ``Exception`` failure path.
      MetricsRunWorkerStallError: Raised when ``run`` hits a
      ``MetricsRunWorkerStallError`` failure path.

    Examples:
      >>> Metrics().run(None, None)  # doctest: +SKIP
    """
    if not job_list:
      log_print("Please specify a job list.")
      return []

    threads = self._worker_thread_count()
    own_pool = pool is None
    active_pool = pool
    if active_pool is None:
      active_pool = SyncTimedbThreadPool(
        max_workers=threads,
        thread_role="metrics-pool",
        process_title="update_metrics.py",
      )
    tasks = [(self, job) for job in job_list]
    poll_timeout_s = cfg.get_metrics_run_poll_timeout_s()
    stall_timeout_s = cfg.get_metrics_run_stall_timeout_s()
    outcomes = []
    try:
      outcomes = _drain_metrics_imap(
        active_pool,
        tasks,
        poll_timeout_s=poll_timeout_s,
        stall_timeout_s=stall_timeout_s,
        progress_callback=progress_callback,
      )
    except MetricsRunWorkerStallError as exc:
      log_print(f"Metrics.run: {exc}", flush=True)
      if own_pool:
        active_pool.terminate()
        active_pool = None
        reset_confirmed = True
      else:
        self.reset_pool_hard()
        reset_confirmed = self._shared_pool is None
      outcomes.extend(exc.partial_outcomes)
      for job in exc.pending_jobs:
        outcomes.append(
          _metrics_run_outcome(
            job,
            ok=False,
            status="worker_stall_timeout",
            error_type="MetricsRunWorkerStallError",
            error_message=str(exc),
          )
        )
      if outcomes:
        log_print(
          f"Metrics.run: recovered after worker stall completed={sum(1 for o in outcomes if o.get('ok'))} failed={sum(1 for o in outcomes if not o.get('ok'))} pool_reset_confirmed={1 if reset_confirmed else 0}",
          flush=True,
        )
        return outcomes
      raise MetricsRunWorkerStallError(
        stalled_for_s=exc.stalled_for_s,
        message=str(exc),
        pool_reset_confirmed=reset_confirmed,
        partial_outcomes=exc.partial_outcomes,
        pending_jobs=exc.pending_jobs,
      ) from exc
    except Exception as exc:
      _log_exception_details("Metrics.run failure", exc)
      raise
    finally:
      if own_pool and active_pool is not None:
        active_pool.close()
        active_pool.join()
    return outcomes

  def job_arc(
    self,
    jt: Any,
    name: Any | None = None,
    typename: Any | None = None,
    events: Any | None = None,
    conv: int = 0,
    units: Any | None = None,
    cache: Any | None = None,
    rows_cache: Any | None = None,
    nonnegative_rate: bool = False,
    host_aggregate: str = "mean",
    align_events: Any | None = None,
    hosts: Collection[str] | None = None,
  ) -> Any:
    """
    Aggregate ``arc`` by host and 5-minute bucket from the job's JobFrame.

    For each sample time: sum ``arc`` across events and devices
    (instantaneous total, NULL and over-ceiling samples dropped). Within
    each 5-minute bucket: mean of those totals. Per host: mean of the
    buckets after dropping the first one when a later bucket remains. Hosts
    are then averaged (default) or summed (``host_aggregate="sum"``,
    ``avg_cpuusage``). When no sample survives the filters, the
    ``Coalesce(SUM, 0)`` rows of the same type are folded instead, as the
    pandas path did. ``nonnegative_rate`` drops negative ``arc`` samples.

    Args:
      jt (Any): ``ColumnarJobTable`` of the job.
      name (Any | None): Unused metric name (catalog spec compatibility).
      typename (Any | None): Type alias to probe.
      events (Any | None): Event names.
      conv (int): Unit conversion applied to bucket means.
      units (Any | None): Unused units label (catalog spec compatibility).
      cache (Any | None): Per-job memo dict.
      rows_cache (Any | None): Unused; the signature is kept stable.
      nonnegative_rate (bool): Drop negative samples.
      host_aggregate (str): ``mean`` or ``sum`` across hosts.
      align_events (Any | None): Event names of the other side of a derived
        ratio; a sample that is a sentinel gap there is a gap here too.
      hosts (Collection[str] | None): Host names whose canonical
        ``host_cpu_hw`` samples count (legacy alias rows keep every host),
        or None for every host.

    Returns:
      Any: Metric value, or None without samples.

    Examples:
      >>> Metrics().job_arc(None)  # doctest: +SKIP
    """
    del name, units, rows_cache
    if not getattr(jt, "_base_filter", None) or not jt._base_filter.get(
      "host__in"
    ):
      return None
    agg = "sum" if host_aggregate == "sum" else "mean"
    cache_key = None
    if cache is not None:
      cache_key = (
        _coerce_metrics_identity_str(typename),
        _hashable_metric_events_signature(events),
        float(conv),
        bool(nonnegative_rate),
        agg,
        _hashable_metric_events_signature(align_events),
        None if hosts is None else tuple(sorted(hosts)),
      )
      if cache_key in cache:
        jt.sentinel_sink.extend(cache[("q", *cache_key)])
        return cache[cache_key]
    sink_mark = len(jt.sentinel_sink)
    schema = getattr(jt, "schema", None)
    value = None
    if _metric_type_events_feasible(schema, typename, events):
      for typ in type_probe_names(typename):
        if not _metric_type_events_feasible(schema, typ, events):
          continue
        ev = _flatten_event_names_for_host_data_query(events, typ=typ)
        value = jt.job_arc_value(
          typ,
          ev,
          float(conv),
          nonnegative=nonnegative_rate,
          host_aggregate=agg,
          align_events=_flatten_event_names_for_host_data_query(
            align_events, typ=typ
          )
          if align_events
          else None,
          hosts=hosts if typ == HOST_CPU_HW_TYPE else None,
        )
        if value is not None:
          break
    if cache is not None:
      cache[cache_key] = value
      cache[("q", *cache_key)] = jt.sentinel_sink[sink_mark:]
    return value

  def job_value_mean(
    self,
    jt: Any,
    typename: Any | None = None,
    events: Any | None = None,
    conv: float = 1.0,
    cache: Any | None = None,
    rows_cache: Any | None = None,
    reject_dcgm_blank: bool = False,
    max_sane: Any | None = None,
  ) -> Any:
    """
    Mean sampled ``value`` by host and 5-minute bucket (same bucketing as
    ``job_arc``) from the job's JobFrame.

    Raw samples (NULL kept as NaN) are averaged per ``(host, bucket)``; a
    bucket of only NaN samples still counts for the first-bucket drop.
    ``reject_dcgm_blank`` NaNs out DCGM blank-family gauges and drops
    non-finite rows first (those GPU gauges keep this fold); otherwise a
    probe type with monitor value sentinels folds through
    ``jt.sentinel_fold_value`` (static hosts excluded, interior gaps
    filled), its quality landing in ``jt.sentinel_sink``. ``max_sane``
    (after ``conv``) rejects impossible magnitudes as missing.

    Args:
      jt (Any): ``ColumnarJobTable`` of the job.
      typename (Any | None): Type alias to probe.
      events (Any | None): Event names.
      conv (float): Unit conversion.
      cache (Any | None): Per-job memo dict.
      rows_cache (Any | None): Unused; the signature is kept stable.
      reject_dcgm_blank (bool): Drop DCGM blank-family samples.
      max_sane (Any | None): Absolute ceiling on the result.

    Returns:
      Any: Mean value (NaN when every bucket is NaN), or None.

    Examples:
      >>> Metrics().job_value_mean(None, None, None, 0, None, None, True, None)
    """
    del rows_cache
    if not getattr(jt, "_base_filter", None):
      return None
    hosts = jt._base_filter.get("host__in") or []
    if not hosts:
      return None
    cache_key = None
    if cache is not None:
      cache_key = (
        "vm",
        _coerce_metrics_identity_str(typename),
        _hashable_metric_events_signature(events),
        float(conv),
        bool(reject_dcgm_blank),
        None if max_sane is None else float(max_sane),
      )
      if cache_key in cache:
        jt.sentinel_sink.extend(cache[("q", *cache_key)])
        return cache[cache_key]
    sink_mark = len(jt.sentinel_sink)
    schema = getattr(jt, "schema", None)
    if not _metric_type_events_feasible(schema, typename, events):
      if cache is not None:
        cache[cache_key] = None
        cache[("q", *cache_key)] = []
      return None
    host_id = time_us = vals = None
    handled = False
    value = None
    for typ in type_probe_names(typename):
      if not _metric_type_events_feasible(schema, typ, events):
        continue
      ev = _flatten_event_names_for_host_data_query(events, typ=typ)
      if not reject_dcgm_blank:
        handled, value = jt.sentinel_fold_value(typ, ev, "value", float(conv))
        if handled:
          break
      host_id, time_us, vals = jt.raw_rows(typ, ev, "value")
      if host_id.shape[0]:
        break
    if not handled and host_id is not None and host_id.shape[0]:
      if reject_dcgm_blank:
        vals = nan_out_dcgm_numeric_blanks(vals)
        keep = np.isfinite(vals)
        host_id, time_us, vals = host_id[keep], time_us[keep], vals[keep]
      if host_id.shape[0]:
        value = bucketed_job_value(host_id, time_us, vals, float(conv))
    if (
      value is not None
      and max_sane is not None
      and (not np.isfinite(value) or abs(value) > float(max_sane))
    ):
      value = None
    if cache is not None:
      cache[cache_key] = value
      cache[("q", *cache_key)] = jt.sentinel_sink[sink_mark:]
    return value

  def _job_avg_cpuusage_allocated(
    self,
    jt: Any,
    job: Any,
    cache: Any | None = None,
    rows_cache: Any | None = None,
  ) -> Any:
    """
    Job-total busy cores scaled to allocated ``ncores`` (not whole-node /proc).

    ``host_cpu`` arcs are node-wide (collapsed per-CPU jiffies). Raw sum across
    hosts can far exceed ``ncores`` on shared nodes. Scale each sample by
    ``util = busy / (busy + idle-family)`` times ``ncores / nhosts``, then sum
    per-host means (same bucketing as ``job_arc``). Busy and idle per-sample
    sums use the ``Coalesce(SUM, 0)`` rule of the pandas path.

    Args:
      jt (Any): ``ColumnarJobTable`` of the job.
      job (Any): Job record (Django ``job_data`` or job-like mapping).
      cache (Any | None): Per-job memo dict.
      rows_cache (Any | None): Unused; the signature is kept stable.

    Returns:
      Any: Allocated busy cores, or None.

    Examples:
      >>> Metrics()._job_avg_cpuusage_allocated(None, None, None, None)
    """
    del rows_cache
    if not getattr(jt, "_base_filter", None):
      return None
    hosts = jt._base_filter.get("host__in") or []
    if not hosts:
      return None
    counts = (getattr(job, "ncores", None), getattr(job, "nhosts", None))
    if not all(counts):  # scheduler passes jid-only refs (_job_refs_from_jids)
      counts = (
        job_data.objects.filter(jid=_metrics_jid_value(job))
        .values_list("ncores", "nhosts")
        .first()
        or counts
      )
    try:
      ncores = float(counts[0] or 0)
      nhosts = float(counts[1] or 0)
    except TypeError, ValueError:
      return None
    if ncores <= 0 or nhosts <= 0:
      return None
    cores_per_host = ncores / nhosts
    busy_events = ["user", "system", "nice"]
    idle_events = ["idle", "iowait", "irq", "softirq"]
    cache_key = None
    if cache is not None:
      cache_key = ("avg_cpuusage_alloc", float(ncores), float(nhosts))
      if cache_key in cache:
        return cache[cache_key]
    schema = getattr(jt, "schema", None)

    def _sum_arc_events(events: Any, other: Any) -> Any:
      """
      Per-sample ``arc`` sums for ``events`` from the first feasible type,
      on the samples that are not a sentinel gap of ``events`` or
      ``other`` (busy and idle cover the same samples).

      Args:
        events (Any): Event names.
        other (Any): Event names of the other side of the ratio.

      Returns:
        Any: ``AggTable`` or None.

      Examples:
        >>> Metrics()._sum_arc_events(None)  # doctest: +SKIP
      """
      if not _metric_type_events_feasible(schema, HOST_CPU_TYPE, events):
        return None
      for typ in type_probe_names(HOST_CPU_TYPE):
        if not _metric_type_events_feasible(schema, typ, events):
          continue
        ev = _flatten_event_names_for_host_data_query(events, typ=typ)
        rows = jt.sample_sums_orm(
          typ,
          ev,
          "arc",
          align_events=_flatten_event_names_for_host_data_query(other, typ=typ),
        )
        if not rows.empty:
          return rows
      return None

    busy = _sum_arc_events(busy_events, idle_events)
    if busy is None or busy.empty:
      if cache is not None:
        cache[cache_key] = None
      return None
    idle = _sum_arc_events(idle_events, busy_events)
    if idle is None or idle.empty:
      value = self.job_arc(
        jt,
        typename=HOST_CPU_TYPE,
        events=busy_events,
        conv=0.01,
        units="#cores",
        cache=cache,
        host_aggregate="sum",
      )
      if cache is not None:
        cache[cache_key] = value
      return value
    axis = np.union1d(busy.time_us, idle.time_us)
    busy_keys = _columnar_sg.composite_key(
      busy.host_id, np.searchsorted(axis, busy.time_us).astype(np.int64)
    )
    idle_keys = _columnar_sg.composite_key(
      idle.host_id, np.searchsorted(axis, idle.time_us).astype(np.int64)
    )
    order = np.argsort(idle_keys, kind="stable")
    idle_vals = _columnar_sg.lookup_keys(
      busy_keys, idle_keys[order], idle.sum_val[order]
    )
    idle_vals = np.nan_to_num(idle_vals, nan=0.0)
    denom = busy.sum_val + idle_vals
    with np.errstate(divide="ignore", invalid="ignore"):
      util = np.where(denom > 0, busy.sum_val / denom, 0.0)
    util = np.clip(util, 0.0, 1.0)
    value = bucketed_job_value(
      busy.host_id,
      busy.time_us,
      util * cores_per_host,
      1.0,
      host_aggregate="sum",
    )
    if cache is not None:
      cache[cache_key] = value
    return value

  def _job_pmu_sharing_pct(
    self,
    jt: Any,
    metric_name: str,
    cache: Any | None = None,
  ) -> float | None:
    """
    PMU sharing percentage of host_cpu_hw from counter-time rates.

    ``avg_pmu_running_pct`` is 100 x rate(running) / rate(enabled): the share
    of enabled time the core events spent on a counter (~78% is normal on
    Grace with only the monitor on the PMU; x86 direct-perf rows carry the
    same keys). ``avg_pmu_outside_pct`` is
    100 x (1 - rate(running) / rate(solo)), clamped to 0-100: the share of the
    expected counter time that other programs (for example nvidia-powerd)
    took. Rates come from ``job_arc`` (host_cpu_hw rows are summed across
    CPUs at ingest, so the ratio is the pooled share, not a mean of
    percentages).

    Args:
      jt (Any): ``ColumnarJobTable`` of the job.
      metric_name (str): ``avg_pmu_running_pct`` or ``avg_pmu_outside_pct``.
      cache (Any | None): Per-job memo dict shared with ``job_arc``.

    Returns:
      float | None: Percentage, or None when a needed key was never sampled
      or the denominator rate is not positive.

    Examples:
      >>> Metrics()._job_pmu_sharing_pct(None, "avg_pmu_running_pct")
    """
    enabled_ev, running_ev, solo_ev = pmu_sharing_event_names()
    denom_ev = enabled_ev if metric_name == "avg_pmu_running_pct" else solo_ev
    # Both sides skip the samples where either key is a sentinel gap.
    running = self.job_arc(
      jt,
      typename=HOST_CPU_HW_TYPE,
      events=[running_ev],
      conv=1.0,
      cache=cache,
      align_events=[denom_ev],
    )
    denom = self.job_arc(
      jt,
      typename=HOST_CPU_HW_TYPE,
      events=[denom_ev],
      conv=1.0,
      cache=cache,
      align_events=[running_ev],
    )
    if running is None or denom is None or not float(denom) > 0.0:
      return None
    share = float(running) / float(denom)
    if metric_name == "avg_pmu_running_pct":
      return 100.0 * share
    return 100.0 * min(1.0, max(0.0, 1.0 - share))

  # Probe order shared by avg_flops and flops_node_imbalance.
  CPU_FLOP_FAMILIES = (
    CpuFlopFamily(amd_pmc_type_names(), ((FP_OPS_RETIRED, 1.0),), "stop"),
    CpuFlopFamily(
      core_pmc_types_probe_order(),
      tuple((ev, 1.0) for ev in INTEL_FP_ARITH_ALL_EVENTS),
      "stop",
    ),
    CpuFlopFamily(
      core_pmc_types_probe_order(),
      tuple((ev, float(w)) for ev, w in INTEL_LEGACY_SSE_FLOP_EVENTS),
      "skip",
    ),
    CpuFlopFamily((HOST_CPU_HW_TYPE,), ((FP_OPS_RETIRED, 1.0),), "fallback"),
    CpuFlopFamily(
      (HOST_CPU_HW_TYPE,), INTEL_FP_ARITH_ALL_LANES, "fallback", pmu_gated=True
    ),
    *(
      CpuFlopFamily(
        (HOST_CPU_HW_TYPE,), ((ev, 1.0),), "fallback", pmu_gated=True
      )
      for ev in arm_est_flops_event_names()
    ),
  )

  @staticmethod
  def mem_bw_families() -> tuple[MemBwFamily, ...]:
    """
    Memory bandwidth families in the order avg_mbw and dram_bw_node_imbalance
    probe them.

    AMD DF types (the per-family DF types try beats only; the historical
    ones try ``MBW_CHANNEL_*`` first), Intel IMC DDR CAS plus HBM CAS, ARM
    IMC CAS, then ``host_cpu_hw`` ``arm_dram_bw_bytes``. Built per call
    because the DF beat conversion reads ``canonical.AMD_DF_BYTES_PER_BEAT``.

    Returns:
      tuple[MemBwFamily, ...]: Families in probe order.

    Examples:
      >>> Metrics.mem_bw_families()[-1].types
      ('host_cpu_hw', 'cpu_counter_metrics')
    """
    df_tries = amd_df_bw_event_conv_tries()
    ddr = tuple((pair, DDR_CAS_GIB) for pair in dram_cas_read_write_pairs())
    return (
      *(
        MemBwFamily(
          (typ,), df_tries[:1] if typ in AMD_DF_STATS_TYPES else df_tries[::-1]
        )
        for typ in amd_df_types_probe_order()
      ),
      MemBwFamily(
        imc_types_probe_order(),
        ddr,
        tuple((pair, HBM_CAS_GIB) for pair in hbm_cas_read_write_pairs()),
      ),
      MemBwFamily(arm_imc_types_probe_order(), ddr),
      MemBwFamily(
        host_cpu_hw_type_names(), ((arm_dram_bw_event_names(), 1 / (1024**3)),)
      ),
    )

  def _pick_cpu_fp_source(
    self, jt: Any, probes: Any
  ) -> tuple[float | None, str | None]:
    """
    Pick the CPU FP rate among per-family readers that share one job.

    Every CPU family's keys can sit in the same ``host_cpu_hw`` schema
    (absent families as static sentinels, or as hard zeros on older
    monitors), so the first positive rate wins in probe order and stops the
    scan; when none is positive, the first probe that read 0 with
    ``zero_ok`` wins (an idle job). Only the winner's sentinel quality
    records stay in ``jt.sentinel_sink``, so a valued row carries no note
    about another family's absent keys; without a winner every probe's
    records stay to explain the gap.

    Args:
      jt (Any): ``ColumnarJobTable`` (any object without ``sentinel_sink``
        skips the record bookkeeping).
      probes (Any): Iterable of ``(read, typename, zero_ok)`` where
        ``read()`` returns a rate (float) or None and ``zero_ok`` (bool)
        says whether a measured 0 from that reader is trusted.

    Returns:
      tuple[float | None, str | None]: ``(rate, typename)`` of the winner,
      or ``(None, None)``.

    Examples:
      >>> Metrics()._pick_cpu_fp_source(
      ...   object(),
      ...   [(lambda: 0.0, "a", False), (lambda: 2.0, "b", True)],
      ... )
      (2.0, 'b')
    """
    sink = getattr(jt, "sentinel_sink", None)
    seen = []
    winner = None
    for read, typ, zero_ok in probes:
      mark = len(sink) if sink is not None else 0
      value = read()
      records = list(sink[mark:]) if sink is not None else []
      if sink is not None:
        del sink[mark:]
      seen.append((value, typ, zero_ok, records))
      if value is not None and float(value) > 0:
        winner = seen[-1]
        break
    if winner is None:
      winner = next((p for p in seen if p[0] is not None and p[2]), None)
    if sink is not None:
      for p in [winner] if winner is not None else seen:
        sink.extend(p[3])
    if winner is None:
      return None, None
    return float(winner[0]), winner[1]

  def _has_direct_perf_cpu_rows(self, jt: Any) -> bool:
    """
    True when any of the job's hosts has direct-perf ``host_cpu_hw`` rows.

    Only that reader publishes the PMU enabled-time lifetime, and only it
    measures the Intel FP_ARITH, Grace ``arm_est_flops`` and
    ``arm_int*_ops`` events; older monitors left those keys at 0 (or, on
    Grace, at stale scalar values), so they are not read without this
    marker.

    Args:
      jt (Any): ``ColumnarJobTable`` of the job.

    Returns:
      bool: ``direct_perf_hosts`` is not empty.

    Examples:
      >>> Metrics()._has_direct_perf_cpu_rows(None)
      False
    """
    return bool(direct_perf_hosts(jt))

  def _intel_fp_arith_rate(
    self, jt: Any, lanes: Any, cache: Any | None
  ) -> float | None:
    """
    Weighted Intel FP_ARITH rate (x 1e-9) from lowercase ``host_cpu_hw`` keys.

    Each event's rate is multiplied by its weight (FLOP lanes for GFLOP/s,
    1 for Ginstr/s) and summed. Every event is read aligned with the others,
    so a sample that is a sentinel gap on one width is left out of all of
    them instead of becoming a partial sum. Returns None unless the rows
    come from a direct-perf reader (``_has_direct_perf_cpu_rows``).

    Args:
      jt (Any): ``ColumnarJobTable`` of the job.
      lanes (Any): Sequence of ``(event, weight)`` pairs.
      cache (Any | None): Per-job memo dict shared with ``job_arc``.

    Returns:
      float | None: Weighted sum, or None when no event has samples.

    Examples:
      >>> Metrics()._intel_fp_arith_rate(None, INTEL_FP_ARITH_ALL_LANES, None)
    """
    if not self._has_direct_perf_cpu_rows(jt):
      return None
    events = [ev for ev, _weight in lanes]
    total = None
    for ev, weight in lanes:
      part = self.job_arc(
        jt,
        typename=HOST_CPU_HW_TYPE,
        events=[ev],
        conv=1e-9 * weight,
        cache=cache,
        align_events=[e for e in events if e != ev],
      )
      if part is not None:
        total = float(part) + (total or 0.0)
    return total

  def _zen5_fp_flops(
    self, jt: Any, fp64: bool, cache: Any | None
  ) -> float | None:
    """
    AMD Zen5 GFLOP/s of one precision from ``host_cpu_hw`` FLOP lifetimes.

    Double precision is ``amd_fp_dp_ops``; single precision is
    ``fp_ops_retired`` minus it (bf16 counts as single), clamped at 0 since
    both are scaled separately when the kernel multiplexes them. Zen3 and
    Zen4 never program ``amd_fp_dp_ops`` (static sentinel), so they get None
    and no CPU precision split. Both reads skip the samples where either key
    is a sentinel gap.

    Args:
      jt (Any): ``ColumnarJobTable`` of the job.
      fp64 (bool): Double precision when True, else single precision.
      cache (Any | None): Per-job memo dict shared with ``job_arc``.

    Returns:
      float | None: GFLOP/s, or None without Zen5 samples.

    Examples:
      >>> Metrics()._zen5_fp_flops(None, True, None)
    """
    dp = self.job_arc(
      jt,
      typename=HOST_CPU_HW_TYPE,
      events=[AMD_FP_DP_OPS],
      conv=1e-9,
      cache=cache,
      align_events=[FP_OPS_RETIRED],
    )
    if dp is None or fp64:
      return dp
    total = self.job_arc(
      jt,
      typename=HOST_CPU_HW_TYPE,
      events=[FP_OPS_RETIRED],
      conv=1e-9,
      cache=cache,
      align_events=[AMD_FP_DP_OPS],
    )
    if total is None:
      return None
    return max(0.0, float(total) - float(dp))

  def _job_cpu_fp_instr_rate(
    self, jt: Any, metric_name: str, cache: Any | None = None
  ) -> float | None:
    """
    CPU Multiprecision Mix input ``avg_fp64_instr`` / ``avg_fp32_instr``.

    Grace: speculative FP instruction counts (``arm_fp_*_spec``). AMD Zen5:
    FLOPs by precision (the only split that CPU exposes; Zen3 / Zen4 have
    none, so no pie). Intel: unweighted FP_ARITH counts summed over widths,
    i.e. retired FP instructions. A measured 0 is an idle job.

    Args:
      jt (Any): ``ColumnarJobTable`` of the job.
      metric_name (str): ``avg_fp64_instr`` or ``avg_fp32_instr``.
      cache (Any | None): Per-job memo dict shared with ``job_arc``.

    Returns:
      float | None: Rate x 1e-9, or None when no family has samples.

    Examples:
      >>> Metrics()._job_cpu_fp_instr_rate(None, "avg_fp64_instr")
    """
    fp64 = metric_name == "avg_fp64_instr"
    arm_ev = (
      arm_fp_dp_spec_event_names() if fp64 else arm_fp_sp_spec_event_names()
    )[0]
    lanes = INTEL_FP_ARITH_DOUBLE_LANES if fp64 else INTEL_FP_ARITH_SINGLE_LANES
    value, _typ = self._pick_cpu_fp_source(
      jt,
      [
        (
          lambda: self.job_arc(
            jt,
            typename=HOST_CPU_HW_TYPE,
            events=[arm_ev],
            conv=1e-9,
            cache=cache,
          ),
          HOST_CPU_HW_TYPE,
          True,
        ),
        (lambda: self._zen5_fp_flops(jt, fp64, cache), HOST_CPU_HW_TYPE, True),
        (
          lambda: self._intel_fp_arith_rate(
            jt, [(ev, 1) for ev, _lanes in lanes], cache
          ),
          HOST_CPU_HW_TYPE,
          True,
        ),
      ],
    )
    return value

  def _job_arc_avg_flops_precision(
    self,
    jt: Any,
    events: Any,
    cache: Any | None = None,
    rows_cache: Any | None = None,
    *,
    grace_scalar_events: Any | None = None,
    fp64: bool | None = None,
  ) -> Any:
    """
    GFLOP/s of one precision (``avg_flops64b`` / ``avg_flops32b``).

    Historical uppercase Intel FP_ARITH on the core PMC types first (ingest
    already applied the lanes), then ``host_cpu_hw``: AMD Zen5 FLOPs and
    lane-weighted lowercase Intel FP_ARITH (``fp64`` picks the precision;
    None skips both), then the retired Grace scalar keys (positive only).

    Args:
      jt (Any): ``ColumnarJobTable`` of the job.
      events (Any): Uppercase Intel FP_ARITH events of the precision.
      cache (Any | None): Per-job memo dict shared with ``job_arc``.
      rows_cache (Any | None): Unused row cache, forwarded to ``job_arc``.
      grace_scalar_events (Any | None): Grace scalar keys of the precision,
        or None.
      fp64 (bool | None): True for FP64, False for FP32, None for the
        historical probes only.

    Returns:
      Any: ``(GFLOP/s, typename)`` or ``(None, None)``.

    Examples:
      >>> Metrics()._job_arc_avg_flops_precision(None, [], fp64=True)
      (None, None)
    """
    for core_typ in core_pmc_types_probe_order():
      v = self.job_arc(
        jt,
        typename=core_typ,
        events=list(events),
        conv=1e-9,
        units="GF",
        cache=cache,
        rows_cache=rows_cache,
      )
      if v is not None and float(v) > 0:
        return v, core_typ
    probes = []
    if fp64 is not None:
      lanes = (
        INTEL_FP_ARITH_DOUBLE_LANES if fp64 else INTEL_FP_ARITH_SINGLE_LANES
      )
      probes += [
        (lambda: self._zen5_fp_flops(jt, fp64, cache), HOST_CPU_HW_TYPE, True),
        (
          lambda: self._intel_fp_arith_rate(jt, lanes, cache),
          HOST_CPU_HW_TYPE,
          True,
        ),
      ]
    for flop_ev in grace_scalar_events or ():
      probes.append(
        (
          lambda ev=flop_ev: self.job_arc(
            jt,
            typename=HOST_CPU_HW_TYPE,
            events=[ev],
            conv=1e-9,
            units="GF",
            cache=cache,
            rows_cache=rows_cache,
          ),
          HOST_CPU_HW_TYPE,
          False,
        )
      )
    return self._pick_cpu_fp_source(jt, probes)

  def _job_arc_avg_flops(
    self,
    jt: Any,
    cache: Any | None = None,
    rows_cache: Any | None = None,
  ) -> Any:
    """
    Total CPU GFLOP/s for ``avg_flops`` and the FLOP-based ratios.

    Historical collectors first (AMD PMC ``fp_ops_retired``, uppercase Intel
    FP_ARITH, SNB/IVB SSE/AVX proxies), then ``host_cpu_hw``: AMD
    ``fp_ops_retired`` (Zen3 / Zen4 / Zen5), lane-weighted lowercase Intel
    FP_ARITH, Grace ``arm_est_flops``; there a positive rate wins over
    another family's 0.

    Args:
      jt (Any): ``ColumnarJobTable`` of the job.
      cache (Any | None): Per-job memo dict shared with ``job_arc``.
      rows_cache (Any | None): Unused row cache, forwarded to ``job_arc``.

    Returns:
      Any: ``(GFLOP/s, typename)`` or ``(None, None)``.

    Examples:
      >>> Metrics()._job_arc_avg_flops(None)
      (None, None)
    """

    def family_rate(fam: CpuFlopFamily, typ: str) -> float | None:
      """
      GFLOP/s of one ``CPU_FLOP_FAMILIES`` family on one type.

      Unweighted families are one ``job_arc`` call over all their events;
      the weighted SSE proxies sum one call per event; the Intel FP_ARITH
      lanes go through ``_intel_fp_arith_rate``; another PMU-gated family
      reads only ``direct_perf_hosts``.

      Args:
        fam (CpuFlopFamily): Family to read.
        typ (str): Type name of the family to probe.

      Returns:
        float | None: GFLOP/s, or None without samples.

      Examples:
        >>> family_rate(fam, "amd_x86_pmc")  # doctest: +SKIP
      """
      if fam.lanes is INTEL_FP_ARITH_ALL_LANES:
        return self._intel_fp_arith_rate(jt, fam.lanes, cache)
      parts = (
        [([ev for ev, _w in fam.lanes], 1.0)]
        if all(w == 1 for _ev, w in fam.lanes)
        else [([ev], w) for ev, w in fam.lanes]
      )
      total = None
      for events, weight in parts:
        part = self.job_arc(
          jt,
          typename=typ,
          events=events,
          conv=1e-9 * weight,
          cache=cache,
          rows_cache=rows_cache,
          hosts=direct_perf_hosts(jt) if fam.pmu_gated else None,
        )
        if part is not None:
          total = part if total is None else total + part
      return total

    hw_probes = []
    for fam in self.CPU_FLOP_FAMILIES:
      if fam.on_zero == "fallback":
        hw_probes += [
          (lambda fam=fam, typ=typ: family_rate(fam, typ), typ, True)
          for typ in fam.types
        ]
        continue
      for typ in fam.types:
        v = family_rate(fam, typ)
        if v is not None and (fam.on_zero == "stop" or v > 0):
          return v, typ
    return self._pick_cpu_fp_source(jt, hw_probes)

  def _job_arc_avg_mbw(
    self,
    jt: Any,
    cache: Any | None = None,
    rows_cache: Any | None = None,
  ) -> Any:
    """
    Memory bandwidth (GB/s) of the first ``mem_bw_families`` family with
    samples: AMD DF beats, Intel IMC DDR plus HBM CAS, ARM IMC CAS, then
    ``host_cpu_hw`` ``arm_dram_bw_bytes``.

    Args:
      jt (Any): ``ColumnarJobTable`` of the job.
      cache (Any | None): Per-job memo dict shared with ``job_arc``.
      rows_cache (Any | None): Unused row cache, forwarded to ``job_arc``.

    Returns:
      Any: ``(GB/s, typename)`` or ``(None, None)``.

    Examples:
      >>> Metrics()._job_arc_avg_mbw(None)
      (None, None)
    """

    def first_rate(typ: str, tries: Any) -> float | None:
      """
      GB/s of the first try with samples on one type.

      Args:
        typ (str): Type name to probe.
        tries (Any): ``(events, GiB per count)`` pairs in order.

      Returns:
        float | None: GB/s, or None when no try has samples.

      Examples:
        >>> first_rate("arm_aarch64_imc", ())  # doctest: +SKIP
      """
      for events, conv in tries:
        v = self.job_arc(
          jt,
          typename=typ,
          events=list(events),
          conv=conv,
          cache=cache,
          rows_cache=rows_cache,
        )
        if v is not None:
          return v
      return None

    for fam in self.mem_bw_families():
      for typ in fam.types:
        v = first_rate(typ, fam.tries)
        if fam.hbm_tries:
          v = combine_cas_bw_scalars(v, first_rate(typ, fam.hbm_tries))
        if v is not None:
          return v, typ
    return None, None

  def _job_arc_avg_sharedfs_iops(
    self,
    jt: Any,
    cache: Any | None = None,
    rows_cache: Any | None = None,
  ) -> Any:
    """
    Shared filesystem IOPS from Lustre llite, NFS, and BeeGFS operation counters.

    Returns summed contribution from available sources and a representative
      type.

    Args:
      jt (Any): Jt passed to this helper.
      cache (Any | None): One of ``Any``, ``None``.
      rows_cache (Any | None): One of ``Any``, ``None``.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> Metrics()._job_arc_avg_sharedfs_iops(
      ...   None, None, None
      ... )  # doctest: +SKIP
    """
    total = 0.0
    used = []
    llite = self.job_arc(
      jt,
      typename=LUSTRE_LLITE_TYPE,
      events=list(LLITE_METADATA_IOPS_EVENTS),
      conv=1,
      units="iops",
      cache=cache,
      rows_cache=rows_cache,
    )
    if llite is not None:
      total += llite
      used.append("llite")
    nfs = self.job_arc(
      jt,
      typename="nfs",
      events=["READ_ops", "WRITE_ops"],
      conv=1,
      units="iops",
      cache=cache,
      rows_cache=rows_cache,
    )
    if nfs is not None:
      total += nfs
      used.append("nfs")
    beegfs = self.job_arc(
      jt,
      typename="beegfs_client",
      events=list(BEEGFS_METADATA_IOPS_EVENTS),
      conv=1,
      units="iops",
      cache=cache,
      rows_cache=rows_cache,
    )
    if beegfs is not None:
      total += beegfs
      used.append("beegfs")
    if not used:
      return None, None
    return total, used[0]

  def _job_arc_avg_sharedfs_bw(
    self,
    jt: Any,
    cache: Any | None = None,
    rows_cache: Any | None = None,
  ) -> Any:
    """
    Shared filesystem bandwidth from Lustre llite, NFS, and BeeGFS byte counters.

    Returns summed contribution from available sources and a representative
      type.

    Args:
      jt (Any): Jt passed to this helper.
      cache (Any | None): One of ``Any``, ``None``.
      rows_cache (Any | None): One of ``Any``, ``None``.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> Metrics()._job_arc_avg_sharedfs_bw(None, None, None)  # doctest: +SKIP
    """
    conv = 1.0 / (1024 * 1024)
    total = 0.0
    used = []
    llite = self.job_arc(
      jt,
      typename=LUSTRE_LLITE_TYPE,
      events=["vfs_read_bytes", "vfs_write_bytes"],
      conv=conv,
      units="MB/s",
      cache=cache,
      rows_cache=rows_cache,
    )
    if llite is not None:
      total += llite
      used.append("llite")
    nfs = self.job_arc(
      jt,
      typename="nfs",
      events=[
        "normal_read",
        "normal_write",
        "direct_read",
        "direct_write",
        "server_read",
        "server_write",
      ],
      conv=conv,
      units="MB/s",
      cache=cache,
      rows_cache=rows_cache,
    )
    if nfs is not None:
      total += nfs
      used.append("nfs")
    beegfs = self.job_arc(
      jt,
      typename="beegfs_client",
      events=["vfs_read_bytes", "vfs_write_bytes"],
      conv=conv,
      units="MB/s",
      cache=cache,
      rows_cache=rows_cache,
    )
    if beegfs is not None:
      total += beegfs
      used.append("beegfs")
    if not used:
      return None, None
    return total, used[0]

  def _job_arc_avg_ibbw(
    self,
    jt: Any,
    cache: Any | None = None,
    rows_cache: Any | None = None,
  ) -> Any:
    """
    Fabric bandwidth from IB/OPA, with Ethernet fallback when unavailable.

    Args:
      jt (Any): Jt passed to this helper.
      cache (Any | None): One of ``Any``, ``None``.
      rows_cache (Any | None): One of ``Any``, ``None``.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> Metrics()._job_arc_avg_ibbw(None, None, None)  # doctest: +SKIP
    """
    v = self.job_arc(
      jt,
      typename=HOST_IB_TYPE,
      events=["port_xmit_data", "port_rcv_data"],
      conv=1.0 / (1024 * 1024),
      units="MB/s",
      cache=cache,
      rows_cache=rows_cache,
      nonnegative_rate=True,
    )
    if v is not None:
      return v, HOST_IB_TYPE
    v = self.job_arc(
      jt,
      typename=HOST_OPA_TYPE,
      events=["port_xmit_data", "port_rcv_data"],
      conv=OPA_DATA_BYTES_PER_COUNT / (1024 * 1024),
      units="MB/s",
      cache=cache,
      rows_cache=rows_cache,
      nonnegative_rate=True,
    )
    if v is not None:
      return v, HOST_OPA_TYPE
    v = self.job_arc(
      jt,
      typename="net",
      events=["rx_bytes", "tx_bytes"],
      conv=1.0 / (1024 * 1024),
      units="MB/s",
      cache=cache,
      rows_cache=rows_cache,
      nonnegative_rate=True,
    )
    if v is not None:
      return v, "net"
    return None, None

  # Compute metric
  def compute_metrics(self, job: Any) -> Any:
    """
    Compute metrics for one job; return dict with rows (metrics_data-shaped.

      dicts) and distinct_time_count.

    distinct_time_count is the sum over hosts of COUNT(DISTINCT time) in
    jid_table._host_data_qs() for this job (not the global distinct time count).

    Args:
      job (Any): Job record (Django ``job_data`` or job-like mapping).

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> Metrics().compute_metrics(None)  # doctest: +SKIP
    """
    results = []

    telemetry_first_time = getattr(job, "telemetry_first_time", None)
    telemetry_last_time = getattr(job, "telemetry_last_time", None)
    if telemetry_first_time is None and telemetry_last_time is None:
      telemetry_first_time, telemetry_last_time = (
        _in_window_telemetry_bounds_for_job(job)
      )

    # Job-scoped host_data via ORM (no temp table)
    with open_job_table(job) as jt:
      simple_metric_cache = {}
      host_data_rows_cache = {}

      # Persist Sample Count from jid_table (see return path / _JobForMetrics),
      # never from stubbed get_live_distinct_time_count_for_jid (probe off → 0).
      distinct_time_count = 0
      job_view = None
      # The parent persists the schema with the metric rows (``job`` is often
      # a scheduler candidate ref, not a model, so it cannot ``save()``).
      sch = getattr(jt, "schema", None) or {}
      schema_json = dict(sch) if isinstance(sch, dict) else {}

      if not jt.has_host_data():
        # Still persist schema + job-detail GPU/FSIO aggregates (ORM paths) for API.
        gpu_active, gpu_max, gpu_mean, gpu_count = gpu_summary_tuple(jt)
        detail_values = (gpu_active, gpu_max, gpu_mean, gpu_count)
        for i, (metric_name, row_type, units) in enumerate(
          _GPU_JOB_DETAIL_CATALOG
        ):
          val = detail_values[i]
          if val is None:
            results.append(
              {
                "jid": job,
                "type": row_type,
                "metric": metric_name,
                "units": units,
                "value": None,
                "no_data_reason": NO_GPU_AGGREGATE_TELEMETRY,
              }
            )
          else:
            store_val = (
              float(int(val))
              if metric_name in ("detail_gpu_active", "detail_gpu_count")
              else float(val)
            )
            results.append(
              {
                "jid": job,
                "type": row_type,
                "metric": metric_name,
                "units": units,
                "value": store_val,
                "no_data_reason": None,
              }
            )
        avg_g_val = gpu_mean
        if avg_g_val is None:
          results.append(
            {
              "jid": job,
              "type": "gpu",
              "metric": "avg_gpuutil",
              "units": "%",
              "value": None,
              "no_data_reason": _COMPLEX_NO_DATA_REASONS["avg_gpuutil"],
            }
          )
        else:
          results.append(
            {
              "jid": job,
              "type": "gpu",
              "metric": "avg_gpuutil",
              "units": "%",
              "value": float(avg_g_val),
              "no_data_reason": None,
            }
          )
        for row in compute_job_detail_fsio_metric_rows(jt):
          results.append({"jid": job, **row})
        done_metrics = (
          _coerced_metric_name_set(m for m, _, _ in _GPU_JOB_DETAIL_CATALOG)
          | _coerced_metric_name_set(["avg_gpuutil"])
          | _coerced_metric_name_set(m for m, _, _ in fsio_job_detail_catalog())
        )
        for entry in job_metrics_catalog_entries():
          catalog_metric = _coerce_metrics_identity_str(entry["metric"])
          if catalog_metric in done_metrics:
            continue
          results.append(
            {
              "jid": job,
              "type": _coerce_metrics_identity_str(entry["type"]),
              "metric": catalog_metric,
              "units": _coerce_metrics_identity_str(entry["units"]),
              "value": None,
              "no_data_reason": NO_TIME_SERIES_MSG,
            }
          )
        return {
          "rows": _sanitize_metrics_compute_rows(results),
          "distinct_time_count": distinct_time_count,
          "telemetry_first_time": telemetry_first_time,
          "telemetry_last_time": telemetry_last_time,
          "host_data_schema": schema_json,
        }

      for metric_name, metric_obj in self.simple_metrics_list.items():
        # Metrics that read only their own type(s) report a type missing from
        # the schema as "collector not found"; vendor cascades do not.
        reason_types = reason_events = None
        check_schema = False
        jt.sentinel_sink.clear()
        if metric_name == "avg_cpuusage":
          value = self._job_avg_cpuusage_allocated(
            jt,
            job,
            cache=simple_metric_cache,
            rows_cache=host_data_rows_cache,
          )
          row_type = metric_obj["typename"]
        elif metric_name == "avg_flops":
          value, flops_typename = self._job_arc_avg_flops(
            jt,
            cache=simple_metric_cache,
            rows_cache=host_data_rows_cache,
          )
          row_type = flops_typename or metric_obj["typename"]
          contended = (
            [q for q in jt.sentinel_sink if q.pmu_contended]
            if value is None
            else []
          )
          if contended:
            # PMU_CONTENDED made the total None: its reason wins over the
            # precision lanes' DISABLED folds (cpu_counter_mode reduced) and
            # names the type that read it.
            jt.sentinel_sink[:] = contended
            reason_types = [
              *dict.fromkeys(q.typename for q in contended),
              *type_probe_names(row_type),
            ]
        elif metric_name in ("avg_flops64b", "avg_flops32b"):
          fp64 = metric_name == "avg_flops64b"
          value, flops_typename = self._job_arc_avg_flops_precision(
            jt,
            metric_obj["events"],
            cache=simple_metric_cache,
            rows_cache=host_data_rows_cache,
            grace_scalar_events=(
              grace_fp_scalar_double_event_names()
              if fp64
              else grace_fp_scalar_single_event_names()
            ),
            fp64=fp64,
          )
          row_type = flops_typename or metric_obj["typename"]
          # The host_cpu_hw keys the precision probes read explain a gap too.
          reason_types = [*type_probe_names(row_type), HOST_CPU_HW_TYPE]
          reason_events = [
            *metric_obj["events"],
            *(
              ev
              for ev, _lanes in (
                INTEL_FP_ARITH_DOUBLE_LANES
                if fp64
                else INTEL_FP_ARITH_SINGLE_LANES
              )
            ),
            AMD_FP_DP_OPS,
            FP_OPS_RETIRED,
          ]
        elif metric_name == "avg_mbw":
          value, mbw_typename = self._job_arc_avg_mbw(
            jt,
            cache=simple_metric_cache,
            rows_cache=host_data_rows_cache,
          )
          row_type = mbw_typename or metric_obj["typename"]
        elif metric_name == "avg_sharedfs_iops":
          value, fs_typename = self._job_arc_avg_sharedfs_iops(
            jt,
            cache=simple_metric_cache,
            rows_cache=host_data_rows_cache,
          )
          row_type = fs_typename or metric_obj["typename"]
        elif metric_name == "avg_sharedfs_bw":
          value, fs_typename = self._job_arc_avg_sharedfs_bw(
            jt,
            cache=simple_metric_cache,
            rows_cache=host_data_rows_cache,
          )
          row_type = fs_typename or metric_obj["typename"]
        elif metric_name == "avg_ibbw":
          value, fabric_typename = self._job_arc_avg_ibbw(
            jt,
            cache=simple_metric_cache,
            rows_cache=host_data_rows_cache,
          )
          row_type = fabric_typename or metric_obj["typename"]
        elif metric_name == "avg_fabric_mb_per_gflops":
          gf, flops_typename = self._job_arc_avg_flops(
            jt,
            cache=simple_metric_cache,
            rows_cache=host_data_rows_cache,
          )
          fb, fabric_typename = self._job_arc_avg_ibbw(
            jt,
            cache=simple_metric_cache,
            rows_cache=host_data_rows_cache,
          )
          if (
            gf is not None
            and fb is not None
            and float(gf) > 0
            and float(fb) >= 0
          ):
            value = float(fb) / float(gf)
            row_type = (
              fabric_typename or flops_typename or metric_obj["typename"]
            )
          else:
            value = None
            row_type = (
              fabric_typename or flops_typename or metric_obj["typename"]
            )
        elif metric_name in _GPU_PERCENT_GAUGE_SOURCES:
          metric_event, gauge_types = _GPU_PERCENT_GAUGE_SOURCES[metric_name]
          value = None
          row_type = gauge_types[0]
          reason_types = [t for gt in gauge_types for t in type_probe_names(gt)]
          check_schema = True
          for gt in gauge_types:
            v = self.job_value_mean(
              jt,
              typename=gt,
              events=[metric_event],
              conv=1.0,
              cache=simple_metric_cache,
              rows_cache=host_data_rows_cache,
              reject_dcgm_blank=True,
            )
            # Accept mean 0 when samples exist (idle ≠ missing telemetry).
            if v is not None:
              value = float(v)
              row_type = gt
              break
        elif metric_name == "avg_gpu_mem_bw_gbps":
          value = None
          row_type = "nvidia_gpu"
          reason_types, check_schema = _GPU_VALUE_REASON_TYPES, True
          for gt in ("nvidia_gpu", "amd_gpu"):
            v = self.job_value_mean(
              jt,
              typename=gt,
              events=["gpu_mem_bw_bytes_rate"],
              conv=1.0 / 1e9,
              cache=simple_metric_cache,
              rows_cache=host_data_rows_cache,
              reject_dcgm_blank=True,
              max_sane=_MAX_SANE_GPU_LINK_GBPS,
            )
            if v is not None:
              value = float(v)
              row_type = gt
              break
        elif metric_name == "avg_fabric_mb_per_avg_tensor":
          fb, fabric_typename = self._job_arc_avg_ibbw(
            jt,
            cache=simple_metric_cache,
            rows_cache=host_data_rows_cache,
          )
          ts = self.job_value_mean(
            jt,
            typename="nvidia_gpu",
            events=["tensor_active"],
            conv=1.0,
            cache=simple_metric_cache,
            rows_cache=host_data_rows_cache,
            reject_dcgm_blank=True,
          )
          if ts is None:
            ts = self.job_value_mean(
              jt,
              typename="amd_gpu",
              events=["tensor_active"],
              conv=1.0,
              cache=simple_metric_cache,
              rows_cache=host_data_rows_cache,
              reject_dcgm_blank=True,
            )
          if (
            fb is not None
            and ts is not None
            and float(ts) > 1e-6
            and float(fb) >= 0
          ):
            value = float(fb) / (float(ts) / 100.0)
            row_type = fabric_typename or metric_obj["typename"]
          else:
            value = None
            row_type = fabric_typename or metric_obj["typename"]
        elif metric_name in ("avg_fp64_instr", "avg_fp32_instr"):
          value = self._job_cpu_fp_instr_rate(
            jt, metric_name, cache=simple_metric_cache
          )
          row_type = metric_obj["typename"]
          check_schema = True
        elif metric_name in ("avg_pmu_running_pct", "avg_pmu_outside_pct"):
          value = self._job_pmu_sharing_pct(
            jt, metric_name, cache=simple_metric_cache
          )
          row_type = metric_obj["typename"]
          check_schema = True
        else:
          value = self.job_arc(
            jt,
            cache=simple_metric_cache,
            rows_cache=host_data_rows_cache,
            hosts=direct_perf_hosts(jt)
            if metric_name in _DIRECT_PERF_GATED_EVENTS
            else None,
            **metric_obj,
          )
          row_type = metric_obj["typename"]
          check_schema = True
        if (
          value is None
          and metric_name in _DIRECT_PERF_GATED_EVENTS
          and not direct_perf_hosts(jt)
          and set(_DIRECT_PERF_GATED_EVENTS[metric_name])
          & set((jt.schema or {}).get(HOST_CPU_HW_TYPE) or ())
        ):
          value = NoValue.NOT_MEASURED_BY_MONITOR_BUILD

        results.append(
          {
            "jid": job,
            "type": row_type,
            "metric": metric_name,
            "units": metric_obj["units"],
            "value": value,
            **_metric_reason_fields(
              jt,
              value,
              reason_types or type_probe_names(row_type),
              reason_events
              or _flatten_event_names_for_host_data_query(
                metric_obj["events"], typ=row_type
              ),
              NO_SIMPLE_SAMPLES_MSG,
              check_schema,
            ),
          }
        )

      gpu_active, gpu_max, gpu_mean, gpu_count = gpu_summary_tuple(jt)
      detail_values = (gpu_active, gpu_max, gpu_mean, gpu_count)
      for i, (metric_name, row_type, units) in enumerate(
        _GPU_JOB_DETAIL_CATALOG
      ):
        val = detail_values[i]
        if val is None:
          results.append(
            {
              "jid": job,
              "type": row_type,
              "metric": metric_name,
              "units": units,
              "value": None,
              "no_data_reason": NO_GPU_AGGREGATE_TELEMETRY,
            }
          )
        else:
          if metric_name in ("detail_gpu_active", "detail_gpu_count"):
            store_val = float(int(val))
          else:
            store_val = float(val)
          results.append(
            {
              "jid": job,
              "type": row_type,
              "metric": metric_name,
              "units": units,
              "value": store_val,
              "no_data_reason": None,
            }
          )
      avg_g_val = gpu_mean
      if avg_g_val is None:
        results.append(
          {
            "jid": job,
            "type": "gpu",
            "metric": "avg_gpuutil",
            "units": "%",
            "value": None,
            "no_data_reason": _COMPLEX_NO_DATA_REASONS["avg_gpuutil"],
          }
        )
      else:
        results.append(
          {
            "jid": job,
            "type": "gpu",
            "metric": "avg_gpuutil",
            "units": "%",
            "value": float(avg_g_val),
            "no_data_reason": None,
          }
        )

      for row in compute_job_detail_fsio_metric_rows(jt):
        results.append({"jid": job, **row})

      if self.complex_metrics_list:
        with phase_profile.phase("frame_build"):
          job_view = jt.metrics_view()
        distinct_time_count = int(job_view.per_host_distinct_time_sum)
      else:
        distinct_time_count = int(jt.distinct_time_count())
      u = utils(job_view) if job_view is not None else None
      simple_values = {r["metric"]: r["value"] for r in results}
      efficiency_memo: dict[str, Any] = {}

      for metric_name in self.complex_metrics_list:
        jt.sentinel_sink.clear()
        if metric_name in _POWER_EFFICIENCY_METRICS:
          value = _power_efficiency_value(
            jt, metric_name, simple_values, efficiency_memo
          )
          typename, units = _COMPLEX_PLACEHOLDER_TYPE_UNITS[metric_name]
        elif metric_name == "max_node_power_est_w":
          value = max_node_power_est_w(jt)
          typename, units = "job", "W"
        elif metric_name == "avg_node_power_est_w":
          value = mean_node_power_est_w(jt)
          typename, units = "job", "W"
        elif metric_name == "job_cpu_gpu_watt_hours":
          value = job_cpu_gpu_watt_hours(jt)
          typename, units = "job", "Wh"
        else:
          value, typename, units = getattr(
            sys.modules[__name__], metric_name
          )().compute_metric(u)

        if value is None:
          results.append(
            {
              "jid": job,
              "type": typename,
              "metric": metric_name,
              "units": units,
              "value": None,
              **_metric_reason_fields(
                jt,
                None,
                type_probe_names(typename),
                None,
                _COMPLEX_NO_DATA_REASONS.get(
                  metric_name, "Insufficient data to compute this metric"
                ),
                False,
              ),
            }
          )
        else:
          results.append(
            {
              "jid": job,
              "type": typename,
              "metric": metric_name,
              "units": units,
              "value": value,
              "no_data_reason": None,
            }
          )

    return {
      "rows": _sanitize_metrics_compute_rows(results),
      "distinct_time_count": distinct_time_count,
      "telemetry_first_time": telemetry_first_time,
      "telemetry_last_time": telemetry_last_time,
      "host_data_schema": schema_json,
    }


def job_metrics_catalog_entries() -> Any:
  """
  Ordered catalog of every job-level metric for UI and completeness checks.

  Short labels for the Job detail table are defined in the SPA
  ``hpcperfstats/site/frontend/src/utils/jobMetricDisplayLabels.ts``.

  Returns:
    Any: Open return polymorphism from ``job_metrics_catalog_entries``:
    concrete type depends on inputs and branch (mapping, scalar, handle, or
    ``None``-like empty).

  Raises:
    RuntimeError: Raised when ``job_metrics_catalog_entries`` hits a
    ``RuntimeError`` failure path.

  Examples:
    >>> job_metrics_catalog_entries()  # doctest: +SKIP
  """
  m = Metrics()
  missing = set(m.complex_metrics_list) - set(_COMPLEX_PLACEHOLDER_TYPE_UNITS)
  if missing:
    raise RuntimeError(
      "complex_metrics_list keys missing from _COMPLEX_PLACEHOLDER_TYPE_UNITS: "
      + ", ".join(sorted(missing))
    )
  out = []
  for metric, spec in m.simple_metrics_list.items():
    out.append(
      {
        "type": _coerce_metrics_identity_str(spec["typename"]),
        "metric": _coerce_metrics_identity_str(metric),
        "units": _coerce_metrics_identity_str(spec["units"]),
      }
    )
  for name in m.complex_metrics_list:
    t, u = _COMPLEX_PLACEHOLDER_TYPE_UNITS[name]
    out.append(
      {
        "type": _coerce_metrics_identity_str(t),
        "metric": _coerce_metrics_identity_str(name),
        "units": _coerce_metrics_identity_str(u),
      }
    )
  for metric, t, u in _GPU_JOB_DETAIL_CATALOG:
    out.append(
      {
        "type": _coerce_metrics_identity_str(t),
        "metric": _coerce_metrics_identity_str(metric),
        "units": _coerce_metrics_identity_str(u),
      }
    )
  agt, agu = _COMPLEX_PLACEHOLDER_TYPE_UNITS["avg_gpuutil"]
  out.append(
    {
      "type": _coerce_metrics_identity_str(agt),
      "metric": _coerce_metrics_identity_str("avg_gpuutil"),
      "units": _coerce_metrics_identity_str(agu),
    }
  )
  for metric, t, u in fsio_job_detail_catalog():
    out.append(
      {
        "type": _coerce_metrics_identity_str(t),
        "metric": _coerce_metrics_identity_str(metric),
        "units": _coerce_metrics_identity_str(u),
      }
    )
  return out


def expected_job_metric_row_count() -> Any:
  """
  Expected job metric row count.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> expected_job_metric_row_count()  # doctest: +SKIP
  """
  return len(job_metrics_catalog_entries())


# Counter-coverage diagnostics (PMU sharing on Grace and x86 host_cpu_hw):
# computed and persisted for every job, shown to staff only (user decision
# 2026-11-14) because a node service (Horizon GB200 GPU power service) keeps
# them high on every job and researchers would misread them.
STAFF_ONLY_JOB_METRICS: frozenset[str] = frozenset(
  {"avg_pmu_running_pct", "avg_pmu_outside_pct"}
)


def filter_staff_only_job_metrics(
  rows: list[dict[str, Any]], is_staff: bool
) -> list[dict[str, Any]]:
  """
  Apply the Job Detail audience split to metric rows, per request.

  Used by every user-facing metrics surface (Job Detail ``metrics_list``,
  Extended Search metric options). Staff get every row with its full
  ``no_data_reason`` (sentinel causes, ``-1`` and "estimated" notes
  included). Researchers lose the ``STAFF_ONLY_JOB_METRICS`` rows, and a
  reason is kept only when its ``no_data_codes`` are researcher-visible
  (counter not present, disabled by configuration, collector not found),
  without the staff note on the monitor setting; every other reason becomes
  None, which the SPA shows as "Data not available.". The internal
  ``no_data_codes`` never leave this function, and the input rows are not
  modified, so nothing collapsed is cached or persisted.

  Args:
    rows (list[dict[str, Any]]): Metric rows that carry a ``metric`` key
      (catalog entries or ``build_job_metrics_display_list`` rows with
      ``no_data_reason`` / ``no_data_codes``).
    is_staff (bool): True when the viewing session is staff.

  Returns:
    list[dict[str, Any]]: New row dicts, order preserved.

  Examples:
    >>> rows = [{"metric": "avg_flops"}, {"metric": "avg_pmu_outside_pct"}]
    >>> [r["metric"] for r in filter_staff_only_job_metrics(rows, False)]
    ['avg_flops']
    >>> len(filter_staff_only_job_metrics(rows, True))
    2
    >>> row = {
    ...   "metric": "avg_ibbw",
    ...   "no_data_reason": "host_ib: PMU busy (1/1 hosts)",
    ...   "no_data_codes": {"codes": {"-5": 1}},
    ... }
    >>> filter_staff_only_job_metrics([row], False)[0]["no_data_reason"]
    >>> filter_staff_only_job_metrics([row], True)[0]["no_data_reason"]
    'host_ib: PMU busy (1/1 hosts)'
  """
  out = []
  for r in rows:
    if not is_staff and r.get("metric") in STAFF_ONLY_JOB_METRICS:
      continue
    row = {k: v for k, v in r.items() if k != "no_data_codes"}
    if not is_staff and row.get("no_data_reason") is not None:
      row["no_data_reason"] = (
        researcher_reason(row["no_data_reason"])
        if researcher_visible(r.get("no_data_codes"))
        else None
      )
    out.append(row)
  return out


def build_job_metrics_display_list(job: Any) -> Any:
  """
  API: full metrics_list with a row per catalog metric (value or
  no_data_reason), carrying the internal ``no_data_codes`` that
  :func:`filter_staff_only_job_metrics` reads and drops.

  Args:
    job (Any): Job record (Django ``job_data`` or job-like mapping).

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> build_job_metrics_display_list(None)  # doctest: +SKIP
  """
  by_metric = {
    _coerce_metrics_identity_str(o.metric): o
    for o in job.metrics_data_set.all()
  }
  out = []
  for spec in job_metrics_catalog_entries():
    row = by_metric.get(_coerce_metrics_identity_str(spec["metric"]))
    if row is None:
      out.append(
        {
          "type": spec["type"],
          "metric": spec["metric"],
          "units": spec["units"],
          "value": None,
          "no_data_reason": METRIC_NOT_COMPUTED_YET,
        }
      )
    else:
      out.append(
        {
          "type": _coerce_metrics_identity_str(row.type),
          "metric": _coerce_metrics_identity_str(row.metric),
          "units": _coerce_metrics_identity_str(row.units),
          "value": row.value,
          "no_data_reason": row.no_data_reason,
          "no_data_codes": row.no_data_codes,
        }
      )

  # Job detail UI tiers: valued metrics, then error/Insufficient, then not-computed last.
  def _display_tier(row: Any) -> Any:
    """
    Internal helper to handle display tier.

    Args:
      row (Any): Value to inspect (typically a numeric scalar).

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> _display_tier(None)  # doctest: +SKIP
    """
    if row.get("value") is not None:
      return 0
    if row.get("no_data_reason") == METRIC_NOT_COMPUTED_YET:
      return 2
    return 1

  out.sort(key=_display_tier)
  # Hide duplicate avg_gpuutil when it equals detail_gpu_util_mean (same persist path).
  mean_row = next(
    (r for r in out if r.get("metric") == "detail_gpu_util_mean"),
    None,
  )
  if mean_row is not None and mean_row.get("value") is not None:
    try:
      mean_v = float(mean_row["value"])
    except TypeError, ValueError:
      mean_v = None
    if mean_v is not None:
      filtered = []
      for r in out:
        if r.get("metric") != "avg_gpuutil" or r.get("value") is None:
          filtered.append(r)
          continue
        try:
          if abs(float(r["value"]) - mean_v) < 1e-9:
            continue
        except TypeError, ValueError:
          pass
        filtered.append(r)
      out = filtered
  return out


def _gate_failure_catalog_already_clean(jid: Any) -> Any:
  """
  True when jid already has a full insufficient gate-failure catalog and no.

    artifacts.

  Args:
    jid (Any): Jid passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _gate_failure_catalog_already_clean(None)  # doctest: +SKIP
  """
  expected = expected_job_metric_row_count()
  qs = metrics_data.objects.filter(jid_id=jid)
  if qs.count() != expected:
    return False
  if qs.filter(value__isnull=False).exists():
    return False
  if qs.exclude(
    no_data_reason=INSUFFICIENT_DATA_FOR_METRICS_PROCESSING
  ).exists():
    return False
  from hpcperfstats.site.lib.machine.models import (
    job_detail_artifact,
    job_plot_artifact,
  )

  if job_plot_artifact.objects.filter(jid_id=jid).exists():
    return False
  return not job_detail_artifact.objects.filter(jid_id=jid).exists()


def persist_window_coverage_gate_failure(
  jid: Any,
  *,
  telemetry_first_time: Any | None = None,
  telemetry_last_time: Any | None = None,
  distinct_time_count: Any | None = None,
) -> Any:
  """
  Remove stale metrics/plots and persist full catalog with gate-failure reason.

  Skips (returns False) when the catalog is already clean or when any metric
  row holds a value. The metric rows, plot artifacts and detail artifacts are
  replaced in one transaction; caches are invalidated after it commits.

  Returns True when a write occurred; False when idempotent skip or invalid jid.

  Args:
    jid (Any): Jid passed to this helper.
    telemetry_first_time (Any | None): One of ``Any``, ``None``.
    telemetry_last_time (Any | None): One of ``Any``, ``None``.
    distinct_time_count (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> persist_window_coverage_gate_failure("  ")
    False
    >>> persist_window_coverage_gate_failure("1234567")  # doctest: +SKIP
    True
  """
  jid = str(jid or "").strip()
  if not jid:
    return False
  # Readiness looked at the late data that dirtied the job and still found
  # the window uncovered; without this the stamp would be listed forever.
  job_data.objects.filter(pk=jid, metrics_dirty_at__isnull=False).update(
    metrics_dirty_at=None
  )
  if _gate_failure_catalog_already_clean(jid):
    return False
  # Never replace computed values with placeholders: a later recheck of a
  # job that was computed (rerun, catch-up) keeps its metrics.
  if metrics_data.objects.filter(jid_id=jid, value__isnull=False).exists():
    return False

  from hpcperfstats.site.lib.machine.cache_utils import (
    invalidate_jid_derived_cache_keys,
    invalidate_job_plot_cache_keys_for_jids,
  )
  from hpcperfstats.site.lib.machine.job_plot_artifacts import (
    get_live_distinct_time_count_for_jid,
  )
  from hpcperfstats.site.lib.machine.models import (
    job_detail_artifact,
    job_plot_artifact,
  )

  if distinct_time_count is None:
    distinct_time_count = get_live_distinct_time_count_for_jid(jid)

  job_obj = job_data.objects.filter(pk=jid).first()
  job_ref = job_obj if job_obj is not None else jid
  rows = [
    {
      "jid": job_ref,
      "type": entry["type"],
      "metric": entry["metric"],
      "units": entry["units"],
      "value": None,
      "no_data_reason": INSUFFICIENT_DATA_FOR_METRICS_PROCESSING,
    }
    for entry in job_metrics_catalog_entries()
  ]
  # One transaction: a crash cannot leave the job with no metric rows, and
  # removing its artifacts leaves the catalog "clean" so rechecks stop here.
  with transaction.atomic():
    metrics_data.objects.filter(jid_id=jid).delete()
    job_plot_artifact.objects.filter(jid_id=jid).delete()
    job_detail_artifact.objects.filter(jid_id=jid).delete()
    _persist_metrics_batch(
      rows,
      distinct_time_count,
      telemetry_first_time=telemetry_first_time,
      telemetry_last_time=telemetry_last_time,
    )
  invalidate_job_plot_cache_keys_for_jids([jid])
  invalidate_jid_derived_cache_keys([jid])
  return True


# Complex metrics.


class avg_freq:
  """
  Average CPU frequency (GHz) from PMC.

  Uses CLOCKS_UNHALTED_CORE/CLOCKS_UNHALTED_REF when present; otherwise
    APERF/MPERF
  with the same nominal reference scaling as Intel (u.freq * APERF/MPERF).
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): U passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> avg_freq().compute_metric(None)  # doctest: +SKIP
    """
    typename = "pmc"
    schema, _stats = u.get_type(typename)
    if schema is None:
      return None, typename, "GHz"
    events = frozenset(_coerce_metrics_identity_str(e) for e in schema.events)
    if "CLOCKS_UNHALTED_CORE" in events and "CLOCKS_UNHALTED_REF" in events:
      num, den = "CLOCKS_UNHALTED_CORE", "CLOCKS_UNHALTED_REF"
    elif "APERF" in events and "MPERF" in events:
      num, den = "APERF", "MPERF"
    else:
      return None, typename, "GHz"
    if u.freq is None:
      return None, typename, "GHz"
    cols = [schema[num].index, schema[den].index]
    per_host = []
    for _hostname, stats in _stats.items():
      (d_num, d_den), _span = _endpoint_deltas(stats, cols)
      if d_den == 0 or not np.isfinite(d_num / d_den):
        continue
      per_host.append(u.freq * d_num / d_den)
    if not per_host:
      return None, typename, "GHz"
    value = float(mean(per_host))
    return value, typename, "GHz"


class avg_ethbw:
  """
  Average Ethernet bandwidth (MB/s) from net rx_bytes/tx_bytes: per host the
  byte delta over that host's own sample span, then the mean over hosts.
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): ``gen.utils.utils`` of the job's metrics view.

    Returns:
      Any: ``(MB/s or None, "net", "MB/s")``.

    Examples:
      >>> avg_ethbw().compute_metric(None)  # doctest: +SKIP
    """
    typename = "net"
    schema, _stats = u.get_type(typename)
    if schema is None or not _schema_has_events(schema, "rx_bytes", "tx_bytes"):
      return None, typename, "MB/s"
    cols = [schema["rx_bytes"].index, schema["tx_bytes"].index]
    per_host = []
    for _hostname, stats in _stats.items():
      deltas, span = _endpoint_deltas(stats, cols)
      b = deltas.sum()
      # Cumulative byte counters should not decrease; negative means reset or bad data.
      if not span > 0 or b < 0 or not np.isfinite(b):
        continue
      per_host.append(b / (span * 1024 * 1024))
    if not per_host:
      return None, typename, "MB/s"
    value = float(mean(per_host))
    if value == 0:
      return None, typename, "MB/s"
    return value, typename, "MB/s"


class avg_gpuutil:
  """
  Average GPU utilization (%) from nvidia_gpu or amd_gpu.
  """

  def _avg_gpuutil_for_event(
    self,
    u: Any,
    typename: Any,
    event_name: Any,
  ) -> Any:
    """
    Mean utilization (%) for one ``typename`` / ``event_name``, or None if.

      unusable.

    Args:
      u (Any): U passed to this helper.
      typename (Any): Typename passed to this helper.
      event_name (Any): Event name passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> avg_gpuutil()._avg_gpuutil_for_event(
      ...   None, None, None
      ... )  # doctest: +SKIP
    """
    schema, _stats = u.get_type(typename)
    if schema is None or event_name not in schema.events:
      return None
    ui = schema[event_name].index
    per_host = []
    for _hostname, stats in _stats.items():
      window = nan_out_dcgm_numeric_blanks(stats[1:-1, ui])
      finite = window[np.isfinite(window)]
      if finite.size == 0:
        continue
      per_host.append(float(mean(finite)))
    if not per_host:
      return None
    value = float(mean(per_host))
    if value == 0:
      return None
    return value, typename, "%"

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): U passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> avg_gpuutil().compute_metric(None)  # doctest: +SKIP
    """
    for typename, events in (
      ("nvidia_gpu", ("gpu_util", "utilization")),
      ("amd_gpu", ("gpu_util",)),
      ("intel_gpu", ("gpu_util", "utilization")),
    ):
      for event_name in events:
        r = self._avg_gpuutil_for_event(u, typename, event_name)
        if r is not None:
          return r
    return None, "gpu", "%"


class avg_packetsize:
  """
  Average packet size (MB) from host_ib or opa port xmit/rcv data and packets.

  host_ib packets come from ``_host_ib_packet_indices`` (sysfs, then MAD) and
  its ``port_*_data`` words become bytes via ``_IB_DATA_BYTES_PER_WORD``.
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): U passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> avg_packetsize().compute_metric(None)  # doctest: +SKIP
    """
    ib_schema, ib_stats = u.get_type(HOST_IB_TYPE)
    ib_pkts = _host_ib_packet_indices(ib_schema)
    if ib_pkts is not None and _schema_has_events(
      ib_schema, "port_xmit_data", "port_rcv_data"
    ):
      typename = HOST_IB_TYPE
      schema, _stats = ib_schema, ib_stats
      tx, rx = ib_pkts
      tb, rb = (
        schema["port_xmit_data"].index,
        schema["port_rcv_data"].index,
      )
      conv2mb = 1024 * 1024 / _IB_DATA_BYTES_PER_WORD
    else:
      opa_schema, opa_stats, opa_typename = resolve_get_type(
        u, (HOST_OPA_TYPE,)
      )
      opa_events = (
        "port_xmit_pkts",
        "port_rcv_pkts",
        "port_xmit_data",
        "port_rcv_data",
      )
      if opa_schema is not None and _schema_has_events_for_type(
        opa_schema, HOST_OPA_TYPE, *opa_events
      ):
        typename = opa_typename or HOST_OPA_TYPE
        schema, _stats = opa_schema, opa_stats
        tx, rx, tb, rb = (
          _schema_event_index(schema, HOST_OPA_TYPE, ev) for ev in opa_events
        )
        conv2mb = 1024 * 1024 / OPA_DATA_BYTES_PER_COUNT
      else:
        net_schema, net_stats, net_typename = resolve_get_type(u, ("net",))
        if net_schema is None or not _schema_has_events(
          net_schema,
          "tx_packets",
          "rx_packets",
          "tx_bytes",
          "rx_bytes",
        ):
          return None, HOST_IB_TYPE, "MB"
        typename = net_typename or "net"
        schema, _stats = net_schema, net_stats
        tx, rx = schema["tx_packets"].index, schema["rx_packets"].index
        tb, rb = schema["tx_bytes"].index, schema["rx_bytes"].index
        conv2mb = 1024 * 1024

    per_host = []
    for _hostname, stats in _stats.items():
      (d_tx, d_rx, d_tb, d_rb), _span = _endpoint_deltas(
        stats, [tx, rx, tb, rb]
      )
      npk = d_tx + d_rx
      size = (d_tb + d_rb) / (npk * conv2mb) if npk else np.nan
      if np.isfinite(size):
        per_host.append(size)
    if not per_host:
      return None, typename, "MB"
    value = float(mean(per_host))
    return value, typename, "MB"


# Fabric peak above this is treated as bad telemetry (bytes/s mislabeled as MB/s).
_MAX_FABRIC_BW_SANITY_MB_S = 1_000_000.0


class max_fabricbw:
  """
  Maximum fabric bandwidth (MB/s) from host_ib or host_opa port data.

  Uses the same MiB / OPA flit conversions as ``Metrics._job_arc_avg_ibbw``;
  host_ib ``value`` paths first turn ``port_*_data`` words into bytes.
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): U passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> max_fabricbw().compute_metric(None)  # doctest: +SKIP
    """
    value_scale = 1.0
    schema, _stats, typename = resolve_get_type(u, (HOST_IB_TYPE,))
    if schema is not None and _schema_has_events(
      schema, "port_xmit_data", "port_rcv_data"
    ):
      tx, rx = (
        schema["port_xmit_data"].index,
        schema["port_rcv_data"].index,
      )
      conv2mb = 1024 * 1024
      value_scale = _IB_DATA_BYTES_PER_WORD
    else:
      schema, _stats, typename = resolve_get_type(u, (HOST_OPA_TYPE,))
      if schema is not None and _schema_has_events_for_type(
        schema, HOST_OPA_TYPE, "port_xmit_data", "port_rcv_data"
      ):
        tx, rx = (
          _schema_event_index(schema, HOST_OPA_TYPE, ev)
          for ev in ("port_xmit_data", "port_rcv_data")
        )
        conv2mb = 1024 * 1024 / OPA_DATA_BYTES_PER_COUNT
      else:
        schema, _stats, typename = resolve_get_type(u, ("net",))
        if schema is None or not _schema_has_events(
          schema, "tx_bytes", "rx_bytes"
        ):
          return None, HOST_IB_TYPE, "MB/s"
        tx, rx = schema["tx_bytes"].index, schema["rx_bytes"].index
        conv2mb = 1024 * 1024
    cluster_peak = _peak_interval_rate_from_cluster_mean(
      u, typename, [tx, rx], conv2mb, value_scale=value_scale
    )
    if cluster_peak is not None:
      if cluster_peak > _MAX_FABRIC_BW_SANITY_MB_S:
        return None, typename, "MB/s"
      return cluster_peak, typename, "MB/s"
    max_bw = _max_host_rate(_stats, [tx, rx])
    if max_bw is None:
      return None, typename, "MB/s"
    value = max_bw * value_scale / conv2mb
    if value > _MAX_FABRIC_BW_SANITY_MB_S:
      return None, typename, "MB/s"
    return value, typename, "MB/s"


class max_lnetbw:
  """
  Maximum LNET bandwidth (MB/s) from lnet tx_bytes/rx_bytes.
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): U passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> max_lnetbw().compute_metric(None)  # doctest: +SKIP
    """
    typename = "lnet"
    schema, _stats = u.get_type(typename)
    if schema is None or not _schema_has_events(schema, "tx_bytes", "rx_bytes"):
      return None, typename, "MB/s"
    tx, rx = schema["tx_bytes"].index, schema["rx_bytes"].index
    div = 1024 * 1024
    cluster_peak = _peak_interval_rate_from_cluster_mean(
      u, typename, [tx, rx], div
    )
    if cluster_peak is not None:
      return cluster_peak, typename, "MB/s"
    max_bw = _max_host_rate(_stats, [tx, rx])
    if max_bw is None:
      return None, typename, "MB/s"
    value = max_bw / div
    return value, typename, "MB/s"


class max_mds:
  """
  Maximum shared-FS metadata/ops rate from llite, NFS, and BeeGFS counters.
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): U passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> max_mds().compute_metric(None)  # doctest: +SKIP
    """
    max_mds = 0
    typename = LUSTRE_LLITE_TYPE
    schema, _stats, resolved_typ = resolve_get_type(
      u, type_probe_names(typename)
    )
    mds_cols = list(LLITE_METADATA_IOPS_EVENTS)
    if schema is not None and _schema_has_events_for_type(
      schema, resolved_typ or typename, *mds_cols
    ):
      col_idx = [
        _schema_event_index(schema, resolved_typ or typename, c)
        for c in mds_cols
      ]
      cluster_peak = _peak_interval_rate_from_cluster_mean(
        u, resolved_typ or typename, col_idx, 1
      )
      if cluster_peak is not None:
        return cluster_peak, typename, "iops"
      max_mds = max(max_mds, _max_host_rate(_stats, col_idx) or 0)
    nfs_typename = "nfs"
    nfs_schema, nfs_stats = u.get_type(nfs_typename)
    if nfs_schema is not None and all(
      ev in nfs_schema.events for ev in ("READ_ops", "WRITE_ops")
    ):
      tx, rx = nfs_schema["READ_ops"].index, nfs_schema["WRITE_ops"].index
      cluster_peak = _peak_interval_rate_from_cluster_mean(
        u, nfs_typename, [tx, rx], 1
      )
      if cluster_peak is not None:
        max_mds = max(max_mds, cluster_peak)
      max_mds = max(max_mds, _max_host_rate(nfs_stats, [tx, rx]) or 0)
    beegfs_typename = "beegfs_client"
    beegfs_schema, beegfs_stats, beegfs_resolved = resolve_get_type(
      u, type_probe_names(beegfs_typename)
    )
    beegfs_cols = list(BEEGFS_METADATA_IOPS_EVENTS)
    if beegfs_schema is not None and _schema_has_events_for_type(
      beegfs_schema, beegfs_resolved or beegfs_typename, *beegfs_cols
    ):
      col_idx = [
        _schema_event_index(
          beegfs_schema, beegfs_resolved or beegfs_typename, c
        )
        for c in beegfs_cols
      ]
      cluster_peak = _peak_interval_rate_from_cluster_mean(
        u, beegfs_resolved or beegfs_typename, col_idx, 1
      )
      host_peak = _max_host_rate(beegfs_stats, col_idx)
      if cluster_peak is not None or host_peak is not None:
        max_mds = max(max_mds, cluster_peak or 0, host_peak or 0)
        typename = beegfs_typename
    if max_mds == 0:
      return None, typename, "iops"
    value = max_mds
    return value, typename, "iops"


class max_packetrate:
  """
  Maximum packet rate (#/s) from host_ib or opa port xmit/rcv packets.

  host_ib packets come from ``_host_ib_packet_indices`` (sysfs, then MAD).
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): U passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> max_packetrate().compute_metric(None)  # doctest: +SKIP
    """
    ib_schema, ib_stats = u.get_type(HOST_IB_TYPE)
    ib_pkts = _host_ib_packet_indices(ib_schema)
    if ib_pkts is not None:
      typename = HOST_IB_TYPE
      _stats = ib_stats
      tx, rx = ib_pkts
    else:
      opa_schema, opa_stats = u.get_type("opa")
      if opa_schema is not None and _schema_has_events_for_type(
        opa_schema, HOST_OPA_TYPE, "port_xmit_pkts", "port_rcv_pkts"
      ):
        typename = "opa"
        schema, _stats = opa_schema, opa_stats
        tx, rx = (
          _schema_event_index(schema, HOST_OPA_TYPE, ev)
          for ev in ("port_xmit_pkts", "port_rcv_pkts")
        )
      else:
        net_schema, net_stats = u.get_type("net")
        if net_schema is None or not _schema_has_events(
          net_schema, "tx_packets", "rx_packets"
        ):
          return None, HOST_IB_TYPE, "#/s"
        typename = "net"
        schema, _stats = net_schema, net_stats
        tx, rx = schema["tx_packets"].index, schema["rx_packets"].index

    cluster_peak = _peak_interval_rate_from_cluster_mean(
      u, typename, [tx, rx], 1, max_sane=_MAX_SANE_PACKETRATE
    )
    if cluster_peak is not None:
      return cluster_peak, typename, "#/s"
    max_pr = _max_host_rate(_stats, [tx, rx], max_sane=_MAX_SANE_PACKETRATE)
    if max_pr is None:
      return None, typename, "#/s"
    return max_pr, typename, "#/s"


# This will compute the maximum memory usage recorded
# by monitor.  It only samples at x mn intervals and
# may miss high water marks in between.
class mem_hwm:
  """
  Memory high-water mark (GiB): prefer ``host_mem_job``, else NUMA ``host_mem``.

  Job-scoped cgroup series uses ``mem_used`` / ``mem_peak`` (KB). NUMA path
  uses MemUsed - Slab - FilePages. Peak KB is scaled by ``1024**2``.
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Peak memory over hosts, in GiB (job cgroup when present).

    Args:
      u (Any): Job utils view with ``get_type`` for mem types.

    Returns:
      Any: ``(value_or_None, type_name, 'GiB')``.

    Examples:
      >>> mem_hwm().compute_metric(None)  # doctest: +SKIP
    """
    job_peak = self._peak_host_mem_job(u)
    if job_peak is not None:
      return job_peak
    return self._peak_host_mem_numa(u)

  def _peak_host_mem_job(self, u: Any) -> Any:
    """
    Peak from ``host_mem_job`` ``mem_used`` or ``mem_peak`` (KB → GiB).

    Args:
      u (Any): Job utils view.

    Returns:
      Any: ``(value, resolved_type, 'GiB')`` (``resolved_type`` is the
      host_mem_job type name actually found) or ``None`` when absent.

    Examples:
      >>> mem_hwm()._peak_host_mem_job(None)  # doctest: +SKIP
    """
    schema, stats, resolved_typ = resolve_get_type(u, host_mem_job_type_names())
    typ = resolved_typ or HOST_MEM_JOB_TYPE
    if schema is None or stats is None:
      return None
    # mem_peak is NaN (NOT_PRESENT) or 0 (older monitors) without memory.peak,
    # so the sampled mem_used maximum is the fallback.
    for candidate in ("mem_peak", "mem_used"):
      if not _schema_has_events_for_type(schema, typ, candidate):
        continue
      col_i = _schema_event_index(schema, typ, candidate)
      peaks = [_finite_amax(arr[:, col_i]) for arr in stats.values()]
      max_memusage = max((p for p in peaks if p is not None), default=0.0)
      if max_memusage > 0:
        return max_memusage / (1024.0**2), typ, "GiB"
    return None

  def _peak_host_mem_numa(self, u: Any) -> Any:
    """
    Peak (MemUsed - Slab - FilePages) from NUMA ``host_mem`` / legacy ``mem``.

    Args:
      u (Any): Job utils view.

    Returns:
      Any: ``(value_or_None, resolved_type, 'GiB')``. ``resolved_type`` is
      the type name actually found (``host_mem`` or legacy ``mem``);
      ``HOST_MEM_TYPE`` when none resolved.

    Examples:
      >>> mem_hwm()._peak_host_mem_numa(None)  # doctest: +SKIP
    """
    max_memusage = 0.0
    typename = HOST_MEM_TYPE
    schema, _stats, resolved_typ = resolve_get_type(u, host_mem_type_names())
    typ = resolved_typ or typename
    if schema is None or not _schema_has_events_for_type(
      schema, typ, "MemUsed", "Slab", "FilePages"
    ):
      return None, typename, "GiB"
    mem_i = _schema_event_index(schema, typ, "MemUsed")
    slab_i = _schema_event_index(schema, typ, "Slab")
    file_i = _schema_event_index(schema, typ, "FilePages")
    for _hostname, stats in _stats.items():
      mem_arr = stats[:, mem_i] - stats[:, slab_i] - stats[:, file_i]
      peak = _finite_amax(mem_arr)
      if peak is not None:
        max_memusage = max(max_memusage, peak)
    if max_memusage == 0:
      return None, typename, "GiB"
    value = max_memusage / (1024.0**2)
    return value, typ, "GiB"


def _imbalance_family_probe(
  u: Any, typename: str, lanes: Any, hosts: Any | None = None
) -> tuple[str, list[tuple[str, float]], float] | None:
  """
  Resolve one counter family on the job's per-host arc series.

  Each alias of ``typename`` the job has (``type_probe_names`` order, as
  ``job_arc``) is tried: an event of ``lanes`` matches through
  ``events_probe_names`` and counts only when a compared host sampled it
  (a finite ``value``), so a key held at a static sentinel is an absent
  counter. The first alias with a matched event wins.

  Args:
    u (Any): ``gen.utils.utils`` of the job's metrics view.
    typename (str): Type name to probe.
    lanes (Any): ``(event, weight)`` pairs of the family.
    hosts (Any | None): Hostnames whose canonical ``host_cpu_hw`` series
      are compared (legacy alias series keep every host), or None for every
      host.

  Returns:
    tuple[str, list[tuple[str, float]], float] | None: Concrete type name,
    the matched ``(event, weight)`` pairs and the mean finite weighted
    ``arc`` rate over the compared hosts' samples (0.0 when no sample has
    an interval, as ``job_arc`` folds sampled rows without a rate to 0), or
    None when no event was sampled.

  Examples:
    >>> _imbalance_family_probe(None, "host_cpu_hw", ())  # doctest: +SKIP
  """
  for typ in type_probe_names(typename):
    if typ not in u.job.schemas:
      continue
    schema, stats = u.get_type(typ)
    series = [
      s
      for h, s in stats.items()
      if hosts is None or typ != HOST_CPU_HW_TYPE or h in hosts
    ]
    found: dict[str, float] = {}
    for name, w in lanes:
      for ev in events_probe_names([name], typ=typ):
        if ev in schema and ev not in found:
          j = schema[ev].index
          if any(np.isfinite(s.values[:, j]).any() for s in series):
            found[ev] = float(w)
    weighted = list(found.items())
    if not weighted:
      continue
    total = np.concatenate(
      [
        sum(w * s.arc[:, schema[ev].index] for ev, w in weighted)
        for s in series
      ]
    )
    finite = total[np.isfinite(total)]
    return typ, weighted, float(finite.mean()) if finite.size else 0.0
  return None


def _flops_weighted_events_for_imbalance(
  u: Any,
) -> tuple[Any, Any, Any]:
  """
  FLOP family of ``flops_node_imbalance``, resolved like ``avg_flops``.

  ``Metrics.CPU_FLOP_FAMILIES`` in order on the per-host arc series: a
  ``"stop"`` family wins with any samples, a positive family wins, and
  otherwise the first ``"fallback"`` family that read 0. The PMU gate of
  the lowercase Intel lanes and Grace ``arm_est_flops`` applies per host:
  a host outside ``direct_perf_hosts`` is left out of the comparison
  instead of counting as a rate of 0. The gate covers canonical
  ``host_cpu_hw`` series only; a legacy ``cpu_counter_metrics`` family is
  compared on every host.

  Args:
    u (Any): ``gen.utils.utils`` of the job's metrics view.

  Returns:
    tuple[Any, Any, Any]: ``(typename, [(event, weight)], hosts)`` with
    ``hosts`` the hostnames to compare (None for every host), or
    ``(None, None, None)`` when no family has samples.

  Examples:
    >>> _flops_weighted_events_for_imbalance(None)  # doctest: +SKIP
  """
  fallback = (None, None, None)
  for fam in Metrics.CPU_FLOP_FAMILIES:
    hosts = u.job.direct_perf_hosts() if fam.pmu_gated else None
    for typ in fam.types:
      hit = _imbalance_family_probe(u, typ, fam.lanes, hosts)
      if hit is None:
        continue
      resolved, weighted, rate = hit
      gate = hosts if resolved == HOST_CPU_HW_TYPE else None
      if rate > 0 or fam.on_zero == "stop":
        return resolved, weighted, gate
      if fam.on_zero == "fallback" and fallback[0] is None:
        fallback = (resolved, weighted, gate)
  return fallback


def _node_imbalance_percent_weighted(
  u: Any,
  typename: Any,
  weighted_events: Any,
  hosts: Collection[str] | None = None,
) -> Any:
  """
  Node imbalance (%) of a weighted sum of counter rates across hosts.

  Each host's rate over its interval ``k`` is the weighted sum of its
  device-mean ingest ``arc`` at sample ``k + 1`` (wrap undo and sentinel
  masking already applied at ingest), on the host's own sample times. The
  rates go to the bin of the interval's end sample and are compared per bin
  (:func:`_binned_imbalance_percent`, intervals weighted by their length);
  one host is compared with itself, so the result is 0.0 there. A sample
  that a partial PMU_CONTENDED run of the job's own series gaps (the run
  and the sample after it, ``pmu_contended_sample_times``) leaves its
  host's series, since it holds only the readable CPUs' rate and would
  read as a slow host.

  Args:
    u (Any): ``gen.utils.utils`` of the job's metrics view.
    typename (Any): Type name or alias (``get_type``).
    weighted_events (Any): ``[(event, weight)]`` summed into the rate.
    hosts (Collection[str] | None): Hostnames compared (others are left
      out, e.g. a host with the PMU off); None compares every host.

  Returns:
    Any: float percent, ``NoValue.ALL_HOSTS_ZERO`` when every compared
    host read 0, or None when the type or an event is missing, no
    host is compared, or several hosts give no bin period.

  Examples:
    >>> _node_imbalance_percent_weighted(None, None, None)  # doctest: +SKIP
  """
  schema, _stats = u.get_type(typename)
  if schema is None or not _stats:
    return None
  idx_w = []
  for ev, w in weighted_events:
    if not _schema_has_events_for_type(schema, typename, ev):
      return None
    idx_w.append((_schema_event_index(schema, typename, ev), float(w)))
  series = {h: s for h, s in _stats.items() if hosts is None or h in hosts}
  pivots = getattr(u.job, "pivots", None)
  runs = () if pivots is None else u.job.sentinel_runs()
  gaps = (
    pmu_contended_sample_times(
      pivots.index,
      u.resolve_type(typename),
      [schema.events[j] for j, _w in idx_w],
      runs,
    )
    if runs
    else {}
  )
  rates = []
  for h, s in series.items():
    total = np.zeros(s.shape[0], dtype=np.float64)
    for j, w in idx_w:
      total = total + w * s.arc[:, j]
    total[np.isin(s.t_us, gaps.get(h, ()))] = np.nan
    rates.append(total[1:])
  return _binned_imbalance_percent(
    [s.t_us for s in series.values()],
    [s.t_us[1:] for s in series.values()],
    rates,
    [np.diff(s.t_us) / _US_PER_S for s in series.values()],
  )


class max_opa_congestion_rate:
  """
  Peak interval rate of summed OPA congestion-related counters (events/s).
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): U passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> max_opa_congestion_rate().compute_metric(None)  # doctest: +SKIP
    """
    typename = HOST_OPA_TYPE
    schema, _stats = u.get_type(typename)
    if schema is None:
      return None, typename, "#/s"
    cands = (
      "port_xmit_wait",
      "sw_port_congestion",
      "port_rcv_fecn",
      "port_rcv_becn",
    )
    indices = [
      _schema_event_index(schema, typename, ev)
      for ev in cands
      if _schema_has_events_for_type(schema, typename, ev)
    ]
    if not indices:
      return None, typename, "#/s"
    cluster_peak = _peak_interval_rate_from_cluster_mean(
      u, typename, indices, 1.0
    )
    if cluster_peak is not None:
      return cluster_peak, typename, "#/s"
    max_r = _max_host_rate(_stats, indices)
    if max_r is None:
      return None, typename, "#/s"
    return max_r, typename, "#/s"


class max_numa_remote_rate:
  """
  Peak interval rate of NUMA remote-access counters (miss/foreign/other_node).
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): U passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> max_numa_remote_rate().compute_metric(None)  # doctest: +SKIP
    """
    typename = HOST_NUMA_TYPE
    schema, _stats = u.get_type(typename)
    if schema is None:
      return None, typename, "#/s"
    cands = ("numa_miss", "numa_foreign", "other_node")
    indices = [schema[ev].index for ev in cands if ev in schema]
    if not indices:
      return None, typename, "#/s"
    cluster_peak = _peak_interval_rate_from_cluster_mean(
      u, typename, indices, 1.0
    )
    if cluster_peak is not None:
      return cluster_peak, typename, "#/s"
    max_r = _max_host_rate(_stats, indices)
    if max_r is None:
      return None, typename, "#/s"
    return max_r, typename, "#/s"


class flops_node_imbalance:
  """
  FLOPs rate imbalance across nodes (%) on the ``avg_flops`` family.
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): U passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> flops_node_imbalance().compute_metric(None)  # doctest: +SKIP
    """
    typename, we, hosts = _flops_weighted_events_for_imbalance(u)
    if typename is None:
      return None, u.pmc or "pmc", "%"
    v = _node_imbalance_percent_weighted(u, typename, we, hosts=hosts)
    return v, typename, "%"


def _dram_bw_weighted_events_for_imbalance(u: Any) -> tuple[Any, Any]:
  """
  DRAM family of ``dram_bw_node_imbalance``, resolved like ``avg_mbw``.

  ``Metrics.mem_bw_families`` in order on the per-host arc series: within a
  family the first try with a finite sample wins (plus the first HBM try on
  Intel IMC), and a family without samples falls through to the next. The
  weights are the tries' GiB per count, so DDR and HBM CAS compare bytes.

  Args:
    u (Any): ``gen.utils.utils`` of the job's metrics view.

  Returns:
    tuple[Any, Any]: ``(typename, [(event, weight)])``, or ``(None, None)``
    when no family has samples.

  Examples:
    >>> _dram_bw_weighted_events_for_imbalance(None)  # doctest: +SKIP
  """
  for fam in Metrics.mem_bw_families():
    for typ in fam.types:
      found = []
      for tries in (fam.tries, fam.hbm_tries):
        for events, conv in tries:
          hit = _imbalance_family_probe(u, typ, [(ev, conv) for ev in events])
          if hit is not None:
            found.append(hit)
            break
      if found:
        resolved = found[0][0]
        return resolved, [p for t, w, _r in found if t == resolved for p in w]
  return None, None


def _node_imbalance_instantaneous_percent(
  u: Any,
  typename: Any,
  event_name: Any,
) -> Any:
  """
  Node imbalance (%) of a snapshot ``value`` column (e.g. GPU util).

  Each host's samples (DCGM blanks dropped) go to the bin of their sample
  time, a host's samples in one bin are averaged, and hosts are compared
  per bin (:func:`_binned_imbalance_percent`); one host is compared with
  itself on its own samples.

  Args:
    u (Any): ``gen.utils.utils`` of the job's metrics view.
    typename (Any): Type name or alias (``get_type``).
    event_name (Any): Snapshot event.

  Returns:
    Any: float percent, ``NoValue.ALL_HOSTS_ZERO`` when every host read
    0, or None when the type or event is missing or
    several hosts give no bin period.

  Examples:
    >>> _node_imbalance_instantaneous_percent(
    ...   None, None, None
    ... )  # doctest: +SKIP
  """
  schema, _stats = u.get_type(typename)
  if schema is None or event_name not in schema or not _stats:
    return None
  j = schema[event_name].index
  series = list(_stats.values())
  values = [
    nan_out_dcgm_numeric_blanks(s[:, j].astype(np.float64)) for s in series
  ]
  return _binned_imbalance_percent(
    [s.t_us for s in series],
    [s.t_us for s in series],
    values,
    [np.ones(v.size) for v in values],
  )


class max_gpu_power:
  """
  Peak GPU power draw (W) of any one GPU from ``nvidia_gpu`` / ``amd_gpu``
  / ``intel_gpu``: the per-device peak (``FrameIndex.gpu_group_stats``, no
  DCGM blank, affinity devices only) on a columnar view, not the peak of a
  host's device mean.
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): U passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> max_gpu_power().compute_metric(None)  # doctest: +SKIP
    """
    pivots = getattr(getattr(u, "job", None), "pivots", None)
    for typename in ("nvidia_gpu", "amd_gpu", "intel_gpu"):
      schema, _stats = u.get_type(typename)
      if schema is None or "power_usage" not in schema or not _stats:
        continue
      j = schema["power_usage"].index
      peaks = (
        np.concatenate([stats[:, j] for stats in _stats.values()])
        if pivots is None
        else pivots.index.gpu_group_stats(
          u.resolve_type(typename), ["power_usage"], group_event=False
        ).vmax
      )
      mx = _finite_amax(peaks, reject_dcgm_blank=True)
      if mx is not None and mx > 0:
        return mx, typename, "W"
    return None, "nvidia_gpu", "W"


class max_gpu_link_gbps:
  """
  Peak PCIe+NVLink byte rate (GB/s) from ``nvidia_gpu``.
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): U passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> max_gpu_link_gbps().compute_metric(None)  # doctest: +SKIP
    """
    typename = "nvidia_gpu"
    schema, _stats = u.get_type(typename)
    if schema is None or "gpu_io_link_total_bytes" not in schema:
      return None, typename, "GB/s"
    j = schema["gpu_io_link_total_bytes"].index
    cluster_peak = _peak_interval_rate_from_cluster_mean(
      u, typename, [j], 1e9, max_sane=_MAX_SANE_GPU_LINK_GBPS
    )
    if cluster_peak is not None:
      return cluster_peak, typename, "GB/s"
    max_bw = _max_host_rate(
      _stats, [j], divisor=1e9, max_sane=_MAX_SANE_GPU_LINK_GBPS
    )
    if max_bw is None:
      return None, typename, "GB/s"
    return max_bw, typename, "GB/s"


class max_gpu_clock_event_reasons:
  """
  Maximum observed DCGM clock throttle reason bitmask (opaque; non-zero implies.
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): U passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> max_gpu_clock_event_reasons().compute_metric(None)  # doctest: +SKIP
    """
    mx = 0
    used = None
    for typename in ("nvidia_gpu", "amd_gpu", "intel_gpu"):
      schema, _stats = u.get_type(typename)
      if schema is None or "clocks_event_reasons" not in schema or not _stats:
        continue
      j = schema["clocks_event_reasons"].index
      vendor_hit = False
      for _hostname, stats in _stats.items():
        col = stats[:, j].astype(np.float64)
        peak = _finite_amax(col, reject_dcgm_blank=True)
        if peak is None or is_dcgm_numeric_blank(peak):
          continue
        cmax = int(peak)
        if cmax > mx:
          mx = cmax
          used = typename
          vendor_hit = True
      if vendor_hit:
        break  # first vendor with usable samples wins
    if used is None or mx == 0:
      return None, "nvidia_gpu", "#"
    return float(mx), used, "#"


class dram_bw_node_imbalance:
  """
  DRAM bandwidth rate imbalance across nodes (%) on the ``avg_mbw`` family.
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): U passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> dram_bw_node_imbalance().compute_metric(None)  # doctest: +SKIP
    """
    typename, we = _dram_bw_weighted_events_for_imbalance(u)
    if typename is None:
      return None, "imc", "%"
    return _node_imbalance_percent_weighted(u, typename, we), typename, "%"


class lnet_node_imbalance:
  """
  LNET tx+rx byte rate imbalance across nodes (%).
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): U passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> lnet_node_imbalance().compute_metric(None)  # doctest: +SKIP
    """
    typename = "lnet"
    evw = [("tx_bytes", 1.0), ("rx_bytes", 1.0)]
    schema, _stats = u.get_type(typename)
    if schema is None or not _stats:
      return None, typename, "%"
    if not all(e in schema for e, _ in evw):
      return None, typename, "%"
    v = _node_imbalance_percent_weighted(u, typename, evw)
    if v is None:
      return None, typename, "%"
    return v, typename, "%"


class gpu_util_node_imbalance:
  """
  GPU utilization imbalance across nodes from snapshot ``gpu_util`` (or legacy.
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): U passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> gpu_util_node_imbalance().compute_metric(None)  # doctest: +SKIP
    """
    for typename, events in (
      ("nvidia_gpu", ("gpu_util", "utilization")),
      ("amd_gpu", ("gpu_util",)),
      ("intel_gpu", ("gpu_util", "utilization")),
    ):
      for ev in events:
        v = _node_imbalance_instantaneous_percent(u, typename, ev)
        if v is not None:
          return v, typename, "%"
    return None, "nvidia_gpu", "%"


class tensor_node_imbalance:
  """
  Tensor-pipe activity imbalance across nodes (``tensor_active`` snapshot).
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): U passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> tensor_node_imbalance().compute_metric(None)  # doctest: +SKIP
    """
    for typename in ("nvidia_gpu", "amd_gpu", "intel_gpu"):
      v = _node_imbalance_instantaneous_percent(u, typename, "tensor_active")
      if v is not None:
        return v, typename, "%"
    return None, "nvidia_gpu", "%"


class fabric_node_imbalance:
  """
  Fabric byte-rate imbalance across nodes (%); prefers ``host_ib`` then ``opa``.
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): U passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> fabric_node_imbalance().compute_metric(None)  # doctest: +SKIP
    """
    for typename, evw in (
      (HOST_IB_TYPE, [("port_xmit_data", 1.0), ("port_rcv_data", 1.0)]),
      ("opa", [("port_xmit_data", 1.0), ("port_rcv_data", 1.0)]),
    ):
      schema, _stats = u.get_type(typename)
      if schema is None or not _stats:
        continue
      if not _schema_has_events_for_type(
        schema, typename, *(e for e, _ in evw)
      ):
        continue
      v = _node_imbalance_percent_weighted(u, typename, evw)
      if v is not None:
        return v, typename, "%"
    return None, HOST_IB_TYPE, "%"


class node_imbalance:
  """
  CPU node imbalance (%): max deviation of per-node CPU ``user`` rate from
  the max rate, per time bin (``_node_imbalance_percent_weighted``).
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): ``gen.utils.utils`` of the job's metrics view.

    Returns:
      Any: ``(percent or None, "cpu", "%")``.

    Examples:
      >>> node_imbalance().compute_metric(None)  # doctest: +SKIP
    """
    typename = "cpu"
    v = _node_imbalance_percent_weighted(u, typename, [("user", 1.0)])
    return v, typename, "%"


class time_imbalance:
  """
  CPU time imbalance (%): minimum ratio of integral after/before a time slice,
  each host on its own sample times.
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): ``gen.utils.utils`` of the job's metrics view.

    Returns:
      Any: ``(percent or None, "cpu", "%")``.

    Examples:
      >>> time_imbalance().compute_metric(None)  # doctest: +SKIP
    """
    typename = "cpu"
    schema, _stats = u.get_type(typename)
    if schema is None or "user" not in schema:
      return None, typename, "%"
    user_i = schema["user"].index
    vals = []
    for _hostname, stats in _stats.items():
      t = stats.t_s
      tmid = (t[:-1] + t[1:]) / 2.0
      rate = _per_interval_rate(stats[:, user_i], t)
      rate = np.nan_to_num(rate, nan=0.0, posinf=0.0, neginf=0.0)
      # Cumulative CPU jiffies are monotonic; negative dy/dt is reset/wrap/noise.
      rate = np.maximum(rate, 0.0)
      host_min = _time_imbalance_min_ratio_for_rate(rate, tmid)
      if host_min is not None:
        vals.append(host_min)
    if vals:
      value = 100 * min(vals)
      return value, typename, "%"
    else:
      return None, typename, "%"


class vecpercent_64b:
  """
  Percentage of 64b vectorized FLOPs vs total (from PMC events).

  Requires Intel-style FP_ARITH double events and/or legacy SSE/AVX double
  counter names. AMD ``amd64_pmc`` typically exposes only aggregate ``FLOPS``,
  so this metric usually has no data on AMD until width-resolved events exist.
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): U passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> vecpercent_64b().compute_metric(None)  # doctest: +SKIP
    """
    typename = "pmc"
    schema, _stats = u.get_type(typename)
    if schema is None:
      return None, typename, "#"
    vector_flops = scalar_flops = 0.0
    for _hostname, stats in _stats.items():
      vec, scal, _instr = _host_vector_flops(stats, schema, _VECTOR_WIDTHS_64B)
      vector_flops += vec
      scalar_flops += scal
    denom = scalar_flops + vector_flops
    if denom == 0:
      return None, typename, "#"
    value = 100 * vector_flops / denom
    return value, typename, "%"


class avg_vector_width_64b:
  """
  Average 64b vector width (FLOPs-weighted) from PMC events.

  Same event requirements as ``vecpercent_64b``; not populated from aggregate
  AMD ``FLOPS`` alone.
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): U passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> avg_vector_width_64b().compute_metric(None)  # doctest: +SKIP
    """
    typename = "pmc"
    schema, _stats = u.get_type(typename)
    if schema is None:
      return None, typename, "#"
    per_host = []
    for _hostname, stats in _stats.items():
      vec, scal, instr = _host_vector_flops(stats, schema, _VECTOR_WIDTHS_64B)
      if instr == 0:
        continue
      per_host.append((vec + scal) / instr)
    if not per_host:
      return None, typename, "#"
    value = float(mean(per_host))
    return value, typename, "#"


class vecpercent_32b:
  """
  Percentage of 32b vectorized FLOPs vs total (from PMC events).

  Uses Intel FP_ARITH single-precision events only; no AMD aggregate FLOPS path.
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): U passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> vecpercent_32b().compute_metric(None)  # doctest: +SKIP
    """
    typename = "pmc"
    schema, _stats = u.get_type(typename)
    if schema is None:
      return None, typename, "#"
    vector_flops = scalar_flops = 0.0
    for _hostname, stats in _stats.items():
      vec, scal, _instr = _host_vector_flops(stats, schema, _VECTOR_WIDTHS_32B)
      vector_flops += vec
      scalar_flops += scal
    denom = scalar_flops + vector_flops
    if denom == 0:
      return None, typename, "%"
    value = 100 * vector_flops / denom
    return value, typename, "%"


class avg_vector_width_32b:
  """
  Average 32b vector width (FLOPs-weighted) from PMC events.

  Same as ``vecpercent_32b``: Intel FP_ARITH single events; not AMD FLOPS-wide.
  """

  def compute_metric(self, u: Any) -> Any:
    """
    Compute the metric.

    Args:
      u (Any): U passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> avg_vector_width_32b().compute_metric(None)  # doctest: +SKIP
    """
    typename = "pmc"
    schema, _stats = u.get_type(typename)
    if schema is None:
      return None, typename, "#"
    per_host = []
    for _hostname, stats in _stats.items():
      vec, scal, instr = _host_vector_flops(stats, schema, _VECTOR_WIDTHS_32B)
      if instr == 0:
        continue
      per_host.append((vec + scal) / instr)
    if not per_host:
      return None, typename, "#"
    value = float(mean(per_host))
    return value, typename, "#"


def _finite_or_no_value(value: Any) -> float | NoValue | None:
  """
  A stored metric input as a finite float, its ``NoValue`` reason, or None.

  Args:
    value (Any): Raw ``compute_metrics`` row value (float, NumPy float,
      None, NaN or a ``NoValue``).

  Returns:
    float | NoValue | None: The finite float, the ``NoValue`` unchanged, or
    None for a missing or non-finite value.

  Examples:
    >>> _finite_or_no_value(2.5)
    2.5
    >>> _finite_or_no_value(float("nan")) is None
    True
    >>> _finite_or_no_value(NoValue.ALL_HOSTS_ZERO).name
    'ALL_HOSTS_ZERO'
  """
  if isinstance(value, NoValue):
    return value
  if value is None or not np.isfinite(value):
    return None
  return float(value)


def _gflop_per_wh(
  gflop: float | None, energy_wh: float | None
) -> float | NoValue | None:
  """
  GFLOP per watt-hour, or None / ``NoValue.ENERGY_BELOW_MIN``.

  Args:
    gflop (float | None): Job GFLOP over the integrated span.
    energy_wh (float | None): Device energy over the same span (Wh).

  Returns:
    float | NoValue | None: The ratio; None when either input is missing;
    ``NoValue.ENERGY_BELOW_MIN`` below ``MIN_ENERGY_WH_FOR_RATIO``.

  Examples:
    >>> _gflop_per_wh(500.0, 10.0)
    50.0
    >>> _gflop_per_wh(500.0, 0.5).name
    'ENERGY_BELOW_MIN'
    >>> _gflop_per_wh(None, 10.0) is None
    True
  """
  if gflop is None or energy_wh is None:
    return None
  if energy_wh < MIN_ENERGY_WH_FOR_RATIO:
    return NoValue.ENERGY_BELOW_MIN
  return gflop / energy_wh


def _percent_of_peak(
  rate: float | NoValue | None, peak: float | None
) -> float | NoValue | None:
  """
  ``100 x rate / peak`` with both in one unit and scope (one node or GPU).

  Args:
    rate (float | NoValue | None): Measured mean rate, or its reason.
    peak (float | None): ``host_roofline_peak`` peak in the same unit.

  Returns:
    float | NoValue | None: The percent; ``rate`` unchanged when it is not
    a float; ``NoValue.NO_ROOFLINE_PEAK`` without a positive finite peak.

  Examples:
    >>> _percent_of_peak(50.0, 200.0)
    25.0
    >>> _percent_of_peak(50.0, None).name
    'NO_ROOFLINE_PEAK'
    >>> _percent_of_peak(None, 200.0) is None
    True
  """
  if not isinstance(rate, float):
    return rate
  if peak is None or not (np.isfinite(peak) and peak > 0):
    return NoValue.NO_ROOFLINE_PEAK
  return 100.0 * rate / peak


def _gpu_pcie_replays(jt: Any) -> float | None:
  """
  Job total of the ``nvidia_gpu`` ``gpu_pcie_replay_counter`` deltas.

  Per-sample sums of the non-negative ``delta`` of the job's GPUs
  (``FrameIndex.sum_per_sample``: devices outside the GPU affinity dropped,
  sentinel samples open no group, a step from or to a DCGM blank or
  ingest-NaN'd counter reading dropped), each host's first sample left out
  because its delta covers the interval before the job's first sample,
  then summed.

  Args:
    jt (Any): ``ColumnarJobTable`` of the job.

  Returns:
    float | None: Replay count, or None without a finite delta after a
    host's first sample.

  Examples:
    >>> _gpu_pcie_replays(jt)  # doctest: +SKIP
  """
  if not getattr(jt, "_base_filter", None) or not jt.acct_host_list:
    return None
  for typ in type_probe_names("nvidia_gpu"):
    events = events_probe_names(["gpu_pcie_replay_counter"], typ=typ)
    agg = jt.index.sum_per_sample(
      typ,
      events,
      "delta",
      mode=MODE_ORM,
      nonnegative=True,
      reject_dcgm_blank=True,
      dev_filter=True,
      coalesce_zero=False,
      runs=jt.sentinel_runs(),
    )
    # The blank gate drops NULL-delta rows, so each host's first sample
    # time comes from its stored rows, not from the first group left.
    host_id, time_us, _ = jt.raw_rows(typ, events, "value")
    if not len(agg) or not host_id.size:
      continue
    first = np.full(
      max(host_id.max(), agg.host_id.max()) + 1, np.iinfo(np.int64).max
    )
    np.minimum.at(first, host_id, time_us)
    deltas = agg.sum_val[agg.time_us > first[agg.host_id]]
    if np.isfinite(deltas).any():
      return float(np.nansum(deltas))
  return None


def _gpu_gflop_estimate(jt: Any) -> float | None:
  """
  Estimated GPU GFLOP of the job: the trapezoid integral over time, per
  host, of the summed ``nvidia_gpu`` ``gpu_flops_rate`` of the job's GPUs
  (``get_aggregate``: DCGM blanks and devices outside the GPU affinity
  dropped), summed over hosts; the span matches the GPU energy integral.

  The rate gauge, not the cumulative ``gpu_flops`` counter: host_data
  ingested while NVIDIA ingest dropped every value at or above 2**47 as a
  DCGM blank holds no counter sample past that point, which a counter
  integrated since daemon start passes within minutes.

  Args:
    jt (Any): ``ColumnarJobTable`` of the job.

  Returns:
    float | None: GFLOP, or None without two samples on any host.

  Examples:
    >>> _gpu_gflop_estimate(jt)  # doctest: +SKIP
  """
  agg = jt.get_aggregate(
    "nvidia_gpu", "value", ["gpu_flops_rate"], 1e-9, fill=False
  )
  if agg.empty:
    return None
  gflop = host_trapezoid_integral(agg.host_id, agg.time_us, agg.sum_val)
  return None if gflop is None else gflop[0]


def _gpu_clock_reason_rows(jt: Any) -> tuple[np.ndarray, np.ndarray] | None:
  """
  ``nvidia_gpu`` ``clocks_event_reasons`` samples as int64 bitmasks.

  ``raw_rows`` already drops DCGM blanks and devices outside the GPU
  affinity; NULL and monitor value sentinels (NaN in the frame) and masks
  at or above ``CLOCK_REASON_BLANK_THRESHOLD`` (no DCGM flag; the same
  window as the OR mask, and the int64 cast cannot overflow) are left out
  here. Only NVIDIA rows carry the DCGM bit table.

  Args:
    jt (Any): ``ColumnarJobTable`` of the job.

  Returns:
    tuple[np.ndarray, np.ndarray] | None: ``(host_id, bits)`` per GPU sample
    of the first ``nvidia_gpu`` probe type with one, or None.

  Examples:
    >>> _gpu_clock_reason_rows(jt)  # doctest: +SKIP
  """
  for typ in type_probe_names("nvidia_gpu"):
    events = events_probe_names(["clocks_event_reasons"], typ=typ)
    host, _time_us, vals = jt.raw_rows(typ, events, "value")
    keep = (vals >= 0.0) & (vals < CLOCK_REASON_BLANK_THRESHOLD)
    if keep.any():
      return host[keep], vals[keep].astype(np.int64)
  return None


def _gpu_throttle_shares(jt: Any) -> dict[str, float] | None:
  """
  Percent of GPU samples with each actionable DCGM throttle flag set.

  Each flag's per-sample 0/1 mask is summed per host with
  ``segments.group_reduce``; the share is the flagged samples over all
  usable samples of every GPU, so each GPU sample weighs the same.

  Args:
    jt (Any): ``ColumnarJobTable`` of the job.

  Returns:
    dict[str, float] | None: ``_GPU_THROTTLE_FLAG_METRICS`` metric to
    percent, or None without a usable sample.

  Examples:
    >>> _gpu_throttle_shares(jt)  # doctest: +SKIP
  """
  rows = _gpu_clock_reason_rows(jt)
  if rows is None:
    return None
  host, bits = rows
  out = {}
  for metric, bit in _GPU_THROTTLE_FLAG_METRICS.items():
    flagged = ((bits & bit) != 0).astype(np.float64)
    _keys, counts, sums, _maxima = _columnar_sg.group_reduce(host, flagged)
    out[metric] = 100.0 * float(sums.sum()) / float(counts.sum())
  return out


def _gpu_clock_reasons_or(jt: Any) -> float | None:
  """
  OR of every usable ``nvidia_gpu`` ``clocks_event_reasons`` sample of the
  job, without the GPU idle bit: which reasons ever happened.

  Reads ``FrameIndex.bitwise_or_by_event`` (Codon ``bitwise_or_reduce_c``
  when baked), which drops NULL, sentinel and DCGM blank rows and devices
  outside the GPU affinity. A job whose GPUs reported only idle stores 0.

  Args:
    jt (Any): ``ColumnarJobTable`` of the job.

  Returns:
    float | None: The bitmask as a float, or None without a usable sample.

  Examples:
    >>> _gpu_clock_reasons_or(jt)  # doctest: +SKIP
  """
  for typ in type_probe_names("nvidia_gpu"):
    events = events_probe_names(["clocks_event_reasons"], typ=typ)
    ors = jt.index.bitwise_or_by_event(typ, events)
    if ors:
      mask = 0
      for bits in ors.values():
        mask |= bits
      return float(mask & ~GPU_IDLE)
  return None


def _node_gpu_count(jt: Any) -> int | None:
  """
  GPUs per node for the per-GPU roofline peak: the largest positive
  ``gpu_count`` (a node count, the GPUs the node peak sums) of the first
  NVIDIA / AMD type that has one, else the largest
  ``gpu_count_by_host`` count.

  Args:
    jt (Any): ``ColumnarJobTable`` of the job.

  Returns:
    int | None: GPU count, or None when no GPU is counted.

  Examples:
    >>> _node_gpu_count(jt)  # doctest: +SKIP
  """
  for typ in _NV_AMD_GPU_TYPES:
    counts = [
      round(r["mv"])
      for r in jt.gpu_max_per_host(typ, "gpu_count")
      if r["mv"] > 0 and not is_dcgm_numeric_blank(r["mv"])
    ]
    if counts:
      return max(counts)
  by_host = jt.gpu_count_by_host(_NV_AMD_GPU_TYPES)
  return max(by_host.values()) if by_host and max(by_host.values()) else None


def _power_efficiency_value(
  jt: Any,
  metric: str,
  simple_values: Mapping[str, Any],
  memo: dict[str, Any],
) -> Any:
  """
  Value of one ``_POWER_EFFICIENCY_METRICS`` metric of the job.

  - ``cpu_gflop_per_wh``: ``avg_flops`` (per-node mean GFLOP/s) x the
    node-seconds of the CPU-term energy integral, over that CPU energy
    (``job_device_energy``): GFLOP per Wh of CPU power.
  - ``gpu_gflop_per_wh`` (estimated, the monitor's FLOP model):
    :func:`_gpu_gflop_estimate` (GFLOP) over the GPU-term energy.
  - Both are ``NoValue.MODULE_POWER`` when any sample read module power
    (the CPU and GPU shares are not separable) and
    ``NoValue.ENERGY_BELOW_MIN`` below ``MIN_ENERGY_WH_FOR_RATIO``.
  - ``node_gflop_per_wh``: ``avg_flops`` x the node-seconds of the node
    energy integral plus the estimated GPU GFLOP, over the energy of the
    whole node power estimate (``job_cpu_gpu_watt_hours``, module power
    included, so it has a value on module-power jobs). A missing source
    adds nothing; with neither it is ``avg_flops``'s ``NoValue`` or None.
    ``NoValue.ENERGY_BELOW_MIN`` below ``MIN_ENERGY_WH_FOR_RATIO``.
  - ``gpu_clock_reasons_or``: :func:`_gpu_clock_reasons_or`.
  - ``gpu_thr_*_pct``: :func:`_gpu_throttle_shares`.
  - ``gpu_pcie_replays``: :func:`_gpu_pcie_replays`.
  - ``cpu_flop_peak_pct``: ``avg_flops`` (all precisions) over the node
    FP64 peak (``cpu_peak_fp64_flops_per_s``), both per node, x 100.
  - ``gpu_mem_bw_peak_pct``: ``avg_gpu_mem_bw_gbps`` (per-GPU mean, GB/s)
    over the node ``gpu_peak_mem_bw_bytes_per_s`` / GPUs per node (GB/s),
    x 100.
  - The peak percents are ``NoValue.NO_ROOFLINE_PEAK`` without a positive
    ``host_roofline_peak`` value.

  Args:
    jt (Any): ``ColumnarJobTable`` of the job.
    metric (str): Metric name.
    simple_values (Mapping[str, Any]): Simple metric values of the job by
      name (``avg_flops``, ``avg_gpu_mem_bw_gbps``).
    memo (dict[str, Any]): Per-job memo shared by these metrics (energy,
      throttle shares).

  Returns:
    Any: float, None (generic no-data reason) or a ``NoValue``.

  Examples:
    >>> _power_efficiency_value(
    ...   jt, "gpu_pcie_replays", {}, {}
    ... )  # doctest: +SKIP
  """
  if metric in _GPU_THROTTLE_FLAG_METRICS:
    if "throttle" not in memo:
      memo["throttle"] = _gpu_throttle_shares(jt)
    return None if memo["throttle"] is None else memo["throttle"][metric]
  if metric == "gpu_clock_reasons_or":
    return _gpu_clock_reasons_or(jt)
  if metric == "gpu_pcie_replays":
    return _gpu_pcie_replays(jt)
  avg_flops = _finite_or_no_value(simple_values.get("avg_flops"))
  if metric == "cpu_flop_peak_pct":
    return _percent_of_peak(
      avg_flops, max_converted_sum_val(jt, "cpu_peak_fp64_flops_per_s", 1e-9)
    )
  if metric == "gpu_mem_bw_peak_pct":
    rate = _finite_or_no_value(simple_values.get("avg_gpu_mem_bw_gbps"))
    n_gpus = _node_gpu_count(jt) if isinstance(rate, float) else None
    if isinstance(rate, float) and n_gpus is None:
      return None
    peak = max_converted_sum_val(jt, "gpu_peak_mem_bw_bytes_per_s", 1e-9)
    return _percent_of_peak(
      rate, None if peak is None or n_gpus is None else peak / n_gpus
    )
  if "energy" not in memo:
    memo["energy"] = job_device_energy(jt)
  energy = memo["energy"]
  if "gpu_gflop" not in memo:
    memo["gpu_gflop"] = _gpu_gflop_estimate(jt)
  gpu_gflop = memo["gpu_gflop"]
  if metric == "node_gflop_per_wh":
    has_cpu = isinstance(avg_flops, float)
    if not has_cpu and gpu_gflop is None:
      return avg_flops
    cpu_gflop = avg_flops * energy.node_s if has_cpu else 0.0
    return _gflop_per_wh(cpu_gflop + (gpu_gflop or 0.0), energy.node_wh)
  if energy.module_power:
    return NoValue.MODULE_POWER
  if metric == "cpu_gflop_per_wh":
    if not isinstance(avg_flops, float):
      return avg_flops
    return _gflop_per_wh(avg_flops * energy.cpu_node_s, energy.cpu_wh)
  return _gflop_per_wh(gpu_gflop, energy.gpu_wh)
