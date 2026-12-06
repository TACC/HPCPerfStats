"""Stored job-list Performance rank: writers, readers, sort order and indexes.

``job_data.performance_sort_rank`` is written only from the live annotation
(``refresh_job_performance_rank``). These tests run against PostgreSQL (the
fingerprint expressions and the expression indexes are PostgreSQL-only).
"""

from __future__ import annotations

import pytest
from django.db import connection
from django.test import RequestFactory
from django.utils import timezone

from hpcperfstats.site.lib.machine import api
from hpcperfstats.site.lib.machine.artifact_readiness_expressions import (
  annotate_job_plots_artifacts_ready,
)
from hpcperfstats.site.lib.machine.job_detail_artifacts import (
  ARTIFACT_KIND_JOB_DETAIL,
  ARTIFACT_KIND_MULTIPRECISION_MIX,
)
from hpcperfstats.site.lib.machine.job_list_filter_options import (
  build_job_list_filter_options,
)
from hpcperfstats.site.lib.machine.job_list_performance import (
  LABEL_UNRANKED,
  MONITORING_GAPS_MIN_DISTINCT_TIMES,
  SHORT_RUNTIME_NO_METRICS_SECONDS,
  annotate_job_list_performance_fields,
  refresh_job_performance_rank,
)
from hpcperfstats.site.lib.machine.job_plot_artifacts import (
  JOB_PLOT_KINDS,
  JOB_PLOT_LAYOUT_NORMAL,
)
from hpcperfstats.site.lib.machine.models import (
  PAYLOAD_ENCODING_GZIP_JSON,
  job_data,
  job_detail_artifact,
  job_plot_artifact,
  metrics_data,
)
from hpcperfstats.site.lib.machine.serializers import JobListSerializer

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _postgresql_only():
  if connection.vendor != "postgresql":
    pytest.skip("fingerprint SQL and expression indexes are PostgreSQL-only")


def _job(jid: str, *, dtc=None, runtime=3600.0, end_offset_s=0.0) -> job_data:
  end = timezone.now() - timezone.timedelta(seconds=end_offset_s)
  return job_data.objects.create(
    jid=jid,
    submit_time=end,
    start_time=end,
    end_time=end,
    runtime=runtime,
    username="u",
    host_list=["h1"],
    metrics_distinct_time_count=dtc,
  )


def _metric(job: job_data, value, name: str = "m") -> None:
  metrics_data.objects.create(
    jid=job, type="t", metric=name, units="u", value=value
  )


def _fresh_artifacts(jid: str) -> None:
  """Write fingerprint-matching plot and detail rows (rank 0 input)."""
  row = annotate_job_plots_artifacts_ready(
    job_data.objects.filter(jid=jid)
  ).values("expected_plot_input_fp", "expected_detail_input_fp")[0]
  for kind in JOB_PLOT_KINDS:
    job_plot_artifact.objects.create(
      jid_id=jid,
      plot_kind=kind,
      layout=JOB_PLOT_LAYOUT_NORMAL,
      payload_compressed=b"",
      payload_encoding=PAYLOAD_ENCODING_GZIP_JSON,
      input_fingerprint=row["expected_plot_input_fp"],
    )
  for kind in (ARTIFACT_KIND_JOB_DETAIL, ARTIFACT_KIND_MULTIPRECISION_MIX):
    job_detail_artifact.objects.create(
      jid_id=jid,
      artifact_kind=kind,
      artifact_scope="",
      payload_compressed=b"",
      payload_encoding=PAYLOAD_ENCODING_GZIP_JSON,
      input_fingerprint=row["expected_detail_input_fp"],
    )


def _one_job_per_rank() -> dict[str, int]:
  """Create jobs r0..r6 whose live rank is the digit; return jid -> rank."""
  r0 = _job("r0", dtc=10)
  _metric(r0, 1.0)
  _fresh_artifacts("r0")
  _metric(_job("r1", dtc=10), 1.0)
  _metric(_job("r2", dtc=MONITORING_GAPS_MIN_DISTINCT_TIMES), None)
  _metric(_job("r3", dtc=2), None)
  _metric(_job("r4", dtc=0), None)
  _job("r5", runtime=SHORT_RUNTIME_NO_METRICS_SECONDS - 1)
  _job("r6", runtime=None)
  return {f"r{rank}": rank for rank in range(7)}


def _stored() -> dict[str, int | None]:
  return dict(job_data.objects.values_list("jid", "performance_sort_rank"))


def _request(params: dict) -> object:
  request = RequestFactory().get("/api/jobs/", params)
  request.session = {"username": "admin", "is_staff": True}
  return request


def test_stored_rank_matches_live_expression():
  expected = _one_job_per_rank()
  live = dict(
    annotate_job_list_performance_fields(job_data.objects.all()).values_list(
      "jid", "live_performance_sort_rank"
    )
  )
  assert live == expected
  assert set(_stored().values()) == {None}
  assert refresh_job_performance_rank(expected) == len(expected)
  assert _stored() == expected
  # Equal rows are not rewritten.
  assert refresh_job_performance_rank(expected) == 0


def test_refresh_only_null_leaves_ranked_rows():
  expected = _one_job_per_rank()
  job_data.objects.filter(jid="r1").update(performance_sort_rank=4)
  assert refresh_job_performance_rank(expected, only_null=True) == 6
  stored = _stored()
  assert stored["r1"] == 4
  assert stored["r6"] == 6


def test_metrics_writers_refresh_rank_on_commit(
  django_capture_on_commit_callbacks,
):
  from hpcperfstats.analysis.metrics.lib import metrics as metrics_module

  job = _job("w1", dtc=None)
  row = {
    "jid": job,
    "type": "t",
    "metric": "m",
    "units": "u",
    "value": 3.0,
    "no_data_reason": None,
  }
  with django_capture_on_commit_callbacks() as callbacks:
    metrics_module._persist_metrics_batch([row], 10)
    assert _stored()["w1"] is None
  assert len(callbacks) == 1
  callbacks[0]()
  assert _stored()["w1"] == 1

  _job("w2", runtime=None)
  with django_capture_on_commit_callbacks(execute=True):
    assert metrics_module.persist_metrics_failed_final("w2", "boom")
  # Catalog rows without values: Too few samples (dtc NULL -> rank 4).
  assert _stored()["w2"] == 4


def test_window_gate_failure_refreshes_rank_after_its_transaction(
  django_capture_on_commit_callbacks,
):
  from hpcperfstats.analysis.metrics.lib import metrics as metrics_module

  job = _job("gate1", dtc=None)
  _metric(job, None)
  job_data.objects.filter(jid="gate1").update(performance_sort_rank=6)
  with django_capture_on_commit_callbacks(execute=True) as callbacks:
    assert metrics_module.persist_window_coverage_gate_failure(
      "gate1", distinct_time_count=2
    )
  assert len(callbacks) == 1
  assert _stored()["gate1"] == 3


def test_ingest_invalidation_leaves_rank():
  from hpcperfstats.site.lib.machine.cache_utils import (
    invalidate_jid_derived_cache_keys,
  )

  expected = _one_job_per_rank()
  refresh_job_performance_rank(expected)
  invalidate_jid_derived_cache_keys(list(expected))
  assert _stored() == expected


def test_new_accounting_row_gets_ranked():
  """``sync_acct`` inserts (bulk with ignore_conflicts, and single rows)
  arrive unranked; the rank thread's fill ranks them."""
  from hpcperfstats.analysis.metrics.lib.performance_rank_refresher import (
    PerformanceRankRefresher,
  )

  now = timezone.now()
  job_data.objects.bulk_create(
    [
      job_data(
        jid="acct-short",
        submit_time=now,
        start_time=now,
        end_time=now,
        runtime=SHORT_RUNTIME_NO_METRICS_SECONDS - 1,
        username="u",
        host_list=["h1"],
      )
    ],
    ignore_conflicts=True,
  )
  _job("acct-long")
  assert _stored() == {"acct-short": None, "acct-long": None}
  refresher = PerformanceRankRefresher(script_name="test")
  assert refresher.fill_once() == 2
  assert refresher.fill_once() == 0
  assert _stored() == {"acct-short": 5, "acct-long": 6}


@pytest.mark.parametrize(
  "params",
  [
    {"order_by": "performance_sort_rank"},
    {"order_by": "-performance_sort_rank"},
    {"performance_sort_rank": "0,2"},
  ],
)
def test_performance_sort_and_filter_sql_have_no_fingerprint(params):
  qs, _fields, _cur, _order = api._build_job_list_queryset_from_request(
    _request(params)
  )
  sql = str(qs.values_list("pk", flat=True).query).lower()
  assert "sha256" not in sql
  assert "performance_sort_rank" in sql
  hist_qs, _nj, _f, _c = api._build_histogram_queryset(_request(params))
  assert "sha256" not in str(hist_qs.query).lower()


def test_sort_puts_unranked_last_in_both_directions():
  expected = _one_job_per_rank()
  refresh_job_performance_rank([j for j in expected if j != "r3"])
  _job("unranked")

  def order(direction: str) -> list[str]:
    qs, *_ = api._build_job_list_queryset_from_request(
      _request({"order_by": f"{direction}performance_sort_rank"})
    )
    return list(qs.values_list("jid", flat=True))

  # r3 stays NULL too: ranks 2-4 share group 2, ordered by jid.
  assert order("") == ["r0", "r1", "r2", "r4", "r5", "r6", "r3", "unranked"]
  assert order("-") == ["r6", "r5", "r4", "r2", "r1", "r0", "unranked", "r3"]


def test_filter_matches_stored_rank_and_skips_unranked():
  expected = _one_job_per_rank()
  refresh_job_performance_rank(expected)
  job_data.objects.filter(jid="r3").update(performance_sort_rank=None)
  qs, *_ = api._build_job_list_queryset_from_request(
    _request({"performance_sort_rank": "3"})
  )
  assert sorted(qs.values_list("jid", flat=True)) == ["r2", "r4"]
  options = build_job_list_filter_options(
    _request({}), api._job_list_filter_options_builder()
  )
  assert [s["sort_rank"] for s in options["performance_statuses"]] == [
    0,
    1,
    2,
    5,
    6,
  ]


@pytest.mark.parametrize(
  ("direction", "index"),
  [("", "job_data_perf_group_asc_idx"), ("-", "job_data_perf_group_desc_idx")],
)
def test_performance_sort_uses_its_index(direction, index):
  qs, *_ = api._build_job_list_queryset_from_request(
    _request({"order_by": f"{direction}performance_sort_rank"})
  )
  sql, params = qs.values_list("pk", flat=True)[:100].query.sql_with_params()
  with connection.cursor() as cursor:
    cursor.execute("SET LOCAL enable_seqscan = off")
    cursor.execute("SET LOCAL enable_sort = off")
    cursor.execute(f"EXPLAIN {sql}", params)
    plan = "\n".join(r[0] for r in cursor.fetchall())
  assert index in plan, plan


def test_unranked_row_badge():
  _metric(_job("badge", dtc=10), 1.0)
  row = annotate_job_list_performance_fields(
    job_data.objects.filter(jid="badge")
  ).get()
  unranked = JobListSerializer(row).data["performance"]
  assert unranked["label"] == LABEL_UNRANKED
  assert unranked["tone"] == "secondary"
  assert unranked["sort_rank"] == 1
  refresh_job_performance_rank(["badge"])
  row = annotate_job_list_performance_fields(
    job_data.objects.filter(jid="badge")
  ).get()
  ranked = JobListSerializer(row).data["performance"]
  assert ranked["label"] != LABEL_UNRANKED
  assert ranked["sort_rank"] == 1
