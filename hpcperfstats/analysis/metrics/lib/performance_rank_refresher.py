"""
Background thread that keeps ``job_data.performance_sort_rank`` filled.

The writers of rank inputs (metrics persist, failed-final, artifact persist)
refresh the stored rank when they commit. This thread covers everything else
for every job, with no metrics gate (short, skipped, dirty and metric-less
jobs all get a rank):

1. Fill: jobs whose stored rank is NULL (new accounting rows, every job right
   after the column was added), newest ``end_time`` first, one page of
   ``RANK_REFRESH_PAGE`` jids at a time through the partial index
   ``job_data_perf_unranked_idx``.
2. Reconcile lap: when nothing is unranked, one page of the whole table in
   ``jid`` order every ``RECONCILE_INTERVAL_S``, rewriting only rows whose
   stored rank differs from the live one (drift from writers that do not
   refresh, such as the backfill skip stamp or cache invalidation).

A page whose UPDATE raises is bisected; a single jid that still fails is
logged once and left out of the fill for the life of the process, so the fill
never selects the same failing page again. Every query is jid-bounded
(``refresh_job_performance_rank``), and the listing predicates are
``job_data`` columns only.

Attributes:
  FILL_PAUSE_S: Seconds between fill pages (keeps one backend busy, not
    saturated).
  PROGRESS_LOG_INTERVAL_S: Seconds between fill progress lines.
  RECONCILE_INTERVAL_S: Seconds between reconcile pages once the fill is
    done.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from django.db import DatabaseError, close_old_connections, connections

from hpcperfstats.dbload.lib.print_utils import log_print
from hpcperfstats.site.lib.machine.job_list_performance import (
  RANK_REFRESH_PAGE,
  refresh_job_performance_rank,
)
from hpcperfstats.site.lib.machine.models import job_data

FILL_PAUSE_S = 0.5
PROGRESS_LOG_INTERVAL_S = 3600.0
RECONCILE_INTERVAL_S = 5.0


class PerformanceRankRefresher:
  """
  Daemon thread that fills and reconciles the stored Performance rank.

  Attributes:
    _script_name: Script name for the thread title and log role.
    _page: Jids per fill or reconcile page.
    _fill_pause_s: Seconds between fill pages.
    _reconcile_interval_s: Seconds between reconcile pages.
    _should_stop: Extra stop predicate (the daemon's shutdown flag).
    _stop: Event that ends the loop.
    _thread: Worker thread, or None before ``start``.
    _poison: Jids whose rank UPDATE failed alone; left out of the fill.
    _reconcile_after: Last jid of the reconcile lap so far ("" at lap start).
    _stats: Counters: ``filled``, ``reconciled``, ``poison``, ``laps``.
  """

  def __init__(
    self,
    *,
    script_name: str,
    page: int = RANK_REFRESH_PAGE,
    fill_pause_s: float = FILL_PAUSE_S,
    reconcile_interval_s: float = RECONCILE_INTERVAL_S,
    should_stop: Callable[[], bool] = lambda: False,
  ) -> None:
    """
    Create a stopped refresher.

    Args:
      script_name (str): Daemon script name for the thread title.
      page (int): Jids per page.
      fill_pause_s (float): Seconds between fill pages.
      reconcile_interval_s (float): Seconds between reconcile pages.
      should_stop (Callable[[], bool]): Returns True when the daemon shuts
        down.

    Returns:
      None

    Examples:
      >>> PerformanceRankRefresher(script_name="update_metrics.py").snapshot()
      {'filled': 0, 'reconciled': 0, 'poison': 0, 'laps': 0}
    """
    self._script_name = script_name
    self._page = max(1, int(page))
    self._fill_pause_s = max(0.0, float(fill_pause_s))
    self._reconcile_interval_s = max(0.0, float(reconcile_interval_s))
    self._should_stop = should_stop
    self._stop = threading.Event()
    self._thread: threading.Thread | None = None
    self._poison: set[str] = set()
    self._reconcile_after = ""
    self._stats = {"filled": 0, "reconciled": 0, "poison": 0, "laps": 0}

  def _refresh_page(self, jids: list[str], *, only_null: bool) -> int:
    """
    Refresh one page; bisect on a database error down to single jids.

    Args:
      jids (list[str]): Page of job ids.
      only_null (bool): Fill mode (touch NULL ranks only).

    Returns:
      int: Rows whose stored rank changed.

    Examples:
      >>> PerformanceRankRefresher(script_name="x")._refresh_page(
      ...   [], only_null=True
      ... )
      0
    """
    if not jids:
      return 0
    try:
      return refresh_job_performance_rank(jids, only_null=only_null)
    except DatabaseError as exc:
      if len(jids) > 1:
        mid = len(jids) // 2
        return self._refresh_page(
          jids[:mid], only_null=only_null
        ) + self._refresh_page(jids[mid:], only_null=only_null)
      if jids[0] not in self._poison:
        self._poison.add(jids[0])
        self._stats["poison"] = len(self._poison)
        log_print(
          f"performance rank: jid={jids[0]} rank refresh failed, skipped: "
          f"{type(exc).__name__}: {str(exc)[:200]}",
          flush=True,
        )
      return 0

  def fill_once(self) -> int:
    """
    Rank the newest page of unranked jobs (poison jids excluded).

    Returns:
      int: Jids in the page; 0 when no unranked job is left to try.

    Examples:
      >>> PerformanceRankRefresher(
      ...   script_name="x"
      ... ).fill_once()  # doctest: +SKIP
      500
    """
    page = list(
      job_data.objects.filter(performance_sort_rank__isnull=True)
      .exclude(jid__in=self._poison)
      .order_by("-end_time", "-jid")
      .values_list("jid", flat=True)[: self._page]
    )
    self._stats["filled"] += self._refresh_page(page, only_null=True)
    return len(page)

  def reconcile_once(self) -> int:
    """
    Re-rank the next page of the whole table in jid order; wrap at the end.

    Returns:
      int: Jids in the page; 0 when the lap just ended.

    Examples:
      >>> PerformanceRankRefresher(
      ...   script_name="x"
      ... ).reconcile_once()  # doctest: +SKIP
      500
    """
    page = list(
      job_data.objects.filter(jid__gt=self._reconcile_after)
      .order_by("jid")
      .values_list("jid", flat=True)[: self._page]
    )
    if not page:
      self._stats["laps"] += 1
      log_print(
        f"performance rank: reconcile lap {self._stats['laps']} done "
        f"rewritten_total={self._stats['reconciled']} "
        f"poison={len(self._poison)}",
        flush=True,
      )
      self._reconcile_after = ""
      return 0
    self._stats["reconciled"] += self._refresh_page(page, only_null=False)
    self._reconcile_after = page[-1]
    return len(page)

  def _run(self) -> None:
    """
    Fill until nothing is unranked, then reconcile, until stopped.

    A database error outside a page (the listing query) is logged and the
    loop waits one reconcile interval before trying again.

    Returns:
      None

    Examples:
      >>> PerformanceRankRefresher(script_name="x")._run()  # doctest: +SKIP
    """
    from hpcperfstats.dbload.lib.process_title import set_daemon_thread_title

    set_daemon_thread_title(
      "", script_name=self._script_name, role="performance-rank"
    )
    fill_started = last_progress = time.monotonic()
    filling = True
    try:
      while not self._stop.is_set() and not self._should_stop():
        close_old_connections()
        try:
          if self.fill_once():
            if not filling:
              filling, fill_started = True, time.monotonic()
            if time.monotonic() - last_progress >= PROGRESS_LOG_INTERVAL_S:
              last_progress = time.monotonic()
              log_print(
                f"performance rank: filling filled_total="
                f"{self._stats['filled']} poison={len(self._poison)}",
                flush=True,
              )
            self._stop.wait(self._fill_pause_s)
            continue
          if filling:
            filling = False
            log_print(
              f"performance rank: fill done filled_total="
              f"{self._stats['filled']} poison={len(self._poison)} "
              f"elapsed_s={time.monotonic() - fill_started:.0f}",
              flush=True,
            )
          self.reconcile_once()
        except DatabaseError as exc:
          log_print(
            f"performance rank: listing failed: {type(exc).__name__}: "
            f"{str(exc)[:200]}",
            flush=True,
          )
        self._stop.wait(self._reconcile_interval_s)
    finally:
      # Long-lived thread: CONN_MAX_AGE never fires, release its backend.
      connections.close_all()

  def start(self) -> None:
    """
    Start the refresh thread (idempotent).

    Returns:
      None

    Examples:
      >>> PerformanceRankRefresher(script_name="x").start()  # doctest: +SKIP
    """
    if self._thread is None:
      self._thread = threading.Thread(
        target=self._run, name="metrics-performance-rank", daemon=True
      )
      self._thread.start()

  def stop(self, timeout_s: float = 5.0) -> None:
    """
    Ask the thread to stop and wait briefly for it.

    Args:
      timeout_s (float): Join timeout seconds.

    Returns:
      None

    Examples:
      >>> PerformanceRankRefresher(script_name="x").stop()
    """
    self._stop.set()
    if self._thread is not None:
      self._thread.join(timeout=timeout_s)

  def snapshot(self) -> dict[str, Any]:
    """
    Counters since start: rows filled, rows reconciled, poison jids, laps.

    Returns:
      dict[str, Any]: Copy of the counters.

    Examples:
      >>> PerformanceRankRefresher(script_name="x").snapshot()["laps"]
      0
    """
    return dict(self._stats)
