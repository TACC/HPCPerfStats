---
paths:
  - "**/docker-compose.defaults.yaml"
  - "**/docker-compose.yaml.example"
  - "**/hpcperfstats.ini.example"
  - "docs/explanation/pipeline-concurrency.md"
  - "docs/reference/pipeline-configuration.md"
  - "hpcperfstats/dbload/lib/conf_parser.py"
  - "hpcperfstats/site/hpcperfstats_site/settings.py"
  - "services-conf/django_startup.sh"
  - "services-conf/supervisord.conf"
---
# Deploy concurrency doc sync

Keep docs/reference/pipeline-configuration.md and docs/explanation/pipeline-concurrency.md aligned with INI pool/thread/NUMA/archive defaults, compose DB and memory limits, and pipeline concurrency code

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

`docs/reference/pipeline-configuration.md` (every INI key and default, environment overrides, the PostgreSQL slot budget) and `docs/explanation/pipeline-concurrency.md` (how many threads, processes, connections and zstd workers each service runs, why the defaults are set there, and how archive seal / day-close work is sized and recovered) are the operator pages for pipeline sizing. Compose limits, GUCs and stop grace periods live in `docs/reference/compose-services.md`. When a change would make any statement on those pages wrong, update them in the same task. Write it per `.claude/rules/docs-current-state-only.md` (current behaviour only, no changelog text).

## Trigger conditions

- `hpcperfstats/dbload/lib/conf_parser.py`: any `INI_OPTION_DEFAULTS` value, `_INI_OPTION_REGISTRY_KEYS` entry, or getter that sizes pools, threads, workers, zstd threads, memory admission, connection lifetime, timeouts, NUMA/cpuset pinning, or `get_effective_cores()` logic.
- `hpcperfstats.ini.example`: a key or default in `[DEFAULT]` `total_cores` / cpuset, `[PORTAL]`, or `[PIPELINE]` that the doc cites.
- `docker-compose.defaults.yaml` (and the site `docker-compose.yaml` / `.example`): `db` PostgreSQL GUCs (`max_connections`, parallel workers, `work_mem`, timeouts), `mem_limit` / `shm_size` / cpuset on `pipeline`, `web`, `db`.
- `services-conf/django_startup.sh` (Gunicorn worker formula, `WEB_CONCURRENCY`), `services-conf/supervisord.conf` (pipeline program set), `settings.py` (`CONN_MAX_AGE`, DB `OPTIONS`).
- sync_timedb / archive / janitor / day-close / populate-pool code that changes worker counts, slot counts, lock order, log markers the doc quotes, sidecar file names, or recovery scripts (`scripts/*seal*`, `scripts/*archive*`, `scripts/verify_open_tar_matches_zst.py`).
- `update_metrics` pool sizing or memory admission (`hpcperfstats/analysis/metrics/update_metrics.py` and its `conf_parser` getters).
- `listend.py` consumer / archive thread counts.

## Required actions

1. Update every table row, default, formula, log marker and script name on those pages that the change affects. Copy values from code, not memory.
2. Keep `hpcperfstats.ini.example` and the pages in agreement on keys and defaults (`.claude/rules/hpcperfstats-ini-format.md`).
3. If the change also affects `docs/reference/sync-timedb-state-machine.md`, update that per `.claude/rules/sync-timedb-state-machine-contract.md`; the concurrency page may summarise but must not contradict it.
4. Run `hpcperfstats/tests/test_core_docs_drift_guard.py` (INI keys/defaults cited on the pages must match `INI_OPTION_DEFAULTS`).

## Overlap

- `.claude/rules/docs-current-state-only.md` - writing style for this doc.
- `.claude/rules/deploy-ini-with-code-no-phase-zero.md`, `.claude/rules/immutable-image-ini-policy.md`, `.claude/rules/hpcperfstats-ini-format.md` - INI deployment policy.
- `.claude/rules/readme-installation-sync.md` - the install tutorial links here for pool sizing and carries only the fresh-install minimum.
