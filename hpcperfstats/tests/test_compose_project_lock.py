"""tests/lib/compose_project_lock.sh: one compose workflow per project.

Two workflows on one Compose project tore each other's stacks down with
`down -v`; the helper holds an exclusive flock for the workflow's life.
Host only: plain bash processes source the helper, no Podman.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
HELPER = REPO / "tests" / "lib" / "compose_project_lock.sh"


def _env(tmp_path: Path, project: str, **extra: str) -> dict:
  env = os.environ.copy()
  env.pop("HPCPERFSTATS_COMPOSE_LOCK_HELD", None)
  env.update(
    HPCPERFSTATS_COMPOSE_PROJECT=project,
    HPCPERFSTATS_HOST_TMP=str(tmp_path),
    HPCPERFSTATS_COMPOSE_LOCK_WAIT_S="0",
  )
  env.update(extra)
  return env


def _script(after: str) -> str:
  return f'. "{HELPER}"; compose_project_lock_acquire || exit $?; {after}'


def _hold(tmp_path: Path, project: str, seconds: float):
  """Start a holder that sleeps with the lock; return once it holds it."""
  proc = subprocess.Popen(
    ["/bin/bash", "-c", _script(f"echo ACQUIRED; sleep {seconds}")],
    env=_env(tmp_path, project),
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    text=True,
  )
  assert proc.stdout.readline().strip() == "ACQUIRED"
  return proc


def _try(tmp_path: Path, project: str, **extra: str):
  return subprocess.run(
    ["/bin/bash", "-c", _script("echo ACQUIRED")],
    env=_env(tmp_path, project, **extra),
    capture_output=True,
    text=True,
    timeout=60,
  )


@pytest.fixture
def holder(tmp_path: Path):
  procs = []

  def start(project: str = "hpcperfstats-test", seconds: float = 30):
    procs.append(_hold(tmp_path, project, seconds))
    return procs[-1]

  yield start
  for proc in procs:
    proc.kill()
    proc.wait()


def test_second_workflow_on_same_project_exits_75_naming_holder(
  tmp_path: Path, holder
) -> None:
  first = holder()
  second = _try(tmp_path, "hpcperfstats-test")
  assert second.returncode == 75
  assert "ACQUIRED" not in second.stdout
  assert f"pid={first.pid} (running)" in second.stderr
  assert "hpcperfstats-test" in second.stderr
  assert "sleep 30" in second.stderr


def test_different_projects_do_not_block(tmp_path: Path, holder) -> None:
  holder("hpcperfstats-test")
  other = _try(tmp_path, "hpcperfstats-dev")
  assert other.returncode == 0, other.stderr
  assert "ACQUIRED" in other.stdout


def test_lock_released_when_holder_exits(tmp_path: Path, holder) -> None:
  first = holder(seconds=0.2)
  first.wait(timeout=30)
  after = _try(tmp_path, "hpcperfstats-test")
  assert after.returncode == 0, after.stderr


def test_wait_acquires_when_holder_exits_within_window(
  tmp_path: Path, holder
) -> None:
  holder(seconds=2)
  start = time.monotonic()
  waited = _try(
    tmp_path, "hpcperfstats-test", HPCPERFSTATS_COMPOSE_LOCK_WAIT_S="20"
  )
  assert waited.returncode == 0, waited.stderr
  assert "waiting for project hpcperfstats-test" in waited.stderr
  assert 1 <= time.monotonic() - start < 20


def test_wait_gives_up_with_75_after_window(tmp_path: Path, holder) -> None:
  holder()
  waited = _try(
    tmp_path, "hpcperfstats-test", HPCPERFSTATS_COMPOSE_LOCK_WAIT_S="1"
  )
  assert waited.returncode == 75
  assert "still in use after 1s" in waited.stderr


def test_child_of_holder_reuses_the_lock(tmp_path: Path) -> None:
  nested = _script(f"/bin/bash -c {_script('echo NESTED')!r}")
  result = subprocess.run(
    ["/bin/bash", "-c", nested],
    env=_env(tmp_path, "hpcperfstats-test"),
    capture_output=True,
    text=True,
    timeout=60,
  )
  assert result.returncode == 0, result.stderr
  assert "NESTED" in result.stdout


def test_production_project_never_locks(tmp_path: Path, holder) -> None:
  holder("hpcperfstats")
  second = _try(tmp_path, "hpcperfstats")
  assert second.returncode == 0, second.stderr
  assert not (tmp_path / "compose-locks").exists()
