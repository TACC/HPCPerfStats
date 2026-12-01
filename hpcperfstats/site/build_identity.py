"""
Deployed build identity for staff ``GET /api/session/``.

``services-conf/pipeline_web.Dockerfile`` writes ``build_identity.json`` next
to this module (commit from the ``HPCPERFSTATS_GIT_COMMIT`` build arg or the
context ``.git`` HEAD, plus the UTC build time) before it drops ``.git``. A
checkout or image without the file reports nulls. The latest applied
migration of the machine app comes from ``django_migrations`` and is cached
per process once read (migrations run before gunicorn starts).

Attributes:
  BUILD_IDENTITY_PATH: Path of the JSON file the image build writes.
  MIGRATION_HEAD_APP_LABEL: Django app label whose newest applied migration
    is reported as ``migration_head``.
  _BUILT_AT_MAX_LEN: Longest accepted ``built_at`` string; longer values are
    treated as corrupt and reported as null.
  _COMMIT_RE: Accepted commit form (lowercase hex, short or full SHA-1).
  _migration_head_cache: Process cache of the last successful
    ``migration_head`` read; None until one succeeds.
  logger: Module logger for unreadable identity or migration reads.
"""

from __future__ import annotations

import functools
import json
import logging
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

BUILD_IDENTITY_PATH = Path(__file__).with_name("build_identity.json")
MIGRATION_HEAD_APP_LABEL = "machine"
_COMMIT_RE = re.compile(r"^[0-9a-f]{7,40}$")
_BUILT_AT_MAX_LEN = 40
_migration_head_cache: str | None = None


def _clean_text(value: Any, *, pattern: re.Pattern[str] | None) -> str | None:
  """
  Return ``value`` when it is a short string of the accepted form, else None.

  Args:
    value (Any): Raw JSON value read from the identity file.
    pattern (re.Pattern[str] | None): Full-match pattern the string must
      satisfy, or None to accept any string up to ``_BUILT_AT_MAX_LEN``.

  Returns:
    str | None: The string, or None for missing, non-string or malformed
      values.

  Examples:
    >>> _clean_text("abc1234", pattern=_COMMIT_RE)
    'abc1234'
    >>> _clean_text("unknown", pattern=_COMMIT_RE) is None
    True
    >>> _clean_text(5, pattern=None) is None
    True
  """
  if not isinstance(value, str) or len(value) > _BUILT_AT_MAX_LEN:
    return None
  if pattern is not None and not pattern.fullmatch(value):
    return None
  return value


def read_build_identity(path: Path) -> dict[str, str | None]:
  """
  Read ``{commit, built_at}`` from a build identity JSON file.

  A missing, unreadable or malformed file, or a field of the wrong type or
  form, yields None for that field; this never raises.

  Args:
    path (Path): JSON file written by the image build.

  Returns:
    dict[str, str | None]: ``commit`` (hex SHA or None) and ``built_at``
      (ISO-8601 UTC string or None).

  Examples:
    >>> read_build_identity(Path("/no/such/build_identity.json"))
    {'commit': None, 'built_at': None}
  """
  try:
    raw = json.loads(path.read_text(encoding="utf-8"))
  except FileNotFoundError:
    raw = {}
  except (OSError, ValueError) as exc:
    logger.warning("build identity file %s unreadable: %s", path, exc)
    raw = {}
  if not isinstance(raw, dict):
    raw = {}
  return {
    "commit": _clean_text(raw.get("commit"), pattern=_COMMIT_RE),
    "built_at": _clean_text(raw.get("built_at"), pattern=None),
  }


@functools.cache
def load_build_identity() -> dict[str, str | None]:
  """
  Return the image build identity, read once per process.

  The file is baked into the immutable image, so one read per worker is
  enough.

  Returns:
    dict[str, str | None]: ``commit`` and ``built_at`` (see
      ``read_build_identity``).

  Examples:
    >>> sorted(load_build_identity())
    ['built_at', 'commit']
  """
  return read_build_identity(BUILD_IDENTITY_PATH)


def _applied_migration_queryset() -> Any:
  """
  Return the ``django_migrations`` queryset of the default database.

  Returns:
    Any: ``MigrationRecorder.Migration`` manager queryset (all applied rows).

  Examples:
    >>> _applied_migration_queryset()  # doctest: +SKIP
    <QuerySet [...]>
  """
  from django.db import connection
  from django.db.migrations.recorder import MigrationRecorder

  return MigrationRecorder(connection).migration_qs


def migration_head() -> str | None:
  """
  Return the newest applied migration name of the machine app.

  The highest migration name is the head of the linear migration history.
  A successful read is cached for the process lifetime; a failed read logs
  and returns None without caching, so the next request retries.

  Returns:
    str | None: Migration name such as ``0050_example``, or None when the
      table is unreadable or holds no machine rows.

  Examples:
    >>> migration_head()  # doctest: +SKIP
    '0050_example'
  """
  global _migration_head_cache
  if _migration_head_cache is not None:
    return _migration_head_cache
  try:
    head = (
      _applied_migration_queryset()
      .filter(app=MIGRATION_HEAD_APP_LABEL)
      .order_by("-name")
      .values_list("name", flat=True)
      .first()
    )
  except Exception as exc:
    logger.warning("migration_head lookup failed: %s", exc)
    return None
  _migration_head_cache = head
  return head


def reset_migration_head_cache() -> None:
  """
  Forget the cached ``migration_head`` value (tests and manual reloads).

  Returns:
    None

  Examples:
    >>> reset_migration_head_cache()
  """
  global _migration_head_cache
  _migration_head_cache = None


def session_build_payload() -> dict[str, str | None]:
  """
  Build the staff-only ``build`` object of ``GET /api/session/``.

  Returns:
    dict[str, str | None]: ``commit``, ``built_at`` and ``migration_head``;
      each is None when unknown.

  Examples:
    >>> sorted(session_build_payload())  # doctest: +SKIP
    ['built_at', 'commit', 'migration_head']
  """
  return {**load_build_identity(), "migration_head": migration_head()}
