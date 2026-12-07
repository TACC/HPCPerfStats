"""
Shared analysis utilities: the job-like ``utils`` class (pmc/imc/cha type
resolution, ``get_type``), Bokeh axis/hover formatters in the cluster
timezone, and plain-decimal number formatting.

Attributes:
  local_timezone: ``local_timezone``.
  PLOT_MAX_POINTS_PER_HOST: Render resolution of one host series in a
    Summary or Type Detail plot; longer series go through
    :func:`decimate_minmax` before Bokeh. Independent of the fetch-side
    ``metrics_plot_aggregate_max_host_time_points`` budget.
  FIGURE_POINT_BUDGET: Point budget of one wide figure (Summary panel, Type
    Detail panel, Roofline scatter): above it each series keeps
    ``FIGURE_POINT_BUDGET // n_series`` points (:func:`figure_minmax_indices`).
  MIN_POINTS_PER_HOST: Fewest points a series keeps under the figure budget.
"""

from __future__ import annotations

import itertools
import math
import warnings
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
from bokeh.core.serialization import Serializer
from bokeh.models import (
  BasicTickFormatter,
  DatetimeTickFormatter,
  LinearAxis,
)

import hpcperfstats.dbload.lib.conf_parser as cfg
from hpcperfstats.analysis.metrics.lib.columnar.kernels import HostSeries

warnings.simplefilter(action="ignore", category=UserWarning)
warnings.simplefilter(action="ignore", category=FutureWarning)

local_timezone = cfg.get_timezone()

PLOT_MAX_POINTS_PER_HOST = 2000

FIGURE_POINT_BUDGET = 60_000

MIN_POINTS_PER_HOST = 100

# Canonical monitor typenames (see hpcperfstats.dbload.lib.monitor_naming); dual-read via resolve.
from hpcperfstats.dbload.lib.monitor_naming.canonical import (
  pmc_freq_for_typename,
)
from hpcperfstats.dbload.lib.monitor_naming.resolve import (
  cha_typename_priority,
  imc_types_probe_order,
  pmc_typename_priority,
  type_probe_names,
)


def _coerce_schema_typename_key(key: Any) -> Any:
  """
  Make jid schema keys hashable/set-safe (never raw lists from bad payloads).

  Args:
    key (Any): Key passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _coerce_schema_typename_key(None)  # doctest: +SKIP
  """
  if isinstance(key, str):
    return key
  if isinstance(key, (list, tuple, set)):
    return ",".join(str(v) for v in key)
  if isinstance(key, dict):
    try:
      import json

      return json.dumps(key, sort_keys=True, separators=(",", ":"))
    except TypeError:
      return str(key)
  return str(key)


def _pick_pmc_typename(schema_keys: Any) -> Any:
  """
  First PMC typename present in schema_keys (canonical + legacy priority).

  Args:
    schema_keys (Any): Schema keys passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _pick_pmc_typename(None)  # doctest: +SKIP
  """
  keys = {_coerce_schema_typename_key(k) for k in schema_keys}
  for typename in pmc_typename_priority():
    if typename in keys:
      return typename
  return None


class utils:
  """
  Minimal job-like wrapper exposing host stats, schemas and type resolution
  (pmc/imc/cha) for metrics and plots.

  There is no job-wide time axis: every host's series of a type carries its
  own sample times (:class:`HostSeries`).

  Attributes:
    cha: ``cha``.
    freq: ``freq``.
    imc: ``imc``.
    job: ``job``.
    pmc: ``pmc``.
  """

  def __init__(self, job: Any) -> None:
    """
    Resolve a job's pmc/imc/cha types and pmc frequency from its schemas.

    Args:
      job (Any): Job record (Django ``job_data`` or job-like mapping).

    Returns:
      None

    Examples:
      >>> utils(None)  # doctest: +SKIP
    """
    imc_list = list(imc_types_probe_order())
    cha_list = list(cha_typename_priority())
    self.job = job
    self.pmc = None
    self.imc = None
    self.cha = None
    self.freq = None
    sk = job.schemas.keys()
    pmc_pick = _pick_pmc_typename(sk)
    if pmc_pick is not None:
      self.pmc = pmc_pick
      self.freq = pmc_freq_for_typename(pmc_pick)
    for imc_typ in imc_list:
      if imc_typ in sk:
        self.imc = imc_typ
        break
    for cha_typ in cha_list:
      if cha_typ in sk:
        self.cha = cha_typ
        break

  def resolve_type(self, typename: Any) -> str | None:
    """
    Schema type a logical or legacy ``typename`` reads.

    ``"pmc"`` / ``"imc"`` / ``"cha"`` map to the resolved family; a name
    absent from the schemas probes ``type_probe_names`` (canonical and
    legacy aliases, e.g. ``"lnet"`` -> ``"host_lnet"``).

    Args:
      typename (Any): Type name or logical alias.

    Returns:
      str | None: Schema key, or None when no alias is in the schemas.

    Examples:
      >>> utils(None).resolve_type("lnet")  # doctest: +SKIP
      'host_lnet'
    """
    typename = {"imc": self.imc, "pmc": self.pmc, "cha": self.cha}.get(
      typename, typename
    )
    if not typename:
      return None
    if typename in self.job.schemas:
      return typename
    return next(
      (alt for alt in type_probe_names(typename) if alt in self.job.schemas),
      None,
    )

  def get_type(self, typename: Any, aggregate: bool = True) -> Any:
    """
    Return (schema, stats) for typename (e.g. pmc/imc/cha).

    ``stats`` maps host to its :class:`HostSeries` of the type (the host's
    own sample times; device mean on the columnar view, device sum when a
    host carries several device series), or to a per-device dict of series
    when ``aggregate`` is False. Returns (None, {}) if the type is absent.

    Args:
      typename (Any): Typename passed to this helper.
      aggregate (bool): Boolean flag for aggregate.

    Returns:
      Any: ``(schema, {host: HostSeries})``, ``(schema, {host: {device:
      HostSeries}})`` or ``(None, {})``.

    Examples:
      >>> utils().get_type(None, True)  # doctest: +SKIP
    """
    resolved_typename = self.resolve_type(typename)
    if resolved_typename is None:
      return None, {}
    schema = self.job.schemas[resolved_typename]
    stats = {}
    for hostname, host in self.job.hosts.items():
      # Some hosts may not expose this stats type (e.g. GPU-less nodes when
      # aggregating "nvidia_gpu"). Skip those hosts instead of raising KeyError.
      host_type_stats = host.stats.get(resolved_typename)
      if host_type_stats is None:
        continue
      series = [_read_only_series(host_type_stats[d]) for d in host_type_stats]
      if aggregate:
        stats[hostname] = series[0] if len(series) == 1 else _sum_series(series)
      else:
        stats[hostname] = dict(zip(host_type_stats, series, strict=True))
    return schema, stats


def _read_only(arr: Any, dtype: Any) -> np.ndarray:
  """
  Read-only view of a grid as ``dtype``, copying only when the dtype differs.

  Args:
    arr (Any): Array-like grid.
    dtype (Any): NumPy dtype of the view.

  Returns:
    np.ndarray: Array sharing memory with ``arr`` when it already has
    ``dtype``; a write through it raises instead of changing a shared grid.

  Examples:
    >>> a = np.zeros(3)
    >>> v = _read_only(a, np.float64)
    >>> v.base is a, v.flags.writeable
    (True, False)
  """
  view = np.asarray(arr, dtype=dtype).view()
  view.flags.writeable = False
  return view


def _read_only_series(s: HostSeries) -> HostSeries:
  """
  :class:`HostSeries` of read-only views (no copies).

  The columnar view's series are slices of the shared ``TypePivots`` grids,
  so a reader must not change them, and a copy per reader would multiply
  the pivot memory.

  Args:
    s (HostSeries): One host's series of one type.

  Returns:
    HostSeries: Same arrays as read-only views (float64 values, int64 us).

  Examples:
    >>> s = HostSeries(
    ...   np.zeros(1), np.zeros(1, np.int64), np.ones((1, 1)), np.ones((1, 1))
    ... )
    >>> _read_only_series(s).values.flags.writeable
    False
  """
  return HostSeries(
    _read_only(s.t_s, np.float64),
    _read_only(s.t_us, np.int64),
    _read_only(s.values, np.float64),
    _read_only(s.arc, np.float64),
  )


def _sum_series(series: list[HostSeries]) -> HostSeries:
  """
  Device sum of one host's series of one type (same sample times).

  Args:
    series (list[HostSeries]): Per-device series of one host.

  Returns:
    HostSeries: Values and arc summed over devices on the first series'
    times.

  Raises:
    ValueError: The devices were sampled at different times.

  Examples:
    >>> s = HostSeries(
    ...   np.zeros(1), np.zeros(1, np.int64), np.ones((1, 1)), np.ones((1, 1))
    ... )
    >>> _sum_series([s, s]).values.tolist()
    [[2.0]]
  """
  first = series[0]
  if any(not np.array_equal(s.t_us, first.t_us) for s in series[1:]):
    raise ValueError("device series of one host differ in sample times")
  return HostSeries(
    first.t_s,
    first.t_us,
    sum(s.values for s in series),
    sum(s.arc for s in series),
  )


def non_degenerate_y_range_for_series(
  series: Any,
  y_range_end: Any | None = None,
) -> Any:
  """
  Return (y_min, y_max) with NaN-safe non-degenerate bounds.

  Args:
    series (Any): Array-like of numeric values (NaN allowed).
    y_range_end (Any | None): Explicit upper bound, or None for
      ``1.1 * max``.

  Returns:
    Any: ``(float, float)`` with ``y_max > y_min``.

  Examples:
    >>> non_degenerate_y_range_for_series([1.0, 3.0])
    (0.0, 3.3000000000000003)
    >>> non_degenerate_y_range_for_series([float("nan")])
    (0.0, 1.0)
  """
  values = np.asarray(series, dtype=np.float64).reshape(-1)
  finite = values[np.isfinite(values)]
  y_min_value = float(finite.min()) if finite.size else float("nan")
  if y_range_end is None or (
    isinstance(y_range_end, float) and math.isnan(y_range_end)
  ):
    y_range_end = 1.1 * float(finite.max()) if finite.size else float("nan")
  y_range_start = y_min_value if y_min_value < 0 else 0.0
  if math.isnan(float(y_range_end)):
    y_range_end = 0.0
  if math.isnan(y_range_start):
    y_range_start = 0.0
  if y_range_end <= y_range_start:
    y_range_end = y_range_start + 1
  return float(y_range_start), float(y_range_end)


def format_plain_decimal(value: Any, precision: int = 2) -> Any:
  """
  Format a numeric value without scientific notation for Bokeh hovers.

  Args:
    value (Any): Value to inspect (typically a numeric scalar).
    precision (int): Integer value for precision.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> format_plain_decimal(1234.5)
    '1,234.50'
  """
  if value is None or value == "":
    return ""
  try:
    number = float(value)
  except TypeError, ValueError:
    return str(value)
  if not math.isfinite(number):
    return str(value)
  return f"{number:,.{precision}f}"


def _as_local_datetime(value: Any) -> datetime | None:
  """
  Coerce a plot time to a cluster-local aware datetime.

  Naive datetimes and naive ``numpy.datetime64`` are cluster wall clock
  (see :func:`timestamps_as_cluster_naive`); aware datetimes and epoch
  milliseconds convert from UTC.

  Args:
    value (Any): Datetime, ``numpy.datetime64``, epoch ms number or None.

  Returns:
    datetime | None: Local aware datetime.

  Examples:
    >>> _as_local_datetime(None) is None
    True
  """
  tz = ZoneInfo(local_timezone)
  if value is None or value == "":
    return None
  if isinstance(value, np.datetime64):
    if np.isnat(value):
      return None
    micros = int(value.astype("datetime64[us]").astype(np.int64))
    naive = datetime(1970, 1, 1) + timedelta(microseconds=micros)
    return naive.replace(tzinfo=tz)
  if isinstance(value, (int, float, np.integer, np.floating)):
    if not math.isfinite(float(value)):
      return None
    return datetime.fromtimestamp(float(value) / 1000.0, tz=UTC).astimezone(tz)
  if hasattr(value, "to_pydatetime"):
    value = value.to_pydatetime()
  if isinstance(value, datetime):
    return (
      value.replace(tzinfo=tz) if value.tzinfo is None else value.astimezone(tz)
    )
  return None


def format_cluster_hover_datetime(value: Any) -> Any:
  """
  Format a plot time in the configured cluster timezone (``H:MM AM``).

  Args:
    value (Any): Naive cluster-local datetime / ``datetime64``, aware
      datetime, or epoch milliseconds.

  Returns:
    Any: Formatted time, or ``""`` for None / empty.

  Examples:
    >>> format_cluster_hover_datetime(None)
    ''
  """
  local = _as_local_datetime(value)
  if local is None:
    return ""
  formatted = local.strftime("%I:%M %p")
  return formatted[1:] if formatted.startswith("0") else formatted


def timestamps_as_cluster_naive(times: Any) -> np.ndarray:
  """
  UTC sample times -> naive cluster wall clock (``datetime64[ms]``) for Bokeh.

  Bokeh's ``DatetimeTickFormatter`` has no timezone property and formats in
  UTC. Shifting to naive cluster local makes axis ticks match
  :func:`format_cluster_hover_datetime` without CustomJS.

  Args:
    times (Any): int64 epoch microseconds, ``datetime64`` array, or an
      iterable of aware datetimes.

  Returns:
    np.ndarray: ``datetime64[ms]`` naive local timestamps.

  Examples:
    >>> timestamps_as_cluster_naive(np.array([0], dtype=np.int64)).dtype
    dtype('<M8[ms]')
  """
  arr = np.asarray(times)
  if arr.dtype.kind == "M":
    micros = arr.astype("datetime64[us]").astype(np.int64)
  elif arr.dtype.kind in "iuf":
    micros = arr.astype(np.int64)
  else:
    micros = np.array(
      [
        round(
          (t if t.tzinfo else t.replace(tzinfo=UTC)).timestamp() * 1_000_000
        )
        for t in arr.tolist()
      ],
      dtype=np.int64,
    )
  tz = ZoneInfo(local_timezone)
  if micros.size == 0:
    return np.empty(0, dtype="datetime64[ms]")
  # One UTC offset per distinct second: DST-safe and cheap for dense axes.
  secs = micros // 1_000_000
  uniq, inverse = np.unique(secs, return_inverse=True)
  offsets = np.array(
    [
      int(
        datetime.fromtimestamp(int(s), tz=UTC)
        .astimezone(tz)
        .utcoffset()
        .total_seconds()
      )
      for s in uniq.tolist()
    ],
    dtype=np.int64,
  )
  local_us = micros + offsets[inverse] * 1_000_000
  return (local_us // 1000).astype("datetime64[ms]")


def decimate_minmax(times: Any, values: Any, max_points: int) -> np.ndarray:
  """
  Indices of one host series to plot, bounded by ``max_points``.

  A series of at most ``max_points`` samples keeps every index. A longer
  one is split into ``max_points // 3`` equal time buckets, and each
  bucket keeps its minimum and its maximum sample, so peaks and the global
  minimum and maximum stay visible, plus its first NaN sample when it has
  one, so a NaN gap still breaks the line (an all-NaN bucket keeps exactly
  one NaN). A tie keeps the earliest minimum and the latest maximum, so
  a constant bucket keeps its two ends. The caller indexes its time,
  value and hover columns with the result, which keeps them aligned.

  Args:
    times (Any): Sample times aligned with ``values``: integers (epoch
      microseconds) or ``datetime64``. Monotonic UTC times avoid DST
      folds in the bucketing.
    values (Any): Sample values (NaN marks a missing sample).
    max_points (int): Largest number of indices returned; at least 3.

  Returns:
    np.ndarray: Ascending ``int64`` indices into ``values``, so time order
    is kept when the input is time sorted.

  Raises:
    ValueError: ``max_points`` is below 3, or ``times`` and ``values``
      differ in length.

  Examples:
    >>> decimate_minmax([0, 1, 2], [5.0, 1.0, 3.0], 3).tolist()
    [0, 1, 2]
    >>> decimate_minmax(range(6), [0.0, 9.0, 1.0, 2.0, 8.0, 3.0], 3).tolist()
    [0, 1]
  """
  if max_points < 3:
    raise ValueError(f"max_points must be at least 3, got {max_points}")
  v = np.asarray(values, dtype=np.float64).reshape(-1)
  t = np.asarray(times).reshape(-1)
  if t.size != v.size:
    raise ValueError(f"{t.size} times for {v.size} values")
  n = v.size
  if n <= max_points:
    return np.arange(n, dtype=np.int64)
  if t.dtype.kind == "M":
    t = t.astype("datetime64[us]").astype(np.int64)
  t = t.astype(np.float64)
  n_buckets = max_points // 3
  t0 = t.min()
  span = t.max() - t0
  if span > 0:
    bucket = ((t - t0) * (n_buckets / span)).astype(np.int64)
    np.minimum(bucket, n_buckets - 1, out=bucket)
  else:
    bucket = np.arange(n, dtype=np.int64) * n_buckets // n
  # Within a bucket, values ascend and NaN sorts last (stable for ties).
  order = np.lexsort((v, bucket))
  sorted_bucket = bucket[order]
  starts = np.flatnonzero(
    np.concatenate(([True], sorted_bucket[1:] != sorted_bucket[:-1]))
  )
  sizes = np.diff(np.append(starts, n))
  n_valid = np.add.reduceat((~np.isnan(v[order])).astype(np.int64), starts)
  max_pos = starts + np.maximum(n_valid - 1, 0)
  nan_pos = (starts + n_valid)[n_valid < sizes]
  return np.unique(order[np.concatenate((starts, max_pos, nan_pos))])


def figure_minmax_indices(
  codes: Any, times: Any, values: Any
) -> list[np.ndarray]:
  """
  Kept row indices per series of one figure, under the figure point budget.

  Rows are grouped by ``codes`` (series ``0 .. codes.max()``) and sorted by
  time within a series. A figure of at most ``FIGURE_POINT_BUDGET`` rows
  decimates each series to ``PLOT_MAX_POINTS_PER_HOST`` points; a larger
  one to ``FIGURE_POINT_BUDGET // n_series`` points (``n_series`` counts
  series with rows), at least ``MIN_POINTS_PER_HOST`` and at most
  ``PLOT_MAX_POINTS_PER_HOST``. Each series goes through
  :func:`decimate_minmax`, so its peaks and NaN gaps stay visible.

  Args:
    codes (Any): Non-negative integer series code per row.
    times (Any): Sample time per row (integers or ``datetime64``).
    values (Any): Sample value per row (NaN marks a missing sample).

  Returns:
    list[np.ndarray]: One ``int64`` index array per code, in time order;
    empty for a code without rows.

  Examples:
    >>> idx = figure_minmax_indices([1, 0, 1], [5, 3, 4], [1.0, 2.0, 3.0])
    >>> [k.tolist() for k in idx]
    [[1], [2, 0]]
  """
  codes = np.asarray(codes, dtype=np.int64).reshape(-1)
  times = np.asarray(times).reshape(-1)
  values = np.asarray(values, dtype=np.float64).reshape(-1)
  if codes.size == 0:
    return []
  counts = np.bincount(codes)
  bounds = np.concatenate(([0], np.cumsum(counts)))
  cap = PLOT_MAX_POINTS_PER_HOST
  if codes.size > FIGURE_POINT_BUDGET:
    per_series = FIGURE_POINT_BUDGET // int(np.count_nonzero(counts))
    cap = min(cap, max(MIN_POINTS_PER_HOST, per_series))
  order = np.lexsort((times, codes))
  segs = (order[a:b] for a, b in itertools.pairwise(bounds))
  return [s[decimate_minmax(times[s], values[s], cap)] for s in segs]


class HoverStrings(list):
  """
  A ``list`` of hover strings that Bokeh serializes in one step.

  Bokeh encodes a plain ``list`` element by element (reference lookup and
  type dispatch per string). ``Serializer`` looks encoders up by exact type
  first, so this subclass is registered with :func:`_encode_hover_strings`,
  which returns the same JSON list in one step.
  """


def _encode_hover_strings(obj: HoverStrings, serializer: Serializer) -> Any:
  """
  Bokeh encoder for :class:`HoverStrings`: the list itself when every item
  is a ``str`` (each would encode to itself), else Bokeh's per-item encode.

  Args:
    obj (HoverStrings): Hover strings.
    serializer (Serializer): The running Bokeh serializer.

  Returns:
    Any: The JSON list Bokeh's ``list`` encoding gives.

  Examples:
    >>> _encode_hover_strings(HoverStrings(["1.50"]), Serializer())
    ['1.50']
  """
  if all(type(item) is str for item in obj):
    return list(obj)
  return [serializer.encode(item) for item in obj]


Serializer.register(HoverStrings, _encode_hover_strings)


def hover_plain_columns(
  times: Any,
  numeric: dict[str, Any],
) -> dict[str, list[str]]:
  """
  Pre-formatted hover columns so HoverTool needs no CustomJS.

  Args:
    times (Any): Naive cluster-local ``datetime64`` array (or None).
    numeric (dict[str, Any]): Column name to numeric array.

  Returns:
    dict[str, list[str]]: ``_hover_time`` (when ``times`` is given) and one
    ``<name>_plain`` :class:`HoverStrings` per numeric column.

  Examples:
    >>> hover_plain_columns(None, {"x": [1.5]})
    {'x_plain': ['1.50']}
  """
  out: dict[str, list[str]] = {}
  if times is not None:
    out["_hover_time"] = HoverStrings(_hover_time_strings(times))
  for name, values in numeric.items():
    out[f"{name}_plain"] = HoverStrings(plain_decimal_strings(values))
  return out


def plain_decimal_strings(values: Any) -> list[str]:
  """
  :func:`format_plain_decimal` of every value, formatting each distinct
  float64 bit pattern once (so ``-0.0`` and ``0.0`` stay distinct).

  Args:
    values (Any): Numeric values (None becomes NaN).

  Returns:
    list[str]: One string per value, as ``format_plain_decimal`` gives it.

  Examples:
    >>> plain_decimal_strings([1.5, 1.5, -0.0, None])
    ['1.50', '1.50', '-0.00', 'nan']
  """
  arr = np.ascontiguousarray(np.asarray(values, dtype=np.float64))
  bits, inverse = np.unique(arr.view(np.int64), return_inverse=True)
  labels = np.array(
    [format_plain_decimal(v) for v in bits.view(np.float64).tolist()],
    dtype=object,
  )
  return labels[inverse].tolist()


def _hover_time_strings(times: Any) -> list[str]:
  """
  :func:`format_cluster_hover_datetime` of every time, formatting each
  distinct minute once.

  The hover text of a naive ``datetime`` is its ``H:MM AM`` wall clock, so
  every sample of one minute shares it. Only ``datetime64[s|ms|us]``
  arrays whose values ``tolist`` to ``datetime`` (years 1-9999) take the
  per-minute path; anything else is formatted per element.

  Args:
    times (Any): Naive cluster-local times (``datetime64`` array or values
      ``format_cluster_hover_datetime`` accepts).

  Returns:
    list[str]: One string per time.

  Examples:
    >>> _hover_time_strings(
    ...   np.array(["2026-12-07T13:05:59", "NaT"], dtype="datetime64[s]")
    ... )
    ['1:05 PM', '']
  """
  arr = np.asarray(times)
  per_minute = (
    arr.ndim == 1
    and arr.dtype.kind == "M"
    and np.datetime_data(arr.dtype)[0] in ("s", "ms", "us")
  )
  nat = np.isnat(arr) if per_minute else None
  valid = arr[~nat] if per_minute else np.empty(0)
  if not valid.size or not all(
    isinstance(v.tolist(), datetime) for v in (valid.min(), valid.max())
  ):
    return [format_cluster_hover_datetime(t) for t in arr.tolist()]
  minutes = arr.astype("datetime64[us]").astype(np.int64) // 60_000_000
  minutes[nat] = np.iinfo(np.int64).min
  _keys, first, inverse = np.unique(
    minutes, return_index=True, return_inverse=True
  )
  labels = np.array(
    [format_cluster_hover_datetime(t) for t in arr[first].tolist()],
    dtype=object,
  )
  return labels[inverse].tolist()


def tz_aware_bokeh_tick_formatter() -> Any:
  """
  Datetime axis labels for cluster-naive plot times (no CustomJS / unsafe-eval).

  Callers must pass x values through ``timestamps_as_cluster_naive`` so tick
  strings match hover (cluster INI timezone).

  Returns:
    Any: ``DatetimeTickFormatter``.

  Examples:
    >>> tz_aware_bokeh_tick_formatter().hours
    '%I:%M %p'
  """
  return DatetimeTickFormatter(
    hours="%I:%M %p",
    minutes="%I:%M %p",
    hourmin="%I:%M %p",
    days="%m/%d",
    months="%b %Y",
  )


def new_plain_linear_tick_formatter() -> Any:
  """
  Bokeh tick labels without scientific notation (new instance per axis/plot).

  Returns:
    Any: ``BasicTickFormatter``.

  Examples:
    >>> new_plain_linear_tick_formatter().use_scientific
    False
  """
  return BasicTickFormatter(use_scientific=False, precision=2)


def new_plain_log_tick_formatter() -> Any:
  """
  Log-scale tick labels as plain decimals (``BasicTickFormatter``).

  Log ticks span decades, so the fixed precision is wide enough for a
  ``0.0001`` tick; BokehJS strips the trailing zeros (``0.01``, ``1000``).

  Returns:
    Any: ``BasicTickFormatter``.

  Examples:
    >>> f = new_plain_log_tick_formatter()
    >>> (f.use_scientific, f.precision)
    (False, 10)
  """
  return BasicTickFormatter(use_scientific=False, precision=10)


def set_linear_axes_plain_numeric(plot: Any) -> None:
  """
  Apply non-scientific tick formatters to every LinearAxis on the figure.

  Args:
    plot (Any): Bokeh figure.

  Returns:
    None

  Examples:
    >>> set_linear_axes_plain_numeric(None)  # doctest: +SKIP
  """
  for axis_list in (plot.xaxis, plot.yaxis):
    for ax in axis_list:
      if isinstance(ax, LinearAxis):
        ax.formatter = new_plain_linear_tick_formatter()
