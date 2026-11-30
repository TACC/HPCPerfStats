"""
Both baked Codon kernels run in one process on one shared Codon runtime.

The sync_timedb parse kernel and the update_metrics kernels link the same
``/opt/hpcperfstats/codon_runtime``. Loaded together, the process maps one
``libcodonrt.so`` (one Boehm collector) and one ``libomp.so``, and threads of
both kernels allocate concurrently on the collector they registered with.

Needs the image (both pyexts baked) and the free-threaded interpreter; skips
elsewhere. Run: ``tests/run_dev_container_pytest.sh --ft
hpcperfstats/tests/test_codon_shared_runtime_in_process.py -q``. Both
directions of the load order are covered, each in a fresh interpreter.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_PARSE_SO = Path("/opt/hpcperfstats/codon_parse/hpcperfstats_codon_parse.so")
_METRICS_SO = Path(
  "/opt/hpcperfstats/codon_metrics/hpcperfstats_codon_metrics.so"
)

pytestmark = pytest.mark.skipif(
  not (_PARSE_SO.is_file() and _METRICS_SO.is_file())
  or not sys.executable.startswith("/opt/python3.14t/"),
  reason="needs both baked Codon pyexts and /opt/python3.14t",
)

_CHILD = textwrap.dedent(
  """
  import sys, threading, time
  import numpy as np
  sys.path.insert(0, sys.argv[2])
  sys.path.insert(0, sys.argv[2] + "/hpcperfstats/dbload/codon")
  from hpcperfstats.dbload.lib import sync_timedb_codon_bridge as pb
  from hpcperfstats.analysis.metrics.lib.columnar import codon_bridge as mb
  from feed_collapse import build_e6_payload_lines

  def load_parse():
    mod = pb._load_codon_module()
    assert mod is not None, pb.format_codon_parse_startup_line()
    return mod

  def load_metrics():
    assert mb.kernels() is not None, mb.format_startup_line()

  if sys.argv[1] == "parse":
    pm = load_parse(); load_metrics()
  else:
    load_metrics(); pm = load_parse()
  maps = open("/proc/self/maps").read().splitlines()
  rts = {l.split()[-1] for l in maps if l.endswith("/libcodonrt.so")}
  omps = {l.split()[-1] for l in maps if l.endswith("/libomp.so")}
  assert rts == {"/opt/hpcperfstats/codon_runtime/libcodonrt.so"}, rts
  assert omps == {"/opt/hpcperfstats/codon_runtime/libomp.so"}, omps
  assert pb.codon_ingest_parse_enabled()
  assert pb.format_codon_parse_startup_line().startswith(
    "codon_parse status=enabled"
  )

  lines = build_e6_payload_lines(200)
  fp = lambda slot: pm.feed_and_collapse_fingerprint(lines)
  ref = pb._call_with_slot_lock(fp)
  rng = np.random.default_rng(0)
  keys = rng.integers(0, 5000, 200000)
  vals = rng.random(200000)
  ref_sum = mb.group_reduce(keys, vals, None)[2]
  errors = []
  end = time.monotonic() + 8.0

  def parse_worker():
    while time.monotonic() < end:
      got = pb._call_with_slot_lock(fp)
      if got != ref:
        errors.append(("parse", got))

  def metrics_worker():
    while time.monotonic() < end:
      if not np.array_equal(mb.group_reduce(keys, vals, None)[2], ref_sum):
        errors.append(("metrics",))

  threads = [threading.Thread(target=parse_worker) for _ in range(8)]
  threads += [threading.Thread(target=metrics_worker) for _ in range(8)]
  for t in threads:
    t.start()
  for t in threads:
    t.join()
  assert not errors, errors[:3]
  assert sys._is_gil_enabled() is False
  print("CODON_SHARED_RUNTIME_OK", flush=True)
  """
)


@pytest.mark.parametrize("first", ["parse", "metrics"])
def test_both_kernels_share_one_runtime_under_concurrent_load(
  first: str,
) -> None:
  """Either load order maps one runtime and both kernels stay correct while
  16 threads hammer them; a crash, hang or wrong result fails."""
  env = dict(os.environ, OMP_NUM_THREADS="1")
  env.pop("HPCPERFSTATS_CODON_PARSE_DISABLE", None)
  env.pop("HPCPERFSTATS_CODON_METRICS_DISABLE", None)
  proc = subprocess.run(
    [sys.executable, "-c", _CHILD, first, str(_REPO)],
    capture_output=True,
    text=True,
    timeout=180,
    env=env,
    check=False,
  )
  out = proc.stdout + proc.stderr
  assert proc.returncode == 0, out[-4000:]
  assert "CODON_SHARED_RUNTIME_OK" in proc.stdout, out[-4000:]
