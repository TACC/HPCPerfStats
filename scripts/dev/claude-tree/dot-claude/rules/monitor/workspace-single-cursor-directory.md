---
paths:
  - ".claude/rules/monitor/**"
  - "monitor/**"
---
# Single workspace `.cursor/` directory

Exactly one .cursor directory at workspace root; never nested under HPCPerfStats or elsewhere

**Workspace root** is the directory that contains **both** `.venv/` and `HPCPerfStats/`.

## Law

- **Exactly one** `.cursor/` directory may exist: **`<workspace_root>/.cursor/`**.
- **Never** create `.cursor/` under `HPCPerfStats/`, `HPCPerfStats/monitor/`, or any other subdirectory — **nowhere else, ever**.
- If a nested `.cursor/` appears (for example stale `HPCPerfStats/.cursor/`), **remove it** and wire Cursor only through workspace root.

## What lives where

| Path | Role |
|------|------|
| **`<workspace_root>/.cursor/`** | Cursor-local metadata: rules/hooks **symlinks**, **copied** `hooks.json`, live `plans/` |
| **`HPCPerfStats/monitor/cursor-rules/`** | Authoritative monitor rule `*.mdc` (workspace `.cursor/rules` symlinks here) |
| **`HPCPerfStats/cursor-hooks/`** | Authoritative hook scripts + `hooks.json` (`.cursor/hooks` symlinks here; `.cursor/hooks.json` is a **real file copy**) |

## Required workspace `.cursor/` layout

```text
<workspace_root>/.cursor/
  rules/       → symlink → HPCPerfStats/monitor/cursor-rules
  hooks/       → symlink → HPCPerfStats/cursor-hooks
  hooks.json   → real file copy of HPCPerfStats/cursor-hooks/hooks.json
                 (Cursor refuses a symlinked project hooks.json)
  plans/       → real directory (live *.plan.md; outside git)
  workspace-profile → optional real file; first word `dual` = combined container + monitor
                 workspace (see below)
```

Setup after clone or when hooks move:

```bash
cd "<workspace_root>"
mkdir -p .cursor/plans
ln -sf ../HPCPerfStats/monitor/cursor-rules .cursor/rules
ln -sf ../HPCPerfStats/cursor-hooks .cursor/hooks
cp HPCPerfStats/cursor-hooks/hooks.json .cursor/hooks.json
```

Full-stack checkouts symlink `.cursor/rules` to `HPCPerfStats/hpcperfstats/cursor-rules` instead. After editing checked-in `hooks.json`, re-`cp` to `.cursor/hooks.json`.

**Dual workspace:** a full-stack checkout that also does monitor work keeps `.cursor/rules` → `HPCPerfStats/hpcperfstats/cursor-rules` and adds `.cursor/workspace-profile` containing `dual`. Monitor rules are then read from `HPCPerfStats/monitor/cursor-rules/` for `HPCPerfStats/monitor/**` edits (no second `.cursor/` directory and no second `rules` link). Delete the file to return to single-profile behaviour.

## Overlap

- **`monitor-cursor-rules-sync.mdc`** — rules/hooks symlink detail and dual registration
- **`python-venv-enforcement.mdc`** — same workspace root definition (`.venv` sibling of `HPCPerfStats/`)
