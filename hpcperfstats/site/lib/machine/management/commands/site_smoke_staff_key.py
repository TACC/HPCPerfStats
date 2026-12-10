"""
Management command: mint or revoke the deployed-site smoke's staff API key.

The unattended site smoke (``tests/run_site_smoke.sh --non-interactive``)
mints one short-lived staff key per run for ``SITE_SMOKE_STAFF_USERNAME``,
passes it to the harness on stdin and revokes it when the run ends. The key
also expires on its own, so a run that never revokes it cannot leave a
lasting staff credential.

Attributes:
  SMOKE_STAFF_KEY_MAX_TTL_SEC: Longest key lifetime ``mint`` accepts.
  SMOKE_STAFF_KEY_RETENTION: Age after which revoked or expired smoke keys
    are deleted by ``mint``.
  SMOKE_STAFF_KEY_PURGE_BATCH: Most old smoke key rows one ``mint`` deletes.
  _KEY_ID_RE: Shape of a key id (the stored SHA-256 hex of the raw key).
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from django.utils import timezone

from hpcperfstats.site.lib.machine.models import (
  SITE_SMOKE_STAFF_USERNAME,
  ApiKey,
)

SMOKE_STAFF_KEY_MAX_TTL_SEC = 4 * 3600
SMOKE_STAFF_KEY_RETENTION = timedelta(days=30)
SMOKE_STAFF_KEY_PURGE_BATCH = 500
_KEY_ID_RE = re.compile(r"^[0-9a-f]{64}$")


def purge_old_smoke_keys(now: Any) -> int:
  """
  Delete old revoked or expired smoke staff keys, at most one batch.

  Only rows of ``SITE_SMOKE_STAFF_USERNAME`` that are inactive or past their
  ``expires_at`` and were created more than ``SMOKE_STAFF_KEY_RETENTION``
  before ``now`` are deleted; every other username is never touched.

  Args:
    now (Any): Aware ``datetime`` the ages are measured from.

  Returns:
    int: Number of rows deleted (at most ``SMOKE_STAFF_KEY_PURGE_BATCH``).

  Examples:
    >>> purge_old_smoke_keys(timezone.now())  # doctest: +SKIP
    0
  """
  old = ApiKey.objects.filter(
    Q(is_active=False) | Q(expires_at__lte=now),
    username=SITE_SMOKE_STAFF_USERNAME,
    created_at__lt=now - SMOKE_STAFF_KEY_RETENTION,
  ).values_list("key", flat=True)[:SMOKE_STAFF_KEY_PURGE_BATCH]
  deleted, _ = ApiKey.objects.filter(key__in=list(old)).delete()
  return deleted


class Command(BaseCommand):
  """Mint or revoke the short-lived staff API key of the site smoke.

  Subclasses Django ``BaseCommand``, which parses the command line and calls
  ``handle``. This subclass adds the ``mint`` and ``revoke`` subcommands.
  ``mint`` prints exactly one stdout line, ``<key_id> <raw_key>``; both
  subcommands write one audit line to stderr that never holds the raw key.

  Invoke: ``manage.py site_smoke_staff_key mint --ttl-seconds 8100`` or
  ``manage.py site_smoke_staff_key revoke --key-id <KEY_ID>``.
  """

  help = (
    "Mint (mint --ttl-seconds N) or revoke (revoke --key-id ID) the "
    "deployed-site smoke's short-lived staff API key."
  )

  def add_arguments(self, parser: Any) -> None:
    """Register the ``mint`` and ``revoke`` subcommands and their options.

    ``BaseCommand.add_arguments`` is the hook for command options; this
    override adds one required subcommand.

    Args:
      parser (Any): The command's ``argparse`` parser.

    Returns:
      None

    Examples:
      >>> # manage.py site_smoke_staff_key mint --ttl-seconds 900
      >>> Command().create_parser("manage.py", "x")  # doctest: +SKIP
    """
    sub = parser.add_subparsers(dest="action", required=True)
    mint = sub.add_parser("mint", help="mint a new staff key")
    mint.add_argument("--ttl-seconds", type=int, required=True)
    revoke = sub.add_parser("revoke", help="revoke one minted key")
    revoke.add_argument("--key-id", required=True)

  def handle(self, *args: Any, **options: Any) -> None:
    """Run the chosen subcommand.

    ``BaseCommand.handle`` is the hook Django calls after parsing options.

    Args:
      *args (Any): Unused; Django may pass positional leftovers.
      **options (Any): Parsed options: ``action`` plus ``ttl_seconds``
        (mint) or ``key_id`` (revoke).

    Returns:
      None

    Raises:
      CommandError: For a TTL outside 1..``SMOKE_STAFF_KEY_MAX_TTL_SEC`` or
        a key id that is not 64 lowercase hex characters.

    Examples:
      >>> # manage.py site_smoke_staff_key revoke --key-id <KEY_ID>
      >>> Command().handle(action="revoke", key_id="0" * 64)  # doctest: +SKIP
    """
    now = timezone.now()
    if options["action"] == "mint":
      ttl = options["ttl_seconds"]
      if not 1 <= ttl <= SMOKE_STAFF_KEY_MAX_TTL_SEC:
        raise CommandError(
          f"--ttl-seconds must be 1..{SMOKE_STAFF_KEY_MAX_TTL_SEC}"
        )
      purged = purge_old_smoke_keys(now)
      expires_at = now + timedelta(seconds=ttl)
      obj, raw_key = ApiKey.create_from_raw_key(
        username=SITE_SMOKE_STAFF_USERNAME,
        is_staff=True,
        expires_at=expires_at,
      )
      self.stdout.write(f"{obj.key} {raw_key}")
      self.stderr.write(
        f"site-smoke-staff-key mint id={obj.key[:12]} "
        f"user={SITE_SMOKE_STAFF_USERNAME} "
        f"expires_at={expires_at.isoformat(timespec='seconds')} "
        f"purged={purged}"
      )
      return
    key_id = options["key_id"]
    if not _KEY_ID_RE.match(key_id):
      raise CommandError("--key-id must be 64 lowercase hex characters")
    revoked = ApiKey.objects.filter(
      key=key_id, username=SITE_SMOKE_STAFF_USERNAME, is_active=True
    ).update(is_active=False)
    result = "revoked" if revoked else "absent"
    self.stderr.write(
      f"site-smoke-staff-key revoke id={key_id[:12]} result={result}"
    )
