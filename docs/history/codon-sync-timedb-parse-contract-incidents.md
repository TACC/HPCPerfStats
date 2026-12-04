# Codon sync_timedb parse contract incidents

Historical record, 2026-12-04. Not maintained.

Moved out of `.claude/rules/codon-sync-timedb-parse-contract.md` (law 3, file-session window boundary).
The law itself stays in the rule.

## File-session window boundary (2026-10-29)

`parse_stats_file_codon_next_c` flushes when it reaches the next sample's digit header; that header must open the new window.
It used to be skipped, orphaning the sample's lines, so every window boundary silently dropped one sample's host rows (found by the file-session bake gate: 546 of 560 E6 records over 2 windows).
Host fakes use the CPython `iter_codon_flush_line_bundles` splitter (`codon_file_session_fake`), which was correct, so only the in-image gate covers the kernel.
