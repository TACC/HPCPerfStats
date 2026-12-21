"""Host tests for ``tests/lib/deploy_smoke_common.sh``.

The deploy smoke wrappers (``tests/run_deploy_smoke.sh``,
``tests/run_sync_timedb_smoke.sh``, ``tests/run_daemon_smoke.sh``) source
one shared lib for the pipeline identity, the SELinux bind option, the
harness container argv, the pipeline log capture, the shared smoke lock and
the suite helpers. These tests pin that the wrappers source it relative to
their own path, that the shared logic lives only in the lib (drift guard),
that the lib and every wrapper parse (and pass shellcheck when it is
installed), and what each lib function returns, by sourcing the lib in bash
with stub ``podman`` / ``getenforce`` / ``flock`` commands first on
``PATH``.

Attributes:
  CHECKOUT (Path): Git checkout root.
  LIB (Path): The shared lib.
  WRAPPERS (tuple[Path, ...]): Scripts that source the lib.
  IMAGE (str): Image ID the ``podman inspect`` stub reports.
  STARTED (int): StartedAt (unix) the ``podman inspect`` stub reports.
  _FUNCTIONS (tuple[str, ...]): Functions the lib defines.
  _PODMAN_STUB (str): ``/bin/sh`` body of the ``podman`` stub.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

CHECKOUT = Path(__file__).resolve().parents[2]
LIB = CHECKOUT / "tests" / "lib" / "deploy_smoke_common.sh"
WRAPPERS = (
  CHECKOUT / "tests" / "run_deploy_smoke.sh",
  CHECKOUT / "tests" / "run_sync_timedb_smoke.sh",
  CHECKOUT / "tests" / "run_daemon_smoke.sh",
)
IMAGE = "0123456789ab" + "e" * 52
STARTED = 1796025600

_FUNCTIONS = (
  "compose_containers",
  "inspect_two",
  "container_started_image",
  "container_created_restarts",
  "pipeline_identity",
  "selinux_bind_opt",
  "harness_run_argv",
  "facts_bundle_files",
  "facts_bundle",
  "own_private_dir",
  "default_prev_tier_dir",
  "web_build",
  "take_smoke_lock",
  "read_capture_end",
  "capture_pipeline_log",
  "use_tier_capture",
  "newest_deploy_id",
  "run_suite",
  "suite_status",
)

_PODMAN_STUB = r"""
case "$1" in
  ps)
    [ -z "${STUB_PS_RC:-}" ] || exit "$STUB_PS_RC"
    case "$*" in *"index .Labels"*)
      echo "Error: cannot index slice/array with type string" >&2
      exit 125 ;;
    esac
    echo "$*" >"$STUB_DIR/ps_args"
    svc=""
    for a in "$@"; do
      case "$a" in label=com.docker.compose.service=*) svc="${a##*=}" ;; esac
    done
    printf '%s\n' "${STUB_PS:-p_web_1 web
p_pipeline_1 pipeline
p_pipeline_2 pipeline}" | awk -v s="$svc" '$2 == s { print $1 }'
    ;;
  inspect)
    [ -z "${STUB_INSPECT_RC:-}" ] || exit "$STUB_INSPECT_RC"
    echo "${STUB_INSPECT}"
    ;;
  logs)
    echo "$*" >"$STUB_DIR/logs_args"
    echo "partial line"
    exit "${STUB_LOGS_RC:-0}"
    ;;
  exec)
    echo "$*" >"$STUB_DIR/exec_args"
    printf '%s\n' "${STUB_BUILD:-}"
    ;;
esac
"""


def _bash(
  tmp_path: Path, script: str, **env: str
) -> subprocess.CompletedProcess:
  """Source the lib in bash with stub commands and run ``script``.

  Args:
    tmp_path (Path): pytest temporary directory (stub bin lives here).
    script (str): Bash code run after sourcing the lib.
    **env (str): Extra environment for the stubs.

  Returns:
    subprocess.CompletedProcess: Finished bash (text mode).
  """
  stubs = tmp_path / "bin"
  if not stubs.exists():
    stubs.mkdir()
    for name, body in {
      "podman": _PODMAN_STUB,
      "getenforce": 'echo "$STUB_SELINUX"\nexit "${STUB_SELINUX_RC:-0}"\n',
      "flock": (
        'echo "$*" >>"$STUB_DIR/flock_args"\n'
        'case "$1" in -n) exit "${STUB_FLOCK_N_RC:-0}" ;; esac\n'
        'exit "${STUB_FLOCK_W_RC:-0}"\n'
      ),
    }.items():
      (stubs / name).write_text(f"#!/bin/sh\n{body}")
      (stubs / name).chmod(0o755)
  full_env = {
    "PATH": f"{stubs}:/usr/bin:/bin",
    "LANG": "C",
    "STUB_DIR": str(tmp_path),
    "STUB_INSPECT": f"{STARTED} {IMAGE}",
    **env,
  }
  return subprocess.run(
    [
      "bash",
      "-c",
      f'set -euo pipefail\nlog() {{ echo "log: $*" >&2; }}\n'
      f'source "{LIB}"\n{script}',
    ],
    env=full_env,
    capture_output=True,
    text=True,
    timeout=60,
    check=False,
  )


def _defined(text: str) -> set[str]:
  """Return the names of the shell functions a script defines.

  Args:
    text (str): Script text.

  Returns:
    set[str]: Function names.
  """
  return set(re.findall(r"^([a-z_]+)\(\) \{", text, re.MULTILINE))


@pytest.mark.parametrize("wrapper", WRAPPERS, ids=lambda p: p.name)
def test_wrapper_sources_the_lib_relative_to_itself(wrapper: Path) -> None:
  text = wrapper.read_text()
  line = 'source "$(dirname "${BASH_SOURCE[0]}")/lib/deploy_smoke_common.sh"'
  assert text.count(line) == 1
  assert text.index(line) < text.index("\nmain() {")


@pytest.mark.parametrize("wrapper", WRAPPERS, ids=lambda p: p.name)
def test_wrapper_finds_the_lib_from_another_cwd(
  wrapper: Path, tmp_path: Path
) -> None:
  result = subprocess.run(
    ["bash", str(wrapper), "--help"],
    cwd=tmp_path,
    capture_output=True,
    text=True,
    timeout=60,
    check=False,
  )
  assert result.returncode == 0, result.stderr
  assert "Usage:" in result.stdout


def test_shared_logic_lives_only_in_the_lib() -> None:
  lib = LIB.read_text()
  assert _defined(lib) == set(_FUNCTIONS)
  for wrapper in WRAPPERS:
    text = wrapper.read_text()
    assert not _defined(text) & set(_FUNCTIONS), wrapper.name
    for needle in (
      "podman inspect -f",
      "podman ps \\",
      "podman logs --",
      "StartedAt.Unix",
      "getenforce",
      "flock -",
      "build_identity.json",
      "readonly HARNESS_MOUNT",
      "readonly DEPLOY_MOUNT",
      "readonly DEPLOY_ID_RE",
      "readonly LOCK_WAIT_SEC",
      "${HARNESS_MOUNT}/",
      "PYTHONDONTWRITEBYTECODE",
    ):
      assert needle not in text, f"{wrapper.name}: {needle}"
  for needle in (
    "podman inspect -f",
    "podman ps \\",
    "podman logs --timestamps",
    "flock -n",
    "PYTHONDONTWRITEBYTECODE",
  ):
    assert lib.count(needle) == 1, needle


@pytest.mark.parametrize("path", (LIB, *WRAPPERS), ids=lambda p: p.name)
def test_scripts_parse(path: Path) -> None:
  result = subprocess.run(
    ["bash", "-n", str(path)], capture_output=True, text=True, check=False
  )
  assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="no shellcheck")
def test_scripts_pass_shellcheck() -> None:
  result = subprocess.run(
    ["shellcheck", str(LIB), *map(str, WRAPPERS)],
    cwd=CHECKOUT,
    capture_output=True,
    text=True,
    check=False,
  )
  assert result.returncode == 0, result.stdout


def test_pipeline_identity_reads_first_pipeline(tmp_path: Path) -> None:
  result = _bash(
    tmp_path,
    'pipeline_identity proj\necho "$PIPELINE|$WEB|$STARTED|$IMAGE|$RUNNING_ID"',
  )
  assert result.returncode == 0, result.stderr
  assert result.stdout.strip() == (
    f"p_pipeline_1|p_web_1|{STARTED}|{IMAGE}|20261130T080000Z-{IMAGE[:12]}"
  )
  ps = (tmp_path / "ps_args").read_text()
  assert "--filter label=com.docker.compose.project=proj" in ps


def test_compose_containers_selects_each_service_by_label_filter(
  tmp_path: Path,
) -> None:
  """Podman 6 renders ``.Labels`` in ``ps --format`` as a string.

  The stub fails like podman 6 on ``index .Labels`` (hpcperfstats01
  2026-12-18: HARNESS-NO-PIPELINE with the pipeline up), so the lookup
  must select each service by label filter.
  """
  result = _bash(
    tmp_path,
    'compose_containers proj\necho "$PIPELINE|$WEB|$RABBITMQ"',
    STUB_PS="p_rabbitmq_1 rabbitmq\np_web_1 web\np_pipeline_1 pipeline",
  )
  assert result.returncode == 0, result.stderr
  assert result.stdout.strip() == "p_pipeline_1|p_web_1|p_rabbitmq_1"
  ps = (tmp_path / "ps_args").read_text()
  assert "--filter label=com.docker.compose.service=rabbitmq" in ps


@pytest.mark.parametrize(
  "env",
  [
    {"STUB_PS_RC": "1"},
    {"STUB_PS": "p_web_1 web"},
    {"STUB_INSPECT_RC": "1"},
    {"STUB_INSPECT": f"notatime {IMAGE}"},
    {"STUB_INSPECT": f"{STARTED} sha256:{IMAGE}"},
  ],
  ids=["ps-fails", "no-pipeline", "inspect-fails", "bad-started", "bad-image"],
)
def test_pipeline_identity_fails_quietly(
  tmp_path: Path, env: dict[str, str]
) -> None:
  result = _bash(tmp_path, "pipeline_identity proj || echo rc=$?", **env)
  assert result.returncode == 0, result.stderr
  assert result.stdout.strip() == "rc=1"
  assert result.stderr == ""


@pytest.mark.parametrize(
  ("inspect", "rc"),
  [(f"{STARTED} {IMAGE}", 0), ("", 1), (f"x {IMAGE}", 1), (f"{STARTED} y", 2)],
)
def test_container_started_image_says_which_field_is_bad(
  tmp_path: Path, inspect: str, rc: int
) -> None:
  result = _bash(
    tmp_path,
    "rc=0; container_started_image c || rc=$?; echo $rc",
    STUB_INSPECT=inspect,
  )
  assert result.stdout.strip() == str(rc), result.stderr


@pytest.mark.parametrize(
  ("selinux", "rc", "mode", "bind"),
  [
    ("Enforcing", "0", "Enforcing", "z"),
    ("Permissive", "0", "Permissive", "z"),
    ("Disabled", "0", "Disabled", "rbind"),
    ("", "1", "unknown", "rbind"),
  ],
)
def test_selinux_bind_opt(
  tmp_path: Path, selinux: str, rc: str, mode: str, bind: str
) -> None:
  result = _bash(
    tmp_path,
    'selinux_bind_opt\necho "$SELINUX_MODE $BIND_OPT"',
    STUB_SELINUX=selinux,
    STUB_SELINUX_RC=rc,
  )
  assert result.stdout.strip() == f"{mode} {bind}", result.stderr


def test_selinux_bind_opt_without_getenforce(tmp_path: Path) -> None:
  result = _bash(
    tmp_path,
    'rm "$STUB_DIR/bin/getenforce"\n'
    'selinux_bind_opt\necho "$SELINUX_MODE $BIND_OPT"',
  )
  assert result.stdout.strip() == "Disabled rbind", result.stderr


def test_harness_run_argv_mounts_every_harness_dir(tmp_path: Path) -> None:
  result = _bash(
    tmp_path,
    "harness_run_argv /co z /host/dep /srv/deploy_smoke/x\n"
    'printf "%s\\n" "${HARNESS_ARGV[@]}"',
  )
  assert result.returncode == 0, result.stderr
  assert result.stdout.splitlines() == [
    "podman", "run", "--rm", "--network", "none", "--entrypoint", "python3",
    "--user", "0",
    "-e", "PYTHONPATH=/srv/sync_smoke_harness",
    "-e", "PYTHONDONTWRITEBYTECODE=1",
    "-v", "/co/tests/sync_smoke:/srv/sync_smoke_harness/sync_smoke:ro,z",
    "-v", "/co/tests/site_smoke:/srv/sync_smoke_harness/site_smoke:ro,z",
    "-v", "/co/tests/smoke_core:/srv/sync_smoke_harness/smoke_core:ro,z",
    "-v", "/co/tests/listend_smoke:/srv/sync_smoke_harness/listend_smoke:ro,z",
    "-v", "/co/tests/metrics_smoke:/srv/sync_smoke_harness/metrics_smoke:ro,z",
    "-v", "/host/dep:/srv/deploy_smoke/x:z",
  ]  # fmt: skip


def test_facts_bundle_joins_from_the_cwd_and_fails_on_a_missing_file(
  tmp_path: Path,
) -> None:
  tests = tmp_path / "co" / "tests"
  (tests / "smoke_core").mkdir(parents=True)
  (tests / "listend_smoke").mkdir()
  (tests / "smoke_core" / "collector_base.py").write_text("base = 1\n")
  (tests / "smoke_core" / "readonly_db.py").write_text("ro = 3\n")
  (tests / "listend_smoke" / "collect_facts.py").write_text("part = 2\n")
  script = f'cd "{tmp_path / "co"}"\nfacts_bundle "$PART"'
  result = _bash(tmp_path, script, PART="listend")
  assert result.returncode == 0, result.stderr
  assert result.stdout == "base = 1\nro = 3\npart = 2\n"
  result = _bash(tmp_path, script, PART="sync")
  assert result.returncode != 0
  assert "tests/sync_smoke/collect_facts.py" in result.stderr


def test_harness_dirs_exist_in_the_checkout() -> None:
  result = subprocess.run(
    ["bash", "-c", f'source "{LIB}"; printf "%s\\n" "${{HARNESS_DIRS[@]}}"'],
    capture_output=True,
    text=True,
    check=True,
  )
  for name in result.stdout.split():
    assert (CHECKOUT / "tests" / name / "__init__.py").is_file(), name


def test_newest_deploy_id_skips_non_deploy_entries(tmp_path: Path) -> None:
  root = tmp_path / "root"
  for name in (
    "20261130T000000Z-0123456789ab",
    "20261201T000000Z-0123456789ab",
    "zz-not-a-deploy",
  ):
    (root / name).mkdir(parents=True)
  (root / "20261202T000000Z-0123456789ab").symlink_to(root / "zz-not-a-deploy")
  result = _bash(tmp_path, f'newest_deploy_id "{root}"; echo')
  assert result.stdout.strip() == "20261201T000000Z-0123456789ab"
  empty = _bash(
    tmp_path, f'x="$(newest_deploy_id "{tmp_path}/none")"; echo "[$x]"'
  )
  assert empty.stdout.strip() == "[]"


def test_suite_status_falls_back_to_saved_suite_md(tmp_path: Path) -> None:
  deploy = tmp_path / "root" / "20261130T000000Z-0123456789ab"
  deploy.mkdir(parents=True)
  (deploy / "suite.md").write_text("# Suite\n- Overall exit: 2\n")
  result = _bash(
    tmp_path,
    f'SUITE_ROOT="{tmp_path}/root"\n'
    "suite_status proj 20261130T000000Z-0123456789ab\n"
    'echo "code=$STATUS_CODE"',
    STUB_PS="p_web_1 web",
  )
  assert result.stdout.splitlines() == [
    "# Suite",
    "- Overall exit: 2",
    "code=2",
  ], result.stderr
  assert "overdue tiers not recomputed" in result.stderr
  missing = _bash(
    tmp_path,
    f'SUITE_ROOT="{tmp_path}/root"\nsuite_status proj other\n'
    'echo "code=$STATUS_CODE"',
    STUB_PS="p_web_1 web",
  )
  assert missing.stdout.strip() == "code=3"
  assert "no suite.md in" in missing.stderr


def test_own_private_dir_creates_resolves_and_refuses(tmp_path: Path) -> None:
  target = tmp_path / "a" / "b"
  result = _bash(tmp_path, f'own_private_dir "{target}"; echo "$OWNED_DIR"')
  assert result.stdout.strip() == str(target.resolve()), result.stderr
  assert target.stat().st_mode & 0o777 == 0o700
  link = tmp_path / "link"
  link.symlink_to(target)
  refused = _bash(tmp_path, f'own_private_dir "{link}" || echo rc=$?')
  assert refused.stdout.strip() == "rc=1"


@pytest.mark.parametrize(
  ("tier", "dirs", "expected"),
  [
    ("t0", ["listend_t0"], ""),
    ("t1", ["listend_t0"], "listend_t0"),
    ("t2", ["listend_t0", "listend_t1"], "listend_t1"),
    ("t2", ["listend_t0", "sync_t1"], "listend_t0"),
    ("t1", ["sync_t0"], ""),
  ],
)
def test_default_prev_tier_dir_is_per_part(
  tmp_path: Path, tier: str, dirs: list[str], expected: str
) -> None:
  deploy = tmp_path / "d"
  for name in dirs:
    (deploy / name).mkdir(parents=True)
  result = _bash(
    tmp_path,
    f'TIER={tier}; DEPLOY_DIR="{deploy}"; PREV_TIER_DIR=""\n'
    'default_prev_tier_dir listend; echo "[${PREV_TIER_DIR##*/}]"',
  )
  assert result.stdout.strip() == f"[{expected}]", result.stderr


def test_web_build_reads_the_commit_or_nothing(tmp_path: Path) -> None:
  script = 'WEB="$W"; echo "[$(web_build)]"'
  build = '{"commit": "c0ffee1234567", "built_at": "x"}'
  result = _bash(tmp_path, script, W="p_web_1", STUB_BUILD=build)
  assert result.stdout.strip() == "[c0ffee1234567]", result.stderr
  assert (tmp_path / "exec_args").read_text().split() == [
    "exec",
    "p_web_1",
    "cat",
    "/home/hpcperfstats/hpcperfstats/site/build_identity.json",
  ]
  assert _bash(tmp_path, script, W="").stdout.strip() == "[]"


@pytest.mark.parametrize(
  ("env", "rc", "flock_calls"),
  [
    ({}, "0", ["-n 9"]),
    ({"STUB_FLOCK_N_RC": "1"}, "0", ["-n 9", "-w 600 9"]),
    (
      {"STUB_FLOCK_N_RC": "1", "STUB_FLOCK_W_RC": "1"},
      "2",
      ["-n 9", "-w 600 9"],
    ),
  ],
  ids=["free", "waited", "busy"],
)
def test_take_smoke_lock(
  tmp_path: Path, env: dict[str, str], rc: str, flock_calls: list[str]
) -> None:
  lock = tmp_path / "smoke.lock"
  result = _bash(
    tmp_path,
    'rc=0; take_smoke_lock 0 || rc=$?; echo "$rc $LOCK_PATH"',
    HPC_SITE_SMOKE_LOCK=str(lock),
    **env,
  )
  assert result.stdout.strip() == f"{rc} {lock}", result.stderr
  assert (tmp_path / "flock_args").read_text().splitlines() == flock_calls
  assert lock.exists()
  assert ("waiting up to 10 min" in result.stderr) == (len(flock_calls) == 2)


def test_take_smoke_lock_default_paths(tmp_path: Path) -> None:
  script = 'take_smoke_lock "$U" >/dev/null 2>&1 || true; echo "$LOCK_PATH"'
  root = _bash(tmp_path, script, U="0")
  assert root.stdout.strip() == "/run/hpcperfstats-site-smoke.lock"
  user = _bash(tmp_path, script, U="1000", XDG_RUNTIME_DIR=str(tmp_path))
  assert user.stdout.strip() == f"{tmp_path}/hpcperfstats-site-smoke.lock"


@pytest.mark.parametrize(
  ("text", "ok"),
  [("1795860000\n", True), ("soon\n", False), ("", False), (None, False)],
)
def test_read_capture_end(tmp_path: Path, text: str | None, ok: bool) -> None:
  path = tmp_path / "end"
  if text is not None:
    path.write_text(text)
  result = _bash(
    tmp_path, f'read_capture_end "{path}" && echo "ok $CAPTURE_END" || echo no'
  )
  assert result.stdout.strip() == ("ok 1795860000" if ok else "no")


def test_capture_pipeline_log_writes_log_and_end(tmp_path: Path) -> None:
  log, end = tmp_path / "p.log", tmp_path / "p.log_capture_end"
  result = _bash(
    tmp_path,
    f'umask 022; capture_pipeline_log p_pipeline_1 123 "{log}" "{end}"',
  )
  assert result.returncode == 0, result.stderr
  assert (tmp_path / "logs_args").read_text().split() == [
    "logs",
    "--timestamps",
    "--since",
    "123",
    "p_pipeline_1",
  ]
  assert log.read_text() == "partial line\n"
  assert log.stat().st_mode & 0o777 == 0o600
  assert int(end.read_text()) > STARTED - 10**8


def test_capture_pipeline_log_failure_leaves_no_log(tmp_path: Path) -> None:
  log, end = tmp_path / "p.log", tmp_path / "p.log_capture_end"
  result = _bash(
    tmp_path,
    f'capture_pipeline_log c 1 "{log}" "{end}" || echo rc=$?',
    STUB_LOGS_RC="1",
  )
  assert result.stdout.strip() == "rc=1"
  assert not log.exists()
  assert not end.exists()


def test_use_tier_capture_links_log_and_end(tmp_path: Path) -> None:
  deploy = tmp_path / "d"
  (deploy / "listend_t0").mkdir(parents=True)
  log = deploy / "pipeline_t0.log"
  log.write_text("line\n")
  (deploy / "pipeline_t0.log_capture_end").write_text("1795860000\n")
  result = _bash(
    tmp_path, f'use_tier_capture "{log}" "{deploy}" "{deploy}/listend_t0"'
  )
  assert result.returncode == 0, result.stderr
  tier = deploy / "listend_t0"
  assert (tier / "pipeline.log").stat().st_ino == log.stat().st_ino
  assert (tier / "log_capture_end").read_text() == "1795860000\n"


@pytest.mark.parametrize("case", ["outside", "no-end", "bad-end", "missing"])
def test_use_tier_capture_refuses_a_non_capture(
  tmp_path: Path, case: str
) -> None:
  deploy = tmp_path / "d"
  (deploy / "x_t0").mkdir(parents=True)
  log = (tmp_path if case == "outside" else deploy) / "pipeline_t0.log"
  if case != "missing":
    log.write_text("line\n")
  if case != "no-end":
    end = "nope\n" if case == "bad-end" else "1795860000\n"
    Path(f"{log}_capture_end").write_text(end)
  result = _bash(
    tmp_path,
    f'use_tier_capture "{log}" "{deploy}" "{deploy}/x_t0" || echo rc=$?',
  )
  assert result.stdout.strip() == "rc=1", result.stderr
  assert not (deploy / "x_t0" / "pipeline.log").exists()
