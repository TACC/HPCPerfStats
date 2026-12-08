"""Unit tests for pipeline daemon Python ABI startup fingerprint."""

from __future__ import annotations

from hpcperfstats.dbload.lib.python_abi_startup_log import (
  format_python_abi_startup_line,
  log_python_abi_startup,
)


def test_format_python_abi_startup_line_includes_executable_and_gil_fields():
  line = format_python_abi_startup_line()
  assert line.startswith("python_abi executable=")
  assert "Py_GIL_DISABLED=" in line
  assert "sys._is_gil_enabled=" in line


def test_log_python_abi_startup_emits_once_via_printer():
  logged: list[str] = []

  def _capture(msg: str, flush: bool = False) -> None:
    logged.append(msg)
    assert flush is True

  out = log_python_abi_startup(printer=_capture)
  assert out.startswith("python_abi executable=")
  assert logged == [out]


def test_python_abi_line_reports_psycopg_impl():
  """hpcperfstats04 2026-12-08: the 3.14t pipeline ran psycopg's ctypes
  implementation (no cp314t psycopg-binary wheel) and the COPY loop cost
  500-800 s per large job. The boot line names the implementation so the
  deploy smoke can fail ``psycopg_impl=python`` on a 3.14t daemon."""
  import psycopg

  line = format_python_abi_startup_line()
  assert line.split()[-1] == f"psycopg_impl={psycopg.pq.__impl__}"


def test_python_abi_line_reports_absent_psycopg(monkeypatch):
  import builtins

  real_import = builtins.__import__

  def _no_psycopg(name, *args, **kwargs):
    if name == "psycopg" or name.startswith("psycopg."):
      raise ImportError(name)
    return real_import(name, *args, **kwargs)

  monkeypatch.setattr(builtins, "__import__", _no_psycopg)
  assert format_python_abi_startup_line().endswith(" psycopg_impl=absent")
