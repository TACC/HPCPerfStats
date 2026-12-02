"""Tests for job list filter_options response builder."""

from unittest.mock import MagicMock, patch

import pytest

from hpcperfstats.site.lib.machine.job_list_filter_options import (
  JOB_LIST_FILTER_OPTIONS_MAX,
  _distinct_string_values,
  build_job_list_filter_options,
)

pytestmark = pytest.mark.machine_unit_mock

_MODULE = "hpcperfstats.site.lib.machine.job_list_filter_options"


def _string_dimension_qs():
  """Queryset mock whose distinct-value SQL is ``SELECT 1`` on ``default``."""
  qs = MagicMock()
  qs.exclude.return_value = qs
  inner = qs.values_list.return_value.order_by.return_value
  inner.db = "default"
  inner.query.sql_with_params.return_value = ("SELECT 1", ("p",))
  return qs


def _connections_returning(values):
  """``connections`` mock whose cursor fetches ``values`` as 1-tuples."""
  conns = MagicMock()
  cursor = conns.__getitem__.return_value.cursor.return_value.__enter__
  cursor.return_value.fetchall.return_value = [(v,) for v in values]
  return conns, cursor.return_value


def test_distinct_string_values_truncates():
  rows = [f"u{i}" for i in range(JOB_LIST_FILTER_OPTIONS_MAX + 5)]
  conns, cursor = _connections_returning(rows)

  with patch(f"{_MODULE}.connections", conns):
    values, truncated = _distinct_string_values(
      _string_dimension_qs(), "username", cap=5
    )

  assert truncated is True
  assert values == ["u0", "u1", "u2", "u3", "u4"]
  sql, params = cursor.execute.call_args.args
  assert "(SELECT 1 OFFSET 0)" in sql
  assert params == ["p", 6]


def test_build_job_list_filter_options_facets_per_dimension():
  calls = []

  def fake_builder(request, exclude_header_dimension=None):
    calls.append(exclude_header_dimension)
    qs = _string_dimension_qs()
    if exclude_header_dimension == "state":
      inner = qs.values_list.return_value.order_by.return_value
      inner.distinct.return_value = [
        "COMPLETED",
        "CANCELLED by 123",
        "RUNNING",
      ]
    return qs, {}, {}, "-end_time"

  request = MagicMock()
  conns, _cursor = _connections_returning(["a"])
  with patch(f"{_MODULE}.connections", conns):
    options = build_job_list_filter_options(request, fake_builder)

  assert set(calls) == {
    "username",
    "account",
    "queue",
    "state",
    "performance_sort_rank",
  }
  assert options["usernames"] == ["a"]
  assert options["states"] == ["completed", "canceled"]
  assert options["truncated"] == {
    "usernames": False,
    "accounts": False,
    "queues": False,
  }


def test_truncated_flags_cover_only_capped_string_dimensions():
  from hpcperfstats.site.lib.machine.openapi_serializers import (
    JobListFilterOptionsTruncatedSerializer,
  )

  assert set(JobListFilterOptionsTruncatedSerializer().fields) == {
    "usernames",
    "accounts",
    "queues",
  }
