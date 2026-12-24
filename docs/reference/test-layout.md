# Test layout

This page describes where HPCPerfStats tests live, which markers and environment gates select them, and what each module covers.
It is for developers choosing where to add a test or which suite to run; the commands are in [Run tests](../how-to/develop/run-tests.md).

## Test layers

- Unit (`python scripts/run_tests.py --no-django`, Vitest `npm test -- --run`): Pure helpers, mocked API views (`django_db(databases=[])`), SPA page shells with jest-axe (`axeSeriousViolations`)
- Integration (`tests/run_db_pytest_workflow.sh`, `tests/run_valkey_cache_pytest_workflow.sh`): Postgres, Valkey, Timescale
- E2E (`tests/run_web_e2e_workflow.sh`, `tests/run_pipeline_e2e_workflow.sh`): Browser UX, nginx, full pipeline
- Doctests (`python scripts/run_tests.py --doctest`, pre-push hook `python-doctest-pre-push`): the docstring `Examples:` of every module in the docstring inventory scope; an example that needs a live database, Valkey or daemon carries `# doctest: +SKIP`, so the run needs no compose (`hpcperfstats/tests/test_run_tests_script.py` pins the scope and the hook)

Prove correctness at the narrowest layer first; escalate only when mocks cannot exercise the contract.
`--no-django` covers the Unit layer only, so a green run is not a full check ([Run the complete check](../how-to/develop/run-tests.md#run-the-complete-check)).
Split a monolithic function when that materially reduces the mock surface, and lock behavior with tests before extracting helpers.

## Where tests live

- Python: `test_*.py` beside modules for small leaf packages, `hpcperfstats/tests/` for cross-cutting daemons, or a dedicated `tests/` package when the subtree has many modules.
- `analysis/metrics/`: every pytest module goes under `hpcperfstats/analysis/metrics/tests/`, never beside `update_metrics.py` or under `lib/plot/` / `lib/gen/`.
- Frontend: `*.test.{ts,tsx}` colocated under `hpcperfstats/site/frontend/src/`.
- Opt-in suites outside the default `testpaths`: `tests/stress_host_data/`, `tests/pipeline_e2e/`, `tests/sync_timedb_benchmark`, `tests/sync_timedb_day_close_soak/`.
- Live smoke harnesses outside the default `testpaths`, tested from `hpcperfstats/tests/`: `tests/site_smoke/`, `tests/sync_smoke/`, `tests/smoke_core/`, `tests/listend_smoke/`, `tests/metrics_smoke/`.
- Cross-layer registries (routes, metric labels, extended-search params) need drift tests that fail when source and consumer lists diverge.

## Markers and environment gates

The checkout-root `conftest.py` points an unset or blank `HPCPERFSTATS_INI` at the tracked `hpcperfstats.ini.example` before Django settings load (`hpcperfstats/tests/test_root_conftest_ini.py`).

`hpcperfstats/conftest.py` sets the markers:

- `compose_db` marks every test that needs the default PostgreSQL database; outside compose that is the set that skips, and `scripts/run_tests.py --no-django` deselects it.
  It applies `django_db` to `site/lib/machine/tests` by default, and `pytest_collection_modifyitems` skips the Postgres-backed ones unless `HPCPERFSTATS_COMPOSE_NETWORK=1`.
- `django_db(databases=[])` tests need only Django settings and mocks and still run on the host.
- `@pytest.mark.machine_unit_mock` marks pure mocks with no Django DB fixture, so pytest neither attaches `django_db` nor skips them for missing Compose.
- `live_valkey` marks the live cache tests.
- During pytest Django switches the default cache to LocMem unless `HPCPERFSTATS_PYTEST_LIVE_VALKEY=1`.

Opt-in gates:

| Variable                                 | Turns on                                                                                         |
| ---------------------------------------- | ------------------------------------------------------------------------------------------------ |
| `HPCPERFSTATS_COMPOSE_NETWORK=1`         | Default-DB tests (set inside `web` by `tests/run_db_pytest_workflow.sh` and the other workflows) |
| `HPCPERFSTATS_PYTEST_LIVE_VALKEY=1`      | Live Valkey cache tests                                                                          |
| `HPCPERFSTATS_STRESS_HOST_DATA=1`        | `tests/stress_host_data/`                                                                        |
| `HPCPERFSTATS_PIPELINE_E2E=1`            | `tests/pipeline_e2e/`                                                                            |
| `HPCPERFSTATS_METRICS_GOLDEN_REQUIRED=1` | Golden tests fail instead of skipping when the corpus is absent                                  |
| `HPCPERFSTATS_CODON_METRICS_REQUIRED=1`  | Codon metrics kernel tests fail instead of skipping without the pyext                            |
| `HPCPERFSTATS_SMOKE_IMAGE_BUILD=1`       | `hpcperfstats/tests/test_site_smoke_image_build.py` (real `podman build` of the smoke image)     |

## Runners

| Script                                         | Role                                                                                                         |
| ---------------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| `scripts/run_tests.py`                         | Host pytest wrapper; `--doctest` runs the in-scope module doctests (also the `python-doctest-pre-push` hook) |
| `tests/run_all_compose_workflows.sh`           | Runs the eight compose workflows in order                                                                    |
| `tests/compose_test_cmd.sh`                    | Project-scoped `podman-compose` command with the test overlay                                                |
| `tests/run_dev_container_pytest.sh`            | Pytest in the dev container (`--ft` for the free-threaded interpreter, `--exec`, `--mount`)                  |
| `scripts/lib/podman_runtime.sh`                | Canonical rootless runtime, `/data` cache and storage validation, project names, Podman health inspection    |
| `tests/podman_compose_teardown.sh`             | Project-scoped `down -v --remove-orphans`; never a global prune                                              |
| `tests/lib/compose_project_lock.sh`            | Exclusive per-project `flock` for a workflow's life; a second workflow on the project exits `75`             |
| `tests/verify_podman_project_isolation.sh`     | Positive-control regression proving teardown does not remove unrelated Podman assets                         |
| `tests/run_podman_development_stack_verify.sh` | Starts and verifies the isolated `hpcperfstats-dev` stack on unprivileged ports                              |
| `tests/run_podman_container_acceptance.sh`     | Full container acceptance: the compose matrix, then the dev stack, then the isolation check, in sequence     |
| `tests/pip_compose_test_extras_fallback.sh`    | Installs the Django, pytest, pytest-django and pytest-cov test floors when the editable install fails        |

## Test modules

Each list names a module and the contract it locks.
Modules under `hpcperfstats/tests/` are host unit tests with no Postgres unless the entry says compose.

### sync_timedb

- `hpcperfstats/tests/test_sync_timedb_parsing_canonical.py`: Canonical stats-line ingest (semantic PMC/IMC events, no CTL/CTR eventmaps)
- `hpcperfstats/tests/test_sync_timedb_parsing_legacy.py`: Legacy ingest path (`map_hardware_counter_vals`, hex eventmaps, KNL type aliases)
- `hpcperfstats/tests/test_sync_timedb_parse_efficiency.py`: Columnar schema compile, packed carry, unix-seconds collapse, streaming incremental chunks, listend one-sample kernel
- `hpcperfstats/tests/test_archive_compress.py`: Pure path helpers in `archive_compress.py` (detect format, tar/zst/gz siblings, member maps)
- `hpcperfstats/tests/test_sync_timedb_queue_orchestrator.py`: `run_sync_timedb_queue_orchestrator`: exclusive `archive_dir` flock, `from_parsed` wiring, no `run_sync_timedb_supervisor_loop` symbol, sliding-window ingest->append enqueue while other ingest is inflight, `day_close` tar-drop when sealed with no closed raw, day-close `on_handoff_to_ingest` requeue, space reclaim (`post_seal` False, reseal-after-delete, `phase=done` dual `tar_drop`)
- `hpcperfstats/tests/test_sync_timedb_architecture_contract.py`: The `day_close` predicate contracts: rediscovered lock and remaining raw become ingest or append jobs; `day_close` = filesystem complete + minimum age
- `tests/run_sync_timedb_day_close_soak_workflow.sh`: Day-close `open_tar` / dual reclaim soak without production wall-clock; host pytest by default (`tests/sync_timedb_day_close_soak/` + reclaim regressions), compose with `HPCPERFSTATS_ENABLE_LOCAL_DOCKER=1 HPCPERFSTATS_DAY_CLOSE_SOAK_COMPOSE=1`; logs `test_runs/day-close-space-reclaim-soak-*.log`
- `hpcperfstats/tests/test_sync_timedb_ingest_file_timeout.py`: Idle-stall / `_run_ingest_timed` wiring and the absence of the leftover wall timeout
- `hpcperfstats/tests/test_sync_timedb_ingest_idle_stall.py`: The idle-stall check raises at a read checkpoint that did not advance, and only read progress or a write batch restarts its window
- `hpcperfstats/tests/test_leftover_retired_purge.py`: Deleted leftover no-op names stay deleted (watchdog, deadline ContextVars, always-0 wall getters)
- `hpcperfstats/tests/test_sync_timedb_archive.py`: DB-complete ingest path: identity-keyed `get_existing_archive_members_for_daily_archive` cache, `daily_archive_has_member_with_size`, store-backed single-flight populate, bad sealed day skip, L1 skip LRU, sealed point lookup, `invalidate_daily_archive_members_cache`; deferred-archive and atomic-seal helpers, `tar tf` integrity, zstd gzip restore, tar dedupe (largest wins per path), `validate_sealed_daily_archive_for_raw_removal`; integration tests call real `zstd` and skip without it
- `hpcperfstats/tests/test_sync_timedb_archive_members_coord.py`: In-process member-store populate and wait (`test_populate_store_single_flight_and_warm_lookup`, `test_sticky_skip_survives_reload`)
- `hpcperfstats/tests/test_sync_timedb_job_queue.py`: In-process job-store reconstruct, discover and streaming helpers plus leftover host claim tests; the operator census uses `.sync_timedb_job_store.json` and `[thread:populate-pool]` (`test_operator_census_uses_disk_sidecars_and_thread_titles`)
- `hpcperfstats/tests/test_sync_timedb_job_discover.py`: Streaming discover calendar-day resolver, ingest queue cap stop, mtime window, CLI date-range filter
- `hpcperfstats/tests/test_sync_timedb_tar_clone_append.py`: Clone append writer on a reflink filesystem (host `/tmp` XFS `reflink=1`; fails rather than skips without reflink): GNU/tarfile roundtrip, 4 KiB data alignment, GNU b20 base clones every member, copy fallback and hung-copy idle kill, >8 GiB sparse member on a GNU-format tar, ENOSPC rollback, journal recovery (stale/corrupt/orphan), SIGKILL at every commit step, salvage of a truncated clone-written tar
- `hpcperfstats/tests/test_sync_timedb_append_tar_race.py`: `_append_to_tar` samples existence and appends (`clone_append`) under the write lock, never `tar -c`/`-r`; append jobs group per daily tar
- `hpcperfstats/tests/test_sync_timedb_subprocess_hardening.py`: zstd pipe drain, nested `already_held` write lock, pax convert path gone, decompress stderr capture, append copy fallback under progress idle kill
- `hpcperfstats/tests/test_sync_timedb_archive_members_store_required.py`: The process archive-members store is required (`require_process_archive_members_store`)
- `hpcperfstats/tests/test_sync_timedb_file_complete_ingest_mark.py`: Durable file-complete mark helpers (empty or missing path, malformed sidecar, `db_skip` tokens, live-listend completeness)
- `hpcperfstats/tests/test_sync_timedb_zero_host_ingest_mark.py`: Zero-host mark helpers (gate on host rows written to the DB, empty archive dir, malformed entries)
- `hpcperfstats/tests/test_sync_timedb_day_close_cooperation.py`: Day-close yield/defer tracker, empty tar-path `normpath` (`.` ), write-lock backoff, chunk-day defer
- `hpcperfstats/tests/test_sync_timedb_host_itimes.py`: Mocked `host_data` Unix-second probes: empty second sets, 24h chunk bounds, overflow, statement-timeout overflow
- `hpcperfstats/tests/test_sync_timedb_db_offload_high_confidence.py`: Compose: DB oracles for ingest DB offloads (proc peak upsert, batched second-presence); run via `tests/run_db_pytest_workflow.sh -- hpcperfstats/tests/test_sync_timedb_db_offload_high_confidence.py`
- `hpcperfstats/tests/test_sync_timedb_pipeline_edge_cases.py`: Cross-module empty, malformed and boundary units for parsing, `--jid` coercion, persistence envelopes, ingest timeout (always-0 walls), reconstruct bands, readiness live-on, append `peek_first`, idle progress
- `hpcperfstats/tests/test_sync_timedb_roles.py`: The `sync_timedb_roles` thread role and `day_close` stage tuples: unique, kebab-case roles and snake_case stages, stage order, every listed role set in sync_timedb code, external roles only in the shared libraries, stdlib-only imports
- `hpcperfstats/tests/test_sync_timedb_roles_drift.py`: Every thread role call site (`set_thread_role`, `note_thread_start`, `thread_role=`, `thread_name_prefix=`, thread and writer `name=`, process titles, `set_log_role`) and every `day_close` stage call site (`_stage_mark`, `_stage_enter`, `_stage_exit`) uses a name from `sync_timedb_roles`; the four shared libraries keep their literals (`EXTERNAL_THREAD_ROLES`)
- `hpcperfstats/tests/test_sync_timedb_last_exit.py`: The `sync_timedb_last_exit` record: shutdown writes `stopping` then exit 143, run-once exits 0, boot exceptions record their code and reraise, a pre-flock exit leaves the record untouched, only the orchestrator writes it, the signal handler does no I/O, a leftover `stopping` or `running` record classifies as drain-killed or crashed, atomic writes, a failed write warns once and never masks the exit
- `hpcperfstats/tests/test_sync_timedb_*_harvest.py`: Absence of deleted leftovers: the retired file-state machine (`test_sync_timedb_leftover_harvest.py`), the always-0 ingest-timeout shells (`test_sync_timedb_ingest_timeout_harvest.py`), the removable-raw classify wrappers (`test_sync_timedb_h14_n5_harvest.py`)
- `hpcperfstats/tests/test_codon_exclude_parity.py`: Codon dynamic exclusion; kernel, bridge and IPC cases run on the host venv; the three real-pyext cases need a bake from this tree in `HPCPERFSTATS_CODON_PYEXT_DIR` and the free-threaded 3.14t (the host `.venv` is not, so they skip there)
- `hpcperfstats/tests/test_codon_parity_registry.py`: Lists every Codon/CPython twin implementation and its parity tests; fails on an unregistered Codon export, a NumPy reference without a twin, or a new direct CPython-parser call site
- `hpcperfstats/tests/test_codon_canonical_parity.py`, `test_listend_codon_divert.py`: Kernel source vs `IncrementalStatsParser`: legacy CTL/CTR decode, the resume `start_idx` gate (rows, marks, stamps), the `%jobs` arm across file-session windows, `proc`/`host_proc` rows, listend samples
- `hpcperfstats/tests/test_sentinel_parse_delta.py`, `test_codon_feed_delta_collapse_arc.py`: value sentinels through parse, delta, collapse and arc (CPython twin, then the same corpora against the Codon kernel source): bridge limit, chain breaks, restart headers, the `host_cpu_hw` build override, and ROTATED_OUT (-14) bridged outside the limit, at most `G - 1` in a row, broken by a job id change and bridged per row before the channel and CPU sums (`-k rotated_out`)
- `hpcperfstats/tests/test_codon_shared_runtime_in_process.py`: both baked kernels loaded in one free-threaded process, in either order, map one `libcodonrt.so` and one `libomp.so` from `/opt/hpcperfstats/codon_runtime` and stay correct under 16 concurrent threads (image only: `tests/run_dev_container_pytest.sh --ft`)

To run the real-pyext parity cases against a bake from this tree:

```bash
podman build --target codon-build \
  -t localhost/hpcperfstats-codon-build:parity \
  -f services-conf/pipeline_web.Dockerfile .
```

Then `podman cp` `/opt/hpcperfstats/.` into `test_runs/codon_parity`, so `codon_parse` keeps its sibling `codon_runtime`, and run:

```bash
D=/home/hpcperfstats/test_runs/codon_parity/codon_parse
T=hpcperfstats/tests
HPCPERFSTATS_CODON_PYEXT_DIR=$D tests/run_dev_container_pytest.sh \
  --ft $T/test_codon_canonical_parity.py \
  $T/test_codon_exclude_parity.py -q
```

The benchmark-path modules are in [Run sync_timedb benchmarks](../how-to/develop/run-sync-timedb-benchmarks.md#run-the-unit-harness).

### listend and accounting

- `hpcperfstats/tests/test_sync_acct.py`: Accounting ingest (`sync_acct_from_content`, restricted queues, bulk fallback, cache notify, dead-letter `--dead-letter-unimportable`, end-of-run dead-letter summary) with mocked ORM
- `hpcperfstats/tests/test_listend_drain.py`: RabbitMQ drain loop (ack/nack, empty queue) with mocked pika
- `hpcperfstats/tests/test_listend_dup_guard.py`: Raw-archive duplicate-sample guard: a run re-sent after newer samples is skipped, a mixed body appends only new samples, distinct same-second and same-timestamp-other-jid samples are kept, `$` rotation keeps the guard, stale-generation items are not archived, `listend dup_samples` counters (redelivered/fresh, stale acks, nacks)
- `hpcperfstats/tests/test_listend_archive_pool.py`: Host-affine archive worker pool: per-host FIFO, ack/nack only after durable archive, drop-mode DB submit off the consume thread (archive threads = 2 x `listend_amqp_consumer_count`)
- `hpcperfstats/tests/test_django_bootstrap.py`: `ensure_django()` thread safety: `django.setup()` runs once under a lock (concurrent listend DB threads), failures are not latched, reentrant calls no-op
- `hpcperfstats/tests/test_monitor_naming_resolve.py`: Dual-read probe order for `monitor_naming/resolve.py`
- `hpcperfstats/tests/test_monitor_analysis_typename_contract.py`: Monitor `stats_type.st_name` values vs the `canonical.py` lists (`INTEL_IMC_STATS_TYPES`, `ARM_IMC_STATS_TYPES`, `INTEL_CORE_PMC_TYPES_ORDERED`) and roofline peak rows; skips when monitor sources are absent

`hpcperfstats/tests/` also holds config parsing, service startup and health, cache, date, print and file-locking helpers, XALT models, API key mobile checks, and dbload `zstd` and row-builder helpers.
`hpcperfstats/tests/test_conf_parser.py` covers the absolute `get_metrics_pool_processes()` thread count, default `total_cores=40`, DB options, the sync and listend concurrency getters and the `metrics_backfill_*` getters.
`test_pg_connection_stats_command.py` runs the `pg_connection_stats` management command with a mocked DB connection and groups backends by `application_name`.
`test_pg_slot_budget.py` locks `estimate_django_pg_slot_peak()` (gunicorn x executor + listend + `metrics_pool` + ingest + `day_close` + reserve) and the 80% WARN against compose `max_connections=500`.

### update_metrics

- `hpcperfstats/site/lib/machine/tests/test_update_metrics.py`: Two-phase listing SQL (`test_jobs_queryset_listing_sql_omits_live_distinct_and_sha256`, `test_jobs_queryset_selects_jobs_dirtied_by_late_host_data`, `test_iter_date_listing_pks_runs_phase_a_then_phase_b`, `test_jobs_queryset_still_lists_artifact_only_via_phase_b`, `test_census_listed_avoids_live_distinct_and_fingerprint_sql`, `test_sliding_supplements_invoke_on_supplements_taken`); the backfill lane `test_backfill_*` (listing SQL, cursor, slot cap + fresh priority, skip/quiescence, failed-final, CLI + census); `test_main_sleep_after_runs_passes_in_process`, `test_main_default_runs_continuous_scheduler`, `test_public_ef_refresher_refreshes_and_records_stats`; one-shot `test_main_jid_*` / `test_parse_jid_cli_arg_forms`
- `hpcperfstats/analysis/metrics/tests/test_metrics_persist_provenance.py`: Version and coverage stamps, skip recorder, failed-final persist
- `hpcperfstats/analysis/metrics/tests/test_rotated_out_df_fold.py`: A Milan-like 8-channel DF host rotated in two perf groups goes through CPython ingest, which stores only sums over the channels read (`test_host_data_real_values_only`), and the `avg_mbw` fold, which counts intact-bridge -14 samples as valid and gives the full unrotated bandwidth; with broken bridges the samples stay partial-device gaps
- `hpcperfstats/analysis/metrics/tests/test_performance_rank_refresher.py`: The update_metrics Performance rank thread: the fill ranks every job newest first through `job_data`-only SQL, the reconcile lap rewrites only drifted rows, a failing jid is bisected out and logged once, the artifact persist refreshes the rank once, and the continuous scheduler starts and stops the thread
- `test_metrics_sample_persist.py`: `test_mark_jids_metrics_dirty_stamps_never_processed_jobs_outside_window`
- `hpcperfstats/site/lib/machine/tests/test_migrations.py`: `test_0043_*` migration checks (run through `tests/run_db_pytest_workflow.sh`)
- `hpcperfstats/tests/test_update_metrics_state_doc.py`: Drift guard for `docs/reference/update-metrics-state-machine.md`
- `hpcperfstats/tests/test_update_metrics_db_offload_medium_confidence.py`: Compose: DB oracles for metrics DB offloads (`job_arc` SQL bucket drop, live distinct PL/pgSQL, large-job time-slot COPY per host per slot, `jid_table` index probes, plot sum function, bounds `time__lt` slices); needs migration `0034_metrics_host_data_sql_functions`
- `hpcperfstats/site/lib/machine/tests/test_update_metrics_telemetry_coverage.py`: Window-coverage readiness helpers and legacy fallback (mocks)
- `hpcperfstats/site/lib/machine/tests/test_update_metrics_telemetry_coverage_compose.py`: Compose: defer->ready when early `host_data` is inserted
- `hpcperfstats/site/lib/machine/tests/test_update_metrics_backfill_compose.py`: Real PostgreSQL backfill lane in the dev container ([Verify the backfill lane](../how-to/develop/diagnose-update-metrics.md#verify-the-backfill-lane))
- `test_update_metrics_architecture_contract.py`: Rejects metrics process pools, SIGALRM, process-only timers and zombie reaping, process-worker titles and retired recycle INI keys; requires `configure_blas_thread_env()` before Django and numpy-pulling imports
- `tests/pipeline_e2e/test_full_ingest_pipeline.py`: Compose, opt-in (`HPCPERFSTATS_PIPELINE_E2E=1`, `tests/run_pipeline_e2e_workflow.sh`): monitor-shaped payloads through RabbitMQ, `listend`, `sync_timedb` and `update_metrics` with full metrics catalog coverage (`test_full_rabbitmq_ingest_metrics_pipeline`); value sentinels stored as codes with `host_sentinel_summary` runs (`test_sentinel_values_ingest_end_to_end`); an archived Intel `cpu_counter_mode fit` capture stores DISABLED (-12) on the 8 `fp_arith_inst_retired_*` lanes with no delta or arc, leaves the precision metrics `None` with the not-collected reason and code `-12`, and keeps `avg_flops` from `fp_ops_retired` (`test_fit_mode_capture_stores_disabled_and_keeps_total_flops`); Intel and Grace `cpu_counter_mode reduced` captures with one PMU_CONTENDED (-13) CPU sample mark the -13 side run and keep the full `avg_flops` (the contended sample and the next are gaps, in the fold and in the Summary per-sample FLOP sum), with the Grace precision / int metrics not collected (`test_reduced_mode_capture_with_contended_cpu_keeps_total_flops`, `test_grace_reduced_capture_disables_precision_and_keeps_flops`)

`hpcperfstats/analysis/metrics/tests/` holds the metrics, plot and gen unit tests (summary and roofline behavior, roofline peak inference from `host_data.type` schema keys, hover tooltips, shared job-window parsing, Bokeh embed sizing).
Notable modules:

- `test_add_node_power_est_column.py` locks vectorized Summary `node_power_est_w` against the frozen iloc priority chain.
- `test_metrics_telemetry_bounds.py` locks `telemetry_first_time` / `telemetry_last_time` persistence during metrics batch writes.
- `test_per_interval_rate.py` covers node-imbalance variants (DRAM, LNET, GPU util/tensor) and GPU peak helpers.
- `test_job_for_metrics.py` and `test_summaryplot_no_data.py` cover metrics and summaryplot edge cases.
- `test_job_metric_display_labels.py` and `test_metrics_add_arrays.py` cover the test copy of the Job detail short labels (`job_metric_short_labels.py` in the same directory; the SPA `jobMetricDisplayLabels.ts` owns the labels) and small `metrics.py` helpers.
- `test_bokeh_job_embed.py` is a pure-Python unit test for `bokeh_job_embed.figure_embed_kw` (no Django).
- `test_power_efficiency_metrics.py` covers the power and efficiency job metrics (`cpu_gflop_per_wh`, `gpu_gflop_per_wh`, `gpu_clock_reasons_or`, the five `gpu_thr_*_pct`, `gpu_pcie_replays`, `cpu_flop_peak_pct`) on closed-form columnar fixtures.
- `test_bitwise_or_reduce.py` checks the Codon `bitwise_or_reduce_c` against the NumPy twin and `FrameIndex.bitwise_or_by_event` (Codon cases need the baked kernel; run with `HPCPERFSTATS_CODON_METRICS_REQUIRED=1` in the dev container).
- `test_power_efficiency_plot.py` builds the Power Usage and Efficiency figures from empty and full rows with plain-number axes and hovers.

Listing runs in two phases.
Phase A `_jobs_queryset` keyset pages omit correlated `live_distinct` `host_data` aggregates and the plot/detail `encode(sha256...)` fingerprints; they use cheap `md_count` / `stale_null` over current catalog metric names, gate failures and the `metrics_dirty_at` stamp, which `sync_timedb` ingest sets via `mark_jids_metrics_dirty` and the metrics persist clears.
Phase B `_jobs_queryset_artifact_catchup` plus `_page_rows_needing_artifact_refresh` lists artifact-only jobs by a cheap existence check, then bounded page fingerprint checks; the empty-pass `listed=` census uses Phase A only.

The columnar parity tests are in [Diagnose update_metrics](../how-to/develop/diagnose-update-metrics.md#check-columnar-parity).

### Web and API

`hpcperfstats/site/lib/machine/tests/` holds the Django and web tests: ORM, query and update helpers, job detail file-system llite vs NFS fallback, security headers, API and misc endpoints, SPA rendering, and page and browser end-to-end tests.

- `test_api_helpers.py`, `test_api_view_matrix.py`, `test_api_coverage_gaps.py`, `test_api_misc.py`, `test_api_coverage_closure.py`: Host-side `api.py` helper and view coverage with mocks and the LocMem cache (cache invalidation, `host_plot`, job monitor, `sacct_ingest`, `job_detail`, `job_plots`); together they hold 100% line coverage ([Measure coverage](../how-to/develop/run-tests.md#measure-coverage))
- `test_type_detail_api.py`: Type-detail `host_data` ORM SQL does not reference `jid` (job scope is start and end time plus accounting hosts), with `django_db(databases=[])`
- `test_oauth2.py`, `test_test_login.py`, `test_cache_middleware.py`, `test_renderers.py`, `test_update_xalt.py`: OAuth helpers, dynamic cache TTL middleware, JSON NaN sanitization, the XALT log script loop
- `test_metrics.py`: `test_job_metric_short_labels_cover_catalog`: every `job_metrics_catalog_entries()` metric has an entry in the test copy `analysis/metrics/tests/job_metric_short_labels.JOB_METRIC_SHORT_LABELS` (parity with the frontend short-label map)
- `test_job_plot_artifacts.py`: Gzip-serialized Bokeh `json_item` persistence (`job_plot_artifact`), fingerprinting and invalidation (needs Postgres)
- `test_public_api.py`: Anonymous `GET/POST /api/pub/cluster-dashboard/` with `django_db(databases=[])` and mocks
- `test_public_metrics_artifacts.py`: EF formula checks under `machine_unit_mock`; refresh and invalidate rows need Postgres (`HPCPERFSTATS_COMPOSE_NETWORK=1`)
- `test_job_list_performance_summary.py`: Job list `performance` labels and `sort_rank`, and ORM `performance_sort_rank` ordering vs `summarize_performance()`
- `test_job_list_performance_rank_column.py`: Postgres: the stored `job_data.performance_sort_rank` equals the live rank for ranks 0-6, metrics persist / failed-final / window-gate writers refresh it on commit, sort and filter SQL carries no fingerprint, unranked jobs sort last both ways and match no filter, `EXPLAIN` uses `job_data_perf_group_asc_idx` / `job_data_perf_group_desc_idx`, and the Unranked badge
- `test_query_utils.py`: The `get_job_list_order_by` allowlist (`performance_sort_rank`; `has_metrics` is rejected); `/api/jobs/` entries expose `performance`, sorted with `order_by=performance_sort_rank` or `-performance_sort_rank`
- `hpcperfstats/site/lib/machine/tests/test_job_detail_staff_sample_count.py`: Staff-only `staff_metrics_distinct_time_count` and `job_data.sample_count` on `job_detail` JSON (mocked ORM)
- `hpcperfstats/site/lib/machine/tests/test_job_data_jid_length.py`: `machine_unit_mock`: `job_data.jid` `max_length` is 512 and the logged heterogeneous JobIDs are longer than 32; compose: Postgres `bulk_create` of the logged 36-character jid
- `test_valkey_cache_live.py`: Django `ValkeyCache` against live Valkey when `HPCPERFSTATS_PYTEST_LIVE_VALKEY=1`; otherwise skipped
- `hpcperfstats/site/lib/machine/tests/test_web_pages_e2e.py`: Compose PostgreSQL page tests (the web workflow sets `HPCPERFSTATS_COMPOSE_NETWORK=1` and runs `manage.py migrate --noinput` first)
- `hpcperfstats/site/lib/machine/tests/test_web_pages_browser_e2e.py`: Playwright: Django stub server, and the `/machine/*` and `/pub/*` SPA shells return 404 from WSGI per the nginx ownership contract; with the Next static export served for `/machine/` and `/static/` and `/api/` sent to WSGI with a real session, the Power Usage and Efficiency deep link and its Staff actions entries for staff and non-staff on desktop and mobile, with the top bar neither overlapping the logo nor scrolling sideways (skips until `npm run build` has exported the page)
- `test_api_power_efficiency.py`: Staff `GET /api/power_efficiency/`: the automatic bucket rule, ISO weeks and calendar months in the site time zone, partial buckets, proration of node-hours and energy over overlapped buckets, energy and node-hour weighting, distinct-host capacity with short and full names counted once, the throttle mask source, 401 / 403 / 400 bands, the days clamp and no `host_data` read (bucket tests on the host; the aggregate tests need PostgreSQL through `tests/run_db_pytest_workflow.sh`)
- `test_power_efficiency_openapi_wire_contract.py`: Compose PostgreSQL: every section's real response, Bokeh `json_item` included, validates against the OpenAPI serializer of that section
- `test_bokeh_job_list_embed_browser_e2e.py`: Bundled Bokeh in the Next-built static tree; fixtures in `hpcperfstats/site/frontend/test/fixtures/`
- `test_health_endpoints.py`: `/healthz` shallow and internal only, staff `/api/health/ready/` with 503 when a mocked dependency fails
- `test_client_error_endpoint.py`: `POST /api/client-error/` authentication, CSRF, throttle, 4 KiB cap, one sanitized log line, nothing stored
- `test_csp_report_logging.py`: `csp_report` bounded body read, both report formats, rate-limited log lines, no input reflection
- `test_server_timing_middleware.py`, `test_request_id_logging.py`: `Server-Timing` on `/api/` responses; the nginx request id on Django log records, only when well formed
- `test_session_build_identity.py`: Staff-only `build` (commit, build time, migration head) in `GET /api/session/`
- `test_admin_monitor_archive_space.py`: Admin Monitor `section=archive_space`: the published space forecast, null when it is absent or old, staff only, wire shape against OpenAPI
- `test_admin_monitor_data_quality.py`: Admin Monitor `section=data_quality` (Q1-Q4) statements, bounds and classification with mocked SQL
- `test_admin_monitor_telemetry_health.py`: Admin Monitor `section=telemetry_health` payload and findings, the scan budget (each statement capped at what is left of it, partial results with `scan_incomplete` when it runs out, the budget below the nginx `proxy_read_timeout`) and the sentinel run shares with mocked SQL

### Frontend and tools

Vitest picks up `*.test.{ts,tsx}` / `*.spec.{ts,tsx}` under `src/` and `app/`, plus `scripts/**/*.test.ts` and `test/**/*.test.{ts,tsx}` (`vitest.config.ts`); `test/vitest/setupTests.ts` stubs `HTMLElement.prototype.scrollIntoView` for jsdom.

- `src/api.test.ts`: fetch, CSRF and 401 paths
- `src/views/__tests__/Search.test.tsx`: Browse-by-time Calendar tab first and selected by default
- `src/views/__tests__/JobList.test.tsx`: Narrow-viewport Jobs/Charts tab behavior
- `src/views/__tests__/JobDetail.test.tsx`: Job data inner tabs, including per-plot tabs (Summary, Heatmap, rooflines) before Bokeh assertions, progressive plot loading, single- vs two-table metrics layout
- `src/components/LayoutPub.test.tsx`: Public `/pub/` navbar: branding, cluster label, Login to see individual job data -> `login_prompt?next=/machine/`
- `src/views/__tests__/PageClusterDashboard.test.tsx`: Yearly period keys before monthly after a grouping switch, the loading state, interactivity during refetch
- `src/views/__tests__/PowerEfficiency.test.tsx`, `src/hooks/use-power-efficiency.test.ts`: The staff Power Usage and Efficiency page (loading, empty, error and staff-required states, lazy sections, decoded GPU clock event reasons, sorting, window and bucket controls, jest-axe) and its per-section hook (request parameters, lazy fetch, `initialLoading` and `sectionBusy`); the wire bodies of every section come from `test/vitest/test-utils/power-efficiency-wire.ts`, which the wire audit (`test/wire-audit/wire-audit-cases.ts`) also uses
- `hpcperfstats/tests/test_gpu_clock_reasons_parity.py`: The Python DCGM clock event reason table in `hpcperfstats/lib/gpu_clock_reasons.py` equals the SPA table in `src/utils/gpuClockThrottleReasons.ts` (bits, labels, blank threshold)
- `src/components/ExtendedSearch.test.tsx`, `src/utils/normalize-job-list-histogram-entry.test.ts`, `src/utils/table-sort-a11y.test.ts`, `src/utils/job-list-route-title-context.test.ts`, `src/utils/jobMetricDisplayLabels.test.ts`, `src/utils/useDocumentTitle.test.ts`: Extended search, histogram entries, sortable-table a11y, route titles, short labels for the job-level metrics table, document titles

`hpcperfstats-tools/tests/` covers the client CLI and API helpers: `test_api_client.py`, `test_api_auth_headers.py`, `test_job_dataframe.py`, `test_sacct_gen_security.py` (redirects; the API key is cached only after an accepted ingest), `test_config.py` (INI `base_url`), `test_api_key_cache.py` (`~/.hpcperfstats-api` parsing) and `test_jobstats_cli.py` (`jobstats` formatting and `main()` exit codes).
Run them from `hpcperfstats-tools` with `python -m pytest`.

### Verification workflow guards

- `hpcperfstats/tests/test_compose_project_lock.py`: `tests/lib/compose_project_lock.sh` makes a second workflow on the same project exit `75` naming the holder pid; other projects do not block; the lock releases when the holder exits; `HPCPERFSTATS_COMPOSE_LOCK_WAIT_S` waits and then acquires; a child of the holder reuses the lock; the production project `hpcperfstats` never locks
- `hpcperfstats/tests/test_claude_hooks_heavy_runs.py`: `.claude/hooks/hook_heavy_runs.py` classifies full compose workflows, the full `scripts/run_tests.py` suite and the Codon bake as heavy (and `grep`, `cat`, `-m pytest` and test-file runs as light), denies heavy runs to subagents except targeted `run_db_pytest_workflow.sh` / `run_web_e2e_workflow.sh -- <TEST_FILES>`, denies a second full run of one class per session unless `HPCPERFSTATS_RERUN_REASON` is set, and is wired as a PreToolUse Bash hook in `.claude/settings.json`

### Deployed-site smoke

`tests/site_smoke/` is the `site_smoke` harness package that runs inside the smoke container against the live site ([Run the deployed-site smoke test](../how-to/operate/run-deployed-site-smoke.md)); `tests/run_site_smoke.sh` is its host wrapper.
`page_map.json` maps every SPA view to its URL pattern, ready signal and suspect files, and the coverage gate fails a run (`COVERAGE-UNCOVERED-<X>`, exit 3) when a route template or page-map view has no registered check.
Host tests import the package through `hpcperfstats/tests/site_smoke_import.py`.
Every module below is a host test unless it says compose or opt-in.

- `test_site_smoke_registry.py`: Check decorator, tier selection, run loop, module loading
- `test_site_smoke_routes.py`: Coverage gate, route snapshot drift, `DEPLOY-IMAGE`, smoke settings
- `test_site_smoke_page_map.py`: `page_map.json` views equal the SPA routers (`machine-route-params.ts` plus the pub views)
- `test_site_smoke_frontend_contract.py`: Every selector, `data-*` attribute, h1 and placeholder the harness waits on exists in the SPA
- `test_site_smoke_policy.py`: Tiers and caps, limiter, retry and `flaky`, budgets (per-section Admin Monitor route budgets, direct `?section=` answers graded by their section budget, the `hang_timeout_s` read timeout), record-only mode
- `test_site_smoke_report.py`: Report schema, exit codes with `n/a` and `skipped`, paste blocks, own-host refusal, 0700 report dir
- `test_site_smoke_redaction.py`: No secret value survives into a written artifact
- `test_site_smoke_stdin_frames.py`: Stdin frame parsing and the stdout protocol (minted key)
- `test_site_smoke_preflight.py`: Own host, public path and proxy fallback, OAuth callback, commit
- `test_site_smoke_auth.py`: Role jars, non-staff mint order, `--remint`, session expiry; holds the `FakeSite` auth emulation the other auth-layer modules use
- `test_site_smoke_checks_misc.py`: `AUTH-*` checks, anonymous matrix, proxy mapping, profiles
- `test_site_smoke_tools.py`: The `tools` part: every `TOOLS-*` check and its failing case, part selection, visible-job picks, the key never in argv, temp cleanup
- `test_site_smoke_api.py`: API role expectations, OpenAPI shapes, edge statuses, `API-POWER-EFFICIENCY-SECTIONS` (every section, shape, route budget), Admin Monitor `?section=` matrix answers graded by their section budget
- `test_site_smoke_cache_cross_role.py`: `CACHE-CROSS-ROLE` nonce URL, request order, `Vary` identity detection
- `test_site_smoke_access_scope.py`: `ACCESS-OBJECT-SCOPE` and `ACCESS-STAFF-403`
- `test_site_smoke_edge.py`: Header, cookie, TLS, robots and SPA asset predicates, `/healthz` hidden
- `test_site_smoke_browser.py`: Browser and a11y predicates (including `BROWSER-ADMIN-SCAN-INCOMPLETE` for a partial-scan Admin Monitor answer), plus headless Chromium against fixtures under an enforced CSP
- `test_site_smoke_sampler.py`: Seed determinism, ranges, page picks, empty data
- `test_site_smoke_consistency.py`: C and T cross-check predicates and their I/O wrappers, including the `C15` Power Usage day bucket against the database
- `test_site_smoke_fault_layer.py`: `fault_layer` classification and the whitelisted read-only truth executor
- `test_site_smoke_constant_parity.py`: The harness cache identity header equals `cache_middleware.CACHE_IDENTITY_HEADER`; the harness Power Usage sections equal `api_power_efficiency.SECTIONS`; the SPA `REQUEST_ID_RE` in `request-id.ts` accepts exactly the ids `sanitize_request_id` keeps; the Admin Monitor section bounds in `policy.py` equal the product server bounds (the telemetry-health scan budget, the host-stats and data-quality statement timeouts), and every section maps to the `section` its `AdminMonitor.tsx` panel requests
- `test_site_smoke_quality.py`: Q1-Q4 predicates, record-only mode, Admin Monitor data-quality agreement and its section budget, `PERF-RANK-COVERAGE` (graded), `ARCHIVE-SPACE-ALERT` (graded), `DEPLOY-MIGRATIONS`
- `test_site_smoke_truth_sql.py`: Compose: every truth, sampler, drill-down, `C15` power day bucket, Q1-Q4 and Performance rank SQL template on the real Timescale schema within the timeout (`tests/run_db_pytest_workflow.sh`)
- `test_site_smoke_readonly_db.py`: Compose: a write through the smoke DB session fails, also after a forced reconnect (`tests/run_db_pytest_workflow.sh`)
- `test_run_site_smoke_wrapper.py`: `tests/run_site_smoke.sh` with stubbed podman tools: refusals, flock, image rebuild on label mismatch, secrets on stdin only, minted key 0600, SELinux bind option, log merge, timeout, exit code, the per-run staff key (minted under `--non-interactive`, sent on stdin only, revoked on success, failure, timeout and abnormal exit, non-staff fallback when the mint fails)
- `hpcperfstats/site/lib/machine/tests/test_site_smoke_staff_key_command.py`: Compose: the `site_smoke_staff_key` management command (mint flags and expiry, TTL bounds, audit lines without the key, bounded purge of old `site-smoke-staff` rows only, revoke of own keys only), keys rejected after revoke and expiry, and a `site-smoke-staff` session that ends with its key while other API-key sessions keep theirs (`tests/run_db_pytest_workflow.sh`)
- `test_compose_site_smoke_profile.py`: `site_smoke` only under profile `smoke`, no ports, `depends_on` or `build`, read-only harness and key dir, Dockerfile `FROM` the `WEB_IMAGE` arg
- `test_site_smoke_image_build.py`: Opt-in (`HPCPERFSTATS_SMOKE_IMAGE_BUILD=1`, needs podman): a real build of `services-conf/site_smoke.Dockerfile` on the local web image and a Chromium launch inside it
- `test_playwright_axe_collect.py`: `collect_axe_violations` with `wcag22aa` under an enforced strict CSP (skips without Chromium)
- `test_a11y_smoke_paths.py`: Every `_AXE_SMOKE_PATHS` entry routes to a real SPA view, not PageNotFound
- `test_proxy_ssl_fixture_san.py`: The compose proxy TLS fixture verifies strictly for the self-test hostname, and the test overlay example carries the alias
- `test_site_smoke_hourly_removed.py`: No hourly site smoke systemd unit ships; the site smoke runs at deploy time and at the T1 and T2 follow-ups through `tests/run_deploy_smoke.sh`
- `tests/pipeline_e2e/test_site_smoke_selftest.py`: Self-test: the real wrapper with the hidden `--project`, `--ca-file`, `--allow-foreign-host` and `--no-oauth` flags against the seeded compose test project, DB truth on; expects no fail and only documented warns; run on the host by phase 2 of `tests/run_pipeline_e2e_workflow.sh`
- `test_pipeline_e2e_workflow_seed.py`: Host, no DB: runs the phase 2 seed Python of `tests/run_pipeline_e2e_workflow.sh` against recording fakes; the seeded job `pipeline_e2e_j01` ends inside the `PERF-RANK-COVERAGE` window and the seed stores its rank with `refresh_job_performance_rank` after writing the row, so the self-test grades that check on a stored rank

### sync_timedb live smoke

`tests/sync_smoke/` is the `sync_smoke` harness package (`python3 -m sync_smoke analyze|suite`) that runs in a one-shot container on the running pipeline image, bind-mounted read-only from the checkout.
`tests/run_sync_timedb_smoke.sh` runs one tier (`t0`, `t1` or `t2`): it captures the pipeline log and `collect_facts.py` state facts read-only, then runs `analyze`.
`tests/run_daemon_smoke.sh --daemon listend|metrics` runs one listend or update_metrics tier the same way into `<DEPLOY_DIR>/<DAEMON>_t<N>/`: `pipeline.log` with `log_capture_end`, `facts.json` from the `facts_bundle` collector, for listend `rabbitmq_queues.txt` and `rabbitmq_queues.rc` (the exit status of `rabbitmqctl list_queues` in the `rabbitmq` service under `timeout`), then `python3 -m <DAEMON>_smoke.analyze`; harness errors are `LISTEND-HARNESS-*` / `METRICS-HARNESS-*`.
`tests/run_deploy_smoke.sh` is the deploy suite: per tier the parts site, sync, listend and metrics, each its own process, the pipeline log captured once per tier into `pipeline_t<N>.log` and handed to the three daemon parts (`--pipeline-log`), T1 and T2 scheduled as `systemd-run` timers, state in `test_runs/deploy_smoke/<DEPLOY_ID>/` (`suite.json` schema 2: per tier a `parts` dict keyed by part name, a tier's exit is its worst part's); after a tier, when no tier of the deploy is scheduled or running, it renders `digest.md` with `tests/check_deploy_smoke.sh` (output in `digest.log`; a failed render is one `WARN HARNESS-DIGEST` line and leaves the exit), and `--status` prints the digest path.
The wrappers exit 0 pass, 1 warn or skipped, 2 fail, 3 harness error.
`tests/check_deploy_smoke.sh` is the operator digest: it renders every `<part>_t<N>/report.json` of one deploy with `python3 -m smoke_core.digest` (`tests/smoke_core/digest.py`) in a one-shot container and prints a bounded summary ending in `deploy-smoke-digest: exit=<N> deploy_id=<ID> digest=<PATH>`.
They source `tests/lib/deploy_smoke_common.sh`, the one copy of the pipeline identity (`podman inspect` StartedAt and image), the SELinux bind option, the harness container argv (every harness package under `tests/` mounted read-only: `sync_smoke`, `site_smoke`, `smoke_core`, `listend_smoke`, `metrics_smoke`), the pipeline log capture, the shared smoke lock and the `suite` helpers behind `--status`.
Host tests import the package through `hpcperfstats/tests/sync_smoke_import.py`, which also exports `FIXTURES_DIR` for `tests/sync_smoke/fixtures/` (`hpcperfstats02_window.log`, a real pipeline log window used for calibration, and `synthetic_indicators.log`, synthetic Group E lines).
Every module below is a host test in `hpcperfstats/tests/` unless it says otherwise.

- `test_sync_smoke_logparse.py`: `podman logs --timestamps` lines become typed records: kind precedence, order-free tokens (first repeated key wins), timestamp forms, role prefixes, forbidden lines over their base kind, the real fixture window, fixtures kept small
- `test_sync_smoke_signatures.py`: The signatures table: unique upper-kebab ids, valid fields, each example parses to its kind, doc anchors exist, code signatures are emitted and absent ones are not, `REMOVED_LINES` literals are gone from code, docs, rules and the table
- `test_sync_smoke_collect_facts.py`: `collect_facts.py` streamed as `python3 -I -` with paths from an `HPCPERFSTATS_INI` file or the CLI: temp-tree counts, facts schema, no Django, process census over a fake `/proc` (`--proc-root`) and real processes
- `test_sync_smoke_invariants.py`: Each state invariant fires on a crafted tree and stays quiet on a healthy one, with facts from the real collector
- `test_sync_smoke_components.py`: The component registry mirrors the thread roles, external roles, `day_close` stages and `JOB_KINDS_ALL`; every component names check ids that exist and evaluate it; an uncovered component is `SYNC-COVERAGE-<X>` (exit 3); known issues downgrade to info only until their expiry date; acknowledged items of one host and finding are info until expiry while any other item still fails, and the committed `acknowledged.json` loads
- `test_sync_smoke_tiers.py`: Every Group C tier check gets a pass, a warn or fail, a not-enough-data and (where it has one) a fallback case; `test_every_check_id_is_tested` keeps it in step with `tiers.CHECK_IDS`; `make_ctx` and the line builders are shared with the other `test_sync_smoke_*` modules
- `test_sync_smoke_baseline.py`: Deploy and tier dirs 0700, tier files 0600, the `YYYYMMDDTHHMMSSZ-<12 hex>` deploy id, a pipeline restart between tiers detected from `StartedAt`, the main start time, an `uptime_s` drop or a `boot_ready` line
- `test_sync_smoke_report.py`: `report.json` validates against `report_schema.json`, the exit code equals `site_smoke.report.compute_exit`, paste blocks fit `PASTE_WIDTH` without heredocs, fail and warn findings get a 0600 log excerpt
- `test_sync_smoke_analyze.py`: `python3 -m sync_smoke analyze` end to end without Django on a tier dir built like the wrapper leaves it; writes `summary.json`, `report.json` and `report.md` and prints `sync-smoke: exit=<N> report=<PATH>` last; an acknowledged day is info only for its `--host`, and a malformed acknowledge list is `SYNC-HARNESS-ACKNOWLEDGED` (exit 3)
- `test_sync_smoke_suite.py`: `suite.py` driven with the arguments `tests/run_deploy_smoke.sh` passes; `suite.json` validates against `suite_schema.json`; schema 2 records site, sync, listend, metrics and an unknown part with `--part`, a skipped part is exit 1, a part dir without `report.json` is exit 3, `--source-dir` and `--checkout-commit` are recorded, `suite.md` notes tiers a deploy kind does not schedule, a schema 1 `suite.json` loads and is saved as schema 2
- `test_run_sync_smoke_wrappers.py`: The sync and deploy suite wrappers with stubbed `podman`, `podman-compose`, `timeout`, `systemd-run`, `systemctl`, `flock` and a fake `tests/run_site_smoke.sh`, running the real `suite.py`: T0 waits without the lock, `HARNESS-BUSY`, capture since the previous tier, analyzer argv and exit, all four parts recorded with the worst exit, one tier-level log capture for the three daemon parts (from the previous tier's or an older checkout's `sync_t0` capture end; each part captures its own when it fails), a daemon part harness error leaves the other parts running, the digest rendered (with a fake `tests/check_deploy_smoke.sh`) only once no tier is open, a failed render as one WARN with the tier exit kept, the digest path in `--status`, T1 and T2 timers, superseded deploys, `--pre-deploy`, `--status`, `--print-deploy-id`, `--project`, private files under a loose umask
- `test_run_daemon_smoke.py`: `tests/run_daemon_smoke.sh` in the same stubbed checkout: argv of every podman, `podman-compose` and `timeout` call, the stdin bundle of each daemon, `rabbitmq_queues.rc` written on success, failure and timeout (124, 137), rabbitmq-watcher lines kept, the tier-level capture used as is or refused, the previous tier, exit passthrough, `LISTEND-HARNESS-*` / `METRICS-HARNESS-*` errors, private files under a loose umask
- `test_deploy_smoke_common_sh.py`: `tests/lib/deploy_smoke_common.sh` sourced in bash with stub `podman`, `getenforce` and `flock`: pipeline identity and its quiet failures, the bind option per SELinux mode, the harness mount list, the facts collector bundle and its failure on a missing file, the private deploy dir, the previous tier dir per part, the web build commit, the shared smoke lock, the log capture and the tier-level capture hand-over, newest deploy id, the saved-`suite.md` fallback; every wrapper sources it relative to its own path, the shared logic exists only in the lib, `bash -n` and shellcheck (when installed) on the lib and every wrapper
- `test_smoke_collector_base.py`: `tests/smoke_core/collector_base.py` (error dedup and 500-character cut, `guard` error and `SectionSkipped` skip, the capped JSON sidecar read: absent, valid, over cap, not an object, bad JSON) and the `facts_bundle` stdin program of the sync, listend and metrics collectors: file list per collector, one program with no redefined and no undefined names, doctests; the collectors' tests load their bundle through it
- `test_smoke_finding_anchors.py`: Every `doc:` tag a sync, listend or metrics report can emit (each check id and sub id, harness and coverage ids) and the site smoke `DOC_ANCHOR` resolve to an existing doc and, when the tag has a `#slug`, to one of its headings
- `test_smoke_digest.py`: `smoke_core.digest` on synthetic deploy dirs with site, sync, listend, metrics and an unknown part: discovery from the dir and `suite.json` (schema 2 and schema 1), findings grouped by part and id across tiers, doc anchors, coverage, trends, `threshold-margin` findings near their limit only, a corrupt or missing report and a missing `suite.json` are exit 3, `running-stale` tiers, printable LF output with capped lines, the 400-line / 40 KB bound and `--full`, the 0600 `digest.md`, `--report-dir`
- `test_check_deploy_smoke.py`: `tests/check_deploy_smoke.sh` in a copied checkout with stub `podman`, `systemctl`, `journalctl`, `git` and `id`, the renderer run on the host: no deploy is exit 0, four parts render with host facts and the worst exit, root runs list the tier units and filter the journal, a corrupt or missing report is exit 3, the recorded image as fallback renderer, the bash fallback when no renderer runs, `--report-dir`, bounded output and `--full`, usage errors, `bash -n` and shellcheck
- `test_smoke_core_logparse.py`: The shared log parser on a non-sync signature table, plus the `smoke_core` doctests; holds the `FAKE` daemon profile the other `test_smoke_core_*` modules share, so the core proves it holds no `sync_timedb` knowledge
- `test_smoke_core_report.py`: The shared report writer on a non-sync profile: title, paste block log prefix, component table and meta keys come from the `DaemonProfile`
- `test_smoke_core_registry.py`: The shared coverage gate: a silent component is a harness fail (exit 3), a too-early one is `skipped` with its reason, checks a deploy kind never schedules are one `info` `<PREFIX>-COVERAGE-NOT-SCHEDULED` finding
- `test_smoke_core_analyze.py`: The shared analyze driver on the fake daemon: parse, run the tier's checks, coverage gate, write `summary.json`, `report.json` and `report.md`, print `<STDOUT_TAG>: exit=<N> report=<PATH>` last
- `test_smoke_readonly_db.py`: `tests/smoke_core/readonly_db.py` with a scripted Django-like connection: the session is proved read-only before any query, a write probe that succeeds or fails for another reason refuses the session, a reconnect re-verifies
- `test_listend_smoke_signatures.py`, `test_metrics_smoke_signatures.py`: The listend and `update_metrics` signatures tables: shape, every code literal still emitted, every doc anchor present, `REMOVED_LINES` gone from code, docs and rules
- `test_listend_smoke_components.py`, `test_metrics_smoke_components.py`: The component registries mirror `LISTEND_THREAD_ROLES` / `UPDATE_METRICS_THREAD_ROLES` and the `ACTION_REQUIRED` kinds (read by AST); every component names checks that exist and evaluate it, or an `n/a:` reason; an uncovered component is `LISTEND-COVERAGE-<X>` / `METRICS-COVERAGE-<X>` (exit 3)
- `test_listend_smoke_checks.py`, `test_metrics_smoke_checks.py`: A pass and a fail per check, with logs built in the `[listend:<ROLE>]` / `[update_metrics:<ROLE>]` shape, and calibration regressions that must fail on the fault shapes pasted from production sites
- `test_listend_smoke_collect_facts.py`: The listend collector and `rabbitmq_facts.py` streamed as `python3 -I -` (`facts_bundle listend`), with a fake Valkey unix-socket server that records every RESP command; the `live_db_complete` section against a fixture archive and a fake host-second query (closed post-start segment choice, first and too-new samples skipped, incomplete, complete and absent samples, DB timeout, parse errors, skip reasons, no side-table mark writes)
- `test_metrics_smoke_collect_facts.py`: The metrics collector bundle (`facts_bundle metrics`): template shaping with a fake session, skipped sections, the last-exit section, and every DB section `skipped` when Django cannot load
- `test_listend_smoke_analyze.py`, `test_metrics_smoke_analyze.py`: `python3 -m listend_smoke.analyze` / `metrics_smoke.analyze` end to end without Django on a tier dir built like the wrapper leaves it; writes `summary.json`, `report.json` and `report.md` and prints `listend-smoke: exit=<N> report=<PATH>` / `metrics-smoke: exit=<N> report=<PATH>` last
- `tests/pipeline_e2e/test_sync_smoke_selftest.py`: Self-test: the real `tests/run_sync_timedb_smoke.sh` and `tests/run_deploy_smoke.sh` with the hidden `--project` flag (rootless, so T1 and T2 are recorded skipped) against the seeded test project's pipeline, the suite run with all four parts in `suite.json`; fails on exit 3, a `HARNESS-*` finding or a `SYNC-COVERAGE-*` gap; run on the host by phase 3 of `tests/run_pipeline_e2e_workflow.sh`

## Deploy and proxy contract tests

The rebuild scripts are in [Upgrade the stack](../how-to/operate/upgrade-the-stack.md#choose-a-rebuild-script) and the proxy contract is in [Compose services](compose-services.md#proxy); these tests lock them.

- `hpcperfstats/tests/test_scripts_shell_selftests.py`: Runs every `scripts/test_*.sh` self-test with `TMPDIR` under `/data`
- `scripts/test_rebuild_pipeline.sh`, `scripts/test_rebuild_full_site.sh`: Neither rebuild script writes the pipeline `memory.high` (`rebuild_pipeline.sh` builds `hpcperfstats-pipeline-refresh`)
- `scripts/test_rebuild_frontend_verify.sh`: `rebuild_frontend.sh` deploy helpers, the podman staged-volume path without `collectstatic`, and the SPA shell check under `machine/` and `pub/`
- `scripts/test_recreate_web_pipeline.sh`: `recreate_web_pipeline.sh` recreates `web` and `pipeline` through the compose frontend helpers, with no `logs -f`, `--tail` or bare `compose up`; then runs `scripts/test_rebuild_pipeline.sh`
- `hpcperfstats/tests/test_rebuild_deploy_smoke.py`: `rebuild_pipeline.sh` and `rebuild_full_site.sh` with fake tools run the real `tests/run_deploy_smoke.sh --pre-deploy` before the build and start the T0 unit after it; a missing key on a TTY mints before the build, a stored key is reused, non-root or a missing script warns once and skips, a failing smoke keeps the rebuild status, a failed full-site up verify runs no T0, `--pre-deploy` supersedes open schema 1 and schema 2 suites
- `hpcperfstats/tests/test_rebuild_proxy_script.py`: `scripts/rebuild_proxy.sh` with a fake podman: build while the old proxy serves, recreate only `proxy`, image id and `nginx -t` checks
- `hpcperfstats/tests/test_no_custom_pgo.py`: No custom Clang profile-guided bake surface; CPython uses upstream `--enable-optimizations`
- `hpcperfstats/site/hpcperfstats_site/tests/test_spa_static_root_heal.py`: `spa_static_root_heal` fingerprint sync when `machine/index.html` sha256 diverges
- `hpcperfstats/tests/test_valkeywait.py`, `hpcperfstats/site/hpcperfstats_site/tests/test_collectstatic_ignore_map.py`: `django_startup.sh` `collectstatic --noinput --clear`; `HPCStaticFilesConfig` omits `*.map`
- `hpcperfstats/site/hpcperfstats_site/tests/test_compress_static_sidecars.py`: `compress_static_sidecars` Brotli/Gzip siblings for `brotli_static`/`gzip_static` after collectstatic and heal (`copy-next-export` does not compress)
- `hpcperfstats/site/hpcperfstats_site/tests/test_staticfiles_ram_publish.py`: `staticfiles_ram_publish` mirrors `STATIC_ROOT` and `MEDIA_ROOT` onto tmpfs `staticfiles_ram` / `media_ram`
- `test_proxy_dockerfile_source_builds_nginx_with_pinned_deps`: The source-built nginx 1.31.x proxy image and its pinned libraries
- `hpcperfstats/tests/test_write_nginx_proxy_allowed_hosts_include.py`: `hps-proxy-allowed-hosts.inc` from `[DEFAULT] server=` via `services-conf/parse_hpcperfstats_proxy_hosts.py` and `write_nginx_proxy_allowed_hosts_include.py`
- `hpcperfstats/tests/test_write_nginx_api_route_allowlist_include.py`: `nginx-api-route-allowlist.inc` from `write_nginx_api_route_allowlist_include.py` matches `EXPECTED_ROUTE_TEMPLATES`; catch-all `location /api/ { return 404; }`
- `test_nginx_proxies_django_root_routes_by_exact_match_only`, `test_probe_paths_under_real_api_routes_not_covered`: Every Django location is an exact `=` match or an anchored `~ ^...$` regex
- `test_nginx_rejects_non_normalized_raw_uris_before_location_match`: The server-level `$request_uri` guard, so probes like `//oast.me//..` never match `location = /`
- `hpcperfstats/tests/test_write_nginx_resolver_include.py`: OCSP resolver include generation
- `hpcperfstats/site/hpcperfstats_site/tests/test_nginx_static_wsgi_contract.py`: The Django `Client` (WSGI) never resolves `STATIC_URL` paths or SPA shells: 404 for `/static/`, `/machine/`, `/pub/` and `/robots.txt`; edge HSTS and framing headers; OCSP and CSP includes (`/machine/` and `/pub/` include `nginx-csp-{machine,pub}-report-only.inc`, never an enforcing CSP); the hybrid compression location split, allowlist snapshots
- `hpcperfstats/site/hpcperfstats_site/tests/test_csp_report_endpoint.py`: The CSP report endpoint accepts a POST without a CSRF token
- `hpcperfstats/tests/test_nginx_request_id_contract.py`: nginx sends its own request id to Django and the client and logs it as `rid=` (`combined_request_id`)

## Image build contract tests

`services-conf/pipeline_web.Dockerfile` builds from `debian:trixie` (`python-build`) and `debian:trixie-slim` (`hpcperfstats-base`); [Architecture](../explanation/architecture.md#runtime-image) explains the runtime image.
The build itself fails unless, on both ABIs, `numpy.show_config(mode="dicts")` mentions MKL after the numpy, numexpr and pandas installs and `numexpr.use_vml is True`; it also checks `ldd ... | grep libjemalloc` on each interpreter and that CPython `_zstd` links `/opt/zstd` and reports a `1.6.` version.

- `hpcperfstats/tests/test_dockerfile_python_deps_cache.py`: `python-dateutil` pinned in `project.dependencies` and installed with the rest wheel layer
- `test_dockerfile_mkl_source_stack.py`: numpy source build (`-Dblas=mkl`, `-Dlapack=mkl`, `cpu-baseline=native`), numexpr with Intel VML via an injected `site.cfg` and an unversioned `libmkl_rt.so` symlink for GNU ld, pandas and brotli against pip Intel MKL; numexpr and pandas install with `--no-deps` so pip cannot swap in a manylinux OpenBLAS numpy
- `test_dockerfile_jemalloc_cpython.py`: Both CPython builds (GIL `/opt/python3.14`, symlinked into `/usr/local/bin`, and free-threaded `/opt/python3.14t/bin/python` under supervisord) link jemalloc; `hpcperfstats-base` writes `/etc/ld.so.preload` and sets `ENV LD_PRELOAD` to `/opt/jemalloc/lib/libjemalloc.so.2`
- `test_dockerfile_pyspy.py`: py-spy in the image
- `test_pyproject_image_build_extra.py`: pandas meson needs `versioneer[toml]` from the `image-build` extra (`--no-build-isolation`)

Both CPython builds use upstream `--enable-optimizations` plus the `-march=native` ThinLTO flags from `services-conf/bake_clang_flags.sh`, with zlib-ng under `/opt/zlib-ng` (`ZLIB_COMPAT`) and zstd under `/opt/zstd`.
Build on the deployment architecture, because `-march=native` is not portable.
Container `python3` is the GIL interpreter, not the ingest interpreter.

## Frontend coverage

- Pages: Every view in `src/views/` has a test under `src/views/__tests__/`
- Components: Every top-level component in `src/components/` is exercised; `FilterMultiCombobox`, `LayoutRouteChromeReset` and `NavLink` only through other components' tests
- Hooks: Most of `src/hooks/` is fully line-covered; `useFocusTrap` and several `/pub/` and session hooks are only partly covered, and `use-pub-dashboard` / `use-test-login-user` are not exercised
- Utils: Catalog and drift guards for search params, metric labels, monitor events
- Config: `src/api-paths.ts`
- robots.txt: `hpcperfstats/tests/test_public_robots_js_registry.py` parses the `PUBLIC_ROBOTS_ALLOW_PREFIXES` list in `scripts/generate-robots-txt.mjs` and runs the script with `node` (skipped without `node`) to check the body the web E2E tests expect
- A11y: `axeSeriousViolations()` in `Layout` (including Extended Search open), `JobList` (including the charts tab with histograms), `JobDetail`, `Search`, `PageApiKey`, `PageTestLogin`, `AdminMonitor`, `ExtendedSearch` (dialog shell) and `HistogramThumbnails` (thumbnail and open popover); new or materially changed page shells extend this set

## Pre-merge matrix

| Change touches                     | Minimum run                                                                                      |
| ---------------------------------- | ------------------------------------------------------------------------------------------------ |
| Pure Python utils / dbload helpers | `python scripts/run_tests.py --no-django` + targeted module                                      |
| Django API / machine models        | Host mock tests + `tests/run_db_pytest_workflow.sh` if DB semantics change                       |
| Ingest / archive / metrics         | Compose db pytest + contract tests; stall-related changes add the sync_timedb regression battery |
| Web UI / routes                    | Vitest + `tests/run_web_e2e_workflow.sh`                                                         |
| Metrics catalog / monitor types    | Unit + pipeline E2E when payloads change                                                         |

Before merging a change that spans layers, run [the complete check](../how-to/develop/run-tests.md#run-the-complete-check).
