"""update_metrics failure memory: first-failure line and census kinds.

hpcperfstats01 deploy smoke T1 2026-12-08: the census read ``failing:6``
while every ``fail=`` counter was 0 and the log held no line naming a
failed jid. Each jid now logs once on its first failure of a backoff
cycle, and the census ``fail_kinds=`` group breaks the failure memory
down by kind so no failing jid is invisible.
"""

from __future__ import annotations

import pytest

um = pytest.importorskip("hpcperfstats.analysis.metrics.update_metrics")


@pytest.fixture
def lines(monkeypatch):
  out: list[str] = []
  monkeypatch.setattr(um, "log_print", lambda m, *a, **k: out.append(str(m)))
  monkeypatch.setattr(um, "_JOB_FAILURE_MEMORY", {})
  monkeypatch.setattr(
    um, "_FIRST_FAILURE_LOG", {"window_at": None, "logged": 0, "suppressed": 0}
  )
  return out


def _fail(jid: str, kind: str = "sliding_worker_exception", **extra) -> None:
  um._note_job_outcome(
    {
      "jid": jid,
      "ok": False,
      "failure_kind": kind,
      "error_type": "ValueError",
      "error_message": "boom " + "x" * 400,
      **extra,
    }
  )


def _first(out: list[str]) -> list[str]:
  return [x for x in out if "first failure" in x]


def test_first_failure_logs_once_per_backoff_cycle(lines):
  _fail("j1")
  _fail("j1")
  first = _first(lines)
  assert len(first) == 1
  assert first[0].startswith(
    "metrics scheduler: jid=j1 first failure kind=sliding_worker_exception"
    " lane=fresh (last=ValueError: boom"
  )
  assert len(first[0]) < 300


def test_success_resets_the_cycle(lines):
  _fail("j1")
  um._note_job_outcome({"jid": "j1", "ok": True})
  _fail("j1", "worker_db_error", lane=um.BACKFILL_LANE)
  first = _first(lines)
  assert len(first) == 2
  assert "kind=worker_db_error lane=backfill" in first[1]


def test_shutdown_interruption_logs_nothing(lines):
  _fail("j1", "sliding_session_interrupted")
  assert _first(lines) == []


def test_burst_is_rate_limited_with_suppressed_count(lines, monkeypatch):
  clock = {"t": 1000.0}
  monkeypatch.setattr(um.time, "monotonic", lambda: clock["t"])
  for i in range(um.FIRST_FAILURE_LOG_BURST + 5):
    _fail(f"b{i}")
  assert len(_first(lines)) == um.FIRST_FAILURE_LOG_BURST
  clock["t"] += um.FIRST_FAILURE_LOG_WINDOW_S
  _fail("late")
  last = _first(lines)[-1]
  assert "jid=late " in last and " suppressed_n=5 " in last


def test_census_breaks_failure_memory_down_by_kind(lines):
  _fail("a", "sliding_worker_exception")
  _fail("b", "sliding_worker_exception")
  _fail("c", "prewarm_failed")
  _fail("d", "")
  census = um._job_failure_census()
  assert census["failing_jids"] == 4
  assert census["failing_kinds"] == {
    "sliding_worker_exception": 2,
    "prewarm_failed": 1,
    "unknown": 1,
  }
  tokens = um._format_metrics_census(census).split()
  i = next(n for n, t in enumerate(tokens) if t.startswith("fail="))
  assert tokens[i + 1] == (
    "fail_kinds=sliding_worker_exception:2,prewarm_failed:1,unknown:1"
  )


def test_census_kinds_capped_with_other_bucket(lines):
  for i in range(um.FAIL_KINDS_CENSUS_MAX + 3):
    _fail(f"j{i}", f"Kind{i:02d}")
  line = um._format_metrics_census(um._job_failure_census())
  group = next(t for t in line.split() if t.startswith("fail_kinds="))
  pairs = group.removeprefix("fail_kinds=").split(",")
  assert len(pairs) == um.FAIL_KINDS_CENSUS_MAX + 1
  assert pairs[-1] == "other:3"


def test_census_omits_fail_kinds_without_failures(lines):
  line = um._format_metrics_census(um._job_failure_census())
  assert "fail_kinds=" not in line


def test_every_scheduler_failure_kind_lands_in_the_census(lines):
  """Each failure_kind the scheduler produces shows up in ``fail_kinds``:
  the Section 4.4 statuses, the sliding row fallback ``failed`` and the
  exception class name of the inline path."""
  kinds = (
    "prewarm_failed",
    "empty_rows",
    "worker_db_error",
    "worker_compute_error",
    "worker_stall_timeout",
    "parent_persist_timeout",
    "parent_persist_db_error",
    "missing_run_outcome",
    "empty_worker_payload",
    "per_jid_retry_exception",
    "stall_recovery_budget_exhausted",
    "sliding_session_stall",
    "sliding_worker_exception",
    "sliding_persist_exception",
    "failed",
    "OperationalError",
  )
  for i, kind in enumerate(kinds):
    _fail(f"k{i}", kind)
  assert um._job_failure_census()["failing_kinds"] == dict.fromkeys(kinds, 1)
