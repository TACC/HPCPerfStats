"""site_smoke DB truth session is read-only on compose PostgreSQL, reconnects too.

Compose only (``HPCPERFSTATS_COMPOSE_NETWORK=1``, run through
``tests/run_db_pytest_workflow.sh``): builds a second connection to the test
database with the ``site_smoke.smoke_settings`` libpq options and proves a
write fails after setup and after a forced reconnect.
"""

from __future__ import annotations

import os

import pytest
from django.db import DatabaseError

from hpcperfstats.tests.site_smoke_import import make_ctx

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke import truth_db
from site_smoke.finding import HarnessError
from site_smoke.truth_db import TruthDB
from smoke_core.readonly_db import PROBE_SQL, READ_ONLY_SQLSTATE, sqlstate
# isort: on

pytestmark = [
  pytest.mark.skipif(
    os.environ.get("HPCPERFSTATS_COMPOSE_NETWORK") != "1",
    reason="needs compose PostgreSQL (tests/run_db_pytest_workflow.sh)",
  ),
  pytest.mark.django_db(transaction=True),
]

WRITES = (
  PROBE_SQL,
  "UPDATE job_data SET state = state WHERE false",
)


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


def _assert_writes_refused(wrapper) -> None:
  """Every write statement fails with the read-only SQLSTATE."""
  for sql in WRITES:
    with wrapper.cursor() as cur, pytest.raises(DatabaseError) as info:
      cur.execute(sql)
    assert sqlstate(info.value) == READ_ONLY_SQLSTATE, sql


def test_write_fails_after_setup(ro_connection) -> None:
  """After ensure_read_only a write through the smoke session fails."""
  truth = TruthDB(ro_connection, "UTC")
  truth.ensure_read_only()
  _assert_writes_refused(ro_connection)
  with ro_connection.cursor() as cur:
    cur.execute("SHOW statement_timeout")
    assert cur.fetchone()[0] == "30s"


def test_write_fails_after_forced_reconnect_from_options_alone(
  ro_connection,
) -> None:
  """A brand-new connection is read-only before any SET runs (libpq options)."""
  TruthDB(ro_connection, "UTC").ensure_read_only()
  ro_connection.close()
  ro_connection.ensure_connection()
  with ro_connection.cursor() as cur:
    cur.execute("SHOW default_transaction_read_only")
    assert cur.fetchone()[0] == "on"
  _assert_writes_refused(ro_connection)


def test_truth_reverifies_after_reconnect(ro_connection) -> None:
  """TruthDB re-runs setup and the probe on the new link, then queries."""
  truth = TruthDB(ro_connection, "UTC")
  truth.query("DD_USER_COUNT", {"value": "nobody"})
  first = truth._raw
  ro_connection.close()
  rows = truth.query("DD_USER_COUNT", {"value": "nobody"})
  assert rows == [{"n": 0}]
  assert truth._raw is not None and truth._raw is not first
  _assert_writes_refused(ro_connection)


def test_open_truth_accepts_smoke_options(ro_connection, tmp_path) -> None:
  """open_truth stores a verified TruthDB for the smoke connection."""
  ctx = make_ctx(tmp_path)
  truth_db.open_truth(ctx, ro_connection)
  assert isinstance(ctx.truth, TruthDB)
  _assert_writes_refused(ro_connection)


def test_open_truth_refuses_product_settings(tmp_path) -> None:
  """The product connection lacks the read-only options: harness error."""
  from django.db import connection

  ctx = make_ctx(tmp_path)
  with pytest.raises(HarnessError) as info:
    truth_db.open_truth(ctx, connection)
  assert info.value.finding_id == "TRUTH-DB-SETTINGS"
