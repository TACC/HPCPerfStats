"""update_metrics continuous scheduler: boot_ready line and last-exit record."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from hpcperfstats.analysis.metrics import update_metrics
from hpcperfstats.dbload.lib import daemon_last_exit as dl

UM_BOOT_READY_TOKENS = (
  "pid",
  "process_id",
  "build",
  "abi",
  "gil",
  "mode",
  "contract",
  "codon",
  "codon_required",
  "pool",
  "workers",
  "days",
  "backfill",
  "memory_budget_gib",
  "previous_exit",
  "exit_code",
  "exit_reason",
  "drain_s",
  "drain_cancelled",
  "stall_reason",
  "stall_detail",
)


class _FakeRefresher:
  """Stand-in for the /pub/ EF and Performance rank threads."""

  def __init__(self, *_args, **_kwargs):
    pass

  def start(self):
    pass

  def stop(self):
    pass

  def snapshot(self):
    return {}


@pytest.fixture
def scheduler_boot(monkeypatch, tmp_path):
  """Continuous scheduler with stubbed passes; archive_dir is ``tmp_path``.

  ``state.passes`` holds callables run as successive passes (None does
  nothing, a callable may raise); shutdown is requested once they are used.
  """
  lines: list[str] = []
  state = SimpleNamespace(lines=lines, passes=[], archive=tmp_path)
  monkeypatch.setattr(
    update_metrics, "log_print", lambda msg, *a, **k: lines.append(str(msg))
  )
  monkeypatch.setattr(
    update_metrics.cfg, "get_archive_dir_path", lambda: str(tmp_path)
  )
  monkeypatch.setattr(update_metrics, "_PublicEfRefresher", _FakeRefresher)
  monkeypatch.setattr(
    update_metrics, "PerformanceRankRefresher", _FakeRefresher
  )
  monkeypatch.setattr(update_metrics, "close_old_connections", lambda: None)
  monkeypatch.setattr(update_metrics.connections, "close_all", lambda: None)
  monkeypatch.setattr(
    update_metrics, "sleep_until_shutdown", lambda secs, on_tick=None: None
  )
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])

  def _pass(_dates, **_kwargs):
    lines.append("PASS")
    step = state.passes.pop(0) if state.passes else None
    if not state.passes:
      update_metrics.shutdown_requested[0] = True
    if step is not None:
      step()

  monkeypatch.setattr(update_metrics, "update_metrics_for_dates", _pass)
  return state


def _record(archive):
  return update_metrics.UPDATE_METRICS_LAST_EXIT.read(str(archive))


def _boot_ready_lines(lines):
  return [ln for ln in lines if ln.startswith("update_metrics boot_ready ")]


def test_one_boot_ready_line_with_every_token_before_the_first_pass(
  scheduler_boot,
):
  """U1: one boot_ready line per process, logged before the first pass."""
  scheduler_boot.passes = [None, None]
  assert update_metrics._run_continuous_scheduler() == 0
  ready = _boot_ready_lines(scheduler_boot.lines)
  assert len(ready) == 1
  lines = scheduler_boot.lines
  assert lines.index(ready[0]) < lines.index("PASS")
  tokens = dict(w.split("=", 1) for w in ready[0].split()[2:])
  assert tuple(tokens) == UM_BOOT_READY_TOKENS
  assert tokens["mode"] == "continuous"
  assert tokens["contract"] == str(update_metrics.METRICS_CONTRACT_VERSION)
  assert tokens["days"] == str(update_metrics.DEFAULT_METRICS_RANGE_DAYS)
  assert tokens["codon"] in ("enabled", "disabled")
  assert tokens["codon_required"] in ("0", "1")
  assert tokens["backfill"] in ("on", "off")
  assert float(tokens["memory_budget_gib"]) >= 0.0
  assert tokens["previous_exit"] == "none"
  assert tokens["stall_reason"] == "-"
  assert tokens["process_id"] == _record(scheduler_boot.archive)["process_id"]


def test_shutdown_records_exit_143_with_stopping_drain(scheduler_boot):
  """U4: a shutdown passes through ``stopping`` and exits 143."""
  scheduler_boot.passes = [None]
  update_metrics._run_continuous_scheduler()
  rec = _record(scheduler_boot.archive)
  assert (rec["state"], rec["code"], rec["reason"]) == (
    "exited",
    143,
    "shutdown",
  )
  assert rec["signal"] == "SIGTERM"
  assert rec["drain_s"] is not None


@pytest.mark.parametrize(
  ("exc", "code", "reason", "stall_reason"),
  [
    (
      update_metrics.MetricsSchedulerStallExit(stall_reason="no_progress"),
      1,
      "stall_exit",
      "no_progress",
    ),
    (
      update_metrics.DatabaseUnavailableExit("db down"),
      2,
      "db_unavailable",
      None,
    ),
    (RuntimeError("boom"), 1, "error", None),
  ],
)
def test_each_raising_exit_is_recorded(
  scheduler_boot, exc, code, reason, stall_reason
):
  """U4: a raising pass records its code, reason, type and stall reason."""

  def _raise():
    raise exc

  scheduler_boot.passes = [_raise]
  with pytest.raises(type(exc)):
    update_metrics._run_continuous_scheduler()
  rec = _record(scheduler_boot.archive)
  assert (rec["state"], rec["code"], rec["reason"]) == ("exited", code, reason)
  assert rec["error_type"] == type(exc).__name__
  assert rec["stall_reason"] == stall_reason


def test_next_boot_reports_the_previous_stall_exit(scheduler_boot):
  """U1 + U4: the next boot_ready names the stall that ended the last run."""

  def _stall():
    raise update_metrics.MetricsSchedulerStallExit(stall_reason="no_progress")

  scheduler_boot.passes = [_stall]
  with pytest.raises(update_metrics.MetricsSchedulerStallExit):
    update_metrics._run_continuous_scheduler()
  scheduler_boot.lines.clear()
  update_metrics.shutdown_requested[0] = False
  scheduler_boot.passes = [None]
  update_metrics._run_continuous_scheduler()
  (ready,) = _boot_ready_lines(scheduler_boot.lines)
  assert "previous_exit=clean exit_code=1 exit_reason=stall_exit" in ready
  assert ready.endswith(" stall_reason=no_progress stall_detail=-")


def test_next_boot_reports_the_previous_stall_detail(scheduler_boot):
  """A stall set from an exception prints that exception on the next boot.

  hpcperfstats04 2026-12-09: ``listing_query_failed`` with the exception
  text lost; the detail is the trailing boot_ready token.
  """
  detail = dl.stall_detail_from_exception(
    RuntimeError("canceling statement\ndue to   statement timeout")
  )

  def _stall():
    raise update_metrics.MetricsSchedulerStallExit(
      stall_reason="listing_query_failed", stall_detail=detail
    )

  scheduler_boot.passes = [_stall]
  with pytest.raises(update_metrics.MetricsSchedulerStallExit):
    update_metrics._run_continuous_scheduler()
  assert _record(scheduler_boot.archive)["stall_detail"] == detail
  scheduler_boot.lines.clear()
  update_metrics.shutdown_requested[0] = False
  scheduler_boot.passes = [None]
  update_metrics._run_continuous_scheduler()
  (ready,) = _boot_ready_lines(scheduler_boot.lines)
  assert ready.endswith(
    " stall_reason=listing_query_failed stall_detail="
    "RuntimeError:canceling_statement_due_to_statement_timeout"
  )


def test_exit_code_map_covers_a_normal_return(monkeypatch):
  """U4: a return without shutdown is exit 0 ``normal``."""
  monkeypatch.setattr(update_metrics, "shutdown_requested", [False])
  exit_code = update_metrics._update_metrics_exit_code
  assert exit_code(None, None) == (0, "normal")
  update_metrics.shutdown_requested[0] = True
  assert exit_code(None, None) == (143, "shutdown")


def test_second_continuous_instance_writes_no_record(scheduler_boot, capsys):
  """U4: a second scheduler on the same archive_dir leaves the record alone."""
  holder = dl.LastExitRecorder(
    str(scheduler_boot.archive), update_metrics.UPDATE_METRICS_LAST_EXIT
  )
  holder.begin()
  before = _record(scheduler_boot.archive)
  scheduler_boot.passes = [None]
  assert update_metrics._run_continuous_scheduler() == 0
  assert _record(scheduler_boot.archive) == before
  assert "WARN: update_metrics last_exit lock busy" in capsys.readouterr().out
  (ready,) = _boot_ready_lines(scheduler_boot.lines)
  assert " process_id=- " in ready
  holder.close()


def test_sigterm_records_stopping_before_the_pass_returns(
  scheduler_boot, monkeypatch
):
  """A SIGTERM during a pass writes ``stopping`` while the pass still drains.

  supervisord SIGKILLs after ``stopwaitsecs``; the record must already say
  ``stopping`` then, so the next boot grades the kill ``drain_killed``, not
  ``crashed``.
  """
  import os
  import signal
  import time

  monkeypatch.setattr(update_metrics, "SHUTDOWN_POLL_S", 0.05)
  seen: list[dict] = []

  def _signalled_pass():
    previous, _received, _ = update_metrics._install_sigterm_handler(0)
    try:
      os.kill(os.getpid(), signal.SIGTERM)
      deadline = time.monotonic() + 5.0
      while time.monotonic() < deadline:
        rec = _record(scheduler_boot.archive)
        if rec["state"] == "stopping":
          seen.append(rec)
          return
        time.sleep(0.02)
      seen.append(_record(scheduler_boot.archive))
    finally:
      signal.signal(signal.SIGTERM, previous)

  scheduler_boot.passes = [_signalled_pass, None]
  update_metrics._run_continuous_scheduler()
  (during,) = seen
  assert (during["state"], during["signal"]) == ("stopping", "SIGTERM")
  # A SIGKILL here leaves exactly this record for the next boot.
  side = update_metrics.UPDATE_METRICS_LAST_EXIT
  assert side.classify(during)[0] == "drain_killed"
  final = _record(scheduler_boot.archive)
  assert (final["state"], final["code"]) == ("exited", 143)
  assert final["drain_s"] is not None


def test_next_boot_reports_statements_the_drain_cancelled(
  scheduler_boot, monkeypatch
):
  """hpcperfstats04 2026-12-22: the census cancels in-flight compute
  statements during the drain; the count reaches the record while it still
  says ``stopping`` (so a drain_killed exit keeps it) and the next boot's
  ``drain_cancelled=`` token after a clean exit."""
  import time

  monkeypatch.setattr(update_metrics, "SHUTDOWN_POLL_S", 0.02)
  sent = iter([2])
  monkeypatch.setattr(
    update_metrics, "cancel_registered_statements", lambda: next(sent, 0)
  )
  seen: list[dict] = []

  def _draining_pass():
    update_metrics.shutdown_requested[0] = True
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
      rec = _record(scheduler_boot.archive)
      if rec.get("drain_cancelled"):
        seen.append(rec)
        return
      time.sleep(0.02)

  scheduler_boot.passes = [_draining_pass]
  update_metrics._run_continuous_scheduler()
  (during,) = seen
  assert (during["state"], during["drain_cancelled"]) == ("stopping", 2)
  assert any(
    ln.startswith("metrics drain cancel statements n=2 total=2 ")
    for ln in scheduler_boot.lines
  )
  scheduler_boot.lines.clear()
  update_metrics.shutdown_requested[0] = False
  scheduler_boot.passes = [None]
  update_metrics._run_continuous_scheduler()
  (ready,) = _boot_ready_lines(scheduler_boot.lines)
  assert " previous_exit=clean exit_code=143 " in ready
  assert " drain_cancelled=2 " in ready
