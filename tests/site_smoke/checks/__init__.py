"""Smoke check modules; importing one registers its checks in the registry.

``site_smoke.registry.load_all_checks`` imports every module named in
``CHECK_MODULES`` and fails closed when one is missing. ``coverage`` is not
listed: it holds the coverage gate, not registered checks.

Attributes:
  CHECK_MODULES (tuple[str, ...]): Module names under ``site_smoke.checks``
    that register checks.
"""

from __future__ import annotations

CHECK_MODULES = (
  "auth",
  "api",
  "access",
  "consistency",
  "deploy",
  "quality",
  "browser",
  "a11y",
  "edge",
  "tools",
)
