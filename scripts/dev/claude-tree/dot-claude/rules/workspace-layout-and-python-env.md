# Workspace layout, rules location, and Python environment

Where workspace rules live, repo layout vs Cursor root, and the single canonical .venv for host Python

## Cursor workspace root vs git checkout

- **Cursor workspace root** is the directory that contains **both**:
  - **`.venv/`** — the **only** local virtualenv agents must use for host-side Python on this machine.
  - **`HPCPerfStats/`** — the **git checkout** (Django app, `docker-compose.yaml`, `pyproject.toml`, `hpcperfstats/` package).

Example shape:

```text
<workspace_root>/
  .venv/                 ← use THIS for python3/pip3 on the host
  .cursor/
    rules/               ← symlink → HPCPerfStats/hpcperfstats/cursor-rules
    hooks/               ← symlink → HPCPerfStats/cursor-hooks
    hooks.json           ← real file copy of HPCPerfStats/cursor-hooks/hooks.json
                           (Cursor refuses a symlinked project hooks.json)
    plans/               ← live Cursor Plan files (*.plan.md); outside git
  HPCPerfStats/          ← cd here for compose, pip install -e, pytest paths in docs
    cursor-hooks/        ← authoritative hook scripts + hooks.json (edit here; checked in)
    pyproject.toml
    docker-compose.yaml
    hpcperfstats/
      cursor-rules/      ← authoritative rule *.mdc files (edit here; checked in)
    hpcperfstats-tools/  ← external API client (separate pyproject; pip install -e ./hpcperfstats-tools)
    docs/plans/          ← PLAN_TEMPLATE + committed design baselines only
```

Do **not** treat `HPCPerfStats/HPCPerfStats/` alone as “project root” for `.venv`; the venv one level **above** that folder is canonical.

## Cloud backup mirrors (not source of truth)

On this machine the Proton Drive mirror is **backup only** (not live):

- **Live:** `/Users/sharrell/cursor-projects/HPCPerfStats/` — see `CANONICAL_WORKSPACE.md` at that workspace root.
- **Backup:** `/Users/sharrell/Library/CloudStorage/ProtonDrive-stephen@teknikal.org-folder/UT/Cursor-Projects/HPCPerfStats/` — see `BACKUP_ONLY.md`.

Some machines keep a **cloud-sync mirror** under `Library/CloudStorage/` (for example Proton Drive). That tree is **backup only** — do **not** use it for:

- `pip install -e`, editable imports, or `manage.py spectacular`
- Host `pytest`, scripts, or agent edits
- Resolving “which checkout is canonical” when paths disagree

**Always** use the Cursor **workspace root** checkout: `<workspace_root>/HPCPerfStats/`. If editable install or shebangs point at a mirror path, reinstall from the workspace root (see *Host Python and pip* below) rather than copying files into the mirror.

## Single `.venv` policy (mandatory)

- Exactly one local virtualenv is allowed: `<workspace_root>/.venv`.
- Any additional `.venv` directories under the workspace (for example `HPCPerfStats/.venv`) are non-canonical and must be removed.
- If an agent finds multiple `.venv` directories, it must use the root `.venv` and remove the others unless the user explicitly asks to keep them.

## Where to edit Cursor rules, plans, and hooks

- **Authoritative rules directory:** `HPCPerfStats/hpcperfstats/cursor-rules/*.mdc` (inside the git repo).
- Workspace **`.cursor/rules`** should point at that directory (symlink), so Cursor loads the same files.
- **Live Cursor plans:** write `*.plan.md` under **`<workspace_root>/.cursor/plans/`** only — outside git. **`docs/plans/`** is for committed design baselines and `PLAN_TEMPLATE.md`, not live task plans.
- **Hooks:** authoritative scripts and **`hooks.json`** live in `HPCPerfStats/cursor-hooks/` (checked in). Workspace **`.cursor/hooks`** symlinks to that directory. Workspace **`.cursor/hooks.json`** must be a **real file copy** of `HPCPerfStats/cursor-hooks/hooks.json` (Cursor refuses loading project hooks via symlink); hook **`command`** entries must invoke **`<workspace_root>/.venv/bin/python3`** (not shebang `python3` on `PATH`). After editing the checked-in JSON, `cp` it to `.cursor/hooks.json`.
- **No nested `.cursor/`:** do not create `HPCPerfStats/.cursor/`; the only `.cursor/` directory is at workspace root.
- **New or changed domain rules:** register in **both** `agent-discipline-core.mdc` (task router) and `cursor-hooks/hook_task_router.py` in the same task, then **`cp HPCPerfStats/cursor-hooks/hooks.json .cursor/hooks.json`** — see **`agent-discipline-core.mdc`** → *Creating or changing domain rules*.

## Host Python and pip (agents)

- **Interpreter (mandatory):** `<workspace_root>/.venv/bin/python3` — on this machine the venv exposes **`python3`** / **`python3.14`** only; **do not** invoke `<workspace_root>/.venv/bin/python` (missing or non-functional here).
- **Pip:** `<workspace_root>/.venv/bin/pip3` (or `pip3.14` when matching the venv minor version).
- **Verification before host pytest:** confirm `python3 --version` succeeds on the venv interpreter; if `python3` is missing, repair with `python3.14 -m venv --upgrade "<workspace_root>/.venv"` (or recreate at the same path) before claiming the venv is unavailable.
- **Install editable app (from git checkout dir):**

```bash
cd "<workspace_root>/HPCPerfStats" && "<workspace_root>/.venv/bin/pip3" install -e ".[test]"
# External API client (separate distribution; optional for host CLI work):
# cd "<workspace_root>/HPCPerfStats" && "<workspace_root>/.venv/bin/pip3" install -e ./hpcperfstats-tools
```

- **Forbidden unless the user explicitly asks:** creating ad hoc envs under `/tmp`, `python -m venv` in random paths, `pip install --break-system-packages` on the system interpreter, using **`.venv/bin/python`** or bare **`python`** for host-side runs, or implying there is no usable venv when `<workspace_root>/.venv/bin/python3` works.
- If editable imports or `bin/*` shebangs resolve under `Library/CloudStorage/` (cloud backup mirror), recreate the venv at `<workspace_root>/.venv` with `python3.14 -m venv --clear` and reinstall editables from `<workspace_root>/HPCPerfStats` — do not sync code into the mirror.

If `<workspace_root>/.venv` is missing or `python3` cannot be restored, **ask** whether to create/repair it at that path only; do not silently use another location.

## Podman vs host venv

- Container workflows use **rootless Podman + `podman-compose`** through the committed adapter and runners; see **`podman-runtime.mdc`**. Do not substitute an alternate or privileged runtime.
- Compose-backed workflows use the image’s Python — separate from `.venv` and required for DB hostname `db`, Valkey `valkey`, Timescale, and many integration tests.
- Host caches, downloads, tools, and temporary files belong below **`/data/user/$USER`**; rootless container storage belongs below **`/data/podman/$USER`**. The adapter fails closed when effective storage escapes those roots.
- Image **`debian:trixie` / `debian:trixie-slim`** bake GIL **`/opt/python3.14`** (symlinked at **`/usr/local/bin/python3`**) for web/gunicorn/helpers and free-threaded **`/opt/python3.14t/bin/python`** for pipeline daemons (`listend`, `sync_timedb`, `update_metrics`), with jemalloc link + preload — see **`python-image-interpreter-contract.mdc`**. Host `.venv` stays GIL 3.14 (not 3.14t).
- **Host `.venv`** is for quick scripts, linters, and pytest **only when** tests do not need the compose network (see `docker-compose-non-unit-testing.mdc` and `full-test-with-db-valkey.mdc`).

## Overlap

- Complements **`django-python-cursor-rules.mdc`** (Python/Django style — venv sentence there defers here for paths).
- Complements **`docker-compose-non-unit-testing.mdc`** and **`full-test-with-db-valkey.mdc`** for when to use compose instead of host pytest.
- Complements **`python-image-interpreter-contract.mdc`** for dual ABI (GIL web + baked pipeline 3.14t).
