"""Shared deploy smoke core for the pipeline daemon smokes.

The sync_timedb, listend and update_metrics smokes each keep their own
signature table, component registry, checks and facts collector; this
package holds what they share: the signature row type, the log parser, the
daemon profile, tier checks plumbing, the baseline and summary files, the
component coverage gate, the report and the tier driver. Stdlib only at
runtime; it runs in the pipeline image under ``python3 -I``, bind-mounted
read-only next to the daemon packages. Host tests import it through
``hpcperfstats/tests/sync_smoke_import.py``.
"""
