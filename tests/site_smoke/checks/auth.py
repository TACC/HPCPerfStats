"""Auth checks: anonymous 401, real OAuth session, key bootstrap, logout.

Logout and OAuth-cancel probes run only in throwaway jars, never in a role
jar and never with the pasted OAuth session.

Attributes:
  BAD_KEY (str): Well-formed API key that matches no row.
  NEXT_PATH (str): ``next`` target used for login redirects.
  STAFF_PROBE (str): Cheap staff-only route used for key authorization.
"""

from __future__ import annotations

from collections.abc import Iterator
from urllib.parse import parse_qs, quote, urlsplit

from site_smoke import auth
from site_smoke.checks import api
from site_smoke.config import RunContext
from site_smoke.finding import Finding
from site_smoke.registry import check

BAD_KEY = "0" * 64
NEXT_PATH = "/machine/"
STAFF_PROBE = "/api/admin_monitor/?section=cache"


def location_path(location: str | None) -> str:
  """Return the path of a ``Location`` header (scheme and host dropped).

  Args:
    location (str | None): Header value.

  Returns:
    str: Path without query; empty when absent.

  Examples:
    >>> location_path("https://h/logout?x=1")
    '/logout'
    >>> location_path(None)
    ''
  """
  return urlsplit(location or "").path


def oauth_state(location: str | None) -> str | None:
  """Extract the OAuth ``state`` the site put in its authorize redirect.

  Args:
    location (str | None): ``Location`` of ``GET /login/``.

  Returns:
    str | None: ``state`` query value, or None when absent.

  Examples:
    >>> oauth_state("https://tapis/authorize?state=abc&x=1")
    'abc'
  """
  values = parse_qs(urlsplit(location or "").query).get("state")
  return values[0] if values else None


def cancel_verdict(status: int, location: str | None) -> tuple[bool, str]:
  """Judge the callback answer to a cancelled OAuth login.

  Args:
    status (int): HTTP status of ``/oauth_callback/?state=..&error=..``.
    location (str | None): ``Location`` header.

  Returns:
    tuple[bool, str]: ``(ok, message)``: 302 to ``/logout`` is ok; a 500
    means the no-code fix is not deployed.

  Examples:
    >>> cancel_verdict(302, "/logout")
    (True, 'cancelled login redirects to /logout')
    >>> cancel_verdict(500, None)[0]
    False
  """
  if status == 302 and location_path(location).rstrip("/") == "/logout":
    return True, "cancelled login redirects to /logout"
  if status == 500:
    return False, "cancelled login crashes (500): no-code fix not deployed"
  return False, f"cancelled login answered HTTP {status} to {location!r}"


@check(
  "AUTH-ANON-401",
  layer="auth",
  why_live="real-auth",
  covers_routes=("api/session/",),
  order=10,
)
def auth_anon_401(ctx: RunContext) -> Iterator[Finding]:
  """An anonymous session probe answers 401 with ``login_url``.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict.

  Examples:
    >>> list(auth_anon_401(ctx))  # doctest: +SKIP
  """
  resp = ctx.client_for("anon").get(auth.SESSION_PATH)
  body = auth.json_or_none(resp)
  ok = (
    resp.status == 401
    and isinstance(body, dict)
    and body.get("login_url") == api.LOGIN_URL
  )
  yield api.http_finding(
    "AUTH-ANON-401",
    resp,
    role="anon",
    ok=ok,
    message="anonymous /api/session/ answers 401 with login_url",
    expected={"status": 401, "login_url": api.LOGIN_URL},
    layer="auth",
  )


@check(
  "AUTH-OAUTH-CALLBACK",
  layer="auth",
  why_live="real-auth",
  needs_roles=("oauth",),
  covers_routes=("api/session/", "login_prompt"),
  order=11,
)
def auth_oauth_callback(ctx: RunContext) -> Iterator[Finding]:
  """The pasted real-login session is signed in and lands on ``/machine/``.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: Session verdict, then the landing redirect verdict.

  Examples:
    >>> list(auth_oauth_callback(ctx))  # doctest: +SKIP
  """
  client = ctx.client_for("oauth")
  resp = client.get(auth.SESSION_PATH)
  body = auth.json_or_none(resp)
  ok = resp.status == 200 and isinstance(body, dict) and body.get("logged_in")
  if ok:
    if ctx.session_identity is None:
      ctx.session_identity = {}
    ctx.session_identity["oauth"] = body
  yield api.http_finding(
    "AUTH-OAUTH-CALLBACK",
    resp,
    role="oauth",
    ok=bool(ok),
    message="pasted OAuth session is signed in"
    if ok
    else "pasted sessionid is not a signed-in session (expired?)",
    expected={"status": 200, "logged_in": True},
    layer="auth",
  )
  land = client.get(f"/login_prompt?next={quote(NEXT_PATH, safe='')}")
  landed = (
    land.status == 302
    and location_path(land.headers.get("Location")) == NEXT_PATH
  )
  yield api.http_finding(
    "AUTH-OAUTH-CALLBACK",
    land,
    role="oauth",
    ok=landed,
    message=f"signed-in login prompt lands on {NEXT_PATH}",
    expected={"status": 302, "location": NEXT_PATH},
    layer="auth",
  )


@check(
  "AUTH-LOGIN-PROMPT",
  layer="auth",
  why_live="real-auth",
  covers_routes=("login_prompt",),
  order=12,
)
def auth_login_prompt(ctx: RunContext) -> Iterator[Finding]:
  """Anonymous ``/login_prompt?next=`` redirects to ``/login/`` with next.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict.

  Examples:
    >>> list(auth_login_prompt(ctx))  # doctest: +SKIP
  """
  resp = ctx.client_for("anon").get(
    f"/login_prompt?next={quote(NEXT_PATH, safe='')}"
  )
  location = resp.headers.get("Location")
  next_values = parse_qs(urlsplit(location or "").query).get("next") or []
  ok = (
    resp.status == 302
    and location_path(location) == "/login/"
    and next_values == [NEXT_PATH]
  )
  yield api.http_finding(
    "AUTH-LOGIN-PROMPT",
    resp,
    role="anon",
    ok=ok,
    message="anonymous login prompt redirects to /login/ keeping next",
    expected={"status": 302, "location": f"/login/?next={NEXT_PATH}"},
    layer="auth",
  )


@check(
  "AUTH-APIKEY-HEADER",
  layer="auth",
  why_live="real-auth",
  needs_roles=("operator",),
  covers_routes=("api/session/",),
  order=13,
)
def auth_apikey_header(ctx: RunContext) -> Iterator[Finding]:
  """A key header opens a session that later requests ride without it.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict (fresh jar).

  Examples:
    >>> list(auth_apikey_header(ctx))  # doctest: +SKIP
  """
  client = auth.fresh_client(ctx, "throwaway")
  first = client.get(auth.SESSION_PATH, api_key=ctx.secrets.operator_key)
  cookie = bool(client.session.cookies.get("sessionid"))
  second = client.get(auth.SESSION_PATH)
  body = auth.json_or_none(second)
  ok = (
    first.status == 200
    and cookie
    and second.status == 200
    and isinstance(body, dict)
    and body.get("logged_in") is True
  )
  yield api.http_finding(
    "AUTH-APIKEY-HEADER",
    second,
    role="operator",
    ok=ok,
    message="key header sets a sessionid; the next request needs no key",
    expected={"first": 200, "sessionid": True, "second": 200},
    layer="auth",
  )


@check(
  "AUTH-APIKEY-AUTHZ",
  layer="auth",
  why_live="real-auth",
  needs_roles=("operator", "nonstaff"),
  covers_routes=("api/session/", "api/admin_monitor/"),
  order=14,
)
def auth_apikey_authz(ctx: RunContext) -> Iterator[Finding]:
  """Each key's ``is_staff`` decides staff access (fresh jars).

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict per key.

  Examples:
    >>> list(auth_apikey_authz(ctx))  # doctest: +SKIP
  """
  for role, staff in (("operator", True), ("nonstaff", False)):
    client = auth.fresh_client(ctx, "throwaway")
    session = client.get(
      auth.SESSION_PATH, api_key=auth.key_for_role(ctx, role)
    )
    body = auth.json_or_none(session)
    probe = client.get(STAFF_PROBE, expensive=True)
    want = 200 if staff else 403
    ok = (
      isinstance(body, dict)
      and bool(body.get("is_staff")) == staff
      and probe.status == want
    )
    yield api.http_finding(
      "AUTH-APIKEY-AUTHZ",
      probe,
      role=role,
      ok=ok,
      message=f"{role} key: is_staff={staff}, staff route HTTP {want}",
      expected={"is_staff": staff, "staff_route": want},
      layer="auth",
    )


@check(
  "AUTH-BAD-KEY-401",
  layer="auth",
  why_live="real-auth",
  covers_routes=("api/session/",),
  order=15,
)
def auth_bad_key_401(ctx: RunContext) -> Iterator[Finding]:
  """An unknown key answers 401 (not a session, not 500).

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict (fresh jar).

  Examples:
    >>> list(auth_bad_key_401(ctx))  # doctest: +SKIP
  """
  client = auth.fresh_client(ctx, "throwaway")
  resp = client.get(auth.SESSION_PATH, api_key=BAD_KEY)
  body = auth.json_or_none(resp)
  ok = (
    resp.status == 401
    and isinstance(body, dict)
    and body.get("login_url") == api.LOGIN_URL
    and not client.session.cookies.get("sessionid")
  )
  yield api.http_finding(
    "AUTH-BAD-KEY-401",
    resp,
    role="throwaway",
    ok=ok,
    message="unknown API key answers 401 and opens no session",
    expected=401,
    layer="auth",
  )


@check(
  "AUTH-OAUTH-CANCEL",
  layer="auth",
  why_live="real-auth",
  covers_routes=("login/", "oauth_callback/"),
  order=16,
)
def auth_oauth_cancel(ctx: RunContext) -> Iterator[Finding]:
  """A cancelled OAuth login (``error=access_denied``) lands on ``/logout``.

  Throwaway jar: ``/login/`` stores a state and redirects to the provider;
  the callback is then sent that state with an error and no code.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: Login redirect verdict, then the callback verdict.

  Examples:
    >>> list(auth_oauth_cancel(ctx))  # doctest: +SKIP
  """
  client = auth.fresh_client(ctx, "throwaway")
  login = client.get("/login/")
  state = oauth_state(login.headers.get("Location"))
  yield api.http_finding(
    "AUTH-OAUTH-CANCEL",
    login,
    role="throwaway",
    ok=login.status == 302 and state is not None,
    message="/login/ redirects to the provider with a state",
    expected={"status": 302, "state": "present"},
    layer="auth",
  )
  if state is None:
    return
  resp = client.get(
    "/oauth_callback/", params={"state": state, "error": "access_denied"}
  )
  ok, message = cancel_verdict(resp.status, resp.headers.get("Location"))
  yield api.http_finding(
    "AUTH-OAUTH-CANCEL",
    resp,
    role="throwaway",
    ok=ok,
    message=message,
    expected={"status": 302, "location": "/logout"},
    layer="auth",
  )


@check(
  "AUTH-LOGOUT",
  layer="auth",
  why_live="real-auth",
  needs_roles=("nonstaff",),
  covers_routes=("logout/",),
  order=17,
)
def auth_logout(ctx: RunContext) -> Iterator[Finding]:
  """``/logout/`` flushes the session of a throwaway key-backed jar.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict.

  Examples:
    >>> list(auth_logout(ctx))  # doctest: +SKIP
  """
  client = auth.fresh_client(ctx, "throwaway")
  auth.key_session(
    client,
    auth.key_for_role(ctx, "nonstaff"),
    want_staff=False,
    error_id="AUTH-REBOOTSTRAP",
    what="non-staff key",
  )
  out = client.get(auth.LOGOUT_PATH)
  after = client.get(auth.SESSION_PATH)
  ok = out.status == 302 and after.status == 401
  yield api.http_finding(
    "AUTH-LOGOUT",
    after,
    role="nonstaff",
    ok=ok,
    message=f"logout answered HTTP {out.status}; session afterwards HTTP "
    f"{after.status}",
    expected={"logout": 302, "session_after": 401},
    layer="auth",
  )


@check(
  "NONSTAFF-BOOTSTRAP",
  layer="auth",
  why_live="real-auth",
  needs_roles=("nonstaff",),
  covers_routes=(
    "api/session/",
    "api/session/drop-staff/",
    "api/user-api-key/",
  ),
  order=18,
)
def nonstaff_bootstrap(ctx: RunContext) -> Iterator[Finding]:
  """Report how the non-staff identity was obtained and that it is non-staff.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: ``info`` when the identity is non-staff, else ``fail``.

  Examples:
    >>> list(nonstaff_bootstrap(ctx))  # doctest: +SKIP
  """
  identity = (ctx.session_identity or {}).get("nonstaff") or {}
  if ctx.config.remint:
    how = "re-minted (--remint)"
  elif ctx.minted_key:
    how = "minted this run (operator key, drop-staff, user-api-key)"
  else:
    how = "stored test key"
  staff = bool(identity.get("is_staff"))
  yield Finding(
    id="NONSTAFF-BOOTSTRAP",
    severity="fail" if staff or not identity else "info",
    layer="auth",
    why_live="real-auth",
    message=f"non-staff identity {identity.get('username')!r} from {how}",
    role="nonstaff",
    expected={"is_staff": False},
    actual={"is_staff": staff, "logged_in": identity.get("logged_in")},
  )
