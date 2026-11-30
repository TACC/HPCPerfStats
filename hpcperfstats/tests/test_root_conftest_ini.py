"""The root conftest gives every pytest run a readable HPCPERFSTATS_INI."""

import importlib.util
import os
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]


def _exec_root_conftest() -> None:
  """Run the checkout-root conftest module body as pytest does at startup."""
  spec = importlib.util.spec_from_file_location(
    "_root_conftest_probe", _REPO / "conftest.py"
  )
  spec.loader.exec_module(importlib.util.module_from_spec(spec))


@pytest.mark.parametrize("unset_value", [None, "", "  "])
def test_root_conftest_points_unset_ini_at_tracked_example(
  monkeypatch, unset_value
):
  """Unset or blank HPCPERFSTATS_INI becomes the checkout's tracked example."""
  if unset_value is None:
    monkeypatch.delenv("HPCPERFSTATS_INI", raising=False)
  else:
    monkeypatch.setenv("HPCPERFSTATS_INI", unset_value)
  _exec_root_conftest()
  ini = Path(os.environ["HPCPERFSTATS_INI"])
  assert ini == _REPO / "hpcperfstats.ini.example"
  assert ini.is_file()


def test_root_conftest_keeps_explicit_ini(monkeypatch, tmp_path):
  """An operator- or compose-provided HPCPERFSTATS_INI is never overwritten."""
  explicit = str(tmp_path / "site.ini")
  monkeypatch.setenv("HPCPERFSTATS_INI", explicit)
  _exec_root_conftest()
  assert os.environ["HPCPERFSTATS_INI"] == explicit
