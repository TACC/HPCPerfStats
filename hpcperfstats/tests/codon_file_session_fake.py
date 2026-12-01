"""Host-test shim: emulate ``parse_stats_file_codon_open/next`` on fake pyext modules.

``iter_codon_flush_line_bundles`` is the CPython twin of the kernel's file-session
windows (``feed_collapse_capi`` ``_fs_take_line`` / ``_fs_cut_window``); production
reads the file inside the baked Codon kernel and never imports this module.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from types import ModuleType
from typing import Any


def _decode_stats_line(raw: bytes) -> str:
  """
  Decode one stats-file line to text.

  Args:
    raw (bytes): Line bytes, or text that is already decoded.

  Returns:
    str: ASCII text; each byte >= 0x80 becomes ``?`` (kernel parity).

  Examples:
    >>> _decode_stats_line(b"cpu \\xff0")
    'cpu ?0'
  """
  if isinstance(raw, bytes):
    return raw.decode("ascii", "replace").replace("\ufffd", "?")
  return str(raw)


def _line_starts_time_sample(
  line: str,
  line_index: int,
  start_idx: int,
) -> bool:
  """
  Return whether ``line`` is a digit sample header at or after ``start_idx``.

  Args:
    line (str): One stats line.
    line_index (int): Zero-based index in the file.
    start_idx (int): First index that may emit.

  Returns:
    bool: True for a timestamp header past the resume index.

  Examples:
    >>> _line_starts_time_sample("1000.0 J h", 1, 0)
    True
  """
  if not line:
    return False
  stripped = line.lstrip()
  if not stripped:
    return False
  return stripped[0].isdigit() and line_index >= start_idx


def _rel_start(schema_lines: list[str], below: int) -> int:
  """
  Bundle-relative resume gate: ``0`` unless the window holds a gated prefix.

  Args:
    schema_lines (list[str]): ``!`` lines that lead the bundle.
    below (int): Window lines that sit below the resume gate.

  Returns:
    int: Index of the first line past the prefix, or ``0`` without one.

  Examples:
    >>> _rel_start(["!cpu a"], 0), _rel_start(["!cpu a"], 2)
    (0, 3)
  """
  return len(schema_lines) + below if below else 0


def iter_codon_flush_line_bundles(
  stats_file: str,
  *,
  flush_max_bytes: int,
  start_idx: int = 0,
  line_batch_size: int = 4096,
) -> Iterator[tuple[list[str], int]]:
  """
  Yield schema-inclusive line bundles at the kernel's flush boundaries.

  Mirrors ``feed_collapse_capi`` (``_fs_take_line`` / ``_fs_cut_window``):
  below the resume gate only the last sample header and the ``%`` lines
  after it are kept, and each bundle reports the gate relative to itself.

  Args:
    stats_file (str): Absolute stats path (already visible under caller lock).
    flush_max_bytes (int): Soft max raw bytes per window.
    start_idx (int): Resume gate: first line index whose samples emit rows.
    line_batch_size (int): Read batch size.

  Yields:
    tuple[list[str], int]: ``(schema_lines + window_lines, rel_start)``.

  Examples:
    >>> list(iter_codon_flush_line_bundles("/missing", flush_max_bytes=1))
    []
  """
  flush_bytes_n = max(1, int(flush_max_bytes))
  gate = int(start_idx)
  schema_lines: list[str] = []
  window_lines: list[str] = []
  below = 0
  line_index = 0
  pending_flush = False

  try:
    with open(stats_file, "rb") as fd:
      window_start = 0
      while True:
        raw_batch: list[bytes] = []
        for _ in range(int(line_batch_size)):
          raw = fd.readline()
          if not raw:
            break
          raw_batch.append(raw)
        if not raw_batch:
          break
        batch_end = int(fd.tell())
        for raw in raw_batch:
          line = _decode_stats_line(raw)
          over_threshold = (batch_end - window_start) >= flush_bytes_n
          starts = _line_starts_time_sample(line, line_index, gate)
          if starts and (pending_flush or over_threshold) and window_lines:
            yield schema_lines + window_lines, _rel_start(schema_lines, below)
            window_start = batch_end
            pending_flush = False
            window_lines = []
            below = 0
          stripped = line.lstrip()
          if line.startswith("!"):
            schema_lines.append(line)
          elif line_index >= gate:
            window_lines.append(line)
          elif stripped[:1].isdigit():
            window_lines, below = [line], 1
          elif stripped[:1] == "%":
            window_lines.append(line)
            below += 1
          line_index += 1
          if (batch_end - window_start) >= flush_bytes_n:
            pending_flush = True
    if window_lines:
      yield schema_lines + window_lines, _rel_start(schema_lines, below)
  except FileNotFoundError:
    return


def attach_parse_stats_file_codon_fake(
  mod: ModuleType,
  parse_stats_lines_codon: Callable[..., dict[str, Any]],
) -> None:
  """
  Bind file-session entrypoints that delegate line batches to ``parse_stats_lines_codon``.

  Production uses the baked Codon kernel (``open``/``readline`` inside ``feed_collapse_capi``).
  Host fakes split the file with ``iter_codon_flush_line_bundles`` to mirror its windows.
  """
  sessions: dict[int, dict[str, Any]] = {}

  def parse_stats_file_codon_open(
    path: str,
    flush_max_bytes: int,
    start_idx: int = 0,
    slot: int = 0,
    exclude: list[str] | None = None,
    bridge_max: int = -1,
  ) -> bool:
    try:
      it = iter(
        iter_codon_flush_line_bundles(
          path,
          flush_max_bytes=int(flush_max_bytes),
          start_idx=int(start_idx),
        )
      )
    except FileNotFoundError:
      return False
    # Open clears the slot carry, then seeds the sentinel bridge limit.
    carry_raw: dict[str, list[float]] = {}
    if bridge_max >= 0:
      carry_raw["\0cfg\0bridge_max"] = [float(bridge_max)]
    sessions[int(slot)] = {
      "it": it,
      "carry_raw": carry_raw,
      "carry_arc": {},
      "exclude": list(exclude) if exclude else [],
    }
    return True

  def parse_stats_file_codon_next(
    slot: int = 0,
    emit_insert: int = 0,
  ) -> dict[str, Any] | None:
    del emit_insert
    state = sessions.get(int(slot))
    if state is None:
      return None
    try:
      lines, rel_start = next(state["it"])
    except StopIteration:
      return None
    # Fakes predating the resume gate take no ``start_idx``; pass it only
    # when the bundle has a resume prefix.
    gate = {"start_idx": rel_start} if rel_start else {}
    out = parse_stats_lines_codon(
      lines,
      int(slot),
      state["carry_raw"],
      state["carry_arc"],
      **gate,
    )
    state["carry_raw"] = dict(out.get("carry_raw") or {})
    state["carry_arc"] = dict(out.get("carry_arc") or {})
    return out

  mod.parse_stats_file_codon_open = parse_stats_file_codon_open  # type: ignore[attr-defined]
  mod.parse_stats_file_codon_next = parse_stats_file_codon_next  # type: ignore[attr-defined]
