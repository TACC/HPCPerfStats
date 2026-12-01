"""Redaction applied to everything the harness writes or prints.

Removes API keys (any 64-hex token and every known secret value),
``sessionid``, ``csrftoken``, ``access_token`` / ``refresh_token``, API-key
and cookie headers, and the OAuth ``code`` / ``state`` query parameters.

Attributes:
  REDACTED (str): Replacement marker.
  SECRET_DICT_KEYS (frozenset[str]): Lower-case mapping keys whose values
    are always replaced.
  _HEX64 (re.Pattern[str]): Bare 64-hex token (the API key format).
  _PARAM (re.Pattern[str]): ``name=value`` cookie or query pairs to blank.
  _HEADER (re.Pattern[str]): Credential-bearing header lines.
  _AUTH_SCHEME (re.Pattern[str]): ``Api-Key`` / ``Bearer`` credentials.
  _JSON_PAIR (re.Pattern[str]): ``"secret_key": "value"`` inside JSON text.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from site_smoke.config import Secrets

REDACTED = "<redacted>"
SECRET_DICT_KEYS = frozenset(
  {
    "sessionid",
    "csrftoken",
    "csrfmiddlewaretoken",
    "access_token",
    "refresh_token",
    "raw_key",
    "api_key",
    "x-api-key",
    "authorization",
    "cookie",
    "set-cookie",
    "operator_key",
    "test_key",
    "minted_key",
    "password",
    "token",
  }
)
_HEX64 = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{64}(?![0-9A-Fa-f])")
_PARAM = re.compile(
  r"(?<![A-Za-z0-9_-])"
  r"(sessionid|csrftoken|csrfmiddlewaretoken|access_token|refresh_token"
  r"|code|state|raw_key|api_key)"
  r"(=)([^;&\s\"'<>]+)",
  re.IGNORECASE,
)
_HEADER = re.compile(
  r"((?:^|[\s\"'])(?:x-api-key|cookie|set-cookie|authorization"
  r"|x-csrftoken)\s*+:\s*+)(?!\$)([^\r\n\"']+)",
  re.IGNORECASE | re.MULTILINE,
)
_AUTH_SCHEME = re.compile(
  r"\b(Api-Key|Bearer)(\s++)(?!\$|<redacted>)([^\s\"']+)", re.IGNORECASE
)
_JSON_PAIR = re.compile(
  r"(\"(?:sessionid|csrftoken|access_token|refresh_token|raw_key|api_key"
  r"|password|token)\"\s*:\s*\")([^\"]*)(\")",
  re.IGNORECASE,
)


def _secret_list(secrets: Secrets | Iterable[str] | None) -> list[str]:
  """Normalise the secrets argument to a list of values, longest first.

  Args:
    secrets (Secrets | Iterable[str] | None): A ``Secrets`` object, an
      iterable of raw values, or None.

  Returns:
    list[str]: Distinct non-empty values sorted longest first so a value
    that contains another is replaced whole.

  Examples:
    >>> _secret_list(["ab", "abcd", ""])
    ['abcd', 'ab']
  """
  if secrets is None:
    return []
  raw = secrets.values() if isinstance(secrets, Secrets) else list(secrets)
  return sorted({v for v in raw if v}, key=len, reverse=True)


def _redact_text(text: str, values: list[str]) -> str:
  """Apply known-value and pattern redaction to one string.

  Args:
    text (str): Input text.
    values (list[str]): Known secret values, longest first.

  Returns:
    str: Text with every secret replaced by ``REDACTED``.

  Examples:
    >>> _redact_text("Cookie: sessionid=abc", [])
    'Cookie: <redacted>'
  """
  for value in values:
    text = text.replace(value, REDACTED)
  text = _HEADER.sub(lambda m: m.group(1) + REDACTED, text)
  text = _AUTH_SCHEME.sub(lambda m: m.group(1) + m.group(2) + REDACTED, text)
  text = _JSON_PAIR.sub(lambda m: m.group(1) + REDACTED + m.group(3), text)
  text = _PARAM.sub(lambda m: m.group(1) + m.group(2) + REDACTED, text)
  return _HEX64.sub(REDACTED, text)


def redact(value: Any, secrets: Secrets | Iterable[str] | None = None) -> Any:
  """Return a copy of ``value`` with every secret removed.

  Strings are scrubbed; dicts are copied with scrubbed keys and with the
  values of ``SECRET_DICT_KEYS`` replaced; lists and tuples become scrubbed
  lists; other scalars are returned unchanged.

  Args:
    value (Any): ``str``, ``dict``, ``list``, ``tuple`` or a scalar.
    secrets (Secrets | Iterable[str] | None): Known secret values to remove
      in addition to the patterns.

  Returns:
    Any: Redacted copy of the same shape (tuples become lists).

  Examples:
    >>> redact({"sessionid": "x", "url": "/cb?code=abc&state=def"})
    {'sessionid': '<redacted>', 'url': '/cb?code=<redacted>&state=<redacted>'}
    >>> redact("key " + "a" * 64)
    'key <redacted>'
  """
  return _redact(value, _secret_list(secrets))


def _redact(value: Any, values: list[str]) -> Any:
  """Recursive worker for ``redact`` with pre-normalised secret values.

  Args:
    value (Any): Value to scrub (see ``redact``).
    values (list[str]): Known secret values, longest first.

  Returns:
    Any: Redacted copy.

  Examples:
    >>> _redact(("Bearer tok",), [])
    ['Bearer <redacted>']
  """
  if isinstance(value, str):
    return _redact_text(value, values)
  if isinstance(value, dict):
    out = {}
    for key, item in value.items():
      clean_key = _redact_text(key, values) if isinstance(key, str) else key
      if isinstance(key, str) and key.lower() in SECRET_DICT_KEYS:
        out[clean_key] = REDACTED if item not in (None, "") else item
      else:
        out[clean_key] = _redact(item, values)
    return out
  if isinstance(value, (list, tuple)):
    return [_redact(item, values) for item in value]
  return value
