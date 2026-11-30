"""scripts/export_gpu_watts_by_day.sh against a fake podman-compose.

The fake ``podman-compose`` logs each call's leading arguments and answers
the script's psql calls by SQL shape: the lookup row count, the day list and
one COPY body per day. ``podman`` only has to exist for
``podman_runtime_require``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "export_gpu_watts_by_day.sh"
HEADER = "time,host,device,jid,wattage"

_FAKE_COMPOSE = r"""#!/bin/bash
sql="${@: -1}"
case "$sql" in
  *"count(*)"*) kind=count; echo "${FAKE_LOOKUP_ROWS}" ;;
  *generate_series*) kind=days; printf '2026-11-28\n2026-11-29\n' ;;
  *"HEADER true"*) kind=copy_header
    printf '%s\n' "$FAKE_HEADER" '2026-11-28 00:00:00,c1.x,0,42,300' ;;
  *"HEADER false"*) kind=copy
    printf '%s\n' '2026-11-29 00:00:00,c1.x,0,,250' ;;
  *DROP*CREATE*) kind=build ;;
  *DROP*) kind=drop ;;
  *) kind=other ;;
esac
printf '%s|%s\n' "${*:1:6}" "$kind" >>"$FAKE_LOG"
"""


def _run(
  tmp_path: Path, *args: str, lookup_rows: str = "3", compose: bool = True
) -> subprocess.CompletedProcess[str]:
  """Run the script in ``tmp_path`` with the fakes first on PATH.

  ``compose=False`` leaves ``podman-compose`` out and replaces the system
  directories on PATH with links to the two tools the script needs before
  ``podman_runtime_require``, so a host ``podman-compose`` stays unseen.
  """
  bin_dir = tmp_path / "bin"
  bin_dir.mkdir(exist_ok=True)
  podman = bin_dir / "podman"
  podman.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
  podman.chmod(0o755)
  if compose:
    fake = bin_dir / "podman-compose"
    fake.write_text(_FAKE_COMPOSE, encoding="utf-8")
    fake.chmod(0o755)
    path = f"{bin_dir}:/usr/bin:/bin"
  else:
    for tool in ("bash", "dirname"):
      (bin_dir / tool).symlink_to(shutil.which(tool))
    path = str(bin_dir)
  env = {
    "PATH": path,
    "HOME": str(tmp_path),
    "USER": os.environ.get("USER", "tester"),
    "FAKE_LOG": str(tmp_path / "compose.log"),
    "FAKE_LOOKUP_ROWS": lookup_rows,
    "FAKE_HEADER": HEADER,
  }
  return subprocess.run(
    [str(SCRIPT), *args],
    cwd=tmp_path,
    env=env,
    check=False,
    capture_output=True,
    text=True,
  )


def _calls(tmp_path: Path) -> list[tuple[str, str]]:
  """Logged ``(leading args, SQL kind)`` pairs, one per fake call."""
  lines = (tmp_path / "compose.log").read_text(encoding="utf-8").splitlines()
  return [tuple(line.split("|")) for line in lines]


@pytest.mark.machine_unit_mock
def test_script_uses_podman_runtime_compose_not_docker():
  """Regression: the export ran ``docker compose ... -f docker-compose.yaml``."""
  text = SCRIPT.read_text(encoding="utf-8")
  code = "\n".join(line.split("#", 1)[0] for line in text.splitlines())
  assert "docker" not in code
  assert "-f docker-compose" not in code
  assert 'source "${SCRIPT_DIR}/lib/podman_runtime.sh"' in code
  assert "podman_runtime_require" in code
  assert '"${PODMAN_COMPOSE[@]}" exec -T db psql' in code


@pytest.mark.machine_unit_mock
def test_bash_n_clean():
  completed = subprocess.run(
    ["bash", "-n", str(SCRIPT)], check=False, capture_output=True, text=True
  )
  assert completed.returncode == 0, completed.stderr


@pytest.mark.machine_unit_mock
@pytest.mark.parametrize("bad_arg", ["0", "-1", "x"])
def test_rejects_bad_days_before_touching_compose(tmp_path, bad_arg):
  completed = _run(tmp_path, bad_arg)
  assert completed.returncode == 2
  assert "days must be a positive integer" in completed.stderr
  assert not (tmp_path / "compose.log").exists()


@pytest.mark.machine_unit_mock
def test_exports_each_day_through_podman_compose(tmp_path):
  completed = _run(tmp_path, "2", "out.csv")
  assert completed.returncode == 0, completed.stderr
  assert (tmp_path / "out.csv").read_text(encoding="utf-8").splitlines() == [
    HEADER,
    "2026-11-28 00:00:00,c1.x,0,42,300",
    "2026-11-29 00:00:00,c1.x,0,,250",
  ]
  calls = _calls(tmp_path)
  assert {lead for lead, _ in calls} == {
    "--project-name hpcperfstats exec -T db psql"
  }
  assert [kind for _, kind in calls] == [
    "build",
    "count",
    "days",
    "copy_header",
    "copy",
    "drop",
  ]
  assert "lookup rows: 3" in completed.stdout
  assert "wrote out.csv" in completed.stdout


@pytest.mark.machine_unit_mock
def test_empty_lookup_exits_1_and_still_drops_staging(tmp_path):
  completed = _run(tmp_path, "7", "out.csv", lookup_rows="0")
  assert completed.returncode == 1
  assert "job lookup is empty" in completed.stderr
  assert [kind for _, kind in _calls(tmp_path)] == ["build", "count", "drop"]
  assert not (tmp_path / "out.csv").exists()


@pytest.mark.machine_unit_mock
def test_missing_podman_compose_fails_closed(tmp_path):
  completed = _run(tmp_path, "7", compose=False)
  assert completed.returncode == 69
  assert "Required Podman runtime command not found" in completed.stderr
  assert not (tmp_path / "compose.log").exists()
