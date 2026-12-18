"""Host tests for ``tests/run_daemon_smoke.sh`` (listend / metrics tier).

The wrapper runs in the stubbed checkout of
``test_run_sync_smoke_wrappers.Rig``: fake ``podman`` (``ps``, ``inspect``,
``logs``, ``exec`` with the stdin bundle recorded, ``run`` with a fake
analyzer), fake ``podman-compose`` (the broker queue table), a ``timeout``
stub that can fake a timed-out ``rabbitmqctl``, and fake ``flock`` /
``sleep``. The tests pin the argv of every podman call, the stdin bundle of
each daemon, the ``rabbitmq_queues.rc`` record on success, failure and
timeout, the pipeline log window (rabbitmq-watcher lines kept), private
modes, exit passthrough and the ``LISTEND-HARNESS-*`` /
``METRICS-HARNESS-*`` failures.

Attributes:
  LIST_QUEUES (list[str]): The ``rabbitmqctl`` argv after ``exec -T``.
"""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path

import pytest

from hpcperfstats.tests.sync_smoke_import import CHECKOUT_ROOT
from hpcperfstats.tests.test_run_sync_smoke_wrappers import (
  IMAGE,
  LOG_LINES,
  QUEUE_ROWS,
  WEB_COMMIT,
  Rig,
)

# isort: off
# listend_smoke resolves only after sync_smoke_import put it on sys.path.
from listend_smoke.signatures import SIG
# isort: on

LIST_QUEUES = [
  "rabbitmqctl",
  "list_queues",
  "-q",
  "--no-table-headers",
  "name",
  "type",
  "messages_ready",
  "messages_unacknowledged",
  "consumers",
]


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
  """Provide a fresh stubbed checkout.

  Args:
    tmp_path (Path): pytest temporary directory.

  Returns:
    Rig: The rig.
  """
  return Rig(tmp_path)


def _daemon(
  rig: Rig, daemon: str, deploy: Path, *args: str, **env: str
) -> object:
  """Run ``run_daemon_smoke.sh --daemon <daemon>`` for one tier.

  Args:
    rig (Rig): Stubbed checkout.
    daemon (str): ``listend`` or ``metrics``.
    deploy (Path): Deploy dir.
    *args (str): More wrapper arguments (``--tier`` defaults to t0 with
      ``--now`` when absent).
    **env (str): Extra environment variables.

  Returns:
    subprocess.CompletedProcess: Finished process.
  """
  tier = [] if "--tier" in args else ["--tier", "t0", "--now"]
  return rig.run(
    "run_daemon_smoke.sh",
    "--daemon",
    daemon,
    "--deploy-dir",
    str(deploy),
    *tier,
    *args,
    **env,
  )


def _value(argv: list[str], flag: str) -> str:
  """Return the value after ``flag`` in ``argv``.

  Args:
    argv (list[str]): Argument list.
    flag (str): Option name.

  Returns:
    str: Its value.
  """
  return argv[argv.index(flag) + 1]


@pytest.mark.parametrize("daemon", ["listend", "metrics"])
def test_podman_argv_and_tier_files(
  rig: Rig, tmp_path: Path, daemon: str
) -> None:
  deploy = tmp_path / "deploy_smoke" / rig.deploy_id
  result = _daemon(rig, daemon, deploy)
  assert result.returncode == 0, result.stderr
  deploy = deploy.resolve()
  tier = deploy / f"{daemon}_t0"
  broker_logs = [["logs", "p_rabbitmq_1"]] if daemon == "listend" else []
  assert rig.podman_calls("logs") == [
    ["logs", "--timestamps", "--since", str(rig.started), "p_pipeline_1"],
    *broker_logs,
  ]
  assert (tier / "pipeline.log").read_text().splitlines() == list(LOG_LINES)
  assert int((tier / "log_capture_end").read_text()) >= rig.started
  assert json.loads((tier / "facts.json").read_text()) == {"schema_version": 1}
  execs = [c for c in rig.podman_calls("exec") if "python3" in c]
  assert execs == [
    ["exec", "-i", "-u", "hpcperfstats", "p_pipeline_1", "python3", "-I", "-"]
  ]
  mount = f"/srv/deploy_smoke/{rig.deploy_id}"
  tests = rig.root.resolve() / "tests"
  harness = [
    arg
    for name in (
      "sync_smoke",
      "site_smoke",
      "smoke_core",
      "listend_smoke",
      "metrics_smoke",
    )
    for arg in ("-v", f"{tests}/{name}:/srv/sync_smoke_harness/{name}:ro,rbind")
  ]
  assert rig.analyze_argv(daemon) == [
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
    *harness,
    "-v",
    f"{deploy}:{mount}:rbind",
    IMAGE,
    "-m",
    f"{daemon}_smoke.analyze",
    "--tier",
    "t0",
    "--tier-dir",
    f"{mount}/{daemon}_t0",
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
  assert result.stdout.splitlines()[-1] == (
    f"{daemon}-smoke: exit=0 tier=t0 report={tier}/report.json"
  )


def test_listend_stdin_bundle_and_rabbitmq_capture(
  rig: Rig, tmp_path: Path
) -> None:
  result = _daemon(rig, "listend", tmp_path / "d")
  assert result.returncode == 0, result.stderr
  assert (rig.state / "exec_stdin").read_text() == (
    "# base\n# readonly\n# listend facts\n"
  )
  assert [json.loads(c) for c in rig.lines("compose_calls")] == [
    ["-p", "hpcperfstats", "exec", "-T", "rabbitmq", *LIST_QUEUES]
  ]
  timeouts = [c for c in rig.lines("timeout_calls") if "podman-compose" in c]
  assert timeouts == [
    "-k 10 60 podman-compose -p hpcperfstats exec -T rabbitmq "
    + " ".join(LIST_QUEUES)
  ]
  tier = tmp_path / "d" / "listend_t0"
  assert (tier / "rabbitmq_queues.txt").read_text() == QUEUE_ROWS
  assert (tier / "rabbitmq_queues.rc").read_text() == "0\n"
  order = rig.lines("order")
  assert order.index("podman-compose") < max(
    i for i, o in enumerate(order) if o == "podman run"
  )


def test_metrics_stdin_bundle_has_the_readonly_module_and_no_broker(
  rig: Rig, tmp_path: Path
) -> None:
  result = _daemon(rig, "metrics", tmp_path / "d")
  assert result.returncode == 0, result.stderr
  assert (rig.state / "exec_stdin").read_text() == (
    "# base\n# readonly\n# metrics facts\n"
  )
  assert not rig.lines("compose_calls")
  assert not (tmp_path / "d" / "metrics_t0" / "rabbitmq_queues.rc").exists()


@pytest.mark.parametrize(
  ("env", "rc"),
  [
    ({"STUB_RMQ_RC": "2"}, "2"),
    ({"STUB_RMQ_TIMEOUT_RC": "124"}, "124"),
    ({"STUB_RMQ_TIMEOUT_RC": "137"}, "137"),
  ],
  ids=["rabbitmqctl-fails", "timeout", "timeout-killed"],
)
def test_rabbitmq_rc_is_always_recorded(
  rig: Rig, tmp_path: Path, env: dict[str, str], rc: str
) -> None:
  result = _daemon(rig, "listend", tmp_path / "d", **env)
  assert result.returncode == 0, result.stderr
  tier = tmp_path / "d" / "listend_t0"
  assert (tier / "rabbitmq_queues.rc").read_text() == f"{rc}\n"
  assert (tier / "rabbitmq_queues.txt").read_text().startswith("stats\t")
  assert f"rabbitmqctl list_queues exited {rc}" in result.stderr
  rig.analyze_argv("listend")


BOOT_LOG = (
  "2026-12-16 15:25:01 [error] <0.9.0> BOOT FAILED\n"
  "2026-12-16 15:25:01 [error] <0.9.0> {failed_to_start_child,ra_log_wal,"
  "{timeout,{gen_server,call,[ra_log_segment_writer,await,60000]}}}\n"
  "2026-12-16 15:26:30 [info] <0.9.0> Server startup complete\n"
)


def _boot_record(tier: Path) -> dict[str, str]:
  """Return the ``key=value`` pairs of a tier's ``rabbitmq_boot.txt``.

  Args:
    tier (Path): Tier dir.

  Returns:
    dict[str, str]: Keys to their (possibly empty) values.
  """
  text = (tier / "rabbitmq_boot.txt").read_text()
  return dict(ln.split("=", 1) for ln in text.splitlines())


def test_listend_t0_records_the_broker_boot(rig: Rig, tmp_path: Path) -> None:
  result = _daemon(
    rig,
    "listend",
    tmp_path / "d",
    STUB_RMQ_LOG=BOOT_LOG * 2,
    STUB_RMQ_RESTARTS="2",
    STUB_RMQ_CREATED="1797000000",
  )
  assert result.returncode == 0, result.stderr
  tier = tmp_path / "d" / "listend_t0"
  assert _boot_record(tier) == {
    "created": "1797000000",
    "restart_count": "2",
    "boot_failed": "2",
    "segment_writer_await": "2",
  }
  assert (tier / "rabbitmq_boot.rc").read_text() == "0\n"
  assert [
    "inspect",
    "-f",
    "{{.Created.Unix}} {{.RestartCount}}",
    "p_rabbitmq_1",
  ] in rig.podman_calls("inspect")
  timeouts = [c for c in rig.lines("timeout_calls") if "podman logs" in c]
  assert timeouts == ["-k 10 60 podman logs p_rabbitmq_1"]


def test_clean_broker_log_counts_zero(rig: Rig, tmp_path: Path) -> None:
  result = _daemon(rig, "listend", tmp_path / "d")
  assert result.returncode == 0, result.stderr
  record = _boot_record(tmp_path / "d" / "listend_t0")
  assert (record["boot_failed"], record["segment_writer_await"]) == ("0", "0")
  assert record["restart_count"] == "0"


@pytest.mark.parametrize(
  ("env", "rc"),
  [
    ({"STUB_RMQ_LOGS_RC": "125"}, "125"),
    ({"STUB_RMQ_LOGS_TIMEOUT_RC": "124"}, "124"),
    ({"STUB_RMQ_RESTARTS": "x"}, "1"),
  ],
  ids=["logs-fail", "logs-timeout", "inspect-unreadable"],
)
def test_broker_boot_rc_is_always_recorded(
  rig: Rig, tmp_path: Path, env: dict[str, str], rc: str
) -> None:
  result = _daemon(rig, "listend", tmp_path / "d", **env)
  assert result.returncode == 0, result.stderr
  tier = tmp_path / "d" / "listend_t0"
  assert (tier / "rabbitmq_boot.rc").read_text() == f"{rc}\n"
  assert set(_boot_record(tier)) == {
    "created",
    "restart_count",
    "boot_failed",
    "segment_writer_await",
  }
  assert f"rabbitmq boot capture exited {rc}" in result.stderr
  rig.analyze_argv("listend")


def test_no_rabbitmq_container_records_rc_1(rig: Rig, tmp_path: Path) -> None:
  (rig.state / "ps").write_text("p_web_1 web\np_pipeline_1 pipeline\n")
  result = _daemon(rig, "listend", tmp_path / "d")
  assert result.returncode == 0, result.stderr
  tier = tmp_path / "d" / "listend_t0"
  assert (tier / "rabbitmq_boot.rc").read_text() == "1\n"
  assert ["logs", "p_rabbitmq_1"] not in rig.podman_calls("logs")


def test_broker_boot_is_captured_at_t0_only(rig: Rig, tmp_path: Path) -> None:
  deploy = tmp_path / "d"
  assert _daemon(rig, "listend", deploy).returncode == 0
  result = _daemon(rig, "listend", deploy, "--tier", "t1")
  assert result.returncode == 0, result.stderr
  assert not (deploy / "listend_t1" / "rabbitmq_boot.rc").exists()
  metrics = _daemon(rig, "metrics", tmp_path / "e")
  assert metrics.returncode == 0, metrics.stderr
  assert not (tmp_path / "e" / "metrics_t0" / "rabbitmq_boot.rc").exists()


def test_boot_tokens_match_the_signature_literals() -> None:
  text = (CHECKOUT_ROOT / "tests" / "run_daemon_smoke.sh").read_text()
  for name, sid in (
    ("BOOT_FAILED_TOKEN", "BROKER-BOOT-FAILED"),
    ("SEGMENT_WRITER_AWAIT_TOKEN", "BROKER-BOOT-SEGMENT-WRITER-AWAIT"),
  ):
    assert f"readonly {name}='{SIG[sid].literal}'\n" in text


def test_project_reaches_podman_ps_and_podman_compose(
  rig: Rig, tmp_path: Path
) -> None:
  result = _daemon(
    rig,
    "listend",
    tmp_path / "d",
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
  compose = json.loads(rig.lines("compose_calls")[0])
  assert compose[:2] == ["-p", "hpcperfstats-test"]


@pytest.mark.parametrize("daemon", ["listend", "metrics"])
def test_tier_capture_from_the_deploy_dir_is_used_as_is(
  rig: Rig, tmp_path: Path, daemon: str
) -> None:
  deploy = tmp_path / "d"
  deploy.mkdir(mode=0o700)
  log = deploy / "pipeline_t1.log"
  log.write_text("2026-11-30T16:00:00Z [rabbitmq-watcher] memory band=high\n")
  (deploy / "pipeline_t1.log_capture_end").write_text("1795860000\n")
  result = _daemon(
    rig, daemon, deploy, "--tier", "t1", "--pipeline-log", str(log)
  )
  assert result.returncode == 0, result.stderr
  assert not rig.podman_calls("logs")
  tier = deploy / f"{daemon}_t1"
  assert (tier / "pipeline.log").read_text() == log.read_text()
  assert (tier / "log_capture_end").read_text() == "1795860000\n"


@pytest.mark.parametrize(
  "where", ["outside", "no-end-file", "symlink"], ids=str
)
def test_bad_tier_capture_is_harness_error(
  rig: Rig, tmp_path: Path, where: str
) -> None:
  deploy = tmp_path / "d"
  deploy.mkdir()
  log = (tmp_path if where == "outside" else deploy) / "pipeline_t0.log"
  target = tmp_path / "elsewhere.log"
  target.write_text("x\n")
  if where == "symlink":
    log.symlink_to(target)
  else:
    log.write_text("x\n")
  if where != "no-end-file":
    Path(f"{log}_capture_end").write_text("1795860000\n")
  result = _daemon(rig, "metrics", deploy, "--pipeline-log", str(log))
  assert result.returncode == 3
  assert "METRICS-HARNESS-LOG-CAPTURE" in result.stderr
  assert not rig.podman_calls("run")


def test_t1_reads_since_previous_capture_end_and_prev_tier(
  rig: Rig, tmp_path: Path
) -> None:
  deploy = tmp_path / "d"
  (deploy / "listend_t0").mkdir(parents=True)
  (deploy / "listend_t0" / "log_capture_end").write_text("1795850000\n")
  (deploy / "sync_t0").mkdir()
  result = _daemon(rig, "listend", deploy, "--tier", "t1")
  assert result.returncode == 0, result.stderr
  assert not [o for o in rig.lines("order") if o.startswith("sleep")]
  assert _value(rig.podman_calls("logs")[0], "--since") == "1795850000"
  argv = rig.analyze_argv("listend")
  assert _value(argv, "--prev-tier-dir") == "/srv/deploy_smoke/d/listend_t0"


def test_t0_waits_without_the_lock(rig: Rig, tmp_path: Path) -> None:
  result = rig.run(
    "run_daemon_smoke.sh",
    "--daemon",
    "metrics",
    "--tier",
    "t0",
    "--deploy-dir",
    str(tmp_path / "d"),
  )
  assert result.returncode == 0, result.stderr
  order = rig.lines("order")
  sleep = next(i for i, o in enumerate(order) if o.startswith("sleep "))
  flock = next(i for i, o in enumerate(order) if o.startswith("flock "))
  assert sleep < flock
  assert "--now" not in rig.analyze_argv("metrics")


@pytest.mark.parametrize("code", ["1", "2"])
@pytest.mark.parametrize("daemon", ["listend", "metrics"])
def test_exit_follows_the_analyzer(
  rig: Rig, tmp_path: Path, daemon: str, code: str
) -> None:
  result = _daemon(rig, daemon, tmp_path / "d", STUB_ANALYZE_EXIT=code)
  assert result.returncode == int(code)
  assert result.stdout.splitlines()[-1].startswith(
    f"{daemon}-smoke: exit={code} tier=t0 "
  )


@pytest.mark.parametrize("daemon", ["listend", "metrics"])
def test_analyzer_without_exit_line_is_harness_error(
  rig: Rig, tmp_path: Path, daemon: str
) -> None:
  result = _daemon(rig, daemon, tmp_path / "d", STUB_ANALYZE_NO_LINE="1")
  assert result.returncode == 3
  assert f"{daemon.upper()}-HARNESS-NO-EXIT" in result.stderr
  assert result.stdout.splitlines()[-1].startswith(f"{daemon}-smoke: exit=3 ")


def test_failed_facts_still_runs_the_analyzer(rig: Rig, tmp_path: Path) -> None:
  result = _daemon(rig, "metrics", tmp_path / "d", STUB_FACTS_RC="1")
  assert result.returncode == 0, result.stderr
  assert "facts collection" in result.stderr
  assert not (tmp_path / "d" / "metrics_t0" / "facts.json").exists()
  rig.analyze_argv("metrics")


@pytest.mark.parametrize(
  ("daemon", "missing"),
  [
    ("listend", "listend_smoke/analyze.py"),
    ("listend", "listend_smoke/collect_facts.py"),
    ("listend", "smoke_core/readonly_db.py"),
    ("metrics", "smoke_core/readonly_db.py"),
    ("metrics", "metrics_smoke/__init__.py"),
  ],
)
def test_missing_harness_is_harness_error(
  rig: Rig, tmp_path: Path, daemon: str, missing: str
) -> None:
  (rig.root / "tests" / missing).unlink()
  result = _daemon(rig, daemon, tmp_path / "d")
  assert result.returncode == 3
  assert (
    f"{daemon.upper()}-HARNESS-NO-HARNESS: tests/{missing} missing"
    in result.stderr
  )
  assert not rig.lines("podman_calls")


def test_lock_busy_is_harness_busy(rig: Rig, tmp_path: Path) -> None:
  result = _daemon(rig, "listend", tmp_path / "d", STUB_FLOCK_RC="1")
  assert result.returncode == 3
  assert "LISTEND-HARNESS-BUSY" in result.stderr
  assert rig.lines("flock_calls") == ["-n 9", "-w 600 9"]
  assert not rig.podman_calls("logs")


def test_without_pipeline_is_harness_error(rig: Rig, tmp_path: Path) -> None:
  (rig.state / "ps").write_text("p_web_1 web\n")
  result = _daemon(rig, "metrics", tmp_path / "d")
  assert result.returncode == 3
  assert "METRICS-HARNESS-NO-PIPELINE" in result.stderr


def test_refuses_non_root_without_project(rig: Rig, tmp_path: Path) -> None:
  result = _daemon(rig, "listend", tmp_path / "d", STUB_UID="1000")
  assert result.returncode == 3
  assert "LISTEND-HARNESS-NOT-ROOT" in result.stderr


@pytest.mark.parametrize(
  "args",
  [
    ["--tier", "t0", "--deploy-dir", "/x"],
    ["--daemon", "sync", "--tier", "t0", "--deploy-dir", "/x"],
    ["--daemon", "listend", "--tier", "t3", "--deploy-dir", "/x"],
    ["--daemon", "listend", "--tier", "t0"],
  ],
)
def test_usage_errors(rig: Rig, args: list[str]) -> None:
  result = rig.run("run_daemon_smoke.sh", *args)
  assert result.returncode == 3
  assert "HARNESS-USAGE" in result.stderr
  assert not rig.lines("podman_calls")


def test_files_are_private_under_a_loose_umask(
  rig: Rig, tmp_path: Path
) -> None:
  deploy = tmp_path / "deploy_smoke" / rig.deploy_id
  old = os.umask(0o022)
  try:
    result = _daemon(rig, "listend", deploy)
  finally:
    os.umask(old)
  assert result.returncode == 0, result.stderr
  paths = [deploy, *deploy.rglob("*")]
  assert {
    "pipeline.log",
    "log_capture_end",
    "facts.json",
    "rabbitmq_queues.txt",
    "rabbitmq_queues.rc",
  } <= {p.name for p in paths}
  loose = [
    (str(p.relative_to(deploy)), oct(p.stat().st_mode & 0o777))
    for p in paths
    if p.stat().st_mode & 0o077
  ]
  assert not loose
