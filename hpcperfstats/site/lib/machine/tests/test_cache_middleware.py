"""Tests for DynamicTimeoutCacheMiddleware."""

import logging
import sys
from unittest.mock import MagicMock, patch

import pytest
from django.core.cache import cache
from django.http import HttpResponse
from django.middleware.cache import CacheMiddleware
from django.test import RequestFactory
from django.utils.cache import (
  _generate_cache_key,
  get_cache_key,
  learn_cache_key,
)
from rest_framework.decorators import api_view
from rest_framework.response import Response

from hpcperfstats.site.lib.machine import api, cache_middleware
from hpcperfstats.site.lib.machine.cache_middleware import (
  PAGE_CACHE_KEY_PREFIX,
  PAGE_CACHE_KEY_VERSION,
  DynamicTimeoutCacheMiddleware,
  dynamic_cache_page,
)

pytestmark = pytest.mark.machine_unit_mock


class _DeletedResponse(HttpResponse):
  """Response class the test deletes after caching, like a removed view class."""


def test_process_response_uses_timeout_resolver():
  captured = []

  def spy_process(self, request, response):
    captured.append(self.page_timeout)
    return response

  get_response = MagicMock()
  mw = DynamicTimeoutCacheMiddleware(
    get_response, page_timeout=1, timeout_resolver=lambda r: 42
  )
  request = MagicMock()
  response = MagicMock()
  with patch.object(CacheMiddleware, "process_response", spy_process):
    out = mw.process_response(request, response)
  assert out is response
  assert captured == [42]


def test_process_response_resolver_exception_sets_none_timeout():
  captured = []

  def spy_process(self, request, response):
    captured.append(self.page_timeout)
    return response

  mw = DynamicTimeoutCacheMiddleware(
    MagicMock(),
    page_timeout=99,
    timeout_resolver=lambda r: (_ for _ in ()).throw(RuntimeError("x")),
  )
  with patch.object(CacheMiddleware, "process_response", spy_process):
    mw.process_response(MagicMock(), MagicMock())
  assert captured == [None]


def test_dynamic_cache_page_returns_decorator():
  dec = dynamic_cache_page(lambda r: 10)
  assert callable(dec)


def test_process_request_treats_unpicklable_entry_as_miss(monkeypatch, caplog):
  """A cached response whose class was deleted is recomputed, not a 500."""
  cache.clear()
  monkeypatch.setattr(cache_middleware, "_logged_unpickle_prefixes", set())
  classes = [_DeletedResponse, HttpResponse]
  calls = []

  def view(request):
    calls.append(request.path)
    return classes[len(calls) - 1](b"body")

  def get(path):
    request = RequestFactory().get(path)
    request.session = _Session(_login("alice"))
    return cached_view(request)

  cached_view = dynamic_cache_page(lambda r: 60)(view)
  path = "/api/test-unpickle-miss/"
  assert get(path).status_code == 200
  monkeypatch.delattr(sys.modules[__name__], "_DeletedResponse")

  with caplog.at_level(logging.WARNING):
    response = get(path)
    assert get(path).status_code == 200

  assert response.status_code == 200
  assert type(response) is HttpResponse
  assert len(calls) == 2
  warnings = [r for r in caplog.records if PAGE_CACHE_KEY_PREFIX in r.message]
  assert len(warnings) == 1


def test_page_cache_key_prefix_carries_the_version():
  """The key prefix embeds PAGE_CACHE_KEY_VERSION, so a bump renames every key."""
  assert str(PAGE_CACHE_KEY_VERSION) in PAGE_CACHE_KEY_PREFIX
  request = RequestFactory().get("/api/jobs/histograms/")
  assert _generate_cache_key(
    request, "GET", [], PAGE_CACHE_KEY_PREFIX
  ) != _generate_cache_key(request, "GET", [], "")


def test_histogram_views_skip_entries_cached_under_the_unversioned_key():
  """Pre-deploy entries (empty key prefix) are never served by the histogram views."""
  from hpcperfstats.site.lib.machine import api

  for view, path in (
    (api.job_list_histograms, "/api/jobs/histograms/"),
    (api.job_list_histograms_batch, "/api/jobs/histograms/batch/"),
  ):
    cache.clear()
    query = {"group": "metric", "metric": "runtime", "metrics": "runtime"}
    request = RequestFactory().get(path, query)
    stale = HttpResponse(b"stale")
    cache.set(learn_cache_key(request, stale, 60, "", cache=cache), stale, 60)
    with (
      patch.object(api, "check_for_tokens", return_value=True),
      patch.object(api, "get_site_content_cache_timeout", return_value=60),
      patch.object(
        api, "_build_histogram_queryset", return_value=(MagicMock(), 0, {}, {})
      ),
    ):
      response = view(request)

    assert isinstance(response, Response), response.content
    assert b"stale" not in response.render().content
    assert response.status_code == 200
    request = RequestFactory().get(path, query)
    assert (
      get_cache_key(request, PAGE_CACHE_KEY_PREFIX, cache=cache) is not None
    )


class _Session(dict):
  """Dict session stand-in; ``flush`` empties it like a Django session."""

  def flush(self):
    self.clear()


def _login(username, is_staff=False):
  return {
    "access_token": f"test-login:{username}",
    "username": username,
    "is_staff": is_staff,
  }


def _identity_view():
  """Cached view that authenticates like the api views and echoes the caller."""
  calls = []

  @dynamic_cache_page(lambda r: 60)
  @api_view(["GET"])
  def view(request):
    calls.append(request.session.get("username"))
    err = api._require_auth(request)
    if err is not None:
      return err
    return Response(
      {
        "user": request.session.get("username"),
        "staff": bool(request.session.get("is_staff")),
      }
    )

  return view, calls


def _get(view, path, session=None, **headers):
  request = RequestFactory().get(path, **headers)
  request.session = _Session(session or {})
  response = view(request)
  response.render()
  return response


def test_cached_view_never_serves_anonymous_after_login():
  """An anonymous request after a logged-in one gets 401, not the cache."""
  cache.clear()
  view, _ = _identity_view()
  path = "/api/test-identity-anon/"
  assert _get(view, path, _login("alice")).status_code == 200

  response = _get(view, path)

  assert response.status_code == 401
  assert b"alice" not in response.content


def test_cached_view_partitions_by_user():
  """User B never receives user A's cached body."""
  cache.clear()
  view, calls = _identity_view()
  path = "/api/test-identity-users/"
  assert b"alice" in _get(view, path, _login("alice")).content

  response = _get(view, path, _login("bob"))

  assert response.status_code == 200
  assert b"bob" in response.content and b"alice" not in response.content
  assert calls == ["alice", "bob"]


def test_cached_view_partitions_by_staff_flag():
  """A non-staff session never receives the staff session's entry."""
  cache.clear()
  view, calls = _identity_view()
  path = "/api/test-identity-staff/"
  assert b'"staff":true' in _get(view, path, _login("alice", True)).content

  response = _get(view, path, _login("alice", False))

  assert b'"staff":false' in response.content
  assert len(calls) == 2


def test_cached_view_ignores_client_identity_header():
  """A forged identity header cannot turn an anonymous call into a hit."""
  cache.clear()
  view, _ = _identity_view()
  path = "/api/test-identity-forged/"
  assert _get(view, path, _login("alice")).status_code == 200

  response = _get(view, path, HTTP_X_HPC_CACHE_IDENTITY="alice|0")

  assert response.status_code == 401
  assert b"alice" not in response.content


def test_cached_view_still_hits_for_same_identity():
  """The same identity twice runs the view once, so caching still works."""
  cache.clear()
  view, calls = _identity_view()
  path = "/api/test-identity-hit/"

  first = _get(view, path, _login("alice"))
  second = _get(view, path, _login("alice"))

  assert first.content == second.content
  assert calls == ["alice"]


def test_server_timing_reports_miss_then_hit_through_dynamic_cache_page():
  """A replayed hit reports hit, not the miss header the entry may carry."""
  from hpcperfstats.site.hpcperfstats_site.middleware import (
    ServerTimingMiddleware,
  )

  cache.clear()
  view, calls = _identity_view()
  timed = ServerTimingMiddleware(view)
  path = "/api/test-server-timing/"

  def get():
    request = RequestFactory().get(path)
    request.session = _Session(_login("alice"))
    response = timed(request)
    response.render()
    return request, response

  miss_request, miss = get()
  hit_request, hit = get()

  assert (miss_request._hpc_cache, hit_request._hpc_cache) == ("miss", "hit")
  assert miss["Server-Timing"].endswith("cache;desc=miss")
  assert hit["Server-Timing"].endswith("cache;desc=hit")
  assert hit.content == miss.content
  assert calls == ["alice"]


def test_unauthenticated_cached_view_reports_no_cache_state():
  """An anonymous call skips the cache, so it is neither a hit nor a miss."""
  cache.clear()
  view, _ = _identity_view()
  request = RequestFactory().get("/api/test-server-timing-anon/")
  request.session = _Session({})
  assert view(request).status_code == 401
  assert not hasattr(request, "_hpc_cache")
