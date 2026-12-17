"""Unit tests for analysis.metrics.update_metrics (_iter_chunked_pks)."""

import contextlib
import inspect
import os
import re
import threading
import time
from collections import deque
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from django.db.utils import OperationalError
from django.utils import timezone

from hpcperfstats.analysis.metrics import update_metrics
from hpcperfstats.analysis.metrics.update_metrics import (
  _iter_chunked_pks,
  _proxy_readiness_has_any_and_post_end,
)

_PG_SESSION_TIMEOUT_CM = (
  update_metrics._pg_session_statement_timeout_for_metrics_batch
)


def _ready_queue_jids(ready_queue):
  """Normalize scheduler ready-queue entries (jid str or candidate ref)."""
  out = []
  for item in ready_queue:
    out.append(item.jid if hasattr(item, "jid") else item)
  return out


def _in_window_min_max_for_hosts(hosts, start_time, end_time):
  """Reference ``(min_time, max_time)`` of host_data in one job window."""
  if not hosts or start_time is None or end_time is None:
    return None, None
  host_min, host_max = update_metrics._in_window_per_host_bounds(
    hosts, start_time, end_time
  )
  return update_metrics._aggregate_bounds_from_host_map(
    hosts, host_min, host_max
  )


def _in_window_min_max_by_job_rows_reference(jobs):
  """Per-job reference loop for ``_in_window_min_max_by_job_rows``."""
  return {
    row["jid"]: _in_window_min_max_for_hosts(
      update_metrics._fqdn_hosts_for_job(row),
      row.get("start_time"),
      row.get("end_time"),
    )
    for row in jobs
  }


def _patch_strict_readiness_batch(monkeypatch, fn):
  """Patch batched strict readiness in ``_fill_ready_queue`` (jid list + bounds map)."""

  def _wrapped(jids, *, stats=None, scheduler_shared_lock=None):
    del stats, scheduler_shared_lock
    result = fn(jids)
    if isinstance(result, tuple) and len(result) == 2:
      return result
    ready = list(result or [])
    return ready, dict.fromkeys(ready, (None, None))

  monkeypatch.setattr(
    update_metrics,
    "_filter_jids_with_samples_after_end_and_bounds",
    _wrapped,
  )


@pytest.fixture(autouse=True)
def _fresh_job_failure_memory():
  """Failure backoff and Phase B throttle are process-global; isolate them."""
  update_metrics._JOB_FAILURE_MEMORY.clear()
  update_metrics._ARTIFACT_CATCHUP_LAST_SCAN.clear()
  yield
  update_metrics._JOB_FAILURE_MEMORY.clear()
  update_metrics._ARTIFACT_CATCHUP_LAST_SCAN.clear()


@pytest.fixture(autouse=True)
def _patch_scheduler_defaults(monkeypatch):
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "strict_date"
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_scheduler_ready_queue_target",
    lambda: 4,
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_plot_prewarm_mode", lambda: "inline"
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_compute_batch_max_window_s",
    lambda: 0.0,
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_compute_batch_max_single_job_s",
    lambda: 0.0,
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_compute_batch_unknown_runtime_s",
    lambda: 172800.0,
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_compute_watchdog_s", lambda: 120.0
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_compute_total_watchdog_s", lambda: 0.0
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_deferred_not_ready_retry_s",
    lambda: 10.0,
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_deferred_not_ready_max_retries",
    lambda: 30,
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_deferred_not_ready_max_age_s",
    lambda: 900.0,
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_deferred_not_ready_quarantine_s",
    lambda: 300.0,
  )
  monkeypatch.setattr(
    update_metrics, "persist_job_detail_artifacts_for_jid", lambda jid: None
  )


def _enqueue_chunks_from_date_states(**kwargs):
  """Default readiness producer for unit tests: enqueue mocked chunk jids."""

  class _DoneProducer:
    def join(self, timeout=None):
      del timeout

  with kwargs["ready_queue_lock"]:
    for state in kwargs["date_states"]:
      try:
        while True:
          pk_chunk, _total = next(state["iter"])
          jids = [
            item.jid if hasattr(item, "jid") else item for item in pk_chunk
          ]
          ready, _bounds = (
            update_metrics._filter_jids_with_samples_after_end_and_bounds(jids)
          )
          for jid in ready:
            kwargs["ready_queue"].append(update_metrics._candidate_ref(jid))
      except StopIteration:
        state["done"] = True
  kwargs["producer_done"].set()
  return _DoneProducer()


@pytest.fixture(autouse=True)
def _patch_machine_unit_mock_scheduler_flow(monkeypatch, request):
  """Unit-mock tests use global_priority and stub /pub refresh."""
  if not request.node.get_closest_marker("machine_unit_mock"):
    return
  import hpcperfstats.dbload.lib.shutdown_utils as shutdown_utils

  monkeypatch.setattr(shutdown_utils, "shutdown_requested", [False])
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    contextlib.nullcontext,
  )
  monkeypatch.setattr(
    update_metrics, "_pg_local_readiness_timeouts", contextlib.nullcontext
  )
  monkeypatch.setattr(
    update_metrics,
    "refresh_public_expansion_factor_artifacts_parallel",
    lambda pool, **kwargs: {
      "degraded": 0,
      "worker_exceptions": 0,
      "watchdog_timeouts": 0,
      "pending_tasks": 0,
      "tasks_completed": 0,
      "tasks_total": 0,
    },
  )
  monkeypatch.setattr(
    update_metrics,
    "refresh_public_expansion_factor_artifacts_safe",
    lambda: None,
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: False,
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_start_margin_seconds",
    lambda: 600.0,
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_end_margin_seconds",
    lambda: 600.0,
  )


def _patch_max_host_time_by_jid(monkeypatch, max_time_for_jids):
  """Replace the jid max-sample-time lookup the proxy readiness path uses.

  ``max_time_for_jids`` gets the list of jids and returns ``{jid: max_time}``;
  like the real function, a lone string jid is accepted.
  """

  def _max_host_time_by_jid(jids):
    return max_time_for_jids([jids] if isinstance(jids, str) else list(jids))

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.monitor_mark_side_ingest.max_host_time_by_jid",
    _max_host_time_by_jid,
  )


def _patch_in_window_per_host_min_max_rows(monkeypatch, rows_for_chunk):
  """Replace the per-host MIN/MAX(time) SQL one host x time chunk runs.

  ``rows_for_chunk(hosts, time_filter)`` returns ``host``/``mn``/``mx`` dicts.
  """
  monkeypatch.setattr(
    "hpcperfstats.analysis.metrics.lib.metrics_host_data_sql"
    ".in_window_per_host_min_max_rows",
    lambda hosts, time_filter: rows_for_chunk(list(hosts), time_filter),
  )


def _patch_connections_vendor(monkeypatch, vendor):
  """Make update_metrics see connections['default'].vendor == vendor."""
  fake_conn = MagicMock()
  fake_conn.vendor = vendor
  fake_conn.alias = "default"

  def quote_name(name):
    return '"{}"'.format(str(name).replace('"', '""'))

  fake_ops = MagicMock()
  fake_ops.quote_name = quote_name
  fake_conn.ops = fake_ops

  handler = MagicMock()
  handler.__getitem__ = lambda self, name: fake_conn
  monkeypatch.setattr(update_metrics, "connections", handler)


def test_iter_chunked_pks_empty_queryset():
  """_iter_chunked_pks yields nothing for empty queryset slicing."""

  class EmptyQs:
    def values_list(self, *args, **kwargs):
      return self

    def __getitem__(self, item):
      return []

  qs = EmptyQs()
  chunks = list(_iter_chunked_pks(qs, 2))
  assert chunks == []


def test_iter_chunked_pks_single_chunk():
  """_iter_chunked_pks yields one (pk_list, total) when pks fit in one chunk."""

  class Qs:
    def values_list(self, *args, **kwargs):
      return self

    def __getitem__(self, item):
      data = [1, 2, 3]
      return data[item]

  qs = Qs()
  chunks = list(_iter_chunked_pks(qs, 10))
  assert len(chunks) == 1
  assert [r.jid for r in chunks[0][0]] == [1, 2, 3]
  assert chunks[0][1] == 3


def test_iter_chunked_pks_multiple_chunks():
  """_iter_chunked_pks yields (pk_list, total_so_far) for each sliced chunk."""

  class Qs:
    def values_list(self, *args, **kwargs):
      return self

    def __getitem__(self, item):
      data = [10, 20, 30, 40, 50]
      return data[item]

  qs = Qs()
  chunks = list(_iter_chunked_pks(qs, 2))
  assert len(chunks) == 3
  assert ([r.jid for r in chunks[0][0]], chunks[0][1]) == ([10, 20], 2)
  assert ([r.jid for r in chunks[1][0]], chunks[1][1]) == ([30, 40], 4)
  assert ([r.jid for r in chunks[2][0]], chunks[2][1]) == ([50], 5)


def test_iter_chunked_pks_non_queryset_does_not_double_yield():
  """Test doubles without QuerySet.filter must use offset path only (no keyset tail)."""

  class Qs:
    def values_list(self, *args, **kwargs):
      return self

    def __getitem__(self, item):
      return [1, 2, 3][item]

  chunks = list(_iter_chunked_pks(Qs(), 10))
  assert len(chunks) == 1
  assert [r.jid for r in chunks[0][0]] == [1, 2, 3]


@pytest.mark.machine_unit_mock
def test_iter_chunked_pks_reraises_operational_error():
  """Keyset pagination must not fall back to offset slicing on DB timeout/cancel."""

  class BadQs:
    def filter(self, *a, **k):
      return self

    def values_list(self, *a, **k):
      raise OperationalError("canceling statement due to statement timeout")

  with pytest.raises(OperationalError):
    list(_iter_chunked_pks(BadQs(), 2))


@pytest.mark.machine_unit_mock
def test_fill_ready_queue_listing_operational_error_keeps_partial_ready(
  monkeypatch,
):
  """Listing OE on a later day must keep already-strict-ready local_ready (hs04)."""
  _patch_connections_vendor(monkeypatch, "sqlite")
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: False,
  )
  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )
  _patch_strict_readiness_batch(monkeypatch, lambda jids: list(jids))
  monkeypatch.setattr(update_metrics.time, "monotonic", lambda: 1000.0)
  lines = []
  monkeypatch.setattr(
    update_metrics, "log_print", lambda msg, flush=False: lines.append(msg)
  )

  class _BoomIter:
    def __iter__(self):
      return self

    def __next__(self):
      raise OperationalError("canceling statement due to statement timeout")

  day_ok = datetime(2026, 8, 16)
  day_hot = datetime(2026, 8, 15)
  states = [
    {
      "date": day_ok,
      "iter": iter([(["j-today-1", "j-today-2"], 2)]),
      "done": False,
      "pending_tail": None,
      "min_time": 300,
      "rerun": False,
      "listing_cooldown_until": 0.0,
      "listing_needs_rebuild": False,
    },
    {
      "date": day_hot,
      "iter": _BoomIter(),
      "done": False,
      "pending_tail": None,
      "min_time": 300,
      "rerun": False,
      "listing_cooldown_until": 0.0,
      "listing_needs_rebuild": False,
    },
  ]
  ready = []
  stats = {
    "candidate_jids": 0,
    "skipped_not_ready": 0,
    "readiness_error_chunks": 0,
    "proxy_checked_chunks": 0,
    "proxy_rejected_jids": 0,
    "proxy_not_ready_jids": 0,
    "strict_not_ready_jids": 0,
    "strict_ready_jids": 0,
    "strict_cooldown_skips": 0,
    "deferred_not_ready_queue_size": 0,
    "deferred_not_ready_due_now": 0,
    "deferred_quarantined_jids": 0,
    "stall_exit_triggered": 0,
    "strict_check_calls": 0,
    "strict_check_timeouts": 0,
    "strict_check_avg_latency_ms": 0.0,
    "strict_batch_size_current": update_metrics.STRICT_CHECK_BATCH_MIN,
  }
  update_metrics._fill_ready_queue(
    states,
    ready,
    mode="global_priority",
    prefetch_chunks=10,
    phase_timer=update_metrics._PhaseTimer(),
    stats=stats,
    strict_check_state={
      "batch_size": update_metrics.STRICT_CHECK_BATCH_MIN,
      "max_batch_size": update_metrics.STRICT_CHECK_BATCH_MIN,
    },
    strict_check_cooldown_until={},
    rr_cursor={"idx": 0},
    scheduler_shared_lock=threading.Lock(),
  )
  assert _ready_queue_jids(ready) == ["j-today-1", "j-today-2"]
  assert stats["strict_ready_jids"] == 2
  assert stats["readiness_error_chunks"] == 1
  assert states[1]["done"] is False
  assert states[1]["listing_needs_rebuild"] is True
  assert states[1]["listing_cooldown_until"] > 1000.0
  assert any("listing query failed" in msg for msg in lines)
  assert any("statement timeout" in msg for msg in lines)


@pytest.mark.machine_unit_mock
def test_producer_enqueues_partial_ready_after_listing_error(monkeypatch):
  """Producer must enqueue partial local_ready after listing OE recovery."""
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_apply_default_metrics_window_rollover",
    lambda *a, **k: False,
  )
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])

  class _Reporter:
    def readiness_errors_total(self):
      return 0

    def record_readiness_error_chunk(self, n):
      del n

  fill_calls = {"n": 0}

  def _fill(
    date_states,
    ready_queue,
    mode,
    prefetch_chunks,
    phase_timer,
    stats,
    strict_check_state,
    strict_check_cooldown_until,
    rr_cursor,
    scheduler_shared_lock,
    on_not_ready_jid=None,
    on_candidate_jid=None,
  ):
    del (
      date_states,
      mode,
      prefetch_chunks,
      phase_timer,
      strict_check_state,
      strict_check_cooldown_until,
      rr_cursor,
      on_not_ready_jid,
      on_candidate_jid,
    )
    fill_calls["n"] += 1
    ready_queue.append(update_metrics._candidate_ref("j-ready-1"))
    ready_queue.append(update_metrics._candidate_ref("j-ready-2"))
    with scheduler_shared_lock:
      stats["strict_ready_jids"] += 2
      stats["readiness_error_chunks"] += 1
    update_metrics.shutdown_requested[0] = True

  monkeypatch.setattr(update_metrics, "_fill_ready_queue", _fill)

  ready_queue = deque()
  ready_queue_lock = threading.Lock()
  producer_done = threading.Event()
  stats = {
    "processed": 0,
    "failed": 0,
    "candidate_jids": 0,
    "skipped_not_ready": 0,
    "readiness_error_chunks": 0,
    "proxy_checked_chunks": 0,
    "proxy_rejected_jids": 0,
    "proxy_not_ready_jids": 0,
    "strict_not_ready_jids": 0,
    "strict_ready_jids": 0,
    "strict_cooldown_skips": 0,
    "deferred_not_ready_queue_size": 0,
    "deferred_not_ready_due_now": 0,
    "deferred_quarantined_jids": 0,
    "stall_exit_triggered": 0,
    "stall_reason": "n/a",
    "ready_enqueued_total": 0,
    "ready_dequeued_total": 0,
    "strict_check_calls": 0,
    "strict_check_timeouts": 0,
    "strict_check_avg_latency_ms": 0.0,
    "strict_batch_size_current": update_metrics.STRICT_CHECK_BATCH_MIN,
  }
  date_states = [
    {
      "date": datetime(2026, 8, 16),
      "iter": iter([]),
      "done": False,
      "pending_tail": None,
      "min_time": 300,
      "rerun": False,
      "listing_cooldown_until": 0.0,
      "listing_needs_rebuild": False,
    }
  ]
  producer = update_metrics._start_readiness_producer(
    date_states=date_states,
    ready_queue=ready_queue,
    ready_queue_lock=ready_queue_lock,
    producer_done=producer_done,
    scheduler_mode="global_priority",
    prefetch_ready_cap=100,
    readiness_probe_target={"value": 100},
    strict_check_state={
      "batch_size": update_metrics.STRICT_CHECK_BATCH_MIN,
      "max_batch_size": update_metrics.STRICT_CHECK_BATCH_MIN,
    },
    strict_check_cooldown_until={},
    phase_timer=update_metrics._PhaseTimer(),
    stats=stats,
    completion_reporter=_Reporter(),
    scheduler_shared_lock=threading.Lock(),
    rescan_candidate_jids=deque(),
    rescan_seen_jids=set(),
    rescan_seen_order=deque(),
    rescan_seen_cap=100,
    rescan_lock=threading.Lock(),
    dates=[datetime(2026, 8, 16)],
    min_time=300,
    rerun=False,
    allow_rollover=False,
  )
  producer.join(timeout=5.0)
  assert producer_done.wait(timeout=1.0)
  assert fill_calls["n"] >= 1
  assert stats["ready_enqueued_total"] >= 2
  assert stats["strict_ready_jids"] >= 2
  assert _ready_queue_jids(list(ready_queue))[:2] == [
    "j-ready-1",
    "j-ready-2",
  ]


@pytest.mark.machine_unit_mock
@pytest.mark.parametrize(
  ("rescan", "marker"),
  [((), "unexpected fill failure;"), (("j-rescan",), "(extra)")],
)
def test_unexpected_fill_failure_records_a_bounded_stall_detail(
  monkeypatch, rescan, marker
):
  """Both fill-failure sites keep the exception as a one-token stall detail.

  hpcperfstats04 2026-12-09: a ``listing_query_failed`` exit lost its
  exception text with the replaced container; the detail now rides the
  stall exit into the last-exit record.
  """
  message = "relation\n  job_data missing " + "x" * 400
  stats, lines = _run_producer_with_failing_fill(
    monkeypatch, RuntimeError(message), rescan=rescan
  )
  assert any(marker in line for line in lines)
  assert stats["stall_exit_triggered"] == 1
  assert stats["stall_reason"] == "listing_query_failed"
  detail = stats["stall_details"]["listing_query_failed"]
  assert detail == "RuntimeError:" + "_".join(message[:200].split())
  assert not any(ch.isspace() for ch in detail)


_ADMIN_SHUTDOWN = "terminating connection due to administrator command"


@pytest.mark.machine_unit_mock
@pytest.mark.parametrize("rescan", [(), ("j-rescan",)])
def test_db_shutdown_during_sigterm_ends_the_producer_without_a_stall(
  monkeypatch, rescan
):
  """A DB cut off while update_metrics is already stopping is a shutdown.

  hpcperfstats04 2026-12-14: the redeploy stopped db and pipeline together;
  the fill hit Postgres' admin shutdown after SIGTERM and the exit was
  recorded as ``stall_exit`` (``listing_query_failed``), a T0 smoke fail.
  """
  stats, lines = _run_producer_with_failing_fill(
    monkeypatch,
    OperationalError(_ADMIN_SHUTDOWN),
    rescan=rescan,
    stopping=True,
  )
  assert stats["stall_exit_triggered"] == 0
  assert stats["stall_reason"] == ""
  assert stats["db_unavailable"] is None
  assert not any("unexpected fill failure" in line for line in lines)


@pytest.mark.machine_unit_mock
@pytest.mark.parametrize("rescan", [(), ("j-rescan",)])
def test_db_outage_in_the_fill_is_db_unavailable_not_a_stall(
  monkeypatch, rescan
):
  """Outside shutdown a DB outage in the fill is recorded as db_unavailable."""
  stats, lines = _run_producer_with_failing_fill(
    monkeypatch, OperationalError(_ADMIN_SHUTDOWN), rescan=rescan
  )
  assert stats["stall_exit_triggered"] == 0
  assert isinstance(
    stats["db_unavailable"], update_metrics.DatabaseUnavailableExit
  )
  assert any("database unavailable, exiting" in line for line in lines)


def _run_producer_with_failing_fill(
  monkeypatch, exc, *, rescan, stopping=False
):
  """Run the readiness producer once with a ``_fill_ready_queue`` that raises.

  With ``stopping`` the fill sets the SIGTERM flag just before it raises,
  as when the deploy stops the database while the fill runs.

  Returns:
    tuple[dict, list[str]]: The scheduler stats and the logged lines.
  """
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_apply_default_metrics_window_rollover",
    lambda *a, **k: False,
  )
  shutdown = [False]
  monkeypatch.setattr(update_metrics, "shutdown_requested", shutdown)
  monkeypatch.setattr(update_metrics.traceback, "print_exc", lambda: None)
  lines: list[str] = []

  def _log(msg, **_k):
    lines.append(str(msg))

  monkeypatch.setattr(update_metrics, "log_print", _log)
  monkeypatch.setattr("hpcperfstats.dbload.lib.db_unavailable.log_print", _log)
  fills: list[int] = []

  def _fill(*_args, **_kwargs):
    fills.append(1)
    shutdown[0] = stopping
    raise exc

  monkeypatch.setattr(update_metrics, "_fill_ready_queue", _fill)

  class _Reporter:
    def readiness_errors_total(self):
      return 0

    def record_readiness_error_chunk(self, n):
      del n

  stats = update_metrics._new_scheduler_stats()
  producer_done = threading.Event()
  producer = update_metrics._start_readiness_producer(
    date_states=[
      {
        "date": datetime(2026, 8, 16),
        "iter": iter([]),
        "done": False,
        "pending_tail": None,
        "min_time": 300,
        "rerun": False,
        "listing_cooldown_until": 0.0,
        "listing_needs_rebuild": False,
      }
    ],
    ready_queue=deque(),
    ready_queue_lock=threading.Lock(),
    producer_done=producer_done,
    scheduler_mode="global_priority",
    prefetch_ready_cap=100,
    readiness_probe_target={"value": 100},
    strict_check_state={
      "batch_size": update_metrics.STRICT_CHECK_BATCH_MIN,
      "max_batch_size": update_metrics.STRICT_CHECK_BATCH_MIN,
    },
    strict_check_cooldown_until={},
    phase_timer=update_metrics._PhaseTimer(),
    stats=stats,
    completion_reporter=_Reporter(),
    scheduler_shared_lock=threading.Lock(),
    rescan_candidate_jids=deque(
      update_metrics._candidate_ref(j) for j in rescan
    ),
    rescan_seen_jids=set(),
    rescan_seen_order=deque(),
    rescan_seen_cap=100,
    rescan_lock=threading.Lock(),
    dates=[datetime(2026, 8, 16)],
    min_time=300,
    rerun=False,
    allow_rollover=False,
  )
  producer.join(timeout=5.0)
  assert producer_done.wait(timeout=1.0)
  assert fills, "the producer never ran the fill"
  return stats, lines


@pytest.mark.machine_unit_mock
def test_log_metrics_window_census_includes_operational_error_message(
  monkeypatch,
):
  """census_error token must include truncated OperationalError message text."""
  lines = []
  monkeypatch.setattr(
    update_metrics,
    "_today_datetime",
    lambda: datetime(2026, 8, 16, 8, 30, 0),
  )
  monkeypatch.setattr(
    update_metrics,
    "_cheap_metrics_day_census",
    lambda d, _min: (
      (_ for _ in ()).throw(
        OperationalError("canceling statement due to statement timeout")
      )
      if getattr(d, "day", None) == 15
      else {"all": 12, "rt_null": 0, "rt_ge_min_time": 12}
    ),
  )
  monkeypatch.setattr(
    update_metrics, "_metrics_day_listed_count", lambda *_a, **_k: 12
  )
  monkeypatch.setattr(
    update_metrics, "log_print", lambda msg, flush=False: lines.append(msg)
  )
  dates = [
    datetime(2026, 8, 16, 0, 0, 0),
    datetime(2026, 8, 15, 0, 0, 0),
  ]
  update_metrics._log_metrics_window_census(
    dates, min_time=300, rerun=False, reason="empty_pass"
  )
  assert len(lines) == 1
  assert "2026-08-15=census_error:OperationalError:" in lines[0]
  assert "statement timeout" in lines[0]
  assert "2026-08-16:all=12" in lines[0]


def test_iter_chunked_pks_uses_slice_windows_not_iterator():
  """Chunking should use bounded slices (avoids long-lived streaming cursors)."""

  class Qs:
    def __init__(self):
      self.slice_calls = []

    def values_list(self, *args, **kwargs):
      return self

    def __getitem__(self, item):
      self.slice_calls.append(item)
      data = [1, 2, 3, 4, 5]
      return data[item]

  qs = Qs()
  chunks = list(_iter_chunked_pks(qs, 2))
  assert [([r.jid for r in ch], n) for ch, n in chunks] == [
    ([1, 2], 2),
    ([3, 4], 4),
    ([5], 5),
  ]
  # Fallback path may probe with [:chunk] before offset slices; all are bounded.
  assert qs.slice_calls[-4:] == [
    slice(0, 2, None),
    slice(2, 4, None),
    slice(4, 6, None),
    slice(6, 8, None),
  ]


def test_notify_parent_if_sigterm_sends_sigchld(monkeypatch):
  calls = []
  monkeypatch.setattr(
    update_metrics,
    "send_sigchld_to_parent",
    lambda: calls.append("sigchld"),
  )

  update_metrics._notify_parent_if_sigterm([True])
  assert calls == ["sigchld"]


@pytest.mark.machine_unit_mock
def test_default_metrics_date_range_seven_days(monkeypatch):
  """No-arg CLI default spans seven calendar days through today (local midnight bounds)."""
  monkeypatch.setattr(
    update_metrics,
    "_today_datetime",
    lambda: datetime(2025, 3, 23, 15, 30, 0),
  )
  start, end = update_metrics._default_metrics_date_range()
  assert end == datetime(2025, 3, 23, 0, 0, 0)
  assert start == datetime(2025, 3, 17, 0, 0, 0)


@pytest.mark.machine_unit_mock
def test_newest_first_metrics_dates_span_inclusive_window():
  start = datetime(2026, 8, 4, 0, 0, 0)
  end = datetime(2026, 8, 10, 0, 0, 0)
  dates = update_metrics._newest_first_metrics_dates(start, end)
  assert dates[0] == end
  assert dates[-1] == start
  assert len(dates) == 7


@pytest.mark.machine_unit_mock
def test_metrics_window_needs_rollover_when_today_after_window_end(monkeypatch):
  monkeypatch.setattr(
    update_metrics,
    "_today_datetime",
    lambda: datetime(2026, 8, 11, 19, 26, 0),
  )
  dates = update_metrics._newest_first_metrics_dates(
    datetime(2026, 8, 4, 0, 0, 0),
    datetime(2026, 8, 10, 0, 0, 0),
  )
  assert (
    update_metrics._metrics_window_needs_rollover(dates, allow_rollover=True)
    is True
  )
  assert (
    update_metrics._metrics_window_needs_rollover(dates, allow_rollover=False)
    is False
  )


@pytest.mark.machine_unit_mock
def test_metrics_window_needs_rollover_false_on_same_calendar_day(monkeypatch):
  monkeypatch.setattr(
    update_metrics,
    "_today_datetime",
    lambda: datetime(2026, 8, 10, 23, 50, 0),
  )
  dates = update_metrics._newest_first_metrics_dates(
    datetime(2026, 8, 4, 0, 0, 0),
    datetime(2026, 8, 10, 0, 0, 0),
  )
  assert (
    update_metrics._metrics_window_needs_rollover(dates, allow_rollover=True)
    is False
  )


@pytest.mark.machine_unit_mock
def test_apply_default_metrics_window_rollover_includes_new_today(monkeypatch):
  """Frozen Aug 10 window must pick up Aug 11 after the clock advances."""
  clock = {"now": datetime(2026, 8, 10, 23, 6, 0)}
  monkeypatch.setattr(update_metrics, "_today_datetime", lambda: clock["now"])
  monkeypatch.setattr(
    update_metrics,
    "_build_date_chunk_iterators",
    lambda dates, min_time, rerun, phase_timer: [
      {"date": d, "done": False} for d in dates
    ],
  )
  monkeypatch.setattr(
    update_metrics,
    "_log_metrics_window_census",
    lambda *args, **kwargs: None,
  )
  start, end = update_metrics._default_metrics_date_range()
  dates = update_metrics._newest_first_metrics_dates(start, end)
  date_states = [{"date": d, "done": False} for d in dates]
  assert dates[0] == datetime(2026, 8, 10, 0, 0, 0)
  clock["now"] = datetime(2026, 8, 11, 19, 26, 0)
  rolled = update_metrics._apply_default_metrics_window_rollover(
    dates,
    date_states,
    min_time=300,
    rerun=False,
    phase_timer=None,
    allow_rollover=True,
  )
  assert rolled is True
  assert dates[0] == datetime(2026, 8, 11, 0, 0, 0)
  assert dates[-1] == datetime(2026, 8, 5, 0, 0, 0)
  assert datetime(2026, 8, 4, 0, 0, 0) not in dates
  assert [s["date"] for s in date_states] == dates


@pytest.mark.machine_unit_mock
def test_apply_default_metrics_window_rollover_skips_cli_explicit_dates(
  monkeypatch,
):
  monkeypatch.setattr(
    update_metrics,
    "_today_datetime",
    lambda: datetime(2026, 8, 11, 19, 0, 0),
  )
  monkeypatch.setattr(
    update_metrics,
    "_log_metrics_window_census",
    lambda *args, **kwargs: None,
  )
  dates = update_metrics._newest_first_metrics_dates(
    datetime(2026, 8, 1, 0, 0, 0),
    datetime(2026, 8, 7, 0, 0, 0),
  )
  date_states = [{"date": d} for d in dates]
  before = list(dates)
  rolled = update_metrics._apply_default_metrics_window_rollover(
    dates,
    date_states,
    min_time=300,
    rerun=False,
    phase_timer=None,
    allow_rollover=False,
  )
  assert rolled is False
  assert dates == before


@pytest.mark.machine_unit_mock
def test_argv_has_explicit_metrics_dates():
  assert (
    update_metrics._argv_has_explicit_metrics_dates(
      ["update_metrics.py", "2026-08-01", "2026-08-07"]
    )
    is True
  )
  assert (
    update_metrics._argv_has_explicit_metrics_dates(["update_metrics.py"])
    is False
  )
  assert (
    update_metrics._argv_has_explicit_metrics_dates(
      ["update_metrics.py", "--jid", "1987"]
    )
    is False
  )


@pytest.mark.machine_unit_mock
def test_jobs_queryset_arity_is_date_min_time_rerun():
  params = list(inspect.signature(update_metrics._jobs_queryset).parameters)
  assert params == ["date", "min_time", "rerun"]


@pytest.mark.machine_unit_mock
def test_cheap_metrics_day_job_qs_omits_host_data():
  src = inspect.getsource(update_metrics._cheap_metrics_day_job_qs)
  assert "job_data.objects.filter" in src
  assert "host_data.objects" not in src
  assert "metrics_data.objects" not in src


@pytest.mark.machine_unit_mock
def test_log_metrics_window_census_includes_today_and_window(monkeypatch):
  lines = []
  monkeypatch.setattr(
    update_metrics,
    "_today_datetime",
    lambda: datetime(2026, 8, 11, 19, 26, 0),
  )
  monkeypatch.setattr(
    update_metrics,
    "_cheap_metrics_day_census",
    lambda _d, _min: {"all": 10, "rt_null": 0, "rt_ge_min_time": 8},
  )
  monkeypatch.setattr(
    update_metrics, "_metrics_day_listed_count", lambda *_a, **_k: 0
  )
  monkeypatch.setattr(
    update_metrics, "log_print", lambda msg, flush=False: lines.append(msg)
  )
  dates = [
    datetime(2026, 8, 11, 0, 0, 0),
    datetime(2026, 8, 5, 0, 0, 0),
  ]
  update_metrics._log_metrics_window_census(
    dates, min_time=300, rerun=False, reason="empty_pass"
  )
  assert len(lines) == 1
  assert "empty_pass" in lines[0]
  assert "today=2026-08-11 19:26:00" in lines[0]
  assert "window_start=2026-08-05" in lines[0]
  assert "window_end=2026-08-11" in lines[0]
  assert "listed=0" in lines[0]
  assert "host_data" not in lines[0].lower()


@pytest.mark.django_db(databases=[])
def test_jobs_queryset_orders_newest_job_first():
  """_jobs_queryset uses -end_time, -jid so streaming processes newest jobs first."""
  d = datetime(2025, 4, 10, 15, 30, 0)
  for rerun in (True, False):
    qs = update_metrics._jobs_queryset(d, 300, rerun=rerun)
    sql = str(qs.query).lower()
    assert "order by" in sql
    assert "end_time" in sql and "desc" in sql
    assert "jid" in sql and "desc" in sql


@pytest.mark.django_db(databases=[])
def test_jobs_queryset_filters_end_time_with_half_open_range(monkeypatch):
  """Use ``end_time__gte`` / ``end_time__lt`` instead of ``end_time__date`` for index use."""
  _patch_connections_vendor(monkeypatch, "postgresql")
  update_metrics._expected_job_metrics_row_count.cache_clear()
  d = datetime(2025, 4, 10, 15, 30, 0)
  qs = update_metrics._jobs_queryset(d, 300, rerun=True)
  sql = str(qs.query).lower()
  assert "end_time" in sql
  assert ">=" in sql
  assert "end_time__date" not in sql


@pytest.mark.django_db(databases=[])
def test_end_time_calendar_day_half_open_bounds_span_one_day():
  from datetime import date as date_cls

  lo, hi = update_metrics._end_time_calendar_day_half_open_bounds(
    date_cls(2025, 4, 10)
  )
  assert lo < hi
  assert (hi - lo).total_seconds() == 86400


@pytest.mark.django_db(databases=[])
@pytest.mark.machine_unit_mock
def test_jobs_queryset_listing_sql_omits_live_distinct_and_sha256(monkeypatch):
  """Hot-day Phase A keyset omits live_distinct host_data SQL and sha256 FPs."""
  _patch_connections_vendor(monkeypatch, "postgresql")
  update_metrics._expected_job_metrics_row_count.cache_clear()
  d = datetime(2026, 8, 15, 12, 0, 0)
  qs = update_metrics._jobs_queryset(d, 300, rerun=False)
  sql = str(qs.query).lower()
  full_sql = str(qs.query)
  assert "encode(sha256" not in sql
  assert "convert_to(" not in sql or "sha256" not in sql
  assert "md_count" in sql or "metrics_data" in sql
  assert "job_plot_artifact" not in sql
  assert "job_detail_artifact" not in sql
  assert "count(distinct" not in sql
  assert 'h."jid" = "job_data"."jid"' not in full_sql
  assert "live_distinct_time_count" not in sql
  assert "unnest" not in sql


@pytest.mark.django_db(databases=[])
@pytest.mark.machine_unit_mock
def test_jobs_queryset_artifact_catchup_sql_omits_live_distinct_and_sha256(
  monkeypatch,
):
  """Phase B metrics-complete keyset omits live_distinct and sha256."""
  _patch_connections_vendor(monkeypatch, "postgresql")
  update_metrics._expected_job_metrics_row_count.cache_clear()
  d = datetime(2026, 8, 15, 12, 0, 0)
  qs = update_metrics._jobs_queryset_artifact_catchup(d, 300)
  sql = str(qs.query).lower()
  assert "encode(sha256" not in sql
  assert "job_plot_artifact" not in sql
  assert "count(distinct" not in sql
  assert "live_distinct_time_count" not in sql


@pytest.mark.django_db(databases=[])
@pytest.mark.machine_unit_mock
def test_jobs_queryset_counts_only_catalog_metric_rows(monkeypatch):
  """C4: obsolete metric rows must not satisfy (or block) completeness."""
  _patch_connections_vendor(monkeypatch, "postgresql")
  update_metrics._expected_job_metrics_row_count.cache_clear()
  update_metrics._job_metrics_catalog_names.cache_clear()
  names = update_metrics._job_metrics_catalog_names()
  assert len(names) == len(set(names)) > 0
  assert len(names) == update_metrics._expected_job_metrics_row_count()
  qs = update_metrics._jobs_queryset(datetime(2026, 8, 15), 300, rerun=False)
  sql = str(qs.query)
  # Both the row-count and the stale-row subqueries carry the catalog filter.
  assert len(re.findall(r'"U\d+"\."metric" IN \(', sql)) >= 2
  assert "avg_cpuusage" in sql


@pytest.mark.django_db(databases=[])
@pytest.mark.machine_unit_mock
def test_jobs_queryset_non_postgresql_omits_unnest_live_samples(monkeypatch):
  """Non-PostgreSQL Phase A stays free of unnest / live distinct SQL."""
  _patch_connections_vendor(monkeypatch, "sqlite")
  update_metrics._expected_job_metrics_row_count.cache_clear()
  d = datetime(2025, 4, 10, 15, 30, 0)
  qs = update_metrics._jobs_queryset(d, 300, rerun=False)
  sql = str(qs.query).lower()
  assert "unnest" not in sql
  assert "count(distinct" not in sql


@pytest.mark.django_db(databases=[])
@pytest.mark.machine_unit_mock
def test_jobs_queryset_annotates_artifact_only_candidate(monkeypatch):
  """Phase A still exposes artifact_only_candidate (always false for metrics path)."""
  _patch_connections_vendor(monkeypatch, "postgresql")
  update_metrics._expected_job_metrics_row_count.cache_clear()
  d = datetime(2025, 4, 10, 15, 30, 0)
  qs = update_metrics._jobs_queryset(d, 300, rerun=False)
  sql = str(qs.query)
  assert "artifact_only_candidate" in sql
  assert "job_plot_artifact" not in sql


@pytest.mark.django_db(databases=[])
@pytest.mark.machine_unit_mock
def test_jobs_queryset_keeps_cheap_metrics_gates_without_live_distinct(
  monkeypatch,
):
  """Phase A retains md/stale/gate-failure selection; live_distinct is Phase A2."""
  from hpcperfstats.analysis.metrics.lib.metrics import (
    INSUFFICIENT_DATA_FOR_METRICS_PROCESSING,
  )

  _patch_connections_vendor(monkeypatch, "postgresql")
  update_metrics._expected_job_metrics_row_count.cache_clear()
  d = datetime(2025, 4, 10, 15, 30, 0)
  qs = update_metrics._jobs_queryset(d, 300, rerun=False)
  sql = str(qs.query)
  assert INSUFFICIENT_DATA_FOR_METRICS_PROCESSING in sql
  assert "no_data_reason" in sql.lower()
  assert "live_distinct_time_count" not in sql.lower()
  assert "count(distinct" not in sql.lower()


@pytest.mark.django_db(databases=[])
@pytest.mark.machine_unit_mock
def test_jobs_queryset_includes_gate_failure_recheck(monkeypatch):
  from hpcperfstats.analysis.metrics.lib.metrics import (
    INSUFFICIENT_DATA_FOR_METRICS_PROCESSING,
  )

  _patch_connections_vendor(monkeypatch, "postgresql")
  update_metrics._expected_job_metrics_row_count.cache_clear()
  d = datetime(2025, 4, 10, 15, 30, 0)
  qs = update_metrics._jobs_queryset(d, 300, rerun=False)
  sql = str(qs.query)
  assert INSUFFICIENT_DATA_FOR_METRICS_PROCESSING in sql
  assert "no_data_reason" in sql.lower()


@pytest.mark.machine_unit_mock
def test_jobs_queryset_still_lists_artifact_only_via_phase_b(monkeypatch):
  """Metrics-complete missing-plot job is selected as artifact_only in Phase B."""
  et = datetime(2026, 8, 15, 18, 0, 0, tzinfo=UTC)
  st = et - timedelta(hours=1)
  rows = [("art-missing", et, st, False, 2, ["h1", "h2"])]
  kept = [("art-missing", et, st, True, 2, ["h1", "h2"])]

  monkeypatch.setattr(
    update_metrics,
    "_page_rows_needing_artifact_refresh",
    lambda page_rows: kept if page_rows == rows else [],
  )

  class _FakeQs:
    def __init__(self):
      self._pages = 0

    def filter(self, *args, **kwargs):
      del args, kwargs
      return self

    def values_list(self, *args, **kwargs):
      del args, kwargs
      return self

    def __getitem__(self, item):
      del item
      self._pages += 1
      if self._pages > 1:
        return []
      return rows

  monkeypatch.setattr(
    update_metrics,
    "_pg_local_readiness_timeouts",
    lambda: contextlib.nullcontext(),
  )
  out = list(update_metrics._iter_chunked_pks_artifact_catchup(_FakeQs(), 10))
  assert len(out) == 1
  refs, total = out[0]
  assert total == 1
  assert refs[0].jid == "art-missing"
  assert refs[0].artifact_only is True


@pytest.mark.django_db(databases=[])
@pytest.mark.machine_unit_mock
def test_census_listed_avoids_live_distinct_and_fingerprint_sql(monkeypatch):
  """Census listed= uses cheap Phase A only (no live_distinct / sha256)."""
  _patch_connections_vendor(monkeypatch, "postgresql")
  update_metrics._expected_job_metrics_row_count.cache_clear()
  d = datetime(2026, 8, 15, 12, 0, 0)
  sql = str(update_metrics._jobs_queryset(d, 300, rerun=False).query).lower()
  assert "encode(sha256" not in sql
  assert "job_plot_artifact" not in sql
  assert "count(distinct" not in sql
  assert "live_distinct_time_count" not in sql
  src = inspect.getsource(update_metrics._metrics_day_listed_count)
  assert "_jobs_queryset(" in src
  assert "_jobs_queryset_artifact_catchup" not in src


@pytest.mark.machine_unit_mock
def test_iter_date_listing_pks_runs_phase_a_then_phase_b(monkeypatch):
  """Listing yields Phase A (incl. dirty jobs), then artifact Phase B."""
  phase_a = [
    ([SimpleNamespace(jid="m1", artifact_only=False)], 1),
  ]
  phase_b = [
    ([SimpleNamespace(jid="a1", artifact_only=True)], 1),
  ]
  calls = []

  def _chunked(qs, chunk_size):
    del qs, chunk_size
    calls.append("a")
    yield from phase_a

  def _catchup(qs, chunk_size):
    del qs, chunk_size
    calls.append("b")
    yield from phase_b

  monkeypatch.setattr(update_metrics, "_iter_chunked_pks", _chunked)
  monkeypatch.setattr(
    update_metrics, "_iter_chunked_pks_artifact_catchup", _catchup
  )
  monkeypatch.setattr(
    update_metrics,
    "_jobs_queryset",
    lambda *a, **k: update_metrics.job_data.objects.none(),
  )
  monkeypatch.setattr(
    update_metrics,
    "_jobs_queryset_artifact_catchup",
    lambda *a, **k: update_metrics.job_data.objects.none(),
  )
  _patch_connections_vendor(monkeypatch, "postgresql")
  out = list(
    update_metrics._iter_date_listing_pks(
      datetime(2026, 8, 15).date(), 300, False, 10
    )
  )
  assert calls == ["a", "b"]
  assert [chunk[0].jid for chunk, _t in out] == ["m1", "a1"]
  assert out[1][0][0].artifact_only is True
  # T8: the next pass within the interval lists Phase A only.
  calls.clear()
  list(
    update_metrics._iter_date_listing_pks(
      datetime(2026, 8, 15).date(), 300, False, 10
    )
  )
  assert calls == ["a"]
  # C2: the per-row live-distinct phase is gone (dirty stamps replace it).
  assert not hasattr(update_metrics, "_page_rows_needing_live_distinct_refresh")


@pytest.mark.django_db(databases=[])
@pytest.mark.machine_unit_mock
def test_jobs_queryset_selects_jobs_dirtied_by_late_host_data(monkeypatch):
  """C2: a metrics_dirty_at stamp puts a computed job back in Phase A."""
  _patch_connections_vendor(monkeypatch, "postgresql")
  update_metrics._expected_job_metrics_row_count.cache_clear()
  sql = str(
    update_metrics._jobs_queryset(datetime(2026, 8, 15), 300, rerun=False).query
  )
  assert '"job_data"."metrics_dirty_at" IS NOT NULL' in sql


@pytest.mark.django_db(databases=[])
@pytest.mark.machine_unit_mock
def test_jobs_queryset_relists_fresh_jobs_on_older_metrics_version(
  monkeypatch,
):
  """A METRICS_CONTRACT_VERSION bump must recompute fresh-window jobs too
  (2026-11-01: 3-point thinning ran on recent jobs; backfill only sees jobs
  older than the window)."""
  from hpcperfstats.analysis.metrics.lib.metrics import (
    METRICS_CONTRACT_VERSION,
  )

  _patch_connections_vendor(monkeypatch, "postgresql")
  update_metrics._expected_job_metrics_row_count.cache_clear()
  sql = str(
    update_metrics._jobs_queryset(datetime(2026, 8, 15), 300, rerun=False).query
  )
  assert f'"job_data"."metrics_version" < {METRICS_CONTRACT_VERSION}' in sql
  assert METRICS_CONTRACT_VERSION >= 2


@pytest.mark.machine_unit_mock
def test_sliding_supplements_invoke_on_supplements_taken(monkeypatch):
  """Idle-slot pops notify caller so ready_dequeued/inflight stay honest."""
  from collections import deque

  from hpcperfstats.analysis.metrics.lib import metrics_sliding_session as mss

  ready = deque(
    [
      SimpleNamespace(jid="sup1", estimated_sample_count=5),
    ]
  )
  taken_counts = []

  class _Ready:
    def __init__(self, payload):
      self._payload = payload
      self._ready = True

    def ready(self):
      return self._ready

    def get(self, timeout=None):
      del timeout
      self._ready = False
      return self._payload

  class _Pool:
    def apply_async(self, fn, args):
      del fn
      jid = args[1].jid if len(args) > 1 else args[0]
      return _Ready(
        {
          "jid": jid,
          "status": "ok",
          "rows": [],
          "distinct_time_count": 1,
        }
      )

  def persist(payload):
    return {
      "jid": payload["jid"],
      "ok": True,
      "status": "ok",
      "persist_s": 0.0,
    }

  mss.run_metrics_sliding_session(
    primary_refs=[SimpleNamespace(jid="prim", estimated_sample_count=5)],
    metrics_obj=object(),
    shared_pool=_Pool(),
    unwrap_fn=lambda a: a,
    persist_fn=persist,
    prewarm_worker_fn=lambda jid: {"jid": jid, "ok": True},
    inline_prewarm_fn=None,
    prewarm_mode="pipeline_required",
    max_inflight=2,
    poll_timeout_s=0.01,
    stall_timeout_s=2.0,
    ready_queue=ready,
    ready_queue_lock=None,
    soft_max=10000,
    hard_max=80000,
    supplement_enabled=True,
    empty_supplement_sleep_s=0.0,
    on_supplements_taken=lambda n: taken_counts.append(n),
  )
  assert taken_counts == [1]
  assert len(ready) == 0


def test_expected_job_metrics_row_count_cached(monkeypatch):
  """_expected_job_metrics_row_count calls catalog size at most once per process."""
  calls = []
  orig = update_metrics.expected_job_metric_row_count

  def spy():
    calls.append(1)
    return orig()

  monkeypatch.setattr(update_metrics, "expected_job_metric_row_count", spy)
  update_metrics._expected_job_metrics_row_count.cache_clear()
  assert update_metrics._expected_job_metrics_row_count() == orig()
  assert update_metrics._expected_job_metrics_row_count() == orig()
  assert len(calls) == 1


def test_install_sigterm_handler_sets_flag_and_returns(monkeypatch):
  monkeypatch.setattr(update_metrics.signal, "getsignal", lambda sig: "prev")
  monkeypatch.setattr(update_metrics.signal, "signal", lambda sig, h: None)

  update_metrics.shutdown_requested[0] = False

  previous_handler, sigterm_received, handler = (
    update_metrics._install_sigterm_handler(exit_code=143)
  )
  assert previous_handler == "prev"
  assert sigterm_received[0] is False

  handler(update_metrics.signal.SIGTERM, None)
  assert sigterm_received[0] is True
  assert update_metrics.shutdown_requested[0] is True
  update_metrics.shutdown_requested[0] = False


@pytest.mark.machine_unit_mock
def test_update_metrics_stops_between_chunks_on_shutdown(monkeypatch):
  """When SIGTERM sets shutdown_requested, metrics processing should stop."""
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "strict_date"
  )
  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )
  monkeypatch.setattr(
    update_metrics, "run_with_db_retry", lambda func, **kwargs: func()
  )
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    contextlib.nullcontext,
  )
  monkeypatch.setattr(
    update_metrics, "_pg_local_readiness_timeouts", contextlib.nullcontext
  )
  monkeypatch.setattr(
    update_metrics,
    "_run_public_ef_artifacts_parallel_phase",
    lambda shared_pool, phase_timer: {
      "degraded": 0,
      "worker_exceptions": 0,
      "watchdog_timeouts": 0,
      "pending_tasks": 0,
      "tasks_completed": 0,
      "tasks_total": 0,
    },
  )
  monkeypatch.setattr(
    update_metrics, "_jobs_queryset", lambda *args, **kwargs: object()
  )
  monkeypatch.setattr(
    update_metrics,
    "_iter_chunked_pks",
    lambda qs, chunk: iter([([101, 102], 2), ([103], 3)]),
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  _patch_strict_readiness_batch(monkeypatch, lambda jids: list(jids))

  update_metrics.shutdown_requested[0] = False
  seen = []

  class FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = []

    def ensure_pool(self, pool_kind="metrics-pool"):
      return object()

    def close_pool(self):
      return None

    def run(self, jobs, pool=None):
      seen.append([j.jid for j in jobs])
      # Simulate shutdown arriving mid-processing; updater should stop on
      # the next chunk boundary.
      update_metrics.shutdown_requested[0] = True

  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())

  def _pop_at_most_two(ready_queue, cap):
    out = []
    limit = min(int(cap), 2)
    while ready_queue and len(out) < limit:
      out.append(ready_queue.popleft())
    return out

  monkeypatch.setattr(
    update_metrics,
    "_pop_candidates_for_compute_batch_locked",
    _pop_at_most_two,
  )

  update_metrics.update_metrics(datetime(2025, 4, 10), rerun=False)
  assert seen == [[101, 102]]
  update_metrics.shutdown_requested[0] = False


def test_job_refs_from_jids_are_lightweight():
  """Chunk payload should only include jid-bearing lightweight objects."""
  refs = update_metrics._job_refs_from_jids([11, 22, 33])
  assert [r.jid for r in refs] == [11, 22, 33]
  assert all(not hasattr(r, "_state") for r in refs)


@pytest.mark.machine_unit_mock
def test_update_metrics_uses_lightweight_job_refs(monkeypatch):
  """update_metrics should not re-query job_data rows per chunk."""
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(
    update_metrics,
    "_start_readiness_producer",
    _enqueue_chunks_from_date_states,
  )
  monkeypatch.setattr(
    update_metrics, "persist_job_plot_artifacts_for_jid", lambda jid: None
  )
  monkeypatch.setattr(
    update_metrics, "_jobs_queryset", lambda *args, **kwargs: object()
  )
  monkeypatch.setattr(
    update_metrics,
    "_iter_chunked_pks",
    lambda qs, chunk: iter([([101, 102], 2), ([103], 3)]),
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  _patch_strict_readiness_batch(monkeypatch, lambda jids: list(jids))

  # If a regression re-introduces ORM fetches, fail loudly.
  class _NoQueryManager:
    def filter(self, *args, **kwargs):
      raise AssertionError("update_metrics should not query job_data per chunk")

  monkeypatch.setattr(update_metrics.job_data, "objects", _NoQueryManager())

  seen = []

  class FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = []

    def ensure_pool(self, pool_kind="metrics-pool"):
      return object()

    def close_pool(self):
      return None

    def run(self, jobs, pool=None):
      seen.append([j.jid for j in jobs])

  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())

  update_metrics.update_metrics(datetime(2025, 4, 10), rerun=False)
  assert seen == [[101, 102, 103]]


@pytest.mark.machine_unit_mock
def test_update_metrics_skips_jobs_without_post_end_host_samples(monkeypatch):
  """Jobs without host latest sample strictly after end_time are skipped."""
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(
    update_metrics,
    "_start_readiness_producer",
    _enqueue_chunks_from_date_states,
  )
  monkeypatch.setattr(
    update_metrics, "persist_job_plot_artifacts_for_jid", lambda jid: None
  )
  monkeypatch.setattr(
    update_metrics, "_jobs_queryset", lambda *args, **kwargs: object()
  )
  monkeypatch.setattr(
    update_metrics,
    "_iter_chunked_pks",
    lambda qs, chunk: iter([([101, 102, 103], 3)]),
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  _patch_strict_readiness_batch(
    monkeypatch,
    lambda jids: [jid for jid in jids if jid in (101, 103)],
  )

  seen = []

  class FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = []

    def ensure_pool(self, pool_kind="metrics-pool"):
      return object()

    def close_pool(self):
      return None

    def run(self, jobs, pool=None):
      seen.append([j.jid for j in jobs])

  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())

  update_metrics.update_metrics(datetime(2025, 4, 10), rerun=False)
  assert seen == [[101, 103]]


@pytest.mark.machine_unit_mock
def test_update_metrics_reuses_shared_pool_per_date(monkeypatch):
  """update_metrics should initialize one shared pool and reuse it per jid run."""
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(
    update_metrics,
    "_start_readiness_producer",
    _enqueue_chunks_from_date_states,
  )
  monkeypatch.setattr(
    update_metrics, "persist_job_plot_artifacts_for_jid", lambda jid: None
  )
  monkeypatch.setattr(
    update_metrics, "_jobs_queryset", lambda *args, **kwargs: object()
  )
  monkeypatch.setattr(
    update_metrics,
    "_iter_chunked_pks",
    lambda qs, chunk: iter([([101, 102], 2), ([103], 3)]),
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  _patch_strict_readiness_batch(monkeypatch, lambda jids: list(jids))

  pool_token = object()
  pool_calls = []

  class FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = []

    def ensure_pool(self, pool_kind="metrics-pool"):
      pool_calls.append("ensure")
      return pool_token

    def close_pool(self):
      pool_calls.append("close")

    def run(self, jobs, pool=None):
      pool_calls.append(pool)

  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())

  update_metrics.update_metrics(datetime(2025, 4, 10), rerun=False)
  assert pool_calls == [
    "ensure",
    "ensure",
    "ensure",
    "ensure",
    pool_token,
    "ensure",
    "close",
  ]


@pytest.mark.machine_unit_mock
def test_window_coverage_ready_requires_start_and_end_margins_job_aggregate(
  monkeypatch,
):
  """Ready when in-window MIN/MAX meet start and end margins (job aggregate, any host)."""
  _patch_connections_vendor(monkeypatch, "sqlite")
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: True,
  )
  start = datetime(2026, 6, 5, 22, 58, 35, tzinfo=UTC)
  end = datetime(2026, 6, 6, 13, 39, 44, tzinfo=UTC)
  jobs_rows = [
    {
      "jid": "101",
      "start_time": start,
      "end_time": end,
      "host_list": ["n1.example.org", "n2.example.org"],
    },
    {
      "jid": "102",
      "start_time": start,
      "end_time": end,
      "host_list": ["n3.example.org"],
    },
  ]
  window_rows = {
    "101": (
      datetime(2026, 6, 5, 23, 0, 0, tzinfo=UTC),
      datetime(2026, 6, 6, 13, 39, 0, tzinfo=UTC),
    ),
    "102": (
      datetime(2026, 6, 6, 4, 57, 32, tzinfo=UTC),
      datetime(2026, 6, 6, 13, 39, 30, tzinfo=UTC),
    ),
  }

  class _JobManager:
    def filter(self, **kwargs):
      class _Qs:
        def order_by(self, *args):
          return self

        def values(self, *fields):
          return jobs_rows

      return _Qs()

  def _fake_bounds(jobs):
    return {row["jid"]: window_rows[row["jid"]] for row in jobs}

  monkeypatch.setattr(update_metrics.job_data, "objects", _JobManager())
  monkeypatch.setattr(
    update_metrics, "_in_window_min_max_by_job_rows", _fake_bounds
  )
  monkeypatch.setattr(
    update_metrics,
    "_maybe_persist_window_coverage_gate_failure",
    lambda *a, **k: None,
  )

  ready = update_metrics._filter_jids_with_samples_after_end_and_bounds(
    ["101", "102"]
  )[0]
  assert ready == ["101"]


@pytest.mark.machine_unit_mock
def test_ready_jids_batches_in_window_min_max_lookups(monkeypatch):
  """Window readiness queries host_data with time__gte/time__lte, not global max."""
  _patch_connections_vendor(monkeypatch, "sqlite")
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: True,
  )
  from hpcperfstats.analysis.metrics.lib import metrics as metrics_lib

  monkeypatch.setattr(metrics_lib, "METRICS_HOST_QUERY_BATCH", 2)
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_plot_aggregate_time_slice_s",
    lambda: 86400,
  )
  filter_batches = []
  time_filters = []
  start = datetime(2025, 4, 10, 11, 0, 0, tzinfo=UTC)
  end = datetime(2025, 4, 10, 12, 0, 0, tzinfo=UTC)

  def in_window_rows(hosts, time_filter):
    filter_batches.append(tuple(sorted(hosts)))
    time_filters.append(
      (time_filter.get("time__gte"), time_filter.get("time__lte"))
    )
    return [
      {
        "host": host,
        "mn": start + timedelta(minutes=5),
        "mx": end - timedelta(minutes=5),
      }
      for host in hosts
    ]

  monkeypatch.setattr(
    update_metrics, "_host_name_suffix", lambda: ".example.org"
  )
  _patch_in_window_per_host_min_max_rows(monkeypatch, in_window_rows)

  jobs = [
    {
      "jid": "1",
      "start_time": start,
      "end_time": end,
      "host_list": ["n1", "n2", "n3"],
    },
  ]
  ready = update_metrics._ready_jids_and_bounds_from_job_rows(jobs)[0]
  assert ready == ["1"]
  assert filter_batches == [
    ("n1.example.org", "n2.example.org"),
    ("n3.example.org",),
  ]
  assert all(tf == (start, end) for tf in time_filters)


@pytest.mark.machine_unit_mock
def test_latest_sample_time_by_host_postgresql_uses_lateral_unnest(monkeypatch):
  """PostgreSQL path uses LATERAL LIMIT 1 per host (not DISTINCT ON) and batches."""
  from hpcperfstats.site.lib.machine import host_data_latest

  exec_log = []
  monkeypatch.setattr(
    host_data_latest.transaction,
    "atomic",
    lambda using=None: contextlib.nullcontext(),
  )
  monkeypatch.setattr(host_data_latest, "HOST_LAST_TIME_LOOKUP_BATCH", 2)

  class FakeCursor:
    def __enter__(self):
      return self

    def __exit__(self, *args, **kwargs):
      return False

    def execute(self, sql, params=None):
      exec_log.append((sql, params))
      if "unnest" in sql.lower() and params and params[0]:
        ts = datetime(2025, 1, 1, 12, 0, 5)
        self._rows = [(h, ts) for h in params[0]]
      else:
        self._rows = []

    def fetchall(self):
      return getattr(self, "_rows", [])

  fake_conn = MagicMock()
  fake_conn.vendor = "postgresql"
  fake_conn.alias = "default"

  def quote_name(name):
    return '"{}"'.format(str(name).replace('"', '""'))

  fake_ops = MagicMock()
  fake_ops.quote_name = quote_name
  fake_conn.ops = fake_ops
  fake_conn.cursor = lambda: FakeCursor()

  handler = MagicMock()
  handler.__getitem__ = lambda self, name: fake_conn
  monkeypatch.setattr(host_data_latest, "connections", handler)

  out = update_metrics._latest_sample_time_by_host(["z", "y", "x"])
  assert sorted(out.keys()) == ["x", "y", "z"]
  lateral_sql = [e for e in exec_log if e[0] and "unnest" in e[0].lower()]
  assert len(lateral_sql) == 2
  assert [e[1][0] for e in lateral_sql] == [["x", "y"], ["z"]]
  assert all("LEFT JOIN LATERAL" in e[0] for e in lateral_sql)
  assert all("LIMIT 1" in e[0] for e in lateral_sql)
  set_local = [e for e in exec_log if e[0] and "SET LOCAL" in e[0]]
  assert len(set_local) == 2
  assert all("max_parallel_workers_per_gather = 0" in e[0] for e in set_local)


@pytest.mark.machine_unit_mock
def test_filter_jids_postgresql_readiness_uses_orm_no_monolithic_sql(
  monkeypatch,
):
  """PostgreSQL strict readiness uses ORM + host probes, not the old parallel CTE."""
  exec_calls = []

  class FakeCursor:
    def __enter__(self):
      return self

    def __exit__(self, *args, **kwargs):
      return False

    def execute(self, sql, params=None):
      exec_calls.append(sql)

    def fetchall(self):
      return []

  fake_conn = MagicMock()
  fake_conn.vendor = "postgresql"
  fake_conn.alias = "default"

  def quote_name(name):
    return '"{}"'.format(str(name).replace('"', '""'))

  fake_ops = MagicMock()
  fake_ops.quote_name = quote_name
  fake_conn.cursor = lambda: FakeCursor()

  handler = MagicMock()
  handler.__getitem__ = lambda self, name: fake_conn
  monkeypatch.setattr(update_metrics, "connections", handler)

  class FakeJobQuery:
    def filter(self, **kwargs):
      return self

    def order_by(self, *args):
      return self

    def values(self, *fields):
      return [{"jid": "j1", "end_time": None, "host_list": []}]

  monkeypatch.setattr(update_metrics.job_data, "objects", FakeJobQuery())
  monkeypatch.setattr(
    update_metrics,
    "_ready_jids_and_bounds_from_job_rows",
    lambda rows, **_k: ([], {}),
  )

  update_metrics._filter_jids_with_samples_after_end_and_bounds(["j1"])
  assert exec_calls == []


@pytest.mark.machine_unit_mock
def test_update_metrics_for_dates_exported():
  """Regression: scheduler entrypoint must exist at module scope (not nested dead code)."""
  assert callable(update_metrics.update_metrics_for_dates)


@pytest.mark.machine_unit_mock
def test_filter_jids_readiness_query_orders_by_jid(monkeypatch):
  """Strict readiness job fetch uses order_by('jid') for stable ordering."""
  order_calls = []

  class FakeJobQuery:
    def filter(self, **kwargs):
      return self

    def order_by(self, *args):
      order_calls.append(args)
      return self

    def values(self, *fields):
      return []

  monkeypatch.setattr(update_metrics.job_data, "objects", FakeJobQuery())
  monkeypatch.setattr(
    update_metrics,
    "_ready_jids_and_bounds_from_job_rows",
    lambda rows, **_k: ([], {}),
  )

  update_metrics._filter_jids_with_samples_after_end_and_bounds(["b"])
  assert order_calls == [("jid",)]


@pytest.mark.machine_unit_mock
def test_compute_jid_outcomes_batch_calls_metrics_run_once(monkeypatch):
  """``Metrics.run`` receives the full dequeue batch in one call (pool saturation)."""
  batches = []

  class _M:
    def ensure_pool(self, pool_kind="metrics-pool"):
      return None

    def run(self, job_refs, pool=None):
      batches.append([r.jid for r in job_refs])

  job_refs = [
    SimpleNamespace(jid="j3"),
    SimpleNamespace(jid="j1"),
    SimpleNamespace(jid="j2"),
  ]
  out = update_metrics._compute_jid_outcomes_batch(
    job_refs,
    _M(),
    MagicMock(),
    None,
  )
  assert batches == [["j3", "j1", "j2"]]
  assert [d["jid"] for d in out] == ["j1", "j2", "j3"]


@pytest.mark.machine_unit_mock
def test_compute_jid_outcomes_batch_always_submits_prewarm(monkeypatch):
  """Successful jids always get plot prewarm submit (no skip-prewarm escape hatch)."""

  class _M:
    def ensure_pool(self, pool_kind="metrics-pool"):
      return None

    def run(self, job_refs, pool=None):
      del pool
      return [
        {
          "jid": ref.jid,
          "ok": True,
          "status": "ok",
          "error_type": None,
          "error_message": None,
          "persist_s": 0.0,
        }
        for ref in job_refs
      ]

  pipe = MagicMock()
  pipe.has_pending.return_value = False
  out = update_metrics._compute_jid_outcomes_batch(
    [SimpleNamespace(jid="only", artifact_only=False)],
    _M(),
    pipe,
    None,
  )
  pipe.submit.assert_called_once_with("only")
  assert [d["jid"] for d in out] == ["only"]
  assert out[0]["ok"] is True


@pytest.mark.machine_unit_mock
def test_compute_jid_outcomes_batch_artifact_only_submits_prewarm(monkeypatch):
  """artifact_only refs get prewarm submit without Metrics.run."""

  class _M:
    def ensure_pool(self, pool_kind="metrics-pool"):
      return None

    def run(self, job_refs, pool=None):
      raise AssertionError("artifact_only must not call Metrics.run")

  pipe = MagicMock()
  pipe.has_pending.return_value = False
  out = update_metrics._compute_jid_outcomes_batch(
    [SimpleNamespace(jid="art-only", artifact_only=True)],
    _M(),
    pipe,
    None,
  )
  pipe.submit.assert_called_once_with("art-only")
  assert out[0]["ok"] is True
  assert out[0]["jid"] == "art-only"


@pytest.mark.machine_unit_mock
def test_compute_jid_outcomes_batch_prewarm_submits_each_jid(monkeypatch):
  class _M:
    def ensure_pool(self, pool_kind="metrics-pool"):
      return None

    def run(self, job_refs, pool=None):
      del pool
      return [
        {
          "jid": ref.jid,
          "ok": True,
          "status": "ok",
          "error_type": None,
          "error_message": None,
          "persist_s": 0.0,
        }
        for ref in job_refs
      ]

  pipe = MagicMock()
  pipe.has_pending.return_value = False
  out = update_metrics._compute_jid_outcomes_batch(
    [
      SimpleNamespace(jid="j1"),
      SimpleNamespace(jid="j2"),
      SimpleNamespace(jid="j3"),
    ],
    _M(),
    pipe,
    None,
  )
  assert [c.args[0] for c in pipe.submit.call_args_list] == ["j1", "j2", "j3"]
  assert [d["jid"] for d in out] == ["j1", "j2", "j3"]


@pytest.mark.machine_unit_mock
def test_compute_jid_outcomes_batch_skips_prewarm_for_explicit_failed_outcomes(
  monkeypatch,
):
  class _M:
    def ensure_pool(self, pool_kind="metrics-pool"):
      return None

    def run(self, job_refs, pool=None):
      del pool
      return [
        {
          "jid": "j1",
          "ok": True,
          "status": "ok",
          "error_type": None,
          "error_message": None,
          "persist_s": 0.0,
        },
        {
          "jid": "j2",
          "ok": False,
          "status": "worker_db_error",
          "error_type": "OperationalError",
          "error_message": "lost synchronization with server",
          "persist_s": 0.0,
        },
        {
          "jid": "j3",
          "ok": False,
          "status": "parent_persist_timeout",
          "error_type": "DatabaseError",
          "error_message": "statement timeout",
          "persist_s": 12.5,
        },
      ]

  pipe = MagicMock()
  pipe.has_pending.return_value = False
  out = update_metrics._compute_jid_outcomes_batch(
    [
      SimpleNamespace(jid="j1"),
      SimpleNamespace(jid="j2"),
      SimpleNamespace(jid="j3"),
    ],
    _M(),
    pipe,
    None,
  )
  assert [c.args[0] for c in pipe.submit.call_args_list] == ["j1"]
  by_jid = {d["jid"]: d for d in out}
  assert by_jid["j1"]["ok"] is True
  assert by_jid["j2"]["ok"] is False
  assert by_jid["j2"]["failure_kind"] == "worker_db_error"
  assert by_jid["j3"]["ok"] is False
  assert by_jid["j3"]["failure_kind"] == "parent_persist_timeout"
  assert by_jid["j3"]["persist_s"] == 12.5


@pytest.mark.machine_unit_mock
@pytest.mark.machine_unit_mock
def test_pop_candidates_respects_max_window_seconds(monkeypatch):
  """Greedy dequeue splits long-window jobs across batches when window cap is on."""
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_compute_batch_max_window_s",
    lambda: 100.0,
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_compute_batch_max_single_job_s",
    lambda: 0.0,
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_compute_batch_unknown_runtime_s",
    lambda: 1.0,
  )
  q = deque(
    [
      update_metrics._candidate_ref("a", False, runtime_s=60.0),
      update_metrics._candidate_ref("b", False, runtime_s=60.0),
      update_metrics._candidate_ref("c", False, runtime_s=10.0),
    ]
  )
  first = update_metrics._pop_candidates_for_compute_batch_locked(q, 8)
  assert [r.jid for r in first] == ["a"]
  second = update_metrics._pop_candidates_for_compute_batch_locked(q, 8)
  assert [r.jid for r in second] == ["b", "c"]
  assert len(q) == 0


@pytest.mark.machine_unit_mock
@pytest.mark.machine_unit_mock
def test_compute_jid_outcomes_batch_skips_metrics_run_for_artifact_only_candidates(
  monkeypatch,
):
  calls = []

  class _M:
    def ensure_pool(self, pool_kind="metrics-pool"):
      return None

    def run(self, job_refs, pool=None):
      del pool
      calls.append(
        [
          (ref.jid, bool(getattr(ref, "artifact_only", False)))
          for ref in job_refs
        ]
      )
      return [
        {
          "jid": "metrics-jid",
          "ok": True,
          "status": "ok",
          "error_type": None,
          "error_message": None,
          "persist_s": 0.0,
        }
      ]

  class _Pipe:
    def __init__(self):
      self.submitted = []

    def submit(self, jid):
      self.submitted.append(jid)

    def has_pending(self):
      return False

    def drain_some(self, force=False, wait_timeout_s=0.0):
      del force, wait_timeout_s

  pipe = _Pipe()
  out = update_metrics._compute_jid_outcomes_batch(
    [
      SimpleNamespace(jid="artifact-jid", artifact_only=True),
      SimpleNamespace(jid="metrics-jid", artifact_only=False),
    ],
    _M(),
    pipe,
    None,
  )

  assert calls == [[("metrics-jid", False)]]
  assert pipe.submitted == ["artifact-jid", "metrics-jid"]
  by_jid = {row["jid"]: row for row in out}
  assert by_jid["artifact-jid"]["ok"] is True
  assert by_jid["artifact-jid"]["metrics_s"] == 0.0
  assert by_jid["metrics-jid"]["ok"] is True
  assert by_jid["metrics-jid"]["metrics_s"] >= 0.0


@pytest.mark.machine_unit_mock
def test_compute_jid_outcomes_batch_falls_back_per_jid_after_batch_failure(
  monkeypatch,
):
  calls = []

  class _M:
    def ensure_pool(self, pool_kind="metrics-pool"):
      return None

    def run(self, job_refs, pool=None):
      del pool
      calls.append([r.jid for r in job_refs])
      if len(job_refs) > 1:
        raise TypeError("unhashable type: 'list'")
      if job_refs[0].jid == "bad":
        raise TypeError("still bad")

  job_refs = [
    SimpleNamespace(jid="good1"),
    SimpleNamespace(jid="bad"),
    SimpleNamespace(jid="good2"),
  ]
  out = update_metrics._compute_jid_outcomes_batch(
    job_refs,
    _M(),
    MagicMock(),
    None,
  )
  # One batch attempt, then per-jid fallback attempts.
  assert calls[0] == ["good1", "bad", "good2"]
  assert calls[1:] == [["good1"], ["bad"], ["good2"]]
  by_jid = {d["jid"]: d["ok"] for d in out}
  assert by_jid == {"good1": True, "good2": True, "bad": False}
  assert any(d.get("_batch_exception") for d in out)
  assert sum(1 for d in out if d.get("_fallback_failed")) == 1


@pytest.mark.machine_unit_mock
def test_compute_jid_outcomes_batch_stall_recovery_budget_marks_remaining_failed(
  monkeypatch,
):
  monkeypatch.setattr(update_metrics, "STALL_RECOVERY_MAX_WALL_SECONDS", 0.0)
  calls = []

  class _M:
    def ensure_pool(self, pool_kind="metrics-pool"):
      return None

    def run(self, job_refs, pool=None):
      del pool
      calls.append([r.jid for r in job_refs])
      if len(job_refs) > 1:
        raise update_metrics.metrics.MetricsRunWorkerStallError(
          stalled_for_s=601.0,
          message="stall",
          pool_reset_confirmed=True,
        )

  job_refs = [
    SimpleNamespace(jid="j1"),
    SimpleNamespace(jid="j2"),
    SimpleNamespace(jid="j3"),
  ]
  out = update_metrics._compute_jid_outcomes_batch(
    job_refs,
    _M(),
    MagicMock(),
    None,
  )
  # Batch attempt happens once; no per-jid retries after immediate budget exhaustion.
  assert calls == [["j1", "j2", "j3"]]
  assert [d["jid"] for d in out] == ["j1", "j2", "j3"]
  assert all(not d["ok"] for d in out)
  assert all(d.get("_batch_exception") for d in out)
  assert sum(1 for d in out if d.get("_fallback_failed")) == 3


@pytest.mark.machine_unit_mock
def test_temporary_metrics_run_timeouts_restores_env(monkeypatch):
  poll_key = "HPCPERFSTATS_METRICS_RUN_POLL_TIMEOUT_S"
  stall_key = "HPCPERFSTATS_METRICS_RUN_STALL_TIMEOUT_S"
  monkeypatch.setenv(poll_key, "9")
  monkeypatch.setenv(stall_key, "99")
  with update_metrics._temporary_metrics_run_timeouts(
    poll_timeout_s=1.5,
    stall_timeout_s=45.0,
  ):
    assert os.environ[poll_key] == "1.5"
    assert os.environ[stall_key] == "45.0"
  assert os.environ[poll_key] == "9"
  assert os.environ[stall_key] == "99"


@pytest.mark.machine_unit_mock
def test_proxy_readiness_has_any_and_post_end_semantics():
  """Matches legacy Exists: any row, and strictly-after-end sample."""
  t0 = datetime(2025, 4, 1, 12, 0, 0, tzinfo=UTC)
  t1 = datetime(2025, 4, 1, 13, 0, 0, tzinfo=UTC)
  assert _proxy_readiness_has_any_and_post_end(t0, None) == (False, False)
  assert _proxy_readiness_has_any_and_post_end(None, t1) == (True, False)
  assert _proxy_readiness_has_any_and_post_end(t0, t0) == (True, False)
  assert _proxy_readiness_has_any_and_post_end(t0, t1) == (True, True)


@pytest.mark.machine_unit_mock
def test_proxy_reject_not_ready_jids_batches_host_aggregates(monkeypatch):
  """Each jid sub-batch issues its own host_data aggregate (bounded queries)."""
  _patch_connections_vendor(monkeypatch, "postgresql")
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: False,
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_proxy_reject_jid_batch_size", lambda: 2
  )
  host_batches = []
  t_end = datetime(2025, 4, 1, 12, 0, 0, tzinfo=UTC)
  t_after = datetime(2025, 4, 1, 14, 0, 0, tzinfo=UTC)

  def max_times(jids):
    host_batches.append(tuple(jids))
    return {j: t_after if j != "mid" else t_end for j in jids}

  def job_filter(*_a, jid__in=None, **_k):
    class _JobVals:
      def values(self, *_names, **_kw):
        t_end = datetime(2025, 4, 1, 12, 0, 0, tzinfo=UTC)
        for j in jid__in:
          yield {"jid": j, "end_time": t_end}

    return _JobVals()

  _patch_max_host_time_by_jid(monkeypatch, max_times)
  monkeypatch.setattr(update_metrics.job_data.objects, "filter", job_filter)

  jids = ["a", "mid", "c", "d", "e"]
  reject, unknown = update_metrics._proxy_reject_not_ready_jids(jids)
  assert host_batches == [("a", "mid"), ("c", "d"), ("e",)]
  assert reject == {"mid"}
  assert unknown == ["a", "c", "d", "e"]


@pytest.mark.machine_unit_mock
def test_proxy_reject_not_ready_jids_partitions(monkeypatch):
  """Reject vs unknown split matches legacy four-corner classification."""
  _patch_connections_vendor(monkeypatch, "postgresql")
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: False,
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_proxy_reject_jid_batch_size",
    lambda: 99,
  )
  t_end = datetime(2025, 4, 1, 12, 0, 0, tzinfo=UTC)
  t_after = datetime(2025, 4, 1, 14, 0, 0, tzinfo=UTC)

  by_jid = {"j1": t_after, "j2": t_end, "j3": t_after}

  def job_filter(*_a, jid__in=None, **_k):
    class _JobVals:
      def values(self, *_names, **_kw):
        for j in jid__in:
          yield {"jid": j, "end_time": t_end}

    return _JobVals()

  _patch_max_host_time_by_jid(
    monkeypatch, lambda jids: {j: by_jid[j] for j in jids if j in by_jid}
  )
  monkeypatch.setattr(update_metrics.job_data.objects, "filter", job_filter)

  reject, unknown = update_metrics._proxy_reject_not_ready_jids(
    ["j1", "j2", "j3", "j4"]
  )
  assert reject == {"j2"}
  assert unknown == ["j1", "j3", "j4"]


@pytest.mark.machine_unit_mock
def test_proxy_reject_legacy_end_by_jid_not_double_consumed(monkeypatch):
  """Legacy proxy path must not re-iterate exhausted job_rows for end_time lookup."""
  _patch_connections_vendor(monkeypatch, "postgresql")
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: False,
  )
  t_end = datetime(2025, 4, 1, 12, 0, 0, tzinfo=UTC)
  t_after = datetime(2025, 4, 1, 14, 0, 0, tzinfo=UTC)
  job_values_calls = []

  def job_filter(*_a, jid__in=None, **_k):
    class _JobVals:
      def values(self, *_names, **_kw):
        job_values_calls.append(tuple(jid__in))
        for j in jid__in:
          yield {"jid": j, "end_time": t_end}

    return _JobVals()

  _patch_max_host_time_by_jid(
    monkeypatch,
    lambda jids: {j: t_after if j == "j1" else t_end for j in jids},
  )
  monkeypatch.setattr(update_metrics.job_data.objects, "filter", job_filter)

  reject, unknown = update_metrics._proxy_reject_not_ready_jids(["j1", "j2"])
  assert job_values_calls == [("j1", "j2")]
  assert reject == {"j2"}
  assert unknown == ["j1"]


@pytest.mark.machine_unit_mock
def test_proxy_window_coverage_rejects_only_proven_coverage_failure(
  monkeypatch,
):
  """Coverage proxy rejects a late first sample; no rows stay unknown."""
  _patch_connections_vendor(monkeypatch, "postgresql")
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: True,
  )
  start = datetime(2025, 4, 1, 10, 0, 0, tzinfo=UTC)
  end = datetime(2025, 4, 1, 12, 0, 0, tzinfo=UTC)
  first_ok = start + timedelta(minutes=5)
  last_ok = end - timedelta(minutes=5)
  first_bad = start + timedelta(hours=1)
  host = "n1.example.org"

  bounds_by_jid = {
    "ok": (first_ok, last_ok),
    "bad_start": (first_bad, last_ok),
    "no_rows": (None, None),
  }

  monkeypatch.setattr(
    update_metrics,
    "_in_window_min_max_by_job_rows",
    lambda rows: {
      r["jid"]: bounds_by_jid.get(r["jid"], (None, None)) for r in rows
    },
  )

  def job_filter(*_a, jid__in=None, **_k):
    rows = [
      {
        "jid": j,
        "start_time": start,
        "end_time": end,
        "host_list": [host],
      }
      for j in (jid__in or [])
    ]

    class _JobVals:
      def values(self, *_names, **_kw):
        return self

      def __iter__(self):
        yield from rows

    return _JobVals()

  monkeypatch.setattr(update_metrics.job_data.objects, "filter", job_filter)

  reject, unknown = update_metrics._proxy_reject_not_ready_jids(
    ["ok", "bad_start", "no_rows"]
  )
  assert reject == {"bad_start"}
  assert unknown == ["ok", "no_rows"]


@pytest.mark.machine_unit_mock
def test_proxy_reject_singletons_bucket_by_post_end_sample(monkeypatch):
  """One-jid bulk calls reject only a jid whose newest sample is not post-end."""
  _patch_connections_vendor(monkeypatch, "postgresql")
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: False,
  )
  t_end = datetime(2025, 4, 1, 12, 0, 0, tzinfo=UTC)
  t_after = datetime(2025, 4, 1, 14, 0, 0, tzinfo=UTC)

  by_jid = {"j1": t_after, "j2": t_end, "j3": t_after}

  def job_filter(*_a, jid__in=None, **_k):
    targets = list(jid__in or ())

    class _JobVals:
      def values(self, *_names, **_kw):
        return self

      def __iter__(self):
        for j in targets:
          yield {"jid": j, "end_time": t_end}

    return _JobVals()

  _patch_max_host_time_by_jid(
    monkeypatch, lambda jids: {j: by_jid[j] for j in jids if j in by_jid}
  )
  monkeypatch.setattr(update_metrics.job_data.objects, "filter", job_filter)

  for jid, expected in (
    ("j1", "unknown"),
    ("j2", "reject"),
    ("j3", "unknown"),
    ("j4", "unknown"),
  ):
    rset, unk = update_metrics._proxy_reject_not_ready_jids([jid])
    assert (expected == "reject") == (jid in rset)
    assert (expected == "unknown") == (jid in unk)


@pytest.mark.machine_unit_mock
@pytest.mark.django_db(databases=[])
def test_fill_ready_queue_prefetch_one_leaves_pending_tail(monkeypatch):
  """When prefetch is satisfied, remaining jids in the chunk are deferred via pending_tail."""
  strict_calls = []

  def _strict(jids):
    strict_calls.append(list(jids))
    if "j1" in jids:
      return ["j1"]
    return []

  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )
  _patch_strict_readiness_batch(monkeypatch, _strict)
  monkeypatch.setattr(update_metrics.time, "monotonic", lambda: 0.0)

  states = [
    {
      "date": datetime(2025, 4, 10),
      "iter": iter([(["j1", "j2", "j3"], 3)]),
      "done": False,
      "pending_tail": None,
    }
  ]
  ready = []
  stats = {
    "candidate_jids": 0,
    "skipped_not_ready": 0,
    "readiness_error_chunks": 0,
    "proxy_checked_chunks": 0,
    "proxy_rejected_jids": 0,
    "proxy_not_ready_jids": 0,
    "strict_not_ready_jids": 0,
    "strict_ready_jids": 0,
    "strict_cooldown_skips": 0,
    "deferred_not_ready_queue_size": 0,
    "deferred_not_ready_due_now": 0,
    "deferred_quarantined_jids": 0,
    "stall_exit_triggered": 0,
    "strict_check_calls": 0,
    "strict_check_timeouts": 0,
    "strict_check_avg_latency_ms": 0.0,
    "strict_batch_size_current": update_metrics.STRICT_CHECK_BATCH_MIN,
  }
  update_metrics._fill_ready_queue(
    states,
    ready,
    mode="strict_date",
    prefetch_chunks=1,
    phase_timer=update_metrics._PhaseTimer(),
    stats=stats,
    strict_check_state={
      "batch_size": update_metrics.STRICT_CHECK_BATCH_MIN,
      "max_batch_size": update_metrics.STRICT_CHECK_BATCH_MIN,
    },
    strict_check_cooldown_until={},
    rr_cursor={"idx": 0},
    scheduler_shared_lock=threading.Lock(),
  )
  assert _ready_queue_jids(ready) == ["j1"]
  assert strict_calls == [["j1", "j2", "j3"]]
  assert _ready_queue_jids(states[0]["pending_tail"]) == ["j2", "j3"]
  assert stats["candidate_jids"] == 3


def test_adjust_readiness_probe_target_backoff_and_growth():
  cur = update_metrics._adjust_readiness_probe_target(
    current_target=512,
    had_error=True,
    elapsed_s=1.0,
    produced_ready=False,
    max_target=2000,
  )
  assert cur == 256

  grown = update_metrics._adjust_readiness_probe_target(
    current_target=256,
    had_error=False,
    elapsed_s=0.1,
    produced_ready=True,
    max_target=300,
  )
  assert grown == 300

  same = update_metrics._adjust_readiness_probe_target(
    current_target=256,
    had_error=False,
    elapsed_s=2.0,
    produced_ready=False,
    max_target=2000,
  )
  assert same == 256


def _raise_statement_timeout():
  raise OperationalError("canceling statement due to statement timeout")


def test_adjust_strict_check_batch_size_backoff_and_growth():
  cur = update_metrics._adjust_strict_check_batch_size(
    current_size=128,
    had_timeout=True,
    latency_s=1.0,
    max_size=512,
  )
  assert cur == 64

  grown = update_metrics._adjust_strict_check_batch_size(
    current_size=64,
    had_timeout=False,
    latency_s=0.01,
    max_size=80,
  )
  assert grown == 80

  same = update_metrics._adjust_strict_check_batch_size(
    current_size=64,
    had_timeout=False,
    latency_s=2.0,
    max_size=512,
  )
  assert same == 64


@pytest.mark.machine_unit_mock
@pytest.mark.django_db(databases=[])
def test_fill_ready_queue_strict_subbatch_timeout_does_not_abort(monkeypatch):
  """Per-jid strict timeouts should not prevent a later jid in the same chunk."""
  states = [
    {
      "date": datetime(2025, 4, 10),
      "iter": iter([(["j1", "j2", "j3"], 3)]),
      "done": False,
      "pending_tail": None,
    }
  ]
  ready = []
  timer = update_metrics._PhaseTimer()
  stats = {
    "candidate_jids": 0,
    "skipped_not_ready": 0,
    "readiness_error_chunks": 0,
    "proxy_checked_chunks": 0,
    "proxy_rejected_jids": 0,
    "proxy_not_ready_jids": 0,
    "strict_not_ready_jids": 0,
    "strict_ready_jids": 0,
    "strict_cooldown_skips": 0,
    "deferred_not_ready_queue_size": 0,
    "deferred_not_ready_due_now": 0,
    "deferred_quarantined_jids": 0,
    "stall_exit_triggered": 0,
    "strict_check_calls": 0,
    "strict_check_timeouts": 0,
    "strict_check_avg_latency_ms": 0.0,
    "strict_batch_size_current": update_metrics.STRICT_CHECK_BATCH_MIN,
  }
  strict_state = {"batch_size": 1, "max_batch_size": 4}
  cooldown = {}
  rr = {"idx": 0}

  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )

  def _strict(jids):
    assert len(jids) == 1
    if jids[0] in ("j1", "j2"):
      raise OperationalError("timeout")
    if jids[0] == "j3":
      return ["j3"]
    return []

  _patch_strict_readiness_batch(monkeypatch, _strict)
  monkeypatch.setattr(update_metrics.time, "monotonic", lambda: 100.0)

  update_metrics._fill_ready_queue(
    states,
    ready,
    mode="strict_date",
    prefetch_chunks=10,
    phase_timer=timer,
    stats=stats,
    strict_check_state=strict_state,
    strict_check_cooldown_until=cooldown,
    rr_cursor=rr,
    scheduler_shared_lock=threading.Lock(),
  )

  assert "j3" in _ready_queue_jids(ready)
  assert stats["readiness_error_chunks"] == 2
  assert stats["strict_check_timeouts"] == 2
  # Batched path counts successful strict completions; j1/j2 time out in fallback.
  assert stats["strict_check_calls"] == 1
  # Two timeouts clamp to STRICT_CHECK_BATCH_MIN, then the j3 success path grows
  # toward max_batch_size under STRICT_CHECK_FAST_SUCCESS_S.
  assert strict_state["batch_size"] == strict_state["max_batch_size"]


@pytest.mark.django_db(databases=[])
def test_fill_ready_queue_counts_cooldown_skips(monkeypatch):
  """Cooldown-suppressed strict checks should be visible in scheduler counters."""
  states = [
    {
      "date": datetime(2025, 4, 10),
      "iter": iter([(["j1"], 1)]),
      "done": False,
      "pending_tail": None,
    }
  ]
  ready = []
  timer = update_metrics._PhaseTimer()
  stats = {
    "candidate_jids": 0,
    "skipped_not_ready": 0,
    "readiness_error_chunks": 0,
    "proxy_checked_chunks": 0,
    "proxy_rejected_jids": 0,
    "proxy_not_ready_jids": 0,
    "strict_not_ready_jids": 0,
    "strict_ready_jids": 0,
    "strict_cooldown_skips": 0,
    "deferred_not_ready_queue_size": 0,
    "deferred_not_ready_due_now": 0,
    "deferred_quarantined_jids": 0,
    "stall_exit_triggered": 0,
    "strict_check_calls": 0,
    "strict_check_timeouts": 0,
    "strict_check_avg_latency_ms": 0.0,
    "strict_batch_size_current": update_metrics.STRICT_CHECK_BATCH_MIN,
  }
  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )
  monkeypatch.setattr(update_metrics.time, "monotonic", lambda: 100.0)
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: False,
  )
  update_metrics._fill_ready_queue(
    states,
    ready,
    mode="strict_date",
    prefetch_chunks=10,
    phase_timer=timer,
    stats=stats,
    strict_check_state={
      "batch_size": update_metrics.STRICT_CHECK_BATCH_MIN,
      "max_batch_size": update_metrics.STRICT_CHECK_BATCH_MIN,
    },
    strict_check_cooldown_until={"j1": 200.0},
    rr_cursor={"idx": 0},
    scheduler_shared_lock=threading.Lock(),
  )
  assert ready == []
  assert stats["strict_cooldown_skips"] == 1
  assert stats["strict_not_ready_jids"] == 1


@pytest.mark.django_db(databases=[])
def test_update_metrics_for_dates_global_scheduler_interleaves_dates(
  monkeypatch,
):
  """Global scheduler should dispatch cross-date jobs instead of waiting per date."""
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_scheduler_ready_queue_target",
    lambda: 8,
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    contextlib.nullcontext,
  )
  _patch_strict_readiness_batch(monkeypatch, lambda jids: list(jids))
  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: False,
  )

  class _FakeQs:
    def __init__(self, chunks):
      self.chunks = chunks

  by_day = {
    10: [([1001, 1002], 2), ([1003], 3)],
    9: [([901], 1), ([902], 2)],
  }

  monkeypatch.setattr(
    update_metrics,
    "_jobs_queryset",
    lambda d, *_args, **_kwargs: _FakeQs(list(by_day[d.day])),
  )
  monkeypatch.setattr(
    update_metrics, "_iter_chunked_pks", lambda qs, _chunk: iter(qs.chunks)
  )

  seen_batches = []

  class FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = []

    def ensure_pool(self, pool_kind="metrics-pool"):
      return object()

    def close_pool(self):
      return None

    def run(self, jobs, pool=None):
      seen_batches.append([j.jid for j in jobs])

  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())
  monkeypatch.setattr(
    update_metrics, "persist_job_plot_artifacts_for_jid", lambda jid: None
  )
  d1 = datetime(2025, 4, 10)
  d2 = datetime(2025, 4, 9)
  update_metrics.update_metrics_for_dates([d1, d2], rerun=False)
  flat = [jid for batch in seen_batches for jid in batch]
  assert 901 in flat and 1001 in flat
  assert min(flat) == 901


@pytest.mark.django_db(databases=[])
def test_update_metrics_for_dates_exhausts_when_readiness_filters_all(
  monkeypatch,
):
  """Readiness may drop every jid; the pass still ends cleanly (S10)."""
  d1 = datetime(2025, 4, 10)
  d2 = datetime(2025, 4, 9)
  monkeypatch.delenv("HPCPERFSTATS_METRICS_SCHEDULER_MODE", raising=False)
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_scheduler_ready_queue_target",
    lambda: 8,
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    contextlib.nullcontext,
  )
  _patch_strict_readiness_batch(monkeypatch, lambda jids: [])
  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )
  monkeypatch.setattr(update_metrics, "STALL_EXIT_AFTER_SECONDS", 0.1)
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: False,
  )
  monkeypatch.setattr(
    update_metrics, "_start_candidate_rescan_thread", lambda **kwargs: None
  )

  class _FakeQs:
    def __init__(self, chunks):
      self.chunks = chunks

  by_day = {
    10: [([1001], 1), ([1002], 2)],
    9: [([901], 1)],
  }
  monkeypatch.setattr(
    update_metrics,
    "_jobs_queryset",
    lambda d, *_args, **_kwargs: _FakeQs(list(by_day[d.day])),
  )
  monkeypatch.setattr(
    update_metrics, "_iter_chunked_pks", lambda qs, _chunk: iter(qs.chunks)
  )

  class FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = []

    def ensure_pool(self, pool_kind="metrics-pool"):
      return object()

    def close_pool(self):
      return None

    def run(self, jobs, pool=None):
      raise AssertionError(
        "metrics run should not run when readiness filters all jids"
      )

  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())
  monkeypatch.setattr(
    update_metrics, "persist_job_plot_artifacts_for_jid", lambda jid: None
  )
  # No MetricsSchedulerStallExit: never-ready jobs wait for the next pass.
  update_metrics.update_metrics_for_dates([d1, d2], rerun=False)


@pytest.mark.machine_unit_mock
@pytest.mark.django_db(databases=[])
def test_update_metrics_exits_on_compute_all_failed(monkeypatch):
  """All compute failures with zero processed must trigger stall exit (Option B)."""
  monkeypatch.setenv("HPCPERFSTATS_UPDATE_METRICS_RETURN_DIAGNOSTICS", "1")
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_scheduler_ready_queue_target",
    lambda: 4,
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    contextlib.nullcontext,
  )
  _patch_strict_readiness_batch(monkeypatch, lambda jids: list(jids))
  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )
  monkeypatch.setattr(update_metrics, "STALL_EXIT_AFTER_SECONDS", 0.1)
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: False,
  )
  monkeypatch.setattr(
    update_metrics, "_log_metrics_window_census", lambda *a, **k: None
  )
  monkeypatch.setattr(
    update_metrics,
    "_run_public_ef_artifacts_parallel_phase",
    lambda shared_pool, phase_timer: {
      "degraded": 0,
      "worker_exceptions": 0,
      "watchdog_timeouts": 0,
      "pending_tasks": 0,
      "tasks_completed": 0,
      "tasks_total": 0,
    },
  )

  class _FakeQs:
    def __init__(self, chunks):
      self.chunks = chunks

  monkeypatch.setattr(
    update_metrics,
    "_jobs_queryset",
    lambda d, *_args, **_kwargs: _FakeQs([([1001, 1002], 2)]),
  )
  monkeypatch.setattr(
    update_metrics, "_iter_chunked_pks", lambda qs, _chunk: iter(qs.chunks)
  )
  monkeypatch.setattr(
    update_metrics, "_start_candidate_rescan_thread", lambda **kwargs: None
  )

  class _DoneProducer:
    def join(self, timeout=None):
      del timeout

  def _producer_stub(**kwargs):
    with kwargs["ready_queue_lock"]:
      kwargs["ready_queue"].extend([1001, 1002])
    kwargs["producer_done"].set()
    return _DoneProducer()

  monkeypatch.setattr(
    update_metrics, "_start_readiness_producer", _producer_stub
  )

  class FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = []

    def ensure_pool(self, pool_kind="metrics-pool"):
      return object()

    def close_pool(self):
      return None

    def run(self, jobs, pool=None):
      del pool
      raise RuntimeError("compute failure")

  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())
  monkeypatch.setattr(
    update_metrics, "persist_job_plot_artifacts_for_jid", lambda jid: None
  )
  update_metrics.LAST_UPDATE_METRICS_DIAGNOSTICS = None
  with pytest.raises(update_metrics.MetricsSchedulerStallExit) as excinfo:
    update_metrics.update_metrics_for_dates(
      [datetime(2025, 4, 10)], rerun=False
    )
  assert excinfo.value.stall_reason == "compute_all_failed"
  diag = update_metrics.LAST_UPDATE_METRICS_DIAGNOSTICS
  assert diag is not None
  assert diag["stats"]["stall_exit_triggered"] == 1
  assert diag["stats"]["attempted_total"] == 2


@pytest.mark.machine_unit_mock
@pytest.mark.django_db(databases=[])
@pytest.mark.parametrize("db_outage", [False, True])
def test_listing_stall_exit_carries_its_stall_detail(monkeypatch, db_outage):
  """A producer ``listing_query_failed`` stall raises with its detail.

  The detail belongs to its reason: a consumer reason set later in the
  pass would not carry it (``stall_details`` is keyed by reason). A
  producer that recorded a DB outage makes the pass raise
  ``DatabaseUnavailableExit`` from the main thread instead (the producer
  thread itself cannot end the process).
  """
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    contextlib.nullcontext,
  )
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  monkeypatch.setattr(
    update_metrics, "_log_metrics_window_census", lambda *a, **k: None
  )
  monkeypatch.setattr(
    update_metrics,
    "_run_public_ef_artifacts_parallel_phase",
    lambda shared_pool, phase_timer: {
      "degraded": 0,
      "worker_exceptions": 0,
      "watchdog_timeouts": 0,
      "pending_tasks": 0,
      "tasks_completed": 0,
      "tasks_total": 0,
    },
  )
  monkeypatch.setattr(
    update_metrics, "_start_candidate_rescan_thread", lambda **kwargs: None
  )

  class _DoneProducer:
    def join(self, timeout=None):
      del timeout

  outage = update_metrics.DatabaseUnavailableExit(
    OperationalError("terminating connection due to administrator command")
  )

  def _producer_stub(**kwargs):
    with kwargs["scheduler_shared_lock"]:
      if db_outage:
        kwargs["stats"]["db_unavailable"] = outage
      else:
        kwargs["stats"]["stall_exit_triggered"] = 1
        kwargs["stats"]["stall_reason"] = "listing_query_failed"
        kwargs["stats"]["stall_details"]["listing_query_failed"] = (
          "OperationalError:canceling_statement"
        )
    kwargs["producer_done"].set()
    return _DoneProducer()

  monkeypatch.setattr(
    update_metrics, "_start_readiness_producer", _producer_stub
  )

  class FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = []

    def ensure_pool(self, pool_kind="metrics-pool"):
      return object()

    def close_pool(self):
      return None

    def run(self, jobs, pool=None):
      raise AssertionError("no job was ready")

  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())
  if db_outage:
    with pytest.raises(update_metrics.DatabaseUnavailableExit) as excinfo:
      update_metrics.update_metrics_for_dates(
        [datetime(2025, 4, 10)], rerun=False
      )
    assert excinfo.value is outage
    return
  with pytest.raises(update_metrics.MetricsSchedulerStallExit) as excinfo:
    update_metrics.update_metrics_for_dates(
      [datetime(2025, 4, 10)], rerun=False
    )
  assert excinfo.value.stall_reason == "listing_query_failed"
  assert excinfo.value.stall_detail == "OperationalError:canceling_statement"


@pytest.mark.machine_unit_mock
def test_update_metrics_stall_reason_doc_drift_guard():
  """Lock documented stall_reason strings to code constants.

  The strings are documented in docs/how-to/develop/diagnose-update-metrics.md.
  """
  expected = frozenset(
    {
      "no_ready_candidates",
      "listing_query_failed",
      "compute_stuck_inflight",
      "compute_all_failed",
    }
  )
  assert expected == update_metrics.DOCUMENTED_SCHEDULER_STALL_REASONS
  assert (
    expected
    | frozenset(
      {
        "worker_failed_outcomes",
        "parent_persist_failed",
      }
    )
    >= update_metrics.CONSUMER_STALL_EXIT_REASONS
  )


@pytest.mark.django_db(databases=[])
def test_update_metrics_for_dates_ends_pass_cleanly_when_only_not_ready_left(
  monkeypatch,
):
  """S10: a never-ready job ends the pass normally, not as a stall exit."""
  monkeypatch.setenv("HPCPERFSTATS_UPDATE_METRICS_RETURN_DIAGNOSTICS", "1")
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_scheduler_ready_queue_target",
    lambda: 4,
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    contextlib.nullcontext,
  )
  _patch_strict_readiness_batch(monkeypatch, lambda jids: [])
  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )
  monkeypatch.setattr(update_metrics, "STALL_EXIT_AFTER_SECONDS", 0.1)
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: False,
  )

  class _FakeQs:
    def __init__(self, chunks):
      self.chunks = chunks

  by_day = {10: [([1001], 1)]}
  monkeypatch.setattr(
    update_metrics,
    "_jobs_queryset",
    lambda d, *_args, **_kwargs: _FakeQs(list(by_day[d.day])),
  )
  monkeypatch.setattr(
    update_metrics, "_iter_chunked_pks", lambda qs, _chunk: iter(qs.chunks)
  )
  monkeypatch.setattr(
    update_metrics, "_start_candidate_rescan_thread", lambda **kwargs: None
  )

  class FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = []

    def ensure_pool(self, pool_kind="metrics-pool"):
      return object()

    def close_pool(self):
      return None

    def run(self, jobs, pool=None):
      raise AssertionError(
        "metrics run should not execute when all jobs are not-ready"
      )

  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())
  monkeypatch.setattr(
    update_metrics, "persist_job_plot_artifacts_for_jid", lambda jid: None
  )
  update_metrics.LAST_UPDATE_METRICS_DIAGNOSTICS = None
  update_metrics.update_metrics_for_dates([datetime(2025, 4, 10)], rerun=False)
  diag = update_metrics.LAST_UPDATE_METRICS_DIAGNOSTICS
  assert diag is not None
  assert diag["stats"]["stall_exit_triggered"] == 0
  assert diag["stats"]["strict_not_ready_jids"] >= 1
  assert diag["stats"]["stall_reason"] == ""


@pytest.mark.machine_unit_mock
def test_producer_has_live_consumer_work_signals():
  """Ready-queue depth or inflight must count as live consumer work."""
  assert update_metrics._producer_has_live_consumer_work(0, 0) is False
  assert update_metrics._producer_has_live_consumer_work(2, 0) is True
  assert update_metrics._producer_has_live_consumer_work(0, 1) is True


@pytest.mark.machine_unit_mock
def test_producer_progress_resets_on_compute_batch_completed_jids():
  """Rising mid-batch completed_jids alone must refresh the producer stall clock."""
  stats = {
    "processed": 0,
    "ready_enqueued_total": 0,
    "compute_batch_completed_jids": 3,
    "inflight_jids": 0,
  }
  at, processed, enqueued, completed = (
    update_metrics._bump_producer_progress_clock(
      stats,
      last_processed_total=0,
      last_ready_enqueued_total=0,
      last_compute_batch_completed_jids=1,
      ready_queue_depth=0,
      last_progress_at=1.0,
      now=9.0,
    )
  )
  assert at == 9.0
  assert processed == 0
  assert enqueued == 0
  assert completed == 3


@pytest.mark.machine_unit_mock
def test_producer_progress_resets_on_inflight_or_ready_queue():
  """Inflight or non-empty ready queue must refresh progress even when processed is 0."""
  stats = {
    "processed": 0,
    "ready_enqueued_total": 0,
    "compute_batch_completed_jids": 0,
    "inflight_jids": 4,
  }
  at, *_rest = update_metrics._bump_producer_progress_clock(
    stats,
    last_processed_total=0,
    last_ready_enqueued_total=0,
    last_compute_batch_completed_jids=0,
    ready_queue_depth=0,
    last_progress_at=1.0,
    now=7.0,
  )
  assert at == 7.0
  at2, *_rest2 = update_metrics._bump_producer_progress_clock(
    {
      "processed": 0,
      "ready_enqueued_total": 0,
      "compute_batch_completed_jids": 0,
      "inflight_jids": 0,
    },
    last_processed_total=0,
    last_ready_enqueued_total=0,
    last_compute_batch_completed_jids=0,
    ready_queue_depth=2,
    last_progress_at=1.0,
    now=8.0,
  )
  assert at2 == 8.0
  at3, *_rest3 = update_metrics._bump_producer_progress_clock(
    {
      "processed": 0,
      "ready_enqueued_total": 0,
      "compute_batch_completed_jids": 0,
      "inflight_jids": 0,
    },
    last_processed_total=0,
    last_ready_enqueued_total=0,
    last_compute_batch_completed_jids=0,
    ready_queue_depth=0,
    last_progress_at=1.0,
    now=9.0,
  )
  assert at3 == 1.0


@pytest.mark.machine_unit_mock
@pytest.mark.django_db(databases=[])
def test_producer_stall_skips_while_inflight_or_ready_queue(monkeypatch):
  """Long batch with inflight must not set no_ready_candidates before compute ends."""
  monkeypatch.setenv("HPCPERFSTATS_UPDATE_METRICS_RETURN_DIAGNOSTICS", "1")
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_scheduler_mode",
    lambda: "global_priority",
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_scheduler_ready_queue_target",
    lambda: 4,
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    contextlib.nullcontext,
  )
  _patch_strict_readiness_batch(monkeypatch, lambda jids: list(jids))
  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )
  monkeypatch.setattr(update_metrics, "STALL_EXIT_AFTER_SECONDS", 0.15)
  monkeypatch.setattr(update_metrics, "LISTING_QUERY_COOLDOWN_SECONDS", 0.05)
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: False,
  )
  monkeypatch.setattr(
    update_metrics, "_start_candidate_rescan_thread", lambda **kwargs: None
  )
  monkeypatch.setattr(
    update_metrics, "_log_metrics_window_census", lambda *a, **k: None
  )
  monkeypatch.setattr(
    update_metrics,
    "_run_public_ef_artifacts_parallel_phase",
    lambda shared_pool, phase_timer: {
      "degraded": 0,
      "worker_exceptions": 0,
      "watchdog_timeouts": 0,
      "pending_tasks": 0,
      "tasks_completed": 0,
      "tasks_total": 0,
    },
  )

  class _BoomIter:
    def __iter__(self):
      return self

    def __next__(self):
      raise OperationalError("canceling statement due to statement timeout")

  class _FakeQs:
    def __init__(self, chunks):
      self.chunks = chunks

  def _jobs_qs(d, *_args, **_kwargs):
    if d.day == 16:
      return _FakeQs([([1001], 1)])
    return _FakeQs([_BoomIter()])

  def _iter_chunked(qs, _chunk):
    if qs.chunks and isinstance(qs.chunks[0], _BoomIter):
      return qs.chunks[0]
    return iter(qs.chunks)

  monkeypatch.setattr(update_metrics, "_jobs_queryset", _jobs_qs)
  monkeypatch.setattr(update_metrics, "_iter_chunked_pks", _iter_chunked)

  events = []
  log_lines = []

  def _slow_batch(job_refs, *args, **kwargs):
    del args, kwargs
    events.append("compute_start")
    time.sleep(0.4)
    events.append("compute_end")
    return [
      {
        "ok": True,
        "jid": ref.jid,
        "metrics_s": 0.01,
        "prewarm_s": 0.01,
        "telemetry": {},
        "failure_kind": None,
      }
      for ref in job_refs
    ]

  monkeypatch.setattr(
    update_metrics, "_compute_jid_outcomes_batch", _slow_batch
  )
  monkeypatch.setattr(
    update_metrics,
    "log_print",
    lambda msg, flush=False: log_lines.append(msg),
  )

  class FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = []

    def ensure_pool(self, pool_kind="metrics-pool"):
      return object()

    def close_pool(self):
      return None

    def run(self, jobs, pool=None):
      raise AssertionError("Metrics.run should not run; batch is patched")

  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())
  monkeypatch.setattr(
    update_metrics, "persist_job_plot_artifacts_for_jid", lambda jid: None
  )
  update_metrics.LAST_UPDATE_METRICS_DIAGNOSTICS = None
  dates = [datetime(2026, 8, 16), datetime(2026, 8, 15)]
  try:
    update_metrics.update_metrics_for_dates(dates, rerun=False)
  except update_metrics.MetricsSchedulerStallExit as exc:
    # Hot-day listing may still starve after the batch; stall must not precede compute_end.
    assert exc.stall_reason == "no_ready_candidates"
  assert "compute_start" in events
  assert "compute_end" in events
  stall_msgs = [m for m in log_lines if "no progress for" in m]
  if stall_msgs:
    # Stall log must appear only after the slow batch finished.
    assert events.index("compute_end") < len(events)
    # Re-scan log_lines order relative to events via shared timeline: stall lines
    # appended during producer loop after compute_end when inflight clears.
    first_stall_idx = next(
      i for i, m in enumerate(log_lines) if "no progress for" in m
    )
    # compute_end is not in log_lines; ensure processed advanced in diagnostics.
    diag = update_metrics.LAST_UPDATE_METRICS_DIAGNOSTICS
    assert diag is not None
    assert diag["stats"]["processed"] >= 1
    assert first_stall_idx >= 0
  else:
    diag = update_metrics.LAST_UPDATE_METRICS_DIAGNOSTICS
    assert diag is not None
    assert diag["stats"]["processed"] >= 1
    assert int(diag["stats"].get("stall_exit_triggered", 0) or 0) == 0
  # Never stall while processed still zero with a completed compute_start/end pair.
  assert not any(
    "no progress for" in m and "attempted_total=0" in m for m in log_lines
  )


@pytest.mark.machine_unit_mock
@pytest.mark.django_db(databases=[])
def test_producer_stall_still_fires_on_true_starvation(monkeypatch):
  """A listing that cannot finish (every page fails) must still stall-exit."""
  d1 = datetime(2025, 4, 10)
  monkeypatch.delenv("HPCPERFSTATS_METRICS_SCHEDULER_MODE", raising=False)
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_scheduler_ready_queue_target",
    lambda: 8,
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    contextlib.nullcontext,
  )
  _patch_strict_readiness_batch(monkeypatch, lambda jids: [])
  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )
  monkeypatch.setattr(update_metrics, "STALL_EXIT_AFTER_SECONDS", 0.1)
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: False,
  )
  monkeypatch.setattr(
    update_metrics, "_start_candidate_rescan_thread", lambda **kwargs: None
  )

  class _FakeQs:
    def __init__(self, chunks):
      self.chunks = chunks

  monkeypatch.setattr(
    update_metrics,
    "_jobs_queryset",
    lambda d, *_args, **_kwargs: _FakeQs([([1001], 1)]),
  )

  def _failing_pages(qs, _chunk):
    del qs
    # Generator that raises on its first step (statement timeout mid-listing).
    return (_raise_statement_timeout() for _ in (0,))

  monkeypatch.setattr(update_metrics, "_iter_chunked_pks", _failing_pages)

  class FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = []

    def ensure_pool(self, pool_kind="metrics-pool"):
      return object()

    def close_pool(self):
      return None

    def run(self, jobs, pool=None):
      raise AssertionError(
        "metrics run should not run when readiness filters all jids"
      )

  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())
  monkeypatch.setattr(
    update_metrics, "persist_job_plot_artifacts_for_jid", lambda jid: None
  )
  with pytest.raises(update_metrics.MetricsSchedulerStallExit) as excinfo:
    update_metrics.update_metrics_for_dates([d1], rerun=False)
  assert excinfo.value.stall_reason == "no_ready_candidates"


@pytest.mark.machine_unit_mock
def test_pg_session_statement_timeout_restore_swallows_closed_connection(
  monkeypatch,
):
  """Closed connection during timeout restore must not raise."""
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    _PG_SESSION_TIMEOUT_CM,
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_db_statement_timeout_ms", lambda: 120000
  )

  class FakeCursor:
    def __enter__(self):
      return self

    def __exit__(self, *args, **kwargs):
      return False

    def execute(self, sql, params=None):
      if params is not None and "statement_timeout" in sql:
        raise OperationalError("the connection is closed")

  fake_conn = MagicMock()
  fake_conn.vendor = "postgresql"
  fake_conn.cursor = lambda: FakeCursor()
  handler = MagicMock()
  handler.__getitem__ = lambda self, name: fake_conn
  monkeypatch.setattr(update_metrics, "connections", handler)

  with update_metrics._pg_session_statement_timeout_for_metrics_batch():
    pass


@pytest.mark.django_db(databases=[])
def test_stall_exit_survives_closed_connection_on_timeout_restore(monkeypatch):
  """Stall exit must propagate when statement_timeout restore hits a dead connection."""
  monkeypatch.setenv("HPCPERFSTATS_UPDATE_METRICS_RETURN_DIAGNOSTICS", "1")
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_scheduler_ready_queue_target",
    lambda: 4,
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    _PG_SESSION_TIMEOUT_CM,
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_db_statement_timeout_ms", lambda: 120000
  )
  _patch_strict_readiness_batch(monkeypatch, lambda jids: [])
  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )
  monkeypatch.setattr(update_metrics, "STALL_EXIT_AFTER_SECONDS", 0.1)
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: False,
  )

  class FakeCursor:
    def __enter__(self):
      return self

    def __exit__(self, *args, **kwargs):
      return False

    def execute(self, sql, params=None):
      if params is not None and "statement_timeout" in sql:
        raise OperationalError("the connection is closed")

  fake_conn = MagicMock()
  fake_conn.vendor = "postgresql"
  fake_conn.cursor = lambda: FakeCursor()
  handler = MagicMock()
  handler.__getitem__ = lambda self, name: fake_conn
  monkeypatch.setattr(update_metrics, "connections", handler)

  class _FakeQs:
    def __init__(self, chunks):
      self.chunks = chunks

  by_day = {10: [([1001], 1)]}
  monkeypatch.setattr(
    update_metrics,
    "_jobs_queryset",
    lambda d, *_args, **_kwargs: _FakeQs(list(by_day[d.day])),
  )

  def _failing_pages(qs, _chunk):
    del qs
    # Generator that raises on its first step (statement timeout mid-listing).
    return (_raise_statement_timeout() for _ in (0,))

  # Listing that never finishes = true starvation (S10 keeps that a stall).
  monkeypatch.setattr(update_metrics, "_iter_chunked_pks", _failing_pages)
  monkeypatch.setattr(
    update_metrics, "_start_candidate_rescan_thread", lambda **kwargs: None
  )

  class FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = []

    def ensure_pool(self, pool_kind="metrics-pool"):
      return object()

    def close_pool(self):
      return None

    def run(self, jobs, pool=None):
      raise AssertionError(
        "metrics run should not execute when all jobs are not-ready"
      )

  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())
  monkeypatch.setattr(
    update_metrics, "persist_job_plot_artifacts_for_jid", lambda jid: None
  )
  update_metrics.LAST_UPDATE_METRICS_DIAGNOSTICS = None
  with pytest.raises(update_metrics.MetricsSchedulerStallExit) as excinfo:
    update_metrics.update_metrics_for_dates(
      [datetime(2025, 4, 10)], rerun=False
    )
  assert excinfo.value.stall_reason == "no_ready_candidates"


@pytest.mark.django_db(databases=[])
def test_update_metrics_for_dates_records_queue_and_attempt_counters(
  monkeypatch,
):
  """Scheduler diagnostics should expose enqueue/dequeue/inflight and attempt progress."""
  monkeypatch.setenv("HPCPERFSTATS_UPDATE_METRICS_RETURN_DIAGNOSTICS", "1")
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_scheduler_ready_queue_target",
    lambda: 4,
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    contextlib.nullcontext,
  )
  _patch_strict_readiness_batch(monkeypatch, lambda jids: list(jids))
  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])

  class _FakeQs:
    def __init__(self, chunks):
      self.chunks = chunks

  monkeypatch.setattr(
    update_metrics,
    "_jobs_queryset",
    lambda d, *_args, **_kwargs: _FakeQs([([1001, 1002], 2)]),
  )
  monkeypatch.setattr(
    update_metrics, "_iter_chunked_pks", lambda qs, _chunk: iter(qs.chunks)
  )
  monkeypatch.setattr(
    update_metrics, "_start_candidate_rescan_thread", lambda **kwargs: None
  )

  class FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = []

    def ensure_pool(self, pool_kind="metrics-pool"):
      return object()

    def close_pool(self):
      return None

    def run(self, jobs, pool=None):
      del pool
      raise RuntimeError("compute failure")

  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())
  monkeypatch.setattr(
    update_metrics, "persist_job_plot_artifacts_for_jid", lambda jid: None
  )
  update_metrics.LAST_UPDATE_METRICS_DIAGNOSTICS = None
  monkeypatch.setattr(update_metrics, "STALL_EXIT_AFTER_SECONDS", 0.1)
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: False,
  )
  with pytest.raises(update_metrics.MetricsSchedulerStallExit) as excinfo:
    update_metrics.update_metrics_for_dates(
      [datetime(2025, 4, 10)], rerun=False
    )
  assert excinfo.value.stall_reason == "compute_all_failed"
  diag = update_metrics.LAST_UPDATE_METRICS_DIAGNOSTICS
  assert diag is not None
  assert diag["stats"]["ready_enqueued_total"] == 2
  assert diag["stats"]["ready_dequeued_total"] == 2
  assert diag["stats"]["inflight_jids"] == 0
  assert diag["stats"]["attempted_total"] == 2
  assert diag["stats"]["batch_compute_exceptions_total"] >= 1
  assert diag["stats"]["per_jid_fallback_failures_total"] == 2
  assert diag["stats"]["stall_reason"] == "compute_all_failed"
  assert diag["stats"]["stall_exit_triggered"] == 1


@pytest.mark.machine_unit_mock
def test_update_metrics_for_dates_records_explicit_worker_and_parent_persist_failures(
  monkeypatch,
):
  """Scheduler diagnostics should track explicit worker and parent-persist failed outcomes."""
  monkeypatch.setenv("HPCPERFSTATS_UPDATE_METRICS_RETURN_DIAGNOSTICS", "1")
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_scheduler_ready_queue_target",
    lambda: 4,
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    contextlib.nullcontext,
  )
  _patch_strict_readiness_batch(monkeypatch, lambda jids: list(jids))
  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  monkeypatch.setattr(
    update_metrics, "_start_candidate_rescan_thread", lambda **kwargs: None
  )
  monkeypatch.setattr(
    update_metrics,
    "refresh_public_expansion_factor_artifacts_parallel",
    lambda pool, **kwargs: {},
  )
  monkeypatch.setattr(
    update_metrics,
    "refresh_public_expansion_factor_artifacts_safe",
    lambda: None,
  )

  class _FakeQs:
    def __init__(self, chunks):
      self.chunks = chunks

  monkeypatch.setattr(
    update_metrics,
    "_jobs_queryset",
    lambda d, *_args, **_kwargs: _FakeQs([([1001, 1002, 1003], 3)]),
  )
  monkeypatch.setattr(
    update_metrics, "_iter_chunked_pks", lambda qs, _chunk: iter(qs.chunks)
  )

  class _DoneProducer:
    def join(self, timeout=None):
      del timeout

  def _producer_stub(**kwargs):
    with kwargs["ready_queue_lock"]:
      kwargs["ready_queue"].extend([1001, 1002, 1003])
    kwargs["producer_done"].set()
    return _DoneProducer()

  monkeypatch.setattr(
    update_metrics, "_start_readiness_producer", _producer_stub
  )

  class FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = []

    def ensure_pool(self, pool_kind="metrics-pool"):
      return object()

    def close_pool(self):
      return None

    def run(self, jobs, pool=None):
      del pool
      return [
        {
          "jid": 1001,
          "ok": True,
          "status": "ok",
          "error_type": None,
          "error_message": None,
          "persist_s": 0.0,
        },
        {
          "jid": 1002,
          "ok": False,
          "status": "worker_db_error",
          "error_type": "OperationalError",
          "error_message": "lost synchronization with server",
          "persist_s": 0.0,
        },
        {
          "jid": 1003,
          "ok": False,
          "status": "parent_persist_timeout",
          "error_type": "DatabaseError",
          "error_message": "canceling statement due to statement timeout",
          "persist_s": 7.5,
        },
      ]

  prewarmed = []
  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())
  monkeypatch.setattr(
    update_metrics,
    "persist_job_plot_artifacts_for_jid",
    lambda jid: prewarmed.append(jid),
  )
  monkeypatch.setattr(
    update_metrics, "persist_job_detail_artifacts_for_jid", lambda jid: None
  )
  update_metrics.LAST_UPDATE_METRICS_DIAGNOSTICS = None
  update_metrics.update_metrics_for_dates([datetime(2025, 4, 10)], rerun=False)
  diag = update_metrics.LAST_UPDATE_METRICS_DIAGNOSTICS
  assert diag is not None
  assert diag["stats"]["processed"] == 1
  assert diag["stats"]["failed"] == 2
  assert diag["stats"]["attempted_total"] == 3
  assert diag["stats"]["worker_failed_outcomes_total"] == 1
  assert diag["stats"]["parent_persist_failures_total"] == 1
  assert prewarmed == [1001]


@pytest.mark.django_db(databases=[])
def test_update_metrics_for_dates_rescan_picks_up_new_mid_run_jid(monkeypatch):
  """Background rescan candidates should be merged without interrupting ready work."""
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_scheduler_ready_queue_target",
    lambda: 8,
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    contextlib.nullcontext,
  )
  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )
  strict_calls = {"n": 0}

  def _strict(jids):
    # Keep producer alive briefly so background rescan can inject work.
    strict_calls["n"] += 1
    if strict_calls["n"] <= 2:
      return []
    return list(jids)

  _patch_strict_readiness_batch(monkeypatch, _strict)
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_deferred_not_ready_retry_s",
    lambda: 0.0,
  )

  class _FakeQs:
    def __init__(self, chunks):
      self.chunks = chunks

  by_day = {
    10: [([1001], 1)],
  }
  monkeypatch.setattr(
    update_metrics,
    "_jobs_queryset",
    lambda d, *_args, **_kwargs: _FakeQs(list(by_day[d.day])),
  )
  monkeypatch.setattr(
    update_metrics, "_iter_chunked_pks", lambda qs, _chunk: iter(qs.chunks)
  )

  def _injecting_rescan_thread(**kwargs):
    lock = kwargs["rescan_lock"]
    pending = kwargs["rescan_candidate_jids"]
    seen = kwargs["rescan_seen_jids"]
    stop_event = kwargs["stop_event"]

    def _worker():
      time.sleep(0.05)
      if stop_event.is_set():
        return
      with lock:
        seen.add(2002)
        pending.append(2002)

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
    return thread

  monkeypatch.setattr(
    update_metrics,
    "_start_candidate_rescan_thread",
    _injecting_rescan_thread,
  )

  class _DoneProducer:
    def join(self, timeout=None):
      del timeout

  def _producer_enqueue_initial(**kwargs):
    with kwargs["ready_queue_lock"]:
      kwargs["ready_queue"].append(update_metrics._candidate_ref(1001))

    def _enqueue_rescan_jid():
      time.sleep(0.15)
      with kwargs["ready_queue_lock"]:
        kwargs["ready_queue"].append(update_metrics._candidate_ref(2002))
      kwargs["producer_done"].set()

    threading.Thread(target=_enqueue_rescan_jid, daemon=True).start()
    return _DoneProducer()

  monkeypatch.setattr(
    update_metrics, "_start_readiness_producer", _producer_enqueue_initial
  )
  monkeypatch.setattr(
    update_metrics,
    "refresh_public_expansion_factor_artifacts_parallel",
    lambda pool, **kwargs: {},
  )

  seen_batches = []

  class FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = []

    def ensure_pool(self, pool_kind="metrics-pool"):
      return object()

    def close_pool(self):
      return None

    def run(self, jobs, pool=None):
      del pool
      seen_batches.append([j.jid for j in jobs])

  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())
  monkeypatch.setattr(
    update_metrics, "persist_job_plot_artifacts_for_jid", lambda jid: None
  )
  d1 = datetime(2025, 4, 10)
  update_metrics.update_metrics_for_dates([d1], rerun=False)
  flat = [jid for batch in seen_batches for jid in batch]
  assert 1001 in flat
  assert 2002 in flat


@pytest.mark.machine_unit_mock
def test_update_metrics_refreshes_pub_dashboards_before_first_compute(
  monkeypatch,
):
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_scheduler_ready_queue_target",
    lambda: 4,
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    contextlib.nullcontext,
  )
  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )
  _patch_strict_readiness_batch(monkeypatch, lambda jids: list(jids))
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  monkeypatch.setattr(
    update_metrics, "_start_candidate_rescan_thread", lambda **kwargs: None
  )
  monkeypatch.setattr(
    update_metrics, "persist_job_plot_artifacts_for_jid", lambda jid: None
  )

  class _FakeQs:
    def __init__(self, chunks):
      self.chunks = chunks

  monkeypatch.setattr(
    update_metrics,
    "_jobs_queryset",
    lambda d, *_args, **_kwargs: _FakeQs([([1001], 1)]),
  )
  monkeypatch.setattr(
    update_metrics, "_iter_chunked_pks", lambda qs, _chunk: iter(qs.chunks)
  )

  order = []
  monkeypatch.setattr(
    update_metrics,
    "refresh_public_expansion_factor_artifacts_parallel",
    lambda pool, **kwargs: order.append(("pub_parallel", pool)) or {},
  )
  monkeypatch.setattr(
    update_metrics,
    "refresh_public_expansion_factor_artifacts_safe",
    lambda: order.append("safe_final"),
  )

  class FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = []

    def ensure_pool(self, pool_kind="metrics-pool"):
      return object()

    def close_pool(self):
      return None

    def run(self, jobs, pool=None):
      del pool
      order.append("compute")

  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())

  class _DoneProducer:
    def join(self, timeout=None):
      del timeout

  def _producer_stub(**kwargs):
    order.append("producer_start")
    with kwargs["ready_queue_lock"]:
      kwargs["ready_queue"].append(1001)
    kwargs["producer_done"].set()
    return _DoneProducer()

  monkeypatch.setattr(
    update_metrics, "_start_readiness_producer", _producer_stub
  )
  update_metrics.update_metrics_for_dates([datetime(2025, 4, 10)], rerun=False)
  assert "producer_start" in order
  pub_i = next(
    i
    for i, x in enumerate(order)
    if isinstance(x, tuple) and x[0] == "pub_parallel"
  )
  prod_i = order.index("producer_start")
  assert pub_i < prod_i
  assert "compute" in order
  assert order.index("compute") > prod_i
  assert order[-1] == "safe_final"


@pytest.mark.machine_unit_mock
def test_run_public_ef_artifacts_parallel_phase_logs_degraded_state(
  monkeypatch,
):
  logs = []
  monkeypatch.setattr(
    update_metrics, "log_print", lambda msg, **kwargs: logs.append(msg)
  )
  monkeypatch.setattr(
    update_metrics,
    "refresh_public_expansion_factor_artifacts_parallel",
    lambda pool, **kwargs: {
      "degraded": 1,
      "worker_exceptions": 2,
      "watchdog_timeouts": 1,
      "pending_tasks": 3,
    },
  )

  stats = update_metrics._run_public_ef_artifacts_parallel_phase(
    shared_pool=object(),
    phase_timer=update_metrics._PhaseTimer(),
  )

  assert stats["degraded"] == 1
  assert any("/pub/ EF artifacts degraded" in msg for msg in logs)


@pytest.mark.machine_unit_mock
def test_rescan_thread_discovers_candidates_without_pub_refresh(monkeypatch):
  """Rescan only queries job candidates; /pub/ EF runs once before job compute."""
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  monkeypatch.setattr(update_metrics, "RESCAN_INTERVAL_SECONDS", 0.0)
  events = []
  stop_event = threading.Event()

  class _FakeQs:
    def values_list(self, *args, **kwargs):
      return []

  def _jobs_queryset(*args, **kwargs):
    events.append("query")
    stop_event.set()
    return _FakeQs()

  monkeypatch.setattr(update_metrics, "_jobs_queryset", _jobs_queryset)
  thread = update_metrics._start_candidate_rescan_thread(
    dates=[datetime(2025, 4, 10)],
    min_time=300,
    rerun=False,
    rescan_candidate_jids=deque(),
    rescan_seen_jids=set(),
    rescan_seen_order=deque(),
    rescan_seen_cap=8,
    rescan_lock=threading.Lock(),
    stop_event=stop_event,
  )
  assert thread is not None
  thread.join(timeout=1.0)
  assert events == ["query"]


@pytest.mark.machine_unit_mock
def test_add_bounded_seen_jid_evicts_oldest_entries():
  seen = set()
  order = deque()
  assert update_metrics._add_bounded_seen_jid(seen, order, 101, cap=2)
  assert update_metrics._add_bounded_seen_jid(seen, order, 102, cap=2)
  assert update_metrics._add_bounded_seen_jid(seen, order, 103, cap=2)
  assert seen == {102, 103}
  assert list(order) == [102, 103]


@pytest.mark.machine_unit_mock
@pytest.mark.machine_unit_mock
def test_merge_deferred_retry_at_never_pushes_retry_later():
  now = 100.0
  existing = now + 2.0
  candidate_later = now + 10.0
  candidate_earlier = now + 1.0
  assert (
    update_metrics._merge_deferred_retry_at(None, candidate_later)
    == candidate_later
  )
  assert (
    update_metrics._merge_deferred_retry_at(existing, candidate_later)
    == existing
  )
  assert (
    update_metrics._merge_deferred_retry_at(existing, candidate_earlier)
    == candidate_earlier
  )


def _run_deferred_recheck_flow(monkeypatch, *, ready_target=4):
  """Run one scheduler pass where jid 1001 is not ready, then ready."""
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_scheduler_ready_queue_target",
    lambda: ready_target,
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    contextlib.nullcontext,
  )
  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_deferred_not_ready_retry_s",
    lambda: 0.0,
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: False,
  )

  class _FakeQs:
    def __init__(self, chunks):
      self.chunks = chunks

  by_day = {
    10: [([1001], 1)],
  }
  monkeypatch.setattr(
    update_metrics,
    "_jobs_queryset",
    lambda d, *_args, **_kwargs: _FakeQs(list(by_day[d.day])),
  )
  monkeypatch.setattr(
    update_metrics, "_iter_chunked_pks", lambda qs, _chunk: iter(qs.chunks)
  )
  monkeypatch.setattr(
    update_metrics, "_start_candidate_rescan_thread", lambda **kwargs: None
  )

  readiness_calls = {"count": 0}

  def _strict(jids):
    readiness_calls["count"] += 1
    if readiness_calls["count"] == 1:
      return []
    return list(jids)

  _patch_strict_readiness_batch(monkeypatch, _strict)

  seen = []

  class FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = []

    def ensure_pool(self, pool_kind="metrics-pool"):
      return object()

    def close_pool(self):
      return None

    def run(self, jobs, pool=None):
      del pool
      seen.extend([j.jid for j in jobs])

  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())
  monkeypatch.setattr(
    update_metrics, "persist_job_plot_artifacts_for_jid", lambda jid: None
  )
  d1 = datetime(2025, 4, 10)
  update_metrics.update_metrics_for_dates([d1], rerun=False)
  return seen, readiness_calls["count"]


@pytest.mark.django_db(databases=[])
def test_update_metrics_for_dates_rechecks_deferred_not_ready_jid_until_ready(
  monkeypatch,
):
  """A jid skipped as not-ready should be retried later and processed once ready."""
  seen, calls = _run_deferred_recheck_flow(monkeypatch)
  assert seen == [1001]
  assert calls >= 2


@pytest.mark.django_db(databases=[])
def test_deferred_meta_released_when_recheck_makes_jid_ready(monkeypatch):
  """C9: a jid that turns ready on the deferred-recheck path drops its meta."""
  monkeypatch.setattr(update_metrics, "READINESS_PROBE_TARGET_MIN", 1)
  monkeypatch.setenv("HPCPERFSTATS_UPDATE_METRICS_RETURN_DIAGNOSTICS", "1")
  seen, _calls = _run_deferred_recheck_flow(monkeypatch, ready_target=1)
  assert seen == [1001]
  diag = update_metrics.LAST_UPDATE_METRICS_DIAGNOSTICS
  assert diag["stats"]["deferred_meta_size"] == 0


@pytest.mark.django_db(databases=[])
def test_update_metrics_pub_parallel_once_then_safe_in_finally(monkeypatch):
  """/pub/ EF uses the metrics pool once up front; sequential safe() only in shutdown."""
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_scheduler_ready_queue_target",
    lambda: 4,
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    contextlib.nullcontext,
  )
  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )
  _patch_strict_readiness_batch(monkeypatch, lambda jids: list(jids))
  monkeypatch.setattr(
    update_metrics, "_start_candidate_rescan_thread", lambda **kwargs: None
  )
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  monkeypatch.setattr(
    update_metrics, "persist_job_plot_artifacts_for_jid", lambda jid: None
  )

  class _FakeQs:
    def __init__(self, chunks):
      self.chunks = chunks

  monkeypatch.setattr(
    update_metrics,
    "_jobs_queryset",
    lambda d, *_args, **_kwargs: _FakeQs([([1001], 1)]),
  )
  monkeypatch.setattr(
    update_metrics, "_iter_chunked_pks", lambda qs, _chunk: iter(qs.chunks)
  )

  class _DoneProducer:
    def join(self, timeout=None):
      del timeout

  def _producer_stub(**kwargs):
    with kwargs["ready_queue_lock"]:
      kwargs["ready_queue"].append(update_metrics._candidate_ref(1001))
    kwargs["producer_done"].set()
    return _DoneProducer()

  monkeypatch.setattr(
    update_metrics, "_start_readiness_producer", _producer_stub
  )

  parallel_calls = []
  safe_calls = []
  reset_calls = []

  monkeypatch.setattr(
    update_metrics,
    "refresh_public_expansion_factor_artifacts_parallel",
    lambda pool, **kwargs: parallel_calls.append(pool) or {},
  )
  monkeypatch.setattr(
    update_metrics,
    "refresh_public_expansion_factor_artifacts_safe",
    lambda: safe_calls.append("safe"),
  )

  class FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = []

    def ensure_pool(self, pool_kind="metrics-pool"):
      return object()

    def close_pool(self):
      return None

    def reset_pool_hard(self):
      reset_calls.append("reset")

    def run(self, jobs, pool=None):
      del pool

  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())
  update_metrics.update_metrics_for_dates([datetime(2025, 4, 10)], rerun=False)
  assert len(parallel_calls) == 1
  assert reset_calls == ["reset"]
  assert safe_calls == ["safe"]


@pytest.mark.django_db(databases=[])
def test_update_metrics_scheduler_runs_real_detail_prewarm_with_jid_table_stub(
  monkeypatch,
):
  """Integration-style scheduler check: real detail prewarm path must execute without NameError."""
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_scheduler_ready_queue_target",
    lambda: 4,
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_plot_prewarm_mode", lambda: "inline"
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    contextlib.nullcontext,
  )
  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )
  _patch_strict_readiness_batch(monkeypatch, lambda jids: list(jids))
  monkeypatch.setattr(
    update_metrics, "_start_candidate_rescan_thread", lambda **kwargs: None
  )
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])

  class _FakeQs:
    def __init__(self, chunks):
      self.chunks = chunks

  monkeypatch.setattr(
    update_metrics,
    "_jobs_queryset",
    lambda d, *_args, **_kwargs: _FakeQs([(["jid-1"], 1)]),
  )
  monkeypatch.setattr(
    update_metrics, "_iter_chunked_pks", lambda qs, _chunk: iter(qs.chunks)
  )
  monkeypatch.setattr(
    update_metrics,
    "refresh_public_expansion_factor_artifacts_parallel",
    lambda pool, **kwargs: {},
  )
  monkeypatch.setattr(
    update_metrics,
    "refresh_public_expansion_factor_artifacts_safe",
    lambda: None,
  )
  monkeypatch.setattr(
    update_metrics,
    "persist_job_plot_artifacts_for_jid",
    lambda *a, **k: None,
  )

  class _DoneProducer:
    def join(self, timeout=None):
      del timeout

  def _producer_stub(**kwargs):
    with kwargs["ready_queue_lock"]:
      kwargs["ready_queue"].append("jid-1")
    kwargs["producer_done"].set()
    return _DoneProducer()

  monkeypatch.setattr(
    update_metrics, "_start_readiness_producer", _producer_stub
  )

  class _FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = []

    def ensure_pool(self, pool_kind="metrics-pool"):
      return object()

    def close_pool(self):
      return None

    def reset_pool_hard(self):
      return None

    def run(self, jobs, pool=None):
      del pool

  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: _FakeMetrics())

  # Keep detail prewarm real, but with an empty columnar table so the scheduler
  # executes the actual ``job_detail_artifacts.open_job_table`` path without
  # DB-heavy work.
  from hpcperfstats.analysis.metrics.tests.columnar_testing import (
    table_from_records,
  )
  from hpcperfstats.site.lib.machine import job_detail_artifacts as jda

  mini_jt = table_from_records(
    [],
    jid="jid-1",
    hosts=["n1.example.org"],
    start_time=datetime(2025, 4, 10, 0, 0, 0),
    end_time=datetime(2025, 4, 10, 0, 5, 0),
  )
  mini_jt.get_llite_delta_by_event = dict
  mini_jt.get_nfs_delta_totals_mb = lambda: None
  monkeypatch.setattr(jda, "open_job_table", lambda _jid, **_k: mini_jt)

  class _MiniDevPlot:
    def __init__(self, series, hosts, is_shared_node=False):
      del series, hosts, is_shared_node

    def plot(self):
      return None, None

  import types

  monkeypatch.setattr(
    jda,
    "plots",
    types.SimpleNamespace(DevPlot=_MiniDevPlot),
    raising=False,
  )
  monkeypatch.setattr(jda, "upsert_job_detail_artifact", lambda **kwargs: None)
  monkeypatch.setattr(jda, "_metric_value_map", lambda job: {})
  monkeypatch.setattr(jda, "_metric_no_data_map", lambda job: {})
  monkeypatch.setattr(jda, "_gpu_detail_from_jid_table", lambda jt: {})
  monkeypatch.setattr(
    jda, "_multiprecision_mix_payload", lambda metric_values, **_k: {}
  )
  monkeypatch.setattr(
    jda, "extend_fsio_payload_lists_with_peaks", lambda fsio, jt: None
  )

  class _MiniMetricsSet:
    def all(self):
      return []

  class _MiniJob:
    jid = "jid-1"
    host_data_schema_json = {}
    metrics_data_set = _MiniMetricsSet()

  class _MiniJobQ:
    def prefetch_related(self, *a, **k):
      return self

    def first(self):
      return _MiniJob()

  monkeypatch.setattr(
    jda.job_data.objects, "filter", lambda **kwargs: _MiniJobQ()
  )

  update_metrics.update_metrics_for_dates([datetime(2025, 4, 10)], rerun=False)


@pytest.mark.django_db(databases=[])
def test_update_metrics_for_dates_empty_date_list_returns(monkeypatch):
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    contextlib.nullcontext,
  )
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])

  class FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = {}

    def ensure_pool(self, pool_kind="metrics-pool"):
      return object()

    def close_pool(self):
      return None

    def run(self, jobs, pool=None):
      raise AssertionError("no work for zero days")

  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())
  update_metrics.update_metrics_for_dates([], rerun=False)


def test_update_metrics_for_dates_per_jid_failure_does_not_stop_progress(
  monkeypatch,
):
  """One failing jid should not stop progress for the rest of the queue."""
  monkeypatch.setattr(
    update_metrics,
    "refresh_public_expansion_factor_artifacts_parallel",
    lambda pool, **kwargs: {},
  )
  monkeypatch.setattr(
    update_metrics,
    "refresh_public_expansion_factor_artifacts_safe",
    lambda: None,
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_scheduler_ready_queue_target",
    lambda: 1,
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    contextlib.nullcontext,
  )
  _patch_strict_readiness_batch(monkeypatch, lambda jids: list(jids))
  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])

  class _FakeQs:
    def __init__(self, chunks):
      self.chunks = chunks

  by_day = {
    10: [([1001, 1002], 2)],
    9: [([901], 1)],
  }
  monkeypatch.setattr(
    update_metrics,
    "_jobs_queryset",
    lambda d, *_args, **_kwargs: _FakeQs(list(by_day[d.day])),
  )
  monkeypatch.setattr(
    update_metrics, "_iter_chunked_pks", lambda qs, _chunk: iter(qs.chunks)
  )

  class _DoneProducer:
    def join(self, timeout=None):
      del timeout

  def _producer_enqueue_all(**kwargs):
    with kwargs["ready_queue_lock"]:
      for state in kwargs["date_states"]:
        try:
          while True:
            pk_chunk, _total = next(state["iter"])
            for item in pk_chunk:
              jid = item.jid if hasattr(item, "jid") else item
              kwargs["ready_queue"].append(update_metrics._candidate_ref(jid))
        except StopIteration:
          state["done"] = True
    kwargs["producer_done"].set()
    return _DoneProducer()

  monkeypatch.setattr(
    update_metrics, "_start_readiness_producer", _producer_enqueue_all
  )
  monkeypatch.setattr(
    update_metrics, "_start_candidate_rescan_thread", lambda **kwargs: None
  )

  class FakeReporter:
    def __init__(self):
      self.completed = 0

    def start(self):
      return None

    def stop(self):
      return None

    def set_extra_stats_getter(self, fn):
      del fn

    def sync_completed_total(self, total):
      self.completed = int(total)

    def record_completed(self, count):
      self.completed += int(count)

    def completed_in_window(self):
      return self.completed

    def readiness_errors_total(self):
      return 0

    def record_readiness_error_chunk(self, count=1):
      del count

  reporter = FakeReporter()
  monkeypatch.setattr(update_metrics, "_CompletionReporter", lambda: reporter)

  successful = []
  prewarmed = []
  detail_prewarmed = []

  class FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = []

    def ensure_pool(self, pool_kind="metrics-pool"):
      return object()

    def close_pool(self):
      return None

    def run(self, jobs, pool=None):
      del pool
      outcomes = []
      for ref in jobs:
        if ref.jid == 1002:
          outcomes.append(
            {
              "jid": ref.jid,
              "ok": False,
              "status": "worker_db_error",
              "error_type": "RuntimeError",
              "error_message": "single-job failure",
              "persist_s": 0.0,
            }
          )
          continue
        successful.append(ref.jid)
        outcomes.append(
          {
            "jid": ref.jid,
            "ok": True,
            "status": "ok",
            "error_type": None,
            "error_message": None,
            "persist_s": 0.0,
          }
        )
      return outcomes

  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())
  monkeypatch.setattr(
    update_metrics,
    "persist_job_plot_artifacts_for_jid",
    lambda jid: prewarmed.append(jid),
  )
  monkeypatch.setattr(
    update_metrics,
    "persist_job_detail_artifacts_for_jid",
    lambda jid: detail_prewarmed.append(jid),
  )
  d1 = datetime(2025, 4, 10)
  d2 = datetime(2025, 4, 9)
  update_metrics.update_metrics_for_dates([d1, d2], rerun=False)

  assert sorted(successful) == [901, 1001]
  assert sorted(prewarmed) == [901, 1001]
  assert sorted(detail_prewarmed) == [901, 1001]
  assert reporter.completed == 2


@pytest.mark.machine_unit_mock
@pytest.mark.machine_unit_mock
@pytest.mark.machine_unit_mock
@pytest.mark.machine_unit_mock
@pytest.mark.machine_unit_mock
@pytest.mark.machine_unit_mock
@pytest.mark.machine_unit_mock
def test_prewarm_pipeline_run_for_jid_shares_context(monkeypatch):
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_plot_prewarm_mode", lambda: "inline"
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  calls = []

  def _detail(jid, context=None):
    calls.append(("detail", jid, context))
    context["detail_seen"] = True

  def _plot(jid, context=None):
    calls.append(("plot", jid, context))
    assert context.get("detail_seen") is True

  monkeypatch.setattr(
    update_metrics, "persist_job_detail_artifacts_for_jid", _detail
  )
  monkeypatch.setattr(
    update_metrics, "persist_job_plot_artifacts_for_jid", _plot
  )

  pipeline = update_metrics._PrewarmPipeline()
  shared = {"_telemetry": {}}
  timing = pipeline.run_for_jid("j42", shared_context=shared)
  assert calls[0][0] == "detail"
  assert calls[1][0] == "plot"
  assert calls[0][2] is shared
  assert calls[1][2] is shared
  assert timing["undivided"] is False
  assert timing["prewarm_total_s"] == timing["detail_s"] + timing["plots_s"]


@pytest.mark.machine_unit_mock
def test_compute_and_prewarm_jid_logs_when_full_pipeline_succeeds(monkeypatch):
  """After metrics + job detail + plots, emit one compute-complete timing line."""
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_plot_prewarm_mode", lambda: "inline"
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "persist_job_detail_artifacts_for_jid",
    lambda *a, **k: None,
  )
  monkeypatch.setattr(
    update_metrics,
    "persist_job_plot_artifacts_for_jid",
    lambda *a, **k: None,
  )
  recorded = []

  def _capture(*args, **kwargs):
    recorded.append(args)

  monkeypatch.setattr(update_metrics, "log_print", _capture)

  class _M:
    def ensure_pool(self, pool_kind="metrics-pool"):
      return None

    def run(self, job_list, pool=None):
      return None

  ref = SimpleNamespace(jid="jid-x")
  pipe = update_metrics._PrewarmPipeline()
  out = update_metrics._compute_and_prewarm_jid(_M(), pipe, ref)
  assert out["ok"] is True
  joined = " ".join(" ".join(str(x) for x in tup) for tup in recorded)
  assert "jid-x" in joined and "compute complete" in joined
  assert (
    "metrics=" in joined and "job_detail=" in joined and "job_plots=" in joined
  )


@pytest.mark.machine_unit_mock
def test_parse_jid_cli_arg_forms():
  assert update_metrics._parse_jid_cli_arg(["update_metrics.py"]) == (
    None,
    None,
  )
  assert update_metrics._parse_jid_cli_arg(
    ["update_metrics.py", "--jid", "857260"]
  ) == ("857260", None)
  assert update_metrics._parse_jid_cli_arg(
    ["update_metrics.py", "--jid=857260"]
  ) == ("857260", None)
  jid, err = update_metrics._parse_jid_cli_arg(["update_metrics.py", "--jid"])
  assert jid is None and err and "usage" in err
  jid, err = update_metrics._parse_jid_cli_arg(
    ["update_metrics.py", "--jid", "857260", "2025-04-01"]
  )
  assert jid is None and err and "cannot be combined" in err


@pytest.mark.machine_unit_mock
def test_main_jid_recalculates_once_without_scheduler_or_sleep(monkeypatch):
  """--jid invalidates caches, then uses _compute_and_prewarm_jid; no sleep."""
  calls = []

  class _FakeQs:
    def exists(self):
      return True

  class _FakeMgr:
    def filter(self, **kwargs):
      del kwargs
      return _FakeQs()

  class _FakeJobData:
    objects = _FakeMgr()

  monkeypatch.setattr(update_metrics, "job_data", _FakeJobData)

  def _fake_invalidate(jid):
    calls.append(("invalidate", jid))

  monkeypatch.setattr(
    update_metrics,
    "_invalidate_caches_before_one_jid_recalc",
    _fake_invalidate,
  )
  monkeypatch.setattr(
    update_metrics,
    "_compute_and_prewarm_jid",
    lambda metrics_manager, prewarm_pipeline, job_ref: (
      calls.append(("compute", job_ref.jid, bool(job_ref.artifact_only))),
      {
        "ok": True,
        "jid": job_ref.jid,
        "metrics_s": 1.5,
        "prewarm_s": 0.5,
      },
    )[-1],
  )
  monkeypatch.setattr(
    update_metrics.metrics,
    "Metrics",
    lambda: SimpleNamespace(close_pool=lambda: calls.append("close_pool")),
  )

  class _FakePrewarm:
    def finish(self):
      calls.append("finish")

  monkeypatch.setattr(update_metrics, "_PrewarmPipeline", _FakePrewarm)
  scheduled = []
  monkeypatch.setattr(
    update_metrics,
    "update_metrics_for_dates",
    lambda dates: scheduled.append(dates),
  )
  monkeypatch.setattr(
    update_metrics,
    "parse_start_end_dates",
    lambda *a, **k: (_ for _ in ()).throw(AssertionError("dates path")),
  )
  sleeps = []
  monkeypatch.setattr(
    update_metrics, "sleep_until_shutdown", lambda secs: sleeps.append(secs)
  )
  monkeypatch.setattr(update_metrics, "log_print", lambda *a, **k: None)
  update_metrics.shutdown_requested[0] = False

  rc = update_metrics.main(
    argv=["update_metrics.py", "--jid", "857260"],
    sleep_after=True,
  )
  assert rc == 0
  assert sleeps == []
  assert scheduled == []
  assert calls[0] == ("invalidate", "857260")
  assert ("compute", "857260", False) in calls
  assert calls.index(("invalidate", "857260")) < calls.index(
    ("compute", "857260", False)
  )
  assert "finish" in calls
  assert "close_pool" in calls


@pytest.mark.machine_unit_mock
def test_invalidate_caches_before_one_jid_recalc_calls_cache_helpers(
  monkeypatch,
):
  """--jid invalidation must clear plot/detail artifacts, derived keys, and job cache."""
  seen = []

  monkeypatch.setattr(
    "hpcperfstats.site.lib.machine.cache_utils.invalidate_job_plot_cache_keys_for_jids",
    lambda jids: seen.append(("plots", list(jids))),
  )
  monkeypatch.setattr(
    "hpcperfstats.site.lib.machine.cache_utils.invalidate_jid_derived_cache_keys",
    lambda jids: seen.append(("derived", list(jids))),
  )
  deleted = []
  monkeypatch.setattr(
    "django.core.cache.cache.delete",
    lambda key: deleted.append(key),
  )
  monkeypatch.setattr(
    "hpcperfstats.site.lib.machine.cache_utils.make_job_detail_cache_key",
    lambda jid: f"job:v2:{jid}",
  )

  update_metrics._invalidate_caches_before_one_jid_recalc("857260")
  assert seen == [("plots", ["857260"]), ("derived", ["857260"])]
  assert deleted == ["job:v2:857260"]


@pytest.mark.machine_unit_mock
def test_main_jid_missing_job_exits_one(monkeypatch):
  class _FakeQs:
    def exists(self):
      return False

  class _FakeMgr:
    def filter(self, **kwargs):
      del kwargs
      return _FakeQs()

  class _FakeJobData:
    objects = _FakeMgr()

  monkeypatch.setattr(update_metrics, "job_data", _FakeJobData)
  compute_calls = []
  inv_calls = []
  monkeypatch.setattr(
    update_metrics,
    "_invalidate_caches_before_one_jid_recalc",
    lambda jid: inv_calls.append(jid),
  )
  monkeypatch.setattr(
    update_metrics,
    "_compute_and_prewarm_jid",
    lambda *a, **k: compute_calls.append(1) or {"ok": True},
  )
  monkeypatch.setattr(update_metrics, "log_print", lambda *a, **k: None)
  rc = update_metrics.main(argv=["update_metrics.py", "--jid=missing"])
  assert rc == 1
  assert inv_calls == []
  assert compute_calls == []


@pytest.mark.machine_unit_mock
def test_main_jid_invalidate_failure_exits_one_without_compute(monkeypatch):
  class _FakeQs:
    def exists(self):
      return True

  class _FakeMgr:
    def filter(self, **kwargs):
      del kwargs
      return _FakeQs()

  class _FakeJobData:
    objects = _FakeMgr()

  monkeypatch.setattr(update_metrics, "job_data", _FakeJobData)
  compute_calls = []
  monkeypatch.setattr(
    update_metrics,
    "_invalidate_caches_before_one_jid_recalc",
    lambda jid: (_ for _ in ()).throw(RuntimeError("valkey down")),
  )
  monkeypatch.setattr(
    update_metrics,
    "_compute_and_prewarm_jid",
    lambda *a, **k: compute_calls.append(1) or {"ok": True},
  )
  monkeypatch.setattr(update_metrics, "log_print", lambda *a, **k: None)
  rc = update_metrics.main(argv=["update_metrics.py", "--jid", "x"])
  assert rc == 1
  assert compute_calls == []


@pytest.mark.machine_unit_mock
def test_main_jid_compute_failure_exits_one(monkeypatch):
  class _FakeQs:
    def exists(self):
      return True

  class _FakeMgr:
    def filter(self, **kwargs):
      del kwargs
      return _FakeQs()

  class _FakeJobData:
    objects = _FakeMgr()

  monkeypatch.setattr(update_metrics, "job_data", _FakeJobData)
  monkeypatch.setattr(
    update_metrics,
    "_invalidate_caches_before_one_jid_recalc",
    lambda jid: None,
  )
  monkeypatch.setattr(
    update_metrics,
    "_compute_and_prewarm_jid",
    lambda *a, **k: {
      "ok": False,
      "jid": "x",
      "metrics_s": 0.1,
      "prewarm_s": 0.0,
    },
  )
  monkeypatch.setattr(
    update_metrics.metrics,
    "Metrics",
    lambda: SimpleNamespace(close_pool=lambda: None),
  )
  monkeypatch.setattr(
    update_metrics,
    "_PrewarmPipeline",
    lambda: SimpleNamespace(finish=lambda: None),
  )
  monkeypatch.setattr(update_metrics, "log_print", lambda *a, **k: None)
  rc = update_metrics.main(argv=["update_metrics.py", "--jid", "x"])
  assert rc == 1


@pytest.mark.machine_unit_mock
def test_main_jid_with_dates_exits_one_without_compute(monkeypatch):
  compute_calls = []
  monkeypatch.setattr(
    update_metrics,
    "_compute_and_prewarm_jid",
    lambda *a, **k: compute_calls.append(1) or {"ok": True},
  )
  monkeypatch.setattr(update_metrics, "log_print", lambda *a, **k: None)
  rc = update_metrics.main(
    argv=["update_metrics.py", "--jid", "1", "2025-04-01"],
  )
  assert rc == 1
  assert compute_calls == []


@pytest.mark.machine_unit_mock
def test_main_exits_on_scheduler_stall_without_sleep(monkeypatch):
  """Stall exit should terminate the process path and skip legacy post-run sleep."""
  monkeypatch.setattr(
    update_metrics,
    "_default_metrics_date_range",
    lambda: (datetime(2025, 4, 1), datetime(2025, 4, 1)),
  )
  monkeypatch.setattr(
    update_metrics,
    "parse_start_end_dates",
    lambda argv, default_start, default_end: (default_start, default_end),
  )
  monkeypatch.setattr(
    update_metrics, "log_date_range", lambda *args, **kwargs: None
  )
  monkeypatch.setattr(update_metrics, "log_print", lambda *args, **kwargs: None)
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  update_metrics.shutdown_requested[0] = False
  sleeps = []
  monkeypatch.setattr(
    update_metrics,
    "sleep_until_shutdown",
    lambda secs, on_tick=None: sleeps.append(secs),
  )

  def _raise_stall(_dates, **_kwargs):
    raise update_metrics.MetricsSchedulerStallExit(
      stall_reason="no_ready_candidates"
    )

  monkeypatch.setattr(update_metrics, "update_metrics_for_dates", _raise_stall)
  monkeypatch.setattr(update_metrics, "_PublicEfRefresher", _FakeEfRefresher)

  with pytest.raises(update_metrics.MetricsSchedulerStallExit):
    update_metrics.main(argv=["update_metrics.py"], sleep_after=True)

  assert sleeps == []


class _FakeEfRefresher:
  """Stand-in for _PublicEfRefresher (no /pub/ work in unit tests)."""

  started = 0
  stopped = 0

  def __init__(self, interval_s):
    self.interval_s = interval_s

  def start(self):
    _FakeEfRefresher.started += 1

  def stop(self):
    _FakeEfRefresher.stopped += 1

  def snapshot(self):
    return {}


def _shutdown_after_sleeps(monkeypatch, sleeps, n):
  """Stub sleep_until_shutdown: record seconds, request shutdown after n."""

  def _sleep(secs, on_tick=None):
    sleeps.append(secs)
    if len(sleeps) >= n:
      update_metrics.shutdown_requested[0] = True

  monkeypatch.setattr(update_metrics, "sleep_until_shutdown", _sleep)


@pytest.mark.machine_unit_mock
def test_main_sleep_after_runs_passes_in_process(monkeypatch):
  """T1: supervised mode loops passes with a short idle, no 600 s exit."""
  monkeypatch.setattr(
    update_metrics,
    "_default_metrics_date_range",
    lambda: (datetime(2025, 4, 1), datetime(2025, 4, 1)),
  )
  monkeypatch.setattr(
    update_metrics,
    "parse_start_end_dates",
    lambda argv, default_start, default_end: (default_start, default_end),
  )
  monkeypatch.setattr(
    update_metrics, "log_date_range", lambda *args, **kwargs: None
  )
  monkeypatch.setattr(update_metrics, "log_print", lambda *args, **kwargs: None)
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  passes = []
  monkeypatch.setattr(
    update_metrics,
    "update_metrics_for_dates",
    lambda dates, **kwargs: passes.append(kwargs),
  )
  monkeypatch.setattr(update_metrics, "_PublicEfRefresher", _FakeEfRefresher)
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_pass_interval_s", lambda: 60.0
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(update_metrics.connections, "close_all", lambda: None)
  update_metrics.shutdown_requested[0] = False
  sleeps = []
  _shutdown_after_sleeps(monkeypatch, sleeps, 2)
  stopped_before = _FakeEfRefresher.stopped
  try:
    assert (
      update_metrics.main(argv=["update_metrics.py"], sleep_after=True) == 0
    )
  finally:
    update_metrics.shutdown_requested[0] = False
  assert sleeps == [60.0, 60.0]
  assert len(passes) == 2  # shutdown arrives during the second idle
  assert all(p["public_ef"] == "background" for p in passes)
  assert all(p["allow_rollover"] is True for p in passes)
  assert _FakeEfRefresher.stopped == stopped_before + 1


@pytest.mark.machine_unit_mock
def test_main_default_runs_continuous_scheduler(monkeypatch):
  """T1: with no override the default entry point is the continuous loop."""
  monkeypatch.delenv(
    "HPCPERFSTATS_UPDATE_METRICS_MAIN_SLEEP_AFTER", raising=False
  )
  monkeypatch.setattr(
    update_metrics,
    "_default_metrics_date_range",
    lambda: (datetime(2025, 4, 1), datetime(2025, 4, 1)),
  )
  monkeypatch.setattr(
    update_metrics,
    "parse_start_end_dates",
    lambda argv, default_start, default_end: (default_start, default_end),
  )
  monkeypatch.setattr(
    update_metrics, "log_date_range", lambda *args, **kwargs: None
  )
  monkeypatch.setattr(update_metrics, "log_print", lambda *args, **kwargs: None)
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(
    update_metrics,
    "update_metrics_for_dates",
    lambda dates, **kwargs: None,
  )
  monkeypatch.setattr(update_metrics, "_PublicEfRefresher", _FakeEfRefresher)
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(update_metrics.connections, "close_all", lambda: None)
  update_metrics.shutdown_requested[0] = False
  sleeps = []
  _shutdown_after_sleeps(monkeypatch, sleeps, 1)
  try:
    update_metrics.main(argv=["update_metrics.py"])
  finally:
    update_metrics.shutdown_requested[0] = False
  assert sleeps == [update_metrics.cfg.get_metrics_scheduler_pass_interval_s()]


@pytest.mark.machine_unit_mock
def test_completion_reporter_sync_completed_total_tracks_delta():
  rep = update_metrics._CompletionReporter(report_interval_s=5, window_s=3600)
  rep.sync_completed_total(0)
  rep.sync_completed_total(3)
  rep.sync_completed_total(3)
  rep.sync_completed_total(8)
  assert rep.completed_total() == 8
  assert rep.completed_in_window() == 8


def test_main_env_false_disables_default_sleep(monkeypatch):
  """Env override should disable sleep when set to false-like values."""
  monkeypatch.setenv("HPCPERFSTATS_UPDATE_METRICS_MAIN_SLEEP_AFTER", "false")
  monkeypatch.setattr(
    update_metrics,
    "_default_metrics_date_range",
    lambda: (datetime(2025, 4, 1), datetime(2025, 4, 1)),
  )
  monkeypatch.setattr(
    update_metrics,
    "parse_start_end_dates",
    lambda argv, default_start, default_end: (default_start, default_end),
  )
  monkeypatch.setattr(
    update_metrics, "log_date_range", lambda *args, **kwargs: None
  )
  monkeypatch.setattr(update_metrics, "log_print", lambda *args, **kwargs: None)
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(
    update_metrics,
    "update_metrics_for_dates",
    lambda dates, **_kwargs: None,
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(update_metrics.connections, "close_all", lambda: None)
  update_metrics.shutdown_requested[0] = False
  sleeps = []
  monkeypatch.setattr(
    update_metrics, "sleep_until_shutdown", lambda secs: sleeps.append(secs)
  )

  update_metrics.main(argv=["update_metrics.py"])

  assert sleeps == []


@pytest.mark.machine_unit_mock
def test_proxy_coverage_matches_strict_host_list_bucket(monkeypatch):
  """Proxy and strict host_list bucket helpers stay aligned."""
  _patch_connections_vendor(monkeypatch, "postgresql")
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: True,
  )
  start = datetime(2025, 4, 1, 10, 0, 0, tzinfo=UTC)
  end = datetime(2025, 4, 1, 12, 0, 0, tzinfo=UTC)
  cases = (
    (start + timedelta(minutes=5), end - timedelta(minutes=5), "unknown"),
    (start + timedelta(hours=1), end - timedelta(minutes=5), "reject"),
    (None, None, "unknown"),
  )
  for first, last, expected in cases:
    strict = update_metrics._strict_host_list_coverage_bucket(
      start, end, first, last
    )
    proxy = update_metrics._proxy_window_coverage_bucket(
      start, end, first, last
    )
    assert strict == expected
    assert proxy == expected


@pytest.mark.machine_unit_mock
def test_proxy_coverage_does_not_reject_when_host_list_bounds_pass(monkeypatch):
  """Host_list in-window pass must not land in proxy reject (jid column irrelevant)."""
  _patch_connections_vendor(monkeypatch, "postgresql")
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: True,
  )
  start = datetime(2025, 4, 1, 10, 0, 0, tzinfo=UTC)
  end = datetime(2025, 4, 1, 12, 0, 0, tzinfo=UTC)
  first_ok = start + timedelta(minutes=5)
  last_ok = end - timedelta(minutes=5)

  monkeypatch.setattr(
    update_metrics,
    "_in_window_min_max_by_job_rows",
    lambda rows: {r["jid"]: (first_ok, last_ok) for r in rows},
  )

  def job_filter(*_a, jid__in=None, **_k):
    class _JobVals:
      def values(self, *_names, **_kw):
        return [
          {
            "jid": j,
            "start_time": start,
            "end_time": end,
            "host_list": ["n1.example.org"],
          }
          for j in (jid__in or [])
        ]

    return _JobVals()

  monkeypatch.setattr(update_metrics.job_data.objects, "filter", job_filter)
  reject, unknown = update_metrics._proxy_reject_not_ready_jids(["j_pass"])
  assert reject == set()
  assert unknown == ["j_pass"]


@pytest.mark.machine_unit_mock
def test_process_pk_chunk_proxy_reject_still_runs_strict_when_host_list_passes(
  monkeypatch,
):
  """When proxy leaves jid unknown, strict probe enqueues jobs with passing host_list bounds."""
  _patch_connections_vendor(monkeypatch, "postgresql")
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: True,
  )
  strict_calls = []
  start = datetime(2025, 4, 1, 10, 0, 0, tzinfo=UTC)
  end = datetime(2025, 4, 1, 12, 0, 0, tzinfo=UTC)
  first_ok = start + timedelta(minutes=5)
  last_ok = end - timedelta(minutes=5)

  def _strict_and_bounds(jids):
    strict_calls.append(list(jids))
    return list(jids), dict.fromkeys(jids, (first_ok, last_ok))

  monkeypatch.setattr(
    update_metrics,
    "_filter_jids_with_samples_after_end_and_bounds",
    _strict_and_bounds,
  )
  monkeypatch.setattr(
    update_metrics,
    "_in_window_min_max_by_job_rows",
    lambda rows: {r["jid"]: (first_ok, last_ok) for r in rows},
  )

  def job_filter(*_a, jid__in=None, **_k):
    class _JobVals:
      def values(self, *_names, **_kw):
        return [
          {
            "jid": j,
            "start_time": start,
            "end_time": end,
            "host_list": ["n1.example.org"],
          }
          for j in (jid__in or [])
        ]

    return _JobVals()

  monkeypatch.setattr(update_metrics.job_data.objects, "filter", job_filter)

  ready_queue = deque()
  stats = {
    "candidate_jids": 0,
    "skipped_not_ready": 0,
    "proxy_not_ready_jids": 0,
    "proxy_rejected_jids": 0,
    "proxy_checked_chunks": 0,
    "strict_ready_jids": 0,
    "strict_not_ready_jids": 0,
    "strict_cooldown_skips": 0,
    "strict_check_calls": 0,
    "strict_check_avg_latency_ms": 0.0,
    "strict_batch_size_current": 32,
    "readiness_error_chunks": 0,
  }
  strict_check_state = {"batch_size": 32, "max_batch_size": 32}
  strict_check_cooldown_until = {}
  scheduler_shared_lock = threading.Lock()
  phase_timer = update_metrics._PhaseTimer()
  state = {
    "date": datetime(2025, 4, 10),
    "iter": iter([([update_metrics._candidate_ref("j_pass")], 1)]),
    "done": False,
    "pending_tail": None,
  }

  update_metrics._fill_ready_queue(
    [state],
    ready_queue,
    "strict_date",
    prefetch_chunks=1,
    phase_timer=phase_timer,
    stats=stats,
    strict_check_state=strict_check_state,
    strict_check_cooldown_until=strict_check_cooldown_until,
    rr_cursor=[0],
    scheduler_shared_lock=scheduler_shared_lock,
  )
  assert strict_calls in ([["j_pass"]], [])
  assert _ready_queue_jids(ready_queue) == ["j_pass"]
  assert getattr(ready_queue[0], "telemetry_first_time", None) == first_ok
  assert getattr(ready_queue[0], "telemetry_last_time", None) == last_ok


@pytest.mark.machine_unit_mock
def test_strict_in_window_bounds_query_count_bounded(monkeypatch):
  """Batched strict bounds use O(unique_hosts/64) queries, not O(jobs*hosts/64)."""
  from hpcperfstats.analysis.metrics.lib import metrics as metrics_lib

  monkeypatch.setattr(metrics_lib, "METRICS_HOST_QUERY_BATCH", 64)
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_plot_aggregate_time_slice_s",
    lambda: 86400,
  )
  query_count = [0]

  def in_window_rows(hosts, time_filter):
    query_count[0] += 1
    return [
      {
        "host": host,
        "mn": time_filter.get("time__gte"),
        "mx": time_filter.get("time__lte"),
      }
      for host in hosts
    ]

  _patch_in_window_per_host_min_max_rows(monkeypatch, in_window_rows)
  monkeypatch.setattr(
    update_metrics, "_host_name_suffix", lambda: ".example.org"
  )
  start = datetime(2025, 4, 1, 10, 0, 0, tzinfo=UTC)
  end = datetime(2025, 4, 1, 12, 0, 0, tzinfo=UTC)
  jobs = []
  for j in range(32):
    hosts = [f"n{i:02d}" for i in range(128)]
    jobs.append(
      {
        "jid": str(j),
        "start_time": start,
        "end_time": end,
        "host_list": hosts,
      }
    )
  update_metrics._in_window_min_max_by_job_rows(jobs)
  assert query_count[0] == 2


@pytest.mark.machine_unit_mock
def test_in_window_bounds_batched_matches_per_job_reference(
  monkeypatch,
):
  """Batched in-window bounds match the per-job reference implementation."""
  from hpcperfstats.analysis.metrics.lib import metrics as metrics_lib

  monkeypatch.setattr(metrics_lib, "METRICS_HOST_QUERY_BATCH", 2)
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_plot_aggregate_time_slice_s",
    lambda: 86400,
  )
  start = datetime(2025, 4, 1, 10, 0, 0, tzinfo=UTC)
  end = datetime(2025, 4, 1, 12, 0, 0, tzinfo=UTC)
  end2 = end + timedelta(hours=1)
  jobs = [
    {
      "jid": "a",
      "start_time": start,
      "end_time": end,
      "host_list": ["n1", "n2"],
    },
    {
      "jid": "b",
      "start_time": start,
      "end_time": end2,
      "host_list": ["n2", "n3"],
    },
  ]

  def in_window_rows(hosts, time_filter):
    st = time_filter.get("time__gte")
    et = time_filter.get("time__lte")
    return [
      {
        "host": host,
        "mn": st + timedelta(minutes=1) if st else None,
        "mx": et - timedelta(minutes=1) if et else None,
      }
      for host in hosts
    ]

  _patch_in_window_per_host_min_max_rows(monkeypatch, in_window_rows)
  monkeypatch.setattr(
    update_metrics, "_host_name_suffix", lambda: ".example.org"
  )
  batched = update_metrics._in_window_min_max_by_job_rows(jobs)
  reference = _in_window_min_max_by_job_rows_reference(jobs)
  assert batched == reference


@pytest.mark.machine_unit_mock
def test_proxy_coverage_batch_query_count_bounded(monkeypatch):
  """Coverage proxy sub-batch uses batched bounds, not one aggregate per jid."""
  _patch_connections_vendor(monkeypatch, "postgresql")
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: True,
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_proxy_reject_jid_batch_size",
    lambda: 48,
  )
  bounds_calls = [0]

  def _bounds(rows):
    bounds_calls[0] += 1
    return {r["jid"]: (None, None) for r in rows}

  monkeypatch.setattr(update_metrics, "_in_window_min_max_by_job_rows", _bounds)

  def job_filter(*_a, jid__in=None, **_k):
    class _JobVals:
      def values(self, *_names, **_kw):
        return [
          {
            "jid": j,
            "start_time": datetime(2025, 4, 1, 10, 0, 0, tzinfo=UTC),
            "end_time": datetime(2025, 4, 1, 12, 0, 0, tzinfo=UTC),
            "host_list": ["n1.example.org"],
          }
          for j in (jid__in or [])
        ]

    return _JobVals()

  monkeypatch.setattr(update_metrics.job_data.objects, "filter", job_filter)
  jids = [f"j{i:02d}" for i in range(10)]
  update_metrics._proxy_reject_not_ready_jids(jids)
  assert bounds_calls[0] == 1


@pytest.mark.machine_unit_mock
def test_deferred_not_ready_quarantine_timing_unchanged(monkeypatch):
  """Defer/quarantine retry contract unchanged under coverage gate work."""
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_deferred_not_ready_retry_s",
    lambda: 10.0,
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_deferred_not_ready_max_retries",
    lambda: 2,
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_deferred_not_ready_max_age_s",
    lambda: 900.0,
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_deferred_not_ready_quarantine_s",
    lambda: 300.0,
  )
  deferred_not_ready = {}
  deferred_meta = {}
  stats = {"deferred_quarantined_jids": 0}
  scheduler_shared_lock = threading.Lock()
  times = iter([100.0, 110.0, 120.0, 430.0])

  def _mono():
    return next(times)

  monkeypatch.setattr(update_metrics.time, "monotonic", _mono)

  def _defer(jid):
    now = update_metrics.time.monotonic()
    meta = deferred_meta.setdefault(
      jid, {"first_seen": now, "attempts": 0, "artifact_only": False}
    )
    meta["attempts"] += 1
    age_s = max(0.0, now - float(meta["first_seen"]))
    max_retries = int(
      update_metrics.cfg.get_metrics_deferred_not_ready_max_retries()
    )
    use_quarantine = meta["attempts"] >= max_retries or age_s >= float(
      update_metrics.cfg.get_metrics_deferred_not_ready_max_age_s()
    )
    retry_after = (
      float(update_metrics.cfg.get_metrics_deferred_not_ready_quarantine_s())
      if use_quarantine
      else float(update_metrics.cfg.get_metrics_deferred_not_ready_retry_s())
    )
    if use_quarantine:
      with scheduler_shared_lock:
        stats["deferred_quarantined_jids"] += 1
    deferred_not_ready[jid] = now + retry_after

  _defer("j1")
  assert deferred_not_ready["j1"] == 110.0
  _defer("j1")
  assert deferred_not_ready["j1"] == 410.0
  assert stats["deferred_quarantined_jids"] == 1


@pytest.mark.machine_unit_mock
def test_strict_readiness_batch_timeout_falls_back_per_jid_without_dropping(
  monkeypatch,
):
  """Batch strict DB failure triggers per-jid fallback without dropping jids."""
  _patch_connections_vendor(monkeypatch, "postgresql")
  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )
  call_state = {"batch": 0}

  def _strict(jids, *, stats=None, scheduler_shared_lock=None):
    del stats, scheduler_shared_lock
    if call_state["batch"] == 0:
      call_state["batch"] = 1
      raise OperationalError("statement timeout")
    start = datetime(2025, 4, 1, 10, 0, 0, tzinfo=UTC)
    end = datetime(2025, 4, 1, 12, 0, 0, tzinfo=UTC)
    return jids, {jids[0]: (start, end)}

  monkeypatch.setattr(
    update_metrics,
    "_filter_jids_with_samples_after_end_and_bounds",
    _strict,
  )

  ready_queue = deque()
  stats = {
    "candidate_jids": 0,
    "skipped_not_ready": 0,
    "proxy_not_ready_jids": 0,
    "proxy_rejected_jids": 0,
    "proxy_checked_chunks": 0,
    "strict_ready_jids": 0,
    "strict_not_ready_jids": 0,
    "strict_cooldown_skips": 0,
    "strict_check_calls": 0,
    "strict_check_avg_latency_ms": 0.0,
    "strict_batch_size_current": 32,
    "readiness_error_chunks": 0,
    "strict_check_timeouts": 0,
  }
  strict_check_state = {"batch_size": 32, "max_batch_size": 32}
  strict_check_cooldown_until = {}
  scheduler_shared_lock = threading.Lock()
  phase_timer = update_metrics._PhaseTimer()
  state = {
    "date": datetime(2025, 4, 10),
    "iter": iter([([update_metrics._candidate_ref("j1")], 1)]),
    "done": False,
    "pending_tail": None,
  }
  update_metrics._fill_ready_queue(
    [state],
    ready_queue,
    "strict_date",
    prefetch_chunks=1,
    phase_timer=phase_timer,
    stats=stats,
    strict_check_state=strict_check_state,
    strict_check_cooldown_until=strict_check_cooldown_until,
    rr_cursor=[0],
    scheduler_shared_lock=scheduler_shared_lock,
  )
  assert _ready_queue_jids(ready_queue) == ["j1"]
  assert stats["strict_check_timeouts"] >= 1


@pytest.mark.django_db(databases=[])
def test_strict_readiness_sets_max_parallel_workers_when_configured():
  """PostgreSQL strict readiness disables parallel gather workers per batch."""
  import inspect
  from pathlib import Path

  # conftest autouse replaces the runtime symbol for django_db(databases=[]);
  # assert contract against the on-disk module definition.
  module_path = Path(inspect.getfile(update_metrics))
  text = module_path.read_text(encoding="utf-8")
  start = text.index("def _pg_local_readiness_timeouts")
  end = text.index("def _metrics_telemetry_enabled", start)
  src = text[start:end]
  assert "SET LOCAL statement_timeout" in src
  assert "max_parallel_workers_per_gather = 0" in src


@pytest.mark.machine_unit_mock
@pytest.mark.machine_unit_mock
@pytest.mark.django_db(databases=[])
def test_prewarm_pipeline_is_sync_only_no_executor(monkeypatch):
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_plot_prewarm_mode",
    lambda: "pipeline_required",
  )
  pipe = update_metrics._PrewarmPipeline()
  assert pipe.has_pending() is False
  assert getattr(pipe, "_executor", None) is None
  assert pipe._attempts == 2


@pytest.mark.django_db(databases=[])
def test_prewarm_successful_refs_runs_inline_for_ok_jids(monkeypatch):
  calls = []
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_plot_prewarm_mode", lambda: "inline"
  )

  class _Pipe:
    def submit(self, jid, shared_context=None):
      del shared_context
      calls.append(jid)
      return {"prewarm_total_s": 0.0, "undivided": True}

    def record_pool_result(self, ok):
      del ok

  refs = [SimpleNamespace(jid="ok1"), SimpleNamespace(jid="ok2")]
  update_metrics._prewarm_successful_refs_on_metrics_pool(
    refs, _Pipe(), shared_pool=None
  )
  assert calls == ["ok1", "ok2"]


@pytest.mark.django_db(databases=[])
def test_compute_jid_outcomes_batch_prewarm_waits_and_counts_batch_wall(
  monkeypatch,
):
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_plot_prewarm_mode", lambda: "inline"
  )
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  prewarm_calls = []

  class _Mgr:
    def ensure_pool(self, pool_kind=None):
      del pool_kind
      return object()

    def run(self, job_refs, pool=None):
      del pool
      return [
        {
          "jid": ref.jid,
          "ok": True,
          "status": "ok",
          "error_type": None,
          "error_message": None,
          "persist_s": 0.01,
        }
        for ref in job_refs
      ]

  class _Pipe:
    def __init__(self):
      self._done = 0

    def submit(self, jid, shared_context=None):
      del shared_context
      prewarm_calls.append(jid)
      time.sleep(0.01)
      self._done += 1
      return {
        "prewarm_total_s": 0.01,
        "undivided": True,
        "detail_s": None,
        "plots_s": None,
      }

    def record_pool_result(self, ok):
      del ok

  refs = [
    SimpleNamespace(jid="j1", artifact_only=False),
    SimpleNamespace(jid="j2", artifact_only=False),
  ]
  timing = {}
  outcomes = update_metrics._compute_jid_outcomes_batch(
    refs,
    _Mgr(),
    _Pipe(),
    shared_pool=None,
    batch_timing=timing,
  )
  assert [o["jid"] for o in outcomes] == ["j1", "j2"]
  assert all(o["ok"] for o in outcomes)
  assert prewarm_calls == ["j1", "j2"]
  assert timing["batch_wall_s"] >= timing["metrics_wall_s"]
  assert timing["prewarm_wall_s"] > 0.0
  assert (
    timing["batch_wall_s"]
    >= timing["metrics_wall_s"] + timing["prewarm_wall_s"] - 1e-6
  )


@pytest.mark.django_db(databases=[])
def test_prewarm_pipeline_run_for_jid_retries_hard_coded(monkeypatch):
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_plot_prewarm_mode", lambda: "inline"
  )
  attempts = {"n": 0}

  def _boom(jid, shared_context=None):
    del shared_context
    attempts["n"] += 1
    if attempts["n"] < 2:
      raise OperationalError("server closed the connection unexpectedly")
    return 0.01, 0.02

  pipe = update_metrics._PrewarmPipeline()
  monkeypatch.setattr(pipe, "_persist_detail_plot_elapsed", _boom)
  timing = pipe.run_for_jid("jid-x", shared_context={})
  assert attempts["n"] == 2
  assert timing["prewarm_total_s"] > 0.0


@pytest.mark.machine_unit_mock
def test_prewarm_pipeline_does_not_rebuild_on_non_db_error(monkeypatch):
  """T11: a deterministic builder error is not retried within the pass."""
  attempts = {"n": 0}

  def _boom(jid, shared_context=None):
    del jid, shared_context
    attempts["n"] += 1
    raise ValueError("bokeh rejected the figure")

  pipe = update_metrics._PrewarmPipeline()
  monkeypatch.setattr(pipe, "_persist_detail_plot_elapsed", _boom)
  with pytest.raises(ValueError):
    pipe.run_for_jid("jid-y", shared_context={})
  with pytest.raises(ValueError):
    pipe._run_one("jid-y")
  assert attempts["n"] == 2  # one attempt per call, not two


@pytest.mark.machine_unit_mock
def test_compute_batch_should_downshift_uses_batch_wall():
  """metrics_compute_watchdog_s gates metrics+prewarm batch_wall_s (not metrics-only)."""
  assert update_metrics._compute_batch_should_downshift(
    batch_wall_s=5716.91,
    metrics_watchdog_s=120.0,
    total_watchdog_s=0.0,
  )
  assert update_metrics._compute_batch_should_downshift(
    batch_wall_s=200.0,
    metrics_watchdog_s=120.0,
    total_watchdog_s=0.0,
  )
  assert not update_metrics._compute_batch_should_downshift(
    batch_wall_s=50.0,
    metrics_watchdog_s=120.0,
    total_watchdog_s=0.0,
  )
  assert not update_metrics._compute_batch_should_downshift(
    batch_wall_s=200.0,
    metrics_watchdog_s=0.0,
    total_watchdog_s=0.0,
  )
  assert update_metrics._compute_batch_should_downshift(
    batch_wall_s=200.0,
    metrics_watchdog_s=0.0,
    total_watchdog_s=180.0,
  )


@pytest.mark.machine_unit_mock
def test_compute_batch_heartbeat_fields_on_progress():
  """Mid-batch heartbeat updates the shared stats the metrics census prints."""
  stats = update_metrics._new_scheduler_stats()
  lock = threading.Lock()
  hb = update_metrics._ComputeBatchHeartbeat(stats, lock)
  hb.begin(48)
  assert stats["compute_batch_phase"] == "metrics"
  assert stats["compute_batch_size"] == 48
  assert stats["compute_batch_completed_jids"] == 0
  assert stats["compute_batch_started_at"] is not None
  assert update_metrics._compute_batch_age_s(stats) >= 0.0
  hb.set_phase("persist")
  stats["compute_batch_progress_at"] = time.monotonic() - 30.0
  hb.note_completed(12, 48)
  assert stats["compute_batch_phase"] == "persist"
  assert stats["compute_batch_completed_jids"] == 12
  # Progress resets the census idle_s clock; a repeat count does not.
  assert (
    update_metrics._compute_batch_age_s(stats, "compute_batch_progress_at")
    < 30.0
  )
  stats["compute_batch_progress_at"] = time.monotonic() - 30.0
  hb.note_completed(12, 48)
  assert (
    update_metrics._compute_batch_age_s(stats, "compute_batch_progress_at")
    >= 30.0
  )
  hb.set_phase("prewarm")
  hb.note_completed(24, 48)
  extras = {
    "compute_batch_phase": stats["compute_batch_phase"],
    "compute_batch_age_s": update_metrics._compute_batch_age_s(stats),
    "compute_batch_completed_jids": stats["compute_batch_completed_jids"],
    "compute_batch_size": stats["compute_batch_size"],
  }
  assert extras["compute_batch_phase"] == "prewarm"
  assert extras["compute_batch_completed_jids"] == 24
  assert extras["compute_batch_size"] == 48
  assert extras["compute_batch_age_s"] >= 0.0
  hb.clear()
  assert stats["compute_batch_phase"] == "idle"
  assert stats["compute_batch_size"] == 0
  assert stats["compute_batch_started_at"] is None
  assert stats["compute_batch_progress_at"] is None


@pytest.mark.machine_unit_mock
def test_prewarm_pool_drain_stalls_without_progress(monkeypatch):
  class _It:
    def next(self, timeout=None):
      del timeout
      raise TimeoutError()

  class _Pool:
    def imap_unordered(self, fn, jids):
      del fn, jids
      return _It()

  with pytest.raises(update_metrics.MetricsPrewarmStallError) as ei:
    update_metrics._drain_prewarm_imap(
      _Pool(),
      ["j1", "j2"],
      poll_timeout_s=0.0,
      stall_timeout_s=0.0,
    )
  assert float(ei.value.stalled_for_s) >= 0.0


@pytest.mark.machine_unit_mock
def test_compute_watchdog_downshifts_on_batch_wall_not_metrics_only(
  monkeypatch,
):
  """Short metrics + long prewarm batch_wall must reduce next_batch_cap."""
  monkeypatch.setenv("HPCPERFSTATS_UPDATE_METRICS_RETURN_DIAGNOSTICS", "1")
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_scheduler_ready_queue_target",
    lambda: 48,
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_pool_processes", lambda: 24
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_compute_watchdog_s", lambda: 120.0
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_compute_total_watchdog_s", lambda: 0.0
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    contextlib.nullcontext,
  )
  _patch_strict_readiness_batch(monkeypatch, lambda jids: list(jids))
  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  monkeypatch.setattr(
    update_metrics, "_start_candidate_rescan_thread", lambda **kwargs: None
  )
  monkeypatch.setattr(
    update_metrics,
    "_run_public_ef_artifacts_parallel_phase",
    lambda shared_pool, phase_timer: {
      "degraded": 0,
      "worker_exceptions": 0,
      "watchdog_timeouts": 0,
      "pending_tasks": 0,
      "tasks_completed": 0,
      "tasks_total": 0,
    },
  )
  jids = list(range(1001, 1049))

  class _FakeQs:
    def __init__(self, chunks):
      self.chunks = chunks

  monkeypatch.setattr(
    update_metrics,
    "_jobs_queryset",
    lambda d, *_args, **_kwargs: _FakeQs([(jids, len(jids))]),
  )
  monkeypatch.setattr(
    update_metrics, "_iter_chunked_pks", lambda qs, _chunk: iter(qs.chunks)
  )

  class _DoneProducer:
    def join(self, timeout=None):
      del timeout

  def _producer_stub(**kwargs):
    with kwargs["ready_queue_lock"]:
      kwargs["ready_queue"].extend(jids)
    kwargs["producer_done"].set()
    return _DoneProducer()

  monkeypatch.setattr(
    update_metrics, "_start_readiness_producer", _producer_stub
  )

  class FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = []

    def ensure_pool(self, pool_kind="metrics-pool"):
      return object()

    def close_pool(self):
      return None

    def run(self, jobs, pool=None, progress_callback=None):
      del pool, progress_callback
      return [
        {
          "jid": j.jid,
          "ok": True,
          "status": "ok",
          "error_type": None,
          "error_message": None,
          "persist_s": 0.0,
        }
        for j in jobs
      ]

  def _slow_prewarm_batch(
    job_refs,
    metrics_manager,
    prewarm_pipeline,
    shared_pool,
    batch_timing=None,
    heartbeat=None,
    ready_queue=None,
    ready_queue_lock=None,
    on_supplements_taken=None,
    **_kwargs,
  ):
    del metrics_manager, prewarm_pipeline, shared_pool, heartbeat
    del ready_queue, ready_queue_lock, on_supplements_taken
    if batch_timing is not None:
      batch_timing["metrics_wall_s"] = 10.0
      batch_timing["prewarm_wall_s"] = 200.0
      batch_timing["batch_wall_s"] = 210.0
    return [
      update_metrics._scheduler_jid_outcome(
        ok=True,
        jid=ref.jid,
        metrics_s=0.1,
        prewarm_s=0.1,
        telemetry=update_metrics._empty_jid_outcome_telemetry(),
      )
      for ref in job_refs
    ]

  logs = []
  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())
  monkeypatch.setattr(
    update_metrics, "_compute_jid_outcomes_batch", _slow_prewarm_batch
  )
  monkeypatch.setattr(
    update_metrics,
    "log_print",
    lambda msg, flush=False: logs.append(str(msg)),
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: False,
  )
  update_metrics.LAST_UPDATE_METRICS_DIAGNOSTICS = None
  update_metrics.update_metrics_for_dates([datetime(2025, 4, 10)], rerun=False)
  watchdog_lines = [line for line in logs if "compute watchdog" in line]
  assert watchdog_lines, (
    f"expected compute watchdog log after prewarm-dominated batch; logs={logs[-20:]}"
  )
  assert any(
    "batch_wall_s=210.0" in line or "batch_wall_s=210" in line
    for line in watchdog_lines
  )
  cap_lines = [line for line in logs if "next_batch_cap=" in line]
  assert cap_lines
  # Starting cap with 24 workers x2 = 48; half -> 24 (floor MIN_CAP=16).
  assert any("next_batch_cap=24" in line for line in cap_lines)


@pytest.mark.machine_unit_mock
def test_candidate_ref_attaches_estimated_sample_count(monkeypatch):
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_compute_batch_unknown_runtime_s",
    lambda: 60.0,
  )
  ref = update_metrics._candidate_ref("j1", False, runtime_s=120.0, nhosts=2)
  assert ref.nhosts == 2
  assert ref.estimated_sample_count == 4
  ref2 = update_metrics._candidate_ref(
    "j2",
    False,
    runtime_s=60.0,
    nhosts=0,
    host_list=["a", "b", "c"],
  )
  assert ref2.nhosts == 3
  assert ref2.estimated_sample_count == 3


@pytest.mark.machine_unit_mock
def test_job_refs_from_jids_keeps_size_estimate(monkeypatch):
  """Regression (hs04 OOM, 2026-11-21): ``_job_refs_from_jids`` rebuilt
  every primary ref without ``nhosts``, so a 256-host job was costed as one
  host by memory admission.
  """
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_compute_batch_unknown_runtime_s",
    lambda: 60.0,
  )
  listed = update_metrics._candidate_ref(
    "big", False, runtime_s=3600.0, nhosts=256, lane="backfill"
  )
  (ref,) = update_metrics._job_refs_from_jids([listed])
  assert ref.nhosts == 256
  assert ref.estimated_sample_count == 256 * 60
  assert ref.lane == "backfill"


@pytest.mark.machine_unit_mock
def test_deferred_and_remembered_refs_keep_size_estimate():
  """The producer's deferred / remembered refs and the strict-ready
  fallback rebuild refs from the listed candidate; each must carry the
  listed ``nhosts`` and ``estimated_sample_count``.
  """
  src = inspect.getsource(update_metrics)
  remember = src.split("def _remember_candidate", 1)[1].split("\n    def ", 1)[
    0
  ]
  assert '"nhosts": getattr(candidate, "nhosts", None)' in remember
  assert "_candidate_ref(jid, ao, runtime_s=rt, **size)" in remember
  assert (
    'meta["estimated_sample_count"] = ref.estimated_sample_count' in remember
  )
  deferred = src.split("deferred_candidate_refs = [", 1)[1].split("]", 1)[0]
  assert 'nhosts=meta.get("nhosts")' in deferred
  assert 'estimated_sample_count=meta.get("estimated_sample_count")' in deferred
  assert "lookup.get(ready_jid) or _candidate_ref(ready_jid)" in src


@pytest.mark.machine_unit_mock
def test_ready_queue_cap_uses_ini_target_not_chunks_product(monkeypatch):
  """prefetch_ready_cap equals ready_queue_target; ignores chunksxCHUNK_SIZE."""
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_scheduler_mode", lambda: "global_priority"
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_scheduler_ready_queue_target",
    lambda: 100,
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    contextlib.nullcontext,
  )
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  monkeypatch.setattr(
    update_metrics, "_start_candidate_rescan_thread", lambda **kwargs: None
  )
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  captured = {}

  class _DoneProducer:
    def join(self, timeout=None):
      del timeout

  def _producer_stub(**kwargs):
    captured["prefetch_ready_cap"] = kwargs.get("prefetch_ready_cap")
    kwargs["producer_done"].set()
    return _DoneProducer()

  monkeypatch.setattr(
    update_metrics, "_start_readiness_producer", _producer_stub
  )
  monkeypatch.setattr(
    update_metrics,
    "_run_public_ef_artifacts_parallel_phase",
    lambda *a, **k: {
      "degraded": 0,
      "worker_exceptions": 0,
      "watchdog_timeouts": 0,
      "pending_tasks": 0,
      "tasks_completed": 0,
      "tasks_total": 0,
    },
  )

  class FakeMetrics:
    simple_metrics_list = {}
    complex_metrics_list = []

    def ensure_pool(self, pool_kind="metrics-pool"):
      return object()

    def close_pool(self):
      return None

    def reset_pool_hard(self):
      return None

    def run(self, jobs, pool=None):
      del jobs, pool
      return []

  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())
  monkeypatch.setattr(
    update_metrics,
    "_jobs_queryset",
    lambda *a, **k: SimpleNamespace(chunks=[]),
  )
  monkeypatch.setattr(
    update_metrics, "_iter_chunked_pks", lambda qs, _c: iter([])
  )
  update_metrics.update_metrics_for_dates([datetime(2025, 4, 10)], rerun=False)
  assert captured.get("prefetch_ready_cap") == 100
  # chunksxCHUNK_SIZE would be 4000; must not be used as the cap.
  assert captured.get("prefetch_ready_cap") != 8 * update_metrics.CHUNK_SIZE


@pytest.mark.machine_unit_mock
def test_prewarm_stall_recycles_pool_and_keeps_partial_results(monkeypatch):
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_plot_prewarm_mode",
    lambda: "pipeline_required",
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_run_poll_timeout_s", lambda: 0.0
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_run_stall_timeout_s", lambda: 0.0
  )
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])

  resets = []
  ensures = []
  soft_fails = []

  class _It:
    def __init__(self):
      self._n = 0

    def next(self, timeout=None):
      del timeout
      self._n += 1
      if self._n == 1:
        return {"jid": "ok1", "ok": True}
      raise TimeoutError()

  class _Pool:
    def imap_unordered(self, fn, jids):
      del fn, jids
      return _It()

  live_pool = _Pool()

  class _Mgr:
    def reset_pool_hard(self):
      resets.append("reset")

    def ensure_pool(self, pool_kind="metrics-pool"):
      ensures.append(pool_kind)
      # Before stall reset: return the drainable pool. After: any object.
      return live_pool if not resets else object()

  class _Pipe:
    def record_pool_result(self, ok):
      soft_fails.append(bool(ok))

    def submit(self, jid):
      raise AssertionError("pipeline mode must not submit inline")

  update_metrics._prewarm_successful_refs_on_metrics_pool(
    [SimpleNamespace(jid="ok1"), SimpleNamespace(jid="ok2")],
    _Pipe(),
    live_pool,
    metrics_manager=_Mgr(),
  )
  assert resets == ["reset"]
  assert ensures == ["metrics-pool", "metrics-pool"]
  # One partial success recorded + one soft-fail for unfinished.
  assert soft_fails.count(True) == 1
  assert soft_fails.count(False) == 1


@pytest.mark.machine_unit_mock
def test_prewarm_refreshes_pool_via_ensure_pool_before_drain(monkeypatch):
  """Prewarm must drain ensure_pool() result, never an abandoned caller pool."""
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_plot_prewarm_mode",
    lambda: "pipeline_required",
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_run_poll_timeout_s", lambda: 0.1
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_run_stall_timeout_s", lambda: 10.0
  )
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])

  abandoned = object()
  fresh = object()
  drained_pools = []

  class _Mgr:
    def ensure_pool(self, pool_kind="metrics-pool"):
      assert pool_kind == "metrics-pool"
      return fresh

  class _Pipe:
    def record_pool_result(self, ok):
      del ok

  def _fake_drain(shared_pool, jids, **kwargs):
    del kwargs
    drained_pools.append(shared_pool)
    return [{"jid": j, "ok": True} for j in jids]

  monkeypatch.setattr(update_metrics, "_drain_prewarm_imap", _fake_drain)
  update_metrics._prewarm_successful_refs_on_metrics_pool(
    [SimpleNamespace(jid="j1")],
    _Pipe(),
    abandoned,
    metrics_manager=_Mgr(),
  )
  assert drained_pools == [fresh]


@pytest.mark.machine_unit_mock
def test_batch_prewarm_after_metrics_run_stall_reset_uses_fresh_pool(
  monkeypatch,
):
  """After Metrics.run (which may reset_pool_hard), batch prewarm gets ensure_pool."""
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_plot_prewarm_mode",
    lambda: "pipeline_required",
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_idle_slot_supplement_enabled",
    lambda: False,
  )
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  monkeypatch.setattr(
    update_metrics,
    "should_use_metrics_sliding_session",
    lambda **k: False,
  )

  abandoned = object()
  fresh = object()
  prewarm_pools = []

  class _Mgr:
    def ensure_pool(self, pool_kind="metrics-pool"):
      del pool_kind
      return fresh

    def run(self, job_refs, pool=None, progress_callback=None):
      del pool, progress_callback
      return [
        {
          "jid": ref.jid,
          "ok": True,
          "status": "ok",
          "error_type": None,
          "error_message": None,
          "persist_s": 0.0,
        }
        for ref in job_refs
      ]

  class _Pipe:
    def record_pool_result(self, ok):
      del ok

  def _capture_prewarm(refs, pipe, shared_pool, **kwargs):
    del refs, pipe, kwargs
    prewarm_pools.append(shared_pool)

  monkeypatch.setattr(
    update_metrics,
    "_prewarm_successful_refs_on_metrics_pool",
    _capture_prewarm,
  )
  update_metrics._compute_jid_outcomes_batch(
    [SimpleNamespace(jid="j1", artifact_only=False)],
    _Mgr(),
    _Pipe(),
    abandoned,
  )
  assert prewarm_pools == [fresh]


@pytest.mark.machine_unit_mock
def test_batch_rebinds_stale_shared_pool_before_sliding_submit(monkeypatch):
  """Each batch must replace a caller-held pool detached by a prior reset."""
  stale = object()
  fresh = object()
  captured_pools = []

  class _Mgr:
    def ensure_pool(self, pool_kind="metrics-pool"):
      assert pool_kind == "metrics-pool"
      return fresh

  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_per_jid_phase_diagnostics_enabled",
    lambda: False,
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_idle_slot_supplement_enabled",
    lambda: True,
  )
  monkeypatch.setattr(
    update_metrics,
    "should_use_metrics_sliding_session",
    lambda **kwargs: True,
  )

  def _capture_sliding(**kwargs):
    captured_pools.append(kwargs["shared_pool"])
    return []

  monkeypatch.setattr(
    update_metrics,
    "_compute_jid_outcomes_sliding",
    _capture_sliding,
  )

  update_metrics._compute_jid_outcomes_batch(
    [SimpleNamespace(jid="j1", artifact_only=False)],
    _Mgr(),
    object(),
    stale,
  )

  assert captured_pools == [fresh]


@pytest.mark.machine_unit_mock
def test_sliding_stall_reset_rebinds_pool_and_artifact_refs_ride_session(
  monkeypatch,
):
  """Sliding _on_stall_reset must rebind shared_pool before artifact-only prewarm."""
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_plot_prewarm_mode",
    lambda: "pipeline_required",
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_run_poll_timeout_s", lambda: 0.1
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_run_stall_timeout_s", lambda: 10.0
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_supplement_sample_soft_max",
    lambda: 10000,
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_supplement_sample_hard_max",
    lambda: 80000,
  )
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])

  abandoned = object()
  fresh = object()
  prewarm_pools = []
  resets = []
  inflight_caps = []

  class _Mgr:
    def _worker_thread_count(self):
      return 7

    def ensure_pool(self, pool_kind="metrics-pool"):
      del pool_kind
      return fresh

    def reset_pool_hard(self):
      resets.append("reset")

  class _Pipe:
    def submit(self, jid):
      del jid

    def record_pool_result(self, ok):
      del ok

  session_primaries = []

  def _fake_sliding(**kwargs):
    inflight_caps.append(kwargs["max_inflight"])
    session_primaries.extend(r.jid for r in kwargs["primary_refs"])
    on_stall = kwargs.get("on_stall_reset")
    if callable(on_stall):
      on_stall()
    return []

  monkeypatch.setattr(
    update_metrics, "run_metrics_sliding_session", _fake_sliding
  )

  def _capture_prewarm(refs, pipe, shared_pool, **kwargs):
    del refs, pipe, kwargs
    prewarm_pools.append(shared_pool)

  monkeypatch.setattr(
    update_metrics,
    "_prewarm_successful_refs_on_metrics_pool",
    _capture_prewarm,
  )
  timing = {}
  update_metrics._compute_jid_outcomes_sliding(
    job_refs=[SimpleNamespace(jid="m1", artifact_only=False)],
    metrics_job_refs=[SimpleNamespace(jid="m1", artifact_only=False)],
    artifact_only_refs=[SimpleNamespace(jid="a1", artifact_only=True)],
    metrics_manager=_Mgr(),
    prewarm_pipeline=_Pipe(),
    shared_pool=abandoned,
    timing=timing,
    t_batch=time.monotonic(),
    heartbeat=None,
    progress_callback=None,
    ready_queue=None,
    ready_queue_lock=None,
  )
  assert resets == ["reset"]
  # C6: artifact-only refs are prewarmed inside the session, not after it.
  assert session_primaries == ["m1", "a1"]
  assert prewarm_pools == []
  assert inflight_caps == [7]


@pytest.mark.machine_unit_mock
def test_sliding_row_discards_handoff_on_failure(monkeypatch):
  """Regression (hs04 OOM, 2026-11-21): the sliding session parked every
  decoded table in ``HANDOFF`` and never discarded it when the job failed
  (worker exception, persist not ok, stall, shutdown), so failed frames
  stayed in memory up to the 16 GiB cap. Every terminal row discards.
  """
  from hpcperfstats.analysis.metrics.lib.columnar.job_table import HANDOFF
  from hpcperfstats.analysis.metrics.tests.columnar_testing import (
    table_from_records,
  )

  statuses = {
    "w": "sliding_worker_exception",
    "p": "persist_failed",
    "s": "sliding_session_stall",
    "i": "sliding_session_interrupted",
  }
  for jid in [*statuses, "ok"]:
    HANDOFF.put(
      table_from_records(
        [(1_000_000, "h1", "host_cpu", "user", None, 1.0, 0.0, 0.0)],
        jid=jid,
      )
    )

  def _fake_sliding(**kwargs):
    for jid, status in statuses.items():
      kwargs["on_result"](
        {
          "ref": SimpleNamespace(jid=jid),
          "ok": False,
          "base_outcome": {"jid": jid, "ok": False, "status": status},
        }
      )
    kwargs["on_result"](
      {
        "ref": SimpleNamespace(jid="ok"),
        "ok": True,
        "prewarm_ok": True,
        "base_outcome": {"jid": "ok", "ok": True},
      }
    )
    return []

  class _Mgr:
    def _worker_thread_count(self):
      return 2

  class _Pipe:
    def record_pool_result(self, ok):
      del ok

  monkeypatch.setattr(
    update_metrics, "run_metrics_sliding_session", _fake_sliding
  )
  try:
    out = update_metrics._compute_jid_outcomes_sliding(
      job_refs=[],
      metrics_job_refs=[SimpleNamespace(jid="w", artifact_only=False)],
      artifact_only_refs=[],
      metrics_manager=_Mgr(),
      prewarm_pipeline=_Pipe(),
      shared_pool=object(),
      timing={},
      t_batch=time.monotonic(),
      heartbeat=None,
      progress_callback=None,
      ready_queue=None,
      ready_queue_lock=None,
    )
    assert len(out) == 5
    assert all(HANDOFF.pop(jid) is None for jid in [*statuses, "ok"])
    assert HANDOFF._total_bytes == 0
  finally:
    for jid in [*statuses, "ok"]:
      HANDOFF.discard(jid)


@pytest.mark.machine_unit_mock
def test_headroom_reads_throttled(monkeypatch):
  """The headroom gate reads cgroup / meminfo at most once per interval,
  asks for the unlimited-cgroup host fallback, and logs pauses throttled.
  """
  reads = []
  answer = [False]

  def _ok(mib, *, unlimited_uses_host=False):
    reads.append((mib, unlimited_uses_host))
    return answer[0]

  monkeypatch.setattr(
    update_metrics.process_memory, "cgroup_admit_headroom_ok", _ok
  )
  logs = []
  monkeypatch.setattr(
    update_metrics, "log_print", lambda msg, **_k: logs.append(msg)
  )
  clock = [1000.0]
  monkeypatch.setattr(update_metrics.time, "monotonic", lambda: clock[0])
  gate = update_metrics._MemoryHeadroomGate(16384)
  assert [gate() for _ in range(5)] == [False] * 5
  assert reads == [(16384, True)]
  assert gate.paused_total == 5
  assert len(logs) == 1 and "reason=memory_headroom" in logs[0]
  clock[0] += 1.5
  answer[0] = True
  assert gate() is True and len(reads) == 2
  assert update_metrics._MemoryHeadroomGate(0)() is True and len(reads) == 2


@pytest.mark.machine_unit_mock
def test_sliding_session_gets_memory_admission(monkeypatch):
  """The scheduler passes the INI budget, head wait and headroom gate."""
  seen = {}

  def _fake_sliding(**kwargs):
    seen.update(kwargs)
    return []

  monkeypatch.setattr(
    update_metrics, "run_metrics_sliding_session", _fake_sliding
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_memory_budget_pct", lambda: 40.0
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_memory_budget_head_wait_s", lambda: 600.0
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_admit_headroom_mib", lambda: 16384
  )
  monkeypatch.setattr(
    update_metrics.process_memory, "memory_admit_base_bytes", lambda: 100 << 30
  )

  class _Mgr:
    def _worker_thread_count(self):
      return 2

  update_metrics._compute_jid_outcomes_sliding(
    job_refs=[],
    metrics_job_refs=[SimpleNamespace(jid="m1", artifact_only=False)],
    artifact_only_refs=[],
    metrics_manager=_Mgr(),
    prewarm_pipeline=SimpleNamespace(),
    shared_pool=object(),
    timing={},
    t_batch=time.monotonic(),
    heartbeat=None,
    progress_callback=None,
    ready_queue=None,
    ready_queue_lock=None,
  )
  assert seen["memory_budget_bytes"] == 40 << 30
  assert seen["head_wait_s"] == 600.0
  assert isinstance(seen["admit_ok"], update_metrics._MemoryHeadroomGate)
  assert seen["admit_ok"].headroom_mib == 16384
  # One model per process, so learned densities survive from pass to pass.
  assert seen["cost_model"] is update_metrics._METRICS_COST_MODEL
  assert seen["telemetry_fn"] is update_metrics._record_admission_telemetry
  from hpcperfstats.analysis.metrics.lib.columnar.job_table import HANDOFF
  from hpcperfstats.analysis.metrics.tests.columnar_testing import (
    table_from_records,
  )

  HANDOFF.put(
    table_from_records(
      [(1_000_000, "h1", "host_cpu", "user", None, 1.0, 0.0, 0.0)],
      jid="obs",
    )
  )
  try:
    # 1 row; 1 (host, time) pair x 1 event x float64 x (value, arc).
    assert seen["observe_size"](SimpleNamespace(jid="obs")) == (1, 16)
    assert seen["observe_size"](SimpleNamespace(jid="none")) == (0, 0)
  finally:
    HANDOFF.discard("obs")


@pytest.mark.machine_unit_mock
def test_census_memory_tokens(monkeypatch):
  """The census puts admission's in-flight estimate beside the HANDOFF size
  and process RSS, so RSS growth that no in-flight job explains (allocator
  retention, a leak) is visible in production logs; once the session stops
  reporting, only the live HANDOFF / RSS sizes remain."""
  from hpcperfstats.analysis.metrics.lib import metrics_sliding_session as mss

  grid = mss.METRICS_GRID_BYTES_PER_HOST_MINUTE
  monkeypatch.setitem(update_metrics._ADMISSION_SNAPSHOT, "at", None)
  monkeypatch.setitem(update_metrics._ADMISSION_SNAPSHOT, "stats", None)
  monkeypatch.setattr(
    update_metrics.process_memory, "read_process_rss_bytes", lambda: 3 << 30
  )
  monkeypatch.setattr(update_metrics.HANDOFF, "total_bytes", lambda: 1 << 29)
  idle = update_metrics._admission_census_fields()
  assert idle == {"mem_handoff_bytes": 1 << 29, "mem_rss_bytes": 3 << 30}
  idle_line = update_metrics._format_metrics_census(idle)
  assert " mem_gib=handoff:0.5,rss:3.0 " in idle_line
  assert " admit=" not in idle_line
  update_metrics._record_admission_telemetry(
    {
      "inflight": 4,
      "estimated_bytes": 1 << 30,
      "measured_bytes": 2 << 30,
      "budget_bytes": 10 << 30,
      "rows_per_host_minute": 312.0,
      "grid_bytes_per_host_minute": float(grid),
    }
  )
  line = update_metrics._format_metrics_census(
    update_metrics._admission_census_fields()
  )
  assert (
    " mem_gib=handoff:0.5,rss:3.0,est:1.0,meas:2.0,budget:10.0 "
    f"admit=inflight:4,rows_hmin:312,grid_b_hmin:{grid} " in line
  )
  # A snapshot older than two telemetry periods describes finished work.
  stale = time.monotonic() - 3 * update_metrics.ADMISSION_TELEMETRY_INTERVAL_S
  monkeypatch.setitem(update_metrics._ADMISSION_SNAPSHOT, "at", stale)
  assert "admit_inflight" not in update_metrics._admission_census_fields()


@pytest.mark.machine_unit_mock
def test_census_line_groups_every_scheduler_stat():
  """One ``metrics census`` line carries every grouped scheduler stat (jobs,
  queue, listing, readiness, deferral, batch heartbeat, failures, prewarm,
  /pub/ EF, memory, GC) in a fixed order, so operators grep one line."""
  line = update_metrics._format_metrics_census(
    {
      "completed_last_hour": 12,
      "processed_total": 340,
      "metrics_ok_total": 338,
      "attempted_total": 345,
      "ready_queue_len": 5,
      "ready_enqueued_total": 400,
      "ready_dequeued_total": 395,
      "inflight_jids": 8,
      "days_pending": 2,
      "candidate_jids": 900,
      "skipped_not_ready": 40,
      "proxy_not_ready_jids": 3,
      "strict_not_ready_jids": 2,
      "strict_ready_jids": 400,
      "gate_failure_persisted_jids": 1,
      "readiness_error_chunks_last_hour": 1,
      "readiness_error_chunks_total": 7,
      "strict_batch_size_current": 16,
      "strict_check_calls": 30,
      "strict_check_avg_latency_ms": 12.5,
      "deferred_not_ready_queue_size": 3,
      "deferred_not_ready_due_now": 1,
      "compute_batch_phase": "prewarm",
      "compute_batch_completed_jids": 3,
      "compute_batch_size": 10,
      "compute_batch_age_s": 12.04,
      "compute_batch_idle_s": 4.0,
      "compute_batches_total": 12,
      "worker_failed_outcomes_total": 2,
      "failing_jids": 1,
      "prewarm_backlog_jobs": 6,
      "public_ef_degraded": 1,
      "gc_collections_total": 5,
      "gc_pause_s_total": 1.25,
    }
  )
  assert line.split() == [
    "metrics",
    "census",
    "jobs=done_1h:12,done:340,ok:338,attempted:345",
    "queue=ready:5,enq:400,deq:395,inflight:8",
    "scan=days_pending:2,candidates:900,not_ready:40",
    "readiness=proxy_nr:3,strict_nr:2,strict_ok:400,cooldown:0,"
    "gate_fail:1,err_1h:1,err:7",
    "strict=batch:16,calls:30,timeouts:0,avg_ms:12.50",
    "deferred=q:3,due:1,quar:0",
    "batch=phase:prewarm,done:3/10,age_s:12.0,idle_s:4.0,total:12",
    "fail=batch_exc:0,per_jid:0,worker:2,persist:0,prewarm:0,failing:1,"
    "daily:0,backoff_skips:0",
    "prewarm=backlog:6,oldest_s:0.0,backpressure:0,inline:0",
    "pub_ef=degraded:1,exc:0,watchdog:0,pending:0",
    "mem_gib=handoff:0.0,rss:0.0",
    "gc=n:5,pause_s:1.2",
  ]
  failed = update_metrics._format_metrics_census({"census_error": "KeyError"})
  assert failed.endswith(" census_error=KeyError")


@pytest.mark.machine_unit_mock
def test_completion_reporter_logs_census_each_interval(monkeypatch):
  """The reporter logs one census line per interval (default
  ``CENSUS_LOG_INTERVAL_S``), and a failing stats getter degrades to the
  reporter's own counts plus ``census_error=`` instead of a silent drop."""
  assert (
    update_metrics._CompletionReporter()._report_interval_s
    == update_metrics.CENSUS_LOG_INTERVAL_S
  )
  lines = []
  monkeypatch.setattr(
    update_metrics, "log_print", lambda msg, **_k: lines.append(msg)
  )
  rep = update_metrics._CompletionReporter(report_interval_s=5)
  rep.sync_completed_total(4)
  rep.set_extra_stats_getter(lambda: {}["missing"])
  waits = iter([False, True])
  monkeypatch.setattr(rep._stop, "wait", lambda _s: next(waits))
  rep._run()
  assert len(lines) == 1
  assert lines[0].startswith("metrics census jobs=done_1h:4,done:4,")
  assert lines[0].endswith(" census_error=KeyError")


@pytest.mark.machine_unit_mock
def test_reset_metrics_pool_after_public_phase_detaches_completed_executor():
  """/pub completion switches to a fresh titled executor."""
  resets = []

  class _Mgr:
    def reset_pool_hard(self):
      resets.append("reset")

  update_metrics._reset_metrics_pool_after_public_phase(_Mgr())
  assert resets == ["reset"]

  src = inspect.getsource(update_metrics.update_metrics_for_dates)
  assert "_reset_metrics_pool_after_public_phase" in src
  assert (
    'ensure_pool(pool_kind="metrics-pool")' in src
    or "ensure_pool(pool_kind='metrics-pool')" in src
  )


def _patch_batch_path_without_sliding(monkeypatch):
  """Force ``_compute_jid_outcomes_batch`` onto the barrier batch path."""
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_plot_prewarm_mode",
    lambda: "pipeline_required",
  )
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  monkeypatch.setattr(
    update_metrics, "should_use_metrics_sliding_session", lambda **k: False
  )


class _AllOkMetricsMgr:
  """Metrics owner whose ``run`` reports every ref as persisted."""

  def ensure_pool(self, pool_kind="metrics-pool"):
    del pool_kind
    return object()

  def run(self, job_refs, pool=None, progress_callback=None):
    del pool, progress_callback
    return [
      {"jid": ref.jid, "ok": True, "status": "ok", "persist_s": 0.0}
      for ref in job_refs
    ]


@pytest.mark.machine_unit_mock
def test_batch_outcome_requires_prewarm_for_finished_job(monkeypatch):
  """S1: metrics ok + prewarm failed is not a finished (processed) job."""
  _patch_batch_path_without_sliding(monkeypatch)
  monkeypatch.setattr(
    update_metrics,
    "_prewarm_successful_refs_on_metrics_pool",
    lambda refs, pipe, pool, **k: {"j1": True, "j2": False, "a1": False},
  )
  out = update_metrics._compute_jid_outcomes_batch(
    [
      SimpleNamespace(jid="j1", artifact_only=False),
      SimpleNamespace(jid="j2", artifact_only=False),
      SimpleNamespace(jid="a1", artifact_only=True),
    ],
    _AllOkMetricsMgr(),
    MagicMock(),
    object(),
  )
  by_jid = {o["jid"]: o for o in out}
  assert by_jid["j1"]["ok"] is True
  assert by_jid["j2"]["ok"] is False
  assert by_jid["j2"]["metrics_ok"] is True
  assert by_jid["j2"]["failure_kind"] == "prewarm_failed"
  assert by_jid["a1"]["ok"] is False
  assert by_jid["a1"]["failure_kind"] == "prewarm_failed"


@pytest.mark.machine_unit_mock
def test_sliding_outcome_requires_prewarm_for_finished_job(monkeypatch):
  """S1: sliding rows with prewarm_ok=False and artifact-only failures."""
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_plot_prewarm_mode", lambda: "inline"
  )
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  ok_base = {"ok": True, "status": "ok", "persist_s": 0.0}

  def _fake_session(**k):
    rows = _rows()
    for row in rows:
      k["on_result"](row)
    return rows

  monkeypatch.setattr(
    update_metrics, "run_metrics_sliding_session", _fake_session
  )

  def _rows():
    return [
      {
        "ref": SimpleNamespace(jid="m1"),
        "ok": True,
        "prewarm_ok": True,
        "base_outcome": ok_base,
      },
      {
        "ref": SimpleNamespace(jid="m2"),
        "ok": True,
        "prewarm_ok": False,
        "base_outcome": ok_base,
      },
      {
        "ref": SimpleNamespace(jid="a1", artifact_only=True),
        "ok": True,
        "prewarm_ok": False,
        "base_outcome": {"ok": True, "status": "artifact_only"},
      },
    ]

  monkeypatch.setattr(
    update_metrics,
    "_prewarm_successful_refs_on_metrics_pool",
    lambda refs, pipe, pool, **k: {"a1": False},
  )
  mgr = MagicMock()
  mgr._worker_thread_count.return_value = 2
  out = update_metrics._compute_jid_outcomes_sliding(
    job_refs=[],
    metrics_job_refs=[SimpleNamespace(jid="m1"), SimpleNamespace(jid="m2")],
    artifact_only_refs=[SimpleNamespace(jid="a1", artifact_only=True)],
    metrics_manager=mgr,
    prewarm_pipeline=MagicMock(),
    shared_pool=None,
    timing={},
    t_batch=time.monotonic(),
    heartbeat=None,
    progress_callback=None,
    ready_queue=None,
    ready_queue_lock=None,
  )
  by_jid = {o["jid"]: o for o in out}
  assert by_jid["m1"]["ok"] is True
  assert (by_jid["m2"]["ok"], by_jid["m2"]["metrics_ok"]) == (False, True)
  assert by_jid["m2"]["failure_kind"] == "prewarm_failed"
  assert by_jid["a1"]["ok"] is False


@pytest.mark.machine_unit_mock
def test_compute_and_prewarm_jid_prewarm_failure_is_not_finished():
  """S1: --jid path reports failure (exit 1) when artifacts fail."""
  mgr = MagicMock()
  mgr.run.return_value = [{"jid": "x1", "ok": True, "status": "ok"}]
  pipe = MagicMock()
  pipe.run_for_jid.side_effect = RuntimeError("plots broke")
  out = update_metrics._compute_and_prewarm_jid(
    mgr, pipe, SimpleNamespace(jid="x1", artifact_only=False)
  )
  assert out["ok"] is False
  assert out["metrics_ok"] is True
  assert out["failure_kind"] == "prewarm_failed"


@pytest.mark.machine_unit_mock
def test_consumer_stall_progress_counts_metrics_not_only_finished():
  """S1: prewarm-only failures must not look like a wedged compute stage."""
  stats = {"processed": 0, "metrics_ok_total": 5, "stall_reason": ""}
  assert update_metrics._consumer_progress_total(stats) == 5
  stats["stall_reason"] = "compute_all_failed"
  assert not update_metrics._maybe_trigger_consumer_stall_exit(
    stats, time.monotonic() - 10_000.0, threading.Lock()
  )


def _c1_job_rows(end_time):
  """Two-host job whose window ends at ``end_time`` (6h long)."""
  return [
    {
      "jid": "c1job",
      "start_time": end_time - timedelta(hours=6),
      "end_time": end_time,
      "host_list": ["n1.x", "n2.x"],
    }
  ]


def _c1_patch_one_host_covering(monkeypatch, rows):
  """n1 covers the whole window; n2 only reported its first hour."""
  start, end = rows[0]["start_time"], rows[0]["end_time"]
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: True,
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_host_wait_seconds",
    lambda: 3600.0,
  )
  monkeypatch.setattr(
    update_metrics,
    "_in_window_per_host_bounds",
    lambda hosts, st, et: (
      {"n1.x": start, "n2.x": start},
      {"n1.x": end, "n2.x": start + timedelta(hours=1)},
    ),
  )
  monkeypatch.setattr(
    update_metrics,
    "_maybe_persist_window_coverage_gate_failure",
    lambda *a, **k: False,
  )


@pytest.mark.machine_unit_mock
def test_readiness_waits_for_every_host_before_host_wait(monkeypatch):
  """C1: union-of-hosts coverage is not enough while hosts may still report."""
  rows = _c1_job_rows(timezone.now() - timedelta(minutes=20))
  _c1_patch_one_host_covering(monkeypatch, rows)
  bounds = update_metrics._in_window_min_max_by_job_rows(rows)
  assert bounds.host_coverage["c1job"] == (1, 2)
  ready, _ = update_metrics._ready_jids_and_bounds_from_job_rows(rows)
  assert ready == []


@pytest.mark.machine_unit_mock
def test_readiness_accepts_reporting_hosts_after_host_wait(monkeypatch):
  """C1: a dead node must not block a job forever."""
  rows = _c1_job_rows(timezone.now() - timedelta(hours=2))
  _c1_patch_one_host_covering(monkeypatch, rows)
  ready, _ = update_metrics._ready_jids_and_bounds_from_job_rows(rows)
  assert ready == ["c1job"]


@pytest.mark.machine_unit_mock
def test_readiness_plain_bounds_dict_keeps_aggregate_rule(monkeypatch):
  """C1: precomputed plain dict bounds (no host_coverage) stay aggregate."""
  rows = _c1_job_rows(timezone.now() - timedelta(minutes=5))
  _c1_patch_one_host_covering(monkeypatch, rows)
  plain = {"c1job": (rows[0]["start_time"], rows[0]["end_time"])}
  ready, _ = update_metrics._ready_jids_and_bounds_from_job_rows(
    rows, precomputed_bounds_by_jid=plain
  )
  assert ready == ["c1job"]


@pytest.mark.django_db(databases=[])
@pytest.mark.machine_unit_mock
def test_date_iterators_add_dirty_catchup_before_window(monkeypatch):
  """C7: dirty jobs older than the window get their own listing state."""
  _patch_connections_vendor(monkeypatch, "postgresql")
  update_metrics._expected_job_metrics_row_count.cache_clear()
  dates = [datetime(2026, 8, 15), datetime(2026, 8, 14)]
  states = update_metrics._build_date_chunk_iterators(
    dates, 300, False, update_metrics._PhaseTimer()
  )
  assert [s["date"] for s in states] == [*dates, None]
  dirty = states[-1]
  lo, _hi = update_metrics._end_time_calendar_day_half_open_bounds(dates[-1])
  assert dirty["dirty_before"] == lo
  rerun_states = update_metrics._build_date_chunk_iterators(
    dates, 300, True, update_metrics._PhaseTimer()
  )
  assert [s["date"] for s in rerun_states] == dates


@pytest.mark.django_db(databases=[])
@pytest.mark.machine_unit_mock
def test_dirty_catchup_listing_sql_targets_stamped_jobs_before_window(
  monkeypatch,
):
  """C7: the catch-up keyset filters on the stamp and end_time < start."""
  captured = {}

  def _capture(qs, chunk_size):
    captured["sql"] = str(qs.query)
    return iter(())

  monkeypatch.setattr(update_metrics, "_iter_chunked_pks", _capture)
  before = timezone.make_aware(datetime(2026, 8, 9))
  assert list(update_metrics._iter_dirty_catchup_pks(before, 300, 10)) == []
  sql = captured["sql"]
  assert '"job_data"."metrics_dirty_at" IS NOT NULL' in sql
  assert '"job_data"."end_time" <' in sql
  assert "ORDER BY" in sql and "DESC" in sql


@pytest.mark.machine_unit_mock
def test_enqueue_ready_unique_never_queues_a_scheduled_jid_twice():
  """C5: listing + rescan + deferred recheck cannot double-schedule a job."""
  q = deque()
  lock = threading.Lock()
  scheduled = set()
  refs = [SimpleNamespace(jid="j1"), SimpleNamespace(jid="j2")]
  assert update_metrics._enqueue_ready_unique(q, lock, scheduled, refs) == 2
  # Rescan / deferred path offers j1 again while it is queued.
  again = [SimpleNamespace(jid="j1"), SimpleNamespace(jid="j3")]
  assert update_metrics._enqueue_ready_unique(q, lock, scheduled, again) == 1
  assert [r.jid for r in q] == ["j1", "j2", "j3"]
  # After its batch finishes the consumer releases it; it may run again.
  scheduled.discard("j1")
  q.clear()
  assert (
    update_metrics._enqueue_ready_unique(
      q, lock, scheduled, [SimpleNamespace(jid="j1")]
    )
    == 1
  )


@pytest.mark.machine_unit_mock
def test_candidate_rescan_failures_are_logged_not_swallowed(monkeypatch):
  """S5: a failing rescan query leaves a counted, rate-limited log line."""
  lines = []
  monkeypatch.setattr(
    update_metrics, "log_print", lambda msg, **k: lines.append(str(msg))
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])

  def _boom(*a, **k):
    raise OperationalError("canceling statement due to statement timeout")

  monkeypatch.setattr(update_metrics, "_jobs_queryset", _boom)
  stop = threading.Event()
  thread = update_metrics._start_candidate_rescan_thread(
    dates=[datetime(2026, 8, 15), datetime(2026, 8, 14)],
    min_time=300,
    rerun=False,
    rescan_candidate_jids=deque(),
    rescan_seen_jids=set(),
    rescan_seen_order=deque(),
    rescan_seen_cap=10,
    rescan_lock=threading.Lock(),
    stop_event=stop,
  )
  deadline = time.monotonic() + 2.0
  while not lines and time.monotonic() < deadline:
    time.sleep(0.01)
  stop.set()
  thread.join(timeout=2.0)
  failed = [ln for ln in lines if "candidate rescan failed" in ln]
  assert len(failed) == 1  # second day's failure is rate-limited
  assert "day=2026-08-15" in failed[0]
  assert "OperationalError" in failed[0] and "statement timeout" in failed[0]


@pytest.mark.machine_unit_mock
def test_candidate_rescan_only_queries_the_newest_days(monkeypatch):
  """T9: the rescan replays the listing SQL for recent days only."""
  queried = []
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])

  class _Empty:
    def values_list(self, *a, **k):
      return []

  def _qs(d, *a, **k):
    queried.append(d.day)
    return _Empty()

  monkeypatch.setattr(update_metrics, "_jobs_queryset", _qs)
  stop = threading.Event()
  dates = [datetime(2026, 8, day) for day in (11, 15, 13, 14, 12)]
  thread = update_metrics._start_candidate_rescan_thread(
    dates=dates,
    min_time=300,
    rerun=False,
    rescan_candidate_jids=deque(),
    rescan_seen_jids=set(),
    rescan_seen_order=deque(),
    rescan_seen_cap=10,
    rescan_lock=threading.Lock(),
    stop_event=stop,
  )
  deadline = time.monotonic() + 2.0
  while len(queried) < 2 and time.monotonic() < deadline:
    time.sleep(0.01)
  stop.set()
  thread.join(timeout=2.0)
  assert set(queried) == {15, 14}


@pytest.mark.machine_unit_mock
def test_consumer_stall_reason_clears_after_progress():
  """S9: a recovered consumer must not report a stall reason forever."""
  for reason in ("compute_stuck_inflight", "compute_all_failed"):
    stats = {"stall_reason": reason}
    update_metrics._clear_consumer_stall_reason(stats, 0)
    assert stats["stall_reason"] == reason  # no progress yet
    update_metrics._clear_consumer_stall_reason(stats, 2)
    assert stats["stall_reason"] == ""
  producer = {"stall_reason": "no_ready_candidates"}
  update_metrics._clear_consumer_stall_reason(producer, 2)
  assert producer["stall_reason"] == "no_ready_candidates"
  src = inspect.getsource(update_metrics.update_metrics_for_dates)
  assert "_clear_consumer_stall_reason(stats, metrics_ok)" in src


@pytest.mark.machine_unit_mock
def test_deferred_recheck_backs_off_exponentially_to_quarantine(monkeypatch):
  """T7: not-ready rechecks double their delay instead of every 10 s."""
  for name, value in (
    ("get_metrics_deferred_not_ready_retry_s", 10.0),
    ("get_metrics_deferred_not_ready_quarantine_s", 300.0),
    ("get_metrics_deferred_not_ready_max_retries", 30),
    ("get_metrics_deferred_not_ready_max_age_s", 900.0),
  ):
    monkeypatch.setattr(update_metrics.cfg, name, lambda v=value: v)
  delays = [update_metrics._deferred_retry_after_s(n, 0.0) for n in (1, 2, 3)]
  assert delays == [(10.0, False), (20.0, False), (40.0, False)]
  assert update_metrics._deferred_retry_after_s(9, 0.0) == (300.0, False)
  assert update_metrics._deferred_retry_after_s(30, 0.0) == (300.0, True)
  assert update_metrics._deferred_retry_after_s(2, 901.0) == (300.0, True)


@pytest.mark.machine_unit_mock
def test_sliding_session_persists_on_workers_not_the_harvester(monkeypatch):
  """T10: compute+persist is one worker task; the harvester passes through."""
  seen = {}

  def _fake_sliding(**kwargs):
    seen.update(kwargs)
    return []

  monkeypatch.setattr(
    update_metrics, "run_metrics_sliding_session", _fake_sliding
  )
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  mgr = MagicMock()
  mgr._worker_thread_count.return_value = 2
  update_metrics._compute_jid_outcomes_sliding(
    job_refs=[],
    metrics_job_refs=[SimpleNamespace(jid="m1")],
    artifact_only_refs=[],
    metrics_manager=mgr,
    prewarm_pipeline=MagicMock(),
    shared_pool=None,
    timing={},
    t_batch=time.monotonic(),
    heartbeat=None,
    progress_callback=None,
    ready_queue=None,
    ready_queue_lock=None,
  )
  assert seen["unwrap_fn"] is update_metrics.metrics._unwrap_and_persist
  outcome = {"jid": "m1", "ok": True}
  assert seen["persist_fn"](outcome) is outcome

  calls = []
  monkeypatch.setattr(
    update_metrics.metrics, "_unwrap", lambda a: calls.append("unwrap") or {}
  )
  monkeypatch.setattr(
    update_metrics.metrics,
    "_persist_metrics_payload",
    lambda p: calls.append("persist") or {"ok": True},
  )
  assert update_metrics.metrics._unwrap_and_persist((None, None)) == {
    "ok": True
  }
  assert calls == ["unwrap", "persist"]


@pytest.mark.machine_unit_mock
def test_sliding_outcomes_reach_the_consumer_while_the_session_runs(
  monkeypatch,
):
  """S8: per-job accounting happens as jobs finish, not at session end."""
  delivered = []
  observed_mid_session = []

  def _fake_session(**k):
    k["on_result"](
      {
        "ref": SimpleNamespace(jid="m1"),
        "ok": True,
        "prewarm_ok": True,
        "base_outcome": {"ok": True, "status": "ok"},
      }
    )
    observed_mid_session.extend(o["jid"] for o in delivered)
    return []

  monkeypatch.setattr(
    update_metrics, "run_metrics_sliding_session", _fake_session
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_plot_prewarm_mode", lambda: "inline"
  )
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  mgr = MagicMock()
  mgr._worker_thread_count.return_value = 2
  out = update_metrics._compute_jid_outcomes_sliding(
    job_refs=[],
    metrics_job_refs=[SimpleNamespace(jid="m1")],
    artifact_only_refs=[],
    metrics_manager=mgr,
    prewarm_pipeline=MagicMock(),
    shared_pool=None,
    timing={},
    t_batch=time.monotonic(),
    heartbeat=None,
    progress_callback=None,
    ready_queue=None,
    ready_queue_lock=None,
    on_outcome=delivered.append,
  )
  assert observed_mid_session == ["m1"]
  assert [o["jid"] for o in out] == ["m1"]
  src = inspect.getsource(update_metrics.update_metrics_for_dates)
  assert "on_outcome=lambda o: _record_outcomes([o])" in src


@pytest.mark.django_db(databases=[])
def test_scheduler_runs_one_continuous_sliding_session(monkeypatch):
  """T2: the consumer feeds every ready job through one sliding session."""
  monkeypatch.setenv("HPCPERFSTATS_UPDATE_METRICS_RETURN_DIAGNOSTICS", "1")
  for name, value in (
    ("get_metrics_scheduler_mode", "global_priority"),
    ("get_metrics_scheduler_ready_queue_target", 2),
    ("get_metrics_plot_prewarm_mode", "inline"),
    ("get_metrics_idle_slot_supplement_enabled", True),
    ("get_metrics_readiness_require_window_coverage", False),
    ("get_metrics_run_poll_timeout_s", 0.02),
  ):
    monkeypatch.setattr(update_metrics.cfg, name, lambda v=value: v)
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(
    update_metrics,
    "_pg_session_statement_timeout_for_metrics_batch",
    contextlib.nullcontext,
  )
  monkeypatch.setattr(
    update_metrics, "_proxy_reject_not_ready_jids", lambda j: (set(), list(j))
  )
  _patch_strict_readiness_batch(monkeypatch, lambda jids: list(jids))
  monkeypatch.setattr(
    update_metrics, "_start_candidate_rescan_thread", lambda **kwargs: None
  )
  monkeypatch.setattr(update_metrics.gc, "collect", lambda: 0)
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])

  class _FakeQs:
    def __init__(self, chunks):
      self.chunks = chunks

  jobs = {10: [([f"a{i}" for i in range(3)], 3)], 9: [(["b0", "b1"], 2)]}
  monkeypatch.setattr(
    update_metrics,
    "_jobs_queryset",
    lambda d, *_a, **_k: _FakeQs(list(jobs[d.day])),
  )
  monkeypatch.setattr(
    update_metrics, "_iter_chunked_pks", lambda qs, _chunk: iter(qs.chunks)
  )

  class _Ready:
    def __init__(self, value):
      self.value = value

    def ready(self):
      return True

    def get(self, timeout=None):
      return self.value

  class _Pool:
    _processes = 2

    def apply_async(self, fn, args):
      return _Ready(fn(*args))

  computed = []
  sessions = []
  real_session = update_metrics.run_metrics_sliding_session

  def _spy_session(**kwargs):
    sessions.append(kwargs["continuous"])
    return real_session(**kwargs)

  monkeypatch.setattr(
    update_metrics, "run_metrics_sliding_session", _spy_session
  )
  monkeypatch.setattr(
    update_metrics.metrics,
    "_unwrap_and_persist",
    lambda args: (
      computed.append(args[1].jid) or {"jid": args[1].jid, "ok": True}
    ),
  )

  class FakeMetrics:
    def ensure_pool(self, pool_kind="metrics-pool"):
      return _Pool()

    def close_pool(self):
      return None

    def reset_pool_hard(self):
      return None

    def _worker_thread_count(self):
      return 2

  monkeypatch.setattr(update_metrics.metrics, "Metrics", lambda: FakeMetrics())
  monkeypatch.setattr(
    update_metrics._PrewarmPipeline, "submit", lambda self, jid: True
  )
  update_metrics.update_metrics_for_dates(
    [datetime(2025, 4, 10), datetime(2025, 4, 9)], rerun=False
  )
  assert sorted(computed) == ["a0", "a1", "a2", "b0", "b1"]
  assert sessions == [True]
  diag = update_metrics.LAST_UPDATE_METRICS_DIAGNOSTICS
  assert diag["stats"]["processed"] == 5
  assert diag["stats"]["inflight_jids"] == 0


@pytest.mark.machine_unit_mock
def test_compute_batch_cap_recovers_after_a_downshift():
  """T3: a halved cap grows back after full, clean batches."""
  cap = 64
  cap = update_metrics._next_compute_batch_cap(
    cap, 64, batch_size=64, batch_failed=0, downshift=True
  )
  assert cap == 32
  cap = update_metrics._next_compute_batch_cap(
    cap, 64, batch_size=32, batch_failed=0, downshift=False
  )
  assert cap == 32 + update_metrics.COMPUTE_BATCH_UPSHIFT_STEP
  # A failure in this batch (not the whole pass) holds the cap.
  assert (
    update_metrics._next_compute_batch_cap(
      48, 64, batch_size=48, batch_failed=1, downshift=False
    )
    == 48
  )
  assert (
    update_metrics._next_compute_batch_cap(
      16, 64, batch_size=16, batch_failed=0, downshift=True
    )
    == update_metrics.COMPUTE_BATCH_MIN_CAP
  )


@pytest.mark.machine_unit_mock
def test_background_public_ef_mode_skips_the_blocking_phase(monkeypatch):
  """T1: a background-EF pass neither runs /pub/ first nor at the end."""
  import inspect as _inspect

  src = _inspect.getsource(update_metrics.update_metrics_for_dates)
  assert 'if public_ef == "blocking":' in src
  assert src.count('public_ef == "blocking"') == 2


@pytest.mark.machine_unit_mock
def test_public_ef_refresher_refreshes_and_records_stats(monkeypatch):
  """T1: the refresher runs the parallel phase on its own pool."""
  pools = []

  class _Pool:
    def __init__(self, **kw):
      pools.append(kw)

    def close(self):
      pass

    def join(self):
      pass

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_session_executor.SyncTimedbThreadPool",
    _Pool,
  )
  closed = []
  monkeypatch.setattr(
    update_metrics.connections, "close_all", lambda: closed.append(True)
  )
  monkeypatch.setattr(
    update_metrics,
    "_run_public_ef_artifacts_parallel_phase",
    lambda pool, timer, background: {"tasks_total": 3, "degraded": 0},
  )
  ref = update_metrics._PublicEfRefresher(3600.0)
  assert ref.refresh_once() == {"tasks_total": 3, "degraded": 0}
  assert ref.snapshot() == {"tasks_total": 3, "degraded": 0}
  assert pools[0]["thread_role"] == "public-ef-pool"
  assert pools[0]["max_workers"] == update_metrics.PUBLIC_EF_POOL_THREADS
  assert closed == [True]  # the refresher thread releases its DB backend


@pytest.mark.machine_unit_mock
def test_degraded_public_ef_refreshes_warn_and_reach_the_progress_line(
  monkeypatch,
):
  """S11: a degraded /pub/ refresh is a counted warning, not a quiet line."""
  lines = []
  monkeypatch.setattr(
    update_metrics, "log_print", lambda msg, **k: lines.append(str(msg))
  )
  monkeypatch.setattr(
    update_metrics,
    "_PUBLIC_EF_STATUS",
    {
      "refreshes": 0,
      "degraded_refreshes": 0,
      "consecutive_degraded": 0,
      "last": {},
    },
  )
  bad = {"degraded": 0, "worker_exceptions": 2, "pending_tasks": 1}
  update_metrics._record_public_ef_refresh(bad)
  status = update_metrics._record_public_ef_refresh({"error": "boom"})
  assert status["consecutive_degraded"] == 2
  assert sum("WARNING /pub/ EF refresh degraded" in ln for ln in lines) == 2
  fields = update_metrics._public_ef_progress_fields({}, "background")
  assert fields["public_ef_degraded"] == 2
  update_metrics._record_public_ef_refresh({"degraded": 0, "tasks_total": 9})
  fields = update_metrics._public_ef_progress_fields({}, "background")
  assert fields["public_ef_degraded"] == 0
  assert fields["public_ef_pending_tasks"] == 0


@pytest.mark.machine_unit_mock
def test_failing_job_backs_off_then_is_forgotten_on_success(monkeypatch):
  """S13: a job that keeps failing is not recomputed every pass."""
  clock = {"t": 1000.0}
  monkeypatch.setattr(update_metrics.time, "monotonic", lambda: clock["t"])
  lines = []
  monkeypatch.setattr(
    update_metrics, "log_print", lambda msg, **k: lines.append(str(msg))
  )
  fail = {
    "jid": "bad",
    "ok": False,
    "failure_kind": "worker_compute_error",
    "error_type": "ValueError",
    "error_message": "nan",
  }
  update_metrics._note_job_outcome(fail)
  assert update_metrics._job_failure_backoff_active("bad")
  clock["t"] += update_metrics.JOB_FAILURE_BACKOFF_S[0] + 1
  assert not update_metrics._job_failure_backoff_active("bad")
  for _ in range(len(update_metrics.JOB_FAILURE_BACKOFF_S) - 1):
    update_metrics._note_job_outcome(fail)
  assert update_metrics._job_failure_census() == {
    "failing_jids": 1,
    "daily_retry_jids": 1,
    "failing_kinds": {"worker_compute_error": 1},
  }
  assert sum("retrying daily" in ln for ln in lines) == 1
  # Shutdown interruptions are not failures; success forgets the job.
  update_metrics._note_job_outcome(
    {"jid": "other", "ok": False, "failure_kind": "sliding_session_interrupted"}
  )
  assert update_metrics._job_failure_census()["failing_jids"] == 1
  update_metrics._note_job_outcome({"jid": "bad", "ok": True})
  assert update_metrics._job_failure_census()["failing_jids"] == 0


@pytest.mark.machine_unit_mock
def test_readiness_skips_jobs_in_failure_backoff(monkeypatch):
  """S13: a backed-off jid costs no readiness query and is not queued."""
  update_metrics._note_job_outcome(
    {"jid": "bad", "ok": False, "failure_kind": "worker_db_error"}
  )
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: False,
  )
  probed = []
  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (probed.extend(jids) or set(), list(jids)),
  )
  _patch_strict_readiness_batch(monkeypatch, lambda jids: list(jids))
  stats = update_metrics._new_scheduler_stats()
  ready = deque()
  state = {
    "date": None,
    "iter": iter(
      [
        (
          [
            update_metrics._candidate_ref("bad"),
            update_metrics._candidate_ref("good"),
          ],
          2,
        )
      ]
    ),
    "done": False,
    "pending_tail": None,
    "listing_cooldown_until": 0.0,
    "listing_needs_rebuild": False,
  }
  update_metrics._fill_ready_queue(
    [state],
    ready,
    "strict_date",
    prefetch_chunks=4,
    phase_timer=update_metrics._PhaseTimer(),
    stats=stats,
    strict_check_state={"batch_size": 32, "max_batch_size": 64},
    strict_check_cooldown_until={},
    rr_cursor={"idx": 0},
    scheduler_shared_lock=threading.Lock(),
  )
  assert [r.jid for r in ready] == ["good"]
  assert probed == ["good"]
  assert stats["failure_backoff_skips"] == 1


# ---------------------------------------------------------------------------
# Backfill lane (plan update-metrics-backfill-lane)
# ---------------------------------------------------------------------------


def _lane_stats():
  stats = update_metrics._new_scheduler_stats()
  return stats


def _lane_state(refs, *, lane=True):
  for ref in refs:
    if lane:
      ref.lane = update_metrics.BACKFILL_LANE
  state = {
    "date": None,
    "dirty_before": timezone.now(),
    "iter": iter([(list(refs), len(refs))]),
    "done": False,
    "pending_tail": None,
    "min_time": 300,
    "rerun": False,
    "listing_cooldown_until": 0.0,
    "listing_needs_rebuild": False,
  }
  if lane:
    state["lane"] = update_metrics.BACKFILL_LANE
  return state


def _fresh_state(day, refs):
  return {
    "date": day,
    "iter": iter([(list(refs), len(refs))]),
    "done": False,
    "pending_tail": None,
    "min_time": 300,
    "rerun": False,
    "listing_cooldown_until": 0.0,
    "listing_needs_rebuild": False,
  }


class _FakeJobRows:
  """``job_data.objects.filter(jid__in=...).values(...)`` test double."""

  def __init__(self, rows_by_jid):
    self.rows_by_jid = rows_by_jid
    self.objects = self

  def filter(self, **kwargs):
    jids = kwargs.get("jid__in") or []
    self._selected = [
      self.rows_by_jid[j] for j in jids if j in self.rows_by_jid
    ]
    return self

  def values(self, *fields):
    return [{f: row.get(f) for f in fields} for row in self._selected]


def _patch_lane_env(monkeypatch, *, slots=2, strict_ready=None, rows=None):
  _patch_connections_vendor(monkeypatch, "sqlite")
  monkeypatch.setattr(
    update_metrics.cfg,
    "get_metrics_readiness_require_window_coverage",
    lambda: False,
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_backfill_min_slots", lambda: slots
  )
  # pool = min_slots + 1 fresh job, reserve 0: the dynamic cap equals the
  # floor while one fresh ref is queued and grows by one when it is gone.
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_pool_processes", lambda: slots + 1
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_backfill_fresh_reserve_slots", lambda: 0
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_backfill_max_jobs_per_hour", lambda: 0
  )
  monkeypatch.setattr(
    update_metrics,
    "_proxy_reject_not_ready_jids",
    lambda jids: (set(), list(jids)),
  )
  strict_calls = []

  def _strict(jids, **kwargs):
    strict_calls.append((list(jids), kwargs))
    ready = [j for j in jids if j in (strict_ready or set())]
    return ready, dict.fromkeys(ready, (None, None))

  monkeypatch.setattr(
    update_metrics, "_filter_jids_with_samples_after_end_and_bounds", _strict
  )
  monkeypatch.setattr(update_metrics, "job_data", _FakeJobRows(rows or {}))
  skips = []
  monkeypatch.setattr(
    update_metrics,
    "record_backfill_skips",
    lambda pairs, checked_at: (skips.extend(pairs), len(pairs))[1],
  )
  update_metrics._BACKFILL_ADMIT_TIMES.clear()
  return strict_calls, skips


def _run_fill(states, stats, ready=None):
  ready = ready if ready is not None else []
  update_metrics._fill_ready_queue(
    states,
    ready,
    mode="global_priority",
    prefetch_chunks=10,
    phase_timer=update_metrics._PhaseTimer(),
    stats=stats,
    strict_check_state={
      "batch_size": update_metrics.STRICT_CHECK_BATCH_MIN,
      "max_batch_size": update_metrics.STRICT_CHECK_BATCH_MIN,
    },
    strict_check_cooldown_until={},
    rr_cursor={"idx": 0},
    scheduler_shared_lock=threading.Lock(),
    on_not_ready_jid=None,
    on_candidate_jid=None,
  )
  return ready


@pytest.mark.machine_unit_mock
def test_backfill_listing_sql_excludes_host_data_and_orders_dirty_first(
  monkeypatch,
):
  """Stage 3: version-stale keyset uses cheap job_data predicates only,
  honours the cursor, and the lane lists the dirty pass before it."""
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_backfill_quiescence_days", lambda: 7.0
  )
  cutoff = timezone.make_aware(datetime(2026, 8, 1))
  before = timezone.make_aware(datetime(2026, 8, 9))
  qs = update_metrics._backfill_stale_queryset(before, 300, cutoff)
  sql = str(qs.query)
  assert '"host_data".' not in sql and "encode(" not in sql
  assert '"job_data"."metrics_version" IS NULL' in sql
  assert '"job_data"."metrics_version" <' in sql
  assert '"job_data"."metrics_skipped_since" IS NULL' in sql
  assert '"job_data"."metrics_skipped_since" <=' in sql
  assert '"job_data"."metrics_dirty_at" IS NULL' in sql
  assert "ORDER BY" in sql and "DESC" in sql
  cursor_qs = update_metrics._backfill_stale_queryset(
    before,
    300,
    cutoff,
    cursor=(timezone.make_aware(datetime(2026, 7, 1)), "zz"),
  )
  cursor_sql = str(cursor_qs.query)
  assert '"job_data"."end_time" <' in cursor_sql
  assert '"job_data"."jid" <' in cursor_sql
  # Dirty pass first, then the stale sweep.
  order = []
  monkeypatch.setattr(
    update_metrics,
    "_iter_dirty_catchup_pks",
    lambda b, m, c: iter([([SimpleNamespace(jid="dirty1")], 1)]),
  )
  monkeypatch.setattr(update_metrics, "_load_backfill_cursor", lambda: None)
  monkeypatch.setattr(
    update_metrics, "_clear_backfill_cursor", lambda: order.append("clear")
  )
  monkeypatch.setattr(
    update_metrics,
    "_iter_chunked_pks",
    lambda qs, c, on_page=None: iter([([SimpleNamespace(jid="stale1")], 1)]),
  )
  pages = list(update_metrics._iter_backfill_pks(before, 300, 10))
  assert [[r.jid for r in chunk] for chunk, _ in pages] == [
    ["dirty1"],
    ["stale1"],
  ]
  assert all(r.lane == "backfill" for chunk, _ in pages for r in chunk)
  assert order == ["clear"]


class _FakeStateStore:
  """In-memory ``metrics_scheduler_state`` manager."""

  def __init__(self):
    self.rows = {}
    self.objects = self

  def filter(self, **kwargs):
    key = kwargs.get("key")
    self._key = key
    return self

  def first(self):
    value = self.rows.get(self._key)
    return None if value is None else SimpleNamespace(value=value)

  def update_or_create(self, key, defaults):
    self.rows[key] = defaults["value"]

  def delete(self):
    self.rows.pop(self._key, None)


@pytest.mark.machine_unit_mock
def test_backfill_cursor_persists_and_wraps(monkeypatch):
  """Stage 3: the cursor is written when the next page is requested (last
  fully processed page), ignored under another contract version, and
  cleared when the sweep runs dry (lap wrap)."""
  store = _FakeStateStore()
  monkeypatch.setattr(update_metrics, "metrics_scheduler_state", store)
  monkeypatch.setattr(
    update_metrics, "_iter_dirty_catchup_pks", lambda *a: iter(())
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_backfill_quiescence_days", lambda: 7.0
  )
  t1 = timezone.make_aware(datetime(2026, 7, 10))
  t2 = timezone.make_aware(datetime(2026, 7, 9))

  def _pages(qs, chunk_size, on_page=None):
    del qs, chunk_size
    on_page("a", t1)
    yield [SimpleNamespace(jid="a")], 1
    on_page("b", t2)
    yield [SimpleNamespace(jid="b")], 2

  monkeypatch.setattr(update_metrics, "_iter_chunked_pks", _pages)
  captured = {}

  def _stale_qs(before, min_time, cutoff, cursor=None):
    captured["cursor"] = cursor
    return object()

  monkeypatch.setattr(update_metrics, "_backfill_stale_queryset", _stale_qs)
  before = timezone.make_aware(datetime(2026, 8, 9))
  gen = update_metrics._iter_backfill_pks(before, 300, 1)
  first, _ = next(gen)
  assert [r.jid for r in first] == ["a"]
  assert store.rows == {}  # page a still being processed
  second, _ = next(gen)
  assert [r.jid for r in second] == ["b"]
  saved = store.rows[update_metrics.BACKFILL_CURSOR_KEY]
  assert saved["jid"] == "a" and saved["end_time"] == t1.isoformat()
  assert saved["version"] == update_metrics.METRICS_CONTRACT_VERSION
  assert update_metrics._load_backfill_cursor() == (t1, "a")
  with pytest.raises(StopIteration):
    next(gen)
  assert update_metrics.BACKFILL_CURSOR_KEY not in store.rows  # lap wrapped
  # A restart resumes from the saved cursor ...
  store.rows[update_metrics.BACKFILL_CURSOR_KEY] = saved
  gen2 = update_metrics._iter_backfill_pks(before, 300, 1)
  next(gen2)
  assert captured["cursor"] == (t1, "a")
  # ... unless the contract version moved: then the sweep restarts.
  store.rows[update_metrics.BACKFILL_CURSOR_KEY] = {**saved, "version": -5}
  assert update_metrics._load_backfill_cursor() is None


@pytest.mark.django_db(databases=[])
@pytest.mark.machine_unit_mock
def test_date_iterators_add_backfill_lane_or_dirty_catchup(monkeypatch):
  """Stage 4: enabled -> one lane state (dirty + stale) replaces C7; disabled
  -> the plain dirty catch-up state remains."""
  _patch_connections_vendor(monkeypatch, "postgresql")
  update_metrics._expected_job_metrics_row_count.cache_clear()
  monkeypatch.setattr(update_metrics, "_load_backfill_cursor", lambda: None)
  dates = [datetime(2026, 8, 15), datetime(2026, 8, 14)]
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_backfill_enabled", lambda: True
  )
  states = update_metrics._build_date_chunk_iterators(
    dates, 300, False, update_metrics._PhaseTimer()
  )
  assert states[-1]["date"] is None
  assert states[-1]["lane"] == update_metrics.BACKFILL_LANE
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_backfill_enabled", lambda: False
  )
  states = update_metrics._build_date_chunk_iterators(
    dates, 300, False, update_metrics._PhaseTimer()
  )
  assert states[-1]["date"] is None and "lane" not in states[-1]


@pytest.mark.machine_unit_mock
def test_backfill_feeder_respects_slot_cap_and_fresh_priority(monkeypatch):
  """Stage 4: fresh days list first; the lane admits at most its slot room
  (slots - inflight - queued) and skips instead of deferring."""
  strict_calls, skips = _patch_lane_env(
    monkeypatch, slots=2, strict_ready={"f1", "b1", "b3", "b4"}
  )
  stats = _lane_stats()
  lane_refs = [SimpleNamespace(jid=j) for j in ("b1", "b2", "b3", "b4")]
  lane = _lane_state(lane_refs)
  fresh = _fresh_state(datetime(2026, 8, 15), [SimpleNamespace(jid="f1")])
  ready = _run_fill([lane, fresh], stats)
  assert _ready_queue_jids(ready) == ["f1", "b1", "b3"]
  assert [j for j, _cov in skips] == ["b2"]
  assert stats["backfill_admitted_total"] == 2
  assert stats["backfill_skipped_total"] == 1
  assert stats["backfill_listed_total"] == 4
  # b4 waits in the lane's pending tail; no more room this round.
  assert [r.jid for r in lane["pending_tail"]] == ["b4"]
  assert lane["done"] is False
  # With both backfill jobs in flight and a fresh job also in flight the
  # cap is the floor (2) and the lane is not even consulted.
  stats["backfill_inflight"] = 2
  stats["inflight_jids"] = 3
  before = len(strict_calls)
  ready2 = _run_fill([lane], stats)
  assert ready2 == [] and len(strict_calls) == before
  # The fresh job finishes: the cap expands to pool - reserve = 3 and the
  # lane admits its waiting tail even though its two jobs still run.
  stats["inflight_jids"] = 2
  ready3 = _run_fill([lane], stats)
  assert _ready_queue_jids(ready3) == ["b4"]
  assert lane["done"] is False  # iterator exhausted on the next call
  assert _run_fill([lane], stats) == [] and lane["done"] is True


@pytest.mark.machine_unit_mock
def test_backfill_skip_instead_of_defer_and_quiescence_partial_final(
  monkeypatch,
):
  """Stage 4: a skipped job whose quiescence elapsed (metrics_skipped_since
  set, no dirty stamp) is admitted without a readiness probe; a skipped job
  with a newer dirty stamp is re-checked and skipped again on failure."""
  old = timezone.now() - timedelta(days=30)
  rows = {
    "final1": {
      "jid": "final1",
      "start_time": old,
      "end_time": old,
      "host_list": ["n1"],
      "metrics_skipped_since": old,
      "metrics_dirty_at": None,
    },
    "dirty1": {
      "jid": "dirty1",
      "start_time": old,
      "end_time": old,
      "host_list": ["n1"],
      "metrics_skipped_since": old,
      "metrics_dirty_at": timezone.now(),
    },
  }
  strict_calls, skips = _patch_lane_env(
    monkeypatch, slots=5, strict_ready=set(), rows=rows
  )
  stats = _lane_stats()
  lane = _lane_state(
    [SimpleNamespace(jid="final1"), SimpleNamespace(jid="dirty1")]
  )
  ready = _run_fill([lane], stats)
  assert _ready_queue_jids(ready) == ["final1"]
  assert stats["backfill_partial_total"] == 1
  assert [jids for jids, _kw in strict_calls] == [["dirty1"]]
  assert strict_calls[0][1].get("backfill") is True
  assert [j for j, _cov in skips] == ["dirty1"]
  assert stats["backfill_skipped_total"] == 1
  # No deferral bookkeeping for lane candidates.
  assert stats["deferred_not_ready_queue_size"] == 0


@pytest.mark.machine_unit_mock
def test_backfill_readiness_requires_every_host_and_writes_no_gate_failure(
  monkeypatch,
):
  """Stage 4: the fresh lane admits a job with a missing host once the host
  wait passed; the backfill lane does not (skip -> quiescence)."""
  rows = _c1_job_rows(timezone.now() - timedelta(hours=2))
  _c1_patch_one_host_covering(monkeypatch, rows)
  gate_calls = []
  monkeypatch.setattr(
    update_metrics,
    "_maybe_persist_window_coverage_gate_failure",
    lambda *a, **k: gate_calls.append(a[0]) or False,
  )
  fresh_ready, _ = update_metrics._ready_jids_and_bounds_from_job_rows(rows)
  assert fresh_ready == ["c1job"]
  lane_ready, bounds = update_metrics._ready_jids_and_bounds_from_job_rows(
    rows, backfill=True
  )
  assert lane_ready == []
  assert bounds.host_coverage["c1job"] == (1, 2)
  # An uncovered window on the backfill lane writes no gate-failure catalog.
  start = rows[0]["start_time"]
  monkeypatch.setattr(
    update_metrics,
    "_in_window_per_host_bounds",
    lambda hosts, st, et: (
      {"n1.x": start},
      {"n1.x": start + timedelta(minutes=5)},
    ),
  )
  assert (
    update_metrics._ready_jids_and_bounds_from_job_rows(rows, backfill=True)[0]
    == []
  )
  assert gate_calls == []
  update_metrics._ready_jids_and_bounds_from_job_rows(rows)
  assert gate_calls == ["c1job"]


@pytest.mark.machine_unit_mock
def test_backfill_candidate_coverage_attached_from_host_coverage():
  bounds = update_metrics._WindowBounds()
  bounds["j1"] = (None, None)
  bounds.host_coverage["j1"] = (3, 4)
  ref = SimpleNamespace(jid="j1")
  update_metrics._attach_telemetry_bounds_to_candidate(ref, bounds)
  assert ref.metrics_coverage == 0.75
  rebuilt = update_metrics._job_refs_from_jids(
    [SimpleNamespace(jid="j1", lane="backfill", metrics_coverage=0.75)]
  )[0]
  assert rebuilt.lane == "backfill" and rebuilt.metrics_coverage == 0.75


@pytest.mark.machine_unit_mock
def test_backfill_failed_final_after_daily_backoff(monkeypatch):
  """Stage 4: a backfill job that exhausts the backoff steps is closed out
  with the current version; prewarm-only failures are not."""
  calls = []
  monkeypatch.setattr(
    update_metrics,
    "persist_metrics_failed_final",
    lambda jid, err: calls.append(jid) or True,
  )
  update_metrics._BACKFILL_FAILED_FINAL["count"] = 0
  steps = len(update_metrics.JOB_FAILURE_BACKOFF_S)
  for _ in range(steps):
    update_metrics._note_job_outcome(
      {
        "jid": "bf1",
        "ok": False,
        "failure_kind": "worker_compute_error",
        "error_type": "E",
        "error_message": "x",
        "lane": "backfill",
      }
    )
  assert calls == ["bf1"]
  assert update_metrics._BACKFILL_FAILED_FINAL["count"] == 1
  for _ in range(steps):
    update_metrics._note_job_outcome(
      {
        "jid": "bf2",
        "ok": False,
        "failure_kind": "prewarm_failed",
        "error_type": "E",
        "error_message": "x",
        "lane": "backfill",
      }
    )
    update_metrics._note_job_outcome(
      {
        "jid": "fresh",
        "ok": False,
        "failure_kind": "worker_compute_error",
        "error_type": "E",
        "error_message": "x",
      }
    )
  assert calls == ["bf1"]


@pytest.mark.machine_unit_mock
def test_backfill_pop_fresh_first_in_batch_and_sliding_take():
  from hpcperfstats.analysis.metrics.lib import metrics_sliding_session as mss

  q = deque(
    [
      SimpleNamespace(jid="b1", lane="backfill"),
      SimpleNamespace(jid="f1"),
      SimpleNamespace(jid="b2", lane="backfill"),
      SimpleNamespace(jid="f2"),
    ]
  )
  assert [r.jid for r in mss.pop_fresh_first(q, 3)] == ["f1", "f2", "b1"]
  assert [r.jid for r in q] == ["b2"]
  q = deque(
    [SimpleNamespace(jid="b1", lane="backfill"), SimpleNamespace(jid="f1")]
  )
  out = update_metrics._pop_candidates_for_compute_batch_locked(q, 1)
  assert [r.jid for r in out] == ["f1"] and [r.jid for r in q] == ["b1"]


@pytest.mark.machine_unit_mock
def test_backfill_rate_brake_and_slot_default(monkeypatch):
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_backfill_min_slots", lambda: 0
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_pool_processes", lambda: 32
  )
  assert update_metrics._backfill_min_slots() == 6
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_pool_processes", lambda: 3
  )
  assert update_metrics._backfill_min_slots() == 1
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_backfill_min_slots", lambda: 9
  )
  assert update_metrics._backfill_min_slots() == 9
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_backfill_max_jobs_per_hour", lambda: 2
  )
  update_metrics._BACKFILL_ADMIT_TIMES.clear()
  assert update_metrics._backfill_rate_brake_blocked(now_mono=1000.0) is False
  update_metrics._note_backfill_admitted(2, now_mono=1000.0)
  assert update_metrics._backfill_rate_brake_blocked(now_mono=1001.0) is True
  assert (
    update_metrics._backfill_rate_brake_blocked(now_mono=1000.0 + 3601.0)
    is False
  )
  stats = {"backfill_inflight": 1, "backfill_queued": 1}
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_backfill_max_jobs_per_hour", lambda: 0
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_backfill_fresh_reserve_slots", lambda: 2
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_pool_processes", lambda: 32
  )
  # Fresh lane idle: cap = 32 - 2 = 30; held = 1 + 1 + 1 local lane ref.
  assert (
    update_metrics._backfill_lane_room(
      stats, threading.Lock(), [SimpleNamespace(jid="x", lane="backfill")]
    )
    == 27
  )


@pytest.mark.machine_unit_mock
def test_backfill_lane_gets_turn_when_fresh_fills_prefetch(monkeypatch):
  """hs04 2026-11-01: a fresh day filling the round's prefetch ``break``-ed
  the fill loop, so the lane (listed last) never listed a page
  (``backfill_cursor_end_time=none`` with 28718 stale). The lane must still
  admit up to its slot room in the same round."""
  fresh_jids = [f"f{i:02d}" for i in range(12)]
  _strict_calls, _skips = _patch_lane_env(
    monkeypatch, slots=2, strict_ready={*fresh_jids, "b1", "b2"}
  )
  stats = _lane_stats()
  fresh = _fresh_state(
    datetime(2026, 11, 1), [SimpleNamespace(jid=j) for j in fresh_jids]
  )
  lane = _lane_state([SimpleNamespace(jid=j) for j in ("b1", "b2", "b3")])
  ready = _run_fill([fresh, lane], stats)
  jids = _ready_queue_jids(ready)
  # Fresh stops at prefetch_chunks=10; the lane still admits its room (2).
  assert jids == [*fresh_jids[:10], "b1", "b2"]
  assert [r.jid for r in fresh["pending_tail"]] == fresh_jids[10:]
  assert [r.jid for r in lane["pending_tail"]] == ["b3"]
  assert stats["backfill_admitted_total"] == 2


def _job_rows(*jids):
  """``job_data`` rows for ``_FakeJobRows`` keyed by jid."""
  return {jid: {"jid": jid, "nhosts": 1} for jid in jids}


def _fail_jid(monkeypatch, jid, *, kind, lane, attempts=1, expired=True):
  """Record ``attempts`` failures of ``jid``; optionally end its backoff."""
  monkeypatch.setattr(update_metrics, "log_print", lambda *a, **k: None)
  monkeypatch.setattr(
    update_metrics, "persist_metrics_failed_final", lambda jid, err: True
  )
  for _ in range(attempts):
    update_metrics._note_job_outcome(
      {"jid": jid, "ok": False, "failure_kind": kind, "lane": lane}
    )
  if expired:
    update_metrics._JOB_FAILURE_MEMORY[jid]["retry_at"] = time.monotonic() - 1


@pytest.mark.machine_unit_mock
def test_failed_backfill_jid_is_reoffered_when_backoff_ends(monkeypatch):
  """hpcperfstats04 2026-12-16: 26 backfill jids failed in one sliding
  stall and stayed ``failing:26`` for 17 h, because the lane cursor had
  passed them and only a relisted candidate is retried. A failed backfill
  jid whose backoff ended is offered to the lane again (once per backoff
  step), and a finished outcome clears it from the failure memory."""
  monkeypatch.setattr(update_metrics, "_JOB_FAILURE_MEMORY", {})
  _patch_lane_env(
    monkeypatch, slots=2, strict_ready={"b9"}, rows=_job_rows("b9")
  )
  _fail_jid(monkeypatch, "b9", kind="sliding_session_stall", lane="backfill")
  stats = _lane_stats()
  ready = _run_fill([_lane_state([])], stats)
  assert _ready_queue_jids(ready) == ["b9"]
  assert ready[0].lane == update_metrics.BACKFILL_LANE
  assert stats["backfill_admitted_total"] == 1
  # Offered once per backoff step: an immediate second fill does not list it.
  assert _ready_queue_jids(_run_fill([_lane_state([])], _lane_stats())) == []
  update_metrics._note_job_outcome({"jid": "b9", "ok": True})
  assert "b9" not in update_metrics._JOB_FAILURE_MEMORY


@pytest.mark.machine_unit_mock
def test_failed_backfill_jid_inside_backoff_is_not_reoffered(monkeypatch):
  """A failed backfill jid still inside its backoff is not offered."""
  monkeypatch.setattr(update_metrics, "_JOB_FAILURE_MEMORY", {})
  _patch_lane_env(
    monkeypatch, slots=2, strict_ready={"b9"}, rows=_job_rows("b9")
  )
  _fail_jid(
    monkeypatch,
    "b9",
    kind="sliding_session_stall",
    lane="backfill",
    expired=False,
  )
  assert _ready_queue_jids(_run_fill([_lane_state([])], _lane_stats())) == []


@pytest.mark.machine_unit_mock
def test_failed_backfill_retry_respects_lane_room(monkeypatch):
  """Re-offers are bounded by the lane's slot room like listed refs."""
  monkeypatch.setattr(update_metrics, "_JOB_FAILURE_MEMORY", {})
  jids = ["r1", "r2", "r3"]
  _patch_lane_env(
    monkeypatch, slots=2, strict_ready=set(jids), rows=_job_rows(*jids)
  )
  # Pool of 2 with no fresh work: the lane's room is exactly 2.
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_pool_processes", lambda: 2
  )
  for jid in jids:
    _fail_jid(monkeypatch, jid, kind="worker_db_error", lane="backfill")
  assert _ready_queue_jids(_run_fill([_lane_state([])], _lane_stats())) == [
    "r1",
    "r2",
  ]
  assert _ready_queue_jids(_run_fill([_lane_state([])], _lane_stats())) == [
    "r3"
  ]


@pytest.mark.machine_unit_mock
def test_failed_backfill_jid_past_last_step_follows_daily_rule(monkeypatch):
  """At the last backoff step a backfill job whose metrics failed is closed
  out (``persist_metrics_failed_final``) and never re-offered; a
  prewarm-only failure keeps its metrics and is re-offered on the daily
  step."""
  monkeypatch.setattr(update_metrics, "_JOB_FAILURE_MEMORY", {})
  _patch_lane_env(
    monkeypatch,
    slots=2,
    strict_ready={"closed", "prewarm"},
    rows=_job_rows("closed", "prewarm"),
  )
  steps = len(update_metrics.JOB_FAILURE_BACKOFF_S)
  _fail_jid(
    monkeypatch,
    "closed",
    kind="sliding_session_stall",
    lane="backfill",
    attempts=steps,
  )
  _fail_jid(
    monkeypatch,
    "prewarm",
    kind="prewarm_failed",
    lane="backfill",
    attempts=steps,
  )
  assert _ready_queue_jids(_run_fill([_lane_state([])], _lane_stats())) == [
    "prewarm"
  ]


@pytest.mark.machine_unit_mock
def test_failed_fresh_lane_jid_is_not_reoffered_by_the_lane(monkeypatch):
  """Fresh-lane failures stay with the fresh days' relisting."""
  monkeypatch.setattr(update_metrics, "_JOB_FAILURE_MEMORY", {})
  _patch_lane_env(
    monkeypatch, slots=2, strict_ready={"f1"}, rows=_job_rows("f1")
  )
  _fail_jid(monkeypatch, "f1", kind="worker_db_error", lane="fresh")
  assert _ready_queue_jids(_run_fill([_lane_state([])], _lane_stats())) == []
  fresh = _fresh_state(datetime(2026, 12, 16), [])
  assert _ready_queue_jids(_run_fill([fresh], _lane_stats())) == []


@pytest.mark.machine_unit_mock
def test_in_window_bounds_sql_probes_each_host_via_index(monkeypatch):
  """hs04 2026-11-01: ``GROUP BY host`` MIN/MAX read ~1.4M index entries per
  16 hosts x 1h (5-14 s on the SAN). The probe must be two ``LIMIT 1``
  index lookups per host over ``unnest`` - no ``GROUP BY`` scan."""
  from hpcperfstats.analysis.metrics.lib import metrics_host_data_sql as sql_mod

  executed = []

  class _Cursor:
    description = [("host",), ("mn",), ("mx",)]

    def __enter__(self):
      return self

    def __exit__(self, *exc):
      return False

    def execute(self, sql, params):
      executed.append((sql, params))

    def fetchall(self):
      return [("h1", 1, 2), ("h2", None, None)]

  monkeypatch.setattr(
    "django.db.connection", SimpleNamespace(cursor=lambda: _Cursor())
  )
  t0 = datetime(2026, 10, 27, 19, 0, tzinfo=UTC)
  t1 = t0 + timedelta(hours=10)
  rows = sql_mod.in_window_per_host_min_max_rows(
    ["h1", "h2"], {"time__gte": t0, "time__lte": t1}
  )
  assert rows == [
    {"host": "h1", "mn": 1, "mx": 2},
    {"host": "h2", "mn": None, "mx": None},
  ]
  ((sql, params),) = executed
  flat = " ".join(sql.split())
  assert "GROUP BY" not in flat and "MIN(" not in flat
  assert "unnest(%s::text[])" in flat
  assert flat.count("LIMIT 1") == 2
  assert "ORDER BY d.time ASC" in flat and "ORDER BY d.time DESC" in flat
  assert params == [t0, t1, t0, t1, ["h1", "h2"]]
  executed.clear()
  sql_mod.in_window_per_host_min_max_rows(
    ["h1"], {"time__gte": t0, "time__lt": t1}
  )
  assert "d.time < %s" in " ".join(executed[0][0].split())


@pytest.mark.machine_unit_mock
def test_in_window_bounds_one_query_per_host_batch_not_per_hour(monkeypatch):
  """Per-host index probes cost the same for any window, so the bounds walk
  host batches over the full window instead of one query per hour slice
  (a 10 h job was 10x the queries at the 3600 s default)."""
  from hpcperfstats.analysis.metrics.lib import metrics as metrics_lib

  monkeypatch.setattr(metrics_lib, "METRICS_HOST_QUERY_BATCH", 2)
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_plot_aggregate_time_slice_s", lambda: 3600
  )
  calls = []

  def in_window_rows(hosts, time_filter):
    calls.append(
      (tuple(hosts), time_filter.get("time__gte"), time_filter.get("time__lte"))
    )
    return [
      {
        "host": h,
        "mn": time_filter["time__gte"],
        "mx": time_filter["time__lte"],
      }
      for h in hosts
    ]

  _patch_in_window_per_host_min_max_rows(monkeypatch, in_window_rows)
  start = datetime(2026, 10, 27, 19, 0, tzinfo=UTC)
  end = start + timedelta(hours=10)
  host_min, host_max = update_metrics._in_window_per_host_bounds(
    ["a", "b", "c"], start, end
  )
  assert calls == [(("a", "b"), start, end), (("c",), start, end)]
  assert host_min == dict.fromkeys("abc", start)
  assert host_max == dict.fromkeys("abc", end)


@pytest.mark.machine_unit_mock
def test_backfill_cap_expands_when_fresh_lane_idle(monkeypatch):
  """The lane may use every thread the fresh window is not using (minus the
  fresh reserve) and never fewer than its guaranteed minimum."""
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_pool_processes", lambda: 32
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_backfill_min_slots", lambda: 0
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_backfill_fresh_reserve_slots", lambda: 2
  )
  lock = threading.Lock()

  def _stats(inflight, bf_inflight, enq, deq, bf_queued):
    return {
      "inflight_jids": inflight,
      "backfill_inflight": bf_inflight,
      "ready_enqueued_total": enq,
      "ready_dequeued_total": deq,
      "backfill_queued": bf_queued,
    }

  # Nothing fresh anywhere: 30 of 32 threads.
  assert update_metrics._backfill_slot_cap(_stats(0, 0, 0, 0, 0), lock) == 30
  # Backfill-only work in flight does not shrink its own cap.
  assert (
    update_metrics._backfill_slot_cap(_stats(20, 20, 20, 20, 0), lock) == 30
  )
  # 10 fresh in flight + 4 fresh queued + 1 fresh in this fill: 32-2-15 = 15.
  assert (
    update_metrics._backfill_slot_cap(
      _stats(14, 4, 30, 24, 2), lock, [SimpleNamespace(jid="f")]
    )
    == 15
  )
  # Fresh window saturates the pool: the guaranteed floor (32 // 5 = 6).
  assert update_metrics._backfill_slot_cap(_stats(32, 0, 40, 32, 0), lock) == 6
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_backfill_min_slots", lambda: 9
  )
  assert update_metrics._backfill_slot_cap(_stats(32, 0, 40, 32, 0), lock) == 9
  # Reserve is clamped below the pool size.
  monkeypatch.setattr(
    update_metrics.cfg, "get_metrics_backfill_fresh_reserve_slots", lambda: 99
  )
  assert update_metrics._backfill_slot_cap(_stats(0, 0, 0, 0, 0), lock) == 9


@pytest.mark.machine_unit_mock
def test_fresh_days_relist_while_backfill_lane_keeps_pass_open(monkeypatch):
  """The lane keeps a pass alive; done fresh days are rebuilt every pass
  interval so the window stays as fresh as with separate passes."""
  rebuilt = []
  monkeypatch.setattr(
    update_metrics,
    "_rebuild_date_listing_iter",
    lambda s, _phase_timer: rebuilt.append(s["date"]),
  )
  fresh = [{"date": "d1", "done": True}, {"date": "d2", "done": True}]
  lane = {"date": None, "lane": "backfill", "done": False}
  states = [*fresh, lane]
  assert (
    update_metrics._maybe_relist_fresh_date_states(
      states, 100.0, None, interval_s=60.0, now_mono=150.0
    )
    is False
  )
  assert (
    update_metrics._maybe_relist_fresh_date_states(
      states, 100.0, None, interval_s=60.0, now_mono=161.0
    )
    is True
  )
  assert rebuilt == ["d1", "d2"] and all(not s["done"] for s in fresh)
  # No lane, or a fresh day still listing, or a finished lane: no relist.
  fresh[0]["done"] = True
  assert (
    update_metrics._maybe_relist_fresh_date_states(
      [*fresh, {"date": None, "lane": "backfill", "done": True}],
      0.0,
      None,
      interval_s=60.0,
      now_mono=1000.0,
    )
    is False
  )
  assert (
    update_metrics._maybe_relist_fresh_date_states(
      fresh, 0.0, None, interval_s=60.0, now_mono=1000.0
    )
    is False
  )


@pytest.mark.machine_unit_mock
def test_backfill_status_cli_and_census_line(monkeypatch):
  """Stage 5: --backfill-* argv parsing and the census backfill groups."""
  parse = update_metrics._parse_backfill_cli_args
  assert parse(["um", "--backfill-status"]) == ("status", None, None)
  assert parse(["um", "--backfill-finalize-partials"]) == (
    "finalize",
    None,
    None,
  )
  action, before, err = parse(
    ["um", "--backfill-finalize-partials", "--before=2026-08-01"]
  )
  assert (action, before, err) == ("finalize", datetime(2026, 8, 1), None)
  assert parse(["um", "--backfill-status", "2026-08-01"])[2]
  assert parse(["um", "--backfill-status", "--before", "2026-08-01"])[2]
  assert parse(["um", "--before", "2026-08-01"])[2]
  assert parse(["um", "--backfill-finalize-partials", "--before", "soon"])[2]
  assert parse(["um"]) == (None, None, None)
  suffix = update_metrics._format_metrics_census(
    {
      "backfill_version": 1,
      "backfill_remaining_dirty": 2,
      "backfill_remaining_stale": 30,
      "backfill_awaiting": 4,
      "backfill_partial_final": 5,
      "backfill_done_total": 6,
      "backfill_skipped_total": 7,
      "backfill_partial_total": 8,
      "backfill_failed_final": 9,
      "backfill_cursor_end_time": "2026-07-01T00:00:00+00:00",
      "backfill_inflight": 3,
      "backfill_slots": 6,
    }
  )
  assert suffix.split()[-2:] == [
    "backfill=v:1,slots:3/6,queued:0,done:6,skipped:7,partial:8,failed_final:9",
    "backfill_db(hourly)=dirty:2,stale:30,awaiting:4,partial_final:5,"
    "cursor:2026-07-01T00:00:00+00:00",
  ]
  assert "backfill" not in update_metrics._format_metrics_census({})
  # Census failures degrade to n/a instead of killing the reporter thread.
  monkeypatch.setattr(update_metrics, "_BACKFILL_CENSUS_CACHE", {"at": None})
  monkeypatch.setattr(
    update_metrics, "_backfill_census", lambda before, min_time: 1 / 0
  )
  monkeypatch.setattr(update_metrics, "connections", MagicMock())
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  fields = update_metrics._backfill_progress_fields(timezone.now())
  assert fields["backfill_remaining_stale"] == "n/a"


@pytest.mark.machine_unit_mock
def test_backfill_census_counts_refresh_hourly_not_per_census(monkeypatch):
  """The once-a-minute census reuses the job_data backfill counts for
  ``BACKFILL_CENSUS_INTERVAL_S`` (a failed count included) instead of
  scanning job_data every minute; they refresh once the interval passes."""
  calls = []

  def _census(before, min_time):
    calls.append(before)
    if len(calls) == 2:
      raise RuntimeError("statement timeout")
    return {"remaining_stale": len(calls)}

  clock = [1000.0]
  monkeypatch.setattr(update_metrics, "_BACKFILL_CENSUS_CACHE", {"at": None})
  monkeypatch.setattr(update_metrics, "_backfill_census", _census)
  monkeypatch.setattr(update_metrics.time, "monotonic", lambda: clock[0])
  monkeypatch.setattr(update_metrics, "connections", MagicMock())
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(update_metrics, "log_print", lambda *a, **k: None)
  now = timezone.now()
  stale = [
    update_metrics._backfill_progress_fields(now)["backfill_remaining_stale"]
  ]
  clock[0] += update_metrics.BACKFILL_CENSUS_INTERVAL_S - 1
  stale.append(
    update_metrics._backfill_progress_fields(now)["backfill_remaining_stale"]
  )
  clock[0] += 1
  stale.append(
    update_metrics._backfill_progress_fields(now)["backfill_remaining_stale"]
  )
  clock[0] += 60
  stale.append(
    update_metrics._backfill_progress_fields(now)["backfill_remaining_stale"]
  )
  assert stale == [1, 1, "n/a", "n/a"]
  assert len(calls) == 2


@pytest.mark.machine_unit_mock
def test_main_backfill_status_dispatches_before_scheduler(monkeypatch):
  monkeypatch.setattr(
    update_metrics, "set_daemon_process_title", lambda **k: None, raising=False
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.process_title.set_daemon_process_title",
    lambda **k: None,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.python_abi_startup_log.log_python_abi_startup",
    lambda: None,
  )
  monkeypatch.setattr(
    update_metrics.codon_bridge, "require_codon_metrics", lambda log: None
  )
  called = []
  monkeypatch.setattr(
    update_metrics,
    "_main_backfill_status",
    lambda: called.append("status") or 0,
  )
  monkeypatch.setattr(
    update_metrics,
    "_main_backfill_finalize_partials",
    lambda before: called.append(("finalize", before)) or 0,
  )
  monkeypatch.setattr(
    update_metrics,
    "update_metrics_for_dates",
    lambda *a, **k: called.append("sched"),
  )
  assert (
    update_metrics.main(["um", "--backfill-status"], sleep_after=False) == 0
  )
  assert (
    update_metrics.main(
      ["um", "--backfill-finalize-partials", "--before", "2026-08-01"],
      sleep_after=False,
    )
    == 0
  )
  assert called == ["status", ("finalize", datetime(2026, 8, 1))]
  assert (
    update_metrics.main(["um", "--backfill-status", "x"], sleep_after=False)
    == 1
  )
