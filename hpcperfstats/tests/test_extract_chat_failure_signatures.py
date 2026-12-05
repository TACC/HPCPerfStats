"""Output placement of ``scripts/extract_chat_failure_signatures.py``."""

import importlib.util
import sys
from pathlib import Path

_SCRIPT = (
  Path(__file__).resolve().parents[2]
  / "scripts"
  / "extract_chat_failure_signatures.py"
)


def _load():
  spec = importlib.util.spec_from_file_location("chat_failure_sig_t", _SCRIPT)
  mod = importlib.util.module_from_spec(spec)
  sys.modules[spec.name] = mod
  spec.loader.exec_module(mod)
  return mod


def test_default_output_is_under_test_runs(monkeypatch):
  """Regression: the default ``--output`` was
  ``docs/chat_failure_registry.json``, a generated run artifact inside
  ``docs/`` that the docs layout check rejects; run artifacts go under
  ``test_runs/`` (``.claude/skills/test-runs-output-directory/SKILL.md``)."""
  mod = _load()
  monkeypatch.setattr(sys, "argv", ["x", "--transcripts-dir", "/t"])
  args = mod._parse_args()
  assert args.output == Path("test_runs/chat_failure_registry.json")
  assert args.output.parts[0] == "test_runs"
