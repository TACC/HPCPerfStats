# Workspace layout, rules location, and Python environment

Where workspace rules live, repo layout vs workspace root, and the single canonical .venv for host Python

This rule has no `paths:`, so it loads in every session.

## Workspace root vs git checkout

- The workspace root is the directory that contains both:
  - `.venv/` - the only local virtualenv agents must use for host-side Python on this machine.
  - `HPCPerfStats/` - the git checkout (Django app, `docker-compose.yaml`, `pyproject.toml`, `hpcperfstats/` package).

Example shape:

```text
<workspace_root>/
  .venv/                 ← use THIS for python3/pip3 on the host
  HPCPerfStats/          ← cd here for compose, pip install -e, pytest paths in docs
    CLAUDE.md            ← project instructions (checked in)
    .claude/
      rules/             ← authoritative rule *.md files (edit here; checked in)
      hooks/             ← authoritative hook scripts (edit here; checked in)
      settings.json      ← hook wiring (checked in)
    .plans/              ← live plan files (*.plan.md); outside git
    pyproject.toml
    docker-compose.yaml
    hpcperfstats/
    hpcperfstats-tools/  ← external API client (separate pyproject; pip install -e ./hpcperfstats-tools)
    docs/plans/          ← PLAN_TEMPLATE + committed design baselines only
```

Do not treat `HPCPerfStats/HPCPerfStats/` alone as "project root" for `.venv`; the venv one level above that folder is canonical.

## Cloud backup mirrors (not source of truth)

On this machine the Proton Drive mirror is backup only (not live):

- Live: develop in the checkout you started Claude in (`<workspace_root>/HPCPerfStats/`), never in a backup copy; your own path is in your `CLAUDE.local.md`.
- Backup: do not develop in the backup mirror; its path is in your `CLAUDE.local.md`.

Some machines keep a cloud-sync mirror under `Library/CloudStorage/` (for example Proton Drive). That tree is backup only - do not use it for:

- `pip install -e`, editable imports, or `manage.py spectacular`
- Host `pytest`, scripts, or agent edits
- Resolving "which checkout is canonical" when paths disagree

Always use the workspace root checkout: `<workspace_root>/HPCPerfStats/`. If editable install or shebangs point at a mirror path, reinstall from the workspace root (see *Host Python and pip* below) rather than copying files into the mirror.

## Single `.venv` policy (mandatory)

- Exactly one local virtualenv is allowed: `<workspace_root>/.venv`.
- Any additional `.venv` directories under the workspace (for example `HPCPerfStats/.venv`) are non-canonical and must be removed.
- If an agent finds multiple `.venv` directories, it must use the root `.venv` and remove the others unless the user explicitly asks to keep them.

## Where to edit rules, plans, and hooks

- Authoritative rules directory: `HPCPerfStats/.claude/rules/*.md` (inside the git repo).
- Live plans: write `*.plan.md` under `HPCPerfStats/.plans/` only - outside git (gitignored). `docs/plans/` is for committed design baselines and `PLAN_TEMPLATE.md`, not live task plans.
- Hooks: authoritative scripts live in `HPCPerfStats/.claude/hooks/` and are wired in `HPCPerfStats/.claude/settings.json` (both checked in); hook `command` entries run the system `python3` on purpose (the hooks are stdlib only and support Python 3.9), not `<workspace_root>/.venv/bin/python3`.
- No nested `.claude/`: do not create a workspace-root `.claude/` or `CLAUDE.md`; the only `.claude/` directory is at the checkout root (`HPCPerfStats/.claude/`).
- New or changed domain rules: a rule is a file with `paths:`; tests prove it loads - see `claude-config-layout.md` -> *Creating or changing domain rules*.

## Host Python and pip (agents)

- Interpreter (mandatory): `<workspace_root>/.venv/bin/python3` - on this machine the venv exposes `python3` / `python3.14` only; do not invoke `<workspace_root>/.venv/bin/python` (missing or non-functional here).
- Pip: `<workspace_root>/.venv/bin/pip3` (or `pip3.14` when matching the venv minor version).
- Verification before host pytest: confirm `python3 --version` succeeds on the venv interpreter; if `python3` is missing, repair with `python3.14 -m venv --upgrade "<workspace_root>/.venv"` (or recreate at the same path) before claiming the venv is unavailable.
- Install editable app (from git checkout dir):

```bash
cd "<workspace_root>/HPCPerfStats" && "<workspace_root>/.venv/bin/pip3" install -e ".[test]"
# External API client (separate distribution; optional for host CLI work):
# cd "<workspace_root>/HPCPerfStats" && "<workspace_root>/.venv/bin/pip3" install -e ./hpcperfstats-tools
```

- Forbidden unless the user explicitly asks: creating ad hoc envs under `/tmp`, `python -m venv` in random paths, `pip install --break-system-packages` on the system interpreter, using `.venv/bin/python` or bare `python` for host-side runs, or implying there is no usable venv when `<workspace_root>/.venv/bin/python3` works.
- If editable imports or `bin/*` shebangs resolve under `Library/CloudStorage/` (cloud backup mirror), recreate the venv at `<workspace_root>/.venv` with `python3.14 -m venv --clear` and reinstall editables from `<workspace_root>/HPCPerfStats` - do not sync code into the mirror.

If `<workspace_root>/.venv` is missing or `python3` cannot be restored, ask whether to create/repair it at that path only; do not silently use another location.

## Podman vs host venv

- Container workflows use rootless Podman + `podman-compose` through the committed adapter and runners; see `podman-runtime.md`. Do not substitute an alternate or privileged runtime.
- Compose-backed workflows use the image's Python - separate from `.venv` and required for DB hostname `db`, Valkey `valkey`, Timescale, and many integration tests.
- Host caches, downloads, tools, and temporary files belong below `/data/user/$USER`; rootless container storage belongs below `/data/podman/$USER`. The adapter fails closed when effective storage escapes those roots.
- Image `debian:trixie` / `debian:trixie-slim` bake GIL `/opt/python3.14` (symlinked at `/usr/local/bin/python3`) for web/gunicorn/helpers and free-threaded `/opt/python3.14t/bin/python` for pipeline daemons (`listend`, `sync_timedb`, `update_metrics`), with jemalloc link + preload - see `python-image-interpreter-contract.md`. Host `.venv` stays GIL 3.14 (not 3.14t).
- Host `.venv` is for quick scripts, linters, and pytest only when tests do not need the compose network (see `docker-compose-non-unit-testing.md` and `full-test-with-db-valkey.md`).

## Overlap

- Complements `docker-compose-non-unit-testing.md` and `full-test-with-db-valkey.md` for when to use compose instead of host pytest.
- Complements `python-image-interpreter-contract.md` for dual ABI (GIL web + baked pipeline 3.14t).

Dated history: `docs/history/workspace-layout-and-python-env-incidents.md`.
