"""Check registry: the ``@check`` decorator, module loading and the run loop.

Attributes:
  REGISTRY (dict[str, Check]): Every check registered by importing the
    ``site_smoke.checks.<m>`` modules, keyed by id.
  ROLES (tuple[str, ...]): Client roles a check may list in ``needs_roles``.
  TIERS (tuple[str, ...]): Run tiers a check may list in ``tiers``.
"""

from __future__ import annotations

import importlib
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

import requests

from site_smoke.finding import (
  ID_PATTERN,
  LAYERS,
  WHY_LIVE,
  Finding,
  HarnessError,
)

if TYPE_CHECKING:
  from site_smoke.config import RunContext

ROLES = ("anon", "operator", "nonstaff", "oauth")
TIERS = ("smoke", "deep")


@dataclass(frozen=True)
class Check:
  """A registered smoke check and the metadata the run loop needs.

  Attributes:
    id (str): UPPER-KEBAB id, unique across the registry.
    layer (str): One of ``finding.LAYERS``.
    why_live (str): One of ``finding.WHY_LIVE``.
    fn (Callable[[RunContext], Iterable[Finding]]): The check body.
    tiers (frozenset[str]): Tiers that run the check.
    needs_roles (frozenset[str]): Roles whose credentials must exist.
    staff_only (bool): Under profile ``non-staff`` the check is not run and
      reports one ``n/a`` finding.
    covers_routes (tuple[str, ...]): Django route templates exercised.
    covers_views (tuple[str, ...]): ``page_map.json`` views exercised.
    order (int): Sort key; lower runs first, ties by id.
  """

  id: str
  layer: str
  why_live: str
  fn: Callable[[RunContext], Iterable[Finding]]
  tiers: frozenset[str] = frozenset({"smoke", "deep"})
  needs_roles: frozenset[str] = frozenset()
  staff_only: bool = False
  covers_routes: tuple[str, ...] = ()
  covers_views: tuple[str, ...] = ()
  order: int = 100


REGISTRY: dict[str, Check] = {}


def check(
  id: str,
  *,
  layer: str,
  why_live: str,
  tiers: Iterable[str] = ("smoke", "deep"),
  needs_roles: Iterable[str] = (),
  staff_only: bool = False,
  covers_routes: Iterable[str] = (),
  covers_views: Iterable[str] = (),
  order: int = 100,
  registry: dict[str, Check] | None = None,
) -> Callable[
  [Callable[[RunContext], Iterable[Finding]]],
  Callable[[RunContext], Iterable[Finding]],
]:
  """Register the decorated function as a ``Check`` and return it unchanged.

  Args:
    id (str): Unique UPPER-KEBAB id.
    layer (str): One of ``finding.LAYERS``.
    why_live (str): One of ``finding.WHY_LIVE``.
    tiers (Iterable[str]): Subset of ``TIERS``.
    needs_roles (Iterable[str]): Subset of ``ROLES``.
    staff_only (bool): ``n/a`` under profile ``non-staff``.
    covers_routes (Iterable[str]): Route templates the check exercises.
    covers_views (Iterable[str]): page_map views the check exercises.
    order (int): Run order key.
    registry (dict[str, Check] | None): Target registry; ``REGISTRY`` when
      ``None`` (unit tests pass their own dict).

  Returns:
    Callable: Decorator that registers and returns the function.

  Raises:
    ValueError: On a duplicate or non-UPPER-KEBAB id or an unknown layer,
      why_live, tier or role.

  Examples:
    >>> reg = {}
    >>> @check("X-ONE", layer="api", why_live="edge", registry=reg)
    ... def x_one(ctx):
    ...   return []
    >>> sorted(reg)
    ['X-ONE']
  """
  target = REGISTRY if registry is None else registry
  if not ID_PATTERN.fullmatch(id):
    raise ValueError(f"check id {id!r} is not UPPER-KEBAB")
  tier_set = frozenset(tiers)
  role_set = frozenset(needs_roles)
  if layer not in LAYERS:
    raise ValueError(f"{id}: unknown layer {layer!r}")
  if why_live not in WHY_LIVE:
    raise ValueError(f"{id}: unknown why_live {why_live!r}")
  if not tier_set or not tier_set <= set(TIERS):
    raise ValueError(f"{id}: tiers {sorted(tier_set)} not within {TIERS}")
  if not role_set <= set(ROLES):
    raise ValueError(f"{id}: roles {sorted(role_set)} not within {ROLES}")

  def decorate(
    fn: Callable[[RunContext], Iterable[Finding]],
  ) -> Callable[[RunContext], Iterable[Finding]]:
    """Add ``fn`` to the target registry under ``id``.

    Args:
      fn (Callable[[RunContext], Iterable[Finding]]): Check body.

    Returns:
      Callable[[RunContext], Iterable[Finding]]: ``fn`` itself.

    Raises:
      ValueError: When ``id`` is already registered.

    Examples:
      >>> check("X-TWO", layer="api", why_live="edge", registry={})(
      ...   lambda ctx: []
      ... )  # doctest: +ELLIPSIS
      <function <lambda> at ...>
    """
    if id in target:
      raise ValueError(f"duplicate check id {id!r}")
    target[id] = Check(
      id=id,
      layer=layer,
      why_live=why_live,
      fn=fn,
      tiers=tier_set,
      needs_roles=role_set,
      staff_only=staff_only,
      covers_routes=tuple(covers_routes),
      covers_views=tuple(covers_views),
      order=order,
    )
    return fn

  return decorate


def load_all_checks() -> dict[str, Check]:
  """Import every ``site_smoke.checks.<m>`` module and return the registry.

  Fails closed: a module listed in ``CHECK_MODULES`` that is missing is a
  harness error, never a silently smaller run.

  Returns:
    dict[str, Check]: Copy of ``REGISTRY`` after the imports.

  Raises:
    HarnessError: ``HARNESS-CHECK-MODULE-MISSING`` when a listed module
      does not exist.

  Examples:
    >>> load_all_checks()  # doctest: +SKIP
  """
  checks_pkg = importlib.import_module("site_smoke.checks")
  for name in checks_pkg.CHECK_MODULES:
    module_name = f"site_smoke.checks.{name}"
    try:
      importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
      if exc.name != module_name:
        raise
      raise HarnessError(
        "HARNESS-CHECK-MODULE-MISSING",
        f"{module_name} is listed in CHECK_MODULES but does not exist",
      ) from exc
  return dict(REGISTRY)


def select_checks(checks: dict[str, Check], tier: str) -> list[Check]:
  """Return the checks that run in ``tier``, sorted by ``(order, id)``.

  Args:
    checks (dict[str, Check]): Registry to select from.
    tier (str): ``smoke`` or ``deep``.

  Returns:
    list[Check]: Checks in run order.

  Examples:
    >>> select_checks({}, "smoke")
    []
  """
  return sorted(
    (c for c in checks.values() if tier in c.tiers),
    key=lambda c: (c.order, c.id),
  )


def _role_gap(ctx: RunContext, chk: Check) -> tuple[str, str] | None:
  """Say why ``chk`` cannot run under this profile or with these secrets.

  Profile ``non-staff`` turns staff-only checks and checks that need the
  staff ``operator`` role into ``n/a``. A deliberately disabled OAuth check
  (``--no-oauth`` / ``--non-interactive``) is also ``n/a``; any other
  missing credential is ``skipped``.

  Args:
    ctx (RunContext): Run context (profile, secrets, minted key).
    chk (Check): Check about to run.

  Returns:
    tuple[str, str] | None: ``(severity, reason)`` or ``None`` when the
    check can run.

  Examples:
    >>> _role_gap(ctx, chk)  # doctest: +SKIP
  """
  cfg = ctx.config
  if cfg.profile == "non-staff" and (
    chk.staff_only or "operator" in chk.needs_roles
  ):
    return ("n/a", "staff check; profile non-staff")
  for role in sorted(chk.needs_roles):
    if role == "operator" and not ctx.secrets.operator_key:
      return ("skipped", "no operator key on stdin")
    if role == "nonstaff" and not (ctx.secrets.test_key or ctx.minted_key):
      return ("skipped", "no non-staff test key available")
    if role == "oauth":
      if cfg.no_oauth or cfg.non_interactive:
        return ("n/a", "OAuth check disabled for this run")
      if not ctx.secrets.sessionid:
        return ("skipped", "no pasted sessionid on stdin")
  return None


def _gap_finding(chk: Check, severity: str, reason: str) -> Finding:
  """Build the single finding recorded for a check that did not run.

  Args:
    chk (Check): The check.
    severity (str): ``n/a`` or ``skipped``.
    reason (str): Why it did not run.

  Returns:
    Finding: Finding with the check's id, layer and coverage.

  Examples:
    >>> _gap_finding(chk, "n/a", "staff")  # doctest: +SKIP
  """
  return Finding(
    id=chk.id,
    severity=severity,
    layer=chk.layer,
    why_live=chk.why_live,
    message=reason,
    covers=[*chk.covers_routes, *chk.covers_views],
  )


def run_checks(ctx: RunContext, checks: dict[str, Check]) -> None:
  """Run every check for ``ctx.config.tier`` in order, emitting findings.

  Per check: profile/credential gaps give one ``n/a`` or ``skipped``
  finding; a check that yields nothing gets one ``info`` finding; a network
  failure after the client's retry is a ``fail`` (``fault_layer=api_error``)
  carrying the failed request's url, role, timing and repro when known;
  any other exception is a ``fail`` in layer ``harness``; once the request
  cap is hit every remaining check is ``skipped``. ``HarnessError``
  propagates (exit 3). Findings without ``covers`` inherit the check's.

  Args:
    ctx (RunContext): Run context; findings go to ``ctx.emit``.
    checks (dict[str, Check]): Registry to run.

  Returns:
    None

  Raises:
    HarnessError: Propagated from a check body.

  Examples:
    >>> run_checks(ctx, load_all_checks())  # doctest: +SKIP
  """
  from site_smoke.checks.api import repro_curl
  from site_smoke.client import CapExceeded, failed_request

  cap_hit = False
  for chk in select_checks(checks, ctx.config.tier):
    gap = _role_gap(ctx, chk)
    if gap is None and cap_hit:
      gap = ("skipped", "request cap reached before this check")
    if gap is not None:
      ctx.emit(_gap_finding(chk, *gap))
      continue
    covers = [*chk.covers_routes, *chk.covers_views]
    started = time.perf_counter()
    used_before = ctx.limiter.used
    emitted = 0
    try:
      for finding in chk.fn(ctx):
        if not finding.covers:
          finding.covers = list(covers)
        ctx.emit(finding)
        emitted += 1
    except HarnessError:
      raise
    except CapExceeded as exc:
      cap_hit = True
      ctx.emit(_gap_finding(chk, "skipped", f"request cap reached: {exc}"))
      emitted += 1
    except requests.RequestException as exc:
      sent = failed_request(exc)
      where = f" ({sent.method} {sent.url})" if sent else ""
      failed = _gap_finding(chk, "fail", f"network error{where}: {exc}")
      failed.id = f"{chk.id}-NETWORK"
      failed.fault_layer = "api_error"
      if sent is not None:
        failed.url = sent.url
        failed.role = sent.role
        failed.timing_ms = sent.elapsed_ms
        failed.repro = repro_curl(sent.method, sent.url, sent.role)
      ctx.emit(failed)
      emitted += 1
    except Exception as exc:  # one broken check must not stop the run
      crashed = _gap_finding(
        chk, "fail", f"check crashed: {type(exc).__name__}: {exc}"
      )
      crashed.id = f"{chk.id}-CRASH"
      crashed.layer = "harness"
      ctx.emit(crashed)
      emitted += 1
    if emitted == 0:
      ctx.emit(_gap_finding(chk, "info", "ran; no findings"))
    ctx.timings.append(
      {
        "kind": "check",
        "name": chk.id,
        "ms": round((time.perf_counter() - started) * 1000, 1),
        "requests": ctx.limiter.used - used_before,
      }
    )
