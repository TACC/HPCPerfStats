"""Self-test: the real site smoke wrapper against the compose test project.

Runs on the host (it drives podman), from ``tests/run_pipeline_e2e_workflow.sh``
after the browser phase, while db, web and proxy of the test project are
up and seeded. It exercises the real ``tests/run_site_smoke.sh``, the
``site_smoke`` Dockerfile, the compose profile and mounts, stdin framing,
the minted-key file and the log merge, with DB truth on.

The seeded staff key goes on stdin as the operator key, exactly like a
typed key; no environment-variable key path exists.

Attributes:
  CHECKOUT (Path): Git checkout root (the wrapper's base directory).
  PROJECT (str): Compose test project name.
  BASE_URL (str): Proxy alias the test overlay gives the compose proxy.
  CA_FILE (Path): Compose proxy TLS fixture certificate.
  SELFTEST_TIMEOUT_SEC (int): Subprocess limit (wrapper wall clock + slack).
  SEEDED_STACK_FINDINGS (tuple[tuple[str, str, re.Pattern[str]], ...]):
    ``(id, severity, message pattern)`` of the findings the thin seeded test
    stack produces by construction; anything else fails the self-test.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

from .constants import PIPELINE_E2E_API_RAW_KEY

CHECKOUT = Path(__file__).resolve().parents[2]
PROJECT = os.environ.get("HPCPERFSTATS_COMPOSE_PROJECT", "hpcperfstats-test")
BASE_URL = "https://servername.domain.edu"
CA_FILE = CHECKOUT / "tests" / "fixtures" / "proxy-ssl" / "fullchain.pem"
SELFTEST_TIMEOUT_SEC = 2 * 3600 + 900
# The seeded stack has one job, one account, no computed metrics, no recent
# host_data and an empty media volume; the container reaches the proxy
# through its compose alias; the test INI sets debug = True, which turns
# off the Secure cookie flag (settings.py SESSION/CSRF_COOKIE_SECURE).
SEEDED_STACK_FINDINGS = (
  ("EDGE-PATH-NOT-TESTED", "warn", re.compile(r"")),
  ("ACCESS-OBJECT-SCOPE", "skipped", re.compile(r"no job outside")),
  ("C7", "warn", re.compile(r"plots still loading")),
  ("C9", "skipped", re.compile(r"job_monitor has no rows")),
  ("T4", "warn", re.compile(r"no host_data sample in the last")),
  ("BROWSER-PAGES", "skipped", re.compile(r"^typeDetail: no sampled job")),
  (
    "BROWSER-SUBREQUEST",
    "warn",
    re.compile(r"^\w+: 1 failed sub-request\(s\): 404 \S+/media/logo\.png$"),
  ),
  ("EDGE-COOKIES", "fail", re.compile(r"^(\w+: Secure missing(; )?)+$")),
)


def _seeded_artifact(finding: dict) -> bool:
  """Return whether a finding is one the seeded stack produces by design."""
  return any(
    finding["id"] == fid
    and finding["severity"] == sev
    and pattern.search(finding.get("message") or "")
    for fid, sev, pattern in SEEDED_STACK_FINDINGS
  )


def test_site_smoke_wrapper_self_test_against_seeded_stack(
  tmp_path: Path,
) -> None:
  key_dir = tmp_path / "keys"
  result = subprocess.run(
    [
      "bash",
      "tests/run_site_smoke.sh",
      "--project",
      PROJECT,
      "--ca-file",
      str(CA_FILE),
      "--allow-foreign-host",
      "--no-oauth",
      "--base-url",
      BASE_URL,
      # Earlier phase-2 tests may already have created the non-staff key of
      # the seeded user; rotating it is the operator path for that case.
      "--remint",
    ],
    cwd=CHECKOUT,
    input=PIPELINE_E2E_API_RAW_KEY + "\n",
    env={**os.environ, "HPC_SITE_SMOKE_KEY_DIR": str(key_dir)},
    capture_output=True,
    text=True,
    timeout=SELFTEST_TIMEOUT_SEC,
    check=False,
  )
  summary = re.search(r"report=(\S+/report\.json)", result.stdout)
  assert summary, result.stdout + result.stderr[-6000:]
  report_path = CHECKOUT / summary.group(1)
  assert report_path.is_file(), result.stderr[-6000:]
  report = json.loads(report_path.read_text())
  assert PIPELINE_E2E_API_RAW_KEY not in report_path.read_text()

  findings = report["findings"]
  unexpected = [
    (f["severity"], f["id"], (f.get("message") or "")[:160])
    for f in findings
    if f["severity"] in ("fail", "warn", "skipped") and not _seeded_artifact(f)
  ]
  assert not unexpected, (
    f"unexpected findings {unexpected} (report {report_path})"
  )
  seeded_fail = any(f["severity"] == "fail" for f in findings)
  assert result.returncode in ((0, 1, 2) if seeded_fail else (0, 1)), (
    result.stderr[-6000:]
  )
  assert report["meta"]["image_match"] == "match"
  assert report["meta"]["profile"] == "full"

  minted = key_dir / "nonstaff.key"
  assert minted.is_file()
  assert stat.S_IMODE(minted.stat().st_mode) == 0o600
  windows = (report_path.parent / "log_windows.tsv").read_text().splitlines()
  for line in windows:
    n = line.split("\t", 1)[0]
    assert (report_path.parent / "logs" / f"{n}-web.log").is_file()


@pytest.mark.parametrize("flag", ["--tier", "--profile"])
def test_wrapper_rejects_bad_values_without_touching_podman(flag: str) -> None:
  result = subprocess.run(
    ["bash", "tests/run_site_smoke.sh", flag, "bogus", "--project", PROJECT],
    cwd=CHECKOUT,
    capture_output=True,
    text=True,
    timeout=60,
    check=False,
  )
  assert result.returncode == 3
  assert "HARNESS-USAGE" in result.stderr
