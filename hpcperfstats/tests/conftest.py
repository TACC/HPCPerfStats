"""Fixtures shared by ``hpcperfstats/tests``."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from hpcperfstats.tests.gz_unlink_guard import install_runtime_guard


@pytest.fixture(autouse=True)
def _daily_gz_unlink_gate_guard(monkeypatch: Any) -> Iterator[list[str]]:
  """Fail any test in which package code removes a daily gz outside the gate.

  Every legacy ``YYYY-MM-DD.tar.gz`` may be the last copy of its members;
  only ``unlink_legacy_gz_verified`` may remove, rename over or move one
  (``test_sync_timedb_gz_unlink_gate.py``).
  """
  violations: list[str] = []
  install_runtime_guard(monkeypatch, violations)
  yield violations
  assert not violations, f"daily .tar.gz removed outside the gate: {violations}"


@pytest.fixture
def dl3_prefix_drain(monkeypatch: Any) -> Any:
  """Run the sealed-member-map worker inline: return a drain callable.

  Swaps in a fresh worker queue, pending set, prefix requests and prefix
  cache (a worker thread an earlier test started stays blocked on the old
  queue), and stops ``_start_worker`` from starting a thread, so a test
  decides exactly when queued prefix checks run.
  """
  import queue
  from collections import OrderedDict

  from hpcperfstats.dbload.lib import sync_timedb_sealed_member_map as smm

  monkeypatch.setattr(smm, "_REBUILD_QUEUE", queue.Queue())
  monkeypatch.setattr(smm, "_REBUILD_PENDING", set())
  monkeypatch.setattr(smm, "_PREFIX_REQUESTS", {})
  monkeypatch.setattr(smm, "_PREFIX_CACHE", OrderedDict())
  monkeypatch.setattr(smm, "_PREFIX_MISMATCH_LOG_STATE", {})
  monkeypatch.setattr(smm, "_start_worker", lambda: None)

  def drain() -> int:
    """Run every item queued now once; an item the worker requeues waits."""
    queued = smm._REBUILD_QUEUE.qsize()
    for _ in range(queued):
      smm._run_worker_item(smm._REBUILD_QUEUE.get_nowait())
    return queued

  return drain


@pytest.fixture
def pyext() -> Iterator[Any]:
  """Baked Codon parse pyext from ``HPCPERFSTATS_CODON_PYEXT_DIR``.

  Loads it the way the bridge does: Codon's ``libomp`` (in the bake's
  sibling ``codon_runtime`` directory) is deep-bound first,
  or, with NumPy/MKL already imported, the interpreter hangs at exit after
  the tests pass. Skips when no bake is mounted.
  """
  pyext_dir = os.environ.get("HPCPERFSTATS_CODON_PYEXT_DIR", "").strip()
  if not (
    pyext_dir and (Path(pyext_dir) / "hpcperfstats_codon_parse.so").is_file()
  ):
    pytest.skip("HPCPERFSTATS_CODON_PYEXT_DIR bake required")
  from hpcperfstats.dbload.lib.sync_timedb_codon_bridge import (
    _deepbind_codon_libomp,
  )

  _deepbind_codon_libomp(
    str(Path(pyext_dir).resolve().parent / "codon_runtime")
  )
  sys.path.insert(0, pyext_dir)
  try:
    import hpcperfstats_codon_parse as mod
  except ImportError as exc:  # pragma: no cover - env specific
    pytest.skip(f"pyext import failed: {exc}")
  yield mod
  sys.path.remove(pyext_dir)
