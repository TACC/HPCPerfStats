"""Self-test: the real sync and deploy smoke wrappers against the test project.

Runs on the host (the wrappers drive podman), from
``tests/run_pipeline_e2e_workflow.sh`` after the ingest phase seeded the
archive and DB and the workflow started the test project's pipeline
container. It exercises the real ``tests/run_sync_timedb_smoke.sh`` and
``tests/run_deploy_smoke.sh`` with the hidden ``--project`` flag (rootless,
so no systemd: T1 and T2 are recorded skipped), the ``podman logs`` /
``podman exec`` capture, ``collect_facts.py`` in the pipeline container, and
``python3 -m sync_smoke analyze`` / ``suite`` in one-shot containers on the
pipeline image. The deploy suite run also drives the listend and metrics
parts (``tests/run_daemon_smoke.sh``) and records all four parts in
``suite.json`` schema 2.

The seeded pipeline is minutes old and nearly idle, so warn and skipped
findings are expected; the self-test fails on a harness error (exit 3), a
``HARNESS-*`` finding or a ``SYNC-COVERAGE-*`` gap.

Attributes:
  CHECKOUT (Path): Git checkout root (the wrappers' base directory).
  PROJECT (str): Compose test project name.
  SELFTEST_TIMEOUT_SEC (int): Subprocess limit per wrapper run.
  TIER_FILES (tuple[str, ...]): Files every sync tier dir must hold.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

CHECKOUT = Path(__file__).resolve().parents[2]
PROJECT = os.environ.get("HPCPERFSTATS_COMPOSE_PROJECT", "hpcperfstats-test")
SELFTEST_TIMEOUT_SEC = 1800
TIER_FILES = (
  "pipeline.log",
  "log_capture_end",
  "facts.json",
  "summary.json",
  "report.json",
  "report.md",
)


def _run(script: str, *args: str, env: dict[str, str] | None = None):
  """Run one wrapper from the checkout with ``--project``.

  Args:
    script (str): Wrapper file name under ``tests/``.
    *args (str): Wrapper arguments (``--project`` is appended).
    env (dict[str, str] | None): Extra environment variables.

  Returns:
    subprocess.CompletedProcess: Finished process (text mode).
  """
  return subprocess.run(
    ["bash", f"tests/{script}", *args, "--project", PROJECT],
    cwd=CHECKOUT,
    env={**os.environ, **(env or {})},
    stdin=subprocess.DEVNULL,
    capture_output=True,
    text=True,
    timeout=SELFTEST_TIMEOUT_SEC,
    check=False,
  )


def _detail(result: subprocess.CompletedProcess) -> str:
  """Return the tail of a wrapper's output for assertion messages."""
  out, err = result.stdout[-3000:], result.stderr[-6000:]
  return f"rc={result.returncode}\n{out}\n{err}"


def _check_tier_dir(tier_dir: Path) -> dict:
  """Assert a finished sync tier dir is complete and private.

  Args:
    tier_dir (Path): ``<deploy dir>/sync_<tier>``.

  Returns:
    dict: Parsed ``report.json``.
  """
  assert stat.S_IMODE(tier_dir.stat().st_mode) == 0o700
  for name in TIER_FILES:
    path = tier_dir / name
    assert path.is_file(), f"{path} missing"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600, path
  report = json.loads((tier_dir / "report.json").read_text())
  bad = [
    (f["id"], f["severity"], (f.get("message") or "")[:200])
    for f in report["findings"]
    if f["id"].startswith(("HARNESS-", "SYNC-COVERAGE-"))
  ]
  assert not bad, f"harness/coverage findings {bad} ({tier_dir})"
  # The wrapper's own files must not need tightening by the analyzer.
  tightened = [
    f.get("message")
    for f in report["findings"]
    if "tightened to 0600" in (f.get("message") or "")
  ]
  assert not tightened, tightened
  facts = json.loads((tier_dir / "facts.json").read_text())
  assert facts.get("schema_version") == 1
  assert report["meta"]["log_lines"] > 0
  assert report["meta"]["sync_lines"] > 0
  return report


@pytest.fixture(scope="module")
def deploy_id() -> str:
  """Return the running test pipeline's deploy id.

  Returns:
    str: ``<YYYYMMDDTHHMMSSZ>-<image 12>``.
  """
  result = _run("run_deploy_smoke.sh", "--print-deploy-id")
  assert result.returncode == 0, _detail(result)
  value = result.stdout.strip().splitlines()[-1]
  assert re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}", value), value
  return value


def test_sync_tier_wrapper_against_test_pipeline(
  tmp_path: Path, deploy_id: str
) -> None:
  deploy = tmp_path / "deploy_smoke" / deploy_id
  result = _run(
    "run_sync_timedb_smoke.sh",
    "--tier",
    "t0",
    "--deploy-dir",
    str(deploy),
    "--now",
  )
  last = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
  match = re.fullmatch(
    r"sync-smoke: exit=([0-3]) tier=t0 report=(\S+)/report\.json", last
  )
  assert match, _detail(result)
  code = int(match.group(1))
  assert code == result.returncode, _detail(result)
  assert code < 3, _detail(result)
  tier_dir = Path(match.group(2))
  assert tier_dir == deploy.resolve() / "sync_t0"
  report = _check_tier_dir(tier_dir)
  assert report["meta"]["tier"] == "t0"
  assert report["meta"]["deploy_id"] == deploy_id
  assert report["meta"]["now_flag"] is True


def test_deploy_smoke_suite_against_test_pipeline(
  tmp_path: Path, deploy_id: str
) -> None:
  # An empty key dir: the site and tools parts are skipped with their reason
  # (the site wrapper has its own self-test); sync and suite.json are real.
  keys = tmp_path / "keys"
  keys.mkdir(mode=0o700)
  env = {"HPC_SITE_SMOKE_KEY_DIR": str(keys)}
  result = _run("run_deploy_smoke.sh", "--from-rebuild", "--now", env=env)
  last = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
  match = re.fullmatch(
    r"deploy-smoke: exit=([0-3]) tier=t0 deploy_id=(\S+) "
    r"suite=(test_runs/deploy_smoke/\S+)/suite\.json",
    last,
  )
  assert match, _detail(result)
  assert match.group(2) == deploy_id
  assert int(match.group(1)) == result.returncode < 3, _detail(result)
  deploy = CHECKOUT / match.group(3)
  assert stat.S_IMODE(deploy.stat().st_mode) == 0o700
  doc = json.loads((deploy / "suite.json").read_text())
  assert doc["deploy_id"] == deploy_id
  t0 = doc["t0"]
  assert t0["status"] == "done", t0
  assert t0["unit"] is None
  assert doc["schema_version"] == 2
  parts = t0["parts"]
  assert list(parts) == ["site", "tools", "sync", "listend", "metrics"], parts
  for name in ("site", "tools"):
    assert parts[name]["exit"] is None
    assert "no stored non-staff key" in (parts[name]["skipped_reason"] or "")
  for name in ("sync", "listend", "metrics"):
    assert parts[name]["report_dir"] == f"{name}_t0"
    assert parts[name]["exit"] is not None and parts[name]["exit"] < 3, t0
  for tier in ("t1", "t2"):
    assert doc[tier]["status"] == "skipped", doc[tier]
    assert doc[tier]["unit"] is None
  assert doc["exit"] == int(match.group(1))
  assert (deploy / "suite.md").is_file()
  _check_tier_dir(deploy / "sync_t0")

  status = _run(
    "run_deploy_smoke.sh", "--status", "--deploy-id", deploy_id, env=env
  )
  assert status.returncode == doc["exit"], _detail(status)
  status_last = status.stdout.strip().splitlines()[-1]
  assert status_last.startswith(
    f"deploy-smoke: exit={doc['exit']} tier=status deploy_id={deploy_id} "
  ), _detail(status)
