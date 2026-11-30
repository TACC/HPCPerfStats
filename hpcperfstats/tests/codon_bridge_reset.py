"""Reset the Codon bridge module state between tests."""

from __future__ import annotations

from hpcperfstats.dbload.lib import sync_timedb_codon_bridge as bridge


def reset_codon_bridge() -> None:
  """Kill Codon workers, forget the extension probe, and drop to one slot."""
  bridge.shutdown_codon_parse_pool()
  bridge._codon_mod = None
  bridge._codon_probe_done = False
  bridge._codon_gil_ok = False
  bridge._codon_foreign_runtime = None
  bridge._slot_held = 0
  bridge._configure_slot_pool(1)
