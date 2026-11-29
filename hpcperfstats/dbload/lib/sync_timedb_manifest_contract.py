"""
Manifest phase enums and required-field registry for sync_timedb sidecars.

Attributes:
  MANIFEST_REQUIRED_TOP_LEVEL: Attribute.
  PHASE_DELETING: Attribute.
  PHASE_DONE: Attribute.
  PHASE_VERIFICATION_COMPLETE: Attribute.
  PHASE_VERIFYING: Attribute.
  RAW_REMOVAL_PHASES: Attribute.
"""

from __future__ import annotations

from typing import Any

# Raw-removal coordinators (startup + per-day).
PHASE_VERIFYING = "verifying"
PHASE_VERIFICATION_COMPLETE = "verification_complete"
PHASE_DELETING = "deleting"
PHASE_DONE = "done"

RAW_REMOVAL_PHASES: frozenset[str] = frozenset(
  {
    PHASE_VERIFYING,
    PHASE_VERIFICATION_COMPLETE,
    PHASE_DELETING,
    PHASE_DONE,
  },
)

# Required top-level keys per persistence kind (after envelope unwrap where applicable).
MANIFEST_REQUIRED_TOP_LEVEL: dict[str, tuple[str, ...]] = {
  "day_raw_removal": ("phase", "tar_path"),
  "day_close_manifest": ("entries",),
  "archive_maint_hints": ("version",),
}


def manifest_phase_is_valid(kind: str, phase: str) -> bool:
  """
  Return True if the manifest phase is is valid.

  Args:
    kind (str): String for kind.
    phase (str): String for phase.

  Returns:
    bool: True or False for this check.

  Examples:
    >>> manifest_phase_is_valid("x", "x")  # doctest: +SKIP
  """
  if kind == "day_raw_removal":
    return phase in RAW_REMOVAL_PHASES
  return True


def validate_manifest_payload(kind: str, payload: Any) -> bool:
  """
  Return True when ``payload`` has required top-level keys for ``kind``.

  Args:
    kind (str): String for kind.
    payload (Any): Value to inspect (typically a numeric scalar).

  Returns:
    bool: True or False for this check.

  Examples:
    >>> validate_manifest_payload("x", None)  # doctest: +SKIP
  """
  if not isinstance(payload, dict):
    return False
  required = MANIFEST_REQUIRED_TOP_LEVEL.get(kind)
  if not required:
    return True
  if not all(key in payload for key in required):
    return False
  phase = payload.get("phase")
  return not (
    phase is not None and not manifest_phase_is_valid(kind, str(phase))
  )
