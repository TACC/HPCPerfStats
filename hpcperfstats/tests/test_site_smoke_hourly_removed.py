"""The hourly site smoke timer is gone; deploys run the site smoke instead.

The site smoke runs at deploy time and at the T1/T2 follow-ups through
``tests/run_deploy_smoke.sh``, so no systemd unit of its own ships.

Attributes:
  CHECKOUT (Path): Git checkout root.
  UNIT_NAMES (tuple[str, ...]): The removed unit file names.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[2]
UNIT_NAMES = (
  "hpcperfstats-site-smoke.timer",
  "hpcperfstats-site-smoke.service",
)


def test_no_hourly_site_smoke() -> None:
  """No unit file ships and no tracked file but this one names the units."""
  assert not list(
    (CHECKOUT / "services-conf").glob("hpcperfstats-site-smoke.*")
  )
  listed = subprocess.run(
    ["git", "-C", str(CHECKOUT), "ls-files", "-z"],
    capture_output=True,
    check=True,
  ).stdout.split(b"\0")
  me = Path(__file__).resolve()
  offenders = []
  for rel in filter(None, listed):
    path = CHECKOUT / rel.decode()
    if path.resolve() == me or not path.is_file() or path.is_symlink():
      continue
    data = path.read_bytes()
    if any(name.encode() in data for name in UNIT_NAMES):
      offenders.append(rel.decode())
  assert offenders == []
