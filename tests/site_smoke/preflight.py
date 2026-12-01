"""Container-side preflight: own host, public path, OAuth callback, commit.

Runs before any role is bootstrapped (CLI integration point 1). DB
reachability belongs to ``site_smoke.truth_db.open_truth`` and the Chromium
launch to ``site_smoke.browser``; this module covers the HTTP side.

Order matters: the own-host check runs before the first request, so a
mistyped ``--base-url`` never receives the operator key.

Attributes:
  PROBE_PATH (str): Path requested to prove the site answers.
  OAUTH_CALLBACK_SLASHLESS (str): The ``redirect_uri`` form ``oauth2.py``
    sends to Tapis (no trailing slash).
  PROXY_SERVICE (str): Compose service name of the nginx proxy.
  COMMIT_MIN_PREFIX (int): Shortest commit prefix compared.
"""

from __future__ import annotations

import socket
from urllib.parse import urlsplit

import requests

from site_smoke import auth
from site_smoke.config import RunContext, enforce_own_host
from site_smoke.finding import Finding, HarnessError

PROBE_PATH = "/"
OAUTH_CALLBACK_SLASHLESS = "/oauth_callback"
PROXY_SERVICE = "proxy"
COMMIT_MIN_PREFIX = 7


def ini_server_name() -> str | None:
  """Read the first ``[DEFAULT] server`` from the image INI.

  Uses the product conf parser, the same source ``oauth2.py`` builds its
  ``redirect_uri`` from.

  Returns:
    str | None: First server name, or None when unset.

  Examples:
    >>> ini_server_name()  # doctest: +SKIP
    'stats.example'
  """
  import hpcperfstats.dbload.lib.conf_parser as cfg

  value = cfg.get_server_name()
  return str(value).split(",")[0].strip() if value else None


def resolve_host(name: str) -> str:
  """Resolve a container or service name on the compose network.

  Args:
    name (str): DNS name (``hpcperfstats_proxy_1``, ``proxy``).

  Returns:
    str: First IPv4 address.

  Raises:
    OSError: When the name does not resolve.

  Examples:
    >>> resolve_host("localhost")
    '127.0.0.1'
  """
  return socket.gethostbyname(name)


def proxy_ip_candidates(containers: dict[str, str]) -> list[str]:
  """List the names that may resolve to the proxy container, in order.

  Args:
    containers (dict[str, str]): ``--containers`` mapping from the wrapper.

  Returns:
    list[str]: Discovered proxy container name first, then the compose
    service name, without duplicates.

  Examples:
    >>> proxy_ip_candidates({"proxy": "hpcperfstats_proxy_1"})
    ['hpcperfstats_proxy_1', 'proxy']
    >>> proxy_ip_candidates({})
    ['proxy']
  """
  names = [containers.get("proxy") or "", PROXY_SERVICE]
  return list(dict.fromkeys(n for n in names if n))


def commits_match(a: str | None, b: str | None) -> bool | None:
  """Compare two commit ids, allowing one to be an abbreviation.

  Args:
    a (str | None): First commit (full or abbreviated).
    b (str | None): Second commit.

  Returns:
    bool | None: None when either is unknown or shorter than
    ``COMMIT_MIN_PREFIX``; otherwise whether the common prefix is equal.

  Examples:
    >>> commits_match("8a0d2e83", "8a0d2e83ffee")
    True
    >>> commits_match("8a0d2e83", "1234567")
    False
    >>> commits_match(None, "8a0d2e83") is None
    True
  """
  a = (a or "").strip().lower()
  b = (b or "").strip().lower()
  n = min(len(a), len(b))
  if n < COMMIT_MIN_PREFIX:
    return None
  return a[:n] == b[:n]


def deploy_skew_finding(checkout: str, identity: dict | None) -> Finding:
  """Build ``DEPLOY-SKEW`` from the checkout commit and the staff session.

  The wrapper owns the authoritative comparison; the container records
  the same verdict so a ``--preflight`` report carries it too.

  Args:
    checkout (str): ``git rev-parse HEAD`` passed in by the wrapper.
    identity (dict | None): Staff ``/api/session/`` JSON, or None.

  Returns:
    Finding: ``info`` on a match or when unknown (no ``build.commit`` in
    the session, no staff session), ``warn`` when the commits differ.

  Examples:
    >>> deploy_skew_finding(
    ...   "8a0d2e83", {"build": {"commit": "8a0d2e83"}}
    ... ).severity
    'info'
    >>> deploy_skew_finding(
    ...   "8a0d2e83", {"build": {"commit": "deadbeef"}}
    ... ).severity
    'warn'
  """
  build = (identity or {}).get("build")
  deployed = build.get("commit") if isinstance(build, dict) else None
  verdict = commits_match(checkout, deployed)
  if verdict is None:
    reason = (
      "no staff session" if identity is None else "H1 build.commit absent"
    )
    severity, message = "info", f"deployed commit unknown ({reason})"
  elif verdict:
    severity, message = "info", "deployed commit equals the checkout HEAD"
  else:
    severity, message = "warn", "deployed commit differs from checkout HEAD"
  return Finding(
    id="DEPLOY-SKEW",
    severity=severity,
    layer="deploy",
    why_live="deploy-skew",
    message=message,
    expected=checkout or None,
    actual=deployed,
  )


def oauth_callback_finding(status: int, location: str | None) -> Finding:
  """Classify ``GET /oauth_callback`` (the slashless ``redirect_uri``).

  ``oauth2.py`` sends Tapis a ``redirect_uri`` without the trailing slash
  while nginx only has ``location = /oauth_callback/``. A redirect to the
  slash form costs one hop (info); a 404 means a real login cannot finish.

  Args:
    status (int): HTTP status.
    location (str | None): ``Location`` header.

  Returns:
    Finding: ``PREFLIGHT-OAUTH-CALLBACK`` with severity info (redirect to
    ``/oauth_callback/``), fail (404) or warn (anything else).

  Examples:
    >>> oauth_callback_finding(301, "https://h/oauth_callback/").severity
    'info'
    >>> oauth_callback_finding(404, None).severity
    'fail'
  """
  target = urlsplit(location or "").path
  if status in (301, 302, 307, 308) and target == "/oauth_callback/":
    severity = "info"
    message = "slashless OAuth redirect_uri redirects to /oauth_callback/"
  elif status == 404:
    severity = "fail"
    message = (
      "slashless OAuth redirect_uri gets 404: a real Tapis login cannot "
      "complete (oauth2.py drops the slash; nginx has only "
      "location = /oauth_callback/)"
    )
  else:
    severity = "warn"
    message = f"unexpected answer to GET {OAUTH_CALLBACK_SLASHLESS}"
  return Finding(
    id="PREFLIGHT-OAUTH-CALLBACK",
    severity=severity,
    layer="preflight",
    why_live="real-auth",
    message=message,
    expected="301/302 to /oauth_callback/",
    actual={"status": status, "location": location},
    http_status=status,
    suspect_files=[
      "hpcperfstats/site/lib/machine/oauth2.py",
      "services-conf/nginx-static-files.conf",
    ],
  )


def _probe(ctx: RunContext) -> int:
  """Request ``PROBE_PATH`` anonymously and return the status.

  Args:
    ctx (RunContext): Run context.

  Returns:
    int: HTTP status of any answer.

  Raises:
    HarnessError: ``PREFLIGHT-TLS`` on a TLS error (always fatal).
    requests.ConnectionError: When nothing answers.
    requests.Timeout: When the connection hangs.

  Examples:
    >>> _probe(ctx)  # doctest: +SKIP
    302
  """
  try:
    return ctx.client_for("anon").get(PROBE_PATH).status
  except requests.exceptions.SSLError as exc:
    raise HarnessError(
      "PREFLIGHT-TLS",
      f"TLS error reaching {ctx.config.base_url}: {exc}",
    ) from exc


def _map_to_proxy(ctx: RunContext) -> str:
  """Resolve the proxy container and route the public hostname to it.

  Args:
    ctx (RunContext): Run context.

  Returns:
    str: The proxy IP now in ``ctx.config.proxy_ip``.

  Raises:
    HarnessError: ``PREFLIGHT-UNREACHABLE`` when no candidate resolves.

  Examples:
    >>> _map_to_proxy(ctx)  # doctest: +SKIP
    '10.89.0.5'
  """
  tried = []
  for name in proxy_ip_candidates(ctx.config.containers):
    try:
      ip = resolve_host(name)
    except OSError as exc:
      tried.append(f"{name}: {exc}")
      continue
    ctx.set_proxy_ip(ip)
    return ip
  raise HarnessError(
    "PREFLIGHT-UNREACHABLE",
    f"{ctx.config.base_url} is unreachable from the container and no "
    f"proxy name resolved ({'; '.join(tried)})",
  )


def check_public_path(ctx: RunContext) -> None:
  """Prove the site answers, falling back to the proxy container IP.

  The fallback keeps the real hostname for TLS, SNI, ``Host`` and cookies
  (``HostResolverAdapter``) and records ``EDGE-PATH-NOT-TESTED`` as warn.

  Args:
    ctx (RunContext): Run context.

  Returns:
    None

  Raises:
    HarnessError: ``PREFLIGHT-TLS`` or ``PREFLIGHT-UNREACHABLE``.

  Examples:
    >>> check_public_path(ctx)  # doctest: +SKIP
  """
  cfg = ctx.config
  via = "public path"
  if not cfg.proxy_ip:
    try:
      status = _probe(ctx)
    except (requests.ConnectionError, requests.Timeout) as exc:
      ctx.log(f"public URL unreachable ({type(exc).__name__}); trying proxy")
      _map_to_proxy(ctx)
  if cfg.proxy_ip:
    via = f"proxy container IP {cfg.proxy_ip}"
    try:
      status = _probe(ctx)
    except (requests.ConnectionError, requests.Timeout) as exc:
      raise HarnessError(
        "PREFLIGHT-UNREACHABLE",
        f"{cfg.base_url} unreachable via {via}: {type(exc).__name__}",
      ) from exc
    ctx.emit(
      Finding(
        id="EDGE-PATH-NOT-TESTED",
        severity="warn",
        layer="edge",
        why_live="edge",
        message=f"public path not exercised; requests go to {via} with "
        f"Host/SNI {cfg.hostname}",
        actual={"proxy_ip": cfg.proxy_ip},
      )
    )
  ctx.emit(
    Finding(
      id="PREFLIGHT-PUBLIC-URL",
      severity="info",
      layer="preflight",
      why_live="edge",
      message=f"{cfg.base_url} answered HTTP {status} via {via}",
      url=cfg.base_url,
      http_status=status,
    )
  )


def check_own_host(ctx: RunContext) -> None:
  """Refuse a ``--base-url`` that is not this deployment's own server.

  Args:
    ctx (RunContext): Run context.

  Returns:
    None

  Raises:
    HarnessError: ``PREFLIGHT-FOREIGN-HOST`` (via ``enforce_own_host``) or
      ``PREFLIGHT-INI`` when the INI cannot be read and the foreign-host
      override is off.

  Examples:
    >>> check_own_host(ctx)  # doctest: +SKIP
  """
  cfg = ctx.config
  try:
    server = ini_server_name()
  except Exception as exc:  # unreadable INI: cannot prove the host
    if not cfg.allow_foreign_host:
      raise HarnessError(
        "PREFLIGHT-INI",
        f"cannot read [DEFAULT] server from the image INI: {exc}",
      ) from exc
    server = None
  enforce_own_host(cfg, server)
  ctx.emit(
    Finding(
      id="PREFLIGHT-OWN-HOST",
      severity="info",
      layer="preflight",
      why_live="edge",
      message=(
        "foreign host allowed (--allow-foreign-host)"
        if cfg.allow_foreign_host
        else "base URL host equals the INI server"
      ),
      expected=server,
      actual=cfg.hostname,
    )
  )


def check_oauth_callback(ctx: RunContext) -> None:
  """Record status and ``Location`` of ``GET /oauth_callback``.

  Args:
    ctx (RunContext): Run context.

  Returns:
    None

  Examples:
    >>> check_oauth_callback(ctx)  # doctest: +SKIP
  """
  resp = ctx.client_for("anon").get(OAUTH_CALLBACK_SLASHLESS)
  finding = oauth_callback_finding(resp.status, resp.headers.get("Location"))
  finding.url = resp.url
  finding.request_id = resp.request_id
  ctx.emit(finding)


def run_preflight(ctx: RunContext) -> None:
  """Run the container-side HTTP preflight (CLI integration point 1).

  Own host, then public path (or proxy fallback), then the slashless
  OAuth callback, then the deployed commit from a staff session when the
  operator key is present and the profile is ``full``.

  Args:
    ctx (RunContext): Run context.

  Returns:
    None

  Raises:
    HarnessError: Blocking failures (foreign host, unreadable INI, TLS
      error, site unreachable, operator key rejected).

  Examples:
    >>> run_preflight(ctx)  # doctest: +SKIP
  """
  check_own_host(ctx)
  check_public_path(ctx)
  check_oauth_callback(ctx)
  identity = None
  if ctx.config.profile == "full" and ctx.secrets.operator_key:
    identity = auth.ensure_operator(ctx)
  ctx.emit(deploy_skew_finding(ctx.config.checkout_commit, identity))
