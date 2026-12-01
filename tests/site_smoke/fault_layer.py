"""Classify a data mismatch into the layer most likely at fault.

``classify(db, api, page, cache_state)`` is pure: callers pass the values
they compared (normalised so equal means agree) and get one of
``finding.FAULT_LAYERS``:

- ``api_error``: the API answered with an error (``ApiError``);
- ``unknown``: the DB or API value was not observed;
- ``api_stale_cache``: DB and API differ and the response came from a cache
  entry that predates the DB state;
- ``api``: DB and API differ otherwise;
- ``frontend``: DB and API agree and the rendered page differs;
- ``data``: every observed layer agrees, so the web stack shows the DB
  faithfully and the DB itself is missing or odd.

Attributes:
  UNOBSERVED (object): Sentinel for a layer the check did not observe.
  _MAX_AGE (re.Pattern[str]): ``max-age`` directive of ``Cache-Control``.
"""

from __future__ import annotations

import email.utils
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

# Importing this module reads no Django settings, so the harness can load
# it before ``cli.setup_django`` runs.
from hpcperfstats.site.lib.machine.cache_middleware import CACHE_IDENTITY_HEADER

if TYPE_CHECKING:
  from site_smoke.client import SmokeResponse


class _Unobserved:
  """Marker type of ``UNOBSERVED``; its repr reads well in reports."""

  def __repr__(self) -> str:
    """Return the marker name.

    Returns:
      str: ``UNOBSERVED``.

    Examples:
      >>> UNOBSERVED
      UNOBSERVED
    """
    return "UNOBSERVED"


UNOBSERVED = _Unobserved()


@dataclass(frozen=True)
class ApiError:
  """API value standing for an error response instead of data.

  Attributes:
    status (int | None): HTTP status (None when the body was not JSON).
    detail (str): Short reason.
  """

  status: int | None
  detail: str = ""


@dataclass(frozen=True)
class CacheState:
  """Whether a response came from the page cache, and when it was stored.

  Attributes:
    from_cache (bool): Served from cache (``Server-Timing`` cache hit, or a
      cached route whose ``Vary`` lacks the identity header).
    stored_at (datetime | None): When the cached entry was written
      (``Expires`` minus ``max-age``), when known.
    db_changed_at (datetime | None): Earliest time the DB is known to have
      held the compared state, when known.
  """

  from_cache: bool
  stored_at: datetime | None = None
  db_changed_at: datetime | None = None

  @property
  def predates_db(self) -> bool:
    """Say whether the cached entry is older than the DB state compared.

    Unknown times count as older: a cached response that disagrees with
    the DB is presumed stale unless it was provably stored afterwards.

    Returns:
      bool: True when served from cache and not provably newer.

    Examples:
      >>> CacheState(True).predates_db
      True
      >>> t = datetime(2026, 11, 30)
      >>> CacheState(True, t, t - timedelta(hours=1)).predates_db
      False
    """
    if not self.from_cache:
      return False
    if self.stored_at is None or self.db_changed_at is None:
      return True
    return self.stored_at < self.db_changed_at


_MAX_AGE = re.compile(r"max-age\s*=\s*(\d+)", re.IGNORECASE)


def cache_state_from_response(
  resp: SmokeResponse,
  *,
  cached_route: bool,
  db_changed_at: datetime | None = None,
) -> CacheState:
  """Derive the cache state of one response from its headers.

  Args:
    resp (SmokeResponse): Response (``cache`` holds the Server-Timing
      verdict).
    cached_route (bool): The route is wrapped in ``dynamic_cache_page``;
      only then does a ``Vary`` without the identity header (a build that
      predates the per-caller cache key and sends no Server-Timing) mean
      the body may come from cache.
    db_changed_at (datetime | None): Known DB change time.

  Returns:
    CacheState: Cache verdict and the entry's store time when the
    ``Expires`` and ``Cache-Control: max-age`` headers allow it.

  Examples:
    >>> from site_smoke.client import SmokeResponse
    >>> r = SmokeResponse(
    ...   200, {"Vary": "Cookie"}, "{}", "/", 1, None, False, None
    ... )
    >>> cache_state_from_response(r, cached_route=True).from_cache
    True
    >>> cache_state_from_response(r, cached_route=False).from_cache
    False
  """
  vary = str(resp.headers.get("Vary") or "").lower()
  if resp.cache is not None:
    from_cache = resp.cache == "hit"
  else:
    from_cache = (
      cached_route and bool(vary) and CACHE_IDENTITY_HEADER.lower() not in vary
    )
  stored_at = None
  expires = resp.headers.get("Expires")
  max_age = _MAX_AGE.search(str(resp.headers.get("Cache-Control") or ""))
  if from_cache and expires and max_age:
    try:
      stored_at = email.utils.parsedate_to_datetime(expires) - timedelta(
        seconds=int(max_age.group(1))
      )
    except TypeError, ValueError:
      stored_at = None
  return CacheState(from_cache, stored_at, db_changed_at)


def classify(
  db: Any,
  api: Any,
  page: Any = UNOBSERVED,
  cache_state: CacheState | None = None,
) -> str:
  """Return the fault layer of a mismatch between DB, API and page values.

  Args:
    db (Any): DB truth value, or ``UNOBSERVED``.
    api (Any): API value, an ``ApiError``, or ``UNOBSERVED``.
    page (Any): Rendered page value, or ``UNOBSERVED``.
    cache_state (CacheState | None): Cache state of the API response.

  Returns:
    str: One of ``finding.FAULT_LAYERS``.

  Examples:
    >>> classify(3, ApiError(500))
    'api_error'
    >>> classify(3, 2)
    'api'
    >>> classify(3, 2, cache_state=CacheState(True))
    'api_stale_cache'
    >>> classify(3, 3, 2)
    'frontend'
    >>> classify(0, 0, 0)
    'data'
    >>> classify(UNOBSERVED, 2)
    'unknown'
  """
  if isinstance(api, ApiError):
    return "api_error"
  if db is UNOBSERVED or api is UNOBSERVED:
    return "unknown"
  if db != api:
    if cache_state is not None and cache_state.predates_db:
      return "api_stale_cache"
    return "api"
  if page is not UNOBSERVED and page != api:
    return "frontend"
  return "data"
