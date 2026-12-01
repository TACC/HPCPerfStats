"""sync_timedb live smoke harness (runs in a one-shot pipeline-image container).

Entry point: ``python3 -m sync_smoke analyze|suite``. The package is
bind-mounted read-only from ``tests/sync_smoke/`` in the checkout; host unit
tests import it through ``hpcperfstats/tests/sync_smoke_import.py``.
"""
