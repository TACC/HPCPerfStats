"""Import test helpers shared with the checkout's ``hpcperfstats/tests``.

In the container the helpers are mounted as the namespace package
``smoke_helpers``; on the host they are imported from
``hpcperfstats.tests``.

Attributes:
  CONTAINER_PACKAGE (str): Package name used in the container.
  HOST_PACKAGE (str): Package name used on the host.
"""

from __future__ import annotations

import importlib
from types import ModuleType

CONTAINER_PACKAGE = "smoke_helpers"
HOST_PACKAGE = "hpcperfstats.tests"


def import_helper(name: str) -> ModuleType:
  """Import ``smoke_helpers.<name>``, falling back to the host package.

  Only a missing ``smoke_helpers`` package or module triggers the fallback;
  an import error raised inside the helper itself propagates.

  Args:
    name (str): Module name such as ``urlconf_route_catalog``.

  Returns:
    ModuleType: The imported helper module.

  Raises:
    ModuleNotFoundError: When neither location has the module.

  Examples:
    >>> import_helper("urlconf_route_catalog").__name__  # doctest: +SKIP
    'hpcperfstats.tests.urlconf_route_catalog'
  """
  container_name = f"{CONTAINER_PACKAGE}.{name}"
  try:
    return importlib.import_module(container_name)
  except ModuleNotFoundError as exc:
    if exc.name not in (CONTAINER_PACKAGE, container_name):
      raise
  return importlib.import_module(f"{HOST_PACKAGE}.{name}")


def route_catalog() -> ModuleType:
  """Return the ``urlconf_route_catalog`` helper module.

  Returns:
    ModuleType: Module with ``EXPECTED_ROUTE_TEMPLATES``,
    ``collect_route_templates`` and ``build_pipeline_http_endpoint_specs``.

  Examples:
    >>> sorted(route_catalog().EXPECTED_ROUTE_TEMPLATES)[0]  # doctest: +SKIP
    ''
  """
  return import_helper("urlconf_route_catalog")


def playwright_axe() -> ModuleType:
  """Return the ``playwright_axe`` helper module.

  Returns:
    ModuleType: Module with the axe helpers.

  Examples:
    >>> playwright_axe()  # doctest: +SKIP
  """
  return import_helper("playwright_axe")
