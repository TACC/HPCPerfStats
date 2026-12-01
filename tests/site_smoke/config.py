"""Run configuration, in-memory secrets and the per-run context object.

Attributes:
  HARNESS_DIR (Path): Directory of the ``site_smoke`` package (JSON data
    files live beside the modules).
  PAGE_MAP_PATH (Path): ``page_map.json`` path.
  PROFILES (tuple[str, ...]): Allowed ``RunConfig.profile`` values.
  IMAGE_MATCH_VALUES (tuple[str, ...]): Allowed ``RunConfig.image_match``.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any
from urllib.parse import urlsplit

from site_smoke.finding import Finding, HarnessError

if TYPE_CHECKING:
  import requests

  from site_smoke.client import Limiter, RoleClient
  from site_smoke.samples import Samples

HARNESS_DIR = Path(__file__).resolve().parent
PAGE_MAP_PATH = HARNESS_DIR / "page_map.json"
PROFILES = ("full", "non-staff")
IMAGE_MATCH_VALUES = ("match", "mismatch", "unknown")


@dataclass
class RunConfig:
  """Everything the CLI was told about this run (no secrets).

  Attributes:
    base_url (str): Public site URL, ``https://<server>``.
    tier (str): ``smoke`` or ``deep``.
    profile (str): ``full`` or ``non-staff``.
    seed (int): Sampler seed (``--seed`` replays a run).
    report_dir (Path): Report directory inside the container.
    checkout_commit (str): ``git rev-parse HEAD`` of the checkout.
    web_image_id (str): Image ID of the running web container.
    image_match (str): Wrapper verdict on the smoke image label vs the web
      image: ``match``, ``mismatch`` or ``unknown``.
    containers (dict[str, str]): ``{"web": ..., "db": ..., "proxy": ...}``
      podman names discovered by the wrapper.
    max_requests (int): Request cap incl. browser sub-requests.
    expensive_rps (float): Expensive-read rate limit.
    plot_poll_jobs (int): Sampled jobs whose plots are polled.
    max_days (int): Days with jobs sampled.
    max_jobs_per_day (int): Jobs sampled per day.
    max_pages (int): C5 page-sum depth; off when 0.
    allow_writes (bool): Run side-effect routes.
    ca_file (str | None): CA bundle for the self-test; TLS verify always on.
    allow_foreign_host (bool): Skip the own-host check.
    no_oauth (bool): Skip the real OAuth check.
    non_interactive (bool): No secrets are typed (unattended runs).
    remint (bool): Rotate the non-staff test key.
    preflight_only (bool): Run preflight and stop.
    mint_only (bool): Run preflight and auth bootstrap (which mints or
      rotates the non-staff test key), then stop.
    proxy_ip (str | None): Proxy container IP the public hostname maps to
      when the public path is unreachable.
  """

  base_url: str
  tier: str
  profile: str
  seed: int
  report_dir: Path
  checkout_commit: str
  web_image_id: str
  image_match: str
  containers: dict[str, str]
  max_requests: int
  expensive_rps: float = 2.0
  plot_poll_jobs: int = 2
  max_days: int = 1
  max_jobs_per_day: int = 1
  max_pages: int = 0
  allow_writes: bool = False
  ca_file: str | None = None
  allow_foreign_host: bool = False
  no_oauth: bool = False
  non_interactive: bool = False
  remint: bool = False
  preflight_only: bool = False
  mint_only: bool = False
  proxy_ip: str | None = None

  @property
  def hostname(self) -> str:
    """Return the lower-case hostname of ``base_url``.

    Returns:
      str: Hostname without port; empty when ``base_url`` has none.

    Examples:
      >>> RunConfig(
      ...   "https://Site.Example:8443",
      ...   "smoke",
      ...   "full",
      ...   1,
      ...   Path("/r"),
      ...   "c",
      ...   "i",
      ...   "match",
      ...   {},
      ...   300,
      ... ).hostname
      'site.example'
    """
    return (urlsplit(self.base_url).hostname or "").lower()


@dataclass(repr=False)
class Secrets:
  """Credentials read from stdin frames; kept in memory only.

  ``repr`` shows only which secrets are present, never their values.

  Attributes:
    operator_key (str | None): Operator (staff) API key.
    sessionid (str | None): Pasted browser ``sessionid`` for the OAuth check.
    test_key (str | None): Stored non-staff test key.
  """

  operator_key: str | None = None
  sessionid: str | None = None
  test_key: str | None = None

  def __repr__(self) -> str:
    """Describe which secrets are set without revealing any value.

    Returns:
      str: ``Secrets(operator_key=<set>, sessionid=<absent>, ...)``.

    Examples:
      >>> Secrets(operator_key="k")
      Secrets(operator_key=<set>, sessionid=<absent>, test_key=<absent>)
    """
    parts = [
      f"{name}={'<set>' if getattr(self, name) else '<absent>'}"
      for name in ("operator_key", "sessionid", "test_key")
    ]
    return f"Secrets({', '.join(parts)})"

  def values(self) -> list[str]:
    """Return every non-empty secret value (for redaction).

    Returns:
      list[str]: Values in field order.

    Examples:
      >>> Secrets(operator_key="k", test_key="t").values()
      ['k', 't']
    """
    return [v for v in (self.operator_key, self.sessionid, self.test_key) if v]


def load_page_map(path: Path = PAGE_MAP_PATH) -> dict:
  """Load ``page_map.json`` (views, URL patterns, ready signals).

  Args:
    path (Path): JSON file to read.

  Returns:
    dict: Parsed page map with a ``views`` mapping.

  Raises:
    HarnessError: ``HARNESS-PAGE-MAP`` when the file is missing or has no
      ``views`` object.

  Examples:
    >>> sorted(load_page_map()["views"])[:2]
    ['adminMonitor', 'hostDetail']
  """
  try:
    data = json.loads(path.read_text(encoding="utf-8"))
  except (OSError, ValueError) as exc:
    raise HarnessError("HARNESS-PAGE-MAP", f"{path}: {exc}") from exc
  if not isinstance(data.get("views"), dict) or not data["views"]:
    raise HarnessError("HARNESS-PAGE-MAP", f"{path}: no views object")
  return data


def own_host_matches(base_url: str, server_name: str | None) -> bool:
  """Say whether ``base_url`` targets the host named in the image INI.

  Args:
    base_url (str): ``--base-url`` value.
    server_name (str | None): First ``[DEFAULT] server`` from the image INI
      (may carry a scheme or port, which are ignored).

  Returns:
    bool: True when both hostnames are equal, case-insensitively.

  Examples:
    >>> own_host_matches("https://stats.example/", "STATS.example")
    True
    >>> own_host_matches("https://evil.example", "stats.example")
    False
  """
  if not server_name:
    return False
  first = server_name.split(",")[0].strip()
  if "://" not in first:
    first = f"//{first}"
  want = (urlsplit(first).hostname or "").lower()
  got = (urlsplit(base_url).hostname or "").lower()
  return bool(got) and got == want


def enforce_own_host(config: RunConfig, server_name: str | None) -> None:
  """Refuse to test a host other than this deployment's own server.

  Args:
    config (RunConfig): Run config (``base_url``, ``allow_foreign_host``).
    server_name (str | None): ``[DEFAULT] server`` from the image INI.

  Returns:
    None

  Raises:
    HarnessError: ``PREFLIGHT-FOREIGN-HOST`` unless the hosts match or
      ``--allow-foreign-host`` was given.

  Examples:
    >>> enforce_own_host(cfg, "stats.example")  # doctest: +SKIP
  """
  if config.allow_foreign_host or own_host_matches(
    config.base_url, server_name
  ):
    return
  raise HarnessError(
    "PREFLIGHT-FOREIGN-HOST",
    f"--base-url host {config.hostname!r} is not this deployment's server "
    f"{server_name!r}; pass --allow-foreign-host only for the self-test",
  )


class RunContext:
  """Mutable state of one run, handed to every check.

  Attributes:
    config (RunConfig): Run configuration.
    secrets (Secrets): In-memory credentials.
    findings (list[Finding]): Findings emitted so far, in order.
    clients (dict[str, RoleClient]): Role clients created by
      ``client_for``.
    limiter (Limiter): Shared request limiter and cap.
    budgets (dict): Parsed ``budgets.json``.
    page_map (dict): Parsed ``page_map.json``.
    truth (Any): ``site_smoke.truth_db.TruthDB`` once opened, else None.
    samples (Samples | None): Sampler output.
    browser (Any): ``site_smoke.browser.BrowserSession`` once started.
    minted_key (str | None): Non-staff key minted this run.
    session_identity (dict | None): ``/api/session/`` JSON per role.
    timings (list[dict]): ``{"kind", "name", "ms"}`` rows for the report.
    side_effects (list[str]): Writes this run performed, for the header.
    stdout (IO[str]): Protocol stream (never human text).
    stderr (IO[str]): Human progress stream.
    adapter_factory (Callable[[], requests.adapters.BaseAdapter] | None):
      Transport override for unit tests; real HTTP when None.
    _minted_sent (bool): Whether the ``minted-key`` line was written.
  """

  def __init__(
    self,
    config: RunConfig,
    secrets: Secrets,
    *,
    stdout: IO[str] | None = None,
    stderr: IO[str] | None = None,
    budgets: dict | None = None,
    page_map: dict | None = None,
    adapter_factory: Callable[[], requests.adapters.BaseAdapter] | None = None,
  ) -> None:
    """Create the context and its shared limiter.

    Args:
      config (RunConfig): Run configuration.
      secrets (Secrets): Credentials from stdin.
      stdout (IO[str] | None): Protocol stream; ``sys.stdout`` when None.
      stderr (IO[str] | None): Progress stream; ``sys.stderr`` when None.
      budgets (dict | None): Parsed budgets; empty dict when None.
      page_map (dict | None): Parsed page map; empty dict when None.
      adapter_factory (Callable[[], requests.adapters.BaseAdapter] | None):
        Transport factory for unit tests.

    Returns:
      None

    Examples:
      >>> RunContext(cfg, Secrets())  # doctest: +SKIP
    """
    from site_smoke.client import Limiter

    self.config = config
    self.secrets = secrets
    self.findings: list[Finding] = []
    self.clients: dict[str, RoleClient] = {}
    self.limiter: Limiter = Limiter(
      config.max_requests, expensive_rps=config.expensive_rps
    )
    self.budgets: dict = budgets if budgets is not None else {}
    self.page_map: dict = page_map if page_map is not None else {}
    self.truth: Any = None
    self.samples: Samples | None = None
    self.browser: Any = None
    self.minted_key: str | None = None
    self.session_identity: dict | None = None
    self.timings: list[dict] = []
    self.side_effects: list[str] = []
    self.stdout: IO[str] = stdout if stdout is not None else sys.stdout
    self.stderr: IO[str] = stderr if stderr is not None else sys.stderr
    self.adapter_factory = adapter_factory
    self._minted_sent = False

  def set_proxy_ip(self, ip: str) -> None:
    """Route the public hostname to ``ip`` for every client from now on.

    Called by preflight when the public path is unreachable. Existing role
    clients are closed and dropped so the next ``client_for`` builds them
    with the ``HostResolverAdapter``; preflight runs before any role jar
    holds a session, so nothing worth keeping is lost.

    Args:
      ip (str): Proxy container IP.

    Returns:
      None

    Examples:
      >>> ctx.set_proxy_ip("10.89.0.5")  # doctest: +SKIP
    """
    self.config.proxy_ip = ip
    for client in self.clients.values():
      client.session.close()
    self.clients.clear()

  def emit(self, finding: Finding) -> None:
    """Validate and record one finding.

    Args:
      finding (Finding): Finding to append.

    Returns:
      None

    Raises:
      ValueError: When the finding has an invalid enumerated field.

    Examples:
      >>> ctx.emit(Finding("X", "info", "api", "edge"))  # doctest: +SKIP
    """
    finding.validate()
    self.findings.append(finding)

  def client_for(self, role: str) -> RoleClient:
    """Return the role's client, creating it (and its own jar) on first use.

    Args:
      role (str): ``anon``, ``operator``, ``nonstaff`` or ``oauth``.

    Returns:
      RoleClient: Client whose cookie jar belongs to ``role`` only.

    Raises:
      ValueError: For an unknown role.

    Examples:
      >>> ctx.client_for("anon").role  # doctest: +SKIP
      'anon'
    """
    from site_smoke.client import RoleClient
    from site_smoke.registry import ROLES

    if role not in ROLES:
      raise ValueError(f"unknown role {role!r}")
    if role not in self.clients:
      adapter = self.adapter_factory() if self.adapter_factory else None
      self.clients[role] = RoleClient(
        role, self.config, self.limiter, adapter=adapter
      )
    return self.clients[role]

  def protocol(self, kind: str, value: str) -> None:
    """Write one ``HPC-SMOKE`` protocol line to stdout.

    Args:
      kind (str): ``minted-key``, ``report`` or ``exit``.
      value (str): Single-line value.

    Returns:
      None

    Raises:
      ValueError: On a second ``minted-key`` line or a bad kind/value.

    Examples:
      >>> ctx.protocol("exit", "0")  # doctest: +SKIP
    """
    from site_smoke.frames import emit_protocol

    if kind == "minted-key":
      if self._minted_sent:
        raise ValueError("minted-key may be written at most once")
      self._minted_sent = True
    emit_protocol(self.stdout, kind, value)

  def log(self, message: str) -> None:
    """Write one redacted progress line to stderr.

    Args:
      message (str): Human progress text.

    Returns:
      None

    Examples:
      >>> ctx.log("preflight ok")  # doctest: +SKIP
    """
    from site_smoke.redact import redact

    print(
      redact(f"site_smoke: {message}", self.all_secret_values()),
      file=self.stderr,
      flush=True,
    )

  def all_secret_values(self) -> list[str]:
    """Return the stdin secret values plus the key minted this run.

    Returns:
      list[str]: Every non-empty secret value, for ``redact``.

    Examples:
      >>> ctx.all_secret_values()  # doctest: +SKIP
    """
    minted = [self.minted_key] if self.minted_key else []
    return [*self.secrets.values(), *minted]
