"""site_smoke role bootstrap: jars, non-staff mint, --remint, expiry.

Also home of ``FakeSite``, a network-free emulation of the product's auth
surface (``_require_auth`` key-then-session semantics, drop-staff, the
user-api-key routes, logout, OAuth login/callback, role-gated API routes and
an optional identity-blind page cache) that the other site_smoke test
modules import.
"""

from __future__ import annotations

import email.message
import io
import itertools
import json
import re
import sys
import types
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
import requests
from requests.adapters import BaseAdapter

from hpcperfstats.tests.site_smoke_import import install_fake_stack, make_ctx

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke import auth, cli
from site_smoke.checks import access, api
from site_smoke.config import Secrets
from site_smoke.finding import HarnessError
# isort: on

OPERATOR = "a" * 64
TEST_KEY = "b" * 64
USER = "operator1"
LOGIN = {"detail": "Authentication required", "login_url": "/login_prompt"}
ROOT_REDIRECTS = {
  "/": "/machine/",
  "/admin_monitor/": "/machine/admin_monitor/",
  "/api-key/": "/machine/api-key",
}


def _template_for(path):
  for template in (*api.ROUTE_ACCESS, *api.POST_ROUTES):
    pattern = "^/" + re.sub(r"<[^>]+>", "[^/]+", template) + "$"
    if re.match(pattern, path):
      return template
  return None


class FakeSite:
  """Scripted stand-in for nginx + Django, shared by every client of a run."""

  def __init__(self):
    self.keys = {
      OPERATOR: {"username": USER, "is_staff": True, "active": True},
    }
    self.sessions = {}
    self.log = []
    self.overrides = {}
    self.bodies = {"api/health/ready/": {"ok": True, "checks": []}}
    self.build = {
      "commit": "8a0d2e83",
      "built_at": None,
      "migration_head": None,
    }
    self.vary_identity = True
    self.leak_cache = False
    self.cache = {}
    self.down = False
    self._ids = itertools.count(1)

  def add_key(self, raw, *, staff=False, user=USER):
    self.keys[raw] = {"username": user, "is_staff": staff, "active": True}

  def active_keys(self, staff):
    return [
      k
      for k, v in self.keys.items()
      if v["active"] and v["is_staff"] == staff and v["username"] == USER
    ]

  def adapter_factory(self):
    return SiteAdapter(self)

  def _mint(self, user, staff):
    raw = f"{next(self._ids):064x}"
    self.add_key(raw, staff=staff, user=user)
    return raw

  def _auth(self, req, set_cookies):
    sess = self.sessions.get(req["sid"])
    if sess and sess.get("access_token"):
      return sess, None
    key = req["headers"].get("X-API-Key")
    row = self.keys.get(key) if key else None
    if row and row["active"]:
      if sess is None:
        sid = f"s{next(self._ids)}"
        sess = self.sessions[sid] = {}
        set_cookies.append(f"sessionid={sid}; Path=/; Secure; HttpOnly")
      sess.update(
        username=row["username"],
        is_staff=row["is_staff"],
        access_token=f"api-key:{row['username']}",
      )
      return sess, None
    detail = "Invalid or inactive API key" if key else LOGIN["detail"]
    return None, (401, {"detail": detail, "login_url": "/login_prompt"})

  def _session_get(self, req, set_cookies):
    set_cookies.append("csrftoken=tok123; Path=/")
    sess, err = self._auth(req, set_cookies)
    if err:
      return (*err, set_cookies)
    body = {
      "logged_in": True,
      "username": sess["username"],
      "is_staff": sess["is_staff"],
      "machine_name": "m",
      "separate_test_login": False,
    }
    if sess["is_staff"]:
      body["build"] = dict(self.build)
    return 200, body, set_cookies

  def _drop_staff(self, req, set_cookies):
    sess, err = self._auth(req, set_cookies)
    if err:
      return err
    if not sess["is_staff"]:
      return 403, {"error": "Staff access required"}
    sess["is_staff"] = False
    return 200, {"ok": True, "message": "dropped", "is_staff": False}

  def _user_key(self, req, rotate):
    sess = self.sessions.get(req["sid"])
    if not sess or not sess.get("access_token"):
      return 401, LOGIN
    pair = [
      (k, v)
      for k, v in self.keys.items()
      if v["username"] == sess["username"] and v["is_staff"] == sess["is_staff"]
    ]
    if rotate:
      for _, row in pair:
        row["active"] = False
    active = [k for k, v in pair if v["active"]]
    raw = None if active else self._mint(sess["username"], sess["is_staff"])
    return 200, {
      "username": sess["username"],
      "raw_key": raw,
      "key_prefix": (raw or active[0])[:8],
    }

  def _oauth(self, req, set_cookies):
    if req["path"] == "/login/":
      sid = req["sid"] or f"s{next(self._ids)}"
      self.sessions.setdefault(sid, {})["auth_state"] = "st4te"
      set_cookies.append(f"sessionid={sid}; Path=/; Secure")
      loc = "https://tapis.example/authorize?" + urlencode(
        {
          "redirect_uri": "https://stats.example/oauth_callback",
          "state": "st4te",
        }
      )
      return 302, {"Location": loc}, set_cookies
    saved = (self.sessions.get(req["sid"]) or {}).get("auth_state")
    query = req["query"]
    if not saved or query.get("state") != [saved] or "code" not in query:
      return 302, {"Location": "/logout"}
    return 500, "<h1>Server Error</h1>"

  def _login_prompt(self, req):
    nxt = (req["query"].get("next") or [""])[0]
    sess = self.sessions.get(req["sid"])
    if sess and sess.get("access_token"):
      return 302, {"Location": nxt or "/"}
    return 302, {"Location": "/login/?" + urlencode({"next": nxt})}

  def handle(self, req):
    if self.down:
      raise requests.ConnectionError("public path down")
    method, path = req["method"], req["path"]
    override = self.overrides.get((method, path))
    if override is not None:
      return override(req) if callable(override) else override
    set_cookies = []
    if method == "POST" and path not in ("/", "/csp-report/"):
      if "X-CSRFToken" not in req["headers"]:
        return 403, {"detail": "CSRF token missing"}
    template = _template_for(path)
    if method == "GET" and path == "/api/session/":
      return self._session_get(req, set_cookies)
    if method == "POST" and path == "/api/session/drop-staff/":
      return self._drop_staff(req, set_cookies)
    if path == "/api/user-api-key/" or path == "/api/user-api-key/rotate/":
      return self._user_key(req, rotate=method == "POST")
    if method == "GET" and path == "/logout/":
      self.sessions.pop(req["sid"], None)
      return 302, {"Location": "/"}
    if method == "GET" and path in ("/login/", "/oauth_callback/"):
      return self._oauth(req, set_cookies)
    if method == "GET" and path == "/login_prompt":
      return self._login_prompt(req)
    if method == "POST" and template in api.POST_ROUTES:
      sess, err = self._auth(req, set_cookies)
      if err:
        return err
      if template == "api/client-error/":
        return 204, ""
      if not sess["is_staff"]:
        return 403, {"error": "Staff access required"}
      return 200, {"ok": True}
    if method == "GET" and template in api.ROUTE_ACCESS:
      return self._api_get(req, template, set_cookies)
    if method == "GET" and path in ROOT_REDIRECTS:
      return 302, {"Location": ROOT_REDIRECTS[path]}
    if method == "POST" and path == "/":
      return 405, "<html>405 Not Allowed</html>"
    if path == "/csp-report/":
      return (405, {"detail": "no"}) if method == "GET" else (204, "")
    return 404, "<html><center>nginx</center></html>"

  def _api_get(self, req, template, set_cookies):
    level = api.ROUTE_ACCESS[template]
    if level == "public":
      return 200, self.bodies.get(template, {"ok": True})
    sess, err = self._auth(req, set_cookies)
    if err:
      return err
    if level == "staff" and not sess["is_staff"]:
      return 403, {"error": "Staff access required"}
    if template == "api/host_plot/" and "host" not in req["query"]:
      return 400, {"error": "Missing host or end_time__gte"}
    body = self.bodies.get(template, {"ok": True})
    if callable(body):
      body = body(req, sess)
    if isinstance(body, tuple):
      return (*body, set_cookies)
    headers = {}
    if template in access.CACHED_ROUTES:
      names = ["Cookie"] + (
        ["X-Hpc-Cache-Identity"] if self.vary_identity else []
      )
      headers["Vary"] = ", ".join(names)
      if self.leak_cache and req["url"] in self.cache:
        headers["Server-Timing"] = 'cache;desc="hit"'
        return 200, self.cache[req["url"]], headers, set_cookies
      if self.leak_cache:
        self.cache[req["url"]] = body
    return 200, body, headers, set_cookies


class SiteAdapter(BaseAdapter):
  """Per-client transport: one instance per jar, all sharing one FakeSite."""

  def __init__(self, site):
    super().__init__()
    self.site = site
    self.sent = []

  def send(self, request, **kwargs):
    parts = urlsplit(request.url)
    cookies = dict(
      c.strip().split("=", 1)
      for c in (request.headers.get("Cookie") or "").split(";")
      if "=" in c
    )
    req = {
      "method": request.method,
      "path": parts.path,
      "query": parse_qs(parts.query),
      "url": request.url,
      "headers": dict(request.headers),
      "sid": cookies.get("sessionid"),
      "body": request.body,
    }
    self.sent.append(req)
    self.site.log.append((self, req))
    reply = self.site.handle(req)
    status, body = reply[0], reply[1]
    headers = {}
    set_cookies = []
    for extra in reply[2:]:
      if isinstance(extra, dict):
        headers.update(extra)
      elif isinstance(extra, list):
        set_cookies = extra
    if isinstance(body, dict) and status in (301, 302):
      headers.update(body)
      body = ""
    if isinstance(body, dict | list):
      text = json.dumps(body)
      headers.setdefault("Content-Type", "application/json")
    else:
      text = body
      headers.setdefault("Content-Type", "text/html")
    resp = requests.Response()
    resp.status_code = status
    resp.headers.update(headers)
    resp._content = text.encode()
    resp.encoding = "utf-8"
    resp.url = request.url
    resp.request = request
    msg = email.message.Message()
    for value in set_cookies:
      msg["Set-Cookie"] = value
    resp.raw = types.SimpleNamespace(
      _original_response=types.SimpleNamespace(msg=msg)
    )
    return resp

  def close(self):
    pass


def site_ctx(tmp_path, *, operator=True, test_key=None, sessionid=None, **kw):
  site = FakeSite()
  if test_key:
    site.add_key(test_key)
  secrets = Secrets(
    operator_key=OPERATOR if operator else None,
    sessionid=sessionid,
    test_key=test_key,
  )
  ctx = make_ctx(
    tmp_path, secrets=secrets, adapter_factory=site.adapter_factory, **kw
  )
  ctx.limiter._sleep = lambda seconds: None
  return site, ctx


def sent(ctx, role):
  return ctx.client_for(role).session.get_adapter("https://x/").sent


def test_bootstrap_gives_each_role_its_own_jar(tmp_path):
  site, ctx = site_ctx(tmp_path, test_key=TEST_KEY, sessionid="pasted1")
  auth.bootstrap(ctx)
  jars = {r: ctx.clients[r].session.cookies for r in ctx.clients}
  assert set(jars) == {"anon", "operator", "nonstaff", "oauth"}
  sids = {r: jars[r].get("sessionid") for r in jars}
  assert sids["anon"] is None
  assert sids["oauth"] == "pasted1"
  assert sids["operator"] != sids["nonstaff"]
  assert site.sessions[sids["operator"]]["is_staff"] is True
  assert site.sessions[sids["nonstaff"]]["is_staff"] is False
  assert ctx.session_identity["operator"]["is_staff"] is True
  assert ctx.session_identity["nonstaff"]["is_staff"] is False
  assert ctx.minted_key is None


def test_oauth_cookie_not_installed_when_oauth_disabled(tmp_path):
  _, ctx = site_ctx(
    tmp_path, test_key=TEST_KEY, sessionid="pasted1", no_oauth=True
  )
  auth.bootstrap(ctx)
  assert "oauth" not in ctx.clients


def test_mint_order_key_bootstrap_then_drop_staff_then_get_key(tmp_path):
  site, ctx = site_ctx(tmp_path)
  auth.bootstrap(ctx)
  calls = [(r["method"], r["path"]) for r in sent(ctx, "nonstaff")]
  assert calls[0] == ("GET", "/api/session/")
  drop = calls.index(("POST", "/api/session/drop-staff/"))
  get_key = calls.index(("GET", "/api/user-api-key/"))
  assert 0 < drop < get_key
  assert ctx.minted_key in site.keys
  assert site.keys[ctx.minted_key]["is_staff"] is False
  assert ctx.session_identity["nonstaff"]["is_staff"] is False
  assert any("minted" in s for s in ctx.side_effects)


def test_key_header_only_on_first_request_of_each_jar(tmp_path):
  _, ctx = site_ctx(tmp_path)
  auth.bootstrap(ctx)
  for role in ("operator", "nonstaff"):
    reqs = sent(ctx, role)
    with_key = [i for i, r in enumerate(reqs) if "X-API-Key" in r["headers"]]
    assert with_key == [0], role
  drop = next(r for r in sent(ctx, "nonstaff") if r["method"] == "POST")
  assert drop["headers"]["X-CSRFToken"] == "tok123"


def test_mint_refuses_when_operator_already_has_nonstaff_key(tmp_path):
  site, ctx = site_ctx(tmp_path)
  site.add_key("c" * 64)
  with pytest.raises(HarnessError) as err:
    auth.bootstrap(ctx)
  assert err.value.finding_id == "AUTH-NONSTAFF-KEY-EXISTS"
  assert "--remint" in err.value.message
  assert ctx.minted_key is None


def test_no_keys_at_all_is_a_harness_error(tmp_path):
  _, ctx = site_ctx(tmp_path, operator=False)
  with pytest.raises(HarnessError) as err:
    auth.bootstrap(ctx)
  assert err.value.finding_id == "AUTH-NO-NONSTAFF-KEY"


def test_staff_test_key_is_refused(tmp_path):
  site, ctx = site_ctx(tmp_path)
  site.add_key(TEST_KEY, staff=True)
  ctx.secrets.test_key = TEST_KEY
  with pytest.raises(HarnessError) as err:
    auth.bootstrap(ctx)
  assert err.value.finding_id == "AUTH-TEST-KEY"


def test_rejected_operator_key_is_a_harness_error(tmp_path):
  site, ctx = site_ctx(tmp_path, test_key=TEST_KEY)
  site.keys[OPERATOR]["active"] = False
  with pytest.raises(HarnessError) as err:
    auth.bootstrap(ctx)
  assert err.value.finding_id == "AUTH-OPERATOR-KEY"
  assert OPERATOR not in err.value.message


def test_remint_refuses_with_more_than_one_active_nonstaff_key(
  tmp_path, monkeypatch
):
  site, ctx = site_ctx(tmp_path, test_key=TEST_KEY, remint=True)
  site.add_key("c" * 64)
  monkeypatch.setattr(
    auth, "count_active_nonstaff_keys", lambda u: len(site.active_keys(False))
  )
  with pytest.raises(HarnessError) as err:
    auth.bootstrap(ctx)
  assert err.value.finding_id == "AUTH-REMINT-REFUSED"
  assert "2 active" in err.value.message
  assert not any(r["path"].endswith("/rotate/") for _, r in site.log)
  assert site.keys[TEST_KEY]["active"]


def test_remint_refuses_when_key_count_is_unknown(tmp_path, monkeypatch):
  _, ctx = site_ctx(tmp_path, test_key=TEST_KEY, remint=True)

  def boom(username):
    raise RuntimeError("db down")

  monkeypatch.setattr(auth, "count_active_nonstaff_keys", boom)
  with pytest.raises(HarnessError) as err:
    auth.bootstrap(ctx)
  assert err.value.finding_id == "AUTH-REMINT-REFUSED"
  assert "cannot determine" in err.value.message


def test_remint_rotates_single_key_and_verifies_new_one(tmp_path, monkeypatch):
  site, ctx = site_ctx(tmp_path, test_key=TEST_KEY, remint=True)
  monkeypatch.setattr(auth, "count_active_nonstaff_keys", lambda u: 1)
  auth.bootstrap(ctx)
  assert ctx.minted_key and ctx.minted_key != TEST_KEY
  assert site.keys[TEST_KEY]["active"] is False
  assert site.keys[ctx.minted_key]["active"] is True
  assert not [f for f in ctx.findings if f.id == "AUTH-REMINT-VERIFY"]
  assert sent(ctx, "nonstaff")[0]["headers"]["X-API-Key"] == ctx.minted_key


def test_remint_without_test_key_uses_drop_staff_identity(
  tmp_path, monkeypatch
):
  site, ctx = site_ctx(tmp_path, remint=True)
  site.add_key("c" * 64)
  monkeypatch.setattr(auth, "count_active_nonstaff_keys", lambda u: 1)
  auth.bootstrap(ctx)
  assert site.keys["c" * 64]["active"] is False
  assert site.keys[ctx.minted_key]["is_staff"] is False


def test_expired_session_is_rebootstrapped_once(tmp_path):
  site, ctx = site_ctx(tmp_path, test_key=TEST_KEY)
  auth.bootstrap(ctx)
  site.sessions.clear()
  resp = auth.request_as(ctx, "nonstaff", "GET", "/api/home/")
  assert resp.status == 200
  expired = [f for f in ctx.findings if f.id == "AUTH-SESSION-EXPIRED"]
  assert len(expired) == 1 and expired[0].severity == "warn"
  assert sent(ctx, "nonstaff")[0]["headers"]["X-API-Key"] == TEST_KEY


def test_anon_401_is_not_treated_as_expiry(tmp_path):
  _, ctx = site_ctx(tmp_path, test_key=TEST_KEY)
  auth.bootstrap(ctx)
  resp = auth.request_as(ctx, "anon", "GET", "/api/home/")
  assert resp.status == 401
  assert not [f for f in ctx.findings if f.id == "AUTH-SESSION-EXPIRED"]


def test_minted_key_emitted_once_on_stdout_and_never_in_report(
  tmp_path, monkeypatch
):
  install_fake_stack(monkeypatch)
  monkeypatch.setitem(sys.modules, "site_smoke.auth", auth)
  site = FakeSite()
  out, err = io.StringIO(), io.StringIO()
  report_dir = tmp_path / "20261130T150000Z"
  cli.main(
    ["--base-url", "https://stats.example", "--report-dir", str(report_dir)],
    stdin=io.StringIO(f"OPERATOR_KEY {OPERATOR}\nEND\n"),
    stdout=out,
    stderr=err,
    adapter_factory=site.adapter_factory,
  )
  minted = [k for k, v in site.keys.items() if not v["is_staff"]]
  assert len(minted) == 1
  assert out.getvalue().splitlines()[0] == f"HPC-SMOKE minted-key {minted[0]}"
  assert out.getvalue().count(minted[0]) == 1
  assert minted[0] not in err.getvalue()
  files = [p for p in report_dir.rglob("*") if p.is_file()]
  assert files
  for path in files:
    assert minted[0] not in path.read_text()
