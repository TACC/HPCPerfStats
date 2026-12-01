"""Django settings overlay for the site_smoke container: read-only DB sessions.

Imports the product settings and appends libpq session options so every
PostgreSQL connection, reconnects included, starts read-only with a
statement timeout. Selected with
``DJANGO_SETTINGS_MODULE=site_smoke.smoke_settings``.

Attributes:
  READ_ONLY_PG_OPTIONS (str): libpq ``options`` appended to each
    PostgreSQL database.
  POSTGRES_ENGINE (str): Django engine path that receives the options.
  DATABASES (dict): Product ``DATABASES`` with the read-only options.
"""

from __future__ import annotations

import copy

from hpcperfstats.site.hpcperfstats_site import settings as _product
from hpcperfstats.site.hpcperfstats_site.settings import *  # noqa: F403

READ_ONLY_PG_OPTIONS = (
  "-c default_transaction_read_only=on -c statement_timeout=30000"
)
POSTGRES_ENGINE = "django.db.backends.postgresql"


def with_read_only_options(databases: dict) -> dict:
  """Return a copy of ``databases`` whose PostgreSQL entries are read-only.

  Appends ``READ_ONLY_PG_OPTIONS`` to ``OPTIONS['options']`` (creating
  ``OPTIONS`` and ``options`` when absent). Later ``-c`` settings win in
  libpq, so the appended ``statement_timeout`` overrides the product one.

  Args:
    databases (dict): Django ``DATABASES`` mapping.

  Returns:
    dict: Deep copy with the options applied; non-PostgreSQL entries are
    unchanged.

  Examples:
    >>> with_read_only_options({"default": {"ENGINE": POSTGRES_ENGINE}})[
    ...   "default"
    ... ]["OPTIONS"]["options"]
    '-c default_transaction_read_only=on -c statement_timeout=30000'
  """
  out = copy.deepcopy(databases)
  for db in out.values():
    if db.get("ENGINE") != POSTGRES_ENGINE:
      continue
    options = db.setdefault("OPTIONS", {})
    existing = (options.get("options") or "").strip()
    options["options"] = f"{existing} {READ_ONLY_PG_OPTIONS}".strip()
  return out


DATABASES = with_read_only_options(_product.DATABASES)
