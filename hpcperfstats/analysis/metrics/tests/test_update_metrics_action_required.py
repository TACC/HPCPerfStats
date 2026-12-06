"""update_metrics ACTION_REQUIRED tags on existing operator lines (U5)."""

from __future__ import annotations

import inspect

import pytest

from hpcperfstats.analysis.metrics import update_metrics as um
from hpcperfstats.analysis.metrics.lib.columnar import codon_bridge


@pytest.fixture
def lines(monkeypatch):
  out: list[str] = []
  monkeypatch.setattr(um, "log_print", lambda m, *a, **k: out.append(m))
  return out


def test_kinds_are_the_four_terminal_states():
  assert set(um.UPDATE_METRICS_ACTION_REQUIRED_KINDS) == {
    "stall_exit",
    "codon_unavailable",
    "backfill_failed_final",
    "pub_ef_degraded",
  }


def test_stall_exit_line_is_tagged():
  line = um._stall_exit_line("no_ready_candidates")
  assert line.startswith("ACTION_REQUIRED kind=stall_exit metrics scheduler:")
  assert "stall exit triggered (stall_reason=no_ready_candidates)" in line
  assert "stall_reason=unknown" in um._stall_exit_line(None)


def test_codon_refusal_is_tagged(monkeypatch):
  monkeypatch.setattr(codon_bridge, "codon_metrics_required", lambda: True)
  monkeypatch.setattr(codon_bridge, "kernels", lambda: None)
  with pytest.raises(SystemExit) as exc:
    codon_bridge.require_codon_metrics(lambda _line: None)
  assert str(exc.value).startswith(
    "ACTION_REQUIRED kind=codon_unavailable update_metrics refusing to start"
  )


def _fail(jid: str, lane: str, kind: str = "worker_compute_error") -> None:
  for _ in um.JOB_FAILURE_BACKOFF_S:
    um._note_job_outcome(
      {
        "jid": jid,
        "ok": False,
        "failure_kind": kind,
        "lane": lane,
        "error_type": "ValueError",
        "error_message": "boom",
      }
    )


def test_backfill_job_closed_out_is_tagged(lines, monkeypatch):
  monkeypatch.setattr(um, "_JOB_FAILURE_MEMORY", {})
  monkeypatch.setattr(um, "persist_metrics_failed_final", lambda *_a: True)
  _fail("b1", um.BACKFILL_LANE)
  daily = [x for x in lines if "retrying daily" in x]
  assert daily and daily[0].startswith(
    "ACTION_REQUIRED kind=backfill_failed_final metrics scheduler: jid=b1"
  )


@pytest.mark.parametrize(
  ("lane", "kind"),
  [("fresh", "worker_compute_error"), (um.BACKFILL_LANE, "prewarm_failed")],
)
def test_daily_retry_without_close_out_is_not_tagged(
  lines, monkeypatch, lane, kind
):
  monkeypatch.setattr(um, "_JOB_FAILURE_MEMORY", {})
  monkeypatch.setattr(um, "persist_metrics_failed_final", lambda *_a: True)
  _fail("f1", lane, kind)
  daily = [x for x in lines if "retrying daily" in x]
  assert daily and not daily[0].startswith("ACTION_REQUIRED")


def test_pub_ef_degraded_refresh_is_tagged(lines, monkeypatch):
  monkeypatch.setattr(um, "_PUBLIC_EF_STATUS", dict(um._PUBLIC_EF_STATUS))
  um._record_public_ef_refresh({"error": "x"})
  assert lines and lines[0].startswith(
    "ACTION_REQUIRED kind=pub_ef_degraded metrics scheduler: WARNING"
  )
  lines.clear()
  um._record_public_ef_refresh({})
  assert lines == []


def test_blocking_pub_ef_degraded_line_is_tagged():
  src = inspect.getsource(um)
  i = src.index('"metrics scheduler: /pub/ EF artifacts degraded ')
  assert "action_required_tag('pub_ef_degraded')" in src[i - 120 : i]


_WATCHDOG_ONLY = {"degraded": 1, "watchdog_timeouts": 1, "pending_tasks": 0}


def test_single_watchdog_only_pub_ef_refresh_is_not_tagged(lines, monkeypatch):
  """ls6 2026-12-06: one slow refresh that still completed was tagged twice."""
  monkeypatch.setattr(um, "_PUBLIC_EF_STATUS", dict(um._PUBLIC_EF_STATUS))
  monkeypatch.setitem(um._PUBLIC_EF_STATUS, "consecutive_degraded", 0)
  um._record_public_ef_refresh(_WATCHDOG_ONLY)
  assert lines[0].startswith(
    "metrics scheduler: WARNING /pub/ EF refresh degraded consecutive=1"
  )
  lines.clear()
  um._record_public_ef_refresh(_WATCHDOG_ONLY)
  assert lines[0].startswith(
    "ACTION_REQUIRED kind=pub_ef_degraded metrics scheduler: WARNING"
  )
  assert "consecutive=2" in lines[0]


def test_first_pub_ef_worker_exception_is_tagged(lines, monkeypatch):
  monkeypatch.setattr(um, "_PUBLIC_EF_STATUS", dict(um._PUBLIC_EF_STATUS))
  monkeypatch.setitem(um._PUBLIC_EF_STATUS, "consecutive_degraded", 0)
  um._record_public_ef_refresh({"degraded": 1, "worker_exceptions": 1})
  assert lines[0].startswith("ACTION_REQUIRED kind=pub_ef_degraded ")


@pytest.mark.parametrize("background, tagged", [(True, False), (False, True)])
def test_background_pub_ef_phase_line_is_untagged(
  lines, monkeypatch, background, tagged
):
  monkeypatch.setattr(
    um,
    "refresh_public_expansion_factor_artifacts_parallel",
    lambda *_a, **_k: dict(_WATCHDOG_ONLY),
  )
  um._run_public_ef_artifacts_parallel_phase(
    None, um._PhaseTimer(), background=background
  )
  (line,) = [x for x in lines if "/pub/ EF artifacts degraded" in x]
  assert line.startswith("ACTION_REQUIRED") is tagged
