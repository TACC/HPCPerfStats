"""
Views for lightweight site endpoints.
"""

from __future__ import annotations

from typing import Any

from django.http import HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST


@csrf_exempt
@require_POST
def csp_report(request: Any) -> Any:
  """
  Accept a CSP violation report and return 204 without reading the body.

  Browsers POST ``application/csp-report`` or ``application/reports+json``
  without a Django CSRF token. Nothing stores or parses the report, so the
  body is never read: any size or content gets 204.

  Args:
    request (Any): Django ``HttpRequest`` (POST only via ``require_POST``).

  Returns:
    Any: ``HttpResponse`` with status 204 and no body.

  Examples:
    >>> csp_report(None).status_code  # doctest: +SKIP
    204
  """
  return HttpResponse(status=204)
