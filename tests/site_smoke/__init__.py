"""Deployed-site smoke and consistency harness (runs in the site_smoke container).

Entry point: ``python3 -m site_smoke.cli``. The package is bind-mounted read-only
from ``tests/site_smoke/`` in the checkout; host unit tests import it through
``hpcperfstats/tests/site_smoke_import.py``.
"""
