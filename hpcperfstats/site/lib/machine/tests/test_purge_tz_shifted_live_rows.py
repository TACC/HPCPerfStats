"""purge_tz_shifted_live_rows against the compose Postgres (skips off compose).

hpcperfstats04 2026-12-18 shape: listend live ingest wrote each sample
21600 s early, sync_timedb later wrote the same sample at its true time, so
a phantom row has a twin exactly 6 h later with the same key and value.
"""

from __future__ import annotations

import datetime as dt
import io

import pytest
from django.core.management import call_command
from django.db import connection

HOST = "purge-tz-h1.example"
OTHER = "purge-tz-h2.example"
T0 = dt.datetime(2026, 12, 17, 23, 0, 0, tzinfo=dt.UTC)
SHIFT = dt.timedelta(seconds=21600)
WINDOW = {"start": "2026-12-17T22:54", "end": "2026-12-18T00:00"}

pytestmark = pytest.mark.django_db(transaction=True)


def _exec(sql, params=()):
  with connection.cursor() as cur:
    cur.execute(sql, params)


def _row(t, host, typ, event, value, dev=""):
  return (t, host, "7001", typ, dev, event, "cs", value, None, None)


@pytest.fixture
def seeded():
  """Phantoms with twins, a real row without one, and a value mismatch."""
  t1 = T0 + dt.timedelta(minutes=10)
  t2 = T0 + dt.timedelta(minutes=20)
  t3 = T0 + dt.timedelta(minutes=30)
  rows = [
    # Two phantoms (one GPU row with a device) and their true-time twins.
    _row(T0, HOST, "host_cpu", "user", 100.0),
    _row(T0 + SHIFT, HOST, "host_cpu", "user", 100.0),
    _row(t1, HOST, "nvidia_gpu", "gpu_util", 50.0, dev="0"),
    _row(t1 + SHIFT, HOST, "nvidia_gpu", "gpu_util", 50.0, dev="0"),
    # Real row whose second 6 h later holds a different value: kept.
    _row(t2, HOST, "host_cpu", "user", 200.0),
    _row(t2 + SHIFT, HOST, "host_cpu", "user", 999.0),
    # Real row with nothing 6 h later: kept.
    _row(t3, HOST, "host_cpu", "user", 300.0),
    # Same phantom shape on a host outside --host: untouched.
    _row(T0, OTHER, "host_cpu", "user", 1.0),
    _row(T0 + SHIFT, OTHER, "host_cpu", "user", 1.0),
  ]
  with connection.cursor() as cur:
    cur.executemany(
      "INSERT INTO host_data (time, host, jid, type, dev, event, unit, value, "
      "delta, arc) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
      rows,
    )
  job = (
    "INSERT INTO job_data (jid, submit_time, start_time, end_time, "
    "username, host_list, nhosts, ncores, runtime) VALUES "
    "(%s, %s, %s, %s, 'u', %s, 1, 144, %s)"
  )
  hour = dt.timedelta(hours=1)
  three_min = dt.timedelta(minutes=3)
  for jid, start, end, hosts, runtime in (
    # Overlaps the purged hour on the short host name: stamped.
    ("7001", T0 - hour, T0 + hour, ["purge-tz-h1"], 7200),
    # Same window, too short for update_metrics: never stamped.
    ("7002", T0, T0 + three_min, [HOST], 180),
    # Other host: never stamped.
    ("7003", T0 - hour, T0 + hour, [OTHER], 7200),
  ):
    _exec(job, [jid, start, start, end, hosts, runtime])


def _times(host):
  with connection.cursor() as cur:
    cur.execute(
      "SELECT time FROM host_data WHERE host = %s ORDER BY time", [host]
    )
    return [r[0] for r in cur.fetchall()]


def _dirty(jid):
  with connection.cursor() as cur:
    cur.execute("SELECT metrics_dirty_at FROM job_data WHERE jid = %s", [jid])
    return cur.fetchone()[0]


def _run(**opts):
  out = io.StringIO()
  call_command(
    "purge_tz_shifted_live_rows", host=[HOST], stdout=out, **WINDOW, **opts
  )
  return out.getvalue()


def test_purge_deletes_only_rows_with_a_twin_21600_s_later(seeded):
  out = _run(apply=True)
  assert "matched=2 unmatched=2 deleted=2" in out
  kept = _times(HOST)
  assert T0 not in kept
  assert T0 + dt.timedelta(minutes=10) not in kept
  for t in (20, 30):
    assert T0 + dt.timedelta(minutes=t) in kept
  # Twins and the other host stay.
  assert T0 + SHIFT in kept
  assert _times(OTHER) == [T0, T0 + SHIFT]


def test_purge_dry_run_deletes_nothing(seeded):
  before = _times(HOST)
  out = _run()
  assert out.startswith("DRY RUN hosts=1")
  assert "matched=2 unmatched=2 deleted=0 jobs_dirty=1" in out
  assert _times(HOST) == before
  assert _dirty("7001") is None


def test_purge_is_idempotent(seeded):
  _run(apply=True)
  after = _times(HOST)
  out = _run(apply=True)
  assert "matched=0" in out and "TOTAL rows=2 matched=0 deleted=0" in out
  assert _times(HOST) == after


def test_purge_stamps_overlapping_jobs_dirty(seeded):
  out = _run(apply=True)
  assert "jobs_dirty=1" in out
  assert _dirty("7001") is not None
  assert _dirty("7002") is None
  assert _dirty("7003") is None


def test_purge_hourly_lines_at_verbosity_2(seeded):
  out = _run(verbosity=2)
  assert "purge_tz hour host=purge-tz-h1.example" in out
  assert "start=2026-12-17T22:54:00+00:00 rows=4 matched=2" in out


def test_discovery_resolves_short_job_host_names(seeded, monkeypatch):
  """Without --host, a host known only by its short name on a job in the
  window is purged too, and the first line counts each source."""
  from hpcperfstats.site.lib.machine import host_data_latest

  monkeypatch.setattr(
    host_data_latest, "list_recent_host_fqdns_from_valkey", lambda: [HOST]
  )
  _exec(
    "INSERT INTO job_data (jid, submit_time, start_time, end_time, "
    "username, host_list, nhosts, ncores, runtime) VALUES "
    "('7004', %s, %s, %s, 'u', %s, 1, 144, 7200)",
    [T0, T0, T0 + dt.timedelta(hours=1), ["purge-tz-h3"]],
  )
  out = io.StringIO()
  call_command("purge_tz_shifted_live_rows", stdout=out, **WINDOW)
  text = out.getvalue()
  assert text.startswith(
    "DRY RUN hosts=3 recent=1 job_hosts=4 short_unresolved=0 "
  )
  assert "purge_tz host=purge-tz-h3.example rows=0" in text
  assert "purge_tz host=purge-tz-h2.example rows=1 matched=1" in text
