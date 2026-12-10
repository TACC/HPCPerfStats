"""Unit tests for oauth2 helpers (no live Tapis calls)."""

from unittest.mock import MagicMock, patch

import pytest
from django.http import HttpResponseRedirect
from django.test import RequestFactory, override_settings

pytestmark = pytest.mark.machine_unit_mock


class TestSafeRedirectPath:
  def test_rejects_empty_or_unsafe(self):
    from hpcperfstats.site.lib.machine import oauth2

    assert oauth2._safe_redirect_path("") is None
    assert oauth2._safe_redirect_path("//evil.com") is None
    assert oauth2._safe_redirect_path("/\\evil") is None
    assert oauth2._safe_redirect_path("https://evil.example/next") is None
    assert oauth2._safe_redirect_path("javascript:alert(1)") is None
    assert oauth2._safe_redirect_path("\t/machine/") is None
    assert oauth2._safe_redirect_path(" /machine/") is None

  def test_accepts_same_origin_path(self):
    from hpcperfstats.site.lib.machine import oauth2

    assert oauth2._safe_redirect_path("/machine/") == "/machine/"
    assert oauth2._safe_redirect_path("/machine/?q=1#x") == "/machine/?q=1#x"


class TestCheckForTokens:
  def test_false_without_token(self):
    from hpcperfstats.site.lib.machine import oauth2

    request = RequestFactory().get("/")
    request.session = {}
    assert oauth2.check_for_tokens(request) is False

  def test_true_with_access_token(self):
    from hpcperfstats.site.lib.machine import oauth2

    request = RequestFactory().get("/")
    request.session = {"access_token": "t"}
    assert oauth2.check_for_tokens(request) is True

  @override_settings(
    SESSION_IDLE_TIMEOUT_SECONDS=1, SESSION_ABSOLUTE_TIMEOUT_SECONDS=3600
  )
  def test_false_when_idle_timeout_exceeded(self):
    from hpcperfstats.site.lib.machine import oauth2

    request = RequestFactory().get("/")
    request.session = {
      "access_token": "tok",
      "oauth_login_epoch": 100,
      "oauth_last_seen_epoch": 100,
      "oauth_last_validated_epoch": 100,
    }
    with patch(
      "hpcperfstats.site.lib.machine.oauth2.time.time", return_value=103
    ):
      assert oauth2.check_for_tokens(request) is False

  def test_refreshes_access_token_when_expiring(self):
    from hpcperfstats.site.lib.machine import oauth2

    request = RequestFactory().get("/")
    request.session = {
      "access_token": "old",
      "refresh_token": "r1",
      "oauth_login_epoch": 100,
      "oauth_last_seen_epoch": 100,
      "oauth_last_validated_epoch": 100,
      "oauth_access_token_expiry_epoch": 110,
    }
    mock_post = MagicMock()
    mock_post.return_value.status_code = 200
    mock_post.return_value.json.return_value = {
      "result": {
        "access_token": {"access_token": "new", "expires_in": 3600},
        "refresh_token": {"refresh_token": "r2"},
      }
    }
    with (
      patch.object(oauth2, "_http_session", MagicMock(post=mock_post)),
      patch(
        "hpcperfstats.site.lib.machine.oauth2.time.time",
        return_value=109,
      ),
    ):
      assert oauth2.check_for_tokens(request) is True
    assert request.session["access_token"] == "new"
    assert request.session["refresh_token"] == "r2"


class TestLoginOauth:
  def test_redirects_and_sets_state(self):
    from hpcperfstats.site.lib.machine import oauth2

    request = RequestFactory().get("/login?next=/jobs")
    request.session = {}
    with (
      patch.object(oauth2, "reverse", return_value="/oauth_callback/"),
      patch.object(oauth2.cfg, "get_server_name", return_value="example.com"),
      patch.object(
        oauth2.cfg,
        "get_oauth_authorize_url",
        return_value="https://idp/authorize?r=%s&s=%s",
      ),
    ):
      response = oauth2.login_oauth(request)
    assert isinstance(response, HttpResponseRedirect)
    assert "https://idp/authorize" in response.url
    assert "auth_state" in request.session
    assert request.session.get("auth_next") == "/jobs"


class TestOauthCallback:
  def test_state_mismatch_redirects_logout(self):
    from hpcperfstats.site.lib.machine import oauth2

    request = RequestFactory().get("/cb?state=bad&code=x")
    request.session = {"auth_state": "good"}
    response = oauth2.oauth_callback(request)
    assert response.url == "/logout"

  def test_valid_state_without_code_redirects_not_500(self):
    """A user cancelling at Tapis (error, no code) is redirected, not a 500."""
    from hpcperfstats.site.lib.machine import oauth2

    request = RequestFactory().get("/cb?state=good&error=access_denied")
    request.session = {"auth_state": "good"}
    response = oauth2.oauth_callback(request)
    assert response is not None
    assert response.url == "/logout"

  def test_success_sets_session_and_redirects(self):
    from hpcperfstats.site.lib.machine import oauth2

    request = RequestFactory().get("/cb?state=abc&code=ccc")
    request.session = {"auth_state": "abc", "auth_next": "/host/"}
    token_json = {
      "result": {
        "access_token": {"access_token": "atok"},
        "refresh_token": {"refresh_token": "rtok"},
      }
    }
    user_json = {
      "result": {
        "username": "alice",
        "email": "alice@staff.example.edu",
      }
    }
    mock_post = MagicMock()
    mock_post.return_value.json.return_value = token_json
    mock_get = MagicMock()
    mock_get.return_value.json.return_value = user_json
    session = MagicMock()
    session.post = mock_post
    session.get = mock_get
    with (
      patch.object(oauth2, "reverse", return_value="/oauth_callback/"),
      patch.object(oauth2.cfg, "get_server_name", return_value="example.com"),
      patch.object(oauth2, "staff_email_domain", "staff.example.edu"),
      patch.object(oauth2, "_http_session", session),
    ):
      response = oauth2.oauth_callback(request)
    assert isinstance(response, HttpResponseRedirect)
    assert response.url == "/host/"
    assert request.session["username"] == "alice"
    assert request.session["is_staff"] is True


class TestLoginPrompt:
  def test_redirects_to_login_when_not_authenticated(self):
    from hpcperfstats.site.lib.machine import oauth2

    request = RequestFactory().get("/login_prompt")
    request.session = {}
    with (
      patch.object(oauth2, "check_for_tokens", return_value=False),
      patch.object(oauth2, "reverse", return_value="/login/"),
    ):
      response = oauth2.login_prompt(request)
    assert isinstance(response, HttpResponseRedirect)
    assert response.url.startswith("/login/")

  def test_authenticated_hostile_next_falls_back_to_root(self):
    from hpcperfstats.site.lib.machine import oauth2

    request = RequestFactory().get("/login_prompt", {"next": "//evil.example"})
    request.session = {"access_token": "t"}
    with patch.object(oauth2, "check_for_tokens", return_value=True):
      response = oauth2.login_prompt(request)
    assert response.url == "/"

  def test_authenticated_safe_next_is_preserved(self):
    from hpcperfstats.site.lib.machine import oauth2

    request = RequestFactory().get("/login_prompt", {"next": "/machine/?q=1#x"})
    request.session = {"access_token": "t"}
    with patch.object(oauth2, "check_for_tokens", return_value=True):
      response = oauth2.login_prompt(request)
    assert response.url == "/machine/?q=1#x"


def test_check_for_tokens_accepts_test_login_prefix():
  from hpcperfstats.site.lib.machine import oauth2

  request = RequestFactory().get("/")
  request.session = {"access_token": "test-login:qa", "is_staff": True}
  mock_http = MagicMock()
  with patch.object(oauth2, "_http_session", mock_http):
    assert oauth2.check_for_tokens(request) is True
  mock_http.get.assert_not_called()
  mock_http.post.assert_not_called()


class _FlushableSession(dict):
  """Dict session that records ``flush`` like Django's session store."""

  flushed = False

  def flush(self):
    self.clear()
    self.flushed = True


@pytest.mark.parametrize("usable", [False, True])
def test_smoke_staff_api_key_session_lives_only_while_its_key_is_usable(
  usable,
):
  from hpcperfstats.site.lib.machine import oauth2
  from hpcperfstats.site.lib.machine.models import SITE_SMOKE_STAFF_USERNAME

  request = RequestFactory().get("/")
  request.session = _FlushableSession(
    access_token=f"api-key:{SITE_SMOKE_STAFF_USERNAME}",
    username=SITE_SMOKE_STAFF_USERNAME,
    is_staff=True,
    api_key_id="ab" * 32,
  )
  with patch.object(
    oauth2.ApiKey, "usable", return_value=MagicMock() if usable else None
  ) as lookup:
    assert oauth2.check_for_tokens(request) is usable
  lookup.assert_called_once_with("ab" * 32)
  assert request.session.flushed is not usable


def test_smoke_staff_session_without_a_key_id_ends():
  from hpcperfstats.site.lib.machine import oauth2
  from hpcperfstats.site.lib.machine.models import SITE_SMOKE_STAFF_USERNAME

  request = RequestFactory().get("/")
  request.session = _FlushableSession(
    access_token=f"api-key:{SITE_SMOKE_STAFF_USERNAME}",
    username=SITE_SMOKE_STAFF_USERNAME,
  )
  with patch.object(oauth2.ApiKey, "usable", return_value=None):
    assert oauth2.check_for_tokens(request) is False
  assert request.session.flushed


def test_other_api_key_sessions_do_not_recheck_their_key():
  from hpcperfstats.site.lib.machine import oauth2

  request = RequestFactory().get("/")
  request.session = _FlushableSession(
    access_token="api-key:alice", username="alice", api_key_id="cd" * 32
  )
  with patch.object(oauth2.ApiKey, "usable", return_value=None) as lookup:
    assert oauth2.check_for_tokens(request) is True
  lookup.assert_not_called()
  assert not request.session.flushed


def test_smoke_staff_key_cannot_be_created_without_expiry():
  from hpcperfstats.site.lib.machine.models import (
    SITE_SMOKE_STAFF_USERNAME,
    ApiKey,
  )

  with (
    patch.object(ApiKey.objects, "create") as create,
    pytest.raises(ValueError, match="must expire"),
  ):
    ApiKey.create_from_raw_key(SITE_SMOKE_STAFF_USERNAME, True)
  create.assert_not_called()


def test_logout_skips_revoke_for_test_login_token():
  from hpcperfstats.site.lib.machine import oauth2

  class _Session(dict):
    def flush(self):
      self.clear()
      self["_flushed"] = True

  request = RequestFactory().get("/logout/")
  request.session = _Session(
    {"access_token": "test-login:qa", "username": "qa"}
  )
  mock_http = MagicMock()
  with (
    patch.object(oauth2, "_http_session", mock_http),
    patch.object(oauth2.cfg, "get_separate_test_login", return_value=False),
  ):
    response = oauth2.logout(request)
  mock_http.post.assert_not_called()
  assert request.session.get("_flushed") is True
  assert "access_token" not in request.session
  assert isinstance(response, HttpResponseRedirect)
  assert response.url == "/"


def test_logout_sends_test_login_user_to_hidden_form_when_enabled():
  from hpcperfstats.site.lib.machine import oauth2

  class _Session(dict):
    def flush(self):
      self.clear()
      self["_flushed"] = True

  request = RequestFactory().get("/logout/")
  request.session = _Session(
    {"access_token": "test-login:qa", "username": "qa"}
  )
  mock_http = MagicMock()
  with (
    patch.object(oauth2, "_http_session", mock_http),
    patch.object(oauth2.cfg, "get_separate_test_login", return_value=True),
  ):
    response = oauth2.logout(request)
  mock_http.post.assert_not_called()
  assert request.session.get("_flushed") is True
  assert isinstance(response, HttpResponseRedirect)
  assert response.url == "/test-login/"
