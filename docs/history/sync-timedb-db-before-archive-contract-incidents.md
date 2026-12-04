# sync_timedb DB-before-archive contract incidents

Historical record, 2026-12-04. Not maintained.

Dated notes that were moved out of the rule `.claude/rules/sync-timedb-db-before-archive-contract.md` (source: `hpcperfstats/cursor-rules/sync-timedb-db-before-archive-contract.mdc`).
The laws, symbols, log markers and regression test names stay in the rule; this file keeps only the dates.

- 2026-10-29: the durable sync_timedb file-complete mark (`sync_timedb_file_complete_ingest_mark.py`) is also written after a `db_skip=head_tail|tail_window` while `listend_db_ingest_enabled` is off (the same proof as the host head+tail case), so discover can read marks only via `jr.discover_ingest_is_complete` without requeueing those files every walk.
  The rule's "archive/delete ready" case 1 carried this date inline.
- 2026-10-26: the dead-letter quarantine definition of a parse failure (DE-2/DE-19) was set to explicit input results only; write-stage, shutdown, DB and code faults are re-raised for retry and never quarantined.
  The rule's "What counts as a parse failure" bullet carried this date inline.

## Stale mentions dropped from the rule (operator review, 2026-12-04)

The code no longer has these names or behaviors (checked with `git grep` on 2026-12-04), so the Claude rule no longer states them.

- Fail-closed bullet: the log line "Archive/delete gate: skipped ... without head/tail timestamps in DB" is gone; the rule names the manifest status `skipped_not_head_tail_ingested`.
- Manifest bullet: "or legacy `unparsable_first_timestamp` for predicate-only batch helper". No code writes or reads that reason.
- Deprecated bullet: "`sync_unparsable_raw_quarantine_max_per_tick`". No code reads or warns about the key.
