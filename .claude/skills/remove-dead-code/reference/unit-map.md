# Container semantic units (2026-11 campaign map)

Each unit was one fixpoint run with one commit. Paths are the 2026-11-28 layout, updated for
later moves (hooks in `.claude/hooks/`, the columnar test helper in
`analysis/metrics/tests/columnar_testing.py`). Re-check paths with `git ls-files` before reusing a
row. Paths are relative to `hpcperfstats/` unless they start with a top-level directory.

Order: consumers before providers, by wave. Paths another session is changing go last.

## Wave 1: consumer edges

| Unit | Paths | Roots and hazards | Tests |
| --- | --- | --- | --- |
| U22 frontend | `site/frontend/{src,app,scripts,test}` and its config (`knip.json`, `next.config.ts`, `orval.config.ts`, `vitest.config.ts`, `eslint.config.js`, `package.json` deps); not `src/api/generated*`, `src/components/ui/*` | Next `app/**` and `knip.json` entries; knip treats tests as entries; `variableMetadata*` are generated | `npm run lint:dead`, `tsc --noUnusedLocals --noUnusedParameters`, Vitest, `tests/run_web_e2e_workflow.sh` |
| U25 hooks | `.claude/hooks/` | Entry points wired in `.claude/settings.json`; rules cite names; test in a copy first (live hooks) | `pytest -q hpcperfstats/tests/test_claude_hooks*.py` |
| U23 scripts | `scripts/` minus `scripts/retired/` and the scripts that import sync_timedb, archive or `conf_parser` modules (those go with L1/L2) | Scripts docs tell operators to run, `scripts/lib` sourced libs, pre-commit `entry:` lines | each script's `test_*`, `scripts/test_*.sh` |
| U26 test harnesses | `tests/` minus the sync_timedb benchmark/soak harnesses and `run_sync_timedb_*` (L1) and codon experiments (L3) | A harness helper is a root only when a `run_*_workflow.sh` reaches it | the matching `tests/run_*_workflow.sh` |
| U01 hpcperfstats-tools | `hpcperfstats-tools/` | Separate distribution: its pyproject entry points and public API are roots | `hpcperfstats-tools/tests` |
| U02 xalt | `site/xalt/`, `site/lib/machine/update_xalt.py` | Django models and router; vulture hits are model fields | `test_xalt_models.py` |
| U05 syslog | `render_syslog_ng_generated.py`, `seal_syslog_daily.py` | Run by hand (operator roots); syslog-ng config | `test_seal_syslog_daily.py` |
| U24 services-conf + compose | `services-conf/`, `docker-compose*.yaml*` | Entrypoints, compose `command:`, `# --- <name>` slice anchors in `db.Dockerfile` | `test_dockerfile_*`, `test_docker_compose_*`, a scratch image build |
| U28 repo config | `pyproject.toml`, `.pre-commit-config.yaml`, `conftest.py` files, `__init__.py`, `MANIFEST.in`, `.github/workflows/`, `.dockerignore`, `.gitignore` | Dead config rows: script-files that no longer exist, hooks for deleted scripts, unused pytest markers, duplicate ignore patterns | `pre-commit run --all-files`, `scripts/run_tests.py --no-django` |

## Wave 2: web (Django)

| Unit | Paths | Roots and hazards | Tests |
| --- | --- | --- | --- |
| U21 site project | `site/hpcperfstats_site/`, `site/manage.py`, `site/lib/{spa_csp_meta,spa_static_root_heal,staticfiles_ram_publish,compress_static_sidecars}.py` | `settings.py` strings, middleware strings, `wsgi.py` | site tests, web E2E |
| U17 machine API | `site/lib/machine/{api*,public_api,openapi_*,serializers,renderers,throttles,oauth2,views,test_login}.py`, templates, `site/openapi/openapi.yaml` | DRF classes in settings and `api_urls.py`; OpenAPI and Orval are regenerated; the SPA calls by URL | machine tests, OpenAPI drift test, Vitest |
| U18 job list | `site/lib/machine/job_list_*.py` | Called from API views | machine tests |
| U19 artifacts | `site/lib/machine/{job_detail_artifacts,job_plot_artifacts,public_metrics_*,staff_artifact_contract,artifact_readiness_expressions,bokeh_*}.py` | Operator fingerprint blocks read `LIVE_DISTINCT_*` as source text | machine tests, `tests/run_db_pytest_workflow.sh` |
| U20 admin monitor + cache | `site/lib/machine/{admin_monitor_telemetry_health,host_data_latest,compression_schedule,cache_utils,cache_middleware,query_utils}.py` | Cache key formats shared with listend (`recent_host:*`); middleware named in settings; explicit `None` kwargs differ from omitted | machine tests, `tests/run_valkey_cache_pytest_workflow.sh` |
| U07 host_data repair + mgmt | `dbload/lib/host_data_*.py`, `site/lib/machine/management/` | Commands are roots by file name; keep `handle(*args, **options)` and every operator flag | `test_host_data_*`, `test_collapse_percore_*` |
| U16 models (last) | `site/lib/machine/{models,apps}.py`; `site/lib/machine/migrations/` read-only | Migrations import model helpers; fields are not dead code; unmanaged models; `apps.ready()` | `tests/run_db_pytest_workflow.sh`, `test_migrations.py` |

## Wave 3: analysis (update_metrics)

| Unit | Paths | Roots and hazards | Tests |
| --- | --- | --- | --- |
| U14 metrics core | `analysis/metrics/update_metrics.py`, `lib/metrics*.py`, `lib/{prewarm_process_pool,db_retry,phase_profile}.py`, `analysis/metrics/codon/` | Supervisor root; metric catalog string dispatch; `*_reference` parity helpers are test-only; Codon ext symbols in `pyext_metrics_init.c` (bake to verify) | `analysis/metrics/tests`, `tests/run_update_metrics_diagnosis_workflow.sh` |
| U15 job-detail helpers | the other `analysis/metrics/lib/*.py` | Called from site artifacts (U19 first) | analysis tests |
| U12 plot | `analysis/metrics/lib/plot/` | Bokeh callbacks by name; `bokeh_validation_patch` is a monkeypatch target | analysis tests, `tests/run_bokeh_browser_workflow.sh` |
| U13 gen | `analysis/metrics/lib/gen/` | `jid_table` is used by web and pipeline | analysis tests |
| U11 columnar | `analysis/metrics/lib/columnar/` | Test-helper modules belong in the test tree | `test_columnar_*`, `test_jobframe.py`, `test_copy_*` |

## Wave 4: ingest

| Unit | Paths | Roots and hazards | Tests |
| --- | --- | --- | --- |
| U04 listend consumer | `listend.py`, `listend_drain.py`, `rabbitmq_watcher.py`, `dbload/lib/{listend_db_ingest,monitor_mark_side_ingest}.py` | Monitor message contract (`$` rotation, host token); operator rules grep thread titles | `test_listend_*`, `tests/run_pipeline_e2e_workflow.sh` |
| U08 ingest coverage | `dbload/lib/ingest_coverage.py`, `dbload/ingest_coverage_sweeper.py`, `site/lib/machine/admin_monitor_ingest_coverage.py` | `-m` supervisor root | `test_ingest_coverage_sweeper.py` |
| U09 accounting | `dbload/sync_acct.py` | `site/lib/machine/api.py` `sync_acct_from_content`, script-files, operator command in `docs/reference/compose-services.md` | `test_sync_acct.py` |
| U03 shared lib | `lib/` | Consumers across analysis, site, dbload, listend, `scripts/docs`; `CATALOG_VERSION` mirrors C | `test_monitor_identity.py`, `test_dcgm_blank.py` |
| U06 dbload runtime utils | `dbload/lib/{date_utils,io_helpers,print_utils,process_title,process_memory,shutdown_utils,file_locking,dbwait,valkeywait,db_unavailable,django_bootstrap,blas_thread_env,python_abi_startup_log,pg_slot_budget}.py` | A helper only sync_timedb uses is live; operator rules cite `ensure_django` | each module's test |
| U27 pool health | `dbload/lib/{multiprocessing_pool_health,sync_timedb_worker_memory,sync_timedb_ingest_progress}.py` | Rule `runtime-resource-and-metrics-safety.md` describes parts of it | `test_multiprocessing_pool_health.py`, sync_timedb battery before and after |
| U10 monitor_naming | `dbload/lib/monitor_naming/` | Packaged YAML map; `scripts/docs/gen_monitor_naming_tables.py` reads it; generated consumer map | `test_monitor_naming_resolve.py`, `test_doc_generators_fresh.py` |
| U29 test-tree helpers (after the product units) | helper modules under `hpcperfstats/tests/`, `site/lib/machine/tests/`, `analysis/metrics/tests/` | Dead means no test uses it | the tests that import each helper |

## Wave L: last

| Unit | Paths | Notes |
| --- | --- | --- |
| L1 sync_timedb | `dbload/lib/sync_timedb*.py` (minus the codon bridge), `dbload/sync_timedb.py`, `dbload/sync_timedb_archive.py`, `archive_compress.py`, `zstd_cli.py`, `invalidate_archive_members_ops.py`, its scripts and harnesses | Read `docs/reference/sync-timedb-state-machine.md` and the sync-timedb rules; regenerate the state-machine appendix with `--write-doc`; `tests/run_sync_timedb_regression_battery.sh` before and after; T0/T1/T2 operator verify after deploy |
| L3 codon bridges | `dbload/lib/codon_*.py`, `dbload/codon/`, `sync_timedb_codon_bridge.py`, `tests/experiments/codon/`, `hpcperfstats/tests/codon_*.py` | v60 hits are Codon-compiled names; check `codon_process_worker` dispatch; bake to verify; parity registry rules |
| L2 conf_parser + INI | `dbload/lib/conf_parser.py`, `ini_section_placement.py`, `hpcperfstats.ini.example`, `scripts/rewrite_hpcperfstats_ini.py` | Last, because a getter dies only when its last caller is gone. Getters called by live getters inside `conf_parser.py` are live. Each orphaned getter is a (d) question; a removed key gets a release-notes row and an old-INI-loads test |

## Minimum test run by area

| Change touches | Minimum run |
| --- | --- |
| Pure Python utils, dbload helpers | `scripts/run_tests.py --no-django` (serial and `-n 16`) + the module tests |
| Django / DB (Wave 2, U04, U08, L1) | + `tests/run_db_pytest_workflow.sh` |
| Cache paths (U20) | + `tests/run_valkey_cache_pytest_workflow.sh` |
| Frontend, OpenAPI (U22, U17) | Vitest + `tsc` + knip + `tests/run_web_e2e_workflow.sh` |
| sync_timedb (U27, L1) | + regression battery before and after, day-close soak |
| Codon / C extension (U14, L3) | + a bake, not only pytest |
