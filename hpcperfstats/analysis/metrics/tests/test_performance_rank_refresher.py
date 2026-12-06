"""update_metrics rank thread and the artifact-persist rank refresh."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from django.db import DatabaseError, connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from hpcperfstats.analysis.metrics.lib import performance_rank_refresher as prr
from hpcperfstats.site.lib.machine.job_list_performance import (
  SHORT_RUNTIME_NO_METRICS_SECONDS,
  refresh_job_performance_rank,
)
from hpcperfstats.site.lib.machine.models import job_data, metrics_data


def _job(jid: str, **fields) -> job_data:
  now = timezone.now()
  defaults = {
    "submit_time": now,
    "start_time": now,
    "end_time": now,
    "runtime": 3600.0,
    "username": "u",
    "host_list": ["h1"],
  }
  defaults.update(fields)
  return job_data.objects.create(jid=jid, **defaults)


def _stored() -> dict[str, int | None]:
  return dict(job_data.objects.values_list("jid", "performance_sort_rank"))


@pytest.fixture
def _pg(db):
  if connection.vendor != "postgresql":
    pytest.skip("fingerprint SQL is PostgreSQL-only")


@pytest.mark.django_db
@pytest.mark.usefixtures("_pg")
def test_rank_thread_fills_every_job():
  """No metrics gate: short, skipped, dirty, under-min-runtime and
  metric-less jobs are all ranked, newest first, through job_data-only SQL."""
  now = timezone.now()
  _job("short", runtime=SHORT_RUNTIME_NO_METRICS_SECONDS - 1)
  _job("tiny", runtime=5.0, end_time=now - timezone.timedelta(days=30))
  _job("skipped", metrics_skipped_since=now)
  _job("dirty", metrics_dirty_at=now, metrics_distinct_time_count=0)
  metrics_data.objects.create(
    jid_id="dirty", type="t", metric="m", units="u", value=None
  )
  _job("noruntime", runtime=None)
  refresher = prr.PerformanceRankRefresher(script_name="test", page=2)
  with CaptureQueriesContext(connection) as ctx:
    assert refresher.fill_once() == 2
  listing = ctx.captured_queries[0]["sql"].lower()
  assert 'from "job_data"' in listing
  assert "metrics_data" not in listing and "host_data" not in listing
  assert "sha256" not in listing
  assert 'order by "job_data"."end_time" desc' in listing
  while refresher.fill_once():
    pass
  assert _stored() == {
    "short": 5,
    "tiny": 5,
    "skipped": 6,
    "dirty": 4,
    "noruntime": 6,
  }
  assert refresher.snapshot()["filled"] == 5


@pytest.mark.django_db
@pytest.mark.usefixtures("_pg")
def test_rank_thread_reconcile_fixes_drift():
  for jid in ("a", "b", "c"):
    _job(jid, runtime=None)
  refresh_job_performance_rank(["a", "b", "c"])
  job_data.objects.filter(jid="b").update(performance_sort_rank=0)
  refresher = prr.PerformanceRankRefresher(script_name="test", page=2)
  assert refresher.reconcile_once() == 2
  assert refresher.reconcile_once() == 1
  assert refresher.reconcile_once() == 0
  assert _stored() == {"a": 6, "b": 6, "c": 6}
  stats = refresher.snapshot()
  assert stats["reconciled"] == 1
  assert stats["laps"] == 1
  # The next lap starts from the beginning and rewrites nothing.
  assert refresher.reconcile_once() == 2
  assert refresher.snapshot()["reconciled"] == 1


@pytest.mark.django_db
@pytest.mark.usefixtures("_pg")
def test_rank_thread_skips_poison_row(capsys):
  for jid in ("p1", "p2", "p3", "p4"):
    _job(jid, runtime=None)
  real = refresh_job_performance_rank

  def failing(jids, *, only_null=False):
    if "p3" in jids:
      raise DatabaseError("boom on p3")
    return real(jids, only_null=only_null)

  refresher = prr.PerformanceRankRefresher(script_name="test", page=4)
  with patch.object(prr, "refresh_job_performance_rank", side_effect=failing):
    assert refresher.fill_once() == 4
    # The cursor moved past p3: it is not selected again.
    assert refresher.fill_once() == 0
    assert refresher.fill_once() == 0
  assert _stored() == {"p1": 6, "p2": 6, "p3": None, "p4": 6}
  assert refresher.snapshot()["poison"] == 1
  out = capsys.readouterr().out
  assert out.count("jid=p3 rank refresh failed") == 1


@pytest.mark.django_db(databases=[])
def test_refresh_page_bisects_to_the_failing_jid():
  calls = []

  def failing(jids, *, only_null=False):
    calls.append(list(jids))
    if "x" in jids:
      raise DatabaseError("boom")
    return len(jids)

  refresher = prr.PerformanceRankRefresher(script_name="test")
  with patch.object(prr, "refresh_job_performance_rank", side_effect=failing):
    assert refresher._refresh_page(["a", "b", "x", "d"], only_null=True) == 3
  assert ["x"] in calls
  assert refresher.snapshot()["poison"] == 1


@pytest.mark.django_db(databases=[])
def test_artifact_persist_refreshes_rank_once():
  from hpcperfstats.analysis.metrics import update_metrics as um

  pipeline = um._PrewarmPipeline()
  with (
    patch.object(
      um._PrewarmPipeline, "_persist_artifacts", return_value=(1.0, 2.0)
    ) as persist,
    patch.object(um, "refresh_job_performance_rank_on_commit") as refresh,
  ):
    assert pipeline._persist_detail_plot_elapsed("1234", None) == (1.0, 2.0)
  persist.assert_called_once_with("1234", None)
  refresh.assert_called_once_with(["1234"])


@pytest.mark.django_db(databases=[])
def test_artifact_persist_failure_skips_rank_refresh():
  from hpcperfstats.analysis.metrics import update_metrics as um

  with (
    patch.object(
      um._PrewarmPipeline,
      "_persist_artifacts",
      side_effect=DatabaseError("x"),
    ),
    patch.object(um, "refresh_job_performance_rank_on_commit") as refresh,
    pytest.raises(DatabaseError),
  ):
    um._PrewarmPipeline()._persist_detail_plot_elapsed("1234", None)
  refresh.assert_not_called()


@pytest.mark.django_db(databases=[])
def test_continuous_scheduler_runs_the_rank_thread():
  from hpcperfstats.analysis.metrics import update_metrics as um

  started, stopped = [], []

  class _Fake:
    def __init__(self, **kwargs):
      self.kwargs = kwargs

    def start(self):
      started.append(self.kwargs["script_name"])

    def stop(self):
      stopped.append(True)

    def snapshot(self):
      return {}

  shutdown = um.shutdown_requested
  with (
    patch.object(um, "PerformanceRankRefresher", _Fake),
    patch.object(um, "_PublicEfRefresher"),
    patch.object(um, "update_metrics_for_dates"),
    patch.object(um, "sleep_until_shutdown"),
    patch.object(um, "shutdown_requested", [False]) as flag,
  ):
    um.update_metrics_for_dates.side_effect = lambda *a, **k: flag.__setitem__(
      0, True
    )
    assert um._run_continuous_scheduler() == 0
  assert um.shutdown_requested is shutdown
  assert started == [um.UPDATE_METRICS_PROCESS_TITLE]
  assert stopped == [True]


def test_postgres_tests_leave_the_host_unit_run():
  """A test that needs the database carries a django_db mark, so the host
  run (``-m 'not compose_db'``) deselects it instead of failing the session
  database setup for every later test."""
  import subprocess
  import sys

  out = subprocess.run(
    [
      sys.executable,
      "-m",
      "pytest",
      "--collect-only",
      "-q",
      "-p",
      "no:cacheprovider",
      "-m",
      "not compose_db",
      __file__,
    ],
    capture_output=True,
    text=True,
    check=False,
  ).stdout
  assert "test_rank_thread_fills_every_job" not in out
  assert "test_rank_thread_reconcile_fixes_drift" not in out
  assert "test_rank_thread_skips_poison_row" not in out
  assert "test_refresh_page_bisects_to_the_failing_jid" in out
