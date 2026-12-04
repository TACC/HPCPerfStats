---
paths:
  - "hpcperfstats/site/**/migrations/**"
  - "hpcperfstats/site/lib/machine/migrations/**"
  - "services-conf/django_startup.sh"
---
# Startup Migration Bounded Work

Production django_startup migrate must be bounded; never run makemigrations in production

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

`services-conf/django_startup.sh` runs under Compose `restart: always`. Anything that can exceed `statement_timeout` (or run for hours) crash-loops `web`.

## Law

1. **Bounded migrate only** — migrations applied at startup must finish quickly and idempotently. Forbidden inside migrate (and therefore at startup):
   - Unbounded full-table `UPDATE` / `DELETE` on large hypertables (`host_data`, etc.)
   - Per-chunk `decompress_chunk` loops
   - Long `ADD CONSTRAINT` / `CREATE INDEX` without an explicit operator/maintenance path outside startup
2. **Long I/O is operator-side** — decompress, backfill, and constraint swaps that need hours or terabytes of free space belong in operator docs / management commands, not in `django_startup.sh` migrate.
3. **Never `makemigrations` in production startup** — schema changes ship as **reviewed, committed** migration files. Autogenerating at container start writes ephemeral files into the pip-installed package (`site-packages`) and can apply unreviewed DDL under `restart: always`.

## Startup order: migrate runs alone (user, 2026-11-15)

Migrations always run against a database with no other client. `web` runs `manage.py migrate` in `services-conf/django_startup.sh` **before** it starts gunicorn, and every DB-touching service (`pipeline`: sync_timedb, update_metrics, listend, ...) is gated on gunicorn answering: `services-conf/supervisor_startup.sh` polls `http://web:8000` before it starts supervisord. So:

- Plain DDL is fine in a migration (`AlterField`, `ALTER TABLE`): nothing queues behind its lock. Do **not** add `lock_timeout` retry loops, `atomic = False` or `SeparateDatabaseAndState` just to dodge ingest/read contention; there is none at migrate time.
- Keep each migration bounded (Law above): running alone does not make a multi-hour rewrite safe under `restart: always`.
- Keep this order: never start a DB-touching service before gunicorn is up, and never run migrate from the pipeline container.

## Required patterns

| Concern | Do | Don't |
|---------|----|-------|
| Compression policy change | Idempotent `remove_compression_policy(..., if_exists => true)` / bounded `add_compression_policy` | Full hypertable rewrite in the same migrate as a timeout-prone UPDATE |
| Unique / PK rewrite on compressed hypertables | Phase 1: state + policy off; Phase 2 (`0032`) after `compressed_chunks=0`; gates (still compressed, multi-col PK, missing NULL-dev backfill marker) **raise** so the migration stays unapplied. Never soft-skip a gate with NOTICE + `RETURN`: Django records the migration applied and no later migrate retries it (hpcperfstats03 2026-11) | `ADD UNIQUE` while compressed chunks exist; drop/recreate PK inside migrate on 02-class sites |
| Phase 2 long UNIQUE | Operator one-shot `migrate` with `web` stopped (`docs/history/host-data-dev-uniqueness-rollout.md` Stage 2); session `statement_timeout = 0`; composite PK normalize is operator-owned | Rely on `django_startup` + `restart: always` for multi-hour `ADD UNIQUE` |
| Model drift | Commit a reviewed migration; keep `makemigrations --check` green in CI/tests | Rely on startup `makemigrations` to "heal" drift |
| Startup script | `manage.py migrate` (+ collectstatic / heal / sidecar compress / ram publish) | `manage.py makemigrations` before migrate |

## Regression coverage

- `test_migrations.py` — Phase 1 `0030` contracts; `0031` state-only; Phase 2 `0032` fail-closed gates / no PK drop; `0045` bounded lock retry then raise / 5-col UNIQUE / 8d policy; Autodetector + host `call_command(makemigrations --check --dry-run)` (history check stubbed) for 0031-class Meta drift
- `test_makemigrations_check_compose.py` — compose runs unpatched `makemigrations --check --dry-run` against live Timescale
- `test_valkeywait.py::test_django_startup_does_not_run_makemigrations` — startup script guard
- `test_valkeywait.py::test_django_startup_compresses_static_sidecars_after_heal` — sidecar compress after SPA heal
- `test_valkeywait.py::test_django_startup_publishes_ram_after_compress` — static then media ram publish before gunicorn
- Operator Stage 1 decompress + Stage 2 one-shot migrate: `docs/history/host-data-dev-uniqueness-rollout.md`

## Overlap

- **`django-migration-numbering.mdc`** — next migration number and dependencies
- **`migration-fail-closed-gates.mdc`** — unmet gates raise; never NOTICE-and-skip required work
- **`compose-operator-terminal-commands.mdc`** — operator decompress / progress paste blocks
- **`readme-installation-sync.mdc`** — README startup sequence must not claim `makemigrations` runs
- **`bugfix-and-perf-change-playbook.mdc`** — timeout / crash-loop fixes stay root-cause and bounded
