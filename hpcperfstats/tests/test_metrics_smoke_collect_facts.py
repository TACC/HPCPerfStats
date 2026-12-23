"""metrics_smoke collect_facts.py: template shaping, skips, bundle contract.

The collector only runs concatenated after ``tests/smoke_core/collector_base.py``
and ``tests/smoke_core/readonly_db.py`` (``facts_bundle metrics``: one stdin
program for ``python3 -I -`` in the pipeline container), so these tests
compile that same bundle and drive its section builders with a fake
session that answers per template name. The last-exit section reads a temp
directory; the transport test pipes the bundle into ``python3 -I -`` with a
Django settings module that cannot load, so every DB section must come back
``skipped`` and the document must still validate.
"""

from __future__ import annotations

import ast
import json
import os
import re
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from hpcperfstats.tests.sync_smoke_import import CHECKOUT_ROOT, HARNESS_PARENT
from hpcperfstats.tests.test_smoke_collector_base import bundle_source

# isort: off
# metrics_smoke resolves only after sync_smoke_import put it on sys.path.
from metrics_smoke import components as C
# isort: on

COLLECTOR_PATH = HARNESS_PARENT / "metrics_smoke" / "collect_facts.py"
SCHEMA = json.loads(
  (HARNESS_PARENT / "metrics_smoke" / "facts_schema.json").read_text()
)
PKG = CHECKOUT_ROOT / "hpcperfstats"
UPDATE_METRICS = PKG / "analysis" / "metrics" / "update_metrics.py"
METRICS_LIB = PKG / "analysis" / "metrics" / "lib" / "metrics.py"
MACHINE = PKG / "site" / "lib" / "machine"
ADMIN_Q = MACHINE / "admin_monitor_data_quality.py"
MODELS = MACHINE / "models.py"
GATE_REASON = "Insufficient Data For Metrics Processing"
NOW = datetime(2026, 12, 5, 18, 0, tzinfo=UTC)
TODAY = NOW.replace(hour=0)
DB_SECTIONS = (
  "fresh_coverage",
  "backfill",
  "failed_final",
  "partial_final",
  "artifacts",
  "backfill_cursor",
  "nvidia_gpu_flops_rows",
  "opa_traffic",
  "power_metrics",
  "late_rows",
)
POWER_TEMPLATES = ("power_metrics_jobs", "power_metrics_rows")


def _bundle_source() -> str:
  """Return the program the wrapper pipes into the pipeline container."""
  return bundle_source("metrics").decode("utf-8")


@pytest.fixture(scope="module")
def ns() -> dict[str, Any]:
  """Namespace of the compiled bundle (``__main__`` guard not taken)."""
  namespace: dict[str, Any] = {"__name__": "metrics_facts_bundle"}
  code = compile(_bundle_source(), "metrics_facts_bundle", "exec")
  exec(code, namespace)
  return namespace


def _rows() -> dict[str, list[dict]]:
  """Healthy result rows per template (calibration-sized values)."""
  return {
    "fresh_coverage": [
      {
        "jobs": 2922,
        "with_version": 1875,
        "gate_failed": 12,
        "gate_no_telemetry": 9,
        "at_contract": 1875,
        "above_contract": 0,
        "min_version": 19,
        "max_version": 19,
      }
    ],
    "backfill_null": [{"n": 100_000}],
    "backfill_below_contract": [{"n": 4321}],
    "backfill_dirty": [
      {"n": 510, "oldest": datetime(2026, 10, 31, 3, tzinfo=UTC)}
    ],
    "job_data_estimate": [
      {
        "reltuples": 3_300_000,
        "null_frac": 0.93,
        "most_common_vals": "{18,19}",
        "most_common_freqs": [0.05, 0.01],
      }
    ],
    "failed_final": [{"n_jobs": 1}],
    "partial_final": [{"fresh_window": 12, "backfill_before_quiescence": 0}],
    "artifacts": [
      {
        "jobs": 2922,
        "gate_failed": 12,
        "done": 1875,
        "done_with_plot": 1800,
        "done_with_detail": 1870,
      }
    ],
    "backfill_cursor": [
      {
        "value": '{"end_time": "2026-08-01T00:00:00+00:00", "jid": "9"}',
        "updated_at": datetime(2026, 12, 3, 11, 1, tzinfo=UTC),
      }
    ],
    "nvidia_gpu_flops_rows": [
      {
        "devices": 32,
        "with_flops": 32,
        "short": 0,
        "missing_rows": 0,
        "examples": None,
      }
    ],
    "opa_traffic": [
      {
        "ports": 6,
        "rows": 36,
        "sentinel_rows": 0,
        "counting": 6,
        "flat_zero": 0,
        "sentinel_only": 0,
        "flat_zero_examples": None,
        "sentinel_only_examples": None,
      }
    ],
    "power_metrics_jobs": [
      {
        "jobs": 40,
        "node_expected": 30,
        "node_missing": 0,
        "node_missing_example": None,
        "cpu_expected": 35,
        "cpu_with_value": 33,
      }
    ],
    "power_metrics_rows": [
      {"metric": "node_gflop_per_wh", "with_value": 30, "with_reason": 10},
      {"metric": "cpu_energy_wh", "with_value": 33, "with_reason": 7},
    ],
    "late_rows": [
      {"jid": "8", "end_time": datetime(2026, 12, 5, 9, tzinfo=UTC), "late": 0},
      {"jid": "7", "end_time": datetime(2026, 12, 5, 8, tzinfo=UTC), "late": 1},
    ],
  }


class FakeSession:
  """Answers each template from a table; records runs like the real one."""

  def __init__(
    self, rows: dict[str, list[dict]], raises: dict[str, Exception] | None
  ) -> None:
    self.rows = rows
    self.raises = raises or {}
    self.executed: list[dict] = []

  def run(self, label: str, sql: str, params: dict[str, Any]) -> list[dict]:
    self.executed.append({"template": label, "sql": sql, "params": params})
    if label in self.raises:
      raise self.raises[label]
    return self.rows[label]


def _document(
  ns: dict[str, Any],
  *,
  rows: dict[str, list[dict]] | None = None,
  raises: dict[str, Exception] | None = None,
  contract: int | None = 20,
  reason: str | None = "Metrics computation failed repeatedly",
  gate_reason: str | None = GATE_REASON,
  quiescence: float | None = 7.0,
  archive_dir: str | None = None,
  db_down: str | None = None,
  host_name_ext: str | None = "example.edu",
) -> tuple[dict, FakeSession]:
  """Build one facts document with a fake session; JSON round-trip it."""
  session = FakeSession(rows if rows is not None else _rows(), raises)
  db = ns["DbRun"](ns["_Collector"](), session)
  db.db_down = db_down
  doc = ns["build_document"](
    db,
    windows=ns["compute_windows"](NOW, TODAY, quiescence),
    contract=contract,
    reason=reason,
    gate_reason=gate_reason,
    quiescence_days=quiescence,
    archive_dir=archive_dir,
    collected_at=NOW.timestamp(),
    host_name_ext=host_name_ext,
  )
  return json.loads(json.dumps(doc, default=str)), session


def test_healthy_document_shapes_every_template_and_validates(ns) -> None:
  doc, session = _document(ns)
  jsonschema.validate(doc, SCHEMA)
  assert doc["fresh_coverage"] == _rows()["fresh_coverage"][0]
  assert doc["backfill"]["null"] == {"n": 100_000, "capped": True}
  assert doc["backfill"]["below_contract"] == {"n": 4321, "capped": False}
  assert doc["backfill"]["dirty"] == {
    "n": 510,
    "oldest": "2026-10-31T03:00:00+00:00",
  }
  assert doc["backfill"]["estimate"]["most_common_freqs"] == [0.05, 0.01]
  assert doc["failed_final"] == {"n_jobs": 1}
  assert doc["partial_final"]["backfill_before_quiescence"] == 0
  assert doc["artifacts"]["done_with_plot"] == 1800
  assert doc["backfill_cursor"]["value"]["jid"] == "9"
  assert doc["errors"] == []
  assert [q["template"] for q in doc["queries"]] == [
    "fresh_coverage",
    "backfill_null",
    "backfill_below_contract",
    "backfill_dirty",
    "job_data_estimate",
    "failed_final",
    "partial_final",
    "artifacts",
    "backfill_cursor",
    "nvidia_gpu_flops_rows",
    "opa_traffic",
    "power_metrics_jobs",
    "power_metrics_rows",
    "late_rows",
  ]
  assert doc["late_rows"] == {
    "jobs": 2,
    "late": [{"jid": "7", "end_time": "2026-12-05T08:00:00+00:00"}],
  }
  assert doc["nvidia_gpu_flops_rows"]["devices"] == 32
  assert doc["nvidia_gpu_flops_rows"]["examples"] == []
  assert doc["power_metrics"]["jobs"] == 40
  assert len(session.executed) == len(ns["TEMPLATES"])


def test_template_params_carry_windows_contract_cap_and_marker(ns) -> None:
  _doc, session = _document(ns)
  params = {q["template"]: q["params"] for q in session.executed}
  windows = ns["compute_windows"](NOW, TODAY, 7.0)
  floor = ns["MIN_RUNTIME_S"]
  assert params["fresh_coverage"] == {
    "contract": 20,
    "start": windows["coverage_start"],
    "end": windows["coverage_end"],
    "min_runtime": floor,
    "gate_reason": GATE_REASON,
  }
  assert params["artifacts"]["gate_reason"] == GATE_REASON
  assert params["backfill_null"] == {
    "cap": ns["BACKFILL_COUNT_CAP"],
    "min_runtime": floor,
  }
  assert params["failed_final"]["reason"] == (
    "Metrics computation failed repeatedly"
  )
  assert params["partial_final"]["cutoff"] == windows["quiescence_cutoff"]
  assert params["backfill_cursor"] == {"key": "backfill_cursor"}


MIN_RUNTIME_SQL = "(runtime IS NULL OR runtime >= %(min_runtime)s)"
MIN_RUNTIME_TEMPLATES = (
  "fresh_coverage",
  "backfill_null",
  "backfill_below_contract",
  "backfill_dirty",
  "artifacts",
  "late_rows",
)


def _params(ns) -> dict[str, dict[str, Any]]:
  """Template name to the params the healthy document bound it with."""
  return _params_of(_document(ns)[1])


def test_fresh_coverage_sql_excludes_jobs_below_min_runtime(ns) -> None:
  """update_metrics never computes a job shorter than the runtime floor."""
  assert f"AND {MIN_RUNTIME_SQL}" in ns["FRESH_COVERAGE_SQL"]
  assert _params(ns)["fresh_coverage"]["min_runtime"] == ns["MIN_RUNTIME_S"]


@pytest.mark.parametrize("name", MIN_RUNTIME_TEMPLATES[1:])
def test_backfill_and_artifact_sql_exclude_jobs_below_min_runtime(
  ns, name
) -> None:
  """Each count the product filters by runtime filters the same way."""
  sql = ns["TEMPLATES"][name][0]
  aliased = MIN_RUNTIME_SQL.replace("runtime ", "j.runtime ")
  assert MIN_RUNTIME_SQL in sql or aliased in sql, sql
  assert _params(ns)[name]["min_runtime"] == ns["MIN_RUNTIME_S"]


def test_templates_without_the_runtime_floor_take_no_floor_param(ns) -> None:
  _doc, session = _document(ns)
  for q in session.executed:
    if q["template"] not in MIN_RUNTIME_TEMPLATES:
      assert "min_runtime" not in q["params"], q["template"]
      assert "%(min_runtime)s" not in q["sql"], q["template"]


def test_min_runtime_mirrors_the_components_constant(ns) -> None:
  assert ns["MIN_RUNTIME_S"] == C.METRICS_MIN_RUNTIME_S


def test_below_contract_sql_is_bounded_on_the_version_index(ns) -> None:
  """The ordered, non-NULL range keeps the plan on the version index."""
  sql = ns["BACKFILL_BELOW_CONTRACT_SQL"]
  assert (
    "WHERE metrics_version IS NOT NULL AND metrics_version < %(contract)s"
    in sql
  )
  assert "ORDER BY metrics_version, end_time LIMIT %(cap)s) AS capped" in sql
  assert ns["TEMPLATES"]["backfill_below_contract"][1] == (
    "job_data_metrics_version_idx"
  )


def test_failed_final_sql_is_driven_from_the_job_window(ns) -> None:
  """One EXISTS probe per window job, not a jid IN list over metrics_data.

  hpcperfstats02 T0 2026-12-07: with the EXISTS in WHERE the planner made a
  parallel semi join that read all of job_data through job_data_pkey with
  end_time as a filter and hit the statement_timeout; in the select list
  the EXISTS stays a per-row SubPlan, so the end_time index drives it.
  """
  sql = ns["FAILED_FINAL_SQL"]
  select, where = sql.split(" WHERE j.end_time")
  assert select == (
    "SELECT count(*) FILTER (WHERE EXISTS (SELECT 1 FROM metrics_data md"
    " WHERE md.jid = j.jid AND md.no_data_reason = %(reason)s))"
    " AS n_jobs FROM job_data j"
  )
  assert where == " >= %(start)s AND j.end_time < %(end)s"
  assert "n_rows" not in sql and " IN (" not in sql


def _window_db() -> sqlite3.Connection:
  """An in-memory copy of the four tables with one job of each kind.

  All jobs ran ``MIN_RUNTIME_S`` or longer and ended in the coverage window
  unless named otherwise: ``ok1`` / ``ok2`` computed with both artifacts,
  ``noplot`` computed without artifacts (a prewarm gap), ``gate1`` /
  ``gate2`` window-coverage gate failures with some telemetry (version
  stamped, catalog rows with the gate reason, artifacts deleted),
  ``notel`` a gate failure with no telemetry at all
  (``telemetry_last_time`` NULL: a node that never sends), ``new`` not
  computed yet, ``old`` a gate failure that ended before the window and
  ``short`` a gate failure below the runtime floor. Every job but
  ``notel`` and ``new`` has telemetry.
  """
  con = sqlite3.connect(":memory:")
  con.executescript(
    "CREATE TABLE job_data (jid TEXT, end_time TEXT, runtime INTEGER,"
    " metrics_version INTEGER, telemetry_last_time TEXT);"
    "CREATE TABLE metrics_data (jid TEXT, no_data_reason TEXT);"
    "CREATE TABLE job_plot_artifact (jid TEXT);"
    "CREATE TABLE job_detail_artifact (jid TEXT);"
  )
  inside = datetime(2026, 12, 5, 10, tzinfo=UTC).isoformat()
  before = datetime(2026, 12, 4, 10, tzinfo=UTC).isoformat()
  jobs = [
    ("ok1", inside, 600, 19, None, True),
    ("ok2", inside, 600, 19, None, True),
    ("noplot", inside, 600, 19, None, False),
    ("gate1", inside, 600, 19, GATE_REASON, False),
    ("gate2", inside, None, 19, GATE_REASON, False),
    ("notel", inside, 600, 19, GATE_REASON, False),
    ("new", inside, 600, None, None, False),
    ("old", before, 600, 19, GATE_REASON, False),
    ("short", inside, 100, 19, GATE_REASON, False),
  ]
  for jid, end, runtime, version, reason, artifacts in jobs:
    telemetry = None if jid in ("notel", "new") else end
    con.execute(
      "INSERT INTO job_data VALUES (?, ?, ?, ?, ?)",
      (jid, end, runtime, version, telemetry),
    )
    if version is not None:
      con.executemany(
        "INSERT INTO metrics_data VALUES (?, ?)", [(jid, reason)] * 3
      )
    if artifacts:
      con.execute("INSERT INTO job_plot_artifact VALUES (?)", (jid,))
      con.execute("INSERT INTO job_detail_artifact VALUES (?)", (jid,))
  return con


def _run_on_window_db(ns, name: str, gate_reason: str | None) -> dict:
  """Run one template on ``_window_db`` with the collector's own params."""
  _doc, session = _document(ns, contract=19, gate_reason=gate_reason)
  params = {
    k: v.isoformat() if isinstance(v, datetime) else v
    for k, v in _params_of(session)[name].items()
  }
  sql = re.sub(r"%\((\w+)\)s", r":\1", ns["TEMPLATES"][name][0])
  con = _window_db()
  con.row_factory = sqlite3.Row
  return dict(con.execute(sql, params).fetchone())


def _params_of(session) -> dict[str, dict[str, Any]]:
  """Template name to the params a session ran it with."""
  return {q["template"]: q["params"] for q in session.executed}


def test_artifacts_sql_grades_only_computed_jobs(ns) -> None:
  """Gate failures (artifacts deleted on purpose) leave every artifact count.

  hpcperfstats02 2026-12-07: all done jobs without a plot in the window
  were window-coverage gate failures, so METRICS-ARTIFACTS failed at 69.7 %.
  """
  row = _run_on_window_db(ns, "artifacts", GATE_REASON)
  assert row == {
    "jobs": 7,
    "gate_failed": 3,
    "done": 3,
    "done_with_plot": 2,
    "done_with_detail": 2,
  }


def test_fresh_coverage_sql_does_not_count_gate_failures_as_covered(
  ns,
) -> None:
  row = _run_on_window_db(ns, "fresh_coverage", GATE_REASON)
  assert row["jobs"] == 7
  assert row["with_version"] == 3
  assert row["gate_failed"] == 3
  assert row["at_contract"] == 6
  assert (row["min_version"], row["max_version"]) == (19, 19)


def test_fresh_coverage_sql_counts_gate_failures_without_telemetry(
  ns,
) -> None:
  """hpcperfstats02 T1 2026-12-07: 333 of 378 gate failures had no telemetry.

  Those jobs ran on nodes that never send; the facts count them apart
  (``gate_no_telemetry``) so the checks can stop grading them as late data.
  Only a gate failure with ``telemetry_last_time`` NULL counts: ``new``
  has no telemetry either but is not a gate failure.
  """
  row = _run_on_window_db(ns, "fresh_coverage", GATE_REASON)
  assert row["gate_no_telemetry"] == 1
  assert _run_on_window_db(ns, "fresh_coverage", None)["gate_no_telemetry"] == 0
  doc, _ = _document(ns)
  jsonschema.validate(doc, SCHEMA)
  assert doc["fresh_coverage"]["gate_no_telemetry"] == 9


def test_unknown_gate_reason_reports_no_gate_count(ns) -> None:
  """Without the marker text nothing is left out and gate_failed is null."""
  doc, _ = _document(ns, gate_reason=None)
  jsonschema.validate(doc, SCHEMA)
  assert doc["fresh_coverage"]["gate_failed"] is None
  assert doc["fresh_coverage"]["gate_no_telemetry"] is None
  assert doc["artifacts"]["gate_failed"] is None
  assert doc["artifacts"]["done"] == 1875
  assert doc["config"]["gate_failed_reason"] is None


def test_gate_reason_comes_from_the_product_constant(ns) -> None:
  """The collector imports the marker the gate-failure persist writes."""
  marker = "INSUFFICIENT_DATA_FOR_METRICS_PROCESSING"
  assert _module_constant(METRICS_LIB, marker) == GATE_REASON
  tree = ast.parse(COLLECTOR_PATH.read_text())
  fn = next(
    n
    for n in tree.body
    if isinstance(n, ast.FunctionDef) and n.name == "_metrics_constants"
  )
  assert "metrics.INSUFFICIENT_DATA_FOR_METRICS_PROCESSING" in ast.unparse(fn)
  doc, _ = _document(ns)
  assert doc["config"]["gate_failed_reason"] == GATE_REASON


def test_compute_windows_bounds(ns) -> None:
  w = ns["compute_windows"](NOW, TODAY, 7)
  assert w["coverage_start"] == datetime(2026, 12, 4, 16, tzinfo=UTC)
  assert w["coverage_end"] == datetime(2026, 12, 5, 16, tzinfo=UTC)
  assert w["fresh_start"] == datetime(2026, 11, 29, tzinfo=UTC)
  assert w["quiescence_cutoff"] == datetime(2026, 11, 28, 18, tzinfo=UTC)
  assert ns["compute_windows"](NOW, TODAY, None)["quiescence_cutoff"] is None


def test_unknown_contract_skips_contract_sections(ns) -> None:
  doc, session = _document(ns, contract=None, reason=None)
  jsonschema.validate(doc, SCHEMA)
  assert doc["fresh_coverage"]["at_contract"] is None
  assert doc["fresh_coverage"]["above_contract"] is None
  assert doc["backfill"]["below_contract"] == {"skipped": "contract unknown"}
  assert "skipped" in doc["failed_final"]
  assert "skipped" in doc["partial_final"]
  ran = {q["template"] for q in session.executed}
  assert not ran & {"backfill_below_contract", "failed_final", "partial_final"}


def test_unknown_host_name_ext_skips_late_rows_only(ns) -> None:
  doc, session = _document(ns, host_name_ext=None)
  jsonschema.validate(doc, SCHEMA)
  assert "skipped" in doc["late_rows"]
  assert "skipped" not in doc["partial_final"]
  assert "late_rows" not in {q["template"] for q in session.executed}


def test_late_rows_sql_probes_rows_outside_the_persisted_bounds(ns) -> None:
  """Late rows: on the job's hosts, inside its window, outside the
  telemetry bounds update_metrics persisted; only unstamped processed jobs
  that the backfill lane did not skip, short host_list names given the
  site suffix (``update_metrics._fqdn_hosts_for_job``)."""
  sql = ns["LATE_ROWS_SQL"]
  for part in (
    "hd.time > j.tl AND hd.time <= j.end_time",
    "hd.time >= j.start_time AND hd.time < j.tf",
    "metrics_dirty_at IS NULL",
    "metrics_skipped_since IS NULL",
    "metrics_distinct_time_count IS NOT NULL",
    "ELSE h || %(host_suffix)s",
    "ORDER BY end_time DESC LIMIT %(limit)s",
  ):
    assert part in sql, part
  params = _params(ns)["late_rows"]
  assert params["host_suffix"] == ".example.edu"
  assert params["limit"] == ns["LATE_ROWS_JOB_LIMIT"]


def test_unknown_quiescence_skips_partial_final_only(ns) -> None:
  doc, _ = _document(ns, quiescence=None)
  jsonschema.validate(doc, SCHEMA)
  assert "skipped" in doc["partial_final"]
  assert "skipped" not in doc["failed_final"]


def test_partial_final_ignores_the_day_that_left_the_fresh_window(ns) -> None:
  """T2 2026-12-10 (01/02/04): fresh-lane partials of the day that left
  the fresh window at midnight read as early backfill partials. Only a job
  older than yesterday's window start counts."""
  _doc, session = _document(ns, quiescence=10.0)
  params = {
    k: v.isoformat() if isinstance(v, datetime) else v
    for k, v in _params_of(session)["partial_final"].items()
  }
  fresh = datetime.fromisoformat(params["fresh_start"])
  assert (
    params["previous_fresh_start"] == (fresh - timedelta(days=1)).isoformat()
  )
  con = sqlite3.connect(":memory:")
  con.execute(
    "CREATE TABLE job_data (jid TEXT, end_time TEXT,"
    " metrics_version INTEGER, metrics_coverage REAL,"
    " metrics_skipped_since TEXT)"
  )
  ends = {
    "fresh": fresh + timedelta(hours=6),
    "rolled_out": fresh - timedelta(hours=6),
    "backfill": fresh - timedelta(days=2),
  }
  for jid, end in ends.items():
    con.execute(
      "INSERT INTO job_data VALUES (?, ?, ?, 0.5, NULL)",
      (jid, end.isoformat(), params["contract"]),
    )
  sql = re.sub(r"%\((\w+)\)s", r":\1", ns["TEMPLATES"]["partial_final"][0])
  con.row_factory = sqlite3.Row
  row = dict(con.execute(sql, params).fetchone())
  assert row == {"fresh_window": 1, "backfill_before_quiescence": 1}


def test_query_timeout_skips_one_section_and_records_error(ns) -> None:
  err = ns["QueryError"]("failed_final", "canceling statement", timeout=True)
  doc, _ = _document(ns, raises={"failed_final": err})
  jsonschema.validate(doc, SCHEMA)
  assert doc["failed_final"] == {"skipped": "timeout"}
  assert doc["errors"] == [
    {"section": "failed_final", "error": "failed_final: canceling statement"}
  ]
  assert doc["artifacts"]["jobs"] == 2922


@pytest.mark.parametrize(
  ("template", "part", "other"),
  [
    ("backfill_null", "null", "below_contract"),
    ("backfill_below_contract", "below_contract", "null"),
  ],
)
def test_one_capped_count_timeout_keeps_the_backfill_section(
  ns, template, part, other
) -> None:
  """hpcperfstats01/03: a slow capped count no longer drops dirty."""
  err = ns["QueryError"](template, "canceling statement", timeout=True)
  doc, session = _document(ns, raises={template: err})
  jsonschema.validate(doc, SCHEMA)
  backfill = doc["backfill"]
  assert backfill[part] == {"failed": "timeout"}
  assert "n" in backfill[other]
  assert backfill["dirty"]["n"] == 510
  assert backfill["estimate"]["reltuples"] == 3_300_000
  assert doc["errors"] == [
    {"section": "backfill", "error": f"{template}: canceling statement"}
  ]
  assert len(session.executed) == len(ns["TEMPLATES"])


def test_query_error_is_query_error_reason(ns) -> None:
  err = ns["QueryError"]("artifacts", "relation missing", timeout=False)
  doc, _ = _document(ns, raises={"artifacts": err})
  assert doc["artifacts"] == {"skipped": "query error"}


def test_writable_session_stops_every_later_query(ns) -> None:
  err = ns["ReadOnlyError"]("writable", "probe CREATE TEMP TABLE succeeded")
  doc, session = _document(ns, raises={"fresh_coverage": err})
  jsonschema.validate(doc, SCHEMA)
  assert len(session.executed) == 1
  for name in DB_SECTIONS:
    assert doc[name] == {"skipped": "db writable"}, name
  assert doc["errors"][0]["section"] == "fresh_coverage"


def test_db_down_before_first_query_runs_nothing(ns, tmp_path) -> None:
  doc, session = _document(
    ns, db_down="django setup failed: ImportError", archive_dir=str(tmp_path)
  )
  jsonschema.validate(doc, SCHEMA)
  assert session.executed == []
  for name in DB_SECTIONS:
    assert doc[name] == {"skipped": "django setup failed: ImportError"}
  assert doc["last_exit"]["present"] is False


def test_builder_exception_becomes_error_skip(ns) -> None:
  rows = _rows()
  rows["backfill_dirty"] = [{"n": 1}]
  doc, _ = _document(ns, rows=rows)
  assert doc["backfill"] == {"skipped": "error: KeyError"}
  assert doc["errors"][0]["section"] == "backfill"


def test_backfill_cursor_absent_and_unparsable(ns) -> None:
  rows = _rows()
  rows["backfill_cursor"] = []
  doc, _ = _document(ns, rows=rows)
  assert doc["backfill_cursor"] == {
    "present": False,
    "value": None,
    "updated_at": None,
  }
  rows["backfill_cursor"] = [{"value": "not json", "updated_at": None}]
  doc, _ = _document(ns, rows=rows)
  assert doc["backfill_cursor"]["value"] == "not json"
  jsonschema.validate(doc, SCHEMA)


def test_last_exit_section_against_temp_dir(ns, tmp_path) -> None:
  collect = ns["collect_last_exit"]
  path = tmp_path / ns["LAST_EXIT_BASENAME"]
  assert collect(None) == {"skipped": "archive_dir unknown"}
  assert collect(str(tmp_path))["present"] is False
  record = {"schema_version": 3, "state": "exited", "code": 143}
  path.write_text(json.dumps(record))
  got = collect(str(tmp_path))
  assert got["present"] is True
  assert got["record"] == record
  assert got["invalid"] is None
  path.write_text("[1]")
  assert collect(str(tmp_path))["invalid"] == "not_an_object"
  path.write_text("{")
  assert collect(str(tmp_path))["invalid"] == "unreadable: JSONDecodeError"
  path.write_text(" " * (ns["LAST_EXIT_MAX_BYTES"] + 1))
  over = collect(str(tmp_path))
  assert over["invalid"].startswith("over_cap ")
  assert over["record"] is None
  doc, _ = _document(ns, archive_dir=str(tmp_path))
  jsonschema.validate(doc, SCHEMA)


def test_main_sets_up_django_before_the_session() -> None:
  """ensure_django (django.setup) runs before ReadOnlySession is built."""
  tree = ast.parse(COLLECTOR_PATH.read_text())
  main = next(
    n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main"
  )
  calls = [
    ast.unparse(n.func)
    for n in ast.walk(main)
    if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
  ]
  assert calls.index("ensure_django") < calls.index("ReadOnlySession")


def test_templates_are_single_select_statements(ns) -> None:
  for name, (sql, _index) in ns["TEMPLATES"].items():
    assert sql.startswith("SELECT "), name
    assert ";" not in sql, name
    for word in ("INSERT", "UPDATE", "DELETE", "CREATE", "DROP", "ALTER"):
      assert f" {word} " not in f" {sql.upper()} ", (name, word)


def test_named_indexes_exist_in_models(ns) -> None:
  models = MODELS.read_text()
  for _sql, index in ns["TEMPLATES"].values():
    for token in (index or "").replace(",", " ").split():
      if token.endswith(("_idx", "_uniq")):
        assert f'"{token}"' in models, token


def _module_constant(path: Path, name: str) -> Any:
  """Return a literal top-level constant of a module without importing it."""
  for node in ast.parse(path.read_text()).body:
    if (
      isinstance(node, ast.Assign)
      and isinstance(node.targets[0], ast.Name)
      and node.targets[0].id == name
    ):
      return ast.literal_eval(node.value)
  raise AssertionError(f"{name} not in {path}")


def test_constants_match_their_daemon_sources(ns) -> None:
  assert ns["FRESH_WINDOW_DAYS"] == _module_constant(
    UPDATE_METRICS, "DEFAULT_METRICS_RANGE_DAYS"
  )
  assert ns["SCHEDULER_CURSOR_KEY"] == _module_constant(
    UPDATE_METRICS, "BACKFILL_CURSOR_KEY"
  )
  contract = _module_constant(METRICS_LIB, "METRICS_CONTRACT_VERSION")
  assert isinstance(contract, int)
  daemon = UPDATE_METRICS.read_text()
  assert "UPDATE_METRICS_LAST_EXIT = LastExitSidecar(" in daemon
  assert 'daemon="update_metrics"' in daemon
  assert ns["LAST_EXIT_BASENAME"] == ".update_metrics_last_exit.json"
  admin = ADMIN_Q.read_text()
  start, end = ns["COVERAGE_WINDOW_START_H"], ns["COVERAGE_WINDOW_END_H"]
  assert f"Q2_WINDOW_START = timedelta(hours={start})" in admin
  assert f"Q2_WINDOW_END = timedelta(hours={end})" in admin


def test_bundle_runs_under_isolated_stdin_without_django(tmp_path) -> None:
  """The real transport: one document, every DB section skipped, exit 0."""
  (tmp_path / ".update_metrics_last_exit.json").write_text(
    json.dumps({"schema_version": 3, "state": "running"})
  )
  env = dict(
    os.environ,
    DJANGO_SETTINGS_MODULE="metrics_smoke_no_such_settings",
    HPC_METRICS_SMOKE_ARCHIVE_DIR=str(tmp_path),
  )
  proc = subprocess.run(
    [sys.executable, "-I", "-"],
    input=_bundle_source(),
    capture_output=True,
    text=True,
    cwd=tmp_path,
    env=env,
    timeout=120,
    check=False,
  )
  assert proc.returncode == 0, proc.stderr
  lines = proc.stdout.strip().splitlines()
  assert len(lines) == 1, proc.stdout
  doc = json.loads(lines[0])
  jsonschema.validate(doc, SCHEMA)
  assert all("skipped" in doc[name] for name in DB_SECTIONS)
  assert doc["backfill"]["skipped"].startswith("django setup failed")
  assert doc["config"]["contract_version"] is None
  assert doc["config"]["gate_failed_reason"] is None
  assert doc["queries"] == []
  assert doc["last_exit"]["record"]["state"] == "running"
  assert any(e["section"] == "django" for e in doc["errors"])


def test_gpu_flops_rows_window_ends_before_collection(ns) -> None:
  """The window is the last hour ending GPU_FLOPS_LAG_MIN before now."""
  doc, session = _document(ns)
  params = _params_of(session)["nvidia_gpu_flops_rows"]
  lag = ns["timedelta"](minutes=ns["GPU_FLOPS_LAG_MIN"])
  span = ns["timedelta"](minutes=ns["GPU_FLOPS_WINDOW_MIN"])
  assert params["end"] == NOW - lag
  assert params["start"] == NOW - lag - span
  assert params["flops_event"] == "gpu_flops_rate"
  assert params["ref_event"] == "gpu_util"
  sec = doc["nvidia_gpu_flops_rows"]
  assert sec["window_start"] == (NOW - lag - span).isoformat()
  assert sec["window_end"] == (NOW - lag).isoformat()


def test_gpu_flops_rows_short_devices_reach_the_document(ns) -> None:
  rows = _rows()
  rows["nvidia_gpu_flops_rows"] = [
    {
      "devices": 8,
      "with_flops": 8,
      "short": 2,
      "missing_rows": 7,
      "examples": ["c001 0", "c002 3"],
    }
  ]
  doc, _ = _document(ns, rows=rows)
  jsonschema.validate(doc, SCHEMA)
  assert doc["nvidia_gpu_flops_rows"]["short"] == 2
  assert doc["nvidia_gpu_flops_rows"]["examples"] == ["c001 0", "c002 3"]


def test_gpu_flops_rows_sql_is_bounded_to_the_window(ns) -> None:
  """A time range on the time-leading host_data key, never a full scan."""
  sql = ns["NVIDIA_GPU_FLOPS_ROWS_SQL"]
  assert "WHERE time >= %(start)s AND time < %(end)s" in sql
  assert "AND type = 'nvidia_gpu'" in sql
  assert "event IN (%(flops_event)s, %(ref_event)s)" in sql
  assert "[1:%(examples)s]" in sql
  assert sql.count("FROM host_data") == 1


def test_gpu_flops_rows_events_are_both_emitted_per_device_sample() -> None:
  """The monitor sets both keys in the same per-device collect."""
  path = CHECKOUT_ROOT / "monitor" / "src" / "nvidia_gpu.c"
  if not path.is_file():
    pytest.skip("monitor sources are not in this tree (image test run)")
  src = path.read_text()
  body = src.split("static int nvidia_gpu_collect_dev(", 1)[1]
  body = body.split("\n}\n", 1)[0]
  assert 'stats_set(stats, "gpu_util"' in body
  assert 'stats_set(stats, "gpu_flops_rate"' in body


def test_opa_traffic_reads_the_gpu_flops_window(ns) -> None:
  """The OPA port census reads the same recent host_data window."""
  doc, session = _document(ns)
  params = _params_of(session)
  gpu = params["nvidia_gpu_flops_rows"]
  assert params["opa_traffic"] == {
    "start": gpu["start"],
    "end": gpu["end"],
    "event": "port_xmit_data",
    "examples": ns["OPA_TRAFFIC_EXAMPLES"],
  }
  sec = doc["opa_traffic"]
  assert sec["window_start"] == doc["nvidia_gpu_flops_rows"]["window_start"]
  assert sec["counting"] == sec["ports"] == 6
  assert sec["flat_zero_examples"] == sec["sentinel_only_examples"] == []


def test_opa_traffic_unmeasured_ports_reach_the_document(ns) -> None:
  rows = _rows()
  rows["opa_traffic"] = [
    {
      "ports": 4,
      "rows": 24,
      "sentinel_rows": 9,
      "counting": 1,
      "flat_zero": 2,
      "sentinel_only": 1,
      "flat_zero_examples": ["c002", "c004 codes=-3"],
      "sentinel_only_examples": ["c003 codes=-11,-3"],
    }
  ]
  doc, _ = _document(ns, rows=rows)
  jsonschema.validate(doc, SCHEMA)
  sec = doc["opa_traffic"]
  assert (sec["flat_zero"], sec["sentinel_only"]) == (2, 1)
  assert sec["flat_zero_examples"] == ["c002", "c004 codes=-3"]
  assert sec["sentinel_only_examples"] == ["c003 codes=-11,-3"]


def test_opa_traffic_sql_classifies_ports_in_the_window(ns) -> None:
  """One time range on host_data; a port's largest value classifies it.

  A cumulative flit counter above 0 counts; a largest value of exactly 0
  is a flat zero (sentinel rows beside it included); a negative largest
  value means every row was a sentinel. Shared-node ``j:<jid>`` rows are
  the host's port read per job, so they fold into it.
  """
  sql = ns["OPA_TRAFFIC_SQL"]
  assert sql.count("FROM host_data") == 1
  assert "WHERE time >= %(start)s AND time < %(end)s" in sql
  assert "AND type = 'host_opa' AND event = %(event)s" in sql
  assert "max(value) AS vmax" in sql
  for cls in (
    "WHERE p.vmax > 0) AS counting",
    "WHERE p.vmax = 0) AS flat_zero",
    "WHERE p.vmax < 0) AS sentinel_only",
  ):
    assert f"count(*) FILTER ({cls}" in sql
  assert "WHEN left(dev, 2) = 'j:' THEN ''" in sql
  assert sql.count("[1:%(examples)s]") == 2
  assert (
    ns["TEMPLATES"]["opa_traffic"][1]
    == (ns["TEMPLATES"]["nvidia_gpu_flops_rows"][1])
  )


def test_opa_traffic_event_is_a_monitor_host_opa_key() -> None:
  """The graded key is one the monitor emits for host_opa."""
  path = CHECKOUT_ROOT / "monitor" / "src" / "host_opa.h"
  if not path.is_file():
    pytest.skip("monitor sources are not in this tree (image test run)")
  assert "X(port_xmit_data," in path.read_text()


def test_power_metrics_section_at_the_power_contract(ns) -> None:
  """Contract 20 runs both templates; absent metrics count as neither."""
  doc, session = _document(ns)
  jsonschema.validate(doc, SCHEMA)
  sec = doc["power_metrics"]
  assert sec["jobs"] == 40
  assert sec["node_expected"] == 30
  assert sec["metrics"]["node_gflop_per_wh"] == {
    "with_value": 30,
    "with_reason": 10,
    "neither": 0,
  }
  assert sec["metrics"]["gpu_pcie_replays"] == {
    "with_value": 0,
    "with_reason": 0,
    "neither": 40,
  }
  assert set(sec["metrics"]) == set(ns["POWER_METRICS"])
  params = _params_of(session)
  assert params["power_metrics_rows"] == {
    "contract": 20,
    "limit": ns["POWER_METRICS_JOB_LIMIT"],
  }
  jobs = params["power_metrics_jobs"]
  assert jobs["min_wh"] == ns["POWER_MIN_ENERGY_WH"]
  assert jobs["module_reason"] == ns["POWER_MODULE_REASON"]


@pytest.mark.parametrize("contract", [None, 19])
def test_power_metrics_skipped_below_the_power_contract(ns, contract) -> None:
  """Before contract 20 the metrics do not exist; nothing is queried."""
  doc, session = _document(ns, contract=contract)
  jsonschema.validate(doc, SCHEMA)
  assert doc["power_metrics"] == {"skipped": f"contract {contract} below 20"}
  assert not {q["template"] for q in session.executed} & set(POWER_TEMPLATES)


def test_power_metrics_mirror_the_metrics_catalog(ns) -> None:
  """The mirrored names and markers are the deployed code's."""
  from hpcperfstats.analysis.metrics.lib import metrics

  assert ns["POWER_METRICS"] == metrics._POWER_EFFICIENCY_METRICS
  assert ns["POWER_MIN_ENERGY_WH"] == metrics.MIN_ENERGY_WH_FOR_RATIO
  assert ns["POWER_MODULE_REASON"] == metrics.MODULE_POWER_NOT_SEPARABLE_MSG
  assert ns["POWER_METRICS_CONTRACT"] <= metrics.METRICS_CONTRACT_VERSION
  catalog = {e["metric"] for e in metrics.job_metrics_catalog_entries()}
  assert {"avg_flops", "job_cpu_gpu_watt_hours"} <= catalog
  assert set(ns["POWER_METRICS"]) <= catalog


def _power_db() -> sqlite3.Connection:
  """``job_data`` / ``metrics_data`` with one job of each power shape.

  At contract 20: ``ok`` (FLOPs, 50 Wh, every power metric a value),
  ``lost`` (FLOPs and 50 Wh but no ``node_gflop_per_wh`` row and no
  ``cpu_energy_wh`` row), ``module`` (GH200 module power: the CPU energy
  is the module-power reason), ``low`` (FLOPs, 0.5 Wh: the ratio is the
  below-1-Wh reason) and ``blank`` (a ``cpu_energy_wh`` row with neither
  a value nor a reason). ``old`` is at contract 19 and never read.
  """
  con = sqlite3.connect(":memory:")
  con.executescript(
    "CREATE TABLE job_data (jid TEXT, end_time TEXT, metrics_version"
    " INTEGER);"
    "CREATE TABLE metrics_data (jid TEXT, metric TEXT, value REAL,"
    " no_data_reason TEXT);"
  )
  module = "module power: CPU/GPU energy not separable"
  low = "device energy below 1 Wh: no FLOP per Wh ratio"
  rows = {
    "ok": {"avg_flops": 9.0, "job_cpu_gpu_watt_hours": 50.0},
    "lost": {"avg_flops": 9.0, "job_cpu_gpu_watt_hours": 50.0},
    "module": {"avg_flops": 9.0, "job_cpu_gpu_watt_hours": 50.0},
    "low": {"avg_flops": 9.0, "job_cpu_gpu_watt_hours": 0.5},
    "blank": {"avg_flops": None, "job_cpu_gpu_watt_hours": None},
    "old": {"avg_flops": 9.0, "job_cpu_gpu_watt_hours": 50.0},
  }
  for n, (jid, base) in enumerate(rows.items()):
    version = 19 if jid == "old" else 20
    con.execute(
      "INSERT INTO job_data VALUES (?, ?, ?)",
      (jid, f"2026-12-05T{n:02d}:00:00", version),
    )
    for metric, value in base.items():
      reason = None if value is not None else "No usable telemetry"
      con.execute(
        "INSERT INTO metrics_data VALUES (?, ?, ?, ?)",
        (jid, metric, value, reason),
      )
  values = {
    "ok": {"node_gflop_per_wh": (1.0, None), "cpu_energy_wh": (40.0, None)},
    "lost": {},
    "module": {
      "node_gflop_per_wh": (2.0, None),
      "cpu_energy_wh": (None, module),
    },
    "low": {"node_gflop_per_wh": (None, low), "cpu_energy_wh": (0.4, None)},
    "blank": {
      "node_gflop_per_wh": (None, "x"),
      "cpu_energy_wh": (None, ""),
    },
    "old": {},
  }
  for jid, metrics in values.items():
    for metric, (value, reason) in metrics.items():
      con.execute(
        "INSERT INTO metrics_data VALUES (?, ?, ?, ?)",
        (jid, metric, value, reason),
      )
  return con


def _run_power(ns, name: str) -> list[dict]:
  """Run one power template on ``_power_db`` with the collector params."""
  _doc, session = _document(ns)
  sql = re.sub(r"%\((\w+)\)s", r":\1", ns["TEMPLATES"][name][0])
  con = _power_db()
  con.row_factory = sqlite3.Row
  rows = con.execute(sql, _params_of(session)[name]).fetchall()
  return [dict(r) for r in rows]


def test_power_metrics_jobs_sql_grades_each_job_shape(ns) -> None:
  """Only ``lost`` has FLOPs and node energy but no node ratio value."""
  (row,) = _run_power(ns, "power_metrics_jobs")
  assert row == {
    "jobs": 5,
    "node_expected": 3,
    "node_missing": 1,
    "node_missing_example": "lost",
    "cpu_expected": 3,
    "cpu_with_value": 2,
  }


def test_power_metrics_rows_sql_splits_value_reason_and_neither(ns) -> None:
  """An empty reason is neither; a missing row is not counted at all."""
  rows = {r["metric"]: r for r in _run_power(ns, "power_metrics_rows")}
  assert rows["node_gflop_per_wh"] == {
    "metric": "node_gflop_per_wh",
    "with_value": 2,
    "with_reason": 2,
  }
  assert rows["cpu_energy_wh"] == {
    "metric": "cpu_energy_wh",
    "with_value": 2,
    "with_reason": 1,
  }


def test_power_metrics_sql_reads_the_newest_jobs_on_the_version_index(
  ns,
) -> None:
  """Equality on metrics_version, end_time descending, capped."""
  for name in POWER_TEMPLATES:
    sql, index = ns["TEMPLATES"][name]
    assert (
      "(SELECT jid FROM job_data WHERE metrics_version = %(contract)s"
      " ORDER BY end_time DESC LIMIT %(limit)s) AS r" in sql
    )
    assert index.startswith("job_data_metrics_version_idx")
    assert sql.count("FROM job_data") == 1
