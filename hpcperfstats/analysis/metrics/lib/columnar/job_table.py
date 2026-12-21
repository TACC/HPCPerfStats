"""
ColumnarJobTable: the ``jid_table`` data surface served from one JobFrame.

``jid_table`` keeps the job metadata reads (window, accounting hosts,
schema) on the ORM; every ``host_data`` read is answered here by a
:mod:`kernels` reduction over the frame fetched once per job. Accessors
return arrays and plain Python containers.

Attributes:
  _GPU_TYPES: GPU ``host_data.type`` names (DCGM blank filter on sums).
  HANDOFF: Process-wide metrics-to-prewarm table handoff.
  _JOB_ARC_SQL_FIRST: Order of ``sum_per_sample`` engines ``job_arc_value``
    tries: ``MODE_SQL`` first, then ``MODE_ORM`` (``Coalesce(SUM, 0)``).
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import numpy as np

from hpcperfstats.analysis.metrics.lib.columnar.detail_series import (
  _GPU_UTIL_EVENTS,
)
from hpcperfstats.analysis.metrics.lib.columnar.jobframe import JobFrame
from hpcperfstats.analysis.metrics.lib.columnar.kernels import (
  MODE_ORM,
  MODE_SQL,
  AggTable,
  FrameIndex,
  HostPivotStats,
  TypePivots,
  bucketed_job_value,
)
from hpcperfstats.analysis.metrics.lib.columnar.series_frame import inner_join
from hpcperfstats.analysis.metrics.lib.job_host_data_scope import (
  is_job_scoped_host_data_type,
  sane_counter_abs_limit,
)
from hpcperfstats.analysis.metrics.lib.sentinel_profile import (
  FoldQuality,
  SentinelConfig,
  align_gaps,
  sentinel_fold,
  sentinel_samples,
)
from hpcperfstats.analysis.metrics.lib.sentinel_reasons import (
  SentinelRun,
  load_sentinel_runs,
)
from hpcperfstats.analysis.metrics.lib.window_time import as_utc
from hpcperfstats.dbload.lib.monitor_naming.canonical import (
  GPU_STATS_TYPES,
  HOST_CPU_HW_TYPE,
)
from hpcperfstats.dbload.lib.monitor_naming.resolve import (
  canonical_event_name_for_type,
  events_probe_names,
  pmu_sharing_event_names,
  type_probe_names,
)
from hpcperfstats.lib.dcgm_blank import is_dcgm_numeric_blank

_GPU_TYPES = GPU_STATS_TYPES
_JOB_ARC_SQL_FIRST = (MODE_SQL, MODE_ORM)


@dataclass(frozen=True)
class HostTimeTable:
  """
  Distinct job-owned ``(host, time)`` pairs sorted by host then time.

  Attributes:
    host_id: Host id per row.
    time_us: Sample time per row (epoch µs).
    hosts: Host names by id (shared with the frame).
  """

  host_id: np.ndarray
  time_us: np.ndarray
  hosts: list[str]

  def __len__(self) -> int:
    """
    Row count.

    Returns:
      int: Rows.

    Examples:
      >>> import numpy as np
      >>> len(HostTimeTable(np.array([0]), np.array([1]), ["h"]))
      1
    """
    return int(self.host_id.shape[0])

  @property
  def empty(self) -> bool:
    """
    True without rows.

    Returns:
      bool: Emptiness.

    Examples:
      >>> import numpy as np
      >>> HostTimeTable(
      ...   np.array([], dtype=np.int64), np.array([], dtype=np.int64), []
      ... ).empty
      True
    """
    return self.host_id.shape[0] == 0

  def host_names(self) -> list[str]:
    """
    Host name per row.

    Returns:
      list[str]: Names.

    Examples:
      >>> import numpy as np
      >>> HostTimeTable(np.array([0]), np.array([1]), ["h"]).host_names()
      ['h']
    """
    return [self.hosts[int(i)] for i in self.host_id]


def _parse_dt(value: Any) -> datetime | None:
  """
  ISO text, epoch microseconds (golden fixtures) or datetime to an aware
  datetime.

  Args:
    value (Any): ISO text, int epoch µs, datetime or None.

  Returns:
    datetime | None: Parsed value.

  Examples:
    >>> _parse_dt("2026-01-01T00:00:00+00:00").year
    2026
    >>> _parse_dt(1_767_225_600_000_000).year
    2026
    >>> _parse_dt(None) is None
    True
  """
  if value is None or isinstance(value, datetime):
    return value
  if isinstance(value, (int, float)) and not isinstance(value, bool):
    return datetime.fromtimestamp(float(value) / 1_000_000.0, tz=UTC)
  return datetime.fromisoformat(str(value))


def _slot_delta_scale(base: dict[str, Any]) -> float:
  """
  Delta-total multiplier for a ``jid_table`` base filter.

  Thinned windows (``time__slots``) read ``time__slot_s`` seconds out of
  every slot spacing, so a summed per-sample ``delta`` covers only that
  fraction of the job; scaling by ``spacing / slot`` restores the total
  whatever the sampling cadence.

  Args:
    base (dict[str, Any]): ``jid_table._base_filter``.

  Returns:
    float: ``1.0`` unless thinned to two or more slots.

  Examples:
    >>> _slot_delta_scale({})
    1.0
    >>> from datetime import datetime, timedelta
    >>> t = datetime(2026, 1, 1)
    >>> _slot_delta_scale(
    ...   {"time__slots": [t, t + timedelta(minutes=3)], "time__slot_s": 60}
    ... )
    3.0
  """
  slots = base.get("time__slots") or []
  width = base.get("time__slot_s")
  if len(slots) < 2 or not width:
    return 1.0
  spacing = as_utc(slots[1]) - as_utc(slots[0])
  return max(1.0, spacing.total_seconds() / float(width))


def direct_perf_hosts(jt: Any) -> frozenset[str]:
  """
  Hosts whose ``host_cpu_hw`` rows come from a direct-perf reader.

  Only that reader (monitor 3.1+) publishes the PMU enabled-time lifetime
  and measures the lowercase Intel FP_ARITH, Grace ``arm_est_flops`` and
  ``arm_int*_ops`` keys; older monitors emit those keys as a constant 0
  they never measured. A host qualifies when a ``pmu_enabled_time`` sample
  has a positive ``arc`` rate; ``get_aggregate`` memoises the per-sample
  sums.

  Args:
    jt (Any): ``ColumnarJobTable`` (or a test double with
      ``get_aggregate`` and ``frame.hosts``), or None.

  Returns:
    frozenset[str]: Host names; empty without a table or such a sample.

  Examples:
    >>> direct_perf_hosts(None)
    frozenset()
  """
  if not getattr(jt, "_base_filter", None):
    return frozenset()
  agg = jt.get_aggregate(
    HOST_CPU_HW_TYPE, "arc", [pmu_sharing_event_names()[0]], fill=False
  )
  return frozenset(
    str(jt.frame.hosts[h]) for h in np.unique(agg.host_id[agg.sum_val > 0])
  )


class ColumnarJobTable:
  """
  Job view for metrics, Job Detail and plots backed by one JobFrame.

  Attributes:
    jid: Job id.
    frame: The JobFrame.
    index: Kernel query layer over ``frame``.
    host_list: Hosts with job-owned rows in the window (sorted).
    acct_host_list: Accounting hosts as ``host_data`` FQDNs.
    schema: ``type -> sorted events`` as ``jid_table.schema``.
    start_time: Window start.
    end_time: Window end.
    time_in: Sampled time axis for large jobs, or None.
    delta_scale: Multiplier for summed ``delta`` totals (1.0 unless the
      window was thinned to time slots: slot spacing / slot width).
    gpu_affinity_devs: ``{host: GPU devs}`` from ``gpu_devs_by_host_for_job``
      (hosts absent keep every GPU), one list for every host (golden
      fixtures), or None.
    units: ``(type, event) -> unit`` labels (type-detail plots).
    coalesce_zero: Aggregate rule for groups without a valid sample.
    _shared_node: Shared-node flag (affinity rows exist).
    _base_filter: ``jid_table._base_filter`` equivalent for legacy guards.
    _agg_memo: Per-table memo of aggregate results.
    _sentinel_runs: ``host_sentinel_summary`` runs of the job window, or
      None until :meth:`sentinel_runs` reads them from the database.
    sentinel_sink: ``FoldQuality`` records of the sentinel-aware folds since
      the caller last cleared it (``compute_metrics`` clears it per metric).
    sentinel_config: ``SentinelConfig`` for this job, None until first use.
  """

  def __init__(
    self,
    jid: str,
    frame: JobFrame,
    *,
    host_list: Sequence[str],
    acct_host_list: Sequence[str],
    schema: dict[str, list[str]] | None,
    start_time: Any,
    end_time: Any,
    time_in: Sequence[Any] | None = None,
    shared: bool = False,
    gpu_affinity_devs: Sequence[str]
    | Mapping[str, Sequence[str]]
    | None = None,
    units: dict[tuple[str, str], str] | None = None,
    coalesce_zero: bool = True,
    delta_scale: float = 1.0,
    sentinel_runs: Sequence[SentinelRun] | None = (),
  ) -> None:
    """
    Wrap a frame with the job metadata the consumers read from ``jid_table``.

    Args:
      jid (str): Job id.
      frame (JobFrame): Frame fetched for this job.
      host_list (Sequence[str]): Hosts with owned rows.
      acct_host_list (Sequence[str]): Accounting host FQDNs.
      schema (dict[str, list[str]] | None): Type to events.
      start_time (Any): Window start (datetime or ISO text).
      end_time (Any): Window end (datetime or ISO text).
      time_in (Sequence[Any] | None): Sampled times for large jobs.
      shared (bool): Shared-node job.
      gpu_affinity_devs (Sequence[str] | Mapping[str, Sequence[str]] |
        None): Allowed GPU devices per host (hosts absent keep every GPU),
        one list for every host, or None (unrestricted).
      units (dict[tuple[str, str], str] | None): ``(type, event) -> unit``
        labels for the type-detail plots.
      coalesce_zero (bool): Aggregate groups without a valid sample sum to
        ``0`` (job plots) or stay NaN (single-host plots).
      delta_scale (float): Multiplier for summed ``delta`` totals; a thinned
        window keeps ``slot / spacing`` of the time, so totals scale back up
        by ``spacing / slot``.
      sentinel_runs (Sequence[SentinelRun] | None): Monitor value-sentinel
        runs of the window; None reads them from ``host_sentinel_summary``
        on first use (live jobs), the default ``()`` means none (fixtures).

    Returns:
      None

    Examples:
      >>> t = ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... )
      >>> t.has_host_data()
      False
    """
    self.jid = str(jid)
    self.frame = frame
    self._shared_node = bool(shared)
    residual = [
      t for t, _e in frame.series if not is_job_scoped_host_data_type(t)
    ]
    self.gpu_affinity_devs: list[str] | dict[str, list[str]] | None = (
      None
      if gpu_affinity_devs is None
      else {str(h): [str(d) for d in v] for h, v in gpu_affinity_devs.items()}
      if isinstance(gpu_affinity_devs, Mapping)
      else [str(d) for d in gpu_affinity_devs]
    )
    self.index = FrameIndex(
      frame,
      shared=self._shared_node,
      residual_types=residual,
      gpu_affinity_devs=self.gpu_affinity_devs,
    )
    self.host_list = [str(h) for h in host_list]
    self.acct_host_list = [str(h) for h in acct_host_list]
    # ``jid_table`` probes one host for the schema; a GPU node that is not
    # ``host_list[0]`` must still expose its fetched types (jid 79282).
    self.schema = {t: list(evs) for t, evs in (schema or {}).items()}
    for typ, event in frame.series:
      events = self.schema.setdefault(typ, [])
      if event not in events:
        events.append(event)
    self.start_time = _parse_dt(start_time)
    self.end_time = _parse_dt(end_time)
    self.time_in = list(time_in) if time_in else None
    if self.acct_host_list and (self.start_time or self.time_in):
      if self.time_in:
        self._base_filter: dict[str, Any] = {
          "time__in": self.time_in,
          "host__in": self.acct_host_list,
        }
      else:
        self._base_filter = {
          "time__gte": self.start_time,
          "time__lte": self.end_time,
          "host__in": self.acct_host_list,
        }
    else:
      self._base_filter = {}
    self.units: dict[tuple[str, str], str] = dict(units or {})
    self.coalesce_zero = bool(coalesce_zero)
    self.delta_scale = float(delta_scale)
    self._agg_memo: dict[tuple[Any, ...], AggTable] = {}
    self._sentinel_runs: list[SentinelRun] | None = (
      None if sentinel_runs is None else list(sentinel_runs)
    )
    self.sentinel_sink: list[FoldQuality] = []
    self.sentinel_config: SentinelConfig | None = None

  def sentinel_fold_value(
    self,
    typ: str,
    events: Sequence[str],
    col: str,
    conv: float,
    *,
    nonnegative: bool = False,
    host_aggregate: str = "mean",
    align_events: Sequence[str] | None = None,
    host_ids: np.ndarray | None = None,
  ) -> tuple[bool, float | None]:
    """
    Sentinel-aware 5-minute fold of one probe type, when sentinels apply.

    Rows of ``typ`` / ``events`` with a sentinel code, or covered by a
    partial-device ``host_sentinel_summary`` run, go through
    ``sentinel_profile`` (bridges, intersection, scaling, gap fill, static
    hosts) and its quality record lands in :attr:`sentinel_sink`. Otherwise
    the caller keeps the legacy fold, so sentinel-free jobs are unchanged.
    Shared-node residual types keep the legacy fold (their hardware/``j:``
    collapse has no sentinel path).

    Args:
      typ (str): Concrete type name.
      events (Sequence[str]): Probe-expanded event names.
      col (str): ``arc`` (summed per sample) or ``value`` (row means).
      conv (float): Multiplier on bucket means.
      nonnegative (bool): Negative rows are not valid.
      host_aggregate (str): ``mean`` or ``sum`` across hosts.
      align_events (Sequence[str] | None): Events of the other side of a
        derived ratio; their sentinel gaps are gaps here too.
      host_ids (np.ndarray | None): Frame host ids the fold keeps, or None
        for every host.

    Returns:
      tuple[bool, float | None]: ``(handled, value)``; ``handled`` False
      means no sentinel evidence for this fold.

    Examples:
      >>> ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... ).sentinel_fold_value("host_ib", ["port_rcv_data"], "arc", 1.0)
      (False, None)
    """
    if not self._base_filter or self.index.host_wide(typ):
      return False, None
    self.sentinel_settings()

    runs = self.sentinel_runs()
    common: dict[str, Any] = {
      "limit": sane_counter_abs_limit(col) if col == "arc" else None,
      "nonnegative": nonnegative,
      "per_sample_sum": col == "arc",
      "config": self.sentinel_config,
    }
    other = (
      sentinel_samples(self.index, typ, list(align_events), col, runs, **common)
      if align_events
      else None
    )
    got = sentinel_samples(
      self.index,
      typ,
      list(events),
      col,
      runs,
      force=other is not None,
      **common,
    )
    if got is None:
      return False, None
    arrays, partial = got
    if other is not None:
      arrays = align_gaps(arrays, other[0])
    if host_ids is not None:
      keep = np.isin(arrays[0], host_ids)
      arrays = tuple(a[keep] for a in arrays)
    host, time_us, values, status, codes = arrays
    value, quality = sentinel_fold(
      host,
      time_us,
      values,
      status,
      codes,
      conv,
      typename=typ,
      host_names=self.frame.hosts,
      host_aggregate=host_aggregate,
      config=self.sentinel_config,
    )
    quality.partial_devices = partial
    self.sentinel_sink.append(quality)
    return True, value

  def sentinel_settings(self) -> SentinelConfig:
    """
    The job's ``[PIPELINE] metrics_sentinel_*`` tunables, read on first use
    and kept so folds and series fills share one snapshot.

    Returns:
      SentinelConfig: Tunables (tests may preset ``sentinel_config``).

    Examples:
      >>> t = ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... )
      >>> t.sentinel_config = SentinelConfig(fill_max_frac=0.2)
      >>> t.sentinel_settings().fill_max_frac
      0.2
    """
    if self.sentinel_config is None:
      self.sentinel_config = SentinelConfig.from_ini()
    return self.sentinel_config

  def sentinel_runs(self) -> list[SentinelRun]:
    """
    Value-sentinel runs overlapping the job window on the accounting hosts.

    Read once per table (one indexed side-table read, no ``host_data``
    scan) and kept, so the metrics, reasons and notes share one snapshot.

    Returns:
      list[SentinelRun]: Runs (empty for fixtures and windowless jobs).

    Examples:
      >>> ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... ).sentinel_runs()
      []
    """
    if self._sentinel_runs is None:
      self._sentinel_runs = load_sentinel_runs(
        self.acct_host_list, self.start_time, self.end_time
      )
    return self._sentinel_runs

  @classmethod
  def from_jid_table(
    cls, jt: Any, frame: JobFrame | None = None
  ) -> ColumnarJobTable:
    """
    Build from a live ``jid_table`` (fetching the frame when not given).

    Args:
      jt (Any): ``jid_table`` instance.
      frame (JobFrame | None): Pre-fetched frame.

    Returns:
      ColumnarJobTable: Table.

    Examples:
      >>> ColumnarJobTable.from_jid_table(jt)  # doctest: +SKIP
    """
    if frame is None:
      from hpcperfstats.analysis.metrics.lib.columnar.copy_fetch import (
        fetch_job_frame,
      )

      frame = fetch_job_frame(jt)
    base = getattr(jt, "_base_filter", None) or {}
    aff = getattr(jt, "_gpu_affinity_devs_cached", None)
    return cls(
      str(getattr(jt, "jid", "")),
      frame,
      host_list=getattr(jt, "host_list", None) or [],
      acct_host_list=getattr(jt, "acct_host_list", None) or [],
      schema=getattr(jt, "schema", None) or {},
      start_time=getattr(jt, "start_time", None),
      end_time=getattr(jt, "end_time", None),
      time_in=base.get("time__in") or base.get("time__slots"),
      delta_scale=_slot_delta_scale(base),
      shared=bool(getattr(jt, "_shared_node", False)),
      gpu_affinity_devs=aff() if callable(aff) else None,
      units=getattr(jt, "units", None) or {},
      sentinel_runs=None,
    )

  def __enter__(self) -> ColumnarJobTable:
    """
    Context-manager entry (no resources to acquire).

    Returns:
      ColumnarJobTable: self.

    Examples:
      >>> with ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... ) as t:
      ...   t.jid
      '1'
    """
    return self

  def __exit__(self, *exc: Any) -> None:
    """
    Context-manager exit (no-op).

    Args:
      *exc (Any): Exception triple, ignored.

    Returns:
      None

    Examples:
      >>> ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... ).__exit__(None, None, None)
    """
    return None

  def has_host_data(self) -> bool:
    """
    ``jt._host_data_qs().exists()``: any job-owned row in the window.

    Returns:
      bool: Presence of owned rows.

    Examples:
      >>> ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... ).has_host_data()
      False
    """
    return bool(self._base_filter) and bool(self.index.owned.any())

  def get_host_time(self) -> HostTimeTable:
    """
    Distinct owned ``(host, time)`` pairs of the job.

    Returns:
      HostTimeTable: Sorted pairs.

    Examples:
      >>> ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... ).get_host_time().empty
      True
    """
    if not self._base_filter or not self.acct_host_list:
      return HostTimeTable(
        np.empty(0, dtype=np.int64),
        np.empty(0, dtype=np.int64),
        self.frame.hosts,
      )
    h, t = self.index.host_time_keys()
    return HostTimeTable(h, t, self.frame.hosts)

  def distinct_time_count(self) -> int:
    """
    Sum over hosts of distinct owned sample times (``per_host_distinct_time_sum``).

    Returns:
      int: Count.

    Examples:
      >>> ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... ).distinct_time_count()
      0
    """
    return self.index.distinct_time_count_per_host_sum()

  def get_aggregate(
    self,
    typ: str,
    val_col: str,
    events: Sequence[str],
    conv: float = 1.0,
    *,
    group_by_dev: bool = False,
    fill: bool = True,
  ) -> AggTable:
    """
    Per-sample sums of ``val_col`` for the first probe type with rows.

    One rule applies to every sample: a group exists for every scoped
    sample that is not a monitor value sentinel, NULL samples (and ``arc`` /
    ``delta`` samples at or above the sane ceiling) do not contribute, and a
    group without a contribution sums to ``0``. ``value`` is never
    ceiling-filtered (peak FLOP/s and cumulative byte counters exceed
    1e13). GPU types drop rows whose ``val_col`` is a DCGM blank
    sentinel (``dcgm_blank_mask``), keep only the GPU affinity devices (per host,
    at both grains) and never apply the ceiling; ``group_by_dev`` keeps
    devices. Shared-node residual
    types collapse hardware / ``j:`` copies per event. A sample with an
    unreadable summed event, or under a partial PMU_CONTENDED run of the
    job's own series (:meth:`sentinel_runs`), is a gap, never a partial
    sum; series readers (``fill``) get interior gaps interpolated within
    the fold's ``metrics_sentinel_fill_*`` limits, peak readers pass
    ``fill=False``.

    Args:
      typ (str): Type name or alias.
      val_col (str): ``arc``, ``value`` or ``delta``.
      events (Sequence[str]): Event names (probe-expanded here).
      conv (float): Multiplier.
      group_by_dev (bool): Per-device rows.
      fill (bool): Interpolate interior sentinel gaps (plot series); False
        for peaks, which must be measured samples.

    Returns:
      AggTable: Sorted rows (empty when nothing matched).

    Examples:
      >>> ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... ).get_aggregate("host_cpu", "arc", ["user"]).empty
      True
    """
    probed = events_probe_names(list(events), typ=typ)
    key = (
      str(typ),
      str(val_col),
      tuple(probed),
      round(float(conv), 12),
      bool(group_by_dev),
      bool(fill),
    )
    hit = self._agg_memo.get(key)
    if hit is not None:
      return hit
    out = AggTable.zero(by_dev=group_by_dev)
    if (
      self._base_filter
      and self.acct_host_list
      and val_col in ("arc", "value", "delta")
    ):
      candidates = type_probe_names(typ)
      reject_blank = typ in _GPU_TYPES or any(
        t in _GPU_TYPES for t in candidates
      )
      # The sane ceiling guards rates and deltas; ``value`` gauges and raw
      # counters legitimately exceed 1e13 (peak FLOP/s, cumulative bytes).
      limit = (
        sane_counter_abs_limit(val_col)
        if val_col in ("arc", "delta") and not reject_blank
        else None
      )
      for ct in candidates:
        agg = self.index.sum_per_sample(
          ct,
          probed,
          val_col,
          mode=MODE_ORM,
          conv=conv,
          reject_dcgm_blank=reject_blank,
          by_dev=group_by_dev,
          dev_filter=reject_blank,
          limit=limit,
          coalesce_zero=self.coalesce_zero,
          fill=self.sentinel_settings() if fill else None,
          runs=self.sentinel_runs(),
        )
        if not agg.empty:
          out = agg
          break
    self._agg_memo[key] = out
    return out

  def job_arc_value(
    self,
    typ: str,
    events: Sequence[str],
    conv: float,
    *,
    nonnegative: bool = False,
    host_aggregate: str = "mean",
    align_events: Sequence[str] | None = None,
    hosts: Collection[str] | None = None,
  ) -> float | None:
    """
    ``Metrics.job_arc`` for one concrete probe type: ``MODE_SQL`` sample
    sums, else ``MODE_ORM`` ``Coalesce(SUM, 0)`` sums, then the 5-minute
    fold.

    Args:
      typ (str): Concrete type name.
      events (Sequence[str]): Probe-expanded event names.
      conv (float): Multiplier.
      nonnegative (bool): Drop negative ``arc`` samples.
      host_aggregate (str): ``mean`` or ``sum`` across hosts.
      align_events (Sequence[str] | None): Other side of a derived ratio
        (see :meth:`sentinel_fold_value`).
      hosts (Collection[str] | None): Host names whose samples count (for
        example :func:`direct_perf_hosts`), or None for every host.

    Returns:
      float | None: Metric value or None without samples.

    Examples:
      >>> ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... ).job_arc_value("host_cpu", ["user"], 0.01) is None
      True
    """
    host_ids = (
      None
      if hosts is None
      else np.flatnonzero(np.isin(np.asarray(self.frame.hosts), list(hosts)))
    )
    if (
      not self._base_filter
      or not self.acct_host_list
      or (host_ids is not None and not host_ids.size)
    ):
      return None
    handled, value = self.sentinel_fold_value(
      typ,
      events,
      "arc",
      conv,
      nonnegative=nonnegative,
      host_aggregate=host_aggregate,
      align_events=align_events,
      host_ids=host_ids,
    )
    if handled:
      return value
    for mode in _JOB_ARC_SQL_FIRST:
      agg = self.index.sum_per_sample(
        typ, list(events), "arc", mode=mode, nonnegative=nonnegative
      )
      keep = slice(None) if host_ids is None else np.isin(agg.host_id, host_ids)
      if not agg.host_id[keep].size:
        continue
      return bucketed_job_value(
        agg.host_id[keep],
        agg.time_us[keep],
        agg.sum_val[keep],
        conv,
        host_aggregate=host_aggregate,
      )
    return None

  def sample_sums_orm(
    self,
    typ: str,
    events: Sequence[str],
    col: str,
    *,
    nonnegative: bool = False,
    align_events: Sequence[str] = (),
  ) -> AggTable:
    """
    Per-sample ``Coalesce(SUM, 0)`` sums of ``col`` over ``events``.

    With ``align_events`` (the other side of a ratio) and sentinel rows in
    the frame, only samples that are not a gap over ``events`` plus
    ``align_events`` are kept, so both sides cover the same samples.

    Args:
      typ (str): Concrete type name.
      events (Sequence[str]): Probe-expanded events.
      col (str): Column.
      nonnegative (bool): ``SUM FILTER (col >= 0)``.
      align_events (Sequence[str]): Probe-expanded events whose sentinel
        gaps are gaps here too.

    Returns:
      AggTable: Rows (empty when no scoped row exists).

    Examples:
      >>> ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... ).sample_sums_orm("host_cpu", ["user"], "arc").empty
      True
    """
    if not self._base_filter or not self.acct_host_list:
      return AggTable.zero()
    agg = self.index.sum_per_sample(
      typ, list(events), col, mode=MODE_ORM, nonnegative=nonnegative
    )
    if not align_events or agg.empty or not self.frame.sentinel.any():
      return agg
    both = self.index.sum_per_sample(
      typ,
      [*events, *align_events],
      col,
      mode=MODE_ORM,
      nonnegative=nonnegative,
    )
    li, _ri = inner_join(agg, both)
    return AggTable(agg.host_id[li], agg.time_us[li], agg.sum_val[li])

  def raw_rows(
    self,
    typ: str,
    events: Sequence[str],
    col: str,
  ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Scoped raw samples ``(host_id, time_us, value)``, NaN for NULL.

    Args:
      typ (str): Concrete type name.
      events (Sequence[str]): Probe-expanded events.
      col (str): Column.

    Returns:
      tuple[np.ndarray, np.ndarray, np.ndarray]: Arrays (NaN for NULL).

    Examples:
      >>> ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... ).raw_rows("nvidia_gpu", ["gpu_util"], "value")[2].shape
      (0,)
    """
    if not self._base_filter or not self.acct_host_list:
      e = np.empty(0, dtype=np.int64)
      return e, e.copy(), np.empty(0, dtype=np.float64)
    return self.index.raw_rows(typ, list(events), col)

  def _delta_by_event(
    self, alias: str, events: Sequence[str]
  ) -> dict[str, float]:
    """
    First probe type with delta sums; events canonicalised and merged.

    Args:
      alias (str): Canonical type alias (``lustre_llite`` …).
      events (Sequence[str]): Canonical event names.

    Returns:
      dict[str, float]: Canonical event to delta sum (empty when none).

    Examples:
      >>> ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... )._delta_by_event("lustre_llite", ["vfs_read_bytes"])
      {}
    """
    if not self._base_filter or not self.acct_host_list:
      return {}
    for typ in type_probe_names(alias):
      probed = events_probe_names(list(events), typ=typ)
      sums = self.index.delta_sum_by_event(typ, probed)
      if not sums:
        continue
      out: dict[str, float] = {}
      for ev, total in sums.items():
        canon = canonical_event_name_for_type(typ, str(ev))
        out[canon] = out.get(canon, 0.0) + float(total) * self.delta_scale
      return dict(sorted(out.items()))
    return {}

  def get_llite_delta_by_event(self) -> dict[str, float]:
    """
    Lustre llite byte deltas summed per event, keyed by event name.

    Returns:
      dict[str, float]: Canonical ``vfs_*`` byte deltas.

    Examples:
      >>> ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... ).get_llite_delta_by_event()
      {}
    """
    return self._delta_by_event(
      "lustre_llite", ["vfs_read_bytes", "vfs_write_bytes"]
    )

  def get_beegfs_delta_by_event(self) -> dict[str, float]:
    """
    BeeGFS byte deltas summed per event, keyed by event name.

    Returns:
      dict[str, float]: Canonical byte deltas.

    Examples:
      >>> ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... ).get_beegfs_delta_by_event()
      {}
    """
    return self._delta_by_event(
      "beegfs_client", ["vfs_read_bytes", "vfs_write_bytes"]
    )

  def get_nfs_delta_totals_mb(self) -> list[float] | None:
    """
    NFS read / write delta totals in MB: ``[read_mb, write_mb]`` or None.

    Returns:
      list[float] | None: Totals, or None when both are zero / absent.

    Examples:
      >>> ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... ).get_nfs_delta_totals_mb() is None
      True
    """
    read_events = ("normal_read", "direct_read", "server_read")
    write_events = ("normal_write", "direct_write", "server_write")
    if not self._base_filter or not self.acct_host_list:
      return None
    rows: dict[str, float] = {}
    for typ in type_probe_names("nfs"):
      rows = self.index.delta_sum_by_event(typ, [*read_events, *write_events])
      if rows:
        break
    if not rows:
      return None
    scale = self.delta_scale
    read_total = sum(v for e, v in rows.items() if e in read_events) * scale
    write_total = sum(v for e, v in rows.items() if e in write_events) * scale
    if read_total == 0.0 and write_total == 0.0:
      return None
    return [read_total / (1024 * 1024), write_total / (1024 * 1024)]

  def gpu_util_rows(
    self, gpu_typ: str, events: Sequence[str]
  ) -> list[dict[str, Any]]:
    """
    Count / Max / Avg of GPU ``value`` per ``(host, dev, event)``.

    Args:
      gpu_typ (str): GPU type.
      events (Sequence[str]): Util event names.

    Returns:
      list[dict[str, Any]]: Rows ``host, dev, event, cnt, vmax, vmean``.

    Examples:
      >>> ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... ).gpu_util_rows("nvidia_gpu", ["gpu_util"])
      []
    """
    if not self._base_filter or not self.acct_host_list:
      return []
    st = self.index.gpu_group_stats(gpu_typ, list(events))
    f = self.frame
    return [
      {
        "host": f.hosts[int(h)],
        "dev": f.devs[abs(int(d))]
        if int(d) >= 0
        else f"j:{f.devs[abs(int(d))]}",
        "event": f.series[int(s)][1],
        "cnt": int(c),
        "vmax": float(mx),
        "vmean": float(mn),
      }
      for h, d, s, c, mx, mn in zip(
        st.host_id,
        st.dev_id,
        st.series_id,
        st.count,
        st.vmax,
        st.vmean,
        strict=True,
      )
    ]

  def gpu_max_per_host(self, gpu_typ: str, event: str) -> list[dict[str, Any]]:
    """
    ``Max(value)`` of one GPU event per host.

    Args:
      gpu_typ (str): GPU type.
      event (str): Event name (``gpu_count``).

    Returns:
      list[dict[str, Any]]: Rows ``host, mv``.

    Examples:
      >>> ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... ).gpu_max_per_host("nvidia_gpu", "gpu_count")
      []
    """
    if not self._base_filter or not self.acct_host_list:
      return []
    st = self.index.gpu_group_stats(
      gpu_typ, [event], group_dev=False, group_event=False
    )
    return [
      {"host": self.frame.hosts[int(h)], "mv": float(mx)}
      for h, mx in zip(st.host_id, st.vmax, strict=True)
    ]

  def gpu_max_per_host_dev(
    self, gpu_typ: str, event: str
  ) -> list[dict[str, Any]]:
    """
    ``Max(value)`` of one GPU event per ``(host, dev)``.

    Args:
      gpu_typ (str): GPU type.
      event (str): Event name (``power_usage``).

    Returns:
      list[dict[str, Any]]: Rows ``host, dev, pmax``.

    Examples:
      >>> ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... ).gpu_max_per_host_dev("nvidia_gpu", "power_usage")
      []
    """
    if not self._base_filter or not self.acct_host_list:
      return []
    st = self.index.gpu_group_stats(
      gpu_typ, [event], group_dev=True, group_event=False
    )
    f = self.frame
    return [
      {
        "host": f.hosts[int(h)],
        "dev": f.devs[abs(int(d))]
        if int(d) >= 0
        else f"j:{f.devs[abs(int(d))]}",
        "pmax": float(mx),
      }
      for h, d, mx in zip(st.host_id, st.dev_id, st.vmax, strict=True)
    ]

  def gpu_count_by_host(self, precedence: Sequence[str]) -> dict[str, int]:
    """
    GPUs per host under one rule: a host scoped by an affinity row counts
    its ``gpu_list``; every other host counts its ``max(gpu_count)``, never
    fewer than its devices with util rows (``gpu_count`` is a slow-tier key
    a window can miss, and can read 0 or low), for the first vendor with
    util rows, the one the util sum reads; with no util rows, the first
    vendor with a positive count. A single list (golden fixtures) applies
    to every accounting host.

    Args:
      precedence (Sequence[str]): GPU type precedence.

    Returns:
      dict[str, int]: Host name to GPU count (hosts without a count are
      absent).

    Examples:
      >>> ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... ).gpu_count_by_host(("nvidia_gpu",))
      {}
    """
    aff = self.gpu_affinity_devs
    if isinstance(aff, list):
      return {str(h): len(aff) for h in self.acct_host_list}
    scoped = {h: len(devs) for h, devs in (aff or {}).items()}
    fallback: dict[str, int] = {}
    for gpu_typ in precedence if self.acct_host_list else ():
      devs: dict[str, set[str]] = {}
      for r in self.gpu_util_rows(gpu_typ, _GPU_UTIL_EVENTS):
        devs.setdefault(r["host"], set()).add(r["dev"])
      counts = {h: len(d) for h, d in devs.items()}
      for r in self.gpu_max_per_host(gpu_typ, "gpu_count"):
        if not is_dcgm_numeric_blank(r["mv"]):
          counts[r["host"]] = max(counts.get(r["host"], 0), round(r["mv"]))
      inventory = {h: n for h, n in counts.items() if h not in scoped}
      if devs:
        return scoped | inventory
      if not sum(fallback.values()):
        fallback = inventory
    return scoped | fallback

  def gpu_count_total(self, precedence: Sequence[str]) -> int | None:
    """
    ``gpu_count_total_for_job_window``: the sum of :meth:`gpu_count_by_host`
    (a single list, from golden fixtures, counts once). The util sum then
    never covers a GPU the count left out.

    Args:
      precedence (Sequence[str]): GPU type precedence.

    Returns:
      int | None: Total GPUs, or None with no count and no affinity rows.

    Examples:
      >>> ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... ).gpu_count_total(("nvidia_gpu",)) is None
      True
    """
    aff = self.gpu_affinity_devs
    if isinstance(aff, list):
      return len(aff)
    total = sum(self.gpu_count_by_host(precedence).values())
    return total if total or aff else None

  def metrics_view(self) -> Any:
    """
    Per-host series per type for the ``Metrics`` folds.

    ``view.schemas`` lists every type; ``hosts[h].stats`` are lazy mappings
    over one :class:`kernels.TypePivots` (also ``view.pivots``, which the
    cluster metrics bin), so a type is pivoted once, for every host, when a
    metric first reads it, and types no metric reads are never pivoted.
    Each host's series of a type is on that host's own sample times of the
    type; there is no job-wide time axis.

    Returns:
      Any: Object with ``jid``, ``hosts``, ``schemas``, ``pivots`` and
      ``per_host_distinct_time_sum``.

    Examples:
      >>> v = ColumnarJobTable(
      ...   "1",
      ...   JobFrame.from_records("1", []),
      ...   host_list=[],
      ...   acct_host_list=[],
      ...   schema={},
      ...   start_time=None,
      ...   end_time=None,
      ... ).metrics_view()
      >>> v.per_host_distinct_time_sum
      0
    """
    from hpcperfstats.analysis.metrics.lib.metrics import (
      _coerce_metrics_identity_str,
      _Host,
      _Schema,
    )

    view = _ColumnarMetricsView(self.jid)
    if not self.has_host_data():
      return view
    view.per_host_distinct_time_sum = self.distinct_time_count()
    events: dict[str, list[str]] = {}
    for raw_typename, raw_events in self.schema.items():
      typename = _coerce_metrics_identity_str(raw_typename)
      events[typename] = [
        _coerce_metrics_identity_str(e) for e in (raw_events or [])
      ]
      view.schemas[typename] = _Schema(events[typename])
    view.pivots = TypePivots(self.index, events)
    view.sentinel_runs = self.sentinel_runs
    view.direct_perf_hosts = lambda: direct_perf_hosts(self)
    for hid in np.unique(self.frame.host_id[self.index.owned]).tolist():
      host = _Host()
      host.stats = HostPivotStats(view.pivots, hid)
      view.hosts[_coerce_metrics_identity_str(self.frame.hosts[hid])] = host
    return view


def open_job_table(job: Any, *, handoff: bool = True) -> ColumnarJobTable:
  """
  Build the per-job table: ``jid_table`` metadata reads plus one COPY fetch.

  The table is also stored in :data:`HANDOFF` so the detail / plot prewarm
  of the same jid reuses the frame (one fetch per job).

  Args:
    job (Any): Job-like object with ``jid`` (candidate ref or model).
    handoff (bool): Register the table for the prewarm stage.

  Returns:
    ColumnarJobTable: Table (empty frame when the job has no window).

  Examples:
    >>> open_job_table(job_ref)  # doctest: +SKIP
  """
  from hpcperfstats.analysis.metrics.lib.gen import jid_table as jt_mod
  from hpcperfstats.analysis.metrics.lib.phase_profile import phase

  jid = str(getattr(job, "jid", job))
  with jt_mod.jid_table(jid) as jt, phase("db_fetch"):
    table = ColumnarJobTable.from_jid_table(jt)
  if handoff:
    HANDOFF.put(table)
  return table


def host_data_table(
  host_fqdn: str, start_time: Any, end_time: Any
) -> ColumnarJobTable:
  """
  Single-host table for the host plot: every ``host_data`` row of one host
  in a time range, no job scope.

  Groups without a valid sample stay NaN (``coalesce_zero=False``), as the
  single-host aggregates did.

  Args:
    host_fqdn (str): Host FQDN.
    start_time (Any): Window start.
    end_time (Any): Window end.

  Returns:
    ColumnarJobTable: Table whose ``jid`` is the short host name.

  Examples:
    >>> host_data_table("c1.cluster", start, end)  # doctest: +SKIP
  """
  from types import SimpleNamespace

  from hpcperfstats.analysis.metrics.lib.columnar.copy_fetch import (
    fetch_job_frame,
  )

  start = _parse_dt(start_time)
  end = _parse_dt(end_time)
  base = {"time__gte": start, "time__lte": end, "host__in": [str(host_fqdn)]}
  probe = SimpleNamespace(
    jid="",
    acct_host_list=[str(host_fqdn)],
    _base_filter=base,
    _host_data_time_filter_kwargs=lambda: {
      "time__gte": start,
      "time__lte": end,
    },
    _shared_node=False,
  )
  frame = fetch_job_frame(probe, job_scoped=False)
  return ColumnarJobTable(
    str(host_fqdn).split(".")[0].replace("-", "_"),
    frame,
    host_list=[str(host_fqdn)],
    acct_host_list=[str(host_fqdn)],
    schema=frame.schema(),
    start_time=start,
    end_time=end,
    coalesce_zero=False,
  )


class _ColumnarMetricsView:
  """
  Job-like object consumed by ``gen.utils.utils`` and the complex metrics.

  Attributes:
    jid: Job id.
    hosts: Host name to ``_Host`` (stats by type, a lazy
      ``kernels.HostPivotStats`` once built).
    schemas: Type name to ``_Schema``.
    pivots: The job's ``kernels.TypePivots`` (None without host data);
      the cluster peak metrics bin its pairs.
    sentinel_runs: Callable returning the job's ``host_sentinel_summary``
      runs (``ColumnarJobTable.sentinel_runs``, read on first call; none
      by default); the node imbalances drop PMU_CONTENDED gap samples.
    direct_perf_hosts: Callable returning the job's
      :func:`direct_perf_hosts` (none by default); ``flops_node_imbalance``
      compares only those hosts on the PMU-gated FLOP families.
    per_host_distinct_time_sum: Sample count for invalidation.
  """

  def __init__(self, jid: str) -> None:
    """
    Empty view.

    Args:
      jid (str): Job id.

    Returns:
      None

    Examples:
      >>> _ColumnarMetricsView("1").pivots is None
      True
    """
    self.jid = jid
    self.hosts: dict[str, Any] = {}
    self.schemas: dict[str, Any] = {}
    self.pivots: TypePivots | None = None
    self.sentinel_runs: Callable[[], Sequence[SentinelRun]] = tuple
    self.direct_perf_hosts: Callable[[], frozenset[str]] = frozenset
    self.per_host_distinct_time_sum = 0


class JobTableHandoff:
  """
  Thread-safe per-jid handoff of a ColumnarJobTable from the metrics worker
  to the detail/plot prewarm (one fetch per job).

  The barrier batch path runs metrics for a whole batch before its prewarm,
  so every table of the batch waits here; the cap is on frame bytes as well
  as count (hs04 2026-11-02: 169 parked multi-GB frames, 219 GB anon RSS,
  cgroup OOM kill). An evicted jid's prewarm re-fetches its own frame
  (``open_job_table(jid, handoff=False)``), so eviction costs a read only.

  Attributes:
    _lock: Guard.
    _tables: Pending tables by jid.
    _bytes: Frame array bytes of each pending table, by jid.
    _total_bytes: Sum of ``_bytes``.
    max_entries: Count cap; oldest entries are dropped past it.
    max_bytes: Byte cap; oldest entries are dropped past it.
  """

  def __init__(self, max_entries: int = 256, max_bytes: int = 16 << 30) -> None:
    """
    Create an empty handoff.

    Args:
      max_entries (int): Maximum pending tables.
      max_bytes (int): Maximum summed frame array bytes of pending tables.

    Returns:
      None

    Examples:
      >>> JobTableHandoff().pop("1") is None
      True
    """
    self._lock = threading.Lock()
    self._tables: dict[str, ColumnarJobTable] = {}
    self._bytes: dict[str, int] = {}
    self._total_bytes = 0
    self.max_entries = int(max_entries)
    self.max_bytes = int(max_bytes)

  def put(self, table: ColumnarJobTable) -> None:
    """
    Store a table for its jid (replacing any pending one), then drop the
    oldest tables while the count or byte cap is exceeded (a table larger
    than ``max_bytes`` is not kept at all).

    Args:
      table (ColumnarJobTable): Table.

    Returns:
      None

    Examples:
      >>> h = JobTableHandoff()
      >>> h.put(
      ...   ColumnarJobTable(
      ...     "1",
      ...     JobFrame.from_records("1", []),
      ...     host_list=[],
      ...     acct_host_list=[],
      ...     schema={},
      ...     start_time=None,
      ...     end_time=None,
      ...   )
      ... )
      >>> h.pop("1").jid
      '1'
    """
    size = sum(
      v.nbytes
      for part in (table.frame, table.index)
      for v in vars(part).values()
      if isinstance(v, np.ndarray)
    )
    with self._lock:
      self._total_bytes -= self._bytes.pop(table.jid, 0)
      self._tables.pop(table.jid, None)
      self._tables[table.jid] = table
      self._bytes[table.jid] = size
      self._total_bytes += size
      while self._tables and (
        len(self._tables) > self.max_entries
        or self._total_bytes > self.max_bytes
      ):
        oldest = next(iter(self._tables))
        del self._tables[oldest]
        self._total_bytes -= self._bytes.pop(oldest)

  def pop(self, jid: str) -> ColumnarJobTable | None:
    """
    Take the pending table for ``jid`` (or None).

    Args:
      jid (str): Job id.

    Returns:
      ColumnarJobTable | None: Table.

    Examples:
      >>> JobTableHandoff().pop("x") is None
      True
    """
    with self._lock:
      self._total_bytes -= self._bytes.pop(str(jid), 0)
      return self._tables.pop(str(jid), None)

  def size(self, jid: str) -> tuple[int, int]:
    """
    Frame rows and largest metrics pivot grid of the pending table for
    ``jid``, without taking it.

    A type's metrics pivot holds one row per (host, owned sample time)
    pair of that type x its events, float64, once for value and once for
    arc. No type has more pairs than ``distinct_time_count()`` (the
    per-host distinct owned time sum) or more events than the widest
    schema type, so ``distinct_time_count() x widest x 8 x 2`` bounds the
    largest pivot without re-pivoting (the pivots are freed once the
    metrics persisted).

    Args:
      jid (str): Job id.

    Returns:
      tuple[int, int]: ``(rows, grid bytes)``, ``(0, 0)`` when no table is
      pending (evicted or absent).

    Examples:
      >>> JobTableHandoff().size("x")
      (0, 0)
    """
    with self._lock:
      table = self._tables.get(str(jid))
    if table is None:
      return 0, 0
    widest = max((len(evs) for evs in table.schema.values()), default=0)
    pairs = int(table.distinct_time_count())
    return int(table.index.n_rows), pairs * widest * 8 * 2

  def total_bytes(self) -> int:
    """
    Summed array bytes of every pending table.

    Returns:
      int: Bytes counted against ``max_bytes``.

    Examples:
      >>> JobTableHandoff().total_bytes()
      0
    """
    with self._lock:
      return int(self._total_bytes)

  def discard(self, jid: str) -> None:
    """
    Drop a pending table (failed job).

    Args:
      jid (str): Job id.

    Returns:
      None

    Examples:
      >>> JobTableHandoff().discard("x")
    """
    with self._lock:
      self._total_bytes -= self._bytes.pop(str(jid), 0)
      self._tables.pop(str(jid), None)


HANDOFF = JobTableHandoff()
