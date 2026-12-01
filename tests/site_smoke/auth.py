"""Role bootstrap: per-role sessions, the non-staff key mint and re-mint.

Every role has its own cookie jar (``RunContext.client_for``). A key-backed
role (``operator``, ``nonstaff``) is bootstrapped by sending its API key on
the first request of a fresh jar only: ``_require_auth`` checks the session
first and re-copies the key's ``is_staff`` whenever the key header arrives
without a session (``api.py`` ``_require_auth``), so later requests ride on
the session cookie alone. The ``oauth`` role only ever carries the pasted
``sessionid`` cookie and is never used for logout, cancel or drop-staff.

The non-staff identity is minted once from the operator key: a fresh jar
sends the operator key on its first request, drops staff for that session,
then ``GET /api/user-api-key/`` returns the new raw key (or ``null`` when the
operator already owns an active non-staff key). The CLI writes the
``minted-key`` protocol line right after ``bootstrap`` returns, so minting
is the last step that may raise here.

Attributes:
  SESSION_PATH (str): Session probe route (sets ``csrftoken``).
  DROP_STAFF_PATH (str): Route that demotes the current session.
  USER_KEY_PATH (str): Route that shows (or creates) the session's key.
  ROTATE_PATH (str): Route that revokes and re-mints the session's keys.
  LOGOUT_PATH (str): Route that flushes the session.
  CSRF_COOKIE (str): Django CSRF cookie name.
  CSRF_HEADER (str): Header ``_require_csrf_for_session_post`` requires.
  KEY_ROLES (tuple[str, ...]): Roles bootstrapped from an API key.
"""

from __future__ import annotations

from typing import Any

from site_smoke.client import RoleClient, SmokeResponse
from site_smoke.config import RunContext
from site_smoke.finding import Finding, HarnessError

SESSION_PATH = "/api/session/"
DROP_STAFF_PATH = "/api/session/drop-staff/"
USER_KEY_PATH = "/api/user-api-key/"
ROTATE_PATH = "/api/user-api-key/rotate/"
LOGOUT_PATH = "/logout/"
CSRF_COOKIE = "csrftoken"
CSRF_HEADER = "X-CSRFToken"
KEY_ROLES = ("operator", "nonstaff")


def json_or_none(resp: SmokeResponse) -> Any:
  """Decode a response body as JSON, or return None when it is not JSON.

  Args:
    resp (SmokeResponse): Response to decode.

  Returns:
    Any: Parsed value, or None for an empty or non-JSON body.

  Examples:
    >>> json_or_none(SmokeResponse(200, {}, "[1]", "/", 1.0, None, False, None))
    [1]
    >>> json_or_none(
    ...   SmokeResponse(404, {}, "<h1>", "/", 1.0, None, False, None)
    ... )
  """
  try:
    return resp.json()
  except ValueError:
    return None


def fresh_client(ctx: RunContext, label: str) -> RoleClient:
  """Return a throwaway client with its own empty jar (never a role jar).

  It shares the run's limiter, TLS settings, proxy mapping and test
  transport, so its requests count against the cap like any other.

  Args:
    ctx (RunContext): Run context.
    label (str): Role label shown in findings (``throwaway``, ``logout``).

  Returns:
    RoleClient: New client; not registered in ``ctx.clients``.

  Examples:
    >>> fresh_client(ctx, "throwaway").role  # doctest: +SKIP
    'throwaway'
  """
  adapter = ctx.adapter_factory() if ctx.adapter_factory else None
  return RoleClient(label, ctx.config, ctx.limiter, adapter=adapter)


def csrf_headers(client: RoleClient) -> dict[str, str]:
  """Return the CSRF header for a session POST from ``client``'s jar.

  ``_require_csrf_for_session_post`` only requires the header to be present
  on a session POST; the value sent is the jar's ``csrftoken`` cookie, which
  ``GET /api/session/`` sets (``ensure_csrf_cookie``), as a browser would.

  Args:
    client (RoleClient): Client whose jar holds the session.

  Returns:
    dict[str, str]: ``{"X-CSRFToken": <cookie>}``.

  Raises:
    HarnessError: ``AUTH-CSRF-COOKIE`` when the jar has no ``csrftoken``.

  Examples:
    >>> csrf_headers(client)  # doctest: +SKIP
    {'X-CSRFToken': '...'}
  """
  token = client.session.cookies.get(CSRF_COOKIE)
  if not token:
    raise HarnessError(
      "AUTH-CSRF-COOKIE",
      f"{client.role} jar has no {CSRF_COOKIE} cookie after "
      f"GET {SESSION_PATH}; cannot send a session POST",
    )
  return {CSRF_HEADER: token}


def key_for_role(ctx: RunContext, role: str) -> str | None:
  """Return the API key that bootstraps ``role``, if one is available.

  Args:
    ctx (RunContext): Run context.
    role (str): ``operator`` or ``nonstaff``.

  Returns:
    str | None: Operator key, or the minted / stored non-staff key.

  Examples:
    >>> key_for_role(ctx, "nonstaff")  # doctest: +SKIP
  """
  if role == "operator":
    return ctx.secrets.operator_key
  if role == "nonstaff":
    return ctx.minted_key or ctx.secrets.test_key
  return None


def _identities(ctx: RunContext) -> dict:
  """Return ``ctx.session_identity``, creating the dict on first use.

  Args:
    ctx (RunContext): Run context.

  Returns:
    dict: Role to ``/api/session/`` JSON.

  Examples:
    >>> _identities(ctx)  # doctest: +SKIP
    {}
  """
  if ctx.session_identity is None:
    ctx.session_identity = {}
  return ctx.session_identity


def key_session(
  client: RoleClient,
  key: str,
  *,
  want_staff: bool | None,
  error_id: str,
  what: str,
) -> dict:
  """Open a session in ``client``'s jar from an API key (header once).

  Sends ``GET /api/session/`` with the key header; every later request of
  the jar carries only the session cookie.

  Args:
    client (RoleClient): Client with an empty jar.
    key (str): API key sent on this first request only.
    want_staff (bool | None): Required ``is_staff``; None accepts either.
    error_id (str): ``HarnessError`` id on failure.
    what (str): Human name of the key for messages (``operator key``).

  Returns:
    dict: ``/api/session/`` JSON of the new session.

  Raises:
    HarnessError: ``error_id`` when the key is rejected, the reply is not a
      logged-in session, or ``is_staff`` differs from ``want_staff``.

  Examples:
    >>> key_session(
    ...   client, key, want_staff=True, error_id="X", what="operator key"
    ... )  # doctest: +SKIP
  """
  resp = client.get(SESSION_PATH, api_key=key)
  body = json_or_none(resp)
  if resp.status != 200 or not isinstance(body, dict):
    raise HarnessError(
      error_id,
      f"{what} rejected: GET {SESSION_PATH} answered HTTP {resp.status}",
    )
  if not body.get("logged_in"):
    raise HarnessError(error_id, f"{what} did not open a logged-in session")
  if want_staff is not None and bool(body.get("is_staff")) != want_staff:
    raise HarnessError(
      error_id,
      f"{what} opened a session with is_staff={bool(body.get('is_staff'))}; "
      f"expected is_staff={want_staff}",
    )
  return body


def ensure_operator(ctx: RunContext) -> dict:
  """Bootstrap the operator (staff) role jar once and return its identity.

  Args:
    ctx (RunContext): Run context with ``secrets.operator_key``.

  Returns:
    dict: Operator ``/api/session/`` JSON (staff; may carry ``build``).

  Raises:
    HarnessError: ``AUTH-OPERATOR-KEY`` when there is no operator key, it
      is rejected, or it is not a staff key.

  Examples:
    >>> ensure_operator(ctx)["is_staff"]  # doctest: +SKIP
    True
  """
  identities = _identities(ctx)
  if "operator" in identities:
    return identities["operator"]
  key = ctx.secrets.operator_key
  if not key:
    raise HarnessError("AUTH-OPERATOR-KEY", "no operator key on stdin")
  identities["operator"] = key_session(
    ctx.client_for("operator"),
    key,
    want_staff=True,
    error_id="AUTH-OPERATOR-KEY",
    what="operator key",
  )
  return identities["operator"]


def drop_staff_session(ctx: RunContext, client: RoleClient) -> dict:
  """Turn a fresh jar into a non-staff session of the operator's user.

  The jar's first request carries the operator key (staff session), then
  ``POST /api/session/drop-staff/`` with the CSRF header and no key header
  demotes that one session.

  Args:
    ctx (RunContext): Run context with ``secrets.operator_key``.
    client (RoleClient): Client with an empty jar (never a pasted session).

  Returns:
    dict: ``/api/session/`` JSON after the drop (``is_staff`` False).

  Raises:
    HarnessError: ``AUTH-NO-NONSTAFF-KEY`` when there is no operator key,
      ``AUTH-OPERATOR-KEY`` when the key bootstrap fails, or
      ``AUTH-DROP-STAFF`` when the drop is refused or does not stick.

  Examples:
    >>> drop_staff_session(ctx, fresh_client(ctx, "nonstaff"))  # doctest: +SKIP
  """
  key = ctx.secrets.operator_key
  if not key:
    raise HarnessError(
      "AUTH-NO-NONSTAFF-KEY",
      "no non-staff test key and no operator key to mint one from",
    )
  key_session(
    client,
    key,
    want_staff=True,
    error_id="AUTH-OPERATOR-KEY",
    what="operator key",
  )
  resp = client.request("POST", DROP_STAFF_PATH, headers=csrf_headers(client))
  body = json_or_none(resp)
  if resp.status != 200 or not isinstance(body, dict) or body.get("is_staff"):
    raise HarnessError(
      "AUTH-DROP-STAFF",
      f"POST {DROP_STAFF_PATH} answered HTTP {resp.status}; "
      "session is not demoted",
    )
  after = client.get(SESSION_PATH)
  identity = json_or_none(after)
  if after.status != 200 or not isinstance(identity, dict):
    raise HarnessError(
      "AUTH-DROP-STAFF",
      f"GET {SESSION_PATH} after drop-staff answered HTTP {after.status}",
    )
  if identity.get("is_staff"):
    raise HarnessError(
      "AUTH-DROP-STAFF", "session still reports is_staff after drop-staff"
    )
  return identity


def count_active_nonstaff_keys(username: str) -> int:
  """Count the active non-staff API keys of ``username`` (read-only ORM).

  The API cannot answer this (``GET /api/user-api-key/`` shows only the
  newest key prefix), so ``--remint`` asks the read-only DB session. The
  rotate route revokes every active key of the (user, non-staff) pair, so
  more than one means rotation would also revoke a key the harness does
  not own.

  Args:
    username (str): Operator username (the non-staff identity's user).

  Returns:
    int: Active ``api_keys`` rows with ``is_staff`` false for the user.

  Examples:
    >>> count_active_nonstaff_keys("alice")  # doctest: +SKIP
    1
  """
  from hpcperfstats.site.lib.machine.models import ApiKey

  return ApiKey.objects.filter(
    username=username, is_active=True, is_staff=False
  ).count()


def _nonstaff_identity_for_remint(ctx: RunContext, client: RoleClient) -> dict:
  """Open the non-staff session ``--remint`` rotates from.

  Uses the stored test key when it still works; otherwise the operator
  key plus drop-staff (the same identity the key was minted in).

  Args:
    ctx (RunContext): Run context.
    client (RoleClient): Fresh ``nonstaff`` role client.

  Returns:
    dict: Non-staff ``/api/session/`` JSON.

  Raises:
    HarnessError: From ``drop_staff_session`` when no key opens a
      non-staff session.

  Examples:
    >>> _nonstaff_identity_for_remint(ctx, client)  # doctest: +SKIP
  """
  if ctx.secrets.test_key:
    try:
      return key_session(
        client,
        ctx.secrets.test_key,
        want_staff=False,
        error_id="AUTH-TEST-KEY",
        what="stored non-staff test key",
      )
    except HarnessError:
      if not ctx.secrets.operator_key:
        raise
      ctx.log("stored test key unusable; re-minting via operator drop-staff")
      client.session.cookies.clear()
  return drop_staff_session(ctx, client)


def remint(ctx: RunContext) -> None:
  """Rotate the non-staff test key (``--remint``) and set ``minted_key``.

  Refuses when more than one active non-staff key exists for the user, or
  when that number cannot be determined, because the rotate route revokes
  all of them.

  Args:
    ctx (RunContext): Run context.

  Returns:
    None

  Raises:
    HarnessError: ``AUTH-REMINT-REFUSED`` when the key count is above one
      or unknown; ``AUTH-REMINT`` when the rotate route fails; errors from
      the non-staff session bootstrap.

  Examples:
    >>> remint(ctx)  # doctest: +SKIP
  """
  client = ctx.client_for("nonstaff")
  identity = _nonstaff_identity_for_remint(ctx, client)
  _rotate(ctx, client, identity, "--remint")


def _rotate(
  ctx: RunContext, client: RoleClient, identity: dict, flag: str
) -> None:
  """Rotate the key of a non-staff session and set ``ctx.minted_key``.

  Refuses when more than one active non-staff key exists for the user, or
  when that number cannot be determined, because the rotate route revokes
  all of them.

  Args:
    ctx (RunContext): Run context.
    client (RoleClient): ``nonstaff`` client holding a non-staff session.
    identity (dict): That session's ``/api/session/`` JSON.
    flag (str): Wrapper flag named in messages (``--remint``,
      ``--mint-only``).

  Returns:
    None

  Raises:
    HarnessError: ``AUTH-REMINT-REFUSED`` when the key count is above one
      or unknown; ``AUTH-REMINT`` when the rotate route fails.

  Examples:
    >>> _rotate(ctx, client, identity, "--remint")  # doctest: +SKIP
  """
  username = str(identity.get("username") or "")
  try:
    active = count_active_nonstaff_keys(username)
  except Exception as exc:  # any DB/ORM failure means "unknown": refuse
    raise HarnessError(
      "AUTH-REMINT-REFUSED",
      "cannot determine how many active non-staff keys "
      f"{username!r} has ({type(exc).__name__}); rotation revokes all of "
      f"them, so {flag} refuses",
    ) from exc
  if active > 1:
    raise HarnessError(
      "AUTH-REMINT-REFUSED",
      f"{username!r} has {active} active non-staff API keys; rotation would "
      "revoke every one of them, not only the smoke test key. Revoke the "
      f"extra keys first, then re-run {flag}",
    )
  resp = client.request("POST", ROTATE_PATH, headers=csrf_headers(client))
  body = json_or_none(resp)
  raw = body.get("raw_key") if isinstance(body, dict) else None
  if resp.status != 200 or not raw:
    raise HarnessError(
      "AUTH-REMINT",
      f"POST {ROTATE_PATH} answered HTTP {resp.status} without a new key",
    )
  ctx.minted_key = str(raw)
  ctx.side_effects.append(f"rotated the non-staff test key ({flag})")
  _identities(ctx)["nonstaff"] = identity
  _verify_minted(ctx)


def mint(ctx: RunContext, *, rotate_existing: bool = False) -> None:
  """Mint the non-staff test key once and set ``ctx.minted_key``.

  Order: fresh jar + operator key header (first request only), then
  drop-staff, then ``GET /api/user-api-key/``. With ``rotate_existing``
  (``--mint-only``: the operator has no stored key file), an active
  non-staff key the route will not show again is rotated from that same
  session instead of refused.

  Args:
    ctx (RunContext): Run context.
    rotate_existing (bool): Rotate an existing active non-staff key.

  Returns:
    None

  Raises:
    HarnessError: ``AUTH-NONSTAFF-KEY-EXISTS`` when the operator already
      owns an active non-staff key (``raw_key`` null; use ``--remint``)
      and ``rotate_existing`` is False; ``AUTH-MINT`` when the key route
      fails; rotation and bootstrap errors.

  Examples:
    >>> mint(ctx)  # doctest: +SKIP
  """
  client = ctx.client_for("nonstaff")
  identity = drop_staff_session(ctx, client)
  resp = client.get(USER_KEY_PATH)
  body = json_or_none(resp)
  if resp.status != 200 or not isinstance(body, dict):
    raise HarnessError(
      "AUTH-MINT", f"GET {USER_KEY_PATH} answered HTTP {resp.status}"
    )
  raw = body.get("raw_key")
  if not raw and rotate_existing:
    ctx.log("an active non-staff key exists but none is stored; rotating it")
    _rotate(ctx, client, identity, "--mint-only")
    return
  if not raw:
    raise HarnessError(
      "AUTH-NONSTAFF-KEY-EXISTS",
      f"{identity.get('username')!r} already has an active non-staff key "
      f"(prefix {body.get('key_prefix')!r}) but no test key was supplied; "
      "run the wrapper with --remint to rotate it into a new test key",
    )
  ctx.minted_key = str(raw)
  ctx.side_effects.append("minted the non-staff test key (first run)")
  _identities(ctx)["nonstaff"] = identity


def _verify_minted(ctx: RunContext) -> None:
  """Re-open the non-staff role jar from the new key; never raises.

  Runs after the key exists, so a failure is a finding and the key still
  reaches the wrapper.

  Args:
    ctx (RunContext): Run context with ``minted_key`` set.

  Returns:
    None

  Examples:
    >>> _verify_minted(ctx)  # doctest: +SKIP
  """
  try:
    rebootstrap(ctx, "nonstaff")
  except HarnessError as err:
    ctx.emit(
      Finding(
        id="AUTH-REMINT-VERIFY",
        severity="fail",
        layer="auth",
        why_live="real-auth",
        message=f"new test key does not open a session: {err.message}",
      )
    )


def rebootstrap(ctx: RunContext, role: str) -> dict:
  """Replace ``role``'s jar with a fresh one opened from its API key.

  Args:
    ctx (RunContext): Run context.
    role (str): ``operator`` or ``nonstaff``.

  Returns:
    dict: The new ``/api/session/`` JSON.

  Raises:
    HarnessError: ``AUTH-REBOOTSTRAP`` when the role has no key or the key
      no longer opens the expected session.

  Examples:
    >>> rebootstrap(ctx, "nonstaff")["is_staff"]  # doctest: +SKIP
    False
  """
  key = key_for_role(ctx, role)
  if not key:
    raise HarnessError("AUTH-REBOOTSTRAP", f"role {role} has no API key")
  old = ctx.clients.pop(role, None)
  if old is not None:
    old.session.close()
  identity = key_session(
    ctx.client_for(role),
    key,
    want_staff=role == "operator",
    error_id="AUTH-REBOOTSTRAP",
    what=f"{role} key",
  )
  _identities(ctx)[role] = identity
  return identity


def request_as(
  ctx: RunContext, role: str, method: str, path: str, **kw: Any
) -> SmokeResponse:
  """Send a request as ``role``, re-bootstrapping once on an expired session.

  A 401 on a key-backed role whose session was open means the session
  expired mid-run: record ``AUTH-SESSION-EXPIRED`` (warn), open a new jar
  from the key and repeat the request once. Anonymous and OAuth requests
  are passed through unchanged.

  Args:
    ctx (RunContext): Run context.
    role (str): Role name.
    method (str): HTTP method.
    path (str): Site path.
    **kw (Any): ``RoleClient.request`` keyword arguments (``params``,
      ``headers``, ``json``, ``expensive``, ``retry``).

  Returns:
    SmokeResponse: The (possibly repeated) response.

  Raises:
    HarnessError: From ``rebootstrap`` when the key no longer works.

  Examples:
    >>> request_as(ctx, "nonstaff", "GET", "/api/home/")  # doctest: +SKIP
  """
  resp = ctx.client_for(role).request(method, path, **kw)
  if (
    resp.status == 401
    and role in KEY_ROLES
    and role in (ctx.session_identity or {})
  ):
    ctx.emit(
      Finding(
        id="AUTH-SESSION-EXPIRED",
        severity="warn",
        layer="auth",
        why_live="real-auth",
        message=f"{role} session answered 401 mid-run; re-bootstrapped "
        "from the key",
        url=resp.url,
        role=role,
        http_status=401,
      )
    )
    rebootstrap(ctx, role)
    resp = ctx.client_for(role).request(method, path, **kw)
  return resp


def install_oauth_cookie(ctx: RunContext) -> None:
  """Put the pasted ``sessionid`` into the ``oauth`` role jar only.

  Args:
    ctx (RunContext): Run context.

  Returns:
    None

  Examples:
    >>> install_oauth_cookie(ctx)  # doctest: +SKIP
  """
  ctx.client_for("oauth").session.cookies.set(
    "sessionid",
    ctx.secrets.sessionid,
    domain=ctx.config.hostname,
    path="/",
    secure=True,
  )


def bootstrap(ctx: RunContext) -> None:
  """Prepare every role jar for the run (CLI integration point 2).

  Opens the operator session (profile ``full``), the non-staff session
  from the stored test key, a re-mint (``--remint``) or a first mint (with
  ``--mint-only``, a rotation when an active non-staff key exists but none
  is stored), and loads the pasted OAuth cookie. A key minted here is left in
  ``ctx.minted_key``; the CLI writes the single ``minted-key`` protocol
  line after this returns.

  Args:
    ctx (RunContext): Run context.

  Returns:
    None

  Raises:
    HarnessError: When a needed role cannot be bootstrapped
      (``AUTH-OPERATOR-KEY``, ``AUTH-TEST-KEY``, ``AUTH-NO-NONSTAFF-KEY``,
      ``AUTH-NONSTAFF-KEY-EXISTS``, ``AUTH-REMINT-REFUSED``, ...).

  Examples:
    >>> bootstrap(ctx)  # doctest: +SKIP
  """
  cfg = ctx.config
  _identities(ctx)
  ctx.client_for("anon")
  if cfg.profile == "full" and ctx.secrets.operator_key:
    ensure_operator(ctx)
  if ctx.secrets.sessionid and not (cfg.no_oauth or cfg.non_interactive):
    install_oauth_cookie(ctx)
  if cfg.remint:
    remint(ctx)
    return
  if ctx.secrets.test_key:
    _identities(ctx)["nonstaff"] = key_session(
      ctx.client_for("nonstaff"),
      ctx.secrets.test_key,
      want_staff=False,
      error_id="AUTH-TEST-KEY",
      what="stored non-staff test key (use --remint if it was revoked)",
    )
    return
  mint(ctx, rotate_existing=cfg.mint_only)
