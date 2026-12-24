"""Deploy smoke wiring of rebuild_pipeline.sh and rebuild_full_site.sh.

Both rebuild scripts run end to end in a temp checkout with fake tools first
on ``PATH`` (``podman``, ``podman-compose``, ``systemd-run``, ``journalctl``,
``systemctl``, ``id``, ``sleep``). The checkout holds the real
``tests/run_deploy_smoke.sh`` and its ``tests/lib/``, so ``--pre-deploy`` and ``--print-deploy-id``
run for real against the fake podman, plus a fake ``tests/run_site_smoke.sh``
that records ``--mint-only`` and stores a key. ``systemd-run`` never starts
anything: it records its argv and session and exits with a chosen status.
Every fake appends one line per call to ``FAKE_LOG`` so tests can check
order. The full-site checkout reuses the db-guard harness of
``test_rebuild_full_site_db_guards.py``.

Attributes:
  REPO (Path): Git checkout root.
  STARTED (int): Pipeline StartedAt (unix) the fake podman reports.
  IMAGE (str): Pipeline image ID the fake podman reports.
  DEPLOY_ID (str): Deploy id run_deploy_smoke.sh derives from both.
  UNIT (str): T0 unit name the rebuild must start.
  FINGERPRINT (str): Frontend fingerprint the fake compose reports.
  _PODMAN_FRONT (str): Python fake podman for the deploy smoke's identity
    calls; it hands every other call to ``STUB_PODMAN_BASE``.
  _PIPELINE_PODMAN (str): Base fake podman for rebuild_pipeline.sh.
  _PIPELINE_COMPOSE (str): Fake podman-compose for rebuild_pipeline.sh.
  _SYSTEMD_RUN (str): Python fake systemd-run.
  _JOURNALCTL (str): Python fake journalctl that follows until killed.
  _SH_STUBS (dict[str, str]): Other fake tools (``/bin/bash`` bodies).
  _SITE_STUB (str): Fake tests/run_site_smoke.sh.
  SCRIPTS (pytest.MarkDecorator): Parametrizes a test over both scripts.
"""

from __future__ import annotations

import json
import os
import pty
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hpcperfstats.tests import test_rebuild_full_site_db_guards as guards

REPO = Path(__file__).resolve().parents[2]
STARTED = 1_796_040_000
IMAGE = "0123456789ab" + "e" * 52
DEPLOY_ID = (
  datetime.fromtimestamp(STARTED, UTC).strftime("%Y%m%dT%H%M%SZ")
  + "-"
  + IMAGE[:12]
)
UNIT = f"hpcperfstats-deploy-smoke-{DEPLOY_ID}-t0"
FINGERPRINT = "f" * 64

_PODMAN_FRONT = r"""
import os, sys
args = sys.argv[1:]
if args[:1] == ["ps"] and any("com.docker.compose.project" in a for a in args):
  with open(os.environ["FAKE_LOG"], "a") as fh:
    fh.write("podman ps deploy-identity\n")
  if not os.environ.get("STUB_NO_PIPELINE"):
    print("hpcperfstats_pipeline_1 pipeline")
  sys.exit(0)
if args[:2] == ["inspect", "-f"]:
  print(os.environ["STUB_STARTED"], os.environ["STUB_IMAGE"])
  sys.exit(0)
base = os.environ["STUB_PODMAN_BASE"]
os.execv(base, [base, *args])
"""

_PIPELINE_PODMAN = r"""#!/bin/bash
echo "podman $*" >>"$FAKE_LOG"
case $1 in
  inspect)
    case "$*" in
      *State.Health*) echo healthy ;;
      *) echo false ;;
    esac ;;
  cp)
    src=${*: -2:1}
    dst=${*: -1}
    case $src in
      *_last_exit.json)
        [ -z "${FAKE_CP_FAIL:-}" ] || exit 125
        echo "{\"src\": \"${src#*:}\"}" >"$dst"
        exit 0 ;;
    esac
    case $dst in
      *:*) ;;
      *) tar -C "$STUB_FRONTEND" -cf "$dst" . ;;
    esac ;;
  container)
    [ "$*" = "container exists hpcperfstats_pipeline_1" ] || exit 1 ;;
  exec)
    case "$*" in
      *get_archive_dir_path*) echo /hpcperfstats/archive ;;
      *"stat -c %d /var/lib/rabbitmq"*) echo 64768 ;;
      *"df -P -k /var/lib/rabbitmq"*)
        printf 'Filesystem 1024-blocks\n/dev/sda1 1000000\n' ;;
      *hpcperfstats.dbload.lib.rabbitmq_disk_limit*) echo 123456789 ;;
    esac ;;
  logs)
    [ -z "${FAKE_LOGS_FAIL:-}" ] || exit 125
    echo "2026-12-16T20:00:00Z update_metrics exit reason=db_unavailable" ;;
esac
exit 0
"""

_PIPELINE_COMPOSE = r"""#!/bin/bash
echo "compose $*" >>"$FAKE_LOG"
case " $* " in
  *" config --services "*) printf 'web\npipeline\nproxy\n' ;;
  *sha256sum*) echo "$STUB_FP" ;;
  *curl*) echo 200 ;;
esac
exit 0
"""

_SYSTEMD_RUN = r"""
import json, os, signal, sys, time
S = os.environ["STUB_STATE"]
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as fh:
  fh.write("systemd-run " + " ".join(args) + "\n")
with open(os.path.join(S, "systemd_run.json"), "w") as fh:
  json.dump(
    {"argv": args, "sid": os.getsid(0), "parent_sid": os.getsid(os.getppid())},
    fh,
  )
# A real T0 runs for minutes; let the follower start before "finishing".
deadline = time.monotonic() + 10
started = os.path.join(S, "journalctl_started")
while not os.path.exists(started) and time.monotonic() < deadline:
  time.sleep(0.02)
sig = os.environ.get("STUB_INTERRUPT")
if sig:
  os.killpg(os.getpgid(os.getppid()), getattr(signal, sig))
  time.sleep(1.5)
  open(os.path.join(S, "systemd_run_finished"), "w").close()
sys.exit(int(os.environ.get("STUB_SYSTEMD_RUN_RC", "0")))
"""

_JOURNALCTL = r"""
import os, signal, sys, time
S = os.environ["STUB_STATE"]
with open(os.environ["FAKE_LOG"], "a") as fh:
  fh.write("journalctl " + " ".join(sys.argv[1:]) + "\n")
def stop(signum, frame):
  open(os.path.join(S, "journalctl_killed"), "w").close()
  sys.exit(0)
signal.signal(signal.SIGTERM, stop)
print("journal: run_deploy_smoke: waiting for T0", flush=True)
open(os.path.join(S, "journalctl_started"), "w").close()
time.sleep(30)
"""

_SH_STUBS = {
  "id": 'echo "${STUB_UID:-0}"\n',
  "sleep": "exit 0\n",
  "systemctl": 'echo "systemctl $*" >>"$FAKE_LOG"\nexit 0\n',
}

_SITE_STUB = r"""#!/bin/bash
echo "site $*" >>"$FAKE_LOG"
if [ "$1" = --mint-only ]; then
  mkdir -p "$HPC_SITE_SMOKE_KEY_DIR"
  echo k >"$HPC_SITE_SMOKE_KEY_DIR/nonstaff.key"
fi
exit 0
"""


@dataclass
class Rebuild:
  """One temp checkout for one rebuild script, with its fake tools.

  Attributes:
    name (str): ``pipeline`` or ``full``.
    root (Path): Temp checkout.
    state (Path): Fake tool state dir (``STUB_STATE``).
    log (Path): Call log (``FAKE_LOG``).
    keys (Path): Non-staff key dir (``HPC_SITE_SMOKE_KEY_DIR``).
    env (dict[str, str]): Base environment.
    site (guards.Site | None): Full-site db-guard harness, None for pipeline.
  """

  name: str
  root: Path
  state: Path
  log: Path
  keys: Path
  env: dict[str, str]
  site: guards.Site | None = None

  @property
  def script(self) -> Path:
    """Return the rebuild script under test.

    Returns:
      Path: ``scripts/rebuild_pipeline.sh`` or ``scripts/rebuild_full_site.sh``.
    """
    full = self.name == "full"
    base = "rebuild_full_site.sh" if full else "rebuild_pipeline.sh"
    return self.root / "scripts" / base

  def run(
    self,
    *args: str,
    tty: bool = False,
    new_session: bool = False,
    **env: str,
  ) -> tuple[int, str, list[str]]:
    """Run the rebuild script.

    Args:
      *args (str): Script options.
      tty (bool): Give the script a pty as stdin (devnull otherwise).
      new_session (bool): Start it in its own session and process group,
        so a test may signal that group.
      **env (str): Extra environment variables.

    Returns:
      tuple[int, str, list[str]]: Exit status, stdout + stderr, call log.
    """
    master = slave = None
    if tty:
      master, slave = pty.openpty()
    try:
      proc = subprocess.run(
        ["bash", str(self.script), *args],
        stdin=subprocess.DEVNULL if slave is None else slave,
        capture_output=True,
        text=True,
        env={**self.env, **env},
        cwd=self.root,
        timeout=120,
        check=False,
        start_new_session=new_session,
      )
    finally:
      for fd in (master, slave):
        if fd is not None:
          os.close(fd)
    log = self.log.read_text().splitlines() if self.log.exists() else []
    return proc.returncode, proc.stdout + proc.stderr, log


def _write(path: Path, body: str) -> None:
  path.write_text(body)
  path.chmod(0o755)


def _py_stub(body: str) -> str:
  return f"#!{sys.executable}\n{body}"


def _common_checkout(tmp_path: Path, root: Path, bindir: Path) -> Rebuild:
  """Add the deploy smoke scripts and the shared fake tools to a checkout.

  Args:
    tmp_path (Path): Test temp dir.
    root (Path): Checkout root (scripts/ already populated).
    bindir (Path): Fake tool dir (first on PATH).

  Returns:
    Rebuild: Harness with the shared environment; ``name`` is filled in by
    the caller.
  """
  (root / "tests").mkdir(exist_ok=True)
  shutil.copy(REPO / "tests" / "run_deploy_smoke.sh", root / "tests")
  (root / "tests" / "run_deploy_smoke.sh").chmod(0o755)
  shutil.copytree(REPO / "tests" / "lib", root / "tests" / "lib")
  _write(root / "tests" / "run_site_smoke.sh", _SITE_STUB)
  _write(bindir / "systemd-run", _py_stub(_SYSTEMD_RUN))
  _write(bindir / "journalctl", _py_stub(_JOURNALCTL))
  for name, body in _SH_STUBS.items():
    _write(bindir / name, "#!/bin/bash\n" + body)
  state = tmp_path / "stub_state"
  state.mkdir(exist_ok=True)
  log = tmp_path / "calls.log"
  keys = tmp_path / "keys"
  env = {
    "PATH": f"{bindir}:/usr/bin:/bin",
    "USER": os.environ.get("USER", "tester"),
    "HOME": str(tmp_path),
    "TMPDIR": str(tmp_path),
    "HPCPERFSTATS_COMPOSE_PROJECT": "hpcperfstats",
    "HPCPERFSTATS_GIT_COMMIT": "test",
    "HPC_SITE_SMOKE_KEY_DIR": str(keys),
    "FAKE_LOG": str(log),
    "STUB_STATE": str(state),
    "STUB_STARTED": str(STARTED),
    "STUB_IMAGE": IMAGE,
  }
  return Rebuild("", root, state, log, keys, env)


def _pipeline_checkout(tmp_path: Path) -> Rebuild:
  root = tmp_path / "checkout"
  (root / "scripts").mkdir(parents=True)
  shutil.copy(REPO / "scripts" / "rebuild_pipeline.sh", root / "scripts")
  shutil.copytree(REPO / "scripts" / "lib", root / "scripts" / "lib")
  (root / "services-conf" / "rabbitmq_site").mkdir(parents=True)
  (root / "services-conf" / "pipeline_web.Dockerfile").write_text("FROM x\n")
  (root / "docker-compose.yaml").write_text("name: hpcperfstats\n")
  frontend = tmp_path / "frontend"
  for rel in ("machine/index.html", "pub/index.html"):
    (frontend / rel).parent.mkdir(parents=True, exist_ok=True)
    (frontend / rel).write_text("spa\n")
  bindir = tmp_path / "bin"
  bindir.mkdir()
  _write(bindir / "podman-base", _PIPELINE_PODMAN)
  _write(bindir / "podman", _py_stub(_PODMAN_FRONT))
  _write(bindir / "podman-compose", _PIPELINE_COMPOSE)
  rb = _common_checkout(tmp_path, root, bindir)
  rb.name = "pipeline"
  rb.env |= {
    "STUB_PODMAN_BASE": str(bindir / "podman-base"),
    "STUB_FRONTEND": str(frontend),
    "STUB_FP": FINGERPRINT,
  }
  return rb


def _full_site_checkout(tmp_path: Path) -> Rebuild:
  """Build the db-guard full-site harness, then add the deploy smoke.

  Args:
    tmp_path (Path): Test temp dir.

  Returns:
    Rebuild: Harness whose ``site`` is the legacy PG15 db-guard site.
  """
  root = tmp_path / "checkout"
  (root / "scripts").mkdir(parents=True)
  shutil.copy(REPO / "scripts" / "rebuild_full_site.sh", root / "scripts")
  shutil.copytree(REPO / "scripts" / "lib", root / "scripts" / "lib")
  (root / "services-conf" / "rabbitmq_site").mkdir(parents=True)
  (root / "docker-compose.defaults.yaml").write_text("services: {}\n")
  bindir = tmp_path / "bin"
  bindir.mkdir()
  (bindir / "python3").symlink_to(sys.executable)
  for name, body in (
    ("podman-base", guards.FAKE_PODMAN),
    ("podman-compose", guards.FAKE_COMPOSE),
    ("flock", guards.FAKE_FLOCK),
  ):
    _write(bindir / name, body)
  _write(bindir / "podman", _py_stub(_PODMAN_FRONT))
  gstate = tmp_path / "state"
  for sub in ("running", "mounts", "voldev"):
    (gstate / sub).mkdir(parents=True)
  pg15 = tmp_path / "db" / "pg15"
  pg18 = tmp_path / "db" / "pg18"
  pg15.mkdir(parents=True)
  pg18.mkdir(parents=True)
  rb = _common_checkout(tmp_path, root, bindir)
  rb.name = "full"
  rb.env |= {
    "STUB_PODMAN_BASE": str(bindir / "podman-base"),
    "HPCPERFSTATS_STACK_VERIFY_WAIT_TIMEOUT": "4",
    "FAKE_STATE": str(gstate),
    "FAKE_CONFIG": str(root / "merged.yaml"),
    "FAKE_SERVICES": guards.ALL_SERVICES,
  }
  site = guards.Site(root, bindir, gstate, rb.log, pg15, pg18, rb.env)
  for svc in ("web", "pipeline", "proxy", "db", "rabbitmq", "valkey"):
    site.set_running(f"{guards.PROJECT}_{svc}_1")
  guards._legacy_site(site)
  rb.site = site
  return rb


@pytest.fixture(params=["pipeline", "full"])
def rebuild(request: pytest.FixtureRequest, tmp_path: Path) -> Rebuild:
  """Return a checkout for ``rebuild_pipeline.sh`` or ``rebuild_full_site.sh``.

  Args:
    request (pytest.FixtureRequest): Carries the script name param.
    tmp_path (Path): Test temp dir.

  Returns:
    Rebuild: Ready-to-run harness.
  """
  if request.param == "pipeline":
    return _pipeline_checkout(tmp_path)
  return _full_site_checkout(tmp_path)


def _first(log: list[str], needle: str) -> int:
  hits = [i for i, line in enumerate(log) if needle in line]
  assert hits, (needle, log)
  return hits[0]


def _last(log: list[str], needle: str) -> int:
  hits = [i for i, line in enumerate(log) if needle in line]
  assert hits, (needle, log)
  return hits[-1]


def _smoke_calls(log: list[str]) -> list[str]:
  words = ("systemctl", "systemd-run", "journalctl", "site ", "deploy-identity")
  return [line for line in log if line.startswith(words)]


def _systemd_run(rb: Rebuild) -> dict:
  return json.loads((rb.state / "systemd_run.json").read_text())


def _t0_argv(rb: Rebuild) -> list[str]:
  return [
    "--wait",
    "--collect",
    "-p",
    "User=root",
    "--setenv=HOME=/root",
    f"--setenv=PATH={rb.env['PATH']}",
    f"--unit={UNIT}",
    str(rb.root / "tests" / "run_deploy_smoke.sh"),
    "--from-rebuild",
    "--deploy-id",
    DEPLOY_ID,
  ]


def test_rebuild_deploy_smoke_default_run_pre_deploys_then_follows_t0(
  rebuild: Rebuild,
) -> None:
  """--pre-deploy runs before the build; the t0 unit starts after up/checks."""
  rc, out, log = rebuild.run()
  assert rc == 0, out
  pre = _first(log, "systemctl list-units")
  build = _first(log, "podman build")
  assert pre < build
  # With no stored key and no terminal it warns once and mints nothing.
  assert "no stored non-staff test key and no TTY" in out
  assert not any(line.startswith("site ") for line in log)
  run = _first(log, "systemd-run ")
  if rebuild.name == "pipeline":
    # After the web wait and the post-rebuild SPA shell checks.
    assert _last(log, "compose --project-name hpcperfstats up -d") < run
    assert _last(log, "compose --project-name hpcperfstats exec") < run
  else:
    assert _last(log, " up -d --no-build") < run
    assert out.index("=== Stack summary") < out.index(UNIT)
  assert _first(log, "deploy-identity") < run
  rec = _systemd_run(rebuild)
  assert rec["argv"] == _t0_argv(rebuild)
  # systemd-run runs in its own session, so a terminal's Ctrl-C or hangup
  # never reaches it or the unit.
  assert rec["sid"] != rec["parent_sid"]
  assert f"journalctl -fu {UNIT}" in log
  assert (rebuild.state / "journalctl_killed").exists()
  assert "journal: run_deploy_smoke: waiting for T0" in out
  assert "Deploy smoke T0 finished (systemd-run exit 0" in out
  assert f"tests/run_deploy_smoke.sh --status --deploy-id {DEPLOY_ID}" in out
  assert f"test_runs/deploy_smoke/{DEPLOY_ID}/suite.md" in out
  assert "WARN: deploy smoke" not in out


def test_rebuild_deploy_smoke_missing_key_on_tty_mints_before_build(
  rebuild: Rebuild,
) -> None:
  rc, out, log = rebuild.run(tty=True)
  assert rc == 0, out
  mint = _first(log, "site --mint-only")
  assert mint < _first(log, "podman build")
  assert (rebuild.keys / "nonstaff.key").exists()
  assert "no TTY" not in out


def test_rebuild_deploy_smoke_stored_key_is_reused(rebuild: Rebuild) -> None:
  rebuild.keys.mkdir()
  (rebuild.keys / "nonstaff.key").write_text("k\n")
  rc, out, log = rebuild.run(tty=True)
  assert rc == 0, out
  assert "non-staff test key present" in out
  assert not any(line.startswith("site ") for line in log)


@pytest.mark.parametrize("flag", ["--no-tests", "--build-only", "--no-start"])
def test_rebuild_deploy_smoke_flags_run_neither_step(
  rebuild: Rebuild, flag: str
) -> None:
  rc, out, log = rebuild.run(flag, tty=True)
  assert rc == 0, out
  assert _smoke_calls(log) == []
  assert not (rebuild.keys / "nonstaff.key").exists()
  assert "WARN: deploy smoke" not in out
  if flag == "--no-tests":
    assert "Run it later (root): tests/run_deploy_smoke.sh" in out


def test_rebuild_deploy_smoke_dry_run_prints_both_commands(
  rebuild: Rebuild,
) -> None:
  rc, out, log = rebuild.run("--dry-run")
  assert rc == 0, out
  assert _smoke_calls(log) == []
  smoke = rebuild.root / "tests" / "run_deploy_smoke.sh"
  pre = out.index(f"[dry-run] {smoke} --pre-deploy\n")
  ident = out.index(f"[dry-run] {smoke} --print-deploy-id\n")
  t0 = (
    "[dry-run] systemd-run --wait --collect -p User=root "
    f"--setenv=HOME=/root --setenv=PATH={rebuild.env['PATH']} "
    "--unit=hpcperfstats-deploy-smoke-<deploy_id>-t0 "
    f"{smoke} --from-rebuild --deploy-id <deploy_id>\n"
  )
  assert pre < ident < out.index(t0)


def test_rebuild_deploy_smoke_not_root_warns_once_and_skips(
  rebuild: Rebuild,
) -> None:
  rc, out, log = rebuild.run(STUB_UID="1000")
  assert rc == 0, out
  assert out.count("WARN: deploy smoke skipped: not root") == 1
  assert out.count("WARN") == 1, out
  assert _smoke_calls(log) == []


def test_rebuild_sets_the_broker_disk_limit_before_the_smoke(
  rebuild: Rebuild,
) -> None:
  rc, out, log = rebuild.run()
  assert rc == 0, out
  conf = rebuild.root / "services-conf" / "rabbitmq_site" / "disk_limit.conf"
  assert conf.read_text() == "disk_free_limit.absolute = 123456789\n"
  live = _first(log, "rabbitmqctl set_disk_free_limit 123456789")
  assert live < _first(log, "systemd-run ")


def test_rebuild_deploy_smoke_missing_script_warns_once_and_skips(
  rebuild: Rebuild,
) -> None:
  (rebuild.root / "tests" / "run_deploy_smoke.sh").unlink()
  rc, out, log = rebuild.run()
  assert rc == 0, out
  assert out.count("WARN: deploy smoke skipped:") == 1
  assert "run_deploy_smoke.sh is missing or not executable" in out
  assert _smoke_calls(log) == []


def test_rebuild_deploy_smoke_failing_smoke_keeps_rebuild_status(
  rebuild: Rebuild,
) -> None:
  rc, out, _ = rebuild.run(STUB_SYSTEMD_RUN_RC="2")
  assert rc == 0, out
  assert "Deploy smoke T0 finished (systemd-run exit 2" in out


def test_rebuild_deploy_smoke_without_deploy_id_warns_and_skips_t0(
  rebuild: Rebuild,
) -> None:
  rc, out, log = rebuild.run(STUB_NO_PIPELINE="1")
  assert rc == 0, out
  assert "gave no deploy id" in out
  assert not any(line.startswith("systemd-run") for line in log)


@pytest.mark.parametrize("sig", ["SIGINT", "SIGHUP"])
def test_rebuild_deploy_smoke_interrupt_stops_only_the_display(
  rebuild: Rebuild, sig: str
) -> None:
  """The signal hits the rebuild's process group, as Ctrl-C or a hangup do."""
  t0 = time.monotonic()
  rc, out, _ = rebuild.run(new_session=True, STUB_INTERRUPT=sig)
  assert rc == 0, out
  assert f"Stopped following {UNIT}; the unit keeps running" in out
  assert f"--status --deploy-id {DEPLOY_ID}" in out
  assert "Deploy smoke T0 finished" not in out
  # systemd-run outlived the signal (its own session) and exited by itself.
  assert (rebuild.state / "systemd_run_finished").exists()
  assert time.monotonic() - t0 < 60


def test_rebuild_full_site_failed_up_verify_runs_no_t0(tmp_path: Path) -> None:
  rb = _full_site_checkout(tmp_path)
  (rb.site.state / "running" / f"{guards.PROJECT}_web_1").unlink()
  rc, out, log = rb.run()
  assert rc == 1, out
  assert "required service container missing: web" in out
  assert _first(log, "systemctl list-units") < _first(log, "podman build")
  assert not any(line.startswith(("systemd-run", "journalctl")) for line in log)


DAEMONS = ("sync_timedb", "listend", "update_metrics")
STAGE = Path("test_runs") / "previous_pipeline_capture"


def test_rebuild_moves_previous_pipeline_evidence_into_deploy_dir(
  rebuild: Rebuild,
) -> None:
  """The saved old-pipeline log and last-exit records land in the deploy dir
  before T0 starts, so the digest lists them (hpcperfstats01 2026-12-16)."""
  rc, out, log = rebuild.run()
  assert rc == 0, out
  deploy = rebuild.root / "test_runs" / "deploy_smoke" / DEPLOY_ID
  assert "db_unavailable" in (deploy / "pipeline_previous.log").read_text()
  for daemon in DAEMONS:
    record = json.loads(
      (deploy / "previous_last_exit" / f"{daemon}.json").read_text()
    )
    assert record == {"src": f"/hpcperfstats/archive/.{daemon}_last_exit.json"}
  assert oct(deploy.stat().st_mode & 0o777) == "0o700"
  assert not (rebuild.root / STAGE).exists()
  assert _first(log, "podman logs --timestamps") < _first(log, "systemd-run ")
  assert f"{rebuild.script.name}: previous pipeline evidence in " in out
  assert "WARN: podman" not in out and "WARN: archive_dir" not in out, out


def test_rebuild_pipeline_saves_evidence_after_stop_before_recreate(
  tmp_path: Path,
) -> None:
  """archive_dir is read before supervisorctl shutdown; logs and cp run on
  the stopped pipeline, before its container is removed and recreated."""
  rb = _pipeline_checkout(tmp_path)
  rc, out, log = rb.run()
  assert rc == 0, out
  name = "hpcperfstats_pipeline_1"
  shutdown = _first(
    log, f"podman inspect --format {{{{.State.Running}}}} {name}"
  )
  assert _first(log, "get_archive_dir_path") < shutdown
  stop = _first(log, " stop -t 480 pipeline")
  logs = _first(log, f"podman logs --timestamps --since 30m {name}")
  copies = [
    _first(log, f"podman cp {name}:/hpcperfstats/archive/.{d}_last_exit.json")
    for d in DAEMONS
  ]
  remove = _first(log, f"podman rm -f --depend {name}")
  assert stop < logs < min(copies) and max(copies) < remove
  assert remove < _last(log, "up -d web proxy pipeline")


@pytest.mark.parametrize("script", ["pipeline", "full"])
def test_rebuild_failed_previous_pipeline_capture_only_warns(
  tmp_path: Path, script: str
) -> None:
  rb = (_pipeline_checkout if script == "pipeline" else _full_site_checkout)(
    tmp_path
  )
  rc, out, log = rb.run(FAKE_LOGS_FAIL="1", FAKE_CP_FAIL="1")
  assert rc == 0, out
  assert "WARN: podman logs hpcperfstats_pipeline_1 failed" in out
  assert (
    "WARN: podman cp of hpcperfstats_pipeline_1 .listend_last_exit.json" in out
  )
  run = _first(log, "systemd-run ")
  assert _last(log, "up -d") < run
  deploy = rb.root / "test_runs" / "deploy_smoke" / DEPLOY_ID
  assert not (deploy / "pipeline_previous.log").exists()
  assert not any((deploy / "previous_last_exit").iterdir())


def test_rebuild_replaces_a_stale_previous_pipeline_stage(
  rebuild: Rebuild,
) -> None:
  """A stage an earlier run left behind is replaced by this run's capture,
  never filed under this deploy."""
  stage = rebuild.root / STAGE
  (stage / "previous_last_exit").mkdir(parents=True)
  (stage / "pipeline_previous.log").write_text("older deploy\n")
  (stage / "previous_last_exit" / "stale.json").write_text("{}")
  rc, out, _ = rebuild.run()
  assert rc == 0, out
  deploy = rebuild.root / "test_runs" / "deploy_smoke" / DEPLOY_ID
  assert "older deploy" not in (deploy / "pipeline_previous.log").read_text()
  assert not (deploy / "previous_last_exit" / "stale.json").exists()


def test_adopt_skips_a_stage_this_run_did_not_write(tmp_path: Path) -> None:
  """The shared deploy smoke block files a stage under the deploy only when
  this run captured it (PREVIOUS_PIPELINE_CAPTURED=1)."""
  script = (REPO / "scripts" / "rebuild_pipeline.sh").read_text()
  start = script.index("deploy_smoke_adopt_previous_pipeline() {")
  fn = script[start : script.index("\n}\n", start) + 3]
  stage = tmp_path / "test_runs" / "previous_pipeline_capture"
  stage.mkdir(parents=True)
  (stage / "pipeline_previous.log").write_text("older deploy\n")
  deploy = tmp_path / "test_runs" / "deploy_smoke" / DEPLOY_ID
  for captured in ("0", "1"):
    prog = (
      f"REPO_ROOT={tmp_path}\nDEPLOY_SMOKE_ID={DEPLOY_ID}\n"
      f"PREVIOUS_PIPELINE_STAGE={stage}\n"
      f"PREVIOUS_PIPELINE_CAPTURED={captured}\n"
      + fn
      + "deploy_smoke_adopt_previous_pipeline\n"
    )
    proc = subprocess.run(
      ["bash", "-c", prog], capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0, proc.stderr
    moved = (deploy / "pipeline_previous.log").exists()
    assert moved == (captured == "1"), captured
  assert not stage.exists()


def test_rebuild_full_site_without_deploy_id_keeps_previous_pipeline_stage(
  tmp_path: Path,
) -> None:
  rb = _full_site_checkout(tmp_path)
  rc, out, _ = rb.run(STUB_NO_PIPELINE="1")
  assert rc == 0, out
  stage = rb.root / STAGE
  assert (stage / "pipeline_previous.log").is_file()
  assert not (rb.root / "test_runs" / "deploy_smoke" / DEPLOY_ID).exists()


def test_rebuild_previous_pipeline_evidence_stays_without_smoke(
  rebuild: Rebuild,
) -> None:
  rc, out, _ = rebuild.run("--no-tests")
  assert rc == 0, out
  assert (rebuild.root / STAGE / "pipeline_previous.log").is_file()
  assert not (rebuild.root / "test_runs" / "deploy_smoke").exists()


def test_rebuild_dry_run_prints_previous_pipeline_capture(
  rebuild: Rebuild,
) -> None:
  rc, out, log = rebuild.run("--dry-run")
  assert rc == 0, out
  assert "[dry-run] (not executed) podman logs --timestamps --since 30m" in out
  assert "[dry-run] (not executed) podman cp hpcperfstats_pipeline_1:" in out
  assert not any(" logs " in line or "_last_exit" in line for line in log)
  assert not (rebuild.root / STAGE).exists()


def test_rebuild_deploy_smoke_help_lists_no_tests(rebuild: Rebuild) -> None:
  rc, out, _ = rebuild.run("--help")
  assert rc == 0, out
  assert "--no-tests" in out
  assert "tests/run_deploy_smoke.sh --status" in out
  if rebuild.name == "pipeline":
    assert "--pipeline-stop-timeout S Timeout for compose stop pipeline " in out
    assert "(default 480)" in out
    assert "(default 30)\n  Env HPCPERFSTATS_WEB" not in out


def test_rebuild_pre_deploy_supersedes_open_schema1_and_schema2_suites(
  rebuild: Rebuild,
) -> None:
  """--pre-deploy closes open tiers whatever the suite.json schema."""
  root = rebuild.root / "test_runs" / "deploy_smoke"
  parts = {
    "site": {"exit": 0, "report_dir": "site_t0", "skipped_reason": None},
    "listend": {"exit": 1, "report_dir": "listend_t0", "skipped_reason": None},
  }
  docs = {
    "20261101T000000Z-0123456789ab": {
      "schema_version": 1,
      "t0": {"status": "done", "site": {}, "sync": {}},
      "t1": {"status": "scheduled", "site": {}, "sync": {}},
    },
    "20261102T000000Z-0123456789ab": {
      "schema_version": 2,
      "t0": {"status": "done", "parts": parts},
      "t1": {"status": "running", "parts": {}},
    },
    "20261103T000000Z-0123456789ab": {
      "schema_version": 2,
      "t0": {"status": "done", "parts": parts},
      "t1": {"status": "skipped", "parts": {}},
    },
  }
  for deploy_id, doc in docs.items():
    (root / deploy_id).mkdir(parents=True)
    (root / deploy_id / "suite.json").write_text(json.dumps(doc, indent=2))
  rc, out, _log = rebuild.run()
  assert rc == 0, out
  marked = {d for d in docs if (root / d / "SUPERSEDED").is_file()}
  assert marked == set(list(docs)[:2])
