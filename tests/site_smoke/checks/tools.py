"""Deploy smoke part ``tools``: the hpcperfstats-tools CLIs on the site.

Runs only under ``--part tools`` (layer ``tools``). ``TOOLS-INSTALL``
copies the read-only compose bind of the checkout's ``hpcperfstats-tools/``
(``TOOLS_SOURCE``) to a temp dir, leaving out stale build trees, and
installs it with ``pip install --no-deps --no-index --no-build-isolation
--target``; the other checks run the real console scripts from that
target. Every CLI runs through ``run_cli`` (one subprocess, output
captured, so fd 1 stays the harness protocol channel) with an environment
built here: an empty temp ``HOME``, ``HPCPERFSTATS_TOOLS_INI`` naming a
temp INI that holds only ``[API] base_url``, and ``REQUESTS_CA_BUNDLE``
when the run has a CA file. A key reaches a CLI only on its stdin
(``--api-key-stdin``), never in argv, the environment or a file. The temp
dirs are removed by ``close``, which ``site_smoke.cli`` calls when the
part ends.

The part never writes on the server: sacct-gen's API mode runs only with
keys the ingest route refuses before any write (the non-staff test key and
an invalid key).

Smoke: not automatable - needs write access to production accounting data
(the staff ``hpcperfstats-sacct-gen`` ingest replaces a day's accounting
file and inserts jobs).

Attributes:
  TOOLS_SOURCE (Path): Container path of the read-only tools bind.
  JOBSTATS (str): Console script of the job summary CLI.
  SACCT_GEN (str): Console script of the accounting CLI.
  INSTALL_TIMEOUT_S (int): Wall bound of the pip install.
  CLI_TIMEOUT_S (int): Wall bound of one CLI run.
  COPY_IGNORE (tuple[str, ...]): Patterns the source copy leaves out.
  KEY_CACHE_NAME (str): Key cache file the CLIs write under ``HOME``.
  UNKNOWN_JID (str): Job id Slurm never assigns.
  MAX_JOB_TRIES (int): Visible jobs tried per jobstats check.
  VISIBLE_JOB_LOOKBACK_DAYS (int): How far back the jobstats checks look
    for a job the non-staff identity may read.
  TRACEBACK (str): Marker of an uncaught Python exception.
  KEYS_PAGE_POINTER (str): Text of jobstats' API key help on 401/403.
  STUB_SACCT_OUTPUT (str): What the stub ``sacct`` prints (header and one
    synthetic job line, ``sacct -P`` form).
  SUSPECT_JOBSTATS (str): Checkout path of the jobstats CLI.
  SUSPECT_SACCT_GEN (str): Checkout path of the sacct-gen CLI.
  Runner (type): ``(argv, stdin, env, timeout) -> CliResult`` callable
    shape of ``run_cli``.
  _SESSIONS (WeakKeyDictionary): ``ToolsSession`` per run context.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote
from weakref import WeakKeyDictionary

from site_smoke import auth
from site_smoke.checks.auth import BAD_KEY
from site_smoke.finding import Finding
from site_smoke.registry import check

if TYPE_CHECKING:
  from site_smoke.config import RunContext

TOOLS_SOURCE = Path("/opt/hpcperfstats-tools")
JOBSTATS = "hpcperfstats-jobstats"
SACCT_GEN = "hpcperfstats-sacct-gen"
INSTALL_TIMEOUT_S = 600
CLI_TIMEOUT_S = 120
COPY_IGNORE = ("build", "dist", "*.egg-info", "__pycache__", ".pytest_cache")
KEY_CACHE_NAME = ".hpcperfstats-api"
UNKNOWN_JID = "0"
MAX_JOB_TRIES = 3
VISIBLE_JOB_LOOKBACK_DAYS = 30
TRACEBACK = "Traceback (most recent call last)"
KEYS_PAGE_POINTER = "Machine API keys page"
STUB_SACCT_OUTPUT = (
  "JobID|JobIDRaw|Cluster|Partition|QOS|Account|Group|GID|User|UID|"
  "Submit|Eligible|Start|End|Elapsed|ExitCode|State|NNodes|NCPUS|ReqCPUS|"
  "ReqMem|ReqTRES|AllocTRES|Timelimit|NodeList|JobName\n"
  "1|1|smoke|smoke|normal|smoke|smoke|1|smoke|1|"
  "2000-01-01T00:00:00|2000-01-01T00:00:00|2000-01-01T00:00:00|"
  "2000-01-01T00:01:00|00:01:00|0:0|COMPLETED|1|1|1|"
  "1G|cpu=1|cpu=1|00:10:00|smoke-node|smoke-tools\n"
)
SUSPECT_JOBSTATS = "hpcperfstats-tools/hpcperfstats_tools/jobstats_cli.py"
SUSPECT_SACCT_GEN = "hpcperfstats-tools/hpcperfstats_tools/sacct_gen.py"
_SESSIONS: WeakKeyDictionary[RunContext, ToolsSession] = WeakKeyDictionary()


@dataclass
class CliResult:
  """One finished CLI (or pip) run.

  Attributes:
    argv (list[str]): Command line that ran.
    exit_code (int): Exit status; -1 when the run timed out or could not
      start.
    stdout (str): Captured standard output.
    stderr (str): Captured standard error (or the start/timeout error).
    env_names (list[str]): Names of the environment variables it got.
  """

  argv: list[str]
  exit_code: int
  stdout: str
  stderr: str
  env_names: list[str] = field(default_factory=list)


Runner = Callable[[list[str], str, dict[str, str], int], CliResult]


def run_cli(
  argv: list[str], stdin: str, env: dict[str, str], timeout: int
) -> CliResult:
  """Run one command with captured output and a wall bound.

  Args:
    argv (list[str]): Command line.
    stdin (str): Text written to the command's stdin.
    env (dict[str, str]): Complete environment of the command.
    timeout (int): Seconds before the command is killed.

  Returns:
    CliResult: Exit status and output; exit -1 with the reason in
    ``stderr`` on a timeout or when the command cannot start.

  Examples:
    >>> run_cli(["true"], "", {"PATH": "/usr/bin:/bin"}, 5).exit_code
    0
  """
  try:
    done = subprocess.run(
      argv,
      input=stdin,
      capture_output=True,
      text=True,
      env=env,
      timeout=timeout,
      check=False,
    )
  except subprocess.TimeoutExpired:
    return CliResult(argv, -1, "", f"timed out after {timeout}s", sorted(env))
  except OSError as exc:
    return CliResult(argv, -1, "", f"cannot start: {exc}", sorted(env))
  return CliResult(argv, done.returncode, done.stdout, done.stderr, sorted(env))


@dataclass
class ToolsSession:
  """Temp dirs, install state and CLI runs of one tools part.

  Attributes:
    root (Path): Private temp dir holding everything below.
    source (Path): Tree copied and installed (``TOOLS_SOURCE``).
    runner (Runner): Runs one command (``run_cli``; tests inject records).
    installed (bool): ``TOOLS-INSTALL`` passed.
    install_error (str | None): Why the install failed, when it did.
    runs (list[CliResult]): Every CLI run, in order.
  """

  root: Path
  source: Path = TOOLS_SOURCE
  runner: Runner = run_cli
  installed: bool = False
  install_error: str | None = None
  runs: list[CliResult] = field(default_factory=list)

  @property
  def site(self) -> Path:
    """Return the pip ``--target`` dir.

    Returns:
      Path: ``<root>/site``.

    Examples:
      >>> ToolsSession(Path("/t")).site
      PosixPath('/t/site')
    """
    return self.root / "site"

  @property
  def home(self) -> Path:
    """Return the ``HOME`` every CLI runs with.

    Returns:
      Path: ``<root>/home``.

    Examples:
      >>> ToolsSession(Path("/t")).home
      PosixPath('/t/home')
    """
    return self.root / "home"

  def script(self, name: str) -> str:
    """Return the installed console script path.

    Args:
      name (str): ``JOBSTATS`` or ``SACCT_GEN``.

    Returns:
      str: ``<root>/site/bin/<name>``.

    Examples:
      >>> ToolsSession(Path("/t")).script(JOBSTATS)
      '/t/site/bin/hpcperfstats-jobstats'
    """
    return str(self.site / "bin" / name)


def api_base_url(base_url: str) -> str:
  """Return the REST API root the CLIs take as ``[API] base_url``.

  Args:
    base_url (str): The smoke's ``--base-url`` (site root).

  Returns:
    str: ``<site>/api/``.

  Examples:
    >>> api_base_url("https://stats.example/")
    'https://stats.example/api/'
  """
  return base_url.rstrip("/") + "/api/"


def open_session(ctx: RunContext, root: Path | None = None) -> ToolsSession:
  """Return the run's ``ToolsSession``, creating its temp dirs once.

  Args:
    ctx (RunContext): Run context.
    root (Path | None): Temp dir to use; a new private one when None.

  Returns:
    ToolsSession: Session with ``home`` (empty), ``tools.ini`` and the
    executable stub ``sacct`` in place.

  Examples:
    >>> open_session(ctx).home.is_dir()  # doctest: +SKIP
    True
  """
  sess = _SESSIONS.get(ctx)
  if sess is not None:
    return sess
  sess = ToolsSession(root or Path(tempfile.mkdtemp(prefix="smoke-tools-")))
  sess.home.mkdir(mode=0o700, parents=True, exist_ok=True)
  (sess.root / "sacct-out").mkdir(mode=0o700, exist_ok=True)
  (sess.root / "tools.ini").write_text(
    f"[API]\nbase_url = {api_base_url(ctx.config.base_url)}\n",
    encoding="utf-8",
  )
  stub = sess.root / "sacct"
  stub.write_text(
    "#!/bin/sh\nprintf '%s' '" + STUB_SACCT_OUTPUT + "'\n", encoding="utf-8"
  )
  stub.chmod(0o700)
  _SESSIONS[ctx] = sess
  return sess


def close(ctx: RunContext) -> None:
  """Remove the run's tools temp dirs (idempotent).

  Called by ``site_smoke.cli`` when the tools part ends, pass or fail.

  Args:
    ctx (RunContext): Run context.

  Returns:
    None

  Examples:
    >>> close(ctx)  # doctest: +SKIP
  """
  sess = _SESSIONS.pop(ctx, None)
  if sess is not None:
    shutil.rmtree(sess.root, ignore_errors=True)


def cli_env(ctx: RunContext, sess: ToolsSession) -> dict[str, str]:
  """Build the complete environment of one CLI run (never a key).

  Args:
    ctx (RunContext): Run context (``ca_file``).
    sess (ToolsSession): Session (``home``, ``site``, ``tools.ini``).

  Returns:
    dict[str, str]: ``PATH``, ``HOME``, ``PYTHONPATH``,
    ``HPCPERFSTATS_TOOLS_INI`` and, with a CA file, ``REQUESTS_CA_BUNDLE``.

  Examples:
    >>> sorted(cli_env(ctx, sess))  # doctest: +SKIP
    ['HOME', 'HPCPERFSTATS_TOOLS_INI', 'PATH', 'PYTHONPATH']
  """
  env = {
    "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
    "HOME": str(sess.home),
    "PYTHONPATH": str(sess.site),
    "HPCPERFSTATS_TOOLS_INI": str(sess.root / "tools.ini"),
  }
  if ctx.config.ca_file:
    env["REQUESTS_CA_BUNDLE"] = ctx.config.ca_file
  return env


def run_tool(
  ctx: RunContext,
  sess: ToolsSession,
  script: str,
  args: list[str],
  *,
  key: str | None = None,
  requests: int = 0,
) -> CliResult:
  """Run an installed CLI once, the key (if any) on its stdin only.

  Args:
    ctx (RunContext): Run context (environment, request cap).
    sess (ToolsSession): Installed session.
    script (str): ``JOBSTATS`` or ``SACCT_GEN``.
    args (list[str]): CLI arguments (never a key).
    key (str | None): API key sent with ``--api-key-stdin``.
    requests (int): Site requests the run makes, charged to the cap.

  Returns:
    CliResult: The run, also appended to ``sess.runs``.

  Raises:
    CapExceeded: When the request cap cannot take ``requests`` more.

  Examples:
    >>> run_tool(
    ...   ctx, sess, JOBSTATS, ["0"], key="k", requests=1
    ... )  # doctest: +SKIP
  """
  if requests:
    ctx.limiter.charge(requests)
  argv = [sess.script(script), *(["--api-key-stdin"] if key else []), *args]
  result = sess.runner(
    argv, f"{key}\n" if key else "", cli_env(ctx, sess), CLI_TIMEOUT_S
  )
  sess.runs.append(result)
  return result


def install(sess: ToolsSession) -> list[str]:
  """Copy, pip-install and start both CLIs; record the outcome.

  Args:
    sess (ToolsSession): Session whose ``source`` is installed into
      ``site``.

  Returns:
    list[str]: Problems; empty when both entry points start.

  Examples:
    >>> install(sess)  # doctest: +SKIP
    []
  """
  copy = sess.root / "src"
  try:
    shutil.copytree(
      sess.source, copy, ignore=shutil.ignore_patterns(*COPY_IGNORE)
    )
  except OSError as exc:
    problems = [f"cannot copy {sess.source}: {exc}"]
  else:
    pip_home = sess.root / "pip-home"
    pip_home.mkdir(mode=0o700, exist_ok=True)
    argv = [
      sys.executable,
      "-m",
      "pip",
      "install",
      "--no-deps",
      "--no-index",
      "--no-build-isolation",
      "--no-cache-dir",
      "--target",
      str(sess.site),
      str(copy),
    ]
    env = {
      "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
      "HOME": str(pip_home),
    }
    pip = sess.runner(argv, "", env, INSTALL_TIMEOUT_S)
    sess.runs.append(pip)
    problems = _exit_problems(pip, 0, "pip install")
    if not problems:
      helps = [
        sess.runner(
          [sess.script(name), "--help"],
          "",
          {**env, "HOME": str(sess.home), "PYTHONPATH": str(sess.site)},
          CLI_TIMEOUT_S,
        )
        for name in (JOBSTATS, SACCT_GEN)
      ]
      sess.runs.extend(helps)
      for name, run in zip((JOBSTATS, SACCT_GEN), helps, strict=True):
        problems += _exit_problems(run, 0, f"{name} --help")
  sess.installed = not problems
  sess.install_error = "; ".join(problems) or None
  return problems


def _exit_problems(result: CliResult, want: int | None, what: str) -> list[str]:
  """Name a wrong exit status or a traceback in one run.

  Args:
    result (CliResult): The run.
    want (int | None): Required exit status; None for any non-zero.
    what (str): Label used in the messages.

  Returns:
    list[str]: Problems; empty when the run ended as required.

  Examples:
    >>> _exit_problems(CliResult([], 0, "", ""), 0, "x")
    []
    >>> _exit_problems(CliResult([], 0, "", ""), None, "x")
    ['x exited 0, expected non-zero']
  """
  problems = []
  if result.exit_code < 0:
    problems.append(f"{what} did not finish: {result.stderr}")
  elif want is None and result.exit_code == 0:
    problems.append(f"{what} exited 0, expected non-zero")
  elif want is not None and result.exit_code != want:
    tail = (result.stderr or result.stdout).strip().splitlines()[-1:]
    problems.append(
      f"{what} exited {result.exit_code}, expected {want}"
      + (f": {tail[0]}" if tail else "")
    )
  if TRACEBACK in result.stdout or TRACEBACK in result.stderr:
    problems.append(f"{what} printed a Python traceback")
  return problems


def printed_pct(stdout: str, label: str) -> tuple[bool, float | None]:
  """Read the percent jobstats printed on its ``<label>`` bar line.

  Args:
    stdout (str): jobstats output.
    label (str): ``CPU utilization`` or ``GPU utilization``.

  Returns:
    tuple[bool, float | None]: ``(line found, percent)``; the percent is
    None for ``[no data]``.

  Examples:
    >>> printed_pct("  CPU utilization   [|||    5%]", "CPU utilization")
    (True, 5.0)
    >>> printed_pct("  GPU utilization   [no data]  ", "GPU utilization")
    (True, None)
    >>> printed_pct("", "CPU utilization")
    (False, None)
  """
  for line in stdout.splitlines():
    if line.strip().startswith(label):
      found = re.search(r"(\d+)%\]\s*$", line)
      return True, float(found.group(1)) if found else None
  return False, None


def pct_problems(stdout: str, label: str, expected: float | None) -> list[str]:
  """Compare a printed bar percent with the API value it must show.

  jobstats clamps the bar to 0-100 and prints the integer percent, so the
  clamped expected value must be within rounding (0.5) of the printout.

  Args:
    stdout (str): jobstats output.
    label (str): Bar label.
    expected (float | None): Unclamped percent from the job detail API;
      None when the line must say ``[no data]``.

  Returns:
    list[str]: Problems; empty when the line matches.

  Examples:
    >>> pct_problems("  CPU utilization   [| 60%]", "CPU utilization", 60.4)
    []
    >>> pct_problems("  GPU utilization   [| 100%]", "GPU utilization", 60.0)
    ['GPU utilization shows 100%, API value 60.0%']
  """
  found, shown = printed_pct(stdout, label)
  if not found:
    return [f"no {label} line"]
  if expected is None:
    return [] if shown is None else [f"{label} shows {shown:.0f}%, API no data"]
  want = max(0.0, min(expected, 100.0))
  if shown is None:
    return [f"{label} shows no data, API value {want:.1f}%"]
  if abs(shown - want) > 0.5 + 1e-9:
    return [f"{label} shows {shown:.0f}%, API value {want:.1f}%"]
  return []


def selected_metrics(stdout: str) -> list[str]:
  """Return the metric names jobstats listed under Selected Metrics.

  Args:
    stdout (str): jobstats output.

  Returns:
    list[str]: First word of each row below the section's rule line.

  Examples:
    >>> out = "Selected Metrics\\n=====\\n  avg_ibbw   1.0 GB/s\\n"
    >>> selected_metrics(out)
    ['avg_ibbw']
  """
  lines = stdout.splitlines()
  starts = [i for i, ln in enumerate(lines) if ln.strip() == "Selected Metrics"]
  if not starts:
    return []
  return [ln.split()[0] for ln in lines[starts[0] + 2 :] if ln.strip()]


def _metric_value(detail: dict, name: str) -> float | None:
  """Return a ``metrics_list`` row's numeric value from job detail JSON.

  Args:
    detail (dict): ``api/jobs/<jid>/`` body.
    name (str): Metric name.

  Returns:
    float | None: The value, None when the row or value is missing.

  Examples:
    >>> _metric_value({"metrics_list": [{"metric": "a", "value": 2}]}, "a")
    2.0
  """
  for row in detail.get("metrics_list") or []:
    if isinstance(row, dict) and row.get("metric") == name:
      try:
        return float(row["value"])
      except KeyError, TypeError, ValueError:
        return None
  return None


def expected_cpu_pct(detail: dict) -> float | None:
  """Return ``100 x avg_cpuusage / ncores`` from job detail JSON.

  Args:
    detail (dict): ``api/jobs/<jid>/`` body.

  Returns:
    float | None: Percent; None without the metric or a positive ncores.

  Examples:
    >>> expected_cpu_pct(
    ...   {
    ...     "job_data": {"ncores": 4},
    ...     "metrics_list": [{"metric": "avg_cpuusage", "value": 2.0}],
    ...   }
    ... )
    50.0
  """
  usage = _metric_value(detail, "avg_cpuusage")
  try:
    ncores = float((detail.get("job_data") or {}).get("ncores") or 0)
  except TypeError, ValueError:
    ncores = 0.0
  return None if usage is None or ncores <= 0 else 100.0 * usage / ncores


def expected_gpu_pct(detail: dict) -> float | None:
  """Return ``detail_gpu_util_mean / detail_gpu_count`` from job detail JSON.

  Args:
    detail (dict): ``api/jobs/<jid>/`` body.

  Returns:
    float | None: Per-GPU percent; None without both values or with a
    count that is not positive.

  Examples:
    >>> expected_gpu_pct(
    ...   {
    ...     "metrics_list": [
    ...       {"metric": "detail_gpu_util_mean", "value": 240.0},
    ...       {"metric": "detail_gpu_count", "value": 4},
    ...     ]
    ...   }
    ... )
    60.0
  """
  total = _metric_value(detail, "detail_gpu_util_mean")
  count = _metric_value(detail, "detail_gpu_count")
  return None if total is None or not count or count <= 0 else total / count


def jobstats_problems(
  result: CliResult, jid: str, detail: dict, *, gpu: bool
) -> list[str]:
  """Grade one jobstats run on a sampled job against its API detail.

  Args:
    result (CliResult): The run.
    jid (str): Job id asked for.
    detail (dict): The job detail the harness read as non-staff.
    gpu (bool): Also grade the GPU line and the Selected Metrics rows.

  Returns:
    list[str]: Problems; empty when the run passes.

  Examples:
    >>> jobstats_problems(CliResult([], 1, "", ""), "7", {}, gpu=False)[0]
    'jobstats exited 1, expected 0'
  """
  problems = _exit_problems(result, 0, "jobstats")
  if not re.search(rf"^\s*Job ID:\s+{re.escape(jid)}\s*$", result.stdout, re.M):
    problems.append(f"job id {jid} not printed")
  problems += pct_problems(
    result.stdout, "CPU utilization", expected_cpu_pct(detail)
  )
  if gpu:
    problems += pct_problems(
      result.stdout, "GPU utilization", expected_gpu_pct(detail)
    )
    shown = set(selected_metrics(result.stdout))
    problems += [
      f"Selected Metrics shows {name}"
      for name in ("detail_gpu_util_mean", "detail_gpu_count")
      if name in shown
    ]
  return problems


def unknown_job_problems(result: CliResult, jid: str) -> list[str]:
  """Grade jobstats on a job id that does not exist.

  Args:
    result (CliResult): The run.
    jid (str): The unknown id.

  Returns:
    list[str]: Problems; empty when it exits non-zero with one
    ``No job found with id <jid>`` line.

  Examples:
    >>> unknown_job_problems(
    ...   CliResult([], 1, "No job found with id 0\\n", ""), "0"
    ... )
    []
  """
  problems = _exit_problems(result, None, "jobstats")
  hits = result.stdout.count(f"No job found with id {jid}")
  if hits != 1:
    problems.append(f"'No job found with id {jid}' printed {hits} times")
  return problems


def bad_key_problems(result: CliResult) -> list[str]:
  """Grade jobstats run with an invalid key.

  Args:
    result (CliResult): The run.

  Returns:
    list[str]: Problems; empty when it exits non-zero, points at the
    Machine API keys page and prints no ``No job found`` line.

  Examples:
    >>> bad_key_problems(CliResult([], 1, KEYS_PAGE_POINTER, ""))
    []
  """
  problems = _exit_problems(result, None, "jobstats")
  if KEYS_PAGE_POINTER not in result.stdout:
    problems.append("no Machine API keys page pointer")
  if "No job found" in result.stdout:
    problems.append("prints 'No job found' after an authentication failure")
  return problems


def sacct_refused_problems(result: CliResult, status: int) -> list[str]:
  """Grade sacct-gen's API mode on a key the ingest route refuses.

  Args:
    result (CliResult): The run.
    status (int): HTTP status the route must answer (403 or 401).

  Returns:
    list[str]: Problems; empty when it exits 1 and stderr names the
    status.

  Examples:
    >>> sacct_refused_problems(
    ...   CliResult([], 1, "", "2026-01-01: ingest failed: HTTP 403: x"), 403
    ... )
    []
  """
  problems = _exit_problems(result, 1, "sacct-gen")
  if f"ingest failed: HTTP {status}" not in result.stderr:
    problems.append(f"stderr does not name HTTP {status}")
  return problems


def sacct_file_problems(result: CliResult, path: Path) -> list[str]:
  """Grade sacct-gen's ``-f`` file mode on the stub ``sacct``.

  Args:
    result (CliResult): The run.
    path (Path): ``<dir>/<day>.txt`` it must write.

  Returns:
    list[str]: Problems; empty when it exits 0 and the file equals the
    stub output byte for byte.

  Examples:
    >>> sacct_file_problems(CliResult([], 0, "", ""), Path("/nonexistent"))
    ['/nonexistent not written']
  """
  problems = _exit_problems(result, 0, "sacct-gen -f")
  try:
    data = path.read_bytes()
  except OSError:
    return [*problems, f"{path} not written"]
  if data != STUB_SACCT_OUTPUT.encode():
    problems.append(f"{path.name} differs from the stub sacct output")
  return problems


def key_exposure_problems(sess: ToolsSession, key: str) -> list[str]:
  """Look for the key in any CLI argv and for a key cache file.

  Args:
    sess (ToolsSession): Session after the CLI runs.
    key (str): The non-staff key the runs used.

  Returns:
    list[str]: Problems; empty when no argv holds the key and the temp
    ``HOME`` has no ``KEY_CACHE_NAME``.

  Examples:
    >>> key_exposure_problems(sess, "k")  # doctest: +SKIP
    []
  """
  keys = [k for k in (key, BAD_KEY) if k]
  problems = [
    f"key in argv of {Path(run.argv[0]).name}"
    for run in sess.runs
    if any(k in arg for arg in run.argv for k in keys)
  ]
  if (sess.home / KEY_CACHE_NAME).exists():
    problems.append(f"{KEY_CACHE_NAME} written under the temp HOME")
  return problems


def _finding(
  check_id: str,
  severity: str,
  message: str,
  *,
  why_live: str,
  result: CliResult | None = None,
  suspect: str | None = None,
  expected: Any = None,
  actual: Any = None,
) -> Finding:
  """Build one tools finding, with the CLI output on failure.

  Args:
    check_id (str): Finding id.
    severity (str): Finding severity.
    message (str): Human summary.
    why_live (str): ``why_live`` tag.
    result (CliResult | None): Run whose output is excerpted when the
      finding is not ``info``.
    suspect (str | None): Checkout file likely at fault.
    expected (Any): Expected value.
    actual (Any): Observed value.

  Returns:
    Finding: Layer ``tools`` finding.

  Examples:
    >>> _finding("TOOLS-X", "info", "ok", why_live="cross-layer").layer
    'tools'
  """
  finding = Finding(
    id=check_id,
    severity=severity,
    layer="tools",
    why_live=why_live,
    message=message,
    expected=expected,
    actual=actual,
  )
  if result is not None and severity != "info":
    argv = " ".join(Path(a).name if a[:1] == "/" else a for a in result.argv)
    finding.body_excerpt = (
      f"$ {argv}\nexit {result.exit_code}\n--- stdout\n"
      f"{result.stdout[-900:]}\n--- stderr\n{result.stderr[-900:]}"
    )
    finding.suspect_files = [suspect] if suspect else []
  return finding


def _verdict(
  check_id: str,
  problems: list[str],
  ok: str,
  *,
  why_live: str,
  result: CliResult | None = None,
  suspect: str | None = None,
) -> Finding:
  """Turn a problem list into one ``fail`` or ``info`` finding.

  Args:
    check_id (str): Finding id.
    problems (list[str]): Problems found; none means pass.
    ok (str): Message on pass.
    why_live (str): ``why_live`` tag.
    result (CliResult | None): The graded run.
    suspect (str | None): Checkout file likely at fault.

  Returns:
    Finding: The verdict.

  Examples:
    >>> _verdict("TOOLS-X", [], "fine", why_live="real-auth").severity
    'info'
  """
  return _finding(
    check_id,
    "fail" if problems else "info",
    "; ".join(problems) if problems else ok,
    why_live=why_live,
    result=result,
    suspect=suspect,
  )


def _ready(ctx: RunContext, check_id: str, why_live: str) -> Any:
  """Return the installed session, or the finding that says why not.

  Args:
    ctx (RunContext): Run context.
    check_id (str): Check asking.
    why_live (str): Its ``why_live`` tag.

  Returns:
    ToolsSession | Finding: The session, or an ``n/a`` finding when
    ``TOOLS-INSTALL`` failed or did not run, or ``skipped`` when the
    public site name is unreachable from the container (the CLIs resolve
    it like a user would, without the harness's proxy mapping).

  Examples:
    >>> _ready(ctx, "TOOLS-X", "real-auth")  # doctest: +SKIP
  """
  sess = _SESSIONS.get(ctx)
  if sess is None or not sess.installed:
    reason = (sess and sess.install_error) or "TOOLS-INSTALL did not run"
    return _finding(
      check_id, "n/a", f"tools not installed: {reason}", why_live=why_live
    )
  if ctx.config.proxy_ip:
    return _finding(
      check_id,
      "skipped",
      f"{ctx.config.base_url} is unreachable from the smoke container "
      "(requests go to the proxy IP); the CLIs need the public name",
      why_live=why_live,
    )
  return sess


def _nonstaff_key(ctx: RunContext) -> str:
  """Return the run's non-staff key (stored, else minted this run).

  Args:
    ctx (RunContext): Run context.

  Returns:
    str: The key; empty when there is none (the registry then skips).

  Examples:
    >>> _nonstaff_key(ctx)  # doctest: +SKIP
  """
  return ctx.secrets.test_key or ctx.minted_key or ""


def _yesterday() -> str:
  """Return yesterday's UTC date, the day the sacct-gen checks ask for.

  Returns:
    str: ``YYYY-MM-DD``.

  Examples:
    >>> len(_yesterday())
    10
  """
  return (datetime.now(UTC).date() - timedelta(days=1)).isoformat()


@check("TOOLS-INSTALL", layer="tools", why_live="deploy-skew", order=10)
def tools_install(ctx: RunContext) -> Iterator[Finding]:
  """Install the checkout's hpcperfstats-tools and start both CLIs.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: ``fail`` with pip's or the CLI's message, else ``info``.

  Examples:
    >>> list(tools_install(ctx))  # doctest: +SKIP
  """
  sess = open_session(ctx)
  problems = install(sess)
  yield _verdict(
    "TOOLS-INSTALL",
    problems,
    f"installed {sess.source} and started {JOBSTATS} and {SACCT_GEN}",
    why_live="deploy-skew",
    result=sess.runs[-1] if sess.runs else None,
    suspect="hpcperfstats-tools/pyproject.toml",
  )


def visible_jobs(ctx: RunContext, kind: str) -> tuple[list[str], str]:
  """Pick recent jobs of ``kind`` the non-staff identity may read.

  The sampler picks jobs of any user, and the API answers 403 for jobs
  outside the non-staff user's accounts, so DB truth picks jobs that user
  can see.

  Args:
    ctx (RunContext): Run context (``ctx.truth``, ``ctx.session_identity``).
    kind (str): ``with-metrics`` or ``gpu``.

  Returns:
    tuple[list[str], str]: Jids (newest first) and, when empty, why.

  Examples:
    >>> visible_jobs(ctx, "gpu")  # doctest: +SKIP
    (['1002'], '')
  """
  identity = (ctx.session_identity or {}).get("nonstaff") or {}
  username = str(identity.get("username") or "")
  if not username:
    return [], "the non-staff identity has no username"
  finder = getattr(ctx.truth, "visible_metrics_jobs", None)
  if not callable(finder):
    return [], "DB truth not open; no visible job chosen"
  from site_smoke.sampler import _gpu_types

  since = datetime.now(UTC) - timedelta(days=VISIBLE_JOB_LOOKBACK_DAYS)
  gpu = _gpu_types() if kind == "gpu" else None
  try:
    jids = finder(username, since, gpu, MAX_JOB_TRIES)
  except Exception as exc:  # a truth timeout must not crash the run
    return [], f"DB truth query failed: {type(exc).__name__}: {exc}"
  if not jids:
    return [], (
      f"{username!r} has no {kind} job in the last "
      f"{VISIBLE_JOB_LOOKBACK_DAYS} days"
    )
  return [str(j) for j in jids], ""


def _jobstats_job(ctx: RunContext, check_id: str, kind: str) -> Finding:
  """Run jobstats on a visible job of ``kind`` and grade it.

  Tries up to ``MAX_JOB_TRIES`` jobs from ``visible_jobs`` until one has a
  job detail the non-staff identity reads.

  Args:
    ctx (RunContext): Run context.
    check_id (str): ``TOOLS-JOBSTATS-CPU-JOB`` or ``...-GPU-JOB``.
    kind (str): ``with-metrics`` or ``gpu``.

  Returns:
    Finding: The verdict; ``n/a`` when the identity has no such job;
    ``warn`` when DB truth says it may read jobs the API refuses.

  Examples:
    >>> _jobstats_job(ctx, "TOOLS-JOBSTATS-GPU-JOB", "gpu")  # doctest: +SKIP
  """
  why = "cross-layer"
  sess = _ready(ctx, check_id, why)
  if isinstance(sess, Finding):
    return sess
  jids, reason = visible_jobs(ctx, kind)
  if not jids:
    return _finding(check_id, "n/a", reason, why_live=why)
  refused = []
  for jid in jids:
    resp = auth.request_as(
      ctx,
      "nonstaff",
      "GET",
      f"/api/jobs/{quote(jid, safe='')}/",
      expensive=True,
    )
    detail = auth.json_or_none(resp) if resp.status == 200 else None
    if not isinstance(detail, dict):
      refused.append(f"{jid}: HTTP {resp.status}")
      continue
    result = run_tool(
      ctx, sess, JOBSTATS, [jid], key=_nonstaff_key(ctx), requests=2
    )
    problems = jobstats_problems(result, jid, detail, gpu=kind == "gpu")
    return _verdict(
      check_id,
      problems,
      f"{JOBSTATS} {jid} matches the job detail API",
      why_live=why,
      result=result,
      suspect=SUSPECT_JOBSTATS,
    )
  return _finding(
    check_id,
    "warn",
    f"DB truth says the non-staff identity may read these {kind} jobs, "
    f"but the job detail API refused them ({', '.join(refused)})",
    why_live=why,
  )


@check(
  "TOOLS-JOBSTATS-CPU-JOB",
  layer="tools",
  why_live="cross-layer",
  needs_roles=("nonstaff",),
  order=20,
)
def tools_jobstats_cpu_job(ctx: RunContext) -> Iterator[Finding]:
  """jobstats on the sampled with-metrics job: CPU line equals the API.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict.

  Examples:
    >>> list(tools_jobstats_cpu_job(ctx))  # doctest: +SKIP
  """
  yield _jobstats_job(ctx, "TOOLS-JOBSTATS-CPU-JOB", "with-metrics")


@check(
  "TOOLS-JOBSTATS-GPU-JOB",
  layer="tools",
  why_live="cross-layer",
  needs_roles=("nonstaff",),
  order=21,
)
def tools_jobstats_gpu_job(ctx: RunContext) -> Iterator[Finding]:
  """jobstats on the sampled GPU job: per-GPU line, no sum in the list.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict.

  Examples:
    >>> list(tools_jobstats_gpu_job(ctx))  # doctest: +SKIP
  """
  yield _jobstats_job(ctx, "TOOLS-JOBSTATS-GPU-JOB", "gpu")


@check(
  "TOOLS-JOBSTATS-UNKNOWN-JOB",
  layer="tools",
  why_live="real-data",
  needs_roles=("nonstaff",),
  order=22,
)
def tools_jobstats_unknown_job(ctx: RunContext) -> Iterator[Finding]:
  """jobstats on a job id that does not exist exits non-zero, one line.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict.

  Examples:
    >>> list(tools_jobstats_unknown_job(ctx))  # doctest: +SKIP
  """
  check_id = "TOOLS-JOBSTATS-UNKNOWN-JOB"
  sess = _ready(ctx, check_id, "real-data")
  if isinstance(sess, Finding):
    yield sess
    return
  result = run_tool(
    ctx, sess, JOBSTATS, [UNKNOWN_JID], key=_nonstaff_key(ctx), requests=1
  )
  yield _verdict(
    check_id,
    unknown_job_problems(result, UNKNOWN_JID),
    f"{JOBSTATS} {UNKNOWN_JID} reports no such job and exits "
    f"{result.exit_code}",
    why_live="real-data",
    result=result,
    suspect=SUSPECT_JOBSTATS,
  )


@check("TOOLS-JOBSTATS-BAD-KEY", layer="tools", why_live="real-auth", order=23)
def tools_jobstats_bad_key(ctx: RunContext) -> Iterator[Finding]:
  """jobstats with an invalid key points at the API keys page, exits 1.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict.

  Examples:
    >>> list(tools_jobstats_bad_key(ctx))  # doctest: +SKIP
  """
  check_id = "TOOLS-JOBSTATS-BAD-KEY"
  sess = _ready(ctx, check_id, "real-auth")
  if isinstance(sess, Finding):
    yield sess
    return
  result = run_tool(ctx, sess, JOBSTATS, [UNKNOWN_JID], key=BAD_KEY, requests=1)
  yield _verdict(
    check_id,
    bad_key_problems(result),
    f"{JOBSTATS} with an invalid key exits {result.exit_code} with the "
    "API keys page pointer",
    why_live="real-auth",
    result=result,
    suspect=SUSPECT_JOBSTATS,
  )


def _sacct_refused(
  ctx: RunContext, check_id: str, key: str, status: int
) -> Finding:
  """Run sacct-gen's API mode on the stub with a refused key and grade it.

  A 429 means the ingest throttle answered before the auth check: a
  ``warn`` naming the throttle, never retried.

  Args:
    ctx (RunContext): Run context.
    check_id (str): Finding id.
    key (str): Non-staff or invalid key.
    status (int): Status the ingest route must answer.

  Returns:
    Finding: The verdict.

  Examples:
    >>> _sacct_refused(ctx, "TOOLS-X", "k", 403)  # doctest: +SKIP
  """
  sess = _ready(ctx, check_id, "real-auth")
  if isinstance(sess, Finding):
    return sess
  args = ["--sacct", str(sess.root / "sacct"), _yesterday()]
  result = run_tool(ctx, sess, SACCT_GEN, args, key=key, requests=1)
  if "ingest failed: HTTP 429" in result.stderr:
    return _finding(
      check_id,
      "warn",
      "api/sacct/ingest/ answered 429 (ingest throttle) before the auth "
      f"check; HTTP {status} not graded this run",
      why_live="real-auth",
      result=result,
      expected=status,
      actual=429,
    )
  return _verdict(
    check_id,
    sacct_refused_problems(result, status),
    f"{SACCT_GEN} exits 1 and names HTTP {status}; the server wrote nothing",
    why_live="real-auth",
    result=result,
    suspect=SUSPECT_SACCT_GEN,
  )


@check(
  "TOOLS-SACCT-GEN-NONSTAFF",
  layer="tools",
  why_live="real-auth",
  needs_roles=("nonstaff",),
  covers_routes=("api/sacct/ingest/",),
  order=30,
)
def tools_sacct_gen_nonstaff(ctx: RunContext) -> Iterator[Finding]:
  """sacct-gen with the non-staff key: the ingest route answers 403.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict.

  Examples:
    >>> list(tools_sacct_gen_nonstaff(ctx))  # doctest: +SKIP
  """
  yield _sacct_refused(ctx, "TOOLS-SACCT-GEN-NONSTAFF", _nonstaff_key(ctx), 403)


@check(
  "TOOLS-SACCT-GEN-BAD-KEY",
  layer="tools",
  why_live="real-auth",
  covers_routes=("api/sacct/ingest/",),
  order=31,
)
def tools_sacct_gen_bad_key(ctx: RunContext) -> Iterator[Finding]:
  """sacct-gen with an invalid key: the ingest route answers 401.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict.

  Examples:
    >>> list(tools_sacct_gen_bad_key(ctx))  # doctest: +SKIP
  """
  yield _sacct_refused(ctx, "TOOLS-SACCT-GEN-BAD-KEY", BAD_KEY, 401)


@check("TOOLS-SACCT-GEN-FILE", layer="tools", why_live="deploy-skew", order=32)
def tools_sacct_gen_file(ctx: RunContext) -> Iterator[Finding]:
  """sacct-gen ``-f`` writes the stub sacct output byte for byte.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict.

  Examples:
    >>> list(tools_sacct_gen_file(ctx))  # doctest: +SKIP
  """
  check_id = "TOOLS-SACCT-GEN-FILE"
  sess = _ready(ctx, check_id, "deploy-skew")
  if isinstance(sess, Finding):
    yield sess
    return
  out_dir = sess.root / "sacct-out"
  day = _yesterday()
  args = ["-f", str(out_dir), "--sacct", str(sess.root / "sacct"), day]
  result = run_tool(ctx, sess, SACCT_GEN, args)
  yield _verdict(
    check_id,
    sacct_file_problems(result, out_dir / f"{day}.txt"),
    f"{SACCT_GEN} -f wrote {day}.txt equal to the stub sacct output",
    why_live="deploy-skew",
    result=result,
    suspect=SUSPECT_SACCT_GEN,
  )


@check(
  "TOOLS-NO-KEY-CACHE",
  layer="tools",
  why_live="real-auth",
  needs_roles=("nonstaff",),
  order=90,
)
def tools_no_key_cache(ctx: RunContext) -> Iterator[Finding]:
  """After every CLI run: no key in any argv, no key cache file.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict.

  Examples:
    >>> list(tools_no_key_cache(ctx))  # doctest: +SKIP
  """
  check_id = "TOOLS-NO-KEY-CACHE"
  sess = _ready(ctx, check_id, "real-auth")
  if isinstance(sess, Finding):
    yield sess
    return
  yield _verdict(
    check_id,
    key_exposure_problems(sess, _nonstaff_key(ctx)),
    f"{len(sess.runs)} runs: no key in argv, no {KEY_CACHE_NAME} under HOME",
    why_live="real-auth",
    suspect="hpcperfstats-tools/hpcperfstats_tools/api_key_cache.py",
  )
