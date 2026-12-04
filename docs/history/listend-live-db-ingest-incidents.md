# listend live DB ingest: dated follow-ups

Historical record, 2026-12-04. Not maintained.

Moved from the `listend-live-db-ingest-contract` rule (section "Follow-up (dated)").

- 2026-11-27: the consume-start log now reads `Beginning Consume`; images built before that date log the misspelled `Begining Consume`. Docs and rules grep `grep -E 'Begin+ing Consume'` so both match. On or after one release cycle from 2026-11-27, revert those `Begin+ing` greps to the plain `Beginning` spelling (`git grep -n 'Begin+ing'`).
