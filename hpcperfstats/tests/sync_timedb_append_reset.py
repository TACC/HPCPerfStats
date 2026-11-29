"""Reset the queue orchestrator's process-local append state between tests."""

from __future__ import annotations

from hpcperfstats.dbload.lib import sync_timedb_queue_orchestrator as qo
from hpcperfstats.dbload.lib.sync_timedb_append_day_lists import (
  reset_day_remainder_for_tests,
)


def reset_append_day_lists() -> None:
  """Drop every parked append claim and zero the per-day remainders."""
  qo._APPEND_DAY_LISTS.clear()
  reset_day_remainder_for_tests()
