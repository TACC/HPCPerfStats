"""
WSGI config for hpcperfstats_site. Sets MPLCONFIGDIR, DJANGO_SETTINGS_MODULE
and the BLAS thread caps, and exposes application.

Attributes:
  application: Attribute.
"""

from __future__ import annotations

import os

os.environ.setdefault("MPLCONFIGDIR", "/tmp/")
os.environ.setdefault(
  "DJANGO_SETTINGS_MODULE", "hpcperfstats.site.hpcperfstats_site.settings"
)
from django.conf import settings

# Limit BLAS threads per web worker to avoid resource exhaustion.
# Value comes from Django settings while still allowing env override.
# Image numpy is MKL-linked; OPENBLAS remains for host/dev OpenBLAS wheels.
os.environ.setdefault(
  "OPENBLAS_NUM_THREADS", str(settings.OPENBLAS_NUM_THREADS)
)
os.environ.setdefault("MKL_NUM_THREADS", str(settings.OPENBLAS_NUM_THREADS))

from django.core.wsgi import get_wsgi_application

application = get_wsgi_application()
