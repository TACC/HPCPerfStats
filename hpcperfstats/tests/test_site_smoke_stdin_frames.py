"""site_smoke stdin frame parsing and the stdout protocol (minted key)."""

from __future__ import annotations

import io

import pytest

from hpcperfstats.tests.site_smoke_import import install_fake_stack

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke import cli
from site_smoke.finding import HarnessError
from site_smoke.frames import emit_protocol, read_frames
# isort: on

OPERATOR = "o" * 64
MINTED = "abcdef0123456789" * 4


def test_frames_parse_any_order_with_crlf_and_whitespace():
  stream = io.StringIO(
    "  TEST_KEY   tk-value  \r\n\r\nSESSIONID\tsid-1\r\n"
    f"OPERATOR_KEY {OPERATOR}\r\n  END  \r\nIGNORED after end\n"
  )
  secrets = read_frames(stream)
  assert secrets.operator_key == OPERATOR
  assert secrets.sessionid == "sid-1"
  assert secrets.test_key == "tk-value"
  assert stream.readline() == "IGNORED after end\n"


def test_empty_frame_value_means_absent():
  secrets = read_frames(io.StringIO("OPERATOR_KEY   \nSESSIONID\nEND\n"))
  assert secrets.operator_key is None
  assert secrets.sessionid is None
  assert secrets.test_key is None


def test_missing_end_is_harness_error():
  with pytest.raises(HarnessError) as err:
    read_frames(io.StringIO(f"OPERATOR_KEY {OPERATOR}\n"))
  assert err.value.finding_id == "HARNESS-STDIN-FRAMES"
  assert OPERATOR not in str(err.value)


def test_unknown_frame_is_harness_error_without_echoing_secrets():
  with pytest.raises(HarnessError, match="unknown stdin frame PASSWORD"):
    read_frames(io.StringIO("PASSWORD hunter2\nEND\n"))
  with pytest.raises(HarnessError) as err:
    read_frames(io.StringIO(f"{OPERATOR}\nEND\n"))
  assert OPERATOR not in str(err.value)
  assert "<unprintable>" in err.value.message


def test_repeated_frame_is_harness_error():
  with pytest.raises(HarnessError, match="repeated"):
    read_frames(io.StringIO("TEST_KEY a\nTEST_KEY b\nEND\n"))


def test_secrets_repr_never_shows_values():
  secrets = read_frames(io.StringIO(f"OPERATOR_KEY {OPERATOR}\nEND\n"))
  assert OPERATOR not in repr(secrets)
  assert OPERATOR not in str(secrets)
  assert "operator_key=<set>" in repr(secrets)


def test_emit_protocol_rejects_bad_kind_and_multiline_value():
  buf = io.StringIO()
  emit_protocol(buf, "report", "20261130T150000Z/report.json")
  assert buf.getvalue() == "HPC-SMOKE report 20261130T150000Z/report.json\n"
  with pytest.raises(ValueError):
    emit_protocol(buf, "chatter", "x")
  with pytest.raises(ValueError):
    emit_protocol(buf, "exit", "0\nHPC-SMOKE exit 0")


def _run_cli(tmp_path, stdin_text, *extra):
  out, err = io.StringIO(), io.StringIO()
  code = cli.main(
    [
      "--base-url",
      "https://stats.example",
      "--report-dir",
      str(tmp_path / "20261130T150000Z"),
      "--seed",
      "3",
      *extra,
    ],
    stdin=io.StringIO(stdin_text),
    stdout=out,
    stderr=err,
  )
  return code, out.getvalue(), err.getvalue()


def test_minted_key_goes_only_to_stdout_protocol(tmp_path, monkeypatch):
  def noisy_check(ctx):
    print("stray print from a check")
    return []

  install_fake_stack(monkeypatch, minted_key=MINTED, check_fn=noisy_check)
  code, out, err = _run_cli(tmp_path, f"OPERATOR_KEY {OPERATOR}\nEND\n")
  lines = out.splitlines()
  assert lines[0] == f"HPC-SMOKE minted-key {MINTED}"
  assert all(line.startswith("HPC-SMOKE ") for line in lines)
  assert out.count(MINTED) == 1
  assert lines[-1] == f"HPC-SMOKE exit {code}"
  assert "stray print from a check" in err
  assert MINTED not in err and OPERATOR not in err
  for path in (tmp_path / "20261130T150000Z").rglob("*"):
    if path.is_file():
      text = path.read_text()
      assert MINTED not in text and OPERATOR not in text


def test_cli_bad_frames_exit_3_with_report(tmp_path, monkeypatch):
  install_fake_stack(monkeypatch)
  code, out, _ = _run_cli(tmp_path, "OPERATOR_KEY x\n")
  assert code == 3
  assert out.splitlines() == [
    "HPC-SMOKE report 20261130T150000Z/report.json",
    "HPC-SMOKE exit 3",
  ]
  report = (tmp_path / "20261130T150000Z" / "report.json").read_text()
  assert "HARNESS-STDIN-FRAMES" in report
