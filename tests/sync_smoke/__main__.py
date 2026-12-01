"""``python3 -m sync_smoke analyze|suite ...`` entry point.

``analyze`` runs one sync tier analysis (``sync_smoke.analyze.main``);
``suite`` keeps the deploy smoke suite state (``sync_smoke.suite.main``).
Both are imported only when chosen, so one module's import error never
blocks the other subcommand.
"""

from __future__ import annotations

import sys

USAGE = "usage: python3 -m sync_smoke analyze|suite [options]"


def main(argv: list[str] | None = None) -> int:
  """Dispatch to the chosen subcommand's ``main(argv)``.

  Args:
    argv (list[str] | None): Arguments after ``-m sync_smoke``;
      ``sys.argv[1:]`` when None.

  Returns:
    int: The subcommand's exit code; 2 on a usage error.

  Examples:
    >>> main(["nope"])  # doctest: +SKIP
    2
  """
  args = list(sys.argv[1:] if argv is None else argv)
  if not args or args[0] not in ("analyze", "suite"):
    print(USAGE, file=sys.stderr)
    return 2
  if args[0] == "analyze":
    from sync_smoke.analyze import main as sub_main
  else:
    from sync_smoke.suite import main as sub_main
  return sub_main(args[1:])


if __name__ == "__main__":
  sys.exit(main())
