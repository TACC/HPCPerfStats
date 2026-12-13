"""Deploy smoke part ``tools``: the TOOLS-* checks and the part selection.

Each check runs against recorded CLI results through an injected runner
(no subprocess, no network) and must pass on the good result and fail on
its failing case. The good jobstats output is produced by the real
``hpcperfstats_tools.jobstats_cli`` against a faked API answer, and the
file-mode check runs the real ``hpcperfstats-sacct-gen`` module on the
stub ``sacct``, so the graders follow what the CLIs print.

Attributes:
  KEY (str): Non-staff test key of the fake run.
  CPU_DETAIL (dict): Job detail of the sampled with-metrics job (50 %).
  GPU_DETAIL (dict): Job detail of the sampled GPU job (240 / 4 GPUs).
"""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
from collections.abc import Callable
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

import pytest

from hpcperfstats.tests.site_smoke_import import install_fake_stack, make_ctx

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke import cli, registry
from site_smoke.checks import tools
from site_smoke.checks.auth import BAD_KEY
from site_smoke.client import SmokeResponse
from site_smoke.config import Secrets
from site_smoke.finding import Finding
from site_smoke.report import PART_REPORTS, TOOLS_DOC_ANCHOR
from site_smoke.samples import JobSample, Samples
# isort: on

KEY = "n0nstaff" * 8
CPU_DETAIL = {
  "job_data": {"jid": "101", "ncores": 4, "username": "u"},
  "metrics_list": [
    {"metric": "avg_cpuusage", "value": 2.0, "units": "cores"},
    {"metric": "avg_ibbw", "value": 1.5, "units": "GB/s"},
  ],
}
GPU_DETAIL = {
  "job_data": {"jid": "202", "ncores": 8, "username": "u"},
  "metrics_list": [
    {"metric": "avg_cpuusage", "value": 2.0, "units": "cores"},
    {"metric": "detail_gpu_util_mean", "value": 240.0, "units": "%"},
    {"metric": "detail_gpu_count", "value": 4, "units": "GPUs"},
    {"metric": "avg_ibbw", "value": 1.5, "units": "GB/s"},
  ],
}


def _job(jid: str, kind: str) -> JobSample:
  return JobSample(jid, "2026-12-11", kind, "u", "a", "q", [], [])


def _ctx(tmp_path: Path, **overrides: Any) -> Any:
  ctx = make_ctx(
    tmp_path,
    secrets=Secrets(test_key=KEY),
    profile="non-staff",
    non_interactive=True,
    **overrides,
  )
  ctx.samples = Samples(
    seed=7,
    days=["2026-12-11"],
    random_days=[],
    month=None,
    year=None,
    jobs=[_job("101", "with-metrics"), _job("202", "gpu")],
    users=["u"],
    accounts=["a"],
    queues=["q"],
  )
  ctx.session_identity = {"nonstaff": {"username": "smoke-user"}}
  ctx.truth = FakeTruth({"with-metrics": ["101"], "gpu": ["202"]})
  return ctx


class FakeTruth:
  """``TruthDB.visible_metrics_jobs`` stand-in; records each lookup."""

  def __init__(self, by_kind: dict[str, list[str]]) -> None:
    self.by_kind = by_kind
    self.calls: list[tuple[str, bool]] = []

  def visible_metrics_jobs(
    self, username: str, since: Any, gpu_types: Any, limit: int
  ) -> list[str]:
    self.calls.append((username, gpu_types is not None))
    kind = "gpu" if gpu_types is not None else "with-metrics"
    return self.by_kind.get(kind, [])[:limit]


Reply = Callable[[list[str], str], tuple[int, str, str]]


class FakeRunner:
  """Answer each CLI run from a reply per script name; record every call."""

  def __init__(self, replies: dict[str, Reply]) -> None:
    self.replies = replies
    self.calls: list[tuple[list[str], str, dict[str, str]]] = []

  def __call__(
    self, argv: list[str], stdin: str, env: dict[str, str], timeout: int
  ) -> tools.CliResult:
    self.calls.append((list(argv), stdin, dict(env)))
    reply = self.replies.get(Path(argv[0]).name, lambda a, s: (0, "", ""))
    code, out, err = reply(argv, stdin)
    return tools.CliResult(list(argv), code, out, err, sorted(env))


def _session(ctx: Any, tmp_path: Path, runner: FakeRunner) -> Any:
  sess = tools.open_session(ctx, root=tmp_path / "tools")
  sess.runner = runner
  sess.installed = True
  return sess


def _fixed(code: int, out: str = "", err: str = "") -> Reply:
  return lambda argv, stdin: (code, out, err)


def _api(
  monkeypatch: pytest.MonkeyPatch, details: dict[str, tuple[int, dict]]
) -> list[str]:
  """Fake the harness's non-staff job detail reads; return the paths read."""
  seen: list[str] = []

  def request_as(ctx: Any, role: str, method: str, path: str, **kw: Any):
    seen.append(path)
    jid = path.rstrip("/").rsplit("/", 1)[-1]
    status, body = details.get(jid, (404, {"error": "Job not found"}))
    return SmokeResponse(
      status, {}, json.dumps(body), path, 1.0, None, False, None
    )

  monkeypatch.setattr(tools.auth, "request_as", request_as)
  return seen


def _real_jobstats(
  monkeypatch: pytest.MonkeyPatch, jid: str, detail: dict
) -> str:
  """Print the real jobstats summary for ``detail`` (no network)."""
  from hpcperfstats_tools import jobstats_cli
  from hpcperfstats_tools.api_client import ApiClient, ApiResult

  def get_json(self: Any, path: str) -> ApiResult:
    if path.startswith("jobs/"):
      return ApiResult(True, 200, detail)
    return ApiResult(True, 200, {"machine_name": "m"})

  monkeypatch.setattr(ApiClient, "get_json", get_json)
  out = io.StringIO()
  with redirect_stdout(out):
    code = jobstats_cli.print_jobstats(
      jid, "https://x/api/", True, KEY, cache_key=False
    )
  assert code == 0
  return out.getvalue()


def _one(findings: Any) -> Finding:
  (finding,) = list(findings)
  return finding


# TOOLS-INSTALL


def _source(tmp_path: Path) -> Path:
  src = tmp_path / "src"
  (src / "hpcperfstats_tools").mkdir(parents=True)
  (src / "pyproject.toml").write_text("[project]\nname = 'x'\n")
  (src / "build" / "lib").mkdir(parents=True)
  (src / "x.egg-info").mkdir()
  return src


def test_install_passes_when_pip_and_both_entry_points_start(tmp_path):
  ctx = _ctx(tmp_path)
  runner = FakeRunner({})
  sess = tools.open_session(ctx, root=tmp_path / "tools")
  sess.runner, sess.source = runner, _source(tmp_path)
  finding = _one(tools.tools_install(ctx))
  assert finding.severity == "info", finding.message
  assert sess.installed
  pip_argv = runner.calls[0][0]
  assert pip_argv[1:9] == [
    "-m",
    "pip",
    "install",
    "--no-deps",
    "--no-index",
    "--no-build-isolation",
    "--no-cache-dir",
    "--target",
  ]
  copy = Path(pip_argv[-1])
  assert (copy / "pyproject.toml").is_file()
  assert not (copy / "build").exists()
  assert not (copy / "x.egg-info").exists()
  helps = [call[0] for call in runner.calls[1:]]
  assert helps == [
    [sess.script(tools.JOBSTATS), "--help"],
    [sess.script(tools.SACCT_GEN), "--help"],
  ]


def test_failed_install_fails_and_every_other_tools_check_is_na(tmp_path):
  ctx = _ctx(tmp_path)
  pip = Path(sys.executable).name
  runner = FakeRunner({pip: _fixed(1, "", "ERROR: no setuptools")})
  sess = tools.open_session(ctx, root=tmp_path / "tools")
  sess.runner, sess.source = runner, _source(tmp_path)
  finding = _one(tools.tools_install(ctx))
  assert finding.severity == "fail"
  assert "pip install exited 1" in finding.message
  assert "no setuptools" in finding.message
  later = _one(tools.tools_jobstats_unknown_job(ctx))
  assert later.severity == "n/a"
  assert "no setuptools" in later.message
  assert len(runner.calls) == 1


def test_install_fails_when_an_entry_point_does_not_start(tmp_path):
  ctx = _ctx(tmp_path)
  boom = "Traceback (most recent call last):\nImportError: x\n"
  runner = FakeRunner({tools.SACCT_GEN: _fixed(1, "", boom)})
  sess = tools.open_session(ctx, root=tmp_path / "tools")
  sess.runner, sess.source = runner, _source(tmp_path)
  finding = _one(tools.tools_install(ctx))
  assert finding.severity == "fail"
  assert "hpcperfstats-sacct-gen --help exited 1" in finding.message
  assert "traceback" in finding.message


@pytest.mark.skipif(
  importlib.util.find_spec("setuptools") is None,
  reason="pip --no-build-isolation needs setuptools (the web image has it)",
)
def test_real_install_of_the_checkout_tools_starts_both_clis(tmp_path):
  ctx = _ctx(tmp_path)
  sess = tools.open_session(ctx, root=tmp_path / "tools")
  sess.source = Path(__file__).resolve().parents[2] / "hpcperfstats-tools"
  assert tools.install(sess) == []


# TOOLS-JOBSTATS-CPU-JOB / -GPU-JOB


def _jobstats_ctx(tmp_path, monkeypatch, out_by_jid: dict[str, str], **kw):
  ctx = _ctx(tmp_path, **kw)
  _api(monkeypatch, {"101": (200, CPU_DETAIL), "202": (200, GPU_DETAIL)})

  def reply(argv: list[str], stdin: str) -> tuple[int, str, str]:
    return 0, out_by_jid[argv[-1]], ""

  runner = FakeRunner({tools.JOBSTATS: reply})
  _session(ctx, tmp_path, runner)
  return ctx, runner


def test_cpu_job_passes_on_the_real_cli_output(tmp_path, monkeypatch):
  good = _real_jobstats(monkeypatch, "101", CPU_DETAIL)
  assert "CPU utilization" in good and " 50%]" in good
  ctx, runner = _jobstats_ctx(tmp_path, monkeypatch, {"101": good})
  finding = _one(tools.tools_jobstats_cpu_job(ctx))
  assert finding.severity == "info", finding.message
  argv, stdin, _ = runner.calls[0]
  assert argv[1:] == ["--api-key-stdin", "101"]
  assert Path(argv[0]).name == tools.JOBSTATS
  assert stdin == f"{KEY}\n"


@pytest.mark.parametrize(
  ("edit", "problem"),
  [
    (lambda out: out.replace(" 50%]", " 75%]"), "CPU utilization shows 75%"),
    (
      lambda out: out.replace("Job ID: 101", "Job ID: 999"),
      "job id 101 not printed",
    ),
    (
      lambda out: out + "Traceback (most recent call last):\n",
      "printed a Python traceback",
    ),
  ],
)
def test_cpu_job_fails_when_the_output_is_off(
  tmp_path, monkeypatch, edit, problem
):
  good = _real_jobstats(monkeypatch, "101", CPU_DETAIL)
  ctx, _ = _jobstats_ctx(tmp_path, monkeypatch, {"101": edit(good)})
  finding = _one(tools.tools_jobstats_cpu_job(ctx))
  assert finding.severity == "fail"
  assert problem in finding.message
  assert finding.suspect_files == [tools.SUSPECT_JOBSTATS]
  assert finding.body_excerpt and KEY not in finding.body_excerpt


def test_cpu_job_fails_on_a_non_zero_exit(tmp_path, monkeypatch):
  ctx = _ctx(tmp_path)
  _api(monkeypatch, {"101": (200, CPU_DETAIL)})
  _session(ctx, tmp_path, FakeRunner({tools.JOBSTATS: _fixed(1, "x", "")}))
  finding = _one(tools.tools_jobstats_cpu_job(ctx))
  assert finding.severity == "fail"
  assert "jobstats exited 1, expected 0" in finding.message


def test_gpu_job_passes_on_the_real_cli_output(tmp_path, monkeypatch):
  good = _real_jobstats(monkeypatch, "202", GPU_DETAIL)
  ctx, _ = _jobstats_ctx(tmp_path, monkeypatch, {"202": good})
  finding = _one(tools.tools_jobstats_gpu_job(ctx))
  assert finding.severity == "info", finding.message


@pytest.mark.parametrize(
  ("edit", "problem"),
  [
    (
      lambda out: out.replace(" 60%]", "100%]"),
      "GPU utilization shows 100%, API value 60.0%",
    ),
    (
      lambda out: out.replace(
        "  avg_ibbw", "  detail_gpu_util_mean 240.0 %\n  avg_ibbw"
      ),
      "Selected Metrics shows detail_gpu_util_mean",
    ),
  ],
)
def test_gpu_job_fails_on_the_sum_line_or_the_sum_in_selected_metrics(
  tmp_path, monkeypatch, edit, problem
):
  good = _real_jobstats(monkeypatch, "202", GPU_DETAIL)
  bad = edit(good)
  assert bad != good
  ctx, _ = _jobstats_ctx(tmp_path, monkeypatch, {"202": bad})
  finding = _one(tools.tools_jobstats_gpu_job(ctx))
  assert finding.severity == "fail"
  assert problem in finding.message


def test_gpu_job_is_na_when_the_identity_has_no_gpu_job(tmp_path, monkeypatch):
  ctx, runner = _jobstats_ctx(tmp_path, monkeypatch, {})
  ctx.truth = FakeTruth({"with-metrics": ["101"]})
  finding = _one(tools.tools_jobstats_gpu_job(ctx))
  assert finding.severity == "n/a"
  assert "'smoke-user' has no gpu job" in finding.message
  assert ctx.truth.calls == [("smoke-user", True)]
  assert runner.calls == []


@pytest.mark.parametrize(
  ("identity", "truth", "reason"),
  [
    ({}, FakeTruth({"with-metrics": ["101"]}), "has no username"),
    ({"nonstaff": {"username": "u"}}, None, "DB truth not open"),
  ],
)
def test_job_check_is_na_without_username_or_truth(
  tmp_path, monkeypatch, identity, truth, reason
):
  ctx, runner = _jobstats_ctx(tmp_path, monkeypatch, {})
  ctx.session_identity, ctx.truth = identity, truth
  finding = _one(tools.tools_jobstats_cpu_job(ctx))
  assert finding.severity == "n/a"
  assert reason in finding.message
  assert runner.calls == []


def test_job_check_picks_visible_jobs_not_the_sampler(tmp_path, monkeypatch):
  """The sampled job 101 is another user's; truth's 303 is the identity's."""
  ctx = _ctx(tmp_path)
  ctx.truth = FakeTruth({"with-metrics": ["303"]})
  seen = _api(monkeypatch, {"303": (200, {**CPU_DETAIL})})
  runner = FakeRunner({tools.JOBSTATS: lambda a, s: (0, "", "")})
  _session(ctx, tmp_path, runner)
  _one(tools.tools_jobstats_cpu_job(ctx))
  assert seen == ["/api/jobs/303/"]
  assert runner.calls[0][0][-1] == "303"


def test_job_check_warns_when_truth_and_api_disagree(tmp_path, monkeypatch):
  ctx = _ctx(tmp_path)
  seen = _api(monkeypatch, {"101": (403, {"error": "Not allowed"})})
  runner = FakeRunner({})
  _session(ctx, tmp_path, runner)
  finding = _one(tools.tools_jobstats_cpu_job(ctx))
  assert finding.severity == "warn"
  assert "101: HTTP 403" in finding.message
  assert seen == ["/api/jobs/101/"]
  assert runner.calls == []


@pytest.mark.parametrize(
  ("stdout", "expected", "problems"),
  [
    ("  CPU utilization   [|   0%]", 0.0, []),
    ("  CPU utilization   [|||| 100%]", 250.0, []),
    ("  CPU utilization   [no data]", None, []),
    ("  CPU utilization   [no data]", 12.0, ["shows no data"]),
    ("  CPU utilization   [|  12%]", None, ["API no data"]),
    ("  CPU utilization   [|  12%]", 12.4, []),
    ("  CPU utilization   [|  13%]", 12.4, ["shows 13%"]),
    ("", 12.0, ["no CPU utilization line"]),
  ],
)
def test_pct_problems_clamps_and_rounds_like_the_bar(
  stdout, expected, problems
):
  got = tools.pct_problems(stdout, "CPU utilization", expected)
  assert len(got) == len(problems)
  for text, want in zip(got, problems, strict=True):
    assert want in text


def test_expected_gpu_pct_needs_a_positive_count():
  rows = [{"metric": "detail_gpu_util_mean", "value": 0.0}]
  assert tools.expected_gpu_pct({"metrics_list": rows}) is None
  for count, want in ((0, None), (-1, None), (2, 0.0)):
    detail = {
      "metrics_list": [*rows, {"metric": "detail_gpu_count", "value": count}]
    }
    assert tools.expected_gpu_pct(detail) == want


# TOOLS-JOBSTATS-UNKNOWN-JOB / -BAD-KEY

_NO_JOB = "No job found with id 0\n"
_AUTH = (
  "Authentication with the HPCPerfStats API failed (401).\n"
  "Obtain an API key from the Machine API keys page on your HPCPerfStats "
  "site, then run this command again with --api-key or --api-key-stdin.\n"
)


@pytest.mark.parametrize(
  ("reply", "severity", "problem"),
  [
    (_fixed(1, _NO_JOB), "info", None),
    (_fixed(0, _NO_JOB), "fail", "exited 0, expected non-zero"),
    (_fixed(1, ""), "fail", "printed 0 times"),
    (_fixed(1, _NO_JOB + _NO_JOB), "fail", "printed 2 times"),
    (
      _fixed(1, _NO_JOB, "Traceback (most recent call last):\n"),
      "fail",
      "traceback",
    ),
    (_fixed(-1, "", "timed out after 120s"), "fail", "did not finish"),
  ],
)
def test_unknown_job(tmp_path, reply, severity, problem):
  ctx = _ctx(tmp_path)
  runner = FakeRunner({tools.JOBSTATS: reply})
  _session(ctx, tmp_path, runner)
  finding = _one(tools.tools_jobstats_unknown_job(ctx))
  assert finding.severity == severity, finding.message
  if problem:
    assert problem in finding.message
  argv, stdin, _ = runner.calls[0]
  assert argv[1:] == ["--api-key-stdin", tools.UNKNOWN_JID]
  assert stdin == f"{KEY}\n"


@pytest.mark.parametrize(
  ("reply", "severity", "problem"),
  [
    (_fixed(1, _AUTH), "info", None),
    (_fixed(0, _AUTH), "fail", "exited 0"),
    (_fixed(1, "API request failed (500)\n"), "fail", "keys page pointer"),
    (_fixed(1, _AUTH + _NO_JOB), "fail", "'No job found' after"),
  ],
)
def test_bad_key(tmp_path, reply, severity, problem):
  ctx = _ctx(tmp_path)
  runner = FakeRunner({tools.JOBSTATS: reply})
  _session(ctx, tmp_path, runner)
  finding = _one(tools.tools_jobstats_bad_key(ctx))
  assert finding.severity == severity, finding.message
  if problem:
    assert problem in finding.message
  argv, stdin, _ = runner.calls[0]
  assert stdin == f"{BAD_KEY}\n"
  assert BAD_KEY not in " ".join(argv)


# TOOLS-SACCT-GEN-NONSTAFF / -BAD-KEY


def _ingest_err(status: int) -> str:
  return f"2026-12-11: ingest failed: HTTP {status}: refused\n"


@pytest.mark.parametrize(
  ("check_fn", "status", "key"),
  [
    (tools.tools_sacct_gen_nonstaff, 403, KEY),
    (tools.tools_sacct_gen_bad_key, 401, BAD_KEY),
  ],
)
@pytest.mark.parametrize(
  ("code", "err_status", "severity"),
  [
    (1, None, "info"),
    (0, None, "fail"),
    (1, 500, "fail"),
    (1, 429, "warn"),
  ],
)
def test_sacct_gen_refused_paths(
  tmp_path, check_fn, status, key, code, err_status, severity
):
  ctx = _ctx(tmp_path)
  err = _ingest_err(err_status or status)
  runner = FakeRunner({tools.SACCT_GEN: _fixed(code, "", err)})
  sess = _session(ctx, tmp_path, runner)
  finding = _one(check_fn(ctx))
  assert finding.severity == severity, finding.message
  if severity == "warn":
    assert "throttle" in finding.message
  if err_status == 500:
    assert f"does not name HTTP {status}" in finding.message
  argv, stdin, _ = runner.calls[0]
  assert argv[1:4] == ["--api-key-stdin", "--sacct", str(sess.root / "sacct")]
  assert stdin == f"{key}\n"
  assert len(runner.calls) == 1


# TOOLS-SACCT-GEN-FILE


def _write_day(content: str | None) -> Reply:
  def reply(argv: list[str], stdin: str) -> tuple[int, str, str]:
    out_dir = Path(argv[argv.index("-f") + 1])
    if content is not None:
      (out_dir / f"{argv[-1]}.txt").write_text(content)
    return 0, f"{argv[-1]}: wrote x\n", ""

  return reply


@pytest.mark.parametrize(
  ("content", "severity", "problem"),
  [
    (tools.STUB_SACCT_OUTPUT, "info", None),
    (tools.STUB_SACCT_OUTPUT + "extra\n", "fail", "differs from the stub"),
    (None, "fail", "not written"),
  ],
)
def test_sacct_gen_file(tmp_path, content, severity, problem):
  ctx = _ctx(tmp_path)
  runner = FakeRunner({tools.SACCT_GEN: _write_day(content)})
  _session(ctx, tmp_path, runner)
  finding = _one(tools.tools_sacct_gen_file(ctx))
  assert finding.severity == severity, finding.message
  if problem:
    assert problem in finding.message
  argv, stdin, _ = runner.calls[0]
  assert "--api-key-stdin" not in argv and stdin == ""


def test_sacct_gen_file_passes_with_the_real_cli_and_stub(tmp_path):
  """Real sacct-gen module on the real stub script: byte-equal file."""
  ctx = _ctx(tmp_path)

  def real(argv: list[str], stdin: str, env: dict, timeout: int):
    cmd = [sys.executable, "-m", "hpcperfstats_tools.sacct_gen", *argv[1:]]
    done = subprocess.run(
      cmd, input=stdin, capture_output=True, text=True, timeout=timeout
    )
    return tools.CliResult(argv, done.returncode, done.stdout, done.stderr)

  sess = tools.open_session(ctx, root=tmp_path / "tools")
  sess.runner, sess.installed = real, True
  finding = _one(tools.tools_sacct_gen_file(ctx))
  assert finding.severity == "info", (finding.message, finding.body_excerpt)


# TOOLS-NO-KEY-CACHE and key exposure


def test_no_key_cache_passes_then_fails_on_a_cache_file(tmp_path):
  ctx = _ctx(tmp_path)
  sess = _session(ctx, tmp_path, FakeRunner({}))
  tools.run_tool(ctx, sess, tools.JOBSTATS, ["1"], key=KEY)
  assert _one(tools.tools_no_key_cache(ctx)).severity == "info"
  (sess.home / tools.KEY_CACHE_NAME).write_text("{}")
  finding = _one(tools.tools_no_key_cache(ctx))
  assert finding.severity == "fail"
  assert ".hpcperfstats-api written" in finding.message


def test_no_key_cache_fails_when_a_key_reached_argv(tmp_path):
  ctx = _ctx(tmp_path)
  sess = _session(ctx, tmp_path, FakeRunner({}))
  sess.runs.append(tools.CliResult(["x", "--api-key", KEY], 0, "", ""))
  finding = _one(tools.tools_no_key_cache(ctx))
  assert finding.severity == "fail"
  assert "key in argv" in finding.message


def test_the_part_never_puts_a_key_in_argv_or_env(tmp_path, monkeypatch):
  """Run every tools check; keys go only to stdin."""
  ctx = _ctx(tmp_path, ca_file="/srv/site_smoke_reports/x/ca-file.pem")
  _api(monkeypatch, {"101": (200, CPU_DETAIL), "202": (200, GPU_DETAIL)})
  runner = FakeRunner({})
  sess = tools.open_session(ctx, root=tmp_path / "tools")
  sess.runner, sess.source = runner, _source(tmp_path)
  checks = cli.part_checks(registry.load_all_checks(), "tools")
  registry.run_checks(ctx, checks)
  cli_calls = [c for c in runner.calls if c[0][0].startswith(str(sess.site))]
  assert len(cli_calls) >= 8
  for argv, _, env in runner.calls:
    for secret in (KEY, BAD_KEY):
      assert not any(secret in arg for arg in argv)
      assert not any(secret in value for value in env.values())
  keyed = [c for c in cli_calls if "--api-key-stdin" in c[0]]
  assert {stdin for _, stdin, _ in keyed} == {f"{KEY}\n", f"{BAD_KEY}\n"}
  for _, _, env in cli_calls:
    if "HPCPERFSTATS_TOOLS_INI" not in env:
      continue
    assert set(env) == {
      "PATH",
      "HOME",
      "PYTHONPATH",
      "HPCPERFSTATS_TOOLS_INI",
      "REQUESTS_CA_BUNDLE",
    }
    assert env["REQUESTS_CA_BUNDLE"] == ctx.config.ca_file
  ids = {f.id for f in ctx.findings}
  assert set(checks) <= ids


def test_session_ini_names_the_api_root_and_close_removes_it(tmp_path):
  ctx = _ctx(tmp_path)
  root = tmp_path / "tools"
  sess = tools.open_session(ctx, root=root)
  assert tools.open_session(ctx) is sess
  assert (root / "tools.ini").read_text() == (
    "[API]\nbase_url = https://stats.example/api/\n"
  )
  assert list(sess.home.iterdir()) == []
  assert (root / "sacct").stat().st_mode & 0o100
  env = tools.cli_env(ctx, sess)
  assert "REQUESTS_CA_BUNDLE" not in env
  assert env["HPCPERFSTATS_TOOLS_INI"] == str(root / "tools.ini")
  tools.close(ctx)
  assert not root.exists()
  tools.close(ctx)


def test_proxy_fallback_skips_the_cli_checks(tmp_path):
  ctx = _ctx(tmp_path, proxy_ip="10.89.0.5")
  runner = FakeRunner({})
  _session(ctx, tmp_path, runner)
  finding = _one(tools.tools_jobstats_unknown_job(ctx))
  assert finding.severity == "skipped"
  assert "proxy" in finding.message
  assert runner.calls == []


def test_cli_runs_are_charged_to_the_request_cap(tmp_path):
  ctx = _ctx(tmp_path, max_requests=1)
  runner = FakeRunner({tools.JOBSTATS: _fixed(1, _NO_JOB)})
  _session(ctx, tmp_path, runner)
  registry.run_checks(
    ctx,
    {
      k: v
      for k, v in registry.load_all_checks().items()
      if k in ("TOOLS-JOBSTATS-UNKNOWN-JOB", "TOOLS-JOBSTATS-BAD-KEY")
    },
  )
  by_id = {f.id: f.severity for f in ctx.findings}
  assert by_id["TOOLS-JOBSTATS-UNKNOWN-JOB"] == "info"
  assert by_id["TOOLS-JOBSTATS-BAD-KEY"] == "skipped"
  assert len(runner.calls) == 1


def test_run_cli_reports_a_timeout_and_a_missing_program(tmp_path):
  env = {"PATH": "/usr/bin:/bin"}
  slow = tools.run_cli(["sleep", "5"], "", env, 1)
  assert (slow.exit_code, slow.stderr) == (-1, "timed out after 1s")
  gone = tools.run_cli([str(tmp_path / "nope")], "", env, 5)
  assert gone.exit_code == -1 and gone.stderr.startswith("cannot start")


def test_module_docstring_records_the_staff_ingest_as_not_automatable():
  doc = " ".join((tools.__doc__ or "").split())
  assert (
    "Smoke: not automatable - needs write access to production accounting "
    "data" in doc
  )


# Part selection (T20)


def test_part_checks_split_tools_from_everything_else():
  checks = registry.load_all_checks()
  tools_part = cli.part_checks(checks, "tools")
  site_part = cli.part_checks(checks, "site")
  assert tools_part and site_part
  assert {c.layer for c in tools_part.values()} == {"tools"}
  assert "tools" not in {c.layer for c in site_part.values()}
  assert set(tools_part) | set(site_part) == set(checks)
  assert not set(tools_part) & set(site_part)


def _main_part(tmp_path: Path, *extra: str) -> int:
  return cli.main(
    [
      "--base-url",
      "https://stats.example",
      "--report-dir",
      str(tmp_path / "20261130T150000Z"),
      "--seed",
      "1",
      *extra,
    ],
    stdin=io.StringIO(f"TEST_KEY {KEY}\nEND\n"),
    stdout=io.StringIO(),
    stderr=io.StringIO(),
  )


def _register_layers(ran: list[str]) -> None:
  for cid, layer in (
    ("FAKE-TOOLS", "tools"),
    ("FAKE-BROWSER", "browser"),
  ):
    registry.check(
      cid, layer=layer, why_live="edge", registry=registry.REGISTRY
    )(lambda ctx, _cid=cid: ran.append(_cid) or [])


def test_part_tools_runs_only_layer_tools_non_staff_with_its_report(
  tmp_path, monkeypatch
):
  calls = install_fake_stack(monkeypatch)
  ran: list[str] = []
  _register_layers(ran)
  _main_part(tmp_path, "--part", "tools")
  assert ran == ["FAKE-TOOLS"]
  assert calls[:4] == [
    "run_preflight",
    "bootstrap",
    "open_truth",
    "build_samples",
  ]
  doc = json.loads((tmp_path / "20261130T150000Z" / "report.json").read_text())
  ids = {f["id"] for f in doc["findings"]}
  assert "FAKE-TOOLS" in ids and "FAKE-ALL" not in ids
  assert not any(i.startswith("COVERAGE-UNCOVERED") for i in ids)
  assert doc["meta"]["profile"] == "non-staff"
  assert doc["meta"]["report_dir"] == "test_runs/tools_smoke/20261130T150000Z"
  for finding in doc["findings"]:
    assert finding["tags"][0] == f"doc:{TOOLS_DOC_ANCHOR}"


def test_part_site_leaves_layer_tools_out(tmp_path, monkeypatch):
  install_fake_stack(monkeypatch)
  ran: list[str] = []
  _register_layers(ran)
  _main_part(tmp_path, "--profile", "non-staff", "--non-interactive")
  assert ran == ["FAKE-BROWSER"]
  doc = json.loads((tmp_path / "20261130T150000Z" / "report.json").read_text())
  assert doc["meta"]["report_dir"] == "test_runs/site_smoke/20261130T150000Z"
  assert doc["findings"][0]["tags"][0] == f"doc:{PART_REPORTS['site'][1]}"


def test_part_tools_forces_non_interactive_non_staff():
  config = cli.build_config(
    cli.build_parser().parse_args(
      ["--base-url", "https://h", "--report-dir", "/r", "--part", "tools"]
    )
  )
  assert (config.profile, config.non_interactive) == ("non-staff", True)


def test_part_tools_refuses_mint_only(tmp_path):
  with pytest.raises(SystemExit) as exc:
    _main_part(tmp_path, "--part", "tools", "--mint-only")
  assert exc.value.code == 2


def test_tools_part_report_dir_and_anchor():
  assert PART_REPORTS["tools"] == ("test_runs/tools_smoke", TOOLS_DOC_ANCHOR)
  assert TOOLS_DOC_ANCHOR.endswith("#read-the-tools-part-report")


def test_part_end_removes_the_tools_temp_dirs_even_after_a_crash(
  tmp_path, monkeypatch
):
  install_fake_stack(monkeypatch)
  root = tmp_path / "tools-tmp"

  def crash(ctx: Any) -> list:
    tools.open_session(ctx, root=root)
    assert root.is_dir()
    raise KeyboardInterrupt

  registry.check(
    "FAKE-TOOLS-CRASH",
    layer="tools",
    why_live="edge",
    registry=registry.REGISTRY,
  )(crash)
  assert _main_part(tmp_path, "--part", "tools") == 3
  assert not root.exists()
