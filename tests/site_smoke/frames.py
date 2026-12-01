"""Wire protocol between the host wrapper and the site_smoke container.

stdin carries framed secret lines (``OPERATOR_KEY <v>``, ``SESSIONID <v>``,
``TEST_KEY <v>``, any order, then ``END``); stdout carries only
``HPC-SMOKE <kind> <value>`` protocol lines.

Attributes:
  FRAME_FIELDS (dict[str, str]): Frame name to ``Secrets`` field.
  PROTOCOL_KINDS (tuple[str, ...]): Allowed stdout protocol kinds.
  PROTOCOL_PREFIX (str): First token of every protocol line.
  _PRINTABLE_FRAME (re.Pattern[str]): Shape of a name safe to echo in an
    error (a pasted secret never matches it).
"""

from __future__ import annotations

import re
from typing import IO

from site_smoke.config import Secrets
from site_smoke.finding import HarnessError

FRAME_FIELDS = {
  "OPERATOR_KEY": "operator_key",
  "SESSIONID": "sessionid",
  "TEST_KEY": "test_key",
}
PROTOCOL_KINDS = ("minted-key", "report", "exit")
PROTOCOL_PREFIX = "HPC-SMOKE"
_PRINTABLE_FRAME = re.compile(r"[A-Z][A-Z_]{0,31}")


def read_frames(stream: IO[str]) -> Secrets:
  """Parse framed secrets from ``stream`` up to and including ``END``.

  Each line is ``NAME`` or ``NAME <value>``; CR/LF and surrounding
  whitespace are ignored, blank lines are skipped, an empty value means the
  secret is absent. Lines after ``END`` are not read. Error messages never
  include a value.

  Args:
    stream (IO[str]): Text stream (the container's stdin).

  Returns:
    Secrets: Parsed secrets; absent frames stay None.

  Raises:
    HarnessError: ``HARNESS-STDIN-FRAMES`` on EOF before ``END``, an
      unknown frame name or a repeated frame.

  Examples:
    >>> import io
    >>> read_frames(io.StringIO("TEST_KEY  t \\r\\nOPERATOR_KEY\\nEND\\n"))
    Secrets(operator_key=<absent>, sessionid=<absent>, test_key=<set>)
  """
  values: dict[str, str | None] = {}
  for raw in iter(stream.readline, ""):
    line = raw.strip()
    if not line:
      continue
    name, *rest = line.split(None, 1)
    value = rest[0] if rest else ""
    if name == "END":
      return Secrets(**values)
    field_name = FRAME_FIELDS.get(name)
    if field_name is None:
      shown = name if _PRINTABLE_FRAME.fullmatch(name) else "<unprintable>"
      raise HarnessError(
        "HARNESS-STDIN-FRAMES",
        f"unknown stdin frame {shown}; expected one of "
        f"{sorted(FRAME_FIELDS)} then END",
      )
    if field_name in values:
      raise HarnessError("HARNESS-STDIN-FRAMES", f"stdin frame {name} repeated")
    values[field_name] = value.strip() or None
  raise HarnessError(
    "HARNESS-STDIN-FRAMES", "stdin closed before the END frame"
  )


def emit_protocol(stream: IO[str], kind: str, value: str) -> None:
  """Write one ``HPC-SMOKE <kind> <value>`` line and flush.

  Args:
    stream (IO[str]): The container's real stdout.
    kind (str): One of ``PROTOCOL_KINDS``.
    value (str): Non-empty single-line value.

  Returns:
    None

  Raises:
    ValueError: For an unknown kind or a value that is empty or contains
      a line break.

  Examples:
    >>> import io
    >>> buf = io.StringIO()
    >>> emit_protocol(buf, "exit", "0")
    >>> buf.getvalue()
    'HPC-SMOKE exit 0\\n'
  """
  if kind not in PROTOCOL_KINDS:
    raise ValueError(f"unknown protocol kind {kind!r}")
  if not value or "\n" in value or "\r" in value:
    raise ValueError(f"protocol {kind} value must be one non-empty line")
  stream.write(f"{PROTOCOL_PREFIX} {kind} {value}\n")
  stream.flush()
