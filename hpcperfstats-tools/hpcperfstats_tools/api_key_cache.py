"""
Shared API key file cache for HPCPerfStats CLIs.

Attributes:
  API_KEY_CACHE: Path used for load/save of cached API keys (I/O only).
"""

from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path

API_KEY_CACHE = Path.home() / ".hpcperfstats-api"


def load_cached_api_key(api_url: str) -> str | None:
  """
  Load API key for api_url from ~/.hpcperfstats-api if present.

  Supported formats:
  - Single line file with just the key (applies to all URLs)
  - One mapping per line: '<base_url> <key>'
  Lines starting with '#' are ignored.

  Args:
    api_url (str): String for api url.

  Returns:
    Optional[str]: Optional[str] - the result, or None when unavailable.

  Examples:
    >>> load_cached_api_key("x")  # doctest: +SKIP
  """
  if not API_KEY_CACHE.exists():
    return None
  try:
    text = API_KEY_CACHE.read_text(encoding="utf-8")
  except OSError:
    return None
  lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
  if not lines:
    return None
  if len(lines) == 1 and " " not in lines[0]:
    return lines[0]
  base = api_url.rstrip("/")
  for line in lines:
    if line.startswith("#"):
      continue
    parts = line.split(None, 1)
    if len(parts) != 2:
      continue
    url, key = parts
    if url.rstrip("/") == base:
      return key
  return None


def save_cached_api_key(api_url: str, api_key: str) -> None:
  """
  Persist API key for api_url into ~/.hpcperfstats-api.

  Args:
    api_url (str): String for api url.
    api_key (str): String for api key.

  Returns:
    None

  Examples:
    >>> save_cached_api_key("x", "x")  # doctest: +SKIP
  """
  base = api_url.rstrip("/")
  lines = []
  if API_KEY_CACHE.exists():
    try:
      existing = API_KEY_CACHE.read_text(encoding="utf-8")
      lines = existing.splitlines()
    except OSError:
      lines = []
  # Remove any previous mapping for this URL and any legacy single-key lines
  new_lines = []
  for line in lines:
    if not line.strip():
      continue
    if line.lstrip().startswith("#"):
      new_lines.append(line)
      continue
    parts = line.split(None, 1)
    # Drop legacy single-key lines (no URL) or old mapping for this base URL
    if len(parts) == 1:
      continue
    if len(parts) == 2 and parts[0].rstrip("/") == base:
      continue
    new_lines.append(line)
  new_lines.append(f"{base} {api_key}")
  with contextlib.suppress(OSError):
    # Failing to cache should not break the CLI.
    API_KEY_CACHE.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def resolve_api_key(
  api_url: str, api_key: str | None, from_stdin: bool
) -> tuple[str | None, str | None]:
  """
  Pick the API key: the first stdin line, else ``--api-key``, else the cache.

  A key from stdin never appears in argv or the environment; callers must
  not cache it (``source == "stdin"``).

  Args:
    api_url (str): API base URL, used to look up a cached key.
    api_key (str | None): Key given with ``--api-key``, or None.
    from_stdin (bool): True when ``--api-key-stdin`` was given.

  Returns:
    tuple[str | None, str | None]: The key and its source (``"stdin"``,
    ``"argument"`` or ``"cache"``), or ``(None, None)`` when there is none.

  Raises:
    ValueError: ``from_stdin`` is set and stdin holds no key.

  Examples:
    >>> resolve_api_key("http://x/api/", "k", False)
    ('k', 'argument')
  """
  if from_stdin:
    key = sys.stdin.readline().strip()
    if not key:
      raise ValueError("--api-key-stdin: no API key on stdin")
    return key, "stdin"
  if api_key:
    return api_key, "argument"
  cached = load_cached_api_key(api_url)
  return cached, "cache" if cached else None


def api_key_help_url(api_url: str) -> str:
  """
  Best-effort URL of the browsable page where the user can create an API key.

  Prefer env override HPCPERF_API_KEY_URL; otherwise strip /api/ and point
  to /api-key/.

  Args:
    api_url (str): String for api url.

  Returns:
    str: str produced by this call.

  Examples:
    >>> api_key_help_url("x")  # doctest: +SKIP
  """
  override = os.environ.get("HPCPERF_API_KEY_URL")
  if override:
    return override
  root = api_url
  if "/api/" in root:
    root = root.split("/api/", 1)[0]
  root = root.rstrip("/")
  return root + "/api-key/"
