"""
OAuth2 login, callback, logout, and token check for Tapis. Session stores
access_token, refresh_token, username, email, is_staff.

Attributes:
  _TOKEN_REFRESH_SKEW_SECONDS: Attribute.
  _TOKEN_VALIDATE_INTERVAL_SECONDS: Attribute.
  _http_session: Attribute.
  client_id: Attribute.
  client_key: Attribute.
  logger: Attribute.
  server_name: Attribute.
  staff_email_domain: Attribute.
  tenant_base_url: Attribute.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any
from urllib.parse import quote

import requests
from django.conf import settings
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from requests.auth import HTTPBasicAuth

import hpcperfstats.dbload.lib.conf_parser as cfg

from .models import SITE_SMOKE_STAFF_USERNAME, ApiKey

logging.basicConfig()
logger = logging.getLogger("logger")

client_id = cfg.get_oauth_client_id()
client_key = cfg.get_oauth_client_key()
tenant_base_url = cfg.get_oauth_base_url()
staff_email_domain = cfg.get_staff_email_domain()
server_name = cfg.get_server_name().split(",")[0]

# Shared session for OAuth2 token and userinfo requests (connection reuse).
_http_session = requests.Session()
_TOKEN_VALIDATE_INTERVAL_SECONDS = 300
_TOKEN_REFRESH_SKEW_SECONDS = 60


def _get_redirect_uri() -> Any:
  """
  Build OAuth2 redirect_uri (no trailing slash) for this server.

  Returns:
    Any: Open return polymorphism from ``_get_redirect_uri``: concrete type
    depends on inputs and branch (mapping, scalar, handle, or ``None``-like
    empty).

  Examples:
    >>> _get_redirect_uri()  # doctest: +SKIP
  """
  uri = f"https://{server_name}{reverse('oauth_callback')}"
  return uri[:-1] if uri.endswith("/") else uri


def _safe_redirect_path(path: str) -> Any:
  """
  Return path if it is a safe same-origin redirect (starts with /, not //),.

    else.

    None.

  Args:
    path (str): String for path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _safe_redirect_path("x")  # doctest: +SKIP
  """
  if (
    path
    and path.startswith("/")
    and url_has_allowed_host_and_scheme(path, allowed_hosts=None)
  ):
    return path
  return None


def login_oauth(request: Any) -> Any:
  """
  Redirect to OAuth2 authorize URL with state; store state and optional next in.

    session.

  Args:
    request (Any): Request passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> login_oauth(None)  # doctest: +SKIP
  """
  session = request.session
  session["auth_state"] = os.urandom(24).hex()
  next_url = request.GET.get("next", "")
  if _safe_redirect_path(next_url):
    session["auth_next"] = next_url

  redirect_uri = _get_redirect_uri()
  authorization_url = cfg.get_oauth_authorize_url() % (
    redirect_uri,
    session["auth_state"],
  )
  return HttpResponseRedirect(authorization_url)


def oauth_callback(request: Any) -> Any:
  """
  Exchange code for tokens, fetch userinfo, set session (access_token,.

    username,.

    is_staff by email domain), redirect to /.

  Args:
    request (Any): Request passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> oauth_callback(None)  # doctest: +SKIP
  """
  state = request.GET.get("state")
  saved_state = request.session.get("auth_state")

  if not saved_state or saved_state != state or "code" not in request.GET:
    return HttpResponseRedirect("/logout")

  redirect_uri = _get_redirect_uri()
  code = request.GET["code"]
  body = {
    "grant_type": "authorization_code",
    "code": code,
    "redirect_uri": redirect_uri,
  }

  response = _http_session.post(
    f"{tenant_base_url}/oauth2/tokens",
    json=body,
    auth=HTTPBasicAuth(client_id, client_key),
  )
  token_data = response.json()

  headers = {
    "x-tapis-token": token_data["result"]["access_token"]["access_token"]
  }
  user_response = _http_session.get(
    f"{tenant_base_url}/oauth2/userinfo", headers=headers
  )
  user_data = user_response.json()

  request.session["access_token"] = token_data["result"]["access_token"][
    "access_token"
  ]
  request.session["refresh_token"] = token_data["result"]["refresh_token"][
    "refresh_token"
  ]
  now_epoch = int(time.time())
  request.session["oauth_login_epoch"] = now_epoch
  request.session["oauth_last_seen_epoch"] = now_epoch
  request.session["oauth_last_validated_epoch"] = now_epoch
  request.session["oauth_access_token_expiry_epoch"] = (
    _extract_access_token_expiry_epoch(token_data, now_epoch)
  )
  request.session["username"] = user_data["result"]["username"]

  # Staff status comes from the email domain matching staff_email_domain in the ini.
  request.session["email"] = user_data["result"]["email"]
  request.session["is_staff"] = (
    user_data["result"]["email"].split("@")[-1] == staff_email_domain
  )
  next_url = request.session.pop("auth_next", None)
  safe_next = _safe_redirect_path(next_url)
  return HttpResponseRedirect(safe_next if safe_next is not None else "/")


def _is_synthetic_access_token(access_token: Any) -> bool:
  """
  Return True for session tokens that must not call Tapis.

  Args:
    access_token (Any): Session ``access_token`` value, or empty.

  Returns:
    bool: True for ``api-key:`` and ``test-login:`` prefixes.

  Examples:
    >>> _is_synthetic_access_token("test-login:qa")
    True
    >>> _is_synthetic_access_token("api-key:alice")
    True
    >>> _is_synthetic_access_token("tapis-token")
    False
  """
  token = str(access_token or "")
  return token.startswith(("api-key:", "test-login:"))


def _synthetic_session_valid(session: Any) -> bool:
  """
  Return whether a synthetic-token session may keep authenticating.

  Sessions of ``SITE_SMOKE_STAFF_USERNAME`` live only while the API key that
  opened them (``api_key_id``, set by ``_require_auth``) is active and
  unexpired; such a session is flushed once its key is revoked or expired.
  Every other synthetic session stays valid until the session itself ends.

  Args:
    session (Any): Django session mapping of the request.

  Returns:
    bool: False only for a smoke staff session whose key is no longer usable.

  Examples:
    >>> _synthetic_session_valid({"username": "alice"})
    True
  """
  if session.get("username") != SITE_SMOKE_STAFF_USERNAME:
    return True
  if ApiKey.usable(str(session.get("api_key_id") or "")) is not None:
    return True
  session.flush()
  return False


def logout(request: Any) -> Any:
  """
  Revoke Tapis tokens when needed, flush the session, and redirect.

  Test-login sessions skip Tapis revoke. When the INI flag is on they
  land on ``/test-login/`` so the operator is not sent to Tapis.

  Args:
    request (Any): Django request whose session is flushed.

  Returns:
    Any: Redirect to ``/test-login/`` for an enabled test-login session,
    otherwise ``/``.

  Examples:
    >>> from unittest.mock import MagicMock, patch
    >>> from django.test import RequestFactory
    >>> req = RequestFactory().get("/logout/")
    >>> req.session = MagicMock()
    >>> req.session.get.return_value = "test-login:qa"
    >>> with patch.object(cfg, "get_separate_test_login", return_value=True):
    ...   logout(req).url
    '/test-login/'
  """
  access_token = request.session.get("access_token")
  redirect_to = "/"
  if (
    str(access_token or "").startswith("test-login:")
    and cfg.get_separate_test_login()
  ):
    redirect_to = "/test-login/"
  if access_token and not _is_synthetic_access_token(access_token):
    _http_session.post(
      f"{tenant_base_url}/oauth2/tokens/revoke",
      json={"token": access_token},
    )
  request.session.flush()
  return HttpResponseRedirect(redirect_to)


def login_prompt(request: Any) -> Any:
  """
  Redirect to OAuth login unless already authenticated; then redirect to next.

    or.

    /.

  Args:
    request (Any): Request passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> login_prompt(None)  # doctest: +SKIP
  """
  next_url = request.GET.get("next", "")
  if check_for_tokens(request):
    safe_next = _safe_redirect_path(next_url)
    return HttpResponseRedirect(safe_next if safe_next is not None else "/")
  login_url = reverse("login") + (
    "?next=" + quote(next_url) if next_url else ""
  )
  return HttpResponseRedirect(login_url)


def check_for_tokens(request: Any) -> Any:
  """
  Return True if session has access_token, else False.

  Args:
    request (Any): Request passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> check_for_tokens(None)  # doctest: +SKIP
  """
  try:
    session = request.session
    access_token = request.session.get("access_token")
    if _is_synthetic_access_token(access_token):
      return _synthetic_session_valid(session)
    if access_token:
      now_epoch = int(time.time())
      if _session_expired(session, now_epoch):
        session.flush()
        return False
      if _token_needs_refresh(session, now_epoch):
        if not _refresh_access_token(session, now_epoch):
          session.flush()
          return False
        access_token = session.get("access_token")
      if _token_validation_due(session, now_epoch):
        if not _validate_access_token(
          access_token
        ) and not _refresh_access_token(session, now_epoch):
          session.flush()
          return False
        session["oauth_last_validated_epoch"] = now_epoch
      session["oauth_last_seen_epoch"] = now_epoch
      return True
  except Exception:
    return False
  return False


def _extract_access_token_expiry_epoch(token_data: Any, now_epoch: Any) -> Any:
  """
  Read token expiry from Tapis response; fallback to one hour.

  Args:
    token_data (Any): Token data passed to this helper.
    now_epoch (Any): Now epoch passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _extract_access_token_expiry_epoch(None, None)  # doctest: +SKIP
  """
  token = ((token_data or {}).get("result") or {}).get("access_token") or {}
  expires_at = token.get("expires_at")
  if isinstance(expires_at, (int, float)) and int(expires_at) > now_epoch:
    return int(expires_at)
  expires_in = token.get("expires_in")
  if isinstance(expires_in, (int, float)) and int(expires_in) > 0:
    return now_epoch + int(expires_in)
  return now_epoch + 3600


def _session_expired(session: Any, now_epoch: Any) -> Any:
  """
  Internal helper to handle session expired.

  Args:
    session (Any): Live handle (pool, client, or connection).
    now_epoch (Any): Now epoch passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _session_expired(None, None)  # doctest: +SKIP
  """
  login_epoch = int(session.get("oauth_login_epoch") or now_epoch)
  last_seen_epoch = int(session.get("oauth_last_seen_epoch") or login_epoch)
  idle_timeout = int(getattr(settings, "SESSION_IDLE_TIMEOUT_SECONDS", 3600))
  absolute_timeout = int(
    getattr(
      settings,
      "SESSION_ABSOLUTE_TIMEOUT_SECONDS",
      settings.SESSION_COOKIE_AGE,
    )
  )
  if idle_timeout > 0 and now_epoch - last_seen_epoch > idle_timeout:
    return True
  return bool(
    absolute_timeout > 0 and now_epoch - login_epoch > absolute_timeout
  )


def _token_needs_refresh(session: Any, now_epoch: Any) -> Any:
  """
  Internal helper to handle token needs refresh.

  Args:
    session (Any): Live handle (pool, client, or connection).
    now_epoch (Any): Now epoch passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _token_needs_refresh(None, None)  # doctest: +SKIP
  """
  expiry = int(session.get("oauth_access_token_expiry_epoch") or 0)
  if expiry <= 0:
    return False
  return now_epoch >= (expiry - _TOKEN_REFRESH_SKEW_SECONDS)


def _token_validation_due(session: Any, now_epoch: Any) -> Any:
  """
  Internal helper to handle token validation due.

  Args:
    session (Any): Live handle (pool, client, or connection).
    now_epoch (Any): Now epoch passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _token_validation_due(None, None)  # doctest: +SKIP
  """
  if session.get("oauth_last_validated_epoch") is None:
    session["oauth_last_validated_epoch"] = now_epoch
    return False
  last_validated = int(session.get("oauth_last_validated_epoch") or 0)
  return (now_epoch - last_validated) >= _TOKEN_VALIDATE_INTERVAL_SECONDS


def _refresh_access_token(session: Any, now_epoch: Any) -> Any:
  """
  Internal helper to handle refresh access token.

  Args:
    session (Any): Live handle (pool, client, or connection).
    now_epoch (Any): Now epoch passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _refresh_access_token(None, None)  # doctest: +SKIP
  """
  refresh_token = session.get("refresh_token")
  if not refresh_token:
    return False
  body = {
    "grant_type": "refresh_token",
    "refresh_token": refresh_token,
  }
  try:
    response = _http_session.post(
      f"{tenant_base_url}/oauth2/tokens",
      json=body,
      auth=HTTPBasicAuth(client_id, client_key),
      timeout=5,
    )
    if response.status_code >= 400:
      return False
    token_data = response.json()
    result = token_data.get("result") or {}
    access_token = (result.get("access_token") or {}).get("access_token")
    if not access_token:
      return False
    session["access_token"] = access_token
    new_refresh = (result.get("refresh_token") or {}).get("refresh_token")
    if new_refresh:
      session["refresh_token"] = new_refresh
    session["oauth_access_token_expiry_epoch"] = (
      _extract_access_token_expiry_epoch(token_data, now_epoch)
    )
    session["oauth_last_validated_epoch"] = now_epoch
    return True
  except Exception:
    return False


def _validate_access_token(access_token: Any) -> Any:
  """
  Internal helper to validate the access token.

  Args:
    access_token (Any): Access token passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _validate_access_token(None)  # doctest: +SKIP
  """
  headers = {"x-tapis-token": access_token}
  try:
    response = _http_session.get(
      f"{tenant_base_url}/oauth2/userinfo",
      headers=headers,
      timeout=5,
    )
    return response.status_code < 400
  except Exception:
    return False
