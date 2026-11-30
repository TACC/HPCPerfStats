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
      side_effect=lambda d: (d.strftime("%Y-%m-%d"), _ROWS),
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
