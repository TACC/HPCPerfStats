"""Host tests for ``tests/check_deploy_smoke.sh`` (the deploy smoke digest).

The script runs in a copied checkout with stub ``podman``, ``id``,
``systemctl``, ``journalctl``, ``git`` and ``getenforce`` first on
``PATH``. The ``podman run`` stub maps the ``-v`` mounts back to host paths
and runs ``python3 -m smoke_core.digest`` on the host interpreter (the
suite refresh answers ``suite: exit=<n>`` without a container). Synthetic
deploy dirs come from ``test_smoke_digest.make_deploy`` (site, sync,
listend, metrics and an unknown later part).

Attributes:
  CHECKOUT (Path): Git checkout root.
  SCRIPT (Path): The digest script.
  HARNESS (tuple[str, ...]): Harness packages copied into the fake
    checkout (every dir the lib mounts).
  _PODMAN_STUB (str): Python source of the ``podman`` stub.
  _SH_STUBS (dict[str, str]): ``/bin/sh`` stubs by command name.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from hpcperfstats.tests.test_smoke_digest import DEPLOY_ID, IMAGE, make_deploy

CHECKOUT = Path(__file__).resolve().parents[2]
SCRIPT = CHECKOUT / "tests" / "check_deploy_smoke.sh"
HARNESS = (
  "sync_smoke",
  "site_smoke",
  "smoke_core",
  "listend_smoke",
  "metrics_smoke",
)

_PODMAN_STUB = r"""
import json, os, subprocess, sys
S = os.environ["STUB_STATE"]
args = sys.argv[1:]
with open(os.path.join(S, "podman_calls"), "a") as fh:
  fh.write(json.dumps(args) + "\n")
cmd = args[0]
if cmd == "ps":
  if "-a" in args:
    print("p_pipeline_1 running started=1 restarts=2 Up 3 hours")
  elif not os.environ.get("STUB_NO_PIPELINE"):
    print("p_web_1 web\np_pipeline_1 pipeline")
elif cmd == "inspect":
  print(os.environ["STUB_STARTED"], os.environ["STUB_RUNNING_IMAGE"])
elif cmd == "image":
  sys.exit(int(os.environ.get("STUB_IMAGE_EXISTS_RC", "1")))
elif cmd == "run":
  mounts, rest, i = [], [], 1
  while i < len(args):
    if args[i] == "-v":
      src, dst = args[i + 1].split(":")[:2]
      mounts.append((dst, src))
      i += 2
    else:
      rest.append(args[i])
      i += 1
  mounts.sort(key=lambda m: -len(m[0]))
  def host(path):
    for dst, src in mounts:
      if path == dst or path.startswith(dst + "/"):
        return src + path[len(dst):]
    return path
  mod = rest.index("-m")
  with open(os.path.join(S, "images"), "a") as fh:
    fh.write(rest[mod - 1] + "\n")
  if rest[mod + 1] == "sync_smoke":
    print("suite: exit=" + os.environ.get("STUB_SUITE_EXIT", "2"))
    sys.exit(0)
  if os.environ.get("STUB_RUN_RC"):
    sys.exit(int(os.environ["STUB_RUN_RC"]))
  harness = dict(mounts)
  core = [s for d, s in mounts if d.endswith("/smoke_core")][0]
  env = dict(os.environ, PYTHONPATH=os.path.dirname(core))
  rc = subprocess.run(
    [os.environ["STUB_PYTHON"], "-m", rest[mod + 1],
     *[host(a) for a in rest[mod + 2:]]],
    env=env,
  ).returncode
  sys.exit(rc)
"""

_SH_STUBS = {
  "id": 'echo "${STUB_UID:-1000}"\n',
  "getenforce": "echo Disabled\n",
  "git": "echo abc1234\n",
  "systemctl": (
    'echo "$*" >>"$STUB_STATE/systemctl_calls"\n'
    'case "$1" in\n'
    '  list-units) printf "%s\\n" "$STUB_UNITS" ;;\n'
    '  list-timers) echo "NEXT LEFT UNIT ACTIVATES" ;;\n'
    "esac\n"
  ),
  "journalctl": (
    'echo "$*" >>"$STUB_STATE/journalctl_calls"\n'
    'echo "2026-12-01T12:00:00 host bash[1]: HARNESS-X: boom"\n'
    'echo "2026-12-01T12:00:01 host bash[1]: fine"\n'
  ),
}


class Rig:
  """A copied checkout with stub commands, ready to run the script.

  Attributes:
    root (Path): Fake checkout root.
    bin (Path): Stub command dir.
    state (Path): Stub call logs.
    env (dict[str, str]): Environment for the script.
  """

  def __init__(self, tmp_path: Path) -> None:
    """Copy the script, the lib and the harness packages; write stubs.

    Args:
      tmp_path (Path): pytest temporary directory.

    Returns:
      None
    """
    self.root = tmp_path / "checkout"
    tests = self.root / "tests"
    tests.mkdir(parents=True)
    shutil.copy2(SCRIPT, tests / SCRIPT.name)
    shutil.copytree(CHECKOUT / "tests" / "lib", tests / "lib")
    ignore = shutil.ignore_patterns("__pycache__", "fixtures")
    for name in HARNESS:
      shutil.copytree(CHECKOUT / "tests" / name, tests / name, ignore=ignore)
    self.bin = tmp_path / "bin"
    self.bin.mkdir()
    self._stub("podman", f"#!{sys.executable}\n{_PODMAN_STUB}")
    for name, body in _SH_STUBS.items():
      self._stub(name, f"#!/bin/sh\n{body}")
    self.state = tmp_path / "state"
    self.state.mkdir()
    self.env = {
      "PATH": f"{self.bin}:/usr/bin:/bin",
      "HOME": str(tmp_path),
      "LANG": "C",
      "STUB_STATE": str(self.state),
      "STUB_PYTHON": sys.executable,
      "STUB_STARTED": "1796112000",
      "STUB_RUNNING_IMAGE": "f" * 64,
      "STUB_UNITS": "",
    }

  def _stub(self, name: str, text: str) -> None:
    """Write an executable stub.

    Args:
      name (str): Command name.
      text (str): Full script text including the shebang.

    Returns:
      None
    """
    path = self.bin / name
    path.write_text(text)
    path.chmod(0o755)

  @property
  def suite_root(self) -> Path:
    """``test_runs/deploy_smoke`` of the fake checkout.

    Returns:
      Path: Deploy smoke root.
    """
    return self.root / "test_runs" / "deploy_smoke"

  def run(self, *args: str, **env: str) -> subprocess.CompletedProcess:
    """Run the copied script.

    Args:
      *args (str): Script arguments.
      **env (str): Extra environment variables.

    Returns:
      subprocess.CompletedProcess: Finished process (text mode).
    """
    return subprocess.run(
      ["bash", str(self.root / "tests" / SCRIPT.name), *args],
      cwd=self.root,
      env={**self.env, **env},
      capture_output=True,
      text=True,
      timeout=120,
      check=False,
    )

  def images(self) -> list[str]:
    """Return the images the stub ran containers on, in order.

    Returns:
      list[str]: Image ids.
    """
    path = self.state / "images"
    return path.read_text().split() if path.exists() else []


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
  return Rig(tmp_path)


def _last(result: subprocess.CompletedProcess) -> str:
  return result.stdout.strip().splitlines()[-1]


def _digest_line(code: int) -> str:
  return (
    f"deploy-smoke-digest: exit={code} deploy_id={DEPLOY_ID}"
    f" digest=test_runs/deploy_smoke/{DEPLOY_ID}/digest.md"
  )


def test_no_deploy_dirs_is_exit_0(rig):
  result = rig.run("--project", "selftest")
  assert result.returncode == 0
  assert _last(result) == (
    "deploy-smoke-digest: exit=0 deploy_id=none digest=-"
  )


def test_every_part_renders_with_host_facts_and_worst_exit(rig):
  deploy = make_deploy(rig.suite_root)
  result = rig.run("--project", "selftest")
  assert result.returncode == 2, result.stderr
  assert _last(result) == _digest_line(2)
  out = result.stdout
  assert (
    "| tier | status | due | site | tools | sync | listend | metrics | zeta |"
    in out
  )
  assert "### fail sync FAKE-STALL [t0 fail, t1 fail]" in out
  assert (deploy / "digest.md").read_text() in out
  host = (deploy / "digest_host.txt").read_text()
  assert "checkout_commit=abc1234" in host
  assert "no systemd timers (--project selftest)" in host
  assert "p_pipeline_1 running started=1 restarts=2" in out
  assert rig.images() == ["f" * 64, "f" * 64]


def test_root_run_lists_units_and_filters_the_journal(rig):
  make_deploy(rig.suite_root)
  unit = f"hpcperfstats-deploy-smoke-{DEPLOY_ID}-t2"
  result = rig.run(
    STUB_UID="0", STUB_UNITS=f"{unit}.timer loaded active waiting x"
  )
  assert result.returncode == 2, result.stderr
  host = (rig.suite_root / DEPLOY_ID / "digest_host.txt").read_text()
  assert f"active_units={unit} " in host
  assert "HARNESS-X: boom" in host and "fine" not in host
  calls = (rig.state / "journalctl_calls").read_text()
  assert "--since 2026-12-01 08:00:00 UTC" in calls


def test_corrupt_report_is_exit_3_never_a_pass(rig):
  deploy = make_deploy(rig.suite_root)
  (deploy / "metrics_t0" / "report.json").write_text("{cut")
  result = rig.run("--project", "selftest", STUB_SUITE_EXIT="0")
  assert result.returncode == 3
  assert _last(result) == _digest_line(3)
  assert "DIGEST-REPORT-UNUSABLE: metrics_t0/report.json" in result.stdout


def test_part_named_by_the_suite_but_missing_is_exit_3(rig):
  deploy = make_deploy(rig.suite_root)
  shutil.rmtree(deploy / "listend_t1")
  result = rig.run("--project", "selftest", STUB_SUITE_EXIT="0")
  assert result.returncode == 3
  assert "listend_t1/report.json report.json missing" in result.stdout


def test_recorded_image_is_the_fallback_renderer(rig):
  deploy = make_deploy(rig.suite_root)
  (deploy / "suite.md").write_text("# Suite\n\n- Overall exit: 2\n")
  result = rig.run(
    "--project", "selftest", STUB_NO_PIPELINE="1", STUB_IMAGE_EXISTS_RC="0"
  )
  assert result.returncode == 2, result.stderr
  assert rig.images() == [IMAGE]


def test_renderer_unavailable_prints_suite_md_and_heads_exit_3(rig):
  deploy = make_deploy(rig.suite_root)
  (deploy / "suite.md").write_text("# Suite\n\n- Overall exit: 2\n")
  result = rig.run("--project", "selftest", STUB_RUN_RC="125")
  assert result.returncode == 3
  assert _last(result) == _digest_line(3)
  out = result.stdout
  assert "(renderer unavailable)" in out and "- Overall exit: 2" in out
  assert "## sync_t1/report.md (head)" not in out
  assert "## Host facts" in out
  assert (
    (deploy / "digest.md")
    .read_text()
    .startswith(f"# Deploy smoke digest {DEPLOY_ID} (renderer unavailable)")
  )


def test_report_dir_exit_is_the_report_exit(rig):
  deploy = make_deploy(rig.suite_root)
  rel = f"test_runs/deploy_smoke/{DEPLOY_ID}/listend_t1"
  result = rig.run("--project", "selftest", "--report-dir", rel)
  assert result.returncode == 1, result.stderr
  assert _last(result) == "deploy-smoke-digest: exit=1 deploy_id=none digest=-"
  assert "### warn listend FAKE-WARN [t1 warn]" in result.stdout
  assert not (deploy / "digest.md").exists()
  runs = [
    json.loads(x)
    for x in (rig.state / "podman_calls").read_text().splitlines()
    if x.startswith('["run"')
  ]
  assert any(a.endswith("/listend_t1:ro,rbind") for a in runs[-1])


def test_output_is_bounded_unless_full(rig):
  make_deploy(rig.suite_root, extra_lines=200)
  short = rig.run("--project", "selftest")
  assert len(short.stdout.splitlines()) <= 402
  assert "(--full prints everything)" in short.stdout
  full = rig.run("--project", "selftest", "--full")
  assert len(full.stdout.splitlines()) > 600
  assert _last(full) == _digest_line(2)


def test_non_root_without_project_and_bad_options_are_exit_3(rig):
  assert rig.run().returncode == 3
  bad = rig.run("--project", "selftest", "--bogus")
  assert bad.returncode == 3
  both = rig.run(
    "--project", "selftest", "--deploy-id", DEPLOY_ID, "--report-dir", "x"
  )
  assert both.returncode == 3


def test_stdout_bounds_match_the_renderer():
  from smoke_core import digest as D

  text = SCRIPT.read_text()
  assert f"readonly PRINT_LINES={D.MAX_LINES}\n" in text
  assert f"readonly PRINT_BYTES={D.MAX_BYTES}\n" in text


def test_script_parses_and_passes_shellcheck():
  assert (
    subprocess.run(["bash", "-n", str(SCRIPT)], check=False).returncode == 0
  )
  if shutil.which("shellcheck") is None:
    pytest.skip("shellcheck not installed")
  result = subprocess.run(
    ["shellcheck", "-x", SCRIPT.name],
    cwd=SCRIPT.parent,
    capture_output=True,
    text=True,
    check=False,
  )
  assert result.returncode == 0, result.stdout
