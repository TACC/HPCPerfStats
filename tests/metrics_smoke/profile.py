"""The update_metrics ``DaemonProfile`` the shared smoke core runs with.

Stdlib only: the analyzer runs it in the pipeline image.

Attributes:
  PROFILE (DaemonProfile): update_metrics identity, signature table,
    component registry and known issues; report dir ``metrics_<tier>/``,
    ids ``METRICS-*``.
"""

from __future__ import annotations

from smoke_core.profile import DaemonProfile

from metrics_smoke.components import ACKNOWLEDGED_PATH, KNOWN_ISSUES, REGISTRY
from metrics_smoke.signatures import SIGNATURES, SM

PROFILE = DaemonProfile(
  name="update_metrics",
  part="metrics",
  id_prefix="METRICS",
  stdout_tag="metrics-smoke",
  title="update_metrics smoke",
  signatures=SIGNATURES,
  registry=REGISTRY,
  known_issues=KNOWN_ISSUES,
  doc=SM,
  acknowledged=ACKNOWLEDGED_PATH,
)
