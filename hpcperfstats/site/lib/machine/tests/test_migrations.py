"""Regression tests for migration SQL/contracts that are easy to break silently."""

import importlib
import re

import pytest
from django.db import migrations, models

# Importlib / source-contract checks - no live PostgreSQL required on the host.
pytestmark = pytest.mark.machine_unit_mock


def test_0002_statsro_create_role_is_duplicate_safe():
  mod = importlib.import_module(
    "hpcperfstats.site.lib.machine.migrations.0002_add_read_only_user"
  )
  run_sql_ops = [
    op for op in mod.Migration.operations if isinstance(op, migrations.RunSQL)
  ]
  assert run_sql_ops
  create_role_sql = run_sql_ops[0].sql
  assert "CREATE ROLE statsro LOGIN PASSWORD 'statsro'" in create_role_sql
  assert "duplicate_object" in create_role_sql


def test_0002_statsro_connect_grant_uses_runtime_database_identifier_quoting():
  mod = importlib.import_module(
    "hpcperfstats.site.lib.machine.migrations.0002_add_read_only_user"
  )
  run_sql_ops = [
    op for op in mod.Migration.operations if isinstance(op, migrations.RunSQL)
  ]
  assert len(run_sql_ops) >= 2
  connect_sql = run_sql_ops[1].sql
  assert "current_database()" in connect_sql
  assert "format('GRANT CONNECT ON DATABASE %I TO statsro'" in connect_sql


def test_0018_uses_runpython_with_noop_reverse():
  mod = importlib.import_module(
    "hpcperfstats.site.lib.machine.migrations.0018_statsro_connect_current_database"
  )
  assert mod.Migration.dependencies == [("machine", "0017_job_plot_artifact")]
  assert len(mod.Migration.operations) == 1
  op = mod.Migration.operations[0]
  assert isinstance(op, migrations.RunPython)
  assert op.reverse_code is migrations.RunPython.noop


def test_0012_timescaledb_compression_policy_sql_and_reverse_are_defined():
  mod = importlib.import_module(
    "hpcperfstats.site.lib.machine.migrations.0012_update_host_data_compression_policy"
  )
  assert len(mod.Migration.operations) == 1
  op = mod.Migration.operations[0]
  assert isinstance(op, migrations.RunSQL)
  assert "remove_compression_policy('host_data')" in op.sql
  assert "compress_after => INTERVAL '30d'" in op.sql
  assert "compress_after => INTERVAL '60d'" in op.reverse_sql


def test_0023_host_data_compression_policy_reduced_to_8_days():
  mod = importlib.import_module(
    "hpcperfstats.site.lib.machine.migrations.0023_reduce_host_data_compression_to_8_days"
  )
  assert mod.Migration.dependencies == [("machine", "0022_job_detail_artifact")]
  assert len(mod.Migration.operations) == 1
  op = mod.Migration.operations[0]
  assert isinstance(op, migrations.RunSQL)
  assert "remove_compression_policy('host_data')" in op.sql
  assert "compress_after => INTERVAL '8d'" in op.sql
  assert "compress_after => INTERVAL '30d'" in op.reverse_sql


def test_0001_timescaledb_sql_uses_idempotent_forms():
  """0001 must CREATE EXTENSION before create_hypertable (PG18 fresh-DB bake failure)."""
  mod = importlib.import_module(
    "hpcperfstats.site.lib.machine.migrations.0001_initial"
  )
  run_sql_ops = [
    op for op in mod.Migration.operations if isinstance(op, migrations.RunSQL)
  ]
  sql_text = "\n".join(op.sql for op in run_sql_ops if isinstance(op.sql, str))

  assert "CREATE EXTENSION IF NOT EXISTS timescaledb" in sql_text
  assert sql_text.index(
    "CREATE EXTENSION IF NOT EXISTS timescaledb"
  ) < sql_text.index("create_hypertable('host_data'")
  assert "DROP CONSTRAINT IF EXISTS host_data_pkey" in sql_text
  assert "create_hypertable('host_data'" in sql_text
  assert "if_not_exists => TRUE" in sql_text
  assert "add_compression_policy('host_data'" in sql_text


def test_0020_restores_host_data_time_primary_key_contract():
  mod = importlib.import_module(
    "hpcperfstats.site.lib.machine.migrations.0020_host_data_primary_key_contract"
  )
  assert mod.Migration.dependencies == [
    ("machine", "0019_job_data_host_data_schema_json")
  ]
  assert len(mod.Migration.operations) == 1
  op = mod.Migration.operations[0]
  assert isinstance(op, migrations.RunSQL)
  assert "ADD CONSTRAINT host_data_pkey PRIMARY KEY (time)" in op.sql
  assert "UNIQUE (time, host, type, event)" in op.sql


def _0030_ops():
  mod = importlib.import_module(
    "hpcperfstats.site.lib.machine.migrations.0030_host_data_unique_include_dev"
  )
  assert mod.Migration.dependencies == [
    ("machine", "0029_proc_data_host_proc_fields")
  ]
  assert mod.Migration.atomic is False
  assert len(mod.Migration.operations) == 1
  sep = mod.Migration.operations[0]
  assert isinstance(sep, migrations.SeparateDatabaseAndState)
  return sep


def test_0030_has_no_unbounded_host_data_update():
  """Phase 1 must not full-table UPDATE host_data (statement_timeout crash loop)."""
  sep = _0030_ops()
  sql_blobs = []
  for op in sep.database_operations:
    if isinstance(op, migrations.RunSQL) and isinstance(op.sql, str):
      sql_blobs.append(op.sql)
  joined = "\n".join(sql_blobs).lower()
  assert "update host_data" not in joined
  assert "set dev" not in joined


def test_0030_removes_compression_policy():
  sep = _0030_ops()
  sql_blobs = [
    op.sql
    for op in sep.database_operations
    if isinstance(op, migrations.RunSQL) and isinstance(op.sql, str)
  ]
  joined = "\n".join(sql_blobs)
  assert "remove_compression_policy('host_data'" in joined
  assert "if_exists" in joined


def test_0030_does_not_add_unique_dev_constraint():
  """Phase 1 must not ADD CONSTRAINT / decompress - that is Phase 2 after decompress."""
  sep = _0030_ops()
  sql_blobs = [
    op.sql
    for op in sep.database_operations
    if isinstance(op, migrations.RunSQL) and isinstance(op.sql, str)
  ]
  joined = "\n".join(sql_blobs).lower()
  assert "add constraint" not in joined
  assert "host_data_time_host_type_event_dev_key" not in joined
  assert "decompress_chunk" not in joined
  assert "unique (time, host, type, event, dev)" not in joined


def test_0030_keeps_state_unique_together():
  sep = _0030_ops()
  state_ops = sep.state_operations
  assert len(state_ops) == 1
  assert isinstance(state_ops[0], migrations.AlterUniqueTogether)
  assert state_ops[0].name == "host_data"
  assert state_ops[0].unique_together == {
    ("time", "host", "type", "event", "dev")
  }


def test_0031_is_state_only():
  """Reviewed drift migration must be AlterModelOptions only - no DDL on large tables."""
  mod = importlib.import_module(
    "hpcperfstats.site.lib.machine.migrations.0031_alter_job_plot_artifact_options_and_more"
  )
  assert mod.Migration.dependencies == [
    ("machine", "0030_host_data_unique_include_dev")
  ]
  ops = mod.Migration.operations
  assert len(ops) == 2
  for op in ops:
    assert isinstance(op, migrations.AlterModelOptions)
  names = {op.name for op in ops}
  assert names == {"job_plot_artifact", "public_metrics_artifact"}
  for op in ops:
    assert op.options == {"managed": True}
  forbidden = (
    migrations.RunSQL,
    migrations.AddConstraint,
    migrations.AddField,
    migrations.AlterField,
    migrations.CreateModel,
    migrations.DeleteModel,
  )
  assert not any(isinstance(op, forbidden) for op in ops)


def _0032_sql():
  mod = importlib.import_module(
    "hpcperfstats.site.lib.machine.migrations.0032_host_data_unique_include_dev_db"
  )
  assert mod.Migration.dependencies == [
    ("machine", "0031_alter_job_plot_artifact_options_and_more")
  ]
  assert mod.Migration.atomic is False
  # RunSQL (UNIQUE + policy restore) then RunPython re-pinning the schedule.
  ops = mod.Migration.operations
  assert len(ops) == 2
  assert isinstance(ops[1], migrations.RunPython)
  op = mod.Migration.operations[0]
  assert isinstance(op, migrations.RunSQL)
  assert isinstance(op.sql, str)
  assert op.reverse_sql is migrations.RunSQL.noop
  return op.sql


def test_0032_sets_statement_timeout_zero():
  sql = _0032_sql()
  assert "SET statement_timeout = 0" in sql


def test_0032_gates_fail_closed_never_soft_skip():
  """Regression (hpcperfstats03): the compressed-chunk and multi-column PK
  gates did RAISE NOTICE + RETURN, so Django recorded 0032 applied with no
  5-col UNIQUE and no compression policy, and no later migrate retried it.
  Every gate must RAISE EXCEPTION so 0032 stays unapplied."""
  sql = _0032_sql()
  for gate in (
    "IF COALESCE(compressed_n, 0) > 0 THEN",
    "IF multi_col_pk THEN",
  ):
    body = sql[sql.index(gate) : sql.index("END IF;", sql.index(gate))]
    assert "RAISE EXCEPTION" in body, gate
    assert "RETURN" not in body, gate
    assert "stays unapplied" in body, gate
  assert "skipping" not in sql
  # The only early RETURN left is the no-host_data-table case (fresh DB).
  assert sql.count("RETURN;") == 1
  first = sql.index("RETURN;")
  assert "table_name = 'host_data'" in sql[first - 200 : first]


def test_0032_does_not_drop_primary_key():
  """Operator owns hpcperfstats02 PK normalize; migrate must not DROP PK."""
  sql = _0032_sql()
  sql_l = sql.lower()
  assert "drop constraint host_data_pkey" not in sql_l
  assert "host_data_pkey" not in sql_l
  assert "multi_col_pk" in sql_l
  assert "contype = 'p'" in sql_l
  # UNIQUE drops use discovered conname via format(... %I), not a hard-coded PK.
  assert "DROP CONSTRAINT %I" in sql or "drop constraint %i" in sql_l


def test_0032_drops_four_col_unique_by_columns():
  sql = _0032_sql()
  assert "ARRAY['time', 'host', 'type', 'event']::text[]" in sql
  assert "ARRAY['time', 'host', 'type', 'event', 'dev']::text[]" in sql
  assert "host_data_time_host_type_event_dev_uniq" in sql
  assert "UNIQUE (time, host, type, event, dev)" in sql
  assert "DROP CONSTRAINT" in sql.upper() or "drop constraint" in sql.lower()


def test_0032_restores_compression_policy_8d():
  sql = _0032_sql()
  assert "add_compression_policy" in sql
  assert "compress_after => INTERVAL '8d'" in sql


def test_0038_host_data_dev_j_prefix_idx_contracts():
  """Partial j: index + UNION live-distinct (no OR body; timeout 0 create)."""
  mod = importlib.import_module(
    "hpcperfstats.site.lib.machine.migrations.0038_host_data_dev_j_prefix_idx"
  )
  assert mod.Migration.dependencies == [
    ("machine", "0037_jid_scoped_distinct_or_dev"),
  ]
  assert mod.Migration.atomic is False
  assert len(mod.Migration.operations) == 2
  sep = mod.Migration.operations[0]
  assert isinstance(sep, migrations.SeparateDatabaseAndState)
  db_sql = "\n".join(
    op.sql
    for op in sep.database_operations
    if isinstance(op, migrations.RunSQL) and isinstance(op.sql, str)
  )
  assert "SET statement_timeout = 0" in db_sql
  assert "CREATE INDEX IF NOT EXISTS host_data_dev_j_prefix_idx" in db_sql
  assert "WHERE dev LIKE 'j:%'" in db_sql
  assert len(sep.state_operations) == 1
  assert isinstance(sep.state_operations[0], migrations.AddIndex)
  assert sep.state_operations[0].index.name == "host_data_dev_j_prefix_idx"
  fn_op = mod.Migration.operations[1]
  assert isinstance(fn_op, migrations.RunSQL)
  assert "UNION" in fn_op.sql
  assert "WHERE (h.jid = p_jid OR h.dev" not in fn_op.sql
  assert "WHERE (h.jid = p_jid OR h.dev" in fn_op.reverse_sql


def test_0039_jid_scoped_distinct_host_filter_contracts():
  """0039: DROP 3-arg; CREATE 4-arg with p_hosts on both UNION arms."""
  mod = importlib.import_module(
    "hpcperfstats.site.lib.machine.migrations.0039_jid_scoped_distinct_host_filter"
  )
  assert mod.Migration.dependencies == [
    ("machine", "0038_host_data_dev_j_prefix_idx"),
  ]
  assert len(mod.Migration.operations) == 1
  op = mod.Migration.operations[0]
  assert isinstance(op, migrations.RunSQL)
  assert "DROP FUNCTION IF EXISTS jid_scoped_distinct_host_time_count" in op.sql
  assert "p_hosts text[] DEFAULT NULL" in op.sql
  assert op.sql.count("p_hosts IS NULL OR h.host = ANY(p_hosts)") >= 2
  assert "UNION" in op.sql
  assert "p_hosts text[] DEFAULT NULL" not in op.reverse_sql
  assert "UNION" in op.reverse_sql


def test_0035_widens_job_data_jid_without_using_cast():
  """State AlterField plus typmod SQL. USING would rewrite the FK tables."""
  mod = importlib.import_module(
    "hpcperfstats.site.lib.machine.migrations.0035_job_data_jid_max_length"
  )
  assert mod.Migration.dependencies == [
    ("machine", "0034_metrics_host_data_sql_functions"),
  ]
  assert len(mod.Migration.operations) == 1
  op = mod.Migration.operations[0]
  assert isinstance(op, migrations.SeparateDatabaseAndState)
  state = op.state_operations
  assert len(state) == 1
  assert isinstance(state[0], migrations.AlterField)
  assert state[0].model_name == "job_data"
  assert state[0].name == "jid"
  assert state[0].field.max_length == 512
  assert state[0].field.primary_key is True
  assert len(op.database_operations) == 1
  db = op.database_operations[0]
  assert isinstance(db, migrations.RunSQL)
  sql = "\n".join(db.sql)
  reverse = "\n".join(db.reverse_sql)
  for text in (sql, reverse):
    assert "USING" not in text
    assert "host_data" not in text
    assert "proc_data" not in text
  assert "varchar(512)" in sql
  assert "varchar(32)" in reverse
  for name in (
    "metrics_data_jid_d251aeb6_fk_job_data_jid",
    "job_plot_artifact_jid_2614497c_fk_job_data_jid",
    "job_detail_artifact_jid_072a4361_fk_job_data_jid",
  ):
    assert name in sql
    assert name in reverse


def test_0032_has_no_host_data_null_dev_update():
  """Regression: the NULL dev -> '' UPDATE scanned every chunk (no index on
  dev), hours to a day on hpcperfstats03 even after the operator backfill;
  an EXISTS guard costs the same full scan. Backfill is operator-side only."""
  sql = _0032_sql().lower()
  assert "update host_data" not in sql
  assert "dev is null" not in sql
  assert "backfill_host_data_null_dev.sh" in sql


def test_no_pending_model_migrations():
  """Host Autodetector: no model/migration drift (0031-class Meta surprises)."""
  from django.apps import apps
  from django.db.migrations.autodetector import MigrationAutodetector
  from django.db.migrations.loader import MigrationLoader
  from django.db.migrations.state import ProjectState

  loader = MigrationLoader(None, ignore_no_migrations=True)
  changes = MigrationAutodetector(
    loader.project_state(),
    ProjectState.from_apps(apps),
  ).changes(graph=loader.graph)
  assert changes == {}, f"Pending model/migration drift: {sorted(changes)}"


def test_makemigrations_check_command_reports_no_changes(monkeypatch):
  """Run real ``makemigrations --check --dry-run`` on the host.

  Production used to call this at startup and silently emit Meta-option drift
  (``0031_alter_job_plot_artifact_options_and_more``). ``check_consistent_history``
  needs a live DB; stub it so the command's Autodetector path still runs.
  Compose re-runs the unpatched command in ``test_makemigrations_check_compose.py``.
  """
  from io import StringIO

  from django.core.management import call_command
  from django.core.management.base import CommandError
  from django.db.migrations.loader import MigrationLoader

  monkeypatch.setattr(
    MigrationLoader,
    "check_consistent_history",
    lambda self, connection: None,
  )

  out = StringIO()
  try:
    call_command(
      "makemigrations",
      "--check",
      "--dry-run",
      stdout=out,
      stderr=out,
    )
  except SystemExit as exc:
    code = exc.code if isinstance(exc.code, int) else 1
    if code != 0:
      raise AssertionError(
        "makemigrations --check found pending model/migration drift "
        f"(0031-class Meta / field surprises):\n{out.getvalue()}"
      ) from exc
  except CommandError as exc:
    raise AssertionError(
      f"makemigrations --check failed:\n{out.getvalue()}\n{exc}"
    ) from exc

  text = out.getvalue()
  assert "Migrations for" not in text, (
    "makemigrations --check would autogenerate new migration(s):\n" + text
  )


class _FakeCursor:
  """Records executed SQL; answers the extension and policy-job lookups."""

  def __init__(self, *, extension=True, job_id=1003):
    self.extension = extension
    self.job_id = job_id
    self.executed = []
    self._last = ""

  def __enter__(self):
    return self

  def __exit__(self, *exc):
    return False

  def execute(self, sql, params=None):
    self.executed.append((" ".join(str(sql).split()), params))
    self._last = str(sql)

  def fetchone(self):
    if "pg_extension" in self._last:
      return (1,) if self.extension else None
    if "timescaledb_information.jobs" in self._last:
      return None if self.job_id is None else (self.job_id,)
    return None


class _FakeEditor:
  def __init__(self, cursor, vendor="postgresql"):
    self.connection = type(
      "Conn", (), {"vendor": vendor, "cursor": lambda _self: cursor}
    )()


def _compression_schedule_module():
  return importlib.import_module(
    "hpcperfstats.site.lib.machine.compression_schedule"
  )


def _migration_module(name):
  return importlib.import_module(
    f"hpcperfstats.site.lib.machine.migrations.{name}"
  )


def test_compression_schedule_pins_daily_fixed_schedule_without_max_runtime(
  monkeypatch,
):
  mod = _compression_schedule_module()
  monkeypatch.setattr(mod.cfg, "get_timezone", lambda: "America/Chicago")
  cursor = _FakeCursor()
  mod.pin_compression_schedule(None, _FakeEditor(cursor))
  alter = [e for e in cursor.executed if "alter_job" in e[0]]
  assert len(alter) == 1
  sql, params = alter[0]
  assert "fixed_schedule => true" in sql
  assert "INTERVAL '1 day'" in sql
  assert "max_runtime => INTERVAL '0'" in sql
  assert params == [
    1003,
    "America/Chicago",
    "America/Chicago",
    "America/Chicago",
  ]


def test_compression_schedule_job_lookup_param_is_a_valid_array_literal():
  """psycopg 3 sends a tuple as a composite literal; ``IN %s`` then fails.

  Regression: web crash-looped on ``syntax error at or near
  '(policy_compression,policy_columnstore)'``. Render the real parameter
  through psycopg's adapter, which the fake cursors above do not exercise.
  """
  from psycopg import adapt

  mod = _compression_schedule_module()
  cursor = _FakeCursor()
  mod.pin_compression_schedule(None, _FakeEditor(cursor))
  lookups = [
    e for e in cursor.executed if "timescaledb_information.jobs" in e[0]
  ]
  assert len(lookups) == 1
  sql, params = lookups[0]
  assert "ANY(" in sql
  assert " IN %s" not in sql
  literal = adapt.Transformer().as_literal(params[0])
  assert literal.startswith(b"'{") and literal.endswith(b"}'")
  assert b"policy_compression" in literal


def test_compression_schedule_skips_only_without_timescale_or_pg(
  monkeypatch,
):
  mod = _compression_schedule_module()
  monkeypatch.setattr(mod.cfg, "get_timezone", lambda: "UTC")
  for cursor, vendor in (
    (_FakeCursor(extension=False), "postgresql"),
    (_FakeCursor(), "sqlite"),
  ):
    mod.pin_compression_schedule(None, _FakeEditor(cursor, vendor))
    assert not [e for e in cursor.executed if "alter_job" in e[0]]


def test_compression_schedule_pin_raises_when_policy_missing(monkeypatch):
  """Regression (hpcperfstats03): 0032 soft-skipped, so 0040's pin found no
  policy, did nothing and was recorded applied with the schedule unpinned.
  With Timescale present a missing policy must raise; the reverse step
  stays tolerant."""
  mod = _compression_schedule_module()
  monkeypatch.setattr(mod.cfg, "get_timezone", lambda: "UTC")
  cursor = _FakeCursor(job_id=None)
  with pytest.raises(RuntimeError, match="compression policy missing"):
    mod.pin_compression_schedule(None, _FakeEditor(cursor))
  assert not [e for e in cursor.executed if "alter_job" in e[0]]
  restore = _FakeCursor(job_id=None)
  mod.restore_compression_schedule(None, _FakeEditor(restore))
  assert not [e for e in restore.executed if "alter_job" in e[0]]


def test_compression_schedule_restore_is_floating_12_hours():
  mod = _compression_schedule_module()
  cursor = _FakeCursor()
  mod.restore_compression_schedule(None, _FakeEditor(cursor))
  alter = [e for e in cursor.executed if "alter_job" in e[0]]
  assert len(alter) == 1
  assert "fixed_schedule => false" in alter[0][0]
  assert "INTERVAL '12 hours'" in alter[0][0]


def test_0040_pins_schedule_and_reverses_it():
  mod = _migration_module("0040_host_data_compression_schedule")
  helper = _compression_schedule_module()
  op = mod.Migration.operations[0]
  assert isinstance(op, migrations.RunPython)
  assert op.code is helper.pin_compression_schedule
  assert op.reverse_code is helper.restore_compression_schedule
  assert mod.Migration.dependencies == [
    ("machine", "0039_jid_scoped_distinct_host_filter")
  ]


def test_0032_phase2_repins_schedule_after_policy_readd():
  mod = _migration_module("0032_host_data_unique_include_dev_db")
  helper = _compression_schedule_module()
  ops = mod.Migration.operations
  assert isinstance(ops[0], migrations.RunSQL)
  assert "add_compression_policy" in ops[0].sql
  assert isinstance(ops[-1], migrations.RunPython)
  assert ops[-1].code is helper.pin_compression_schedule


def test_0043_adds_provenance_columns_cursor_table_and_concurrent_index():
  """0043: three nullable job_data columns (no rewrite), the
  metrics_scheduler_state table, and the version index built CONCURRENTLY
  (atomic=False) so startup migrate never blocks job_data writes."""
  mod = _migration_module("0043_job_data_metrics_version")
  assert mod.Migration.atomic is False
  assert mod.Migration.dependencies == [
    ("machine", "0042_job_data_metrics_dirty_idx")
  ]
  state_sep, run_py, index_sep = mod.Migration.operations
  assert state_sep.database_operations == []
  added = {
    op.name
    for op in state_sep.state_operations
    if isinstance(op, migrations.AddField)
  }
  assert (
    added
    == set(mod._COLUMNS)
    == {
      "metrics_version",
      "metrics_coverage",
      "metrics_skipped_since",
    }
  )
  for op in state_sep.state_operations:
    if isinstance(op, migrations.AddField):
      assert op.field.null is True and op.field.default is models.NOT_PROVIDED
  created = [
    op
    for op in state_sep.state_operations
    if isinstance(op, migrations.CreateModel)
  ]
  assert [op.name for op in created] == ["metrics_scheduler_state"]
  assert isinstance(run_py, migrations.RunPython)
  assert run_py.code is mod._create_missing
  assert run_py.reverse_code is mod._drop_created
  assert index_sep.database_operations[0].sql == [
    "SET statement_timeout = 0",
    "DROP INDEX CONCURRENTLY IF EXISTS job_data_metrics_version_idx",
    "CREATE INDEX CONCURRENTLY job_data_metrics_version_idx"
    " ON job_data (metrics_version, end_time)",
    "RESET statement_timeout",
  ]


def _run_0043_create_missing(present_columns, present_tables):
  """Run 0043's RunPython against a fake schema editor; return its calls."""
  from types import SimpleNamespace
  from unittest import mock

  mod = _migration_module("0043_job_data_metrics_version")
  introspection = mock.Mock()
  introspection.get_table_description.return_value = [
    SimpleNamespace(name=n) for n in ("jid", *present_columns)
  ]
  introspection.table_names.return_value = ["job_data", *present_tables]
  editor = mock.MagicMock()
  editor.connection.introspection = introspection
  job_data = mock.Mock()
  job_data._meta.get_field.side_effect = lambda name: name
  state_model = mock.Mock()
  apps = mock.Mock()
  apps.get_model.side_effect = lambda app, name: (
    job_data if name == "job_data" else state_model
  )
  mod._create_missing(apps, editor)
  added = [c.args[1] for c in editor.add_field.call_args_list]
  created = [c.args[0] for c in editor.create_model.call_args_list]
  return added, created, state_model


def test_0043_rerun_after_partial_apply_skips_existing_columns():
  """hpcperfstats02: the first non-atomic run committed metrics_version
  before the index build was cancelled, so the rerun hit DuplicateColumn
  on AddField. Only the missing schema pieces may be created."""
  added, created, _ = _run_0043_create_missing(["metrics_version"], [])
  assert added == ["metrics_coverage", "metrics_skipped_since"]
  assert len(created) == 1
  added, created, _ = _run_0043_create_missing(
    ["metrics_version", "metrics_coverage", "metrics_skipped_since"],
    ["metrics_scheduler_state"],
  )
  assert added == [] and created == []


def test_0043_fresh_database_creates_every_column_and_the_table():
  added, created, state_model = _run_0043_create_missing([], [])
  assert added == [
    "metrics_version",
    "metrics_coverage",
    "metrics_skipped_since",
  ]
  assert created == [state_model]


def test_0044_concurrent_index_lifts_timeout_and_drops_invalid_leftover():
  """0044: CREATE INDEX CONCURRENTLY waits for every open transaction, so it
  must run with session statement_timeout = 0 (prod hit the 120s default and
  was cancelled). A cancelled build leaves an INVALID index that IF NOT EXISTS
  would keep, so the leftover is dropped before an unconditional create."""
  mod = _migration_module("0044_job_affinity_host_reported_idx")
  assert mod.Migration.atomic is False
  (sep,) = mod.Migration.operations
  run_sql = sep.database_operations[0]
  # A list runs one statement per execute, outside any transaction block.
  assert run_sql.sql == [
    "SET statement_timeout = 0",
    "DROP INDEX CONCURRENTLY IF EXISTS job_affinity_host_reported_idx",
    "CREATE INDEX CONCURRENTLY job_affinity_host_reported_idx"
    " ON job_affinity (host, reported_at)",
    "RESET statement_timeout",
  ]
  assert run_sql.reverse_sql[0] == "SET statement_timeout = 0"
  assert "DROP INDEX CONCURRENTLY IF EXISTS" in run_sql.reverse_sql[1]


def test_0048_adds_rank_and_indexes_without_a_data_update():
  """0048: nullable stored Performance rank (metadata-only AddField), the
  filter index, one sort index per direction (unranked last both ways) and
  the partial index the rank thread fills through; no RunSQL / RunPython, so
  no table rewrite at startup."""
  from hpcperfstats.site.lib.machine.models import job_data

  mod = _migration_module("0048_job_data_performance_sort_rank")
  assert mod.Migration.dependencies == [
    ("machine", "0047_host_sentinel_summary_no_data_codes")
  ]
  add_field, *add_indexes = mod.Migration.operations
  assert isinstance(add_field, migrations.AddField)
  assert add_field.name == "performance_sort_rank"
  assert isinstance(add_field.field, models.SmallIntegerField)
  assert add_field.field.null is True
  assert all(isinstance(op, migrations.AddIndex) for op in add_indexes)
  by_name = {op.index.name: op.index for op in add_indexes}
  model_indexes = {i.name: i for i in job_data._meta.indexes}
  assert set(by_name) == {
    "job_data_perf_rank_idx",
    "job_data_perf_group_asc_idx",
    "job_data_perf_group_desc_idx",
    "job_data_perf_unranked_idx",
  }
  for name, index in by_name.items():
    assert index.deconstruct() == model_indexes[name].deconstruct(), name
  asc = by_name["job_data_perf_group_asc_idx"].expressions[0]
  desc = by_name["job_data_perf_group_desc_idx"].expressions[0]
  assert asc.nulls_last and desc.nulls_first
  assert by_name["job_data_perf_unranked_idx"].condition == models.Q(
    performance_sort_rank__isnull=True
  )


def test_0032_fails_closed_without_null_dev_backfill_marker():
  """Regression: with the UPDATE gone, 0032 must not build the 5-col UNIQUE
  over leftover NULL dev rows. The backfill script's column-comment marker
  is the cheap proof; a missing marker on a non-empty table raises (a
  soft-skip would record 0032 applied and never retry)."""
  sql = _0032_sql()
  marker = "'hpcperfstats:null-dev-backfill-complete'"
  assert marker in sql
  assert "IF EXISTS (SELECT 1 FROM host_data)" in sql
  assert "col_description(" in sql
  gate = sql.index(marker)
  assert "RAISE EXCEPTION" in sql[gate : gate + 400]
  # Gate precedes the constraint swap.
  assert gate < sql.index("DROP CONSTRAINT %I")
  assert gate < sql.index("UNIQUE (time, host, type, event, dev)")
  script = (
    importlib.import_module("pathlib").Path(__file__).resolve().parents[5]
    / "scripts"
    / "retired"
    / "backfill_host_data_null_dev.sh"
  ).read_text(encoding="utf-8")
  assert 'NULL_DEV_MARKER="hpcperfstats:null-dev-backfill-complete"' in script


def test_0045_drops_duplicate_indexes_retrying_lock_then_raising():
  """0045: drop indexes that duplicate another on the same columns. host_data
  is a hypertable (no CONCURRENTLY), so each attempt is bounded by
  lock_timeout. Regression: a busy lock used to soft-skip with a NOTICE, so
  Django recorded 0045 applied with the duplicates still present and no later
  migrate retried. Now it retries a bounded number of times, then raises so
  0045 stays unapplied."""
  mod = _migration_module("0045_drop_duplicate_indexes")
  assert mod.Migration.atomic is False
  assert mod.Migration.dependencies == [
    ("machine", "0044_job_affinity_host_reported_idx")
  ]
  (sep,) = mod.Migration.operations
  assert isinstance(sep, migrations.SeparateDatabaseAndState)
  (run_sql,) = sep.database_operations
  stmts = run_sql.sql
  assert stmts[0] == "SET statement_timeout = 0"
  assert stmts[1] == f"SET lock_timeout = '{mod.LOCK_WAIT}'"
  do_block = stmts[2]
  assert (
    "DROP INDEX IF EXISTS public.host_data_host_eda1c8_idx,"
    " public.host_data_jid_9e84c4_idx;"
  ) in do_block
  assert "CONCURRENTLY" not in do_block
  handler = do_block[do_block.index("EXCEPTION WHEN lock_not_available") :]
  # The handler must end in RAISE EXCEPTION after the bounded attempts, never
  # fall through to success.
  assert f"IF attempt >= {mod.LOCK_ATTEMPTS} THEN" in handler
  assert handler.index("RAISE EXCEPTION") < handler.index("RAISE NOTICE")
  assert f"pg_sleep({mod.RETRY_PAUSE_S})" in handler
  assert "skipping" not in do_block
  # Bounded: worst case stays a couple of minutes for startup migrate.
  wait_s = int(mod.LOCK_WAIT.rstrip("s"))
  assert mod.LOCK_ATTEMPTS * (wait_s + mod.RETRY_PAUSE_S) <= 180
  assert stmts[3:] == [
    "RESET lock_timeout",
    "DROP INDEX CONCURRENTLY IF EXISTS job_data_end_time_idx",
    "DROP INDEX CONCURRENTLY IF EXISTS api_keys_username_idx",
    "RESET statement_timeout",
  ]
  # The surviving twin of each pair must never be dropped.
  joined = "\n".join(stmts)
  for kept in (
    "host_data_host_time_desc_idx",
    "host_data_jid_time_desc_idx",
    "job_data_end_time_92c40c24",
    "api_keys_username_aab1bc62",
  ):
    assert kept not in joined
  removed = [
    (op.model_name, op.name)
    for op in sep.state_operations
    if isinstance(op, migrations.RemoveIndex)
  ]
  assert removed == [
    ("host_data", "host_data_host_eda1c8_idx"),
    ("host_data", "host_data_jid_9e84c4_idx"),
    ("apikey", "api_keys_username_idx"),
  ]
  assert all(
    "CREATE INDEX IF NOT EXISTS" in s for s in run_sql.reverse_sql[1:-1]
  )


# Guard patterns for .claude/rules/migration-fail-closed-gates.md. NOTICE messages often
# contain ';' themselves, so the first pattern skips quoted strings.
_NOTICE_THEN_RETURN = re.compile(
  r"RAISE\s+NOTICE(?:'[^']*'|[^;'])*;\s*RETURN\s*;", re.IGNORECASE
)
_EXCEPTION_SWALLOWED_BY_NOTICE = re.compile(
  r"EXCEPTION\s+WHEN\s+[\w\s]+?\s+THEN\s+RAISE\s+NOTICE", re.IGNORECASE
)
# Gate from 0032 before the fail-closed fix (commit 7dd5ecbc), verbatim except
# the doc path, which now points at the history record: the soft-skip that
# left hpcperfstats03 without a UNIQUE or compression policy.
_OLD_0032_SOFT_SKIP = """
            IF COALESCE(compressed_n, 0) > 0 THEN
              RAISE NOTICE
                '0032_host_data_unique_include_dev_db: skipping — % compressed host_data chunk(s); decompress first (see docs/history/host-data-dev-uniqueness-rollout.md)',
                compressed_n;
              RETURN;
            END IF;
"""


def test_soft_skip_guard_patterns_catch_known_bad_shapes():
  """The guard must fail on the real 0032 soft-skip (message with ';') and
  on an exception handler that only prints a NOTICE (old 0045 draft), and
  must not flag the idempotent duplicate_object handler in 0002."""
  assert _NOTICE_THEN_RETURN.search(_OLD_0032_SOFT_SKIP)
  assert _EXCEPTION_SWALLOWED_BY_NOTICE.search(
    "EXCEPTION WHEN lock_not_available THEN\n  RAISE NOTICE 'skip %', idx;"
  )
  assert not _EXCEPTION_SWALLOWED_BY_NOTICE.search(
    "EXCEPTION WHEN duplicate_object THEN NULL; END"
  )
  fixed = _0032_sql()
  assert not _NOTICE_THEN_RETURN.search(fixed)


def test_notice_then_return_has_no_exponential_backtracking():
  """An unterminated run of ``''`` must fail fast (CodeQL py/redos), and a
  quoted message with an escaped quote and ';' must still be skipped.

  The old ``'(?:[^']|'')*'`` could match each ``''`` as an escape or as
  end+start quote, so the backtracking doubled with every pair."""
  assert _NOTICE_THEN_RETURN.search("RAISE NOTICE 'it''s; skipped'; RETURN;")
  hostile = "raise notice '" + "''" * 40
  assert not _NOTICE_THEN_RETURN.search(hostile)


def test_no_migration_soft_skips_required_work():
  """Guard for .claude/rules/migration-fail-closed-gates.md: a NOTICE followed by RETURN,
  or an exception handler that only prints a NOTICE, lets Django record the
  migration applied with its work missing (hpcperfstats03 0032). Unmet gates
  must RAISE EXCEPTION so the migration stays unapplied and retries."""
  from pathlib import Path

  mig_dir = Path(_migration_module("0001_initial").__file__).parent
  offenders = [
    f"{path.name}: {pat.pattern}"
    for path in sorted(mig_dir.glob("0*.py"))
    for pat in (_NOTICE_THEN_RETURN, _EXCEPTION_SWALLOWED_BY_NOTICE)
    if pat.search(path.read_text(encoding="utf-8"))
  ]
  assert offenders == [], offenders


def test_host_data_value_columns_are_double_precision():
  """host_data value / arc / delta are double precision (float8) in 0001 and
  the model, so a fresh PG18 keeps raw counters above 2^24 exact. Databases
  that already applied 0001 (PG15) keep real and never re-run it; there is
  no later migration that retypes them."""
  from django.db import connection

  from hpcperfstats.site.lib.machine.models import host_data

  mod = _migration_module("0001_initial")
  create = next(
    op
    for op in mod.Migration.operations
    if isinstance(op, migrations.CreateModel) and op.name == "host_data"
  )
  fields = dict(create.fields)
  for name in ("value", "arc", "delta"):
    assert type(fields[name]) is models.FloatField, name
    field = host_data._meta.get_field(name)
    assert type(field) is models.FloatField, name
    assert field.db_type(connection) == "double precision", name


def test_0049_clears_dirty_stamps_on_jobs_below_min_runtime():
  """0049: update_metrics never lists jobs shorter than
  METRICS_MIN_RUNTIME_S, so their metrics_dirty_at stamps were never
  consumed. One bounded UPDATE over the partial metrics_dirty index (only
  stamped rows), NULL runtime kept, no-op reverse."""
  from hpcperfstats.site.lib.machine.cache_utils import METRICS_MIN_RUNTIME_S

  mod = _migration_module("0049_clear_short_job_metrics_dirty")
  assert mod.Migration.dependencies == [
    ("machine", "0048_job_data_performance_sort_rank")
  ]
  (op,) = mod.Migration.operations
  assert isinstance(op, migrations.RunSQL)
  assert op.sql == (
    "UPDATE job_data SET metrics_dirty_at = NULL"
    " WHERE metrics_dirty_at IS NOT NULL"
    f" AND runtime < {METRICS_MIN_RUNTIME_S}"
  )
  assert op.reverse_sql == migrations.RunSQL.noop
