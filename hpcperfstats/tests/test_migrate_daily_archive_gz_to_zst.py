"""scripts/migrate_daily_archive_gz_to_zst.sh never loses a daily archive.

Each case runs the real script against a temp daily dir. A legacy .tar.gz is
removed only after a byte-verified .tar.zst replacement exists; every failure
path leaves the .tar.gz (and any .tar / .tar.zst) exactly as it was.

Faults are injected with shim executables (``ln``, ``zstd``, ``pgrep``) in a
per-test bin dir that ``_run`` puts first on PATH. The parity cases run the
pipeline stage's ``drop_legacy_gz_if_equivalent_to_zst`` on the same
fixtures and require the same accept/refuse answer.
"""

from __future__ import annotations

import fcntl
import gzip
import hashlib
import io
import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

from hpcperfstats.dbload.lib import (
  sync_timedb_archive_helpers as helpers,
  sync_timedb_sealed_member_map as smm,
)

_REPO = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO / "scripts" / "migrate_daily_archive_gz_to_zst.sh"

pytestmark = pytest.mark.skipif(not shutil.which("zstd"), reason="needs zstd")

DAY = "2024-03-05"
MEMBERS = [
  ("c1.example.com/1709618400", b"x" * 5000),
  ("c2.example.com/1709622000", os.urandom(7000)),
]


def _tar_bytes(members: list[tuple[str, bytes]]) -> bytes:
  buf = io.BytesIO()
  with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tf:
    for name, data in members:
      info = tarfile.TarInfo(name)
      info.size = len(data)
      info.mtime = 1700000000
      tf.addfile(info, io.BytesIO(data))
  return buf.getvalue()


def _write_gz(daily: Path, members, day: str = DAY) -> Path:
  gz = daily / f"{day}.tar.gz"
  gz.write_bytes(gzip.compress(_tar_bytes(members)))
  return gz


def _write_zst(daily: Path, members, day: str = DAY) -> Path:
  zst = daily / f"{day}.tar.zst"
  subprocess.run(
    ["zstd", "-q", "-f", "-o", str(zst)],
    input=_tar_bytes(members),
    check=True,
  )
  return zst


def _zst_bytes(zst: Path) -> bytes:
  return subprocess.run(
    ["zstd", "-dc", str(zst)], capture_output=True, check=True
  ).stdout


def _shim(daily: Path, name: str, body: str) -> Path:
  """Write executable ``name`` into the bin dir ``_run`` puts first on PATH."""
  bin_dir = daily.parent / "bin"
  bin_dir.mkdir(exist_ok=True)
  exe = bin_dir / name
  exe.write_text("#!/bin/bash\n" + body)
  exe.chmod(0o755)
  return exe


def _run(daily: Path, *args: str, pipeline_running: bool = False):
  """Run the script; a ``pgrep`` shim reports whether sync_timedb runs."""
  _shim(daily, "pgrep", f"exit {0 if pipeline_running else 1}\n")
  env = dict(os.environ, PATH=f"{daily.parent / 'bin'}:{os.environ['PATH']}")
  return subprocess.run(
    [
      "bash",
      str(_SCRIPT),
      "--daily",
      str(daily),
      "--margin-gb",
      "0",
      "--log",
      str(daily.parent / "run.log"),
      *args,
    ],
    capture_output=True,
    text=True,
    env=env,
    timeout=120,
    start_new_session=True,
  )


def _snapshot(daily: Path) -> dict[str, str]:
  return {
    p.name: hashlib.sha256(p.read_bytes()).hexdigest()
    for p in sorted(daily.iterdir())
    if not p.name.startswith(".")
  }


def _names(daily: Path) -> list[str]:
  return sorted(p.name for p in daily.iterdir() if not p.name.startswith("."))


@pytest.fixture
def daily(tmp_path):
  d = tmp_path / "daily_archive"
  d.mkdir()
  return d


def test_dry_run_changes_nothing(daily):
  _write_gz(daily, MEMBERS)
  before = _snapshot(daily)
  proc = _run(daily)
  assert proc.returncode == 0, proc.stdout + proc.stderr
  assert "WOULD CONVERT " + DAY in proc.stdout
  assert _snapshot(daily) == before


def test_gz_only_day_converts_byte_identical_and_drops_gz(daily):
  gz = _write_gz(daily, MEMBERS)
  raw = gzip.decompress(gz.read_bytes())
  proc = _run(daily, "--apply")
  assert proc.returncode == 0, proc.stdout + proc.stderr
  zst = daily / f"{DAY}.tar.zst"
  assert not gz.exists()
  assert _zst_bytes(zst) == raw
  assert _names(daily) == [zst.name]


def test_truncated_gz_is_kept_and_no_zst_is_left(daily):
  gz = _write_gz(daily, MEMBERS)
  gz.write_bytes(gz.read_bytes()[:-40])
  before = _snapshot(daily)
  proc = _run(daily, "--apply")
  assert proc.returncode != 0
  assert "FAIL " + DAY in proc.stdout
  assert _snapshot(daily) == before


def test_bad_compressor_output_fails_verify_and_keeps_gz(daily):
  """A zstd that silently drops bytes must be caught by the sha256 compare."""
  _write_gz(daily, MEMBERS)
  before = _snapshot(daily)
  real = shutil.which("zstd")
  _shim(
    daily,
    "zstd",
    'for a in "$@"; do [ "$a" = -o ] && { head -c -100 | '
    f'"{real}" "$@"; exit; }}; done\n'
    f'exec "{real}" "$@"\n',
  )
  proc = _run(daily, "--apply")
  assert proc.returncode != 0
  assert "verify" in proc.stdout
  assert _snapshot(daily) == before


def test_gz_covered_by_existing_zst_is_dropped_zst_untouched(daily):
  gz = _write_gz(daily, MEMBERS)
  zst = _write_zst(daily, [*MEMBERS, ("c3.example.com/1709625600", b"z" * 10)])
  zst_before = zst.read_bytes()
  proc = _run(daily, "--apply")
  assert proc.returncode == 0, proc.stdout + proc.stderr
  assert "DROPPED " + DAY in proc.stdout
  assert not gz.exists()
  assert zst.read_bytes() == zst_before


def test_gz_with_member_missing_from_zst_keeps_both(daily):
  _write_gz(daily, MEMBERS)
  _write_zst(daily, MEMBERS[:1])
  before = _snapshot(daily)
  proc = _run(daily, "--apply")
  assert "KEEP BOTH " + DAY in proc.stdout
  assert "c2.example.com/1709622000" in proc.stdout
  assert _snapshot(daily) == before


def test_gz_member_with_different_bytes_same_size_keeps_both(daily):
  """Same name and size but different content is not a copy."""
  name, data = MEMBERS[0]
  _write_gz(daily, MEMBERS)
  _write_zst(daily, [(name, b"y" * len(data)), MEMBERS[1]])
  before = _snapshot(daily)
  proc = _run(daily, "--apply")
  assert "KEEP BOTH " + DAY in proc.stdout
  assert _snapshot(daily) == before


def test_corrupt_existing_zst_keeps_both(daily):
  _write_gz(daily, MEMBERS)
  zst = _write_zst(daily, MEMBERS)
  zst.write_bytes(zst.read_bytes()[:-20])
  before = _snapshot(daily)
  proc = _run(daily, "--apply")
  assert proc.returncode != 0
  assert _snapshot(daily) == before


def test_day_with_open_tar_is_left_alone(daily):
  _write_gz(daily, MEMBERS)
  (daily / f"{DAY}.tar").write_bytes(_tar_bytes(MEMBERS))
  before = _snapshot(daily)
  proc = _run(daily, "--apply")
  assert proc.returncode == 0, proc.stdout + proc.stderr
  assert "open .tar" in proc.stdout
  assert _snapshot(daily) == before


def test_stale_tmp_from_killed_run_is_replaced(daily):
  gz = _write_gz(daily, MEMBERS)
  raw = gzip.decompress(gz.read_bytes())
  (daily / f"{DAY}.tar.zst.offline.tmp").write_bytes(b"partial")
  proc = _run(daily, "--apply")
  assert proc.returncode == 0, proc.stdout + proc.stderr
  assert _zst_bytes(daily / f"{DAY}.tar.zst") == raw
  assert _names(daily) == [f"{DAY}.tar.zst"]


def test_no_room_keeps_gz(daily):
  _write_gz(daily, MEMBERS)
  before = _snapshot(daily)
  proc = _run(daily, "--apply", "--margin-gb", "100000000")
  assert "not enough free space" in proc.stdout
  assert _snapshot(daily) == before


def test_parallel_jobs_convert_every_day(daily):
  days = [f"2024-03-0{i}" for i in range(1, 6)]
  raws = {}
  for day in days:
    raws[day] = gzip.decompress(_write_gz(daily, MEMBERS, day).read_bytes())
  proc = _run(daily, "--apply", "--jobs", "3")
  assert proc.returncode == 0, proc.stdout + proc.stderr
  for day in days:
    assert not (daily / f"{day}.tar.gz").exists()
    assert _zst_bytes(daily / f"{day}.tar.zst") == raws[day]
  assert "converted=5" in proc.stdout


def test_second_concurrent_run_is_refused(daily):
  _write_gz(daily, MEMBERS)
  # Held here, so it is held before the run starts. A background
  # ``flock ... sleep`` holder given a fixed 0.5 s to start could still be
  # starting under load, and the run then took the lock itself.
  fd = os.open(daily / ".migrate_daily_archive_gz_to_zst.lock", os.O_CREAT)
  try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    proc = _run(daily, "--apply")
  finally:
    os.close(fd)
  assert proc.returncode == 2
  assert "another run" in proc.stderr
  assert (daily / f"{DAY}.tar.gz").exists()


# Stage-style member names, so the stage key (last two path components) and
# the script key (the full name) pick the same copies.
ROWS = [
  ("hpcperfstats/archive/c1/100", b"a" * 5000),
  ("hpcperfstats/archive/c1/200", os.urandom(7000)),
]
SMALL_DUP = [(ROWS[0][0], b"a" * 10)]
GZ_MTIME = 1700000000


def _ln_hook(daily: Path, action: str) -> Path:
  """``ln`` shim: real link, record argv, then ``action`` on the new zst."""
  real = shutil.which("ln")
  log = daily.parent / "ln.args"
  _shim(
    daily,
    "ln",
    f'echo "$@" >>"{log}"\n'
    f'"{real}" "$@" || exit\n'
    'z="${@: -1}"; g="${z%.tar.zst}.tar.gz"\n'
    f"{action}\n",
  )
  return log


def _zst_read_hook(daily: Path, action: str) -> None:
  """``zstd`` shim: after the first read of a .tar.zst run ``action``."""
  real = shutil.which("zstd")
  _shim(
    daily,
    "zstd",
    'z="${@: -1}"; g="${z%.tar.zst}.tar.gz"\n'
    'if [[ "$z" == *.tar.zst ]] && [ ! -e "$0.done" ]; then\n'
    f'  : >"$0.done"; "{real}" "$@"; rc=$?\n'
    f"  {action}\n"
    "  exit $rc\n"
    "fi\n"
    f'exec "{real}" "$@"\n',
  )


_TRUNCATE_ZST = 'truncate -s -20 "$z"'
_TOUCH_GZ = 'touch -d @1600000000 "$g"'
# A valid zst that lacks the second member, written over the placed one.
_SWAP_ZST = '"{zstd}" -q -f -o "$z" "{short}"'


def _gz_with_mtime(daily: Path, members) -> Path:
  gz = _write_gz(daily, members)
  os.utime(gz, (GZ_MTIME, GZ_MTIME))
  return gz


def test_offline_sh_apply_refuses_allow_running(daily):
  _gz_with_mtime(daily, ROWS)
  before = _snapshot(daily)
  proc = _run(daily, "--apply", "--allow-running", pipeline_running=True)
  assert proc.returncode != 0
  assert "--allow-running" in proc.stderr
  assert _snapshot(daily) == before
  proc = _run(daily, "--apply", pipeline_running=True)
  assert proc.returncode != 0
  assert "sync_timedb is running" in proc.stderr
  proc = _run(daily, "--allow-running", pipeline_running=True)
  assert proc.returncode == 0, proc.stdout + proc.stderr
  assert "WOULD CONVERT " + DAY in proc.stdout
  assert _snapshot(daily) == before


def test_offline_sh_temp_name_distinct(daily):
  """The script's temp is .offline.tmp; stage temps are never touched."""
  gz = _gz_with_mtime(daily, ROWS)
  raw = gzip.decompress(gz.read_bytes())
  stage_tmps = {
    f"{DAY}.tar.zst.gz2zst.tmp": b"stage convert temp",
    f"{DAY}.tar.zst.gzmerge.tmp": b"stage merge temp",
  }
  for name, data in stage_tmps.items():
    (daily / name).write_bytes(data)
  args_log = _ln_hook(daily, ":")
  proc = _run(daily, "--apply")
  assert proc.returncode == 0, proc.stdout + proc.stderr
  assert f"{DAY}.tar.zst.offline.tmp" in args_log.read_text()
  assert _zst_bytes(daily / f"{DAY}.tar.zst") == raw
  for name, data in stage_tmps.items():
    assert (daily / name).read_bytes() == data
  assert _names(daily) == sorted([f"{DAY}.tar.zst", *stage_tmps])


@pytest.mark.parametrize(
  ("path", "action", "reason"),
  [
    ("convert", _TRUNCATE_ZST, "pass 2: cannot re-read"),
    ("convert", _SWAP_ZST, "pass 2: placed .tar.zst stream sha256"),
    ("convert", _TOUCH_GZ, ".tar.gz changed"),
    ("drop", _TRUNCATE_ZST, "pass 2: cannot re-read"),
    ("drop", _SWAP_ZST, "pass 2: 1 .tar.gz members not in"),
    ("drop", _TOUCH_GZ, ".tar.gz changed"),
  ],
  ids=[
    "convert-zst-corrupt",
    "convert-zst-swapped",
    "convert-gz-touched",
    "drop-zst-corrupt",
    "drop-zst-swapped",
    "drop-gz-touched",
  ],
)
def test_offline_sh_two_pass_gate(daily, path, action, reason):
  """A placed zst that no longer proves the gz, or a touched gz, keeps it."""
  gz = _gz_with_mtime(daily, ROWS)
  gz_bytes = gz.read_bytes()
  short = daily.parent / "short.tar"
  short.write_bytes(_tar_bytes(ROWS[:1]))
  action = action.format(zstd=shutil.which("zstd"), short=short)
  if path == "convert":
    _ln_hook(daily, action)
  else:
    _write_zst(daily, ROWS)
    _zst_read_hook(daily, action)
  proc = _run(daily, "--apply")
  assert proc.returncode != 0, proc.stdout
  assert "FAIL " + DAY in proc.stdout
  assert reason in proc.stdout
  assert gz.read_bytes() == gz_bytes


def test_offline_sh_kill_between_ln_and_rm(daily):
  """Killed after placing the zst: gz kept, zst complete; rerun drops gz."""
  gz = _gz_with_mtime(daily, ROWS)
  raw = gzip.decompress(gz.read_bytes())
  _ln_hook(daily, "kill -KILL 0")
  _run(daily, "--apply")
  zst = daily / f"{DAY}.tar.zst"
  assert gz.exists()
  assert _zst_bytes(zst) == raw
  (daily.parent / "bin" / "ln").unlink()
  proc = _run(daily, "--apply")
  assert proc.returncode == 0, proc.stdout + proc.stderr
  assert "DROPPED " + DAY in proc.stdout
  assert _names(daily) == [zst.name]
  assert _zst_bytes(zst) == raw


_SAFE_RM_OPERANDS = {
  '"${WORK:?}"',
  '"$WORK/resv/$day"',
  '"$tmp"',
  '"$f"',
  '"${W:?}"',
}
_GATE_FN = "rm_gz_verified"


def test_offline_sh_single_gz_rm():
  """Exactly one rm can name a gz: ``rm -f -- "$gz"`` in the gate function."""
  # Comments blanked to equal length, so match offsets stay comparable.
  text = re.sub(
    r"(^|\s)#[^\n]*",
    lambda c: c.group(1) + " " * (len(c.group(0)) - len(c.group(1))),
    _SCRIPT.read_text(),
  )
  gate = re.search(
    rf"^{_GATE_FN}\(\) \{{\n(.*?)^\}}$", text, re.MULTILINE | re.DOTALL
  )
  assert gate, f"gate function {_GATE_FN} not found"
  gz_rms = []
  rm_call = r"(?<![\w-])rm (?:-\w+ )*(?:-- )?([^;|&)'\n]+)"
  for m in re.finditer(rm_call, text):
    operands = m.group(1).split()
    assert operands, m.group(0)
    if all(op in _SAFE_RM_OPERANDS for op in operands):
      continue
    gz_rms.append((m.start(), operands))
  assert len(gz_rms) == 1, gz_rms
  start, operands = gz_rms[0]
  assert operands == ['"$gz"']
  assert gate.start(1) <= start < gate.end(1)


def test_offline_sh_drop_only_chosen_set(daily):
  """A smaller in-archive duplicate need not be in the zst (chosen set)."""
  gz = _gz_with_mtime(daily, SMALL_DUP + ROWS)
  zst = _write_zst(daily, ROWS)
  zst_before = zst.read_bytes()
  proc = _run(daily, "--apply")
  assert proc.returncode == 0, proc.stdout + proc.stderr
  assert "DROPPED " + DAY in proc.stdout
  assert not gz.exists()
  assert zst.read_bytes() == zst_before


_OTHER_BYTES = [(ROWS[0][0], b"y" * len(ROWS[0][1])), ROWS[1]]
_PARITY = {
  "match": (ROWS, ROWS, False, True),
  "member-missing": (ROWS, ROWS[:1], False, False),
  "same-size-other-bytes": (ROWS, _OTHER_BYTES, False, False),
  "touched-gz": (ROWS, ROWS, True, False),
  "smaller-duplicate": (SMALL_DUP + ROWS, ROWS, False, True),
  "gz-copy-larger": ([(ROWS[0][0], b"a" * 9000), ROWS[1]], ROWS, False, False),
}


def _stage_drop(daily: Path, gz_rows, zst_rows, touch, monkeypatch) -> bool:
  gz = _gz_with_mtime(daily, gz_rows)
  zst = _write_zst(daily, zst_rows)
  smm._CACHE.clear()
  real = helpers.stream_archive_member_digests
  touched = []

  def _stream_then_touch(path, *args, **kwargs):
    out = real(path, *args, **kwargs)
    if touch and str(path) == str(zst) and not touched:
      touched.append(path)
      os.utime(gz, (1600000000, 1600000000))
    return out

  monkeypatch.setattr(
    helpers, "stream_archive_member_digests", _stream_then_touch
  )
  dropped = helpers.drop_legacy_gz_if_equivalent_to_zst(
    str(gz), str(zst), log_fn=None
  )
  monkeypatch.setattr(helpers, "stream_archive_member_digests", real)
  assert dropped == (not gz.exists())
  return dropped


def _sh_drop(daily: Path, gz_rows, zst_rows, touch) -> bool:
  gz = _gz_with_mtime(daily, gz_rows)
  _write_zst(daily, zst_rows)
  if touch:
    _zst_read_hook(daily, _TOUCH_GZ)
  _run(daily, "--apply")
  return not gz.exists()


@pytest.mark.parametrize("case", sorted(_PARITY))
def test_gz_gate_parity_stage_vs_offline_sh(tmp_path, monkeypatch, case):
  """The stage drop-only and the script accept and refuse alike."""
  gz_rows, zst_rows, touch, want = _PARITY[case]
  stage_dir = tmp_path / "stage" / "daily_archive"
  sh_dir = tmp_path / "sh" / "daily_archive"
  stage_dir.mkdir(parents=True)
  sh_dir.mkdir(parents=True)
  stage = _stage_drop(stage_dir, gz_rows, zst_rows, touch, monkeypatch)
  sh = _sh_drop(sh_dir, gz_rows, zst_rows, touch)
  assert (stage, sh) == (want, want)


def test_gz_gate_parity_convert_stream_sha256(daily):
  """The script's logged sha256 is the stage's whole-stream sha256."""
  gz = _gz_with_mtime(daily, SMALL_DUP + ROWS)
  raw = gzip.decompress(gz.read_bytes())
  digest = helpers.stream_archive_member_digests(str(gz))
  assert digest.stream_sha256 == hashlib.sha256(raw).hexdigest()
  proc = _run(daily, "--apply")
  assert proc.returncode == 0, proc.stdout + proc.stderr
  logged = re.search(r"DONE \S+ .* sha256=([0-9a-f]{64})", proc.stdout)
  assert logged, proc.stdout
  assert logged.group(1) == digest.stream_sha256
  assert _zst_bytes(daily / f"{DAY}.tar.zst") == raw
  assert not gz.exists()
