"""RabbitMQ disk_free_limit: value from the space tiers, rebuild step, wiring."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from hpcperfstats.dbload.lib import (
  archive_space_budget as budget,
  rabbitmq_disk_limit as rdl,
)

REPO = Path(__file__).resolve().parents[2]
LIB = REPO / "scripts" / "lib" / "rabbitmq_disk_limit.sh"
TB = 10**12

_PODMAN = r"""#!/bin/bash
echo "podman $*" >>"$FAKE_LOG"
case "$*" in
  inspect*)
    n=$(cat "$FAKE_COUNT" 2>/dev/null || echo 0)
    echo $((n + 1)) >"$FAKE_COUNT"
    if [ "$n" -lt "${FAKE_STARTING:-0}" ]; then echo starting
    else echo "${FAKE_HEALTH-healthy}"; fi ;;
  *"stat -c %d"*) echo "${FAKE_DEV-64768}" ;;
  *"df -P -k"*)
    echo "Filesystem 1024-blocks Used Available Capacity Mounted on"
    echo "/dev/sda1 1000000 1 999999 1% /var/lib/rabbitmq" ;;
  *hpcperfstats.dbload.lib.rabbitmq_disk_limit*)
    [ -z "${FAKE_PIPELINE_FAIL:-}" ] || exit 1
    echo "${FAKE_LIMIT-123456789}" ;;
  *await_startup*)
    touch "$FAKE_LOG.booted"
    exit "${FAKE_AWAIT_RC:-0}" ;;
  *set_disk_free_limit*)
    [ -e "$FAKE_LOG.booted" ] || exit 64
    exit "${FAKE_SET_RC:-0}" ;;
esac
"""


@pytest.fixture
def archive(tmp_path, monkeypatch):
  monkeypatch.setattr(rdl.cfg, "get_archive_dir_path", lambda: str(tmp_path))
  monkeypatch.setattr(rdl.cfg, "get_archive_space_low_pct", lambda: 5.0)
  return tmp_path


def test_broker_on_the_archive_filesystem_gets_the_broker_tier(
  archive, monkeypatch
):
  tiers = budget.compute_tiers(110 * TB, 5, 2 * TB, 10)
  monkeypatch.setattr(budget, "tiers", lambda _path: tiers)
  limit = rdl.broker_disk_limit(os.stat(archive).st_dev, 1)
  assert limit == tiers.broker_limit
  assert limit < tiers.listend_floor


def test_broker_on_its_own_filesystem_ignores_the_archive(archive, monkeypatch):
  monkeypatch.setattr(
    budget, "tiers", lambda _path: pytest.fail("archive tiers used")
  )
  limit = rdl.broker_disk_limit(os.stat(archive).st_dev + 1, TB)
  assert limit == budget.compute_tiers(TB, 5, None, 0).broker_limit
  assert 0 < limit < TB // 20


def test_unmeasurable_archive_raises(archive, monkeypatch):
  monkeypatch.setattr(budget, "tiers", lambda _path: None)
  with pytest.raises(RuntimeError, match="cannot measure"):
    rdl.broker_disk_limit(os.stat(archive).st_dev, TB)


def test_main_prints_only_the_bytes(archive, capsys):
  dev = os.stat(archive).st_dev + 1
  assert rdl.main(["--broker-dev", str(dev), "--broker-size", str(TB)]) == 0
  assert int(capsys.readouterr().out) > 0


def _apply(tmp_path, dry_run=0, **env):
  root = tmp_path / "checkout"
  site = root / "services-conf" / "rabbitmq_site"
  site.mkdir(parents=True, exist_ok=True)
  fake = tmp_path / "podman"
  fake.write_text(_PODMAN)
  fake.chmod(0o755)
  log = tmp_path / "log"
  script = (
    "set -euo pipefail\n"
    f'PODMAN=("{fake}"); REPO_ROOT="{root}"; DRY_RUN={dry_run}\n'
    "HPCPERFSTATS_COMPOSE_PROJECT=hpcperfstats\n"
    f'source "{LIB}"\n'
    "sleep() { :; }\n"
    "rabbitmq_apply_disk_limit\n"
    "echo rebuild-continues\n"
  )
  res = subprocess.run(
    ["bash", "-c", script],
    env={
      **os.environ,
      "FAKE_LOG": str(log),
      "FAKE_COUNT": str(tmp_path / "count"),
      **env,
    },
    capture_output=True,
    text=True,
    timeout=60,
    check=False,
  )
  assert res.returncode == 0, res.stderr
  assert "rebuild-continues" in res.stdout
  calls = log.read_text().splitlines() if log.exists() else []
  return res, calls, site


def test_rebuild_step_persists_and_applies_the_limit(tmp_path):
  res, calls, site = _apply(tmp_path, FAKE_STARTING="2")
  conf = site / "disk_limit.conf"
  assert conf.read_text() == "disk_free_limit.absolute = 123456789\n"
  assert conf.stat().st_mode & 0o777 == 0o644
  assert [p.name for p in site.iterdir()] == ["disk_limit.conf"]
  first_exec = next(i for i, c in enumerate(calls) if " exec " in c)
  assert sum("inspect" in c for c in calls[:first_exec]) == 3
  assert any(
    "exec hpcperfstats_pipeline_1 python3 -m" in c
    and "--broker-dev 64768 --broker-size 1024000000" in c
    for c in calls
  )
  assert calls[-1].endswith(
    "exec hpcperfstats_rabbitmq_1 rabbitmqctl set_disk_free_limit 123456789"
  )
  assert "WARN" not in res.stderr


@pytest.mark.parametrize(
  "env",
  [
    {"FAKE_HEALTH": "unhealthy"},
    {"FAKE_HEALTH": ""},
    {
      "FAKE_HEALTH": "starting",
      "HPCPERFSTATS_RABBITMQ_DISK_LIMIT_WAIT_TIMEOUT": "0",
    },
  ],
)
def test_nothing_runs_in_a_broker_that_is_not_healthy(tmp_path, env):
  res, calls, site = _apply(tmp_path, **env)
  assert "WARN: broker disk limit not applied" in res.stderr
  assert not any(" exec " in c for c in calls)
  assert not list(site.iterdir())


@pytest.mark.parametrize(
  "env",
  [
    {"FAKE_DEV": "junk"},
    {"FAKE_PIPELINE_FAIL": "1"},
    {"FAKE_LIMIT": "0"},
    {"FAKE_LIMIT": "Traceback"},
  ],
)
def test_a_bad_measurement_keeps_the_broker_limit(tmp_path, env):
  res, calls, site = _apply(tmp_path, **env)
  assert "WARN: broker disk limit not applied" in res.stderr
  assert not any("set_disk_free_limit" in c for c in calls)
  assert not list(site.iterdir())


def test_a_failed_live_set_still_persists_the_limit(tmp_path):
  res, _calls, site = _apply(tmp_path, FAKE_SET_RC="1")
  assert "set_disk_free_limit 123456789 failed" in res.stderr
  assert (site / "disk_limit.conf").exists()


def test_the_limit_waits_for_the_broker_app_to_boot(tmp_path):
  """The health check passes before the app takes the command (exit 64)."""
  res, calls, _site = _apply(tmp_path)
  assert "WARN" not in res.stderr
  assert "RabbitMQ disk_free_limit set to 123456789 bytes" in res.stdout
  assert "rabbitmqctl await_startup --timeout 300" in calls[-2]
  assert "set_disk_free_limit" in calls[-1]


def test_a_broker_that_never_boots_keeps_the_limit_file(tmp_path):
  res, calls, site = _apply(tmp_path, FAKE_AWAIT_RC="69")
  assert "WARN: broker disk limit not applied" in res.stderr
  assert not any("set_disk_free_limit" in c for c in calls)
  assert (site / "disk_limit.conf").exists()


def test_dry_run_touches_nothing(tmp_path):
  res, calls, site = _apply(tmp_path, dry_run=1)
  assert "[dry-run]" in res.stdout
  assert not calls and not list(site.iterdir())


def test_compose_reads_the_generated_directory():
  text = (REPO / "docker-compose.defaults.yaml").read_text()
  assert "- RABBITMQ_CONFIG_FILES=/etc/rabbitmq/*.d/*.conf" in text
  assert "./services-conf/rabbitmq_site:/etc/rabbitmq/site.d:ro" in text


def test_only_the_directory_is_tracked():
  site = REPO / "services-conf" / "rabbitmq_site"
  assert (site / ".gitignore").is_file()

  def ignored(name):
    return (
      subprocess.run(
        ["git", "check-ignore", "-q", f"services-conf/rabbitmq_site/{name}"],
        cwd=REPO,
        check=False,
      ).returncode
      == 0
    )

  assert ignored("disk_limit.conf")
  assert not ignored(".gitignore")


@pytest.mark.parametrize(
  ("script", "after"),
  [
    ("rebuild_full_site.sh", "run_stack_up_and_verify || exit 1"),
    ("rebuild_pipeline.sh", "wait_for_web_ready || "),
  ],
)
def test_rebuild_scripts_apply_the_limit_before_the_smoke(script, after):
  text = (REPO / "scripts" / script).read_text()
  assert 'source "${SCRIPT_DIR}/lib/rabbitmq_disk_limit.sh"' in text
  call = text.index("\n  rabbitmq_apply_disk_limit\n")
  assert text.index(after) < call < text.rindex("  deploy_smoke_run_t0\n")
