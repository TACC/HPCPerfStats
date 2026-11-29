"""Per-queue Bokeh vbar chart for the Bokeh embed regression tests.

The job list API ships no queue histogram. This builder stays in the test tree
for the y-range contract tests (``test_job_hist_bokeh_ranges.py``) and for
regenerating the committed Playwright fixture
``frontend/test/fixtures/bokeh-queue-bars-all-zero.json``.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from bokeh.models import ColumnDataSource
from django.db import close_old_connections
from django.db.models import Count, Sum

from hpcperfstats.site.lib.machine.bokeh_embed import new_spa_embedded_figure


def queue_histogram_display_label(raw_queue: Any) -> str:
  """Return the bar label for one queue; NULL, '' and blanks are '(no queue)'."""
  s = (raw_queue or "").strip()
  return s if s else "(no queue)"


def merge_queue_bar_rows(rows: Any, *, metric: str) -> list[tuple[str, Any]]:
  """Sum ``(queue, value)`` rows per display label, largest first.

  NULL and '' are separate SQL groups but share one label, and Bokeh
  ``FactorRange`` factors must be unique.
  """
  if metric == "jobs":
    acc = defaultdict(int)
    for q, c in rows:
      acc[queue_histogram_display_label(q)] += int(c or 0)
  elif metric == "node_hours":
    acc = defaultdict(float)
    for q, v in rows:
      acc[queue_histogram_display_label(q)] += float(v or 0.0)
  else:
    raise ValueError(f"unknown queue bar metric: {metric!r}")
  return sorted(acc.items(), key=lambda kv: (-kv[1], kv[0]))


def job_list_queue_bar_chart(
  job_list_qs: Any,
  width: int = 600,
  height: int = 400,
  *,
  metric: str = "jobs",
) -> Any:
  """Bokeh vbar of per-queue job count or summed node hours, or None."""
  close_old_connections()
  try:
    if metric == "jobs":
      rows = list(
        job_list_qs.values("queue")
        .annotate(_bar_top=Count("jid", distinct=True))
        .order_by("-_bar_top")
        .values_list("queue", "_bar_top")
      )
      title = "Jobs by queue"
      y_label = "# jobs"
    else:
      rows = list(
        job_list_qs.values("queue")
        .annotate(_bar_top=Sum("node_hrs"))
        .order_by("-_bar_top")
        .values_list("queue", "_bar_top")
      )
      title = "Node hours by queue"
      y_label = "node hours"
    if not rows:
      return None
    merged = merge_queue_bar_rows(rows, metric=metric)
    queue_names = [str(q) for q, _ in merged]
    tops = [float(v) for _, v in merged]
    source = ColumnDataSource({"x": queue_names, "top": tops})
    max_top = max(tops) if tops else 0.0
    y_high = max(1.0, float(max_top) * 1.05) if max_top > 0 else 1.0
    p = new_spa_embedded_figure(
      x_range=queue_names,
      y_range=(0.0, y_high),
      height=height,
      width=width,
      title=title,
    )
    p.vbar(
      x="x",
      top="top",
      bottom=0,
      width=0.7,
      source=source,
      fill_color="#3182bd",
      line_color="#225ea8",
    )
    p.xaxis.axis_label = "queue"
    p.yaxis.axis_label = y_label
    p.xgrid.visible = False
    p.xaxis.major_label_orientation = (
      "vertical" if len(queue_names) > 5 else "horizontal"
    )
    return p
  finally:
    close_old_connections()
