"""first_last_scoped_times bisection: UTC arithmetic and the step bound.

hpcperfstats04 2026-12-21: 23-26 metrics-pool threads sat for hours in the
first bisection loop. ``jid_table`` passes the job window in the site zone
(``ZoneInfo``), ``datetime + timedelta`` adds wall time there, and across
the 2026-11-01 fall-back a midpoint landed an hour past ``hi``, so the
probe returned an owned sample at or after ``hi`` and the interval never
shrank. Bisection now runs in UTC, and each loop fails the job after
``FIRST_LAST_BISECT_MAX_STEPS`` steps with one rate-limited WARN.
"""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.db import connection

import hpcperfstats.analysis.metrics.lib.metrics_host_data_sql as sql_mod
from hpcperfstats.analysis.metrics.lib import metrics
from hpcperfstats.dbload.lib.daemon_telemetry import LogThrottle

CHI = ZoneInfo("America/Chicago")
MAX = sql_mod.FIRST_LAST_BISECT_MAX_STEPS
# The old loop never ended on these inputs: past this many probes the fake
# cursor raises AssertionError, so the old code fails the test, not hangs it.
RUNAWAY_PROBES = 4 * MAX
FALL_BACK = datetime(2026, 11, 1, 6, tzinfo=UTC)


class _Cursor:
  """Fake cursor over one host's samples; ``answer`` may override probes.

  Attributes:
    samples: Sorted sample times (UTC).
    owned: Samples with a job row.
    answer: ``answer(asc, a, b, n)`` returning a row to force, or None.
    probes: Probes executed.
    row: Row the last probe returned.
  """

  def __init__(self, samples, owned, answer=None):
    self.samples, self.owned, self.answer = samples, owned, answer
    self.probes = 0
    self.row = None

  def __enter__(self):
    return self

  def __exit__(self, *_a):
    return False

  def execute(self, sql, params):
    self.probes += 1
    if self.probes > RUNAWAY_PROBES:
      raise AssertionError(f"bisection still running after {self.probes}")
    asc, a, b = "ASC" in sql, params[1], params[2]
    forced = self.answer(asc, a, b, self.probes) if self.answer else None
    if forced is not None:
      self.row = forced
      return
    if asc:
      hits = [s for s in self.samples if a <= s < b]
      t = min(hits) if hits else None
    else:
      hits = [s for s in self.samples if a < s <= b]
      t = max(hits) if hits else None
    self.row = None if t is None else (t, 1 if t in self.owned else None)

  def fetchone(self):
    return self.row


def _minutes(st, et):
  """Sample every 60 s from ``st`` to ``et`` (UTC)."""
  t, out = st.astimezone(UTC), []
  while t <= et:
    out.append(t)
    t += timedelta(seconds=60)
  return out


@pytest.fixture
def warns(monkeypatch):
  """Fresh bound throttle; collect the WARN lines."""
  lines = []
  monkeypatch.setattr(
    sql_mod,
    "_FIRST_LAST_BOUND_LOG",
    LogThrottle(sql_mod.FIRST_LAST_BOUND_LOG_INTERVAL_S),
  )
  monkeypatch.setattr(sql_mod, "log_print", lambda msg, **_k: lines.append(msg))
  return lines


def _use(monkeypatch, cur):
  monkeypatch.setattr(connection, "cursor", lambda: cur)
  return cur


ST = datetime(2026, 12, 1, 10, tzinfo=UTC)
ET = datetime(2026, 12, 1, 15, tzinfo=UTC)


def test_first_loop_that_never_shrinks_fails_job_after_bound(
  monkeypatch, warns
):
  """Every probe answers the anchor (outside ``(lo, mid]``), so ``hi``
  never moves: the job fails after MAX steps of loop 1 with one WARN."""
  anchor = ST + timedelta(hours=3)
  cur = _use(monkeypatch, _Cursor([], set(), answer=lambda *_a: (anchor, 1)))
  with pytest.raises(RuntimeError, match=f"first bisection exceeded.*{MAX}"):
    sql_mod.first_last_scoped_times(["c1.x"], ST, ET, "4242")
  assert cur.probes == 1 + MAX
  assert len(warns) == 1
  line = warns[0]
  assert line.startswith("WARN metrics first_last bisection bound ")
  for tok in (
    "jid=4242",
    "host=c1.x",
    "loop=first",
    f"steps={MAX}",
    f"t={anchor}",
    "own=True",
    "suppressed_n=0",
  ):
    assert tok in line


def test_last_loop_that_never_shrinks_fails_job_after_bound(monkeypatch, warns):
  """Loop 1 converges; loop 2 always gets the anchor back as the earliest
  owned sample of ``[mid, hi)``, so ``lo`` never moves."""
  samples = _minutes(ST, ET)
  anchor = next(s for s in samples if s >= ST + (ET - ST) / 2)

  def answer(asc, a, b, n):
    return (anchor, 1) if asc and n > 1 else None

  cur = _use(monkeypatch, _Cursor(samples, set(samples), answer=answer))
  with pytest.raises(RuntimeError, match="last bisection exceeded"):
    sql_mod.first_last_scoped_times(["c2.x"], ST, ET, "77")
  assert cur.probes <= 1 + 64 + MAX
  assert len(warns) == 1
  assert "loop=last" in warns[0] and "host=c2.x" in warns[0]


def test_bound_warn_is_rate_limited_and_counts_suppressed(monkeypatch, warns):
  """Two failures inside the interval log once; the next line after the
  interval carries ``suppressed_n=1``."""
  anchor = ST + timedelta(hours=3)
  monkeypatch.setattr(
    connection,
    "cursor",
    lambda: _Cursor([], set(), answer=lambda *_a: (anchor, 1)),
  )
  for _ in range(2):
    with pytest.raises(RuntimeError):
      sql_mod.first_last_scoped_times(["c1.x"], ST, ET, "1")
  assert len(warns) == 1
  sql_mod._FIRST_LAST_BOUND_LOG.last_monotonic -= (
    sql_mod.FIRST_LAST_BOUND_LOG_INTERVAL_S
  )
  with pytest.raises(RuntimeError):
    sql_mod.first_last_scoped_times(["c1.x"], ST, ET, "1")
  assert len(warns) == 2
  assert "suppressed_n=1" in warns[1]


def test_convergent_run_is_unchanged_and_under_the_bound(monkeypatch, warns):
  """Honest probes: exact first / last owned samples, no WARN."""
  samples = _minutes(ST, ET)
  first, last = samples[3], samples[-7]
  owned = {s for s in samples if first <= s <= last}
  cur = _use(monkeypatch, _Cursor(samples, owned))
  out = sql_mod.first_last_scoped_times(["c1.x"], ST, ET, "9")
  assert out == {"c1.x": (first, last)}
  assert cur.probes <= 1 + 2 * 64
  assert warns == []


@pytest.mark.parametrize("minute", [32, 39, 46, 53])
def test_fall_back_window_in_site_zone_converges(monkeypatch, warns, minute):
  """hpcperfstats04 2026-12-21: window in America/Chicago across the
  2026-11-01 fall-back, first owned sample in the hour after it. The old
  wall-clock midpoint never converged; UTC bisection finds the exact
  bounds in well under the step bound."""
  st, et = FALL_BACK - timedelta(hours=3), FALL_BACK + timedelta(hours=20)
  samples = _minutes(st, et)
  first = FALL_BACK + timedelta(minutes=minute)
  last = et - timedelta(minutes=5)
  owned = {s for s in samples if first <= s <= last}
  cur = _use(monkeypatch, _Cursor(samples, owned))
  out = sql_mod.first_last_scoped_times(
    ["c3.x"], st.astimezone(CHI), et.astimezone(CHI), "5"
  )
  assert out == {"c3.x": (first, last)}
  assert cur.probes <= 1 + 2 * 64
  assert warns == []


def test_mid_sample_probe_uses_real_midpoint_across_fall_back(monkeypatch):
  """A 3 h window 00:30 CDT - 02:30 CST: the ownership probe starts at
  07:00 UTC. Wall-clock arithmetic put it at 08:00 UTC (02:00 CST)."""
  seen = []

  class _Cur:
    def __enter__(self):
      return self

    def __exit__(self, *_a):
      return False

    def execute(self, sql, params):
      seen.append(params)

    def fetchall(self):
      return []

  monkeypatch.setattr(connection, "cursor", lambda: _Cur())
  st = datetime(2026, 11, 1, 0, 30, tzinfo=CHI)
  et = datetime(2026, 11, 1, 2, 30, tzinfo=CHI)
  sql_mod.hosts_owning_mid_sample(["c1.x"], st, et, "5")
  assert seen[0][0] == datetime(2026, 11, 1, 7, tzinfo=UTC)


def test_bound_failure_takes_the_compute_failure_path(monkeypatch, warns):
  """The bound's RuntimeError is a compute error: ``_unwrap`` returns
  ``worker_compute_error`` after one attempt (``run_with_db_retry`` only
  retries Django DB errors)."""
  anchor = ST + timedelta(hours=3)
  _use(monkeypatch, _Cursor([], set(), answer=lambda *_a: (anchor, 1)))
  calls = []

  class _Job:
    jid = "4242"

  class _Metrics:
    def compute_metrics(self, job):
      calls.append(job.jid)
      return sql_mod.first_last_scoped_times(["c1.x"], ST, ET, job.jid)

  monkeypatch.setattr(
    metrics,
    "_pg_session_statement_timeout_for_metrics_worker",
    contextlib.nullcontext,
  )
  out = metrics._unwrap((_Metrics(), _Job()))
  assert out["status"] == "worker_compute_error"
  assert out["error_type"] == "RuntimeError"
  assert "FIRST_LAST_BISECT_MAX_STEPS" in out["error_message"]
  assert calls == ["4242"]
