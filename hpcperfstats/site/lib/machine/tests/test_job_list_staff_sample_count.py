"""Staff-only job_list field: sample_count."""

from unittest.mock import patch

import pytest
from django.test import RequestFactory
from django.utils import timezone

from hpcperfstats.site.lib.machine.models import job_data


def _create_job_for_sample_count(jid, sample_count):
  now = timezone.now()
  return job_data.objects.create(
    jid=jid,
    submit_time=now,
    start_time=now,
    end_time=now,
    runtime=60.0,
    username="u1",
    host_list=["n1.example.com"],
    metrics_distinct_time_count=sample_count,
  )


@pytest.mark.django_db
def test_job_list_includes_sample_count_for_staff():
  from hpcperfstats.site.lib.machine import api

  job = _create_job_for_sample_count("job-list-staff-1", 1234)
  request = RequestFactory().get("/api/job-list/")
  request.session = {"username": "u1", "is_staff": True}

  with (
    patch.object(api, "check_for_tokens", return_value=True),
    patch.object(
      api,
      "_build_job_list_queryset_from_request",
      return_value=(
        job_data.objects.filter(pk=job.pk),
        {},
        None,
        "-end_time",
      ),
    ),
  ):
    response = api.job_list(request)

  assert response.status_code == 200
  assert response.data["job_list"][0]["sample_count"] == 1234


@pytest.mark.django_db
def test_job_list_omits_sample_count_for_non_staff():
  from hpcperfstats.site.lib.machine import api

  job = _create_job_for_sample_count("job-list-staff-2", 99)
  request = RequestFactory().get("/api/job-list/")
  request.session = {"username": "u1", "is_staff": False}

  with (
    patch.object(api, "check_for_tokens", return_value=True),
    patch.object(
      api,
      "_build_job_list_queryset_from_request",
      return_value=(
        job_data.objects.filter(pk=job.pk),
        {},
        None,
        "-end_time",
      ),
    ),
  ):
    response = api.job_list(request)

  assert response.status_code == 200
  assert "sample_count" not in response.data["job_list"][0]


def _job_list_queryset(order_by, is_staff):
  from hpcperfstats.site.lib.machine import api

  request = RequestFactory().get("/api/jobs/", {"order_by": order_by})
  request.session = {"username": "u1", "is_staff": is_staff}
  with patch.object(
    api, "_apply_non_staff_job_visibility", side_effect=lambda qs, _r: qs
  ):
    qs, _fields, _cur, resolved = api._build_job_list_queryset_from_request(
      request
    )
  return qs, resolved


@pytest.mark.machine_unit_mock
@pytest.mark.parametrize(
  "order_by", ["sample_count", "-sample_count", "-metrics_distinct_time_count"]
)
def test_job_list_sample_count_order_ignored_for_non_staff(order_by):
  qs, resolved = _job_list_queryset(order_by, is_staff=False)

  assert resolved == "-end_time"
  assert qs.query.order_by == ("-end_time",)


@pytest.mark.machine_unit_mock
@pytest.mark.parametrize(
  ("order_by", "resolved_order"),
  [
    ("sample_count", "metrics_distinct_time_count"),
    ("-sample_count", "-metrics_distinct_time_count"),
  ],
)
def test_job_list_sample_count_order_kept_for_staff(order_by, resolved_order):
  qs, resolved = _job_list_queryset(order_by, is_staff=True)

  assert resolved == resolved_order
  assert "metrics_distinct_time_count" in str(qs.query.order_by)


@pytest.mark.machine_unit_mock
def test_job_list_rows_strip_sample_count_copy_for_non_staff():
  from hpcperfstats.site.lib.machine import api

  rows = [{"jid": "1", "sample_count": 5}]
  staff = RequestFactory().get("/api/jobs/")
  staff.session = {"is_staff": True}
  non_staff = RequestFactory().get("/api/jobs/")
  non_staff.session = {"is_staff": False}

  assert api._without_staff_sample_count(staff, rows) == rows
  assert api._without_staff_sample_count(non_staff, rows) == [{"jid": "1"}]
  assert rows == [{"jid": "1", "sample_count": 5}]
