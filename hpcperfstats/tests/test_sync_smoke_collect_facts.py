"""sync_smoke collect_facts.py: temp-tree counts, schema, no Django, census.

The collector runs the way the sync wrapper streams it into the pipeline:
``python3 -I -`` with the ``facts_bundle sync`` program (collector_base.py
+ collect_facts.py) on stdin and the archive paths from an
``HPCPERFSTATS_INI`` file (the ``conf_parser`` getters) or the CLI. The
process census reads a fake ``/proc`` tree (``--proc-root``) except in the
live-process test, which spawns real processes.
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import jsonschema
import pytest

from hpcperfstats.tests.sync_smoke_import import HARNESS_PARENT
from hpcperfstats.tests.test_smoke_collector_base import (
  bundle_source,
  load_bundle,
)

BUNDLE = bundle_source("sync")
cf = load_bundle("sync")
SCHEMA = json.loads(
  (HARNESS_PARENT / "sync_smoke" / "facts_schema.json").read_text()
)
NOW = 1796100000.0  # 2026-12-01T05:20Z, after every crafted day
BTIME = 1796000000.0
HZ = os.sysconf("SC_CLK_TCK")
OLD = NOW - 5 * 86400


def write_json(path: Path, doc: object, mtime: float | None = None) -> Path:
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(json.dumps(doc))
  if mtime is not None:
    os.utime(path, (mtime, mtime))
  return path


def touch(path: Path, mtime: float = OLD, data: bytes = b"x") -> Path:
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_bytes(data)
  os.utime(path, (mtime, mtime))
  return path


def healthy_tree(root: Path) -> tuple[Path, Path]:
  """Build an archive + daily tree on which every invariant passes."""
  archive = root / "archive"
  daily = root / "daily"
  archive.mkdir()
  daily.mkdir()
  write_json(
    archive / ".sync_timedb_persistence.json",
    {"contract_version": 9, "written_at": BTIME - 1000.0},
  )
  write_json(
    archive / ".sync_timedb_job_store.json",
    {
      "contract_version": 9,
      "schema_version": 1,
      "ingest": {"/raw/h1/1": 1.0, "/raw/h1/2": 2.0},
      "lists": {"append": ["/t/a"], "discover": [], "day_close": []},
      "pending": {"append": ["/t/a"], "discover": [], "day_close": []},
      "payloads": {"append|/t/a": {"day": "2026-11-29"}},
    },
    mtime=NOW - 30,
  )
  write_json(
    archive / ".sync_timedb_queue_dead_letter.json",
    {
      "contract_version": 9,
      "schema_version": 1,
      "entries": [
        {
          "kind": "ingest",
          "identity": "/raw/h1/9",
          "reason": "env:db",
          "recorded_at": NOW - 60,
          "cycle": 1,
          "terminal": False,
          "space": False,
        }
      ],
    },
  )
  gone = str(archive / "h1.cluster" / "1767225600")
  write_json(
    archive / ".sync_timedb_day_raw_removal" / "2026-01-01.json",
    {
      "version": 1,
      "tar_path": str(daily / "2026-01-01.tar"),
      "phase": "done",
      "entries": {
        gone: {"path": gone, "status": "verified", "deleted": True},
        "/q/1": {"path": "/q/1", "status": "skipped_quarantine"},
      },
    },
  )
  write_json(
    archive / ".sync_timedb_day_raw_removal" / "2026-11-29.json",
    {"version": 1, "phase": "verifying", "entries": {}},
  )
  write_json(
    archive / ".sync_timedb_archive_members" / "2026-01-01.json",
    {
      "schema_version": 1,
      "day_token": "2026-01-01",
      "identities": {"z": {"members": {"h1/1": 10}, "complete": True}},
      "day_skip": None,
      "degraded": False,
      "dedupe_hint": False,
    },
  )
  write_json(
    archive / ".sync_timedb_last_exit.json",
    {
      "schema_version": 1,
      "state": "running",
      "process_id": "ab" * 16,
      "pid": 4242,
      "boot_id": None,
      "started_at": BTIME + 100,
      "stopping_at": None,
      "signal": None,
      "code": None,
      "reason": None,
      "drain_s": None,
      "exited_at": None,
    },
  )
  touch(archive / ".sync_timedb_orchestrator.fnctl.lock", data=b"")
  touch(daily / "2026-01-01.tar.zst")
  touch(daily / "2026-11-29.tar")
  write_json(
    daily / ".sync_timedb_sealed_integrity.json",
    {"2026-01-01": {"status": "ok", "checked_at": NOW - 3600}},
  )
  return archive, daily


def fake_proc(root: Path, procs: list[tuple[int, object, float]]) -> Path:
  """Write (or replace) a fake ``/proc`` of ``(pid, argv, start[, ppid])``.

  ``argv`` is a list (NUL-joined) or a str (one titled element).
  """
  proc = root / "proc"
  shutil.rmtree(proc, ignore_errors=True)
  proc.mkdir()
  (proc / "stat").write_text(f"cpu 1 2 3\nbtime {int(BTIME)}\n")
  (proc / "locks").write_text("")
  for pid, argv, start, *parent in procs:
    ppid = parent[0] if parent else 1
    d = proc / str(pid)
    d.mkdir()
    raw = argv if isinstance(argv, str) else "\0".join(argv) + "\0"
    (d / "cmdline").write_text(raw)
    ticks = round((start - BTIME) * HZ)
    fields = ["S", str(ppid), *["0"] * 17, str(ticks), *["0"] * 10]
    (d / "stat").write_text(f"{pid} (x y) {' '.join(fields)}\n")
  return proc


def main_proc(pid: int = 4242, start: float = BTIME + 100) -> tuple:
  """A titled sync_timedb main started at ``start``."""
  return (pid, "sync_timedb.py [main]", start)


def restore_proc(pid: int, daily: Path, day: str) -> tuple:
  """A ``zstd -d -o <day>.tar.decomp.tmp`` restore process."""
  out = str(daily / f"{day}.tar.decomp.tmp")
  argv = ["/opt/zstd/bin/zstd", "-d", "-f", "-T4", "-q", "-o", out]
  return (pid, [*argv, str(daily / f"{day}.tar.zst")], BTIME + 500)


def write_ini(root: Path, archive: Path, daily: Path, **opts: str) -> Path:
  lines = [
    "[PIPELINE]",
    f"archive_dir = {archive}",
    f"daily_archive_dir = {daily}",
    "sync_seal_quiet_hours = 24",
  ]
  lines += [f"{k} = {v}" for k, v in opts.items()]
  path = root / "hpcperfstats.ini"
  path.write_text("\n".join(lines) + "\n")
  return path


def run_collector(
  root: Path,
  *args: str,
  ini: Path | None = None,
  proc: Path | None = None,
  now: float | None = NOW,
) -> dict:
  """Run the sync bundle as ``python3 -I -`` and return its document."""
  env = {"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": str(root)}
  if ini is not None:
    env["HPCPERFSTATS_INI"] = str(ini)
  argv = [sys.executable, "-I", "-", *args]
  if proc is not None:
    argv += ["--proc-root", str(proc)]
  if now is not None:
    argv += ["--now", str(now)]
  res = subprocess.run(
    argv,
    input=BUNDLE,
    capture_output=True,
    cwd=root,
    env=env,
    timeout=60,
    check=True,
  )
  lines = res.stdout.decode().splitlines()
  assert len(lines) == 1, res.stdout
  return json.loads(lines[0])


def collect_tree(
  root: Path, procs: list | None = None, **ini_opts: str
) -> dict:
  """Collect facts for the tree under ``root`` via the INI path."""
  archive, daily = root / "archive", root / "daily"
  ini = write_ini(root, archive, daily, **ini_opts)
  proc = fake_proc(root, procs if procs is not None else [main_proc()])
  return run_collector(root, ini=ini, proc=proc)


def test_counts_from_temp_tree(tmp_path):
  archive, daily = healthy_tree(tmp_path)
  raw = touch(archive / "h2.cluster" / "1767225600")
  write_json(
    archive / ".sync_timedb_day_raw_removal" / "2026-01-02.json",
    {
      "version": 1,
      "phase": "done",
      "entries": {
        str(raw): {"path": str(raw), "status": "verified", "deleted": False}
      },
    },
  )
  write_json(
    archive / ".sync_timedb_archive_members" / "2026-01-02.json",
    {"day_token": "2026-01-02", "identities": {}, "degraded": True},
  )
  big = {
    "schema_version": 1,
    "day_token": "2026-01-03",
    "identities": {"z": {"members": {f"h{i}/1": i for i in range(40000)}}},
    "day_skip": {"kind": "zst_frame_invalid", "detail": "eof"},
    "degraded": False,
  }
  shard = write_json(
    archive / ".sync_timedb_archive_members" / "2026-01-03.json", big
  )
  assert shard.stat().st_size > 256 * 1024
  touch(daily / "2026-01-01.tar")
  touch(daily / "2026-01-04.tar.gz")
  touch(daily / "2026-01-05.tar.decomp.tmp")
  touch(daily / "2026-01-05.tar.pre-restore.1767600000")
  touch(daily / "2026-11-29.tar.append_journal")
  touch(daily / ".sync_timedb_tar_salvage" / "2026-01-06.512.tail")
  write_json(
    daily / ".sync_timedb_sealed_integrity.json",
    {
      "2026-01-01": {"status": "ok", "checked_at": NOW - 3600},
      "2025-12-31": {
        "status": "failed",
        "action": "operator_restore_needed",
        "checked_at": NOW - 7200,
      },
    },
  )
  facts = collect_tree(tmp_path)
  assert facts["archive_dir"] == str(archive)
  assert facts["config"] == {
    "source": "conf_parser",
    "seal_quiet_h": 24.0,
    "keep_uncompressed_tar": False,
  }
  assert facts["errors"] == []
  js = facts["job_store"]
  assert js["ingest_queued"] == 2
  assert js["lists"] == {"discover": 0, "append": 1, "day_close": 0}
  assert js["pending_not_listed"]["append"] == 0
  assert js["age_s"] == pytest.approx(30, abs=1)
  dl = facts["dead_letters"]
  assert (dl["total"], dl["live"], dl["terminal"]) == (1, 1, 0)
  man = facts["manifests"]
  assert man["by_phase"] == {"done": 2, "verifying": 1}
  assert man["done_days"] == ["2026-01-01", "2026-01-02"]
  assert man["done_raw_on_disk"] == [
    {
      "day": "2026-01-02",
      "raw_on_disk": 1,
      "verified_pending": 1,
      "raw_unchecked": 0,
      "sample": [str(raw)],
    }
  ]
  ms = facts["members_shards"]
  assert (ms["count"], ms["degraded"], ms["day_skip"]) == (3, 1, 1)
  assert ms["flagged"] == [
    {"day": "2026-01-02", "degraded": True, "day_skip_kind": None},
    {
      "day": "2026-01-03",
      "degraded": False,
      "day_skip_kind": "zst_frame_invalid",
    },
  ]
  da = facts["daily_archive"]
  assert (da["tar"], da["tar_zst"], da["tar_gz"]) == (2, 1, 1)
  assert da["dual_days"] == ["2026-01-01"]
  assert da["days_open"] == ["2026-11-29"]
  assert [r["name"] for r in da["decomp_tmp"]] == ["2026-01-05.tar.decomp.tmp"]
  assert da["pre_restore"][0]["day"] == "2026-01-05"
  assert da["append_journals"][0]["name"] == "2026-11-29.tar.append_journal"
  assert da["salvage"][0]["name"] == "2026-01-06.512.tail"
  assert da["salvage"][0]["status"] is None  # no manifest: orphan tail
  integ = facts["integrity"]
  assert (integ["rows"], integ["ok"], integ["failed"]) == (2, 1, 1)
  assert integ["operator_restore_needed"] == ["2025-12-31"]
  assert integ["unchecked_sealed"] == 0
  assert facts["last_exit"]["record"]["state"] == "running"
  assert facts["persistence"]["written_at"] == BTIME - 1000.0
  assert facts["sidecars"]["job_store_snapshot"]["present"] is True
  assert facts["sidecars"]["sealed_integrity"]["present"] is True
  assert facts["statvfs"]["archive_dir"]["total_bytes"] > 0


def test_schema_validates_temp_tree(tmp_path):
  healthy_tree(tmp_path)
  touch(tmp_path / "daily" / "2026-01-05.tar.decomp.tmp")
  procs = [main_proc(), restore_proc(77, tmp_path / "daily", "2026-01-05")]
  jsonschema.validate(collect_tree(tmp_path, procs), SCHEMA)


def test_schema_validates_empty_and_unknown_dirs(tmp_path):
  facts = run_collector(
    tmp_path,
    "--archive-dir",
    str(tmp_path / "missing-a"),
    "--daily-archive-dir",
    str(tmp_path / "missing-d"),
    proc=fake_proc(tmp_path, []),
  )
  jsonschema.validate(facts, SCHEMA)
  assert facts["config"]["source"] == "cli_or_env"
  assert facts["daily_archive"]["present"] is False
  # A missing HPCPERFSTATS_INI is the only candidate conf_parser tries, so
  # a fallback INI (the decoy in cwd here, /home/hpcperfstats/... in the
  # image) cannot resolve paths.
  (tmp_path / "hpcperfstats.ini").write_text(
    f"[PIPELINE]\narchive_dir = {tmp_path / 'decoy'}\n"
  )
  no_ini = run_collector(
    tmp_path, ini=tmp_path / "missing.ini", proc=tmp_path / "proc"
  )
  jsonschema.validate(no_ini, SCHEMA)
  assert no_ini["archive_dir"] is None
  assert no_ini["job_store"] == {"skipped": "archive_dir unknown"}
  assert no_ini["errors"][0]["section"] == "config"


def test_dead_letters_count_only_overdue_live_entries(tmp_path):
  """Cooldown, parked, readmitted and terminal entries are not overdue."""
  archive, _daily = healthy_tree(tmp_path)
  base = {"kind": "ingest", "reason": "x", "recorded_at": NOW - 900}
  rows = [
    {"identity": "/r/overdue", "readmit_at": NOW - 60},
    {"identity": "/r/cooldown", "readmit_at": NOW + 600},
    {
      "identity": "/r/readmitted",
      "readmit_at": NOW - 60,
      "readmitted_at": NOW - 30,
    },
    {"identity": "/r/space", "readmit_at": NOW - 60, "space": True},
    {"identity": "/r/owner", "readmit_at": NOW - 60, "owner_day": "d"},
    {"identity": "/r/terminal", "readmit_at": NOW - 60, "terminal": True},
    {"identity": "/r/legacy"},
  ]
  write_json(
    archive / ".sync_timedb_queue_dead_letter.json",
    {"entries": [dict(base, **r) for r in rows]},
  )
  facts = collect_tree(tmp_path)
  jsonschema.validate(facts, SCHEMA)
  dl = facts["dead_letters"]
  assert (dl["live"], dl["terminal"], dl["overdue"]) == (6, 1, 1)


def test_schema_validates_corrupt_sidecars(tmp_path):
  archive, daily = healthy_tree(tmp_path)
  (archive / ".sync_timedb_last_exit.json").write_text("{not json")
  (archive / ".sync_timedb_queue_dead_letter.json").write_text("[1, 2]")
  (daily / ".sync_timedb_sealed_integrity.json").write_text("[]")
  facts = collect_tree(tmp_path)
  jsonschema.validate(facts, SCHEMA)
  assert facts["last_exit"]["invalid"].startswith("invalid_json")
  assert facts["dead_letters"]["total"] == 0
  assert facts["integrity"] == {"skipped": "integrity not_an_object"}


def test_job_store_over_byte_cap_is_skipped(tmp_path):
  archive, daily = healthy_tree(tmp_path)
  facts = run_collector(
    tmp_path,
    "--archive-dir",
    str(archive),
    "--daily-archive-dir",
    str(daily),
    "--job-store-max-bytes",
    "64",
    proc=fake_proc(tmp_path, []),
  )
  size = (archive / ".sync_timedb_job_store.json").stat().st_size
  assert facts["job_store"] == {
    "skipped": f"job store over_cap size={size} cap=64"
  }
  jsonschema.validate(facts, SCHEMA)


def test_env_overrides_paths(tmp_path):
  archive, daily = healthy_tree(tmp_path)
  env = {
    "PATH": os.environ.get("PATH", "/usr/bin"),
    "HPC_SYNC_SMOKE_ARCHIVE_DIR": str(archive),
    "HPC_SYNC_SMOKE_DAILY_ARCHIVE_DIR": str(daily),
  }
  res = subprocess.run(
    [sys.executable, "-I", "-", "--proc-root", str(fake_proc(tmp_path, []))],
    input=BUNDLE,
    capture_output=True,
    cwd=tmp_path,
    env=env,
    timeout=60,
    check=True,
  )
  facts = json.loads(res.stdout)
  assert facts["archive_dir"] == str(archive)
  assert facts["config"]["source"] == "cli_or_env"


def test_collector_imports_no_django(tmp_path):
  archive, daily = healthy_tree(tmp_path)
  ini = write_ini(tmp_path, archive, daily)
  script = tmp_path / "bundle.py"
  script.write_bytes(BUNDLE)
  probe = (
    "import json, runpy, sys\n"
    f"ns = runpy.run_path({str(script)!r}, run_name='probe')\n"
    "doc = ns['collect']([])\n"
    "mods = sorted(m for m in sys.modules\n"
    "  if m.split('.')[0] in ('django', 'hpcperfstats', 'pandas'))\n"
    "print(json.dumps({'mods': mods, 'dir': doc['archive_dir']}))\n"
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
  assert out["dir"] == str(archive)
  assert out["mods"] == [
    "hpcperfstats",
    "hpcperfstats.dbload",
    "hpcperfstats.dbload.lib",
    "hpcperfstats.dbload.lib.conf_parser",
  ]


def test_fake_proc_census_roles_and_zstd(tmp_path):
  _archive, daily = healthy_tree(tmp_path)
  procs = [
    main_proc(),
    (4300, "sync_timedb.py [worker:ingest-pool]", BTIME + 200),
    (4310, "sync_timedb.py [main]", BTIME + 300, 4242),
    (
      4100,
      ["bash", "-lc", "sleep 20; exec /opt/py/bin/python /h/sync_timedb.py"],
      BTIME + 50,
    ),
    (4400, ["/opt/py/bin/python", "/h/sync_timedb.py", "--jid", "9"], BTIME),
    (4500, ["grep", "sync_timedb"], BTIME),
    restore_proc(5000, daily, "2026-01-05"),
    restore_proc(5001, daily, "2026-01-05"),
    restore_proc(5002, daily, "2026-01-06"),
    (5003, ["zstd", "-dfq", "-o", "/x/2026-01-07.tar.decomp.tmp"], BTIME),
    (5100, ["zstd", "-19", "-o", str(daily / "2026-01-08.tar.zst.tmp")], BTIME),
  ]
  facts = collect_tree(tmp_path, procs)
  rows = {r["pid"]: r for r in facts["processes"]["sync_timedb"]}
  assert sorted(rows) == [4100, 4242, 4300, 4310, 4400]
  assert rows[4310]["ppid"] == 4242
  assert rows[4242]["role"] == "main"
  assert rows[4242]["start_unix"] == pytest.approx(BTIME + 100, abs=0.05)
  assert rows[4300]["role"] == "worker:ingest-pool"
  assert rows[4100]["role"] == "launcher"
  assert rows[4400]["role"] == "untitled" and rows[4400]["jid_run"] is True
  assert facts["processes"]["mains"] == 1
  assert facts["processes"]["workers"] == 1
  z = facts["zstd_restores"]
  assert z["restores_by_day"] == {
    "2026-01-05": 2,
    "2026-01-06": 1,
    "2026-01-07": 1,
  }
  modes = {p["pid"]: (p["mode"], p["restore"]) for p in z["processes"]}
  assert modes[5100] == ("compress", False)
  assert modes[5003] == ("decompress", True)
  jsonschema.validate(facts, SCHEMA)


def test_live_proc_excludes_own_process_and_finds_flock_holder(tmp_path):
  archive, daily = healthy_tree(tmp_path)
  # A directory literally named sync_timedb.py puts the collector's own
  # argv in the sync_timedb census unless it excludes itself.
  odd_archive = tmp_path / "sync_timedb.py"
  archive.rename(odd_archive)
  lock = odd_archive / ".sync_timedb_orchestrator.fnctl.lock"
  holder = subprocess.Popen(
    [
      sys.executable,
      "-c",
      "import fcntl, sys, time\n"
      "fh = open(sys.argv[1], 'a')\n"
      "fcntl.flock(fh, fcntl.LOCK_EX)\n"
      "print('ready', flush=True)\n"
      "time.sleep(60)\n",
      str(lock),
      "sync_timedb.py",
      "[main]",
    ],
    stdout=subprocess.PIPE,
  )
  try:
    assert holder.stdout.readline().strip() == b"ready"
    with open(lock) as fh, pytest.raises(BlockingIOError):
      fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    facts = run_collector(
      tmp_path,
      "--archive-dir",
      str(odd_archive),
      "--daily-archive-dir",
      str(daily),
      now=None,
    )
  finally:
    holder.kill()
    holder.wait()
  procs = facts["processes"]
  pids = [r["pid"] for r in procs["sync_timedb"]]
  assert facts["collector_pid"] not in pids
  assert procs["own_pid"] == facts["collector_pid"]
  mine = [r for r in procs["sync_timedb"] if r["pid"] == holder.pid]
  assert len(mine) == 1
  assert mine[0]["role"] == "untitled"
  assert mine[0]["holds_flock"] is True
  assert holder.pid in procs["flock_holders"]
  assert mine[0]["start_unix"] == pytest.approx(time.time(), abs=120)
  assert mine[0]["exe"] == os.path.realpath(sys.executable)
  jsonschema.validate(facts, SCHEMA)


def test_manifest_budget_counts_unchecked_days(tmp_path, monkeypatch):
  archive, _daily = healthy_tree(tmp_path)
  for day in ("2026-02-01", "2026-02-02", "2026-02-03"):
    write_json(
      archive / ".sync_timedb_day_raw_removal" / f"{day}.json",
      {"phase": "done", "pad": "x" * 300, "entries": {}},
    )
  monkeypatch.setattr(cf, "MANIFEST_HEAD_BYTES", 64)
  first = archive / ".sync_timedb_day_raw_removal" / "2026-01-01.json"
  budget = first.stat().st_size + 350
  monkeypatch.setattr(cf, "MANIFEST_PARSE_BUDGET_BYTES", budget)
  out = cf.collect_manifests(str(archive))
  # The 2026-01-01 manifest has phase after a long tar_path, beyond the
  # 64-byte head: it is parsed in full instead of counted as unknown.
  assert out["by_phase"] == {"done": 4, "verifying": 1}
  assert out["budget_exhausted"] == "bytes"
  assert (out["done_checked"], out["done_unchecked"]) == (1, 3)
  assert out["done_days"][-1] == "2026-02-03"


def test_integrity_reports_seal_time_of_longest_waiting_unchecked_day(
  tmp_path,
):
  daily = tmp_path / "daily"
  write_json(
    daily / cf.INTEGRITY_BASENAME,
    {"2026-01-01": {"status": "ok", "checked_at": NOW - 40 * 86400}},
  )
  touch(daily / "2026-01-01.tar.zst", OLD - 86400)
  touch(daily / "2026-01-02.tar.zst", NOW - 7200)
  touch(daily / "2026-01-03.tar.zst", NOW - 600)
  days = ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04"]
  out = cf.collect_integrity(str(daily), days)
  # 2026-01-04 vanished after the listing, so it counts without a seal time.
  assert out["unchecked_sealed"] == 3
  assert out["oldest_unchecked_mtime"] == NOW - 7200
  assert out["oldest_checked_at"] == NOW - 40 * 86400
  done = cf.collect_integrity(str(daily), ["2026-01-01"])
  assert (done["unchecked_sealed"], done["oldest_unchecked_mtime"]) == (0, None)


def _open_day_with_verified(archive, kept: int, gone: int) -> list[Path]:
  """Write an open 2026-02-04 manifest: verified raw kept on disk / gone."""
  raw = [archive / "h1.cluster" / f"177016320{i}" for i in range(kept + gone)]
  for path in raw[:kept]:
    touch(path)
  entries = {str(p): {"path": str(p), "status": "verified"} for p in raw}
  entries["/r/deleted"] = {"status": "verified", "deleted": True}
  write_json(
    archive / ".sync_timedb_day_raw_removal" / "2026-02-04.json",
    {"phase": "verification_complete", "entries": entries},
  )
  return raw


def _not_done_row(out, day="2026-02-04"):
  return next(r for r in out["not_done"] if r["day"] == day)


def test_restore_failed_salvage_row_carries_product_coverage(
  tmp_path, monkeypatch
):
  """The collector asks the product check for restore_failed manifests."""
  daily = tmp_path / "daily"
  folder = daily / cf.SALVAGE_DIRNAME
  folder.mkdir(parents=True)
  (folder / "2026-10-27.512.json").write_text('{"status": "restore_failed"}')
  (folder / "2026-10-27.512.tail").write_bytes(b"t")
  (folder / "2026-10-28.9.json").write_text('{"status": "salvaged"}')
  assert cf._salvage_covered(str(daily), None, "x.json") is None
  asked = []

  def fake(daily_dir, archive_dir, name):
    asked.append((archive_dir, name))
    return True

  monkeypatch.setattr(cf, "_salvage_covered", fake)
  out = cf.collect_daily_archive(str(daily), "/arch")
  rows = {r["name"]: r for r in out["salvage"]}
  assert rows["2026-10-27.512.json"]["covered"] is True
  assert "covered" not in rows["2026-10-27.512.tail"]
  assert "covered" not in rows["2026-10-28.9.json"]
  assert asked == [("/arch", "2026-10-27.512.json")]


def test_not_done_row_counts_verified_raw_still_on_disk(tmp_path):
  """Stale verified entries whose raw is gone are not raw on disk.

  Production 2026-12-06: day-raw-removal manifests on hpcperfstats01/02/04
  held thousands of verified, not deleted entries whose raw was gone.
  """
  archive, _daily = healthy_tree(tmp_path)
  _open_day_with_verified(archive, kept=1, gone=2)
  out = cf.collect_manifests(str(archive))
  row = _not_done_row(out)
  assert (row["verified_pending"], row["verified_on_disk"]) == (3, 1)
  assert out["budget_exhausted"] is None
  assert _not_done_row(out, "2026-11-29")["verified_on_disk"] == 0
  jsonschema.validate(collect_tree(tmp_path), SCHEMA)


def test_not_done_verified_on_disk_is_none_past_the_stat_budget(
  tmp_path, monkeypatch
):
  archive, _daily = healthy_tree(tmp_path)
  _open_day_with_verified(archive, kept=2, gone=0)
  monkeypatch.setattr(cf, "MANIFEST_STAT_BUDGET", 1)
  out = cf.collect_manifests(str(archive))
  row = _not_done_row(out)
  assert row["verified_pending"] == 2
  assert row["verified_on_disk"] is None
  assert out["budget_exhausted"] == "stat"


def test_zstd_row_parses_bundled_and_long_flags():
  row = cf._zstd_row(
    1, 0, ["zstd", "-dq", "--output=/d/2026-01-01.tar.decomp.tmp"]
  )
  assert (row["mode"], row["restore"], row["day"]) == (
    "decompress",
    True,
    "2026-01-01",
  )
  assert cf._zstd_row(1, 0, ["zstdcat", "-d"]) is None


def _epoch_on(day: str, hour: int = 12) -> int:
  """Local unix time of ``hour`` o'clock on ``day`` (an epoch raw name)."""
  y, m, d = (int(x) for x in day.split("-"))
  return int(time.mktime((y, m, d, hour, 0, 0, 0, 0, -1)))


def test_seal_wait_judges_every_day_by_the_quiet_rule(tmp_path):
  """The facts name every day that is not seal-quiet, with the reason:
  queued work or a live dead letter -> append_pending; a recent append
  stamp, or without a stamp a recent open-tar mtime -> quiet_wait.
  """
  archive = tmp_path / "archive"
  daily = tmp_path / "daily"
  for day in ("2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04"):
    touch(daily / f"{day}.tar")
  touch(daily / "2026-11-05.tar.zst")
  touch(daily / "2026-11-06.tar", mtime=NOW - 3600)
  touch(daily / "2026-11-07.tar", mtime=NOW - 3600)
  write_json(
    archive / ".sync_timedb_job_store.json",
    {
      "ingest": {f"/raw/h/{_epoch_on('2026-11-01')}": 1.0},
      "lists": {"append": [f"/raw/h/{_epoch_on('2026-11-02')}"]},
      "last_append": {"2026-11-03": NOW - 3600, "2026-11-07": OLD},
    },
  )
  write_json(
    archive / ".sync_timedb_queue_dead_letter.json",
    [
      {"kind": "append", "identity": f"/raw/h/{_epoch_on('2026-11-05')}"},
      {
        "kind": "ingest",
        "identity": f"/raw/h/{_epoch_on('2026-11-04')}",
        "terminal": True,
      },
    ],
  )
  out = cf.collect_seal_wait(str(archive), str(daily), 24.0, 1 << 20, NOW)
  assert out == {
    "quiet_h": 24.0,
    "checked": 7,
    "waiting": {
      "2026-11-01": "append_pending",
      "2026-11-02": "append_pending",
      "2026-11-03": "quiet_wait",
      "2026-11-05": "append_pending",
      "2026-11-06": "quiet_wait",
    },
  }


def test_seal_wait_twin_matches_the_product_rule():
  """Parity: the stdlib twin answers like the product's pure predicate."""
  from datetime import date

  from hpcperfstats.dbload.lib import sync_timedb_job_reconstruct as jr

  day = date(2026, 11, 3)
  end = jr.day_end_epoch(day)
  assert cf._day_end_epoch("2026-11-03") == end
  for last in (None, end - 7200, end + 3600, end + 30 * 3600):
    for pending in (0, 2):
      for now in (end + 3600, end + 25 * 3600, end + 60 * 3600):
        kw = {
          "last_append_ts": last,
          "pending": pending,
          "now": now,
          "quiet_hours": 24.0,
        }
        assert cf.seal_quiet_wait_reason("2026-11-03", **kw) == (
          jr.seal_quiet_wait_reason(day, **kw)
        )
