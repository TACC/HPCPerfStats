"""sync_timedb live smoke harness (runs in a one-shot pipeline-image container).

Entry point: ``python3 -m sync_smoke analyze|suite``. The package holds the
sync_timedb profile, signature table, component registry, checks,
invariants and facts collector; the shared parser, report writer, baseline,
coverage gate and tier driver live in ``smoke_core``. Both are bind-mounted
read-only from ``tests/`` in the checkout; host unit tests import them
through ``hpcperfstats/tests/sync_smoke_import.py``.
"""
