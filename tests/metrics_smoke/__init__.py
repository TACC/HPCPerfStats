"""update_metrics live smoke harness (deploy smoke part ``metrics``).

``collect_facts.py`` is concatenated after the shared read-only module
``tests/smoke_core/readonly_db.py`` and streamed into the running pipeline
container as one stdin program (``python3 -I -``); it prints one read-only
DB and last-exit facts document shaped as ``facts_schema.json``. Host unit
tests reach this package through ``hpcperfstats/tests/sync_smoke_import.py``
(it puts ``tests/`` on ``sys.path``).
"""
