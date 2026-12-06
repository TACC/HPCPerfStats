"""Signature row type and row builders shared by every daemon's table.

A daemon's signature table (``sync_smoke/signatures.py`` for sync_timedb)
holds one ``Signature`` per log line, census or status token, stall pattern
or forbidden line its checks read; ``logparse`` classifies log lines from
the table's line rows. ``line``, ``tokens`` and ``stall`` build rows.

Stdlib only: the analyzer runs it in the pipeline image.

Attributes:
  TIERS (tuple[str, ...]): Valid tier names.
  LINE_KINDS (tuple[str, ...]): Record kinds a line signature may give.
  SIGNATURE_KINDS (tuple[str, ...]): ``LINE_KINDS`` plus ``token`` and
    ``stall``.
  ORIGINS (tuple[str, ...]): Valid ``origin`` values.
  TRIGGERS (tuple[str, ...]): When a forbidden match fails a check: on any
    match, on dozens of matches in the window, or on a count that grows
    between tiers.
  BODY_FACET (str): Optional leading ``janitor:`` / ``ingest:`` /
    ``archive:`` body facet that ``log_print`` puts before the text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

TIERS = ("t0", "t1", "t2")
LINE_KINDS = (
  "census",
  "status",
  "progress_day",
  "stage_enter",
  "stage_exit",
  "dead_letter",
  "boot_ready",
  "thread_start",
  "action_required",
  "forbidden",
  "error",
  "warn",
  "other",
)
SIGNATURE_KINDS = (*LINE_KINDS, "token", "stall")
ORIGINS = ("code", "absent", "external", "facts")
TRIGGERS = ("any", "dozens", "growing")
BODY_FACET = r"(?:(?:janitor|ingest|archive):\s*)?"


@dataclass(frozen=True, slots=True)
class Signature:
  """One log line, census or status token, stall pattern or forbidden line.

  Attributes:
    id (str): UPPER-KEBAB id; checks prefix it (``SYNC-STALL-...``).
    regex (str): Pattern with named groups, run with ``search`` on the
      record message (on a process command line for ``origin="facts"``).
    doc_anchor (str): ``<checkout-relative doc>#<heading slug>``.
    tiers (tuple[str, ...]): Tiers whose checks read it.
    kind (str): One of ``SIGNATURE_KINDS``.
    planned_item (str | None): Planned-telemetry item id while the code
      does not emit it yet, else None.
    literal (str): Fixed text of the line or token; a substring of every
      line ``regex`` matches (the parser tests it before the regex).
    origin (str): One of ``ORIGINS``.
    modules (tuple[str, ...]): Checkout-relative modules outside the
      daemon's own that emit the literal.
    parent (str | None): For a token, the id of the line that carries it.
    trigger (str): For a forbidden line, one of ``TRIGGERS``.
    example (str): A message the regex matches.
    note (str): Why the entry exists or where external text comes from.
    pattern (re.Pattern[str]): ``regex`` compiled once.
  """

  id: str
  regex: str
  doc_anchor: str
  tiers: tuple[str, ...]
  kind: str
  planned_item: str | None = None
  literal: str = ""
  origin: str = "code"
  modules: tuple[str, ...] = ()
  parent: str | None = None
  trigger: str = "any"
  example: str = ""
  note: str = ""
  pattern: re.Pattern[str] = field(init=False, repr=False, compare=False)

  def __post_init__(self) -> None:
    """Compile ``regex`` into ``pattern`` (the dataclass is frozen).

    Returns:
      None

    Examples:
      >>> line("X", "census", "ab", "#a").pattern.pattern
      'ab'
    """
    object.__setattr__(self, "pattern", re.compile(self.regex))


def line(
  sid: str,
  kind: str,
  literal: str,
  anchor: str,
  *,
  regex: str | None = None,
  tiers: tuple[str, ...] = TIERS,
  example: str = "",
  **extra: str | tuple[str, ...] | None,
) -> Signature:
  """Build a line signature whose regex defaults to the escaped literal.

  Args:
    sid (str): Signature id.
    kind (str): Record kind from ``LINE_KINDS``.
    literal (str): Fixed text of the line.
    anchor (str): Doc anchor.
    regex (str | None): Pattern; ``re.escape(literal)`` when None.
    tiers (tuple[str, ...]): Tiers that read it.
    example (str): Matching message; the literal itself when empty.
    **extra (str | tuple[str, ...] | None): Other ``Signature`` fields
      (``planned_item``, ``origin``, ``modules``, ``trigger``, ``note``).

  Returns:
    Signature: The row.

  Examples:
    >>> line("A", "other", "x=", "#a").example
    'x='
  """
  return Signature(
    id=sid,
    regex=regex if regex is not None else re.escape(literal),
    doc_anchor=anchor,
    tiers=tiers,
    kind=kind,
    literal=literal,
    example=example or literal,
    **extra,
  )


def tokens(
  parent: str,
  names: tuple[str, ...],
  anchor: str,
  *,
  tiers: tuple[str, ...] = TIERS,
  planned_item: str | None = None,
) -> tuple[Signature, ...]:
  """Build one token signature per ``name=`` on the ``parent`` line.

  Args:
    parent (str): Id of the line that carries the tokens.
    names (tuple[str, ...]): Token keys.
    anchor (str): Doc anchor.
    tiers (tuple[str, ...]): Tiers that read them.
    planned_item (str | None): Planned-telemetry item when not emitted yet.

  Returns:
    tuple[Signature, ...]: Rows with ids ``<parent>-<NAME>``.

  Examples:
    >>> tokens("CENSUS", ("busy",), "#a")[0].id
    'CENSUS-BUSY'
  """
  return tuple(
    Signature(
      id=f"{parent}-{name.upper().replace('_', '-')}",
      regex=rf"(?:^|\s){re.escape(name)}=(?P<value>\S*)",
      doc_anchor=anchor,
      tiers=tiers,
      kind="token",
      planned_item=planned_item,
      literal=f"{name}=",
      parent=parent,
      example=f"{name}=7",
    )
    for name in names
  )


def stall(
  anchor: str, sid: str, regex: str, literal: str, example: str, note: str
) -> Signature:
  """Build a stall-pattern row (a window function over parsed records).

  Args:
    anchor (str): Doc anchor of the stall pattern table.
    sid (str): Pattern id (``STALL-...``).
    regex (str): Pattern for the line the window reads.
    literal (str): Fixed text that line carries.
    example (str): A message the window reads.
    note (str): The documented pattern row it encodes.

  Returns:
    Signature: The row, read at every tier.

  Examples:
    >>> stall("#s", "STALL-X", "a", "a", "a b", "n").kind
    'stall'
  """
  return Signature(
    id=sid,
    regex=regex,
    doc_anchor=anchor,
    tiers=TIERS,
    kind="stall",
    literal=literal,
    example=example,
    note=note,
  )
