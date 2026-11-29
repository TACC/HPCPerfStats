"""repair_jstamp_deltas keeps its operator CLI flags (no DB needed).

The 2026-11 full repair on hpcperfstats04 ran as an operator per-day loop
outside the repo, so a repo-wide grep finds no caller for these flags; they
are operator surface and must stay parseable.
"""

from __future__ import annotations

import pytest

from hpcperfstats.site.lib.machine.management.commands.repair_jstamp_deltas import (
  Command,
)

pytestmark = pytest.mark.machine_unit_mock


def _parse(*argv: str):
  parser = Command().create_parser("manage.py", "repair_jstamp_deltas")
  return parser.parse_args(list(argv))


def test_operator_flags_parse():
  opts = _parse(
    "--before",
    "2026-11-05T15:18:14",
    "--since",
    "2026-10-01",
    "--until",
    "2026-10-02",
    "--workers",
    "8",
    "--slice-hours",
    "3",
  )
  assert opts.since == "2026-10-01"
  assert opts.until == "2026-10-02"
  assert opts.workers == 8
  assert opts.slice_hours == 3


def test_operator_flag_defaults():
  opts = _parse("--before", "2026-11-05T15:18:14")
  assert opts.workers == 4
  assert opts.slice_hours == 6
  assert opts.since is None and opts.until is None


@pytest.mark.parametrize("flag", ["--sample"])
def test_census_sample_flag_parses(flag: str):
  parser = Command().create_parser("manage.py", "repair_jstamp_deltas")
  known = {a for act in parser._actions for a in act.option_strings}
  assert flag in known
