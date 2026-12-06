"""
Last-exit record of the sync_timedb queue orchestrator.

``{archive_dir}/.sync_timedb_last_exit.json`` (``daemon_last_exit``) tells the
next boot how the previous orchestrator process ended. Only
``run_sync_timedb_queue_orchestrator`` writes it, inside its exclusive
``archive_dir`` flock: ``state=running`` when the flock is held,
``state=stopping`` when the main loop first sees the shutdown flag (before
the drain), and ``state=exited`` with the exit code and reason when the
orchestrator returns or raises. ``--jid`` runs and exits before the flock
never touch it. This module holds the sync_timedb record description and
its exit-code mapping.

Attributes:
  LAST_EXIT_REASONS: Valid ``reason`` values of an ``exited`` record.
  SYNC_TIMEDB_LAST_EXIT: The sync_timedb record description.
  EXIT_CODE_SHUTDOWN: Exit code of a SIGTERM stop (``128 + 15``).
  EXIT_CODE_DB_UNAVAILABLE: Exit code of ``DatabaseUnavailableExit``.
  EXIT_CODE_ERROR: Exit code of any other exception.
"""

from __future__ import annotations

from hpcperfstats.dbload.lib.daemon_last_exit import LastExitSidecar
from hpcperfstats.dbload.lib.db_unavailable import DatabaseUnavailableExit

LAST_EXIT_REASONS = (
  "shutdown",
  "boot_interrupted",
  "db_unavailable",
  "error",
  "run_once",
)
SYNC_TIMEDB_LAST_EXIT = LastExitSidecar(
  daemon="sync_timedb",
  log_prefix="queue_orchestrator",
  reasons=LAST_EXIT_REASONS,
)
EXIT_CODE_SHUTDOWN = 143
EXIT_CODE_DB_UNAVAILABLE = 2
EXIT_CODE_ERROR = 1


def exit_code_for(
  exc: BaseException | None,
  *,
  handlers_installed: bool,
  shutdown_requested: bool,
) -> tuple[int, str]:
  """
  Map how the orchestrator ended to the process exit code and reason.

  Mirrors ``sync_timedb.py``'s ``__main__``: a return exits 143 when the
  shutdown flag is set, else 0 (run once); ``DatabaseUnavailableExit`` exits
  2; the boot SIGTERM handler's ``SystemExit(143)`` before the cooperative
  handlers are installed is ``boot_interrupted``; anything else exits 1.

  Args:
    exc (BaseException | None): Exception leaving the orchestrator, or None
      on a normal return.
    handlers_installed (bool): Whether the flag-only cooperative SIGTERM
      handlers were installed when ``exc`` was raised.
    shutdown_requested (bool): Cooperative shutdown flag at exit.

  Returns:
    tuple[int, str]: ``(code, reason)``; reason is one of
      ``LAST_EXIT_REASONS``.

  Examples:
    >>> exit_code_for(None, handlers_installed=True, shutdown_requested=True)
    (143, 'shutdown')
    >>> exit_code_for(
    ...   SystemExit(143), handlers_installed=False, shutdown_requested=True
    ... )
    (143, 'boot_interrupted')
    >>> exit_code_for(
    ...   ValueError("x"), handlers_installed=True, shutdown_requested=False
    ... )
    (1, 'error')
  """
  if exc is None:
    if shutdown_requested:
      return (EXIT_CODE_SHUTDOWN, "shutdown")
    return (0, "run_once")
  if isinstance(exc, DatabaseUnavailableExit):
    return (EXIT_CODE_DB_UNAVAILABLE, "db_unavailable")
  if isinstance(exc, SystemExit) and exc.code == EXIT_CODE_SHUTDOWN:
    return (
      EXIT_CODE_SHUTDOWN,
      "shutdown" if handlers_installed else "boot_interrupted",
    )
  return (EXIT_CODE_ERROR, "error")
