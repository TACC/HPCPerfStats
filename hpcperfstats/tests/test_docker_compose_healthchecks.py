from __future__ import annotations

import re
import subprocess
from pathlib import Path

import yaml

from hpcperfstats.dbload.lib import archive_space_budget as asb

# Pages that hold the compose operator facts these tests pin.
_INSTALL_TUTORIAL = "docs/tutorials/install-hpcperfstats.md"
_COMPOSE_SERVICES_DOC = "docs/reference/compose-services.md"
_ARCHITECTURE_DOC = "docs/explanation/architecture.md"
_PIPELINE_CONFIG_DOC = "docs/reference/pipeline-configuration.md"
_UPGRADE_DOC = "docs/how-to/operate/upgrade-the-stack.md"
_RELEASE_NOTES_DOC = "docs/reference/release-notes.md"
_RABBITMQ_RECOVERY_DOC = "docs/how-to/operate/recover-rabbitmq.md"
_G1_DOCS = (
  "README.md",
  _INSTALL_TUTORIAL,
  _COMPOSE_SERVICES_DOC,
  _PIPELINE_CONFIG_DOC,
  _ARCHITECTURE_DOC,
  "docs/explanation/pipeline-concurrency.md",
)


def _compose_has_named_tmpfs_volume(
  content: str, name: str, size_opt: str
) -> bool:
  """Return True when top-level volumes define ``name`` as a sized tmpfs.

  Args:
    content: Full docker-compose.yaml text.
    name: Volume key such as ``staticfiles_ram``.
    size_opt: ``driver_opts.o`` size token such as ``256m``.
  """
  lines = content.splitlines()
  try:
    vol_i = next(i for i, line in enumerate(lines) if line == "volumes:")
  except StopIteration:
    return False
  key = f"  {name}:"
  for i, line in enumerate(lines[vol_i + 1 :], start=vol_i + 1):
    if line.startswith("  #"):
      continue
    if line == key:
      block = "\n".join(lines[i : i + 8])
      return (
        "driver: local" in block
        and "type: tmpfs" in block
        and "device: tmpfs" in block
        and f"o: size={size_opt}" in block
      )
  return False


def _compose_has_valkey_runtime_named_volume(content: str) -> bool:
  """Return True when top-level volumes define valkey_runtime as driver: local.

  Comment lines under ``volumes:`` are skipped with a linear scan. CodeQL
  py/redos (alerts 26 and 27) flagged a DOTALL nested comment-line star that
  used ``.`` to match newlines while repeating the comment group.
  """
  lines = content.splitlines()
  try:
    vol_i = next(i for i, line in enumerate(lines) if line == "volumes:")
  except StopIteration:
    return False
  i = vol_i + 1
  while i < len(lines) and lines[i].startswith("  #"):
    i += 1
  return (
    i + 1 < len(lines)
    and lines[i] == "  valkey_runtime:"
    and lines[i + 1] == "    driver: local"
  )


def test_compose_has_valkey_runtime_named_volume_skips_comments_linearly():
  """Regression: CodeQL py/redos on DOTALL comment-star skip (alerts 26, 27)."""
  assert _compose_has_valkey_runtime_named_volume(
    "volumes:\n  # a\n  # b\n  valkey_runtime:\n    driver: local\n"
  )
  assert not _compose_has_valkey_runtime_named_volume(
    "volumes:\n  # valkey_runtime:\n    driver: local\n"
  )
  assert not _compose_has_valkey_runtime_named_volume("services:\n  valkey:\n")
  src = Path(__file__).read_text()
  banned = "".join(("(?:  #.", r"*\n)*"))
  assert banned not in src


def test_docker_compose_has_healthchecks_for_core_services():
  repo_root = Path(__file__).resolve().parents[2]
  compose_path = repo_root / "docker-compose.defaults.yaml"
  content = compose_path.read_text()

  # Core infrastructure services defined in docker-compose.yaml
  for service in ["valkey", "proxy", "db", "rabbitmq"]:
    assert f"{service}:" in content
    assert "healthcheck:" in content

  assert (
    "valkey-cli ping && valkey-cli -s /run/valkey/valkey.sock ping" in content
  )
  assert "nc -z 127.0.0.1 80" in content
  assert "pg_isready" in content
  assert "rabbitmq-diagnostics" in content


def test_docker_compose_host_ports_are_parameterized_with_production_defaults():
  """Rootless development can override ports without changing production defaults."""
  repo_root = Path(__file__).resolve().parents[2]
  content = (repo_root / "docker-compose.defaults.yaml").read_text()
  settings = (repo_root / "docker-compose.yaml.example").read_text()

  expected_ports = (
    '"${HPCPERFSTATS_HTTP_PORT:-80}:80"',
    '"${HPCPERFSTATS_HTTPS_PORT:-443}:443"',
    '"${HPCPERFSTATS_SYSLOG_PORT:-514}:514/udp"',
    '"${HPCPERFSTATS_SYSLOG_PORT:-514}:514/tcp"',
    '"${HPCPERFSTATS_AMQP_PORT:-5672}:5672"',
  )
  for port in expected_ports:
    assert port in content

  assert "HPCPERFSTATS_HTTP_PORT=8080" in settings
  assert "HPCPERFSTATS_HTTPS_PORT=8443" in settings
  assert "HPCPERFSTATS_SYSLOG_PORT=1514" in settings
  assert "HPCPERFSTATS_AMQP_PORT=5673" in settings
  assert "Production defaults remain 80/443/514/5672" in settings
  assert ".env" not in settings


def test_docker_compose_registry_images_are_fully_qualified_for_podman():
  """Noninteractive rootless Podman must never prompt for a short-name registry."""
  repo_root = Path(__file__).resolve().parents[2]
  content = (repo_root / "docker-compose.defaults.yaml").read_text()

  legacy = (repo_root / "docker-compose.pg15-primary.yaml").read_text()

  assert "image: docker.io/valkey/valkey:9.2.0-alpine3.24" in content
  assert "image: docker.io/timescale/timescaledb:2.28.3-pg15" in legacy
  # Local-only images never pull (a short name would prompt for a registry).
  assert "image: hpcperfstats-db:guard1\n    pull_policy: never" in content
  assert "image: docker.io/library/rabbitmq:4.4.1-management-alpine" in content


def test_docker_compose_network_name_is_parameterized_with_production_default():
  """Test and development projects can isolate their shared Compose network."""
  repo_root = Path(__file__).resolve().parents[2]
  content = (repo_root / "docker-compose.defaults.yaml").read_text()
  runtime = (repo_root / "scripts" / "lib" / "podman_runtime.sh").read_text()

  assert "name: ${HPCPERFSTATS_NETWORK_NAME:-hpcperfstats_net}" in content
  assert "HPCPERFSTATS_NETWORK_NAME=hpcperfstats_net" in runtime
  assert "HPCPERFSTATS_NETWORK_NAME=hpcperfstats-test_net" in runtime
  assert "HPCPERFSTATS_NETWORK_NAME=hpcperfstats-dev_net" in runtime
  assert "HPCPERFSTATS_LOCAL_DATA_CONTRACT=0" in runtime
  assert "HPCPERFSTATS_LOCAL_DATA_CONTRACT=1" in runtime
  assert "-f docker-compose.yaml" not in runtime
  assert "-f docker-compose.defaults.yaml" not in runtime


def test_docker_compose_json_file_logging_rotated():
  """Stdout logging is file-backed for compose logs (Podman-safe, not journald)."""
  repo_root = Path(__file__).resolve().parents[2]
  content = (repo_root / "docker-compose.defaults.yaml").read_text()
  assert "driver: json-file" in content
  assert 'max-size: "100m"' in content
  assert 'max-file: "3"' in content
  for service in [
    "web",
    "valkey",
    "proxy",
    "db",
    "rabbitmq",
  ]:
    assert f"{service}:" in content
  assert content.count("logging: *hpc-logging") == 5
  # Podman ignores max-file and truncates at max-size, so the anchor comment
  # must not promise rotation.
  anchor_comment = content.split("x-logging: &hpc-logging", 1)[0]
  assert "Podman ignores" in anchor_comment and "truncat" in anchor_comment
  services = yaml.safe_load(content)["services"]
  for service in ["web", "valkey", "proxy", "db", "rabbitmq"]:
    logging = services[service]["logging"]
    assert logging["driver"] == "json-file"
    assert logging["options"]["max-size"] == "100m"
  # Pipeline alone keeps a larger log (>= 30 h at measured rates) so the
  # sync_timedb verify tiers can read back to the previous tier.
  pipeline_logging = services["pipeline"]["logging"]
  assert pipeline_logging == {
    "driver": "json-file",
    "options": {"max-size": "500m"},
  }
  # Anchors do not cross files: the legacy copy target spells logging out.
  legacy = (repo_root / "docker-compose.pg15-primary.yaml").read_text()
  db_pg18 = legacy.split("  db_pg18:\n", 1)[1]
  assert "driver: json-file" in db_pg18 and 'max-size: "100m"' in db_pg18


def test_docker_compose_commands_and_healthchecks_use_yaml_list_form():
  """Regression: keep argv/healthcheck tests as YAML block lists, not flow [...]."""
  repo_root = Path(__file__).resolve().parents[2]
  compose_path = repo_root / "docker-compose.defaults.yaml"
  content = compose_path.read_text()

  assert "command: [" not in content
  assert "test:\n        [" not in content
  assert 'test: ["' not in content
  assert "hps-valkey-entrypoint.sh" in content
  valkey_entrypoint = repo_root / "services-conf" / "valkey_entrypoint.sh"
  assert valkey_entrypoint.is_file(), (
    "valkey_entrypoint.sh must be a file; a directory is a leftover Podman bind"
  )
  assert "chmod 1777 /run/valkey" in valkey_entrypoint.read_text()
  assert "command:\n      - valkey-server\n" in content
  assert "      - --maxmemory\n      - 16gb\n" in content
  assert "      - --maxmemory-policy\n      - volatile-lru\n" in content
  assert '      - --io-threads\n      - "4"\n' in content
  assert "      - --unixsocket\n      - /run/valkey/valkey.sock\n" in content
  assert '      - --unixsocketperm\n      - "777"\n' in content
  # Valkey rejects the Valkey 8.10 compact-hash template flags (FATAL) and
  # ignores io-threads-do-reads; none of them may come back.
  assert "template-entries" not in content
  assert "io-threads-do-reads" not in content
  assert (
    "test:\n        - CMD-SHELL\n"
    "        - valkey-cli ping && valkey-cli -s /run/valkey/valkey.sock ping\n"
  ) in content
  assert (
    "test:\n        - CMD-SHELL\n        - nc -z 127.0.0.1 80 || exit 1\n"
    in content
  )
  assert (
    "test:\n        - CMD-SHELL\n"
    "        - rabbitmq-diagnostics -q ping || exit 1\n"
  ) in content
  assert (
    "test:\n        - CMD-SHELL\n"
    "        - pg_isready -U hpcperfstats -d postgres -h 127.0.0.1 -p 5432\n"
  ) in content
  assert "command:\n      - -c\n      - max_connections=500\n" in content


def test_valkey_entrypoint_sh_is_tracked_file_not_gitignored():
  """Root *.sh must not hide the Valkey bind-mount entrypoint.

  Signature (hpcperfstats04): missing file -> Podman creates
  services-conf/valkey_entrypoint.sh as a directory; Valkey exits 0 in <1ms.
  """
  repo_root = Path(__file__).resolve().parents[2]
  path = repo_root / "services-conf" / "valkey_entrypoint.sh"
  assert path.is_file(), "must be a file; a directory is a leftover Podman bind"
  ignored = subprocess.run(
    ["git", "check-ignore", "-v", "services-conf/valkey_entrypoint.sh"],
    cwd=repo_root,
    check=False,
    capture_output=True,
    text=True,
  )
  detail = (ignored.stdout + ignored.stderr).strip()
  # Tracked files: exit 1 (not ignored). Untracked: ``check-ignore -v`` may
  # print the ``!`` exception and exit 0. A ``*.sh`` hit without ``!`` is the
  # bug that left this file off production checkouts.
  if ignored.returncode == 0:
    assert "!services-conf/valkey_entrypoint.sh" in detail, detail
  else:
    assert ignored.returncode == 1, detail
  assert (
    "!services-conf/valkey_entrypoint.sh"
    in (repo_root / ".gitignore").read_text()
  )


def test_docker_compose_valkey_maxmemory_policy_is_volatile_lru():
  """job:v1 keys are TTL-free; allkeys-* would evict them (Q9)."""
  repo_root = Path(__file__).resolve().parents[2]
  content = (repo_root / "docker-compose.defaults.yaml").read_text()
  assert "      - --maxmemory-policy\n      - volatile-lru\n" in content
  assert "allkeys-lru" not in content
  assert "allkeys-lfu" not in content
  assert "allkeys-random" not in content


def test_compose_services_and_architecture_valkey_policy_is_volatile_lru():
  """Operator docs must match the compose Valkey eviction policy."""
  repo_root = Path(__file__).resolve().parents[2]
  services = (repo_root / _COMPOSE_SERVICES_DOC).read_text()
  architecture = (repo_root / _ARCHITECTURE_DOC).read_text()
  install = (repo_root / _INSTALL_TUTORIAL).read_text()
  pipeline_config = (repo_root / _PIPELINE_CONFIG_DOC).read_text()
  assert "volatile-lru" in services
  for text in (services, architecture, install):
    assert "allkeys-lru" not in text
  for text in (services, pipeline_config):
    assert "unix:///run/valkey/valkey.sock" in text
  assert (
    "--io-threads 4" in services
    or "`--io-threads` **4**" in services
    or "**`--io-threads 4`**" in services
  )


def test_docker_compose_web_and_pipeline_do_not_depend_on_valkey():
  """podman-compose ``depends_on`` ``condition:`` for valkey never starts it.

  Signature: hpcperfstats_valkey_1 exists, ``logs valkey`` empty, ``up`` hangs.
  ``service_started`` still hangs; do not add valkey to web/pipeline depends_on.
  Startup wait uses the Unix socket in valkeywait.py instead.
  """
  repo_root = Path(__file__).resolve().parents[2]
  content = (repo_root / "docker-compose.defaults.yaml").read_text()
  web_m = re.search(r"(?ms)^  web:\n(.*?)(?=^  [a-z].*:|\Z)", content)
  pipeline_m = re.search(r"(?ms)^  pipeline:\n(.*?)(?=^  [a-z].*:|\Z)", content)
  valkey_m = re.search(r"(?ms)^  valkey:\n(.*?)(?=^  [a-z].*:|\Z)", content)
  assert web_m, "web service not found"
  assert pipeline_m, "pipeline service not found"
  assert valkey_m, "valkey service not found"
  web = web_m.group(0)
  pipeline = pipeline_m.group(0)
  valkey = valkey_m.group(0)
  web_deps = re.search(r"(?ms)^    depends_on:\n(.*?)(?=^    [a-z]|\Z)", web)
  pipe_deps = re.search(
    r"(?ms)^    depends_on:\n(.*?)(?=^    [a-z]|\Z)", pipeline
  )
  assert web_deps is None, (
    "web must not depends_on valkey (podman-compose hang)"
  )
  assert pipe_deps, "pipeline service not found depends_on"
  assert "- web" in pipe_deps.group(0)
  assert "valkey" not in pipe_deps.group(0)
  assert "condition:" not in pipe_deps.group(0)
  assert "healthcheck:" in valkey
  assert (
    "valkey-cli ping && valkey-cli -s /run/valkey/valkey.sock ping" in valkey
  )


def test_docker_compose_valkey_unix_socket_volume_is_shared():
  """Unix socket is applicable only when valkey/web/pipeline share the runtime dir."""
  repo_root = Path(__file__).resolve().parents[2]
  content = (repo_root / "docker-compose.defaults.yaml").read_text()
  example = (repo_root / "docker-compose.yaml.example").read_text()
  overlay = (
    repo_root / "tests" / "docker-compose.test-overlay.yaml.example"
  ).read_text()
  assert "valkey_runtime:/run/valkey" in content
  assert content.count("valkey_runtime:/run/valkey") >= 3
  assert _compose_has_valkey_runtime_named_volume(content), (
    "valkey_runtime is a named volume in base compose, not a settings bind"
  )
  assert "valkey_runtime:" not in example
  assert "valkey_runtime:/run/valkey" in overlay


def test_install_tutorial_is_fresh_only_and_upgrade_doc_holds_existing_stack():
  """Installation stays greenfield; existing-stack playbooks live in the
  upgrade how-to and one-time cutovers in the release notes."""
  repo_root = Path(__file__).resolve().parents[2]
  readme = (repo_root / "README.md").read_text()
  tutorial = (repo_root / _INSTALL_TUTORIAL).read_text()
  upgrade = (repo_root / _UPGRADE_DOC).read_text()
  release_notes = (repo_root / _RELEASE_NOTES_DOC).read_text()
  readme_install = readme.split("## Install", 1)[1].split("\n## ", 1)[0]
  assert _INSTALL_TUTORIAL in readme_install
  assert "docs/reference/compose-services.md#common-commands" in readme_install
  assert _UPGRADE_DOC in readme
  assert _INSTALL_TUTORIAL in readme
  assert "../how-to/operate/upgrade-the-stack.md" in tutorial
  intro, install = tutorial.split("## Before you begin", 1)
  install = install.split("## What you built", 1)[0]
  assert "fresh install" in intro.lower()
  forbidden_in_install = (
    "## Compose Valkey service",
    "Upgrading from an older ini layout",
    "Migrating from the old layout",
    "PostgreSQL 18 migrate",
    "profile pg18-migrate",
    "io_uring",
    "./scripts/rebuild_frontend.sh",
    "./scripts/rebuild_pipeline.sh",
    "podman-compose -p hpcperfstats pull valkey",
  )
  for phrase in forbidden_in_install:
    assert phrase not in install, phrase
  required_in_upgrade = (
    "podman-compose -p hpcperfstats pull valkey",
    "pg18-migrate",
    "./scripts/rebuild_frontend.sh",
    "./scripts/rebuild_pipeline.sh",
    "migrate-to-postgresql-18.md",
  )
  # One-time cutovers (Q3): legacy INI sections and the obsolete app overlay.
  required_in_release_notes = (
    "Upgrading from an older ini layout",
    "docker-compose.app.yaml",
  )
  # PG18 runs io_method=worker; no io_uring sysctl/seccomp steps remain.
  assert "io_uring" not in upgrade
  for phrase in required_in_upgrade:
    assert phrase in upgrade, phrase
  for phrase in required_in_release_notes:
    assert phrase in release_notes, phrase


def test_docker_compose_rabbitmq_defaults_to_guest_credentials():
  repo_root = Path(__file__).resolve().parents[2]
  compose_path = repo_root / "docker-compose.defaults.yaml"
  content = compose_path.read_text()

  assert "RABBITMQ_DEFAULT_USER=guest" in content
  assert "RABBITMQ_DEFAULT_PASS=guest" in content


def test_docker_compose_rabbitmq_sets_erl_flags_allocator_tuning():
  """Keep Erlang carrier sizes + aobf strategy on the rabbitmq service env."""
  repo_root = Path(__file__).resolve().parents[2]
  compose_path = repo_root / "docker-compose.defaults.yaml"
  content = compose_path.read_text()
  rabbitmq_block = content.split("  rabbitmq:\n", 1)[1].split("\nvolumes:", 1)[
    0
  ]
  expected = "ERL_FLAGS=+MBas aobf +MBlmbcs 512 +MHlmbcs 512"

  assert expected in rabbitmq_block
  assert "RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS" not in rabbitmq_block, (
    "ERL_FLAGS already applies the allocator flags; a second copy is redundant"
  )
  services = (repo_root / _COMPOSE_SERVICES_DOC).read_text()
  upgrade = (repo_root / _UPGRADE_DOC).read_text()
  assert expected in services
  assert "ERL_FLAGS" in upgrade


def test_docker_compose_rabbitmq_allows_128mib_monitor_messages():
  """Keep the intentional 128 MiB broker maximum for large monitor payloads."""
  repo_root = Path(__file__).resolve().parents[2]
  compose_path = repo_root / "docker-compose.defaults.yaml"
  content = compose_path.read_text()
  conf_path = repo_root / "services-conf" / "rabbitmq_max_message_size.conf"

  assert (
    "rabbitmq_max_message_size.conf:/etc/rabbitmq/conf.d/20-max_message_size.conf"
    in content
  )
  conf_text = conf_path.read_text()
  assert "max_message_size = 134217728" in conf_text
  assert "max_message_size = 67108864" not in conf_text


def test_docker_compose_rabbitmq_frame_max_conf():
  """Listend AMQP frame_max 131072 must ship on broker and compose conf.d."""
  repo_root = Path(__file__).resolve().parents[2]
  compose_path = repo_root / "docker-compose.defaults.yaml"
  content = compose_path.read_text()
  conf_path = repo_root / "services-conf" / "rabbitmq_frame_max.conf"

  assert (
    "rabbitmq_frame_max.conf:/etc/rabbitmq/conf.d/22-frame_max.conf" in content
  )
  conf_text = conf_path.read_text()
  assert "frame_max = 131072" in conf_text
  assert "frame_max = 8388608" not in conf_text


def test_docker_compose_rabbitmq_defaults_to_quorum_queue_type():
  """Classic queues OOM under many monitor connections; keep quorum default."""
  repo_root = Path(__file__).resolve().parents[2]
  compose_path = repo_root / "docker-compose.defaults.yaml"
  content = compose_path.read_text()
  conf_path = repo_root / "services-conf" / "rabbitmq_default_queue_type.conf"

  assert (
    "rabbitmq_default_queue_type.conf:/etc/rabbitmq/conf.d/25-default_queue_type.conf"
    in content
  )
  conf_text = conf_path.read_text()
  assert "default_queue_type = quorum" in conf_text
  assert "default_queue_type = classic" not in conf_text


def test_docker_compose_rabbitmq_caps_quorum_wal_size():
  """Ra's fixed 60 s boot await failed on the 512 MiB default quorum WAL."""
  repo_root = Path(__file__).resolve().parents[2]
  content = (repo_root / "docker-compose.defaults.yaml").read_text()
  conf_text = (
    repo_root / "services-conf" / "rabbitmq_quorum_wal.conf"
  ).read_text()

  assert (
    "./services-conf/rabbitmq_quorum_wal.conf:"
    "/etc/rabbitmq/conf.d/27-quorum_wal.conf:ro" in content
  )
  settings = [
    ln for ln in conf_text.splitlines() if ln.strip() and ln[0] != "#"
  ]
  assert settings == ["quorum_queue.wal_max_size_bytes = 64000000"]
  services = (repo_root / _COMPOSE_SERVICES_DOC).read_text()
  assert "`quorum_queue.wal_max_size_bytes = 64000000`" in services
  assert "services-conf/rabbitmq_quorum_wal.conf" in services


def test_docs_describe_the_rabbitmq_disk_limit():
  """The generated broker limit is documented where operators look for it."""
  repo_root = Path(__file__).resolve().parents[2]
  services = (repo_root / _COMPOSE_SERVICES_DOC).read_text()
  assert "services-conf/rabbitmq_site/disk_limit.conf" in services
  assert "`rabbitmqctl set_disk_free_limit`" in services


def test_docker_compose_rabbitmq_vm_memory_cap_is_96gib():
  """Unbounded RMQ RSS OOM'd the host; 96g cgroup + 64GiB watermark headroom (lowered from 80GiB)."""
  repo_root = Path(__file__).resolve().parents[2]
  compose_path = repo_root / "docker-compose.defaults.yaml"
  content = compose_path.read_text()
  conf_path = repo_root / "services-conf" / "rabbitmq_vm_memory.conf"
  rabbitmq_block = content.split("  rabbitmq:\n", 1)[1].split("\nvolumes:", 1)[
    0
  ]

  assert (
    "rabbitmq_vm_memory.conf:/etc/rabbitmq/conf.d/35-vm_memory.conf" in content
  )
  assert "mem_limit: 96g" in rabbitmq_block
  assert "memswap_limit: 96g" in rabbitmq_block
  conf_text = conf_path.read_text()
  assert "vm_memory_high_watermark.absolute = 64GiB" in conf_text
  assert "vm_memory_high_watermark.absolute = 80GiB" not in conf_text
  assert "vm_memory_high_watermark.absolute = 96GiB" not in conf_text
  assert "vm_memory_high_watermark.relative" not in conf_text
  services = (repo_root / _COMPOSE_SERVICES_DOC).read_text()
  assert "vm_memory_high_watermark.absolute = 64GiB" in services
  assert "mem_limit: 96g" in services
  assert "memswap_limit: 96g" in services
  for rel in _G1_DOCS:
    assert "80GiB" not in (repo_root / rel).read_text(), rel


def test_docker_compose_rabbitmq_logging_warning_not_info():
  """Memory alarms at warning; forbid info flood under publisher fleets."""
  repo_root = Path(__file__).resolve().parents[2]
  compose_path = repo_root / "docker-compose.defaults.yaml"
  content = compose_path.read_text()
  conf_path = repo_root / "services-conf" / "rabbitmq_logging.conf"
  conf_text = conf_path.read_text()

  assert (
    "rabbitmq_logging.conf:/etc/rabbitmq/conf.d/30-logging_settings.conf"
    in content
  )
  assert "log.console.level = warning" in conf_text
  assert "log.console.level = info" not in conf_text
  assert "log.console.level = error" not in conf_text
  assert "log.connection.level = error" in conf_text
  assert "log.channel.level = error" in conf_text


def test_docker_compose_rabbitmq_disables_crash_dumps():
  """Production OOMs must not write erl_crash.dump / OS cores by default."""
  repo_root = Path(__file__).resolve().parents[2]
  compose_path = repo_root / "docker-compose.defaults.yaml"
  content = compose_path.read_text()
  rabbitmq_block = content.split("  rabbitmq:\n", 1)[1].split("\nvolumes:", 1)[
    0
  ]

  assert "ERL_CRASH_DUMP_SECONDS=0" in rabbitmq_block
  assert "ulimits:" in rabbitmq_block
  assert "core: 0" in rabbitmq_block
  services = (repo_root / _COMPOSE_SERVICES_DOC).read_text()
  upgrade = (repo_root / _UPGRADE_DOC).read_text()
  assert "ERL_CRASH_DUMP_SECONDS=0" in services
  assert "ERL_CRASH_DUMP_SECONDS" in upgrade


def _compose_service_block(content: str, service: str) -> str:
  match = re.search(
    rf"^  {re.escape(service)}:\n(.*?)(?=^  [A-Za-z0-9_]+:\n|^\S|\Z)",
    content,
    flags=re.MULTILINE | re.DOTALL,
  )
  assert match, f"service {service} not found"
  return match.group(1)


def test_docker_compose_stateful_service_stop_grace_periods():
  """db, rabbitmq and legacy db_pg18 get 60m before SIGKILL; valkey gets 20m."""
  repo_root = Path(__file__).resolve().parents[2]
  content = (repo_root / "docker-compose.defaults.yaml").read_text()
  legacy = (repo_root / "docker-compose.pg15-primary.yaml").read_text()

  for service in ("rabbitmq", "db"):
    block = _compose_service_block(content, service)
    assert "stop_grace_period: 60m" in block, service
  assert "stop_grace_period: 60m" in _compose_service_block(legacy, "db_pg18")
  assert "stop_grace_period: 20m" in _compose_service_block(content, "valkey")
  services = (repo_root / _COMPOSE_SERVICES_DOC).read_text()
  assert "`stop_grace_period: 60m` gives the broker" in services
  assert "`db_pg18` get 60m before SIGKILL; `valkey` gets 20m" in services
  for row in ("| `db`       | 60m", "| `rabbitmq` | 60m", "| `valkey`   | 20m"):
    assert row in services, row


def test_operator_rabbitmq_recovery_runbook_exists():
  """Preserve/extract recovery doc required; never-delete without OK."""
  repo_root = Path(__file__).resolve().parents[2]
  path = repo_root / _RABBITMQ_RECOVERY_DOC
  text = path.read_text()
  assert path.is_file()
  assert "preserve" in text.lower()
  assert "extract" in text.lower()
  assert "never delete" in text.lower()
  assert "node not running" in text.lower()
  assert "ERL_CRASH_DUMP" in text
  assert "classic" in text.lower()
  assert "rabbitmq-watcher" in text
  services = (repo_root / _COMPOSE_SERVICES_DOC).read_text()
  assert "recover-rabbitmq.md" in services
  assert "rabbitmq-watcher" in services


def test_docker_compose_proxy_runtime_tls_mount_and_entrypoint_materialize():
  repo_root = Path(__file__).resolve().parents[2]
  compose_path = repo_root / "docker-compose.defaults.yaml"
  content = compose_path.read_text()

  assert (
    "./services-conf/nginx.conf:/etc/nginx/http.d/default.conf:ro" in content
  )
  assert "proxy_ssl_source:/mnt/ssl-source:ro" in content
  assert "ssl_certs:/etc/ssl/hpcperfstats:ro" not in content
  assert "additional_contexts:" not in content
  assert "ssl_certs: ./.hpcperfstats_ssl_certs" not in content
  assert "${HPCPERFSTATS_SSL_CERTS_DIR" not in content
  assert ":-./tests/fixtures/proxy-ssl}" not in content
  assert ".hpcperfstats_ssl_certs" not in (repo_root / ".gitignore").read_text()
  assert "/etc/letsencrypt/:/etc/letsencrypt/:ro" not in content
  assert "services-conf/proxy.Dockerfile" in content
  assert "NGINX_SSL_CERT" not in content
  assert "PROXY_NGINX_TLS" not in content
  assert (
    "./services-conf/nginx-django-proxy-common.inc:/etc/nginx/nginx-django-proxy-common.inc:ro"
    in content
  )
  assert (
    "./services-conf/nginx-compress-proxy.inc:/etc/nginx/nginx-compress-proxy.inc:ro"
    in content
  )
  assert (
    "./services-conf/nginx-compress-static.inc:/etc/nginx/nginx-compress-static.inc:ro"
    in content
  )
  assert (
    "./services-conf/nginx-edge-security-headers.inc:/etc/nginx/nginx-edge-security-headers.inc:ro"
    in content
  )
  assert (
    "./services-conf/nginx-csp-no-active.inc:/etc/nginx/nginx-csp-no-active.inc:ro"
    in content
  )
  assert (
    "./services-conf/nginx-csp-django-html.inc:/etc/nginx/nginx-csp-django-html.inc:ro"
    in content
  )
  assert (
    "./services-conf/nginx-api-route-allowlist.inc:/etc/nginx/nginx-api-route-allowlist.inc:ro"
    in content
  )
  assert (repo_root / "services-conf" / "nginx-static-files.conf").exists()
  assert (
    repo_root / "services-conf" / "nginx-api-route-allowlist.inc"
  ).exists()
  assert (
    repo_root / "services-conf" / "nginx-django-proxy-common.inc"
  ).exists()
  assert (repo_root / "services-conf" / "nginx-csp-no-active.inc").exists()
  assert (repo_root / "services-conf" / "nginx-csp-django-html.inc").exists()
  assert (
    repo_root / "services-conf" / "parse_hpcperfstats_proxy_hosts.py"
  ).exists()
  assert (
    repo_root / "services-conf" / "write_nginx_proxy_allowed_hosts_include.py"
  ).exists()
  assert (
    repo_root / "services-conf" / "write_nginx_api_route_allowlist_include.py"
  ).exists()
  assert (
    repo_root / "services-conf" / "write_nginx_resolver_include.py"
  ).exists()
  assert (
    repo_root / "services-conf" / "resolve_proxy_ssl_certs_dir.py"
  ).exists()
  assert (repo_root / "services-conf" / "proxy_entrypoint.sh").exists()
  assert (repo_root / "services-conf" / "nginx.conf").exists()
  fixture = repo_root / "tests" / "fixtures" / "proxy-ssl"
  assert (fixture / "fullchain.pem").is_file()
  assert (fixture / "privkey.pem").is_file()
  assert not (repo_root / "services-conf" / "nginx.conf.example").exists()
  nginx = (repo_root / "services-conf" / "nginx.conf").read_text()
  assert "ssl_certificate /etc/ssl/hpcperfstats/fullchain.pem;" in nginx
  assert "ssl_certificate_key /etc/ssl/hpcperfstats/privkey.pem;" in nginx
  dockerfile = (repo_root / "services-conf" / "proxy.Dockerfile").read_text()
  entrypoint = (repo_root / "services-conf" / "proxy_entrypoint.sh").read_text()
  # Mount-only snippets must not also be COPY'd (single source of truth = compose volumes).
  assert "COPY services-conf/nginx-static-files.conf" not in dockerfile
  assert "COPY services-conf/nginx-api-route-allowlist.inc" not in dockerfile
  assert "COPY services-conf/nginx-edge-security-headers.inc" not in dockerfile
  assert "COPY services-conf/nginx-csp-no-active.inc" not in dockerfile
  assert "COPY services-conf/nginx-csp-django-html.inc" not in dockerfile
  assert "COPY services-conf/nginx-django-proxy-common.inc" not in dockerfile
  assert "COPY services-conf/nginx-compress-proxy.inc" not in dockerfile
  assert "COPY services-conf/nginx-compress-static.inc" not in dockerfile
  assert "nginx.conf.example" not in dockerfile
  # COPY hpcperfstats.ini fails the build when it is missing, so no fallback.
  assert "COPY hpcperfstats.ini /build/" in dockerfile
  assert "hpcperfstats.ini.example" not in dockerfile
  assert "--ini /build/hpcperfstats.ini" in dockerfile
  assert "COPY services-conf/nginx.conf /build/nginx.conf" in dockerfile
  assert "COPY --from=ssl_certs" not in dockerfile
  assert "resolve_proxy_ssl_certs_dir.py" in dockerfile
  assert "--mount=type=bind,source=/,target=/host" not in dockerfile
  assert "--host-prefix /host" not in dockerfile
  assert "--dest-dir /etc/ssl/hpcperfstats" not in dockerfile
  assert "test -f /etc/ssl/hpcperfstats/fullchain.pem" not in dockerfile
  assert "test -f /etc/ssl/hpcperfstats/privkey.pem" not in dockerfile
  assert "resolve_proxy_ssl_certs_dir.py" in entrypoint
  assert "--ssl-source-mount /mnt/ssl-source" in entrypoint
  assert "--dest-dir /etc/ssl/hpcperfstats" in entrypoint
  assert "test -f /etc/ssl/hpcperfstats/fullchain.pem" in entrypoint
  assert "test -f /etc/ssl/hpcperfstats/privkey.pem" in entrypoint
  assert "HPCPERFSTATS_SSL_CERTS_REL" in entrypoint
  # Host archive modes preserved via resolve copy; do not rewrite in Dockerfile.
  assert "chown -R root:root /etc/ssl/hpcperfstats" not in dockerfile
  assert "chmod 400 /etc/ssl/hpcperfstats/privkey.pem" not in dockerfile
  assert "chmod 600 /etc/ssl/hpcperfstats/privkey.pem" not in dockerfile
  assert "chown nginx:" not in dockerfile
  assert "services-conf/proxy-ssl" not in dockerfile
  assert not (repo_root / "services-conf" / "proxy-ssl").exists()
  assert not (repo_root / "services-conf" / "proxy-ssl.fixture").exists()


def test_proxy_dockerfile_uses_clang22_apk_toolchain() -> None:
  repo_root = Path(__file__).resolve().parents[2]
  dockerfile = (repo_root / "services-conf" / "proxy.Dockerfile").read_text()
  first_from = dockerfile.index("FROM ")
  alpine_arg = dockerfile.index("ARG ALPINE_VERSION=3.24.4")
  assert alpine_arg < first_from, (
    "ALPINE_VERSION must be declared before first FROM"
  )
  assert "clang22" in dockerfile
  assert "ENV CC=clang CXX=clang++" in dockerfile
  assert "gcc-toolchain" not in dockerfile
  assert "clang_march_native_probe.sh" in dockerfile
  _apk_before_probe = dockerfile.split("apk add", 1)[1].split(
    "clang_march_native_probe", 1
  )[0]
  assert "llvm22-dev" in _apk_before_probe, (
    "proxy ThinLTO jemalloc make needs /usr/lib/llvm22/bin/llvm-ar from llvm22-dev"
  )
  assert "bash" in _apk_before_probe, (
    "Alpine proxy-build needs bash before clang_march_native_probe RUN"
  )
  assert "test -x /usr/bin/ld.lld" in dockerfile, (
    "Alpine lld22 ships ld.lld in /usr/bin; fail closed if apk layout regresses"
  )
  assert "compiler-rt" in _apk_before_probe, (
    "Alpine clang ThinLTO bake installs compiler-rt with the clang22 toolchain"
  )
  assert "bake_clang_flags.sh" in dockerfile
  assert "alpine_pgo_profile_runtime_link.sh" not in dockerfile
  assert "-Q --help=target" not in dockerfile
  assert "NGINX_OPT_CFLAGS" not in dockerfile
  assert "hpcperfstats_alpine_thinlto_ldflags" in dockerfile


def test_proxy_dockerfile_source_builds_nginx_with_pinned_deps():
  """Regression: proxy must SHA-pin source nginx/jemalloc/zlib-ng/OpenSSL/brotli; no apk edge nginx."""
  repo_root = Path(__file__).resolve().parents[2]
  dockerfile = (repo_root / "services-conf" / "proxy.Dockerfile").read_text()
  assert "ARG NGINX_VERSION=1.31.10" in dockerfile
  assert dockerfile.count("ARG NGINX_VERSION=1.31.10") == 2
  assert (
    "ARG NGINX_SHA256=a9b690957fca84abdae8a9b52d66b1bb459282d7f01fe4b94b498ed8e977bdb3"
    in dockerfile
  )
  assert "ARG PCRE2_VERSION=10.49" in dockerfile
  assert (
    "ARG PCRE2_SHA256=53c156e1ba416a20da8e65395daa132da0d80e76910424caca3fcdae7831d384"
    in dockerfile
  )
  assert "/opt/pcre2" in dockerfile
  assert "-lpcre2-8" in dockerfile
  assert "hpcperfstats_bake_cflags proxy/pcre2" in dockerfile
  assert "--enable-jit" in dockerfile
  assert "  --with-pcre \\" not in dockerfile
  assert "pcre2-dev" not in dockerfile
  # Runtime: source /opt/pcre2 only — no apk pcre2; keep libstdc++ for brotli.
  runtime_apk = dockerfile.split("FROM alpine:${ALPINE_VERSION}")[-1]
  assert re.search(r"(?m)^\s+pcre2\s*\\?\s*$", runtime_apk) is None
  assert "apk info -e pcre2" in dockerfile
  assert "COPY --from=proxy-build /opt/pcre2" in dockerfile
  assert "libstdc++" in runtime_apk
  assert "-lstdc++" in dockerfile
  assert "/opt/libc++" not in dockerfile
  assert "ARG JEMALLOC_VERSION=5.4.0" in dockerfile
  assert "ARG JEMALLOC_SHA256=" in dockerfile
  assert (
    "bzip2" in dockerfile.split("apk add", 1)[1].split("# --- jemalloc", 1)[0]
  )
  assert "ARG ZLIB_NG_VERSION=2.3.3" in dockerfile
  assert "ARG ZLIB_NG_SHA256=" in dockerfile
  assert "ARG OPENSSL_VERSION=3.5.9" in dockerfile
  assert "ARG OPENSSL_SHA256=" in dockerfile
  assert "ARG NGX_BROTLI_VERSION=" in dockerfile
  assert "ARG NGX_BROTLI_SHA256=" in dockerfile
  assert "ARG BROTLI_VERSION=" in dockerfile
  assert "ARG BROTLI_SHA256=" in dockerfile
  assert "-mtune=native" in dockerfile
  assert "-ljemalloc" in dockerfile
  assert '--with-zlib-opt="--zlib-compat"' in dockerfile
  # Regression: nginx passes zlib-opt via CFLAGS; wrapper must promote --zlib-compat to argv.
  assert "configure.zlib-ng" in dockerfile
  assert "Compiler error reporting is too harsh" in dockerfile
  # Regression: brotli 1.1 dropped sources.lst; must cmake-install static libs for -lbrotlienc.
  assert "CMAKE_INSTALL_PREFIX=/opt/brotli" in dockerfile
  assert "BROTLI_BUILD_TOOLS=OFF" not in dockerfile
  brotli_run = dockerfile[
    dockerfile.index("# --- ngx_brotli") : dockerfile.index("# --- zstd")
  ]
  assert "CMAKE_AR=/usr/lib/llvm22/bin/llvm-ar" in brotli_run
  assert "CMAKE_EXE_LINKER_FLAGS=" in brotli_run
  assert "hpcperfstats_alpine_thinlto_ldflags" in brotli_run
  assert "test -x /opt/brotli/bin/brotli" in brotli_run
  assert "-L/opt/brotli/lib" in dockerfile
  assert "libbrotlienc.a" in dockerfile
  assert "/opt/nginx/conf/mime.types" in dockerfile
  assert "libstdc++" in dockerfile
  assert "do not ln -sf it onto itself" in dockerfile
  assert "test -e /opt/jemalloc/lib/libjemalloc.so.2" in dockerfile
  assert "no-nextprotoneg no-weak-ssl-ciphers no-ssl3 no-shared" in dockerfile
  assert "--add-module=../ngx_brotli" in dockerfile
  assert "--add-module=../zstd-nginx-module" in dockerfile
  assert "LD_PRELOAD=/opt/jemalloc/lib/libjemalloc.so.2" in dockerfile

  # Hybrid compression: pin Facebook zstd + GetPageSpeed (tokers fork) module.
  assert "ARG ZSTD_VERSION=1.6.0" in dockerfile
  assert (
    "ARG ZSTD_SHA256=2ba599ae2a257976278e7e71e998433a387bfd18aa7b78678229fd5d84f5e9b8"
    in dockerfile
  )
  assert "ARG ZSTD_NGINX_MODULE_VERSION=0.2.2" in dockerfile
  assert (
    "ARG ZSTD_NGINX_MODULE_SHA256=d4db8937f035ebb5e7efca833492611f8f5e4f710dbd3fbdd2f1aa5a85d3fe5e"
    in dockerfile
  )
  assert "GetPageSpeed/zstd-nginx-module" in dockerfile
  assert "hpcperfstats_native_base_cflags" in dockerfile
  assert "hpcperfstats_bake_cflags proxy/zstd" not in dockerfile
  assert "HAVE_ZLIB=0" in dockerfile
  assert "HAVE_LZ4=0" in dockerfile
  assert "libzstd.a" in dockerfile
  assert "-I/opt/zstd/include" in dockerfile
  assert "ZSTD_INC=/opt/zstd/include" in dockerfile
  assert "ZSTD_LIB=/opt/zstd/lib" in dockerfile
  assert "grep -Fi zstd" in dockerfile
  assert "/usr/lib/libzstd" in dockerfile
  assert "apk info -e zstd" in dockerfile
  assert "COPY --from=proxy-build /opt/zstd" not in dockerfile

  def _first_line_containing(needle: str) -> str:
    matches = [ln for ln in dockerfile.splitlines() if needle in ln]
    assert matches, f"missing Dockerfile line containing {needle!r}"
    return matches[0]

  assert "hpcperfstats_configure_cflags proxy/jemalloc" in dockerfile
  assert "hpcperfstats_bake_cflags proxy/jemalloc" in dockerfile
  jem_run = dockerfile[
    dockerfile.index("# --- jemalloc") : dockerfile.index("# --- zlib-ng")
  ]
  assert "hpcperfstats_alpine_thinlto_ldflags" in jem_run
  assert "hpcperfstats_alpine_jemalloc_export_link_toolchain" in jem_run
  assert "<<'BASH'" in jem_run, (
    "Quoted heredoc disables BuildKit host $(…) expansion for PGO shell helpers"
  )
  assert "$(hpcperfstats_configure_cflags proxy/jemalloc)" in jem_run
  assert "$$(hpcperfstats_configure_cflags proxy/jemalloc)" not in jem_run
  assert "EXTRA_LDFLAGS=" in jem_run
  assert "LDFLAGS=" in jem_run and 'AR="${AR}"' in jem_run
  assert 'NM="${NM}"' in jem_run
  assert jem_run.index(
    "hpcperfstats_alpine_jemalloc_export_link_toolchain"
  ) < jem_run.index("./configure")
  cc_opt = _first_line_containing("--with-cc-opt=")
  assert "${_cflags}" in cc_opt
  ld_opt = _first_line_containing("--with-ld-opt=")
  assert "libzstd" not in ld_opt, (
    "libzstd must fold via zstd-nginx-module static path, not --with-ld-opt (nginx configure probe)"
  )
  assert "--ld-path=/usr/bin/ld.lld" in ld_opt
  nginx_run = dockerfile[
    dockerfile.index("# --- nginx ---") : dockerfile.index(
      "# ---------------------------------------------------------------------------"
    )
  ]
  assert (
    'nginx_bake_cflags="${_cflags} -I/opt/zstd/include -I/opt/pcre2/include -DZLIB_COMPAT"'
    in nginx_run
  )
  assert "-L/opt/pcre2/lib" in nginx_run
  assert "PKG_CONFIG_PATH=" in nginx_run
  assert "grep -F /opt/pcre2" in nginx_run
  # Regression: '/lib/libpcre2' false-positive matches /opt/pcre2/lib/libpcre2-*.so
  assert "=> (/usr)?/lib/libpcre2" in dockerfile
  assert "grep -E '/usr/lib/libpcre2|/lib/libpcre2'" not in dockerfile, (
    "apk pcre2 leak guard must not substring-match /opt/pcre2/lib/"
  )
  assert "hpcperfstats_ensure_proxy_nginx_link_dirs" in nginx_run
  zlib_run = dockerfile[
    dockerfile.index("# --- zlib-ng") : dockerfile.index("# --- OpenSSL")
  ]
  assert "hpcperfstats_native_base_cflags" in zlib_run
  assert "make -j" in zlib_run and "libz.a" in zlib_run
  assert "hpcperfstats_strip_lto" in zlib_run
  assert "hpcperfstats_bake_cflags proxy/zlib-ng" not in zlib_run
  # --zlib-compat reaches configure argv; make must not override CFLAGS
  # (that dropped -DWITH_OPTIM/-DX86_SSE2: test_proxy_dockerfile_zlib_ng.py).
  assert "./configure --zlib-compat" in zlib_run
  assert 'make -j"$(nproc)" libz.a CC=clang\n' in zlib_run
  assert "hpcperfstats_bake_cflags proxy/nginx" in nginx_run
  assert 'make -j"$(nproc)" CFLAGS="${nginx_bake_cflags}"' in nginx_run
  assert 'make install CFLAGS="${nginx_bake_cflags}"' in nginx_run
  assert "if apk info -e zstd" not in nginx_run, (
    "proxy-build llvm22-dev installs zstd apk; nginx leak guard is ldd-only"
  )
  zstd_apk_guard = dockerfile.index("if apk info -e zstd")
  prod_build_end = dockerfile.index("rm -rf /build")
  assert zstd_apk_guard > prod_build_end, (
    "apk zstd guards belong at end of prod image build, not proxy-build"
  )
  openssl_opt = _first_line_containing("--with-openssl-opt=")
  assert "${_openssl_cflags}" in openssl_opt
  assert "enable-ec_nistp_64_gcc_128" in openssl_opt
  assert "no-tests" in openssl_opt, (
    "OpenSSL test programs must stay disabled (ThinLTO link storm via nginx make)"
  )
  assert "no-apps" in openssl_opt
  zlib_opt = _first_line_containing("--with-zlib-opt=")
  assert "-mtune=native" not in zlib_opt
  assert "--zlib-compat" in zlib_opt

  assert "nginx=${NGINX_EDGE_VERSION}" not in dockerfile
  assert (
    "nginx-mod-http-brotli" not in dockerfile
    or "apk info -e nginx-mod-http-brotli" in dockerfile
  )
  assert "NGINX_EDGE_VERSION" not in dockerfile
  assert "ALPINE_EDGE_MAIN" not in dockerfile
  assert "apk add" in dockerfile and "nginx=${" not in dockerfile
  assert 'CMD ["/usr/local/bin/proxy_entrypoint.sh"]' in dockerfile
  assert "ca-certificates" in dockerfile
  assert (
    "COPY services-conf/nginx-main.conf /etc/nginx/nginx.conf" in dockerfile
  )
  main = (repo_root / "services-conf" / "nginx-main.conf").read_text()
  assert "worker_processes auto;" in main
  assert "worker_cpu_affinity auto;" in main
  assert "tcp_nodelay on;" in main
  assert "open_file_cache max=10000" in main
  assert "ssl_session_tickets off;" in main
  assert "worker_processes 20" not in main
  assert "api;" not in main
  assert "client_body_early_read" not in main
  compose = (repo_root / "docker-compose.defaults.yaml").read_text()
  assert "./services-conf/nginx-main.conf:/etc/nginx/nginx.conf:ro" in compose
  for mount_only in (
    "nginx-edge-security-headers.inc",
    "nginx-csp-no-active.inc",
    "nginx-csp-django-html.inc",
    "nginx-static-files.conf",
    "nginx-api-route-allowlist.inc",
    "nginx-django-proxy-common.inc",
    "nginx-compress-proxy.inc",
    "nginx-compress-static.inc",
  ):
    assert f"COPY services-conf/{mount_only}" not in dockerfile
    assert f"./services-conf/{mount_only}:/etc/nginx/{mount_only}:ro" in compose


def test_proxy_compose_mounts_main_nginx_conf():
  """Compose must bind-mount nginx-main.conf as the process config source of truth."""
  repo_root = Path(__file__).resolve().parents[2]
  compose = (repo_root / "docker-compose.defaults.yaml").read_text()
  assert "./services-conf/nginx-main.conf:/etc/nginx/nginx.conf:ro" in compose
  assert (
    "./services-conf/nginx.conf:/etc/nginx/http.d/default.conf:ro" in compose
  )


def test_docker_compose_settings_example_declares_project_name_before_include():
  """Regression: podman-compose locks project from the first file only.

  Signature (hpcperfstats01 2026-10-07): ``docker compose logs`` looked for
  ``source_pipeline_1`` when the checkout directory basename was ``source``,
  because ``name: hpcperfstats`` lived only in the included defaults file.
  """
  repo_root = Path(__file__).resolve().parents[2]
  settings_example = (repo_root / "docker-compose.yaml.example").read_text()
  assert (
    re.search(r"(?m)^name:\s*hpcperfstats\s*$", settings_example) is not None
  )
  name_pos = settings_example.index("name: hpcperfstats")
  include_pos = settings_example.index("include:")
  assert name_pos < include_pos


def test_docker_compose_includes_settings_not_app_or_pinning():
  repo_root = Path(__file__).resolve().parents[2]
  base = (repo_root / "docker-compose.defaults.yaml").read_text()
  settings_example = (repo_root / "docker-compose.yaml.example").read_text()
  assert re.search(r"(?m)^include:", base) is None
  assert (
    re.search(
      r"(?m)^include:\s*\n\s+- docker-compose\.defaults\.yaml",
      settings_example,
    )
    is not None
  )
  assert "docker-compose.app.yaml" not in base
  assert "cpu-pinning" not in base
  assert not (repo_root / "docker-compose.app.yaml.example").exists()
  assert not (repo_root / "scripts" / "apply_compose_cpu_pinning.py").exists()
  assert not (
    repo_root / "hpcperfstats" / "dbload" / "lib" / "compose_cpu_layout.py"
  ).exists()
  assert not (
    repo_root / "hpcperfstats" / "dbload" / "lib" / "numa_topology.py"
  ).exists()


def test_docker_compose_base_omits_null_volume_stubs_for_podman_compose():
  """Regression: podman-compose fails merging null volume stubs with settings dicts.

  Signature (hpcperfstats04): ValueError: can't merge value of [hpcperfstatsdata]
  of type <class 'NoneType'> and <class 'dict'> during include merge / down.
  """
  repo_root = Path(__file__).resolve().parents[2]
  base = (repo_root / "docker-compose.defaults.yaml").read_text()
  settings = (repo_root / "docker-compose.yaml.example").read_text()
  # Site bind volumes live only in settings (include). Bare `name:` under
  # volumes parses as null and breaks podman-compose rec_merge_one.
  # valkey_runtime is a named Docker volume in base compose - not a setting.
  assert re.search(r"(?m)^volumes:\s*$", settings) is not None
  bind_names = (
    "hpcperfstatsdata",
    "staticfiles_data",
    "media_data",
    "postgres_data_pg18",
    "rabbitmq_messages",
    "ssh_keys",
    "proxy_ssl_source",
  )
  for name in bind_names:
    assert f"{name}:" in settings
    assert "driver: local" in settings
    # Service mounts in base still reference the volume names.
    assert name in base
    assert not re.search(rf"(?m)^  {name}:\s*$", base)
  assert _compose_has_valkey_runtime_named_volume(base)
  assert "valkey_runtime:" not in settings
  assert "ssl_certs:" not in settings
  assert "ssl_certs:/etc/ssl/hpcperfstats" not in base
  assert "proxy_ssl_source:/mnt/ssl-source:ro" in base
  assert "staticfiles_ram:" not in settings
  assert "media_ram:" not in settings
  # Bare `volumes:` under a service (no list items) parses as null and breaks
  # merge with the list from defaults (ValueError: NoneType vs list).
  assert re.search(r"(?m)^    volumes:\s*(?:#.*)?$", settings) is None, (
    "service-level empty volumes: stubs break podman-compose include merge"
  )


def test_docker_compose_staticfiles_ram_and_media_ram_tmpfs_not_null_stub():
  """Named tmpfs volumes live in base compose; the test overlay remaps them."""
  repo_root = Path(__file__).resolve().parents[2]
  base = (repo_root / "docker-compose.defaults.yaml").read_text()
  settings = (repo_root / "docker-compose.yaml.example").read_text()
  overlay = (
    repo_root / "tests" / "docker-compose.test-overlay.yaml.example"
  ).read_text()
  assert _compose_has_named_tmpfs_volume(base, "staticfiles_ram", "64m")
  assert _compose_has_named_tmpfs_volume(base, "media_ram", "32m")
  assert "staticfiles_ram:/home/hpcperfstats/staticfiles-ram" in base
  assert "media_ram:/home/hpcperfstats/media-ram" in base
  assert "staticfiles_data:/home/hpcperfstats/staticfiles" in base
  assert "staticfiles_ram:/srv/static:ro" in base
  assert "media_ram:/srv/media:ro" in base
  assert "staticfiles_data:/srv/static:ro" not in base
  assert "media_data:/srv/media:ro" not in base
  assert "STATICFILES_RAM_ROOT=/home/hpcperfstats/staticfiles-ram" in base
  assert "MEDIAFILES_RAM_ROOT=/home/hpcperfstats/media-ram" in base
  web_image = (
    repo_root / "services-conf" / "pipeline_web.Dockerfile"
  ).read_text()
  assert "STATIC_ROOT=/home/hpcperfstats/staticfiles" in web_image
  assert "STATIC_ROOT=" not in base, "the web image ENV sets STATIC_ROOT"
  assert "staticfiles_ram:" not in settings
  assert "media_ram:" not in settings
  assert "test_staticfiles_ram:/home/hpcperfstats/staticfiles-ram" in overlay
  assert "test_media_ram:/home/hpcperfstats/media-ram" in overlay
  assert "test_staticfiles_ram:/srv/static:ro" in overlay
  assert "test_media_ram:/srv/media:ro" in overlay


def test_docker_compose_db_is_pg18_and_legacy_include_keeps_hub_pg15():
  """Defaults db is homemade PG18; the legacy include keeps Hub PG15 as db
  and adds the profile-gated db18 copy target with worker I/O."""
  repo_root = Path(__file__).resolve().parents[2]
  content = (repo_root / "docker-compose.defaults.yaml").read_text()
  legacy = (repo_root / "docker-compose.pg15-primary.yaml").read_text()
  db = _compose_service_block(content, "db")
  assert "dockerfile: db.Dockerfile" in db
  assert "image: hpcperfstats-db:guard1" in db
  assert "HPCPERFSTATS_DB_ROLE=primary" in db
  assert "timescale/timescaledb" not in content
  assert "  db_pg18:" not in content
  assert "pg18-migrate" not in db
  assert "POSTGRES_DB=hpcperfstats" in db
  assert "pg_isready -U hpcperfstats -d postgres" in db
  # io_method=worker (PG18 default); io_uring and its host/container
  # loosening are gone (PG 18.6 io_uring read cancels, BUG #19725).
  for block in (db, _compose_service_block(legacy, "db_pg18")):
    assert "io_method=worker" in block
    for gone in (
      "io_uring",
      "seccomp=unconfined",
      "label=disable",
      "SYS_ADMIN",
    ):
      assert gone not in block, gone
    assert 'shm_size: "16gb"' in block
    assert "postgres_data_pg18:/var/lib/postgresql" in block
  pg15 = _compose_service_block(legacy, "db")
  assert "timescale/timescaledb:2.28.3-pg15" in pg15
  assert "io_method" not in pg15
  pg18 = _compose_service_block(legacy, "db_pg18")
  assert "pg18-migrate" in pg18 and "- db18" in pg18
  assert "HPCPERFSTATS_DB_ROLE=migrate-target" in pg18
  # The copy target must not steal alias db while Hub PG15 is the live writer.
  assert re.search(r"(?m)^\s+-\s+db\s*$", pg18) is None


def test_docker_compose_pipeline_ssh_uses_ssh_keys_volume():
  repo_root = Path(__file__).resolve().parents[2]
  content = (repo_root / "docker-compose.defaults.yaml").read_text()
  assert "ssh_keys:/hpcperfstats/.ssh/:ro" in content
  assert "HPCPERFSTATS_PIPELINE_SSH_DIR" not in content
  assert "HPCPERFSTATS_INI=/home/hpcperfstats/hpcperfstats.ini" in content
  assert (
    "./hpcperfstats.ini:/home/hpcperfstats/hpcperfstats.ini:ro" not in content
  )
  assert "target: hpcperfstats-full" in content


def test_docker_compose_web_build_uses_hpcperfstats_full_target():
  """Compose must request full image; rebuild_pipeline.sh uses pipeline-refresh explicitly."""
  repo_root = Path(__file__).resolve().parents[2]
  content = (repo_root / "docker-compose.defaults.yaml").read_text()
  assert "dockerfile: services-conf/pipeline_web.Dockerfile" in content
  assert "target: hpcperfstats-full" in content
  assert content.index("target: hpcperfstats-full") < content.index(
    "image: hpcperfstats"
  )


# Operator-facing bind devices that must stay in docker-compose.yaml.example
# (see .claude/rules/docker-compose-settings-example-sync.md).
_OPERATOR_SETTINGS_SHARED_BIND_DEVICES = (
  "device: /data/hpcperfstats_data/site_data",
  "device: /data/hpcperfstats_site/staticfiles",
  "device: /data/hpcperfstats_site/media",
  "device: /data/hpcperfstats_db/pg18",
  "device: /data/hpcperfstats_data/rabbitmq",
)

_OPERATOR_SETTINGS_EXAMPLE_SSH_DEVICE = "device: /keys_directory/.ssh"
_OPERATOR_SETTINGS_EXAMPLE_SSL_DEVICE = "device: /opt/certs"

_OPERATOR_SETTINGS_VOLUME_NAMES = (
  "hpcperfstatsdata:",
  "staticfiles_data:",
  "media_data:",
  "postgres_data_pg18:",
  "rabbitmq_messages:",
  "ssh_keys:",
  "proxy_ssl_source:",
)


def test_docker_compose_settings_example_operator_markers():
  repo_root = Path(__file__).resolve().parents[2]
  example_content = (repo_root / "docker-compose.yaml.example").read_text()
  for marker in _OPERATOR_SETTINGS_VOLUME_NAMES:
    assert marker in example_content, f"example missing volume: {marker}"
  for marker in _OPERATOR_SETTINGS_SHARED_BIND_DEVICES:
    assert marker in example_content, f"example missing bind device: {marker}"
  assert _OPERATOR_SETTINGS_EXAMPLE_SSH_DEVICE in example_content
  assert _OPERATOR_SETTINGS_EXAMPLE_SSL_DEVICE in example_content
  assert "device: /data/hpcperfstats_db/pg18" in example_content
  # New installs never get a PG15 bind (legacy sites keep theirs).
  assert "/data/hpcperfstats_db/pg15" not in example_content
  assert "  postgres_data:" not in example_content
  assert "chown -R 70:70" in example_content
  assert "HPCPERFSTATS_SSL_CERTS_REL" in example_content
  assert "ssl_certs:" not in example_content
  assert "SYS_PTRACE" in example_content
  assert "15672:15672" in example_content
  assert "5432:5432" in example_content
  assert "pgo_profiles" not in example_content
  assert "hpcperfstats_pgo" not in example_content
  assert "single `services:` map" in example_content
  assert example_content.count("\nservices:\n") == 1


def test_docker_compose_settings_example_is_valid_yaml():
  repo_root = Path(__file__).resolve().parents[2]
  example_path = repo_root / "docker-compose.yaml.example"
  parsed = yaml.safe_load(example_path.read_text())
  assert isinstance(parsed, dict)
  assert "volumes" in parsed
  assert "pgo_profiles" not in parsed["volumes"]
  # An empty override (`rabbitmq: {}`) is a no-op, and uncommenting the
  # matching hint above it would repeat the service key.
  empty = [name for name, body in parsed["services"].items() if not body]
  assert empty == [], empty


def test_nginx_server_tokens_off_once_at_http_level():
  """http-level server_tokens covers every vhost; one copy only."""
  services = Path(__file__).resolve().parents[2] / "services-conf"
  main = (services / "nginx-main.conf").read_text()
  http_block = main[main.index("http {") :]
  assert "server_tokens off;" in http_block
  assert "server_tokens" not in (services / "nginx.conf").read_text()


def test_docker_compose_settings_example_operator_parity():
  """Shared /data binds must match .example; ssh device may differ per site."""
  repo_root = Path(__file__).resolve().parents[2]
  settings_path = repo_root / "docker-compose.yaml"
  example_path = repo_root / "docker-compose.yaml.example"
  if not settings_path.is_file():
    return
  settings_content = settings_path.read_text()
  example_content = example_path.read_text()
  for marker in _OPERATOR_SETTINGS_SHARED_BIND_DEVICES:
    assert marker in settings_content, f"settings yaml missing bind: {marker}"
    assert marker in example_content, f"example missing bind: {marker}"
  for name in _OPERATOR_SETTINGS_VOLUME_NAMES:
    assert name in settings_content
    assert name in example_content
  assert "ssl_certs:" not in settings_content
  assert re.search(
    r"(?ms)^  ssh_keys:.*?^\s+device:\s+\S+",
    settings_content,
  ), "settings must set ssh_keys device"
  assert _OPERATOR_SETTINGS_EXAMPLE_SSH_DEVICE in example_content


def test_pipeline_reads_the_broker_data_read_only():
  """The space ledger sizes the broker's files; the pipeline never writes them."""
  repo_root = Path(__file__).resolve().parents[2]
  for name, volume in (
    ("docker-compose.defaults.yaml", "rabbitmq_messages"),
    (
      "tests/docker-compose.test-overlay.yaml.example",
      "test_rabbitmq_messages",
    ),
  ):
    assert (
      f"- {volume}:{asb.BROKER_DATA_DIR}:ro\n" in (repo_root / name).read_text()
    )


def test_docker_compose_test_overlay_clears_host_binds():
  repo_root = Path(__file__).resolve().parents[2]
  example = repo_root / "tests" / "docker-compose.test-overlay.yaml.example"
  overlay_path = repo_root / "tests" / "docker-compose.test-overlay.yaml"
  assert example.is_file(), "committed test overlay template missing"
  overlay = example.read_text()
  if overlay_path.is_file():
    # Local (gitignored) copy must keep the same bind-clearing contract.
    for name in (
      "test_hpcperfstatsdata",
      "test_staticfiles_data",
      "test_media_data",
      "test_staticfiles_ram",
      "test_media_ram",
      "test_postgres_data_pg18",
      "test_rabbitmq_messages",
      "test_ssh_keys",
      "test_proxy_ssl_source",
    ):
      assert name in overlay_path.read_text()
    assert "valkey_runtime:/run/valkey" in overlay_path.read_text()
    assert "test_ssl_certs" not in overlay_path.read_text()
  for name in (
    "test_hpcperfstatsdata",
    "test_staticfiles_data",
    "test_media_data",
    "test_staticfiles_ram",
    "test_media_ram",
    "test_postgres_data_pg18",
    "test_rabbitmq_messages",
    "test_ssh_keys",
    "test_proxy_ssl_source",
  ):
    assert name in overlay
  assert "test_staticfiles_ram:/srv/static:ro" in overlay
  assert "test_media_ram:/srv/media:ro" in overlay
  assert "test_staticfiles_data:/srv/static:ro" not in overlay
  assert "test_media_data:/srv/media:ro" not in overlay
  assert "test_postgres_data_pg18:/var/lib/postgresql" in overlay
  assert "/var/lib/postgresql/data" not in overlay
  assert "  test_postgres_data:" not in overlay
  assert "test_proxy_ssl_source:/mnt/ssl-source:ro" in overlay
  assert "device: ./tests/fixtures/proxy-ssl" in overlay
  assert "test_ssl_certs" not in overlay
  assert "/data/hpcperfstats" not in overlay
  assert "/opt/hpcperfstats" not in overlay
  assert "/etc/ssl/hpcperfstats" not in overlay
  assert "additional_contexts:" not in overlay
  assert "ssl_certs: ./tests/fixtures/proxy-ssl" not in overlay


def test_docker_compose_pipeline_has_no_process_pool_shared_memory_override():
  """Thread-only pipeline workers do not require a service /dev/shm override."""
  import re

  repo_root = Path(__file__).resolve().parents[2]
  content = (repo_root / "docker-compose.defaults.yaml").read_text()
  # Extract the pipeline service block until the next top-level service key.
  m = re.search(
    r"(?ms)^  pipeline:\n(.*?)(?=^  [a-z].*:|\Z)",
    content,
  )
  assert m, "pipeline service not found"
  block = m.group(0)
  assert "POSIX SharedMemory for listend live-DB enqueue" not in block
  assert "shm_size:" not in block
  db_m = re.search(
    r"(?ms)^  db:\n(.*?)(?=^  [a-z].*:|\Z)",
    content,
  )
  assert db_m, "db service not found"
  assert 'shm_size: "16gb"' in db_m.group(0)


def test_docker_compose_postgres_unix_socket_shared_with_password_auth():
  """web/pipeline reach PG15 over the shared tmpfs socket; socket needs scram.

  The image default ``local all all trust`` would let any socket client log
  in as the superuser without a password, unlike network clients (scram).
  TCP 5432 must stay on: only the default ini host moves to the socket.
  """
  repo_root = Path(__file__).resolve().parents[2]
  content = (repo_root / "docker-compose.defaults.yaml").read_text()
  example = (repo_root / "docker-compose.yaml.example").read_text()
  overlay = (
    repo_root / "tests" / "docker-compose.test-overlay.yaml.example"
  ).read_text()
  ini_example = (repo_root / "hpcperfstats.ini.example").read_text()
  hba = (repo_root / "services-conf" / "postgres_pg_hba.conf").read_text()

  # db + web + pipeline + site_smoke share the socket dir. The legacy PG15 db
  # keeps it (volumes !override lists it); the copy target db_pg18 must not
  # mount it (same port -> socket lock clash) but enforces the same auth.
  legacy = (repo_root / "docker-compose.pg15-primary.yaml").read_text()
  assert content.count("postgres_runtime:/run/postgresql") == 4
  assert legacy.count("postgres_runtime:/run/postgresql") == 1
  pg18 = legacy.split("  db_pg18:\n", 1)[1]
  assert "- postgres_runtime:" not in pg18
  assert "      - hba_file=/etc/postgresql/pg_hba.conf\n" in pg18
  assert "postgres_pg_hba.conf:/etc/postgresql/pg_hba.conf:ro" in pg18
  assert "  postgres_runtime:\n    driver: local\n" in content
  assert "      type: tmpfs\n" in content
  assert "postgres_runtime:" not in example
  assert overlay.count("postgres_runtime:/run/postgresql") == 3
  assert "postgres_pg_hba.conf:/etc/postgresql/pg_hba.conf:ro" in overlay

  assert "      - hba_file=/etc/postgresql/pg_hba.conf\n" in content
  assert (
    "./services-conf/postgres_pg_hba.conf:/etc/postgresql/pg_hba.conf:ro"
    in content
  )
  rules = [
    line.split()
    for line in hba.splitlines()
    if line.strip() and not line.lstrip().startswith("#")
  ]
  local_methods = {r[-1] for r in rules if r[0] == "local"}
  assert local_methods == {"scram-sha-256"}
  assert ["host", "all", "all", "all", "scram-sha-256"] in rules
  assert not any(r[-1] == "trust" and r[0] == "local" for r in rules)

  # Network path stays: port and healthcheck unchanged.
  assert (
    "pg_isready -U hpcperfstats -d postgres -h 127.0.0.1 -p 5432" in content
  )
  # The socket is the code default; the example documents it commented.
  from hpcperfstats.dbload.lib import conf_parser

  assert conf_parser.ini_registry_default("host") == "/run/postgresql"
  assert "\n# host = /run/postgresql\n" in ini_example
  assert conf_parser.ini_registry_default("port") == "5432"
  assert "\n# port = 5432\n" in ini_example


def test_web_has_shallow_healthz_healthcheck():
  """web probes the internal /healthz (no DB) on loopback, after startup."""
  repo_root = Path(__file__).resolve().parents[2]
  compose = yaml.safe_load(
    (repo_root / "docker-compose.defaults.yaml").read_text()
  )
  check = compose["services"]["web"]["healthcheck"]
  test = " ".join(check["test"])
  assert "curl -fsS" in test
  assert "http://127.0.0.1:8000/healthz" in test
  # django_startup.sh runs migrate/collectstatic/heal before gunicorn binds.
  assert check["start_period"].endswith("s")
  assert int(check["start_period"][:-1]) >= 300
  assert check["timeout"] == "5s"
  # The proxy keeps its own TCP-only check.
  assert "nc -z 127.0.0.1 80" in " ".join(
    compose["services"]["proxy"]["healthcheck"]["test"]
  )
