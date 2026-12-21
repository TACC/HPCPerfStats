"""Host tests for ``tests/run_sync_timedb_smoke.sh`` and ``tests/run_deploy_smoke.sh``.

Each test copies the three part wrappers (``run_sync_timedb_smoke.sh``,
``run_daemon_smoke.sh``, ``run_deploy_smoke.sh``), their shared
``tests/lib/`` and the real ``tests/sync_smoke/suite.py`` into a throwaway
checkout and runs them with a fake ``bin`` directory first on ``PATH``
(``podman``, ``podman-compose``, ``timeout``, ``systemd-run``,
``systemctl``, ``flock``, ``sleep``, ``getenforce``, ``id``) and a fake
``tests/run_site_smoke.sh``. The ``podman`` stub answers ``ps`` /
``inspect`` / ``logs`` / ``exec`` and, for ``podman run``, maps the ``-v``
bind mounts back to host paths: the sync, listend and metrics analyzers are
faked (each writes a report and prints its contract exit line), while
``python3 -m sync_smoke suite`` runs the real ``suite.py`` on the host
Python. Every stub appends to ``STUB_STATE/order`` so tests can check what
happened before what (no lock during the T0 wait). The daemon wrapper's own
tests (``test_run_daemon_smoke.py``) reuse this rig.

Attributes:
  CHECKOUT (Path): Git checkout root.
  IMAGE (str): Pipeline image ID the ``podman inspect`` stub reports.
  WEB_COMMIT (str): Commit in the web container's ``build_identity.json``.
  DAEMON_PARTS (tuple[str, ...]): Parts after the site and tools parts, in
    run order.
  LOG_LINES (tuple[str, ...]): Lines the ``podman logs`` stub prints.
  QUEUE_ROWS (str): ``rabbitmqctl list_queues`` output of the
    ``podman-compose`` stub.
  _PODMAN_STUB (str): Python source of the ``podman`` stub.
  _COMPOSE_STUB (str): Python source of the ``podman-compose`` stub.
  _TIMEOUT_STUB (str): ``/bin/sh`` body of the ``timeout`` stub (fakes a
    timed-out ``rabbitmqctl`` or rabbitmq ``podman logs`` when asked, else
    runs the real one).
  _SH_STUBS (dict[str, str]): Other stub command names to ``/bin/sh`` body.
  _SITE_STUB (str): ``/bin/sh`` body of the fake ``run_site_smoke.sh``.
  _DIGEST_STUB (str): ``/bin/sh`` body of the fake
    ``check_deploy_smoke.sh`` (writes ``digest.md`` unless
    ``STUB_DIGEST_FAIL`` is set).
"""

from __future__ import annotations

import json
import os
import pty
import shutil
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

CHECKOUT = Path(__file__).resolve().parents[2]
IMAGE = "0123456789ab" + "d" * 52
WEB_COMMIT = "c0ffee1234567"
DAEMON_PARTS = ("sync", "listend", "metrics")
LOG_LINES = (
  "2026-11-30T12:00:01.000000000Z [sync_timedb:thread:main] boot",
  "2026-11-30T12:00:02.000000000Z [rabbitmq-watcher] memory band=ok",
)
QUEUE_ROWS = "stats\tquorum\t0\t2\t16\nstats_measure\tquorum\t5\t0\t0\n"

_PODMAN_STUB = r"""
import json, os, subprocess, sys
S = os.environ["STUB_STATE"]
args = sys.argv[1:]
with open(os.path.join(S, "order"), "a") as fh:
  fh.write("podman " + " ".join(args[:1]) + "\n")
with open(os.path.join(S, "podman_calls"), "a") as fh:
  fh.write(json.dumps(args) + "\n")
cmd = args[0]
if cmd == "ps":
  # podman ANDs label filters and prints only {{.Names}}: rows are
  # "<name> <service>", filtered by the com.docker.compose.service label.
  ps = os.path.join(S, "ps")
  rows = (
    open(ps).read()
    if os.path.exists(ps)
    else "p_web_1 web\np_pipeline_1 pipeline\np_db_1 db\np_rabbitmq_1 rabbitmq"
  )
  svc = [a.split("=", 2)[2] for a in args
         if a.startswith("label=com.docker.compose.service=")]
  for row in rows.splitlines():
    name, _, service = row.partition(" ")
    if not svc or service == svc[0]:
      print(name)
elif cmd == "inspect" and args[-1] == "p_rabbitmq_1":
  created = int(os.environ["STUB_STARTED"]) - 30
  restarts = os.environ.get("STUB_RMQ_RESTARTS", "0")
  print(os.environ.get("STUB_RMQ_CREATED", created), restarts)
elif cmd == "inspect":
  print(os.environ["STUB_STARTED"], os.environ["STUB_IMAGE"])
elif cmd == "logs" and args[-1] == "p_rabbitmq_1":
  sys.stdout.write(os.environ.get("STUB_RMQ_LOG", ""))
  sys.exit(int(os.environ.get("STUB_RMQ_LOGS_RC", "0")))
elif cmd == "logs":
  if os.environ.get("STUB_LOGS_RC"):
    sys.exit(int(os.environ["STUB_LOGS_RC"]))
  sys.stdout.write(os.environ["STUB_LOG_TEXT"])
elif cmd == "exec":
  if "cat" in args:
    print('{"commit": "%s", "built_at": "x"}' % os.environ["STUB_WEB_COMMIT"])
  else:
    stdin = sys.stdin.read()
    with open(os.path.join(S, "exec_stdin"), "w") as fh:
      fh.write(stdin)
    with open(os.path.join(S, "exec_stdins"), "a") as fh:
      fh.write(json.dumps(stdin) + "\n")
    if os.environ.get("STUB_FACTS_RC", "0") != "0":
      sys.exit(int(os.environ["STUB_FACTS_RC"]))
    print('{"schema_version": 1}')
elif cmd == "run":
  mounts = []
  rest = []
  i = 1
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
  module = rest[mod + 1]
  if module.endswith("_smoke.analyze") or rest[mod + 2] == "analyze":
    tag = module.split("_smoke")[0]
    tail = [host(a) for a in rest[mod + 2:]]
    tier_dir = tail[tail.index("--tier-dir") + 1]
    env = lambda k: os.environ.get(f"{k}_{tag.upper()}", os.environ.get(k))
    if not env("STUB_ANALYZE_NO_LINE"):
      with open(os.path.join(tier_dir, "report.json"), "w") as fh:
        fh.write("{}\n")
      code = env("STUB_ANALYZE_EXIT") or "0"
      cdir = rest[rest.index("--tier-dir") + 1]
      print(f"{tag}-smoke: exit={code} report={cdir}/report.json")
  else:
    tail = [host(a) for a in rest[mod + 3:]]
    harness = dict((d, s) for d, s in mounts)["/srv/sync_smoke_harness/sync_smoke"]
    code = (
      "import sys; sys.path.insert(0, sys.argv[1]);"
      "from sync_smoke import suite; sys.exit(suite.main(sys.argv[2:]))"
    )
    rc = subprocess.run(
      [os.environ["STUB_PYTHON"], "-c", code, os.path.dirname(harness), *tail]
    ).returncode
    sys.exit(rc)
"""

_COMPOSE_STUB = r"""
import json, os, sys
S = os.environ["STUB_STATE"]
with open(os.path.join(S, "order"), "a") as fh:
  fh.write("podman-compose\n")
with open(os.path.join(S, "compose_calls"), "a") as fh:
  fh.write(json.dumps(sys.argv[1:]) + "\n")
sys.stdout.write(os.environ["STUB_QUEUE_ROWS"])
sys.exit(int(os.environ.get("STUB_RMQ_RC", "0")))
"""

_TIMEOUT_STUB = r"""printf '%s\n' "$*" >>"$STUB_STATE/timeout_calls"
case " $* " in
  *" podman-compose "*)
    if [ -n "${STUB_RMQ_TIMEOUT_RC:-}" ]; then
      printf 'stats\tquorum\t0\t1\t16\n'
      exit "$STUB_RMQ_TIMEOUT_RC"
    fi
    ;;
  *" podman logs p_rabbitmq_1 "*)
    if [ -n "${STUB_RMQ_LOGS_TIMEOUT_RC:-}" ]; then
      printf 'BOOT FAILED\n'
      exit "$STUB_RMQ_LOGS_TIMEOUT_RC"
    fi
    ;;
esac
exec /usr/bin/timeout "$@"
"""

_SH_STUBS = {
  "timeout": _TIMEOUT_STUB,
  "id": 'echo "${STUB_UID:-0}"\n',
  "getenforce": 'echo "${STUB_SELINUX:-Disabled}"\n',
  "sleep": 'echo "sleep $*" >>"$STUB_STATE/order"\n',
  "flock": (
    'echo "flock $*" >>"$STUB_STATE/order"\n'
    'echo "$*" >>"$STUB_STATE/flock_calls"\n'
    'exit "${STUB_FLOCK_RC:-0}"\n'
  ),
  "systemctl": (
    'echo "$*" >>"$STUB_STATE/systemctl_calls"\n'
    'case "$1" in\n'
    '  list-units) [ ! -f "$STUB_STATE/units" ] || cat "$STUB_STATE/units" ;;\n'
    '  list-timers) echo "NEXT LEFT UNIT" ;;\n'
    "esac\n"
  ),
  "systemd-run": (
    'echo "systemd-run" >>"$STUB_STATE/order"\n'
    'for a in "$@"; do printf \'%s\\n\' "$a"; done >>"$STUB_STATE/systemd_run"\n'
    'echo "--END--" >>"$STUB_STATE/systemd_run"\n'
    'exit "${STUB_SYSTEMD_RUN_RC:-0}"\n'
  ),
}

_DIGEST_STUB = r"""S="$STUB_STATE"
echo "digest $*" >>"$S/order"
printf '%s\n' "$*" >>"$S/digest_calls"
echo "renderer WARN noise" >&2
if [ -n "${STUB_DIGEST_FAIL:-}" ]; then exit 3; fi
echo '# digest' >"test_runs/deploy_smoke/$2/digest.md"
echo "deploy-smoke-digest: exit=1 deploy_id=$2 digest=test_runs/deploy_smoke/$2/digest.md"
exit 1
"""

_SITE_STUB = r"""S="$STUB_STATE"
part=site
code="${STUB_SITE_EXIT:-0}"
no_line="${STUB_SITE_NO_LINE:-}"
if [ "$1" = --part ] && [ "$2" = tools ]; then
  part=tools
  code="${STUB_TOOLS_EXIT:-0}"
  no_line="${STUB_TOOLS_NO_LINE:-}"
fi
echo "$part $*" >>"$S/order"
printf '%s\n' "$*" >>"$S/${part}_calls"
if [ -n "$no_line" ]; then exit 3; fi
ts=20261130T121500Z
dir="test_runs/${part}_smoke/$ts"
mkdir -p "$dir/logs"
echo excerpt >"$dir/logs/check.log"
echo "{\"$part\": true}" >"$dir/report.json"
echo "# $part" >"$dir/report.md"
echo "Report: $PWD/$dir/report.md"
echo "$part-smoke: exit=$code tier=smoke profile=non-staff image=match deploy_skew=ok report=$dir/report.json"
exit "$code"
"""


def deploy_id_for(started: int, image: str = IMAGE) -> str:
  """Compute the deploy id the suite derives from StartedAt and the image.

  Args:
    started (int): Pipeline StartedAt (unix).
    image (str): Pipeline image ID.

  Returns:
    str: ``<UTC YYYYMMDDTHHMMSSZ>-<image 12>``.
  """
  stamp = datetime.fromtimestamp(started, UTC).strftime("%Y%m%dT%H%M%SZ")
  return f"{stamp}-{image[:12]}"


class Rig:
  """Throwaway checkout, fake bin dir and stub state for wrapper runs.

  Attributes:
    root (Path): Fake checkout base directory.
    bin (Path): Stub directory placed first on ``PATH``.
    state (Path): Stub record directory (``STUB_STATE``).
    keys (Path): Key dir passed as ``HPC_SITE_SMOKE_KEY_DIR``.
    started (int): StartedAt the ``podman inspect`` stub reports.
    env (dict[str, str]): Environment for the wrapper processes.
  """

  def __init__(self, tmp_path: Path) -> None:
    """Create the checkout, stubs and default environment under ``tmp_path``.

    Args:
      tmp_path (Path): pytest temporary directory.

    Returns:
      None
    """
    self.root = tmp_path / "checkout"
    tests = self.root / "tests"
    (tests / "sync_smoke").mkdir(parents=True)
    for name in ("site_smoke", "smoke_core", "listend_smoke", "metrics_smoke"):
      (tests / name).mkdir()
    for name in (
      "run_sync_timedb_smoke.sh",
      "run_daemon_smoke.sh",
      "run_deploy_smoke.sh",
    ):
      shutil.copy2(CHECKOUT / "tests" / name, tests / name)
    shutil.copytree(CHECKOUT / "tests" / "lib", tests / "lib")
    for name in ("suite.py", "suite_schema.json"):
      shutil.copy2(
        CHECKOUT / "tests" / "sync_smoke" / name, tests / "sync_smoke"
      )
    for name in ("__init__.py", "__main__.py", "collect_facts.py"):
      (tests / "sync_smoke" / name).write_text("# stub\n")
    for name in ("site_smoke", "smoke_core", "listend_smoke", "metrics_smoke"):
      (tests / name / "__init__.py").write_text("# stub\n")
    (tests / "smoke_core" / "collector_base.py").write_text("# base\n")
    (tests / "smoke_core" / "readonly_db.py").write_text("# readonly\n")
    for name in ("listend", "metrics"):
      (tests / f"{name}_smoke" / "analyze.py").write_text("# stub\n")
      (tests / f"{name}_smoke" / "collect_facts.py").write_text(
        f"# {name} facts\n"
      )
    site = tests / "run_site_smoke.sh"
    site.write_text(f"#!/bin/sh\n{_SITE_STUB}")
    site.chmod(0o755)
    digest = tests / "check_deploy_smoke.sh"
    digest.write_text(f"#!/bin/sh\n{_DIGEST_STUB}")
    digest.chmod(0o755)
    self.bin = tmp_path / "bin"
    self.bin.mkdir()
    for name, body in _SH_STUBS.items():
      self._stub(name, f"#!/bin/sh\n{body}")
    self._stub("podman", f"#!{sys.executable}\n{_PODMAN_STUB}")
    self._stub("podman-compose", f"#!{sys.executable}\n{_COMPOSE_STUB}")
    self.state = tmp_path / "state"
    self.state.mkdir()
    self.keys = tmp_path / "keys"
    self.keys.mkdir(mode=0o700)
    self.started = int(time.time()) - 100
    self.env = {
      "PATH": f"{self.bin}:/usr/bin:/bin",
      "HOME": str(tmp_path / "home"),
      "LANG": "C",
      "STUB_STATE": str(self.state),
      "STUB_IMAGE": IMAGE,
      "STUB_WEB_COMMIT": WEB_COMMIT,
      "STUB_PYTHON": sys.executable,
      "STUB_LOG_TEXT": "".join(f"{line}\n" for line in LOG_LINES),
      "STUB_QUEUE_ROWS": QUEUE_ROWS,
      "HPC_SITE_SMOKE_KEY_DIR": str(self.keys),
      "HPC_SITE_SMOKE_LOCK": str(tmp_path / "smoke.lock"),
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
  def deploy_id(self) -> str:
    """Deploy id of the stubbed running pipeline.

    Returns:
      str: Deploy id.
    """
    return deploy_id_for(self.started, self.env["STUB_IMAGE"])

  @property
  def suite_root(self) -> Path:
    """``test_runs/deploy_smoke`` of the fake checkout.

    Returns:
      Path: Deploy smoke root.
    """
    return self.root / "test_runs" / "deploy_smoke"

  def write_key(self) -> None:
    """Store a non-staff test key in the key dir.

    Returns:
      None
    """
    key = self.keys / "nonstaff.key"
    key.write_text("k" * 32 + "\n")
    key.chmod(0o600)

  def run(
    self, script: str, *args: str, stdin: int | None = None, **env: str
  ) -> subprocess.CompletedProcess:
    """Run one copied wrapper from the checkout.

    Args:
      script (str): ``run_sync_timedb_smoke.sh`` or ``run_deploy_smoke.sh``.
      *args (str): Wrapper arguments.
      stdin (int | None): File descriptor for stdin (a pty slave); devnull
        when None.
      **env (str): Extra environment variables.

    Returns:
      subprocess.CompletedProcess: Finished process (text mode).
    """
    full_env = {**self.env, "STUB_STARTED": str(self.started), **env}
    return subprocess.run(
      ["bash", str(self.root / "tests" / script), *args],
      stdin=subprocess.DEVNULL if stdin is None else stdin,
      cwd=self.root,
      env=full_env,
      capture_output=True,
      text=True,
      timeout=120,
      check=False,
    )

  def sync(self, *args: str, **env: str) -> subprocess.CompletedProcess:
    """Run the sync wrapper.

    Args:
      *args (str): Wrapper arguments.
      **env (str): Extra environment variables.

    Returns:
      subprocess.CompletedProcess: Finished process.
    """
    return self.run("run_sync_timedb_smoke.sh", *args, **env)

  def suite(self, *args: str, **env: str) -> subprocess.CompletedProcess:
    """Run the deploy smoke suite wrapper.

    Args:
      *args (str): Wrapper arguments.
      **env (str): Extra environment variables.

    Returns:
      subprocess.CompletedProcess: Finished process.
    """
    return self.run("run_deploy_smoke.sh", *args, **env)

  def lines(self, name: str) -> list[str]:
    """Return a stub record file's lines (empty when absent).

    Args:
      name (str): Record file name under ``STUB_STATE``.

    Returns:
      list[str]: Lines.
    """
    path = self.state / name
    return path.read_text().splitlines() if path.exists() else []

  def podman_calls(self, cmd: str) -> list[list[str]]:
    """Return the argv of every ``podman <cmd>`` call.

    Args:
      cmd (str): Podman sub-command (``run``, ``logs``, ...).

    Returns:
      list[list[str]]: Argument lists after ``podman``.
    """
    calls = [json.loads(line) for line in self.lines("podman_calls")]
    return [c for c in calls if c[0] == cmd]

  def analyzer_runs(self, part: str = "sync") -> list[list[str]]:
    """Return the argv of every analyzer ``podman run`` of one part.

    Args:
      part (str): ``sync``, ``listend`` or ``metrics``.

    Returns:
      list[list[str]]: Arguments after ``podman``, in call order.
    """
    if part == "sync":
      return [c for c in self.podman_calls("run") if "analyze" in c]
    return [c for c in self.podman_calls("run") if f"{part}_smoke.analyze" in c]

  def analyze_argv(self, part: str = "sync") -> list[str]:
    """Return the argv of the single analyzer ``podman run`` of one part.

    Args:
      part (str): ``sync``, ``listend`` or ``metrics``.

    Returns:
      list[str]: Arguments after ``podman``.
    """
    runs = self.analyzer_runs(part)
    assert len(runs) == 1, runs
    return runs[0]

  def systemd_runs(self) -> list[list[str]]:
    """Return the argv of every ``systemd-run`` call.

    Returns:
      list[list[str]]: Argument lists.
    """
    calls, cur = [], []
    for line in self.lines("systemd_run"):
      if line == "--END--":
        calls.append(cur)
        cur = []
      else:
        cur.append(line)
    return calls

  def state_doc(self, deploy_id: str | None = None) -> dict:
    """Read ``suite.json`` of a deploy.

    Args:
      deploy_id (str | None): Deploy id; the running one when None.

    Returns:
      dict: Parsed document.
    """
    path = self.suite_root / (deploy_id or self.deploy_id) / "suite.json"
    return json.loads(path.read_text())


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
  """Provide a fresh stubbed checkout.

  Args:
    tmp_path (Path): pytest temporary directory.

  Returns:
    Rig: The rig.
  """
  return Rig(tmp_path)


def _value(argv: list[str], flag: str) -> str:
  """Return the value after ``flag`` in ``argv``.

  Args:
    argv (list[str]): Argument list.
    flag (str): Option name.

  Returns:
    str: Its value.
  """
  return argv[argv.index(flag) + 1]


# run_sync_timedb_smoke.sh


def test_sync_t0_waits_without_the_lock(rig: Rig, tmp_path: Path) -> None:
  result = rig.sync("--tier", "t0", "--deploy-dir", str(tmp_path / "d"))
  assert result.returncode == 0, result.stderr
  order = rig.lines("order")
  sleeps = [i for i, line in enumerate(order) if line.startswith("sleep ")]
  flocks = [i for i, line in enumerate(order) if line.startswith("flock ")]
  assert len(sleeps) == 1
  assert sleeps[0] < flocks[0]
  assert 780 <= int(order[sleeps[0]].split()[1]) <= 800
  assert "--now" not in rig.analyze_argv()


def test_sync_now_skips_the_wait_and_tells_the_analyzer(
  rig: Rig, tmp_path: Path
) -> None:
  result = rig.sync(
    "--tier", "t0", "--deploy-dir", str(tmp_path / "d"), "--now"
  )
  assert result.returncode == 0, result.stderr
  assert not [o for o in rig.lines("order") if o.startswith("sleep")]
  assert rig.analyze_argv()[-1] == "--now"


def test_sync_capture_and_analyzer_argv(rig: Rig, tmp_path: Path) -> None:
  deploy = tmp_path / "deploy_smoke" / rig.deploy_id
  result = rig.sync("--tier", "t0", "--deploy-dir", str(deploy), "--now")
  assert result.returncode == 0, result.stderr
  deploy = deploy.resolve()
  tier = deploy / "sync_t0"
  assert (tier / "pipeline.log").stat().st_mode & 0o777 == 0o600
  assert "[sync_timedb:thread:main]" in (tier / "pipeline.log").read_text()
  assert json.loads((tier / "facts.json").read_text()) == {"schema_version": 1}
  assert int((tier / "log_capture_end").read_text()) >= rig.started
  assert deploy.stat().st_mode & 0o777 == 0o700
  assert rig.podman_calls("logs") == [
    ["logs", "--timestamps", "--since", str(rig.started), "p_pipeline_1"]
  ]
  execs = [c for c in rig.podman_calls("exec") if "python3" in c]
  assert execs == [
    ["exec", "-i", "-u", "hpcperfstats", "p_pipeline_1", "python3", "-I", "-"]
  ]
  assert (rig.state / "exec_stdin").read_text() == "# base\n# stub\n"
  mount = f"/srv/deploy_smoke/{rig.deploy_id}"
  tests = rig.root.resolve() / "tests"
  assert rig.analyze_argv() == [
    "run",
    "--rm",
    "--network",
    "none",
    "--entrypoint",
    "python3",
    "--user",
    "0",
    "-e",
    "PYTHONPATH=/srv/sync_smoke_harness",
    "-e",
    "PYTHONDONTWRITEBYTECODE=1",
    "-v",
    f"{tests}/sync_smoke:/srv/sync_smoke_harness/sync_smoke:ro,rbind",
    "-v",
    f"{tests}/site_smoke:/srv/sync_smoke_harness/site_smoke:ro,rbind",
    "-v",
    f"{tests}/smoke_core:/srv/sync_smoke_harness/smoke_core:ro,rbind",
    "-v",
    f"{tests}/listend_smoke:/srv/sync_smoke_harness/listend_smoke:ro,rbind",
    "-v",
    f"{tests}/metrics_smoke:/srv/sync_smoke_harness/metrics_smoke:ro,rbind",
    "-v",
    f"{deploy}:{mount}:rbind",
    IMAGE,
    "-m",
    "sync_smoke",
    "analyze",
    "--tier",
    "t0",
    "--tier-dir",
    f"{mount}/sync_t0",
    "--deploy-id",
    rig.deploy_id,
    "--started-at",
    str(rig.started),
    "--deploy-kind",
    "full",
    "--host",
    socket.gethostname().split(".")[0],
    "--web-build",
    WEB_COMMIT,
    "--now",
  ]
  last = result.stdout.splitlines()[-1]
  assert last == f"sync-smoke: exit=0 tier=t0 report={tier}/report.json"


def test_sync_selinux_enforcing_relabels_binds(
  rig: Rig, tmp_path: Path
) -> None:
  result = rig.sync(
    "--tier",
    "t0",
    "--deploy-dir",
    str(tmp_path / "d"),
    "--now",
    STUB_SELINUX="Enforcing",
  )
  assert result.returncode == 0, result.stderr
  mounts = [a for a in rig.analyze_argv() if a.startswith("/")]
  assert [m.rsplit(":", 1)[1] for m in mounts if ":" in m] == [
    *["ro,z"] * 5,
    "z",
  ]


def test_sync_t1_reads_since_previous_capture_end(
  rig: Rig, tmp_path: Path
) -> None:
  deploy = tmp_path / "d"
  (deploy / "sync_t0").mkdir(parents=True)
  (deploy / "sync_t0" / "log_capture_end").write_text("1795850000\n")
  result = rig.sync(
    "--tier", "t1", "--deploy-dir", str(deploy), "--deploy-kind", "pool"
  )
  assert result.returncode == 0, result.stderr
  assert not [o for o in rig.lines("order") if o.startswith("sleep")]
  assert _value(rig.podman_calls("logs")[0], "--since") == "1795850000"
  argv = rig.analyze_argv()
  assert _value(argv, "--prev-tier-dir") == "/srv/deploy_smoke/d/sync_t0"
  assert _value(argv, "--deploy-kind") == "pool"


def test_sync_t2_prefers_t1_as_previous_tier(rig: Rig, tmp_path: Path) -> None:
  deploy = tmp_path / "d"
  for name in ("sync_t0", "sync_t1"):
    (deploy / name).mkdir(parents=True)
  result = rig.sync("--tier", "t2", "--deploy-dir", str(deploy))
  assert result.returncode == 0, result.stderr
  argv = rig.analyze_argv()
  assert _value(argv, "--prev-tier-dir") == "/srv/deploy_smoke/d/sync_t1"
  assert _value(rig.podman_calls("logs")[0], "--since") == str(rig.started)


def test_sync_prev_tier_dir_outside_deploy_dir_is_refused(
  rig: Rig, tmp_path: Path
) -> None:
  (tmp_path / "other").mkdir()
  result = rig.sync(
    "--tier",
    "t1",
    "--deploy-dir",
    str(tmp_path / "d"),
    "--prev-tier-dir",
    str(tmp_path / "other"),
  )
  assert result.returncode == 3
  assert "HARNESS-USAGE" in result.stderr


def test_sync_lock_busy_is_harness_busy(rig: Rig, tmp_path: Path) -> None:
  result = rig.sync(
    "--tier",
    "t0",
    "--deploy-dir",
    str(tmp_path / "d"),
    "--now",
    STUB_FLOCK_RC="1",
  )
  assert result.returncode == 3
  assert "HARNESS-BUSY" in result.stderr
  assert rig.lines("flock_calls") == ["-n 9", "-w 600 9"]
  assert not rig.podman_calls("logs")


@pytest.mark.parametrize("code", ["1", "2"])
def test_sync_exit_follows_the_analyzer(
  rig: Rig, tmp_path: Path, code: str
) -> None:
  result = rig.sync(
    "--tier",
    "t0",
    "--deploy-dir",
    str(tmp_path / "d"),
    "--now",
    STUB_ANALYZE_EXIT=code,
  )
  assert result.returncode == int(code)
  assert result.stdout.splitlines()[-1].startswith(f"sync-smoke: exit={code} ")


def test_sync_analyzer_without_exit_line_is_harness_error(
  rig: Rig, tmp_path: Path
) -> None:
  result = rig.sync(
    "--tier",
    "t0",
    "--deploy-dir",
    str(tmp_path / "d"),
    "--now",
    STUB_ANALYZE_NO_LINE="1",
  )
  assert result.returncode == 3
  assert "HARNESS-NO-EXIT" in result.stderr
  assert result.stdout.splitlines()[-1].startswith("sync-smoke: exit=3 ")


def test_sync_failed_facts_still_runs_the_analyzer(
  rig: Rig, tmp_path: Path
) -> None:
  result = rig.sync(
    "--tier",
    "t0",
    "--deploy-dir",
    str(tmp_path / "d"),
    "--now",
    STUB_FACTS_RC="1",
  )
  assert result.returncode == 0, result.stderr
  assert "facts collection" in result.stderr
  assert not (tmp_path / "d" / "sync_t0" / "facts.json").exists()
  rig.analyze_argv()


def test_sync_refuses_non_root_without_project(
  rig: Rig, tmp_path: Path
) -> None:
  result = rig.sync(
    "--tier", "t0", "--deploy-dir", str(tmp_path / "d"), STUB_UID="1000"
  )
  assert result.returncode == 3
  assert "HARNESS-NOT-ROOT" in result.stderr


def test_sync_project_filters_podman_ps(rig: Rig, tmp_path: Path) -> None:
  result = rig.sync(
    "--tier",
    "t0",
    "--deploy-dir",
    str(tmp_path / "d"),
    "--now",
    "--project",
    "hpcperfstats-test",
    STUB_UID="1000",
  )
  assert result.returncode == 0, result.stderr
  ps = rig.podman_calls("ps")[0]
  assert (
    _value(ps, "--filter")
    == "label=com.docker.compose.project=hpcperfstats-test"
  )


def test_sync_without_pipeline_is_harness_error(
  rig: Rig, tmp_path: Path
) -> None:
  (rig.state / "ps").write_text("p_web_1 web\n")
  result = rig.sync("--tier", "t0", "--deploy-dir", str(tmp_path / "d"))
  assert result.returncode == 3
  assert "HARNESS-NO-PIPELINE" in result.stderr


@pytest.mark.parametrize(
  "missing",
  [
    "sync_smoke/collect_facts.py",
    "smoke_core/collector_base.py",
    "smoke_core/__init__.py",
  ],
)
def test_sync_missing_harness_is_harness_error(
  rig: Rig, tmp_path: Path, missing: str
) -> None:
  (rig.root / "tests" / missing).unlink()
  result = rig.sync("--tier", "t0", "--deploy-dir", str(tmp_path / "d"))
  assert result.returncode == 3
  assert f"HARNESS-NO-HARNESS: tests/{missing} missing" in result.stderr


# run_deploy_smoke.sh


def test_print_deploy_id(rig: Rig) -> None:
  rig.started = int(datetime(2026, 11, 30, 6, 7, 8, tzinfo=UTC).timestamp())
  result = rig.suite("--print-deploy-id")
  assert result.returncode == 0, result.stderr
  assert result.stdout == "20261130T060708Z-0123456789ab\n"


def test_print_deploy_id_without_pipeline_fails(rig: Rig) -> None:
  (rig.state / "ps").write_text("")
  result = rig.suite("--print-deploy-id")
  assert result.returncode == 3
  assert "HARNESS-NO-PIPELINE" in result.stderr


def test_from_rebuild_t0_full_flow(rig: Rig) -> None:
  rig.write_key()
  result = rig.suite("--from-rebuild", "--deploy-id", rig.deploy_id)
  assert result.returncode == 0, result.stderr
  order = rig.lines("order")
  first_sleep = order.index(next(o for o in order if o.startswith("sleep ")))
  site_at = order.index(next(o for o in order if o.startswith("site ")))
  first_flock = order.index(next(o for o in order if o.startswith("flock ")))
  assert first_sleep < site_at < first_flock
  assert rig.lines("site_calls") == ["--tier smoke --non-interactive --keep 48"]
  assert rig.lines("tools_calls") == [
    "--part tools --tier smoke --non-interactive --keep 48"
  ]
  tools_at = order.index(next(o for o in order if o.startswith("tools ")))
  assert site_at < tools_at < first_flock
  deploy = rig.suite_root / rig.deploy_id
  assert json.loads((deploy / "tools_t0" / "report.json").read_text()) == {
    "tools": True
  }
  assert json.loads((deploy / "site_t0" / "report.json").read_text()) == {
    "site": True
  }
  assert (deploy / "site_t0" / "report.md").is_file()
  assert (deploy / "site_t0" / "logs" / "check.log").read_text() == "excerpt\n"
  doc = rig.state_doc()
  assert doc["schema_version"] == 2
  assert doc["t0"]["status"] == "done"
  parts = doc["t0"]["parts"]
  assert list(parts) == ["site", "tools", *DAEMON_PARTS]
  for name in ("site", "tools"):
    assert parts[name] == {
      "exit": 0,
      "report_dir": f"{name}_t0",
      "skipped_reason": None,
      "source_dir": f"test_runs/{name}_smoke/20261130T121500Z",
    }
  for name in DAEMON_PARTS:
    assert parts[name] == {
      "exit": 0,
      "report_dir": f"{name}_t0",
      "skipped_reason": None,
      "source_dir": None,
    }
    assert (deploy / f"{name}_t0" / "report.json").is_file()
  md = (deploy / "suite.md").read_text()
  assert (
    "site=exit=0 tools=exit=0 sync=exit=0 listend=exit=0 metrics=exit=0" in md
  )
  assert doc["t1"]["status"] == doc["t2"]["status"] == "scheduled"
  assert doc["t1"]["unit"] == f"hpcperfstats-deploy-smoke-{rig.deploy_id}-t1"
  assert f"# Deploy smoke {rig.deploy_id}" in result.stderr
  last = result.stdout.splitlines()[-1]
  assert last == (
    f"deploy-smoke: exit=0 tier=t0 deploy_id={rig.deploy_id} "
    f"suite=test_runs/deploy_smoke/{rig.deploy_id}/suite.json"
  )


def test_t0_schedules_t1_and_t2_at_absolute_times(rig: Rig) -> None:
  rig.write_key()
  result = rig.suite("--now")
  assert result.returncode == 0, result.stderr
  runs = rig.systemd_runs()
  assert len(runs) == 2
  for argv, tier, offset in zip(
    runs, ("t1", "t2"), (4 * 3600, 86400), strict=True
  ):
    unit = f"hpcperfstats-deploy-smoke-{rig.deploy_id}-{tier}"
    due = datetime.fromtimestamp(rig.started + offset, UTC)
    assert argv[:9] == [
      f"--unit={unit}",
      f"--on-calendar={due:%Y-%m-%d %H:%M:%S} UTC",
      "--timer-property=AccuracySec=1s",
      "--collect",
      "-p",
      "User=root",
      "--setenv=HOME=/root",
      f"--setenv=PATH={rig.env['PATH']}",
      f"--description=HPCPerfStats deploy smoke {tier} for {rig.deploy_id}",
    ]
    assert argv[9:11] == ["/bin/bash", "-c"]
    assert argv[11] == (
      f"cd {rig.root.resolve()} && tests/run_deploy_smoke.sh --tier {tier} "
      f"--deploy-id {rig.deploy_id} --deploy-kind full"
    )
    assert f"stop {unit}.timer {unit}.service" in rig.lines("systemctl_calls")
  doc = rig.state_doc()
  assert doc["t2"]["due_at"] == (
    f"{datetime.fromtimestamp(rig.started + 86400, UTC):%Y-%m-%dT%H:%M:%SZ}"
  )


def test_late_t0_schedules_past_due_tier_on_active(rig: Rig) -> None:
  rig.write_key()
  rig.started = int(time.time()) - 5 * 3600
  result = rig.suite("--now")
  assert result.returncode == 0, result.stderr
  t1, t2 = rig.systemd_runs()
  assert t1[1] == "--on-active=60"
  assert t2[1].startswith("--on-calendar=")


@pytest.mark.parametrize(
  ("kind", "tiers"), [("interpreter", []), ("pool", ["t1"])]
)
def test_deploy_kind_limits_scheduled_tiers(
  rig: Rig, kind: str, tiers: list[str]
) -> None:
  rig.write_key()
  result = rig.suite("--now", "--deploy-kind", kind)
  assert result.returncode == 0, result.stderr
  units = [argv[0].rsplit("-", 1)[1] for argv in rig.systemd_runs()]
  assert units == tiers
  assert _value(rig.analyze_argv(), "--deploy-kind") == kind


def test_missing_key_skips_site_and_tools_parts(rig: Rig) -> None:
  result = rig.suite("--from-rebuild", "--now")
  assert result.returncode == 1, result.stderr
  assert not rig.lines("site_calls")
  assert not rig.lines("tools_calls")
  parts = rig.state_doc()["t0"]["parts"]
  for name in ("site", "tools"):
    assert "--mint-only" in parts[name]["skipped_reason"]
    assert parts[name]["exit"] is None
  assert parts["tools"]["skipped_reason"] == parts["site"]["skipped_reason"]
  for name in DAEMON_PARTS:
    assert parts[name]["exit"] == 0
    rig.analyze_argv(name)


def test_manual_t0_passes_operator_site_options(rig: Rig) -> None:
  rig.write_key()
  result = rig.suite("--now", "--site-tier", "deep", "--site-profile", "full")
  assert result.returncode == 0, result.stderr
  assert rig.lines("site_calls") == ["--tier deep --profile full --keep 48"]
  assert rig.lines("tools_calls") == [
    "--part tools --tier smoke --non-interactive --keep 48"
  ]


def test_manual_t0_without_key_runs_site_and_skips_tools(rig: Rig) -> None:
  result = rig.suite("--now")
  assert result.returncode == 1, result.stderr
  assert rig.lines("site_calls") == ["--tier smoke --profile full --keep 48"]
  assert not rig.lines("tools_calls")
  parts = rig.state_doc()["t0"]["parts"]
  assert parts["site"]["exit"] == 0
  assert "--mint-only" in parts["tools"]["skipped_reason"]


@pytest.mark.parametrize(
  ("exits", "worst"),
  [
    (
      {"SITE": "1", "TOOLS": "0", "SYNC": "2", "LISTEND": "0", "METRICS": "0"},
      2,
    ),
    (
      {"SITE": "0", "TOOLS": "0", "SYNC": "0", "LISTEND": "2", "METRICS": "1"},
      2,
    ),
    (
      {"SITE": "0", "TOOLS": "0", "SYNC": "0", "LISTEND": "0", "METRICS": "1"},
      1,
    ),
    (
      {"SITE": "0", "TOOLS": "2", "SYNC": "0", "LISTEND": "0", "METRICS": "1"},
      2,
    ),
  ],
)
def test_exit_is_worst_part(
  rig: Rig, exits: dict[str, str], worst: int
) -> None:
  rig.write_key()
  env = {
    f"STUB_ANALYZE_EXIT_{k}": v
    for k, v in exits.items()
    if k not in ("SITE", "TOOLS")
  }
  result = rig.suite(
    "--now", STUB_SITE_EXIT=exits["SITE"], STUB_TOOLS_EXIT=exits["TOOLS"], **env
  )
  assert result.returncode == worst
  doc = rig.state_doc()
  got = {k.upper(): str(p["exit"]) for k, p in doc["t0"]["parts"].items()}
  assert got == exits
  assert doc["t0"]["exit"] == doc["exit"] == worst


def test_site_without_exit_line_is_harness_error(rig: Rig) -> None:
  rig.write_key()
  result = rig.suite("--now", STUB_SITE_NO_LINE="1")
  assert result.returncode == 3
  assert "HARNESS-SITE-NO-EXIT" in result.stderr
  site = rig.state_doc()["t0"]["parts"]["site"]
  assert (site["exit"], site["report_dir"]) == (3, None)


def test_tools_without_exit_line_is_harness_error_alone(rig: Rig) -> None:
  rig.write_key()
  result = rig.suite("--now", STUB_TOOLS_NO_LINE="1")
  assert result.returncode == 3
  assert "HARNESS-TOOLS-NO-EXIT" in result.stderr
  assert "HARNESS-SITE-NO-EXIT" not in result.stderr
  parts = rig.state_doc()["t0"]["parts"]
  assert (parts["tools"]["exit"], parts["tools"]["report_dir"]) == (3, None)
  assert [parts[n]["exit"] for n in ("site", *DAEMON_PARTS)] == [0, 0, 0, 0]


@pytest.mark.parametrize("part", ["listend", "metrics"])
def test_daemon_part_without_exit_line_is_harness_error_alone(
  rig: Rig, part: str
) -> None:
  rig.write_key()
  result = rig.suite("--now", **{f"STUB_ANALYZE_NO_LINE_{part.upper()}": "1"})
  assert result.returncode == 3
  assert f"{part.upper()}-HARNESS-NO-EXIT" in result.stderr
  parts = rig.state_doc()["t0"]["parts"]
  assert parts[part]["exit"] == 3
  others = [n for n in ("site", *DAEMON_PARTS) if n != part]
  assert [parts[n]["exit"] for n in others] == [0, 0, 0]
  for name in DAEMON_PARTS:
    rig.analyze_argv(name)


def test_tier_captures_the_pipeline_log_once_for_every_part(rig: Rig) -> None:
  rig.write_key()
  result = rig.suite("--now")
  assert result.returncode == 0, result.stderr
  deploy = (rig.suite_root / rig.deploy_id).resolve()
  assert rig.podman_calls("logs") == [
    ["logs", "--timestamps", "--since", str(rig.started), "p_pipeline_1"],
    ["logs", "p_rabbitmq_1"],
  ]
  tier_log = deploy / "pipeline_t0.log"
  assert tier_log.stat().st_mode & 0o777 == 0o600
  end = (deploy / "pipeline_t0.log_capture_end").read_text()
  for name in DAEMON_PARTS:
    tier = deploy / f"{name}_t0"
    assert (tier / "pipeline.log").read_text() == tier_log.read_text()
    assert (tier / "log_capture_end").read_text() == end
  assert (
    "[rabbitmq-watcher]" in (deploy / "listend_t0" / "pipeline.log").read_text()
  )
  stdins = [json.loads(line) for line in rig.lines("exec_stdins")]
  assert stdins == [
    "# base\n# stub\n",
    "# base\n# readonly\n# listend facts\n",
    "# base\n# readonly\n# metrics facts\n",
  ]
  assert len(rig.lines("compose_calls")) == 1


def test_t1_tier_log_starts_at_t0_capture_end(rig: Rig) -> None:
  rig.write_key()
  assert rig.suite("--now").returncode == 0
  deploy = rig.suite_root / rig.deploy_id
  (deploy / "pipeline_t0.log_capture_end").write_text("1795850000\n")
  assert rig.suite("--tier", "t1", "--deploy-id", rig.deploy_id).returncode == 0
  assert _value(rig.podman_calls("logs")[-1], "--since") == "1795850000"
  assert (deploy / "pipeline_t1.log").is_file()
  for name in DAEMON_PARTS:
    argv = rig.analyzer_runs(name)[-1]
    assert _value(argv, "--prev-tier-dir").endswith(f"/{name}_t0")


def test_t1_after_an_old_checkout_t0_reads_sync_capture_end(rig: Rig) -> None:
  rig.write_key()
  assert rig.suite("--now").returncode == 0
  deploy = rig.suite_root / rig.deploy_id
  (deploy / "pipeline_t0.log_capture_end").unlink()
  (deploy / "sync_t0" / "log_capture_end").write_text("1795860000\n")
  assert rig.suite("--tier", "t1", "--deploy-id", rig.deploy_id).returncode == 0
  assert _value(rig.podman_calls("logs")[-1], "--since") == "1795860000"


def test_failed_tier_capture_lets_each_part_capture(rig: Rig) -> None:
  rig.write_key()
  result = rig.suite("--now", STUB_LOGS_RC="1")
  assert "HARNESS-LOG-CAPTURE" in result.stderr
  assert len(rig.podman_calls("logs")) == 4
  assert not (rig.suite_root / rig.deploy_id / "pipeline_t0.log").exists()
  parts = rig.state_doc()["t0"]["parts"]
  assert [parts[n]["exit"] for n in DAEMON_PARTS] == [3, 3, 3]
  assert parts["site"]["exit"] == 0
  for name in ("LISTEND", "METRICS"):
    assert f"{name}-HARNESS-LOG-CAPTURE" in result.stderr
  for name in ("SYNC", "LISTEND", "METRICS"):
    assert f"HARNESS-{name}-NO-EXIT" in result.stderr


def test_t1_runs_non_interactive_site_and_sync_tier(rig: Rig) -> None:
  rig.write_key()
  assert rig.suite("--now").returncode == 0
  result = rig.suite("--tier", "t1", "--deploy-id", rig.deploy_id)
  assert result.returncode == 0, result.stderr
  assert rig.lines("site_calls")[-1] == (
    "--tier smoke --non-interactive --keep 48"
  )
  analyze = [c for c in rig.podman_calls("run") if "analyze" in c][-1]
  assert _value(analyze, "--tier") == "t1"
  assert _value(analyze, "--prev-tier-dir").endswith("/sync_t0")
  assert len(rig.systemd_runs()) == 2
  doc = rig.state_doc()
  assert doc["t0"]["status"] == doc["t1"]["status"] == "done"
  assert doc["t2"]["status"] == "scheduled"
  assert (rig.suite_root / rig.deploy_id / "site_t1" / "report.json").is_file()


def test_tier_of_replaced_image_is_superseded_quietly(rig: Rig) -> None:
  rig.write_key()
  assert rig.suite("--now").returncode == 0
  old_id = rig.deploy_id
  sites = len(rig.lines("site_calls"))
  rig.env["STUB_IMAGE"] = "fedcba987654" + "e" * 52
  result = rig.suite("--tier", "t1", "--deploy-id", old_id)
  assert result.returncode == 0, result.stderr
  assert result.stdout.splitlines()[-1] == (
    f"deploy-smoke: exit=0 tier=t1 deploy_id={old_id} superseded"
  )
  assert len(rig.lines("site_calls")) == sites
  doc = rig.state_doc(old_id)
  assert doc["t1"]["status"] == doc["t2"]["status"] == "superseded"
  assert doc["t0"]["status"] == "done"
  assert (rig.suite_root / old_id / "SUPERSEDED").is_file()


def test_restart_with_same_image_keeps_the_deploy(rig: Rig) -> None:
  rig.write_key()
  assert rig.suite("--now").returncode == 0
  old_id = rig.deploy_id
  rig.started += 600
  result = rig.suite("--tier", "t1", "--deploy-id", old_id)
  assert result.returncode == 0, result.stderr
  doc = rig.state_doc(old_id)
  assert doc["t1"]["status"] == "done"
  assert any("pipeline restarted" in n for n in doc["notes"])
  analyze = [c for c in rig.podman_calls("run") if "analyze" in c][-1]
  assert _value(analyze, "--started-at") == str(rig.started)


def test_pre_deploy_stops_units_and_marks_open_deploys_superseded(
  rig: Rig,
) -> None:
  rig.write_key()
  assert rig.suite("--now").returncode == 0
  old = rig.deploy_id
  done = "20261101T000000Z-0123456789ab"
  (rig.suite_root / done).mkdir()
  (rig.suite_root / done / "suite.json").write_text('{"status": "done"}\n')
  (rig.state / "units").write_text(
    f"hpcperfstats-deploy-smoke-{old}-t1.timer loaded active waiting x\n"
    f"hpcperfstats-deploy-smoke-{old}-t0.service loaded active running x\n"
    "hpcperfstats-deploy-smoke-bogus.timer loaded active waiting x\n"
  )
  result = rig.suite("--pre-deploy")
  assert result.returncode == 0, result.stderr
  stops = [c for c in rig.lines("systemctl_calls") if c.startswith("stop ")]
  assert stops[-2:] == [
    f"stop hpcperfstats-deploy-smoke-{old}-t1.timer",
    f"stop hpcperfstats-deploy-smoke-{old}-t0.service",
  ]
  assert (rig.suite_root / old / "SUPERSEDED").is_file()
  assert not (rig.suite_root / done / "SUPERSEDED").exists()
  assert not rig.lines("site_calls")[1:]
  status = rig.suite("--status", "--deploy-id", old)
  doc = rig.state_doc(old)
  assert doc["t1"]["status"] == doc["t2"]["status"] == "superseded"
  assert status.returncode == 0, status.stderr


def test_pre_deploy_without_key_and_tty_warns(rig: Rig) -> None:
  result = rig.suite("--pre-deploy")
  assert result.returncode == 0, result.stderr
  assert "run tests/run_site_smoke.sh --mint-only once" in result.stderr
  assert not rig.lines("site_calls")


def test_pre_deploy_without_key_on_tty_mints(rig: Rig) -> None:
  primary, secondary = pty.openpty()
  try:
    result = rig.run("run_deploy_smoke.sh", "--pre-deploy", stdin=secondary)
  finally:
    os.close(primary)
    os.close(secondary)
  assert result.returncode == 0, result.stderr
  assert rig.lines("site_calls") == ["--mint-only"]


def test_pre_deploy_under_project_uses_no_systemd(rig: Rig) -> None:
  result = rig.suite(
    "--pre-deploy", "--project", "hpcperfstats-test", STUB_UID="1000"
  )
  assert result.returncode == 0, result.stderr
  assert not rig.lines("systemctl_calls")


def test_project_run_schedules_nothing_and_forwards_project(rig: Rig) -> None:
  rig.write_key()
  result = rig.suite("--now", "--project", "hpcperfstats-test", STUB_UID="1000")
  assert result.returncode == 0, result.stderr
  assert not rig.systemd_runs()
  assert rig.lines("site_calls") == [
    "--tier smoke --profile full --keep 48 --project hpcperfstats-test"
  ]
  doc = rig.state_doc()
  assert doc["t1"]["status"] == doc["t2"]["status"] == "skipped"


def test_status_shows_overdue_tier(rig: Rig) -> None:
  rig.write_key()
  assert rig.suite("--now", "--deploy-kind", "pool").returncode == 0
  path = rig.suite_root / rig.deploy_id / "suite.json"
  doc = json.loads(path.read_text())
  lost = datetime.fromtimestamp(time.time() - 3 * 3600, UTC)
  doc["t1"]["due_at"] = f"{lost:%Y-%m-%dT%H:%M:%SZ}"
  path.write_text(json.dumps(doc))
  result = rig.suite("--status")
  assert result.returncode == 1, result.stderr
  assert "SUITE-TIER-OVERDUE: t1" in result.stdout
  assert "## Timers" in result.stdout
  assert result.stdout.splitlines()[-1] == (
    f"deploy-smoke: exit=1 tier=status deploy_id={rig.deploy_id} "
    f"suite=test_runs/deploy_smoke/{rig.deploy_id}/suite.json"
  )


def test_status_without_pipeline_prints_saved_suite_md(rig: Rig) -> None:
  rig.write_key()
  assert rig.suite("--now", STUB_ANALYZE_EXIT="2").returncode == 2
  (rig.state / "ps").write_text("")
  result = rig.suite("--status")
  assert result.returncode == 2
  assert "overdue tiers not recomputed" in result.stderr
  assert f"# Deploy smoke {rig.deploy_id}" in result.stdout


def test_status_with_no_runs(rig: Rig) -> None:
  result = rig.suite("--status")
  assert result.returncode == 0
  assert result.stdout.splitlines()[-1] == (
    "deploy-smoke: exit=0 tier=status deploy_id=none"
  )


def test_digest_renders_only_once_no_tier_is_open(rig: Rig) -> None:
  rig.write_key()
  assert rig.suite("--now").returncode == 0
  digest = rig.suite_root / rig.deploy_id / "digest.md"
  for tier in ("t1", "t2"):
    assert not rig.lines("digest_calls"), tier
    assert not digest.exists()
    result = rig.suite("--tier", tier, "--deploy-id", rig.deploy_id)
    assert result.returncode == 0, result.stderr
  assert rig.lines("digest_calls") == [f"--deploy-id {rig.deploy_id}"]
  assert digest.read_text() == "# digest\n"
  # The digest exit (1 from the stub) does not change the tier exit.
  assert result.stdout.splitlines()[-1].startswith("deploy-smoke: exit=0 ")
  assert f"digest test_runs/deploy_smoke/{rig.deploy_id}/digest.md" in (
    result.stderr
  )
  log = rig.suite_root / rig.deploy_id / "digest.log"
  assert "renderer WARN noise" in log.read_text()
  assert "WARN" not in result.stderr


@pytest.mark.parametrize("kind", ["interpreter", "project"])
def test_digest_renders_after_t0_when_nothing_is_scheduled(
  rig: Rig, kind: str
) -> None:
  rig.write_key()
  if kind == "project":
    args = ("--now", "--project", "hpcperfstats-test")
    result = rig.suite(*args, STUB_UID="1000")
    expected = f"--deploy-id {rig.deploy_id} --project hpcperfstats-test"
  else:
    result = rig.suite("--now", "--deploy-kind", kind)
    expected = f"--deploy-id {rig.deploy_id}"
  assert result.returncode == 0, result.stderr
  assert rig.lines("digest_calls") == [expected]
  order = rig.lines("order")
  assert order[-1].startswith("digest ")


@pytest.mark.parametrize("env", [{"STUB_DIGEST_FAIL": "1"}, {"missing": ""}])
def test_failed_digest_keeps_tier_exit_and_warns_once(
  rig: Rig, env: dict[str, str]
) -> None:
  rig.write_key()
  if "missing" in env:
    (rig.root / "tests" / "check_deploy_smoke.sh").unlink()
    env = {}
  result = rig.suite(
    "--now", "--deploy-kind", "interpreter", STUB_ANALYZE_EXIT="2", **env
  )
  assert result.returncode == 2, result.stderr
  assert result.stdout.splitlines()[-1].startswith("deploy-smoke: exit=2 ")
  warns = [line for line in result.stderr.splitlines() if "WARN" in line]
  assert len(warns) == 1, warns
  assert "HARNESS-DIGEST" in warns[0]
  assert f"test_runs/deploy_smoke/{rig.deploy_id}/digest.log" in warns[0]
  assert not (rig.suite_root / rig.deploy_id / "digest.md").exists()


def test_status_prints_the_digest_path(rig: Rig) -> None:
  rig.write_key()
  assert rig.suite("--now").returncode == 0
  before = rig.suite("--status")
  assert (
    f"Digest: none yet (tests/check_deploy_smoke.sh --deploy-id {rig.deploy_id})"
    in before.stdout
  )
  (rig.suite_root / rig.deploy_id / "digest.md").write_text("# digest\n")
  after = rig.suite("--status")
  assert (
    f"Digest: test_runs/deploy_smoke/{rig.deploy_id}/digest.md"
    in after.stdout.splitlines()
  )
  assert after.stdout.splitlines()[-1].startswith("deploy-smoke: exit=")


def test_suite_keeps_newest_twenty_deploy_dirs(rig: Rig) -> None:
  rig.write_key()
  rig.suite_root.mkdir(parents=True)
  for day in range(1, 26):
    (rig.suite_root / f"202610{day:02d}T000000Z-0123456789ab").mkdir()
  assert rig.suite("--now").returncode == 0
  left = sorted(p.name for p in rig.suite_root.iterdir())
  assert len(left) == 20
  assert left[-1] == rig.deploy_id
  assert left[0] == "20261007T000000Z-0123456789ab"


def test_suite_refuses_non_root(rig: Rig) -> None:
  result = rig.suite("--now", STUB_UID="1000")
  assert result.returncode == 3
  assert "HARNESS-NOT-ROOT" in result.stderr


@pytest.mark.parametrize(
  "args",
  [
    ["--pre-deploy", "--status"],
    ["--deploy-id", "nope"],
    ["--from-rebuild", "--tier", "t1"],
    ["--deploy-kind", "fast"],
  ],
)
def test_suite_usage_errors(rig: Rig, args: list[str]) -> None:
  result = rig.suite(*args)
  assert result.returncode == 3
  assert not rig.lines("podman_calls")


# Both wrappers


@pytest.mark.parametrize("script", ["sync", "suite"])
def test_wrapper_files_are_private_under_a_loose_umask(
  rig: Rig, tmp_path: Path, script: str
) -> None:
  rig.write_key()
  old = os.umask(0o022)
  try:
    if script == "sync":
      deploy = tmp_path / "deploy_smoke" / rig.deploy_id
      result = rig.sync("--tier", "t0", "--deploy-dir", str(deploy), "--now")
    else:
      deploy = rig.suite_root / rig.deploy_id
      result = rig.suite("--from-rebuild", "--now")
  finally:
    os.umask(old)
  assert result.returncode == 0, result.stderr
  paths = [deploy, *deploy.rglob("*")]
  names = {p.name for p in paths}
  assert {"pipeline.log", "log_capture_end", "facts.json"} <= names
  loose = [
    (str(p.relative_to(deploy)), oct(p.stat().st_mode & 0o777))
    for p in paths
    if p.stat().st_mode & 0o077
  ]
  assert not loose
