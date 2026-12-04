---
paths:
  - ".claude/**/README.md"
  - ".claude/hooks/README.md"
  - ".github/**/README.md"
  - ".plans/**/README.md"
  - ".unlazy-retired/**/README.md"
  - ".unlazy/**/README.md"
  - ".vale/**/README.md"
  - "README.md"
  - "docs/**/*.md"
  - "docs/**/README.md"
  - "hpcperfstats-tools/**/README.md"
  - "hpcperfstats-tools/README.md"
  - "hpcperfstats/**/README.md"
  - "scripts/**/README.md"
  - "services-conf/**/README.md"
  - "test_runs/**/README.md"
  - "tests/**/README.md"
---
# Docs structure and style

Where a new or moved doc goes (Diataxis quadrant, evergreen vs record), which template it starts from, and the pins and checks a doc move must update in the same commit

**Activation:** `alwaysApply: false` - when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

The standards themselves (prose P1-P14, visual V1-V18, positioning S1-S12, character allowlist, lint toolchain) live in `docs/reference/documentation-style.md`. This rule says where a page goes and what a change to the docs tree must touch; it does not restate the style guide.

## Placement

Pick the directory from what the reader is doing:

| Reader is | Directory | File name |
|-----------|-----------|-----------|
| Learning by doing one reliable path | `docs/tutorials/` | outcome, kebab-case (`install-hpcperfstats.md`) |
| Solving one operator task on a running site | `docs/how-to/operate/` | starts with a verb (`upgrade-the-stack.md`) |
| Solving one developer task in the checkout | `docs/how-to/develop/` | starts with a verb (`run-tests.md`) |
| Looking up code, config or contract facts | `docs/reference/` | noun (`pipeline-configuration.md`) |
| Understanding design, trade-offs, why | `docs/explanation/` | reads after "About" (`pipeline-concurrency.md`) |
| Reading what was true at a date | `docs/history/` (records) | topic + date when useful |
| Monitor pages (any quadrant) | `monitor/docs/{how-to,explanation,reference}/` | governed by `monitor-docs-structure-and-style.mdc` |

- The docs map is **`docs/index.md`**. Never create `docs/README.md` or any `README.md` under `docs/`: `is_workspace_root_readme` in `cursor-hooks/hook_task_router.py` treats it as the operator README and pulls in the install rules, and the layout test fails on it.
- `docs/plans/` holds `PLAN_TEMPLATE.md` only; live plans go to `<workspace_root>/.cursor/plans/`.
- `docs/measurements/` stays where it is (records; `monitor-measurement-records.mdc`).
- Package READMEs stay next to their code and say what the directory is, how to run its one command, and link into `docs/` (S9).
- A page that mixes quadrants, covers 2 or more independent tasks, or passes about 10 steps is split (S4).

## Evergreen pages and records

| Kind | Paths | Rules |
|------|-------|-------|
| Evergreen | `README.md`, `docs/index.md`, `docs/{tutorials,how-to,reference,explanation}/**`, package READMEs | Describe `HEAD`; `docs-current-state-only.mdc`; prose lint, naming and anatomy checks; links must resolve |
| Record | `docs/history/**`, `docs/measurements/**`, `docs/plans/**`, paper kits (`monitor/measurement/`, `tests/site_measurement/`) | Line after the H1: `Historical record, <DATE>. Not maintained.`; exempt from current-state wording, prose lint, naming and anatomy; never edited to match new code |
| Release notes | `docs/reference/release-notes.md` | Evergreen and append-only; exempt only from current-state wording; no history banner |

Evergreen pages link to records only as evidence.

The rule-tree indexes `hpcperfstats/cursor-rules/RULES_README.md` and `monitor/cursor-rules/RULES_README.md` are not package READMEs: they index `.mdc` rules for agents, carry no command and no `docs/` links (S9), and are maintained with the rule trees (`cursor-rules-maker.mdc`, dual registration) like the `.mdc` files beside them. They stay out of the package-README drift-guard scope and the `md_lint_files` pattern; only the character check (`RULE_INDEXES` in `test_core_docs_drift_guard.py`) covers them.

## Page templates

Start every new page from its quadrant template in `docs/reference/documentation-style.md` (section "Page templates"):

- Tutorial: `# <OUTCOME>`, purpose + audience, `## Before you begin`, `## Step N: <ACTION>`, `## What you built`, `## Related`.
- How-to: `# <VERB> <OBJECT>`, purpose + audience + "Use it when ...", `## Prerequisites`, task sections ("To X:" + numbered steps), `## Verify the result`, `## Troubleshooting`, `## Related`.
- Reference: `# <THING>`, one sentence on what it describes, sections that mirror the code or config.
- Explanation: `# <NOUN PHRASE>`, summary paragraph, aspect sections, `## Alternatives and trade-offs`, `## Related`.

No YAML front matter and no table of contents (S3, S7).

## Writing rules agents miss most

- Operator commands are `podman-compose -p hpcperfstats ...`: never `docker compose`, no `-f`, no host `cd` (`compose-operator-terminal-commands.mdc`).
- The cache is Valkey; `Redis` is a banned term outside the allowlisted records in `hpcperfstats/tests/test_valkey_rename_drift.py`.
- `bash`/`sh` fence lines 68 characters or fewer, no heredocs, no `$` prompts; every fence has a language tag.
- Placeholders are `<UPPER_SNAKE>` inside a code span or fence (bare `<name>` is dropped as HTML).
- One sentence per source line; no bold for emphasis; ASCII plus the degree sign, the micro sign and accented proper names.

## Order, site examples and daemon wording

- Simplest working path first (S11): install docs and every how-to open with the shortest path that works on a fresh site, then caveats and extra configuration, and anything debug- or developer-only last (before Verify, Troubleshooting and Related). A landing README puts its install section right after the overview.
- Site names are examples, never canonical (S12): any cluster or host name (Horizon, Stampede3, Lonestar6, Vista, `hpcperfstats04`, ...) appears only as a labelled example or as measurement evidence. State the general rule first, then use the sites to compare and contrast the underlying issue.
- `hpcperfstatsd` is the node daemon that collects metrics and sends text payloads to a broker over RabbitMQ; never call it "a RabbitMQ daemon".

## Generated docs

A page whose first line after the H1 is ``Generated by `<SCRIPT>`; do not edit`` is generator output (S10). Edit the generator or its template, rerun it, and commit both; never hand-edit the output. Lint hooks skip generated pages, so lint the generator templates instead.

## One home per fact

Each fact (an INI key and default, a version pin, a service limit, a command) lives on one page under one heading. Other pages link to that heading's anchor (S5). When you add a fact, find its home first (`git grep -n '<FACT>' -- docs README.md`); add it there and link, do not paste a second copy. Renaming a heading means fixing every inbound `#fragment` link (S6).

## Moving, renaming or deleting a doc

Update every pin in the **same commit** (plan pin table: tests, router, rule globs, `EXTRA_DIST`, allowlists, generator paths, `.dockerignore`, inbound links):

1. `git grep -n '<OLD_PATH_OR_BASENAME>'` across the checkout, `hpcperfstats/cursor-rules/`, `monitor/cursor-rules/`, `cursor-hooks/`, tests, `scripts/`, `pyproject.toml`, `.dockerignore`, `monitor/Makefile.am`, `monitor/tests/Makefile.am`, migrations and operator messages.
2. Test targets: a test that pins a path, heading or phrase follows the fact to its new page; never weaken the assertion.
3. Router and rule globs: `hook_task_router.py` patterns and `exact_paths`, the matching `agent-discipline-core.mdc` row, and every rule `globs:` that names the old path; then run `.claude/scripts/sync-cursor-rules.py`.
4. Allowlists: `test_valkey_rename_drift.py` `_ALLOWED_PATHS`, drift-guard and layout-test scopes, the lint hook `files:` patterns in `.pre-commit-config.yaml`.
5. Generators: output paths and sibling links in the generator scripts.
6. Packaging: `pyproject.toml` readme fields, `.dockerignore`, `EXTRA_DIST`.
7. Delete the old file; leave no redirect stub.

## Checks to run

- `hpcperfstats/tests/test_core_docs_drift_guard.py` (characters, current-state phrasing, shell fences, INI keys).
- `hpcperfstats/tests/test_docs_layout.py` (links, anchors, naming, page anatomy) once present.
- The markdown lint hooks: `../.venv/bin/pre-commit run --files <PATHS>` (mdformat, PyMarkdown, Vale, codespell); after mdformat touches a pinned doc, rerun the pinning test.
- The tests that pin the page (plan pin table; `git grep -n '<PATH>' -- '*.py'`).

## Overlap

- **`monitor-docs-structure-and-style.mdc`** (monitor tree) - same content for `monitor/**/*.md` plus `EXTRA_DIST` and `make check`. The `**/README.md` glob here also matches `monitor/README.md`; for monitor paths the monitor rule governs (dual-workspace contract).
- **`docs-current-state-only.mdc`** - how evergreen pages are worded (current state only, character policy).
- **`no-dead-code-or-stale-comments.mdc`** - row 13: pointers to renamed or deleted files.
- **`feature-removal-doc-sweep.mdc`** - removing a feature sweeps the docs in the same task.
- **`readme-installation-sync.mdc`**, **`testing-doc-sync.mdc`**, **`deploy-concurrency-doc-sync.mdc`**, **`design-document-sync.mdc`**, **`researcher-job-detail-doc-sync.mdc`** - per-doc content triggers from code.
