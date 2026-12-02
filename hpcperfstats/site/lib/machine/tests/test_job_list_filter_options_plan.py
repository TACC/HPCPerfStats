"""Non-staff filter_options DISTINCT reads only the visible rows (Postgres).

hpcperfstats01 2026-12-02: ``SELECT DISTINCT username ... WHERE (username =
u OR account IN (...)) ORDER BY 1 LIMIT 201`` walked the whole
``job_data_username_idx`` (1,133,145 buffers, 3,296,549 rows removed by
filter) for 19,835 visible jobs; the same for ``account``. On a cold cache
that made the first non-staff ``GET /api/jobs/`` take about 2 minutes.
"""

import pytest
from django.db import connection
from django.db.models import Q
from django.test.utils import CaptureQueriesContext

from hpcperfstats.site.lib.machine.job_list_filter_options import (
  _distinct_major_state_keys,
  _distinct_string_values,
)
from hpcperfstats.site.lib.machine.models import job_data

TOTAL_ROWS = 500_000
VISIBLE_EVERY = 167
VISIBLE_USERS = 40


def _seed_jobs() -> None:
  """Prod-shaped table: many users, one small shared account that is visible.

  Returns:
    None
  """
  with connection.cursor() as cur:
    cur.execute(
      "INSERT INTO job_data (jid, submit_time, start_time, end_time,"
      " username, account, queue, host_list)"
      " SELECT g::text, now(), now(), now(),"
      " CASE WHEN g %% %s = 7 THEN 'v' || (g %% %s) ELSE 'u' || (g %% 5000)"
      " END,"
      " CASE WHEN g %% %s = 7 THEN 'vis' ELSE 'a' || (g %% 300) END,"
      " 'q' || (g %% 20), ARRAY['n1']"
      " FROM generate_series(1, %s) g",
      [VISIBLE_EVERY, VISIBLE_USERS, VISIBLE_EVERY, TOTAL_ROWS],
    )
    cur.execute("ANALYZE job_data")


def _buffers_and_pages(sql: str) -> tuple[int, int]:
  """Return (shared buffers the statement touched, job_data heap pages).

  Args:
    sql (str): Executed SQL with parameters inlined.

  Returns:
    tuple[int, int]: Buffers from EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) of
      the top plan node, and ``pg_relation_size('job_data') / 8192``.
  """
  with connection.cursor() as cur:
    cur.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql)
    plan = cur.fetchone()[0][0]["Plan"]
    cur.execute("SELECT pg_relation_size('job_data') / 8192")
    pages = cur.fetchone()[0]
  return plan["Shared Hit Blocks"] + plan["Shared Read Blocks"], pages


@pytest.mark.django_db
@pytest.mark.parametrize("orm_field", ["username", "account"])
def test_non_staff_distinct_reads_visible_rows_not_whole_index(orm_field):
  _seed_jobs()
  visible = job_data.objects.filter(Q(username="v1") | Q(account__in=["vis"]))
  expected = sorted(set(visible.values_list(orm_field, flat=True)) - {None, ""})

  with CaptureQueriesContext(connection) as ctx:
    values, truncated = _distinct_string_values(visible, orm_field)

  assert (values, truncated) == (expected, False)
  assert len(ctx.captured_queries) == 1
  buffers, pages = _buffers_and_pages(ctx.captured_queries[0]["sql"])
  # The visible rows sit on about TOTAL_ROWS / VISIBLE_EVERY pages; a walk of
  # the whole field index touches every heap page at least once.
  assert buffers < pages / 2, (buffers, pages)


@pytest.mark.django_db
@pytest.mark.parametrize(
  "visible",
  [
    pytest.param(lambda: job_data.objects.none(), id="no-username-session"),
    pytest.param(
      lambda: job_data.objects.filter(account__in=[]), id="empty-in-list"
    ),
  ],
)
def test_distinct_on_empty_result_set_returns_no_values(visible):
  job_data.objects.create(
    jid="e1",
    submit_time="2026-12-01T00:00:00Z",
    start_time="2026-12-01T00:00:00Z",
    end_time="2026-12-01T00:00:00Z",
    username="u1",
    account="a1",
    host_list=["n1"],
  )

  assert _distinct_string_values(visible(), "username") == ([], False)


@pytest.mark.django_db
def test_state_options_ignore_the_job_list_order():
  # The job-list builder hands over a queryset ordered by -end_time; DISTINCT
  # then ran over (state, end_time), one row per job, and timed out for staff
  # (3.3M jobs, hpcperfstats01 2026-12-02).
  with connection.cursor() as cur:
    cur.execute(
      "INSERT INTO job_data (jid, submit_time, start_time, end_time,"
      " username, state, host_list)"
      " SELECT g::text, now(), now(), now() - g * interval '1 minute',"
      " 'u1', CASE WHEN g %% %s = 0 THEN 'COMPLETED' ELSE 'CANCELLED' END,"
      " ARRAY['n1'] FROM generate_series(1, 50) g",
      [2],
    )
  ordered = job_data.objects.order_by("-end_time")

  with CaptureQueriesContext(connection) as ctx:
    states = _distinct_major_state_keys(ordered)

  assert states == ["completed", "canceled"]
  with connection.cursor() as cur:
    cur.execute(ctx.captured_queries[0]["sql"])
    assert len(cur.fetchall()) == 2


@pytest.mark.django_db
def test_non_staff_distinct_truncates_at_cap():
  _seed_jobs()
  visible = job_data.objects.filter(account="vis")

  values, truncated = _distinct_string_values(visible, "username", cap=3)

  assert truncated is True
  assert values == sorted(f"v{i}" for i in range(VISIBLE_USERS))[:3]
