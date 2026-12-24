"""rebuild_full_site.sh db guards, run end to end against fake podman tools.

The real script and its libs are copied into a temp tree next to a fixture
docker-compose.yaml; ``podman``, ``podman-compose``, ``flock`` and ``sleep``
are shell stubs on PATH that log every call and answer from a state dir.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
PROJECT = "hpcperfstats"
HUB_PG15 = "docker.io/timescale/timescaledb:2.28.3-pg15"
PG18_IMAGE = "hpcperfstats-db:guard1"
LEGACY = "docker-compose.pg15-primary.yaml"

FAKE_PODMAN = r"""#!/bin/bash
echo "podman $*" >> "$FAKE_LOG"
S=$FAKE_STATE
cmd=$1
shift
case $cmd in
  info) echo "${FAKE_ROOTLESS:-false}" ;;
  unshare) exec "$@" ;;
  inspect)
    fmt=
    name=
    while [ $# -gt 0 ]; do
      case $1 in
        --format) fmt=$2; shift 2 ;;
        *) name=$1; shift ;;
      esac
    done
    case $fmt in
      *State.Health*) echo healthy ;;
      *State.Running*)
        [ -f "$S/running/$name" ] || exit 1
        cat "$S/running/$name" ;;
      *CgroupPath*)
        [ ! -x "$S/on_cgroup_inspect" ] || "$S/on_cgroup_inspect"
        cat "$S/cgroup/$name" 2>/dev/null || true ;;
      *'if eq .Type'*) : ;;
      *Mounts*) cat "$S/mounts/$name" 2>/dev/null || true ;;
      *) echo "$name: summary" ;;
    esac ;;
  stop)
    [ "$1" = -t ] && shift 2
    for n in "$@"; do
      case " ${FAKE_STOP_IGNORE:-} " in
        *" $n "*) ;;
        *) [ -f "$S/running/$n" ] && echo false > "$S/running/$n" ;;
      esac
    done ;;
  ps)
    case "$*" in
      *ImageID*) cat "$S/imageids" 2>/dev/null || true ;;
      *'{{.Status}}'*label=*) cat "$S/project_left" 2>/dev/null || true ;;
      *label=*) : ;;
      *'{{.Names}}'*) cat "$S/all" 2>/dev/null || true ;;
    esac ;;
  container) [ -f "$S/running/$2" ]; exit ;;
  image)
    case $1 in
      exists)
        [ "$2" != localhost/hpcperfstats-db:latest ] || [ -f "$S/old_latest" ]
        exit ;;
      inspect) echo sha256:0ldimage ;;
    esac ;;
  volume)
    case $1 in
      inspect)
        name=$2
        [ "$name" = --format ] && name=$4
        dev=$(cat "$S/voldev/$name" 2>/dev/null)
        case "$*" in
          *'"o"'*) echo "$dev|bind" ;;
          *Mountpoint*) echo /var/lib/containers/x ;;
          *) echo "$dev" ;;
        esac ;;
    esac ;;
  exec)
    case "$*" in
      *'SHOW io_method'*) echo worker ;;
      *"stat -c %d /var/lib/rabbitmq"*) echo 64768 ;;
      *"df -P -k /var/lib/rabbitmq"*)
        printf 'Filesystem 1024-blocks\n/dev/sda1 1000000\n' ;;
      *hpcperfstats.dbload.lib.rabbitmq_disk_limit*) echo 123456789 ;;
      *supervisorctl*) /bin/sleep "${FAKE_SHUTDOWN_SECONDS:-0}" ;;
      *get_archive_dir_path*)
        [ -z "${FAKE_ARCHIVE_DIR_FAIL:-}" ] || exit 1
        echo /hpcperfstats/archive ;;
    esac ;;
  logs)
    [ -z "${FAKE_LOGS_FAIL:-}" ] || exit 125
    echo "2026-12-16T20:00:00Z update_metrics exit reason=db_unavailable" ;;
  cp)
    case $1 in
      *:*) [ -z "${FAKE_CP_FAIL:-}" ] || exit 125
        echo "{\"src\": \"${1#*:}\"}" > "$2" ;;
    esac ;;
esac
exit 0
"""

FAKE_COMPOSE = r"""#!/bin/bash
echo "compose $*" >> "$FAKE_LOG"
case " $* " in
  *" stop pipeline "*)
    # FAKE_STOP_HANG_SAMPLES: stay "stopping" (pipeline still running) until
    # the rebuild has sampled the cgroup that many times, then give up as
    # podman does after the grace.
    n=0
    while [ -n "${FAKE_STOP_HANG_SAMPLES:-}" ] && [ "$n" -lt 400 ] \
      && [ "$(grep -c CgroupPath "$FAKE_LOG")" -lt "$FAKE_STOP_HANG_SAMPLES" ]; do
      /bin/sleep 0.05
      n=$((n + 1))
    done ;;
  *" config --services "*) printf '%s\n' $FAKE_SERVICES ;;
  *" config "*) cat "$FAKE_CONFIG" ;;
esac
exit 0
"""

FAKE_FLOCK = r"""#!/bin/bash
echo "flock $*" >> "$FAKE_LOG"
case " ${FAKE_LOCKED:-} " in *" $2 "*) exit 1 ;; esac
exit 0
"""

ALL_SERVICES = "web pipeline proxy db rabbitmq valkey db_pg18"


@dataclass
class Site:
  """One temp checkout with fake tools, data binds and podman state."""

  root: Path
  bin: Path
  state: Path
  log: Path
  pg15: Path
  pg18: Path
  env: dict[str, str]

  def write_site(self, *, legacy: bool, extra: str = "") -> None:
    include = ["docker-compose.defaults.yaml"] + ([LEGACY] if legacy else [])
    lines = ["name: hpcperfstats", "include:"]
    lines += [f"  - {path}" for path in include]
    lines += ["services:", "  db: {}", extra]
    (self.root / "docker-compose.yaml").write_text("\n".join(lines) + "\n")

  def write_merged(self, services: dict, volumes: dict | None = None) -> None:
    if volumes is None:
      volumes = {
        "postgres_data": _bind(self.pg15),
        "postgres_data_pg18": _bind(self.pg18),
      }
    cfg = {"name": PROJECT, "services": services, "volumes": volumes}
    (self.root / "merged.yaml").write_text(yaml.safe_dump(cfg))
    for key, vol in volumes.items():
      dev = (vol.get("driver_opts") or {}).get("device", "")
      (self.state / "voldev" / f"{PROJECT}_{key}").write_text(dev)

  def set_running(self, name: str, running: bool = True) -> None:
    (self.state / "running" / name).write_text("true" if running else "false")

  def add_container(self, name: str, mounts: list[str], running: bool) -> None:
    with (self.state / "all").open("a") as fh:
      fh.write(name + "\n")
    (self.state / "mounts" / name).write_text("".join(m + "\n" for m in mounts))
    self.set_running(name, running)

  def run(self, *args: str, **env: str) -> tuple[int, str, str]:
    proc = subprocess.run(
      ["bash", str(self.root / "scripts" / "rebuild_full_site.sh"), *args],
      capture_output=True,
      text=True,
      env={**self.env, **env},
      cwd=self.root,
      timeout=120,
      check=False,
    )
    log = self.log.read_text() if self.log.exists() else ""
    return proc.returncode, proc.stdout + proc.stderr, log


def _bind(device: Path) -> dict:
  return {
    "driver": "local",
    "driver_opts": {"type": "none", "o": "bind", "device": str(device)},
  }


def _pg15_db(volumes: list[str] | None = None) -> dict:
  return {
    "image": HUB_PG15,
    "volumes": volumes
    or [
      "postgres_data:/var/lib/postgresql/data/",
      "postgres_runtime:/run/postgresql",
      "./services-conf/postgres_pg_hba.conf:/etc/postgresql/pg_hba.conf:ro",
      "./services-conf/db-docker-pg15-guard.sh:"
      "/usr/local/bin/hpc-pg15-guard.sh:ro",
    ],
  }


def _pg18_db(volumes: list[str] | None = None) -> dict:
  return {
    "image": PG18_IMAGE,
    "volumes": volumes
    or [
      "postgres_data_pg18:/var/lib/postgresql",
      "./services-conf/postgres_pg_hba.conf:/etc/postgresql/pg_hba.conf:ro",
    ],
  }


def _app_services() -> dict:
  return {
    svc: {"image": "hpcperfstats"}
    for svc in ("web", "pipeline", "proxy", "rabbitmq", "valkey")
  }


def _legacy_services() -> dict:
  return {**_app_services(), "db": _pg15_db(), "db_pg18": _pg18_db()}


def _new_install_services() -> dict:
  db = _pg18_db()
  db["volumes"] = db["volumes"] + ["postgres_runtime:/run/postgresql"]
  return {**_app_services(), "db": db}


@pytest.fixture
def site(tmp_path: Path) -> Site:
  root = tmp_path / "checkout"
  (root / "scripts").mkdir(parents=True)
  shutil.copy(REPO / "scripts" / "rebuild_full_site.sh", root / "scripts")
  shutil.copytree(REPO / "scripts" / "lib", root / "scripts" / "lib")
  (root / "services-conf").mkdir()
  (root / "docker-compose.defaults.yaml").write_text("services: {}\n")
  bindir = tmp_path / "bin"
  bindir.mkdir()
  # The script needs a python3 that imports PyYAML; the web image's PATH
  # python3 does not, so pin the interpreter running this test.
  (bindir / "python3").symlink_to(sys.executable)
  for name, body in (
    ("podman", FAKE_PODMAN),
    ("podman-compose", FAKE_COMPOSE),
    ("flock", FAKE_FLOCK),
    ("sleep", "#!/bin/sh\nexit 0\n"),
  ):
    (bindir / name).write_text(body)
    (bindir / name).chmod(0o755)
  state = tmp_path / "state"
  for sub in ("running", "mounts", "voldev", "cgroup"):
    (state / sub).mkdir(parents=True)
  pg15 = tmp_path / "db" / "pg15"
  pg18 = tmp_path / "db" / "pg18"
  pg15.mkdir(parents=True)
  pg18.mkdir(parents=True)
  log = tmp_path / "calls.log"
  env = {
    "PATH": f"{bindir}:/usr/bin:/bin",
    "USER": os.environ.get("USER", "tester"),
    "HOME": str(tmp_path),
    "TMPDIR": str(tmp_path),
    "HPCPERFSTATS_COMPOSE_PROJECT": PROJECT,
    "HPCPERFSTATS_GIT_COMMIT": "test",
    "HPCPERFSTATS_STACK_VERIFY_WAIT_TIMEOUT": "4",
    "FAKE_LOG": str(log),
    "FAKE_STATE": str(state),
    "FAKE_CONFIG": str(root / "merged.yaml"),
    "FAKE_SERVICES": ALL_SERVICES,
  }
  s = Site(root, bindir, state, log, pg15, pg18, env)
  for svc in ("web", "pipeline", "proxy", "db", "rabbitmq", "valkey"):
    s.set_running(f"{PROJECT}_{svc}_1")
  return s


def _legacy_site(site: Site) -> Site:
  site.write_site(legacy=True)
  site.write_merged(_legacy_services())
  (site.pg15 / "PG_VERSION").write_text("15\n")
  (site.pg18 / "18" / "docker").mkdir(parents=True)
  (site.pg18 / "18" / "docker" / "PG_VERSION").write_text("18\n")
  return site


def _assert_untouched(log: str) -> None:
  """Preflight refusals run before any build, supervisor shutdown or stop."""
  for word in (" build", " down", " stop", " exec", " up ", " rmi", " tag "):
    assert word not in log, (word, log)


def _refuses(site: Site, dry_run: bool, needle: str) -> str:
  rc, out, log = site.run(*(["--dry-run"] if dry_run else []))
  assert rc == 1, out
  assert "refusing: " in out and needle in out, out
  assert "nothing was built or stopped" in out
  _assert_untouched(log)
  return log


DRY = pytest.mark.parametrize("dry_run", [False, True], ids=["run", "dry"])


@DRY
def test_refuses_site_naming_deleted_pg18_primary_overlay(
  site: Site, dry_run: bool
) -> None:
  _legacy_site(site)
  site.write_site(legacy=True)
  text = (site.root / "docker-compose.yaml").read_text()
  text = text.replace(LEGACY, "docker-compose.pg18-primary.yaml")
  (site.root / "docker-compose.yaml").write_text(text)
  log = _refuses(site, dry_run, "deleted docker-compose.pg18-primary.yaml")
  assert "config" not in log


@DRY
def test_comment_naming_deleted_overlay_is_not_refused(
  site: Site, dry_run: bool
) -> None:
  _legacy_site(site)
  site.write_site(legacy=True, extra="# was docker-compose.pg18-primary.yaml")
  rc, out, _ = site.run(*(["--dry-run"] if dry_run else []))
  assert rc == 0, out


@DRY
def test_refuses_site_file_defining_db_pg18(site: Site, dry_run: bool) -> None:
  _legacy_site(site)
  site.write_site(legacy=True, extra="  db_pg18: !reset {}")
  _refuses(site, dry_run, "defines a db_pg18: service")


@DRY
def test_refuses_unpromoted_pg18_copy_without_legacy_include(
  site: Site, dry_run: bool
) -> None:
  _legacy_site(site)
  (site.pg15 / "hpcperfstats-retired").write_text("")
  site.write_site(legacy=False)
  site.write_merged(_new_install_services())
  _refuses(site, dry_run, "without the hpcperfstats-primary marker")


@DRY
def test_refuses_live_pg15_bind_without_legacy_include(
  site: Site, dry_run: bool
) -> None:
  _legacy_site(site)
  (site.pg18 / "hpcperfstats-primary").write_text("{}")
  site.write_site(legacy=False)
  site.write_merged(_new_install_services())
  _refuses(site, dry_run, "holds the live PG15 cluster")


@DRY
def test_refuses_legacy_include_without_pg15_cluster(
  site: Site, dry_run: bool
) -> None:
  _legacy_site(site)
  (site.pg15 / "PG_VERSION").write_text("18\n")
  _refuses(site, dry_run, "PG_VERSION '18'")


@DRY
def test_refuses_legacy_include_without_postgres_data_bind(
  site: Site, dry_run: bool
) -> None:
  _legacy_site(site)
  site.write_merged(
    _legacy_services(), {"postgres_data_pg18": _bind(site.pg18)}
  )
  _refuses(
    site, dry_run, "not an o=bind volume whose device holds PG_VERSION 15"
  )


@DRY
def test_refuses_missing_pg18_bind(site: Site, dry_run: bool) -> None:
  site.write_site(legacy=False)
  site.write_merged(
    _new_install_services(),
    {"postgres_data_pg18": {"driver": "local"}},
  )
  _refuses(site, dry_run, "postgres_data_pg18 is not an o=bind volume")


@pytest.mark.parametrize(
  ("services", "needle"),
  [
    (
      {"db": _pg18_db(["postgres_data:/var/lib/postgresql/data/"])},
      "db (hpcperfstats-db:guard1) mounts postgres_data",
    ),
    (
      {"db": _pg18_db(["other:/var/lib/postgresql/data"])},
      "PG15 data in a PG18 image",
    ),
    (
      {"db_pg18": _pg15_db(["postgres_data_pg18:/var/lib/postgresql"])},
      "db_pg18 (docker.io/timescale/timescaledb:2.28.3-pg15) mounts",
    ),
    (
      {"db": _pg15_db(["postgres_data:/var/lib/postgresql/data/"])},
      "PG15 db lacks the db-docker-pg15-guard.sh mount",
    ),
  ],
  ids=[
    "pg18-on-pg15-volume",
    "pg18-on-pg15-path",
    "pg15-on-pg18",
    "pg15-mounts",
  ],
)
@DRY
def test_refuses_merged_wiring_violations(
  site: Site, dry_run: bool, services: dict, needle: str
) -> None:
  _legacy_site(site)
  site.write_merged({**_legacy_services(), **services})
  rc, out, log = site.run(*(["--dry-run"] if dry_run else []))
  assert rc == 1, out
  assert needle in out, out
  assert "wires a db service to the wrong data" in out
  _assert_untouched(log)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads mode-000 dirs")
@DRY
def test_unreadable_bind_counts_as_refuse(site: Site, dry_run: bool) -> None:
  _legacy_site(site)
  site.write_site(legacy=False)
  site.write_merged(_new_install_services())
  locked = site.pg18 / "18"
  locked.chmod(0)
  try:
    _refuses(site, dry_run, f"cannot read {locked}/docker/PG_VERSION")
  finally:
    locked.chmod(0o755)


def test_rootless_reads_bind_files_through_podman_unshare(site: Site) -> None:
  _legacy_site(site)
  rc, out, log = site.run("--dry-run", FAKE_ROOTLESS="true")
  assert rc == 0, out
  assert "podman info --format {{.Host.Security.Rootless}}" in log
  assert f"podman unshare cat {site.pg15}/PG_VERSION" in log
  assert "podman unshare sh -c" in log


def test_rootful_reads_bind_files_directly(site: Site) -> None:
  _legacy_site(site)
  rc, out, log = site.run("--dry-run")
  assert rc == 0, out
  assert "unshare" not in log


def test_new_install_with_primary_marker_passes(site: Site) -> None:
  site.write_site(legacy=False)
  site.write_merged(_new_install_services())
  (site.pg18 / "18" / "docker").mkdir(parents=True)
  (site.pg18 / "18" / "docker" / "PG_VERSION").write_text("18\n")
  (site.pg18 / "hpcperfstats-primary").write_text("{}")
  rc, out, _ = site.run("--dry-run")
  assert rc == 0, out


def _calls(log: str, needle: str) -> list[int]:
  return [i for i, line in enumerate(log.splitlines()) if needle in line]


def test_full_rebuild_stops_every_db_bind_container_before_up(
  site: Site,
) -> None:
  """The scan covers other projects' containers and both mount kinds."""
  _legacy_site(site)
  site.add_container(
    "hpcperfstats-dev_db_1", [f"bind||{site.pg15}"], running=True
  )
  (site.state / "voldev" / "dev_pg18").write_text(str(site.pg18))
  site.add_container(
    "stray_pg18_copy",
    ["volume|dev_pg18|/var/lib/containers/storage/volumes/dev_pg18/_data"],
    running=True,
  )
  site.add_container("old_stopped", [f"bind||{site.pg18}/18"], running=False)
  site.add_container("unrelated", ["bind||/srv/other"], running=True)
  rc, out, log = site.run()
  assert rc == 0, out
  down = _calls(log, "down --remove-orphans")
  stops = _calls(log, "podman stop -t 3600")
  up = _calls(log, "compose --project-name hpcperfstats up -d --no-build")
  assert down and up and len(stops) == 2, log
  assert down[0] < min(stops) and max(stops) < up[0]
  assert "podman stop -t 3600 hpcperfstats-dev_db_1" in log
  assert "podman stop -t 3600 stray_pg18_copy" in log
  assert "stop -t 3600 old_stopped" not in log
  assert "unrelated" not in log.replace("podman inspect unrelated", "")
  assert f"flock -n {site.pg15}/.hpc-server.lock true" not in log
  assert "podman ps -a --format {{.Names}}" in log


def test_pipeline_stopped_alone_before_down(site: Site) -> None:
  """down stops every container at once; db and rabbitmq must outlive the drain.

  On hpcperfstats02 (2026-12-14) rabbitmq went down 30 s into the pipeline
  shutdown because supervisorctl shutdown returned before its programs exited.
  """
  _legacy_site(site)
  rc, out, log = site.run()
  assert rc == 0, out
  compose = [line for line in log.splitlines() if line.startswith("compose ")]
  stop = [
    i for i, line in enumerate(compose) if line.endswith(" stop pipeline")
  ]
  down = [i for i, line in enumerate(compose) if " down " in line]
  assert stop and down and stop[0] < down[0], log
  assert " -t " not in compose[stop[0]]


CAPTURE = Path("test_runs") / "previous_pipeline_capture"
DAEMONS = ("sync_timedb", "listend", "update_metrics")


def test_previous_pipeline_evidence_saved_after_stop_before_down(
  site: Site,
) -> None:
  """down deletes the old pipeline's log; boot overwrites its last-exit records.

  hpcperfstats01 2026-12-16: the old update_metrics exited db_unavailable and
  sync_timedb crashed, and nothing was left to say why.
  """
  _legacy_site(site)
  rc, out, log = site.run()
  assert rc == 0, out
  lines = log.splitlines()

  def first(needle: str) -> int:
    hits = [i for i, line in enumerate(lines) if needle in line]
    assert hits, (needle, log)
    return hits[0]

  name = f"{PROJECT}_pipeline_1"
  logs = first(f"podman logs --timestamps --since 30m {name}")
  assert first("get_archive_dir_path") < first("supervisorctl")
  assert first(" stop pipeline") < logs < first(" down --remove-orphans")
  copies = [
    first(f"podman cp {name}:/hpcperfstats/archive/.{d}_last_exit.json")
    for d in DAEMONS
  ]
  assert logs < min(copies) and max(copies) < first(" down --remove-orphans")
  stage = site.root / CAPTURE
  assert "db_unavailable" in (stage / "pipeline_previous.log").read_text()
  for d in DAEMONS:
    record = json.loads(
      (stage / "previous_last_exit" / f"{d}.json").read_text()
    )
    assert record == {"src": f"/hpcperfstats/archive/.{d}_last_exit.json"}
  assert stat.S_IMODE(stage.stat().st_mode) == 0o700
  assert "previous pipeline evidence in " in out
  assert "WARN: podman" not in out and "WARN: archive_dir" not in out, out


def test_failed_previous_pipeline_capture_only_warns(site: Site) -> None:
  """Evidence capture is not a gate: podman logs / cp failures never abort."""
  _legacy_site(site)
  rc, out, log = site.run(FAKE_LOGS_FAIL="1", FAKE_CP_FAIL="1")
  assert rc == 0, out
  assert "WARN: podman logs hpcperfstats_pipeline_1 failed" in out
  assert (
    "WARN: podman cp of hpcperfstats_pipeline_1 .listend_last_exit.json" in out
  )
  assert " up -d --no-build" in log
  stage = site.root / CAPTURE
  assert not (stage / "pipeline_previous.log").exists()
  assert not any((stage / "previous_last_exit").iterdir())


def test_unknown_archive_dir_skips_last_exit_records(site: Site) -> None:
  _legacy_site(site)
  rc, out, log = site.run(FAKE_ARCHIVE_DIR_FAIL="1")
  assert rc == 0, out
  assert "archive_dir of hpcperfstats_pipeline_1 unknown" in out
  assert "podman cp " not in log
  assert (site.root / CAPTURE / "pipeline_previous.log").exists()


def test_scan_refuses_up_when_a_db_container_keeps_running(site: Site) -> None:
  _legacy_site(site)
  site.add_container("other_db", [f"bind||{site.pg15}"], running=True)
  rc, out, log = site.run(FAKE_STOP_IGNORE="other_db")
  assert rc == 1, out
  assert "other_db mounts a db data bind and is still running" in out
  assert "stack left down" in out
  assert "down --remove-orphans" in log
  assert " up -d" not in log


def test_refuses_up_when_down_leaves_a_project_container(site: Site) -> None:
  """podman-compose down exits 0 with a container stuck stopping; up must not run."""
  _legacy_site(site)
  (site.state / "project_left").write_text(
    f"{PROJECT}_pipeline_1 Stopping\n{PROJECT}_web_1 Up 4 hours\n"
  )
  rc, out, log = site.run()
  assert rc == 1, out
  assert f"{PROJECT}_pipeline_1 Stopping" in out
  assert f"{PROJECT}_web_1 Up 4 hours" in out
  assert "stack left down" in out
  assert "down --remove-orphans" in log
  assert " up -d" not in log
  assert "podman stop -t 3600" not in log


def _script_int(name: str) -> int:
  script = (REPO / "scripts" / "rebuild_full_site.sh").read_text()
  match = re.search(rf"^{name}=(\d+)$", script, re.M)
  assert match, name
  return int(match.group(1))


def _point_sampler_at(site: Site, cgroup_root: Path, proc_root: Path) -> None:
  """Rewrite the copied script's sampler roots to a fake cgroup and /proc."""
  script = site.root / "scripts" / "rebuild_full_site.sh"
  text = script.read_text()
  for line, new in (
    ("STUCK_STOP_CGROUP_ROOT=/sys/fs/cgroup", cgroup_root),
    ("STUCK_STOP_PROC_ROOT=/proc", proc_root),
  ):
    assert text.count(f"\n{line}\n") == 1, line
    text = text.replace(f"\n{line}\n", f"\n{line.split('=')[0]}={new}\n")
  script.write_text(text)


def _fake_task(
  proc: Path, pid: int, tid: int, comm: str, state: str, wchan: str
) -> None:
  task = proc / str(pid) / "task" / str(tid)
  task.mkdir(parents=True)
  (task / "stat").write_text(f"{tid} ({comm}) {state} 1 1 1 0 -1 4194560\n")
  (task / "comm").write_text(comm + "\n")
  (task / "wchan").write_text(wchan)


def test_stuck_pipeline_stop_records_task_state(
  site: Site, tmp_path: Path
) -> None:
  """A pipeline that outlives stopwaitsecs is sampled while stop pipeline runs.

  On hpcperfstats02 (2026-12-14) sync_timedb survived SIGKILL for minutes and
  nothing recorded what its tasks waited on. From stopwaitsecs after
  supervisorctl shutdown, each sample prints the tasks (from the child
  "container" cgroup podman uses) that are not in plain sleep or whose line
  changed since the previous sample; nothing is signalled, and up is still
  refused when the pipeline does not stop.
  """
  _legacy_site(site)
  after = _script_int("STUCK_STOP_SAMPLE_AFTER_S")
  interval = _script_int("STUCK_STOP_SAMPLE_INTERVAL_S")
  cgroup_root, proc = tmp_path / "cgroup", tmp_path / "proc"
  scope = "user.slice/libpod-abc.scope"
  (cgroup_root / scope / "container").mkdir(parents=True)
  (cgroup_root / scope / "cgroup.procs").write_text("")
  (site.state / "cgroup" / f"{PROJECT}_pipeline_1").write_text(f"/{scope}\n")
  (site.state / "project_left").write_text(f"{PROJECT}_pipeline_1 Stopping\n")
  _point_sampler_at(site, cgroup_root, proc)
  # A real process stands behind the fake task tree: a signal would end it.
  alive = subprocess.Popen(["sleep", "300"])
  try:
    pid = alive.pid
    (cgroup_root / scope / "container" / "cgroup.procs").write_text(f"{pid}\n")
    _fake_task(proc, pid, pid, "sync_timedb.py", "S", "do_wait")
    _fake_task(proc, pid, pid + 1, "zstd restore", "D", "folio_wait_bit_common")
    _fake_task(proc, pid, pid + 3, "pool", "S", "wait_0")
    # A task that exited between the directory listing and the read.
    (proc / str(pid) / "task" / str(pid + 2)).mkdir()
    # Each sample sees a new wchan on the sleeping pool task.
    hook = site.state / "on_cgroup_inspect"
    hook.write_text(
      "#!/bin/sh\n"
      'n=$(grep -c CgroupPath "$FAKE_LOG")\n'
      f'printf "wait_%s" "$n" > {proc}/{pid}/task/{pid + 3}/wchan\n'
    )
    hook.chmod(0o755)
    rc, out, log = site.run(
      FAKE_STOP_HANG_SAMPLES="10", FAKE_SHUTDOWN_SECONDS="2"
    )
    assert alive.poll() is None, "a pipeline task was signalled"
  finally:
    alive.kill()
    alive.wait()
  assert rc == 1, out
  headers = re.findall(
    r"pipeline_1 still stopping (\d+)s after supervisorctl shutdown;"
    r" tasks seen=(\d+) printed=(\d+)",
    out,
  )
  assert len(headers) >= 3, out
  first = int(headers[0][0])
  # The clock starts at supervisorctl shutdown (the fake takes 2 s), not at
  # stop pipeline, and printing starts at the first sample past stopwaitsecs.
  assert after <= first < after + interval and 2 <= first % interval <= 5, out
  assert all(h[1:] == ("3", "2") for h in headers), headers
  assert "comm=sync_timedb.py" not in out
  restore = (
    f"stuck_stop_task pid={pid} tid={pid + 1} comm=zstd_restore state=D"
    " wchan=folio_wait_bit_common\n"
  )
  assert out.count(restore) == len(headers), out
  pool = re.findall(
    rf"stuck_stop_task pid={pid} tid={pid + 3} comm=pool state=S wchan=(\S+)",
    out,
  )
  assert len(pool) == len(headers) == len(set(pool)), out
  assert f"tid={pid + 2}" not in out
  lines = log.splitlines()
  stop = _calls(log, " stop pipeline")
  samples = _calls(log, "CgroupPath")
  down = _calls(log, "down --remove-orphans")
  assert stop[0] < samples[0] and samples[-1] < down[0]
  assert not [
    line for line in lines if " kill" in line or "podman stop" in line
  ]
  assert f"{PROJECT}_pipeline_1 Stopping" in out and "stack left down" in out
  assert " up -d" not in log


def test_scan_refuses_up_when_a_lock_file_is_held(site: Site) -> None:
  _legacy_site(site)
  lock = site.pg18 / ".hpc-server.lock"
  lock.write_text("")
  rc, out, log = site.run(FAKE_LOCKED=str(lock))
  assert rc == 1, out
  assert f"{lock} is held" in out
  assert " up -d" not in log


def test_scan_checks_locks_through_unshare_when_rootless(site: Site) -> None:
  _legacy_site(site)
  (site.pg15 / ".hpc-server.lock").write_text("")
  rc, out, log = site.run(FAKE_ROOTLESS="true")
  assert rc == 0, out
  assert f"podman unshare flock -n {site.pg15}/.hpc-server.lock true" in log


def test_db_pg18_restarted_when_it_was_running(site: Site) -> None:
  _legacy_site(site)
  site.set_running(f"{PROJECT}_db_pg18_1")
  rc, out, log = site.run()
  assert rc == 0, out
  restart = _calls(log, "--profile pg18-migrate up -d --no-build db_pg18")
  assert restart and restart[0] > _calls(log, " up -d --no-build")[0]
  assert "pg_isready -U hpcperfstats" in log
  assert "io_method=worker" in out
  assert "copy" not in "".join(
    line for line in log.splitlines() if " up " in line
  )


def test_db_pg18_not_started_when_it_was_not_running(site: Site) -> None:
  _legacy_site(site)
  rc, out, log = site.run()
  assert rc == 0, out
  assert "--profile pg18-migrate up" not in log


def test_db_pg18_not_started_when_no_longer_defined(site: Site) -> None:
  _legacy_site(site)
  site.set_running(f"{PROJECT}_db_pg18_1")
  rc, out, log = site.run(FAKE_SERVICES="web pipeline proxy db rabbitmq valkey")
  assert rc == 0, out
  assert "--profile pg18-migrate up" not in log
  assert "no longer defined" in out


def test_builds_guard1_and_force_retags_aliases(site: Site) -> None:
  _legacy_site(site)
  rc, out, log = site.run("--build-only")
  assert rc == 0, out
  assert "-t hpcperfstats-db:guard1" in log
  assert "podman tag hpcperfstats-db:guard1 hpcperfstats_db_pg18:latest" in log
  assert "podman tag hpcperfstats:latest hpcperfstats_web:latest" in log
  assert "rmi" not in log


def test_unused_unguarded_latest_image_is_removed(site: Site) -> None:
  _legacy_site(site)
  (site.state / "old_latest").write_text("")
  (site.state / "imageids").write_text("sha256:otherimage\n")
  rc, out, log = site.run("--build-only")
  assert rc == 0, out
  assert "podman rmi localhost/hpcperfstats-db:latest" in log


def test_used_unguarded_latest_image_is_pointed_at_guard1(site: Site) -> None:
  _legacy_site(site)
  (site.state / "old_latest").write_text("")
  (site.state / "imageids").write_text("sha256:0ldimage\n")
  rc, out, log = site.run("--build-only")
  assert rc == 0, out
  assert (
    "podman tag hpcperfstats-db:guard1 localhost/hpcperfstats-db:latest" in log
  )
  assert "rmi" not in log


def test_dry_run_builds_and_stops_nothing(site: Site) -> None:
  _legacy_site(site)
  site.add_container("other_db", [f"bind||{site.pg15}"], running=True)
  site.set_running(f"{PROJECT}_db_pg18_1")
  rc, out, log = site.run("--dry-run")
  assert rc == 0, out
  _assert_untouched(log)


def test_bind_guard_stops_db_offenders_with_long_timeout(
  tmp_path: Path,
) -> None:
  """A wrong-mount db was stopped at podman's default timeout (SIGKILL)."""
  log = tmp_path / "calls.log"
  dev = tmp_path / "pg15"
  dev.mkdir()
  prog = (
    "set -euo pipefail\n"
    f"source {REPO}/scripts/lib/compose_bind_volume_guard.sh\n"
    "HPCPERFSTATS_COMPOSE_PROJECT=hpcperfstats\n"
    "PODMAN=(fake_podman)\n"
    "compose_bind_volume_specs() {\n"
    f"  printf 'hpcperfstats_postgres_data\\t{dev}\\n'\n"
    "}\n"
    "fake_podman() {\n"
    '  echo "$*" >> "$FAKE_LOG"\n'
    '  case "$1" in\n'
    "    ps) printf '%s\\n' hpcperfstats_db_1 hpcperfstats_web_1 ;;\n"
    "    inspect) echo 'hpcperfstats_postgres_data|/var/lib/postgresql/data' ;;\n"
    "    exec) echo 1:2 ;;\n"
    "  esac\n"
    "}\n"
    "compose_bind_volumes_verify_mounted\n"
  )
  proc = subprocess.run(
    ["bash", "-c", prog],
    capture_output=True,
    text=True,
    env={"FAKE_LOG": str(log), "PATH": "/usr/bin:/bin"},
    check=False,
  )
  assert proc.returncode == 1, proc.stderr
  calls = log.read_text().splitlines()
  assert "stop -t 3600 hpcperfstats_db_1" in calls
  assert "stop hpcperfstats_pipeline_1 hpcperfstats_web_1" in calls
