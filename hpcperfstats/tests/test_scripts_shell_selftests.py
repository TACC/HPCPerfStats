"""Run every ``scripts/test_*.sh`` self-test (rebuild and recreate scripts)."""

import getpass
import os
import subprocess
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
_SELFTESTS = sorted(_SCRIPTS.glob("test_*.sh"))


def test_selftest_set_includes_every_rebuild_and_recreate_script():
  """The glob below is what runs them; a missing script is a lost test."""
  if not _SELFTESTS:
    pytest.skip("image tree: .dockerignore drops scripts/test_*.sh")
  assert {p.name for p in _SELFTESTS} >= {
    "test_rebuild_frontend_verify.sh",
    "test_rebuild_full_site.sh",
    "test_rebuild_pipeline.sh",
    "test_recreate_web_pipeline.sh",
  }


@pytest.mark.parametrize("script", _SELFTESTS, ids=lambda p: p.name)
def test_shell_selftest_passes(script: Path, tmp_path: Path) -> None:
  """
  Run one shell self-test with scratch under /data, as the scripts require.

  Args:
    script (Path): The ``scripts/test_*.sh`` file.
    tmp_path (Path): Pytest scratch, used when it is already under /data.
  """
  scratch = (
    tmp_path
    if str(tmp_path).startswith("/data/")
    else Path(f"/data/user/{getpass.getuser()}/tmp")
  )
  if not scratch.is_dir():
    pytest.skip(f"no scratch directory under /data ({scratch})")
  proc = subprocess.run(
    ["bash", str(script)],
    env={**os.environ, "TMPDIR": str(scratch)},
    capture_output=True,
    text=True,
    timeout=300,
    check=False,
  )
  assert proc.returncode == 0, proc.stdout[-4000:] + proc.stderr[-4000:]
