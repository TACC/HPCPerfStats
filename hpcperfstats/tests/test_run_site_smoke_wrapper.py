"""Host tests for ``tests/run_site_smoke.sh`` with stubbed podman tools.

Each test copies the real wrapper into a throwaway checkout and runs it with
a fake ``bin`` directory first on ``PATH`` (``podman``, ``podman-compose``,
``flock``, ``getenforce``, ``df``, ``git``, ``id``). The stubs record their
argv, environment and stdin under ``STUB_STATE`` so the tests can assert the
wrapper's calls, its secret handling and its exit codes.

Attributes:
  WRAPPER (Path): The committed wrapper script.
  WEB_IMAGE (str): Image ID the ``podman inspect`` stub reports.
  HEAD (str): Commit the ``git`` stub reports.
  OPERATOR_KEY (str): Operator key fed on the wrapper's stdin.
  STAFF_KEY_ID (str): Key id the ``podman exec ... mint`` stub prints.
  STAFF_KEY (str): Raw staff key the mint stub prints.
  _STUBS (dict[str, str]): Stub command name to ``/bin/sh`` body.
"""

from __future__ import annotations

import os
import pty
import shutil
import signal
import stat
import subprocess
import time
from pathlib import Path

import pytest

# Puts tests/ on sys.path, so the lazy site_smoke imports below resolve.
from hpcperfstats.tests.site_smoke_import import install_fake_stack

WRAPPER = Path(__file__).resolve().parents[2] / "tests" / "run_site_smoke.sh"
WEB_IMAGE = "ab" * 32
HEAD = "c0ffee" + "0" * 34
OPERATOR_KEY = "op3rat0r" * 8
STAFF_KEY_ID = "1d" * 32
STAFF_KEY = "5f" * 32

_STUBS = {
  "id": 'echo "${STUB_UID:-0}"\n',
  "flock": (
    'printf \'%s\\n\' "$*" >>"$STUB_STATE/flock_calls"\n'
    'exit "${STUB_FLOCK_RC:-0}"\n'
  ),
  "df": (
    "echo 'Filesystem 1024-blocks Used Available Capacity Mounted'\n"
    'echo "fs 1 1 ${STUB_DF_FREE_KB:-104857600} 1% /"\n'
  ),
  "git": 'echo "${STUB_GIT_HEAD}"\n',
  "podman": r"""S="$STUB_STATE"
printf '%s\n' "$*" >>"$S/podman_calls"
case "$1" in
  ps)
    case "$*" in *"index .Labels"*)
      echo "Error: cannot index slice/array with type string" >&2
      exit 125 ;;
    esac
    svc=""
    for a in "$@"; do
      case "$a" in label=com.docker.compose.service=*) svc="${a##*=}" ;; esac
    done
    if [ -f "$S/ps" ]; then cat "$S/ps"; else
      printf 'p_web_1 web\np_db_1 db\np_proxy_1 proxy\np_valkey_1 valkey\n'
    fi | awk -v s="$svc" '$2 == s { print $1 }' ;;
  inspect) echo "$STUB_WEB_IMAGE" ;;
  image)
    case "$2" in
      exists) [ -f "$S/image_label" ] ;;
      inspect) cat "$S/image_label" ;;
    esac ;;
  build)
    for a in "$@"; do
      case "$a" in WEB_IMAGE=*) echo "${a#WEB_IMAGE=}" >"$S/image_label" ;; esac
    done ;;
  images) [ ! -f "$S/images" ] || cat "$S/images" ;;
  info) echo /var/lib/containers/storage ;;
  logs)
    printf 'web line rid-1 GET /api/x\nunrelated line\nanother rid-1 entry\n' ;;
  container)
    if [ -n "${STUB_CONTAINER_SLEEP:-}" ]; then
      : >"$S/container_marker"
      sleep "$STUB_CONTAINER_SLEEP"
    fi
    exit 1 ;;
  exec)
    case "$6" in
      mint)
        [ ! -f "$S/mint_out" ] || cat "$S/mint_out"
        echo "site-smoke-staff-key mint id=audit" >&2
        exit "${STUB_MINT_RC:-0}" ;;
      revoke) exit "${STUB_REVOKE_RC:-0}" ;;
    esac ;;
  kill | rm)
    if [ -f "$S/compose_child" ]; then kill "$(cat "$S/compose_child")"; fi ;;
esac
exit 0
""",
  "podman-compose": r"""S="$STUB_STATE"
if [ "$1" = --help ]; then echo "usage: podman-compose [--profile PROFILE]"; exit 0; fi
printf '%s\n' "$@" >"$S/compose_argv"
env >"$S/compose_env"
cat >"$S/compose_stdin"
rdir=""
prev=""
for a in "$@"; do
  if [ "$prev" = --report-dir ]; then rdir="${a#/srv/site_smoke_reports/}"; fi
  prev="$a"
done
host="${HPC_SITE_SMOKE_REPORTS_DIR:-$PWD/test_runs/site_smoke}/$rdir"
for f in report.json report.md log_windows.tsv; do
  if [ -f "$S/$f" ]; then cp "$S/$f" "$host/$f"; fi
done
if [ -f "$S/plant_symlinks" ]; then
  mkdir -p "$S/outside"
  ln -s "$S/outside" "$host/logs"
  ln -s "$S/outside/report.md" "$host/report.md"
fi
if [ -n "${STUB_COMPOSE_SLEEP:-}" ]; then
  sleep "$STUB_COMPOSE_SLEEP" &
  echo $! >"$S/compose_child"
  wait
  exit 137
fi
if [ -f "$S/protocol" ]; then cat "$S/protocol"; fi
echo "HPC-SMOKE report $rdir/report.json"
echo "HPC-SMOKE exit ${STUB_EXIT:-0}"
exit "${STUB_EXIT:-0}"
""",
}


class Rig:
  """Throwaway checkout, fake bin dir and stub state for one wrapper run.

  Attributes:
    root (Path): Fake checkout base directory (holds the copied wrapper).
    bin (Path): Stub directory placed first on ``PATH``.
    state (Path): Stub record directory (``STUB_STATE``).
    keys (Path): Key dir passed as ``HPC_SITE_SMOKE_KEY_DIR``.
    env (dict[str, str]): Environment for the wrapper process.
  """

  def __init__(self, tmp_path: Path) -> None:
    """Create the checkout, stubs and default environment under ``tmp_path``.

    Args:
      tmp_path (Path): pytest temporary directory.

    Returns:
      None
    """
    self.root = tmp_path / "checkout"
    (self.root / "tests").mkdir(parents=True)
    (self.root / "services-conf").mkdir()
    shutil.copy2(WRAPPER, self.root / "tests" / "run_site_smoke.sh")
    (self.root / "docker-compose.yaml").write_text("name: hpcperfstats\n")
    (self.root / "services-conf" / "site_smoke.Dockerfile").write_text(
      "FROM x\n"
    )
    (self.root / "hpcperfstats.ini").write_text(
      "[DEFAULT]\nserver = stats.example.org, other.example.org\n"
      "[RMQ]\nserver = rmq.example.org\n"
    )
    self.bin = tmp_path / "bin"
    self.bin.mkdir()
    for name, body in _STUBS.items():
      self.add_stub(name, body)
    self.state = tmp_path / "state"
    self.state.mkdir()
    self.keys = tmp_path / "keys"
    self.env = {
      "PATH": f"{self.bin}:/usr/bin:/bin",
      "HOME": str(tmp_path / "home"),
      "LANG": "C",
      "STUB_STATE": str(self.state),
      "STUB_WEB_IMAGE": WEB_IMAGE,
      "STUB_GIT_HEAD": HEAD,
      "HPC_SITE_SMOKE_KEY_DIR": str(self.keys),
      "HPC_SITE_SMOKE_LOCK": str(tmp_path / "smoke.lock"),
    }

  def add_stub(self, name: str, body: str) -> None:
    """Write an executable ``/bin/sh`` stub named ``name``.

    Args:
      name (str): Command name.
      body (str): Script body after the shebang.

    Returns:
      None
    """
    path = self.bin / name
    path.write_text(f"#!/bin/sh\n{body}")
    path.chmod(0o755)

  def run(
    self,
    *args: str,
    stdin: str = OPERATOR_KEY + "\n",
    cwd: Path | None = None,
    stderr: int | None = subprocess.PIPE,
    **env: str,
  ) -> subprocess.CompletedProcess:
    """Run the copied wrapper.

    Args:
      *args (str): Wrapper arguments.
      stdin (str): Text on the wrapper's stdin (secrets when not a tty).
      cwd (Path | None): Working directory; the checkout when None.
      stderr (int | None): ``subprocess`` stderr target.
      **env (str): Extra environment variables.

    Returns:
      subprocess.CompletedProcess: Finished process (text mode).
    """
    return subprocess.run(
      ["bash", str(self.root / "tests" / "run_site_smoke.sh"), *args],
      input=stdin,
      cwd=cwd or self.root,
      env={**self.env, **env},
      stdout=subprocess.PIPE,
      stderr=stderr,
      text=True,
      timeout=60,
      check=False,
    )

  def write_key(self, name: str, text: str, mode: int = 0o600) -> None:
    """Create the 0700 key dir and write one key file into it.

    Args:
      name (str): File name inside the key dir.
      text (str): File contents.
      mode (int): Permission bits applied to the file.

    Returns:
      None
    """
    self.keys.mkdir(mode=0o700)
    (self.keys / name).write_text(text)
    (self.keys / name).chmod(mode)

  def calls(self, name: str) -> list[str]:
    """Return the recorded call lines of a stub (empty when never called).

    Args:
      name (str): ``podman`` or ``flock``.

    Returns:
      list[str]: One line per call.
    """
    path = self.state / f"{name}_calls"
    return path.read_text().splitlines() if path.exists() else []

  def report_dirs(self) -> list[Path]:
    """Return the report dirs the wrapper created, oldest first.

    Returns:
      list[Path]: ``test_runs/site_smoke/<ts>`` directories.
    """
    base = self.root / "test_runs" / "site_smoke"
    return sorted(p for p in base.iterdir() if p.is_dir())

  def compose_argv(self) -> list[str]:
    """Return the argv the ``podman-compose run`` stub received.

    Returns:
      list[str]: Arguments after the program name.
    """
    return (self.state / "compose_argv").read_text().splitlines()


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
  """Provide a fresh stubbed checkout.

  Args:
    tmp_path (Path): pytest temporary directory.

  Returns:
    Rig: The rig.
  """
  return Rig(tmp_path)


def test_refuses_non_root_without_project(rig: Rig) -> None:
  result = rig.run(STUB_UID=str(os.getuid() or 1000))
  assert result.returncode == 3
  assert "HARNESS-NOT-ROOT" in result.stderr
  assert not (rig.state / "compose_argv").exists()


def test_refuses_non_root_on_production_project(rig: Rig) -> None:
  result = rig.run(
    "--project", "hpcperfstats", STUB_UID=str(os.getuid() or 1000)
  )
  assert result.returncode == 3
  assert "HARNESS-NOT-ROOT" in result.stderr


def test_non_root_self_test_project_is_allowed(rig: Rig) -> None:
  result = rig.run(
    "--project", "hpcperfstats-test", STUB_UID=str(os.getuid() or 1000)
  )
  assert result.returncode == 0, result.stderr
  argv = rig.compose_argv()
  assert argv[:2] == ["-p", "hpcperfstats-test"]
  assert argv[argv.index("--name") + 1] == "hpcperfstats-test_site_smoke_run"
  env = (rig.state / "compose_env").read_text()
  assert "HPCPERFSTATS_NETWORK_NAME=hpcperfstats-test_net" in env


def test_refuses_outside_checkout_base_dir(rig: Rig, tmp_path: Path) -> None:
  result = rig.run(cwd=tmp_path)
  assert result.returncode == 3
  assert "HARNESS-WRONG-DIR" in result.stderr


def test_refuses_missing_compose_file(rig: Rig) -> None:
  (rig.root / "docker-compose.yaml").unlink()
  result = rig.run()
  assert result.returncode == 3
  assert "HARNESS-NO-COMPOSE" in result.stderr


def test_flock_busy_exits_3_harness_busy(rig: Rig) -> None:
  result = rig.run(STUB_FLOCK_RC="1")
  assert result.returncode == 3
  assert "HARNESS-BUSY" in result.stderr
  assert rig.calls("flock") == ["-n 9", "-w 600 9"]
  assert not (rig.state / "compose_argv").exists()


def test_builds_when_smoke_image_missing(rig: Rig) -> None:
  result = rig.run()
  assert result.returncode == 0, result.stderr
  builds = [c for c in rig.calls("podman") if c.startswith("build ")]
  assert builds == [
    f"build --pull=never --build-arg WEB_IMAGE={WEB_IMAGE} -t "
    f"hpcperfstats-site-smoke:{WEB_IMAGE[:12]} -f "
    "services-conf/site_smoke.Dockerfile services-conf"
  ]
  argv = rig.compose_argv()
  assert argv[argv.index("--image-match") + 1] == "match"


def test_reuses_smoke_image_when_label_matches_running_web_image(
  rig: Rig,
) -> None:
  (rig.state / "image_label").write_text(WEB_IMAGE + "\n")
  result = rig.run()
  assert result.returncode == 0, result.stderr
  assert not [c for c in rig.calls("podman") if c.startswith("build ")]


def test_rebuilds_when_label_differs_from_running_web_image(rig: Rig) -> None:
  (rig.state / "image_label").write_text("cd" * 32 + "\n")
  result = rig.run()
  assert result.returncode == 0, result.stderr
  assert len([c for c in rig.calls("podman") if c.startswith("build ")]) == 1
  assert (rig.state / "image_label").read_text().strip() == WEB_IMAGE


def test_prunes_old_smoke_tags_to_last_two(rig: Rig) -> None:
  (rig.state / "image_label").write_text(WEB_IMAGE + "\n")
  (rig.state / "images").write_text(
    "2026-11-01 10:00:00 +0000 UTC|localhost/hpcperfstats-site-smoke:old1\n"
    "2026-11-03 10:00:00 +0000 UTC|localhost/hpcperfstats-site-smoke:old3\n"
    f"2026-11-04 10:00:00 +0000 UTC|localhost/hpcperfstats-site-smoke:"
    f"{WEB_IMAGE[:12]}\n"
    "2026-11-02 10:00:00 +0000 UTC|localhost/hpcperfstats-site-smoke:old2\n"
  )
  assert rig.run().returncode == 0
  removed = sorted(c for c in rig.calls("podman") if c.startswith("rmi "))
  assert removed == [
    "rmi localhost/hpcperfstats-site-smoke:old1",
    "rmi localhost/hpcperfstats-site-smoke:old2",
  ]


def test_compose_run_passes_profile_t_no_deps_name_and_tag(rig: Rig) -> None:
  result = rig.run("--tier", "deep", "--seed", "7")
  assert result.returncode == 0, result.stderr
  argv = rig.compose_argv()
  assert argv[:9] == [
    "-p",
    "hpcperfstats",
    "--profile",
    "smoke",
    "run",
    "--rm",
    "-T",
    "--no-deps",
    "--name",
  ]
  assert argv[9:14] == [
    "hpcperfstats_site_smoke_run",
    "site_smoke",
    "python3",
    "-m",
    "site_smoke.cli",
  ]
  assert argv[argv.index("--base-url") + 1] == "https://stats.example.org"
  assert argv[argv.index("--tier") + 1] == "deep"
  assert argv[argv.index("--seed") + 1] == "7"
  assert argv[argv.index("--checkout-commit") + 1] == HEAD
  assert argv[argv.index("--web-image-id") + 1] == WEB_IMAGE
  assert argv[argv.index("--containers") + 1] == (
    "web=p_web_1,db=p_db_1,proxy=p_proxy_1"
  )
  report = argv[argv.index("--report-dir") + 1]
  assert report == "/srv/site_smoke_reports/" + rig.report_dirs()[0].name
  env = (rig.state / "compose_env").read_text().splitlines()
  assert f"HPC_SITE_SMOKE_TAG=hpcperfstats-site-smoke:{WEB_IMAGE[:12]}" in env
  assert f"HPC_SITE_SMOKE_KEY_DIR={rig.keys}" in env
  assert "HPCPERFSTATS_NETWORK_NAME=hpcperfstats_net" in env


def test_secrets_go_on_stdin_frames_never_argv_or_env(rig: Rig) -> None:
  test_key = "t3stk3y" * 9
  rig.write_key("nonstaff.key", test_key + "\n")
  session = "s3ss10n" * 5
  result = rig.run(stdin=f"{OPERATOR_KEY}\r\n{session}\n")
  assert result.returncode == 0, result.stderr
  frames = (rig.state / "compose_stdin").read_text()
  assert frames == (
    f"OPERATOR_KEY {OPERATOR_KEY}\nSESSIONID {session}\n"
    f"TEST_KEY {test_key}\nEND\n"
  )
  recorded = (
    (rig.state / "compose_argv").read_text()
    + (rig.state / "compose_env").read_text()
    + (rig.state / "podman_calls").read_text()
    + result.stdout
    + result.stderr
  )
  for secret in (OPERATOR_KEY, session, test_key):
    assert secret not in recorded


def test_no_oauth_sends_empty_sessionid_frame(rig: Rig) -> None:
  result = rig.run("--no-oauth", stdin=f"{OPERATOR_KEY}\nnot-read\n")
  assert result.returncode == 0, result.stderr
  frames = (rig.state / "compose_stdin").read_text()
  assert frames == f"OPERATOR_KEY {OPERATOR_KEY}\nSESSIONID \nTEST_KEY \nEND\n"
  assert "--no-oauth" in rig.compose_argv()


def test_minted_key_written_0600_and_printed_once_to_terminal(
  rig: Rig,
) -> None:
  minted = "f" * 64
  (rig.state / "protocol").write_text(f"HPC-SMOKE minted-key {minted}\n")
  master, slave = pty.openpty()
  try:
    result = rig.run(stderr=slave)
  finally:
    os.close(slave)
  chunks = []
  while True:
    try:
      chunk = os.read(master, 65536)
    except OSError:
      break
    if not chunk:
      break
    chunks.append(chunk)
  os.close(master)
  terminal = b"".join(chunks).decode()
  assert result.returncode == 0, terminal
  key_file = rig.keys / "nonstaff.key"
  assert key_file.read_text() == minted + "\n"
  assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
  assert (terminal + result.stdout).count(minted) == 1
  assert not list(rig.keys.glob(".nonstaff.key.*"))


def test_minted_key_not_printed_without_terminal(rig: Rig) -> None:
  minted = "e" * 64
  (rig.state / "protocol").write_text(f"HPC-SMOKE minted-key {minted}\n")
  result = rig.run()
  assert result.returncode == 0, result.stderr
  assert (rig.keys / "nonstaff.key").read_text() == minted + "\n"
  assert minted not in result.stdout + result.stderr


@pytest.mark.parametrize(
  ("mode", "bind_opt"),
  [
    ("Enforcing", "z"),
    ("Permissive", "z"),
    ("Disabled", "rbind"),
    (None, "rbind"),
  ],
)
def test_z_relabel_only_when_selinux_enforcing_or_permissive(
  rig: Rig, mode: str | None, bind_opt: str
) -> None:
  if mode is not None:
    rig.add_stub("getenforce", f"echo {mode}\n")
  elif shutil.which("getenforce", path="/usr/bin:/bin"):
    pytest.skip("getenforce is on the base PATH")
  assert rig.run().returncode == 0
  env = (rig.state / "compose_env").read_text().splitlines()
  assert f"HPC_SITE_SMOKE_BIND_OPT={bind_opt}" in env


def test_free_disk_under_20_gb_warns_in_report(rig: Rig) -> None:
  result = rig.run(STUB_DF_FREE_KB=str(5 * 1024 * 1024))
  assert result.returncode == 0
  assert "PREFLIGHT-DISK-LOW: 5 GB free" in result.stderr
  notes = (rig.report_dirs()[0] / "report.md").read_text()
  assert "PREFLIGHT-DISK-LOW" in notes


def test_free_disk_above_threshold_does_not_warn(rig: Rig) -> None:
  result = rig.run(STUB_DF_FREE_KB=str(95 * 1024 * 1024))
  assert "PREFLIGHT-DISK-LOW" not in result.stderr


def test_log_merge_fills_web_and_proxy_logs_per_window(rig: Rig) -> None:
  (rig.state / "report.md").write_text("# report\n")
  (rig.state / "log_windows.tsv").write_text(
    "1\t2026-11-30T15:00:00Z\t2026-11-30T15:02:00Z\trid-1\tAPI-X\n"
    "2\t2026-11-30T16:00:00Z\t2026-11-30T16:01:00Z\t-\tC4\n"
    "../x\t2026-11-30T16:00:00Z\t2026-11-30T16:01:00Z\t-\tBAD\n"
  )
  assert rig.run().returncode == 0
  logs = rig.report_dirs()[0] / "logs"
  assert sorted(p.name for p in logs.iterdir()) == [
    "1-proxy.log",
    "1-web.log",
    "2-proxy.log",
    "2-web.log",
  ]
  first = (logs / "1-web.log").read_text()
  assert "web line rid-1" in first and "another rid-1" in first
  assert "unrelated line" not in first
  assert "unrelated line" in (logs / "2-proxy.log").read_text()
  log_calls = [c for c in rig.calls("podman") if c.startswith("logs ")]
  assert (
    "logs --since 2026-11-30T15:00:00Z --until 2026-11-30T15:02:00Z p_web_1"
    in log_calls
  )
  assert (
    "logs --since 2026-11-30T16:00:00Z --until 2026-11-30T16:01:00Z "
    "p_proxy_1" in log_calls
  )
  assert len(log_calls) == 4


@pytest.mark.parametrize("code", ["0", "1", "2", "3"])
def test_exit_code_is_the_containers(rig: Rig, code: str) -> None:
  result = rig.run(STUB_EXIT=code)
  assert result.returncode == int(code)
  assert f"site-smoke: exit={code} " in result.stdout


def test_never_writes_through_symlinks_left_in_report_dir(rig: Rig) -> None:
  (rig.state / "plant_symlinks").write_text("")
  (rig.state / "log_windows.tsv").write_text(
    "1\t2026-11-30T15:00:00Z\t2026-11-30T15:02:00Z\t-\tAPI-X\n"
  )
  result = rig.run(STUB_DF_FREE_KB="1")
  assert result.returncode == 0
  assert list((rig.state / "outside").iterdir()) == []
  assert "refused to write through symlink" in result.stderr


def test_missing_exit_line_is_harness_error(rig: Rig) -> None:
  rig.add_stub(
    "podman-compose",
    'if [ "$1" = --help ]; then echo --profile; fi\ncat >/dev/null\n',
  )
  result = rig.run()
  assert result.returncode == 3
  assert "HARNESS-NO-EXIT" in result.stderr


def test_timeout_removes_container_and_records_harness_timeout(
  rig: Rig,
) -> None:
  result = rig.run(HPC_SITE_SMOKE_TIMEOUT_SEC="2", STUB_COMPOSE_SLEEP="30")
  assert result.returncode == 3
  assert "rm -f hpcperfstats_site_smoke_run" in rig.calls("podman")
  report_dir = rig.report_dirs()[0]
  assert (report_dir / "HARNESS-TIMEOUT").exists()
  assert "HARNESS-TIMEOUT" in (report_dir / "report.md").read_text()


def test_interrupt_signals_container_and_keeps_partial_report(
  rig: Rig,
) -> None:
  (rig.state / "report.md").write_text("# partial report\n")
  proc = subprocess.Popen(
    ["bash", str(rig.root / "tests" / "run_site_smoke.sh")],
    cwd=rig.root,
    env={**rig.env, "STUB_COMPOSE_SLEEP": "30"},
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    text=True,
  )
  proc.stdin.write(OPERATOR_KEY + "\n")
  proc.stdin.close()
  deadline = time.monotonic() + 20
  while not (rig.state / "compose_child").exists():
    assert time.monotonic() < deadline, "compose stub never started"
    time.sleep(0.1)
  proc.send_signal(signal.SIGINT)
  _, stderr = proc.communicate(timeout=30)
  assert proc.returncode == 3
  assert "kill --signal INT hpcperfstats_site_smoke_run" in rig.calls("podman")
  report_md = (rig.report_dirs()[0] / "report.md").read_text()
  assert report_md.startswith("# partial report")
  assert "WRAPPER-INTERRUPTED" in report_md, stderr


def test_keep_prunes_report_dirs_to_newest_n(rig: Rig) -> None:
  base = rig.root / "test_runs" / "site_smoke"
  base.mkdir(parents=True)
  for name in ("20200101T000000Z", "20200102T000000Z", "20200103T000000Z"):
    (base / name).mkdir()
  (base / "notes").mkdir()
  assert rig.run("--keep", "2").returncode == 0
  names = sorted(p.name for p in base.iterdir())
  assert names[0] == "20200103T000000Z"
  assert len(names) == 3 and "notes" in names


def test_deploy_skew_warning_when_deployed_commit_differs(rig: Rig) -> None:
  (rig.state / "report.md").write_text("# report\n")
  (rig.state / "report.json").write_text(
    '{\n  "meta": {\n    "deployed_commit": "deadbeef1234",\n'
    '    "seed": 1\n  }\n}\n'
  )
  result = rig.run()
  assert "WARN DEPLOY-SKEW" in result.stderr
  assert "deploy_skew=warn" in result.stdout
  assert "DEPLOY-SKEW" in (rig.report_dirs()[0] / "report.md").read_text()


def test_deploy_skew_ok_when_deployed_commit_is_head_prefix(rig: Rig) -> None:
  (rig.state / "report.json").write_text(
    f'{{\n  "meta": {{\n    "deployed_commit": "{HEAD[:12]}",\n  }}\n}}\n'
  )
  assert "deploy_skew=ok" in rig.run().stdout


def test_deploy_skew_unknown_names_the_container_reason(rig: Rig) -> None:
  """The wrapper printed "deployed not recorded", hiding why the container
  had no deployed commit (no staff session vs build.commit absent)."""
  (rig.state / "report.json").write_text(
    '{\n  "meta": {\n    "deployed_commit": null,\n  },\n'
    '  "findings": [\n    {\n      "id": "AUTH-OK",\n'
    '      "message": "other"\n    },\n    {\n'
    '      "id": "DEPLOY-SKEW",\n      "severity": "info",\n'
    '      "message": "deployed commit unknown (no staff session)",\n'
    '      "url": null\n    }\n  ]\n}\n'
  )
  result = rig.run()
  assert "deploy_skew=unknown" in result.stdout
  assert (
    f"INFO DEPLOY-SKEW unknown: checkout {HEAD}, deployed commit unknown "
    "(no staff session), profile full"
  ) in result.stderr
  assert "not recorded" not in result.stderr
  (rig.state / "report.json").write_text('{\n  "meta": {}\n}\n')
  assert "no DEPLOY-SKEW finding in report.json, profile full" in (
    rig.run().stderr
  )


@pytest.mark.parametrize("name", ["operator.key", "staff.key", ".hidden"])
def test_refuses_any_key_dir_file_besides_the_test_key(
  rig: Rig, name: str
) -> None:
  rig.write_key(name, OPERATOR_KEY + "\n")
  result = rig.run("--non-interactive", stdin="ignored\n")
  assert result.returncode == 3
  assert "HARNESS-KEY-DIR-EXTRA" in result.stderr
  assert not (rig.state / "compose_stdin").exists()
  assert OPERATOR_KEY not in result.stdout + result.stderr


def test_non_interactive_full_profile_never_sends_a_staff_key(
  rig: Rig,
) -> None:
  rig.write_key("nonstaff.key", "b" * 64 + "\n")
  result = rig.run(
    "--non-interactive", "--profile", "full", stdin=OPERATOR_KEY + "\n"
  )
  assert result.returncode == 0, result.stderr
  frames = (rig.state / "compose_stdin").read_text()
  assert frames.startswith("OPERATOR_KEY \nSESSIONID \n")
  assert f"TEST_KEY {'b' * 64}\n" in frames
  assert OPERATOR_KEY not in frames
  argv = rig.compose_argv()
  assert argv[argv.index("--profile", 4) + 1] == "non-staff"


def test_non_interactive_without_operator_key_runs_non_staff(rig: Rig) -> None:
  result = rig.run("--non-interactive", stdin="ignored\n")
  assert result.returncode == 0, result.stderr
  assert (rig.state / "compose_stdin").read_text().startswith("OPERATOR_KEY \n")
  argv = rig.compose_argv()
  assert argv[argv.index("--profile", 4) + 1] == "non-staff"


def test_part_tools_runs_non_interactive_non_staff_into_tools_smoke(
  rig: Rig,
) -> None:
  rig.write_key("nonstaff.key", "b" * 64 + "\n")
  (rig.state / "mint_out").write_text(f"{STAFF_KEY_ID} {STAFF_KEY}\n")
  result = rig.run("--part", "tools", "--keep", "5", stdin=OPERATOR_KEY + "\n")
  assert result.returncode == 0, result.stderr
  assert not _staff_key_calls(rig, "mint")
  frames = (rig.state / "compose_stdin").read_text()
  assert frames == f"OPERATOR_KEY \nSESSIONID \nTEST_KEY {'b' * 64}\nEND\n"
  argv = rig.compose_argv()
  assert argv[argv.index("--part") + 1] == "tools"
  assert argv[argv.index("--profile", 4) + 1] == "non-staff"
  assert "--non-interactive" in argv
  tools_root = rig.root / "test_runs" / "tools_smoke"
  (ts,) = [p.name for p in tools_root.iterdir()]
  assert not (rig.root / "test_runs" / "site_smoke").exists()
  env = (rig.state / "compose_env").read_text().splitlines()
  assert f"HPC_SITE_SMOKE_REPORTS_DIR={tools_root}" in env
  assert result.stdout.splitlines()[-1].startswith("tools-smoke: exit=0 ")
  assert result.stdout.splitlines()[-1].endswith(
    f" report=test_runs/tools_smoke/{ts}/report.json"
  )


def test_site_part_sends_no_part_flag_and_keeps_its_report_root(
  rig: Rig,
) -> None:
  result = rig.run()
  assert result.returncode == 0, result.stderr
  assert "--part" not in rig.compose_argv()
  env = (rig.state / "compose_env").read_text().splitlines()
  site_root = rig.root / "test_runs" / "site_smoke"
  assert f"HPC_SITE_SMOKE_REPORTS_DIR={site_root}" in env
  assert result.stdout.splitlines()[-1].startswith("site-smoke: exit=0 ")


@pytest.mark.parametrize(
  "args",
  [
    ("--part", "tools", "--mint-only"),
    ("--part", "tools", "--remint"),
    ("--part", "bogus"),
  ],
)
def test_part_tools_refuses_key_changes_and_bad_part(
  rig: Rig, args: tuple[str, ...]
) -> None:
  result = rig.run(*args, stdin="")
  assert result.returncode == 3
  assert "HARNESS-USAGE" in result.stderr
  assert not (rig.state / "compose_argv").exists()


def _staff_key_calls(rig: Rig, action: str) -> list[str]:
  """Return the recorded ``podman exec`` calls of one key subcommand.

  Args:
    rig (Rig): The rig.
    action (str): ``mint`` or ``revoke``.

  Returns:
    list[str]: Matching ``podman`` call lines.
  """
  return [
    c
    for c in rig.calls("podman")
    if c.startswith("exec ") and f"site_smoke_staff_key {action}" in c
  ]


def _tree_text(path: Path) -> str:
  """Return the concatenated text of every file under ``path``.

  Args:
    path (Path): Directory to read (missing reads as empty).

  Returns:
    str: File contents joined (undecodable bytes replaced).
  """
  if not path.exists():
    return ""
  return "".join(
    p.read_bytes().decode(errors="replace")
    for p in sorted(path.rglob("*"))
    if p.is_file() and not p.is_symlink()
  )


def test_non_interactive_mints_staff_key_and_sends_it_on_stdin_only(
  rig: Rig,
) -> None:
  rig.write_key("nonstaff.key", "b" * 64 + "\n")
  keys_before = sorted(p.name for p in rig.keys.iterdir())
  (rig.state / "mint_out").write_text(f"{STAFF_KEY_ID} {STAFF_KEY}\n")
  result = rig.run("--non-interactive", stdin="ignored\n")
  assert result.returncode == 0, result.stderr
  frames = (rig.state / "compose_stdin").read_text()
  assert frames == (
    f"OPERATOR_KEY {STAFF_KEY}\nSESSIONID \nTEST_KEY {'b' * 64}\nEND\n"
  )
  argv = rig.compose_argv()
  assert argv[argv.index("--profile", 4) + 1] == "full"
  assert "profile=full" in result.stdout
  [mint] = _staff_key_calls(rig, "mint")
  assert mint.startswith("exec p_web_1 ")
  assert mint.endswith(f"mint --ttl-seconds {7200 + 900}")
  assert _staff_key_calls(rig, "revoke") == [
    "exec p_web_1 /usr/local/bin/python3 hpcperfstats/site/manage.py "
    f"site_smoke_staff_key revoke --key-id {STAFF_KEY_ID}"
  ]
  recorded = (
    (rig.state / "compose_argv").read_text()
    + (rig.state / "compose_env").read_text()
    + (rig.state / "podman_calls").read_text()
    + result.stdout
    + result.stderr
    + _tree_text(rig.root / "test_runs")
    + _tree_text(rig.keys)
  )
  assert STAFF_KEY not in recorded
  assert sorted(p.name for p in rig.keys.iterdir()) == keys_before


@pytest.mark.parametrize(
  ("env", "code"),
  [
    ({"STUB_EXIT": "2"}, 2),
    ({"HPC_SITE_SMOKE_TIMEOUT_SEC": "2", "STUB_COMPOSE_SLEEP": "30"}, 3),
  ],
  ids=["checks-fail", "timeout"],
)
def test_non_interactive_revokes_the_staff_key_when_the_run_fails(
  rig: Rig, env: dict[str, str], code: int
) -> None:
  (rig.state / "mint_out").write_text(f"{STAFF_KEY_ID} {STAFF_KEY}\n")
  result = rig.run("--non-interactive", stdin="", **env)
  assert result.returncode == code, result.stderr
  [revoke] = _staff_key_calls(rig, "revoke")
  assert revoke.endswith(f"--key-id {STAFF_KEY_ID}")


def test_non_interactive_revokes_on_an_abnormal_exit(rig: Rig) -> None:
  """A set -e exit after the run (the minted test key cannot be stored)
  still revokes the staff key from the EXIT trap."""
  rig.write_key("nonstaff.key", "b" * 64 + "\n")
  (rig.state / "mint_out").write_text(f"{STAFF_KEY_ID} {STAFF_KEY}\n")
  (rig.state / "protocol").write_text("HPC-SMOKE minted-key " + "c" * 64 + "\n")
  rig.add_stub(
    "mktemp",
    'case "$*" in *.nonstaff.key.*) exit 1 ;; esac\nexec /usr/bin/mktemp "$@"\n',
  )
  result = rig.run("--non-interactive", stdin="")
  assert result.returncode != 0
  assert len(_staff_key_calls(rig, "revoke")) == 1


def test_sigterm_after_mint_revokes_the_staff_key(rig: Rig) -> None:
  """SIGTERM outside the container run still exits through cleanup."""
  (rig.state / "mint_out").write_text(f"{STAFF_KEY_ID} {STAFF_KEY}\n")
  proc = subprocess.Popen(
    [
      "bash",
      str(rig.root / "tests" / "run_site_smoke.sh"),
      "--non-interactive",
    ],
    cwd=rig.root,
    env={**rig.env, "STUB_CONTAINER_SLEEP": "2"},
    stdin=subprocess.DEVNULL,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    text=True,
  )
  deadline = time.monotonic() + 20
  while not (rig.state / "container_marker").exists():
    assert time.monotonic() < deadline, "wrapper never reached the run step"
    time.sleep(0.05)
  proc.send_signal(signal.SIGTERM)
  _, stderr = proc.communicate(timeout=30)
  assert proc.returncode == 143, stderr
  assert not (rig.state / "compose_stdin").exists()
  assert len(_staff_key_calls(rig, "revoke")) == 1, stderr


@pytest.mark.parametrize(
  ("mint_out", "mint_rc", "revokes"),
  [
    ("", "1", 0),
    ("Traceback: web is starting\n", "0", 0),
    (f"{STAFF_KEY_ID} {STAFF_KEY}\n", "1", 1),
  ],
  ids=["exec-fails", "bad-output", "key-printed-but-command-failed"],
)
def test_non_interactive_falls_back_to_non_staff_when_mint_fails(
  rig: Rig, mint_out: str, mint_rc: str, revokes: int
) -> None:
  (rig.state / "mint_out").write_text(mint_out)
  result = rig.run("--non-interactive", stdin="", STUB_MINT_RC=mint_rc)
  assert result.returncode == 0, result.stderr
  frames = (rig.state / "compose_stdin").read_text()
  assert frames.startswith("OPERATOR_KEY \n")
  argv = rig.compose_argv()
  assert argv[argv.index("--profile", 4) + 1] == "non-staff"
  report_md = (rig.report_dirs()[0] / "report.md").read_text()
  assert "INFO SITE-STAFF-KEY-UNAVAILABLE" in report_md
  assert len(_staff_key_calls(rig, "revoke")) == revokes
  assert STAFF_KEY not in result.stdout + result.stderr + report_md


def test_non_interactive_revoke_failure_warns_and_keeps_the_exit_code(
  rig: Rig,
) -> None:
  (rig.state / "mint_out").write_text(f"{STAFF_KEY_ID} {STAFF_KEY}\n")
  result = rig.run("--non-interactive", stdin="", STUB_REVOKE_RC="1")
  assert result.returncode == 0, result.stderr
  report_md = (rig.report_dirs()[0] / "report.md").read_text()
  assert f"SITE-STAFF-KEY-REVOKE-FAILED: staff key id={STAFF_KEY_ID[:12]}" in (
    report_md
  )
  assert len(_staff_key_calls(rig, "revoke")) == 1


@pytest.mark.parametrize(
  "args",
  [
    ("--profile", "non-staff"),
    ("--preflight",),
    ("--remint",),
  ],
)
def test_non_interactive_mints_no_staff_key_for_non_staff_runs(
  rig: Rig, args: tuple[str, ...]
) -> None:
  rig.write_key("nonstaff.key", "b" * 64 + "\n")
  (rig.state / "mint_out").write_text(f"{STAFF_KEY_ID} {STAFF_KEY}\n")
  rig.run("--non-interactive", *args, stdin="")
  assert not _staff_key_calls(rig, "mint")
  argv = rig.compose_argv()
  assert argv[argv.index("--profile", 4) + 1] == "non-staff"


def test_refuses_key_dir_with_wrong_mode(rig: Rig) -> None:
  rig.keys.mkdir(mode=0o755)
  rig.keys.chmod(0o755)
  result = rig.run()
  assert result.returncode == 3
  assert "HARNESS-KEY-DIR-MODE" in result.stderr
  assert not (rig.state / "compose_argv").exists()


def test_refuses_key_file_with_wrong_mode(rig: Rig) -> None:
  rig.write_key("nonstaff.key", "k\n", mode=0o644)
  result = rig.run()
  assert result.returncode == 3
  assert "HARNESS-KEY-DIR-MODE" in result.stderr


def test_creates_report_and_key_dirs_0700(rig: Rig) -> None:
  assert rig.run().returncode == 0
  report_dir = rig.report_dirs()[0]
  assert stat.S_IMODE(report_dir.stat().st_mode) == 0o700
  assert stat.S_IMODE(report_dir.parent.stat().st_mode) == 0o700
  assert stat.S_IMODE(rig.keys.stat().st_mode) == 0o700


def test_ca_file_is_copied_into_report_dir_and_passed_by_container_path(
  rig: Rig, tmp_path: Path
) -> None:
  ca = tmp_path / "ca.pem"
  ca.write_text("-----BEGIN CERTIFICATE-----\n")
  result = rig.run(
    "--project",
    "hpcperfstats-test",
    "--ca-file",
    str(ca),
    "--allow-foreign-host",
    "--no-oauth",
    "--base-url",
    "https://h.example",
    STUB_UID=str(os.getuid() or 1000),
  )
  assert result.returncode == 0, result.stderr
  report_dir = rig.report_dirs()[0]
  assert (report_dir / "ca-file.pem").read_text() == ca.read_text()
  argv = rig.compose_argv()
  assert argv[argv.index("--ca-file") + 1] == (
    f"/srv/site_smoke_reports/{report_dir.name}/ca-file.pem"
  )
  assert "--allow-foreign-host" in argv
  assert argv[argv.index("--base-url") + 1] == "https://h.example"


def test_missing_web_container_is_harness_error(rig: Rig) -> None:
  (rig.state / "ps").write_text("p_db_1 db\n")
  result = rig.run()
  assert result.returncode == 3
  assert "HARNESS-NO-WEB" in result.stderr


def test_bad_option_is_harness_usage_error(rig: Rig) -> None:
  result = rig.run("--tier", "huge")
  assert result.returncode == 3
  assert "HARNESS-USAGE" in result.stderr


def test_help_lists_public_flags_only(rig: Rig) -> None:
  result = rig.run("--help")
  assert result.returncode == 0
  for flag in ("--tier", "--profile", "--preflight", "--remint", "--keep"):
    assert flag in result.stdout
  for hidden in (
    "--project",
    "--ca-file",
    "--allow-foreign-host",
    "--no-oauth",
  ):
    assert hidden not in result.stdout


@pytest.mark.parametrize(
  "script",
  [
    "scripts/rebuild_frontend.sh",
    "scripts/rebuild_pipeline.sh",
    "scripts/rebuild_full_site.sh",
    "scripts/recreate_web_pipeline.sh",
  ],
)
def test_rebuild_scripts_print_smoke_command_last_without_running_it(
  script: str,
) -> None:
  """rebuild_frontend.sh keeps its site smoke hint as its last line.

  rebuild_pipeline.sh and rebuild_full_site.sh run the deploy smoke instead
  (the deploy suite calls run_site_smoke.sh itself), and
  recreate_web_pipeline.sh only names run_deploy_smoke.sh in its last line.
  """
  text = (WRAPPER.parents[1] / script).read_text()
  if script == "scripts/rebuild_frontend.sh":
    line = (
      '  echo "Then smoke-test the deployed site (root): '
      'tests/run_site_smoke.sh --tier smoke"\n}\n'
    )
    assert text.count(line) == 1
    assert text.count("run_site_smoke.sh") == 1
    return
  assert "run_site_smoke.sh" not in text
  if script == "scripts/recreate_web_pipeline.sh":
    line = (
      '  echo "Then run the deploy smoke (root): '
      'tests/run_deploy_smoke.sh"\n}\n'
    )
    assert text.count(line) == 1
    assert text.count("run_deploy_smoke.sh") == 1
    return
  assert 'DEPLOY_SMOKE="${REPO_ROOT}/tests/run_deploy_smoke.sh"' in text
  assert "  deploy_smoke_run_t0\n}\n" in text


@pytest.mark.parametrize("link", ["test_runs", "test_runs/site_smoke"])
def test_refuses_a_symlinked_report_root(
  rig: Rig, tmp_path: Path, link: str
) -> None:
  elsewhere = tmp_path / "elsewhere"
  elsewhere.mkdir()
  target = rig.root / link
  target.parent.mkdir(parents=True, exist_ok=True)
  target.symlink_to(elsewhere)
  result = rig.run()
  assert result.returncode == 3
  assert "HARNESS-REPORT-DIR" in result.stderr and "symlink" in result.stderr
  assert not (rig.state / "compose_stdin").exists()
  assert list(elsewhere.iterdir()) == []


def test_abnormal_exit_removes_the_still_running_container(rig: Rig) -> None:
  """A set -e exit mid-run (the key file cannot be written) must not orphan
  the container: cleanup removes it by name."""
  rig.write_key("nonstaff.key", "b" * 64 + "\n")
  (rig.state / "protocol").write_text("HPC-SMOKE minted-key " + "c" * 64 + "\n")
  rig.add_stub(
    "mktemp",
    'case "$*" in *.nonstaff.key.*) exit 1 ;; esac\nexec /usr/bin/mktemp "$@"\n',
  )
  result = rig.run()
  assert result.returncode != 0
  assert any(
    c.startswith("rm -f ") and c.endswith("_site_smoke_run")
    for c in rig.calls("podman")
  )


def run_on_tty(rig: Rig, *args: str, typed: str) -> subprocess.CompletedProcess:
  """Run the wrapper with a pseudo-terminal on stdin and type ``typed``.

  Args:
    rig (Rig): The rig.
    *args (str): Wrapper arguments.
    typed (str): Text typed on the terminal (secrets end in a newline).

  Returns:
    subprocess.CompletedProcess: Finished process (text mode).
  """
  master, slave = pty.openpty()
  try:
    proc = subprocess.Popen(
      ["bash", str(rig.root / "tests" / "run_site_smoke.sh"), *args],
      cwd=rig.root,
      env=rig.env,
      stdin=slave,
      stdout=subprocess.PIPE,
      stderr=subprocess.PIPE,
      text=True,
    )
    os.close(slave)
    slave = -1
    os.write(master, typed.encode())
    out, err = proc.communicate(timeout=60)
  finally:
    if slave >= 0:
      os.close(slave)
    os.close(master)
  return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)


def test_mint_only_without_terminal_warns_once_and_exits_nonzero(
  rig: Rig,
) -> None:
  result = rig.run("--mint-only")
  assert result.returncode == 1
  assert result.stderr.count("WARN") == 1
  assert "MINT-NO-TTY" in result.stderr
  assert "tests/run_site_smoke.sh --mint-only" in result.stderr
  assert not rig.calls("podman") and not rig.calls("flock")
  assert not rig.keys.exists()


@pytest.mark.parametrize("other", ["--non-interactive", "--preflight"])
def test_mint_only_refuses_conflicting_flags(rig: Rig, other: str) -> None:
  result = rig.run("--mint-only", other)
  assert result.returncode == 3
  assert "HARNESS-USAGE" in result.stderr
  assert not (rig.state / "compose_argv").exists()


def test_mint_only_reads_operator_key_on_tty_and_stores_only_nonstaff_key(
  rig: Rig,
) -> None:
  minted = "d" * 64
  (rig.state / "protocol").write_text(f"HPC-SMOKE minted-key {minted}\n")
  result = run_on_tty(rig, "--mint-only", typed=OPERATOR_KEY + "\n")
  assert result.returncode == 0, result.stderr
  assert "Operator API key" in result.stderr
  assert "sessionid" not in result.stderr
  frames = (rig.state / "compose_stdin").read_text()
  assert frames == f"OPERATOR_KEY {OPERATOR_KEY}\nSESSIONID \nTEST_KEY \nEND\n"
  argv = rig.compose_argv()
  assert "--mint-only" in argv
  assert argv[argv.index("--profile", 4) + 1] == "non-staff"
  assert [p.name for p in rig.keys.iterdir()] == ["nonstaff.key"]
  key_file = rig.keys / "nonstaff.key"
  assert key_file.read_text() == minted + "\n"
  assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
  assert (
    OPERATOR_KEY not in key_file.read_text() + result.stdout + result.stderr
  )


def test_mint_only_without_a_stored_key_afterwards_is_harness_error(
  rig: Rig,
) -> None:
  result = run_on_tty(rig, "--mint-only", typed=OPERATOR_KEY + "\n")
  assert result.returncode == 3
  assert "HARNESS-MINT-NO-KEY" in result.stderr
  assert "site-smoke: exit=3 " in result.stdout


def test_mint_only_cli_stops_after_auth_bootstrap(
  tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
  import io

  from site_smoke import cli

  calls = install_fake_stack(monkeypatch, minted_key="9" * 64)
  out = io.StringIO()
  code = cli.main(
    [
      "--base-url",
      "https://stats.example",
      "--report-dir",
      str(tmp_path / "20261130T150000Z"),
      "--profile",
      "full",
      "--mint-only",
    ],
    stdin=io.StringIO(f"OPERATOR_KEY {OPERATOR_KEY}\nEND\n"),
    stdout=out,
    stderr=io.StringIO(),
  )
  assert calls == ["run_preflight", "bootstrap", "close"]
  assert code == 0
  lines = out.getvalue().splitlines()
  assert lines[0] == "HPC-SMOKE minted-key " + "9" * 64
  assert lines[-1] == "HPC-SMOKE exit 0"
  args = cli.build_parser().parse_args(
    ["--base-url", "https://h", "--report-dir", "/r", "--mint-only"]
  )
  assert cli.build_config(args).profile == "non-staff"


def _mint_only_ctx(tmp_path: Path):
  """Return ``(FakeSite, ctx)`` for a ``--mint-only`` run with no stored key.

  Args:
    tmp_path (Path): pytest temporary directory.

  Returns:
    tuple: The fake site and a non-staff ``mint_only`` run context.
  """
  from hpcperfstats.tests.test_site_smoke_auth import site_ctx

  return site_ctx(tmp_path, profile="non-staff", mint_only=True)


def test_mint_only_mints_a_nonstaff_key_without_a_staff_session(
  tmp_path: Path,
) -> None:
  from site_smoke import auth

  site, ctx = _mint_only_ctx(tmp_path)
  auth.bootstrap(ctx)
  assert ctx.minted_key and site.keys[ctx.minted_key]["is_staff"] is False
  assert "operator" not in ctx.clients


def test_mint_only_rotates_an_active_nonstaff_key_with_no_stored_file(
  tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
  from site_smoke import auth

  site, ctx = _mint_only_ctx(tmp_path)
  site.add_key("c" * 64)
  monkeypatch.setattr(auth, "count_active_nonstaff_keys", lambda u: 1)
  auth.bootstrap(ctx)
  assert site.keys["c" * 64]["active"] is False
  assert site.keys[ctx.minted_key] == {
    "username": "operator1",
    "is_staff": False,
    "active": True,
  }
  assert "rotated the non-staff test key (--mint-only)" in ctx.side_effects
  assert not [f for f in ctx.findings if f.id == "AUTH-REMINT-VERIFY"]


def test_mint_only_refuses_to_rotate_more_than_one_active_nonstaff_key(
  tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
  from site_smoke import auth
  from site_smoke.finding import HarnessError

  site, ctx = _mint_only_ctx(tmp_path)
  site.add_key("c" * 64)
  site.add_key("e" * 64)
  monkeypatch.setattr(
    auth, "count_active_nonstaff_keys", lambda u: len(site.active_keys(False))
  )
  with pytest.raises(HarnessError) as err:
    auth.bootstrap(ctx)
  assert err.value.finding_id == "AUTH-REMINT-REFUSED"
  assert "re-run --mint-only" in err.value.message
  assert ctx.minted_key is None
  assert site.keys["c" * 64]["active"] and site.keys["e" * 64]["active"]
