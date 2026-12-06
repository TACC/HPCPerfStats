"""The job-list page query skips annotation work for rows before the page.

hpcperfstats01 2026-12-05: a non-staff ``GET /api/jobs/?page=138`` took 68 s,
65.8 s of it in one statement: the page SELECT carried the plot and detail
artifact fingerprint annotations (a ``metrics_data`` subquery per row), and
PostgreSQL evaluates the SELECT list for every row the OFFSET skips, so the
cost grew with the page number (13,700 skipped rows at page 138).
"""

import pytest
from django.db import connection
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext

from hpcperfstats.site.lib.machine import api
from hpcperfstats.site.lib.machine.job_list_performance import (
  refresh_job_performance_rank,
)

N_JOBS = 350


def _seed_jobs() -> None:
  """Insert N_JOBS jobs with distinct end times (newest is jid 1).

  Returns:
    None
  """
  with connection.cursor() as cur:
    cur.execute(
      "INSERT INTO job_data (jid, submit_time, start_time, end_time,"
      " username, account, queue, state, host_list)"
      " SELECT g::text, now(), now(), now() - g * interval '1 minute',"
      " 'u1', 'a1', 'q1', 'COMPLETED', ARRAY['n1']"
      " FROM generate_series(1, %s) g",
      [N_JOBS],
    )


@pytest.mark.django_db
def test_job_list_page_query_does_not_annotate_skipped_rows(monkeypatch):
  _seed_jobs()
  monkeypatch.setattr(api, "_require_auth", lambda request: None)
  request = RequestFactory().get(
    "/api/jobs/",
    {"page": "3", "include_filter_options": "0", "offset_cost": "1"},
  )
  request.session = {"username": "u1", "is_staff": True}

  with CaptureQueriesContext(connection) as ctx:
    response = api.job_list(request)

  assert response.status_code == 200
  jids = [row["jid"] for row in response.data["job_list"]]
  assert jids == [str(g) for g in range(201, 301)]
  paged = [q["sql"] for q in ctx.captured_queries if "OFFSET" in q["sql"]]
  assert paged, "no paged statement captured"
  for sql in paged:
    assert "sha256" not in sql, sql[:300]


@pytest.mark.django_db
@pytest.mark.parametrize(
  "order_by", ["-end_time", "performance_sort_rank", "-performance_sort_rank"]
)
def test_job_list_page_matches_the_annotated_queryset_order(
  monkeypatch, order_by
):
  _seed_jobs()
  # Half the jobs ranked, half still unranked (NULL sorts last both ways).
  refresh_job_performance_rank([str(g) for g in range(1, N_JOBS // 2)])
  monkeypatch.setattr(api, "_require_auth", lambda request: None)
  params = {"page": "2", "include_filter_options": "0", "order_by": order_by}
  request = RequestFactory().get("/api/jobs/", params)
  request.session = {"username": "u1", "is_staff": True}
  qs = api._build_job_list_queryset_from_request(
    request,
    extra_excluded_fields=api._JOB_LIST_QUERY_FIELD_EXCLUDES_HISTOGRAM,
  )[0]
  expected = [str(j) for j in qs.values_list("pk", flat=True)[100:200]]

  response = api.job_list(request)

  assert [row["jid"] for row in response.data["job_list"]] == expected
