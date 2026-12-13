"""``!`` schema lines: the ordered key list (and key options) of one stats type."""

from __future__ import annotations

import re
from typing import NamedTuple, Optional, Tuple

from .wire import DEFAULT_COUNTER_WIDTH, SCHEMA_CHAR, FormatError

_UNIT_RE = re.compile(r"^(\d+)?(.*)$")


class SchemaEntry(NamedTuple):
    """One key of a ``!`` schema line, such as ``rd_sectors,E,U=512B,R=S``.

    Attributes:
        key: Metric name (``rd_sectors``).
        token: The raw schema token as emitted.
        is_event: ``E`` flag: a monotonically increasing counter. Subtract two
            readings (see :func:`hpcperfstats_raw.counters.counter_delta`).
            Without ``E`` the value is a gauge: an instantaneous level.
        unit: Unit text after ``U=`` without its leading multiplier, or None.
        multiplier: Leading integer of ``U=`` (``U=512B`` -> 512), else 1. Multiply the
            value by it to get ``unit`` (512-byte sectors -> bytes).
        width: Counter width in bits from ``W=`` (wraps modulo ``2**width``), else 64.
        slow: ``R=S`` flag: slow-tier key, present only in ``@full`` rows (and legacy
            rows) when the daemon runs two-tier collection.
        groups: Self-rotation group count from ``G=`` (the key's perf group counts one
            collect in ``groups``; the others print ``-14`` ``ROTATED_OUT``), else 1.
    """

    key: str
    token: str
    is_event: bool
    unit: Optional[str]
    multiplier: int
    width: int
    slow: bool
    groups: int = 1


def parse_schema_entry(token: str) -> SchemaEntry:
    """Parse one schema token ``key[,opt[=arg]]...`` exactly as the daemon does.

    Option letters are case-insensitive; unknown options are ignored, as in
    ``schema_apply_one_option()``, and so is ``C`` (control value), which no
    collector emits. ``R=`` other than ``S`` means fast tier.
    """
    parts = token.split(",")
    key = parts[0]
    if not key:
        raise FormatError("empty schema key in %r" % token)
    is_event = slow = False
    groups = 1
    unit: Optional[str] = None
    multiplier = 1
    width = DEFAULT_COUNTER_WIDTH
    for opt in parts[1:]:
        if not opt:
            continue
        name, _, arg = opt.partition("=")
        letter = name[:1].upper()
        if letter == "E":
            is_event = True
        elif letter == "U" and arg:
            m = _UNIT_RE.match(arg)
            assert m is not None
            if m.group(1) and m.group(2):
                multiplier, unit = int(m.group(1)), m.group(2)
            else:
                unit = arg
        elif letter == "W" and arg:
            width = int(arg, 0)
        elif letter == "R":
            slow = arg[:1].upper() == "S"
        elif letter == "G" and arg:
            groups = max(int(arg, 0), 1)
    return SchemaEntry(key, token, is_event, unit, multiplier, width, slow, groups)


class TypeSchema(NamedTuple):
    """Ordered keys of one stats type, from one ``!<type> ...`` line.

    Attributes:
        type: Stats type name (``host_cpu``).
        entries: Every key in emit order (the order of values in ``@full`` and
            legacy rows).
    """

    type: str
    entries: Tuple[SchemaEntry, ...]

    @property
    def fast_entries(self) -> Tuple[SchemaEntry, ...]:
        """Keys carried by ``@fast`` rows: entries without ``R=S``, in schema order."""
        return tuple(e for e in self.entries if not e.slow)


def parse_schema_line(line: str) -> TypeSchema:
    """Parse ``!<type> <entry> <entry> ...`` into a :class:`TypeSchema`."""
    s = line.strip()
    if not s.startswith(SCHEMA_CHAR) or len(s) < 2:
        raise FormatError("not a schema line: %r" % line)
    fields = s[1:].split()
    return TypeSchema(fields[0], tuple(parse_schema_entry(t) for t in fields[1:]))
