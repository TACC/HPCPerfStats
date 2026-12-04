---
paths:
  - "**/docker-compose.defaults.yaml"
  - "**/docker-compose.yaml"
  - "**/docker-compose.yaml.example"
  - ".claude/**/README.md"
  - ".github/**/README.md"
  - ".plans/**/README.md"
  - ".unlazy-retired/**/README.md"
  - ".unlazy/**/README.md"
  - ".vale/**/README.md"
  - "README.md"
  - "docs/**/README.md"
  - "docs/how-to/operate/**/*.md"
  - "docs/reference/compose-services.md"
  - "docs/reference/release-notes.md"
  - "docs/tutorials/install-hpcperfstats.md"
  - "hpcperfstats-tools/**/README.md"
  - "hpcperfstats/**/README.md"
  - "scripts/**/README.md"
  - "services-conf/**/README.md"
  - "test_runs/**/README.md"
  - "tests/**/README.md"
---
# Minimal Compose Install Footprint

Prefer minimal operator edits and avoid docker-compose.yaml churn in install docs

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

## Goal

Documentation and defaults should let a fresh deployment succeed with **few touched files** and **no mandatory edits to `docker-compose.yaml`** when operators can reasonably configure behavior elsewhere (INI, `services-conf/` snippets, image build context).

## Required behavior

- Treat **`docker-compose.yaml`** as the **canonical stack wiring** (services, ports, volume **names**, healthchecks). Prefer **not** to instruct operators to edit it for routine site customization (bind `device:` paths, optional port publishes, branding-only knobs) when those concerns belong in **`docker-compose.yaml`** (from **`.example`**), **`hpcperfstats.ini`**, committed **`services-conf/nginx.conf`** (TLS PEMs via **`proxy_ssl_source`** settings volume + entrypoint materialization), or other **`services-conf/`** artifacts called out in **`docs/reference/compose-services.md`**.
- When adding a new deployment-time knob, first ask: **can this live in INI or `services-conf/` consumed at image build or container startup** without forking compose?
- Keep **`docs/tutorials/install-hpcperfstats.md`** steps short: favor **`cp …example …`** flows (INI, nginx template, supervisord) over editing tracked compose YAML unless the change truly requires new services, published ports, or volume mounts.

## Exceptions

- **Structural** changes (new service, network alias, published port, volume name, healthcheck semantics) **do** belong in compose and must stay documented.
- **Site-specific secrets or paths** that cannot use env-substitution from files already mounted should still avoid hardcoding in **`docker-compose.yaml`** inside git when an override file (`docker-compose.override.yaml`) or documented env vars are clearer — note the exception in **`docs/reference/compose-services.md`** rather than expanding the default compose fragment unnecessarily.

## Overlap

- **`readme-installation-sync.mdc`** — the install pages must stay accurate when install surfaces move between compose vs `services-conf/` vs INI.
- **`immutable-image-ini-policy.mdc`** — runtime bind mounts for **`hpcperfstats.ini`** remain out of scope here; this rule governs **documentation preference** and **compose churn**, not image policy exceptions.
