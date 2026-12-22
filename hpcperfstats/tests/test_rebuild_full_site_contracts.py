"""Non-PGO contracts formerly colocated with deleted test_pgo_namespaces.py."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest


def _repo_root() -> Path:
  return Path(__file__).resolve().parents[2]


def test_docker_compose_example_keeps_stack_image_names() -> None:
  example = (_repo_root() / "docker-compose.yaml.example").read_text()
  assert (
    sum(1 for line in example.splitlines() if line.strip() == "services:") == 1
  )
  assert (
    "image: hpcperfstats\n" in example or "    image: hpcperfstats\n" in example
  )
  assert "image: hpcperfstats-proxy" in example
  # The db image comes from the defaults; a site db_pg18 stub is refused.
  assert "hpcperfstats-db" not in example
  assert "db_pg18:" not in example


def test_rebuild_full_site_compose_down_before_up() -> None:
  script = (_repo_root() / "scripts" / "rebuild_full_site.sh").read_text()
  assert "compose_down_project" in script
  assert "down --remove-orphans" in script
  assert 'down -t "${timeout}"' not in script
  assert "HPCPERFSTATS_COMPOSE_DOWN_TIMEOUT:-30" not in script
  assert "up -d --force-recreate" not in script
  assert "up -d --no-build" in script
  # The only profiled up is the db_pg18 restart, gated on it having run before.
  profiled_up = [
    line
    for line in script.splitlines()
    if "--profile" in line and " up " in line
  ]
  assert len(profiled_up) == 1, profiled_up
  restart = _script_fn("restart_db_pg18_if_it_was_running")
  assert profiled_up[0] in restart
  assert restart.index('"${PG18_WAS_RUNNING}" -eq 1') < restart.index(
    profiled_up[0]
  )
  assert "PG18_PROFILE" not in script
  down_pos = script.index("compose_down_project")
  up_pos = script.index("compose_up_project_stack()")
  assert down_pos < up_pos
  assert "wait_for_compose_service_running" in script
  run_stack = script[script.index("run_stack_up_and_verify()") :]
  run_stack_end = run_stack.index("\n\n", run_stack.index("UP_COMPLETED=1"))
  assert "up_db_pg18" not in run_stack[:run_stack_end]


def test_compose_ensure_local_stack_image_tags_splits_canonical_and_alias() -> (
  None
):
  helpers = (
    _repo_root() / "scripts" / "lib" / "compose_frontend_helpers.sh"
  ).read_text()
  start = helpers.index("compose_ensure_local_stack_image_tags()")
  block = helpers[start : start + 500]
  assert "while read -r canonical alias" in block
  assert "IFS= read -r canonical alias" not in block


def test_rebuild_full_site_refuses_legacy_pgo_flags() -> None:
  script = (_repo_root() / "scripts" / "rebuild_full_site.sh").read_text()
  assert "custom Clang host profiling was removed" in script
  assert "PGO" + "_PHASE" not in script
  assert "source" not in script or ("pgo_" + "lib.sh") not in script


def test_rebuild_full_site_builds_guard1_db_and_requires_plain_db() -> None:
  script = (_repo_root() / "scripts" / "rebuild_full_site.sh").read_text()
  assert "DB_IMAGE=hpcperfstats-db:guard1" in script
  assert '-t "${DB_IMAGE}"' in _script_fn("compose_build_db_image")
  assert "compose_primary_db_service" not in script
  assert "pg15-retired" not in script
  required = script[script.index("local -a required=") :].splitlines()[0]
  assert required.strip() == (
    "local -a required=(web pipeline valkey proxy db rabbitmq)"
  )


def test_rebuild_full_site_preflight_runs_before_build_and_shutdown() -> None:
  script = (_repo_root() / "scripts" / "rebuild_full_site.sh").read_text()
  main = _script_fn("main")
  assert main.index("preflight") < main.index("compose_build_all_images")
  pre = _script_fn("preflight")
  assert "DRY_RUN" not in pre
  assert "pipeline_supervisor_shutdown" not in pre
  up = _script_fn("compose_up_project_stack")
  assert up.index("compose_down_project") < up.index("db_bind_containers_stop")
  assert up.index("db_bind_containers_stop") < up.index("up -d --no-build")
  assert "podman stop -t 3600" in script


def _script_fn(name: str) -> str:
  script = (_repo_root() / "scripts" / "rebuild_full_site.sh").read_text()
  start = script.index(f"{name}() {{")
  return script[start : script.index("\n}\n", start) + 3]


def _script_vars(prefix: str) -> str:
  """The script's top-level ``<prefix>*=`` assignments, as shipped."""
  script = (_repo_root() / "scripts" / "rebuild_full_site.sh").read_text()
  lines = re.findall(rf"^{prefix}\w+=.*$", script, re.M)
  assert lines, prefix
  return "\n".join(lines) + "\n"


def test_rebuild_full_site_down_stops_db_pg18_gracefully(
  tmp_path: Path,
) -> None:
  """Regression: down without the profile SIGKILLed db_pg18 mid checkpoint.

  podman-compose leaves profile services out of its graceful
  ``stop -t <stop_grace_period>`` list; --remove-orphans then ran a bare
  ``podman stop`` at podman's default timeout on db_pg18.
  """
  import subprocess

  log = tmp_path / "calls.log"
  prog = (
    "set -euo pipefail\n"
    'fake_compose() { echo "$@" >> "$FAKE_LOG"; }\n'
    "PODMAN_COMPOSE=(fake_compose -p hpcperfstats)\n"
    'fake_podman() { [[ "$1" == ps ]]; }\n'
    "PODMAN=(fake_podman)\n"
    "PG18_SERVICE=db_pg18\n"
    "PG18_WAS_RUNNING=0\n"
    "HPCPERFSTATS_COMPOSE_PROJECT=hpcperfstats\n"
    "DRY_RUN=0\n"
    "pipeline_supervisor_shutdown() { :; }\n"
    "previous_pipeline_resolve_archive_dir() { :; }\n"
    "previous_pipeline_capture() { :; }\n"
    + _script_vars("STUCK_STOP_")
    + _script_vars("PG18_ONESHOT_")
    + "declare -A PG18_ONESHOT_RECIPE=()\n"
    + _script_fn("run_cmd")
    + _script_fn("compose_service_container_name")
    + _script_fn("stuck_stop_read_tasks")
    + _script_fn("stuck_stop_sample")
    + _script_fn("stuck_stop_sampler")
    + _script_fn("compose_stop_pipeline_with_capture")
    + _script_fn("pg18_oneshot_stop_running")
    + _script_fn("compose_down_project")
    + "compose_down_project\n"
  )
  proc = subprocess.run(
    ["bash", "-c", prog],
    capture_output=True,
    text=True,
    env={"FAKE_LOG": str(log), "PATH": "/usr/bin:/bin"},
    check=False,
  )
  assert proc.returncode == 0, proc.stderr
  assert log.read_text() == (
    "-p hpcperfstats stop pipeline\n"
    "-p hpcperfstats --profile pg18-migrate down --remove-orphans\n"
  )


def _run_socket_check(tmp_path: Path, missing_in: str) -> tuple[int, str]:
  """Run the real function body with a fake podman; ``missing_in`` lacks the socket."""
  import subprocess

  fake = tmp_path / "podman"
  fake.write_text(
    "#!/bin/sh\n"
    'echo "$@" >> "$FAKE_LOG"\n'
    '[ "$1" = logs ] && exit 0\n'
    f'case "$2" in *_{missing_in}_1) exit 1 ;; esac\n'
    "exit 0\n"
  )
  fake.chmod(0o755)
  log = tmp_path / "calls.log"
  prog = (
    "set -euo pipefail\n"
    f"PODMAN=({fake})\n"
    "HPCPERFSTATS_COMPOSE_PROJECT=hpcperfstats\n"
    "HPCPERFSTATS_STACK_VERIFY_WAIT_TIMEOUT=0\n"
    "compose_service_container_name() { printf '%s_%s_1' "
    '"${HPCPERFSTATS_COMPOSE_PROJECT}" "$1"; }\n'
    "sleep() { :; }\n"
    + _script_fn("verify_postgres_socket_shared")
    + "verify_postgres_socket_shared\n"
  )
  proc = subprocess.run(
    ["bash", "-c", prog],
    capture_output=True,
    text=True,
    env={"FAKE_LOG": str(log), "PATH": "/usr/bin:/bin"},
    check=False,
  )
  calls = log.read_text() if log.exists() else ""
  return proc.returncode, proc.stderr + "\n" + calls


def test_rebuild_full_site_socket_check_passes_when_web_and_pipeline_see_it(
  tmp_path: Path,
) -> None:
  rc, out = _run_socket_check(tmp_path, missing_in="nobody")
  assert rc == 0, out
  assert "exec hpcperfstats_web_1 test -S /run/postgresql/.s.PGSQL.5432" in out
  assert (
    "exec hpcperfstats_pipeline_1 test -S /run/postgresql/.s.PGSQL.5432" in out
  )


def test_rebuild_full_site_socket_check_fails_when_pipeline_lacks_socket(
  tmp_path: Path,
) -> None:
  """Regression: a pipeline without the shared socket volume still 'runs'.

  It waits forever in supervisor_startup.sh, so the running-state check alone
  reported a good rebuild.
  """
  rc, out = _run_socket_check(tmp_path, missing_in="pipeline")
  assert rc == 1, out
  assert "pipeline cannot see the db socket" in out
  assert "postgres_runtime" in out
  assert "logs --tail 20 hpcperfstats_pipeline_1" in out


def test_rebuild_full_site_runs_socket_check_after_running_check() -> None:
  script = (_repo_root() / "scripts" / "rebuild_full_site.sh").read_text()
  run_stack = script[script.index("run_stack_up_and_verify() {") :]
  run_stack = run_stack[: run_stack.index("\n}\n")]
  assert run_stack.index("verify_default_stack_running") < run_stack.index(
    "verify_postgres_socket_shared"
  )
  assert "compose_bind_volumes_verify_mounted" in run_stack
  # Full down + up recreates db/web/pipeline together (no partial recreate).
  assert "down --remove-orphans" in script
  assert "up -d --no-build" in script


def test_stuck_stop_sample_after_is_sync_timedb_stopwaitsecs() -> None:
  """The sampler prints from supervisord's SIGKILL of sync_timedb, and only reads.

  A task still alive stopwaitsecs after supervisorctl shutdown outlived that
  SIGKILL, so the clock starts before the shutdown request. Nothing is sent
  to the pipeline: ``kill -0`` only probes the rebuild script and the one real
  ``kill`` ends the sampler itself. The root-only ``/proc/<pid>/stack`` is
  never read.
  """
  conf = (_repo_root() / "services-conf" / "supervisord.conf").read_text()
  program = conf[conf.index("[program:sync_timedb]") :]
  program = program[: program.index("\n[", 1)]
  wait = re.search(r"^stopwaitsecs=(\d+)$", program, re.M)
  assert wait, program
  assert f"STUCK_STOP_SAMPLE_AFTER_S={wait.group(1)}\n" in _script_vars(
    "STUCK_STOP_"
  )
  body = "".join(
    _script_fn(fn)
    for fn in (
      "compose_stop_pipeline_with_capture",
      "stuck_stop_sampler",
      "stuck_stop_sample",
      "stuck_stop_read_tasks",
    )
  )
  assert re.findall(r"\bkill\b.*", body) == [
    'kill "${sampler_pid}" 2>/dev/null || true',
    'kill -0 "$$" 2>/dev/null \\',
  ]
  assert "/stack" not in body
  down = _script_fn("compose_down_project")
  assert down.index('shutdown_at="${SECONDS}"') < down.index(
    "pipeline_supervisor_shutdown"
  )
  assert 'compose_stop_pipeline_with_capture "${shutdown_at}"' in down


def test_stuck_stop_capture_fields_readable_rootless() -> None:
  """State and wchan of a task in a rootless container are readable from the host.

  The stuck-stop sampler runs as the rebuild user, without root, so it can only
  name a stuck task's wait if ``/proc/<pid>/task/<tid>/stat`` and ``wchan`` of a
  container task pass the host's permission checks. Runs the shipped sampling
  against a sleeping container in the isolated hpcperfstats-test project: the
  first sample has no previous one, so it prints the sleeping task (with its
  real wchan symbol); a second, unchanged sample prints nothing. Skips
  when podman, the rootless /data runtime or the local pipeline image is
  missing, or the host cannot start a container.
  """
  if shutil.which("podman") is None:
    pytest.skip("podman is not installed")
  repo = _repo_root()
  name = f"hpcperfstats-test_stuckcap_{uuid.uuid4().hex[:12]}"
  image = "localhost/hpcperfstats:latest"
  prog = (
    "set -uo pipefail\n"
    f'source "{repo}/scripts/lib/podman_runtime.sh"\n'
    "podman_runtime_require >&2 || exit 75\n"
    f"podman image exists {image} || exit 76\n"
    f"trap 'podman rm -f -t 0 {name} >/dev/null 2>&1' EXIT\n"
    f"podman run -d --rm --name {name} --network none"
    " --label io.podman.compose.project=hpcperfstats-test"
    f" --entrypoint sleep {image} 300 >/dev/null || exit 77\n"
    + _script_vars("STUCK_STOP_")
    + _script_fn("stuck_stop_read_tasks")
    + _script_fn("stuck_stop_sample")
    + f"cgroup=$(podman inspect --format '{{{{.State.CgroupPath}}}}' {name})\n"
    "for _ in $(seq 50); do\n"
    '  out=$(stuck_stop_read_tasks "${cgroup}")\n'
    '  [[ "${out}" == *"comm=sleep state=S "* ]] && break\n'
    "  sleep 0.1\n"
    "done\n"
    "declare -A STUCK_STOP_PREV=()\n"
    'stuck_stop_sample "${cgroup}" 1 first 2>&1\n'
    'stuck_stop_sample "${cgroup}" 1 second 2>&1\n'
  )
  try:
    proc = subprocess.run(
      ["bash", "-c", prog],
      capture_output=True,
      text=True,
      env={**os.environ, "HPCPERFSTATS_COMPOSE_PROJECT": "hpcperfstats-test"},
      timeout=120,
      check=False,
    )
  finally:
    subprocess.run(
      ["podman", "rm", "-f", "-t", "0", name], capture_output=True, check=False
    )
  reasons = {
    75: "rootless /data podman runtime unavailable",
    76: f"{image} is not built on this host",
    77: "this host cannot start a rootless container",
  }
  if proc.returncode in reasons:
    pytest.skip(f"{reasons[proc.returncode]}: {proc.stderr.strip()[-300:]}")
  assert proc.returncode == 0, proc.stderr
  first, sep, second = proc.stdout.partition("second; ")
  assert sep and second == "tasks seen=1 printed=0\n", proc.stdout
  assert first.startswith("first; tasks seen=1 printed=1\n"), proc.stdout
  match = re.search(
    r"^stuck_stop_task pid=\d+ tid=\d+ comm=sleep state=S wchan=(\S+)$",
    first,
    re.M,
  )
  assert match, proc.stdout + proc.stderr
  assert match.group(1) not in ("0", "?"), proc.stdout


_COPY_CMD = [
  "-u",
  "/migrate/pg18_host_data_chunk_copy.py",
  "--source-host",
  "db",
  "--target-host",
  "db18",
  "--state-file",
  "/hpcperfstats/pg18_migrate/state.json",
  "--workers",
  "4",
]


def _oneshot_inspect(entrypoint: object, mounts: list[dict]) -> str:
  """podman inspect JSON of a running copy container started by compose run."""
  import json

  return json.dumps(
    [
      {
        "Config": {
          "Entrypoint": entrypoint,
          "Cmd": _COPY_CMD,
          "Env": ["PATH=/usr/bin", "PGPASSWORD=s3cret value"],
          "Labels": {"com.docker.compose.service": "web"},
        },
        "Mounts": mounts,
      }
    ]
  )


def _run_oneshot_cycle(
  tmp_path: Path,
  inspect_json: str,
  running: str = "true",
  run_fails: bool = False,
  pg18_was_running: int = 1,
  indexes_json: str = "",
) -> tuple[int, str, list[str]]:
  """Run the shipped down + restart functions against a fake podman/compose.

  ``indexes_json``, when set, makes hpcperfstats_pg18_indexes run as well.
  """
  (tmp_path / "hpcperfstats_pg18_copy.json").write_text(inspect_json)
  if indexes_json:
    (tmp_path / "hpcperfstats_pg18_indexes.json").write_text(indexes_json)
  log = tmp_path / "calls.log"
  prog = (
    "set -euo pipefail\n"
    'fake_compose() { echo "compose $*" >> "$FAKE_LOG";'
    ' [[ "$*" != *" run "* || "$FAKE_RUN_FAILS" == 0 ]]; }\n'
    "PODMAN_COMPOSE=(fake_compose -p hpcperfstats)\n"
    "fake_podman() {\n"
    '  case "$1" in\n'
    "    ps) return 0 ;;\n"
    '    inspect) if [[ "$2" == --format ]]; then\n'
    '        [[ "$4" == hpcperfstats_pg18_copy ]] && echo "$FAKE_RUNNING"\n'
    '        [[ -f "$FAKE_DIR/$4.json" && "$4" != *copy ]] && echo true\n'
    "        return 0\n"
    '      fi; cat "$FAKE_DIR/$2.json" ;;\n'
    '    *) echo "podman $*" >> "$FAKE_LOG" ;;\n'
    "  esac\n"
    "}\n"
    "PODMAN=(fake_podman)\n"
    "compose_yaml_python() { echo python3; }\n"
    "sleep() { :; }\n"
    "PG18_SERVICE=db_pg18\n"
    f"PG18_WAS_RUNNING={pg18_was_running}\n"
    "HPCPERFSTATS_COMPOSE_PROJECT=hpcperfstats\n"
    "DRY_RUN=0\n"
    "pipeline_supervisor_shutdown() { :; }\n"
    "previous_pipeline_resolve_archive_dir() { :; }\n"
    "previous_pipeline_capture() { :; }\n"
    "compose_stop_pipeline_with_capture() {"
    ' echo "compose stop pipeline" >> "$FAKE_LOG"; }\n'
    + _script_vars("PG18_ONESHOT_")
    + "declare -A PG18_ONESHOT_RECIPE=()\n"
    + _script_fn("run_cmd")
    + _script_fn("compose_service_container_name")
    + _script_fn("pg18_oneshot_recipe")
    + _script_fn("pg18_oneshot_stop_running")
    + _script_fn("pg18_oneshot_restart_saved")
    + _script_fn("compose_down_project")
    + "compose_down_project || exit 3\n"
    + "pg18_oneshot_restart_saved\n"
    + 'echo "unrestarted=[${PG18_ONESHOT_UNRESTARTED}]"\n'
  )
  proc = subprocess.run(
    ["bash", "-c", prog],
    capture_output=True,
    text=True,
    env={
      "FAKE_LOG": str(log),
      "FAKE_DIR": str(tmp_path),
      "FAKE_RUNNING": running,
      "FAKE_RUN_FAILS": "1" if run_fails else "0",
      "PATH": "/usr/bin:/bin",
    },
    check=False,
  )
  calls = log.read_text().splitlines() if log.exists() else []
  return proc.returncode, proc.stdout + proc.stderr, calls


_MIGRATE_BIND = [
  {"Destination": "/hpcperfstats", "Source": "/data/site_data"},
  {"Destination": "/migrate", "Source": "/site/check out/scripts"},
]


@pytest.mark.parametrize(
  "entrypoint", [["/usr/local/bin/python3"], "/usr/local/bin/python3"]
)
def test_rebuild_restarts_running_pg18_copy_with_its_command(
  tmp_path: Path, entrypoint: object
) -> None:
  """Regression: rebuild_full_site.sh's down removed the running PG18 copy.

  The copy is a podman-compose run container, so --remove-orphans deleted it
  and every rebuild needed a hand restart. It is now stopped before the
  pipeline and started again after db_pg18 with the same service, entrypoint,
  /migrate bind, PGPASSWORD and arguments, restart off. The password never
  reaches the printed command.
  """
  rc, out, calls = _run_oneshot_cycle(
    tmp_path, _oneshot_inspect(entrypoint, _MIGRATE_BIND)
  )
  assert rc == 0, out
  run = (
    "compose -p hpcperfstats --profile pg18-migrate run -d --no-deps"
    " --name hpcperfstats_pg18_copy -e PGPASSWORD=s3cret value"
    " -v /site/check out/scripts:/migrate:ro"
    " --entrypoint /usr/local/bin/python3 web " + " ".join(_COPY_CMD)
  )
  assert calls == [
    "podman stop -t 30 hpcperfstats_pg18_copy",
    "compose stop pipeline",
    "compose -p hpcperfstats --profile pg18-migrate down --remove-orphans",
    "podman rm -f hpcperfstats_pg18_copy",
    run,
    "podman update --restart=no hpcperfstats_pg18_copy",
  ], calls
  assert "s3cret" not in out
  assert "PGPASSWORD=\\<redacted\\>" in out
  assert "unrestarted=[]" in out


def test_rebuild_leaves_stopped_pg18_copy_down(tmp_path: Path) -> None:
  """A copy that had exited or was stopped by hand is not started again."""
  rc, out, calls = _run_oneshot_cycle(
    tmp_path,
    _oneshot_inspect(["/usr/local/bin/python3"], _MIGRATE_BIND),
    running="false",
  )
  assert rc == 0, out
  assert calls == [
    "compose stop pipeline",
    "compose -p hpcperfstats --profile pg18-migrate down --remove-orphans",
  ], calls


def test_rebuild_refuses_before_any_stop_when_copy_recipe_unreadable(
  tmp_path: Path,
) -> None:
  """A running copy without its /migrate bind cannot be restarted the same way.

  The rebuild stops before the copy or the pipeline is touched, so nothing
  is lost.
  """
  rc, out, calls = _run_oneshot_cycle(
    tmp_path,
    _oneshot_inspect(["/usr/local/bin/python3"], _MIGRATE_BIND[:1]),
  )
  assert rc == 3, out
  assert "no entrypoint, /migrate bind or compose service" in out
  assert calls == [], calls


def test_rebuild_pg18_copy_restart_failure_warns_and_goes_on(
  tmp_path: Path,
) -> None:
  """Every start attempt failing names the copy for a hand restart.

  The rebuild still reaches its summary and deploy smoke (rc 0): the stack is
  up and the copy's state file is intact.
  """
  rc, out, calls = _run_oneshot_cycle(
    tmp_path,
    _oneshot_inspect(["/usr/local/bin/python3"], _MIGRATE_BIND),
    run_fails=True,
  )
  assert rc == 0, out
  assert sum(" run -d " in c for c in calls) == 3, calls
  assert not any("update --restart=no" in c for c in calls), calls
  assert "hpcperfstats_pg18_copy not restarted; start it by hand" in out
  assert "unrestarted=[ hpcperfstats_pg18_copy]" in out


def test_rebuild_does_not_restart_copy_without_db_pg18(tmp_path: Path) -> None:
  """A copy recorded while db_pg18 was not running has no target: report it."""
  rc, out, calls = _run_oneshot_cycle(
    tmp_path,
    _oneshot_inspect(["/usr/local/bin/python3"], _MIGRATE_BIND),
    pg18_was_running=0,
  )
  assert rc == 0, out
  assert not any(" run -d " in c for c in calls), calls
  assert "was running without db_pg18; not restarted" in out
  assert "unrestarted=[ hpcperfstats_pg18_copy]" in out


def test_rebuild_stops_no_oneshot_when_any_recipe_unreadable(
  tmp_path: Path,
) -> None:
  """All recipes are read before any one-shot container is stopped.

  With a good copy and an index restore missing its /migrate bind, nothing
  is stopped, so the copy is not left stopped by a refused rebuild.
  """
  rc, out, calls = _run_oneshot_cycle(
    tmp_path,
    _oneshot_inspect(["/usr/local/bin/python3"], _MIGRATE_BIND),
    indexes_json=_oneshot_inspect(
      ["/usr/local/bin/python3"], _MIGRATE_BIND[:1]
    ),
  )
  assert rc == 3, out
  assert calls == [], calls


def test_pg18_oneshot_recipe_reads_real_podman_inspect(tmp_path: Path) -> None:
  """The recipe parser reads this host's real podman inspect JSON shape.

  Starts a container the way the operator starts the copy (compose service
  label, --entrypoint, /migrate bind, PGPASSWORD) and checks every recorded
  field. Skips when podman, the rootless /data runtime or the local web image
  is missing, or the host cannot start a container.
  """
  if shutil.which("podman") is None:
    pytest.skip("podman is not installed")
  repo = _repo_root()
  name = f"hpcperfstats-test_oneshot_{uuid.uuid4().hex[:12]}"
  image = "localhost/hpcperfstats:latest"
  prog = (
    "set -uo pipefail\n"
    f'source "{repo}/scripts/lib/podman_runtime.sh"\n'
    "podman_runtime_require >&2 || exit 75\n"
    f"podman image exists {image} || exit 76\n"
    f"trap 'podman rm -f -t 0 {name} >/dev/null 2>&1' EXIT\n"
    f"podman run -d --rm --name {name} --network none"
    " --label io.podman.compose.project=hpcperfstats-test"
    " --label com.docker.compose.service=web -e PGPASSWORD=pw"
    f" -v {tmp_path}:/migrate:ro --entrypoint sleep {image} 300 1"
    " >/dev/null || exit 77\n"
    "PODMAN=(podman)\n"
    "compose_yaml_python() { echo python3; }\n"
    + _script_fn("pg18_oneshot_recipe")
    + f'eval "f=($(pg18_oneshot_recipe {name}))"\n'
    + 'printf "%s|" "${f[@]}"\n'
  )
  try:
    proc = subprocess.run(
      ["bash", "-c", prog],
      capture_output=True,
      text=True,
      env={**os.environ, "HPCPERFSTATS_COMPOSE_PROJECT": "hpcperfstats-test"},
      timeout=120,
      check=False,
    )
  finally:
    subprocess.run(
      ["podman", "rm", "-f", "-t", "0", name], capture_output=True, check=False
    )
  reasons = {
    75: "rootless /data podman runtime unavailable",
    76: f"{image} is not built on this host",
    77: "this host cannot start a rootless container",
  }
  if proc.returncode in reasons:
    pytest.skip(f"{reasons[proc.returncode]}: {proc.stderr.strip()[-300:]}")
  assert proc.returncode == 0, proc.stderr
  assert proc.stdout == f"pw|web|sleep|{tmp_path}|300|1|", proc.stdout
