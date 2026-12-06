"""Parse the broker queue table the deploy smoke wrapper captures per tier.

The wrapper runs, in the ``rabbitmq`` container and under ``timeout``::

  rabbitmqctl list_queues -q --no-table-headers \\
    name type messages_ready messages_unacknowledged consumers

(``exec rabbitmq rabbitmqctl ...`` with no wrapping shell: login shells in
the image do not have ``rabbitmqctl`` on ``PATH``). It writes stdout to
``rabbitmq_queues.txt`` and the exit status to ``rabbitmq_queues.rc`` in the
tier directory. Rows are tab separated; lines that are not five fields with
integer counts (a CLI banner, a warning) are counted, never guessed at.

Every outcome has the same keys: ``status`` (``ok``, ``empty``,
``timeout``, ``missing`` or ``error``), ``reason``, ``queues`` (rows),
``rows_truncated``, ``unparsed_lines``, ``unparsed_sample``, ``totals`` and
``ready_without_consumers`` (queue names with ready > 0 and no consumer,
such as an unconsumed ``<queue>_measure`` quorum queue).

Attributes:
  QUEUES_FILENAME (str): Captured stdout, in the tier directory.
  RC_FILENAME (str): Captured exit status, in the tier directory.
  LIST_QUEUES_COLUMNS (tuple[str, ...]): ``list_queues`` columns, in order.
  COUNT_COLUMNS (tuple[str, ...]): Integer columns.
  TEXT_MAX_BYTES (int): Bytes of the capture read.
  ROWS_CAP (int): Queue rows kept.
  NAME_MAX_CHARS (int): Longest queue name kept (the broker limit is 255
    bytes).
  UNPARSED_SAMPLE_N (int): Unparsed lines kept as a sample.
  UNPARSED_LINE_MAX_CHARS (int): Longest unparsed sample line kept.
  TIMEOUT_EXIT_CODES (frozenset[int]): ``timeout`` exit statuses (124 on
    expiry, 137 when ``-k`` had to kill).
"""

from __future__ import annotations

import os

QUEUES_FILENAME = "rabbitmq_queues.txt"
RC_FILENAME = "rabbitmq_queues.rc"
LIST_QUEUES_COLUMNS = (
  "name",
  "type",
  "messages_ready",
  "messages_unacknowledged",
  "consumers",
)
COUNT_COLUMNS = LIST_QUEUES_COLUMNS[2:]
TEXT_MAX_BYTES = 1024 * 1024
ROWS_CAP = 500
NAME_MAX_CHARS = 255
UNPARSED_SAMPLE_N = 5
UNPARSED_LINE_MAX_CHARS = 200
TIMEOUT_EXIT_CODES = frozenset({124, 137})


def _outcome(status: str, reason: str | None = None) -> dict:
  """Return an outcome with no rows.

  Args:
    status (str): ``ok``, ``empty``, ``timeout``, ``missing`` or ``error``.
    reason (str | None): Why there are no rows.

  Returns:
    dict: The shared outcome shape.

  Examples:
    >>> _outcome("missing", "absent")["queues"]
    []
  """
  return {
    "status": status,
    "reason": reason,
    "queues": [],
    "rows_truncated": 0,
    "unparsed_lines": 0,
    "unparsed_sample": [],
    "totals": dict.fromkeys(COUNT_COLUMNS, 0),
    "ready_without_consumers": [],
  }


def _row(line: str) -> dict | None:
  """Parse one tab-separated ``list_queues`` row.

  Args:
    line (str): One output line without its newline.

  Returns:
    dict | None: Row keyed by ``LIST_QUEUES_COLUMNS`` (counts as int), or
    None when the line is not a row.

  Examples:
    >>> _row("q\\tquorum\\t0\\t3\\t16")["consumers"]
    16
    >>> _row("Timeout: 60.0 seconds ...") is None
    True
  """
  fields = line.split("\t")
  if len(fields) != len(LIST_QUEUES_COLUMNS) or not fields[0]:
    return None
  counts = fields[2:]
  if not all(f.strip().isdigit() for f in counts):
    return None
  row: dict = {"name": fields[0][:NAME_MAX_CHARS], "type": fields[1].strip()}
  row.update(zip(COUNT_COLUMNS, (int(f) for f in counts), strict=True))
  return row


def parse_list_queues(text: str) -> dict:
  """Parse ``rabbitmqctl list_queues -q --no-table-headers`` output.

  Args:
    text (str): Captured stdout.

  Returns:
    dict: The outcome: ``status`` ``ok`` with rows, or ``empty`` when no
    line is a row.

  Examples:
    >>> out = parse_list_queues("stats\\tquorum\\t0\\t2\\t16\\n")
    >>> out["status"], out["totals"]["messages_unacknowledged"]
    ('ok', 2)
  """
  out = _outcome("ok")
  rows = []
  for line in text.splitlines():
    if not line.strip():
      continue
    row = _row(line)
    if row is None:
      out["unparsed_lines"] += 1
      if len(out["unparsed_sample"]) < UNPARSED_SAMPLE_N:
        out["unparsed_sample"].append(line[:UNPARSED_LINE_MAX_CHARS])
      continue
    rows.append(row)
  for row in rows:
    for col in COUNT_COLUMNS:
      out["totals"][col] += row[col]
  out["ready_without_consumers"] = sorted(
    r["name"] for r in rows if r["messages_ready"] > 0 and r["consumers"] == 0
  )[:ROWS_CAP]
  out["queues"] = rows[:ROWS_CAP]
  out["rows_truncated"] = max(0, len(rows) - ROWS_CAP)
  if not rows:
    out["status"] = "empty"
    out["reason"] = "no queue rows in output"
  return out


def load_rabbitmq_queues(tier_dir: str) -> dict:
  """Read the tier's capture and exit status and parse it.

  Args:
    tier_dir (str): Tier directory holding ``QUEUES_FILENAME`` and
      ``RC_FILENAME``.

  Returns:
    dict: The outcome. ``missing`` without the capture; ``timeout`` (rows
    parsed from any partial output) when the exit status is in
    ``TIMEOUT_EXIT_CODES``; ``error`` for another non-zero status or an
    unreadable capture; else ``parse_list_queues``.

  Examples:
    >>> load_rabbitmq_queues("/nonexistent-tier")["status"]
    'missing'
  """
  path = os.path.join(tier_dir, QUEUES_FILENAME)
  try:
    with open(path, "rb") as fh:
      data = fh.read(TEXT_MAX_BYTES)
  except FileNotFoundError:
    return _outcome("missing", f"{QUEUES_FILENAME} absent")
  except OSError as exc:
    return _outcome("error", f"unreadable: {type(exc).__name__}")
  rc: int | None = None
  try:
    with open(os.path.join(tier_dir, RC_FILENAME), encoding="ascii") as fh:
      rc = int(fh.read(32).strip())
  except OSError, ValueError:
    rc = None
  out = parse_list_queues(data.decode("utf-8", "replace"))
  if rc in TIMEOUT_EXIT_CODES:
    out.update(status="timeout", reason=f"rabbitmqctl timed out rc={rc}")
  elif rc:
    out.update(status="error", reason=f"rabbitmqctl rc={rc}")
  return out
