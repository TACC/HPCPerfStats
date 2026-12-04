# Agent Discipline Core

MASTER — non-negotiable discipline + task router; Read triggered domain rules before editing (do not skip)

**Why this file exists:** The repo has **70+** domain rules. Loading all of them every turn (~2500+ lines) causes **attention collapse**—agents skip steps you marked important. This file is the **always-on control plane**. Domain rules are **binding when triggered**; you must **Read** them (tool), not guess.

**Cursor Settings User Rules count equally** with workspace rules. If they conflict on close discipline, follow the **stricter** requirement.

## Always-on companions (read every session)

| Rule | Law |
|------|-----|
| **`plan-completion-gate.mdc`** | No "done" without **Final code review (senior engineer pass)** + **Post-implementation review** (all non-trivial code changes) |
| **`every-error-regression-test.mdc`** | Every fix for a failure needs a regression test before close |
| **`workspace-guardrails.mdc`** | `monitor/` read-only; compose service wiring; fail-closed unique-copy unlink |
| **`workspace-layout-and-python-env.mdc`** | Single `<workspace_root>/.venv/bin/python3`; edit rules in `hpcperfstats/cursor-rules/` |

## Pre-close checklist (verify before final message)

Answer **YES** or **N/A (one-line reason)** for each row. If any row is **NO**, keep working.

| # | Check |
|---|--------|
| 1 | **Senior code review** section written (`## Final code review (senior engineer pass)`) |
| 2 | **Post-implementation review** written (Why it works, ≥3 edge cases, convention check) |
| 3 | **Regression test** added/updated for every failure/bug fixed (`every-error-regression-test.mdc`) |
| 4 | **Relevant tests executed**; pass/fail reported; log under `test_runs/` if run |
| 5 | **Triggered domain rules** below were **Read** (Read tool on the `.mdc` path) before editing — list them under **`## Agent rule dispatch`** at close; hook verifies Read calls for listed domain rules |
| 6 | **Compose workflows** run with rootless Podman when DB/Valkey/RabbitMQ/ingest semantics changed (`compose-required-for-data-services-changes.mdc`, `podman-runtime.mdc`) |
| 7 | **Plan YAML** todos synced if implementing a plan (`plan-completion-gate.mdc`) |
| 8 | **New/re-triggered domain rules** dual-registered in **both** this file (task router) and `cursor-hooks/hook_task_router.py` (`ROUTER_ENTRIES`), then **`cp HPCPerfStats/cursor-hooks/hooks.json .cursor/hooks.json`** — verify in **Final code review** when the diff touches `cursor-rules/*.mdc` |
| 9 | **Code cleanup pass** — after tests pass and before git hooks / senior review, the **`awesome-code-cleanup`** skill ran over this change's diff (touched hunks only, behavior-preserving, bug fixes stay in the root-cause block), tests re-run, and a `Code cleanup pass:` line is in **Final code review** (`plan-completion-gate.mdc` close-sequence step 1) |
| 10 | **No silent utility removal** - nothing was turned off, bypassed, downgraded to a fallback, made mutually exclusive or deleted as a fix without the user's AskUserQuestion answer; `Utility removed: none` (or the approved item) is in **Final code review** (`no-silent-utility-removal.mdc`) |

User may reply **`Close gate incomplete`** — redo the full close sequence without argument.

## Task router — MUST Read before editing

Use the **Read** tool on the listed `hpcperfstats/cursor-rules/<file>.mdc` when your diff touches the trigger paths. **Triggered rules are not optional** because they are not `alwaysApply`.

### Ingest, archive, sync_timedb, metrics batch

| Trigger paths | Read these rules |
|---------------|------------------|
| `hpcperfstats/dbload/sync_timedb.py`, `sync_timedb_archive.py`, `hpcperfstats/dbload/lib/sync_timedb_*.py`, `dbload/lib/**`, `multiprocessing_pool_health.py` | `sync-timedb-persistence-contract.mdc`, `sync-timedb-archive-janitor-contract.mdc`, `sync-timedb-db-before-archive-contract.mdc`, `sync-timedb-lock-and-archive-contract.mdc`, `sync-timedb-post-chunk-archive-hygiene.mdc`, `sync-timedb-change-regression-gate.mdc`, `sync-timedb-hot-path-janitor-lock-priority.mdc`, `sync-timedb-queue-orchestrator-contract.mdc`, `sync-timedb-no-timers.mdc`, `runtime-resource-and-metrics-safety.mdc`, `process-title-and-pool-labels.mdc` |
| `hpcperfstats/listend.py`, `hpcperfstats/dbload/lib/listend_db_ingest.py`, `hpcperfstats/dbload/lib/sync_timedb_sample_ingest.py`, `hpcperfstats/dbload/lib/sync_timedb_ingest_write_stage.py`, `hpcperfstats/dbload/lib/sync_timedb_file_complete_ingest_mark.py`, `hpcperfstats/tests/test_listend_db_ingest.py`, `hpcperfstats/tests/test_sync_timedb_sample_ingest.py` | `listend-live-db-ingest-contract.mdc`, `process-title-and-pool-labels.mdc`, `runtime-resource-and-metrics-safety.mdc`, `sync-timedb-db-before-archive-contract.mdc` |
| `hpcperfstats/listend.py`, `hpcperfstats/lib/ingest_rotation.py`, `hpcperfstats/dbload/lib/ingest_coverage.py`, `hpcperfstats/dbload/ingest_coverage_sweeper.py`, `hpcperfstats/site/lib/machine/admin_monitor_ingest_coverage*.py`, `hpcperfstats/dbload/lib/sync_timedb_archive_helpers.py` | `raw-segment-rotation-freshness-contract.mdc` (monitor `$` rotation ↔ listend `ingest_rotation:v1` ↔ active-segment skip ↔ host_data freshness) |
| `hpcperfstats/dbload/lib/monitor_mark_side_ingest.py`, `hpcperfstats/dbload/lib/listend_db_ingest.py`, `hpcperfstats/dbload/lib/sync_timedb_parsing.py`, `hpcperfstats/dbload/sync_timedb.py`, `hpcperfstats/site/lib/machine/migrations/0036_job_affinity.py` | `shared-node-affinity-consumer-contract.mdc` |
| `hpcperfstats/dbload/sync_timedb.py`, `sync_timedb_archive.py`, `hpcperfstats/dbload/lib/sync_timedb_*.py`, `zstd_cli.py`, `scripts/sync_timedb_state_inventory.py`, `docs/reference/sync-timedb-state-machine.md`, state-doc tests (`test_sync_timedb_state_doc_registry.py`, `test_sync_timedb_negative_states.py`, `test_sync_timedb_sealed_member_map.py`) | `sync-timedb-state-machine-contract.mdc` **and the doc `docs/reference/sync-timedb-state-machine.md`** (hooks require a Read of the doc too, via router `docs`) |
| `hpcperfstats/tests/test_sync_timedb*.py`, `tests/run_sync_timedb_regression_battery.sh` | `sync-timedb-change-regression-gate.mdc`, `test-first-discipline.mdc` |
| `hpcperfstats/dbload/lib/sync_timedb_parsing.py`, collapse tests in `hpcperfstats/tests/test_sync_timedb.py`; keep-`dev` type sets (D34): `hpcperfstats/dbload/lib/monitor_naming/canonical.py`, `hpcperfstats/dbload/codon/feed_collapse.py`, `hpcperfstats/dbload/lib/monitor_mark_side_ingest.py`, `hpcperfstats/dbload/lib/host_data_percore_collapse.py`, `hpcperfstats/site/lib/machine/management/commands/collapse_percore_host_data.py`, `hpcperfstats/tests/test_keep_dev_type_set_parity.py` | `sync-timedb-parsing-collapse-vectorization.mdc` |
| `hpcperfstats/dbload/codon/**`, `hpcperfstats/analysis/metrics/codon/**`, `hpcperfstats/dbload/lib/sync_timedb_parsing.py`, `hpcperfstats/dbload/lib/sync_timedb_parsing_legacy.py`, `hpcperfstats/dbload/lib/sync_timedb_codon_bridge.py`, `hpcperfstats/dbload/lib/sync_timedb_sample_ingest.py`, `hpcperfstats/dbload/lib/codon_process_worker.py`, `hpcperfstats/tests/codon_file_session_fake.py`, `hpcperfstats/dbload/lib/monitor_mark_side_ingest.py`, `hpcperfstats/dbload/lib/monitor_naming/legacy.py`, `hpcperfstats/dbload/lib/monitor_naming/canonical.py`, `hpcperfstats/analysis/metrics/lib/columnar/segments.py`, `hpcperfstats/analysis/metrics/lib/columnar/k0_decode.py`, `hpcperfstats/analysis/metrics/lib/columnar/kernels.py`, `hpcperfstats/analysis/metrics/lib/columnar/codon_bridge.py`, `hpcperfstats/tests/test_codon_parity_registry.py`, `hpcperfstats/tests/test_codon_canonical_parity.py` | `codon-python-parity-contract.mdc` |
| `hpcperfstats/lib/monitor_sentinel.py`, `hpcperfstats/dbload/lib/sync_timedb_parsing.py`, `hpcperfstats/dbload/codon/feed_collapse.py`, `hpcperfstats/dbload/codon/feed_collapse_capi.py`, `hpcperfstats/dbload/codon/pyext_ft_init.c`, `hpcperfstats/dbload/lib/monitor_mark_side_ingest.py`, `hpcperfstats/dbload/lib/ingest_coverage.py`, `hpcperfstats/dbload/lib/host_data_jstamp_delta_repair.py`, `hpcperfstats/analysis/metrics/lib/columnar/jobframe.py`, `hpcperfstats/analysis/metrics/lib/sentinel_*.py`, `hpcperfstats/analysis/metrics/lib/metrics.py`, `hpcperfstats/site/lib/machine/admin_monitor_telemetry_health.py`, `hpcperfstats/tests/test_host_data_value_reader_sentinel_gate.py`, `hpcperfstats/tests/test_sentinel_parse_delta.py` | `host-data-value-sentinel-contract.mdc`, `codon-python-parity-contract.mdc` |
| `hpcperfstats/dbload/lib/sync_timedb_codon_bridge.py`, `hpcperfstats/dbload/lib/sync_timedb_parsing.py`, `hpcperfstats/dbload/codon/**`, `tests/experiments/codon/**`, `hpcperfstats/tests/test_codon_*.py`, `hpcperfstats/tests/test_sync_timedb_codon_bridge.py` | `codon-sync-timedb-parse-contract.mdc`, `sync-timedb-parsing-collapse-vectorization.mdc`, `python-image-interpreter-contract.mdc` |
| Startup archive scan | `sync-timedb-canonical-startup-archive-scan.mdc` |
| Ingest pool + sealed archive / in-process members store | `sync-timedb-ingest-pool-io-coordination.mdc`, `sync-timedb-hot-path-janitor-lock-priority.mdc`, `sync-timedb-anti-log-spam.mdc` (`sync_timedb_populate_pool.py`, populate queue, `request_archive_members_populate_and_wait`, `test_sync_timedb_archive_members_store.py`, `test_sync_timedb_archive.py`) |
| `hpcperfstats/analysis/metrics/` | `runtime-resource-and-metrics-safety.mdc`, `pipeline-metrics-e2e-maintenance.mdc`, `update-metrics-job-listing-new-data-type.mdc`, `update-metrics-batch-resilience.mdc`, `monitor-analysis-architecture-sync.mdc`, `gpu-host-data-source-priority.mdc` |
| `hpcperfstats/analysis/metrics/lib/columnar/**`, `hpcperfstats/analysis/metrics/codon/**`, `hpcperfstats/analysis/metrics/lib/metrics.py`, `hpcperfstats/analysis/metrics/lib/gen/jid_table.py`, `hpcperfstats/analysis/metrics/lib/plot/**`, `hpcperfstats/site/lib/machine/job_detail_artifacts.py`, `job_plot_artifacts.py`, `test_columnar_*.py`, `test_codon_kernels.py`, `test_bokeh_from_arrays.py`, `scripts/metrics_golden_corpus.py`, `scripts/metrics_codon_scaling_report.py`, `scripts/metrics_columnar_ab_report.py` | `update-metrics-columnar-codon-contract.mdc`, `python-image-interpreter-contract.mdc` |
| `gpu_job_detail_summary.py`, Job Detail GPU inventory / `nvidia_gpu`·`amd_gpu` precedence | `gpu-host-data-source-priority.mdc`, `monitor-analysis-architecture-sync.mdc` |
| `hpcperfstats/dbload/lib/monitor_naming/**`, `docs/reference/monitor-naming-tables.md`, `docs/explanation/monitor-naming-scheme.md`, `scripts/docs/gen_monitor_naming_tables.py` | `monitor-analysis-architecture-sync.mdc` |
| Bug form / traceback / stall / timeout | `bugfix-and-perf-change-playbook.mdc`, `exhaustive-error-path-analysis.mdc`, `logic-change-checklist.mdc`, `surgical-bug-fix-mandate.mdc`, `refactor-dedup-priorities.mdc`, `no-silent-utility-removal.mdc` |
| `hpcperfstats/*.py`, `hpcperfstats/**/*.py`, `hpcperfstats/site/frontend/**`, `scripts/**/*.py`, `services-conf/**` (bug-fix / ticket / error-refactor patches) | `surgical-bug-fix-mandate.mdc`, `refactor-dedup-priorities.mdc`, `no-silent-utility-removal.mdc` |

### Django API, backend Python

| Trigger paths | Read these rules |
|---------------|------------------|
| `hpcperfstats/**/*.py` (excl. tests/migrations), `scripts/**/*.py`, `services-conf/**/*.py` | `python-docstring-and-typing-contract.mdc` |
| `hpcperfstats/**/*.py`, `scripts/**`, `services-conf/**`, `tests/**/*.sh`, `hpcperfstats/site/frontend/{src,app,scripts,test}/**`, `hpcperfstats-tools/**/*.py`, `cursor-hooks/*.py`, `tests/experiments/**/*.py`, `docs/*.md`, `.gitignore`, `pyproject.toml` | `no-dead-code-or-stale-comments.mdc` (no back-compat dead defs, pass-through aliases, redundant branches, value-copying / stale / planning-ID comments, non-ASCII comment glyphs; regenerate `docs/python_def_inventory.json`) |
| `hpcperfstats/site/lib/machine/api.py`, serializers, models | `django-python-cursor-rules.mdc`, `end-to-end-feature-wiring-contract.mdc`, `host-data-read-boundary.mdc` |
| `job_plot_artifacts.py`, `job_detail_artifacts.py`, `artifact_readiness_expressions.py`, Job Detail plots / host_plot | `host-data-read-boundary.mdc`, `job-plot-artifacts-caching.mdc` |
| `hpcperfstats/site/lib/machine/job_list_filter_summary.py` | `design-focused-spa-ux.mdc` |
| API routes, status bands, auth | `api-breaking-change-contract.mdc`, `pipeline-endpoint-matrix-drift-guard.mdc` |
| Migrations | `django-migration-numbering.mdc`, `startup-migration-bounded-work.mdc`, `migration-fail-closed-gates.mdc` |
| `hpcperfstats/site/lib/machine/compression_schedule.py` (migration `RunPython` helper) | `migration-fail-closed-gates.mdc` |
| `services-conf/django_startup.sh` | `startup-migration-bounded-work.mdc`, `readme-installation-sync.mdc` |
| `hpcperfstats.ini`, compose image config | `immutable-image-ini-policy.mdc`, `hpcperfstats-ini-format.mdc`, `no-production-env-for-ini-config.mdc` |

### React / SPA / frontend

| Trigger paths | Read these rules |
|---------------|------------------|
| `hpcperfstats/site/frontend/` | `react-next-ts-cursor-rule.mdc`, `shadcn-ui-frontend.mdc`, `testing-best-practices.mdc`, `frontend-stack-wiring-contract.mdc`, `interactive-ready-controls.mdc`, `design-focused-spa-ux.mdc`, `job-detail-analysis-tab-consistency.mdc`, `no-cdn-in-production.mdc` |
| `hpcperfstats/site/frontend/src/hooks/`, `src/views/`, `app/machine/**`, `src/utils/machine-route-params.ts`, `scripts/audit-wire-drift.mts` | `frontend-stack-wiring-contract.mdc` |
| `hpcperfstats/site/openapi/`, `orval.config.ts`, `src/api/` | `openapi-orval-sync.mdc`, `openapi-spa-wire-validation-contract.mdc`, `frontend-stack-wiring-contract.mdc` |
| `hpcperfstats/site/lib/machine/api.py`, `openapi_schema.py`, `openapi_serializers.py` | `openapi-orval-sync.mdc`, `openapi-spa-wire-validation-contract.mdc`, `api-breaking-change-contract.mdc` |
| `hpcperfstats/site/lib/machine/tests/test_*openapi_wire_contract*.py` | `openapi-spa-wire-validation-contract.mdc` |
| `hpcperfstats/site/frontend/src/utils/variableMetadata*.ts`, `generate-variable-metadata-monitor-events.py`, `docs/reference/monitor-variables-consumer-map.md`, `scripts/docs/gen_monitor_variables_consumer_map.py` | `variable-metadata-cross-source-sync.mdc`, `variable-metadata-monitor-contract.mdc` |
| Job Detail, Extended Search, metadata | `search-metric-artifact-sync.mdc`, `variable-metadata-cross-source-sync.mdc`, `variable-metadata-monitor-contract.mdc`, `researcher-job-detail-doc-sync.mdc`, `job-detail-analysis-tab-consistency.mdc`, `gpu-host-data-source-priority.mdc` |
| Plots / Bokeh embed | `job-plot-artifacts-caching.mdc`, `host-data-read-boundary.mdc`, `bokeh-layout-surface-split.mdc`, `no-scientific-notation-web.mdc`, `job-detail-bokeh-plot-help.mdc` |
| `bokeh_job_detail_help_marker.py`, `job_detail_bokeh_plot_descriptions.py`, `summary_metric_descriptions.py`, `summaryplot.py`, `roofline.py`, `job_detail_artifacts.py`, `job_plot_artifacts.py`, Job Detail Bokeh help / Summary metric prose | `job-detail-bokeh-plot-help.mdc`, `job-plot-artifacts-caching.mdc`, `variable-metadata-cross-source-sync.mdc` |
| `@bokeh/bokehjs` / `bokeh==` pins, `test_bokeh*.py`, Bokeh fixture regen | `bokeh-version-and-vendor-patch-upgrade.mdc`, `no-cdn-in-production.mdc` |
| Frontend fonts / CSP middleware / SPA asset URLs | `no-cdn-in-production.mdc` |
| Frontend jest-axe / Playwright axe (`axe-test-utils`, page shell tests) | `frontend-a11y-regression.mdc` |
| Web-facing pages | `web-pages-e2e-test-maintenance.mdc`, `web-pages-full-e2e-completion-gate.mdc` |
| `tests/site_smoke/**` (deployed-site smoke harness, `page_map.json`), `hpcperfstats/tests/test_site_smoke_page_map.py`, `hpcperfstats/tests/test_site_smoke_frontend_contract.py` | `web-pages-e2e-test-maintenance.mdc` (new SPA view or route needs a `page_map.json` entry and a registered smoke check) |
| `hpcperfstats/site/frontend/app/pub/**`, `hpcperfstats/site/frontend/scripts/generate-robots-txt.mjs`, `services-conf/nginx-static-files.conf`, `services-conf/nginx-edge-security-headers.inc`, `test_web_pages_e2e.py`, `test_web_pages_browser_e2e.py`, `hpcperfstats/tests/public_robots_js_registry.py`, `hpcperfstats/tests/test_public_robots_js_registry.py` | `pub-surface-and-robots-sync.mdc` |

### Deploy, compose, nginx, docs

| Trigger paths | Read these rules |
|---------------|------------------|
| `docker-compose*.yaml`, `tests/run_*_workflow.sh`, `tests/podman_*.sh`, `tests/compose_test_cmd.sh`, `scripts/lib/podman_runtime.sh` | `podman-runtime.mdc`, `compose-required-for-data-services-changes.mdc`, `docker-compose-non-unit-testing.mdc`, `full-test-with-db-valkey.mdc`, `no-production-env-for-ini-config.mdc` |
| `docker-compose.yaml`, `docker-compose.defaults.yaml` and `docker-compose.pg15-primary.yaml` `db` / `db_pg18`, `services-conf/db.Dockerfile`, `services-conf/db-pg15-legacy.Dockerfile`, `services-conf/db-docker-*.sh`, `scripts/pg18_host_data_chunk_copy.py`, `scripts/pg18_relational_copy.sh`, `scripts/pg18_write_primary_marker.sh`, `docs/how-to/operate/migrate-to-postgresql-18.md`, `hpcperfstats/tests/test_dockerfile_db_postgres.py`, `hpcperfstats/tests/test_pg18_chunk_copy.py`, `hpcperfstats/tests/test_pg18_cutover_compose.py`, `hpcperfstats/tests/test_db_entrypoint_guards.py`, `hpcperfstats/tests/test_pg18_write_primary_marker.py` | `postgres-custom-image-and-migrate-contract.mdc`, `postgres-docker-shared-memory.mdc`, `readme-installation-sync.mdc` |
| `docker-compose.yaml` `rabbitmq` service, `services-conf/rabbitmq_vm_memory.conf`, `services-conf/rabbitmq_*.conf`, `docs/how-to/operate/recover-rabbitmq.md` | `rabbitmq-memory-cgroup-contract.mdc`, `readme-installation-sync.mdc` |
| `docker-compose.yaml`, `docker-compose.yaml.example`, `docker-compose.defaults.yaml` | `docker-compose-settings-example-sync.mdc`, `readme-installation-sync.mdc`, `minimal-compose-install-footprint.mdc` |
| `.dockerignore`, `services-conf/pipeline_web.Dockerfile`, `hpcperfstats/tests/test_dockerignore_test_artifacts.py` | `dockerignore-test-artifacts-sync.mdc`, `frontend-prod-test-build-boundary.mdc` (when frontend test/prod build boundary changes), `python-image-interpreter-contract.mdc` |
| `services-conf/pipeline_web.Dockerfile`, `services-conf/supervisord.conf` (Python ABI / pipeline interpreter) | `python-image-interpreter-contract.mdc`, `immutable-image-ini-policy.mdc`, `process-title-and-pool-labels.mdc` |
| `hpcperfstats/tests/test_dockerfile_jemalloc_cpython.py`, `hpcperfstats/tests/test_dockerfile_python_deps_cache.py`, `hpcperfstats/tests/test_dockerfile_mkl_source_stack.py` | `python-image-interpreter-contract.mdc`, `dockerignore-test-artifacts-sync.mdc` |
| `services-conf/syslog-ng.conf`, `services-conf/supervisord.conf`, `services-conf/supervisor_startup.sh`, `hpcperfstats/render_syslog_ng_generated.py`, `hpcperfstats/seal_syslog_daily.py`, `[SYSLOG]` / cluster-syslog docs (`docs/reference/compose-services.md`) | `syslog-cluster-ingest.mdc`, `readme-installation-sync.mdc` |
| `hpcperfstats/site/frontend/package.json`, `next.config.ts`, `tsconfig*.json`, `scripts/copy-next-export.mjs`, `frontend/test/**`, `app/bokeh-playwright-smoke/**`, `scripts/rebuild_frontend.sh` | `frontend-prod-test-build-boundary.mdc`, `frontend-static-prod-serve-only.mdc` |
| `hpcperfstats/site/hpcperfstats_site/static/frontend/**`, `services-conf/proxy_entrypoint.sh`, `services-conf/nginx-static-files.conf`, `services-conf/nginx*.conf`, `services-conf/django_startup.sh`, `hpcperfstats/site/lib/compress_static_sidecars.py`, `hpcperfstats/site/lib/staticfiles_ram_publish.py` (when static serve / CSP handoff) | `frontend-static-prod-serve-only.mdc`, `nginx-static-url-prefix.mdc` |
| `services-conf/nginx*`, `services-conf/proxy.Dockerfile` | `nginx-static-url-prefix.mdc`, `nginx-django-route-allowlist-sync.mdc` |
| `hpcperfstats/site/hpcperfstats_site/urls.py`, `api_urls.py` (root or `api/` route add/remove; nginx allowlist + GET-only method gate) | `nginx-django-route-allowlist-sync.mdc` |
| `services-conf/resolve_proxy_ssl_certs_dir.py`, `docker-compose.yaml.example` (TLS settings mount) | `no-production-env-for-ini-config.mdc`, `immutable-image-ini-policy.mdc`, `docker-compose-settings-example-sync.mdc` |
| `HPCPerfStats/README.md` or workspace-root `README.md` only (not other `README.md` paths); `docs/how-to/operate/*.md`, `docs/reference/release-notes.md`, `docs/tutorials/install-hpcperfstats.md`, `docs/reference/compose-services.md` | `readme-installation-sync.mdc`, `compose-operator-terminal-commands.mdc`, `minimal-compose-install-footprint.mdc`, `no-production-env-for-ini-config.mdc` |
| `docs/how-to/develop/run-tests.md`, `docs/reference/test-layout.md`, `docs/how-to/develop/run-sync-timedb-benchmarks.md`, `docs/how-to/develop/diagnose-update-metrics.md`, test runners | `testing-doc-sync.mdc`, `compose-operator-terminal-commands.mdc` |
| Evergreen docs: `README.md`, `docs/index.md`, `docs/{tutorials,how-to,reference,explanation}/**`, `monitor/docs/{how-to,explanation,reference}/**`; `hpcperfstats/tests/test_core_docs_drift_guard.py` | `docs-current-state-only.mdc` (current behaviour only; no changelog / old-version text; ASCII plus degree, micro, accented proper names; records under `docs/{history,measurements,plans}/` exempt) |
| `README.md`, `docs/**/*.md` (every quadrant and record directory, incl. `docs/index.md`, `docs/history/**`), package READMEs (`hpcperfstats/**/README.md`, `hpcperfstats-tools/README.md`, `cursor-hooks/README.md`, `tests/**/README.md`) | `docs-structure-and-style.mdc` (placement, records vs evergreen, templates, generator-not-output, every pin moves with a doc). Monitor docs (`monitor/README.md`, `monitor/docs/**`, `monitor/tests/**/README.md`, `monitor/measurement/**`) follow the monitor-tree copy `monitor-docs-structure-and-style.mdc` instead |
| `docs/reference/pipeline-configuration.md`, `docs/explanation/pipeline-concurrency.md`, `conf_parser.py`, `hpcperfstats.ini.example`, `services-conf/django_startup.sh`, `services-conf/supervisord.conf`, `settings.py`, `docker-compose.defaults.yaml`, `docker-compose.yaml.example` | `deploy-concurrency-doc-sync.mdc` |
| `docs/explanation/architecture.md`, `docs/reference/compose-services.md`, `docker-compose.defaults.yaml`, `docker-compose.yaml.example`, `docker-compose.pg15-primary.yaml`, `services-conf/*.Dockerfile`, `services-conf/supervisord.conf`, `pyproject.toml`, `hpcperfstats/site/frontend/package.json` | `design-document-sync.mdc` |
| `docs/tutorials/explore-jobs-in-the-web-ui.md`, `docs/reference/web-ui-metrics.md`, SPA views `JobDetail`/`JobList`/`Search`/`HostDetail`/`TypeDetail`, `JobListHeaderFilters`/`LayoutPub`/`NavLink`, `extended-search-*.ts`, `site/lib/machine/job_list_*.py`, `job_detail_artifacts.py`, `job_plot_artifacts.py` | `researcher-job-detail-doc-sync.mdc` |
| `cursor-hooks/*`, `hpcperfstats/tests/test_cursor_hooks.py` | `testing-best-practices.mdc` |

### Cursor rules (domain rule authoring)

| Trigger paths | Read these rules |
|---------------|------------------|
| `hpcperfstats/cursor-rules/*.mdc` | `agent-discipline-core.mdc`, `implementation-review-workflow.mdc` |
| `hpcperfstats/**/lib/**`, `.gitignore` (when editing `lib/` negation lines) | `package-lib-colocation.mdc` |
| `.unlazy/**`, `.unlazy-retired/**` (unlazy scope ledgers; also when creating, closing or cleaning up a scope) | `unlazy-scope-lifecycle.mdc` |

### Plans (only when authoring or implementing a plan)

| Trigger | Read |
|---------|------|
| User asks for a plan / Cursor Plan / `.cursor/plans/` | `plan-creation-contract.mdc`, `plan-live-disk-sync.mdc`, `plan-template-enforcement.mdc`, `compose-operator-terminal-commands.mdc`, `deploy-ini-with-code-no-phase-zero.mdc`, `operator-command-lessons-learned.mdc`, `docs/plans/PLAN_TEMPLATE.md` — write live plans to **`<workspace_root>/.cursor/plans/*.plan.md`**, not `docs/plans/`; **disk before Plan UI**; plan close requires **`code-cleanup`** (awesome-code-cleanup skill on the diff), then **`git-hooks-pre-close`** (all commit + push hooks green), then **`post-implementation-review`** |
| `hpcperfstats.ini.example`, `docs/DEPLOY*.md` (INI redeploy guidance) | `deploy-ini-with-code-no-phase-zero.mdc`, `immutable-image-ini-policy.mdc`, `hpcperfstats-ini-format.mdc` |
| Pre-code planning | `implementation-review-workflow.mdc` |
| Plan or change blocked — operator must run terminal commands for facts | `compose-operator-terminal-commands.mdc`, `operator-command-lessons-learned.mdc` (when pastes fail) |

**Hooks (same close discipline as implementation):** `CreatePlan` counts as closeable work. **`preToolUse`** denies **`CreatePlan`** until plan-authoring rules + `PLAN_TEMPLATE.md` are Read; blocks other tools after `CreatePlan` until disk write. **`stop`** (`check-close-gate.py`) **unconditionally** blocks turn end when `CreatePlan` ran without a same-turn Write/StrReplace to `.cursor/plans/*.plan.md`; also enforces chat close headings, **PLAN_TEMPLATE** + **operator-discovery command shape** in the live disk plan file, and Read proof for listed rules. **`postToolUse`** (`check-create-plan-disk-sync.py`, `check-edit-triggered-rules.py`) warns mid-turn when disk write or required reads are missing.

## Implementation habits (short)

- **Test-first** for behavior changes: `test-first-discipline.mdc`, `testing-best-practices.mdc`
- **Surgical bug-fixes:** zero-expansion repair of the root-cause block (compress, do not append nested conditionals; no unrelated adjacent cleanup) — Read `surgical-bug-fix-mandate.mdc` and `refactor-dedup-priorities.mdc` before the first product-code patch
- **Never remove utility as a fix** - no disable guard, fallback switch, feature-off default, mutual exclusion, deleted flag/test: fix the root cause, or ask with AskUserQuestion first: `no-silent-utility-removal.mdc`
- **3+ duplicate logic** → shared helper: `duplicate-threshold-helper-mandate.mdc` (how: `refactor-dedup-priorities.mdc`)
- **No dead code or stale comments** — delete what your change orphans; no alias wrappers, value-copying comments or planning IDs: `no-dead-code-or-stale-comments.mdc`
- **Code cleanup pass** on every non-trivial change — run the `awesome-code-cleanup` skill over the diff before git hooks / senior review (pre-close checklist #9, `plan-completion-gate.mdc` close-sequence step 1)
- **Multi-layer features** → wire all layers: `end-to-end-feature-wiring-contract.mdc`
- **Container workflows:** use the committed Podman runners; keep test/dev projects isolated with `/data` layout per `podman-runtime.mdc` (production project `hpcperfstats` is exempt from `/data/user/$USER`)
- **Operator terminal commands** (plans, blocked diagnostics): `compose-operator-terminal-commands.mdc` — INI paths first, filtered service-specific logs, one block per Compose service; on failure update rules per `operator-command-lessons-learned.mdc`

## Creating or changing domain rules (mandatory)

When you **add** a new `hpcperfstats/cursor-rules/*.mdc` or materially change triggers for an existing rule:

1. Default **`alwaysApply: false`** — do not add new always-on rules without removing another (see `RULES_README.md`).
2. Add **`globs:`** when trigger paths are stable file patterns.
3. Add an **Activation** note at the top (see existing demoted rules).
4. **Dual registration (same task, non-optional)** — every new or re-triggered domain rule must appear in **both**:
   - **this file** — task router table above (`Trigger paths` → `Read these rules`);
   - **`cursor-hooks/hook_task_router.py`** — matching `ROUTER_ENTRIES` path patterns (close-gate auto-detect + Read-before-edit hooks).
   A rule missing from either file is **orphaned**; hooks will not dispatch it correctly.
5. **Workspace hooks.json copy (same task, non-optional)** — after dual registration (and after any edit to `HPCPerfStats/cursor-hooks/hooks.json`), copy the checked-in config into the workspace so Cursor loads it (Cursor refuses a symlinked project `hooks.json`):

   ```bash
   cp HPCPerfStats/cursor-hooks/hooks.json .cursor/hooks.json
   ```

   Run from the Cursor **workspace root**. Do **not** `ln -sf` `.cursor/hooks.json`.
6. Update **`RULES_README.md`** when policy changes (always-on count, hook behavior, router conventions).
7. Plan authoring only: also update **`plan-creation-contract.mdc`** step 5 when the pattern is recurring.

The Cursor hook `check-new-rule-router.py` injects a reminder if a new `.mdc` is written without a reference in this file; keep **`hook_task_router.py`** in sync manually (see step 4), then **`cp`** `hooks.json` (step 5).

## Full rule catalog

All `*.mdc` files live in `hpcperfstats/cursor-rules/` (symlinked from `.cursor/rules/`). Index by filename; use the router above to know **when** to Read them.

## Overlap

- **`plan-completion-gate.mdc`** — close sequence detail
- **`plan-template-enforcement.mdc`** — plan-only reminder (not always-on)
- Demoted rules remain **mandatory when triggered**; demotion is not deprioritization
