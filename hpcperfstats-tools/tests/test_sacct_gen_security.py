import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hpcperfstats_tools import api_key_cache
from hpcperfstats_tools.sacct_gen import SACCT_FIELDS, main, send_to_api

_BASE_URL = "http://localhost:8000/api/"
_ROWS = b"JobID|User\n42|bob\n"


def test_sacct_fields_includes_reqtres_and_alloctres_without_duplicate_reqtres():
  fields = [f.strip() for f in SACCT_FIELDS.split(",")]
  assert fields.count("reqtres") == 1
  assert "alloctres" in fields
  assert len(fields) == len(set(fields))


def test_send_to_api_follows_same_origin_redirect():
  fake_result = Mock(ok=True, data={"inserted": 9}, error=None)
  with patch("hpcperfstats_tools.sacct_gen.ApiClient") as client_cls:
    client_cls.return_value.post_text.return_value = fake_result
    ok, inserted = send_to_api(
      "https://example.org", "secret-key", "2026-03-23", "payload"
    )

  assert ok is True
  assert inserted == 9
  client_cls.return_value.post_text.assert_called_once()


def test_send_to_api_blocks_cross_origin_redirect():
  fake_result = Mock(
    ok=False,
    data=None,
    error="Cross-origin redirect blocked: https://evil.example.net/steal",
  )
  with patch("hpcperfstats_tools.sacct_gen.ApiClient") as client_cls:
    client_cls.return_value.post_text.return_value = fake_result
    ok, message = send_to_api(
      "https://example.org", "secret-key", "2026-03-23", "payload"
    )

  assert ok is False
  assert "Cross-origin redirect blocked" in message


def test_send_to_api_follows_relative_redirect_on_same_origin():
  fake_result = Mock(ok=True, data={"inserted": 2}, error=None)
  with patch("hpcperfstats_tools.sacct_gen.ApiClient") as client_cls:
    client_cls.return_value.post_text.return_value = fake_result
    ok, inserted = send_to_api(
      "https://example.org/api", "secret-key", "2026-03-23", "payload"
    )

  assert ok is True
  assert inserted == 2


def _run_api_mode(tmp_path, results, argv):
  """
  Run ``main`` in API mode with one sacct day per POST result.

  Args:
    tmp_path (Path): Directory holding the stand-in key cache.
    results (list[Mock]): ``post_text`` results, one per day.
    argv (list[str]): Extra CLI arguments (dates, ``--api-key``).

  Returns:
    Path: The key cache path (absent when nothing was cached).
  """
  cache = tmp_path / "keys"
  with (
    patch.object(api_key_cache, "API_KEY_CACHE", cache),
    patch(
      "hpcperfstats_tools.sacct_gen.get_api_base_url", return_value=_BASE_URL
    ),
    patch(
      "hpcperfstats_tools.sacct_gen.run_sacct_for_date",
      side_effect=lambda d, sacct: (d.strftime("%Y-%m-%d"), _ROWS),
    ),
    patch("hpcperfstats_tools.sacct_gen.ApiClient") as client_cls,
  ):
    client_cls.return_value.post_text.side_effect = results
    main(argv)
  return cache


@pytest.mark.parametrize("status", [401, 403])
def test_api_mode_does_not_cache_key_the_ingest_rejects(
  tmp_path, capsys, status
):
  """A key the ingest API rejects is never written to the cache or echoed."""
  rejected = Mock(ok=False, status_code=status, data=None, error="denied")
  cache = _run_api_mode(
    tmp_path, [rejected], ["--api-key", "bad-key", "2024-01-01"]
  )
  assert not cache.exists()
  captured = capsys.readouterr()
  assert "bad-key" not in captured.out + captured.err


def test_api_mode_caches_key_after_first_successful_ingest(tmp_path, capsys):
  """The key is cached once a day's POST succeeds, not before."""
  rejected = Mock(ok=False, status_code=503, data=None, error="busy")
  accepted = Mock(ok=True, status_code=200, data={"inserted": 3}, error=None)
  cache = _run_api_mode(
    tmp_path,
    [rejected, accepted],
    ["--api-key", "good-key", "2024-01-01", "2024-01-02"],
  )
  assert cache.read_text(encoding="utf-8") == (
    "http://localhost:8000/api good-key\n"
  )
  captured = capsys.readouterr()
  assert "2024-01-02: ingested 3 new job(s)" in captured.out
  assert "good-key" not in captured.out + captured.err


def _run_api(tmp_path, monkeypatch, results, argv, stdin=None, sacct=None):
  """
  Run sacct-gen ``main`` in API mode and return its exit code.

  Args:
    tmp_path (Path): Directory holding the stand-in key cache.
    monkeypatch (pytest.MonkeyPatch): Fixture used to swap ``sys.stdin``.
    results (list[Mock]): ``post_text`` results, one per POSTed day.
    argv (list[str]): CLI arguments.
    stdin (str | None): Text on stdin, when given.
    sacct (Callable | None): ``run_sacct_for_date`` stand-in.

  Returns:
    tuple[int, Path, Mock]: Exit code, cache path, ApiClient class mock.
  """
  import io

  cache = tmp_path / "keys"
  if stdin is not None:
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
  with (
    patch.object(api_key_cache, "API_KEY_CACHE", cache),
    patch(
      "hpcperfstats_tools.sacct_gen.get_api_base_url", return_value=_BASE_URL
    ),
    patch(
      "hpcperfstats_tools.sacct_gen.run_sacct_for_date",
      side_effect=sacct or (lambda d, sacct: (d.strftime("%Y-%m-%d"), _ROWS)),
    ),
    patch("hpcperfstats_tools.sacct_gen.ApiClient") as client_cls,
  ):
    client_cls.return_value.post_text.side_effect = results
    code = main(argv)
  return code, cache, client_cls


def _ok(inserted=1):
  return Mock(ok=True, status_code=200, data={"inserted": inserted}, error=None)


def test_api_key_stdin_used_and_never_cached(tmp_path, monkeypatch, capsys):
  """A key read from stdin is sent and never cached, even on success."""
  code, cache, client_cls = _run_api(
    tmp_path,
    monkeypatch,
    [_ok()],
    ["--api-key-stdin", "2024-01-01"],
    stdin="stdin-key\n",
  )
  assert code == 0
  assert client_cls.call_args.kwargs["api_key"] == "stdin-key"
  assert not cache.exists()
  out = capsys.readouterr()
  assert "stdin-key" not in out.out + out.err


@pytest.mark.parametrize(
  ("argv", "stdin"),
  [
    (["--api-key-stdin", "--api-key", "k", "2024-01-01"], "key\n"),
    (["--api-key-stdin", "-f", "out", "2024-01-01"], "key\n"),
    (["--api-key-stdin", "2024-01-01"], ""),
  ],
)
def test_api_key_stdin_conflicts_and_empty(
  tmp_path, monkeypatch, capsys, argv, stdin
):
  """--api-key-stdin with --api-key or -f, or empty stdin: usage error."""
  with pytest.raises(SystemExit) as exc:
    _run_api(tmp_path, monkeypatch, [], argv, stdin=stdin)
  assert exc.value.code == 2
  err = capsys.readouterr().err
  assert "--api-key-stdin" in err
  assert "unrecognized arguments" not in err


@pytest.mark.parametrize("status", [401, 403, 429, 500])
def test_sacct_gen_exits_1_when_a_day_fails(
  tmp_path, monkeypatch, capsys, status
):
  """A failed day exits 1 after every day ran; stderr names the HTTP status."""
  failed = Mock(ok=False, status_code=status, data=None, error="denied")
  code, _cache, client_cls = _run_api(
    tmp_path,
    monkeypatch,
    [failed, _ok(2)],
    ["--api-key", "k", "2024-01-01", "2024-01-02"],
  )
  assert code == 1
  assert client_cls.return_value.post_text.call_count == 2
  captured = capsys.readouterr()
  assert f"2024-01-01: ingest failed: HTTP {status}" in captured.err
  assert "2024-01-02: ingested 2 new job(s)" in captured.out


def test_sacct_gen_exits_1_when_sacct_fails(tmp_path, monkeypatch, capsys):
  """A failed sacct run is a failed day too; the other days still run."""

  def sacct(d, sacct):
    day = d.strftime("%Y-%m-%d")
    return day, None if day == "2024-01-01" else _ROWS

  code, _cache, client_cls = _run_api(
    tmp_path,
    monkeypatch,
    [_ok()],
    ["--api-key", "k", "2024-01-01", "2024-01-02"],
    sacct=sacct,
  )
  assert code == 1
  assert client_cls.return_value.post_text.call_count == 1
  assert "sacct failed for 2024-01-01" in capsys.readouterr().err


def test_sacct_gen_exits_0_when_every_day_succeeds(tmp_path, monkeypatch):
  code, _cache, _cls = _run_api(
    tmp_path,
    monkeypatch,
    [_ok(), _ok()],
    ["--api-key", "k", "2024-01-01", "2024-01-02"],
  )
  assert code == 0
