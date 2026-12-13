"""
Per-host monitor signature persisted in Valkey on ``$`` schema rotation.

listend parses ``$hpcperfstats`` / ``$uname`` / optional ``$build`` /
optional ``$cpu_counter_mode <effective> <requested> [rotated <G>]`` and
``!`` schema type names from the monitor banner, then SETs
``monitor_identity:{fqdn}``. Admin Monitor telemetry health joins those keys
for sampled hosts. Missing ``$build`` or ``$cpu_counter_mode`` (old RPMs) is
tolerated; a mode line without ``rotated <G>`` (monitors that do not
self-rotate counter groups) reads as one group. Modes are
``auto`` / ``reduced`` / ``full`` on x86 and Grace; archived banners (and
documents stored before the rename) say ``fit``, read as ``reduced``, and
older Grace monitors print an ``n/a`` effective mode.

Attributes:
  MONITOR_IDENTITY_KEY_PREFIX: Valkey key prefix before the FQDN.
  SCHEMA_TYPES_CAP: Max ``!`` type names stored per identity document.
  _LEGACY_CPU_COUNTER_MODES: Archived mode names -> current name.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping, Sequence
from typing import Any

MONITOR_IDENTITY_KEY_PREFIX = "monitor_identity:"
SCHEMA_TYPES_CAP = 200
_LEGACY_CPU_COUNTER_MODES = {"fit": "reduced"}


def monitor_identity_valkey_key(fqdn: str) -> str:
  """
  Return the Valkey key for a host's monitor identity document.

  Args:
    fqdn (str): Fully-qualified hostname (must contain a ``.``).

  Returns:
    str: ``monitor_identity:{fqdn}`` key string.

  Examples:
    >>> monitor_identity_valkey_key("c101-001.cluster.example")
    'monitor_identity:c101-001.cluster.example'
  """
  return f"{MONITOR_IDENTITY_KEY_PREFIX}{fqdn}"


def cpu_counter_mode_name(mode: str | None) -> str | None:
  """
  Current name of a ``$cpu_counter_mode`` value (archived ``fit`` is
  ``reduced``); other values, ``n/a`` and None pass through.

  Args:
    mode (str | None): Effective or requested mode from a banner or a
      stored identity document.

  Returns:
    str | None: ``reduced`` for ``fit``, else ``mode`` unchanged.

  Examples:
    >>> cpu_counter_mode_name("fit"), cpu_counter_mode_name("full")
    ('reduced', 'full')
    >>> cpu_counter_mode_name(None) is None
    True
  """
  return _LEGACY_CPU_COUNTER_MODES.get(mode, mode)


def cpu_counter_rotated_groups(fields: list[str]) -> int | None:
  """
  Core perf rotation group count ``G`` from ``$cpu_counter_mode`` fields.

  Args:
    fields (list[str]): Tokens after ``$cpu_counter_mode`` (``<eff> <req>``
      and, on self-rotating monitors, ``rotated <G>``).

  Returns:
    int | None: ``G``; 1 when the line has no ``rotated`` token (every
    counter set fits or the monitor predates self-rotation); None when the
    ``rotated`` value is missing or not a positive integer.

  Examples:
    >>> cpu_counter_rotated_groups(["reduced", "auto", "rotated", "3"])
    3
    >>> cpu_counter_rotated_groups(["full", "full"])
    1
    >>> cpu_counter_rotated_groups(["full", "full", "rotated"]) is None
    True
  """
  if "rotated" not in fields:
    return 1
  value = fields[fields.index("rotated") + 1 :][:1]
  if not value or not value[0].isdigit() or int(value[0]) < 1:
    return None
  return int(value[0])


def parse_monitor_identity_from_dollar_message(
  message: str,
  *,
  updated_at: int | None = None,
) -> dict[str, Any] | None:
  """
  Parse a monitor ``$`` schema-rotation payload into an identity mapping.

  Expects the listend ``$`` shape: first line starts with ``$``, second line
  is ``1 <fqdn>``, then property lines (``$hpcperfstats``, ``$uname``,
  optional ``$build`` and ``$cpu_counter_mode``) and ``!type ...`` schema
  lines. Old RPMs without ``$build`` still yield version / uname /
  schema_types; without ``$cpu_counter_mode`` both modes are None.

  Args:
    message (str): Full ``$`` rotation payload text.
    updated_at (int | None): Unix epoch for ``updated_at``; defaults to now.

  Returns:
    dict[str, Any] | None: Identity document with ``fqdn``,
    ``package_version``, ``uname``, ``capability_slug``,
    ``cpu_counter_mode_effective`` and ``cpu_counter_mode_requested`` (str or
    None; ``auto`` / ``reduced`` / ``full``, archived ``fit`` read as
    ``reduced``, ``n/a`` effective from older Grace monitors),
    ``cpu_counter_rotated_groups`` (core rotation group count from
    ``rotated <G>``, 1 without the token, None without the mode line),
    ``schema_types``, and ``updated_at``; or ``None`` when the payload is
    not a parseable ``$`` message with an FQDN host.

  Examples:
    >>> body = (
    ...   "$\\n1 node1.example.com\\n"
    ...   "$hpcperfstats 3.0\\n"
    ...   "$uname Linux aarch64 6.1.0 #1\\n"
    ...   "$build arch_aarch64_ver_3.0\\n"
    ...   "$cpu_counter_mode reduced auto rotated 3\\n"
    ...   "!host_cpu user,E system,E\\n"
    ... )
    >>> ident = parse_monitor_identity_from_dollar_message(
    ...   body, updated_at=1_700_000_000
    ... )
    >>> ident["fqdn"]
    'node1.example.com'
    >>> ident["package_version"]
    '3.0'
    >>> ident["capability_slug"]
    'arch_aarch64_ver_3.0'
    >>> ident["schema_types"]
    ['host_cpu']
    >>> ident["cpu_counter_mode_effective"], ident["cpu_counter_mode_requested"]
    ('reduced', 'auto')
    >>> ident["cpu_counter_rotated_groups"]
    3
  """
  if not message or message[0] != "$":
    return None
  lines = message.split("\n")
  if len(lines) < 2:
    return None
  host_parts = lines[1].split()
  if len(host_parts) < 2:
    return None
  fqdn = host_parts[1].strip()
  if not fqdn or "." not in fqdn:
    return None

  package_version: str | None = None
  uname: str | None = None
  capability_slug: str | None = None
  mode_effective: str | None = None
  mode_requested: str | None = None
  rotated_groups: int | None = None
  schema_types: list[str] = []
  seen_types: set[str] = set()

  for raw in lines[2:]:
    line = raw.strip()
    if not line:
      continue
    if line.startswith("$hpcperfstats"):
      parts = line.split(None, 1)
      if len(parts) >= 2:
        package_version = parts[1].strip() or None
      continue
    if line.startswith("$uname"):
      parts = line.split(None, 1)
      if len(parts) >= 2:
        uname = parts[1].strip() or None
      continue
    if line.startswith("$build"):
      parts = line.split(None, 1)
      if len(parts) >= 2:
        capability_slug = parts[1].strip() or None
      continue
    if line.startswith("$cpu_counter_mode"):
      fields = line.split()[1:]
      mode_effective, mode_requested = (
        cpu_counter_mode_name(m) for m in [*fields[:2], None, None][:2]
      )
      rotated_groups = cpu_counter_rotated_groups(fields)
      continue
    if line.startswith("!"):
      fields = line[1:].split()
      if not fields:
        continue
      type_name = fields[0].strip()
      if (
        type_name
        and type_name not in seen_types
        and len(schema_types) < SCHEMA_TYPES_CAP
      ):
        seen_types.add(type_name)
        schema_types.append(type_name)

  when = int(updated_at if updated_at is not None else time.time())
  return {
    "fqdn": fqdn,
    "package_version": package_version,
    "uname": uname,
    "capability_slug": capability_slug,
    "cpu_counter_mode_effective": mode_effective,
    "cpu_counter_mode_requested": mode_requested,
    "cpu_counter_rotated_groups": rotated_groups,
    "schema_types": schema_types,
    "updated_at": when,
  }


def set_monitor_identity(
  valkey_client: Any,
  identity: Mapping[str, Any],
  *,
  ttl_seconds: int,
) -> None:
  """
  Best-effort SET of ``monitor_identity:{fqdn}`` JSON with a TTL.

  Args:
    valkey_client (Any): valkey-py client with ``set(name, value, ex=...)``.
    identity (Mapping[str, Any]): Document from
      ``parse_monitor_identity_from_dollar_message`` (must include ``fqdn``).
    ttl_seconds (int): Valkey key TTL in seconds (aligned with
      ``recent_host``).

  Returns:
    None

  Examples:
    >>> class _R:
    ...   def set(self, name, value, ex=None):
    ...     self.last = (name, value, ex)
    >>> r = _R()
    >>> set_monitor_identity(
    ...   r,
    ...   {
    ...     "fqdn": "a.example.com",
    ...     "package_version": "1.0",
    ...     "uname": None,
    ...     "capability_slug": None,
    ...     "schema_types": [],
    ...     "updated_at": 1,
    ...   },
    ...   ttl_seconds=60,
    ... )
    >>> r.last[0]
    'monitor_identity:a.example.com'
  """
  fqdn = str(identity.get("fqdn") or "")
  if not fqdn or "." not in fqdn:
    return
  if valkey_client is None:
    return
  payload = {
    "fqdn": fqdn,
    "package_version": identity.get("package_version"),
    "uname": identity.get("uname"),
    "capability_slug": identity.get("capability_slug"),
    "cpu_counter_mode_effective": identity.get("cpu_counter_mode_effective"),
    "cpu_counter_mode_requested": identity.get("cpu_counter_mode_requested"),
    "cpu_counter_rotated_groups": identity.get("cpu_counter_rotated_groups"),
    "schema_types": list(identity.get("schema_types") or []),
    "updated_at": int(identity.get("updated_at") or time.time()),
  }
  valkey_client.set(
    monitor_identity_valkey_key(fqdn),
    json.dumps(payload, separators=(",", ":"), sort_keys=True),
    ex=max(1, int(ttl_seconds)),
  )


def load_monitor_identities_for_hosts(
  valkey_client: Any,
  fqdns: Sequence[str],
) -> list[dict[str, Any]]:
  """
  Load Valkey ``monitor_identity:*`` JSON documents for the given FQDNs.

  Missing keys and malformed JSON are skipped (callers may emit
  ``signature_absent`` findings for sampled hosts with no document). The
  mode fields come back under their current names (a document stored with
  ``fit`` reads ``reduced``).

  Args:
    valkey_client (Any): valkey-py client supporting ``get``, or ``None``.
    fqdns (Sequence[str]): Hostnames to look up.

  Returns:
    list[dict[str, Any]]: Parsed identity documents in ``fqdns`` order when
    present.

  Examples:
    >>> class _R:
    ...   def get(self, name):
    ...     return None
    >>> load_monitor_identities_for_hosts(_R(), ["a.example.com"])
    []
  """
  if valkey_client is None:
    return []
  out: list[dict[str, Any]] = []
  for fqdn in fqdns:
    host = str(fqdn or "")
    if not host or "." not in host:
      continue
    try:
      raw = valkey_client.get(monitor_identity_valkey_key(host))
    except Exception:
      continue
    if raw is None:
      continue
    if isinstance(raw, bytes):
      raw = raw.decode("utf-8", "replace")
    try:
      doc = json.loads(raw)
    except TypeError, ValueError:
      continue
    if not isinstance(doc, dict):
      continue
    doc.setdefault("fqdn", host)
    for key in ("cpu_counter_mode_effective", "cpu_counter_mode_requested"):
      if key in doc:
        doc[key] = cpu_counter_mode_name(doc[key])
    out.append(doc)
  return out
