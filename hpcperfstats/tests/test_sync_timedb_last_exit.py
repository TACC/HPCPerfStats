"""E5 last-exit record: sync_timedb wiring and orchestrator lifecycle."""

from __future__ import annotations

import ast
import json
import os
import signal
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from hpcperfstats.dbload.lib import (
  daemon_last_exit as dl,
  sync_timedb_last_exit as le,
  sync_timedb_queue_orchestrator as qo,
)
from hpcperfstats.dbload.lib.db_unavailable import DatabaseUnavailableExit

_DBLOAD_DIR = Path(qo.__file__).resolve().parent.parent
_SIDE = le.SYNC_TIMEDB_LAST_EXIT
_FILENAME = ".sync_timedb_last_exit.json"


class _FakePool:
  """Ingest pool stand-in: the orchestrator only terminates it."""

  def terminate(self) -> None:
    """No worker threads to stop."""


class _FakePopulate:
  """Populate controller stand-in with the calls the orchestrator makes."""

  def start(self, **_kw: Any) -> None:
    """Nothing to start."""

  def reap_and_restart(self) -> None:
    """Nothing to reap."""

  def stop(self) -> None:
    """Nothing to stop."""


def _drain_when_asked(*, barrier: Any, **_kw: Any) -> None:
  """Coordinator stand-in: wait for draining, then report drained."""
  barrier.draining.wait(30)
  barrier.mark_drained(threading.current_thread().name)


def stub_orchestrator_boot(
  monkeypatch: pytest.MonkeyPatch,
  tmp_path: Path,
  *,
  stop: str = "shutdown",
  lines: list[str] | None = None,
) -> Path:
  """
  Stub every boot step and coordinator so the real orchestrator body runs.

  Args:
    monkeypatch (pytest.MonkeyPatch): Fixture used for every patch.
    tmp_path (Path): Test temp dir; ``archive/`` and ``daily/`` go in it.
    stop (str): ``shutdown`` (the reconstruct stand-in requests shutdown)
      or ``run_once`` (it sets ``run_once_exit``).
    lines (list[str] | None): Collects every logged message when given.

  Returns:
    Path: The archive dir to pass to ``run_sync_timedb_queue_orchestrator``.
  """
  archive = tmp_path / "archive"
  daily = tmp_path / "daily"
  archive.mkdir()
  daily.mkdir()
  for name, value in (
    ("get_daily_archive_dir_path", str(daily)),
    ("get_sync_ingest_pool_processes", 3),
    ("get_sync_archive_pool_processes", 1),
    ("get_sync_pool_poll_timeout_s", 0.05),
    ("get_sync_day_close_max_inflight", 2),
    ("get_sync_ingest_rescan_mtime_days", 1),
    ("get_sync_ingest_write_pool_processes", 1),
    ("get_sync_ingest_parse_queue_max", 2),
    ("get_sync_day_close_min_age_hours", 24.0),
  ):
    monkeypatch.setattr(qo.cfg, name, lambda v=value: v)
  noop = lambda *a, **k: None  # noqa: E731
  for name in (
    "snapshot_dead_end_sidecars",
    "restore_restorable_quarantines",
    "recover_all_interrupted_appends",
    "sweep_dead_archive_scratch",
    "_reap_stale_inflight",
    "_normalize_queued_ingest_scores",
    "_submit_background_discover",
  ):
    monkeypatch.setattr(qo, name, noop)
  # Boot sets this and only the (stubbed) discover walk clears it; a private
  # Event keeps it from leaking into later day_close tests.
  monkeypatch.setattr(qo, "_BOOT_FULL_DISCOVER_PENDING", threading.Event())
  monkeypatch.setattr(
    qo, "install_cooperative_shutdown_handlers", lambda **k: True
  )
  monkeypatch.setattr(qo, "SyncTimedbArchiveMembersStore", lambda d: object())
  monkeypatch.setattr(
    qo, "create_sync_timedb_thread_pool", lambda **k: _FakePool()
  )
  monkeypatch.setattr(qo, "PopulatePoolController", _FakePopulate)
  monkeypatch.setattr(qo.jq, "steal_dead_owner_leases", lambda c: 0)
  from hpcperfstats.dbload.lib import sync_timedb_ingest_write_stage as ws

  monkeypatch.setattr(ws, "start_ingest_write_stage", noop)
  monkeypatch.setattr(ws, "stop_ingest_write_stage", noop)
  for name in (
    "_ingest_coordinator_loop",
    "_append_coordinator_loop",
    "_day_close_coordinator_loop",
  ):
    monkeypatch.setattr(qo, name, _drain_when_asked)

  def _reconstruct(
    *, barrier: Any, run_once_exit: threading.Event, **_kw: Any
  ) -> None:
    """Stop the orchestrator the way the test asked, then drain."""
    time.sleep(0.2)
    if stop == "run_once":
      run_once_exit.set()
    else:
      qo.request_shutdown()
    _drain_when_asked(barrier=barrier)

  monkeypatch.setattr(qo, "_reconstruct_coordinator_loop", _reconstruct)
  if lines is not None:
    monkeypatch.setattr(
      qo, "log_print", lambda msg, *a, **k: lines.append(str(msg))
    )
  return archive


def _run(archive: Path, *, run_once: bool = False) -> None:
  """Run the orchestrator on ``archive`` and always clear the flag after."""
  try:
    qo.run_sync_timedb_queue_orchestrator(
      str(archive), None, None, ".ext", None, run_once=run_once
    )
  finally:
    qo.reset_shutdown_for_tests()


def _record(archive: Path) -> dict[str, Any]:
  """Load the record file as written (no validation)."""
  return json.loads((archive / _FILENAME).read_text())


def _recorder(tmp_path: Path, **kw: Any) -> dl.LastExitRecorder:
  """A sync_timedb recorder on ``tmp_path``."""
  return dl.LastExitRecorder(str(tmp_path), _SIDE, **kw)


@pytest.fixture(autouse=True)
def _clear_shutdown_flag():
  """Every test starts and ends without a shutdown request."""
  qo.reset_shutdown_for_tests()
  yield
  qo.reset_shutdown_for_tests()


def test_last_exit_sidecar_keeps_its_file_name_and_log_prefix(tmp_path):
  """The shared recorder keeps the sync_timedb file and log names."""
  assert _SIDE.path(str(tmp_path)) == str(tmp_path / _FILENAME)
  assert _SIDE.log_prefix == "queue_orchestrator"
  assert set(_SIDE.reasons) == set(le.LAST_EXIT_REASONS)


def test_last_exit_shutdown_writes_stopping_then_exited_143(
  monkeypatch, tmp_path
):
  """SIGTERM path: main loop writes stopping before the drain, then 143."""
  archive = stub_orchestrator_boot(monkeypatch, tmp_path)
  states: list[str] = []
  real_write = dl.LastExitSidecar.write

  def _spy(self: Any, d: str, record: dict[str, Any]) -> None:
    states.append(record["state"])
    if record["state"] == "stopping":
      assert threading.current_thread() is threading.main_thread()
      assert record["signal"] is None
      assert record["stopping_at"] is not None
    real_write(self, d, record)

  monkeypatch.setattr(dl.LastExitSidecar, "write", _spy)
  _run(archive)
  assert states == ["running", "stopping", "exited"]
  rec = _record(archive)
  assert rec["schema_version"] == dl.LAST_EXIT_SCHEMA_VERSION
  assert rec["code"] == 143 and rec["reason"] == "shutdown"
  assert rec["error_type"] is None
  assert rec["pid"] == os.getpid()
  assert len(rec["process_id"]) == 32
  assert isinstance(rec["drain_s"], float) and rec["drain_s"] >= 0.0
  assert rec["exited_at"] >= rec["stopping_at"] >= rec["started_at"]
  assert _SIDE.classify(rec) == ("clean", 143, "shutdown", rec["drain_s"])


def test_last_exit_run_once_exits_0_without_stopping(monkeypatch, tmp_path):
  """run_once: no shutdown flag, no stopping record, code 0."""
  archive = stub_orchestrator_boot(monkeypatch, tmp_path, stop="run_once")
  _run(archive, run_once=True)
  rec = _record(archive)
  assert rec["state"] == "exited"
  assert (rec["code"], rec["reason"]) == (0, "run_once")
  assert rec["stopping_at"] is None and rec["drain_s"] is None


@pytest.mark.parametrize(
  ("exc", "code", "reason", "error_type"),
  [
    (SystemExit(143), 143, "boot_interrupted", None),
    (
      DatabaseUnavailableExit("db down"),
      2,
      "db_unavailable",
      "DatabaseUnavailableExit",
    ),
    (RuntimeError("boom"), 1, "error", "RuntimeError"),
  ],
)
def test_last_exit_boot_exceptions_record_code_and_reraise(
  monkeypatch, tmp_path, exc, code, reason, error_type
):
  """A raise inside the flock is recorded and re-raised unchanged."""
  archive = stub_orchestrator_boot(monkeypatch, tmp_path)

  def _raise(*_a: Any, **_k: Any) -> bool:
    raise exc

  monkeypatch.setattr(qo, "ensure_persistence_contract", _raise)
  with pytest.raises(type(exc)) as info:
    _run(archive)
  assert info.value is exc
  rec = _record(archive)
  assert (rec["state"], rec["code"], rec["reason"]) == ("exited", code, reason)
  assert rec["error_type"] == error_type


def test_last_exit_system_exit_after_handlers_is_shutdown(
  monkeypatch, tmp_path
):
  """SystemExit(143) once the cooperative handlers are in is a shutdown."""
  archive = stub_orchestrator_boot(monkeypatch, tmp_path)

  def _raise(_client: Any) -> int:
    raise SystemExit(143)

  monkeypatch.setattr(qo.jq, "steal_dead_owner_leases", _raise)
  with pytest.raises(SystemExit):
    _run(archive)
  assert _record(archive)["reason"] == "shutdown"


def test_last_exit_pre_flock_exit_leaves_record_untouched(
  monkeypatch, tmp_path
):
  """An exit before the flock is held never touches the file."""
  archive = tmp_path / "archive"
  archive.mkdir()
  prior = {"schema_version": 1, "state": "exited", "code": 0}
  _SIDE.write(str(archive), prior)

  def _no_flock(*_a: Any, **_k: Any) -> Any:
    raise OSError("flock held elsewhere")

  monkeypatch.setattr(qo, "exclusive_archive_dir_flock", _no_flock)
  with pytest.raises(OSError):
    _run(archive)
  assert _record(archive) == prior


def test_last_exit_only_the_orchestrator_writes_the_record():
  """--jid and every other module never import the last-exit writer."""
  importers = []
  for path in sorted(_DBLOAD_DIR.rglob("*.py")):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
      if isinstance(node, ast.ImportFrom) and (node.module or "").endswith(
        "sync_timedb_last_exit"
      ):
        importers.append(path.name)
  assert importers == ["sync_timedb_queue_orchestrator.py"]
  st_src = (_DBLOAD_DIR / "sync_timedb.py").read_text(encoding="utf-8")
  assert "last_exit" not in st_src


def test_last_exit_signal_handler_does_no_io(monkeypatch, tmp_path):
  """The cooperative handler only sets flags; the record is unchanged."""
  rec = _recorder(tmp_path)
  rec.begin()
  before = (tmp_path / _FILENAME).read_bytes()
  old = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
  try:
    assert qo.install_cooperative_shutdown_handlers() is True
    handler = signal.getsignal(signal.SIGTERM)
  finally:
    for s, h in old.items():
      signal.signal(s, h)
  monkeypatch.setattr(
    dl.LastExitSidecar,
    "write",
    lambda *a: pytest.fail("handler wrote the record"),
  )
  handler(signal.SIGTERM, None)
  assert qo.shutdown_requested()
  assert qo._shutdown_signal_name() == "SIGTERM"
  assert (tmp_path / _FILENAME).read_bytes() == before
  rec.close()


def test_last_exit_leftover_stopping_is_drain_killed(tmp_path):
  """A process killed after stopping grades as drain_killed."""
  first = _recorder(tmp_path)
  first.begin()
  first.mark_stopping("SIGTERM")
  first.close()
  second = _recorder(tmp_path)
  second.begin()
  assert second.previous == ("drain_killed", None, None, None)
  second.close()


def test_last_exit_leftover_running_is_crashed(tmp_path):
  """A process killed with no shutdown flag grades as crashed."""
  first = _recorder(tmp_path)
  first.begin()
  first.close()
  second = _recorder(tmp_path)
  second.begin()
  assert second.previous == ("crashed", None, None, None)
  assert _SIDE.read(str(tmp_path))["state"] == "running"
  second.close()


@pytest.mark.parametrize(
  ("content", "expected"),
  [
    (None, "none"),
    ("not json", "none"),
    (json.dumps({"schema_version": 4, "state": "exited"}), "none"),
    (json.dumps({"schema_version": 1, "state": "bogus"}), "none"),
    (json.dumps([1, 2]), "none"),
    (json.dumps({"schema_version": 1, "state": "running"}), "crashed"),
  ],
)
def test_last_exit_missing_or_invalid_record_is_none(
  tmp_path, content, expected
):
  """No file, bad JSON, unknown schema or state read as none; v1 reads."""
  if content is not None:
    (tmp_path / _FILENAME).write_text(content)
  rec = _recorder(tmp_path)
  rec.begin()
  assert rec.previous[0] == expected
  rec.close()


@pytest.mark.parametrize(
  ("record", "expected"),
  [
    (
      {"state": "exited", "code": 143, "reason": "shutdown", "drain_s": 3.5},
      ("clean", 143, "shutdown", 3.5),
    ),
    (
      {"state": "exited", "code": 143, "reason": "boot_interrupted"},
      ("clean", 143, "boot_interrupted", None),
    ),
    (
      {"state": "exited", "code": 2, "reason": "db_unavailable"},
      ("clean", 2, "db_unavailable", None),
    ),
    (
      {"state": "exited", "code": 1, "reason": "error"},
      ("clean", 1, "error", None),
    ),
    (
      {"state": "exited", "code": 0, "reason": "run_once"},
      ("clean", 0, "run_once", None),
    ),
    (
      {"state": "exited", "code": True, "reason": "x", "drain_s": "1"},
      ("clean", None, None, None),
    ),
    (
      {"state": "stopping", "signal": "SIGTERM"},
      ("drain_killed",) + (None,) * 3,
    ),
    ({"state": "running"}, ("crashed", None, None, None)),
  ],
)
def test_last_exit_classify_previous_mapping(record, expected):
  """Each record state and code maps to its previous_exit grade."""
  assert _SIDE.classify({"schema_version": 1, **record}) == expected


@pytest.mark.parametrize(
  ("exc", "installed", "flag", "expected"),
  [
    (None, True, True, (143, "shutdown")),
    (None, True, False, (0, "run_once")),
    (SystemExit(143), False, True, (143, "boot_interrupted")),
    (SystemExit(143), True, True, (143, "shutdown")),
    (SystemExit(1), True, False, (1, "error")),
    (DatabaseUnavailableExit("x"), True, False, (2, "db_unavailable")),
    (KeyboardInterrupt(), False, False, (1, "error")),
    (ValueError("x"), True, True, (1, "error")),
  ],
)
def test_last_exit_exit_code_for(exc, installed, flag, expected):
  """Exit code and reason mirror sync_timedb.py's __main__ exits."""
  assert (
    le.exit_code_for(exc, handlers_installed=installed, shutdown_requested=flag)
    == expected
  )


def test_last_exit_failed_write_warns_once_and_never_raises(tmp_path):
  """Every write failing logs one WARN in total and raises nothing."""
  lines: list[str] = []
  rec = _recorder(tmp_path / "gone", log_fn=lambda m, **k: lines.append(m))
  rec.begin()
  rec.mark_stopping("SIGTERM")
  rec.mark_exited(143, "shutdown")
  rec.close()
  assert len(lines) == 1
  assert lines[0].startswith("WARN: queue_orchestrator last_exit write failed")
  assert "err=FileNotFoundError" in lines[0]


def test_last_exit_failed_write_does_not_mask_the_exit(monkeypatch, tmp_path):
  """A failing exited write still re-raises the orchestrator's exception."""
  lines: list[str] = []

  def _fail(*_a: Any) -> None:
    raise OSError("disk full")

  monkeypatch.setattr(dl.LastExitSidecar, "write", _fail)
  exc = DatabaseUnavailableExit("db")
  with pytest.raises(DatabaseUnavailableExit) as info:
    with dl.track_last_exit(
      str(tmp_path),
      _SIDE,
      exit_code_fn=lambda e, r: le.exit_code_for(
        e, handlers_installed=r.handlers_installed, shutdown_requested=False
      ),
      log_fn=lambda m, **k: lines.append(m),
    ):
      raise exc
  assert info.value is exc
  assert len(lines) == 1


def test_last_exit_write_is_atomic_and_leaves_no_temp(monkeypatch, tmp_path):
  """A failed replace keeps the old record and removes the temp file."""
  _SIDE.write(str(tmp_path), {"schema_version": 1, "state": "running"})

  def _fail_replace(*_a: Any) -> None:
    raise OSError("rename failed")

  monkeypatch.setattr(dl.os, "replace", _fail_replace)
  with pytest.raises(OSError):
    _SIDE.write(str(tmp_path), {"schema_version": 1, "state": "exited"})
  assert sorted(p.name for p in tmp_path.iterdir()) == [_FILENAME]
  assert _SIDE.read(str(tmp_path))["state"] == "running"


def test_last_exit_stopping_is_written_once(tmp_path):
  """Repeated shutdown sightings keep the first stopping time."""
  rec = _recorder(tmp_path)
  rec.begin()
  rec.mark_stopping("SIGTERM")
  first = _SIDE.read(str(tmp_path))["stopping_at"]
  rec.mark_stopping("SIGINT")
  again = _SIDE.read(str(tmp_path))
  assert again["stopping_at"] == first and again["signal"] == "SIGTERM"
  rec.close()
