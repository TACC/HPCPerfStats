"""Golden corpus directory: one resolver for tests, the corpus script and the
dev-container runner, and no maintainer-specific path in tracked code."""

import getpass
import shutil
import subprocess
from pathlib import Path

import pytest

from hpcperfstats.analysis.metrics.lib.golden_corpus import (
  GOLDEN_DIR_ENV,
  metrics_golden_dir,
)

_REPO = Path(__file__).resolve().parents[4]


def test_env_override_wins(monkeypatch, tmp_path):
  monkeypatch.setenv(GOLDEN_DIR_ENV, f"  {tmp_path}  ")
  assert metrics_golden_dir() == tmp_path


def test_default_is_the_current_users_data_dir(monkeypatch):
  monkeypatch.delenv(GOLDEN_DIR_ENV, raising=False)
  monkeypatch.setattr(getpass, "getuser", lambda: "someone")
  assert metrics_golden_dir() == Path(
    "/data/user/someone/hpcperfstats-metrics-golden"
  )


def test_blank_env_uses_the_default(monkeypatch):
  monkeypatch.setenv(GOLDEN_DIR_ENV, " ")
  monkeypatch.setattr(getpass, "getuser", lambda: "someone")
  assert metrics_golden_dir().parts[3] == "someone"


def test_no_tracked_file_hardcodes_a_maintainer_data_dir():
  """Regression: the golden corpus default named one maintainer's
  ``/data/user`` directory in seven files, so every other developer's tests
  looked in the wrong place. Dated records under ``docs/history`` / ``docs/measurements`` are
  exempt."""
  if shutil.which("git") is None or not (_REPO / ".git").exists():
    pytest.skip("needs a git checkout")
  out = subprocess.run(
    [
      "git",
      "grep",
      "-n",
      "/data/user/" + "sharrell",
      "--",
      ":!docs/history",
      ":!docs/measurements",
    ],
    cwd=_REPO,
    capture_output=True,
    text=True,
    check=False,
  )
  assert out.stdout == "", out.stdout
