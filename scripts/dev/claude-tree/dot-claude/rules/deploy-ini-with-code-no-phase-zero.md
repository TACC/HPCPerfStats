---
paths:
  - "**/hpcperfstats.ini.example"
  - ".plans/**"
  - "docs/explanation/pipeline-concurrency.md"
  - "docs/plans/**"
  - "docs/reference/pipeline-configuration.md"
---
# Deploy INI With Code — No Pre-Code INI Redeploy

No pre-code INI redeploy; proactively ask for read-only operator data (exec/logs) to improve plans

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Applies to **plan authoring**, **`hpcperfstats.ini.example`**, and **operator deploy docs** (`docs/reference/pipeline-configuration.md`, `docs/explanation/pipeline-concurrency.md`).

## Two different operator actions

| Action | Redeploy? | In plans |
|--------|-----------|----------|
| **Read-only data gathering** — `podman-compose -p hpcperfstats exec`, `logs`, `ps`, `grep` ini, `stat` paths, `psql`, `valkey-cli` | **No** | **Encouraged** — resolve paths from INI first (`compose-operator-terminal-commands.mdc`); filtered service-specific logs, not raw pipeline firehose |
| **INI edit + pipeline/container restart** | **Yes** — same work as shipping new code | **Forbidden as a pre-code step** — bundle with the code release |

Changing production `hpcperfstats.ini` and recreating the pipeline container **is a redeploy**, not a lightweight workaround. Do **not** ask the operator to redeploy (INI or image) **before** gathering data or **before** code that needs that INI is available.

## Law (INI / redeploy only)

**Do not** add a plan step that asks the operator to hand-edit production `hpcperfstats.ini` and restart/recreate the pipeline **before** the matching code ships.

On this project, **redeploying with a new INI vs new code is the same amount of work** (image rebuild or operator copy of `hpcperfstats.ini` into the image context + container recreate). Splitting “INI now, code later” does not reduce operator burden.

## Required plan shape

1. **Single deploy wave** — code changes + **new `conf_parser` fallbacks** + **documented `hpcperfstats.ini.example` lines** ship together (not prose-only recommendations outside the example).
2. **`hpcperfstats.ini.example`** — document every new/changed knob in the correct section in the **same task** as getters and behavior (`hpcperfstats-ini-format.mdc`, `immutable-image-ini-policy.mdc`). When the example value equals the registry / getter `fallback=` default, use a **commented** `# key = <default>` line (**Example cleanliness** in `hpcperfstats-ini-format.mdc`). Keep the key **uncommented** only for required keys (`default is None`) or intentional non-default overrides.
3. **`docs/reference/pipeline-configuration.md`** / **`docs/tutorials/install-hpcperfstats.md`** (when install steps change) — keys to set on **next** pipeline redeploy after pulling the release.
4. **Operator commands (copy/paste)** — use **`compose-operator-terminal-commands.mdc`**:
   - **During planning / investigation** — request read-only pastes (logs, RSS, cgroup, file `stat`, DB counts) **without** asking for redeploy; **do not guess** when paste would improve the plan.
   - **After release redeploy** — verify cgroup headroom, RSS, logs.
   - **When blocked** on missing facts mid-implementation.

## Forbidden in plans

- “Apply these INI changes immediately before code deploy” or “restart pipeline with new INI first”
- A dedicated todo whose only deliverable is operator INI edits + redeploy ahead of implementation
- Implying INI patches or container restart are faster than waiting for the release artifact
- Skipping operator data requests when read-only `exec`/`logs` would materially improve grounding

## Allowed

- Recommended INI values in example + DEPLOY prose, applied on **the same redeploy** as the fix.
- Runtime-only env overrides when the project already documents them (rare; cite the doc).
- Any number of **read-only** diagnostic command blocks before implementation.

## Overlap

- **`immutable-image-ini-policy.mdc`** — production ini is baked in the image, not bind-mounted.
- **`compose-operator-terminal-commands.mdc`** — copy/paste blocks; INI path resolution; proactive planning data gathering + post-deploy verification.
- **`operator-command-lessons-learned.mdc`** — when gather commands fail, update operator-command rules in the same task.
- **`plan-creation-contract.mdc`** — plan structure and grounding; ask, do not guess.
- **`readme-installation-sync.mdc`** — operator install/redeploy steps when wiring changes.
