"""listend_smoke collect_facts.py and rabbitmq_facts.py.

The collector runs the way the deploy smoke streams it into the pipeline:
``python3 -I -`` with the ``facts_bundle listend`` program
(collector_base.py + collect_facts.py) on stdin, the archive dir and Valkey
location from the environment overrides or an ``HPCPERFSTATS_INI`` file.
Valkey is a fake unix-socket server thread that speaks the RESP subset the
collector uses (AUTH, SELECT, SCAN, TTL, GETRANGE) and records every command.
"""

from __future__ import annotations

import fnmatch
import json
import os
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import jsonschema
import pytest

from hpcperfstats.tests.sync_smoke_import import HARNESS_PARENT
from hpcperfstats.tests.test_smoke_collector_base import (
  bundle_source,
  load_bundle,
)

# isort: off
# listend_smoke resolves only after sync_smoke_import put tests/ on sys.path.
from listend_smoke import rabbitmq_facts as rf
# isort: on

BUNDLE = bundle_source("listend")
cf = load_bundle("listend")
SCHEMA = json.loads(
  (HARNESS_PARENT / "listend_smoke" / "facts_schema.json").read_text()
)
NOW = 1796100000.0
TTL = cf.RECENT_HOST_TTL_SECONDS


class FakeValkey:
  """Unix-socket RESP server over an in-memory key store."""

  def __init__(self, keys: dict[str, tuple[bytes | None, int]]):
    self.keys = keys
    self.commands: list[list[str]] = []
    self.sock_dir = tempfile.mkdtemp(prefix="lsv")
    self.path = os.path.join(self.sock_dir, "v.sock")
    fake = self

    class Handler(socketserver.BaseRequestHandler):
      def handle(self) -> None:
        buf = b""
        while data := self.request.recv(65536):
          buf += data
          while (parsed := _parse_request(buf)) is not None:
            cmd, buf = parsed
            fake.commands.append(cmd)
            self.request.sendall(fake.reply(cmd))

    self.server = socketserver.ThreadingUnixStreamServer(self.path, Handler)
    self.server.daemon_threads = True
    threading.Thread(target=self.server.serve_forever, daemon=True).start()

  def reply(self, cmd: list[str]) -> bytes:
    name = cmd[0].upper()
    if name in ("AUTH", "SELECT"):
      return b"+OK\r\n"
    if name == "SCAN":
      start = int(cmd[1])
      pattern = cmd[cmd.index("MATCH") + 1]
      count = int(cmd[cmd.index("COUNT") + 1])
      names = sorted(self.keys)
      page = names[start : start + count]
      nxt = start + count if start + count < len(names) else 0
      hits = [k for k in page if fnmatch.fnmatchcase(k, pattern)]
      out = b"*2\r\n" + _bulk(str(nxt).encode()) + b"*%d\r\n" % len(hits)
      return out + b"".join(_bulk(k.encode()) for k in hits)
    if name == "TTL":
      return b":%d\r\n" % (self.keys[cmd[1]][1] if cmd[1] in self.keys else -2)
    if name == "GETRANGE":
      value = (self.keys.get(cmd[1]) or (b"", 0))[0] or b""
      return _bulk(value[int(cmd[2]) : int(cmd[3]) + 1])
    return b"-ERR unknown command\r\n"

  def close(self) -> None:
    self.server.shutdown()
    self.server.server_close()
    shutil.rmtree(self.sock_dir, ignore_errors=True)


def _bulk(data: bytes) -> bytes:
  return b"$%d\r\n%s\r\n" % (len(data), data)


def _parse_request(buf: bytes) -> tuple[list[str], bytes] | None:
  """Parse one RESP array request, or None when it is incomplete."""
  if not buf.startswith(b"*") or b"\r\n" not in buf:
    return None
  head, rest = buf.split(b"\r\n", 1)
  args = []
  for _ in range(int(head[1:])):
    if b"\r\n" not in rest:
      return None
    size_line, rest = rest.split(b"\r\n", 1)
    size = int(size_line[1:])
    if len(rest) < size + 2:
      return None
    args.append(rest[:size].decode())
    rest = rest[size + 2 :]
  return args, rest


@pytest.fixture
def valkey():
  servers: list[FakeValkey] = []

  def start(keys: dict) -> FakeValkey:
    servers.append(FakeValkey(keys))
    return servers[-1]

  yield start
  for s in servers:
    s.close()


def touch(path: Path, age: float, data: bytes = b"x") -> Path:
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_bytes(data)
  os.utime(path, (NOW - age, NOW - age))
  return path


def run_collector(
  root: Path, *args: str, archive: Path | None = None, location: str = ""
) -> dict:
  """Run the listend bundle as ``python3 -I -`` with the env overrides."""
  env = {"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": str(root)}
  if archive is not None:
    env[cf.ENV_ARCHIVE_DIR] = str(archive)
  if location:
    env[cf.ENV_VALKEY_LOCATION] = location
  res = subprocess.run(
    [sys.executable, "-I", "-", "--now", str(NOW), *args],
    input=BUNDLE,
    capture_output=True,
    cwd=root,
    env=env,
    timeout=60,
    check=True,
  )
  lines = res.stdout.decode().splitlines()
  assert len(lines) == 1, res.stdout
  doc = json.loads(lines[0])
  jsonschema.validate(doc, SCHEMA)
  return doc


def snapshot(root: Path) -> dict[str, tuple[int, float]]:
  return {
    str(p): (p.lstat().st_size, p.lstat().st_mtime) for p in root.rglob("*")
  }


def build_archive(root: Path) -> Path:
  archive = root / "archive"
  touch(archive / "a.x" / "current", 10, b"abcd")
  touch(archive / "a.x" / "1796000000", 9000)
  touch(archive / "a.x" / "1796050000", 4000)
  touch(archive / "a.x" / "current.fnctl.lock", 10)
  touch(archive / "b.x" / "current", 90000)
  touch(archive / "c1" / "current", 20)
  touch(archive / "d.x" / "current", 30)
  touch(archive / "e.x" / "current", 40)
  (archive / "f.x").mkdir()
  touch(archive / ".sync_timedb_state.json", 1)
  (archive / cf.LAST_EXIT_BASENAME).write_text(
    json.dumps(
      {
        "schema_version": 3,
        "state": "exited",
        "code": 143,
        "reason": "shutdown",
        "drain_s": 1.5,
        "pid": 7,
      }
    )
  )
  return archive


def fleet_keys() -> dict[str, tuple[bytes | None, int]]:
  return {
    "recent_host:a.x": (str(int(NOW - 15)).encode(), TTL - 15),
    "recent_host:b.x": (str(int(NOW - 90000)).encode(), TTL - 90000),
    "recent_host:e.x": (str(int(NOW - 2000)).encode(), TTL - 2000),
    "ingest_rotation:v1:a.x": (None, TTL - 4000),
    "monitor_identity:a.x": (None, TTL - 4000),
    "monitor_identity:b.x": (None, -1),
    "django:cache:unrelated": (b"x", 100),
  }


def test_sections_from_archive_and_fake_valkey(tmp_path, valkey):
  archive = build_archive(tmp_path)
  server = valkey(fleet_keys())
  before = snapshot(tmp_path)
  doc = run_collector(
    tmp_path, archive=archive, location=f"unix://{server.path}?db=1"
  )
  assert snapshot(tmp_path) == before
  arc = doc["archive"]
  assert arc["hosts"] == 6
  assert (arc["current_present"], arc["current_absent"]) == (5, 1)
  assert arc["short_name_hosts"] == 1
  assert arc["hosts_truncated"] is arc["stat_truncated"] is False
  assert arc["size_max_bytes"] == 4
  hist = arc["age_histogram"]
  assert hist["n"] == 5
  assert hist["buckets"]["le_120"] == 4
  assert hist["buckets"]["le_604800"] == 1
  newest = arc["newest_hosts"]
  assert [r["host"] for r in newest] == ["a.x", "c1", "d.x", "e.x", "b.x"]
  assert newest[0]["digit_segments"] == 2
  assert newest[0]["current_age_s"] == pytest.approx(10, abs=1)
  last = doc["last_exit"]
  assert last["present"] and last["record"]["pid"] == 7
  assert (last["previous_exit"], last["exit_code"]) == ("clean", 143)
  assert (last["exit_reason"], last["drain_s"]) == ("shutdown", 1.5)
  vk = doc["valkey"]
  assert (vk["socket"], vk["db"]) == (server.path, 1)
  rh = vk["prefixes"]["recent_host"]
  assert (rh["count"], rh["truncated"], rh["age_source"]) == (3, False, "value")
  assert rh["age_histogram"]["buckets"]["le_604800"] == 1
  rot = vk["prefixes"]["ingest_rotation"]
  assert (rot["count"], rot["age_source"]) == (1, "ttl")
  assert rot["age_histogram"]["min_s"] == 4000
  ident = vk["prefixes"]["monitor_identity"]
  assert (ident["count"], ident["age_unknown"]) == (2, 1)
  join = doc["current_vs_recent_host"]
  assert join["fresh_hosts"] == 3
  assert (join["missing"], join["lagging"]) == (1, 1)
  assert [s["host"] for s in join["samples"]] == ["d.x", "e.x"]
  assert doc["errors"] == []
  assert doc["config"] == {"source": "cli_or_env", "valkey_scheme": "unix"}
  assert {c[0] for c in server.commands} <= cf.READ_ONLY_COMMANDS
  assert ["SELECT", "1"] in server.commands


def test_budgets_report_truncation(tmp_path, valkey):
  archive = tmp_path / "archive"
  for i in range(5):
    touch(archive / f"h{i}.x" / "current", 10)
  keys = {
    f"recent_host:h{i}.x": (str(int(NOW)).encode(), TTL) for i in range(5)
  }
  loc = f"unix://{valkey(keys).path}?db=1"
  doc = run_collector(
    tmp_path,
    "--archive-host-budget",
    "2",
    "--valkey-key-budget",
    "2",
    archive=archive,
    location=loc,
  )
  assert doc["archive"]["hosts"] == 2
  assert doc["archive"]["hosts_truncated"] is True
  rh = doc["valkey"]["prefixes"]["recent_host"]
  assert (rh["count"], rh["truncated"]) == (2, True)
  assert "skipped" in doc["current_vs_recent_host"]
  stat_doc = run_collector(
    tmp_path, "--archive-stat-budget", "3", archive=archive, location=loc
  )
  assert stat_doc["archive"]["stat_calls"] == 3
  assert stat_doc["archive"]["stat_truncated"] is True


def test_default_budgets_cover_largest_site():
  assert cf.ARCHIVE_HOST_BUDGET >= 2159
  assert cf.ARCHIVE_STAT_BUDGET >= 2159
  assert cf.VALKEY_KEY_BUDGET >= 2128


@pytest.mark.parametrize(
  "location", ["valkey://valkey:6379/1", "valkeys://valkey:6380/1"]
)
def test_tcp_location_skips_valkey(tmp_path, location):
  doc = run_collector(
    tmp_path, archive=build_archive(tmp_path), location=location
  )
  assert doc["valkey"] == {"skipped": "valkey location is not a unix socket"}
  assert doc["current_vs_recent_host"] == {
    "skipped": "recent_host scan skipped or truncated"
  }


def test_absent_socket_skips_valkey(tmp_path):
  doc = run_collector(
    tmp_path,
    archive=build_archive(tmp_path),
    location=f"unix://{tmp_path}/none.sock?db=1",
  )
  assert doc["valkey"]["skipped"].startswith("valkey socket absent")


def test_missing_and_bad_last_exit(tmp_path):
  archive = tmp_path / "archive"
  archive.mkdir()
  doc = run_collector(tmp_path, archive=archive, location="valkey://v")
  assert doc["last_exit"]["present"] is False
  assert doc["last_exit"]["previous_exit"] == "none"
  path = archive / cf.LAST_EXIT_BASENAME
  path.write_text("{not json")
  bad = run_collector(tmp_path, archive=archive, location="valkey://v")
  assert bad["last_exit"]["invalid"].startswith("unreadable")
  assert bad["last_exit"]["previous_exit"] == "none"
  path.write_text(" " * (cf.LAST_EXIT_MAX_BYTES + 1))
  big = run_collector(tmp_path, archive=archive, location="valkey://v")
  assert big["last_exit"]["invalid"].startswith("over_cap")


def test_unknown_archive_dir_skips_archive_sections(tmp_path):
  doc = run_collector(
    tmp_path, archive=tmp_path / "missing", location="valkey://v"
  )
  assert doc["archive"] == {"skipped": "archive_dir absent"}
  assert doc["current_vs_recent_host"] == {"skipped": "archive section skipped"}


@pytest.mark.parametrize(
  "record",
  [
    None,
    {"schema_version": 3, "state": "running"},
    {"schema_version": 2, "state": "stopping"},
    {"schema_version": 1, "state": "exited", "code": 0, "reason": "error"},
    {"schema_version": 3, "state": "exited", "code": True, "reason": "x"},
    {"schema_version": 3, "state": "exited", "drain_s": 2},
    {"schema_version": 9, "state": "exited"},
    {"schema_version": 3, "state": "weird"},
  ],
)
def test_classify_matches_daemon_last_exit(record):
  from hpcperfstats.listend import LISTEND_LAST_EXIT

  grade = cf.classify_last_exit(record)
  assert tuple(grade.values()) == LISTEND_LAST_EXIT.classify(record)


def test_mirrored_constants_match_listend():
  from hpcperfstats import listend
  from hpcperfstats.dbload.lib import daemon_last_exit
  from hpcperfstats.lib.ingest_rotation import INGEST_ROTATION_KEY_PREFIX
  from hpcperfstats.lib.monitor_identity import MONITOR_IDENTITY_KEY_PREFIX

  side = listend.LISTEND_LAST_EXIT
  assert side.reasons == cf.LISTEND_EXIT_REASONS
  assert os.path.basename(side.path("/a")) == cf.LAST_EXIT_BASENAME
  assert (
    cf.LAST_EXIT_READABLE_SCHEMA_VERSIONS
    == daemon_last_exit.READABLE_SCHEMA_VERSIONS
  )
  assert cf.LAST_EXIT_STATES == daemon_last_exit.LAST_EXIT_STATES
  assert cf.RECENT_HOST_TTL_SECONDS == listend.RECENT_HOST_TTL_SECONDS
  assert cf.VALKEY_PREFIXES == {
    "recent_host": "recent_host:",
    "ingest_rotation": INGEST_ROTATION_KEY_PREFIX,
    "monitor_identity": MONITOR_IDENTITY_KEY_PREFIX,
  }
  assert 'f"recent_host:{host}"' in Path(listend.__file__).read_text()


def test_conf_parser_paths_and_no_django(tmp_path, valkey):
  archive = build_archive(tmp_path)
  server = valkey(fleet_keys())
  ini = tmp_path / "hpcperfstats.ini"
  ini.write_text(
    f"[PIPELINE]\narchive_dir = {archive}\n\n"
    f"[CACHE]\nvalkey_location = unix://{server.path}?db=3\n"
  )
  script = tmp_path / "bundle.py"
  script.write_bytes(BUNDLE)
  probe = (
    "import json, runpy, sys\n"
    f"ns = runpy.run_path({str(script)!r}, run_name='probe')\n"
    f"doc = ns['collect'](['--now', '{NOW}'])\n"
    "mods = sorted(m for m in sys.modules\n"
    "  if m.split('.')[0] in ('django', 'hpcperfstats', 'pandas'))\n"
    "print(json.dumps({'mods': mods, 'doc': doc}))\n"
  )
  res = subprocess.run(
    [sys.executable, "-I", "-c", probe],
    capture_output=True,
    cwd=tmp_path,
    env={"PATH": os.environ.get("PATH", ""), "HPCPERFSTATS_INI": str(ini)},
    timeout=60,
    check=True,
  )
  out = json.loads(res.stdout)
  assert out["mods"] == [
    "hpcperfstats",
    "hpcperfstats.dbload",
    "hpcperfstats.dbload.lib",
    "hpcperfstats.dbload.lib.conf_parser",
  ]
  doc = out["doc"]
  jsonschema.validate(doc, SCHEMA)
  assert doc["archive_dir"] == str(archive)
  assert doc["config"]["source"] == "conf_parser"
  assert doc["valkey"]["db"] == 3
  assert ["SELECT", "3"] in server.commands


def test_password_is_sent_but_never_emitted(tmp_path, valkey):
  server = valkey(fleet_keys())
  doc = run_collector(
    tmp_path,
    archive=build_archive(tmp_path),
    location=f"unix://:s3cret@{server.path}?db=1",
  )
  assert ["AUTH", "s3cret"] in server.commands
  assert "s3cret" not in json.dumps(doc)
  assert doc["valkey"]["prefixes"]["recent_host"]["count"] == 3


def test_output_stays_bounded_with_long_host_names(tmp_path, valkey):
  archive = tmp_path / "archive"
  for i in range(120):
    touch(archive / (f"{i:03d}." + "n" * 240) / "current", 5)
  doc = run_collector(
    tmp_path, archive=archive, location=f"unix://{valkey({}).path}?db=1"
  )
  join = doc["current_vs_recent_host"]
  assert join["missing"] == 120
  assert len(join["samples"]) == cf.LIST_CAP
  assert join["samples_truncated"] == 120 - cf.LIST_CAP
  assert len(doc["archive"]["newest_hosts"]) == cf.NEWEST_HOSTS_N
  assert len(json.dumps(doc)) < 40 * 1024


def test_resp_client_refuses_write_commands():
  with pytest.raises(ValueError, match="non-read-only"):
    cf._Resp(socket.socket(socket.AF_UNIX)).send([("DEL", "recent_host:a")])


QUEUES_TEXT = (
  "stats\tquorum\t0\t26\t16\n"
  "stats_measure\tquorum\t991\t0\t0\n"
  "old_classic\tclassic\t0\t0\t1\n"
)


def test_parse_list_queues_flags_unconsumed_measure_queue():
  out = rf.parse_list_queues(QUEUES_TEXT)
  assert out["status"] == "ok"
  assert [q["name"] for q in out["queues"]] == [
    "stats",
    "stats_measure",
    "old_classic",
  ]
  assert out["queues"][1] == {
    "name": "stats_measure",
    "type": "quorum",
    "messages_ready": 991,
    "messages_unacknowledged": 0,
    "consumers": 0,
  }
  assert out["ready_without_consumers"] == ["stats_measure"]
  assert out["totals"] == {
    "messages_ready": 991,
    "messages_unacknowledged": 26,
    "consumers": 17,
  }


def test_parse_list_queues_counts_banner_and_bad_lines():
  text = "Timeout: 60.0 seconds ...\nq\tquorum\tx\t0\t1\n" + QUEUES_TEXT
  out = rf.parse_list_queues(text)
  assert len(out["queues"]) == 3
  assert out["unparsed_lines"] == 2
  assert out["unparsed_sample"][0].startswith("Timeout")
  empty = rf.parse_list_queues("\n")
  assert (empty["status"], empty["queues"]) == ("empty", [])


def test_parse_list_queues_caps_rows():
  text = "".join(f"q{i}\tquorum\t1\t0\t0\n" for i in range(rf.ROWS_CAP + 7))
  out = rf.parse_list_queues(text)
  assert len(out["queues"]) == rf.ROWS_CAP
  assert out["rows_truncated"] == 7
  assert out["totals"]["messages_ready"] == rf.ROWS_CAP + 7


@pytest.mark.parametrize(
  ("rc", "status"),
  [
    (None, "ok"),
    ("0", "ok"),
    ("124", "timeout"),
    ("137", "timeout"),
    ("2", "error"),
  ],
)
def test_load_rabbitmq_queues_outcomes(tmp_path, rc, status):
  (tmp_path / rf.QUEUES_FILENAME).write_text(QUEUES_TEXT)
  if rc is not None:
    (tmp_path / rf.RC_FILENAME).write_text(rc + "\n")
  out = rf.load_rabbitmq_queues(str(tmp_path))
  assert out["status"] == status
  assert len(out["queues"]) == 3
  assert set(out) == set(rf.parse_list_queues(""))


def test_load_rabbitmq_queues_missing(tmp_path):
  out = rf.load_rabbitmq_queues(str(tmp_path))
  assert (out["status"], out["queues"]) == ("missing", [])
  assert out["reason"] == f"{rf.QUEUES_FILENAME} absent"


BOOT_TEXT = (
  "created=1797000000\nrestart_count=5\nboot_failed=5\nsegment_writer_await=5\n"
)


@pytest.mark.parametrize(
  ("text", "rc", "status"),
  [
    (BOOT_TEXT, "0", "ok"),
    (BOOT_TEXT, "124", "timeout"),
    (BOOT_TEXT, "137", "timeout"),
    (BOOT_TEXT, None, "error"),
    (
      "created=\nrestart_count=\nboot_failed=\nsegment_writer_await=\n",
      "1",
      "error",
    ),
    (BOOT_TEXT.replace("boot_failed=5", "boot_failed="), "0", "error"),
  ],
  ids=["ok", "timeout", "timeout-killed", "no-rc", "no-container", "blank"],
)
def test_load_rabbitmq_boot_outcomes(tmp_path, text, rc, status):
  (tmp_path / rf.BOOT_FILENAME).write_text(text)
  if rc is not None:
    (tmp_path / rf.BOOT_RC_FILENAME).write_text(rc + "\n")
  out = rf.load_rabbitmq_boot(str(tmp_path))
  assert out["status"] == status
  assert set(out) == {*rf.BOOT_KEYS, "status", "reason"}
  if status == "ok":
    assert out["created"] == 1797000000
    assert out["boot_failed"] == 5 and out["restart_count"] == 5


def test_load_rabbitmq_boot_missing(tmp_path):
  out = rf.load_rabbitmq_boot(str(tmp_path))
  assert out["status"] == "missing"
  assert out["reason"] == f"{rf.BOOT_FILENAME} absent"
