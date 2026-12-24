"""listend_smoke collect_facts.py and rabbitmq_facts.py.

The collector runs the way the deploy smoke streams it into the pipeline:
``python3 -I -`` with the ``facts_bundle listend`` program
(collector_base.py + readonly_db.py + collect_facts.py) on stdin, the archive
dir and Valkey location from the environment overrides or an
``HPCPERFSTATS_INI`` file.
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
# Every build_archive ``current`` predates the sentinel window at this time.
STALE_NOW = NOW + 86400.0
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
  # Fresh hosts need the DB and this environment has no INI, so the
  # sentinel section reports its setup failure.
  assert [e["section"] for e in doc["errors"]] == ["sentinel_summary"]
  assert doc["sentinel_summary"]["skipped"].startswith("django setup failed")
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
    f"doc = ns['collect'](['--now', '{STALE_NOW}'])\n"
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
  assert doc["sentinel_summary"] == {"skipped": "no archive host to sample"}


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


SEG_EPOCH = 1796000000
SEG_TIMES = [SEG_EPOCH + 600 * i + 0.5 for i in range(7)]


def segment_text(host: str = "c1.x") -> bytes:
  """A closed raw segment: ``$`` header, schema, seven samples."""
  lines = [
    "$hpcperfstats 3.1",
    f"$hostname {host}",
    "!cpu user,E,W=64,U=cs system,E,W=64,U=cs",
    "!mem MemFree,U=KB",
  ]
  for i, t in enumerate(SEG_TIMES):
    lines += [
      f"{t} 123 {host}",
      f"cpu 0 {100 + i * 10} {50 + i}",
      f"cpu 1 {200 + i * 10} {60 + i}",
      f"mem 0 {1000 + i}",
    ]
  return ("\n".join(lines) + "\n").encode()


FULL_KEYS = [("cpu", "system", ""), ("cpu", "user", ""), ("mem", "MemFree", "")]


def live_archive(root: Path) -> Path:
  """Host ``c1.x`` with a live ``current`` opened after listend started,
  a closed post-start segment sync would have ingested, plus noise."""
  archive = root / "archive"
  host = archive / "c1.x"
  touch(host / str(SEG_EPOCH - 600), 4000, segment_text())
  touch(host / "current", 10, segment_text())
  os.link(host / "current", host / str(SEG_EPOCH))
  touch(host / str(SEG_EPOCH - 100000), 90000, segment_text())
  touch(archive / "nohost" / str(SEG_EPOCH), 4000, segment_text("nohost"))
  return archive


def run_live(archive: Path, query, started: float = SEG_EPOCH - 1000.0):
  return cf.collect_live_db_complete(
    str(archive), True, started, ".x", NOW, query
  )


def test_live_complete_picks_the_live_segment_and_its_first_sample(
  tmp_path,
):
  """hpcperfstats04 2026-12-18: listend wrote every sample 6 h early while
  this check passed, because it sampled a closed segment sync had already
  ingested. Only the live ``current`` holds seconds listend alone wrote;
  its first sample is the one the ``$`` header carries."""
  asked: list[tuple[str, int]] = []

  def query(host, second):
    asked.append((host, second))
    return FULL_KEYS

  sec = run_live(live_archive(tmp_path), query)
  assert sec["segments"] == 1
  assert sec["scan"]["hosts"] == 1
  assert {s["segment"] for s in sec["samples"]} == {
    str(tmp_path / "archive" / "c1.x" / "current")
  }
  seconds = [int(t) for t in SEG_TIMES]
  assert [s for _h, s in asked] == [
    seconds[0],
    seconds[1],
    seconds[3],
    seconds[6],
  ]
  assert {h for h, _s in asked} == {"c1.x"}
  assert all(
    s["missing_n"] == 0 and s["expected_n"] == 3 for s in sec["samples"]
  )


def test_live_complete_reports_missing_keys_of_an_incomplete_sample(tmp_path):
  sec = run_live(live_archive(tmp_path), lambda h, s: FULL_KEYS[:2])
  row = sec["samples"][0]
  assert (row["db_n"], row["missing_n"], row["missing"]) == (
    2,
    1,
    ["mem/MemFree/"],
  )


def test_live_complete_absent_sample_has_no_db_rows(tmp_path):
  sec = run_live(live_archive(tmp_path), lambda h, s: [])
  assert all(s["db_n"] == 0 and s["missing_n"] == 3 for s in sec["samples"])


def test_live_complete_skips_too_new_samples(tmp_path):
  archive = live_archive(tmp_path)
  newest = int(SEG_TIMES[3]) + cf.LIVE_COMPLETE_MIN_AGE_S
  sec = cf.collect_live_db_complete(
    str(archive), True, SEG_EPOCH - 1000.0, ".x", newest, lambda h, s: []
  )
  assert max(s["second"] for s in sec["samples"]) == int(SEG_TIMES[3])


def test_live_complete_records_db_timeout(tmp_path):
  def query(host, second):
    raise cf.QueryError("LIVE_COMPLETE_KEYS", "canceled", timeout=True)

  sec = run_live(live_archive(tmp_path), query)
  assert {s["db_error"] for s in sec["samples"]} == {"timeout"}


def test_live_complete_segment_without_host_rows_gives_no_samples(tmp_path):
  archive = tmp_path / "archive"
  touch(archive / "c1.x" / "current", 10, b"garbage\n")
  os.link(archive / "c1.x" / "current", archive / "c1.x" / str(SEG_EPOCH))
  sec = run_live(archive, lambda h, s: [])
  assert (sec["segments"], sec["samples"], sec["parse_errors"]) == (1, [], [])


def test_live_complete_records_parse_errors(tmp_path, monkeypatch):
  def boom(path, newest):
    raise ValueError("bad schema")

  monkeypatch.setattr(cf, "expected_sample_keys", boom)
  sec = run_live(live_archive(tmp_path), lambda h, s: [])
  assert sec["samples"] == []
  assert sec["parse_errors"][0].endswith("ValueError: bad schema")


@pytest.mark.parametrize(
  ("enabled", "started", "why"),
  [
    (False, 1.0, "live DB ingest off"),
    ("FileNotFoundError: no ini", 1.0, "unreadable: FileNotFoundError"),
    (True, None, "no listend.py process found"),
    (True, NOW, "no live segment opened after listend start"),
  ],
)
def test_live_complete_skip_reasons(tmp_path, enabled, started, why):
  with pytest.raises(cf.SectionSkipped, match=why):
    cf.collect_live_db_complete(
      str(live_archive(tmp_path)), enabled, started, ".x", NOW, None
    )


def test_live_complete_section_matches_schema(tmp_path):
  sec = run_live(live_archive(tmp_path), lambda h, s: FULL_KEYS[:1])
  doc_schema = SCHEMA["properties"]["live_db_complete"]
  jsonschema.validate(sec, {"$defs": SCHEMA["$defs"], **doc_schema})


def test_listend_started_at_reads_fake_proc(tmp_path):
  proc = tmp_path / "proc"
  (proc / "7").mkdir(parents=True)
  (proc / "9").mkdir()
  (proc / "stat").write_text("cpu 1 2\nbtime 1796000000\n")
  ticks = os.sysconf("SC_CLK_TCK")
  rest = " ".join(["S"] + ["0"] * 18 + [str(500 * ticks)])
  (proc / "7" / "cmdline").write_bytes(b"listend.py [main]\0")
  (proc / "7" / "stat").write_text(f"7 (python3) {rest} 0 0\n")
  (proc / "9" / "cmdline").write_bytes(b"sync_timedb.py [main]\0")
  (proc / "9" / "stat").write_text(f"9 (python3) {rest} 0 0\n")
  assert cf.listend_started_at(str(proc)) == 1796000500.0


def test_collector_skips_live_complete_without_a_post_start_segment(
  tmp_path, valkey
):
  archive = build_archive(tmp_path)
  ini = tmp_path / "hpcperfstats.ini"
  ini.write_text(
    "[DEFAULT]\nhost_name_ext = .x\n\n"
    f"[PIPELINE]\narchive_dir = {archive}\nlistend_db_ingest_enabled = yes\n"
  )
  res = subprocess.run(
    [
      sys.executable,
      "-I",
      "-",
      "--now",
      str(NOW),
      "--listend-started-at",
      str(NOW),
      "--valkey-location",
      f"unix://{valkey({}).path}?db=1",
    ],
    input=BUNDLE,
    capture_output=True,
    cwd=tmp_path,
    env={"PATH": os.environ.get("PATH", ""), "HPCPERFSTATS_INI": str(ini)},
    timeout=60,
    check=True,
  )
  doc = json.loads(res.stdout)
  jsonschema.validate(doc, SCHEMA)
  assert doc["live_db_complete"]["skipped"].startswith(
    "no live segment opened after listend start"
  )


def test_live_complete_parse_never_persists_side_table_marks(
  tmp_path, monkeypatch
):
  from hpcperfstats.dbload.lib import (
    monitor_mark_side_ingest as side,
    sync_timedb_parsing as stp,
  )

  lines = ["$hpcperfstats 3.1", "$hostname c1.x", "!cpu user,E,W=64,U=cs"]
  for i in range(3):
    lines += [
      f"{SEG_EPOCH + 600 * i}.5 123 c1.x",
      "%jobs jids=123",
      "%affinity jid=123 cpus=0-1 gpus=- cg=x",
      f"cpu 0 {100 + i}",
    ]
  path = tmp_path / str(SEG_EPOCH)
  path.write_text("\n".join(lines) + "\n")
  persisted: list = []

  def record(marks):
    persisted.append(marks)

  monkeypatch.setattr(side, "persist_monitor_marks", record)
  stp.parse_stats_lines(lines, 0, delta_carry=stp.DeltaCarryState())
  assert persisted, "the plain ingest parse persists these marks"
  persisted.clear()
  keys = cf.expected_sample_keys(str(path), NOW)
  assert keys
  assert persisted == []
  assert side.persist_monitor_marks is record


FP = "fp_arith_inst_retired_256b_packed_double"


def _ts(sec: float):
  from datetime import UTC, datetime

  return datetime.fromtimestamp(sec, tz=UTC)


class FakeSentinelDb:
  """``run(label, sql, params)`` over canned per-host rows and runs."""

  def __init__(self, rows=None, runs=None, fail=()):
    self.rows = rows or {}
    self.runs = runs or {}
    self.fail = set(fail)
    self.calls: list[tuple[str, dict]] = []

  def __call__(self, label, sql, params):
    self.calls.append((label, params))
    if params["host"] in self.fail:
      raise cf.QueryError(label, "canceled", timeout=True)
    table = self.rows if label == "SENTINEL_ROWS" else self.runs
    return table.get(params["host"], [])


def _row(event=FP, code=-14, n=40, typ="host_cpu_hw", dev=""):
  hi = NOW - cf.SENTINEL_LAG_S
  return {
    "type": typ,
    "event": event,
    "dev": dev,
    "code": code,
    "n": n,
    "first": _ts(hi - 1800),
    "last": _ts(hi - 60),
  }


def _run(event=FP, code=-14, typ="host_cpu_hw", dev=""):
  return {"type": typ, "event": event, "dev": dev, "code": code}


def test_sentinel_summary_reports_rows_without_an_overlapping_run():
  """A failed host_sentinel_summary merge logs ERROR and keeps the
  host_data rows, so Job Detail has codes it cannot explain; the section
  lists the series the summary lost."""
  db = FakeSentinelDb(
    rows={
      "c1.x": [_row(), _row("fp_ops_retired", -13, 4)],
      "c2.x": [_row()],
    },
    runs={"c1.x": [_run()], "c2.x": []},
  )
  sec = cf.collect_sentinel_summary(["c1.x", "c2.x"], NOW, db)
  assert (sec["series_n"], sec["covered_n"], sec["missing_n"]) == (3, 1, 2)
  assert {(m["host"], m["event"], m["code"]) for m in sec["missing"]} == {
    ("c1.x", "fp_ops_retired", -13),
    ("c2.x", FP, -14),
  }
  miss = next(m for m in sec["missing"] if m["host"] == "c2.x")
  assert miss["rows"] == 40
  assert miss["last"] == NOW - cf.SENTINEL_LAG_S - 60


def test_sentinel_summary_covered_series_report_nothing_missing():
  db = FakeSentinelDb(rows={"c1.x": [_row()]}, runs={"c1.x": [_run()]})
  sec = cf.collect_sentinel_summary(["c1.x"], NOW, db)
  assert (sec["series_n"], sec["covered_n"], sec["missing"]) == (1, 1, [])
  assert sec["hosts"] == [
    {"host": "c1.x", "series_n": 1, "missing_n": 0, "db_error": None}
  ]


def test_sentinel_summary_queries_one_host_per_statement_in_literal_bounds():
  db = FakeSentinelDb()
  sec = cf.collect_sentinel_summary(["c1.x", "c2.x"], NOW, db)
  hi = NOW - cf.SENTINEL_LAG_S
  lo = hi - cf.SENTINEL_WINDOW_S
  assert sec["window"] == {"lo": lo, "hi": hi}
  assert [(label, p["host"]) for label, p in db.calls] == [
    ("SENTINEL_ROWS", "c1.x"),
    ("SENTINEL_RUNS", "c1.x"),
    ("SENTINEL_ROWS", "c2.x"),
    ("SENTINEL_RUNS", "c2.x"),
  ]
  assert all((p["lo"], p["hi"]) == (_ts(lo), _ts(hi)) for _label, p in db.calls)
  assert "value IN (-13, -14)" in cf.SENTINEL_ROWS_SQL
  assert "host = %(host)s" in cf.SENTINEL_RUNS_SQL


def test_sentinel_summary_records_a_db_error_and_keeps_other_hosts():
  db = FakeSentinelDb(
    rows={"c2.x": [_row()]}, runs={"c2.x": [_run()]}, fail={"c1.x"}
  )
  sec = cf.collect_sentinel_summary(["c1.x", "c2.x"], NOW, db)
  assert [h["db_error"] for h in sec["hosts"]] == ["timeout", None]
  assert (sec["series_n"], sec["missing_n"]) == (1, 0)


def test_sentinel_summary_without_hosts_is_skipped():
  with pytest.raises(cf.SectionSkipped, match="no archive host"):
    cf.collect_sentinel_summary([], NOW, FakeSentinelDb())


def test_sentinel_hosts_picks_the_freshest_hosts_of_the_site():
  ages = {"c3.x": 30.0, "c1.x": 5.0, "login.y": 1.0, "c2.x": 10.0}
  ages.update({f"n{i}.x": 100.0 + i for i in range(cf.SENTINEL_HOSTS)})
  picked = cf.sentinel_hosts(ages, ".x")
  assert picked[:3] == ["c1.x", "c2.x", "c3.x"]
  assert len(picked) == cf.SENTINEL_HOSTS
  assert "login.y" not in picked


def test_sentinel_summary_section_matches_schema():
  db = FakeSentinelDb(
    rows={"c1.x": [_row(), _row("fp_ops_retired", -13, 4)]},
    runs={"c1.x": [_run()]},
    fail={"c2.x"},
  )
  sec = cf.collect_sentinel_summary(["c1.x", "c2.x"], NOW, db)
  doc_schema = SCHEMA["properties"]["sentinel_summary"]
  jsonschema.validate(sec, {"$defs": SCHEMA["$defs"], **doc_schema})


def test_sentinel_hosts_skips_hosts_silent_since_before_the_window():
  oldest = cf.SENTINEL_LAG_S + cf.SENTINEL_WINDOW_S
  picked = cf.sentinel_hosts({"c1.x": oldest, "c2.x": oldest + 1.0}, ".x")
  assert picked == ["c1.x"]


def _current(tmp_path, host, *headers):
  d = tmp_path / host
  d.mkdir()
  body = "".join(f"\n{h}\ncpu 0 1\n%spool v=1 t=1\n" for h in headers)
  (d / "current").write_text("$x\n1 c1.x\n!cpu user,E\n" + body)


def test_repeat_headers_names_a_sample_archived_twice(tmp_path):
  _current(
    tmp_path,
    "c1.x",
    "1796000000.5 7 c1.x",
    "1796000060.5 7 c1.x",
    "1796000000.5 7 c1.x",
  )
  _current(tmp_path, "c2.x", "1796000000.5 7 c2.x", "1796000000.5 8 c2.x")
  sec = cf.collect_repeat_headers(
    str(tmp_path), ["c1.x", "c2.x", "gone.x"], 1795999999.0
  )
  assert sec == {
    "hosts_read": 2,
    "headers": 4,
    "repeat_n": 1,
    "repeats": [{"host": "c1.x", "header": "1796000000.5 7 c1.x", "copies": 2}],
  }
  doc_schema = SCHEMA["properties"]["repeat_headers"]
  jsonschema.validate(sec, {"$defs": SCHEMA["$defs"], **doc_schema})


def test_repeat_headers_ignores_samples_from_before_listend_started(tmp_path):
  """The guard is in memory: a redelivery across a restart may repeat."""
  _current(tmp_path, "c1.x", *["1796000000.5 7 c1.x"] * 2)
  sec = cf.collect_repeat_headers(str(tmp_path), ["c1.x"], 1796000001.0)
  assert (sec["headers"], sec["repeat_n"]) == (0, 0)


def test_repeat_headers_without_a_readable_host_is_skipped(tmp_path):
  with pytest.raises(cf.SectionSkipped, match="no fresh current"):
    cf.collect_repeat_headers(str(tmp_path), ["gone.x"], 1.0)
