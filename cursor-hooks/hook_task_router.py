"""Path -> domain-rule mapping for Cursor hooks (keep in sync with agent-discipline-core.mdc)."""

from __future__ import annotations

import fnmatch
from collections.abc import Iterable
from pathlib import Path
from typing import TypedDict


class _RouterEntryRequired(TypedDict):
  id: str
  patterns: list[str]
  rules: list[str]


class RouterEntry(_RouterEntryRequired, total=False):
  """Optional keys without ``NotRequired`` (stdlib hooks use system Python 3.9).

  ``docs`` lists checkout-relative non-rule files (e.g. a state-machine doc) that
  must be Read before editing a matching path, enforced like ``rules``.
  """

  exact_paths: list[str]
  docs: list[str]


# Mirror agent-discipline-core.mdc task router. Update both in the same task when triggers change.
HPCPERFSTATS_ROUTER_ENTRIES: list[RouterEntry] = [
  {
    "id": "sync_timedb_core",
    "patterns": [
      "hpcperfstats/dbload/sync_timedb.py",
      "hpcperfstats/dbload/sync_timedb_archive.py",
      "hpcperfstats/dbload/lib/**",
      "hpcperfstats/dbload/lib/sync_timedb_*.py",
      "hpcperfstats/dbload/lib/multiprocessing_pool_health.py",
    ],
    "rules": [
      "sync-timedb-persistence-contract.mdc",
      "sync-timedb-archive-janitor-contract.mdc",
      "sync-timedb-db-before-archive-contract.mdc",
      "sync-timedb-lock-and-archive-contract.mdc",
      "sync-timedb-post-chunk-archive-hygiene.mdc",
      "sync-timedb-change-regression-gate.mdc",
      "sync-timedb-hot-path-janitor-lock-priority.mdc",
      "sync-timedb-queue-orchestrator-contract.mdc",
      "sync-timedb-no-timers.mdc",
      "runtime-resource-and-metrics-safety.mdc",
      "process-title-and-pool-labels.mdc",
      "bugfix-and-perf-change-playbook.mdc",
      "test-first-discipline.mdc",
    ],
  },
  {
    "id": "sync_timedb_queue_orchestrator",
    "patterns": [
      "hpcperfstats/dbload/lib/sync_timedb_queue_orchestrator.py",
      "hpcperfstats/dbload/lib/sync_timedb_archive_dir_lock.py",
      "hpcperfstats/dbload/lib/sync_timedb_job_queue.py",
      "hpcperfstats/dbload/lib/sync_timedb_job_reconstruct.py",
      "hpcperfstats/dbload/lib/sync_timedb_job_discover.py",
      "hpcperfstats/tests/test_sync_timedb_queue_orchestrator.py",
      "hpcperfstats/tests/test_sync_timedb_architecture_contract.py",
    ],
    "rules": [
      "sync-timedb-queue-orchestrator-contract.mdc",
      "sync-timedb-change-regression-gate.mdc",
      "test-first-discipline.mdc",
      "python-docstring-and-typing-contract.mdc",
    ],
  },
  {
    "id": "sync_timedb_state_machine",
    "patterns": [
      "hpcperfstats/dbload/sync_timedb.py",
      "hpcperfstats/dbload/sync_timedb_archive.py",
      "hpcperfstats/dbload/lib/sync_timedb_*.py",
      "hpcperfstats/dbload/lib/zstd_cli.py",
      "scripts/sync_timedb_state_inventory.py",
      "docs/reference/sync-timedb-state-machine.md",
      "hpcperfstats/tests/test_sync_timedb_state_doc_registry.py",
      "hpcperfstats/tests/test_sync_timedb_negative_states.py",
      "hpcperfstats/tests/test_sync_timedb_sealed_member_map.py",
    ],
    "rules": ["sync-timedb-state-machine-contract.mdc"],
    "docs": ["docs/reference/sync-timedb-state-machine.md"],
  },
  {
    "id": "listend_live_db_ingest",
    "patterns": [
      "hpcperfstats/listend.py",
      "hpcperfstats/dbload/lib/listend_db_ingest.py",
      "hpcperfstats/dbload/lib/sync_timedb_sample_ingest.py",
      "hpcperfstats/dbload/lib/sync_timedb_ingest_write_stage.py",
      "hpcperfstats/dbload/lib/sync_timedb_file_complete_ingest_mark.py",
      "hpcperfstats/tests/test_listend_db_ingest.py",
      "hpcperfstats/tests/test_sync_timedb_sample_ingest.py",
    ],
    "rules": [
      "listend-live-db-ingest-contract.mdc",
      "process-title-and-pool-labels.mdc",
      "runtime-resource-and-metrics-safety.mdc",
      "sync-timedb-db-before-archive-contract.mdc",
    ],
  },
  {
    "id": "raw_segment_rotation_freshness",
    "patterns": [
      "hpcperfstats/listend.py",
      "hpcperfstats/lib/ingest_rotation.py",
      "hpcperfstats/dbload/lib/ingest_coverage.py",
      "hpcperfstats/dbload/ingest_coverage_sweeper.py",
      "hpcperfstats/site/lib/machine/admin_monitor_ingest_coverage*.py",
      "hpcperfstats/dbload/lib/sync_timedb_archive_helpers.py",
    ],
    "rules": ["raw-segment-rotation-freshness-contract.mdc"],
  },
  {
    "id": "shared_node_affinity_consumer",
    "patterns": [
      "hpcperfstats/dbload/lib/monitor_mark_side_ingest.py",
      "hpcperfstats/dbload/lib/listend_db_ingest.py",
      "hpcperfstats/dbload/lib/sync_timedb_parsing.py",
      "hpcperfstats/dbload/sync_timedb.py",
      "hpcperfstats/site/lib/machine/migrations/0036_job_affinity.py",
      "hpcperfstats/cursor-rules/shared-node-affinity-consumer-contract.mdc",
    ],
    "rules": [
      "shared-node-affinity-consumer-contract.mdc",
    ],
  },
  {
    "id": "sync_timedb_regression_gate",
    "patterns": [
      "hpcperfstats/tests/test_sync_timedb*.py",
      "tests/run_sync_timedb_regression_battery.sh",
    ],
    "rules": [
      "sync-timedb-change-regression-gate.mdc",
      "test-first-discipline.mdc",
    ],
  },
  {
    "id": "sync_timedb_parsing_collapse",
    "patterns": [
      "hpcperfstats/dbload/lib/sync_timedb_parsing.py",
      "hpcperfstats/tests/test_sync_timedb.py",
      # Keep-dev type sets (D34): canonical sets, Codon mirror, the other
      # consumers of the sets, and the parity test.
      "hpcperfstats/dbload/lib/monitor_naming/canonical.py",
      "hpcperfstats/dbload/codon/feed_collapse.py",
      "hpcperfstats/dbload/lib/monitor_mark_side_ingest.py",
      "hpcperfstats/dbload/lib/host_data_percore_collapse.py",
      "hpcperfstats/site/lib/machine/management/commands/collapse_percore_host_data.py",
      "hpcperfstats/tests/test_keep_dev_type_set_parity.py",
    ],
    "rules": [
      "sync-timedb-parsing-collapse-vectorization.mdc",
    ],
  },
  {
    "id": "codon_python_parity",
    "patterns": [
      "hpcperfstats/dbload/codon/**",
      "hpcperfstats/analysis/metrics/codon/**",
      "hpcperfstats/dbload/lib/sync_timedb_parsing.py",
      "hpcperfstats/dbload/lib/sync_timedb_parsing_legacy.py",
      "hpcperfstats/dbload/lib/sync_timedb_codon_bridge.py",
      "hpcperfstats/dbload/lib/sync_timedb_sample_ingest.py",
      "hpcperfstats/dbload/lib/codon_process_worker.py",
      "hpcperfstats/tests/codon_file_session_fake.py",
      "hpcperfstats/dbload/lib/monitor_mark_side_ingest.py",
      "hpcperfstats/dbload/lib/monitor_naming/legacy.py",
      "hpcperfstats/dbload/lib/monitor_naming/canonical.py",
      "hpcperfstats/analysis/metrics/lib/columnar/segments.py",
      "hpcperfstats/analysis/metrics/lib/columnar/k0_decode.py",
      "hpcperfstats/analysis/metrics/lib/columnar/kernels.py",
      "hpcperfstats/analysis/metrics/lib/columnar/codon_bridge.py",
      "hpcperfstats/tests/test_codon_parity_registry.py",
      "hpcperfstats/tests/test_codon_canonical_parity.py",
    ],
    "rules": [
      "codon-python-parity-contract.mdc",
    ],
  },
  {
    "id": "host_data_value_sentinel",
    "patterns": [
      "hpcperfstats/lib/monitor_sentinel.py",
      "hpcperfstats/dbload/lib/sync_timedb_parsing.py",
      "hpcperfstats/dbload/codon/feed_collapse.py",
      "hpcperfstats/dbload/codon/feed_collapse_capi.py",
      "hpcperfstats/dbload/codon/pyext_ft_init.c",
      "hpcperfstats/dbload/lib/monitor_mark_side_ingest.py",
      "hpcperfstats/dbload/lib/ingest_coverage.py",
      "hpcperfstats/dbload/lib/host_data_jstamp_delta_repair.py",
      "hpcperfstats/analysis/metrics/lib/columnar/jobframe.py",
      "hpcperfstats/analysis/metrics/lib/sentinel_*.py",
      "hpcperfstats/analysis/metrics/lib/metrics.py",
      "hpcperfstats/site/lib/machine/admin_monitor_telemetry_health.py",
      "hpcperfstats/tests/test_host_data_value_reader_sentinel_gate.py",
      "hpcperfstats/tests/test_sentinel_parse_delta.py",
    ],
    "rules": [
      "host-data-value-sentinel-contract.mdc",
    ],
  },
  {
    "id": "codon_sync_timedb_parse",
    "patterns": [
      "hpcperfstats/dbload/lib/sync_timedb_codon_bridge.py",
      "hpcperfstats/dbload/lib/sync_timedb_parsing.py",
      "hpcperfstats/dbload/codon/**",
      "tests/experiments/codon/**",
      "hpcperfstats/tests/test_codon_*.py",
      "hpcperfstats/tests/test_sync_timedb_codon_bridge.py",
    ],
    "rules": [
      "codon-sync-timedb-parse-contract.mdc",
      "sync-timedb-parsing-collapse-vectorization.mdc",
      "python-image-interpreter-contract.mdc",
    ],
  },
  {
    "id": "sync_timedb_startup",
    "patterns": [
      "hpcperfstats/dbload/lib/sync_timedb_startup_*.py",
    ],
    "rules": [
      "sync-timedb-canonical-startup-archive-scan.mdc",
    ],
  },
  {
    "id": "sync_timedb_ingest_pool",
    "patterns": [
      "hpcperfstats/dbload/lib/sync_timedb_archive_members_coord.py",
      "hpcperfstats/dbload/lib/sync_timedb_archive_members_store.py",
      "hpcperfstats/dbload/lib/sync_timedb_archive_helpers.py",
      "hpcperfstats/dbload/lib/sync_timedb_populate_pool.py",
      "hpcperfstats/tests/test_sync_timedb_archive_members_store.py",
      "hpcperfstats/tests/test_sync_timedb_archive.py",
    ],
    "rules": [
      "sync-timedb-ingest-pool-io-coordination.mdc",
      "sync-timedb-hot-path-janitor-lock-priority.mdc",
      "sync-timedb-anti-log-spam.mdc",
    ],
  },
  {
    "id": "update_metrics_columnar_codon",
    "patterns": [
      "hpcperfstats/analysis/metrics/lib/columnar/**",
      "hpcperfstats/analysis/metrics/codon/**",
      "hpcperfstats/analysis/metrics/lib/metrics.py",
      "hpcperfstats/analysis/metrics/lib/gen/jid_table.py",
      "hpcperfstats/analysis/metrics/lib/plot/**",
      "hpcperfstats/analysis/metrics/tests/test_columnar_*.py",
      "hpcperfstats/analysis/metrics/tests/test_codon_kernels.py",
      "hpcperfstats/analysis/metrics/tests/test_bokeh_from_arrays.py",
      "hpcperfstats/site/lib/machine/job_detail_artifacts.py",
      "hpcperfstats/site/lib/machine/job_plot_artifacts.py",
      "scripts/metrics_golden_corpus.py",
      "scripts/metrics_codon_scaling_report.py",
      "scripts/metrics_columnar_ab_report.py",
    ],
    "rules": [
      "update-metrics-columnar-codon-contract.mdc",
      "python-image-interpreter-contract.mdc",
    ],
  },
  {
    "id": "metrics_batch",
    "patterns": [
      "hpcperfstats/analysis/metrics/*",
      "hpcperfstats/analysis/metrics/lib/**",
    ],
    "rules": [
      "runtime-resource-and-metrics-safety.mdc",
      "pipeline-metrics-e2e-maintenance.mdc",
      "update-metrics-job-listing-new-data-type.mdc",
      "update-metrics-batch-resilience.mdc",
      "monitor-analysis-architecture-sync.mdc",
      "gpu-host-data-source-priority.mdc",
    ],
  },
  {
    "id": "gpu_host_data_source",
    "patterns": [
      "hpcperfstats/analysis/metrics/lib/gpu_job_detail_summary.py",
      "hpcperfstats/analysis/metrics/lib/metrics.py",
      "hpcperfstats/site/lib/machine/job_detail_artifacts.py",
      "hpcperfstats/site/lib/machine/api.py",
      "hpcperfstats/site/frontend/src/views/JobDetail.tsx",
      "hpcperfstats/cursor-rules/gpu-host-data-source-priority.mdc",
    ],
    "rules": [
      "gpu-host-data-source-priority.mdc",
      "monitor-analysis-architecture-sync.mdc",
    ],
  },
  {
    "id": "monitor_analysis_naming",
    "patterns": [
      "hpcperfstats/dbload/lib/monitor_naming/**",
      "docs/reference/monitor-naming-tables.md",
      "docs/explanation/monitor-naming-scheme.md",
      "scripts/docs/gen_monitor_naming_tables.py",
    ],
    "rules": [
      "monitor-analysis-architecture-sync.mdc",
    ],
  },
  {
    "id": "django_api",
    "patterns": [
      "hpcperfstats/site/lib/machine/api.py",
      "hpcperfstats/site/lib/machine/job_list_filter_summary.py",
      "hpcperfstats/site/lib/machine/serializers*",
      "hpcperfstats/site/lib/machine/models*",
    ],
    "rules": [
      "django-python-cursor-rules.mdc",
      "end-to-end-feature-wiring-contract.mdc",
      "design-focused-spa-ux.mdc",
    ],
  },
  {
    "id": "api_routes",
    "patterns": [
      "hpcperfstats/site/hpcperfstats_site/urls.py",
      "hpcperfstats/site/hpcperfstats_site/api_urls.py",
      "hpcperfstats/tests/urlconf_route_catalog.py",
      "hpcperfstats/tests/test_endpoint_route_snapshot.py",
      "tests/pipeline_e2e/test_all_endpoints_browser.py",
    ],
    "rules": [
      "api-breaking-change-contract.mdc",
      "pipeline-endpoint-matrix-drift-guard.mdc",
      "nginx-django-route-allowlist-sync.mdc",
    ],
  },
  {
    "id": "migrations",
    "patterns": [
      "hpcperfstats/site/lib/machine/migrations/*",
      "hpcperfstats/site/*/migrations/*",
    ],
    "rules": [
      "django-migration-numbering.mdc",
      "startup-migration-bounded-work.mdc",
      "migration-fail-closed-gates.mdc",
    ],
  },
  {
    "id": "migration_compression_schedule",
    "patterns": [
      "hpcperfstats/site/lib/machine/compression_schedule.py",
    ],
    "rules": [
      "migration-fail-closed-gates.mdc",
    ],
  },
  {
    "id": "django_startup",
    "patterns": [
      "services-conf/django_startup.sh",
    ],
    "rules": [
      "startup-migration-bounded-work.mdc",
      "readme-installation-sync.mdc",
    ],
  },
  {
    "id": "ini_compose_config",
    "patterns": [
      "hpcperfstats.ini*",
      "hpcperfstats/hpcperfstats.ini*",
      "docker-compose*.yaml",
      "services-conf/resolve_proxy_ssl_certs_dir.py",
    ],
    "rules": [
      "immutable-image-ini-policy.mdc",
      "hpcperfstats-ini-format.mdc",
      "no-production-env-for-ini-config.mdc",
    ],
  },
  {
    "id": "frontend_prod_test_build",
    "patterns": [
      "hpcperfstats/site/frontend/package.json",
      "hpcperfstats/site/frontend/next.config.ts",
      "hpcperfstats/site/frontend/tsconfig*.json",
      "hpcperfstats/site/frontend/scripts/copy-next-export.mjs",
      "hpcperfstats/site/frontend/test/*",
      "hpcperfstats/site/frontend/app/bokeh-playwright-smoke/*",
      "scripts/rebuild_frontend.sh",
    ],
    "exact_paths": [
      "services-conf/pipeline_web.Dockerfile",
      ".dockerignore",
    ],
    "rules": [
      "frontend-prod-test-build-boundary.mdc",
      "frontend-static-prod-serve-only.mdc",
      "dockerignore-test-artifacts-sync.mdc",
      "python-image-interpreter-contract.mdc",
    ],
  },
  {
    "id": "python_image_interpreter",
    "patterns": [
      "services-conf/supervisord.conf",
      "hpcperfstats/tests/test_dockerfile_jemalloc_cpython.py",
      "hpcperfstats/tests/test_dockerfile_python_deps_cache.py",
      "hpcperfstats/tests/test_dockerfile_mkl_source_stack.py",
    ],
    "exact_paths": [
      "services-conf/pipeline_web.Dockerfile",
    ],
    "rules": [
      "python-image-interpreter-contract.mdc",
      "immutable-image-ini-policy.mdc",
      "process-title-and-pool-labels.mdc",
    ],
  },
  {
    "id": "syslog_cluster_ingest",
    "patterns": [
      "services-conf/syslog-ng.conf",
      "services-conf/supervisord.conf",
      "services-conf/supervisor_startup.sh",
      "hpcperfstats/render_syslog_ng_generated.py",
      "hpcperfstats/seal_syslog_daily.py",
      "hpcperfstats.ini.example",
      "docs/reference/compose-services.md",
    ],
    "exact_paths": [
      "README.md",
      "HPCPerfStats/README.md",
    ],
    "rules": [
      "syslog-cluster-ingest.mdc",
      "readme-installation-sync.mdc",
    ],
  },
  {
    "id": "frontend_static_prod_serve",
    "patterns": [
      "hpcperfstats/site/hpcperfstats_site/static/frontend/*",
      "hpcperfstats/site/lib/compress_static_sidecars.py",
      "hpcperfstats/site/lib/staticfiles_ram_publish.py",
      "services-conf/django_startup.sh",
      "services-conf/proxy_entrypoint.sh",
      "services-conf/nginx-static-files.conf",
      "services-conf/nginx*.conf",
    ],
    "rules": [
      "frontend-static-prod-serve-only.mdc",
      "nginx-static-url-prefix.mdc",
    ],
  },
  {
    "id": "frontend",
    "patterns": [
      "hpcperfstats/site/frontend/*",
    ],
    "rules": [
      "react-next-ts-cursor-rule.mdc",
      "shadcn-ui-frontend.mdc",
      "testing-best-practices.mdc",
      "frontend-stack-wiring-contract.mdc",
      "interactive-ready-controls.mdc",
      "design-focused-spa-ux.mdc",
      "job-detail-analysis-tab-consistency.mdc",
      "no-cdn-in-production.mdc",
    ],
  },
  {
    "id": "no_cdn_production_assets",
    "patterns": [
      "hpcperfstats/site/frontend/*",
      "hpcperfstats/site/hpcperfstats_site/middleware.py",
      "hpcperfstats/cursor-rules/no-cdn*.mdc",
    ],
    "rules": [
      "no-cdn-in-production.mdc",
    ],
  },
  {
    "id": "variable_metadata",
    "patterns": [
      "hpcperfstats/site/frontend/src/utils/variableMetadata*.ts",
      "hpcperfstats/site/frontend/src/utils/variableMetadata*.js",
      "hpcperfstats/site/frontend/src/utils/generate-variable-metadata-monitor-events.py",
      "hpcperfstats/site/frontend/src/utils/jobMetricDisplayLabels.ts",
      "hpcperfstats/analysis/metrics/lib/plot/job_detail_bokeh_plot_descriptions.py",
      "hpcperfstats/analysis/metrics/lib/plot/summary_metric_descriptions.py",
      "docs/reference/monitor-variables-consumer-map.md",
      "scripts/docs/gen_monitor_variables_consumer_map.py",
    ],
    "rules": [
      "variable-metadata-cross-source-sync.mdc",
      "variable-metadata-monitor-contract.mdc",
      "search-metric-artifact-sync.mdc",
      "researcher-job-detail-doc-sync.mdc",
    ],
  },
  {
    "id": "openapi_orval",
    "patterns": [
      "hpcperfstats/site/openapi/*",
      "hpcperfstats/site/lib/machine/openapi_schema.py",
      "hpcperfstats/site/lib/machine/openapi_serializers.py",
      "hpcperfstats/site/lib/machine/tests/test_*openapi_wire_contract*.py",
      "hpcperfstats/site/frontend/orval.config.ts",
      "hpcperfstats/site/frontend/src/api/*",
    ],
    "rules": [
      "openapi-orval-sync.mdc",
      "openapi-spa-wire-validation-contract.mdc",
      "frontend-stack-wiring-contract.mdc",
      "api-breaking-change-contract.mdc",
    ],
  },
  {
    "id": "compose_workflows",
    "patterns": [
      "docker-compose*.yaml",
      "tests/run_*_workflow.sh",
      "tests/podman_*.sh",
      "tests/compose_test_cmd.sh",
      "scripts/lib/podman_runtime.sh",
    ],
    "rules": [
      "podman-runtime.mdc",
      "compose-required-for-data-services-changes.mdc",
      "docker-compose-non-unit-testing.mdc",
      "full-test-with-db-valkey.mdc",
      "no-production-env-for-ini-config.mdc",
    ],
  },
  {
    "id": "postgres_custom_image_migrate",
    "patterns": [
      "docker-compose.yaml",
      "docker-compose.defaults.yaml",
      "docker-compose.pg15-primary.yaml",
      "services-conf/db.Dockerfile",
      "services-conf/db-pg15-legacy.Dockerfile",
      "services-conf/db-docker-*.sh",
      "scripts/pg18_host_data_chunk_copy.py",
      "scripts/pg18_relational_copy.sh",
      "scripts/pg18_write_primary_marker.sh",
      "docs/how-to/operate/migrate-to-postgresql-18.md",
      "hpcperfstats/tests/test_dockerfile_db_postgres.py",
      "hpcperfstats/tests/test_pg18_chunk_copy.py",
      "hpcperfstats/tests/test_pg18_cutover_compose.py",
      "hpcperfstats/tests/test_db_entrypoint_guards.py",
      "hpcperfstats/tests/test_pg18_write_primary_marker.py",
    ],
    "rules": [
      "postgres-custom-image-and-migrate-contract.mdc",
      "postgres-docker-shared-memory.mdc",
      "readme-installation-sync.mdc",
    ],
  },
  {
    "id": "rabbitmq_memory_cgroup",
    "patterns": [
      "docker-compose.yaml",
      "services-conf/rabbitmq_vm_memory.conf",
      "services-conf/rabbitmq_*.conf",
      "docs/how-to/operate/recover-rabbitmq.md",
    ],
    "rules": [
      "rabbitmq-memory-cgroup-contract.mdc",
      "readme-installation-sync.mdc",
    ],
  },
  {
    "id": "docker_compose_settings_example",
    "patterns": [
      "docker-compose.yaml",
      "docker-compose.yaml.example",
      "docker-compose.defaults.yaml",
    ],
    "rules": [
      "docker-compose-settings-example-sync.mdc",
      "readme-installation-sync.mdc",
      "minimal-compose-install-footprint.mdc",
    ],
  },
  {
    "id": "dockerignore_test_artifacts",
    "patterns": [
      ".dockerignore",
      "services-conf/pipeline_web.Dockerfile",
      "hpcperfstats/tests/test_dockerignore_test_artifacts.py",
    ],
    "rules": [
      "dockerignore-test-artifacts-sync.mdc",
    ],
  },
  {
    "id": "web_pages_e2e",
    "patterns": [
      "hpcperfstats/site/lib/machine/tests/test_web_pages*.py",
      "hpcperfstats/site/lib/machine/tests/test_bokeh_job_list_embed_browser_e2e.py",
    ],
    "rules": [
      "web-pages-e2e-test-maintenance.mdc",
      "web-pages-full-e2e-completion-gate.mdc",
    ],
  },
  {
    "id": "site_smoke_page_map",
    "patterns": [
      "tests/site_smoke/**",
      "hpcperfstats/tests/test_site_smoke_page_map.py",
      "hpcperfstats/tests/test_site_smoke_frontend_contract.py",
    ],
    "rules": [
      "web-pages-e2e-test-maintenance.mdc",
    ],
  },
  {
    "id": "pub_surface_robots",
    "patterns": [
      "hpcperfstats/site/frontend/app/pub/**",
      "hpcperfstats/site/frontend/scripts/generate-robots-txt.mjs",
      "services-conf/nginx-static-files.conf",
      "services-conf/nginx-edge-security-headers.inc",
      "hpcperfstats/site/lib/machine/tests/test_web_pages_e2e.py",
      "hpcperfstats/site/lib/machine/tests/test_web_pages_browser_e2e.py",
      "hpcperfstats/tests/public_robots_js_registry.py",
      "hpcperfstats/tests/test_public_robots_js_registry.py",
    ],
    "rules": [
      "pub-surface-and-robots-sync.mdc",
    ],
  },
  {
    "id": "bokeh_version_upgrade",
    "patterns": [
      "hpcperfstats/site/frontend/package.json",
      "pyproject.toml",
      "hpcperfstats/site/lib/machine/tests/test_bokeh*.py",
    ],
    "rules": [
      "bokeh-version-and-vendor-patch-upgrade.mdc",
    ],
  },
  {
    "id": "frontend_a11y",
    "patterns": [
      "hpcperfstats/site/frontend/test/vitest/axe-test-utils.ts",
      "hpcperfstats/site/frontend/**/*.test.tsx",
      "tests/pipeline_e2e/test_a11y_axe_browser.py",
    ],
    "rules": [
      "frontend-a11y-regression.mdc",
    ],
  },
  {
    "id": "nginx",
    "patterns": [
      "services-conf/nginx*",
      "services-conf/proxy.Dockerfile",
    ],
    "rules": [
      "nginx-static-url-prefix.mdc",
      "nginx-django-route-allowlist-sync.mdc",
    ],
  },
  {
    "id": "readme_install",
    "patterns": [
      "HPCPerfStats/README.md",
      "docs/how-to/operate/*.md",
      "docs/reference/release-notes.md",
      "docs/tutorials/install-hpcperfstats.md",
      "docs/reference/compose-services.md",
    ],
    "exact_paths": [
      "README.md",
    ],
    "rules": [
      "readme-installation-sync.mdc",
      "compose-operator-terminal-commands.mdc",
      "minimal-compose-install-footprint.mdc",
      "no-production-env-for-ini-config.mdc",
    ],
  },
  {
    "id": "testing_docs",
    "patterns": [
      "docs/how-to/develop/run-tests.md",
      "docs/reference/test-layout.md",
      "docs/how-to/develop/run-sync-timedb-benchmarks.md",
      "docs/how-to/develop/diagnose-update-metrics.md",
    ],
    "rules": [
      "testing-doc-sync.mdc",
      "compose-operator-terminal-commands.mdc",
    ],
  },
  {
    "id": "plans",
    "patterns": [
      "docs/plans/*",
      ".cursor/plans/*",
    ],
    "rules": [
      "plan-creation-contract.mdc",
      "plan-live-disk-sync.mdc",
      "plan-template-enforcement.mdc",
      "compose-operator-terminal-commands.mdc",
      "deploy-ini-with-code-no-phase-zero.mdc",
      "operator-command-lessons-learned.mdc",
    ],
  },
  {
    "id": "compose_operator_rule",
    "patterns": [
      "hpcperfstats/cursor-rules/compose-operator-terminal-commands.mdc",
    ],
    "rules": [
      "operator-command-lessons-learned.mdc",
    ],
  },
  {
    "id": "deploy_ini_redeploy",
    "patterns": [
      "hpcperfstats.ini.example",
      "docs/reference/pipeline-configuration.md",
      "docs/explanation/pipeline-concurrency.md",
    ],
    "rules": [
      "deploy-ini-with-code-no-phase-zero.mdc",
      "immutable-image-ini-policy.mdc",
      "hpcperfstats-ini-format.mdc",
    ],
  },
  {
    "id": "core_docs_current_state",
    "patterns": [
      "HPCPerfStats/README.md",
      "docs/index.md",
      "docs/tutorials/*",
      "docs/how-to/*",
      "docs/reference/*",
      "docs/explanation/*",
      "monitor/docs/how-to/*",
      "monitor/docs/explanation/*",
      "monitor/docs/reference/*",
      "hpcperfstats/tests/test_core_docs_drift_guard.py",
    ],
    "exact_paths": [
      "README.md",
    ],
    "rules": [
      "docs-current-state-only.mdc",
    ],
  },
  {
    # Container docs tree. fnmatch `*` crosses `/`, so `docs/*.md` covers
    # every quadrant and record directory. README patterns stay off
    # `monitor/` paths: the monitor copy governs those.
    "id": "docs_structure_and_style",
    "patterns": [
      "HPCPerfStats/README.md",
      "docs/*.md",
      "hpcperfstats/*/README.md",
      "hpcperfstats-tools/README.md",
      "HPCPerfStats/hpcperfstats-tools/README.md",
      "cursor-hooks/README.md",
      "HPCPerfStats/cursor-hooks/README.md",
      "tests/*/README.md",
    ],
    "exact_paths": [
      "README.md",
    ],
    "rules": [
      "docs-structure-and-style.mdc",
    ],
  },
  {
    "id": "deploy_concurrency_doc",
    "patterns": [
      "docs/reference/pipeline-configuration.md",
      "docs/explanation/pipeline-concurrency.md",
      "hpcperfstats/dbload/lib/conf_parser.py",
      "hpcperfstats.ini.example",
      "services-conf/django_startup.sh",
      "services-conf/supervisord.conf",
      "hpcperfstats/site/hpcperfstats_site/settings.py",
      "docker-compose.defaults.yaml",
      "docker-compose.yaml.example",
    ],
    "rules": [
      "deploy-concurrency-doc-sync.mdc",
    ],
  },
  {
    "id": "design_document",
    "patterns": [
      "docs/explanation/architecture.md",
      "docs/reference/compose-services.md",
      "docker-compose.defaults.yaml",
      "docker-compose.yaml.example",
      "docker-compose.pg15-primary.yaml",
      "services-conf/*.Dockerfile",
      "services-conf/supervisord.conf",
      "pyproject.toml",
      "hpcperfstats/site/frontend/package.json",
    ],
    "rules": [
      "design-document-sync.mdc",
    ],
  },
  {
    "id": "researcher_website_guide",
    "patterns": [
      "docs/tutorials/explore-jobs-in-the-web-ui.md",
      "docs/reference/web-ui-metrics.md",
      "hpcperfstats/site/frontend/src/views/JobDetail.tsx",
      "hpcperfstats/site/frontend/src/views/JobList.tsx",
      "hpcperfstats/site/frontend/src/views/Search.tsx",
      "hpcperfstats/site/frontend/src/views/HostDetail.tsx",
      "hpcperfstats/site/frontend/src/views/TypeDetail.tsx",
      "hpcperfstats/site/frontend/src/components/JobListHeaderFilters.tsx",
      "hpcperfstats/site/frontend/src/components/LayoutPub.tsx",
      "hpcperfstats/site/frontend/src/components/NavLink.tsx",
      "hpcperfstats/site/frontend/src/utils/extended-search-*.ts",
      "hpcperfstats/site/lib/machine/job_list_*.py",
      "hpcperfstats/site/lib/machine/job_detail_artifacts.py",
      "hpcperfstats/site/lib/machine/job_plot_artifacts.py",
    ],
    "rules": [
      "researcher-job-detail-doc-sync.mdc",
    ],
  },
  {
    "id": "cursor_hooks",
    "patterns": [
      "cursor-hooks/*",
      "HPCPerfStats/cursor-hooks/*",
      ".cursor/hooks/*",
      "cursor-hooks/hooks.json",
      ".cursor/hooks.json",
      "hpcperfstats/tests/test_cursor_hooks.py",
    ],
    "rules": [
      "testing-best-practices.mdc",
    ],
  },
  {
    "id": "host_data_read_boundary",
    "patterns": [
      "hpcperfstats/site/lib/machine/api.py",
      "hpcperfstats/site/lib/machine/job_plot_artifacts.py",
      "hpcperfstats/site/lib/machine/job_detail_artifacts.py",
      "hpcperfstats/site/lib/machine/artifact_readiness_expressions.py",
      "hpcperfstats/cursor-rules/host-data-read-boundary.mdc",
    ],
    "rules": [
      "host-data-read-boundary.mdc",
      "job-plot-artifacts-caching.mdc",
    ],
  },
  {
    "id": "bokeh_plots",
    "patterns": [
      "hpcperfstats/site/lib/machine/bokeh_plot_layout.py",
      "hpcperfstats/site/frontend/**/*.jsx",
      "hpcperfstats/site/frontend/**/*.js",
      "hpcperfstats/analysis/metrics/lib/plot/**",
      "hpcperfstats/cursor-rules/bokeh-layout-surface-split.mdc",
    ],
    "rules": [
      "job-plot-artifacts-caching.mdc",
      "host-data-read-boundary.mdc",
      "bokeh-layout-surface-split.mdc",
      "no-scientific-notation-web.mdc",
      "job-detail-bokeh-plot-help.mdc",
    ],
  },
  {
    "id": "job_detail_bokeh_help",
    "patterns": [
      "hpcperfstats/analysis/metrics/lib/plot/bokeh_job_detail_help_marker.py",
      "hpcperfstats/analysis/metrics/lib/plot/job_detail_bokeh_plot_descriptions.py",
      "hpcperfstats/analysis/metrics/lib/plot/summary_metric_descriptions.py",
      "hpcperfstats/analysis/metrics/lib/plot/summaryplot.py",
      "hpcperfstats/analysis/metrics/lib/plot/roofline.py",
      "hpcperfstats/site/lib/machine/job_detail_artifacts.py",
      "hpcperfstats/site/lib/machine/job_plot_artifacts.py",
      "hpcperfstats/site/frontend/src/utils/variableMetadata*.ts",
      "hpcperfstats/site/frontend/src/utils/variableMetadata*.js",
      "hpcperfstats/site/frontend/src/views/JobDetail.tsx",
      "hpcperfstats/cursor-rules/job-detail-bokeh-plot-help.mdc",
    ],
    "rules": [
      "job-detail-bokeh-plot-help.mdc",
      "job-plot-artifacts-caching.mdc",
      "host-data-read-boundary.mdc",
      "variable-metadata-cross-source-sync.mdc",
    ],
  },
  {
    "id": "python_docstring_typing",
    "patterns": [
      "hpcperfstats/**/*.py",
      "scripts/**/*.py",
      "services-conf/**/*.py",
    ],
    "rules": [
      "python-docstring-and-typing-contract.mdc",
    ],
  },
  {
    "id": "surgical_bug_fix",
    "patterns": [
      "hpcperfstats/*.py",
      "hpcperfstats/**/*.py",
      "hpcperfstats/site/frontend/**",
      "scripts/**/*.py",
      "services-conf/**",
      "hpcperfstats/cursor-rules/grok-surgical-bug-fix-mandate.mdc",
      "hpcperfstats/cursor-rules/refactor-dedup-priorities.mdc",
      "hpcperfstats/cursor-rules/no-silent-utility-removal.mdc",
    ],
    "rules": [
      "grok-surgical-bug-fix-mandate.mdc",
      "refactor-dedup-priorities.mdc",
      "no-silent-utility-removal.mdc",
    ],
  },
  {
    "id": "no_dead_code_stale_comments",
    "patterns": [
      "hpcperfstats/*.py",
      "hpcperfstats/**/*.py",
      "scripts/**",
      "services-conf/**",
      "tests/*.sh",
      "hpcperfstats/site/frontend/src/**",
      "hpcperfstats/site/frontend/app/**",
      "hpcperfstats/site/frontend/scripts/**",
      "hpcperfstats/site/frontend/test/**",
      "hpcperfstats-tools/**/*.py",
      "cursor-hooks/*.py",
      "tests/experiments/**/*.py",
      "docs/*.md",
      ".gitignore",
      "pyproject.toml",
    ],
    "rules": [
      "no-dead-code-or-stale-comments.mdc",
    ],
  },
  {
    "id": "package_lib_colocation",
    "patterns": [
      "hpcperfstats/**/lib/**",
      ".gitignore",
    ],
    "rules": [
      "package-lib-colocation.mdc",
    ],
  },
  {
    "id": "cursor_rules",
    "patterns": [
      "hpcperfstats/cursor-rules/*.mdc",
    ],
    "rules": [
      "agent-discipline-core.mdc",
      "implementation-review-workflow.mdc",
      "plan-template-enforcement.mdc",
    ],
  },
  {
    "id": "unlazy_scopes",
    "patterns": [
      ".unlazy/*",
      "*/.unlazy/*",
      ".unlazy-retired/*",
      "*/.unlazy-retired/*",
    ],
    "rules": ["unlazy-scope-lifecycle.mdc"],
  },
]

# Backward-compatible alias for hpcperfstats-only callers/tests.
ROUTER_ENTRIES = HPCPERFSTATS_ROUTER_ENTRIES

# Mirror HPCPerfStats/monitor/cursor-rules/agent-discipline-core.mdc task router.
MONITOR_ROUTER_ENTRIES: list[RouterEntry] = [
  {
    "id": "monitor_c_src",
    "patterns": [
      "HPCPerfStats/monitor/src/**",
      "monitor/src/**",
    ],
    "rules": [
      "monitor-c-conventions.mdc",
      "monitor-jitter-and-fidelity-priority.mdc",
      "monitor-c-refactor-standards.mdc",
      "monitor-valgrind-cpp-linter-gate.mdc",
    ],
  },
  {
    "id": "monitor_no_dead_code_stale_comments",
    "patterns": [
      "HPCPerfStats/monitor/src/**",
      "HPCPerfStats/monitor/tests/**",
      "HPCPerfStats/monitor/measurement/**",
      "HPCPerfStats/monitor/scripts/**/*.py",
      "monitor/src/**",
      "monitor/tests/**",
      "monitor/measurement/**",
      "monitor/scripts/**/*.py",
    ],
    "rules": [
      "monitor-no-dead-code-or-stale-comments.mdc",
    ],
  },
  {
    "id": "monitor_x86_direct_perf",
    "patterns": [
      "HPCPerfStats/monitor/src/x86_core_perf*",
      "HPCPerfStats/monitor/src/x86_uncore_perf*",
      "HPCPerfStats/monitor/src/x86_rapl*",
      "HPCPerfStats/monitor/src/rapl_powercap*",
      "HPCPerfStats/monitor/src/intel_rapl.c",
      "HPCPerfStats/monitor/src/amd64_rapl.c",
      "HPCPerfStats/monitor/src/intel_*_imc*",
      "HPCPerfStats/monitor/src/amd_cpuid_match*",
      "HPCPerfStats/monitor/src/amd_processor*",
      "HPCPerfStats/monitor/src/amd_x86_uncore_df*",
      "HPCPerfStats/monitor/src/cpu_counter_metrics.c",
      "HPCPerfStats/monitor/src/cpu_counter_metrics.h",
      "HPCPerfStats/monitor/src/cpu_counter_metrics_x86_publish*",
      "HPCPerfStats/monitor/src/cpuid.*",
      "HPCPerfStats/monitor/src/intel_cpuid_match*",
      "HPCPerfStats/monitor/src/stats_registry.c",
      "HPCPerfStats/monitor/configure.ac",
      "monitor/src/x86_core_perf*",
      "monitor/src/x86_uncore_perf*",
      "monitor/src/x86_rapl*",
      "monitor/src/rapl_powercap*",
      "monitor/src/intel_rapl.c",
      "monitor/src/amd64_rapl.c",
      "monitor/src/intel_*_imc*",
      "monitor/src/amd_cpuid_match*",
      "monitor/src/amd_processor*",
      "monitor/src/amd_x86_uncore_df*",
      "monitor/src/cpu_counter_metrics.c",
      "monitor/src/cpu_counter_metrics.h",
      "monitor/src/cpu_counter_metrics_x86_publish*",
      "monitor/src/cpuid.*",
      "monitor/src/intel_cpuid_match*",
      "monitor/src/stats_registry.c",
      "monitor/configure.ac",
    ],
    "rules": [
      "monitor-x86-direct-perf.mdc",
    ],
  },
  {
    "id": "monitor_ib",
    "patterns": [
      "HPCPerfStats/monitor/src/*ib*",
      "HPCPerfStats/monitor/src/opa.c",
      "HPCPerfStats/monitor/src/opa_sysfs.*",
      "monitor/src/*ib*",
      "monitor/src/opa.c",
      "monitor/src/opa_sysfs.*",
    ],
    "rules": [
      "monitor-ib-sysfs-parsing.mdc",
    ],
  },
  {
    "id": "monitor_beegfs",
    "patterns": [
      "HPCPerfStats/monitor/src/beegfs*",
      "HPCPerfStats/monitor/tests/test_beegfs*",
      "HPCPerfStats/monitor/tests/fixtures/beegfs/**",
      "monitor/src/beegfs*",
      "monitor/tests/test_beegfs*",
      "monitor/tests/fixtures/beegfs/**",
    ],
    "rules": [
      "monitor-beegfs-procfs.mdc",
    ],
  },
  {
    "id": "monitor_shared_node_affinity",
    "patterns": [
      "HPCPerfStats/monitor/src/job_proc_discover.*",
      "HPCPerfStats/monitor/src/job_gpu_assign.*",
      "HPCPerfStats/monitor/src/job_sched_affinity.*",
      "HPCPerfStats/monitor/src/job_shared_emit.*",
      "HPCPerfStats/monitor/src/job_emit_filter.*",
      "HPCPerfStats/monitor/src/job_cgroup_mem.*",
      "HPCPerfStats/monitor/src/host_mem_job.*",
      "HPCPerfStats/monitor/src/monitor_daemon.c",
      "HPCPerfStats/monitor/src/monitor.c",
      "HPCPerfStats/monitor/tests/test_job_*",
      "HPCPerfStats/monitor/tests/test_host_mem_job*",
      "monitor/src/job_proc_discover.*",
      "monitor/src/job_gpu_assign.*",
      "monitor/src/job_sched_affinity.*",
      "monitor/src/job_shared_emit.*",
      "monitor/src/job_emit_filter.*",
      "monitor/src/job_cgroup_mem.*",
      "monitor/src/host_mem_job.*",
      "monitor/src/monitor_daemon.c",
      "monitor/src/monitor.c",
      "monitor/tests/test_job_*",
      "monitor/tests/test_host_mem_job*",
    ],
    "rules": [
      "shared-node-affinity-monitor-contract.mdc",
    ],
  },
  {
    "id": "monitor_security_hardening",
    "patterns": [
      "HPCPerfStats/monitor/src/secure_path.*",
      "HPCPerfStats/monitor/src/dyn_lib_path.*",
      "HPCPerfStats/monitor/src/fileio.h",
      "HPCPerfStats/monitor/src/daemonize.c",
      "HPCPerfStats/monitor/src/monitor_daemon.c",
      "HPCPerfStats/monitor/src/stats_buffer_debug_shm.*",
      "HPCPerfStats/monitor/src/*_dyn.c",
      "HPCPerfStats/monitor/src/beegfs*",
      "HPCPerfStats/monitor/src/intel_gpu_xpumcli.c",
      "HPCPerfStats/monitor/src/hwdetect.c",
      "HPCPerfStats/monitor/src/roofline_hw_peak*",
      "HPCPerfStats/monitor/hpcperfstats.spec",
      "HPCPerfStats/monitor/scripts/check_unsafe_c_patterns*",
      "monitor/src/secure_path.*",
      "monitor/src/dyn_lib_path.*",
      "monitor/src/fileio.h",
      "monitor/src/daemonize.c",
      "monitor/src/monitor_daemon.c",
      "monitor/src/stats_buffer_debug_shm.*",
      "monitor/src/*_dyn.c",
      "monitor/src/beegfs*",
      "monitor/src/intel_gpu_xpumcli.c",
      "monitor/src/hwdetect.c",
      "monitor/src/roofline_hw_peak*",
      "monitor/hpcperfstats.spec",
      "monitor/scripts/check_unsafe_c_patterns*",
    ],
    "rules": [
      "monitor-security-hardening.mdc",
    ],
  },
  {
    "id": "monitor_overhead_measurement",
    "patterns": [
      "HPCPerfStats/monitor/measurement/**",
      "HPCPerfStats/monitor/scripts/prepare_rpmbuild_dirs.sh",
      "HPCPerfStats/monitor/scripts/lib/measure_overhead.sh",
      "monitor/measurement/**",
      "monitor/scripts/prepare_rpmbuild_dirs.sh",
      "monitor/scripts/lib/measure_overhead.sh",
    ],
    "rules": [
      "monitor-overhead-measurement.mdc",
    ],
  },
  {
    "id": "monitor_measurement_records",
    "patterns": [
      "HPCPerfStats/monitor/measurement/**",
      "HPCPerfStats/docs/measurements/**",
      "monitor/measurement/**",
      "docs/measurements/**",
    ],
    "rules": [
      "monitor-measurement-records.mdc",
    ],
  },
  {
    "id": "monitor_systemd_service_contract",
    "patterns": [
      "HPCPerfStats/monitor/src/hpcperfstats.service",
      "HPCPerfStats/monitor/hpcperfstats.spec",
      "HPCPerfStats/monitor/tests/test_hpcperfstats_service*.sh",
      "HPCPerfStats/monitor/tests/test_service_unit_lshw.sh",
      "HPCPerfStats/monitor/tests/test_service_unit_contract.sh",
      "monitor/src/hpcperfstats.service",
      "monitor/hpcperfstats.spec",
      "monitor/tests/test_hpcperfstats_service*.sh",
      "monitor/tests/test_service_unit_lshw.sh",
      "monitor/tests/test_service_unit_contract.sh",
    ],
    "rules": [
      "monitor-systemd-service-contract.mdc",
    ],
  },
  {
    "id": "monitor_memory_bounds",
    "patterns": [
      "HPCPerfStats/monitor/src/stats_buffer*.c",
      "HPCPerfStats/monitor/src/stats_spool.*",
      "HPCPerfStats/monitor/src/monitor_daemon.c",
      "HPCPerfStats/monitor/src/*dcgm*",
      "HPCPerfStats/monitor/src/job_proc_discover.c",
      "HPCPerfStats/monitor/src/path_open_fail_once.*",
      "monitor/src/stats_buffer*.c",
      "monitor/src/stats_spool.*",
      "monitor/src/monitor_daemon.c",
      "monitor/src/*dcgm*",
      "monitor/src/job_proc_discover.c",
      "monitor/src/path_open_fail_once.*",
    ],
    "rules": [
      "monitor-memory-bounds.mdc",
    ],
  },
  {
    "id": "monitor_runtime_path_coherence",
    "patterns": [
      "HPCPerfStats/monitor/src/monitor_cli.c",
      "HPCPerfStats/monitor/src/monitor_options.c",
      "HPCPerfStats/monitor/src/hpcperfstats.service",
      "HPCPerfStats/monitor/hpcperfstats.spec",
      "HPCPerfStats/monitor/tests/test_monitor_cli.c",
      "HPCPerfStats/monitor/tests/test_hpcperfstats_service*.sh",
      "monitor/src/monitor_cli.c",
      "monitor/src/monitor_options.c",
      "monitor/src/hpcperfstats.service",
      "monitor/hpcperfstats.spec",
      "monitor/tests/test_monitor_cli.c",
      "monitor/tests/test_hpcperfstats_service*.sh",
    ],
    "rules": [
      "monitor-runtime-path-coherence.mdc",
    ],
  },
  {
    "id": "monitor_gpu_dcgm",
    "patterns": [
      "HPCPerfStats/monitor/src/*dcgm*",
      "HPCPerfStats/monitor/src/*gpu*",
      "HPCPerfStats/monitor/third_party/nvidia-nvml/**",
      "monitor/src/*dcgm*",
      "monitor/src/*gpu*",
      "monitor/third_party/nvidia-nvml/**",
    ],
    "rules": [
      "monitor-dcgm-integration.mdc",
    ],
  },
  {
    "id": "monitor_power_socket",
    "patterns": [
      "HPCPerfStats/monitor/src/arm_power_*",
      "monitor/src/arm_power_*",
    ],
    "rules": [
      "monitor-dcgm-integration.mdc",
      "monitor-schema-keys-headers.mdc",
      "monitor-emitted-variable-naming.mdc",
    ],
  },
  {
    "id": "monitor_arm_direct_perf",
    "patterns": [
      "HPCPerfStats/monitor/src/perf_util*",
      "HPCPerfStats/monitor/src/arm_core_perf*",
      "HPCPerfStats/monitor/src/arm_imc*",
      "HPCPerfStats/monitor/src/cpu_counter_metrics.c",
      "HPCPerfStats/monitor/src/cpu_counter_metrics_arm_*",
      "monitor/src/perf_util*",
      "monitor/src/arm_core_perf*",
      "monitor/src/arm_imc*",
      "monitor/src/cpu_counter_metrics.c",
      "monitor/src/cpu_counter_metrics_arm_*",
    ],
    "rules": [
      "monitor-arm-direct-perf.mdc",
    ],
  },
  {
    "id": "monitor_xpum",
    "patterns": [
      "HPCPerfStats/monitor/src/*intel_gpu*",
      "HPCPerfStats/monitor/src/*xpum*",
      "HPCPerfStats/monitor/third_party/intel-xpum/**",
      "monitor/src/*intel_gpu*",
      "monitor/src/*xpum*",
      "monitor/third_party/intel-xpum/**",
    ],
    "rules": [
      "monitor-xpum-integration.mdc",
    ],
  },
  {
    "id": "monitor_debug_shm",
    "patterns": [
      "HPCPerfStats/monitor/src/*debug*",
      "monitor/src/*debug*",
    ],
    "rules": [
      "monitor-debug-shm.mdc",
    ],
  },
  {
    "id": "monitor_debug_vs_symbols",
    "patterns": [
      "HPCPerfStats/monitor/configure.ac",
      "HPCPerfStats/monitor/**/*.am",
      "HPCPerfStats/monitor/src/monitor.c",
      "HPCPerfStats/monitor/src/monitor_daemon.*",
      "HPCPerfStats/monitor/src/monitor_options.c",
      "HPCPerfStats/monitor/src/monitor_log.*",
      "HPCPerfStats/monitor/src/monitor_release_log.*",
      "HPCPerfStats/monitor/src/stats_buffer_rmq.c",
      "HPCPerfStats/monitor/src/ib_mad.c",
      "HPCPerfStats/monitor/src/opa.c",
      "HPCPerfStats/monitor/src/opa_mad_*.c",
      "HPCPerfStats/monitor/src/nvidia_gpu.c",
      "HPCPerfStats/monitor/src/roofline_hw_peak.c",
      "HPCPerfStats/monitor/src/roofline_hw_peak_detect.c",
      "monitor/configure.ac",
      "monitor/**/*.am",
      "monitor/src/monitor.c",
      "monitor/src/monitor_daemon.*",
      "monitor/src/monitor_options.c",
      "monitor/src/monitor_log.*",
      "monitor/src/monitor_release_log.*",
      "monitor/src/stats_buffer_rmq.c",
      "monitor/src/ib_mad.c",
      "monitor/src/opa.c",
      "monitor/src/opa_mad_*.c",
      "monitor/src/nvidia_gpu.c",
      "monitor/src/roofline_hw_peak.c",
      "monitor/src/roofline_hw_peak_detect.c",
    ],
    "rules": [
      "monitor-debug-vs-symbols.mdc",
    ],
  },
  {
    "id": "monitor_roofline_peak_detect",
    "patterns": [
      "HPCPerfStats/monitor/src/roofline_hw_peak*",
      "HPCPerfStats/monitor/tests/test_roofline*",
      "monitor/src/roofline_hw_peak*",
      "monitor/tests/test_roofline*",
    ],
    "rules": [
      "monitor-roofline-peak-detect.mdc",
    ],
  },
  {
    "id": "monitor_value_sentinel",
    "patterns": [
      "HPCPerfStats/monitor/src/**",
      "HPCPerfStats/monitor/scripts/check_sentinel_error_paths.*",
      "HPCPerfStats/monitor/scripts/lib/sentinel_*.py",
      "HPCPerfStats/monitor/tests/test_stats_sentinel_catalog.c",
      "HPCPerfStats/monitor/tests/test_stats_set_missing.c",
      "HPCPerfStats/monitor/tests/test_fault_inject_matrix.c",
      "monitor/src/**",
      "monitor/scripts/check_sentinel_error_paths.*",
      "monitor/scripts/lib/sentinel_*.py",
      "monitor/tests/test_stats_sentinel_catalog.c",
      "monitor/tests/test_stats_set_missing.c",
      "monitor/tests/test_fault_inject_matrix.c",
    ],
    "rules": [
      "monitor-value-sentinel-contract.mdc",
    ],
  },
  {
    "id": "monitor_shm_message_correctness",
    "patterns": [
      "HPCPerfStats/monitor/scripts/emit_build_capabilities.py",
      "HPCPerfStats/monitor/scripts/build_message_expectations.py",
      "HPCPerfStats/monitor/scripts/validate_shm_messages.py",
      "HPCPerfStats/monitor/scripts/lib/*",
      "HPCPerfStats/monitor/tests/test_shm_message_correctness.sh",
      "HPCPerfStats/monitor/tests/expected/shm_*",
      "HPCPerfStats/monitor/tests/expected/capabilities_*",
      "HPCPerfStats/monitor/tests/expected/expectations_*",
      "monitor/scripts/emit_build_capabilities.py",
      "monitor/scripts/build_message_expectations.py",
      "monitor/scripts/validate_shm_messages.py",
      "monitor/scripts/lib/*",
      "monitor/tests/test_shm_message_correctness.sh",
      "monitor/tests/expected/shm_*",
      "monitor/tests/expected/capabilities_*",
      "monitor/tests/expected/expectations_*",
    ],
    "rules": [
      "monitor-shm-message-correctness.mdc",
      "monitor-shm-validation-probe-parity.mdc",
    ],
  },
  {
    "id": "monitor_raw_data_format_docs",
    "patterns": [
      "HPCPerfStats/monitor/src/stats_text_format.*",
      "HPCPerfStats/monitor/src/stats_buffer.c",
      "HPCPerfStats/monitor/src/stats_buffer_rows.*",
      "HPCPerfStats/monitor/src/stats_sentinel.h",
      "HPCPerfStats/monitor/src/schema*",
      "HPCPerfStats/monitor/src/collect_tier.c",
      "HPCPerfStats/monitor/src/monitor_daemon.c",
      "HPCPerfStats/monitor/src/job_shared_emit.c",
      "HPCPerfStats/monitor/src/job_emit_filter.c",
      "HPCPerfStats/monitor/src/*.h",
      "HPCPerfStats/monitor/docs/RAW_DATA_FORMAT.md",
      "HPCPerfStats/monitor/docs/METRICS_REFERENCE.md",
      "HPCPerfStats/monitor/docs/metric_descriptions.tsv",
      "HPCPerfStats/monitor/python/**",
      "HPCPerfStats/monitor/scripts/gen_metrics_reference.py",
      "HPCPerfStats/monitor/scripts/lib/keys_catalog.py",
      "HPCPerfStats/monitor/tests/test_raw_data_reader.sh",
      "monitor/src/stats_text_format.*",
      "monitor/src/stats_buffer.c",
      "monitor/src/stats_buffer_rows.*",
      "monitor/src/stats_sentinel.h",
      "monitor/src/schema*",
      "monitor/src/collect_tier.c",
      "monitor/src/monitor_daemon.c",
      "monitor/src/job_shared_emit.c",
      "monitor/src/job_emit_filter.c",
      "monitor/src/*.h",
      "monitor/docs/RAW_DATA_FORMAT.md",
      "monitor/docs/METRICS_REFERENCE.md",
      "monitor/docs/metric_descriptions.tsv",
      "monitor/python/**",
      "monitor/scripts/gen_metrics_reference.py",
      "monitor/scripts/lib/keys_catalog.py",
      "monitor/tests/test_raw_data_reader.sh",
    ],
    "rules": [
      "monitor-raw-data-format-docs.mdc",
    ],
  },
  {
    "id": "monitor_shm_probe_parity",
    "patterns": [
      "HPCPerfStats/monitor/src/net.c",
      "HPCPerfStats/monitor/src/mem.c",
      "HPCPerfStats/monitor/src/numa.c",
      "HPCPerfStats/monitor/src/block.c",
      "HPCPerfStats/monitor/src/ib.c",
      "HPCPerfStats/monitor/src/opa.c",
      "HPCPerfStats/monitor/src/intel_gpu.c",
      "HPCPerfStats/monitor/src/cpu.c",
      "HPCPerfStats/monitor/src/intel_spr_imc.c",
      "HPCPerfStats/monitor/src/x86_uncore_perf.c",
      "HPCPerfStats/monitor/src/beegfs.c",
      "HPCPerfStats/monitor/scripts/lib/host_live_probes.py",
      "HPCPerfStats/monitor/scripts/lib/device_validate.py",
      "HPCPerfStats/monitor/scripts/lib/live_spot_check.py",
      "HPCPerfStats/monitor/tests/test_shm_validation_lib.py",
      "monitor/src/net.c",
      "monitor/src/mem.c",
      "monitor/src/numa.c",
      "monitor/src/block.c",
      "monitor/src/ib.c",
      "monitor/src/opa.c",
      "monitor/src/intel_gpu.c",
      "monitor/src/cpu.c",
      "monitor/src/intel_spr_imc.c",
      "monitor/src/x86_uncore_perf.c",
      "monitor/src/beegfs.c",
      "monitor/scripts/lib/host_live_probes.py",
      "monitor/scripts/lib/device_validate.py",
      "monitor/scripts/lib/live_spot_check.py",
      "monitor/tests/test_shm_validation_lib.py",
    ],
    "rules": [
      "monitor-shm-validation-probe-parity.mdc",
    ],
  },
  {
    "id": "monitor_emit_contract",
    "patterns": [
      "HPCPerfStats/monitor/src/stats*",
      "HPCPerfStats/monitor/src/rabbitmq*",
      "HPCPerfStats/monitor/src/**/KEYS*",
      "monitor/src/stats*",
      "monitor/src/rabbitmq*",
      "monitor/src/**/KEYS*",
    ],
    "rules": [
      "monitor-workspace-contract.mdc",
      "monitor-collect-tier-gating.mdc",
      "monitor-schema-keys-headers.mdc",
      "monitor-rabbitmq-integration-required.mdc",
      "monitor-emitted-variable-naming.mdc",
      "monitor-consumer-schema-migration.mdc",
      "monitor-consumer-side-plan.mdc",
    ],
  },
  {
    "id": "monitor_build",
    "patterns": [
      "HPCPerfStats/monitor/configure.ac",
      "HPCPerfStats/monitor/Makefile.am",
      "HPCPerfStats/monitor/src/Makefile.am",
      "HPCPerfStats/monitor/scripts/**",
      "monitor/configure.ac",
      "monitor/Makefile.am",
      "monitor/src/Makefile.am",
      "monitor/scripts/**",
      "configure.ac",
      "Makefile.am",
      "scripts/build_static_bundle.sh",
      "scripts/cross_compile_test.sh",
    ],
    "rules": [
      "monitor-static-build-verification.mdc",
      "monitor-static-bundle-feature-matrix.mdc",
      "monitor-dual-verify-cross-and-static.mdc",
      "monitor-post-verify-distclean.mdc",
      "monitor-build-clean-workspace.mdc",
      "configure-autoconf-awk-m4.mdc",
      "monitor-local-build-deps.mdc",
      "tacc-lmod-build-environment.mdc",
      "global-testing-discipline.mdc",
      "monitor-valgrind-cpp-linter-gate.mdc",
    ],
  },
  {
    "id": "monitor_tests",
    "patterns": [
      "HPCPerfStats/monitor/tests/**",
      "monitor/tests/**",
    ],
    "rules": [
      "monitor-c-testing-standards.mdc",
      "monitor-c-new-function-unittests.mdc",
      "global-testing-discipline.mdc",
      "traceback-fix-discipline.mdc",
      "monitor-valgrind-cpp-linter-gate.mdc",
    ],
  },
  {
    "id": "monitor_surgical_bug_fix",
    "patterns": [
      "HPCPerfStats/monitor/src/**",
      "HPCPerfStats/monitor/tests/**",
      "monitor/src/**",
      "monitor/tests/**",
      "HPCPerfStats/monitor/cursor-rules/grok-surgical-bug-fix-mandate.mdc",
      "HPCPerfStats/monitor/cursor-rules/refactor-dedup-priorities.mdc",
      "monitor/cursor-rules/grok-surgical-bug-fix-mandate.mdc",
      "monitor/cursor-rules/refactor-dedup-priorities.mdc",
    ],
    "rules": [
      "grok-surgical-bug-fix-mandate.mdc",
      "refactor-dedup-priorities.mdc",
    ],
  },
  {
    "id": "monitor_packaging",
    "patterns": [
      "HPCPerfStats/monitor/hpcperfstats.spec",
      "monitor/hpcperfstats.spec",
      "hpcperfstats.spec",
    ],
    "rules": [
      "monitor-version-and-packaging.mdc",
      "monitor-static-build-verification.mdc",
    ],
  },
  {
    "id": "monitor_readme",
    "patterns": [
      "HPCPerfStats/monitor/README.md",
      "HPCPerfStats/monitor/tests/README.md",
      "HPCPerfStats/monitor/docs/how-to/*",
      "HPCPerfStats/monitor/docs/explanation/*",
      "HPCPerfStats/monitor/docs/reference/*",
      "monitor/README.md",
      "monitor/tests/README.md",
      "monitor/docs/how-to/*",
      "monitor/docs/explanation/*",
      "monitor/docs/reference/*",
    ],
    "rules": [
      "monitor-readme-maintenance.mdc",
    ],
  },
  {
    "id": "monitor_docs_structure_and_style",
    "patterns": [
      "HPCPerfStats/monitor/README.md",
      "HPCPerfStats/monitor/docs/*.md",
      "HPCPerfStats/monitor/tests/*README.md",
      "HPCPerfStats/monitor/measurement/*.md",
      "monitor/README.md",
      "monitor/docs/*.md",
      "monitor/tests/*README.md",
      "monitor/measurement/*.md",
    ],
    "rules": [
      "monitor-docs-structure-and-style.mdc",
    ],
  },
  {
    "id": "monitor_cursor_rules",
    "patterns": [
      "HPCPerfStats/monitor/cursor-rules/*.mdc",
      "monitor/cursor-rules/*.mdc",
    ],
    "rules": [
      "agent-discipline-core.mdc",
      "implementation-review-workflow.mdc",
      "implementation-workflow-discipline.mdc",
      "plan-template-enforcement.mdc",
      "cursor-rules-maker.mdc",
      "monitor-cursor-rules-sync.mdc",
    ],
  },
  {
    "id": "monitor_cursor_workspace_sync",
    "patterns": [
      ".cursor/**",
      "HPCPerfStats/.cursor/**",
      ".cursor/rules/**",
      "cursor-hooks/**",
      "HPCPerfStats/cursor-hooks/**",
    ],
    "rules": [
      "monitor-cursor-rules-sync.mdc",
      "workspace-single-cursor-directory.mdc",
    ],
  },
  {
    "id": "monitor_plans",
    "patterns": [
      "HPCPerfStats/docs/plans/*",
      "docs/plans/*",
      ".cursor/plans/*",
    ],
    "rules": [
      "plan-creation-contract.mdc",
      "plan-live-disk-sync.mdc",
      "plan-template-enforcement.mdc",
    ],
  },
  {
    "id": "monitor_hooks",
    "patterns": [
      "cursor-hooks/*",
      "HPCPerfStats/cursor-hooks/*",
      ".cursor/hooks/*",
      "cursor-hooks/hooks.json",
      ".cursor/hooks.json",
      "hpcperfstats/tests/test_cursor_hooks.py",
    ],
    "rules": [
      "global-testing-discipline.mdc",
    ],
  },
  {
    "id": "authorized_hps",
    "patterns": [
      "HPCPerfStats/hpcperfstats/**",
      "hpcperfstats/**",
    ],
    "rules": [
      "out-of-monitor-hpcperfstats-rules.mdc",
    ],
  },
  {
    "id": "monitor_bugfix",
    "patterns": [
      "HPCPerfStats/monitor/src/**",
      "HPCPerfStats/monitor/tests/**",
      "monitor/src/**",
      "monitor/tests/**",
    ],
    "rules": [
      "logic-change-checklist.mdc",
      "every-error-regression-test.mdc",
    ],
  },
]


def normalize_repo_path(path: str) -> str:
  normalized = (path or "").replace("\\", "/").lstrip("/")
  anchors = (
    "hpcperfstats/",
    "monitor/",
    "services-conf/",
    "tests/",
    "docs/",
    ".cursor/",
    "docker-compose",
    "HPCPerfStats/",
  )
  for anchor in anchors:
    idx = normalized.find(anchor)
    if idx >= 0:
      return normalized[idx:]
  return normalized


def is_workspace_root_readme(normalized_path: str) -> bool:
  """Workspace/git-root operator README only - not hooks, cursor-rules, or package READMEs."""
  if normalized_path == "README.md":
    return True
  if not normalized_path.endswith("/README.md"):
    return False
  blocked = (".cursor/", "hpcperfstats/", "HPCPerfStats/")
  return not any(marker in normalized_path for marker in blocked)


def entry_matches_path(normalized_path: str, entry: RouterEntry) -> bool:
  if any(
    path_matches_pattern(normalized_path, pattern)
    for pattern in entry["patterns"]
  ):
    return True
  if normalized_path in (entry.get("exact_paths") or []):
    return True
  return bool(
    entry["id"] == "readme_install"
    and is_workspace_root_readme(normalized_path)
  )


def path_matches_pattern(normalized_path: str, pattern: str) -> bool:
  if fnmatch.fnmatch(normalized_path, pattern):
    return True
  # Basename fallback only for simple filename patterns (never for `*` alone).
  if "/" not in pattern:
    tail = pattern.split("/")[-1]
    if tail and tail != "*":
      return fnmatch.fnmatch(normalized_path.split("/")[-1], tail)
  return False


def _rules_from_entries(
  paths: Iterable[str], entries: list[RouterEntry]
) -> list[str]:
  seen: dict[str, str] = {}
  for raw in paths:
    normalized = normalize_repo_path(raw)
    if not normalized:
      continue
    for entry in entries:
      if not entry_matches_path(normalized, entry):
        continue
      for rule in entry["rules"]:
        key = rule.lower()
        if key not in seen:
          seen[key] = rule
  return list(seen.values())


def detect_rules_profile(workspace_roots: Iterable[str] | None = None) -> str:
  """Return 'monitor' or 'hpcperfstats' from .cursor/rules symlink or on-disk layout."""
  roots = list(workspace_roots or [])
  hook_dir = Path(__file__).resolve().parent
  checkout_root = hook_dir.parent
  candidates: list[Path] = []
  for root in roots:
    candidates.append(Path(root) / ".cursor" / "rules")
  candidates.append(checkout_root.parent / ".cursor" / "rules")

  for rules_path in candidates:
    if not rules_path.exists():
      continue
    try:
      target = str(rules_path.resolve()).replace("\\", "/")
    except OSError:
      target = str(rules_path).replace("\\", "/")
    if "monitor/cursor-rules" in target:
      return "monitor"
    if "hpcperfstats/cursor-rules" in target:
      return "hpcperfstats"

  monitor_core = (
    checkout_root / "monitor" / "cursor-rules" / "agent-discipline-core.mdc"
  )
  hps_core = (
    checkout_root
    / "hpcperfstats"
    / "cursor-rules"
    / "agent-discipline-core.mdc"
  )
  if monitor_core.is_file() and not hps_core.is_file():
    return "monitor"
  if hps_core.is_file():
    return "hpcperfstats"
  return "monitor"


def profile_rules_dir_label(profile: str) -> str:
  if profile == "monitor":
    return "HPCPerfStats/monitor/cursor-rules"
  return "hpcperfstats/cursor-rules"


def required_docs_for_paths(paths: Iterable[str]) -> list[str]:
  """Checkout-relative docs (``RouterEntry["docs"]``) the paths require Read."""
  seen: dict[str, str] = {}
  for raw in paths:
    normalized = normalize_repo_path(raw)
    if not normalized:
      continue
    for entry in [*MONITOR_ROUTER_ENTRIES, *HPCPERFSTATS_ROUTER_ENTRIES]:
      if entry_matches_path(normalized, entry):
        for doc in entry.get("docs") or []:
          seen.setdefault(doc.lower(), doc)
  return list(seen.values())


def all_router_docs() -> list[str]:
  """Every ``RouterEntry["docs"]`` path across both router profiles."""
  seen: dict[str, str] = {}
  for entry in [*MONITOR_ROUTER_ENTRIES, *HPCPERFSTATS_ROUTER_ENTRIES]:
    for doc in entry.get("docs") or []:
      seen.setdefault(doc.lower(), doc)
  return list(seen.values())


def triggered_rules_for_paths(
  paths: Iterable[str],
  *,
  workspace_roots: Iterable[str] | None = None,
) -> list[str]:
  """Merge monitor + hpcperfstats router hits (cross-edit turns may match both)."""
  seen: dict[str, str] = {}
  for rule in _rules_from_entries(paths, MONITOR_ROUTER_ENTRIES):
    seen[rule.lower()] = rule
  for rule in _rules_from_entries(paths, HPCPERFSTATS_ROUTER_ENTRIES):
    seen[rule.lower()] = rule
  return list(seen.values())
