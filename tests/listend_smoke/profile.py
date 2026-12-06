"""The listend ``DaemonProfile`` the shared smoke core runs with.

Stdlib only: the analyzer runs it in the pipeline image.

Attributes:
  PROFILE (DaemonProfile): listend identity, signature table, component
    registry and known issues; report dir ``listend_<tier>/``, ids
    ``LISTEND-*``.
"""

from __future__ import annotations

from smoke_core.profile import DaemonProfile

from listend_smoke.components import ACKNOWLEDGED_PATH, KNOWN_ISSUES, REGISTRY
from listend_smoke.signatures import LD, SIGNATURES

PROFILE = DaemonProfile(
  name="listend",
  part="listend",
  id_prefix="LISTEND",
  stdout_tag="listend-smoke",
  title="listend smoke",
  signatures=SIGNATURES,
  registry=REGISTRY,
  known_issues=KNOWN_ISSUES,
  doc=LD,
  acknowledged=ACKNOWLEDGED_PATH,
)
