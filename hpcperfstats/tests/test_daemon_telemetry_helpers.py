"""Shared daemon telemetry helpers: last-exit recorder and liveness lines."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from hpcperfstats.dbload.lib import (
  daemon_last_exit as dl,
  daemon_telemetry as tel,
)

_SIDE = dl.LastExitSidecar(
  daemon="demo", log_prefix="demo_daemon", reasons=("shutdown", "error")
)


def _exit_code(exc: BaseException | None, _rec: dl.LastExitRecorder):
  """Demo daemon mapping: a return is a shutdown, any raise an error."""
  return (143, "shutdown") if exc is None else (1, "error")


def test_sidecar_paths_follow_the_daemon_name(tmp_path):
  """Each daemon gets its own record and lock file in ``archive_dir``."""
  assert _SIDE.path(str(tmp_path)) == str(tmp_path / ".demo_last_exit.json")
  assert _SIDE.lock_path(str(tmp_path)) == str(
    tmp_path / ".demo_last_exit.lock"
  )


def test_second_writer_records_nothing_and_warns_once(tmp_path):
  """A second instance on the same archive_dir never touches the record."""
  lines: list[str] = []
  first = dl.LastExitRecorder(str(tmp_path), _SIDE)
  first.begin()
  before = Path(_SIDE.path(str(tmp_path))).read_bytes()
  second = dl.LastExitRecorder(
    str(tmp_path), _SIDE, log_fn=lambda m, **k: lines.append(m)
  )
  second.begin()
  second.mark_stopping("SIGTERM")
  second.mark_exited(143, "shutdown")
  second.close()
  assert Path(_SIDE.path(str(tmp_path))).read_bytes() == before
  assert second.process_id == ""
  assert len(lines) == 1
  assert lines[0].startswith("WARN: demo_daemon last_exit lock busy path=")
  assert lines[0].endswith("action=not_recording")
  first.close()


def test_lock_frees_when_the_holder_closes(tmp_path):
  """The next recorder owns the record once the previous one closed."""
  first = dl.LastExitRecorder(str(tmp_path), _SIDE)
  first.begin()
  first.close()
  second = dl.LastExitRecorder(str(tmp_path), _SIDE)
  second.begin()
  assert second.process_id
  assert second.previous[0] == "crashed"
  second.close()


@pytest.mark.parametrize(
  ("exc", "error_type", "code", "reason"),
  [
    (None, None, 143, "shutdown"),
    (RuntimeError("x"), "RuntimeError", 1, "error"),
    (SystemExit(3), None, 1, "error"),
  ],
)
def test_track_records_error_type_and_reraises(
  tmp_path, exc, error_type, code, reason
):
  """An exception's class name is recorded; SystemExit records none."""
  if exc is None:
    with dl.track_last_exit(str(tmp_path), _SIDE, exit_code_fn=_exit_code):
      pass
  else:
    with pytest.raises(type(exc)) as info:
      with dl.track_last_exit(str(tmp_path), _SIDE, exit_code_fn=_exit_code):
        raise exc
    assert info.value is exc
  rec = _SIDE.read(str(tmp_path))
  assert rec["schema_version"] == dl.LAST_EXIT_SCHEMA_VERSION
  assert (rec["code"], rec["reason"], rec["error_type"]) == (
    code,
    reason,
    error_type,
  )


class _StallExit(BaseException):
  """Stand-in for a scheduler stall exit carrying ``stall_reason``."""

  stall_reason = "no_progress"


def test_stall_reason_is_recorded_and_read_back_at_the_next_boot(tmp_path):
  """A stall exit's reason survives into the next process's recorder."""
  with pytest.raises(_StallExit):
    with dl.track_last_exit(str(tmp_path), _SIDE, exit_code_fn=_exit_code):
      raise _StallExit()
  assert _SIDE.read(str(tmp_path))["stall_reason"] == "no_progress"
  nxt = dl.LastExitRecorder(str(tmp_path), _SIDE)
  nxt.begin()
  assert nxt.previous_stall_reason == "no_progress"
  assert _SIDE.read(str(tmp_path))["stall_reason"] is None
  nxt.close()


class _DetailedStallExit(BaseException):
  """Stand-in for a stall exit whose reason came from a caught exception."""

  stall_reason = "listing_query_failed"
  stall_detail = "OperationalError:canceling_statement"


def test_stall_detail_round_trips_to_the_next_boot(tmp_path):
  """A stall exit's ``stall_detail`` is recorded and read back once."""
  with pytest.raises(_DetailedStallExit):
    with dl.track_last_exit(str(tmp_path), _SIDE, exit_code_fn=_exit_code):
      raise _DetailedStallExit()
  rec = _SIDE.read(str(tmp_path))
  assert rec["schema_version"] == dl.LAST_EXIT_SCHEMA_VERSION == 4
  assert rec["stall_detail"] == "OperationalError:canceling_statement"
  nxt = dl.LastExitRecorder(str(tmp_path), _SIDE)
  nxt.begin()
  assert nxt.previous_stall_detail == "OperationalError:canceling_statement"
  assert _SIDE.read(str(tmp_path))["stall_detail"] is None
  nxt.close()


def test_exception_without_stall_detail_records_none(tmp_path):
  """listend / sync_timedb exceptions carry no detail; the field is null."""
  with pytest.raises(_StallExit):
    with dl.track_last_exit(str(tmp_path), _SIDE, exit_code_fn=_exit_code):
      raise _StallExit()
  assert _SIDE.read(str(tmp_path))["stall_detail"] is None


def test_version_3_record_without_stall_detail_is_still_read(tmp_path):
  """An old record grades as before and reports no stall detail."""
  _SIDE.write(
    str(tmp_path),
    {
      "schema_version": 3,
      "state": "exited",
      "code": 1,
      "reason": "error",
      "stall_reason": "listing_query_failed",
    },
  )
  nxt = dl.LastExitRecorder(str(tmp_path), _SIDE)
  nxt.begin()
  assert nxt.previous == ("clean", 1, "error", None)
  assert nxt.previous_stall_reason == "listing_query_failed"
  assert nxt.previous_stall_detail is None
  nxt.close()


def test_recorded_stall_detail_is_made_one_bounded_token(tmp_path):
  """A record with whitespace or an oversized detail reads back safe."""
  _SIDE.write(
    str(tmp_path),
    {
      "schema_version": 4,
      "state": "exited",
      "code": 1,
      "reason": "error",
      "stall_detail": "Err:a b\nc " + "y" * 1000,
    },
  )
  nxt = dl.LastExitRecorder(str(tmp_path), _SIDE)
  nxt.begin()
  detail = nxt.previous_stall_detail
  assert detail.startswith("Err:a_b_c_y")
  assert len(detail) == dl.STALL_DETAIL_MAX_CHARS
  nxt.close()


@pytest.mark.parametrize(
  ("exc", "expected"),
  [
    (RuntimeError("line one\n\tline  two "), "RuntimeError:line_one_line_two"),
    (KeyError(), "KeyError"),
    (ValueError("   "), "ValueError"),
  ],
)
def test_stall_detail_from_exception_is_one_token(exc, expected):
  """Whitespace runs (newlines included) become ``_``; blank is the name."""
  assert dl.stall_detail_from_exception(exc) == expected


def test_stall_detail_keeps_only_the_first_200_message_characters():
  """The message is cut at ``STALL_DETAIL_MAX_MESSAGE_CHARS`` first."""
  detail = dl.stall_detail_from_exception(RuntimeError("z" * 500))
  assert dl.STALL_DETAIL_MAX_MESSAGE_CHARS == 200
  assert detail == "RuntimeError:" + "z" * 200


def test_previous_stall_reason_is_none_without_a_clean_exit(tmp_path):
  """A crashed or plain exit reports no previous stall reason."""
  with dl.track_last_exit(str(tmp_path), _SIDE, exit_code_fn=_exit_code):
    pass
  nxt = dl.LastExitRecorder(str(tmp_path), _SIDE)
  nxt.begin()
  assert nxt.previous_stall_reason is None
  nxt.close()
  crashed = dl.LastExitRecorder(str(tmp_path), _SIDE)
  crashed.begin()
  assert crashed.previous[0] == "crashed"
  assert crashed.previous_stall_reason is None
  crashed.close()


def test_track_releases_the_writer_lock(tmp_path):
  """After the body ends another recorder can take the lock."""
  with dl.track_last_exit(str(tmp_path), _SIDE, exit_code_fn=_exit_code):
    pass
  nxt = dl.LastExitRecorder(str(tmp_path), _SIDE)
  assert nxt._lock_busy() is False
  nxt.close()


def test_classify_keeps_only_this_daemons_reasons():
  """A reason outside the sidecar's list grades as None."""
  record = {"schema_version": 2, "state": "exited", "code": 0}
  assert _SIDE.classify({**record, "reason": "error"})[2] == "error"
  assert _SIDE.classify({**record, "reason": "run_once"})[2] is None


@pytest.mark.parametrize(
  ("version", "valid"),
  [(1, True), (2, True), (3, True), (4, True), (5, False), ("2", False)],
)
def test_schema_versions_readers_accept(tmp_path, version, valid):
  """Version 1 records stay readable; unknown versions read as missing."""
  Path(_SIDE.path(str(tmp_path))).write_text(
    json.dumps({"schema_version": version, "state": "running"})
  )
  assert (_SIDE.read(str(tmp_path)) is not None) is valid


@pytest.fixture
def thread_start_lines(monkeypatch):
  """Fresh role set; collect ``thread_start`` lines."""
  lines: list[str] = []
  monkeypatch.setattr(tel, "_STARTED_ROLES", set())
  monkeypatch.setattr(
    tel, "log_print", lambda msg, *a, **k: lines.append(str(msg))
  )
  return lines


def test_thread_start_needs_a_registered_script(
  thread_start_lines, monkeypatch
):
  """A process whose script has no line prefix logs nothing."""
  monkeypatch.setattr(
    tel, "resolve_script_process_title_name", lambda: "sync_acct.py"
  )
  tel.note_thread_start("acct-pool")
  assert thread_start_lines == []
  monkeypatch.setitem(
    tel.THREAD_START_LINES, "sync_acct.py", "sync_acct thread_start role="
  )
  tel.note_thread_start("acct-pool")
  tel.note_thread_start("acct-pool")
  assert thread_start_lines == ["sync_acct thread_start role=acct-pool"]


def test_set_thread_role_logs_for_the_scripts_own_threads_only(
  thread_start_lines, monkeypatch
):
  """A shared pool thread titled for another script logs no line."""
  monkeypatch.setattr(
    tel, "resolve_script_process_title_name", lambda: "sync_timedb.py"
  )

  def _run(**kw) -> None:
    t = threading.Thread(
      target=tel.set_thread_role, args=("x-pool",), kwargs=kw
    )
    t.start()
    t.join()

  _run(script_name="listend.py")
  assert thread_start_lines == []
  _run()
  assert thread_start_lines == ["queue_orchestrator thread_start role=x-pool"]


def test_process_start_counts_from_process_boot(tmp_path):
  """uptime_s counts from process start, not from the module import."""
  ticks = tel.os.sysconf("SC_CLK_TCK")
  booted = tel.time.clock_gettime(tel.time.CLOCK_BOOTTIME)
  started = int((booted - 100.0) * ticks)
  stat = tmp_path / "stat"
  fields = ["S"] + ["0"] * 18 + [str(started)] + ["0"] * 5
  stat.write_text("123 (sync timedb) " + " ".join(fields))
  age = tel.time.monotonic() - tel._process_start_mono(str(stat))
  assert 99.0 <= age <= 102.0
  assert (
    tel.time.monotonic() - tel._process_start_mono(str(tmp_path / "missing"))
    < 1.0
  )


def test_runtime_identity_tokens_read_build_abi_and_gil(monkeypatch):
  """Every daemon's boot_ready line names its build, ABI and GIL state."""
  from hpcperfstats.dbload.lib import python_abi_startup_log
  from hpcperfstats.site import build_identity

  monkeypatch.setattr(
    build_identity, "read_build_identity", lambda _p: {"commit": "abc123"}
  )
  monkeypatch.setattr(
    python_abi_startup_log, "gil_enabled_runtime", lambda: False
  )
  build, abi, gil = tel.runtime_identity_tokens().split()
  assert build == "build=abc123"
  assert abi.startswith("abi=cp3")
  assert gil == "gil=0"
  monkeypatch.setattr(
    build_identity, "read_build_identity", lambda _p: {"commit": ""}
  )
  monkeypatch.setattr(
    python_abi_startup_log, "gil_enabled_runtime", lambda: None
  )
  assert tel.runtime_identity_tokens().split()[0::2] == [
    "build=unknown",
    "gil=-",
  ]


def test_action_required_tag_per_daemon():
  """Each daemon's tag accepts only its own kinds."""
  sync_tag = tel.make_action_required_tag(("legacy_gz_kept",))
  other_tag = tel.make_action_required_tag(("disk_full",))
  assert sync_tag("legacy_gz_kept") == "ACTION_REQUIRED kind=legacy_gz_kept "
  assert other_tag("disk_full") == "ACTION_REQUIRED kind=disk_full "
  with pytest.raises(ValueError):
    other_tag("legacy_gz_kept")


@pytest.mark.parametrize(
  ("exit_kind", "want"), [("exited", 3), ("stopping", 3), ("running", None)]
)
def test_drain_cancelled_round_trips_for_clean_and_killed_drains(
  tmp_path, exit_kind, want
):
  """update_metrics records how many in-flight statements its shutdown drain
  cancelled; the next boot reads it back for a clean exit and for a
  drain_killed one (record still ``stopping``), never for a crash."""
  rec = dl.LastExitRecorder(str(tmp_path), _SIDE)
  rec.begin()
  if exit_kind != "running":
    rec.mark_stopping("SIGTERM")
  rec.note_drain_cancelled(3)
  if exit_kind == "exited":
    rec.mark_exited(143, "shutdown")
  rec.close()
  assert _SIDE.read(str(tmp_path))["drain_cancelled"] == 3
  nxt = dl.LastExitRecorder(str(tmp_path), _SIDE)
  nxt.begin()
  assert nxt.previous_drain_cancelled == want
  assert _SIDE.read(str(tmp_path))["drain_cancelled"] is None
  nxt.close()


def test_record_without_drain_cancelled_reports_none(tmp_path):
  """A record written before the key existed reads as unknown."""
  _SIDE.write(
    str(tmp_path),
    {"schema_version": 4, "state": "exited", "code": 143, "reason": "x"},
  )
  nxt = dl.LastExitRecorder(str(tmp_path), _SIDE)
  nxt.begin()
  assert nxt.previous_drain_cancelled is None
  nxt.close()
