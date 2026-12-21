"""Shared folded thread stack sampler (``hpcperfstats.lib.thread_stacks``)."""

from __future__ import annotations

import threading

from hpcperfstats.lib import thread_stacks


def _parked(release) -> None:
  """Stand-in for a worker blocked on one call site."""
  release.wait(30)


def test_identical_stacks_fold_into_one_line_with_capped_names(monkeypatch):
  """Five threads on one stack log one line: n=5, the first
  STALL_STACK_THREAD_NAMES names sorted, then ',...'; unselected threads
  are left out."""
  lines: list[str] = []
  monkeypatch.setattr(
    thread_stacks, "log_print", lambda m, *a, **k: lines.append(m)
  )
  release = threading.Event()
  threads = [
    threading.Thread(target=_parked, args=(release,), name=f"w-{i}")
    for i in range(5)
  ] + [threading.Thread(target=_parked, args=(release,), name="other")]
  for t in threads:
    t.start()
  try:
    thread_stacks.log_thread_stacks(
      "head", "k=1", lambda t: t.name.startswith("w-")
    )
  finally:
    release.set()
    for t in threads:
      t.join()
  assert thread_stacks.STALL_STACK_THREAD_NAMES == 4
  (line,) = lines
  assert line.startswith("head k=1 n=5 threads=w-0,w-1,w-2,w-3,... stack=")
  assert "_parked" in line
  assert "other" not in line
  stack = line.split(" stack=", 1)[1]
  assert len(stack.split(" < ")) <= thread_stacks.STALL_STACK_DEPTH


def test_no_selected_thread_logs_nothing(monkeypatch):
  """With no selected thread the sampler logs no line and no WARNING."""
  lines: list[str] = []
  monkeypatch.setattr(
    thread_stacks, "log_print", lambda m, *a, **k: lines.append(m)
  )
  thread_stacks.log_thread_stacks("head", "k=1", lambda t: False)
  assert lines == []
