---
paths:
  - "**/docker-compose.defaults.yaml"
  - "**/docker-compose.pg15-primary.yaml"
  - "**/docker-compose.yaml"
  - "**/docker-compose.yaml.example"
  - "**/hpcperfstats.ini.example"
  - ".claude/**/README.md"
  - ".github/**/README.md"
  - ".plans/**/README.md"
  - ".unlazy-retired/**/README.md"
  - ".unlazy/**/README.md"
  - ".vale/**/README.md"
  - "README.md"
  - "docs/**/README.md"
  - "docs/how-to/operate/**/*.md"
  - "docs/how-to/operate/migrate-to-postgresql-18.md"
  - "docs/how-to/operate/recover-rabbitmq.md"
  - "docs/reference/compose-services.md"
  - "docs/reference/release-notes.md"
  - "docs/tutorials/install-hpcperfstats.md"
  - "hpcperfstats-tools/**/README.md"
  - "hpcperfstats/**/README.md"
  - "hpcperfstats/render_syslog_ng_generated.py"
  - "hpcperfstats/seal_syslog_daily.py"
  - "hpcperfstats/tests/test_db_entrypoint_guards.py"
  - "hpcperfstats/tests/test_dockerfile_db_postgres.py"
  - "hpcperfstats/tests/test_pg18_chunk_copy.py"
  - "hpcperfstats/tests/test_pg18_cutover_compose.py"
  - "hpcperfstats/tests/test_pg18_write_primary_marker.py"
  - "scripts/**/README.md"
  - "scripts/pg18_host_data_chunk_copy.py"
  - "scripts/pg18_relational_copy.sh"
  - "scripts/pg18_write_primary_marker.sh"
  - "services-conf/**/README.md"
  - "services-conf/db-docker-*.sh"
  - "services-conf/db-docker-*/**/*.sh"
  - "services-conf/db-pg15-legacy.Dockerfile"
  - "services-conf/db.Dockerfile"
  - "services-conf/django_startup.sh"
  - "services-conf/rabbitmq_*.conf"
  - "services-conf/rabbitmq_*/**/*.conf"
  - "services-conf/rabbitmq_vm_memory.conf"
  - "services-conf/supervisor_startup.sh"
  - "services-conf/supervisord.conf"
  - "services-conf/syslog-ng.conf"
  - "test_runs/**/README.md"
  - "tests/**/README.md"
---
# README Installation Instructions Sync

Keep README installation/operator setup aligned with deploy and compose changes

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

Operator-facing setup lives in **`docs/tutorials/install-hpcperfstats.md`** (the fresh-install path) and **`docs/reference/compose-services.md`** (Compose stack, nginx, data volumes, cluster syslog, supervisor/rsync, per-service facts); `hpcperfstats.ini` keys are in **`docs/reference/pipeline-configuration.md`**. The root **`README.md`** is the landing page and links the tutorial from its Install section. When a change would leave those pages wrong, incomplete, or unsafe to follow on a fresh deploy, update them **in the same task**, **before** considering the change complete. Do not land code or compose edits that alter the setup story without updating them.

## Canonical documents

- **`docs/tutorials/install-hpcperfstats.md`** — **fresh install** only: prerequisites and copy/paste first-boot commands a blank host needs; it links `docs/reference/compose-services.md` and `docs/reference/pipeline-configuration.md` for the wiring details.
- **`docs/how-to/operate/upgrade-the-stack.md`** — **existing stacks** only: image rebuilds, Valkey bump, INI rewrite, RabbitMQ recreate and minor upgrade, Timescale catalog bump, SPA fingerprint heal; **`docs/how-to/operate/migrate-to-postgresql-18.md`** for the PG18 dual-run; **`docs/reference/release-notes.md`** for one-time cutovers (renamed services, keys, volumes). Do **not** put those playbooks into the install tutorial.

## Change categories that require install-doc updates

Use this checklist when touching the listed areas. If any row applies, extend or correct the install tutorial or the compose-services reference (one home per fact).

| Category | Examples in repo | Install-doc impact |
|----------|------------------|---------------|
| **Compose services and wiring** | `docker-compose.yaml`, `docker-compose.yaml` (+ `.example`), service names, `depends_on`, networks, images, commands, env defaults | Document how to start/stop, what runs where, new/changed services, ports published to the host. Write commands as **`podman-compose -p hpcperfstats exec <service>`** (same form as `compose-operator-terminal-commands.mdc` item 7), not hardcoded `container_name` strings or `docker compose`; when `name:` / project naming changes, audit the **Common commands** table in `docs/reference/compose-services.md`. The site **`docker-compose.yaml`** **`include:`**s **`docker-compose.defaults.yaml`** and is found by default file discovery, so pass no **`-f`** (never `-f docker-compose.app.yaml`). |
| **Host-visible ports and firewall** | Published ports (`514`, `80`/`443`, DB/Valkey/RMQ only-on-internal-network vs exposed) | Call out inbound firewall / syslog forwarder targets; avoid implying ports that no longer exist |
| **Volumes and data paths** | Bind mounts under `/data/hpcperfstats_*`, named volumes, `/hpcperfstats/` layout, log/accounting/archive dirs, `ssh_keys` and **`proxy_ssl_source`** devices | Fresh-host directory creation; **existing-volume** moves go in **`docs/reference/release-notes.md`** |
| **Container resource limits** | `shm_size` for Postgres, `mem_limit`, Valkey `maxmemory`, sysctl overrides in compose | Operator prerequisites or tuning guidance when defaults change (e.g. shared memory, Valkey memory cap; pool sizing cross-reference **`docs/reference/pipeline-configuration.md`**) |
| **Linux host prerequisites** | Rootless subordinate IDs, `/data` Podman storage, kernel sysctl (`vm.overcommit_memory`), ulimits | Persistent bootstrap/reboot guidance when Valkey, DB, or rootless Podman requires host-level settings |
| **Immutable config and examples** | `hpcperfstats.ini.example`, new required `[SECTION]` keys, deprecated keys | Mirror copy/edit steps and field tables under Installation; keep example and `docs/reference/pipeline-configuration.md` in lockstep |
| **Service configs operators must copy** | Tracked `supervisord.conf` (no `cp`); rsync via wrapper + optional/site `rsync_data.sh` with tracked `.example` fallback (guarded until enabled); committed `nginx.conf` (no TLS path edit — certs via **`proxy_ssl_source`** settings volume + entrypoint materialization); syslog-ng fragments | Install docs must not instruct supervisord `cp …example`; document wrapper + enable path for rsync; **`proxy_ssl_source.device`** + optional **`HPCPERFSTATS_SSL_CERTS_REL`** (no `.env`) + **`compose restart proxy`** after renew; restart implications |
| **Bootstrap / one-shot first boot** | New `manage.py` or documented migrate/collectstatic order, new mandatory seeds | Add or adjust tutorial commands so a blank deploy succeeds. PG18 / Timescale catalog hops: **`docs/how-to/operate/migrate-to-postgresql-18.md`** / **`docs/how-to/operate/upgrade-the-stack.md`** |
| **External integrations documented at deploy** | Cluster syslog (`[SYSLOG]`), RabbitMQ from monitors, accounting/rsync | Ports, INI knobs, forwarder examples—stay aligned with code defaults |

## Required behavior

1. Identify whether the change touches **operator setup**, **first-boot**, **upgrade**, or **host prerequisites**.
2. If it is **fresh install / first-boot**, update **`docs/tutorials/install-hpcperfstats.md`** (and the compose-services reference) so a reader gets correct paths, ports, INI keys, and commands—including **“why”** when a sysctl or volume requirement is non-obvious.
3. If it is an **existing-stack upgrade** (rebuild, migrate, recreate, legacy layout), update **`docs/how-to/operate/upgrade-the-stack.md`** (one-time cutovers: **`docs/reference/release-notes.md`**) and keep a one-line pointer from the tutorial — do not expand the tutorial with upgrade procedures.
4. Write these pages per **`docs-current-state-only.mdc`**: current behaviour only, no changelog, "previously"/"no longer" text or old defaults (one-time cutovers belong in **`docs/reference/release-notes.md`**).
5. Prefer **copy-paste-ready** shell snippets and keep numbering/sections consistent with the current tutorial structure.
6. If behavior is documented in a reference page in detail, the tutorial may stay short with a **link**—but it must still list the prerequisite or step operators cannot skip on a **blank** host.

## When README-only edits suffice

- Pure typo/format fixes in README with **no** product behavior claims changing elsewhere  
(no codebase linkage requirement).

## Overlap

- **`syslog-cluster-ingest.mdc`** — the cluster syslog section of `docs/reference/compose-services.md` stays aligned with `[SYSLOG]` and pipeline **514**.
- **`immutable-image-ini-policy.mdc`** — the install pages must not instruct runtime bind-mount overrides that contradict immutable **`hpcperfstats.ini`** in images.
- **`nginx-django-route-allowlist-sync.mdc`** — when nginx snippets or compose mounts change deployment steps, the proxy section of `docs/reference/compose-services.md` stays accurate (and **`docs/reference/test-layout.md`** per that rule).
- **`postgres-docker-shared-memory.mdc`** — if **`shm_size`** or Postgres container tuning changes materially, `docs/reference/compose-services.md` should mention operator-visible tuning when failures are likely.
