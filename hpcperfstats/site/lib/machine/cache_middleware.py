"""
Per-response cache timeout for @cache_page-style view caching.
"""

from __future__ import annotations

from typing import Any

from django.middleware.cache import CacheMiddleware
from django.utils.decorators import decorator_from_middleware_with_args


class DynamicTimeoutCacheMiddleware(CacheMiddleware):
  """
  CacheMiddleware that resolves ``page_timeout`` per response.

  Django's CacheMiddleware caches responses for a fixed timeout; this subclass
  sets ``page_timeout`` from ``timeout_resolver(request)`` before storing
  (None when the resolver raises).

  Attributes:
    _timeout_resolver: Attribute.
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

  def process_response(self, request: Any, response: Any) -> Any:
    """
    Process the response.

    Args:
      request (Any): Request passed to this helper.
      response (Any): Response passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> DynamicTimeoutCacheMiddleware().process_response(None, None)
    """
    if self._timeout_resolver is not None:
      try:
        self.page_timeout = self._timeout_resolver(request)
      except Exception:
        self.page_timeout = None
    return super().process_response(request, response)


def dynamic_cache_page(timeout_resolver: Any) -> Any:
  """
  Like Django's cache_page but ``timeout_resolver(request)`` sets each TTL.

  Uses the default cache alias and an empty key prefix, as ``cache_page``
  does when called without ``cache`` / ``key_prefix``.

  Args:
    timeout_resolver (Any): Callable taking the request and returning the
      page TTL in seconds, or ``None``.

  Returns:
    Any: View decorator.

  Examples:
    >>> dynamic_cache_page(lambda request: 60)  # doctest: +SKIP
  """
  # Passing None (not omitting the kwargs) selects cache_page's defaults
  # instead of the CACHE_MIDDLEWARE_* settings.
  return decorator_from_middleware_with_args(DynamicTimeoutCacheMiddleware)(
    timeout_resolver=timeout_resolver,
    page_timeout=None,
    cache_alias=None,
    key_prefix=None,
  )
