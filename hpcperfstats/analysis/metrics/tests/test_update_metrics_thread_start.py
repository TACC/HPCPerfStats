"""update_metrics liveness telemetry: thread_start role families (U2)."""

from __future__ import annotations

import ast
import threading
from pathlib import Path

import pytest

from hpcperfstats.analysis.metrics import update_metrics
from hpcperfstats.dbload.lib import daemon_telemetry as dt

REPO = Path(__file__).resolve().parents[4]
ROLE_SOURCES = (
  REPO / "hpcperfstats/analysis/metrics/update_metrics.py",
  REPO / "hpcperfstats/analysis/metrics/lib/metrics.py",
  REPO / "hpcperfstats/analysis/metrics/lib/performance_rank_refresher.py",
)


@pytest.fixture
def um_process(monkeypatch):
  """Make the shared helpers see an update_metrics process, no roles yet."""
  lines: list[str] = []
  monkeypatch.setattr(
    dt, "resolve_script_process_title_name", lambda: dt.UPDATE_METRICS_SCRIPT
  )
  monkeypatch.setattr(dt, "set_daemon_thread_title", lambda *_a, **_k: None)
  monkeypatch.setattr(dt, "log_print", lambda msg, **_k: lines.append(msg))
  monkeypatch.setattr(dt, "_STARTED_ROLES", set())
  return lines


def _start_in_thread(role: str) -> None:
  t = threading.Thread(
    target=dt.set_thread_role,
    args=(role,),
    kwargs={"script_name": dt.UPDATE_METRICS_SCRIPT},
  )
  t.start()
  t.join()


def test_every_role_logs_thread_start_once_across_passes(um_process):
  """Per-pass threads restart every pass; each role still logs once."""
  dt.note_thread_start("main")
  for _pass in range(3):
    for role in update_metrics.UPDATE_METRICS_THREAD_ROLES:
      if role != "main":
        _start_in_thread(role)
  logged = [line.split("role=", 1)[1] for line in um_process]
  assert sorted(logged) == sorted(update_metrics.UPDATE_METRICS_THREAD_ROLES)
  assert all(
    line.startswith("update_metrics thread_start role=") for line in um_process
  )


def test_a_listend_role_logs_nothing_under_update_metrics(um_process):
  """Another daemon's thread title never logs in this process."""
  t = threading.Thread(
    target=dt.set_thread_role,
    args=("archive-0",),
    kwargs={"script_name": dt.LISTEND_SCRIPT},
  )
  t.start()
  t.join()
  assert um_process == []


def _literal_roles(path: Path) -> list[str]:
  """String literals naming a thread role at a role-setting call site."""
  roles = []
  for node in ast.walk(ast.parse(path.read_text())):
    if not isinstance(node, ast.Call):
      continue
    name = getattr(node.func, "id", getattr(node.func, "attr", ""))
    args = [
      kw.value for kw in node.keywords if kw.arg in ("role", "thread_role")
    ]
    if name in ("set_thread_role", "note_thread_start") and node.args:
      args.append(node.args[0])
    roles.extend(
      a.value
      for a in args
      if isinstance(a, ast.Constant) and isinstance(a.value, str)
    )
  return roles


def test_every_role_call_site_is_a_listed_role():
  """A new thread role must join UPDATE_METRICS_THREAD_ROLES."""
  seen = {role for path in ROLE_SOURCES for role in _literal_roles(path)}
  listed = set(update_metrics.UPDATE_METRICS_THREAD_ROLES)
  assert seen == listed


def test_threads_use_the_role_helper_not_a_bare_title():
  """A bare set_daemon_thread_title would title the thread but log nothing."""
  for path in ROLE_SOURCES:
    assert "set_daemon_thread_title(" not in path.read_text(), path
