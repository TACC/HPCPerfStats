"""Command-line entry point of the site_smoke container.

Reads framed secrets from stdin, runs preflight, auth bootstrap, DB truth,
sampling, the coverage gate and the part's registered checks, then writes
the report. stdout carries only ``HPC-SMOKE`` protocol lines; anything else
printed during the run is redirected to stderr.

``--part site`` (default) runs every check outside layer ``tools``;
``--part tools`` runs only layer ``tools`` (the hpcperfstats-tools CLIs,
``site_smoke.checks.tools``) under profile non-staff with no typed
secrets. The coverage gate always sees every registered check.

Attributes:
  DEFAULT_SETTINGS_MODULE (str): Django settings used in the container.
  PARTS (tuple[str, ...]): Allowed ``--part`` values.
  TOOLS_LAYER (str): Layer of the checks the ``tools`` part runs.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import io
import os
import random
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

from site_smoke.config import (
  IMAGE_MATCH_VALUES,
  PROFILES,
  RunConfig,
  RunContext,
  Secrets,
  load_page_map,
)
from site_smoke.finding import Finding, HarnessError
from site_smoke.frames import read_frames
from site_smoke.policy import (
  TIER_CAPS,
  TIER_SAMPLING,
  cap_for_tier,
  load_budgets,
)
from site_smoke.report import compute_exit, prepare_report_dir, write_report

if TYPE_CHECKING:
  from site_smoke.registry import Check

DEFAULT_SETTINGS_MODULE = "site_smoke.smoke_settings"
PARTS = ("site", "tools")
TOOLS_LAYER = "tools"


def parse_containers(value: str) -> dict[str, str]:
  """Parse ``--containers web=a,db=b,proxy=c`` into a mapping.

  Args:
    value (str): Comma-separated ``role=name`` pairs.

  Returns:
    dict[str, str]: Role to container name.

  Raises:
    argparse.ArgumentTypeError: On a pair without ``=`` or an empty part.

  Examples:
    >>> parse_containers("web=hpcperfstats_web_1,proxy=p")
    {'web': 'hpcperfstats_web_1', 'proxy': 'p'}
  """
  out: dict[str, str] = {}
  for pair in filter(None, (p.strip() for p in value.split(","))):
    role, sep, name = pair.partition("=")
    if not sep or not role.strip() or not name.strip():
      raise argparse.ArgumentTypeError(f"bad container pair {pair!r}")
    out[role.strip()] = name.strip()
  return out


def build_parser() -> argparse.ArgumentParser:
  """Build the argument parser with every contract flag.

  Returns:
    argparse.ArgumentParser: Parser for ``python3 -m site_smoke.cli``.

  Examples:
    >>> build_parser().parse_args(
    ...   ["--base-url", "https://h", "--report-dir", "/r"]
    ... ).tier
    'smoke'
  """
  p = argparse.ArgumentParser(
    prog="site_smoke",
    description=(
      "Deployed-site smoke and consistency test. Secrets arrive on stdin "
      "as OPERATOR_KEY/SESSIONID/TEST_KEY frames ended by END; stdout "
      "carries only HPC-SMOKE protocol lines."
    ),
  )
  p.add_argument("--base-url", required=True, help="public https://<server>")
  p.add_argument(
    "--report-dir", required=True, type=Path, help="report dir (mode 0700)"
  )
  p.add_argument(
    "--part",
    choices=PARTS,
    default="site",
    help="site (every check but layer tools) or tools (the "
    "hpcperfstats-tools CLIs; implies --non-interactive --profile "
    "non-staff)",
  )
  p.add_argument("--tier", choices=sorted(TIER_CAPS), default="smoke")
  p.add_argument("--profile", choices=PROFILES, default="full")
  p.add_argument(
    "--seed", type=int, default=None, help="sampler seed; replays a run"
  )
  p.add_argument(
    "--preflight", action="store_true", help="run preflight only and stop"
  )
  p.add_argument(
    "--remint", action="store_true", help="rotate the non-staff test key"
  )
  p.add_argument(
    "--mint-only",
    action="store_true",
    help="preflight and auth bootstrap only: mint (or rotate) the "
    "non-staff test key, run no checks; implies profile non-staff",
  )
  p.add_argument(
    "--allow-writes",
    action="store_true",
    help="also run side-effect routes (key rotate, invalidate, refresh)",
  )
  p.add_argument(
    "--ca-file", default=None, help="CA bundle (self-test); TLS stays on"
  )
  p.add_argument(
    "--allow-foreign-host",
    action="store_true",
    help="skip the own-host check (self-test only)",
  )
  p.add_argument(
    "--no-oauth", action="store_true", help="skip the real OAuth check"
  )
  p.add_argument(
    "--non-interactive",
    action="store_true",
    help="no typed secrets (unattended runs); OAuth check is n/a",
  )
  p.add_argument("--checkout-commit", default="", help="git rev-parse HEAD")
  p.add_argument(
    "--web-image-id", default="", help="running web container image ID"
  )
  p.add_argument(
    "--image-match",
    choices=IMAGE_MATCH_VALUES,
    default="unknown",
    help="smoke image label vs running web image (from the wrapper)",
  )
  p.add_argument(
    "--containers",
    type=parse_containers,
    default={},
    help="web=<name>,db=<name>,proxy=<name> from podman ps",
  )
  p.add_argument(
    "--max-pages",
    type=int,
    default=0,
    help="C5 page-sum depth; off when 0",
  )
  p.add_argument(
    "--max-days", type=int, default=None, help="days with jobs to sample"
  )
  p.add_argument(
    "--max-jobs-per-day", type=int, default=None, help="jobs per day"
  )
  p.add_argument(
    "--proxy-ip",
    default=None,
    help="map the public hostname to this proxy IP (keeps Host/SNI)",
  )
  return p


def build_config(args: argparse.Namespace) -> RunConfig:
  """Turn parsed arguments into a ``RunConfig`` with tier defaults.

  Args:
    args (argparse.Namespace): Output of ``build_parser().parse_args``.

  Returns:
    RunConfig: Run configuration; the seed is drawn when not given.

  Examples:
    >>> build_config(
    ...   build_parser().parse_args(
    ...     ["--base-url", "https://h", "--report-dir", "/r", "--seed", "7"]
    ...   )
    ... ).max_requests
    300
  """
  sampling = TIER_SAMPLING[args.tier]
  tools = args.part == "tools"
  return RunConfig(
    base_url=args.base_url,
    tier=args.tier,
    profile="non-staff" if args.mint_only or tools else args.profile,
    seed=(
      args.seed
      if args.seed is not None
      else random.SystemRandom().randrange(2**31)
    ),
    report_dir=args.report_dir,
    checkout_commit=args.checkout_commit,
    web_image_id=args.web_image_id,
    image_match=args.image_match,
    containers=dict(args.containers),
    max_requests=cap_for_tier(args.tier),
    max_days=args.max_days or sampling["max_days"],
    max_jobs_per_day=args.max_jobs_per_day or sampling["max_jobs_per_day"],
    max_pages=max(0, args.max_pages),
    allow_writes=args.allow_writes,
    ca_file=args.ca_file,
    allow_foreign_host=args.allow_foreign_host,
    no_oauth=args.no_oauth,
    non_interactive=args.non_interactive or tools,
    remint=args.remint,
    preflight_only=args.preflight,
    mint_only=args.mint_only,
    proxy_ip=args.proxy_ip,
  )


def integration(module: str, func: str) -> Callable[..., Any]:
  """Import ``site_smoke.<module>.<func>``; a missing module is fatal.

  Args:
    module (str): Module under ``site_smoke`` (``preflight``).
    func (str): Function name (``run_preflight``).

  Returns:
    Callable[..., Any]: The function.

  Raises:
    HarnessError: ``HARNESS-MODULE-MISSING`` when the module or function
      does not exist.

  Examples:
    >>> integration("report", "compute_exit").__name__
    'compute_exit'
  """
  name = f"site_smoke.{module}"
  try:
    mod = importlib.import_module(name)
  except ModuleNotFoundError as exc:
    if exc.name != name:
      raise
    raise HarnessError("HARNESS-MODULE-MISSING", f"{name} is missing") from exc
  fn = getattr(mod, func, None)
  if not callable(fn):
    raise HarnessError("HARNESS-MODULE-MISSING", f"{name}.{func} is missing")
  return fn


def setup_django() -> None:
  """Configure Django with the read-only smoke settings unless already set.

  Returns:
    None

  Examples:
    >>> setup_django()  # doctest: +SKIP
  """
  import django

  os.environ.setdefault("DJANGO_SETTINGS_MODULE", DEFAULT_SETTINGS_MODULE)
  django.setup()


def _harness_finding(err: HarnessError) -> Finding:
  """Build the fail finding recorded for a ``HarnessError``.

  Args:
    err (HarnessError): The error.

  Returns:
    Finding: ``layer="harness"`` fail finding named ``err.finding_id``.

  Examples:
    >>> _harness_finding(HarnessError("PREFLIGHT-X", "m")).layer
    'harness'
  """
  return Finding(
    id=err.finding_id,
    severity="fail",
    layer="harness",
    why_live="deploy-skew",
    message=err.message,
  )


def part_checks(checks: dict[str, Check], part: str) -> dict[str, Check]:
  """Return the registered checks one part runs.

  Args:
    checks (dict[str, Check]): Every registered check.
    part (str): ``site`` or ``tools``.

  Returns:
    dict[str, Check]: Layer ``tools`` checks for ``tools``, every other
    check for ``site``.

  Examples:
    >>> from site_smoke.registry import Check
    >>> reg = {
    ...   "A": Check("A", "api", "edge", lambda c: []),
    ...   "T": Check("T", "tools", "edge", lambda c: []),
    ... }
    >>> sorted(part_checks(reg, "tools")), sorted(part_checks(reg, "site"))
    (['T'], ['A'])
  """
  tools = part == "tools"
  return {
    cid: chk
    for cid, chk in checks.items()
    if (chk.layer == TOOLS_LAYER) == tools
  }


def run(ctx: RunContext, part: str = "site") -> None:
  """Run the integration points in contract order (everything but close).

  Args:
    ctx (RunContext): Run context.
    part (str): ``site`` or ``tools``; selects the checks ``run_checks``
      runs (the coverage gate sees all of them).

  Returns:
    None

  Raises:
    HarnessError: From any blocking step.

  Examples:
    >>> run(ctx)  # doctest: +SKIP
  """
  from site_smoke.checks.coverage import coverage_findings
  from site_smoke.policy import throttle_finding
  from site_smoke.registry import load_all_checks, run_checks

  setup_django()
  ctx.log(f"preflight ({ctx.config.tier}, {ctx.config.profile})")
  integration("preflight", "run_preflight")(ctx)
  if ctx.config.preflight_only:
    return
  ctx.log("auth bootstrap")
  integration("auth", "bootstrap")(ctx)
  if ctx.minted_key:
    ctx.protocol("minted-key", ctx.minted_key)
  if ctx.config.mint_only:
    return
  ctx.log("opening read-only DB truth")
  integration("truth_db", "open_truth")(ctx)
  ctx.log(f"sampling (seed {ctx.config.seed})")
  integration("sampler", "build_samples")(ctx)
  checks = load_all_checks()
  for finding in coverage_findings(ctx, checks):
    ctx.emit(finding)
  selected = part_checks(checks, part)
  ctx.log(f"running {len(selected)} of {len(checks)} checks (part {part})")
  run_checks(ctx, selected)
  throttled = throttle_finding(ctx.limiter.throttled)
  if throttled is not None:
    ctx.emit(throttled)


def _close_browser(ctx: RunContext) -> None:
  """Close the browser session; a close failure is a harness warn.

  Args:
    ctx (RunContext): Run context.

  Returns:
    None

  Examples:
    >>> _close_browser(ctx)  # doctest: +SKIP
  """
  try:
    close = integration("browser", "close")
  except HarnessError:
    if ctx.browser is None:
      return
    raise
  try:
    close(ctx)
  except Exception as exc:  # the report must still be written
    ctx.emit(
      Finding(
        id="HARNESS-BROWSER-CLOSE",
        severity="warn",
        layer="harness",
        why_live="browser-runtime",
        message=f"browser close failed: {type(exc).__name__}: {exc}",
      )
    )


def _close_tools(ctx: RunContext) -> None:
  """Remove the tools part's temp dirs when its checks were loaded.

  Args:
    ctx (RunContext): Run context.

  Returns:
    None

  Examples:
    >>> _close_tools(ctx)  # doctest: +SKIP
  """
  tools = sys.modules.get("site_smoke.checks.tools")
  if tools is not None:
    tools.close(ctx)


class _RedactingStream(io.TextIOBase):
  """Text stream that redacts run secrets before writing to stderr.

  Subclasses ``io.TextIOBase``; stdout is redirected here during the run
  so a stray ``print`` from library or check code can neither corrupt the
  protocol stream nor print a secret.

  Attributes:
    _target (IO[str]): Real stderr.
    _ctx (RunContext): Run context supplying the secret values.
  """

  def __init__(self, target: IO[str], ctx: RunContext) -> None:
    """Wrap ``target``.

    Args:
      target (IO[str]): Stream to write to.
      ctx (RunContext): Run context.

    Returns:
      None

    Examples:
      >>> _RedactingStream(sys.stderr, ctx)  # doctest: +SKIP
    """
    super().__init__()
    self._target = target
    self._ctx = ctx

  def writable(self) -> bool:
    """Report the stream as writable (``io.TextIOBase`` hook).

    Returns:
      bool: Always True.

    Examples:
      >>> _RedactingStream(sys.stderr, ctx).writable()  # doctest: +SKIP
      True
    """
    return True

  def write(self, text: str) -> int:
    """Write ``text`` with every secret redacted.

    Args:
      text (str): Text to write.

    Returns:
      int: ``len(text)`` (characters accepted).

    Examples:
      >>> _RedactingStream(sys.stderr, ctx).write("x")  # doctest: +SKIP
      1
    """
    from site_smoke.redact import redact

    self._target.write(redact(text, self._ctx.all_secret_values()))
    return len(text)

  def flush(self) -> None:
    """Flush the wrapped stream.

    Returns:
      None

    Examples:
      >>> _RedactingStream(sys.stderr, ctx).flush()  # doctest: +SKIP
    """
    self._target.flush()


def main(
  argv: Sequence[str] | None = None,
  *,
  stdin: IO[str] | None = None,
  stdout: IO[str] | None = None,
  stderr: IO[str] | None = None,
  adapter_factory: Callable[[], Any] | None = None,
) -> int:
  """Run the smoke test and return its exit code.

  Args:
    argv (Sequence[str] | None): Arguments; ``sys.argv[1:]`` when None.
    stdin (IO[str] | None): Frame stream; ``sys.stdin`` when None.
    stdout (IO[str] | None): Protocol stream; ``sys.stdout`` when None.
    stderr (IO[str] | None): Progress stream; ``sys.stderr`` when None.
    adapter_factory (Callable[[], Any] | None): requests transport factory
      for unit tests.

  Returns:
    int: 0 pass, 1 warn/skipped, 2 fail, 3 harness error or interrupt.

  Examples:
    >>> main(
    ...   ["--base-url", "https://h", "--report-dir", "/r"]
    ... )  # doctest: +SKIP
    0
  """
  parser = build_parser()
  args = parser.parse_args(argv)
  if args.part == "tools" and args.mint_only:
    parser.error("--mint-only runs no checks; it cannot take --part tools")
  stdin = stdin if stdin is not None else sys.stdin
  stdout = stdout if stdout is not None else sys.stdout
  stderr = stderr if stderr is not None else sys.stderr
  config = build_config(args)
  started_at = datetime.now(UTC)
  ctx = RunContext(
    config,
    Secrets(),
    stdout=stdout,
    stderr=stderr,
    adapter_factory=adapter_factory,
  )
  harness_error = False
  incomplete = False

  def record(err: HarnessError) -> None:
    """Emit the harness finding unless one with that id already exists.

    Args:
      err (HarnessError): The error.

    Returns:
      None

    Examples:
      >>> record(HarnessError("X", "m"))  # doctest: +SKIP
    """
    if not any(f.id == err.finding_id for f in ctx.findings):
      ctx.emit(_harness_finding(err))
    ctx.log(f"harness error {err.finding_id}: {err.message}")

  with contextlib.redirect_stdout(_RedactingStream(stderr, ctx)):
    try:
      prepare_report_dir(config.report_dir)
      ctx.secrets = read_frames(stdin)
      ctx.budgets = load_budgets()
      ctx.page_map = load_page_map()
      run(ctx, args.part)
    except HarnessError as err:
      harness_error = True
      record(err)
    except KeyboardInterrupt:
      harness_error = True
      incomplete = True
      ctx.emit(
        Finding(
          id="HARNESS-INTERRUPTED",
          severity="fail",
          layer="harness",
          why_live="deploy-skew",
          message="run interrupted; report is partial",
        )
      )
    except Exception as exc:  # always write a report and exit 3
      harness_error = True
      record(
        HarnessError("HARNESS-CRASH", f"unexpected {type(exc).__name__}: {exc}")
      )
    finally:
      try:
        _close_browser(ctx)
      except HarnessError as err:
        harness_error = True
        record(err)
      _close_tools(ctx)
      try:
        report_path = write_report(
          ctx,
          incomplete=incomplete,
          harness_error=harness_error,
          started_at=started_at,
          part=args.part,
        )
      except HarnessError as err:
        harness_error = True
        record(err)
        report_path = config.report_dir / "report.json"
      except OSError as exc:
        harness_error = True
        record(HarnessError("HARNESS-REPORT-WRITE", str(exc)))
        report_path = config.report_dir / "report.json"
  code = compute_exit(ctx.findings, harness_error=harness_error)
  ctx.protocol("report", f"{config.report_dir.name}/{report_path.name}")
  ctx.protocol("exit", str(code))
  return code


if __name__ == "__main__":
  sys.exit(main())
