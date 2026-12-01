"""DEPLOY-MIGRATIONS: the deployed DB schema matches the image's migrations.

Runs inside the site_smoke container on the image's code and the read-only
DB session: Django's ``MigrationExecutor`` plan to the graph leaves must be
empty, and ``makemigrations --check --dry-run`` (through ``call_command``,
output captured, nothing written) must find no model change without a
migration.
"""

from __future__ import annotations

import io
from typing import TYPE_CHECKING

from site_smoke.finding import Finding
from site_smoke.registry import check

if TYPE_CHECKING:
  from site_smoke.config import RunContext


def migrations_findings(
  unapplied: list[str], makemigrations_exit: int, output: str
) -> list[Finding]:
  """Map the migration plan and the makemigrations check to findings.

  Args:
    unapplied (list[str]): ``app.migration`` names the plan would apply.
    makemigrations_exit (int): ``0`` when no changes, ``1`` when
      ``makemigrations --check`` found model changes.
    output (str): Captured ``makemigrations`` output.

  Returns:
    list[Finding]: ``DEPLOY-MIGRATIONS`` (``fail`` with any unapplied
    migration, else ``info``) and, on model drift,
    ``DEPLOY-MIGRATIONS-MISSING`` (``fail``).

  Examples:
    >>> [f.severity for f in migrations_findings([], 0, "")]
    ['info']
    >>> [f.id for f in migrations_findings(["machine.0050_x"], 1, "x")]
    ['DEPLOY-MIGRATIONS', 'DEPLOY-MIGRATIONS-MISSING']
  """
  findings = [
    Finding(
      id="DEPLOY-MIGRATIONS",
      severity="fail" if unapplied else "info",
      layer="deploy",
      why_live="deploy-skew",
      message=(
        f"{len(unapplied)} migration(s) not applied to the deployed DB"
        if unapplied
        else "every image migration is applied"
      ),
      expected=[],
      actual=list(unapplied),
      suspect_files=["hpcperfstats/site/lib/machine/migrations"]
      if unapplied
      else [],
    )
  ]
  if makemigrations_exit != 0:
    findings.append(
      Finding(
        id="DEPLOY-MIGRATIONS-MISSING",
        severity="fail",
        layer="deploy",
        why_live="deploy-skew",
        message="image models have changes without a migration",
        expected="makemigrations --check: no changes",
        actual=output.strip()[-2000:],
        suspect_files=["hpcperfstats/site/lib/machine/models.py"],
      )
    )
  return findings


def unapplied_migrations() -> list[str]:
  """Return the migrations Django would apply to reach the graph leaves.

  Returns:
    list[str]: ``app.name`` in plan order.

  Examples:
    >>> unapplied_migrations()  # doctest: +SKIP
    []
  """
  from django.db import connection
  from django.db.migrations.executor import MigrationExecutor

  executor = MigrationExecutor(connection)
  targets = executor.loader.graph.leaf_nodes()
  return [
    f"{migration.app_label}.{migration.name}"
    for migration, backwards in executor.migration_plan(targets)
    if not backwards
  ]


def makemigrations_check() -> tuple[int, str]:
  """Run ``makemigrations --check --dry-run`` and capture its output.

  Returns:
    tuple[int, str]: Exit code (``0`` no changes, else the ``SystemExit``
    code) and captured stdout plus stderr.

  Examples:
    >>> makemigrations_check()  # doctest: +SKIP
    (0, 'No changes detected\\n')
  """
  from django.core.management import call_command

  out = io.StringIO()
  try:
    call_command(
      "makemigrations",
      check=True,
      dry_run=True,
      interactive=False,
      stdout=out,
      stderr=out,
    )
  except SystemExit as exc:
    return int(exc.code or 1), out.getvalue()
  return 0, out.getvalue()


@check("DEPLOY-MIGRATIONS", layer="deploy", why_live="deploy-skew", order=20)
def check_deploy_migrations(ctx: RunContext) -> list[Finding]:
  """Report unapplied migrations and model changes lacking a migration.

  Args:
    ctx (RunContext): Run context (DB truth already made the session
      read-only).

  Returns:
    list[Finding]: From ``migrations_findings``.

  Examples:
    >>> check_deploy_migrations(ctx)  # doctest: +SKIP
  """
  code, output = makemigrations_check()
  return migrations_findings(unapplied_migrations(), code, output)
