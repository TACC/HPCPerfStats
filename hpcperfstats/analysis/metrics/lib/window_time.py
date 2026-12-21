"""
Real-time arithmetic on job-window datetimes that keeps their zone.

``jid_table`` hands the job window on in the site ``ZoneInfo``. On two
datetimes that share one tzinfo, ``b - a``, ``a + timedelta`` and ``a < b``
are wall-clock operations, so across a DST change a span is an hour off and
a comparison can order two instants wrongly inside the repeated hour. These
helpers work on the UTC instant and hand results back in the input's zone,
so outside a transition the result equals the wall-clock one exactly.
Naive datetimes and non-datetime values pass through unchanged (callers
rely on ``TypeError`` from mixing them).
"""

from __future__ import annotations

from datetime import UTC, timedelta
from typing import Any


def as_utc(dt: Any) -> Any:
  """
  UTC view of an aware datetime; anything else is returned as is.

  Args:
    dt (Any): Aware or naive datetime, or a non-datetime bound.

  Returns:
    Any: ``dt.astimezone(UTC)`` when ``dt`` is aware, else ``dt``.

  Examples:
    >>> from datetime import datetime
    >>> from zoneinfo import ZoneInfo
    >>> chi = ZoneInfo("America/Chicago")
    >>> as_utc(datetime(2026, 11, 1, 1, 30, fold=1, tzinfo=chi)).isoformat()
    '2026-11-01T07:30:00+00:00'
    >>> as_utc(5)
    5
  """
  return dt.astimezone(UTC) if getattr(dt, "tzinfo", None) is not None else dt


def in_zone_of(ref: Any, dt: Any) -> Any:
  """
  Express ``dt`` in the zone of ``ref`` (same instant).

  Args:
    ref (Any): Datetime whose tzinfo to use; naive or non-datetime leaves
      ``dt`` unchanged.
    dt (Any): Aware datetime to convert.

  Returns:
    Any: ``dt.astimezone(ref.tzinfo)``, or ``dt`` when ``ref`` has no zone.

  Examples:
    >>> from datetime import UTC, datetime
    >>> from zoneinfo import ZoneInfo
    >>> chi = datetime(2026, 1, 1, tzinfo=ZoneInfo("America/Chicago"))
    >>> out = in_zone_of(chi, datetime(2026, 11, 1, 7, 30, tzinfo=UTC))
    >>> out.isoformat(), out.fold
    ('2026-11-01T01:30:00-06:00', 1)
  """
  tz = getattr(ref, "tzinfo", None)
  return dt.astimezone(tz) if tz is not None else dt


def real_add(dt: Any, delta: timedelta) -> Any:
  """
  Add elapsed time to ``dt`` and keep its zone.

  Args:
    dt (Any): Aware or naive datetime.
    delta (timedelta): Real time to add.

  Returns:
    Any: The instant ``delta`` after ``dt``, in ``dt``'s zone.

  Raises:
    TypeError: ``dt`` is not a datetime (from ``+``).

  Examples:
    >>> from datetime import datetime, timedelta
    >>> from zoneinfo import ZoneInfo
    >>> real_add(
    ...   datetime(2026, 11, 1, 0, 30, tzinfo=ZoneInfo("America/Chicago")),
    ...   timedelta(hours=1),
    ... ).isoformat()
    '2026-11-01T01:30:00-05:00'
  """
  return in_zone_of(dt, as_utc(dt) + delta)
