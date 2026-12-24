"""
RabbitMQ ``disk_free_limit`` derived from the archive space tiers.

``scripts/lib/rabbitmq_disk_limit.sh`` runs this in the pipeline container
after a rebuild, passes the device and size of the broker's data filesystem,
and applies the printed bytes to the broker. A broker on the archive
filesystem gets the ``broker_limit`` tier, which sits below the listend floor:
listend stops consuming first, and the broker blocks publishers only if the
disk keeps filling. A broker on its own filesystem gets the same tier computed
from that filesystem's size, without the archive's inflow.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence

from hpcperfstats.dbload.lib import archive_space_budget, conf_parser as cfg


def broker_disk_limit(broker_dev: int, broker_size: int) -> int:
  """
  Return the free bytes below which RabbitMQ blocks publishers.

  Args:
    broker_dev (int): ``st_dev`` of the broker's data directory.
    broker_size (int): Size in bytes of the filesystem holding it.

  Returns:
    int: ``disk_free_limit`` in bytes.

  Raises:
    RuntimeError: When the archive filesystem cannot be measured.

  Examples:
    >>> broker_disk_limit(64768, 10**12)  # doctest: +SKIP
    10000000000
  """
  archive_dir = cfg.get_archive_dir_path()
  if os.stat(archive_dir).st_dev != broker_dev:
    return archive_space_budget.compute_tiers(
      broker_size, cfg.get_archive_space_low_pct(), None, 0
    ).broker_limit
  tiers = archive_space_budget.tiers(archive_dir)
  if tiers is None:
    raise RuntimeError(f"cannot measure the filesystem of {archive_dir}")
  return tiers.broker_limit


def main(argv: Sequence[str] | None = None) -> int:
  """
  Print the broker disk limit in bytes.

  Args:
    argv (Sequence[str] | None): Arguments, or None for ``sys.argv``.

  Returns:
    int: Exit status 0.

  Examples:
    >>> main(["--broker-dev", "1", "--broker-size", "9"])  # doctest: +SKIP
    0
  """
  parser = argparse.ArgumentParser(description="RabbitMQ disk_free_limit")
  parser.add_argument("--broker-dev", type=int, required=True)
  parser.add_argument("--broker-size", type=int, required=True)
  args = parser.parse_args(argv)
  print(broker_disk_limit(args.broker_dev, args.broker_size))
  return 0


if __name__ == "__main__":
  sys.exit(main())
