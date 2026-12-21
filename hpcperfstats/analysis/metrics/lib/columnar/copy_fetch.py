"""
One ``COPY … (FORMAT BINARY)`` fetch per job into a JobFrame.

The fetch reuses the existing host x time chunking and statement-timeout
bisect (``jid_table._iter_host_time_query_chunks`` /
``_run_with_host_time_timeout_retry``) so a huge job still splits on
``statement_timeout`` exactly like the pandas path, and the chunk streams are
decoded by K0 (``k0_decode``) into one sorted frame.

Scope follows ``job_host_data_scope``: every row of a job-scoped type must
belong to the job (``jid`` match or ``dev = 'j:<jid>'``); on shared-node jobs
the residual (non-allowlisted) types are read host-wide and carry
``owned = 0`` for rows of other tenants, so kernels can apply the
hardware-SUM-else-``j:``-MAX rule the SQL aggregates use today.

Attributes:
  COPY_HOST_BATCH: Default hosts per COPY chunk.
  COPY_MAX_TIME_SLICE_S: Largest COPY time slice in seconds (cold-read cap).
  COPY_SELECT_COLUMNS: SQL select list in K0 stream order.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import timedelta
from typing import Any

import hpcperfstats.dbload.lib.conf_parser as cfg
from hpcperfstats.analysis.metrics.lib.columnar.jobframe import (
  DecodedChunk,
  JobFrame,
  NameInterner,
  build_job_frame,
)
from hpcperfstats.analysis.metrics.lib.columnar.k0_decode import (
  concat_chunks,
  decode_copy_binary,
  empty_chunk,
)
from hpcperfstats.analysis.metrics.lib.prewarm_progress import (
  report_prewarm_progress,
)
from hpcperfstats.analysis.metrics.lib.window_time import as_utc, real_add
from hpcperfstats.dbload.lib.process_title import running_under_gunicorn

COPY_SELECT_COLUMNS = (
  "h.time, h.host, h.type, h.event, h.dev, h.value, h.arc, h.delta"
)

# Upper bound on the COPY time slice (the INI plot slice still wins when
# smaller). COPY returns every owned row (~3500 per host-minute on Horizon);
# cold reads on hs04 ran ~20 s per host-hour, so 16 hosts x 1 h (~320 s)
# always burned two 120 s timeouts before a 4-host bisect fit. 16 x 15 min
# (~80 s cold) fits the first attempt.
COPY_MAX_TIME_SLICE_S = 900

# Hosts per COPY chunk. hs04 2026-11-02 (reads ~10 ms under storage
# contention): 4 hosts x 15 min alone took 268 s, so 8 x 15 min (~540 s)
# fits ``metrics_copy_statement_timeout_ms`` (600 s) where 16 would not.
# Rows read per job are the same; only the statement count changes.
COPY_HOST_BATCH = 8


def _time_clause(time_filter: dict[str, Any] | None) -> tuple[str, list[Any]]:
  """
  SQL predicate and params for a ``jid_table`` time filter dict.

  Supports ``time__in`` (exact sample times, golden / test tables) and
  ``time__gte`` with ``time__lte`` or ``time__lt`` (host x time chunks).
  Large-job ``time__slots`` select rows in the FROM join (``_from_clause``);
  here they add the constant outer window ``[first, last + slot)`` so
  Timescale excludes chunks at plan time (hs04: without it a 1-host,
  1-slot COPY scanned every chunk and hit the statement timeout).

  Args:
    time_filter (dict[str, Any] | None): Django-style time kwargs.

  Returns:
    tuple[str, list[Any]]: ``(sql_fragment, params)``; ``("TRUE", [])`` for
    an empty filter.

  Examples:
    >>> _time_clause({"time__gte": 1, "time__lt": 2})
    ('h.time >= %s AND h.time < %s', [1, 2])
    >>> _time_clause({"time__in": [1, 2]})
    ('h.time = ANY(%s::timestamptz[])', [[1, 2]])
  """
  if not time_filter:
    return "TRUE", []
  if "time__slots" in time_filter:
    # Slots in the site zone compare by wall time, which misorders the
    # repeated hour of a DST fall-back, so order and add by instant.
    slots = list(time_filter["time__slots"])
    width = timedelta(seconds=int(time_filter["time__slot_s"]))
    return "h.time >= %s AND h.time < %s", [
      min(slots, key=as_utc),
      real_add(max(slots, key=as_utc), width),
    ]
  if "time__in" in time_filter:
    return "h.time = ANY(%s::timestamptz[])", [list(time_filter["time__in"])]
  parts: list[str] = []
  params: list[Any] = []
  if time_filter.get("time__gte") is not None:
    parts.append("h.time >= %s")
    params.append(time_filter["time__gte"])
  if time_filter.get("time__gt") is not None:
    parts.append("h.time > %s")
    params.append(time_filter["time__gt"])
  if time_filter.get("time__lte") is not None:
    parts.append("h.time <= %s")
    params.append(time_filter["time__lte"])
  if time_filter.get("time__lt") is not None:
    parts.append("h.time < %s")
    params.append(time_filter["time__lt"])
  if not parts:
    return "TRUE", []
  return " AND ".join(parts), params


def _from_clause(time_filter: dict[str, Any] | None) -> tuple[str, list[Any]]:
  """
  FROM clause and params: ``host_data h``, or the large-job slot join.

  ``time__slots`` (with ``time__slot_s``) joins an ``unnest`` of slot starts
  on ``h.time >= t0 AND h.time < t0 + slot``, so every host keeps its own
  sample in every slot through ``(host, time)`` index ranges.

  Args:
    time_filter (dict[str, Any] | None): Time kwargs for this chunk.

  Returns:
    tuple[str, list[Any]]: ``(from_sql, params)``.

  Examples:
    >>> _from_clause({"time__gte": 1, "time__lte": 2})
    ('host_data h', [])
    >>> _from_clause({"time__slots": [1], "time__slot_s": 60})[1]
    [[1], 60]
  """
  if not time_filter or "time__slots" not in time_filter:
    return "host_data h", []
  return (
    "unnest(%s::timestamptz[]) AS g(t0) JOIN host_data h"
    " ON h.time >= g.t0 AND h.time < g.t0 + %s * interval '1 second'",
    [list(time_filter["time__slots"]), int(time_filter["time__slot_s"])],
  )


def build_copy_sql(
  hosts: Sequence[str],
  time_filter: dict[str, Any] | None,
  jid: str,
  *,
  shared: bool,
  job_scoped_types: Sequence[str] = (),
  job_scoped: bool = True,
  exclusive_hosts: Sequence[str] = (),
) -> tuple[str, list[Any]]:
  """
  Build the ``COPY (SELECT …) TO STDOUT (FORMAT BINARY)`` statement.

  Non-shared jobs select only job-owned rows (8 columns). Shared-node jobs
  select owned rows of allowlisted types plus every row of residual types,
  with a ninth ``owned`` int column.

  Args:
    hosts (Sequence[str]): Host FQDNs for ``host = ANY``.
    time_filter (dict[str, Any] | None): Time kwargs for this chunk.
    jid (str): Job id (scope).
    shared (bool): ``job_is_shared_node(jid)``.
    job_scoped_types (Sequence[str]): Allowlist of types that stay
      job-scoped on shared nodes (``_job_scoped_host_data_types``).
    job_scoped (bool): False reads every row of the hosts in the window
      (single-host plots); ``shared`` is then ignored.
    exclusive_hosts (Sequence[str]): Hosts of this chunk the job holds
      alone; their untagged rows count as job rows (empty for shared jobs).

  Returns:
    tuple[str, list[Any]]: SQL and parameters.

  Examples:
    >>> sql, params = build_copy_sql(
    ...   ["h"], {"time__gte": 1, "time__lte": 2}, "9", shared=False
    ... )
    >>> "FORMAT BINARY" in sql and params[-2:] == ["9", "9"]
    True
  """
  from hpcperfstats.analysis.metrics.lib.job_host_data_scope import (
    job_host_data_scope_sql_params,
  )

  from_sql, from_params = _from_clause(time_filter)
  time_sql, time_params = _time_clause(time_filter)
  owned_sql, owned_params = job_host_data_scope_sql_params(
    jid, coalesce=False, exclusive_hosts=exclusive_hosts
  )
  # WHERE form: same rows, but COALESCE keeps the planner off the jid / dev
  # indexes and on (host, time) (hs04 COPY timeouts, as in 4a0ce6bb probes).
  where_owned, where_params = job_host_data_scope_sql_params(
    jid, exclusive_hosts=exclusive_hosts
  )
  # Parameters follow placeholder order: SELECT list first (shared ``owned``
  # column), then FROM (large-job slots), then WHERE host / time / scope.
  if not job_scoped:
    select = COPY_SELECT_COLUMNS
    scope = "TRUE"
    head: list[Any] = []
    tail: list[Any] = []
  elif shared:
    select = f"{COPY_SELECT_COLUMNS}, ({owned_sql})::int AS owned"
    scope = f"({where_owned} OR NOT (h.type = ANY(%s::text[])))"
    head = owned_params
    tail = [*where_params, list(job_scoped_types)]
  else:
    select = COPY_SELECT_COLUMNS
    scope = where_owned
    head = []
    tail = where_params
  params = [*head, *from_params, list(hosts), *time_params, *tail]
  sql = (
    f"COPY (SELECT {select} FROM {from_sql} "
    f"WHERE h.host = ANY(%s::text[]) AND {time_sql} AND {scope}) "
    "TO STDOUT (FORMAT BINARY)"
  )
  return sql, params


def run_copy_to_bytes(sql: str, params: Sequence[Any]) -> bytearray:
  """
  Execute a COPY TO STDOUT through Django's psycopg connection.

  Rows append into one ``bytearray``, which the K0 decoders take as is.

  Errors are wrapped into Django exceptions (``OperationalError`` for
  ``statement_timeout``) so the bisect helper can classify them. The COPY
  runs in its own transaction with a local ``statement_timeout`` of
  ``metrics_copy_statement_timeout_ms``: the read is I/O bound and a cancel
  only makes the bisect re-read the same rows, while the worker session
  keeps its shorter timeout for every other query. Under gunicorn (web
  plot / detail builds) the portal session timeout stays in force.

  Args:
    sql (str): ``COPY (…) TO STDOUT (FORMAT BINARY)`` statement.
    params (Sequence[Any]): Query parameters.

  Returns:
    bytearray: Complete binary COPY stream.

  Examples:
    >>> run_copy_to_bytes("COPY (SELECT 1) TO STDOUT (FORMAT BINARY)", [])
    ... # doctest: +SKIP
  """
  from django.db import connections

  conn = connections["default"]
  conn.ensure_connection()
  raw = conn.connection
  stream = bytearray()
  with conn.wrap_database_errors, raw.transaction(), raw.cursor() as cur:
    if not running_under_gunicorn():
      cur.execute(
        "SELECT set_config('statement_timeout', %s, true)",
        [str(cfg.get_metrics_copy_statement_timeout_ms())],
      )
    with cur.copy(sql, list(params)) as copy:
      for data in copy:
        stream += data
  return stream


def fetch_job_frame(
  jt: Any,
  *,
  batch_size: int | None = None,
  slice_s: int | None = None,
  copy_runner: Callable[[str, Sequence[Any]], bytes | bytearray] | None = None,
  job_scoped: bool = True,
) -> JobFrame:
  """
  Fetch a job's host_data once, in host x time chunks, into a JobFrame.

  Args:
    jt (Any): ``jid_table`` for the job (``jid``, ``acct_host_list``,
      ``_base_filter`` / ``_host_data_time_filter_kwargs``, ``_shared_node``,
      optional ``_exclusive_hosts``).
    batch_size (int | None): Hosts per chunk (default ``COPY_HOST_BATCH``).
    slice_s (int | None): Seconds per time slice (default INI
      ``metrics_plot_aggregate_time_slice_s`` capped at
      ``COPY_MAX_TIME_SLICE_S``).
    copy_runner (Callable | None): ``(sql, params) -> bytes | bytearray``
      override for tests; default ``run_copy_to_bytes``.
    job_scoped (bool): False fetches every row of the hosts (single-host
      plots without a job).

  Returns:
    JobFrame: Sorted frame (empty when the job has no window or hosts).

  Examples:
    >>> fetch_job_frame(jt)  # doctest: +SKIP
  """
  from hpcperfstats.analysis.metrics.lib.gen import jid_table as jt_mod
  from hpcperfstats.analysis.metrics.lib.job_host_data_scope import (
    _job_scoped_host_data_types,
  )

  runner = copy_runner or run_copy_to_bytes
  interner = NameInterner()
  jid = str(getattr(jt, "jid", "") or "")
  hosts = [str(h) for h in (getattr(jt, "acct_host_list", None) or []) if h]
  base = getattr(jt, "_base_filter", None) or {}
  if not hosts or not base:
    return _frame_from_chunks(jid, interner, [])
  tkw = jt._host_data_time_filter_kwargs()
  shared = bool(getattr(jt, "_shared_node", False)) and job_scoped
  exclusive = (
    set(getattr(jt, "_exclusive_hosts", None) or ()) if job_scoped else set()
  )
  scoped_types = sorted(_job_scoped_host_data_types()) if shared else ()
  if batch_size is None:
    batch_size = COPY_HOST_BATCH
  if slice_s is None:
    slice_s = min(
      int(jt_mod.cfg.get_metrics_plot_aggregate_time_slice_s()),
      COPY_MAX_TIME_SLICE_S,
    )

  def run(hosts_list: Any, tf_cur: Any) -> DecodedChunk:
    """
    COPY + decode one host x time chunk.

    Args:
      hosts_list (Any): Hostnames for this attempt.
      tf_cur (Any): Time filter dict.

    Returns:
      DecodedChunk: Decoded rows for the chunk.

    Examples:
      >>> True
      True
    """
    sql, params = build_copy_sql(
      hosts_list,
      tf_cur,
      jid,
      shared=shared,
      job_scoped_types=scoped_types,
      job_scoped=job_scoped,
      exclusive_hosts=[h for h in hosts_list if h in exclusive],
    )
    return decode_copy_binary(
      runner(sql, params), interner, has_owned_column=shared
    )

  def merge(left: DecodedChunk, right: DecodedChunk) -> DecodedChunk:
    """
    Concatenate two decoded chunks after a bisect (both are consumed).

    Args:
      left (DecodedChunk): Left half.
      right (DecodedChunk): Right half.

    Returns:
      DecodedChunk: Combined chunk.

    Examples:
      >>> True
      True
    """
    return concat_chunks([left, right])

  chunks: list[DecodedChunk] = []
  for host_chunk, tf in jt_mod._iter_host_time_query_chunks(
    hosts,
    tkw,
    batch_size=batch_size,
    slice_s=slice_s,
  ):
    chunks.append(
      jt_mod._run_with_host_time_timeout_retry(
        host_chunk,
        tf,
        run,
        merge,
        empty=empty_chunk(),
      )
    )
    report_prewarm_progress("copy_chunk", len(chunks))
  return _frame_from_chunks(jid, interner, chunks)


def _frame_from_chunks(
  jid: str,
  interner: NameInterner,
  chunks: list[DecodedChunk],
) -> JobFrame:
  """
  Concatenate decoded chunks and build the sorted JobFrame.

  Both steps consume their input (``chunks`` is cleared), so the decoded
  columns are released as the frame columns are built.

  Args:
    jid (str): Job id.
    interner (NameInterner): Shared name tables.
    chunks (list[DecodedChunk]): Decoded chunks (cleared in place).

  Returns:
    JobFrame: Sorted frame.

  Examples:
    >>> len(_frame_from_chunks("1", NameInterner(), []))
    0
  """
  return build_job_frame(jid, interner, concat_chunks(chunks))
