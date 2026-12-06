"""The sync_timedb ``DaemonProfile`` the shared smoke core runs with.

Stdlib only: the analyzer runs it in the pipeline image.

Attributes:
  PROFILE (DaemonProfile): sync_timedb identity, signature table, component
    registry and known issues; report dir ``sync_<tier>/``, ids ``SYNC-*``.
"""

from __future__ import annotations

from smoke_core.profile import DaemonProfile

from sync_smoke.components import ACKNOWLEDGED_PATH, KNOWN_ISSUES, REGISTRY
from sync_smoke.signatures import SIGNATURES, VD

PROFILE = DaemonProfile(
  name="sync_timedb",
  part="sync",
  id_prefix="SYNC",
  stdout_tag="sync-smoke",
  title="sync_timedb smoke",
  signatures=SIGNATURES,
  registry=REGISTRY,
  known_issues=KNOWN_ISSUES,
  doc=VD,
  acknowledged=ACKNOWLEDGED_PATH,
)
