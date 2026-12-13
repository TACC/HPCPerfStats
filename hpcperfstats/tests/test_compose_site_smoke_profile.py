"""Compose and image contract of the one-shot ``site_smoke`` service.

The service exists only under profile ``smoke``, publishes no ports, has no
``depends_on`` or ``build``, mounts the harness and the key dir read-only,
and its Dockerfile is ``FROM`` the ``WEB_IMAGE`` build arg.

Attributes:
  ROOT (Path): Git checkout root.
  DEFAULTS (Path): ``docker-compose.defaults.yaml``.
  DOCKERFILE (Path): ``services-conf/site_smoke.Dockerfile``.
  REQUIREMENTS (Path): ``services-conf/site_smoke-requirements.txt``.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
DEFAULTS = ROOT / "docker-compose.defaults.yaml"
DOCKERFILE = ROOT / "services-conf" / "site_smoke.Dockerfile"
REQUIREMENTS = ROOT / "services-conf" / "site_smoke-requirements.txt"


def _service() -> dict:
  """Return the parsed ``site_smoke`` service from the defaults file.

  Returns:
    dict: Service mapping.
  """
  return yaml.safe_load(DEFAULTS.read_text())["services"]["site_smoke"]


def _mounts() -> dict[str, dict]:
  """Return the long-syntax bind mounts of ``site_smoke`` keyed by target.

  Returns:
    dict[str, dict]: Target path to mount mapping.
  """
  return {m["target"]: m for m in _service()["volumes"] if isinstance(m, dict)}


def test_site_smoke_runs_only_under_profile_smoke() -> None:
  service = _service()
  assert service["profiles"] == ["smoke"]
  assert (
    service["image"] == "${HPC_SITE_SMOKE_TAG:-hpcperfstats-site-smoke:unset}"
  )
  assert service["pull_policy"] == "never"


def test_site_smoke_has_no_ports_build_depends_on_or_restart() -> None:
  service = _service()
  for key in ("ports", "build", "depends_on", "restart", "command"):
    assert key not in service, key


def test_site_smoke_keeps_no_container_log() -> None:
  """stdout carries the minted test key; no log driver may store a copy.

  Without ``logging``, podman uses its host default (journald on the deploy
  hosts), and conmon writes every stdout line, the ``HPC-SMOKE minted-key``
  protocol line included, into the system journal.
  """
  assert _service().get("logging") == {"driver": "none"}


def test_site_smoke_has_own_memory_limit_and_compose_network() -> None:
  service = _service()
  assert service["mem_limit"] == "${HPCPERFSTATS_SITE_SMOKE_MEM:-6g}"
  assert service["memswap_limit"] == service["mem_limit"]
  assert list(service["networks"]) == ["hpcperfstats_net"]
  assert (
    "HPCPERFSTATS_SITE_SMOKE_MEM"
    in (ROOT / "docker-compose.yaml.example").read_text()
  )


def test_site_smoke_environment_selects_harness_and_baked_ini() -> None:
  env = _service()["environment"]
  assert "PYTHONPATH=/srv/site_smoke" in env
  assert "DJANGO_SETTINGS_MODULE=site_smoke.smoke_settings" in env
  assert "HPCPERFSTATS_INI=/home/hpcperfstats/hpcperfstats.ini" in env


def test_harness_and_helpers_are_mounted_read_only() -> None:
  mounts = _mounts()
  expected = {
    "/srv/site_smoke/site_smoke": "./tests/site_smoke",
    "/srv/site_smoke/smoke_core": "./tests/smoke_core",
    "/srv/site_smoke/smoke_helpers/urlconf_route_catalog.py": (
      "./hpcperfstats/tests/urlconf_route_catalog.py"
    ),
    "/srv/site_smoke/smoke_helpers/playwright_axe.py": (
      "./hpcperfstats/tests/playwright_axe.py"
    ),
    "/srv/site_smoke/smoke_helpers/fixtures/axe-core": (
      "./hpcperfstats/tests/fixtures/axe-core"
    ),
  }
  for target, source in expected.items():
    assert mounts[target]["source"] == source
    assert mounts[target]["read_only"] is True
    assert (ROOT / source).exists(), source


def test_key_dir_is_read_only_and_report_dir_is_the_only_writable_bind() -> (
  None
):
  mounts = _mounts()
  key = mounts["/srv/site_smoke_keys"]
  assert key["read_only"] is True
  assert key["source"] == (
    "${HPC_SITE_SMOKE_KEY_DIR:-/root/.config/hpcperfstats-site-smoke}"
  )
  writable = [t for t, m in mounts.items() if not m.get("read_only")]
  assert writable == ["/srv/site_smoke_reports"]
  assert mounts["/srv/site_smoke_reports"]["source"] == (
    "${HPC_SITE_SMOKE_REPORTS_DIR:-./test_runs/site_smoke}"
  )


def test_site_smoke_tools_bind_is_read_only() -> None:
  """The tools part installs a copy of this bind; the bind stays read-only."""
  # isort: off
  # site_smoke resolves only after site_smoke_import put it on sys.path.
  from hpcperfstats.tests import site_smoke_import  # noqa: F401
  from site_smoke.checks.tools import TOOLS_SOURCE
  # isort: on

  mounts = _mounts()
  tools = mounts[str(TOOLS_SOURCE)]
  assert tools["source"] == "./hpcperfstats-tools"
  assert tools["read_only"] is True
  assert (ROOT / "hpcperfstats-tools" / "pyproject.toml").is_file()
  writable = [t for t, m in mounts.items() if not m.get("read_only")]
  assert writable == ["/srv/site_smoke_reports"]


def test_binds_relabel_only_through_the_wrapper_bind_opt() -> None:
  for mount in _mounts().values():
    assert mount["type"] == "bind"
    assert mount["bind"] == {"selinux": "${HPC_SITE_SMOKE_BIND_OPT:-rbind}"}


def test_db_socket_volume_is_mounted_and_ini_is_not() -> None:
  volumes = _service()["volumes"]
  assert "postgres_runtime:/run/postgresql" in volumes
  assert not any("hpcperfstats.ini" in str(v) for v in volumes)


def test_dockerfile_is_from_web_image_build_arg_with_label() -> None:
  text = DOCKERFILE.read_text()
  lines = [ln for ln in text.splitlines() if ln and not ln.startswith("#")]
  assert lines[:4] == [
    "ARG WEB_IMAGE",
    "FROM ${WEB_IMAGE}",
    "ARG WEB_IMAGE",
    "LABEL hpcperfstats.web_image=${WEB_IMAGE}",
  ]
  assert text.count("FROM ") == 1
  assert "COPY site_smoke-requirements.txt" in text
  assert "python3 -m playwright install --with-deps chromium" in text
  assert "/opt/python3.14/bin/python3.14" in text


def test_requirements_are_exactly_pinned() -> None:
  pins = [
    ln
    for ln in REQUIREMENTS.read_text().splitlines()
    if ln and not ln.startswith("#")
  ]
  names = {ln.split("==")[0] for ln in pins}
  assert {"playwright", "jsonschema"} <= names
  assert all(ln.count("==") == 1 for ln in pins), pins


def _compose_config(tmp_path: Path, *args: str) -> dict:
  """Run ``podman-compose config`` on a copy of the example + defaults.

  Args:
    tmp_path (Path): Scratch directory for the copied compose files.
    *args (str): Global podman-compose options (``--profile smoke``).

  Returns:
    dict: Parsed merged config.
  """
  shutil.copy(
    ROOT / "docker-compose.yaml.example", tmp_path / "docker-compose.yaml"
  )
  shutil.copy(DEFAULTS, tmp_path / "docker-compose.defaults.yaml")
  out = subprocess.run(
    ["podman-compose", *args, "config"],
    cwd=tmp_path,
    capture_output=True,
    text=True,
    timeout=60,
    check=True,
  )
  return yaml.safe_load(out.stdout)


@pytest.mark.skipif(
  shutil.which("podman-compose") is None, reason="podman-compose not installed"
)
def test_plain_compose_config_parses_without_site_smoke(tmp_path: Path) -> None:
  config = _compose_config(tmp_path)
  assert "site_smoke" not in config["services"]
  assert "web" in config["services"]


@pytest.mark.skipif(
  shutil.which("podman-compose") is None, reason="podman-compose not installed"
)
def test_profile_smoke_config_includes_site_smoke(tmp_path: Path) -> None:
  config = _compose_config(tmp_path, "--profile", "smoke")
  assert config["services"]["site_smoke"]["image"] == (
    "hpcperfstats-site-smoke:unset"
  )
