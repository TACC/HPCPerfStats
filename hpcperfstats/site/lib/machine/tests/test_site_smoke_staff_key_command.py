"""site_smoke_staff_key and API key expiry against the compose Postgres.

Covers the per-run staff key of the unattended deployed-site smoke: mint
(row flags, expiry, one stdout line, audit line without the raw key, TTL
bounds, bounded purge of old smoke rows), revoke (own rows only,
idempotent), keys rejected after revoke and expiry, and the smoke staff
session that ends with its key while other API-key sessions keep theirs.
"""

from __future__ import annotations

import io
from datetime import timedelta

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client
from django.utils import timezone

from hpcperfstats.site.lib.machine.management.commands import (
  site_smoke_staff_key as cmd,
)
from hpcperfstats.site.lib.machine.models import (
  SITE_SMOKE_STAFF_USERNAME,
  ApiKey,
)

pytestmark = pytest.mark.django_db

SESSION_PATH = "/api/session/"


def _mint(ttl: int = 900) -> tuple[str, str, str]:
  """Run ``mint`` and return (key id, raw key, stderr text)."""
  out, err = io.StringIO(), io.StringIO()
  call_command(
    "site_smoke_staff_key",
    "mint",
    "--ttl-seconds",
    str(ttl),
    stdout=out,
    stderr=err,
  )
  lines = out.getvalue().splitlines()
  assert len(lines) == 1
  key_id, raw = lines[0].split(" ")
  return key_id, raw, err.getvalue()


def _revoke(key_id: str) -> str:
  """Run ``revoke`` and return its stderr text."""
  err = io.StringIO()
  call_command(
    "site_smoke_staff_key",
    "revoke",
    "--key-id",
    key_id,
    stdout=io.StringIO(),
    stderr=err,
  )
  return err.getvalue()


def _row(username: str, *, age_days: float, active: bool, expired: bool):
  """Create a key row of ``username`` with a backdated ``created_at``."""
  now = timezone.now()
  obj, _ = ApiKey.create_from_raw_key(
    username,
    is_staff=True,
    expires_at=now - timedelta(hours=1) if expired else now + timedelta(1),
  )
  ApiKey.objects.filter(key=obj.key).update(
    created_at=now - timedelta(days=age_days), is_active=active
  )
  return obj.key


def test_mint_creates_an_expiring_staff_key_and_audits_without_the_key():
  before = timezone.now()
  key_id, raw, err = _mint(ttl=900)
  row = ApiKey.objects.get(key=key_id)
  assert key_id == ApiKey.hash_raw_key(raw)
  assert row.username == SITE_SMOKE_STAFF_USERNAME
  assert row.is_staff and row.is_active
  assert before + timedelta(seconds=899) <= row.expires_at
  assert row.expires_at <= timezone.now() + timedelta(seconds=901)
  assert f"site-smoke-staff-key mint id={key_id[:12]} " in err
  assert f"user={SITE_SMOKE_STAFF_USERNAME} " in err
  assert "purged=0" in err
  assert raw not in err and raw[:12] not in err


@pytest.mark.parametrize("ttl", [0, -5, cmd.SMOKE_STAFF_KEY_MAX_TTL_SEC + 1])
def test_mint_rejects_a_ttl_outside_bounds(ttl):
  with pytest.raises(CommandError, match="--ttl-seconds"):
    _mint(ttl=ttl)
  assert not ApiKey.objects.filter(username=SITE_SMOKE_STAFF_USERNAME).exists()


def test_mint_purges_only_old_inactive_or_expired_smoke_rows():
  old_revoked = _row(
    SITE_SMOKE_STAFF_USERNAME, age_days=31, active=False, expired=False
  )
  old_expired = _row(
    SITE_SMOKE_STAFF_USERNAME, age_days=31, active=True, expired=True
  )
  recent_revoked = _row(
    SITE_SMOKE_STAFF_USERNAME, age_days=29, active=False, expired=True
  )
  old_live = _row(
    SITE_SMOKE_STAFF_USERNAME, age_days=31, active=True, expired=False
  )
  other_user = _row("alice", age_days=400, active=False, expired=True)
  _, _, err = _mint()
  remaining = set(ApiKey.objects.values_list("key", flat=True))
  assert "purged=2" in err
  assert old_revoked not in remaining and old_expired not in remaining
  assert {recent_revoked, old_live, other_user} <= remaining


def test_purge_deletes_at_most_one_batch(monkeypatch):
  monkeypatch.setattr(cmd, "SMOKE_STAFF_KEY_PURGE_BATCH", 2)
  for _ in range(3):
    _row(SITE_SMOKE_STAFF_USERNAME, age_days=40, active=False, expired=True)
  assert cmd.purge_old_smoke_keys(timezone.now()) == 2
  assert ApiKey.objects.filter(username=SITE_SMOKE_STAFF_USERNAME).count() == 1


def test_revoke_touches_only_the_smoke_users_key_and_is_idempotent():
  key_id, _, _ = _mint()
  other, _ = ApiKey.create_from_raw_key("alice", is_staff=True)
  assert _revoke(other.key).strip().endswith("result=absent")
  assert ApiKey.objects.get(key=other.key).is_active
  assert _revoke(key_id).strip() == (
    f"site-smoke-staff-key revoke id={key_id[:12]} result=revoked"
  )
  assert not ApiKey.objects.get(key=key_id).is_active
  assert _revoke(key_id).strip().endswith("result=absent")


def test_revoke_rejects_a_malformed_key_id():
  with pytest.raises(CommandError, match="--key-id"):
    _revoke("not-a-key-id")


def test_minted_key_opens_a_staff_session_and_is_rejected_after_revoke():
  key_id, raw, _ = _mint()
  resp = Client().get(SESSION_PATH, HTTP_X_API_KEY=raw)
  assert resp.status_code == 200
  assert resp.json()["is_staff"] is True
  _revoke(key_id)
  resp = Client().get(SESSION_PATH, HTTP_X_API_KEY=raw)
  assert resp.status_code == 401
  assert resp.json()["detail"] == "Invalid or inactive API key"


def test_expired_key_is_rejected_and_null_expiry_never_expires():
  expired, expired_raw = ApiKey.create_from_raw_key(
    "alice", is_staff=False, expires_at=timezone.now() - timedelta(seconds=1)
  )
  _, forever_raw = ApiKey.create_from_raw_key("bob", is_staff=False)
  assert Client().get(SESSION_PATH, HTTP_X_API_KEY=expired_raw).status_code == (
    401
  )
  assert ApiKey.usable(expired.key) is None
  assert Client().get(SESSION_PATH, HTTP_X_API_KEY=forever_raw).status_code == (
    200
  )


@pytest.mark.parametrize("end", ["revoke", "expire"])
def test_smoke_staff_session_ends_with_its_key(end):
  key_id, raw, _ = _mint()
  client = Client()
  assert client.get(SESSION_PATH, HTTP_X_API_KEY=raw).status_code == 200
  assert client.get(SESSION_PATH).status_code == 200
  if end == "revoke":
    _revoke(key_id)
  else:
    ApiKey.objects.filter(key=key_id).update(
      expires_at=timezone.now() - timedelta(seconds=1)
    )
  assert client.get(SESSION_PATH).status_code == 401


def test_other_api_key_sessions_outlive_a_revoked_key():
  obj, raw = ApiKey.create_from_raw_key("alice", is_staff=False)
  client = Client()
  assert client.get(SESSION_PATH, HTTP_X_API_KEY=raw).status_code == 200
  ApiKey.objects.filter(key=obj.key).update(is_active=False)
  assert client.get(SESSION_PATH).status_code == 200
