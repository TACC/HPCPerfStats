---
paths:
  - "hpcperfstats/dbload/lib/**"
  - "hpcperfstats/dbload/lib/listend_db_ingest.py"
  - "hpcperfstats/dbload/lib/multiprocessing_pool_health.py"
  - "hpcperfstats/dbload/lib/sync_timedb_*.py"
  - "hpcperfstats/dbload/lib/sync_timedb_*/**/*.py"
  - "hpcperfstats/dbload/lib/sync_timedb_file_complete_ingest_mark.py"
  - "hpcperfstats/dbload/lib/sync_timedb_ingest_write_stage.py"
  - "hpcperfstats/dbload/lib/sync_timedb_sample_ingest.py"
  - "hpcperfstats/dbload/sync_timedb.py"
  - "hpcperfstats/dbload/sync_timedb_archive.py"
  - "hpcperfstats/listend.py"
  - "hpcperfstats/tests/test_dockerfile_jemalloc_cpython.py"
  - "hpcperfstats/tests/test_dockerfile_mkl_source_stack.py"
  - "hpcperfstats/tests/test_dockerfile_python_deps_cache.py"
  - "hpcperfstats/tests/test_listend_db_ingest.py"
  - "hpcperfstats/tests/test_sync_timedb_sample_ingest.py"
  - "services-conf/pipeline_web.Dockerfile"
  - "services-conf/supervisord.conf"
---
# Process Title And Pool Labels

Process and thread titles for supervisor daemons and pool workers; never overwrite gunicorn titles

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

Supervisor/batch daemons (`sync_timedb`, `update_metrics`, `listend`, etc.) must label main, process-pool worker, and helper thread roles in `top`/`ps` without clobbering gunicorn worker titles. `update_metrics` uses threads for metrics compute and forkserver worker processes for the Bokeh prewarm (`[worker:prewarm-pool]`).

## Canonical module

[`hpcperfstats/process_title.py`](hpcperfstats/process_title.py):

- `running_under_gunicorn()` - detect gunicorn master/worker processes
- `set_daemon_process_title(...)` - main or pool worker process title (no-op under gunicorn)
- `apply_pool_worker_process_title` - picklable `multiprocessing.Pool` initializer for `spawn`
- `set_daemon_thread_title(...)` - daemon thread title only (`setthreadtitle`)

## Title format

| Role | Example |
| --- | --- |
| Main daemon | `sync_timedb.py [main]` |
| Pool worker | `sync_timedb.py [worker:ingest-pool]` / `[thread:ingest-write-pool]` |
| Metrics compute thread | `update_metrics.py [thread:metrics-pool]` |
| Public EF thread | `update_metrics.py [thread:public-ef-pool]` |
| Performance rank thread | `update_metrics.py [thread:performance-rank]` (`PerformanceRankRefresher`) |
| Bokeh prewarm worker process | `update_metrics.py [worker:prewarm-pool]` (`prewarm_process_pool.py`, forkserver; initializer `apply_pool_worker_process_title`) |
| listend live-DB parse thread | `listend.py [thread:listend-db-N]` (not `[worker:listend-db-pool]`) |
| listend / sync ingest write thread | `listend.py` / `sync_timedb.py` `[thread:ingest-write-pool]` (`sync_timedb_ingest_write_stage`) |
| listend AMQP consume thread | `listend.py [thread:amqp-consumer-N]` (one BlockingConnection each) |
| listend archive thread | `listend.py [thread:archive-N]` |
| Post-chunk hygiene thread | `sync_timedb.py [thread:archive-post-chunk-hygiene]` |
| Job-store persist thread | `sync_timedb.py [thread:job-store-persist]` (`SyncTimedbJobStore` sidecar writer only) |

Use a distinct, stable role per pool type in the same script (e.g. `ingest-pool`, `append-pool`, `metrics-pool`, `public-ef-pool`).

## Trigger conditions

- New or changed supervisor/batch daemon entrypoint.
- New `multiprocessing.Pool` or long-lived `ThreadPoolExecutor` / daemon `threading.Thread` under `hpcperfstats/` (excluding tests).
- Library module imported from Django/gunicorn paths (`site/`, WSGI, DRF) that might call `setproctitle`.

## Required behavior

1. Never call `setproctitle` at module import time. Set the main title only in `main()` / `if __name__ == "__main__"`.
2. Never call `setproctitle` under gunicorn - use `set_daemon_process_title()` (it no-ops when `running_under_gunicorn()` is true).
3. Process pools: pass a picklable initializer:

   ```python
   Pool(
       processes=n,
       initializer=apply_pool_worker_process_title,
       initargs=("sync_timedb.py", "ingest-pool"),
   )
   ```

   Do not use nested closures for `initializer` (`spawn` must pickle it). `Pool` calls `initializer(*initargs)`, so pass two positional args in `initargs`, not a single nested tuple. `apply_pool_worker_process_title` must reset `SIGTERM`/`SIGINT` to `SIG_DFL` so workers do not inherit a parent daemon flag-only handler (stdlib `Pool.terminate` otherwise hangs at `p.join()`).

4. Daemon threads only: `set_daemon_thread_title(..., script_name="….py", role="…")`. Never change the process title for threads.
   listend role families `amqp-consumer-N`, `archive-N`, `listend-db-N`, `idle-monitor`, `recent-host-worker`, `ingest-write-pool` (`LISTEND_THREAD_ROLES`); update_metrics roles `main`, `census`, `readiness-producer`, `candidate-rescan`, `completion-reporter`, `metrics-pool`, `public-ef-refresh`, `public-ef-pool`, `performance-rank` (`UPDATE_METRICS_THREAD_ROLES`). Their threads set the role through `daemon_telemetry.set_thread_role(role, script_name=)`, which also logs `thread_start` once per family.
   `update_metrics` must run metrics and public-EF work through the titled
   in-process pool; do not add a process-pool fallback.
5. Log role mirrors title: `set_daemon_process_title` and `set_daemon_thread_title` wire `print_utils.set_log_role()` so `log_print` emits `[script:role]` (e.g. `[sync_timedb:thread:archive-janitor]`) matching `top`/`ps` labels. `format_log_prefix` always includes a role segment - when the role context is unset it defaults to `main` (`[script:main]`), never a bare `[script]`. Do not emit bare `print()` from sync_timedb modules; use `log_print` (or a `log_fn` that wraps it).
6. Body facets (outside brackets): `janitorial_logging()` / `ingest_logging()` (and oneshot `janitorial=` / `ingest=` kwargs) add greppable body prefixes - never put `(janitorial)` / `(ingest)` inside the brackets.
   - `janitor:` - janitorial work when the role does not contain `janitor`; if the role already contains `janitor` (`thread:archive-janitor`), strip a leading body `janitor:` so the line is not double-labeled.
   - `ingest:` - MainThread ingest work / pre-work only (`role` is `main` or unset). Do not apply this facet to pool workers (`worker:ingest-pool`, populate-pool, etc.).
   - Janitorial scope wins over ingest when both are entered (MainThread day-close stays `janitor:` only).
   - Do not put a second `script_name:` in the message body; `log_print` strips a leading `{script}:` when the bracket already names the script.
7. Gunicorn request paths: do not add process or thread titles in `site.machine.api`, plot builders invoked per-request under gunicorn, or other WSGI hot paths unless product explicitly revisits that policy.
8. Tests: extend [`hpcperfstats/tests/test_process_title.py`](hpcperfstats/tests/test_process_title.py) when adding pools or import paths that could affect gunicorn titles; extend `test_print_utils.py` / `test_log_role_context.py` when changing body-facet rules.

## Overlap

- [`runtime-resource-and-metrics-safety.md`](runtime-resource-and-metrics-safety.md) - pool worker health and OOM debugging.
