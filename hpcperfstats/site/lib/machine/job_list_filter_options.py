"""
Distinct header-filter option values scoped to the current job-list selection.

Attributes:
  JOB_LIST_FILTER_OPTIONS_MAX: Attribute.
  _HEADER_STRING_DIMENSIONS: Attribute.
"""

from __future__ import annotations

from typing import Any

from django.core.exceptions import EmptyResultSet
from django.db import connections

from .job_list_performance import PERFORMANCE_STATUS_BY_SORT_RANK
from .job_list_state_groups import major_state_options_from_raw

JOB_LIST_FILTER_OPTIONS_MAX = 200

_HEADER_STRING_DIMENSIONS = (
  ("usernames", "username"),
  ("accounts", "account"),
  ("queues", "queue"),
)


def _distinct_string_values(
  queryset: Any,
  orm_field: Any,
  cap: Any = JOB_LIST_FILTER_OPTIONS_MAX,
) -> Any:
  """
  Return sorted distinct non-empty string values, capped with truncation flag.

  Args:
    queryset (Any): Queryset passed to this helper.
    orm_field (Any): Orm field passed to this helper.
    cap (Any): Max distinct values returned. Tests pass a small cap to
      exercise truncation; production uses ``JOB_LIST_FILTER_OPTIONS_MAX``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _distinct_string_values(None, None, None)  # doctest: +SKIP
  """
  qs = (
    queryset.exclude(**{f"{orm_field}__isnull": True})
    .exclude(**{orm_field: ""})
    .values_list(orm_field, flat=True)
    .order_by()
  )
  try:
    sql, params = qs.query.sql_with_params()
  except EmptyResultSet:
    return [], False
  # A plain DISTINCT ... ORDER BY ... LIMIT over the filter lets PostgreSQL
  # walk the whole field index and filter every row of the table. OFFSET 0
  # keeps the subquery separate, so it reads only the matching rows and
  # sorts their distinct values.
  with connections[qs.db].cursor() as cursor:
    cursor.execute(
      f"SELECT DISTINCT v FROM ({sql} OFFSET 0) AS s (v) ORDER BY 1 LIMIT %s",
      [*params, cap + 1],
    )
    values = [row[0] for row in cursor.fetchall()]
  truncated = len(values) > cap
  if truncated:
    values = values[:cap]
  return values, truncated


def _distinct_major_state_keys(queryset: Any) -> Any:
  """
  Return major terminal state group keys present in *queryset* (max five).

  Args:
    queryset (Any): Queryset passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _distinct_major_state_keys(None)  # doctest: +SKIP
  """
  raw_states = (
    queryset.exclude(state__isnull=True)
    .exclude(state="")
    .values_list("state", flat=True)
    .order_by()
    .distinct()
  )
  return major_state_options_from_raw(raw_states)


def build_job_list_filter_options(
  request: Any,
  build_queryset_from_request: Any,
) -> Any:
  """
  Faceted filter options for the job list header toolbar.

  For each dimension, options come from the queryset with all active filters
  except that dimension (so chips can be toggled off/on without empty lists).

  Args:
    request (Any): Request passed to this helper.
    build_queryset_from_request (Any): Build queryset from request passed to
    this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> build_job_list_filter_options(None, None)  # doctest: +SKIP
  """
  truncated = {
    "usernames": False,
    "accounts": False,
    "queues": False,
  }
  options = {
    "usernames": [],
    "accounts": [],
    "queues": [],
    "states": [],
    "performance_statuses": [],
    "truncated": truncated,
  }

  for response_key, orm_field in _HEADER_STRING_DIMENSIONS:
    qs, _fields, _cur, _order = build_queryset_from_request(
      request,
      exclude_header_dimension=orm_field,
    )
    values, is_truncated = _distinct_string_values(qs, orm_field)
    options[response_key] = values
    truncated[response_key] = is_truncated

  state_qs, _fields, _cur, _order = build_queryset_from_request(
    request,
    exclude_header_dimension="state",
  )
  options["states"] = _distinct_major_state_keys(state_qs)

  perf_qs, _fields, _cur, _order = build_queryset_from_request(
    request,
    exclude_header_dimension="performance_sort_rank",
  )
  rank_rows = (
    perf_qs.values_list("performance_sort_rank", flat=True)
    .distinct()
    .order_by("performance_sort_rank")
  )
  ranks_present = {rank for rank in rank_rows if rank is not None}
  # One facet per UI label; shared Too-few ranks (2-4) collapse to the lowest
  # present designation (filter expands via expand_performance_sort_ranks_for_filter).
  seen_labels = set()
  statuses = []
  for rank, label in PERFORMANCE_STATUS_BY_SORT_RANK:
    if rank not in ranks_present or label in seen_labels:
      continue
    seen_labels.add(label)
    statuses.append({"sort_rank": rank, "label": label})
  options["performance_statuses"] = statuses
  return options
