"""Error sink, skip shape and capped JSON sidecar read of the facts collectors.

The sync_timedb, listend and update_metrics facts collectors run inside the
running pipeline container as one stdin program for ``python3 -I -``, so
nothing is written into the container. ``facts_bundle_files`` in
``tests/lib/deploy_smoke_common.sh`` is the one list of the files joined
per collector: this module, then (listend and metrics) ``readonly_db.py``,
then ``<part>_smoke/collect_facts.py``. The collector uses the names
defined here without importing them (``noqa: F821`` where ruff needs it).

Concatenation contract (the same as ``readonly_db.py``): this module imports
only the standard library at top level, has no relative or test-package
imports, no top-level side effects beyond definitions, no ``if __name__``
block and no ``from __future__`` import (legal only as the first statement
of a file, so neither this module nor a collector may carry one;
annotations are evaluated lazily on Python 3.14). A later file of the
bundle defines no name this module defines, except a re-import of the same
object (``json``, ``os``, ``Any``).
"""

import json
import os
from typing import Any


class SectionSkipped(Exception):
  """A section has no data; the message is the ``skipped`` reason.

  Subclasses ``Exception``; ``_Collector.guard`` turns it into
  ``_skipped(reason)`` without recording an error.
  """


class _Collector:
  """Accumulates per-section errors while the sections are built.

  Attributes:
    errors (list[dict]): ``{"section", "error"}`` items, in order.
  """

  def __init__(self) -> None:
    """Start with no errors.

    Returns:
      None

    Examples:
      >>> _Collector().errors
      []
    """
    self.errors: list[dict] = []

  def note(self, section: str, exc: BaseException | str) -> None:
    """Record one section failure (an identical one only once).

    The error text is cut to 500 characters.

    Args:
      section (str): Facts section name.
      exc (BaseException | str): The failure.

    Returns:
      None

    Examples:
      >>> c = _Collector()
      >>> c.note("x", "boom")
      >>> c.note("x", "boom")
      >>> c.errors
      [{'section': 'x', 'error': 'boom'}]
    """
    text = exc if isinstance(exc, str) else f"{type(exc).__name__}: {exc}"
    item = {"section": section, "error": text[:500]}
    if item not in self.errors:
      self.errors.append(item)

  def guard(self, section: str, fn: Any, *args: Any) -> Any:
    """Run one section builder; a skip or failure becomes ``skipped``.

    Args:
      section (str): Facts section name.
      fn (Any): Builder callable.
      *args (Any): Builder arguments.

    Returns:
      Any: The builder's result, ``{"skipped": reason}`` for a raised
      ``SectionSkipped``, or ``{"skipped": "error: <type>"}`` for any other
      exception (also noted in ``errors``).

    Examples:
      >>> _Collector().guard("x", lambda: 1)
      1
    """
    try:
      return fn(*args)
    except SectionSkipped as exc:
      return _skipped(str(exc))
    except Exception as exc:
      self.note(section, exc)
      return _skipped(f"error: {type(exc).__name__}")


def _skipped(reason: str) -> dict:
  """Return the shared ``{"skipped": reason}`` section shape.

  Args:
    reason (str): Why the section has no data.

  Returns:
    dict: ``{"skipped": reason}``.

  Examples:
    >>> _skipped("absent")
    {'skipped': 'absent'}
  """
  return {"skipped": reason}


def read_capped_json(path: str, cap: int) -> dict:
  """Read a JSON object sidecar (a daemon's last-exit record) up to ``cap``.

  Args:
    path (str): Sidecar path.
    cap (int): Byte cap; a larger file is not read.

  Returns:
    dict: ``present``, ``mtime``, ``size``, ``record`` (the JSON object or
    None) and ``invalid`` (None, ``over_cap size=N cap=M``,
    ``unreadable: <type>`` for a read, decode or JSON error, or
    ``not_an_object``).

  Examples:
    >>> read_capped_json("/nonexistent-x", 10)["present"]
    False
  """
  out: dict[str, Any] = {
    "present": False,
    "mtime": None,
    "size": None,
    "record": None,
    "invalid": None,
  }
  try:
    st = os.stat(path)
  except FileNotFoundError:
    return out
  out.update(present=True, mtime=float(st.st_mtime), size=int(st.st_size))
  if st.st_size > cap:
    out["invalid"] = f"over_cap size={st.st_size} cap={cap}"
    return out
  try:
    with open(path, "rb") as fh:
      doc = json.loads(fh.read(cap + 1).decode("utf-8"))
  except (OSError, UnicodeDecodeError, ValueError) as exc:
    out["invalid"] = f"unreadable: {type(exc).__name__}"
    return out
  if isinstance(doc, dict):
    out["record"] = doc
  else:
    out["invalid"] = "not_an_object"
  return out
