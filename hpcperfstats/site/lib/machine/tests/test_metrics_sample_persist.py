"""Tests for metrics_distinct_time_count persistence and metrics_data upsert."""

from contextlib import nullcontext
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone

from hpcperfstats.analysis.metrics.lib import metrics as metrics_module
from hpcperfstats.analysis.metrics.lib.metrics import _persist_metrics_batch


@pytest.fixture
def sample_metric_row():
  job = MagicMock()
  job.jid = "j1"
  return {
    "jid": job,
    "type": "cpu",
    "metric": "avg_cpuusage",
    "units": "#cores",
    "value": 1.0,
    "no_data_reason": None,
  }


@pytest.mark.django_db(databases=[])
def test_persist_metrics_batch_sets_metrics_distinct_time_count(
  sample_metric_row, monkeypatch
):
  """bulk_update job_data with metrics_distinct_time_count after metrics write."""
  job_row = MagicMock()
  job_row.jid = "j1"

  with (
    patch.object(
      metrics_module.metrics_data.objects,
      "bulk_create",
    ) as mock_bulk_create,
    patch.object(metrics_module.metrics_data.objects, "filter"),
    patch.object(
      metrics_module.metrics_data.objects,
      "bulk_update",
    ) as mock_bulk_update,
    patch.object(
      metrics_module.job_data.objects,
      "filter",
      return_value=[job_row],
    ) as mock_jd_filter,
    patch.object(
      metrics_module.job_data.objects,
      "bulk_update",
    ) as mock_jd_bulk_update,
    patch.object(
      metrics_module.transaction,
      "atomic",
      MagicMock(return_value=nullcontext()),
    ),
  ):
    _persist_metrics_batch([sample_metric_row], 42)

  mock_jd_filter.assert_called()
  mock_jd_bulk_update.assert_called_once()
  bulk_args, _bulk_kw = mock_jd_bulk_update.call_args
  # The provenance stamp rides the same bulk_update as the sample count.
  assert bulk_args[1] == [
    "metrics_distinct_time_count",
    "metrics_version",
    "metrics_skipped_since",
  ]
  assert job_row.metrics_distinct_time_count == 42
  assert job_row.metrics_version == metrics_module.METRICS_CONTRACT_VERSION
  assert job_row.metrics_skipped_since is None
  mock_bulk_create.assert_called_once()
  _rows, kwargs = mock_bulk_create.call_args
  assert kwargs["update_conflicts"] is True
  assert kwargs["unique_fields"] == ["jid", "type", "metric"]
  assert kwargs["update_fields"] == [
    "units",
    "value",
    "no_data_reason",
    "no_data_codes",
  ]
  mock_bulk_update.assert_not_called()


@pytest.mark.django_db(databases=[])
def test_persist_metrics_batch_skips_job_update_when_distinct_none(
  sample_metric_row, monkeypatch
):
  """distinct_time_count=None does not call job_data.bulk_update for sample count."""
  with (
    patch.object(
      metrics_module.metrics_data.objects,
      "bulk_create",
    ),
    patch.object(metrics_module.metrics_data.objects, "filter"),
    patch.object(
      metrics_module.metrics_data.objects,
      "bulk_update",
    ),
    patch.object(
      metrics_module.job_data.objects,
      "filter",
    ) as mock_jd_filter,
    patch.object(
      metrics_module.job_data.objects,
      "bulk_update",
    ) as mock_jd_bulk_update,
    patch.object(
      metrics_module.transaction,
      "atomic",
      MagicMock(return_value=nullcontext()),
    ),
  ):
    _persist_metrics_batch([sample_metric_row], None)

  mock_jd_filter.assert_not_called()
  mock_jd_bulk_update.assert_not_called()


@pytest.mark.django_db(databases=[])
def test_persist_metrics_batch_coerces_list_metric_fields(
  sample_metric_row, monkeypatch
):
  """List-like type/metric/units should be coerced to stable strings."""
  row = dict(sample_metric_row)
  row["type"] = ["cpu", "agg"]
  row["metric"] = ["avg_cpuusage", "peak_cpuusage"]
  row["units"] = ["#cores", "max"]
  with (
    patch.object(
      metrics_module.metrics_data.objects,
      "bulk_create",
    ) as mock_bulk_create,
    patch.object(metrics_module.metrics_data.objects, "filter"),
    patch.object(
      metrics_module.job_data.objects,
      "filter",
      return_value=[],
    ),
    patch.object(
      metrics_module.transaction,
      "atomic",
      MagicMock(return_value=nullcontext()),
    ),
  ):
    _persist_metrics_batch([row], None)

  rows = mock_bulk_create.call_args.args[0]
  assert len(rows) == 1
  assert rows[0].type == "cpu,agg"
  assert rows[0].metric == "avg_cpuusage,peak_cpuusage"
  assert rows[0].units == "#cores,max"


@pytest.mark.django_db(databases=[])
def test_persist_metrics_batch_coerces_list_like_jid(
  sample_metric_row, monkeypatch
):
  """List-like jid payloads should not crash set/dict key construction."""
  row = dict(sample_metric_row)
  bad_job = MagicMock()
  bad_job.jid = ["j1", "part"]
  row["jid"] = bad_job
  with (
    patch.object(
      metrics_module.metrics_data.objects,
      "bulk_create",
    ) as mock_bulk_create,
    patch.object(metrics_module.metrics_data.objects, "filter"),
    patch.object(
      metrics_module.job_data.objects,
      "filter",
      return_value=[],
    ),
    patch.object(
      metrics_module.transaction,
      "atomic",
      MagicMock(return_value=nullcontext()),
    ),
  ):
    _persist_metrics_batch([row], None)

  rows = mock_bulk_create.call_args.args[0]
  assert len(rows) == 1
  assert rows[0].jid_id == "j1,part"


@pytest.mark.django_db
def test_persist_metrics_batch_upserts_same_key():
  """Second persist with same (jid, type, metric) updates one row (ON CONFLICT)."""
  from hpcperfstats.site.lib.machine.models import job_data, metrics_data

  now = timezone.now()
  j = job_data.objects.create(
    jid="upsert_metrics_row",
    submit_time=now,
    start_time=now,
    end_time=now,
    username="u1",
    host_list=["h1"],
  )
  row = {
    "jid": j,
    "type": "cpu",
    "metric": "avg_cpuusage",
    "units": "#cores",
    "value": 1.0,
    "no_data_reason": None,
  }
  _persist_metrics_batch([row], None)
  assert metrics_data.objects.filter(jid_id=j.jid).count() == 1
  row["value"] = 2.0
  _persist_metrics_batch([row], None)
  assert metrics_data.objects.filter(jid_id=j.jid).count() == 1
  assert (
    metrics_data.objects.get(jid_id=j.jid, metric="avg_cpuusage").value == 2.0
  )


@pytest.mark.django_db
def test_persist_metrics_batch_dedupes_duplicate_keys_in_one_batch():
  """Last row wins for duplicate (jid, type, metric) in a single batch."""
  from hpcperfstats.site.lib.machine.models import job_data, metrics_data

  now = timezone.now()
  j = job_data.objects.create(
    jid="dedupe_metrics_batch",
    submit_time=now,
    start_time=now,
    end_time=now,
    username="u1",
    host_list=["h1"],
  )
  _persist_metrics_batch(
    [
      {
        "jid": j,
        "type": "cpu",
        "metric": "avg_cpuusage",
        "units": "#cores",
        "value": 1.0,
        "no_data_reason": None,
      },
      {
        "jid": j,
        "type": "cpu",
        "metric": "avg_cpuusage",
        "units": "#cores",
        "value": 3.0,
        "no_data_reason": None,
      },
    ],
    None,
  )
  assert (
    metrics_data.objects.filter(jid_id=j.jid, metric="avg_cpuusage").count()
    == 1
  )
  assert (
    metrics_data.objects.get(jid_id=j.jid, metric="avg_cpuusage").value == 3.0
  )


def _job(jid):
  from hpcperfstats.site.lib.machine.models import job_data

  now = timezone.now()
  return job_data.objects.create(
    jid=jid,
    submit_time=now,
    start_time=now,
    end_time=now,
    username="u1",
    host_list=["h1"],
  )


def _metric_row(job, typ, metric, value, reason=None):
  return {
    "jid": job,
    "type": typ,
    "metric": metric,
    "units": "%",
    "value": value,
    "no_data_reason": reason,
  }


def _rows_of(job, metric):
  from hpcperfstats.site.lib.machine.models import metrics_data

  return sorted(
    metrics_data.objects.filter(jid_id=job.jid, metric=metric).values_list(
      "type", "value"
    )
  )


@pytest.mark.django_db
def test_persist_metrics_batch_drops_row_of_metric_under_another_type():
  """A recompute whose metric resolves to another type keeps one row per
  (jid, metric): the row under the old type goes (every recomputed job on
  hpcperfstats04 kept a NULL ``imc`` dram_bw_node_imbalance row beside the
  resolved ``host_cpu_hw`` value); other jobs' rows stay."""
  j, k = _job("retype_a"), _job("retype_b")
  dram = "dram_bw_node_imbalance"
  _persist_metrics_batch(
    [
      _metric_row(j, "imc", dram, None, "No usable DRAM telemetry"),
      _metric_row(j, "cpu", "avg_cpuusage", 1.0),
      _metric_row(k, "imc", dram, None, "No usable DRAM telemetry"),
    ],
    None,
  )
  _persist_metrics_batch(
    [
      _metric_row(j, "host_cpu_hw", dram, 41.7),
      _metric_row(j, "cpu", "avg_cpuusage", 2.0),
    ],
    None,
  )
  assert _rows_of(j, dram) == [("host_cpu_hw", 41.7)]
  assert _rows_of(j, "avg_cpuusage") == [("cpu", 2.0)]
  assert _rows_of(k, dram) == [("imc", None)]


@pytest.mark.django_db
def test_persist_metrics_failed_final_keeps_one_row_per_metric():
  """The failed-final fill skips a metric the job already has under a type
  other than the catalog's, so no NULL catalog row sits beside it."""
  j = _job("retype_failed_final")
  dram = "dram_bw_node_imbalance"
  _persist_metrics_batch([_metric_row(j, "host_cpu_hw", dram, 5.0)], None)
  assert metrics_module.persist_metrics_failed_final(j.jid, "boom") is True
  assert _rows_of(j, dram) == [("host_cpu_hw", 5.0)]
  assert _rows_of(j, "avg_cpuusage")[0][1] is None


@pytest.mark.django_db(databases=[])
def test_persist_metrics_batch_writes_host_data_schema(sample_metric_row):
  """S4: the worker's schema lands on job_data in the persist transaction."""
  qs = MagicMock()
  with (
    patch.object(metrics_module.metrics_data.objects, "bulk_create"),
    patch.object(metrics_module.metrics_data.objects, "filter"),
    patch.object(metrics_module.job_data.objects, "filter", return_value=qs),
    patch.object(
      metrics_module.transaction,
      "atomic",
      MagicMock(return_value=nullcontext()),
    ),
  ):
    _persist_metrics_batch(
      [sample_metric_row], None, host_data_schema={"cpu": ["user"]}
    )
  qs.update.assert_called_once_with(host_data_schema_json={"cpu": ["user"]})


@pytest.mark.django_db(databases=[])
def test_persist_metrics_payload_forwards_host_data_schema(sample_metric_row):
  """S4: _persist_metrics_payload hands the worker schema to the batch."""
  seen = {}

  def _capture(rows, distinct, **kwargs):
    seen.update(kwargs)

  with (
    patch.object(metrics_module, "_persist_metrics_batch", _capture),
    patch.object(
      metrics_module, "run_with_db_retry", lambda fn, attempts: fn()
    ),
  ):
    out = metrics_module._persist_metrics_payload(
      {
        "jid": "j1",
        "status": "ok",
        "rows": [sample_metric_row],
        "distinct_time_count": 3,
        "host_data_schema": {"mem": ["used"]},
      }
    )
  assert out["ok"] is True
  assert seen["host_data_schema"] == {"mem": ["used"]}


@pytest.mark.django_db(databases=[])
def test_persist_metrics_batch_clears_dirty_stamps_set_before_compute(
  sample_metric_row,
):
  """C2: a recompute clears metrics_dirty_at only up to its own start."""
  qs = MagicMock()
  started = timezone.now()
  with (
    patch.object(metrics_module.metrics_data.objects, "bulk_create"),
    patch.object(metrics_module.metrics_data.objects, "filter"),
    patch.object(
      metrics_module.job_data.objects, "filter", return_value=qs
    ) as mock_filter,
    patch.object(
      metrics_module.transaction,
      "atomic",
      MagicMock(return_value=nullcontext()),
    ),
  ):
    _persist_metrics_batch(
      [sample_metric_row], None, compute_started_at=started
    )
  mock_filter.assert_called_with(pk__in=["j1"], metrics_dirty_at__lte=started)
  qs.update.assert_called_with(metrics_dirty_at=None)


@pytest.mark.django_db(databases=[])
def test_mark_jids_metrics_dirty_stamps_never_processed_jobs_outside_window():
  """Stage 2: in-window only processed jobs; older than the window every
  ended job (the archive backlog reaching a never-computed job hands it to
  the backfill lane); running jobs and existing stamps are left alone."""
  from hpcperfstats.site.lib.machine import cache_utils, models

  qs = MagicMock()
  qs.filter.return_value = qs
  qs.update.return_value = 2
  before = timezone.now()
  with patch.object(models.job_data.objects, "filter", return_value=qs) as f:
    assert cache_utils.mark_jids_metrics_dirty(["a", "b", None]) == 2
  kwargs = f.call_args.kwargs
  assert kwargs["jid__in"] == ["a", "b"]
  assert kwargs["metrics_dirty_at__isnull"] is True
  assert before <= kwargs["end_time__lt"] <= timezone.now()
  # The processed-or-older-than-window rule is a single OR on the queryset.
  (q_arg,), _ = qs.filter.call_args
  sql_children = set(q_arg.children)
  assert ("metrics_distinct_time_count__isnull", False) in sql_children
  older = [c for c in q_arg.children if c[0] == "end_time__lt"]
  assert len(older) == 1
  window_days = cache_utils.METRICS_FRESH_WINDOW_DAYS
  expected = kwargs["end_time__lt"] - timedelta(days=window_days)
  assert older[0][1] == expected
  assert q_arg.connector == "OR"
  assert cache_utils.mark_jids_metrics_dirty([]) == 0


def test_cache_utils_fresh_window_days_matches_update_metrics_window():
  """The stamp's window constant must track DEFAULT_METRICS_RANGE_DAYS."""
  from hpcperfstats.analysis.metrics import update_metrics
  from hpcperfstats.site.lib.machine import cache_utils

  assert (
    cache_utils.METRICS_FRESH_WINDOW_DAYS
    == update_metrics.DEFAULT_METRICS_RANGE_DAYS
  )


@pytest.mark.django_db(databases=[])
def test_mark_jids_metrics_dirty_skips_jobs_below_min_runtime():
  """update_metrics never lists jobs shorter than METRICS_MIN_RUNTIME_S, so
  a stamp on one is never consumed and Admin Monitor / the smoke saw it
  forever. The stamp uses the same rule as the listing: runtime below the
  minimum is excluded, NULL runtime is kept (``~Q(runtime__lt=...)``)."""
  from django.db.models import Q

  from hpcperfstats.site.lib.machine import cache_utils, models

  qs = MagicMock()
  qs.filter.return_value = qs
  qs.update.return_value = 1
  with patch.object(models.job_data.objects, "filter", return_value=qs) as f:
    assert cache_utils.mark_jids_metrics_dirty(["a"]) == 1
  assert ~Q(runtime__lt=cache_utils.METRICS_MIN_RUNTIME_S) in f.call_args.args


@pytest.mark.django_db(databases=[])
def test_mark_overlapping_jobs_metrics_dirty_skips_jobs_below_min_runtime():
  """The overlap stamp (sacct ingest) skips short jobs like the listing."""
  from hpcperfstats.site.lib.machine import cache_utils

  cursor = MagicMock()
  cursor.rowcount = 0
  conn = MagicMock()
  conn.ops.quote_name.side_effect = lambda n: f'"{n}"'
  conn.cursor.return_value.__enter__.return_value = cursor
  with patch("django.db.connection", conn):
    cache_utils.mark_overlapping_jobs_metrics_dirty(["n1"])
  sql, params = cursor.execute.call_args.args
  assert "AND (o.runtime IS NULL OR o.runtime >= %s)" in sql
  assert cache_utils.METRICS_MIN_RUNTIME_S in params


@pytest.mark.django_db(databases=[])
def test_update_metrics_listing_min_time_is_the_shared_constant():
  """update_metrics' listing threshold is cache_utils.METRICS_MIN_RUNTIME_S
  (one value for the listing, the dirty stamps and Admin Monitor Q2)."""
  import inspect

  from hpcperfstats.analysis.metrics import update_metrics as um
  from hpcperfstats.site.lib.machine import cache_utils

  assert cache_utils.METRICS_MIN_RUNTIME_S == 300
  assert um.METRICS_MIN_RUNTIME_S is cache_utils.METRICS_MIN_RUNTIME_S
  src = inspect.getsource(um)
  assert "min_time = METRICS_MIN_RUNTIME_S" in src
  for literal in ("min_time = 300", '"min_time", 300', "runtime__lt=300"):
    assert literal not in src, literal
  seen = []
  with patch.object(
    um,
    "_iter_dirty_catchup_pks",
    side_effect=lambda before, min_time, n: seen.append(min_time) or iter(()),
  ):
    um._rebuild_date_listing_iter(
      {"date": None, "dirty_before": object()}, None
    )
  assert seen == [cache_utils.METRICS_MIN_RUNTIME_S]
