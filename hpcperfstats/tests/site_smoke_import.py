"""Make the ``site_smoke`` harness importable from host tests, plus fakes.

The harness lives in ``tests/site_smoke/`` (bind-mounted into the
site_smoke container); host tests import this module first so that
``import site_smoke`` resolves to the checkout copy. It also provides the
network-free fakes the ``test_site_smoke_*`` modules share: a scripted
``requests`` transport and run-config / context factories.

Attributes:
  CHECKOUT_ROOT (Path): Git checkout root.
  HARNESS_PARENT (Path): ``<checkout>/tests``, inserted on ``sys.path``.
"""

from __future__ import annotations

import email.message
import io
import sys
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import requests
from requests.adapters import BaseAdapter

CHECKOUT_ROOT = Path(__file__).resolve().parents[2]
HARNESS_PARENT = CHECKOUT_ROOT / "tests"

if str(HARNESS_PARENT) not in sys.path:
  sys.path.insert(0, str(HARNESS_PARENT))


class FakeAdapter(BaseAdapter):
  """``requests`` transport that answers from a script instead of the network.

  Subclasses ``BaseAdapter`` (the transport interface ``requests.Session``
  mounts per URL prefix); ``send`` pops the next scripted reply.

  Attributes:
    replies (list): Each item is ``(status, headers, body)`` or an
      exception instance to raise; the last item repeats when exhausted.
    sent (list[requests.PreparedRequest]): Requests seen, in order.
  """

  def __init__(self, replies: list | None = None) -> None:
    """Store the reply script.

    Args:
      replies (list | None): Scripted replies; ``[(200, {}, "")]`` when
        None.

    Returns:
      None

    Examples:
      >>> len(FakeAdapter([(204, {}, "")]).replies)
      1
    """
    super().__init__()
    self.replies = list(replies or [(200, {}, "")])
    self.sent: list[requests.PreparedRequest] = []

  def send(
    self, request: requests.PreparedRequest, **kwargs: Any
  ) -> requests.Response:
    """Return (or raise) the next scripted reply for ``request``.

    Args:
      request (requests.PreparedRequest): Request the session sends.
      **kwargs (Any): ``BaseAdapter.send`` options (timeout, verify, ...);
        ignored.

    Returns:
      requests.Response: Response built from the script.

    Raises:
      Exception: A scripted exception instance.

    Examples:
      >>> FakeAdapter().send(
      ...   requests.Request("GET", "https://h/").prepare()
      ... ).status_code
      200
    """
    self.sent.append(request)
    reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
    if isinstance(reply, BaseException):
      raise reply
    status, headers, body = reply
    resp = requests.Response()
    resp.status_code = status
    resp.headers.update(headers)
    resp._content = body.encode("utf-8")
    resp.encoding = "utf-8"
    resp.url = request.url
    resp.request = request
    msg = email.message.Message()
    for name, value in headers.items():
      msg[name] = value
    # requests extracts Set-Cookie through raw._original_response.msg.
    resp.raw = types.SimpleNamespace(
      _original_response=types.SimpleNamespace(msg=msg)
    )
    return resp

  def close(self) -> None:
    """Release nothing (no connections are held).

    Returns:
      None

    Examples:
      >>> FakeAdapter().close()
    """


def make_config(tmp_path: Path, **overrides: Any) -> Any:
  """Build a ``RunConfig`` for tests with a report dir under ``tmp_path``.

  Args:
    tmp_path (Path): pytest temporary directory.
    **overrides (Any): ``RunConfig`` field values to replace.

  Returns:
    site_smoke.config.RunConfig: Smoke-tier, full-profile config.

  Examples:
    >>> make_config(Path("/tmp/x")).tier
    'smoke'
  """
  from site_smoke.config import RunConfig

  fields: dict[str, Any] = {
    "base_url": "https://stats.example",
    "tier": "smoke",
    "profile": "full",
    "seed": 7,
    "report_dir": tmp_path / "reports" / "20261130T150000Z",
    "checkout_commit": "8a0d2e83",
    "web_image_id": "ace83d3d2014" + "0" * 52,
    "image_match": "match",
    "containers": {
      "web": "hpcperfstats_web_1",
      "db": "hpcperfstats_db_1",
      "proxy": "hpcperfstats_proxy_1",
    },
    "max_requests": 300,
  }
  fields.update(overrides)
  return RunConfig(**fields)


def make_ctx(
  tmp_path: Path,
  *,
  secrets: Any = None,
  adapter_factory: Callable[[], BaseAdapter] | None = None,
  **overrides: Any,
) -> Any:
  """Build a ``RunContext`` with in-memory streams and the real data files.

  Args:
    tmp_path (Path): pytest temporary directory.
    secrets (Any): ``Secrets``; empty when None.
    adapter_factory (Callable[[], BaseAdapter] | None): Transport factory.
    **overrides (Any): ``RunConfig`` overrides.

  Returns:
    site_smoke.config.RunContext: Context whose ``stdout`` / ``stderr`` are
    ``io.StringIO`` objects.

  Examples:
    >>> make_ctx(Path("/tmp/x")).config.seed
    7
  """
  from site_smoke.config import RunContext, Secrets, load_page_map
  from site_smoke.policy import load_budgets

  return RunContext(
    make_config(tmp_path, **overrides),
    secrets if secrets is not None else Secrets(),
    stdout=io.StringIO(),
    stderr=io.StringIO(),
    budgets=load_budgets(),
    page_map=load_page_map(),
    adapter_factory=adapter_factory,
  )


def install_fake_stack(
  monkeypatch: Any,
  *,
  minted_key: str | None = None,
  check_fn: Callable[[Any], Any] | None = None,
  preflight: Callable[[Any], None] | None = None,
) -> list[str]:
  """Replace the other leaves' integration modules with recording fakes.

  Installs fake ``site_smoke.preflight``, ``auth``, ``truth_db``,
  ``sampler`` and ``browser`` modules, an empty ``CHECK_MODULES``, a
  registry holding one check that covers every route and page_map view, and
  a fixed live route list, so ``site_smoke.cli.main`` runs end to end
  without Django URL resolution, a database or the network.

  Args:
    monkeypatch (Any): pytest ``monkeypatch`` fixture.
    minted_key (str | None): Key the fake ``auth.bootstrap`` mints.
    check_fn (Callable[[Any], Any] | None): Body of the single registered
      check; yields nothing when None.
    preflight (Callable[[Any], None] | None): Fake ``run_preflight`` body.

  Returns:
    list[str]: Names of the integration calls, appended as they run.

  Examples:
    >>> install_fake_stack(monkeypatch)  # doctest: +SKIP
    []
  """
  import site_smoke.checks as checks_pkg
  from site_smoke import cli, registry
  from site_smoke.checks import coverage
  from site_smoke.config import load_page_map

  calls: list[str] = []

  def module(name: str, **funcs: Callable[[Any], None]) -> None:
    """Register a fake ``site_smoke.<name>`` module with recording funcs.

    Args:
      name (str): Module name under ``site_smoke``.
      **funcs (Callable[[Any], None]): Function name to body.

    Returns:
      None

    Examples:
      >>> module("sampler", build_samples=lambda ctx: None)  # doctest: +SKIP
    """
    mod = types.ModuleType(f"site_smoke.{name}")
    for func_name, body in funcs.items():

      def recorder(
        ctx: Any, _body: Callable[[Any], None] = body, _n: str = func_name
      ) -> None:
        """Record the call, then run the fake body.

        Args:
          ctx (Any): Run context.
          _body (Callable[[Any], None]): Bound fake body.
          _n (str): Bound function name.

        Returns:
          None

        Examples:
          >>> recorder(ctx)  # doctest: +SKIP
        """
        calls.append(_n)
        _body(ctx)

      setattr(mod, func_name, recorder)
    monkeypatch.setitem(sys.modules, f"site_smoke.{name}", mod)

  def bootstrap(ctx: Any) -> None:
    """Mint the configured key, as the real auth bootstrap would.

    Args:
      ctx (Any): Run context.

    Returns:
      None

    Examples:
      >>> bootstrap(ctx)  # doctest: +SKIP
    """
    ctx.minted_key = minted_key

  module("preflight", run_preflight=preflight or (lambda ctx: None))
  module("auth", bootstrap=bootstrap)
  module("truth_db", open_truth=lambda ctx: None)
  module("sampler", build_samples=lambda ctx: None)
  module("browser", close=lambda ctx: None)
  monkeypatch.setattr(checks_pkg, "CHECK_MODULES", ())
  monkeypatch.setattr(cli, "setup_django", lambda: None)
  routes = ["", "api/home/"]
  monkeypatch.setattr(coverage, "live_route_templates", lambda: list(routes))
  fake_registry: dict = {}
  registry.check(
    "FAKE-ALL",
    layer="api",
    why_live="real-data",
    covers_routes=tuple(routes),
    covers_views=tuple(load_page_map()["views"]),
    registry=fake_registry,
  )(check_fn or (lambda ctx: []))
  monkeypatch.setattr(registry, "REGISTRY", fake_registry)
  return calls
