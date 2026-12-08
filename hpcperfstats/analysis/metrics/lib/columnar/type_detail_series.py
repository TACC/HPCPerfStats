"""
K2/K3 type-detail series: the data half of ``DevPlot.plot`` and the
``stats_data`` table of the ``type_detail`` artifact, from a ColumnarJobTable.

Reads one type at a time with job-or-host-wide scope, all from the frame:
distinct ``(host, time)`` of that type, the type list of the first host,
and a ``Coalesce(SUM, 0)`` per sample for each event. ``(event, unit)``
pairs come from ``jid_table`` metadata (``units`` map) or the golden
fixture.

Attributes:
  _VALUE_METRIC_TYPES: Type names plotted from ``value`` instead of ``arc``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from hpcperfstats.analysis.metrics.lib.columnar import (
  consumed_series,
  segments as sg,
)
from hpcperfstats.analysis.metrics.lib.columnar.kernels import MODE_ORM
from hpcperfstats.analysis.metrics.lib.columnar.series_frame import SeriesFrame
from hpcperfstats.analysis.metrics.lib.sentinel_profile import (
  pmu_contended_rows,
)

# ``DevPlot.plot`` switches from ``arc`` to ``value`` for these type names.
_VALUE_METRIC_TYPES = ("mem", "nvidia_gpu", "amd_gpu")


@dataclass
class TypeDetailSeries:
  """
  Per-type series for Job Detail.

  Attributes:
    type_name: ``host_data.type``.
    frame: ``(host, time)`` base of the type with one column per plotted
      event (events with any missing sample are dropped, as in ``DevPlot``).
    events_units: ``(event, unit)`` pairs considered, in order.
    metric: ``arc`` or ``value`` column used.
  """

  type_name: str
  frame: SeriesFrame
  events_units: list[tuple[str, str]] = field(default_factory=list)
  metric: str = "arc"


def type_host_time(jt: Any, type_name: str) -> tuple[np.ndarray, np.ndarray]:
  """
  Distinct ``(host, time)`` of rows of ``type_name`` under the
  job-or-host-wide scope.

  Args:
    jt (Any): ColumnarJobTable.
    type_name (str): Type.

  Returns:
    tuple[np.ndarray, np.ndarray]: ``(host_id, time_us)`` sorted by host id
    then time.

  Examples:
    >>> type_host_time(jt, "host_cpu")  # doctest: +SKIP
  """
  idx = jt.index
  rows = idx.scoped_rows(
    type_name, idx.rows_for_series(idx.series_ids(type_name, None))
  )
  if rows.size == 0:
    return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.int64)
  f = jt.frame
  axis = f.time_axis()
  key = sg.distinct_host_time_keys(
    f.host_id, f.time_index(), len(f.hosts), axis.shape[0], rows
  )
  hosts = (key >> sg.TIME_BITS).astype(np.int64)
  times = axis[key & ((1 << sg.TIME_BITS) - 1)].astype(np.int64)
  return hosts, times


def type_list_for_first_host(jt: Any, type_name: str) -> list[str]:
  """
  ``[type_name]`` when the first accounting host has scoped rows of that
  type, else ``[]``.

  Args:
    jt (Any): ColumnarJobTable.
    type_name (str): Type.

  Returns:
    list[str]: Type list.

  Examples:
    >>> type_list_for_first_host(jt, "host_cpu")  # doctest: +SKIP
  """
  hosts = list(getattr(jt, "acct_host_list", []) or [])
  if not hosts:
    return []
  try:
    hid = jt.frame.hosts.index(str(hosts[0]))
  except ValueError:
    return []
  idx = jt.index
  rows = idx.scoped_rows(
    type_name, idx.rows_for_series(idx.series_ids(type_name, None))
  )
  if rows.size and bool((jt.frame.host_id[rows] == hid).any()):
    return [type_name]
  return []


def events_units_for_first_host(
  jt: Any, type_name: str, units: dict[tuple[str, str], str] | None
) -> list[tuple[str, str]]:
  """
  Distinct ``(event, unit)`` of the first accounting host for
  ``type_name``, sorted by event.

  Args:
    jt (Any): ColumnarJobTable.
    type_name (str): Type.
    units (dict[tuple[str, str], str] | None): ``(type, event) -> unit``
      metadata; events without an entry get ``""``.

  Returns:
    list[tuple[str, str]]: Pairs.

  Examples:
    >>> events_units_for_first_host(jt, "host_cpu", {})  # doctest: +SKIP
  """
  hosts = list(getattr(jt, "acct_host_list", []) or [])
  if not hosts:
    return []
  try:
    hid = jt.frame.hosts.index(str(hosts[0]))
  except ValueError:
    return []
  idx = jt.index
  f = jt.frame
  out: list[tuple[str, str]] = []
  for sid in idx.series_ids(type_name, None):
    rows = idx.scoped_rows(type_name, idx.rows_for_series([sid]))
    if rows.size and bool((f.host_id[rows] == hid).any()):
      event = f.series[sid][1]
      out.append((event, (units or {}).get((type_name, event), "")))
  return sorted(out)


def _base_event_reader(
  jt: Any, type_name: str, metric: str, frame: SeriesFrame
) -> Callable[[str], np.ndarray | None] | None:
  """
  Per-event ``Coalesce(SUM, 0)`` columns aligned with the type's base rows,
  read straight onto the base: every row's ``(host, time)`` maps to its base
  row through a dense ``host x time`` grid (at most four cells per base row)
  or else a sorted lookup, so an event costs one ``group_reduce`` and no
  aggregate decode or key join.

  The reader returns exactly what ``sum_per_sample(type_name, [event],
  metric, mode=MODE_ORM)`` joined on ``frame`` gives for events without
  monitor value sentinels (no gap states, nothing to fill): NaN where the
  event has no scoped row, ``0`` where it has rows but no finite value, else
  the row-order sum. It returns None for an event with sentinel rows or rows
  under a partial PMU_CONTENDED run, and the whole reader is None for a
  host-wide residual type; those go through ``sum_per_sample``.

  Args:
    jt (Any): ColumnarJobTable.
    type_name (str): Type.
    metric (str): ``arc`` or ``value``.
    frame (SeriesFrame): Base rows of the type (``type_host_time``).

  Returns:
    Callable[[str], np.ndarray | None] | None: Event -> column reader, or
    None when this type takes the ``sum_per_sample`` path.

  Examples:
    >>> _base_event_reader(jt, "host_cpu", "arc", frame)  # doctest: +SKIP
  """
  idx = jt.index
  f = jt.frame
  if idx.host_wide(type_name) or frame.empty:
    return None
  n_t = f.time_axis().shape[0]
  base_cells = frame.host_id * n_t + np.searchsorted(
    f.time_axis(), frame.time_us
  )
  # Hosts at offset sample times make the grid too sparse to allocate; the
  # base cells are then looked up in sorted order instead.
  grid = order = sorted_cells = None
  if len(f.hosts) * n_t <= 4 * len(frame):
    grid = np.full(len(f.hosts) * n_t, -1, dtype=np.int64)
    grid[base_cells] = np.arange(len(frame))
  else:
    order = np.argsort(base_cells)
    sorted_cells = base_cells[order]
  time_index = f.time_index()
  runs = jt.sentinel_runs()

  def read(event: str) -> np.ndarray | None:
    """
    Base-aligned column of ``event``, or None when it has sentinel rows or
    contended rows.

    Args:
      event (str): Event name.

    Returns:
      np.ndarray | None: float64 column (NaN where the event has no row).

    Examples:
      >>> read("user")  # doctest: +SKIP
    """
    rows = idx.scoped_rows(
      type_name, idx.rows_for_series(idx.series_ids(type_name, [event]))
    )
    out = np.full(len(frame), np.nan)
    if rows.size == 0:
      return out
    if f.sentinel[rows].any() or (
      runs and pmu_contended_rows(idx, type_name, rows, runs).any()
    ):
      return None
    cells = f.host_id[rows].astype(np.int64) * n_t + time_index[rows]
    base = (
      grid[cells]
      if grid is not None
      else order[np.searchsorted(sorted_cells, cells)]
    )
    vals = idx.values_at(metric, rows)
    valid = sg.finite_mask(vals)
    out[base] = 0.0
    keys, _counts, sums, _max = sg.group_reduce(base[valid], vals[valid])
    out[keys] = sums
    return out

  return read


def build_type_detail_series(
  jt: Any,
  type_name: str,
  events_units: Sequence[tuple[str, str]],
  type_list: Sequence[str] | None = None,
) -> TypeDetailSeries:
  """
  ``DevPlot.plot`` data: per-event ``Coalesce(SUM, 0)`` per sample joined on
  the type's ``(host, time)`` base, interior sentinel gaps interpolated
  within the job's fill limits; events with any missing cell are dropped
  and recorded as ``type_detail_dropped``, kept events under the caller's
  stage (``consumed_series``).

  Args:
    jt (Any): ColumnarJobTable.
    type_name (str): Type.
    events_units (Sequence[tuple[str, str]]): ``(event, unit)`` pairs.
    type_list (Sequence[str] | None): First-host type list (default:
      computed) that selects ``value`` for memory / GPU types.

  Returns:
    TypeDetailSeries: Base frame plus one column per kept event.

  Examples:
    >>> build_type_detail_series(
    ...   jt, "host_cpu", [("user", "%")]
    ... )  # doctest: +SKIP
  """
  hosts, times = type_host_time(jt, type_name)
  frame = SeriesFrame.from_base(hosts, times, jt.frame.hosts)
  types = (
    list(type_list)
    if type_list is not None
    else type_list_for_first_host(jt, type_name)
  )
  metric = (
    "value" if types and any(t in types for t in _VALUE_METRIC_TYPES) else "arc"
  )
  stage = consumed_series.current_stage()
  read = _base_event_reader(jt, type_name, metric, frame)
  for event, _unit in events_units:
    vals = read(event) if read is not None else None
    if vals is None:
      with consumed_series.recording_paused():
        agg = jt.index.sum_per_sample(
          type_name,
          [event],
          metric,
          mode=MODE_ORM,
          fill=jt.sentinel_settings(),
          runs=jt.sentinel_runs(),
        )
      vals = (
        frame.join_values(agg) if not agg.empty else np.full(len(frame), np.nan)
      )
    if np.isnan(vals).any():
      consumed_series.record_dropped(jt.frame.jid, type_name, event)
      continue
    consumed_series.record(jt.frame.jid, [(type_name, event)], stage=stage)
    frame.set(event, vals)
  return TypeDetailSeries(type_name, frame, list(events_units), metric)


def _timedelta_str(seconds: int) -> str:
  """
  ``str(pandas.Timedelta)`` for a whole number of seconds.

  Args:
    seconds (int): Non-negative seconds.

  Returns:
    str: ``"D days HH:MM:SS"``.

  Examples:
    >>> _timedelta_str(300)
    '0 days 00:05:00'
    >>> _timedelta_str(90061)
    '1 days 01:01:01'
  """
  s = int(seconds)
  days, rem = divmod(s, 86400)
  hours, rem = divmod(rem, 3600)
  minutes, secs = divmod(rem, 60)
  return f"{days} days {hours:02d}:{minutes:02d}:{secs:02d}"


def stats_data_rows(
  series: TypeDetailSeries,
) -> tuple[list[list[Any]], list[str]]:
  """
  The ``type_detail`` artifact ``stats_data``: mean of every kept event per
  offset from the first sample (``dt`` in whole seconds), as
  ``[[str(dt), [values…]], …]`` in ascending ``dt``.

  Args:
    series (TypeDetailSeries): Built series.

  Returns:
    tuple[list[list[Any]], list[str]]: Rows and the column order.

  Examples:
    >>> import numpy as np
    >>> f = SeriesFrame.from_base(
    ...   np.array([0, 1]), np.array([0, 60_000_000]), ["a", "b"]
    ... )
    >>> f.set("user", np.array([1.0, 3.0]))
    >>> stats_data_rows(TypeDetailSeries("host_cpu", f))
    ([['0 days 00:00:00', [1.0]], ['0 days 00:01:00', [3.0]]], ['user'])
  """
  frame = series.frame
  cols = list(frame.columns)
  if frame.empty or not cols:
    return [], cols
  t0 = int(frame.time_us[0])
  dt_s = (frame.time_us.astype(np.int64) - t0) // 1_000_000
  uniq, inverse = np.unique(dt_s, return_inverse=True)
  means = []
  for name in cols:
    vals = frame.columns[name]
    fin = ~np.isnan(vals)
    sums = np.bincount(inverse[fin], weights=vals[fin], minlength=uniq.shape[0])
    cnt = np.bincount(inverse[fin], minlength=uniq.shape[0])
    with np.errstate(invalid="ignore", divide="ignore"):
      means.append(np.where(cnt > 0, sums / np.maximum(cnt, 1), np.nan))
  values = np.column_stack(means).tolist()
  return [
    [_timedelta_str(d), v] for d, v in zip(uniq.tolist(), values, strict=True)
  ], cols
