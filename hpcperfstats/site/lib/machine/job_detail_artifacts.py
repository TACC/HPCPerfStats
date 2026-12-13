"""
Persist and load gzip-compressed derived payloads for job_detail/type_detail.

Attributes:
  APP_DETAIL_ARTIFACT_SCHEMA_VERSION: Attribute.
  ARTIFACT_KIND_JOB_DETAIL: Attribute.
  ARTIFACT_KIND_MULTIPRECISION_MIX: Attribute.
  ARTIFACT_KIND_TYPE_DETAIL: Attribute.
  _CPU_MULTIPRECISION_MIX_IDLE_REASON: Blank CPU pie reason when its inputs
    were sampled but every value is 0 (idle job).
  _CPU_MULTIPRECISION_MIX_UNAVAILABLE_REASON: Attribute.
  _CPU_PRECISION_LABEL_ORDER: Attribute.
  _CPU_PRECISION_METRIC_TO_LABEL: Attribute.
  _FSIO_FINGERPRINT_METRIC_NAMES: Attribute.
  _GPU_MULTIPRECISION_MIX_IDLE_REASON: Blank GPU pie reason when its inputs
    were sampled but every value is 0 (idle GPUs).
  _GPU_MULTIPRECISION_MIX_UNAVAILABLE_REASON: Attribute.
  _GPU_PRECISION_LABEL_ORDER: GPU pie legend order.
  _GPU_PRECISION_METRIC_TO_LABEL: Job metric to GPU pie wedge label.
  _GPU_TENSOR_SPLIT_METRICS: Tensor-core pipe split metrics that replace the
    lumped tensor wedge when any is positive.
  _GPU_TENSOR_UNATTRIBUTED_EPSILON: Smallest tensor remainder (percentage
    points) shown as the unattributed wedge.
  _GPU_TENSOR_UNATTRIBUTED_LABEL: Wedge label for tensor activity no split
    explains.
  _MULTIPRECISION_PIE_RADIUS: Attribute.
  _MULTIPRECISION_PLOT_RANGE: Attribute.
  logger: Attribute.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
from datetime import date, datetime
from math import pi
from typing import Any

from bokeh.embed import json_item
from bokeh.models import ColumnDataSource, HoverTool
from bokeh.palettes import d3
from bokeh.plotting import figure
from bokeh.transform import factor_cmap
from django.db import connection
from django.db.models.base import ModelState

import hpcperfstats.analysis.metrics.lib.plot as plots
from hpcperfstats.analysis.metrics.lib import phase_profile
from hpcperfstats.analysis.metrics.lib.columnar.consumed_series import (
  consumer_stage,
)
from hpcperfstats.analysis.metrics.lib.columnar.detail_series import fsio_totals
from hpcperfstats.analysis.metrics.lib.columnar.job_table import (
  HANDOFF,
  open_job_table,
)
from hpcperfstats.analysis.metrics.lib.columnar.type_detail_series import (
  build_type_detail_series,
  events_units_for_first_host,
  stats_data_rows,
  type_list_for_first_host,
)
from hpcperfstats.analysis.metrics.lib.gpu_job_detail_summary import (
  gpu_agg_rows_for_job_window,
  gpu_count_total_for_job_window,
  gpu_inventory_for_job_window,
  reduce_gpu_agg_to_util_stats,
)
from hpcperfstats.analysis.metrics.lib.job_detail_fsio import (
  extend_fsio_payload_lists_with_peaks,
  fsio_job_detail_catalog,
)
from hpcperfstats.analysis.metrics.lib.plot.bokeh_job_detail_help_marker import (
  add_job_detail_bokeh_help_marker,
)
from hpcperfstats.analysis.metrics.lib.plot.job_detail_bokeh_plot_descriptions import (
  description_for_job_detail_bokeh_plot,
  researcher_use_for_job_detail_bokeh_plot,
)
from hpcperfstats.analysis.metrics.lib.sentinel_reasons import researcher_reason
from hpcperfstats.lib.monitor_sentinel import DISABLED_CODE
from hpcperfstats.site.lib.machine.job_plot_artifacts import (
  ArtifactBuildFailedError,
  _utc_iso_for_plot_fingerprint,
  artifact_build_failure_fingerprint,
)

from .models import PAYLOAD_ENCODING_GZIP_JSON, job_data, job_detail_artifact

logger = logging.getLogger(__name__)

ARTIFACT_KIND_JOB_DETAIL = "job_detail"
ARTIFACT_KIND_TYPE_DETAIL = "type_detail"
ARTIFACT_KIND_MULTIPRECISION_MIX = "multiprecision_mix"

# Staff-visible unavailable reasons (API detail); align phrasing with summary/roofline plot builders.
_CPU_MULTIPRECISION_MIX_UNAVAILABLE_REASON = (
  "Missing CPU busy-ops mix metrics in job metrics "
  "(need positive avg_fp64_instr / avg_fp32_instr / avg_fp16_instr / "
  "avg_arm_int16_ops / avg_arm_int8_ops shares)."
)
_CPU_MULTIPRECISION_MIX_IDLE_REASON = (
  "CPU precision telemetry present but idle: every FP and SVE integer "
  "instruction rate in job metrics is 0 (avg_fp64_instr / avg_fp32_instr / "
  "avg_fp16_instr / avg_arm_int16_ops / avg_arm_int8_ops)."
)
_GPU_MULTIPRECISION_MIX_UNAVAILABLE_REASON = (
  "Missing GPU precision-width mix metrics in job metrics "
  "(need positive avg_*_active shares)."
)
_GPU_MULTIPRECISION_MIX_IDLE_REASON = (
  "GPU precision telemetry present but idle: every avg_*_active pipe "
  "activity in job metrics is 0."
)
# 15 (2026-11-13): CPU pie from avg_fp*_instr with an FP16 slice; blank-pie
# reasons distinguish idle (inputs all 0) from missing (inputs absent).
# 16 (2026-11-17): Type Detail and FSIO peaks follow the sentinel sample
# states (no partial sums; Type Detail fills short interior gaps).
# 17 (2026-11-18): GPU pie drops the DFMA wedge (it duplicated FP64), adds
# Integer pipe, Tensor DMMA (FP64) and the unattributed tensor remainder.
# 18 (2026-11-23): GPU count adds a host's util devices when its window holds
# no gpu_count sample (slow-tier key), so the util sum no longer covers a host
# the count left out; cached GPU Information rebuilds from recomputed metrics.
# A legacy empty-dev GPU row beside per-device rows is no extra GPU.
# 19 (2026-12-05): a blank CPU pie whose inputs were DISABLED (-12,
# cpu_counter_mode fit) shows the researcher no-data reason (metrics
# contract 19).
# 20 (2026-12-08): Type Detail gaps a sample under a partial PMU_CONTENDED
# (-13) run of the job's own series, and the sample after it for counter
# series, instead of plotting the readable CPUs' sum (metrics contract 20).
# 21 (2026-12-12): Type Detail and the CPU pie read the ROTATED_OUT (-14)
# rows of self-rotated counter keys through the bridged sample states
# (metrics contract 21).
APP_DETAIL_ARTIFACT_SCHEMA_VERSION = 21

_FSIO_FINGERPRINT_METRIC_NAMES = tuple(
  sorted(name for name, _t, _u in fsio_job_detail_catalog())
)


def _fsio_metrics_fingerprint_map(job: job_data) -> dict[str, str]:
  """
  Stable text map of detail_fsio_* values for detail artifact fingerprints.

  Args:
    job (job_data): Job.

  Returns:
    Dict[str, str]: Dict[str, str] produced by this call.

  Examples:
    >>> _fsio_metrics_fingerprint_map(None)  # doctest: +SKIP
  """
  by_m: dict[str, Any] = {}
  try:
    for row in job.metrics_data_set.all():
      by_m[str(row.metric)] = row.value
  except Exception:
    by_m = {}
  out: dict[str, str] = {}
  for name in _FSIO_FINGERPRINT_METRIC_NAMES:
    v = by_m.get(name)
    if v is None:
      out[name] = ""
    else:
      try:
        out[name] = f"{float(v):.6f}"
      except TypeError, ValueError:
        out[name] = ""
  return out


def _compress_payload(payload: dict[str, Any]) -> tuple[bytes, str]:
  """
  Internal helper to handle compress payload.

  Args:
    payload (Dict[str, Any]): Mapping for payload.

  Returns:
    tuple[bytes, str]: tuple[bytes, str] produced by this call.

  Examples:
    >>> _compress_payload({})  # doctest: +SKIP
  """
  raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
  return gzip.compress(raw, compresslevel=6), PAYLOAD_ENCODING_GZIP_JSON


def _decompress_payload(
  payload_compressed: bytes,
  payload_encoding: str,
) -> dict[str, Any]:
  """
  Internal helper to handle decompress payload.

  Args:
    payload_compressed (bytes): Payload compressed.
    payload_encoding (str): String for payload encoding.

  Returns:
    Dict[str, Any]: Dict[str, Any] produced by this call.

  Raises:
    ValueError: Raised when ``_decompress_payload`` hits a ``ValueError``
    failure path.

  Examples:
    >>> _decompress_payload(None, "x")  # doctest: +SKIP
  """
  if payload_encoding != PAYLOAD_ENCODING_GZIP_JSON:
    raise ValueError(
      f"Unsupported detail payload encoding: {payload_encoding!r}"
    )
  return json.loads(gzip.decompress(payload_compressed).decode("utf-8"))


def compute_detail_input_fingerprint(job: job_data) -> str:
  """
  Compute the detail input fingerprint.

  Args:
    job (job_data): Job.

  Returns:
    str: str produced by this call.

  Examples:
    >>> compute_detail_input_fingerprint(None)  # doctest: +SKIP
  """
  job_state = getattr(job, "_state", None)
  if (
    connection.vendor == "postgresql"
    and isinstance(job_state, ModelState)
    and not job_state.adding
    and job.pk is not None
  ):
    from hpcperfstats.site.lib.machine.artifact_readiness_expressions import (
      DetailArtifactInputFingerprintHex,
    )

    sql_fp = (
      job_data.objects.filter(pk=job.pk)
      .annotate(fp=DetailArtifactInputFingerprintHex())
      .values_list("fp", flat=True)
      .first()
    )
    if sql_fp is not None:
      return sql_fp

  def _safe_text(v: Any) -> str:
    """
    Internal helper to handle safe text.

    Args:
      v (Any): V passed to this helper.

    Returns:
      str: str produced by this call.

    Examples:
      >>> _safe_text(None)  # doctest: +SKIP
    """
    try:
      if v is None:
        return ""
      if isinstance(v, (str, int, float, bool)):
        return str(v)
      if isinstance(v, datetime):
        return _utc_iso_for_plot_fingerprint(v)
      if isinstance(v, date):
        return v.isoformat()
      if hasattr(v, "isoformat"):
        maybe = v.isoformat()
        return maybe if isinstance(maybe, str) else str(maybe)
      return str(v)
    except Exception:
      return ""

  payload = {
    "artifact_schema": APP_DETAIL_ARTIFACT_SCHEMA_VERSION,
    "end_time": _safe_text(getattr(job, "end_time", "")),
    "fsio_metrics": _fsio_metrics_fingerprint_map(job),
    "jid": _safe_text(getattr(job, "jid", "")),
    "metrics_distinct_time_count": _safe_text(
      getattr(job, "metrics_distinct_time_count", "")
    ),
    "start_time": _safe_text(getattr(job, "start_time", "")),
  }
  canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
  return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def upsert_job_detail_artifact(
  jid: str,
  artifact_kind: str,
  artifact_scope: str,
  input_fingerprint: str,
  payload: dict[str, Any],
) -> None:
  """
  Upsert job detail artifact.

  Args:
    jid (str): String for jid.
    artifact_kind (str): String for artifact kind.
    artifact_scope (str): String for artifact scope.
    input_fingerprint (str): String for input fingerprint.
    payload (Dict[str, Any]): Mapping for payload.

  Returns:
    None

  Examples:
    >>> upsert_job_detail_artifact("x", "x", "x", "x", {})  # doctest: +SKIP
  """
  compressed, encoding = _compress_payload(payload)
  with phase_profile.phase("persist"):
    job_detail_artifact.objects.bulk_create(
      [
        job_detail_artifact(
          jid_id=jid,
          artifact_kind=artifact_kind,
          artifact_scope=artifact_scope,
          payload_compressed=compressed,
          payload_encoding=encoding,
          input_fingerprint=input_fingerprint,
          artifact_schema=APP_DETAIL_ARTIFACT_SCHEMA_VERSION,
        )
      ],
      update_conflicts=True,
      update_fields=[
        "payload_compressed",
        "payload_encoding",
        "input_fingerprint",
        "artifact_schema",
      ],
      unique_fields=["jid", "artifact_kind", "artifact_scope"],
    )


def load_job_detail_artifact(
  jid: str,
  artifact_kind: str,
  artifact_scope: str,
  input_fingerprint: str,
) -> dict[str, Any] | None:
  """
  Load the job detail artifact.

  Args:
    jid (str): String for jid.
    artifact_kind (str): String for artifact kind.
    artifact_scope (str): String for artifact scope.
    input_fingerprint (str): String for input fingerprint.

  Returns:
    Optional[Dict[str, Any]]: Optional[Dict[str, Any]] - the result, or None
    when unavailable.

  Examples:
    >>> load_job_detail_artifact("x", "x", "x", "x")  # doctest: +SKIP
  """
  row = (
    job_detail_artifact.objects.filter(
      jid_id=jid,
      artifact_kind=artifact_kind,
      artifact_scope=artifact_scope,
    )
    .only("payload_compressed", "payload_encoding", "input_fingerprint")
    .first()
  )
  if not row or row.input_fingerprint != input_fingerprint:
    return None
  try:
    return _decompress_payload(
      bytes(row.payload_compressed), row.payload_encoding
    )
  except Exception:
    logger.warning(
      "Failed to decode job_detail_artifact jid=%s kind=%s scope=%s",
      jid,
      artifact_kind,
      artifact_scope,
      exc_info=True,
    )
    return None


def _gpu_detail_from_jid_table(jt: Any) -> dict[str, Any]:
  """
  Internal helper to handle gpu detail from job id table.

  Args:
    jt (Any): Jt passed to this helper.

  Returns:
    Dict[str, Any]: Dict[str, Any] produced by this call.

  Examples:
    >>> _gpu_detail_from_jid_table(None)  # doctest: +SKIP
  """
  rows = gpu_agg_rows_for_job_window(jt)
  inventory = gpu_inventory_for_job_window(jt)
  if not rows and not inventory:
    return {
      "gpu_active": None,
      "gpu_utilization_max": None,
      "gpu_utilization_mean": None,
      "gpu_count": None,
      "gpu_inventory": [],
    }
  active, vmax, vmean = reduce_gpu_agg_to_util_stats(rows)
  return {
    "gpu_active": active,
    "gpu_utilization_max": vmax,
    "gpu_utilization_mean": vmean,
    "gpu_count": gpu_count_total_for_job_window(jt),
    "gpu_inventory": inventory,
  }


def _metric_value_map(job: job_data) -> dict[str, float | None]:
  """
  Internal helper to handle metric value map.

  Args:
    job (job_data): Job.

  Returns:
    Dict[str, Optional[float]]: Dict[str, Optional[float]] produced by this
    call.

  Examples:
    >>> _metric_value_map(None)  # doctest: +SKIP
  """
  out: dict[str, float | None] = {}
  for row in job.metrics_data_set.all():
    out[row.metric] = None if row.value is None else float(row.value)
  return out


def _metric_no_data_map(
  job: job_data,
) -> dict[str, tuple[str | None, dict[str, Any] | None]]:
  """
  Map each valueless metric row of ``job`` to its reason and codes.

  Args:
    job (job_data): Job.

  Returns:
    dict[str, tuple[str | None, dict[str, Any] | None]]: Metric name to
    ``(no_data_reason, no_data_codes)`` for rows stored without a value.

  Examples:
    >>> _metric_no_data_map(job)  # doctest: +SKIP
    {'avg_fp64_instr': ('not collected ...', {'codes': {'-12': 2}})}
  """
  return {
    row.metric: (row.no_data_reason, row.no_data_codes)
    for row in job.metrics_data_set.all()
    if row.value is None
  }


def _load_detail_fingerprints(jid: str) -> dict[tuple[str, str], str]:
  """
  Map each stored detail artifact of ``jid`` to its input fingerprint.

  One query covers ``job_detail``, ``multiprecision_mix`` and every
  ``type_detail`` scope. Rows without a payload are left out, so callers
  rebuild them. A stored value may be a retry fingerprint (see
  ``artifact_build_failure_fingerprint``), which never equals the current
  fingerprint.

  Args:
    jid (str): Job id.

  Returns:
    dict[tuple[str, str], str]: ``(artifact_kind, artifact_scope)`` →
    stored ``input_fingerprint``.

  Examples:
    >>> _load_detail_fingerprints("x")  # doctest: +SKIP
    {}
  """
  rows = job_detail_artifact.objects.filter(jid_id=jid).values_list(
    "artifact_kind", "artifact_scope", "input_fingerprint", "payload_compressed"
  )
  return {(kind, scope): fp for kind, scope, fp, payload in rows if payload}


def _gpu_detail_from_metric_values(
  metric_values: dict[str, float | None],
) -> dict[str, Any] | None:
  """
  Internal helper to handle gpu detail from metric values.

  Args:
    metric_values (Dict[str, Optional[float]]): Mapping for metric values.

  Returns:
    Optional[Dict[str, Any]]: Optional[Dict[str, Any]] - the result, or None
    when unavailable.

  Examples:
    >>> _gpu_detail_from_metric_values({})  # doctest: +SKIP
  """
  required = (
    "detail_gpu_active",
    "detail_gpu_util_max",
    "detail_gpu_util_mean",
    "detail_gpu_count",
  )
  if not all(k in metric_values for k in required):
    return None
  active = metric_values.get("detail_gpu_active")
  util_max = metric_values.get("detail_gpu_util_max")
  util_mean = metric_values.get("detail_gpu_util_mean")
  count = metric_values.get("detail_gpu_count")
  # All-null metric dict must not block host_data fallback (Resources visibility).
  if (
    active is None and util_max is None and util_mean is None and count is None
  ):
    return None
  return {
    "gpu_active": None if active is None else int(active),
    "gpu_utilization_max": util_max,
    "gpu_utilization_mean": util_mean,
    "gpu_count": None if count is None else int(count),
    # Inventory always comes from host_data (per-device); filled at assemble time.
    "gpu_inventory": [],
  }


# Share of FP instructions by precision plus SVE INT16/INT8 (plan O10/O8);
# avg_flops64b/32b are history-only and do not feed the pie.
_CPU_PRECISION_METRIC_TO_LABEL = {
  "avg_fp64_instr": "FP64",
  "avg_fp32_instr": "FP32",
  "avg_fp16_instr": "FP16",
  "avg_arm_int16_ops": "INT16",
  "avg_arm_int8_ops": "INT8",
}

# Tensor-core pipe splits. avg_tensor_dfma_active is not one: it is the FP64
# FMA pipe (equal to avg_fp64_active on Hopper / Blackwell), so it is no wedge.
_GPU_TENSOR_SPLIT_METRICS = (
  "avg_tensor_imma_active",
  "avg_tensor_hmma_active",
  "avg_tensor_dmma_active",
)

# Wedges are pipe busy shares, not FLOP shares.
_GPU_PRECISION_METRIC_TO_LABEL = {
  "avg_tensor_imma_active": "Tensor IMMA (INT8/INT4)",
  "avg_tensor_hmma_active": "Tensor HMMA (FP16/BF16/TF32/FP8)",
  "avg_tensor_dmma_active": "Tensor DMMA (FP64)",
  "avg_tensor_active": "Tensor",
  "avg_fp16_active": "FP16",
  "avg_fp32_active": "FP32",
  "avg_fp64_active": "FP64",
  "avg_integer_active": "Integer pipe",
}
_GPU_TENSOR_UNATTRIBUTED_LABEL = "Tensor (unattributed)"
# Percentage points below which the tensor remainder is sampling noise.
_GPU_TENSOR_UNATTRIBUTED_EPSILON = 0.5

_CPU_PRECISION_LABEL_ORDER = ("FP64", "FP32", "FP16", "INT16", "INT8")
_GPU_PRECISION_LABEL_ORDER = (
  "Tensor IMMA (INT8/INT4)",
  "Tensor HMMA (FP16/BF16/TF32/FP8)",
  "Tensor DMMA (FP64)",
  _GPU_TENSOR_UNATTRIBUTED_LABEL,
  "Tensor",
  "FP16",
  "FP32",
  "FP64",
  "Integer pipe",
)

# Inset pie; legend is laid out *below* the figure (not inside the plot frame).
_MULTIPRECISION_PIE_RADIUS = 0.78
_MULTIPRECISION_PLOT_RANGE = 1.05


def _ordered_precision_labels(
  labels: list[str],
  label_order: tuple[str, ...],
) -> list[str]:
  """
  Internal helper to handle ordered precision labels.

  Args:
    labels (list[str]): Sequence for labels.
    label_order (tuple[str, ...]): Sequence for label order.

  Returns:
    list[str]: list[str] produced by this call.

  Examples:
    >>> _ordered_precision_labels([], [])  # doctest: +SKIP
  """
  order_idx = {name: idx for idx, name in enumerate(label_order)}
  return sorted(labels, key=lambda name: order_idx.get(name, len(label_order)))


def _category10_palette_for_factors(factors: list[str]) -> list[str]:
  """
  Internal helper to handle category10 palette for factors.

  Args:
    factors (list[str]): Sequence for factors.

  Returns:
    list[str]: list[str] produced by this call.

  Examples:
    >>> _category10_palette_for_factors([])  # doctest: +SKIP
  """
  base = d3["Category10"][10]
  return [base[i % len(base)] for i in range(len(factors))]


def _precision_mix_from_metric_values(
  metric_values: dict[str, float | None],
  metric_to_label: dict[str, str],
) -> dict[str, float]:
  """
  Map each positive input metric to its wedge label (pie wedge values).

  Args:
    metric_values (dict[str, float | None]): Persisted metric name to value
      (None for rows stored with a ``no_data_reason``).
    metric_to_label (dict[str, str]): Input metric name to wedge label.

  Returns:
    dict[str, float]: Wedge label to value, for values above 0 only.

  Examples:
    >>> _precision_mix_from_metric_values(
    ...   {"a": 2.0, "b": 0.0, "c": None}, {"a": "A", "b": "B", "c": "C"}
    ... )
    {'A': 2.0}
  """
  out: dict[str, float] = {}
  for metric_name, label in metric_to_label.items():
    if metric_name not in metric_values:
      continue
    try:
      value = float(metric_values.get(metric_name))
    except TypeError, ValueError:
      continue
    if value > 0.0:
      out[label] = value
  return out


def _blank_pie_reason(
  metric_values: dict[str, float | None],
  metric_to_label: dict[str, str],
  *,
  missing_reason: str,
  idle_reason: str,
) -> str:
  """
  Pick the blank-pie reason: idle when any input was sampled, else missing.

  A pie is blank when no input is positive. If at least one input metric has
  a numeric value (a measured 0 from ``metrics_data``), the telemetry was
  present and the job was idle; if every input is absent or NULL
  (``no_data_reason`` rows), the telemetry is missing.

  Args:
    metric_values (dict[str, float | None]): Persisted metric name to value
      (None for rows stored with a ``no_data_reason``).
    metric_to_label (dict[str, str]): The pie's input metric names (keys).
    missing_reason (str): Text when no input has a value.
    idle_reason (str): Text when some input has a value but none is > 0.

  Returns:
    str: ``idle_reason`` or ``missing_reason``.

  Examples:
    >>> _blank_pie_reason(
    ...   {"a": 0.0}, {"a": "A"}, missing_reason="m", idle_reason="i"
    ... )
    'i'
    >>> _blank_pie_reason({}, {"a": "A"}, missing_reason="m", idle_reason="i")
    'm'
  """
  for metric_name in metric_to_label:
    try:
      float(metric_values.get(metric_name))
    except TypeError, ValueError:
      continue
    return idle_reason
  return missing_reason


def _gpu_precision_mix_from_metric_values(
  metric_values: dict[str, float | None],
) -> dict[str, float]:
  """
  Build the GPU pie's pipe busy shares, preferring tensor splits.

  When any IMMA / HMMA / DMMA split is positive the lumped
  ``avg_tensor_active`` wedge is dropped and the part of it no split
  explains, ``max(0, tensor - HMMA - IMMA - DMMA)``, becomes the
  ``Tensor (unattributed)`` wedge when it exceeds
  ``_GPU_TENSOR_UNATTRIBUTED_EPSILON``. Every wedge needs a positive value.

  Args:
    metric_values (dict[str, float | None]): Persisted metric name to value
      (None for rows stored with a ``no_data_reason``).

  Returns:
    dict[str, float]: Wedge label to pipe busy percent.

  Examples:
    >>> mix = _gpu_precision_mix_from_metric_values(
    ...   {"avg_tensor_active": 30.0, "avg_tensor_hmma_active": 20.0}
    ... )
    >>> mix["Tensor (unattributed)"], "Tensor" in mix
    (10.0, False)
  """
  mix = _precision_mix_from_metric_values(
    metric_values, _GPU_PRECISION_METRIC_TO_LABEL
  )
  split_total = sum(
    mix.get(_GPU_PRECISION_METRIC_TO_LABEL[m], 0.0)
    for m in _GPU_TENSOR_SPLIT_METRICS
  )
  if split_total > 0.0:
    remainder = mix.pop("Tensor", 0.0) - split_total
    if remainder > _GPU_TENSOR_UNATTRIBUTED_EPSILON:
      mix[_GPU_TENSOR_UNATTRIBUTED_LABEL] = remainder
  return mix


def _pie_item_from_precision_mix(
  *,
  precision_mix: dict[str, float],
  empty_reason: str,
  help_plot_key: str,
  label_order: tuple[str, ...],
  is_shared_node: bool = False,
) -> tuple[dict[str, Any] | None, str | None]:
  """
  Internal helper to handle pie item from precision mix.

  Args:
    precision_mix (Dict[str, float]): Mapping for precision mix.
    empty_reason (str): String for empty reason.
    help_plot_key (str): String for help plot key.
    label_order (tuple[str, ...]): Sequence for label order.
    is_shared_node (bool): When True, append the shared-node host-wide
      telemetry disclaimer to the Bokeh ``?`` help hover.

  Returns:
    tuple[Optional[Dict[str, Any]], Optional[str]]: tuple[Optional[Dict[str,
    Any]], Optional[str]] produced by this call.

  Examples:
    >>> _pie_item_from_precision_mix({}, "x", "x", [])  # doctest: +SKIP
  """
  if not precision_mix:
    return None, empty_reason
  total = sum(float(v) for v in precision_mix.values() if float(v) > 0.0)
  if total <= 0.0:
    return None, empty_reason
  labels = _ordered_precision_labels(list(precision_mix.keys()), label_order)
  values = [float(precision_mix[label]) for label in labels]
  shares = [100.0 * value / total for value in values]
  palette = _category10_palette_for_factors(labels)
  starts = []
  ends = []
  theta = 0.0
  for value in values:
    frac = value / total
    starts.append(theta)
    theta += (2.0 * pi) * frac
    ends.append(theta)
  source = ColumnDataSource(
    data={
      "label": labels,
      "value": values,
      "share": shares,
      "start": starts,
      "end": ends,
    }
  )
  plot_span = _MULTIPRECISION_PLOT_RANGE
  # The SPA section h3 is the user-facing title; a Bokeh title duplicated it
  # and clipped the wedges.
  p = figure(
    title="",
    height=360,
    width=360,
    toolbar_location=None,
    tools="hover",
    x_range=(-plot_span, plot_span),
    y_range=(-plot_span, plot_span),
    min_border_top=16,
    min_border_bottom=16,
    min_border_left=16,
    min_border_right=16,
    match_aspect=True,
    sizing_mode="fixed",
  )
  p.axis.visible = False
  p.grid.visible = False
  p.outline_line_color = None
  p.wedge(
    x=0,
    y=0,
    radius=_MULTIPRECISION_PIE_RADIUS,
    start_angle="start",
    end_angle="end",
    source=source,
    legend_field="label",
    line_color="white",
    fill_alpha=0.9,
    color=factor_cmap("label", palette=palette, factors=labels),
  )
  hover = p.select_one(HoverTool)
  if hover is not None:
    hover.tooltips = [
      ("Width", "@label"),
      ("Share of busy (%)", "@share{0.00}"),
    ]
  # Legend outside the plot frame so long GPU labels are not clipped by wedges.
  if p.legend:
    leg = p.legend[0]
    leg.orientation = "horizontal"
    leg.location = "center"
    leg.label_text_font_size = "8pt"
    p.add_layout(leg, "below")
  add_job_detail_bokeh_help_marker(
    p,
    description_for_job_detail_bokeh_plot(help_plot_key),
    researcher_use_for_job_detail_bokeh_plot(help_plot_key),
    is_shared_node=is_shared_node,
  )
  with phase_profile.phase("bokeh"):
    return json_item(p), None


def _multiprecision_mix_payload(
  metric_values: dict[str, float | None],
  *,
  is_shared_node: bool = False,
  no_data: dict[str, tuple[str | None, dict[str, Any] | None]] | None = None,
) -> dict[str, Any]:
  """
  Internal helper to handle multiprecision mix payload.

  A CPU input stored DISABLED (-12, ``cpu_counter_mode reduced``) makes a blank
  CPU pie show that row's researcher no-data reason instead of the missing
  or idle text.

  Args:
    metric_values (Dict[str, Optional[float]]): Mapping for metric values.
    is_shared_node (bool): When True, both pies' Bokeh ``?`` help hovers
      append the shared-node help footer (job-scoped CPU/GPU/mem note).
    no_data (dict[str, tuple[str | None, dict[str, Any] | None]] | None):
      Valueless metric name to ``(no_data_reason, no_data_codes)``
      (``_metric_no_data_map``); None reads as no reasons.

  Returns:
    Dict[str, Any]: Dict[str, Any] produced by this call.

  Examples:
    >>> _multiprecision_mix_payload({})  # doctest: +SKIP
  """
  cpu_mix = _precision_mix_from_metric_values(
    metric_values, _CPU_PRECISION_METRIC_TO_LABEL
  )
  gpu_mix = _gpu_precision_mix_from_metric_values(metric_values)
  disabled = [
    reason
    for name in _CPU_PRECISION_METRIC_TO_LABEL
    for reason, codes in [(no_data or {}).get(name, (None, None))]
    if reason and str(DISABLED_CODE) in (codes or {}).get("codes", {})
  ]
  cpu_plot_item, cpu_reason = _pie_item_from_precision_mix(
    precision_mix=cpu_mix,
    empty_reason=(
      researcher_reason(disabled[0])
      if disabled
      else _blank_pie_reason(
        metric_values,
        _CPU_PRECISION_METRIC_TO_LABEL,
        missing_reason=_CPU_MULTIPRECISION_MIX_UNAVAILABLE_REASON,
        idle_reason=_CPU_MULTIPRECISION_MIX_IDLE_REASON,
      )
    ),
    help_plot_key="jobDetailPlot_multiprecision_cpu",
    label_order=_CPU_PRECISION_LABEL_ORDER,
    is_shared_node=is_shared_node,
  )
  gpu_plot_item, gpu_reason = _pie_item_from_precision_mix(
    precision_mix=gpu_mix,
    empty_reason=_blank_pie_reason(
      metric_values,
      _GPU_PRECISION_METRIC_TO_LABEL,
      missing_reason=_GPU_MULTIPRECISION_MIX_UNAVAILABLE_REASON,
      idle_reason=_GPU_MULTIPRECISION_MIX_IDLE_REASON,
    ),
    help_plot_key="jobDetailPlot_multiprecision_gpu",
    label_order=_GPU_PRECISION_LABEL_ORDER,
    is_shared_node=is_shared_node,
  )
  return {
    "cpu_plot_item": cpu_plot_item,
    "cpu_unavailable_reason": cpu_reason,
    "gpu_plot_item": gpu_plot_item,
    "gpu_unavailable_reason": gpu_reason,
  }


def _fsio_from_metric_values(
  metric_values: dict[str, float | None],
) -> tuple[dict[str, Any] | None, bool]:
  """
  Build Lustre+NFS+BeeGFS fsio dict from metrics.

  Returns ``({}, False)`` when catalog keys exist but all values are null so
  host_data fallback can still run. Returns ``(None, False)`` when no FSIO
  catalog keys are present in ``metric_values``.

  Args:
    metric_values (Dict[str, Optional[float]]): Mapping for metric values.

  Returns:
    tuple[Optional[Dict[str, Any]], bool]: Payload dict and whether metrics
    supplied usable totals.

  Examples:
    >>> _fsio_from_metric_values({})  # doctest: +SKIP
  """
  fsio_metrics = {name for name, _t, _u in fsio_job_detail_catalog()}
  if not fsio_metrics.intersection(metric_values.keys()):
    return None, False
  out: dict[str, Any] = {}
  llite_read = metric_values.get("detail_fsio_llite_read_mb")
  llite_write = metric_values.get("detail_fsio_llite_write_mb")
  nfs_read = metric_values.get("detail_fsio_nfs_read_mb")
  nfs_write = metric_values.get("detail_fsio_nfs_write_mb")
  beegfs_read = metric_values.get("detail_fsio_beegfs_read_mb")
  beegfs_write = metric_values.get("detail_fsio_beegfs_write_mb")
  llite_peak_mb = metric_values.get("detail_fsio_llite_peak_mb_s")
  llite_peak_iops = metric_values.get("detail_fsio_llite_peak_iops")
  nfs_peak_mb = metric_values.get("detail_fsio_nfs_peak_mb_s")
  nfs_peak_iops = metric_values.get("detail_fsio_nfs_peak_iops")
  beegfs_peak_mb = metric_values.get("detail_fsio_beegfs_peak_mb_s")
  beegfs_peak_iops = metric_values.get("detail_fsio_beegfs_peak_iops")
  if llite_read is not None or llite_write is not None:
    out["llite"] = [
      float(llite_read or 0.0),
      float(llite_write or 0.0),
      llite_peak_mb,
      llite_peak_iops,
    ]
  if nfs_read is not None or nfs_write is not None:
    out["nfs"] = [
      float(nfs_read or 0.0),
      float(nfs_write or 0.0),
      nfs_peak_mb,
      nfs_peak_iops,
    ]
  if beegfs_read is not None or beegfs_write is not None:
    out["beegfs"] = [
      float(beegfs_read or 0.0),
      float(beegfs_write or 0.0),
      beegfs_peak_mb,
      beegfs_peak_iops,
    ]
  if not out:
    # Catalog rows present but all null - allow host_data fallback.
    return {}, False
  return out, True


def _persist_job_detail_and_mix(
  jid: str,
  job: Any,
  jt: Any,
  schema: dict[str, Any],
  fingerprint: str,
  telemetry: dict[str, Any] | None,
  stored_detail_fp: str | None,
) -> list[str]:
  """
  Build and upsert the ``job_detail`` and ``multiprecision_mix`` artifacts.

  FSIO and GPU values come from the persisted metrics when present, else
  from host_data fallbacks; a fallback that raises is recorded and the
  detail payload is stored under a retry fingerprint.

  Args:
    jid (str): Job id.
    job (Any): ``job_data`` row (with ``metrics_data_set``).
    jt (Any): ``jid_table`` for fallbacks.
    schema (dict[str, Any]): Host-data schema for the payload.
    fingerprint (str): Current detail input fingerprint.
    telemetry (dict[str, Any] | None): Optional prewarm telemetry counters.
    stored_detail_fp (str | None): Fingerprint of the stored ``job_detail``
      row (counts prior failures).

  Returns:
    list[str]: Failed parts that a later pass will rebuild.

  Examples:
    >>> _persist_job_detail_and_mix(  # doctest: +SKIP
    ...   "1", job, jt, {}, "f" * 64, None, None
    ... )
    []
  """
  # Parts whose build raised; a degraded payload must not look current.
  failed_parts: list[str] = []

  metric_values = _metric_value_map(job)
  fsio, fsio_from_metrics = _fsio_from_metric_values(metric_values)
  if fsio is None:
    fsio = {}
  elif telemetry is not None and fsio_from_metrics:
    telemetry["detail_fsio_metrics_reused"] = (
      int(telemetry.get("detail_fsio_metrics_reused", 0)) + 1
    )
  if not fsio_from_metrics:
    try:
      if telemetry is not None:
        telemetry["detail_fsio_fallback_queries"] = (
          int(telemetry.get("detail_fsio_fallback_queries", 0)) + 1
        )
      for key, (read_mb, write_mb) in fsio_totals(jt).items():
        if key not in fsio:
          fsio[key] = [float(read_mb), float(write_mb)]
    except Exception:
      failed_parts.append("fsio")

  extend_fsio_payload_lists_with_peaks(fsio, jt)

  gpu_detail_from_metrics = _gpu_detail_from_metric_values(metric_values)
  gpu_detail = gpu_detail_from_metrics or _gpu_detail_from_jid_table(jt)
  # Per-device inventory always from host_data (metrics_data has aggregates only).
  if not gpu_detail.get("gpu_inventory"):
    try:
      gpu_detail["gpu_inventory"] = gpu_inventory_for_job_window(jt)
    except Exception:
      gpu_detail["gpu_inventory"] = []
      failed_parts.append("gpu_inventory")
  if telemetry is not None:
    if gpu_detail_from_metrics is not None:
      telemetry["detail_gpu_metrics_reused"] = (
        int(telemetry.get("detail_gpu_metrics_reused", 0)) + 1
      )
    else:
      telemetry["detail_gpu_fallback_queries"] = (
        int(telemetry.get("detail_gpu_fallback_queries", 0)) + 1
      )
  detail_fp = fingerprint
  if failed_parts:
    detail_fp = artifact_build_failure_fingerprint(
      stored_detail_fp, fingerprint
    )
  retry_parts = list(failed_parts) if detail_fp != fingerprint else []
  upsert_job_detail_artifact(
    jid=jid,
    artifact_kind=ARTIFACT_KIND_JOB_DETAIL,
    artifact_scope="",
    input_fingerprint=detail_fp,
    payload={
      "host_list": jt.acct_host_list,
      "schema": schema,
      "fsio": fsio,
      **gpu_detail,
    },
  )
  upsert_job_detail_artifact(
    jid=jid,
    artifact_kind=ARTIFACT_KIND_MULTIPRECISION_MIX,
    artifact_scope="",
    input_fingerprint=fingerprint,
    payload=_multiprecision_mix_payload(
      # Multiprecision pies are CPU/GPU job-scoped — never residual footer.
      metric_values,
      is_shared_node=False,
      no_data=_metric_no_data_map(job),
    ),
  )
  return retry_parts


def persist_job_detail_artifacts_for_jid(
  jid: str,
  context: dict[str, Any] | None = None,
) -> None:
  """
  Prewarm derived payloads for user-facing API paths.

  A failed FSIO / GPU-inventory sub-query or type-detail build stores its
  payload under a retry fingerprint (``artifact_build_failure_fingerprint``)
  so a later pass rebuilds it, until the retry budget is spent.

  Args:
    jid (str): String for jid.
    context (Optional[Dict[str, Any]]): Context, or None when absent.

  Returns:
    None

  Raises:
    ArtifactBuildFailedError: After storing rows, when a part failed and
      will be rebuilt by a later pass.

  Examples:
    >>> persist_job_detail_artifacts_for_jid("x", None)  # doctest: +SKIP
  """
  shared = context if isinstance(context, dict) else {}
  telemetry = (
    shared.get("_telemetry")
    if isinstance(shared.get("_telemetry"), dict)
    else None
  )
  job = shared.get("job")
  if job is None:
    job = (
      job_data.objects.filter(jid=jid)
      .prefetch_related("metrics_data_set")
      .first()
    )
    shared["job"] = job
  if not job:
    return
  jt = shared.get("jt")
  if jt is None:
    jt = HANDOFF.pop(jid) or open_job_table(jid, handoff=False)
    shared["jt"] = jt
  fingerprint = shared.get("detail_fingerprint")
  if fingerprint is None:
    fingerprint = compute_detail_input_fingerprint(job)
    shared["detail_fingerprint"] = fingerprint

  schema = getattr(job, "host_data_schema_json", None)
  if not isinstance(schema, dict) or not schema:
    schema = jt.schema or {}
  stored_fps = _load_detail_fingerprints(jid)
  type_detail_fps = {
    scope: fp
    for (kind, scope), fp in stored_fps.items()
    if kind == ARTIFACT_KIND_TYPE_DETAIL
  }
  retry_parts: list[str] = []
  if not (
    stored_fps.get((ARTIFACT_KIND_JOB_DETAIL, "")) == fingerprint
    and stored_fps.get((ARTIFACT_KIND_MULTIPRECISION_MIX, "")) == fingerprint
  ):
    with consumer_stage("job_detail"):
      retry_parts = _persist_job_detail_and_mix(
        jid,
        job,
        jt,
        schema,
        fingerprint,
        telemetry,
        stored_fps.get((ARTIFACT_KIND_JOB_DETAIL, "")),
      )

  for type_name in sorted((schema or {}).keys()):
    if type_detail_fps.get(type_name) == fingerprint:
      continue
    try:
      events_units = events_units_for_first_host(jt, type_name, jt.units)
      type_list = type_list_for_first_host(jt, type_name)
      with phase_profile.phase("plot_series"), consumer_stage("type_detail"):
        series = build_type_detail_series(
          jt, type_name, events_units, type_list
        )
      sp = plots.DevPlot(
        series,
        jt.acct_host_list,
        is_shared_node=bool(getattr(jt, "_shared_node", False)),
      )
      _series, plot_comp = sp.plot()
      with phase_profile.phase("bokeh"):
        tplot_item = json_item(plot_comp) if plot_comp is not None else None
      stats_data, schema_cols = stats_data_rows(series)
      upsert_job_detail_artifact(
        jid=jid,
        artifact_kind=ARTIFACT_KIND_TYPE_DETAIL,
        artifact_scope=type_name,
        input_fingerprint=fingerprint,
        payload={
          "type_name": type_name,
          "jobid": jid,
          "tplot_item": tplot_item,
          "stats_data": stats_data,
          "schema": schema_cols,
          "tplot_unavailable_reason": None
          if tplot_item is not None
          else "Type detail plot generation returned no data.",
        },
      )
    except Exception:
      logger.warning(
        "type_detail artifact prewarm failed jid=%s type=%s",
        jid,
        type_name,
        exc_info=True,
      )
      type_fp = artifact_build_failure_fingerprint(
        type_detail_fps.get(type_name), fingerprint
      )
      if type_fp != fingerprint:
        retry_parts.append(f"type_detail:{type_name}")
      upsert_job_detail_artifact(
        jid=jid,
        artifact_kind=ARTIFACT_KIND_TYPE_DETAIL,
        artifact_scope=type_name,
        input_fingerprint=type_fp,
        payload={
          "type_name": type_name,
          "jobid": jid,
          "tplot_item": None,
          "stats_data": [],
          "schema": [],
          "tplot_unavailable_reason": (
            "Type detail plot generation failed during artifact prewarm."
          ),
        },
      )
  if retry_parts:
    raise ArtifactBuildFailedError(jid, retry_parts)
