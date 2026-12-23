"""
Valkey-backed caching for Django ORM query results.

Use cached_orm() to wrap any callable that performs a read and returns a
cacheable value (e.g. list of dicts, model instance, DataFrame-serializable).
Cache keys should be unique per query; timeouts are in seconds.

Attributes:
  KEY_ADMIN_CACHE_STATS: Attribute.
  KEY_ADMIN_HOST_STATS: Attribute.
  KEY_ADMIN_RMQ_JOB_HOSTS_7D: Attribute.
  KEY_ADMIN_RMQ_SNAPSHOT: Attribute.
  KEY_ADMIN_RMQ_STATS: Attribute.
  KEY_ADMIN_TELEMETRY_HEALTH: Attribute.
  KEY_ADMIN_INGEST_COVERAGE: Django cache key prefix for the Admin Monitor
    ingest coverage payload (one entry per group-by mode).
  KEY_ADMIN_TIMESCALE_STATS: Attribute.
  KEY_ADMIN_XALT_STATS: Attribute.
  KEY_DATES: Attribute.
  KEY_HOST_PLOT: Attribute.
  KEY_JID_HOST_WINDOW_ROW_COUNT: Attribute.
  KEY_JOB: Attribute.
  KEY_JOB_CACHE_VERSION: Attribute.
  KEY_JOB_HOST_LIST: Attribute.
  KEY_JOB_JID_TABLE_WINDOW: Attribute.
  KEY_JOB_PLOT_KEYSET: Attribute.
  KEY_JOB_SCHEMA: Attribute.
  KEY_METRICS_DISTINCT: Attribute.
  KEY_NONSTAFF_ACCOUNTS: Attribute.
  KEY_PROC_LIST: Attribute.
  KEY_QUEUES: Attribute.
  KEY_SITE_NEWEST_JOB_END: Attribute.
  KEY_STATES: Attribute.
  KEY_XALT: Attribute.
  SITE_CACHE_TTL_FRESH_SECONDS: Attribute.
  SITE_FRESHNESS_WINDOW_DAYS: Attribute.
  METRICS_FRESH_WINDOW_DAYS: update_metrics trailing window (days) used by
    the ingest dirty stamp; equals ``DEFAULT_METRICS_RANGE_DAYS``.
  METRICS_MIN_RUNTIME_S: Shortest job runtime (seconds) update_metrics
    lists; the dirty stamps and Admin Monitor Q2 use the same rule.
  SITE_NEWEST_END_META_TTL_SECONDS: Attribute.
  TIMEOUT_ADMIN_STATS: Attribute.
  TIMEOUT_ADMIN_INGEST_COVERAGE: Cache seconds for the ingest coverage
    payload (Valkey reads only, so 60 s is cheap to recompute).
  _CACHE_MISS: Attribute.
  _INVALID_SITE_NEWEST_END_PROBE: Attribute.
"""

from __future__ import annotations

import contextlib
import logging
import os
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.db import close_old_connections
from django.db.models import Max
from django.db.models.query import prefetch_related_objects
from django.utils import timezone
from django_valkey import get_valkey_connection
from valkey import Valkey
from valkey.exceptions import ValkeyError

import hpcperfstats.dbload.lib.conf_parser as cfg

# Sentinel so we can cache None (e.g. "job not found")
_CACHE_MISS = object()

# Site-wide freshness: max(job_data.end_time) within this window => short TTL.
SITE_FRESHNESS_WINDOW_DAYS = 14
SITE_CACHE_TTL_FRESH_SECONDS = 3600
# How long to cache the Max(end_time) probe itself (seconds).
SITE_NEWEST_END_META_TTL_SECONDS = 60

KEY_SITE_NEWEST_JOB_END = "site_newest_job_end_v1"

# Sentinel: cached probe value could not be interpreted as a datetime (corrupt / legacy key).
_INVALID_SITE_NEWEST_END_PROBE = object()


def _coerce_site_newest_job_end_time(m: Any) -> Any:
  """
  Normalize a DB or cache probe to an aware datetime or None.

  Returns ``_INVALID_SITE_NEWEST_END_PROBE`` when the value is unusable.

  Args:
    m (Any): M passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _coerce_site_newest_job_end_time(None)  # doctest: +SKIP
  """
  if m is None:
    return None
  if isinstance(m, datetime):
    if m.tzinfo is None:
      return timezone.make_aware(m, UTC)
    return m
  if isinstance(m, (int, float)):
    ts = float(m)
    if ts > 1e12:
      ts /= 1000.0
    return datetime.fromtimestamp(ts, tz=UTC)
  if isinstance(m, str):
    s = m.strip()
    if s.endswith("Z"):
      s = s[:-1] + "+00:00"
    try:
      parsed = datetime.fromisoformat(s)
    except ValueError:
      return _INVALID_SITE_NEWEST_END_PROBE
    if parsed.tzinfo is None:
      return timezone.make_aware(parsed, UTC)
    return parsed
  return _INVALID_SITE_NEWEST_END_PROBE


def _cache_debug_enabled() -> bool:
  """
  Return True if extra cache debug logging should be enabled.

  Returns:
    bool: True or False for this check.

  Examples:
    >>> _cache_debug_enabled()  # doctest: +SKIP
  """
  if getattr(settings, "DEBUG", False):
    return True
  return os.environ.get("HPCPERF_CACHE_DEBUG", "").lower() in (
    "1",
    "true",
    "yes",
  )


def cached_orm(cache_key: Any, timeout: int, query_fn: Any) -> Any:
  """
  Execute query_fn() on cache miss; return cached value on hit.

  query_fn is a callable that takes no arguments and returns the value to cache.
  The value must be picklable (e.g. list of dicts from .values(), or None).
  None is stored as a wrapped tuple so we can distinguish "missing key" from
  "cached None".
  If the cache backend is unavailable (e.g. Valkey down), query_fn() is used and
  the result is not cached.
  When DEBUG or HPCPERF_CACHE_DEBUG is enabled, log basic hit/miss and timing
  information for visibility into heavy ORM/cache usage.

  Args:
    cache_key (Any): Cache key passed to this helper.
    timeout (int): Integer value for timeout.
    query_fn (Any): Callable invoked by this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> cached_orm(None, 0, None)  # doctest: +SKIP
  """
  log_debug = _cache_debug_enabled()
  logger = logging.getLogger(__name__)
  start = time.time() if log_debug else None
  try:
    wrapped = cache.get(cache_key, _CACHE_MISS)
  except Exception:
    if log_debug and start is not None:
      logger.exception(
        "cached_orm cache.get error key=%s elapsed_ms=%.1f (falling back to query_fn)",
        cache_key,
        (time.time() - start) * 1000.0,
      )
    close_old_connections()
    return query_fn()

  if wrapped is not _CACHE_MISS:
    if log_debug and start is not None:
      logger.info(
        "cached_orm hit key=%s elapsed_ms=%.1f",
        cache_key,
        (time.time() - start) * 1000.0,
      )
    return _unwrap_meta_value(wrapped)

  value = query_fn()
  try:
    cache.set(cache_key, (value,) if value is None else value, timeout=timeout)
  except Exception:
    if log_debug and start is not None:
      logger.exception(
        "cached_orm cache.set error key=%s elapsed_ms=%.1f (returning uncached)",
        cache_key,
        (time.time() - start) * 1000.0,
      )
  if log_debug and start is not None:
    logger.info(
      "cached_orm miss key=%s elapsed_ms=%.1f",
      cache_key,
      (time.time() - start) * 1000.0,
    )
  return value


def _unwrap_meta_value(wrapped: Any) -> Any:
  """
  Unwrap the ``(value,)`` tuple that stands in for a cached None.

  Args:
    wrapped (Any): Wrapped passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _unwrap_meta_value(None)  # doctest: +SKIP
  """
  if isinstance(wrapped, tuple) and len(wrapped) == 1:
    return wrapped[0]
  return wrapped


def get_site_newest_job_end_time() -> Any:
  """
  Return max(job_data.end_time) with a short-lived cache; None if no jobs.

  Values are normalized to timezone-aware datetimes. Cache entries may be legacy
  ints (Unix epoch) or ISO strings depending on serializer - those are accepted.

  Returns:
    Any: Open return polymorphism from ``get_site_newest_job_end_time``:
    concrete type depends on inputs and branch (mapping, scalar, handle, or
    ``None``-like empty).

  Examples:
    >>> get_site_newest_job_end_time()  # doctest: +SKIP
  """
  try:
    from .models import job_data

    def from_db() -> Any:
      """
      From db.

      Returns:
        Any: Value produced by this call (type depends on inputs).

      Examples:
        >>> from_db()  # doctest: +SKIP
      """
      return job_data.objects.aggregate(x=Max("end_time"))["x"]

    wrapped = cache.get(KEY_SITE_NEWEST_JOB_END, _CACHE_MISS)
    if wrapped is not _CACHE_MISS:
      raw = _unwrap_meta_value(wrapped)
      coerced = _coerce_site_newest_job_end_time(raw)
      if coerced is not _INVALID_SITE_NEWEST_END_PROBE:
        return coerced
      with contextlib.suppress(Exception):
        cache.delete(KEY_SITE_NEWEST_JOB_END)

    m = from_db()
    with contextlib.suppress(Exception):
      cache.set(
        KEY_SITE_NEWEST_JOB_END,
        (m,) if m is None else m,
        timeout=SITE_NEWEST_END_META_TTL_SECONDS,
      )
    coerced = _coerce_site_newest_job_end_time(m)
    return None if coerced is _INVALID_SITE_NEWEST_END_PROBE else coerced
  except Exception:
    try:
      from .models import job_data

      raw = job_data.objects.aggregate(x=Max("end_time"))["x"]
      coerced = _coerce_site_newest_job_end_time(raw)
      return None if coerced is _INVALID_SITE_NEWEST_END_PROBE else coerced
    except Exception:
      return None


def get_site_content_cache_timeout() -> Any:
  """
  TTL for workload/reference cache entries: fresh TTL or None (LRU only).

  The fresh TTL applies while the newest job ended inside the freshness
  window. Empty DB (no end_time) uses the fresh TTL so new deployments do not
  stick forever.

  Returns:
    Any: Open return polymorphism from ``get_site_content_cache_timeout``:
    concrete type depends on inputs and branch (mapping, scalar, handle, or
    ``None``-like empty).

  Examples:
    >>> get_site_content_cache_timeout()  # doctest: +SKIP
  """
  m = get_site_newest_job_end_time()
  if m is None:
    return SITE_CACHE_TTL_FRESH_SECONDS
  now = timezone.now()
  if now - m < timedelta(days=SITE_FRESHNESS_WINDOW_DAYS):
    return SITE_CACHE_TTL_FRESH_SECONDS
  return None


def invalidate_home_options_query_cache() -> None:
  """
  Drop cached_orm keys and the site newest probe used by GET /api/home/.

  Returns:
    None

  Examples:
    >>> invalidate_home_options_query_cache()  # doctest: +SKIP
  """
  try:
    cache.delete(KEY_SITE_NEWEST_JOB_END)
    cache.delete(KEY_DATES)
    cache.delete(KEY_METRICS_DISTINCT)
    cache.delete(KEY_QUEUES)
    cache.delete(KEY_STATES)
  except Exception:
    pass


def invalidate_after_job_data_ingest(
  inserted_count: int,
  inserted_jids: Any | None = None,
) -> None:
  """
  Drop site freshness probe and home_options reference keys after job ingest.

  When *inserted_jids* is provided, only expansion-factor dashboard artifacts
  for those jobs' calendar periods are marked for rebuild (see
  :func:`invalidate_public_metrics_artifacts_for_jids`). Otherwise falls back
  to marking every prewarmed /pub row stale - avoid that in hot paths where
  *inserted_jids* is knowable (e.g. accounting ingest).

  Args:
    inserted_count (int): Integer value for inserted count.
    inserted_jids (Any | None): One of ``Any``, ``None``.

  Returns:
    None

  Examples:
    >>> invalidate_after_job_data_ingest(0, None)  # doctest: +SKIP
  """
  if inserted_count <= 0:
    return
  invalidate_home_options_query_cache()
  try:
    from hpcperfstats.site.lib.machine.public_metrics_artifacts import (
      invalidate_all_public_metrics_artifacts,
      invalidate_public_metrics_artifacts_for_jids,
    )

    if inserted_jids:
      invalidate_public_metrics_artifacts_for_jids(inserted_jids)
    else:
      invalidate_all_public_metrics_artifacts()
  except Exception:
    pass


def make_job_detail_cache_key(jid: Any) -> Any:
  """
  Valkey key for cached job_data rows used by job detail (shape-versioned).

  Args:
    jid (Any): Jid passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> make_job_detail_cache_key(None)  # doctest: +SKIP
  """
  return f"{KEY_JOB}:{KEY_JOB_CACHE_VERSION}:{jid}"


def ensure_job_metrics_data_prefetched(job: Any) -> Any:
  """
  Always refresh metrics_data_set from DB (Valkey may pickle a stale prefetch).

  Django can pickle ``_prefetched_objects_cache`` into KEY_JOB. Trusting that
  cache after metrics persist left Job Detail Resources (e.g. watt-hours) blank
  while ``metrics_data`` already had values. Drop any pickled prefetch and
  re-query so display lists match the live catalog.

  Args:
    job (Any): Job record (Django ``job_data`` or job-like mapping).

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> ensure_job_metrics_data_prefetched(None)  # doctest: +SKIP
  """
  if job is None:
    return job
  from hpcperfstats.site.lib.machine.models import job_data

  if not isinstance(job, job_data):
    return job
  prefetched = getattr(job, "_prefetched_objects_cache", None)
  if isinstance(prefetched, dict):
    prefetched.pop("metrics_data_set", None)
  prefetch_related_objects([job], "metrics_data_set")
  return job


def cached_non_staff_visible_accounts(username: Any, timeout: int) -> Any:
  """
  Distinct accounts for jobs owned by username (non-staff list visibility).

  Args:
    username (Any): Username passed to this helper.
    timeout (int): Integer value for timeout.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> cached_non_staff_visible_accounts(None, 0)  # doctest: +SKIP
  """
  username = str(username or "").strip()
  if not username:
    return []
  from hpcperfstats.site.lib.machine.models import job_data

  return cached_orm(
    f"{KEY_NONSTAFF_ACCOUNTS}:{username}",
    timeout,
    lambda: list(
      job_data.objects.filter(username=username)
      .exclude(account__isnull=True)
      .exclude(account="")
      .values_list("account", flat=True)
      .distinct()
    ),
  )


def warm_job_cache_entries(job_instances: Any, timeout: int) -> None:
  """
  Seed versioned KEY_JOB cache rows from in-memory job_data (post bulk_create).

  Args:
    job_instances (Any): Job instances passed to this helper.
    timeout (int): Integer value for timeout.

  Returns:
    None

  Examples:
    >>> warm_job_cache_entries(None, 0)  # doctest: +SKIP
  """
  if not job_instances:
    return
  try:
    prefetch_related_objects(job_instances, "metrics_data_set")
    for obj in job_instances:
      jid = getattr(obj, "jid", None)
      if jid:
        cache.set(make_job_detail_cache_key(jid), obj, timeout=timeout)
  except Exception:
    pass


# Trailing window update_metrics lists on its own (must equal
# ``update_metrics.DEFAULT_METRICS_RANGE_DAYS``; a drift test pins it).
METRICS_FRESH_WINDOW_DAYS = 7

# Shortest job runtime (seconds) update_metrics lists; shorter jobs are never
# computed, so the dirty stamps and Admin Monitor Q2 skip them too.
METRICS_MIN_RUNTIME_S = 300


def mark_jids_metrics_dirty(jids: Any) -> int:
  """
  Stamp ``metrics_dirty_at`` on ended jobs in ``jids`` that need a recompute.

  Called by ingest when host_data rows for these jobs land. Inside the
  trailing ``METRICS_FRESH_WINDOW_DAYS`` window a job is stamped once it was
  processed (``metrics_distinct_time_count`` set: metrics or a gate failure
  were persisted) because Phase A lists never-processed jobs there anyway.
  Older than the window every ended job is stamped, processed or not, so
  the archive backlog reaching a job that was never computed hands it to
  the backfill lane's dirty pass. Running jobs, jobs shorter than
  ``METRICS_MIN_RUNTIME_S`` (never listed, so the stamp would never be
  consumed; NULL runtime is stamped, as the listing keeps it) are left alone
  and an existing stamp is kept, so repeated chunks write once.
  update_metrics clears the stamp when it persists metrics computed after it.

  Args:
    jids (Any): Iterable of job ids from an ingest payload.

  Returns:
    int: Rows stamped.

  Examples:
    >>> mark_jids_metrics_dirty([])
    0
  """
  ids = [str(j) for j in (jids or []) if j]
  if not ids:
    return 0
  from django.db.models import Q
  from django.utils import timezone as _tz

  from hpcperfstats.site.lib.machine.models import job_data as _job_data_model

  now = _tz.now()
  window_start = now - timedelta(days=METRICS_FRESH_WINDOW_DAYS)
  return (
    _job_data_model.objects.filter(
      ~Q(runtime__lt=METRICS_MIN_RUNTIME_S),
      jid__in=ids,
      end_time__lt=now,
      metrics_dirty_at__isnull=True,
    )
    .filter(
      Q(metrics_distinct_time_count__isnull=False)
      | Q(end_time__lt=window_start)
    )
    .update(metrics_dirty_at=now)
  )


def host_list_names_for_fqdn(fqdn: str) -> list[str]:
  """
  Return the ``job_data.host_list`` spellings of one ``host_data`` host.

  Inverts ``update_metrics._fqdn_hosts_for_job``, which reads a
  ``host_list`` entry without a dot as ``<entry>.<host_name_ext>``: the
  FQDN itself, plus the short name when the FQDN ends in that suffix.

  Args:
    fqdn (str): ``host_data.host`` (the hostname token of the stats file).

  Returns:
    list[str]: ``[fqdn]`` or ``[fqdn, short]``.

  Examples:
    >>> host_list_names_for_fqdn("")
    []
  """
  host = str(fqdn or "").strip()
  if not host:
    return []
  suffix = "." + str(cfg.get_host_name_ext() or "").strip(".")
  short = host[: -len(suffix)] if host.endswith(suffix) else ""
  return [host, short] if short and "." not in short else [host]


def jids_for_host_spans(spans: Any) -> set[str]:
  """
  Return the jobs whose host and window overlap freshly written host rows.

  One ``job_data`` query per ingest write: a job matches a host's span when
  its ``host_list`` holds that host (``host_list_names_for_fqdn``) and
  ``[start_time, end_time]`` meets ``[first, last]``. The per-host terms sit
  under one overlap of every host name and the union of the spans, so the
  planner can use the ``host_list`` GIN index
  (``job_data_host_list_gin_idx``) and the ``end_time`` btree instead of one
  GIN scan per host. ``job_data`` holds only ended jobs, and
  ``mark_jids_metrics_dirty`` decides which of them to stamp.

  Args:
    spans (Any): Mapping ``host -> (first, last)`` of aware datetimes.

  Returns:
    set[str]: Matching jids; empty without spans.

  Examples:
    >>> jids_for_host_spans({})
    set()
  """
  from django.db.models import Q

  from hpcperfstats.site.lib.machine.models import job_data as _job_data_model

  match = Q()
  every_name: list[str] = []
  for host, (first, last) in (spans or {}).items():
    names = host_list_names_for_fqdn(host)
    if names:
      every_name += names
      match |= Q(
        host_list__overlap=names, start_time__lte=last, end_time__gte=first
      )
  if not match:
    return set()
  return set(
    _job_data_model.objects.filter(
      host_list__overlap=every_name,
      start_time__lte=max(last for _f, last in spans.values()),
      end_time__gte=min(first for first, _l in spans.values()),
    )
    .filter(match)
    .values_list("jid", flat=True)
  )


def mark_overlapping_jobs_metrics_dirty(jids: Any) -> int:
  """
  Stamp ``metrics_dirty_at`` on computed jobs that newly ingested jobs overlap.

  Exclusive-host attribution (``job_exclusive_hosts``) counts untagged rows
  on a host toward a job when no other job is known there. sacct ingest only
  lists ended jobs, so a co-tenant that was still running when a job's
  metrics were computed arrives later; this hands every already-computed,
  non-shared job (no ``job_affinity`` rows) whose ``host_list`` and window
  strictly overlap a newly ingested job back to update_metrics, which then
  recomputes it with that host strict. One ``UPDATE`` per 500 new jobs,
  driven from the new rows (primary key, then the ``host_list`` GIN index),
  no ``host_data`` reads. An existing stamp is kept, and jobs shorter than
  ``METRICS_MIN_RUNTIME_S`` are skipped (update_metrics never lists them).

  Args:
    jids (Any): Iterable of job ids inserted by accounting ingest.

  Returns:
    int: Rows stamped.

  Examples:
    >>> mark_overlapping_jobs_metrics_dirty([])
    0
  """
  ids = sorted({str(j) for j in (jids or []) if j})
  if not ids:
    return 0
  from django.db import connection
  from django.utils import timezone as _tz

  from hpcperfstats.site.lib.machine.models import (
    job_affinity,
    job_data as _job_data_model,
  )

  jt = connection.ops.quote_name(_job_data_model._meta.db_table)
  at = connection.ops.quote_name(job_affinity._meta.db_table)
  sql = (
    f"UPDATE {jt} AS o SET metrics_dirty_at = %s WHERE o.jid IN ("
    f"SELECT o2.jid FROM {jt} AS n JOIN {jt} AS o2"
    " ON o2.host_list && n.host_list AND o2.start_time < n.end_time"
    " AND o2.end_time > n.start_time"
    " WHERE n.jid = ANY(%s) AND o2.jid <> ALL(%s))"
    " AND o.metrics_distinct_time_count IS NOT NULL"
    " AND o.metrics_dirty_at IS NULL"
    " AND (o.runtime IS NULL OR o.runtime >= %s)"
    f" AND NOT EXISTS (SELECT 1 FROM {at} AS a WHERE a.jid = o.jid)"
  )
  now = _tz.now()
  stamped = 0
  with connection.cursor() as cur:
    for i in range(0, len(ids), 500):
      batch = ids[i : i + 500]
      cur.execute(sql, [now, batch, batch, METRICS_MIN_RUNTIME_S])
      stamped += max(0, cur.rowcount)
  return stamped


def invalidate_jid_derived_cache_keys(
  jids: Any,
  *,
  ingest_fast: bool = False,
) -> None:
  """
  Remove per-job aggregate caches after host_data / proc_data ingest.

  Args:
    jids (Any): Jids passed to this helper.
    ingest_fast (bool): When True, skip SCAN-based window-row invalidation.

  Returns:
    None

  Examples:
    >>> invalidate_jid_derived_cache_keys(None)  # doctest: +SKIP
  """
  if not jids:
    return
  invalidate_jid_host_window_row_count_cache(jids, ingest_fast=ingest_fast)
  try:
    from hpcperfstats.site.lib.machine.models import (
      job_data as _job_data_model,
    )

    _job_data_model.objects.filter(
      jid__in=[j for j in jids if j],
    ).update(host_data_schema_json=None)
  except Exception:
    pass
  try:
    for jid in jids:
      if not jid:
        continue
      cache.delete(make_cache_key(KEY_JOB_JID_TABLE_WINDOW, jid))
      cache.delete(f"{KEY_XALT}:{jid}")
      cache.delete(f"{KEY_PROC_LIST}:{jid}")
  except Exception:
    pass


def get_valkey_client() -> Valkey | None:
  """
  Return the raw valkey-py client behind Django's default cache, or None.

  Uses django-valkey's public ``get_valkey_connection("default")`` for
  commands the Django cache API lacks (SCAN, SADD/SMEMBERS, INFO, MEMORY
  USAGE). Returns ``None`` when the backend is not django-valkey (LocMem
  under tests) or the connection cannot be built, so callers soft-fail.

  Returns:
    Valkey | None: Raw client for the cache database, or ``None``.

  Examples:
    >>> client = get_valkey_client()  # doctest: +SKIP
    >>> client is None or hasattr(client, "scan_iter")  # doctest: +SKIP
    True
  """
  try:
    return get_valkey_connection("default")
  except NotImplementedError, ValkeyError:
    return None


def invalidate_job_plot_cache_keys_for_jids(
  jids: Any,
  *,
  ingest_fast: bool = False,
) -> None:
  """
  Delete JOB_PLOTS_JSON / JOB_PLOTS_DATA Valkey keys for the given jids (SCAN).

  Args:
    jids (Any): Jids passed to this helper.
    ingest_fast (bool): When True, use keyset deletes only (no wildcard SCAN).

  Returns:
    None

  Examples:
    >>> invalidate_job_plot_cache_keys_for_jids(None)  # doctest: +SKIP
  """
  if not jids:
    return
  client = get_valkey_client()
  if client is not None:
    try:
      for jid in jids:
        if not jid:
          continue
        keyset_name = f"{KEY_JOB_PLOT_KEYSET}:{jid}"
        try:
          raw_members = client.smembers(keyset_name) or set()
          for raw_key in raw_members:
            with contextlib.suppress(Exception):
              client.delete(raw_key)
          client.delete(keyset_name)
        except Exception:
          pass
        if not ingest_fast:
          for needle in (
            f":JOB_PLOTS_JSON:{jid}:",
            f":JOB_PLOTS_DATA:{jid}:",
          ):
            try:
              for raw_key in client.scan_iter(match=f"*{needle}*", count=500):
                with contextlib.suppress(Exception):
                  client.delete(raw_key)
            except Exception:
              pass
    except Exception:
      pass
  try:
    from hpcperfstats.site.lib.machine.models import (
      job_detail_artifact,
      job_plot_artifact,
    )

    job_plot_artifact.objects.filter(jid_id__in=[j for j in jids if j]).delete()
    job_detail_artifact.objects.filter(
      jid_id__in=[j for j in jids if j]
    ).delete()
  except Exception:
    pass
  try:
    from hpcperfstats.site.lib.machine.public_metrics_artifacts import (
      invalidate_public_metrics_artifacts_for_jids,
    )

    invalidate_public_metrics_artifacts_for_jids(jids)
  except Exception:
    pass


def invalidate_metrics_distinct_cache() -> None:
  """
  Clear distinct metrics list after metrics_data writes.

  Returns:
    None

  Examples:
    >>> invalidate_metrics_distinct_cache()  # doctest: +SKIP
  """
  with contextlib.suppress(Exception):
    cache.delete(KEY_METRICS_DISTINCT)


# Key prefixes for namespacing
KEY_JOB = "job"
# Bumped when cached job_data shape/relations change (e.g. metrics prefetch on read).
KEY_JOB_CACHE_VERSION = "v2"
KEY_NONSTAFF_ACCOUNTS = "nonstaff_accounts_v1"
# Pickle-safe (host_list, start_time, end_time) row for :class:`jid_table` only;
# do not reuse ``KEY_JOB`` for this - that key holds full ``job_data`` instances
# for the job detail API and ingest warmers.
KEY_JOB_JID_TABLE_WINDOW = "job_jid_table_win"
KEY_JOB_HOST_LIST = "job_host_list"
KEY_JOB_SCHEMA = "job_schema"
# Bumped when home_options metrics list shape changes (OpenAPI requires type/metric/units).
KEY_METRICS_DISTINCT = "metrics_distinct_v2"
KEY_DATES = "dates"
KEY_QUEUES = "queues"
KEY_STATES = "states"
KEY_XALT = "xalt"
KEY_PROC_LIST = "proc_list"
KEY_HOST_PLOT = "host_plot"
KEY_ADMIN_CACHE_STATS = "admin_monitor_cache_stats"
KEY_ADMIN_RMQ_STATS = "admin_monitor_rmq_stats"
KEY_ADMIN_RMQ_SNAPSHOT = "admin_monitor_rmq_snapshot"
KEY_ADMIN_RMQ_JOB_HOSTS_7D = "admin_monitor_rmq_job_hosts_7d"
KEY_ADMIN_TIMESCALE_STATS = "admin_monitor_timescaledb_stats"
KEY_ADMIN_HOST_STATS = "admin_monitor_host_stats"
KEY_ADMIN_XALT_STATS = "admin_monitor_xalt_stats"
KEY_ADMIN_TELEMETRY_HEALTH = "admin_monitor_telemetry_health"
KEY_ADMIN_INGEST_COVERAGE = "admin_monitor_ingest_coverage"
KEY_JOB_PLOT_KEYSET = "job_plot_keyset"

# HPCPerfStats Monitor Valkey/RabbitMQ stats: short TTL to avoid hammering backends
TIMEOUT_ADMIN_STATS = 10
# Ingest coverage section reads Valkey only (sweeper does the scan).
TIMEOUT_ADMIN_INGEST_COVERAGE = 60


def make_cache_key(prefix: str, *parts: Any) -> str:
  """
  Build a cache key from a prefix and optional parts joined by ':'.

  Args:
    prefix (str): String for prefix.
    *parts (Any): Extra positional values for ``parts``; element types match
    the helper's documented protocol.

  Returns:
    str: str produced by this call.

  Examples:
    >>> make_cache_key("x")  # doctest: +SKIP
  """
  if not parts:
    return prefix
  return ":".join([prefix] + [str(p) for p in parts])


def register_job_plot_cache_key(jid: Any, cache_key: Any) -> None:
  """
  Track per-jid plot cache keys to avoid expensive wildcard scans.

  Args:
    jid (Any): Jid passed to this helper.
    cache_key (Any): Cache key passed to this helper.

  Returns:
    None

  Examples:
    >>> register_job_plot_cache_key(None, None)  # doctest: +SKIP
  """
  if not jid or not cache_key:
    return
  client = get_valkey_client()
  if client is None:
    return
  with contextlib.suppress(Exception):
    client.sadd(f"{KEY_JOB_PLOT_KEYSET}:{jid}", cache_key)


KEY_JID_HOST_WINDOW_ROW_COUNT = "jid_hwrow"


def invalidate_jid_host_window_row_count_cache(
  jids: Any,
  *,
  ingest_fast: bool = False,
) -> None:
  """
  Drop cached window row counts for ``jid_table`` large-job gating.

  Args:
    jids (Any): Jids passed to this helper.
    ingest_fast (bool): When True, skip Valkey wildcard SCAN (TTL expiry).

  Returns:
    None

  Examples:
    >>> invalidate_jid_host_window_row_count_cache(None)  # doctest: +SKIP
  """
  if not jids or ingest_fast:
    return
  client = get_valkey_client()
  if client is None:
    return
  try:
    for jid in jids:
      if not jid:
        continue
      needle = f"{KEY_JID_HOST_WINDOW_ROW_COUNT}:{jid}:"
      for raw_key in client.scan_iter(match=f"*{needle}*", count=500):
        with contextlib.suppress(Exception):
          client.delete(raw_key)
  except Exception:
    pass
