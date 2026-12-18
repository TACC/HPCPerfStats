"""Every site_smoke truth SQL template runs on the real Timescale schema.

Compose only (``HPCPERFSTATS_COMPOSE_NETWORK=1``, run through
``tests/run_db_pytest_workflow.sh``): seeds a few rows through the ORM, then
runs the T, sampler, drill-down, access, C15 power day bucket, Q1-Q4 and
Performance rank templates through a
read-only smoke session within the statement timeout and checks their
answers, including site time zone day boundaries.
"""

from __future__ import annotations

import os
from datetime import UTC, date, datetime, timedelta

import pytest

from hpcperfstats.tests import site_smoke_import  # noqa: F401

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke import truth_db
from site_smoke.checks import quality
from site_smoke.truth_db import TEMPLATES, TruthDB
# isort: on

pytestmark = [
  pytest.mark.skipif(
    os.environ.get("HPCPERFSTATS_COMPOSE_NETWORK") != "1",
    reason="needs compose Timescale (tests/run_db_pytest_workflow.sh)",
  ),
  pytest.mark.django_db(transaction=True),
]

TZ = "America/Chicago"


@pytest.fixture
def ro_connection():
  """Yield a second connection to the test DB with the smoke libpq options.

  The wrapper keeps the ``default`` alias (Django's test-case guard only
  admits declared aliases) but is not registered in ``connections``, so it
  is a separate link with its own session.
  """
  from django.db import DEFAULT_DB_ALIAS, connection
  from django.db.utils import load_backend
  from site_smoke.smoke_settings import with_read_only_options

  settings_dict = with_read_only_options(
    {DEFAULT_DB_ALIAS: dict(connection.settings_dict)}
  )[DEFAULT_DB_ALIAS]
  wrapper = load_backend(settings_dict["ENGINE"]).DatabaseWrapper(
    settings_dict, DEFAULT_DB_ALIAS
  )
  yield wrapper
  wrapper.close()


@pytest.fixture
def seeded():
  """Seed jobs, metrics, artifacts and host_data; return reference times."""
  from django.utils import timezone

  from hpcperfstats.site.lib.machine.models import (
    host_data,
    job_data,
    job_detail_artifact,
    job_plot_artifact,
    metrics_data,
    public_metrics_artifact,
  )

  now = timezone.now()
  late_utc = datetime(2025, 11, 29, 3, 0, tzinfo=UTC)
  noon_utc = datetime(2025, 11, 29, 18, 0, tzinfo=UTC)

  def job(jid, end, **kw):
    fields = {
      "submit_time": end - timedelta(hours=2),
      "start_time": end - timedelta(hours=1),
      "end_time": end,
      "username": "alice",
      "account": "A",
      "queue": "normal",
      "state": "COMPLETED",
      "nhosts": 1,
      "host_list": ["c1"],
      "node_hrs": 1.0,
    }
    fields.update(kw)
    return job_data.objects.create(jid=jid, **fields)

  job("1001", late_utc)
  job(
    "1002",
    noon_utc,
    nhosts=2,
    host_list=["c1", "c2"],
    host_data_schema_json={"nvidia_gpu": ["util"], "cpu": ["user"]},
    metrics_version=1,
    metrics_distinct_time_count=60,
  )
  job("1003", noon_utc + timedelta(minutes=1), state="FAILED")
  # Runs 23:00-02:00 Chicago (CDT) across the 2025-10-15 midnight.
  job(
    "3001",
    datetime(2025, 10, 15, 7, 0, tzinfo=UTC),
    start_time=datetime(2025, 10, 15, 4, 0, tzinfo=UTC),
    username="carol",
    account="C",
    queue="long",
    node_hrs=3.0,
  )
  job(
    "2001",
    now - timedelta(hours=5),
    username="bob",
    account="B",
    metrics_version=1,
  )
  metrics_data.objects.create(jid_id="1002", type="cpu", metric="x", value=1.0)
  job_detail_artifact.objects.create(
    jid_id="1002",
    artifact_kind="job_detail",
    payload_compressed=b"x",
    payload_encoding="gzip",
    input_fingerprint="f",
  )
  job_plot_artifact.objects.create(
    jid_id="1002",
    plot_kind="summary_plot",
    layout="full",
    payload_compressed=b"x",
    payload_encoding="gzip",
    input_fingerprint="f",
  )
  public_metrics_artifact.objects.create(
    scope="ef_month_daily",
    period_key="2026-11",
    payload_compressed=b"x",
    payload_encoding="gzip",
    input_fingerprint="f",
  )
  sample_time = now - timedelta(hours=1)
  host_data.objects.create(
    time=sample_time,
    host="c1.example",
    jid="2001",
    type="cpu",
    event="user",
    dev="",
    value=1.0,
  )
  return {"now": now, "sample_time": sample_time}


def test_every_template_runs_read_only_within_timeout(
  ro_connection, seeded
) -> None:
  """All templates execute on the real schema and answer correctly."""
  truth = TruthDB(ro_connection, TZ)
  rec: list[dict] = []
  fri, sat = date(2025, 11, 28), date(2025, 11, 29)

  counts = dict(truth.day_counts(rec))
  assert counts[fri] == 1  # 03:00 UTC is the previous evening in Chicago
  assert counts[sat] == 2
  oldest_day = min(counts)
  window_days = (date.today() - oldest_day).days + 2
  assert dict(truth.recent_day_counts(window_days, rec)) == counts
  assert truth.recent_day_counts(1, rec)[0] == (oldest_day, 0)
  assert truth.range_count(fri, fri, rec) == 1
  assert truth.range_count(date(2025, 11, 1), date(2025, 11, 30), rec) == 3
  assert truth.range_day_counts(fri, sat, rec) == {
    "2025-11-28": 1,
    "2025-11-29": 2,
  }
  assert 2025 in truth.years(rec)
  assert truth.day_page_jids(sat, 100, rec) == ["1003", "1002"]
  assert truth.day_special_jobs(sat, ["nvidia_gpu"], rec) == {
    "multi-node": "1002",
    "gpu": "1002",
    "failed": "1003",
    "with-metrics": "1002",
  }
  assert truth.day_typed_job(sat, rec) == "1002"
  assert truth.day_typed_job(fri, rec) is None
  rows = truth.job_rows(["1002", "1001"], rec)
  assert rows["1002"]["schema_types"] == ["cpu", "nvidia_gpu"]
  assert rows["1002"]["host_list"] == ["c1", "c2"]
  assert rows["1001"]["schema_types"] is None
  newest = truth.newest_host_data(rec)
  assert newest["host"] == "c1.example"
  assert newest["time"] == seeded["sample_time"]
  since = seeded["now"] - timedelta(days=1)
  assert truth.user_window_count("bob", since, seeded["now"], rec) == 1
  assert truth.user_window_count("bob", since, since, rec) == 0
  assert truth.jid_outside_accounts("alice", rec) == "2001"
  assert truth.jid_outside_accounts("bob", rec) in {"1001", "1002", "1003"}
  old = datetime(2025, 1, 1, tzinfo=UTC)
  assert truth.visible_metrics_jobs("alice", old, None, 3, rec) == ["1002"]
  gpu = ["nvidia_gpu"]
  assert truth.visible_metrics_jobs("alice", old, gpu, 3, rec) == ["1002"]
  assert truth.visible_metrics_jobs("bob", old, gpu, 3, rec) == []
  assert truth.visible_metrics_jobs("carol", old, None, 3, rec) == []
  recent = seeded["now"] - timedelta(days=1)
  assert truth.visible_metrics_jobs("alice", recent, None, 3, rec) == []

  truth.drill_jid("1002", rec)
  by_name = {e["template"]: e for e in rec}
  assert by_name["DD_JOB_DATA"]["rows"][0]["host_list_len"] == 2
  assert by_name["DD_METRICS_DATA"]["row_count"] == 1
  assert by_name["DD_JOB_DETAIL_ARTIFACT"]["row_count"] == 1
  assert by_name["DD_JOB_PLOT_ARTIFACT"]["row_count"] == 1
  assert truth.drill_day(sat, ["1002"], 100, rec) == {
    "only_db": ["1003"],
    "only_api": [],
  }
  lo = seeded["sample_time"] - timedelta(minutes=1)
  assert len(truth.drill_host("c1.example", lo, seeded["now"], rec)) == 1
  assert truth.drill_facet("user", "alice", rec) == 3
  assert truth.drill_facet("account", "B", rec) == 1
  assert truth.drill_facet("queue", "normal", rec) == 4
  assert truth.drill_pub_period("2026-11", rec)[0]["rebuild_required"] is False

  # node_hrs is weighted by the share of the run inside the local day.
  late = seeded["now"]
  assert truth.power_day_bucket(date(2025, 10, 15), late, rec) == {
    "jobs": 1,
    "node_hours": pytest.approx(2.0),
  }
  assert truth.power_day_bucket(date(2025, 10, 14), late, rec) == {
    "jobs": 1,
    "node_hours": pytest.approx(1.0),
  }
  assert truth.power_day_bucket(fri, late, rec)["jobs"] == 1
  assert truth.power_day_bucket(sat, late, rec)["jobs"] == 2
  cap = datetime(2025, 11, 29, 18, 0, 30, tzinfo=UTC)
  assert truth.power_day_bucket(sat, cap, rec)["jobs"] == 1

  _now, values = quality.compute_quality(truth, rec)
  assert 55 <= values["Q1"].value <= 65
  assert values["Q2"].value == 100.0
  assert values["Q4"].value == pytest.approx(5.0, abs=0.1)
  (rank,) = truth.query(
    "PERF_RANK_COVERAGE",
    {
      "start_hours": quality.Q2_WINDOW_START_HOURS,
      "end_hours": quality.Q2_WINDOW_END_HOURS,
    },
    rec,
  )
  assert (rank["total"], rank["ranked"]) == (1, 0)
  assert rank["oldest_unranked"] == seeded["now"] - timedelta(hours=5)

  ran = {entry["template"] for entry in truth.executed}
  assert ran == set(TEMPLATES)
  assert all("error" not in e for e in truth.executed)
  assert max(e["ms"] for e in truth.executed) < truth_db.STATEMENT_TIMEOUT_MS
