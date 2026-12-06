"""smoke_core log parser on a non-sync signature table, plus core doctests.

``FAKE`` is a tiny daemon profile (``fakedaemon``, ids ``FAKE-*``) the other
``test_smoke_core_*`` modules share: it proves the parser, report, coverage
gate and driver hold no sync_timedb knowledge.
"""

from __future__ import annotations

import doctest
import importlib
from pathlib import Path

import pytest

from hpcperfstats.tests import sync_smoke_import  # noqa: F401

# isort: off
# smoke_core resolves only after sync_smoke_import put tests/ on sys.path.
from smoke_core.logparse import daemon_records, parse_file, parse_lines
from smoke_core.profile import DaemonProfile
from smoke_core.registry import Component
from smoke_core.signature import line, tokens
# isort: on

DOC = "docs/reference/fake.md"
FAKE = DaemonProfile(
  name="fakedaemon",
  part="fake",
  id_prefix="FAKE",
  stdout_tag="fake-smoke",
  title="fakedaemon smoke",
  signatures=(
    line("HEARTBEAT", "census", "heartbeat ", f"{DOC}#heartbeat"),
    *tokens("HEARTBEAT", ("done",), f"{DOC}#heartbeat"),
    line(
      "QUEUE-FULL",
      "forbidden",
      "queue full",
      f"{DOC}#queue-full",
      regex=r"queue full depth=\d+",
      example="queue full depth=9",
    ),
    line("READY", "boot_ready", "ready ", f"{DOC}#ready"),
  ),
  registry=(
    Component("role:main", "role", ("FAKE-ALIVE",), "n/a: x", "n/a: y"),
    Component("role:late", "role", ("FAKE-LATE",), "n/a: x", "n/a: y"),
    Component("role:t2only", "role", ("FAKE-T2",), "n/a: x", "n/a: y"),
  ),
  known_issues=(),
  doc=DOC,
  acknowledged=Path("/nonexistent/acknowledged.json"),
)
LOG = [
  "2026-12-01T08:00:00Z [fakedaemon:main] ready version=1\n",
  "2026-12-01T08:00:30Z [fakedaemon:thread:worker] heartbeat done=4\n",
  "2026-12-01T08:00:31Z [listend:main] heartbeat done=99\n",
  "2026-12-01T08:00:40Z [fakedaemon:main] ERROR: queue full depth=12\n",
  "  Traceback continuation without a timestamp\n",
  "2026-12-01T08:01:00Z [fakedaemon:main] WARNING: slow disk\n",
]


def test_line_signatures_drop_tokens_and_order_by_kind_precedence():
  assert [s.id for s in FAKE.line_signatures] == [
    "QUEUE-FULL",
    "READY",
    "HEARTBEAT",
  ]
  assert FAKE.line_signatures is FAKE.line_signatures


def test_non_sync_table_types_records():
  unparsed: list[str] = []
  recs = parse_lines(LOG, FAKE.line_signatures, unparsed=unparsed)
  assert [(r.script, r.kind) for r in recs] == [
    ("fakedaemon", "boot_ready"),
    ("fakedaemon", "census"),
    ("listend", "census"),
    ("fakedaemon", "forbidden"),
    ("fakedaemon", "warn"),
  ]
  assert recs[1].role == "worker" and recs[1].tokens["done"] == "4"
  assert recs[3].sig_ids == ("QUEUE-FULL",) and recs[3].level == "error"
  assert unparsed == ["  Traceback continuation without a timestamp"]


def test_literal_without_regex_match_does_not_classify():
  (rec,) = parse_lines(
    ["2026-12-01T08:00:00Z [fakedaemon:main] queue full depth=x\n"],
    FAKE.line_signatures,
  )
  assert rec.kind == "other" and rec.sig_ids == ()


def test_daemon_records_keep_only_the_profile_daemon():
  recs = daemon_records(parse_lines(LOG, FAKE.line_signatures), FAKE.name)
  assert {r.script for r in recs} == {"fakedaemon"}
  assert len(recs) == 4


def test_parse_file_with_the_profile_table(tmp_path):
  path = tmp_path / "pipeline.log"
  path.write_text("".join(LOG))
  recs = parse_file(path, FAKE.line_signatures)
  assert sum(r.kind == "census" for r in recs) == 2


@pytest.mark.parametrize(
  "name",
  [
    "signature",
    "logparse",
    "profile",
    "registry",
    "checks",
    "baseline",
    "report",
    "analyze",
  ],
)
def test_core_docstring_examples_pass(name):
  module = importlib.import_module(f"smoke_core.{name}")
  result = doctest.testmod(module, report=False)
  assert result.failed == 0, f"smoke_core.{name}: {result}"
