"""purge_tz_shifted_live_rows flags and helpers (no DB needed)."""

from __future__ import annotations

import datetime as dt
import itertools

import pytest
from django.core.management.base import CommandError

from hpcperfstats.site.lib.machine.management.commands import (
  purge_tz_shifted_live_rows as cmd,
)

pytestmark = pytest.mark.machine_unit_mock


def _parse(*argv: str):
  parser = cmd.Command().create_parser(
    "manage.py", "purge_tz_shifted_live_rows"
  )
  return parser.parse_args(list(argv))


def test_operator_flags_parse_and_default():
  opts = _parse("--start", "2026-12-17T22:54", "--end", "2026-12-18T16:00")
  assert opts.shift_seconds == 21600
  assert opts.workers == 2
  assert opts.apply is False
  assert opts.host == []
  opts = _parse(
    "--start",
    "a",
    "--end",
    "b",
    "--host",
    "h1",
    "--host",
    "h2",
    "--shift-seconds",
    "3600",
    "--workers",
    "4",
    "--apply",
  )
  assert opts.host == ["h1", "h2"]
  assert (opts.shift_seconds, opts.workers, opts.apply) == (3600, 4, True)


def test_start_and_end_are_required():
  with pytest.raises(CommandError):
    _parse("--start", "2026-12-17T22:54")


def test_naive_time_is_utc_and_bad_time_raises():
  assert cmd._parse_time("2026-12-17T16:54-06:00", "--start") == dt.datetime(
    2026, 12, 17, 22, 54, tzinfo=dt.UTC
  )
  assert cmd._parse_time("2026-12-17", "--end").tzinfo == dt.UTC
  with pytest.raises(CommandError, match="--end"):
    cmd._parse_time("yesterday", "--end")


def test_hours_cover_the_window_without_gaps():
  t = dt.datetime(2026, 12, 17, 22, 54, tzinfo=dt.UTC)
  end = t + dt.timedelta(hours=2, minutes=6)
  slices = list(cmd._hours(t, end))
  assert len(slices) == 3
  assert slices[0][0] == t and slices[-1][1] == end
  assert all(a[1] == b[0] for a, b in itertools.pairwise(slices))


def test_twin_window_is_the_row_window_shifted():
  t = dt.datetime(2026, 12, 18, tzinfo=dt.UTC)
  h = dt.timedelta(hours=1)
  shift = dt.timedelta(seconds=21600)
  assert cmd._twin_params("h", t, t + h, shift) == [
    "h",
    t,
    t + h,
    "h",
    t + shift,
    t + h + shift,
    shift,
  ]


def test_match_and_delete_share_one_predicate():
  assert cmd._TWIN_WHERE in cmd._MATCH_SQL
  assert cmd._TWIN_WHERE in cmd._DELETE_SQL
  assert cmd._MATCH_SQL.count("%s") == cmd._DELETE_SQL.count("%s") == 7
  assert "r.value IS NOT DISTINCT FROM p.value" in cmd._TWIN_WHERE


def test_unmatched_host_stamps_no_jobs():
  res = cmd.HostResult("h.example", 10, 0, 0, None, None)
  assert cmd.Command()._mark_jobs(res, True) == 0


def test_short_job_host_names_get_the_fqdn_suffix():
  """hpcperfstats04 job_data.host_list holds short names (c101-001) while
  host_data stores FQDNs: discovery kept only FQDN entries, so a host that
  was quiet lately (not in the Valkey recent list) was skipped silently.
  Short names now take the suffix the FQDNs share."""
  hosts, unresolved = cmd._merge_host_names(
    {"c101-001.h.example"}, {"c101-002", "c101-003.h.example"}
  )
  assert hosts == [
    "c101-001.h.example",
    "c101-002.h.example",
    "c101-003.h.example",
  ]
  assert unresolved == 0


def test_short_names_without_any_fqdn_are_counted_not_dropped_silently():
  hosts, unresolved = cmd._merge_host_names(set(), {"c101-002", "c101-004"})
  assert hosts == [] and unresolved == 2
