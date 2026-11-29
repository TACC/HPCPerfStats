"""
Bokeh layout tweaks for zoom / overlay-sized job plots (shared by API and
  artifact persist).
"""

from __future__ import annotations

import contextlib
import copy
from typing import Any


def _apply_zoom_layout_to_bokeh_model(root_model: Any) -> None:
  """
  Best-effort layout so zoom plots stretch to overlay width with intrinsic
  height (scroll).

  Args:
    root_model (Any): Root model passed to this helper.

  Returns:
    None

  Examples:
    >>> _apply_zoom_layout_to_bokeh_model(None)  # doctest: +SKIP
  """
  try:
    candidates = [root_model]
    if hasattr(root_model, "select"):
      with contextlib.suppress(Exception):
        candidates.extend(list(root_model.select({})))
    for model in candidates:
      if hasattr(model, "sizing_mode"):
        model.sizing_mode = "stretch_width"
      if hasattr(model, "width_policy"):
        model.width_policy = "max"
      if hasattr(model, "height_policy"):
        model.height_policy = "auto"
      if hasattr(model, "width"):
        model.width = 1600
      if hasattr(model, "height"):
        model.height = 900
  except Exception:
    pass


def _apply_zoom_layout_to_json_item(plot_item: Any) -> Any:
  """
  Return a zoom-sized json_item clone from cached plot data.

  Args:
    plot_item (Any): Plot item passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _apply_zoom_layout_to_json_item(None)  # doctest: +SKIP
  """
  if not isinstance(plot_item, dict):
    return plot_item
  try:
    cloned = copy.deepcopy(plot_item)
  except Exception:
    return plot_item

  layout_model_names = {
    "Figure",
    "Plot",
    "GridPlot",
    "Row",
    "Column",
    "ToolbarBox",
    "Tabs",
    "TabPanel",
  }

  def _apply_attrs(attrs: dict[str, Any]) -> None:
    """
    Stretch one layout model's serialized attributes to the zoom overlay.

    Args:
      attrs (dict[str, Any]): ``attributes`` mapping of a layout model.

    Returns:
      None

    Examples:
      >>> _apply_attrs({"width": 300})  # doctest: +SKIP
    """
    attrs["sizing_mode"] = "stretch_width"
    attrs["width_policy"] = "max"
    attrs["height_policy"] = "auto"
    if "width" in attrs:
      attrs["width"] = None
    if "height" in attrs:
      attrs["height"] = None
    if "min_width" in attrs and attrs["min_width"] is None:
      attrs["min_width"] = 600
    if "min_height" in attrs and attrs["min_height"] is None:
      attrs["min_height"] = 320

  def _walk(node: Any) -> None:
    """
    Internal helper to handle walk.

    Args:
      node (Any): AST or tree node to inspect.

    Returns:
      None

    Examples:
      >>> _walk(None)  # doctest: +SKIP
    """
    if isinstance(node, dict):
      attrs = node.get("attributes")
      if isinstance(attrs, dict) and node.get("name") in layout_model_names:
        _apply_attrs(attrs)
      for value in node.values():
        _walk(value)
    elif isinstance(node, list):
      for value in node:
        _walk(value)

  try:
    _walk(cloned)
  except Exception:
    return plot_item
  return cloned
