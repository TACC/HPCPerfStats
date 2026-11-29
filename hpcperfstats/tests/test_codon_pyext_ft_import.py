"""Optional FT pyext smoke — skip unless HPCPERFSTATS_CODON_PYEXT_DIR is set."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from hpcperfstats.dbload.lib import sync_timedb_codon_bridge as bridge
from hpcperfstats.tests.codon_bridge_reset import reset_codon_bridge

_PYEXT_DIR = os.environ.get("HPCPERFSTATS_CODON_PYEXT_DIR", "").strip()


@pytest.fixture(autouse=True)
def _reset_bridge():
  reset_codon_bridge()
  yield
  reset_codon_bridge()


def _ft_artifacts_ready() -> bool:
  if not _PYEXT_DIR:
    return False
  root = Path(_PYEXT_DIR)
  return (root / "hpcperfstats_codon_parse.so").is_file() and (
    root / "libhpcperfstats_codon_kernel.so"
  ).is_file()


@pytest.mark.skipif(
  not _ft_artifacts_ready(),
  reason="HPCPERFSTATS_CODON_PYEXT_DIR with both .so artifacts required",
)
def test_bridge_ft_pyext_fingerprint_empty(
  monkeypatch: pytest.MonkeyPatch,
) -> None:
  """Bridge loads FT-built module and returns empty fingerprint zeros."""
  gil_fn = getattr(sys, "_is_gil_enabled", None)
  if gil_fn is not None and gil_fn():
    pytest.skip("requires free-threaded interpreter (3.14t)")
  monkeypatch.delenv(bridge.CODON_FORCE_DISABLE_ENV, raising=False)
  monkeypatch.delenv(bridge.CODON_EXT_ENV, raising=False)
  monkeypatch.syspath_prepend(_PYEXT_DIR)
  reset_codon_bridge()
  sys.path.insert(0, _PYEXT_DIR)
  mod = bridge._load_codon_module()
  assert mod is not None
  out = bridge._call_with_slot_lock(
    lambda *, slot: mod.feed_and_collapse_fingerprint([], slot)
  )
  assert tuple(out) == (0, 0, 0.0, 0.0)
