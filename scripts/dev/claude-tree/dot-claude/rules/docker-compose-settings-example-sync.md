---
paths:
  - "**/docker-compose.defaults.yaml"
  - "**/docker-compose.yaml"
  - "**/docker-compose.yaml.example"
  - ".claude/**/.gitignore"
  - ".github/**/.gitignore"
  - ".gitignore"
  - ".plans/**/.gitignore"
  - ".unlazy-retired/**/.gitignore"
  - ".unlazy/**/.gitignore"
  - ".vale/**/.gitignore"
  - "docs/**/.gitignore"
  - "hpcperfstats-tools/**/.gitignore"
  - "hpcperfstats/**/.gitignore"
  - "scripts/**/.gitignore"
  - "services-conf/**/.gitignore"
  - "test_runs/**/.gitignore"
  - "tests/**/.gitignore"
---
# docker-compose.yaml Example Sync

Keep docker-compose.yaml.example aligned when settings or bind volumes change

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

Operators bootstrap site bind volumes from a copy/edit flow documented in **`HPCPerfStats/README.md`**:

```bash
cp docker-compose.yaml.example docker-compose.yaml
```

**`docker-compose.yaml` is gitignored**. The **committed** operator template is **`docker-compose.yaml.example`**. That file **`include:`** **`docker-compose.defaults.yaml`** (canonical stack wiring) and merges site binds plus optional service overrides on top — **`podman-compose`** / **`docker compose`** discover **`docker-compose.yaml`** by default (no extra **`-f`**). Do **not** use obsolete **`docker-compose.app.yaml`**.

Local compose holds site-specific bind **`device:`** paths (`hpcperfstatsdata`, `staticfiles_data`, `media_data`, `postgres_data`, `rabbitmq_messages`, `ssh_keys`, **`proxy_ssl_source`**) and optional commented knobs (host ports, **`HPCPERFSTATS_SSL_CERTS_REL`** for LE, `SYS_PTRACE`, mem/grace overrides). **Every operator-facing change** made in the local file **must** be mirrored into **`.example` in the same task** or the next `cp` will drop it for other operators and fresh clones.

## Law (non-dev → example)

When you change **`docker-compose.yaml`** in a way operators need after `cp …example …yaml`, you **must** apply the **same change** to **`docker-compose.yaml.example` in the same task**. Do not treat the gitignored file as the only source of truth for bind devices or optional knobs.

## Must mirror (operator / deploy contract)

| Field | Notes |
|---|---|
| Top-level **`volumes:`** bind **`device:`** paths | All seven named volumes (including **`proxy_ssl_source`**); keep comments for SSH keys and LE override |

| Commented optional **`services:`** knobs | `web`/`db`/`rabbitmq` host ports, pipeline `cap_add`, mem/grace overrides |
| Volume **names** used by defaults compose | Service mounts in **`docker-compose.defaults.yaml`** must match volume keys in the example for **site binds**; **do not** put empty/null volume stubs in defaults (podman-compose cannot merge `None` with operator dicts). **`valkey_runtime`** is a named Docker volume in **defaults** (Unix socket dir) — **not** an operator bind and must **not** appear in `.example` |

Service bodies for **`web`** / **`pipeline`** / infra live in **`docker-compose.defaults.yaml`** — do not reintroduce an app overlay.

## Required behavior

1. Edit **`.example` first** when the change is meant for all operators; then copy or align local **`docker-compose.yaml`**.
2. If you edited local settings first, **backport** operator-facing deltas to **`.example` before closing the task**.
3. Keep the example **copy-pasteable**: no secrets; use documented placeholders and comments.
4. Extend **`hpcperfstats/tests/test_docker_compose_healthchecks.py`** settings markers when adding new operator-facing binds or knobs.
5. If install steps change, update **`README.md`** per **`readme-installation-sync.mdc`**.

## Validation checklist

- Every bind **`device:`** operators need appears in **`.example`** (or README documents a mandatory post-`cp` edit).
- Test overlay remaps all binds without host `/data` paths (`tests/docker-compose.test-overlay.yaml.example`; runtime copy is gitignored).
- Run **`test_docker_compose_settings_example_operator_markers`** / **`test_docker_compose_settings_example_operator_parity`**.

## Overlap

- **`readme-installation-sync.mdc`** — Installation prose when compose wiring or volume layout changes.
- **`minimal-compose-install-footprint.mdc`** — prefer settings example + `cp` over hand-editing base compose.
- **`docker-compose-non-unit-testing.mdc`** — the rootless Podman test overlay
  clears production settings binds for isolated workflows.
