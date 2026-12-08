"""
Regression tests for prewarm worker progress heartbeats.

Operator decision 2026-12-08: the prewarm parent kills a worker only after
``metrics_run_stall_timeout_s`` without progress. The child reports progress
at real progress points (each COPY chunk of the job-frame fetch, each
``phase_profile`` phase it enters: plot series, Bokeh figure, persist).
These tests pin the reporter: a no-op outside a prewarm child, at most one
message per ``PROGRESS_MIN_INTERVAL_S``, and the two hook sites.
"""

from __future__ import annotations

import pytest

from hpcperfstats.analysis.metrics.lib import (
  phase_profile,
  prewarm_progress as pp,
)


class _Conn:
  def __init__(self):
    self.sent = []

  def send(self, msg):
    self.sent.append(msg)


@pytest.fixture
def conn(monkeypatch):
  c = _Conn()
  clock = [1000.0]
  monkeypatch.setattr(pp.time, "monotonic", lambda: clock[0])
  pp.install(c)
  c.clock = clock
  yield c
  pp.install(None)


def test_report_is_a_noop_outside_a_prewarm_child():
  pp.install(None)
  pp.report_prewarm_progress("copy_chunk", 3)  # no connection: no error


def test_report_rate_limited_to_one_per_interval(conn):
  pp.report_prewarm_progress("copy_chunk", 1)
  pp.report_prewarm_progress("copy_chunk", 2)
  conn.clock[0] += pp.PROGRESS_MIN_INTERVAL_S / 2
  pp.report_prewarm_progress("copy_chunk", 3)
  assert conn.sent == ["copy_chunk:1"]
  conn.clock[0] += pp.PROGRESS_MIN_INTERVAL_S
  pp.report_prewarm_progress("bokeh")
  assert conn.sent == ["copy_chunk:1", "bokeh"]


def test_report_swallows_a_closed_pipe(conn):
  def broken(msg):
    raise BrokenPipeError(msg)

  conn.send = broken
  pp.report_prewarm_progress("persist")  # the job's result send fails loudly


def test_send_to_parent_is_not_rate_limited(conn):
  pp.report_prewarm_progress("persist")
  pp.send_to_parent({"ok": True})
  assert conn.sent == ["persist", {"ok": True}]


def test_phase_entry_reports_its_name(conn):
  with phase_profile.phase("plot_series"):
    pass
  assert conn.sent == ["plot_series"]


def test_copy_fetch_reports_each_completed_chunk(monkeypatch, conn):
  from hpcperfstats.analysis.metrics.lib.columnar import copy_fetch
  from hpcperfstats.analysis.metrics.lib.gen import jid_table as jt_mod
  from hpcperfstats.analysis.metrics.tests import test_copy_fetch as tcf

  monkeypatch.setattr(jt_mod, "close_old_connections", lambda: None)
  seen = []
  monkeypatch.setattr(
    copy_fetch,
    "report_prewarm_progress",
    lambda stage, count=None: seen.append((stage, count)),
  )
  hosts = [f"h{i}" for i in range(20)]
  copy_fetch.fetch_job_frame(
    tcf._fake_table(hosts),
    batch_size=8,
    slice_s=3600,
    copy_runner=tcf._Server(),
  )
  # 20 hosts / 8 per batch = 3 host batches x 3 one-hour slices.
  assert seen == [("copy_chunk", i + 1) for i in range(9)]
