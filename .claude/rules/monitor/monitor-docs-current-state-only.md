---
paths:
  - "monitor/README.md"
  - "monitor/tests/README.md"
  - "monitor/docs/{how-to,explanation,reference}/**"
  - "monitor/docs/RAW_DATA_FORMAT.md"
  - "monitor/docs/METRICS_REFERENCE.md"
  - "monitor/docs/C_REFACTOR_CHECKLIST.md"
---
# Monitor evergreen docs describe the current code only

The monitor's evergreen pages (`monitor/README.md`, `monitor/tests/README.md`, `monitor/docs/{how-to,explanation,reference}/**` and the three fixed reference pages) describe the monitor code at `HEAD` only: no changelog, history or old-version text; ASCII plus the degree sign, micro sign and accented proper names; every claim is checked against code when edited. This is the monitor copy of the container law, so a monitor agent never loads a container rule for it.

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

Exempt: records (`monitor/measurement/**`, `HPCPerfStats/docs/measurements/**`, the paper kits) describe what was true at a date and are never rewritten to match new code (`monitor-measurement-records.md`). Placement and moves: `monitor-docs-structure-and-style.md`.

## Don't / Do

| Don't | Do |
| --- | --- |
| "Document history" / changelog tables, dated change rows | Nothing; `git log -- <file>` is the history |
| "Previously X, now Y", "no longer", "used to", "was changed to", "since 3.1 X runs ..." | "X runs ..." (state the current behaviour) |
| Old defaults, removed options, collectors, keys, scripts or pages | Delete them; decoding older archive formats is current behaviour and lives in `monitor/docs/reference/legacy-formats.md` |
| "After the fix ...", "this change makes ...", commit or plan IDs explaining why text changed | Describe how the daemon behaves; put rationale in the commit message |
| Versions, configure flags, conf keys, KEYS names, script flags or test paths written from memory | The exact spelling and value from code (`configure.ac`, `hpcperfstats.spec`, `src/*.h` KEYS, `monitor_options.c`, script usage text) |
| Guessing when code is unclear | Leave the claim and ask the user |

## Required actions when editing any of these files

1. Check every claim you add or touch against code before writing it.
2. Remove changelog and old-version text you find in the section you edit (same task).
3. Keep bash/sh fences paste-safe: no heredocs, no line over 68 characters.
4. Characters: ASCII plus the degree sign (U+00B0), the micro sign (U+00B5) and accented letters in proper names. Write `-` or ` - ` for dashes, `->` / `<->` for arrows, `x`, `>=`, `<=`, `...`; no smart quotes, check marks, emoji or non-breaking spaces. Code identifiers go in backticks.
5. Run the docs drift guard, which globs these pages: `../.venv/bin/python3 -m pytest -q hpcperfstats/tests/test_core_docs_drift_guard.py` (running a container test is not editing container code). It fails on disallowed characters, changelog headings, old-version phrasing and unsafe shell fences.
6. Run `make check` when a page is in `EXTRA_DIST` or a test executes it (`monitor-docs-structure-and-style.md`).

## Overlap

- `monitor-docs-structure-and-style.md` - placement, records vs evergreen, templates, moves.
- `monitor-readme-maintenance.md` - which pages a monitor change must update.
- `monitor-raw-data-format-docs.md` - the format and metrics reference pages kept current with emit changes.
- `monitor-no-dead-code-or-stale-comments.md` - the same principle for code comments.
