"""Tests for jobstats_cli helpers and main() exit codes."""

from unittest.mock import MagicMock, patch

import pytest

from hpcperfstats_tools import api_key_cache
from hpcperfstats_tools.jobstats_cli import (
  _bar,
  _compute_metrics,
  _format_timedelta,
  main,
  print_jobstats,
)


def test_format_timedelta_none_and_negative():
  assert _format_timedelta(None) == "N/A"
  assert _format_timedelta(-5) == "00:00:00"


def test_bar_clamps_percentage():
  s = _bar(150.0)
  assert "100" in s
  assert _bar(None).strip().startswith("[no data]")


def test_compute_metrics_cpu_util():
  job = {"ncores": 4}
  metrics_list = [{"metric": "avg_cpuusage", "value": 2.0}]
  m = _compute_metrics(job, metrics_list)
  assert m["cpu_util_pct"] == pytest.approx(50.0)


def test_main_returns_1_without_api_key(monkeypatch, capsys):
  monkeypatch.delenv("HPCPERFSTATS_TOOLS_INI", raising=False)
  with (
    patch.object(api_key_cache, "load_cached_api_key", return_value=None),
    patch(
      "hpcperfstats_tools.jobstats_cli.api_key_help_url",
      return_value="http://x/api-key/",
    ),
  ):
    code = main(["--api-url", "http://localhost:8000/api/", "12345"])
  assert code == 1
  err = capsys.readouterr().err
  assert "No API key" in err


def test_print_jobstats_auth_failure_prints_display_cache_path(capsys):
  """401 help prints a fixed cache path and never the supplied key."""
  from hpcperfstats_tools.jobstats_cli import _get_json

  client = MagicMock()
  client.api_key = "bad-key"
  client.get_json.return_value = MagicMock(
    status_code=401, ok=False, data=None, error="unauthorized"
  )
  with patch(
    "hpcperfstats_tools.jobstats_cli.api_key_help_url",
    return_value="http://x/api-key/",
  ):
    data, code = _get_json(client, "http://localhost:8000/api/", "jobs/1/")
  assert data is None
  assert code == 401
  out = capsys.readouterr().out
  assert "The key will be cached in ~/.hpcperfstats-api." in out
  assert "cached in" in out.lower()
  # Must not print the Path object representation of home/.hpcperfstats-api
  assert "PosixPath" not in out
  assert "WindowsPath" not in out
  # Auth-failure help must not echo the supplied API key (CodeQL #23).
  assert "bad-key" not in out


@pytest.mark.parametrize("status", [401, 403])
def test_main_does_not_cache_api_key_rejected_by_server(
  tmp_path, capsys, status
):
  """A key the API rejects is never written to the cache or echoed."""
  cache = tmp_path / "keys"
  client = MagicMock()
  client.get_json.return_value = MagicMock(
    status_code=status, ok=False, data=None, error="denied"
  )
  with (
    patch.object(api_key_cache, "API_KEY_CACHE", cache),
    patch("hpcperfstats_tools.jobstats_cli.ApiClient", return_value=client),
  ):
    code = main(
      ["--api-url", "http://localhost:8000/api/", "--api-key", "bad-key", "9"]
    )
  assert code == 1
  assert not cache.exists()
  captured = capsys.readouterr()
  assert "bad-key" not in captured.out + captured.err


def test_main_caches_api_key_after_successful_request(tmp_path):
  """A key the API accepts is cached under its base URL."""
  cache = tmp_path / "keys"
  with (
    patch.object(api_key_cache, "API_KEY_CACHE", cache),
    patch(
      "hpcperfstats_tools.jobstats_cli.ApiClient",
      return_value=_job_detail_ok_client(),
    ),
  ):
    code = main(
      ["--api-url", "http://localhost:8000/api/", "--api-key", "good-key", "9"]
    )
  assert code == 0
  assert cache.read_text(encoding="utf-8") == (
    "http://localhost:8000/api good-key\n"
  )


def _job_detail_ok_client(metrics_list=None) -> MagicMock:
  """
  Build an ApiClient stand-in answering job detail then home with 200.

  Args:
    metrics_list (list | None): Job detail ``metrics_list`` (default: one
      ``avg_cpuusage`` row).

  Returns:
    MagicMock: Client whose get_json yields the two successful results.
  """
  detail = {
    "job_data": {
      "jid": "9",
      "username": "u",
      "account": "a",
      "state": "COMPLETED",
      "nhosts": 1,
      "ncores": 4,
      "runtime": 3600.0,
      "timelimit": 7200.0,
    },
    "metrics_list": metrics_list
    or [{"metric": "avg_cpuusage", "value": 2.0, "units": ""}],
  }
  client = MagicMock()
  client.get_json.side_effect = [
    MagicMock(status_code=200, ok=True, data=detail, error=None),
    MagicMock(
      status_code=200, ok=True, data={"machine_name": "test"}, error=None
    ),
  ]
  return client


def test_print_jobstats_returns_0(tmp_path, capsys):
  with (
    patch.object(api_key_cache, "API_KEY_CACHE", tmp_path / "keys"),
    patch(
      "hpcperfstats_tools.jobstats_cli.ApiClient",
      return_value=_job_detail_ok_client(),
    ),
  ):
    code = print_jobstats("9", "http://localhost:8000/api/", True, "key")
  assert code == 0
  out = capsys.readouterr().out
  assert "9" in out
  assert "Slurm Job Statistics" in out


def _gpu_metrics(util=240.0, count=4.0, with_avg_gpuutil=False):
  """Job detail ``metrics_list`` GPU rows as the API sends them.

  The API hides ``avg_gpuutil`` when it equals ``detail_gpu_util_mean``,
  which it always does (both are the per-GPU means summed over the job).
  """
  rows = [
    {"metric": "detail_gpu_util_mean", "value": util, "units": "%"},
    {"metric": "detail_gpu_count", "value": count, "units": ""},
    {"metric": "avg_ethbw", "value": 1.5, "units": "MB/s"},
  ]
  if with_avg_gpuutil:
    rows.append({"metric": "avg_gpuutil", "value": util, "units": "%"})
  return rows


def test_gpu_util_is_per_gpu():
  """240 % summed over 4 GPUs is 60 % per GPU, not a 100 % bar."""
  for with_avg in (False, True):
    m = _compute_metrics({}, _gpu_metrics(with_avg_gpuutil=with_avg))
    assert m["gpu_util_pct"] == pytest.approx(60.0)


def test_gpu_util_without_avg_gpuutil_row():
  """The API's list has no avg_gpuutil row: the GPU line still has a value."""
  m = _compute_metrics({}, _gpu_metrics(util=50.0, count=2.0))
  assert m["gpu_util_pct"] == pytest.approx(25.0)
  legacy = [
    {"metric": "avg_gpuutil", "value": 80.0, "units": "%"},
    {"metric": "detail_gpu_count", "value": 2.0, "units": ""},
  ]
  assert _compute_metrics({}, legacy)["gpu_util_pct"] == pytest.approx(40.0)


@pytest.mark.parametrize("count", [None, 0.0, -1.0, "x"])
def test_gpu_util_no_count_is_no_data(count):
  """No usable GPU count is no data; an idle job with a count shows 0 %."""
  rows = _gpu_metrics(util=120.0, count=count)
  assert _compute_metrics({}, rows)["gpu_util_pct"] is None
  idle = _compute_metrics({}, _gpu_metrics(util=0.0, count=4.0))
  assert idle["gpu_util_pct"] == 0.0
  assert _compute_metrics({}, [])["gpu_util_pct"] is None


def test_selected_metrics_leave_out_gpu_sum_and_count(tmp_path, capsys):
  """Selected Metrics prints neither the GPU sum nor the GPU count."""
  client = _job_detail_ok_client(_gpu_metrics())
  with (
    patch.object(api_key_cache, "API_KEY_CACHE", tmp_path / "keys"),
    patch("hpcperfstats_tools.jobstats_cli.ApiClient", return_value=client),
  ):
    assert print_jobstats("9", "http://localhost:8000/api/", True, "k") == 0
  out = capsys.readouterr().out
  assert "Selected Metrics" in out and "avg_ethbw" in out
  assert "detail_gpu_util_mean" not in out
  assert "detail_gpu_count" not in out
  assert " 60%]" in out


_URL = "http://localhost:8000/api/"


def _run_main(monkeypatch, tmp_path, argv, client, stdin=None):
  """
  Run jobstats ``main`` with a stand-in client and key cache.

  Args:
    monkeypatch (pytest.MonkeyPatch): Fixture used to swap ``sys.stdin``.
    tmp_path (Path): Directory holding the stand-in key cache.
    argv (list[str]): CLI arguments after ``--api-url``.
    client (MagicMock): ApiClient stand-in.
    stdin (str | None): Text on stdin, when given.

  Returns:
    tuple[int, Path, MagicMock]: Exit code, cache path, ApiClient class mock.
  """
  import io

  cache = tmp_path / "keys"
  if stdin is not None:
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
  with (
    patch.object(api_key_cache, "API_KEY_CACHE", cache),
    patch(
      "hpcperfstats_tools.jobstats_cli.ApiClient", return_value=client
    ) as client_cls,
  ):
    code = main(["--api-url", _URL, *argv])
  return code, cache, client_cls


def test_api_key_stdin_used_and_never_cached(monkeypatch, tmp_path, capsys):
  """A key read from stdin is sent and never written to the key cache."""
  code, cache, client_cls = _run_main(
    monkeypatch,
    tmp_path,
    ["--api-key-stdin", "9"],
    _job_detail_ok_client(),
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
    (["--api-key-stdin", "--api-key", "k", "9"], "stdin-key\n"),
    (["--api-key-stdin", "9"], ""),
    (["--api-key-stdin", "9"], "   \n"),
  ],
)
def test_api_key_stdin_conflicts_and_empty(
  monkeypatch, tmp_path, capsys, argv, stdin
):
  """--api-key with --api-key-stdin, or an empty stdin, is a usage error."""
  client = MagicMock()
  with pytest.raises(SystemExit) as exc:
    _run_main(monkeypatch, tmp_path, argv, client, stdin=stdin)
  assert exc.value.code == 2
  err = capsys.readouterr().err
  assert "--api-key-stdin" in err
  assert "unrecognized arguments" not in err
  client.get_json.assert_not_called()


@pytest.mark.parametrize(
  ("status", "code", "lines", "absent"),
  [
    (401, 1, ["Authentication", "Machine API keys page"], "No job found"),
    (403, 1, ["Authentication", "Machine API keys page"], "No job found"),
    (404, 1, ["No job found with id 9"], "Authentication"),
    (500, 1, ["API request failed (500)"], "No job found"),
  ],
)
def test_jobstats_exit_codes(
  monkeypatch, tmp_path, capsys, status, code, lines, absent
):
  """Failures exit non-zero with one accurate message; success exits 0."""
  client = MagicMock()
  client.get_json.return_value = MagicMock(
    status_code=status, ok=False, data=None, error="err"
  )
  got, _cache, _cls = _run_main(
    monkeypatch, tmp_path, ["--api-key", "k", "9"], client
  )
  out = capsys.readouterr().out
  assert got == code
  for line in lines:
    assert line in out
  assert absent not in out
  ok, _cache, _cls = _run_main(
    monkeypatch, tmp_path, ["--api-key", "k", "9"], _job_detail_ok_client()
  )
  assert ok == 0
