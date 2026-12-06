"""listend live smoke harness (deploy smoke part ``listend``).

``collect_facts.py`` is streamed into the running pipeline container as a
stdin script (``python3 -I -``) and prints one read-only facts document;
``rabbitmq_facts.py`` parses the wrapper's ``rabbitmqctl list_queues``
capture. Host unit tests import the package through
``hpcperfstats/tests/sync_smoke_import.py`` (it puts ``tests/`` on
``sys.path``).
"""
