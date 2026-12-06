"""What the shared smoke core needs to know about one pipeline daemon.

Each daemon smoke package defines one ``DaemonProfile`` (``sync_smoke/
profile.py`` for sync_timedb); every core function that names a finding
id, a log prefix, a component or a report title takes it.

Stdlib only: the analyzer runs it in the pipeline image.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from smoke_core.logparse import line_signatures
from smoke_core.registry import Component, KnownIssue
from smoke_core.signature import Signature


@dataclass(frozen=True)
class DaemonProfile:
  """One daemon's identity, signature table and component registry.

  Attributes:
    name (str): Log script prefix (``sync_timedb``, ``listend``,
      ``update_metrics``); ``[<name>:<role>]`` lines are the daemon's, and
      ``facts["processes"][<name>]`` lists its processes.
    part (str): Deploy smoke part (``sync``, ``listend``, ``metrics``);
      the tier report dir is ``<part>_t<N>/`` and the report meta counts
      the daemon's lines as ``<part>_lines``.
    id_prefix (str): Finding id prefix (``SYNC``, ``LISTEND``,
      ``METRICS``); harness ids are ``<PREFIX>-HARNESS-*``, coverage ids
      ``<PREFIX>-COVERAGE-<component>``.
    stdout_tag (str): Prefix of the analyzer's contract stdout line
      (``sync-smoke: exit=<n> report=<path>``).
    title (str): Report title (``sync_timedb smoke``).
    signatures (tuple[Signature, ...]): The daemon's signature table.
    registry (tuple[Component, ...]): Every component of the daemon.
    known_issues (tuple[KnownIssue, ...]): Findings downgraded to info
      until their expiry.
    doc (str): Checkout-relative main doc of the daemon's smoke (the
      verify how-to that explains its findings).
    acknowledged (Path): Default per-host acknowledge list.
  """

  name: str
  part: str
  id_prefix: str
  stdout_tag: str
  title: str
  signatures: tuple[Signature, ...]
  registry: tuple[Component, ...]
  known_issues: tuple[KnownIssue, ...]
  doc: str
  acknowledged: Path

  @cached_property
  def line_signatures(self) -> tuple[Signature, ...]:
    """Return the table's log-line rows in parse order (computed once).

    Returns:
      tuple[Signature, ...]: ``logparse.line_signatures(signatures)``.

    Examples:
      >>> from smoke_core.signature import line
      >>> p = DaemonProfile(
      ...   "d",
      ...   "d",
      ...   "D",
      ...   "d-smoke",
      ...   "d smoke",
      ...   (line("A", "census", "a", "#x"),),
      ...   (),
      ...   (),
      ...   "doc.md",
      ...   Path("a"),
      ... )
      >>> [s.id for s in p.line_signatures]
      ['A']
    """
    return line_signatures(self.signatures)

  def harness_id(self, suffix: str) -> str:
    """Return the harness finding id ``<PREFIX>-HARNESS-<suffix>``.

    Args:
      suffix (str): UPPER-KEBAB suffix (``FACTS``, ``LOG``).

    Returns:
      str: The finding id.

    Examples:
      >>> DaemonProfile(
      ...   "d", "d", "D", "t", "t", (), (), (), "x", Path("a")
      ... ).harness_id("LOG")
      'D-HARNESS-LOG'
    """
    return f"{self.id_prefix}-HARNESS-{suffix}"
