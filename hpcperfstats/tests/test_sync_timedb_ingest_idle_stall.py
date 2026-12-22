"""Regression: the ingest idle-stall check fires on a checkpoint that does not
advance, and only real forward progress resets its window.

Every checkpoint used to call ``touch_ingest_progress()`` right before
``raise_if_ingest_idle_stalled()``, so the check measured zero idle time and
could never fire.
"""

from __future__ import annotations

import pytest

from hpcperfstats.dbload import sync_timedb as st
from hpcperfstats.dbload.lib import (
  sync_timedb_ingest_progress as prog,
  sync_timedb_parsing as parsing,
)

_IDLE_S = 10.0
_LINES = parsing._READ_LOOP_DEADLINE_EVERY_LINES


@pytest.fixture
def clock(monkeypatch):
  """Fake monotonic clock for the progress module, starting at 0."""
  now = {"t": 0.0}
  monkeypatch.setattr(prog, "_now", lambda: now["t"])
  toks = prog.begin_ingest_progress("/raw/host/1", idle_s=_IDLE_S)
  try:
    yield now
  finally:
    prog.end_ingest_progress(toks)


def _read_checkpoint(lines: int) -> None:
  # One byte per line keeps the byte counter advancing with the line count.
  parsing._maybe_raise_ingest_read_deadline(lines, lines)


def test_no_progress_loop_raises_after_idle_window(clock):
  _read_checkpoint(_LINES)
  clock["t"] = _IDLE_S - 1.0
  _read_checkpoint(_LINES)
  clock["t"] = _IDLE_S + 1.0
  with pytest.raises(st.IngestPerFileTimeoutError) as ei:
    _read_checkpoint(_LINES)
  assert ei.value.stage == "idle_stall"
  assert ei.value.elapsed_s >= _IDLE_S


def test_slow_but_progressing_file_does_not_raise(clock):
  for step in range(1, 6):
    clock["t"] = step * 3 * _IDLE_S
    _read_checkpoint(step * _LINES)


def test_advancing_checkpoint_resets_the_window(clock):
  _read_checkpoint(_LINES)
  clock["t"] = 9.0
  _read_checkpoint(2 * _LINES)
  clock["t"] = 18.0
  _read_checkpoint(2 * _LINES)
  clock["t"] = 9.0 + _IDLE_S + 0.5
  with pytest.raises(st.IngestPerFileTimeoutError):
    _read_checkpoint(2 * _LINES)


def test_long_db_write_or_wait_is_not_charged_as_idle(clock):
  """A write batch is forward progress; after a long write or populate wait
  the next advancing read checkpoint resets the window instead of raising."""
  _read_checkpoint(_LINES)
  clock["t"] = 100 * _IDLE_S
  st._note_ingest_write_progress()
  clock["t"] = 101 * _IDLE_S - 1.0
  _read_checkpoint(_LINES)
  clock["t"] = 300 * _IDLE_S
  _read_checkpoint(2 * _LINES)


def test_idle_window_zero_disables_the_check(monkeypatch):
  now = {"t": 0.0}
  monkeypatch.setattr(prog, "_now", lambda: now["t"])
  toks = prog.begin_ingest_progress("/raw/host/1", idle_s=0.0)
  try:
    _read_checkpoint(_LINES)
    now["t"] = 1e9
    _read_checkpoint(_LINES)
  finally:
    prog.end_ingest_progress(toks)


def test_iter_stats_file_lines_does_not_import_per_line(tmp_path, monkeypatch):
  """hpcperfstats03 2026-12-22: the read checkpoint ran a function-local
  import on every line, so free-threaded ingest threads contended on
  sys.modules for ~10M imports per 1.17 GB file. Only the checkpoint every
  ``_READ_LOOP_DEADLINE_EVERY_LINES`` lines may import."""
  import builtins

  n_lines = 5000
  path = tmp_path / "stats"
  path.write_text("".join(f"{i} 1 h\n" for i in range(n_lines)))
  real_import = builtins.__import__
  count = {"n": 0}

  def _counting_import(*args, **kwargs):
    count["n"] += 1
    return real_import(*args, **kwargs)

  lines = []
  monkeypatch.setattr(builtins, "__import__", _counting_import)
  for line in parsing.iter_stats_file_lines(str(path)):
    lines.append(line)
  monkeypatch.setattr(builtins, "__import__", real_import)
  assert len(lines) == n_lines
  assert count["n"] < 10


def test_read_checkpoint_calls_record_progress_only_on_the_boundary(
  monkeypatch,
):
  calls = []
  monkeypatch.setattr(prog, "record_ingest_progress", calls.append)
  parsing._maybe_raise_ingest_read_deadline(_LINES - 1, 7)
  assert calls == []
  parsing._maybe_raise_ingest_read_deadline(_LINES, 9)
  assert calls == [9]
