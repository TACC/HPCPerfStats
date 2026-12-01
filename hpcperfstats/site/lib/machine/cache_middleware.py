"""
Per-response cache timeout for @cache_page-style view caching.

Attributes:
  logger: Module logger for unreadable page-cache entries.
  PAGE_CACHE_KEY_VERSION: Version embedded in every ``dynamic_cache_page``
    key. Bump it when a cached response class or response shape changes, so
    entries pickled by the previous release are never read.
  PAGE_CACHE_KEY_PREFIX: ``key_prefix`` that ``dynamic_cache_page`` and the
    staff page-cache invalidation build keys with.
  CACHE_IDENTITY_HEADER: Request header, set only by the middleware, that
    names the caller (``username|is_staff``); listed in ``Vary`` so every
    cached entry belongs to one identity.
  CACHE_IDENTITY_META: ``request.META`` key Django reads for
    ``CACHE_IDENTITY_HEADER``.
  _UNPICKLE_ERRORS: Exceptions ``pickle.loads`` raises for an entry written
    by other code (removed or renamed class or module, truncated bytes).
  _logged_unpickle_prefixes: Key prefixes already warned about in this
    process, so each prefix logs once.
"""

from __future__ import annotations

import logging
import pickle
from typing import Any

from django.core.cache import caches
from django.middleware.cache import CacheMiddleware
from django.utils.cache import patch_vary_headers
from django.utils.decorators import decorator_from_middleware_with_args

logger = logging.getLogger(__name__)

PAGE_CACHE_KEY_VERSION = 2
PAGE_CACHE_KEY_PREFIX = f"page-v{PAGE_CACHE_KEY_VERSION}"
CACHE_IDENTITY_HEADER = "X-Hpc-Cache-Identity"
CACHE_IDENTITY_META = "HTTP_X_HPC_CACHE_IDENTITY"

_UNPICKLE_ERRORS = (
  pickle.UnpicklingError,
  AttributeError,
  ImportError,
  EOFError,
  IndexError,
  KeyError,
  TypeError,
  ValueError,
)
_logged_unpickle_prefixes: set[str] = set()


class _MissOnUnpickleErrorCache:
  """
  Cache proxy whose ``get`` reports an undecodable entry as a miss.

  Every other attribute is the wrapped Django cache's. Backend connection
  errors (django-valkey ``ConnectionInterrupted``) are not in
  ``_UNPICKLE_ERRORS`` and still propagate.

  Attributes:
    _cache: Wrapped Django cache backend.
    _key_prefix: Page-cache key prefix named in the warning.
  """

  def __init__(self, cache: Any, key_prefix: str) -> None:
    """
    Wrap ``cache`` for the page cache that uses ``key_prefix``.

    Args:
      cache (Any): Django cache backend (``caches[alias]``).
      key_prefix (str): Page-cache key prefix, for the warning only.

    Returns:
      None

    Examples:
      >>> from django.core.cache import caches
      >>> proxy = _MissOnUnpickleErrorCache(caches["default"], "page-v2")
      >>> proxy.get("absent-doctest-key", "miss")
      'miss'
    """
    self._cache = cache
    self._key_prefix = key_prefix

  def get(self, key: str, default: Any = None, version: Any = None) -> Any:
    """
    Return the cached value, or ``default`` when it cannot be unpickled.

    The first failure per key prefix in a process logs a warning; the
    middleware then recomputes the response and overwrites the entry.

    Args:
      key (str): Full page-cache or cache-header key.
      default (Any): Value returned on a miss or an undecodable entry.
      version (Any): Cache key version (``int``), or ``None`` for the
        backend default.

    Returns:
      Any: Cached value, or ``default``.

    Examples:
      >>> from django.core.cache import caches
      >>> proxy = _MissOnUnpickleErrorCache(caches["default"], "page-v2")
      >>> proxy.get("absent-doctest-key") is None
      True
    """
    try:
      return self._cache.get(key, default, version=version)
    except _UNPICKLE_ERRORS as exc:
      if self._key_prefix not in _logged_unpickle_prefixes:
        _logged_unpickle_prefixes.add(self._key_prefix)
        logger.warning(
          "page cache key_prefix=%r: unreadable entry treated as a miss "
          "(%s: %s); recomputing",
          self._key_prefix,
          type(exc).__name__,
          exc,
        )
      return default

  def __getattr__(self, name: str) -> Any:
    """
    Delegate every other cache method (``set``, ``delete``, ...).

    Args:
      name (str): Attribute name looked up on the wrapped cache.

    Returns:
      Any: The wrapped cache's attribute.

    Examples:
      >>> from django.core.cache import caches
      >>> proxy = _MissOnUnpickleErrorCache(caches["default"], "page-v2")
      >>> callable(proxy.set)
      True
    """
    return getattr(self._cache, name)


class DynamicTimeoutCacheMiddleware(CacheMiddleware):
  """
  CacheMiddleware that resolves ``page_timeout`` per response.

  Django's CacheMiddleware caches responses for a fixed timeout; this subclass
  sets ``page_timeout`` from ``timeout_resolver(request)`` before storing
  (None when the resolver raises), and reads through
  ``_MissOnUnpickleErrorCache`` so an entry that no longer unpickles is a
  miss instead of an HTTP 500. It also authenticates before the cache lookup
  and keys every entry by caller identity, so a cached response is never
  served to another user or to an unauthenticated request.

  Attributes:
    _timeout_resolver: Callable taking the request and returning the page
      TTL in seconds, or ``None`` when not given.
  """

  def __init__(
    self,
    get_response: Any,
    cache_timeout: Any | None = None,
    page_timeout: Any | None = None,
    **kwargs: Any,
  ) -> None:
    """
    Initialize a new instance.

    Args:
      get_response (Any): Get response passed to this helper.
      cache_timeout (Any | None): One of ``Any``, ``None``.
      page_timeout (Any | None): One of ``Any``, ``None``.
      **kwargs (Any): Extra keyword arguments forwarded to the wrapped API;
      keys and value types match that callee's signature.

    Returns:
      None

    Examples:
      >>> DynamicTimeoutCacheMiddleware(None, None, None)  # doctest: +SKIP
    """
    self._timeout_resolver = kwargs.pop("timeout_resolver", None)
    super().__init__(
      get_response,
      cache_timeout=cache_timeout,
      page_timeout=page_timeout,
      **kwargs,
    )

  @property
  def cache(self) -> _MissOnUnpickleErrorCache:
    """
    Return the configured cache wrapped so undecodable entries are misses.

    Django's cache middleware reads ``self.cache`` for every get and set;
    this override wraps ``caches[self.cache_alias]``.

    Returns:
      _MissOnUnpickleErrorCache: Proxy over the alias's cache backend.

    Examples:
      >>> mw = DynamicTimeoutCacheMiddleware(lambda r: None, cache_alias=None)
      >>> type(mw.cache).__name__
      '_MissOnUnpickleErrorCache'
    """
    return _MissOnUnpickleErrorCache(caches[self.cache_alias], self.key_prefix)

  def process_request(self, request: Any) -> Any:
    """
    Authenticate, then look up the cache entry for this caller only.

    Django's ``FetchFromCacheMiddleware.process_request`` returns a cached
    response before the view runs, keyed by URL and the response's ``Vary``
    headers. Here the canonical ``api._require_auth`` runs first: an
    unauthenticated request skips the cache (the view returns its own 401),
    and an authenticated one gets a server-set ``CACHE_IDENTITY_HEADER`` of
    ``username|is_staff`` that the stored entry varies on. A client-sent
    value of that header is discarded. For an authenticated request,
    ``request._hpc_cache`` is set to ``"hit"`` or ``"miss"`` for the
    ``Server-Timing`` header (``ServerTimingMiddleware``).

    Args:
      request (Any): Django ``HttpRequest`` with ``session`` attached by
        ``SessionMiddleware``.

    Returns:
      Any: Cached ``HttpResponse`` on a hit for this identity, else ``None``.

    Examples:
      >>> from django.test import RequestFactory
      >>> mw = DynamicTimeoutCacheMiddleware(lambda r: None)
      >>> req = RequestFactory().get("/api/x/", HTTP_X_HPC_CACHE_IDENTITY="a|1")
      >>> req.session = {}
      >>> mw.process_request(req) is None, CACHE_IDENTITY_META in req.META
      (True, False)
    """
    from . import api  # api imports this module at load time

    request.META.pop(CACHE_IDENTITY_META, None)
    if api._require_auth(request) is not None:
      request._cache_update_cache = False
      return None
    session = getattr(request, "session", {})
    request.META[CACHE_IDENTITY_META] = (
      f"{session.get('username', '')}|{int(bool(session.get('is_staff')))}"
    )
    cached = super().process_request(request)
    request._hpc_cache = "miss" if cached is None else "hit"
    return cached

  def process_response(self, request: Any, response: Any) -> Any:
    """
    Process the response.

    Args:
      request (Any): Request passed to this helper.
      response (Any): Response passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> from django.http import HttpResponse
      >>> from django.test import RequestFactory
      >>> mw = DynamicTimeoutCacheMiddleware(
      ...   lambda r: None, timeout_resolver=lambda r: 30
      ... )
      >>> resp = HttpResponse(b"ok")
      >>> mw.process_response(RequestFactory().post("/"), resp) is resp
      True
      >>> mw.page_timeout
      30
    """
    if self._timeout_resolver is not None:
      try:
        self.page_timeout = self._timeout_resolver(request)
      except Exception:
        self.page_timeout = None
    if CACHE_IDENTITY_META in request.META:
      patch_vary_headers(response, (CACHE_IDENTITY_HEADER,))
    return super().process_response(request, response)


def dynamic_cache_page(timeout_resolver: Any) -> Any:
  """
  Like Django's cache_page but ``timeout_resolver(request)`` sets each TTL.

  Uses the default cache alias and ``PAGE_CACHE_KEY_PREFIX`` as the key
  prefix.

  Args:
    timeout_resolver (Any): Callable taking the request and returning the
      page TTL in seconds, or ``None``.

  Returns:
    Any: View decorator.

  Examples:
    >>> dynamic_cache_page(lambda request: 60)  # doctest: +SKIP
  """
  # Passing explicit values (not omitting the kwargs) keeps the
  # CACHE_MIDDLEWARE_* settings out of the key and alias.
  return decorator_from_middleware_with_args(DynamicTimeoutCacheMiddleware)(
    timeout_resolver=timeout_resolver,
    page_timeout=None,
    cache_alias=None,
    key_prefix=PAGE_CACHE_KEY_PREFIX,
  )
