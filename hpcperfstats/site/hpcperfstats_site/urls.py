"""
Root URL config: API, auth, and lightweight site endpoints.

Do **not** add ``django.conf.urls.static.static(..., document_root=..., )`` for
``settings.STATIC_URL`` or introduce **WhiteNoise** (or any middleware/view) to
answer ``/static/*`` in production: **nginx** serves that prefix from the shared
static volume (see ``services-conf/nginx-static-files.conf`` and ``docker-
compose.yaml``). Django still runs ``collectstatic`` to populate ``STATIC_ROOT``
on disk; Gunicorn must not duplicate HTTP static serving. nginx reads the
published tmpfs copy at ``/srv/static`` (not the disk staging volume).

Production **proxy** nginx forwards only an explicit allowlist of URL prefixes
to Gunicorn (same file). When adding a new **top-level** path here, extend that
allowlist or browsers will see **404** from nginx before Django runs. Project
rule: ``hpcperfstats/cursor-rules/nginx-django-route-allowlist-sync.mdc``.

Attributes:
  urlpatterns: Root routes (API include, auth, CSP reports, health).
"""

from __future__ import annotations

from django.http import HttpResponseRedirect
from django.urls import include, path
from django.views.generic import RedirectView

from hpcperfstats.site.hpcperfstats_site.views import (
  csp_report,
)
from hpcperfstats.site.lib.machine.health import healthz
from hpcperfstats.site.lib.machine.oauth2 import (
  login_oauth,
  login_prompt,
  logout,
  oauth_callback,
)
from hpcperfstats.site.lib.machine.test_login import test_login_page

urlpatterns = [
  path("api/", include("hpcperfstats.site.lib.machine.api_urls")),
  path("csp-report/", csp_report, name="csp_report"),
  # Internal liveness probe (compose web healthcheck). Deliberately absent
  # from the proxy allowlist: through nginx it gets the catch-all 404.
  path("healthz", healthz, name="healthz"),
  path("", lambda r: HttpResponseRedirect("/machine/")),
  path(
    "api-key/",
    RedirectView.as_view(url="/machine/api-key", permanent=False),
    name="api_key_redirect",
  ),
  path(
    "admin_monitor/",
    lambda r: HttpResponseRedirect("/machine/admin_monitor/"),
  ),
  path("login/", login_oauth, name="login"),
  path("test-login/", test_login_page, name="test_login"),
  path("login_prompt", login_prompt, name="login_prompt"),
  path("logout/", logout, name="logout"),
  path("oauth_callback/", oauth_callback, name="oauth_callback"),
]
