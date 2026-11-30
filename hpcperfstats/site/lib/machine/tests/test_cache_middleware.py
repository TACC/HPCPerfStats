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
from rest_framework.response import Response

from hpcperfstats.site.lib.machine import cache_middleware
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

  cached_view = dynamic_cache_page(lambda r: 60)(view)
  path = "/api/test-unpickle-miss/"
  assert cached_view(RequestFactory().get(path)).status_code == 200
  monkeypatch.delattr(sys.modules[__name__], "_DeletedResponse")

  with caplog.at_level(logging.WARNING):
    response = cached_view(RequestFactory().get(path))
    assert cached_view(RequestFactory().get(path)).status_code == 200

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
