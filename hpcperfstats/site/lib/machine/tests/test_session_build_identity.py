"""Staff-only build identity in ``GET /api/session/`` (commit, build time,
latest applied machine migration) and the image-side file that feeds it."""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from django.test import RequestFactory

from hpcperfstats.site import build_identity

pytestmark = pytest.mark.django_db(databases=[])

_REPO_ROOT = Path(__file__).resolve().parents[5]
_COMMIT = "0123456789abcdef0123456789abcdef01234567"


@pytest.fixture(autouse=True)
def _reset_build_identity_caches():
  build_identity.load_build_identity.cache_clear()
  build_identity.reset_migration_head_cache()
  yield
  build_identity.load_build_identity.cache_clear()
  build_identity.reset_migration_head_cache()


def test_missing_file_gives_nulls(tmp_path):
  assert build_identity.read_build_identity(tmp_path / "absent.json") == {
    "commit": None,
    "built_at": None,
  }


def test_valid_file_is_read(tmp_path):
  path = tmp_path / "build_identity.json"
  path.write_text(
    json.dumps({"commit": _COMMIT, "built_at": "2026-11-30T12:00:00Z"})
  )
  assert build_identity.read_build_identity(path) == {
    "commit": _COMMIT,
    "built_at": "2026-11-30T12:00:00Z",
  }


@pytest.mark.parametrize(
  "content",
  [
    "not json",
    "[1, 2]",
    json.dumps({"commit": "unknown", "built_at": 5}),
    json.dumps({"commit": "<script>", "built_at": "x" * 200}),
  ],
)
def test_malformed_or_untyped_values_give_nulls(tmp_path, content):
  path = tmp_path / "build_identity.json"
  path.write_text(content)
  assert build_identity.read_build_identity(path) == {
    "commit": None,
    "built_at": None,
  }


def test_null_commit_keeps_build_time(tmp_path):
  path = tmp_path / "build_identity.json"
  path.write_text(json.dumps({"commit": None, "built_at": "2026-11-30T1Z"}))
  assert build_identity.read_build_identity(path) == {
    "commit": None,
    "built_at": "2026-11-30T1Z",
  }


def _migration_qs(head):
  qs = MagicMock()
  chain = qs.filter.return_value.order_by.return_value.values_list
  chain.return_value.first.return_value = head
  return qs


def test_migration_head_cached_after_success():
  qs = _migration_qs("0050_x")
  with patch.object(
    build_identity, "_applied_migration_queryset", return_value=qs
  ) as loader:
    assert build_identity.migration_head() == "0050_x"
    assert build_identity.migration_head() == "0050_x"
  assert loader.call_count == 1
  qs.filter.assert_called_once_with(app="machine")
  qs.filter.return_value.order_by.assert_called_once_with("-name")


def test_migration_head_failure_is_not_cached():
  with patch.object(
    build_identity,
    "_applied_migration_queryset",
    side_effect=[RuntimeError("db down"), _migration_qs("0051_y")],
  ):
    assert build_identity.migration_head() is None
    assert build_identity.migration_head() == "0051_y"


def test_session_build_payload_combines_file_and_migration(tmp_path):
  path = tmp_path / "build_identity.json"
  path.write_text(json.dumps({"commit": _COMMIT, "built_at": "t"}))
  with (
    patch.object(build_identity, "BUILD_IDENTITY_PATH", path),
    patch.object(build_identity, "migration_head", return_value="0050_x"),
  ):
    assert build_identity.session_build_payload() == {
      "commit": _COMMIT,
      "built_at": "t",
      "migration_head": "0050_x",
    }


def _session_response(is_staff):
  from hpcperfstats.site.lib.machine import api

  request = RequestFactory().get("/api/session/")
  request.session = {"username": "op", "is_staff": is_staff}
  payload = {"commit": _COMMIT, "built_at": "t", "migration_head": "0050_x"}
  with (
    patch.object(api, "_require_auth", return_value=None),
    patch.object(api.cfg, "get_host_name_ext", return_value="cluster"),
    patch.object(
      api, "session_build_payload", return_value=payload
    ) as build_payload,
  ):
    response = api.session_info(request)
  return response, build_payload


def test_staff_session_has_build_identity():
  response, build_payload = _session_response(True)
  assert response.status_code == 200
  assert response.data["build"] == {
    "commit": _COMMIT,
    "built_at": "t",
    "migration_head": "0050_x",
  }
  build_payload.assert_called_once_with()


def test_non_staff_session_gains_no_fields():
  response, build_payload = _session_response(False)
  assert response.status_code == 200
  assert set(response.data) == {
    "logged_in",
    "username",
    "is_staff",
    "machine_name",
    "separate_test_login",
  }
  build_payload.assert_not_called()


def test_session_serializer_accepts_staff_wire_with_nulls():
  from hpcperfstats.site.lib.machine.openapi_serializers import (
    SessionInfoSerializer,
  )

  wire = {
    "logged_in": True,
    "username": "op",
    "is_staff": True,
    "machine_name": "cluster",
    "separate_test_login": False,
    "build": {"commit": None, "built_at": None, "migration_head": None},
  }
  serializer = SessionInfoSerializer(data=wire)
  assert serializer.is_valid(), serializer.errors


def test_dockerfile_writes_build_identity_before_dropping_git():
  dockerfile = (
    _REPO_ROOT / "services-conf" / "pipeline_web.Dockerfile"
  ).read_text(encoding="utf-8")
  base = dockerfile.split("AS hpcperfstats-base", 1)[1].split(
    "AS hpcperfstats-pipeline-refresh", 1
  )[0]
  copy_idx = base.index("COPY --chown=hpcperfstats:hpcperfstats . .")
  write_idx = base.index("hpcperfstats/site/build_identity.json")
  strip_idx = base.index("rm -rf /home/hpcperfstats/.git")
  assert copy_idx < write_idx < strip_idx
  # The arg must be declared in this stage, or the RUN sees it empty.
  assert re.search(r"^ARG HPCPERFSTATS_GIT_COMMIT=unknown$", base, re.M)
  assert "date -u +%Y-%m-%dT%H:%M:%SZ" in base
  # Same RUN as the strip so no layer keeps .git next to the identity file.
  run = base[base.rindex("\nRUN ", 0, write_idx) : strip_idx]
  assert "\nRUN " not in run[1:]


def test_build_identity_file_name_matches_module():
  assert (
    Path(build_identity.__file__).with_name("build_identity.json")
  ) == build_identity.BUILD_IDENTITY_PATH
