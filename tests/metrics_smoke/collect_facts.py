"""Read-only update_metrics DB facts collector, streamed into the pipeline.

The metrics wrapper concatenates the shared collector base, the shared
read-only session module and this file into one program
(``facts_bundle metrics`` in ``tests/lib/deploy_smoke_common.sh``) and
pipes it into the running pipeline container, so nothing is written into
the container::

  facts_bundle metrics | podman exec -i -u hpcperfstats <pipeline> python3 -I -

``-I`` drops ``PYTHONPATH`` and the script directory from ``sys.path``; the
only project code reachable is the installed ``hpcperfstats`` package.
Django is set up the way the pipeline daemons do it
(``django_bootstrap.ensure_django``, which runs ``django.setup()``) before
the first query. ``METRICS_CONTRACT_VERSION``,
``METRICS_FAILED_FINAL_REASON`` and the window-coverage gate-failure marker
``INSUFFICIENT_DATA_FOR_METRICS_PROCESSING`` are imported from
``hpcperfstats.analysis.metrics.lib.metrics``, the module the
``update_metrics boot_ready`` line reads ``contract=`` from (Django-safe
after setup; it pulls numpy and the columnar package, about a second).

Concatenation contract (``collector_base.py`` and ``readonly_db.py``
docstrings): no ``from __future__`` import, and no top-level name that
either module defines, except re-imports of the same object (``json``,
``os``, ``Any``, ``datetime``). Names that only the concatenated program
defines (``_Collector``, ``_skipped``, ``SectionSkipped``,
``read_capped_json``, ``ReadOnlySession``, ``ReadOnlyError``,
``QueryError``) carry ``noqa: F821``.

Bounds: one DB connection for the run (counted in the pipeline's pg slot
budget; closed at exit), autocommit, every statement under
``STATEMENT_TIMEOUT_MS`` on a session ``ReadOnlySession`` set and proved
read-only. Every template is index-backed (each section's docstring names
the index and the worst-case cost); a count that could otherwise read
millions of rows is capped at ``BACKFILL_COUNT_CAP`` and paired with the
planner's estimate. The last-exit record is read up to
``LAST_EXIT_MAX_BYTES``. It writes nothing and signals nothing.

Output: one JSON document on stdout, shaped as ``facts_schema.json``. Any
section may be ``{"skipped": "<reason>"}``; per-section failures go to
``errors`` and never abort the run. ``queries`` is the session's record of
every template run (name, SQL, params, ms, row count or error).

``archive_dir``: ``HPC_METRICS_SMOKE_ARCHIVE_DIR`` (tests), else the
``conf_parser`` getter.

Attributes:
  SCHEMA_VERSION (int): ``schema_version`` of the emitted document.
  STATEMENT_TIMEOUT_MS (int): Session ``statement_timeout``; above
    ``admin_monitor_data_quality.STATEMENT_TIMEOUT_MS`` (the Admin Monitor
    bound on the same ``job_data`` window counts) for the capped counts.
  COVERAGE_WINDOW_START_H (int): Fresh coverage window start, hours before
    now (``admin_monitor_data_quality.Q2_WINDOW_START``).
  COVERAGE_WINDOW_END_H (int): Fresh coverage window end, hours before now
    (``Q2_WINDOW_END``).
  FRESH_WINDOW_DAYS (int): update_metrics fresh listing window in local
    days (``update_metrics.DEFAULT_METRICS_RANGE_DAYS``); partial coverage
    inside it is legitimate.
  MIN_RUNTIME_S (int): update_metrics runtime floor (mirror of
    ``components.METRICS_MIN_RUNTIME_S``, which mirrors
    ``cache_utils.METRICS_MIN_RUNTIME_S``): the fresh listing, the dirty
    pass, the stale lane and Phase B leave out jobs with a known runtime
    below it, so the coverage, backfill and artifact counts do too.
  BACKFILL_COUNT_CAP (int): Cap of the NULL / below-contract counts.
    Production sites hold 47.6 k to 3.08 M NULL and 59 k to 644 k rows of
    the previous contract: small sites count exactly, large ones report
    ``capped`` plus the planner estimate.
  LAST_EXIT_MAX_BYTES (int): Byte cap of the last-exit record.
  LAST_EXIT_BASENAME (str): update_metrics last-exit record under
    ``archive_dir`` (``UPDATE_METRICS_LAST_EXIT``).
  SCHEDULER_CURSOR_KEY (str): ``metrics_scheduler_state`` key of the
    backfill cursor (``update_metrics.BACKFILL_CURSOR_KEY``).
  ENV_ARCHIVE_DIR (str): Environment override for ``archive_dir``.
  _COMPUTED (str): The runtime-floor predicate update_metrics applies
    (``exclude(runtime__lt=min_time)`` keeps NULL runtimes).
  _WINDOW_JOBS (str): ``FROM`` clause of the coverage-window jobs above
    the runtime floor, each with ``gate``: a window-coverage gate failure
    (``persist_window_coverage_gate_failure`` stamps the version and writes
    every catalog row with ``INSUFFICIENT_DATA_FOR_METRICS_PROCESSING``,
    the ``gate_reason`` parameter), and ``no_tel``: the job has no
    telemetry at all (``telemetry_last_time`` NULL). One ``EXISTS`` probe
    per stamped job, like the product's Phase A gate-failure recheck.
  _DONE (str): A job with computed metrics: stamped and not a gate failure.
  _GATE_NO_TEL (str): A gate failure with no telemetry at all: its nodes
    sent nothing for the job, so late data does not heal it.
  FRESH_COVERAGE_SQL (str): Template ``fresh_coverage``.
  BACKFILL_NULL_SQL (str): Template ``backfill_null``.
  BACKFILL_BELOW_CONTRACT_SQL (str): Template ``backfill_below_contract``.
  BACKFILL_DIRTY_SQL (str): Template ``backfill_dirty``.
  JOB_DATA_ESTIMATE_SQL (str): Template ``job_data_estimate``.
  FAILED_FINAL_SQL (str): Template ``failed_final``.
  PARTIAL_FINAL_SQL (str): Template ``partial_final``.
  ARTIFACTS_SQL (str): Template ``artifacts``.
  BACKFILL_CURSOR_SQL (str): Template ``backfill_cursor``.
  GPU_FLOPS_WINDOW_MIN (int): Length of the ``nvidia_gpu_flops_rows``
    and ``opa_traffic`` window, minutes (several monitor sample
    intervals).
  GPU_FLOPS_LAG_MIN (int): The window ends this many minutes before
    collection, so a sample whose rows are still being written is outside.
  GPU_FLOPS_EXAMPLES (int): Short devices listed by name.
  GPU_FLOPS_EVENT (str): ``nvidia_gpu`` event checked for lost rows.
  GPU_FLOPS_REF_EVENT (str): Event the monitor writes on every sample of
    the same device beside ``GPU_FLOPS_EVENT`` (``nvidia_gpu.c``
    ``nvidia_gpu_collect_dev``; a value or a value sentinel, never absent).
  _GPU_FLOPS_SHORT (str): A device with ``GPU_FLOPS_EVENT`` rows, but fewer
    than ``GPU_FLOPS_REF_EVENT`` rows.
  NVIDIA_GPU_FLOPS_ROWS_SQL (str): Template ``nvidia_gpu_flops_rows``.
  OPA_TRAFFIC_EVENT (str): ``host_opa`` key graded for traffic: a
    cumulative 8-byte flit counter, so a port whose link carried any
    traffic since boot reads above 0.
  OPA_TRAFFIC_EXAMPLES (int): Ports of each failing class listed by name.
  _OPA_PORT (str): ``"<host> [<dev>] [codes=<c,...>]"`` of a port row
    ``p`` (``codes`` are its sentinel values).
  OPA_TRAFFIC_SQL (str): Template ``opa_traffic``. Shared-node ``j:<jid>``
    devs fold into the host's port (the same counter read per job).
  POWER_METRICS_CONTRACT (int): ``METRICS_CONTRACT_VERSION`` that added
    ``POWER_METRICS``; below it the ``power_metrics`` section is skipped.
  POWER_METRICS_JOB_LIMIT (int): Newest jobs at the contract that the
    ``power_metrics`` section reads.
  POWER_METRICS (tuple[str, ...]): The per-job power and efficiency
    metrics (mirror of ``metrics._POWER_EFFICIENCY_METRICS``).
  POWER_MIN_ENERGY_WH (float): Mirror of ``metrics.MIN_ENERGY_WH_FOR_RATIO``
    (no FLOP per Wh ratio below this energy).
  POWER_MODULE_REASON (str): Mirror of
    ``metrics.MODULE_POWER_NOT_SEPARABLE_MSG`` (the ``cpu_energy_wh``
    reason of a module-power job).
  _POWER_JOBS (str): ``FROM`` item ``r`` of the newest jobs at the contract.
  POWER_METRICS_ROWS_SQL (str): Template ``power_metrics_rows``.
  _NODE_EXPECTED (str): A job whose ``node_gflop_per_wh`` must be a value.
  POWER_METRICS_JOBS_SQL (str): Template ``power_metrics_jobs``.
  LATE_ROWS_JOB_LIMIT (int): Newest processed ended jobs of the fresh
    window the ``late_rows`` section probes.
  _LATE_JOBS (str): ``FROM`` item ``j`` of those jobs, each with ``hosts``,
    its ``host_list`` as ``host_data`` hosts (an entry without a dot gets
    ``.<host_name_ext>``, as ``update_metrics._fqdn_hosts_for_job``).
  LATE_ROWS_SQL (str): Template ``late_rows``.
  TEMPLATES (dict[str, tuple[str, str | None]]): Template name to
    ``(sql, index)``; ``index`` names the index the plan must use, None
    for the catalog estimate. The compose EXPLAIN test reads this table.
"""

import json
import os
import sys
from datetime import datetime, timedelta
from typing import Any

SCHEMA_VERSION = 1
STATEMENT_TIMEOUT_MS = 15_000
COVERAGE_WINDOW_START_H = 26
COVERAGE_WINDOW_END_H = 2
FRESH_WINDOW_DAYS = 7
MIN_RUNTIME_S = 300
BACKFILL_COUNT_CAP = 100_000
LAST_EXIT_MAX_BYTES = 4096
LAST_EXIT_BASENAME = ".update_metrics_last_exit.json"
SCHEDULER_CURSOR_KEY = "backfill_cursor"
ENV_ARCHIVE_DIR = "HPC_METRICS_SMOKE_ARCHIVE_DIR"
_COMPUTED = "(runtime IS NULL OR runtime >= %(min_runtime)s)"
_WINDOW_JOBS = (
  "FROM (SELECT jid, metrics_version, (metrics_version IS NOT NULL AND "
  "EXISTS (SELECT 1 FROM metrics_data md WHERE md.jid = job_data.jid "
  "AND md.no_data_reason = %(gate_reason)s)) AS gate, "
  "telemetry_last_time IS NULL AS no_tel "
  "FROM job_data WHERE end_time >= %(start)s AND end_time < %(end)s "
  f"AND {_COMPUTED}) AS w"
)
_DONE = "w.metrics_version IS NOT NULL AND NOT w.gate"
_GATE_NO_TEL = "w.gate AND w.no_tel"

FRESH_COVERAGE_SQL = (
  "SELECT count(*) AS jobs, "
  f"count(*) FILTER (WHERE {_DONE}) AS with_version, "
  "count(*) FILTER (WHERE w.gate) AS gate_failed, "
  f"count(*) FILTER (WHERE {_GATE_NO_TEL}) AS gate_no_telemetry, "
  "count(*) FILTER (WHERE w.metrics_version = %(contract)s) AS at_contract, "
  "count(*) FILTER (WHERE w.metrics_version > %(contract)s) "
  "AS above_contract, "
  "min(w.metrics_version) AS min_version, "
  f"max(w.metrics_version) AS max_version {_WINDOW_JOBS}"
)
BACKFILL_NULL_SQL = (
  "SELECT count(*) AS n FROM (SELECT 1 FROM job_data "
  f"WHERE metrics_version IS NULL AND {_COMPUTED} LIMIT %(cap)s) AS capped"
)
BACKFILL_BELOW_CONTRACT_SQL = (
  "SELECT count(*) AS n FROM (SELECT 1 FROM job_data "
  "WHERE metrics_version IS NOT NULL AND metrics_version < %(contract)s "
  f"AND {_COMPUTED} ORDER BY metrics_version, end_time LIMIT %(cap)s) "
  "AS capped"
)
BACKFILL_DIRTY_SQL = (
  "SELECT count(*) AS n, min(metrics_dirty_at) AS oldest FROM job_data "
  f"WHERE metrics_dirty_at IS NOT NULL AND {_COMPUTED}"
)
JOB_DATA_ESTIMATE_SQL = (
  "SELECT c.reltuples::bigint AS reltuples, s.null_frac AS null_frac, "
  "s.most_common_vals::text AS most_common_vals, "
  "s.most_common_freqs AS most_common_freqs "
  "FROM pg_class c LEFT JOIN pg_stats s ON s.schemaname = current_schema() "
  "AND s.tablename = 'job_data' AND s.attname = 'metrics_version' "
  "WHERE c.oid = 'job_data'::regclass"
)
FAILED_FINAL_SQL = (
  "SELECT count(*) FILTER (WHERE EXISTS (SELECT 1 FROM metrics_data md "
  "WHERE md.jid = j.jid AND md.no_data_reason = %(reason)s)) AS n_jobs "
  "FROM job_data j WHERE j.end_time >= %(start)s AND j.end_time < %(end)s"
)
PARTIAL_FINAL_SQL = (
  "SELECT count(*) FILTER (WHERE end_time >= %(fresh_start)s) "
  "AS fresh_window, "
  "count(*) FILTER (WHERE end_time < %(previous_fresh_start)s) "
  "AS backfill_before_quiescence "
  "FROM job_data WHERE end_time >= %(cutoff)s AND end_time < %(now)s "
  "AND metrics_version = %(contract)s AND metrics_coverage < 1 "
  "AND metrics_skipped_since IS NULL"
)
ARTIFACTS_SQL = (
  "SELECT count(*) AS jobs, "
  "count(*) FILTER (WHERE w.gate) AS gate_failed, "
  f"count(*) FILTER (WHERE {_DONE}) AS done, "
  f"count(*) FILTER (WHERE {_DONE} AND EXISTS "
  "(SELECT 1 FROM job_plot_artifact p WHERE p.jid = w.jid)) "
  "AS done_with_plot, "
  f"count(*) FILTER (WHERE {_DONE} AND EXISTS "
  "(SELECT 1 FROM job_detail_artifact d WHERE d.jid = w.jid)) "
  f"AS done_with_detail {_WINDOW_JOBS}"
)
BACKFILL_CURSOR_SQL = (
  "SELECT value::text AS value, updated_at FROM metrics_scheduler_state "
  "WHERE key = %(key)s"
)
GPU_FLOPS_WINDOW_MIN = 60
GPU_FLOPS_LAG_MIN = 15
GPU_FLOPS_EXAMPLES = 5
GPU_FLOPS_EVENT = "gpu_flops_rate"
GPU_FLOPS_REF_EVENT = "gpu_util"
_GPU_FLOPS_SHORT = "d.flops_n > 0 AND d.flops_n < d.ref_n"
NVIDIA_GPU_FLOPS_ROWS_SQL = (
  "SELECT count(*) AS devices, "
  "count(*) FILTER (WHERE d.flops_n > 0) AS with_flops, "
  f"count(*) FILTER (WHERE {_GPU_FLOPS_SHORT}) AS short, "
  "COALESCE(sum(d.ref_n - d.flops_n) "
  f"FILTER (WHERE {_GPU_FLOPS_SHORT}), 0) AS missing_rows, "
  "(array_agg(d.host || ' ' || d.dev ORDER BY d.ref_n - d.flops_n DESC) "
  f"FILTER (WHERE {_GPU_FLOPS_SHORT}))[1:%(examples)s] AS examples "
  "FROM (SELECT host, COALESCE(dev, '') AS dev, "
  "count(*) FILTER (WHERE event = %(flops_event)s) AS flops_n, "
  "count(*) FILTER (WHERE event = %(ref_event)s) AS ref_n "
  "FROM host_data WHERE time >= %(start)s AND time < %(end)s "
  "AND type = 'nvidia_gpu' AND event IN (%(flops_event)s, %(ref_event)s) "
  "GROUP BY host, COALESCE(dev, '')) AS d"
)
OPA_TRAFFIC_EVENT = "port_xmit_data"
OPA_TRAFFIC_EXAMPLES = 5
_OPA_PORT = "concat_ws(' ', p.host, NULLIF(p.dev, ''), 'codes=' || p.codes)"
OPA_TRAFFIC_SQL = (
  "SELECT count(*) AS ports, COALESCE(sum(p.n), 0) AS rows, "
  "COALESCE(sum(p.sentinel_n), 0) AS sentinel_rows, "
  "count(*) FILTER (WHERE p.vmax > 0) AS counting, "
  "count(*) FILTER (WHERE p.vmax = 0) AS flat_zero, "
  "count(*) FILTER (WHERE p.vmax < 0) AS sentinel_only, "
  f"(array_agg({_OPA_PORT} ORDER BY p.host, p.dev) "
  "FILTER (WHERE p.vmax = 0))[1:%(examples)s] AS flat_zero_examples, "
  f"(array_agg({_OPA_PORT} ORDER BY p.host, p.dev) "
  "FILTER (WHERE p.vmax < 0))[1:%(examples)s] AS sentinel_only_examples "
  "FROM (SELECT host, CASE WHEN left(dev, 2) = 'j:' THEN '' "
  "ELSE COALESCE(dev, '') END AS dev, count(*) AS n, "
  "count(*) FILTER (WHERE value < 0) AS sentinel_n, max(value) AS vmax, "
  "string_agg(DISTINCT value::int::text, ',') FILTER (WHERE value < 0) "
  "AS codes FROM host_data WHERE time >= %(start)s AND time < %(end)s "
  "AND type = 'host_opa' AND event = %(event)s GROUP BY 1, 2) AS p"
)
POWER_METRICS_CONTRACT = 20
POWER_METRICS_JOB_LIMIT = 500
POWER_METRICS = (
  "cpu_gflop_per_wh",
  "gpu_gflop_per_wh",
  "node_gflop_per_wh",
  "cpu_energy_wh",
  "gpu_energy_wh",
  "gpu_clock_reasons_or",
  "gpu_thr_sw_power_cap_pct",
  "gpu_thr_hw_slowdown_pct",
  "gpu_thr_sw_thermal_pct",
  "gpu_thr_hw_thermal_pct",
  "gpu_thr_hw_power_brake_pct",
  "gpu_pcie_replays",
  "cpu_flop_peak_pct",
)
POWER_MIN_ENERGY_WH = 1.0
POWER_MODULE_REASON = "module power: CPU/GPU energy not separable"
_POWER_JOBS = (
  "(SELECT jid FROM job_data WHERE metrics_version = %(contract)s "
  "ORDER BY end_time DESC LIMIT %(limit)s) AS r"
)


def _md_probe(metric: str, cond: str = "md.value IS NOT NULL") -> str:
  """Return an ``EXISTS`` probe of one ``metrics_data`` row of job ``r``.

  Args:
    metric (str): Metric name (a literal of this module, never input).
    cond (str): Extra predicate on the row.

  Returns:
    str: SQL boolean expression on the ``(jid, metric)`` index.

  Examples:
    >>> _md_probe("avg_flops")[:40]
    'EXISTS (SELECT 1 FROM metrics_data md WH'
  """
  return (
    "EXISTS (SELECT 1 FROM metrics_data md WHERE md.jid = r.jid "
    f"AND md.metric = '{metric}' AND {cond})"
  )


POWER_METRICS_ROWS_SQL = (
  "SELECT md.metric AS metric, "
  "count(*) FILTER (WHERE md.value IS NOT NULL) AS with_value, "
  "count(*) FILTER (WHERE md.value IS NULL AND md.no_data_reason <> '') "
  f"AS with_reason FROM {_POWER_JOBS} "
  "JOIN metrics_data md ON md.jid = r.jid AND md.metric IN ("
  + ", ".join(f"'{m}'" for m in POWER_METRICS)
  + ") GROUP BY md.metric"
)
_NODE_EXPECTED = "e.wh >= %(min_wh)s AND e.flops"
POWER_METRICS_JOBS_SQL = (
  "SELECT count(*) AS jobs, "
  f"count(*) FILTER (WHERE {_NODE_EXPECTED}) AS node_expected, "
  f"count(*) FILTER (WHERE {_NODE_EXPECTED} AND NOT e.node) "
  "AS node_missing, "
  f"min(e.jid) FILTER (WHERE {_NODE_EXPECTED} AND NOT e.node) "
  "AS node_missing_example, "
  "count(*) FILTER (WHERE e.wh IS NOT NULL AND NOT e.cpu_module) "
  "AS cpu_expected, "
  "count(*) FILTER (WHERE e.cpu) AS cpu_with_value "
  "FROM (SELECT r.jid, (SELECT md.value FROM metrics_data md "
  "WHERE md.jid = r.jid AND md.metric = 'job_cpu_gpu_watt_hours' LIMIT 1) "
  f"AS wh, {_md_probe('avg_flops')} AS flops, "
  f"{_md_probe('node_gflop_per_wh')} AS node, "
  f"{_md_probe('cpu_energy_wh')} AS cpu, "
  f"{_md_probe('cpu_energy_wh', 'md.no_data_reason = %(module_reason)s')} "
  f"AS cpu_module FROM {_POWER_JOBS}) AS e"
)
LATE_ROWS_JOB_LIMIT = 200
_LATE_JOBS = (
  "(SELECT jid, start_time, end_time, telemetry_first_time AS tf, "
  "telemetry_last_time AS tl, ARRAY(SELECT CASE WHEN strpos(h, '.') > 0 "
  "THEN h ELSE h || %(host_suffix)s END FROM unnest(host_list) AS h) "
  "AS hosts FROM job_data WHERE end_time >= %(start)s "
  "AND end_time < %(now)s AND metrics_distinct_time_count IS NOT NULL "
  "AND metrics_dirty_at IS NULL AND metrics_skipped_since IS NULL "
  "AND telemetry_first_time IS NOT NULL AND telemetry_last_time IS NOT NULL "
  f"AND {_COMPUTED} ORDER BY end_time DESC LIMIT %(limit)s) AS j"
)
LATE_ROWS_SQL = (
  "SELECT j.jid, j.end_time, (EXISTS (SELECT 1 FROM host_data hd "
  "WHERE hd.host = ANY(j.hosts) AND hd.time > j.tl AND hd.time <= j.end_time)"
  " OR EXISTS (SELECT 1 FROM host_data hd WHERE hd.host = ANY(j.hosts) "
  "AND hd.time >= j.start_time AND hd.time < j.tf)) AS late "
  f"FROM {_LATE_JOBS} ORDER BY j.end_time DESC"
)
TEMPLATES: dict[str, tuple[str, str | None]] = {
  "fresh_coverage": (
    FRESH_COVERAGE_SQL,
    "job_data end_time, metrics_data jid",
  ),
  "backfill_null": (BACKFILL_NULL_SQL, "job_data_metrics_version_idx"),
  "backfill_below_contract": (
    BACKFILL_BELOW_CONTRACT_SQL,
    "job_data_metrics_version_idx",
  ),
  "backfill_dirty": (BACKFILL_DIRTY_SQL, "job_data_metrics_dirty_idx"),
  "job_data_estimate": (JOB_DATA_ESTIMATE_SQL, None),
  "failed_final": (FAILED_FINAL_SQL, "metrics_data jid, job_data end_time"),
  "partial_final": (PARTIAL_FINAL_SQL, "job_data end_time"),
  "artifacts": (
    ARTIFACTS_SQL,
    "job_data end_time, metrics_data / job_plot_artifact / "
    "job_detail_artifact jid",
  ),
  "backfill_cursor": (BACKFILL_CURSOR_SQL, "metrics_scheduler_state_pkey"),
  "nvidia_gpu_flops_rows": (
    NVIDIA_GPU_FLOPS_ROWS_SQL,
    "host_data unique key (time, host, type, event, dev): time range of"
    " the last hypertable chunk",
  ),
  "opa_traffic": (
    OPA_TRAFFIC_SQL,
    "host_data unique key (time, host, type, event, dev): time range of"
    " the last hypertable chunk",
  ),
  "power_metrics_rows": (
    POWER_METRICS_ROWS_SQL,
    "job_data_metrics_version_idx, metrics_data_jid_metric_idx",
  ),
  "power_metrics_jobs": (
    POWER_METRICS_JOBS_SQL,
    "job_data_metrics_version_idx, metrics_data_jid_metric_idx",
  ),
  "late_rows": (
    LATE_ROWS_SQL,
    "job_data end_time (newest LATE_ROWS_JOB_LIMIT), "
    "host_data_host_time_desc_idx per host",
  ),
}


def compute_windows(
  now: datetime, today_start: datetime, quiescence_days: float | None
) -> dict[str, datetime | None]:
  """Return the time bounds every template uses.

  Args:
    now (datetime): Aware collection time.
    today_start (datetime): Aware local midnight of today (the
      update_metrics window end day).
    quiescence_days (float | None): ``metrics_backfill_quiescence_days``,
      or None when the getter failed.

  Returns:
    dict[str, datetime | None]: ``now``, ``coverage_start`` /
    ``coverage_end`` (Admin Monitor Q2 window), ``fresh_start`` (first day
    of the update_metrics listing window) and ``quiescence_cutoff`` (None
    without ``quiescence_days``).

  Examples:
    >>> from datetime import timezone as tz
    >>> t = datetime(2026, 12, 5, 12, tzinfo=tz.utc)
    >>> w = compute_windows(t, t.replace(hour=0), 7)
    >>> w["coverage_start"].isoformat(), w["fresh_start"].day
    ('2026-12-04T10:00:00+00:00', 29)
  """
  return {
    "now": now,
    "coverage_start": now - timedelta(hours=COVERAGE_WINDOW_START_H),
    "coverage_end": now - timedelta(hours=COVERAGE_WINDOW_END_H),
    "fresh_start": today_start - timedelta(days=FRESH_WINDOW_DAYS - 1),
    "quiescence_cutoff": None
    if quiescence_days is None
    else now - timedelta(days=float(quiescence_days)),
  }


class DbRun:
  """The read-only session of one run and whether the DB is usable.

  Attributes:
    col (_Collector): Error sink of the run.
    session (Any): ``ReadOnlySession`` (or a test double with ``run`` and
      ``executed``).
    db_down (str | None): Why the DB is unusable (no Django, or the
      session could not be made read-only); later DB sections are skipped
      with it.
  """

  def __init__(self, col: _Collector, session: Any) -> None:  # noqa: F821
    """Bind the error sink and the session; no SQL runs yet.

    Args:
      col (_Collector): Error sink of the run.
      session (Any): Session whose ``run(label, sql, params)`` returns rows.

    Returns:
      None

    Examples:
      >>> DbRun(_Collector(), None).db_down is None
      True
    """
    self.col = col
    self.session = session
    self.db_down: str | None = None

  def query(
    self, section: str, name: str, params: dict[str, Any]
  ) -> list[dict]:
    """Run one named template on the read-only session.

    Args:
      section (str): Facts section the template belongs to.
      name (str): ``TEMPLATES`` key.
      params (dict[str, Any]): Template parameters.

    Returns:
      list[dict]: Result rows.

    Raises:
      SectionSkipped: When the DB is down, the session cannot be proved
        read-only, or the query fails or times out (the failure is noted).

    Examples:
      >>> DbRun(_Collector(), None).query("x", "backfill_dirty", {})
      ... # doctest: +SKIP
    """
    if self.db_down:
      raise SectionSkipped(self.db_down)  # noqa: F821
    try:
      return self.session.run(name, TEMPLATES[name][0], params)
    except ReadOnlyError as exc:  # noqa: F821
      self.db_down = f"db {exc.kind}"
      self.col.note(section, f"{exc.kind}: {exc}")
      raise SectionSkipped(self.db_down) from exc  # noqa: F821
    except QueryError as exc:  # noqa: F821
      self.col.note(section, str(exc))
      raise SectionSkipped("timeout" if exc.timeout else "query error") from exc  # noqa: F821


def _int(value: Any) -> int | None:
  """Return ``value`` as int, or None.

  Args:
    value (Any): Driver value (int, Decimal, None).

  Returns:
    int | None: Integer value, or None for None.

  Examples:
    >>> _int(None), _int(3)
    (None, 3)
  """
  return None if value is None else int(value)


def _iso(value: Any) -> str | None:
  """Return a datetime as ISO text, or None.

  Args:
    value (Any): Datetime or None.

  Returns:
    str | None: ``isoformat()`` or None.

  Examples:
    >>> _iso(None) is None
    True
  """
  return None if value is None else value.isoformat()


def _window_params(windows: dict, gate_reason: str | None) -> dict:
  """Parameters of the ``_WINDOW_JOBS`` clause.

  Args:
    windows (dict): ``compute_windows`` result.
    gate_reason (str | None): ``INSUFFICIENT_DATA_FOR_METRICS_PROCESSING``;
      None matches no row (``= NULL``), so no job counts as a gate failure.

  Returns:
    dict: ``start``, ``end``, ``min_runtime``, ``gate_reason``.

  Examples:
    >>> sorted(_window_params({"coverage_start": 1, "coverage_end": 2}, "x"))
    ['end', 'gate_reason', 'min_runtime', 'start']
  """
  return {
    "start": windows["coverage_start"],
    "end": windows["coverage_end"],
    "min_runtime": MIN_RUNTIME_S,
    "gate_reason": gate_reason,
  }


def _gate_failed(
  row: dict, gate_reason: str | None, key: str = "gate_failed"
) -> int | None:
  """Return a gate-failure count of the row, or None without the marker text.

  Args:
    row (dict): Result row with the ``key`` count.
    gate_reason (str | None): The gate-failure marker the query used.
    key (str): ``gate_failed`` or ``gate_no_telemetry``.

  Returns:
    int | None: The count; None when the marker is unknown (the query then
    counted no gate failure and left none out).

  Examples:
    >>> _gate_failed({"gate_failed": 3}, "x"), _gate_failed({}, None)
    (3, None)
  """
  return None if gate_reason is None else _int(row.get(key))


def collect_fresh_coverage(
  db: DbRun, windows: dict, contract: int | None, gate_reason: str | None
) -> dict:
  """Coverage-window jobs, their version stamp and their gate failures.

  Index: the ``job_data.end_time`` index (range scan), then one
  ``metrics_data`` jid-leading index probe per stamped job. Worst case:
  the heap rows of one day of ended jobs (about 3 k on production sites).

  Args:
    db (DbRun): Read-only session of the run.
    windows (dict): ``compute_windows`` result.
    contract (int | None): ``METRICS_CONTRACT_VERSION``, None if unknown.
    gate_reason (str | None): ``INSUFFICIENT_DATA_FOR_METRICS_PROCESSING``,
      None if unknown.

  Returns:
    dict: ``jobs``, ``with_version`` (computed: stamped and not a gate
    failure), ``gate_failed`` and ``gate_no_telemetry`` (the gate failures
    with no telemetry at all; both None without the marker), ``at_contract``,
    ``above_contract`` (None when the contract is unknown),
    ``min_version``, ``max_version``.

  Examples:
    >>> collect_fresh_coverage(db, windows, 19, "x")  # doctest: +SKIP
  """
  params = {"contract": contract, **_window_params(windows, gate_reason)}
  row = db.query("fresh_coverage", "fresh_coverage", params)[0]
  out = {k: _int(row.get(k)) for k in ("jobs", "with_version")}
  for key in ("gate_failed", "gate_no_telemetry"):
    out[key] = _gate_failed(row, gate_reason, key)
  for key in ("at_contract", "above_contract"):
    out[key] = None if contract is None else _int(row.get(key))
  for key in ("min_version", "max_version"):
    out[key] = _int(row.get(key))
  return out


def _capped_count(
  db: DbRun, name: str, params: dict[str, Any]
) -> dict[str, Any]:
  """Run a ``LIMIT``-capped count template.

  Args:
    db (DbRun): Read-only session of the run.
    name (str): Template name (``backfill_null`` /
      ``backfill_below_contract``).
    params (dict[str, Any]): Template parameters without ``cap`` and
      ``min_runtime``.

  Returns:
    dict[str, Any]: ``n`` (at most ``BACKFILL_COUNT_CAP``) and ``capped``,
    or ``{"failed": reason}`` when the query timed out or failed, so one
    slow count does not drop the rest of the backfill section.

  Examples:
    >>> _capped_count(db, "backfill_null", {})  # doctest: +SKIP
  """
  try:
    rows = db.query(
      "backfill",
      name,
      dict(params, cap=BACKFILL_COUNT_CAP, min_runtime=MIN_RUNTIME_S),
    )
  except SectionSkipped as exc:  # noqa: F821
    return {"failed": str(exc)}
  n = _int(rows[0].get("n")) or 0
  return {"n": n, "capped": n >= BACKFILL_COUNT_CAP}


def collect_backfill(db: DbRun, contract: int | None) -> dict:
  """Backfill census: NULL, below-contract and dirty jobs, plus estimates.

  Indexes and worst case: ``backfill_null`` / ``backfill_below_contract``
  read ``job_data_metrics_version_idx`` and stop at ``BACKFILL_COUNT_CAP``
  rows (when NULL rows are most of the table the planner may scan the heap
  instead; ``LIMIT`` still stops it at the cap). ``backfill_below_contract``
  is a non-NULL range ordered like the index, so the plan walks the index
  instead of filtering NULL rows. Every count leaves out jobs below
  ``MIN_RUNTIME_S`` (a heap filter on the same plan). ``backfill_dirty`` reads
  the partial ``job_data_metrics_dirty_idx`` (dirty rows only: hundreds
  on production sites). ``job_data_estimate`` reads two catalog rows; its
  ``null_frac`` x ``reltuples`` is the planner's NULL estimate for counts
  over the cap (as fresh as the last ANALYZE).

  Args:
    db (DbRun): Read-only session of the run.
    contract (int | None): ``METRICS_CONTRACT_VERSION``, None if unknown.

  Returns:
    dict: ``cap``, ``null``, ``below_contract`` (``{"skipped"}`` without a
    contract; either count is ``{"failed"}`` on its own timeout or error),
    ``dirty`` (``n``, ``oldest``), ``estimate``.

  Examples:
    >>> collect_backfill(db, 19)  # doctest: +SKIP
  """
  out: dict[str, Any] = {
    "cap": BACKFILL_COUNT_CAP,
    "null": _capped_count(db, "backfill_null", {}),
  }
  out["below_contract"] = (
    {"skipped": "contract unknown"}
    if contract is None
    else _capped_count(db, "backfill_below_contract", {"contract": contract})
  )
  dirty = db.query(
    "backfill", "backfill_dirty", {"min_runtime": MIN_RUNTIME_S}
  )[0]
  out["dirty"] = {"n": _int(dirty.get("n")), "oldest": _iso(dirty["oldest"])}
  rows = db.query("backfill", "job_data_estimate", {})
  est = rows[0] if rows else {}
  freqs, null_frac = est.get("most_common_freqs"), est.get("null_frac")
  out["estimate"] = {
    "reltuples": _int(est.get("reltuples")),
    "null_frac": None if null_frac is None else float(null_frac),
    "most_common_vals": est.get("most_common_vals"),
    "most_common_freqs": None if freqs is None else [float(f) for f in freqs],
  }
  return out


def collect_failed_final(db: DbRun, windows: dict, reason: str | None) -> dict:
  """failed_final rows of the jobs in the fresh coverage window.

  ``metrics_data.no_data_reason`` has no index, so the rows are reached
  through the window's jids: ``job_data.end_time`` range, then the
  ``metrics_data`` jid-leading indexes, one ``EXISTS`` probe per job. The
  probe sits in the select list: in ``WHERE`` the planner turned it into a
  semi join over all of ``job_data`` by primary key. Worst case: one day of jobs (about 3 k), each probe stopping at its
  first marker row. Older jobs are graded from the census
  ``failed_final=`` token instead.

  Args:
    db (DbRun): Read-only session of the run.
    windows (dict): ``compute_windows`` result.
    reason (str | None): ``METRICS_FAILED_FINAL_REASON``.

  Returns:
    dict: ``n_jobs``; ``skipped`` without the reason text.

  Raises:
    SectionSkipped: When the marker text is unknown.

  Examples:
    >>> collect_failed_final(db, windows, "x")  # doctest: +SKIP
  """
  if reason is None:
    raise SectionSkipped("failed_final marker unknown")  # noqa: F821
  params = {
    "start": windows["coverage_start"],
    "end": windows["coverage_end"],
    "reason": reason,
  }
  row = db.query("failed_final", "failed_final", params)[0]
  return {"n_jobs": _int(row.get("n_jobs"))}


def collect_partial_final(
  db: DbRun, windows: dict, contract: int | None
) -> dict:
  """partial_final jobs (current contract, coverage < 1) by end_time.

  A job that ended after the quiescence cutoff cannot have waited out
  quiescence, so outside the fresh listing windows of today and yesterday
  its partial result is wrong (``backfill_before_quiescence``). Inside the
  window partial coverage is legitimate (``fresh_window``), and so is a job
  of the day that left the window at the last rollover: it was computed
  while fresh, and job_data does not record which lane computed it
  (T2 2026-12-10, every host). Index: ``job_data.end_time``
  range (or ``job_data_metrics_version_idx`` on ``(version, end_time)``).
  Worst case: the jobs ended since the cutoff (quiescence days of jobs).

  Args:
    db (DbRun): Read-only session of the run.
    windows (dict): ``compute_windows`` result.
    contract (int | None): ``METRICS_CONTRACT_VERSION``.

  Returns:
    dict: ``fresh_window``, ``backfill_before_quiescence``.

  Raises:
    SectionSkipped: Without the contract or the quiescence cutoff.

  Examples:
    >>> collect_partial_final(db, windows, 19)  # doctest: +SKIP
  """
  if contract is None or windows["quiescence_cutoff"] is None:
    raise SectionSkipped("contract or quiescence cutoff unknown")  # noqa: F821
  params = {
    "fresh_start": windows["fresh_start"],
    "previous_fresh_start": windows["fresh_start"] - timedelta(days=1),
    "cutoff": windows["quiescence_cutoff"],
    "now": windows["now"],
    "contract": contract,
  }
  row = db.query("partial_final", "partial_final", params)[0]
  return {
    k: _int(row.get(k)) for k in ("fresh_window", "backfill_before_quiescence")
  }


def collect_artifacts(
  db: DbRun, windows: dict, gate_reason: str | None
) -> dict:
  """Plot and detail artifacts of the fresh coverage window's done jobs.

  A window-coverage gate failure deletes the job's artifacts on purpose,
  so gate failures are left out of ``done`` and both artifact counts. The
  artifact tables have no ``updated_at`` index; each job is probed
  through the ``jid``-leading unique indexes
  (``job_plot_artifact_jid_kind_layout_uniq``,
  ``job_detail_artifact_jid_kind_scope_uniq``) and the ``metrics_data``
  jid-leading index. Worst case: three index probes per job of one day
  (about 3 k jobs).

  Args:
    db (DbRun): Read-only session of the run.
    windows (dict): ``compute_windows`` result.
    gate_reason (str | None): ``INSUFFICIENT_DATA_FOR_METRICS_PROCESSING``,
      None if unknown (then no job is left out).

  Returns:
    dict: ``jobs``, ``gate_failed`` (None without the marker), ``done``
    (metrics computed), ``done_with_plot``, ``done_with_detail``.

  Examples:
    >>> collect_artifacts(db, windows, "x")  # doctest: +SKIP
  """
  params = _window_params(windows, gate_reason)
  row = db.query("artifacts", "artifacts", params)[0]
  out = {
    k: _int(row.get(k))
    for k in ("jobs", "done", "done_with_plot", "done_with_detail")
  }
  out["gate_failed"] = _gate_failed(row, gate_reason)
  return out


def collect_backfill_cursor(db: DbRun) -> dict:
  """The backfill lane's keyset cursor row (primary key lookup, one row).

  Args:
    db (DbRun): Read-only session of the run.

  Returns:
    dict: ``present``, ``value`` (decoded JSON, or the text when it does
    not parse) and ``updated_at``.

  Examples:
    >>> collect_backfill_cursor(db)  # doctest: +SKIP
  """
  rows = db.query(
    "backfill_cursor", "backfill_cursor", {"key": SCHEDULER_CURSOR_KEY}
  )
  if not rows:
    return {"present": False, "value": None, "updated_at": None}
  text = rows[0].get("value")
  try:
    value = None if text is None else json.loads(text)
  except ValueError:
    value = text
  return {
    "present": True,
    "value": value,
    "updated_at": _iso(rows[0].get("updated_at")),
  }


def _host_data_window(now: datetime) -> tuple[datetime, datetime]:
  """Return the recent ``host_data`` window of the device-row templates.

  Args:
    now (datetime): Aware collection time.

  Returns:
    tuple[datetime, datetime]: ``GPU_FLOPS_WINDOW_MIN`` minutes ending
    ``GPU_FLOPS_LAG_MIN`` before ``now``, so a sample whose rows are still
    being written is outside.

  Examples:
    >>> from datetime import timezone as tz
    >>> s, e = _host_data_window(datetime(2026, 12, 5, 12, tzinfo=tz.utc))
    >>> s.isoformat(), e.isoformat()
    ('2026-12-05T10:45:00+00:00', '2026-12-05T11:45:00+00:00')
  """
  end = now - timedelta(minutes=GPU_FLOPS_LAG_MIN)
  return end - timedelta(minutes=GPU_FLOPS_WINDOW_MIN), end


def collect_nvidia_gpu_flops_rows(db: DbRun, now: datetime) -> dict:
  """Per NVIDIA device, ``gpu_flops_rate`` rows against ``gpu_util`` rows.

  The monitor writes both events on every sample of a device (a value or a
  value sentinel), so a device with fewer ``gpu_flops_rate`` rows lost
  samples at ingest: NVIDIA ingest once dropped every value at or above
  2**47 as a DCGM blank, which GB200 FLOP rates exceed. A device with no
  ``gpu_flops_rate`` row (a monitor without the estimate) is not short.

  Index: the time-leading ``host_data`` unique key, a range of the last
  ``GPU_FLOPS_WINDOW_MIN`` minutes (one hypertable chunk, never a full
  scan); output is one row of counts plus ``GPU_FLOPS_EXAMPLES`` names.

  Args:
    db (DbRun): Read-only session of the run.
    now (datetime): Aware collection time.

  Returns:
    dict: ``window_start`` / ``window_end`` (ISO), ``devices``,
    ``with_flops``, ``short``, ``missing_rows`` and ``examples``
    (``"<host> <dev>"`` of the shortest devices).

  Examples:
    >>> collect_nvidia_gpu_flops_rows(db, now)  # doctest: +SKIP
  """
  start, end = _host_data_window(now)
  params = {
    "start": start,
    "end": end,
    "flops_event": GPU_FLOPS_EVENT,
    "ref_event": GPU_FLOPS_REF_EVENT,
    "examples": GPU_FLOPS_EXAMPLES,
  }
  row = db.query("nvidia_gpu_flops_rows", "nvidia_gpu_flops_rows", params)[0]
  out: dict[str, Any] = {"window_start": _iso(start), "window_end": _iso(end)}
  for key in ("devices", "with_flops", "short", "missing_rows"):
    out[key] = _int(row.get(key)) or 0
  out["examples"] = [str(e) for e in (row.get("examples") or [])]
  return out


def collect_late_rows(
  db: DbRun, windows: dict, host_name_ext: str | None
) -> dict:
  """Processed ended jobs whose host rows landed after their metrics.

  ``telemetry_first_time`` / ``telemetry_last_time`` are the in-window
  ``host_data`` bounds on the job's hosts when update_metrics persisted it.
  A row on those hosts inside ``[start_time, end_time]`` but outside the
  bounds arrived after that persist, so ingest must have stamped
  ``metrics_dirty_at`` (``cache_utils.mark_jids_metrics_dirty``; the
  recompute clears the stamp and moves the bounds). Jobs the backfill lane
  skipped (``metrics_skipped_since``) and jobs below the runtime floor are
  left out, as the stamp leaves them out.

  Index: the ``job_data.end_time`` range, newest ``LATE_ROWS_JOB_LIMIT``
  first; then two ``host_data_host_time_desc_idx`` range probes per host
  of each job, each stopping at its first row.

  Args:
    db (DbRun): Read-only session of the run.
    windows (dict): ``compute_windows`` result (``fresh_start``, ``now``).
    host_name_ext (str | None): ``[DEFAULT] host_name_ext``.

  Returns:
    dict: ``jobs`` (probed), ``late`` (list of ``{"jid", "end_time"}``
    with rows outside their bounds and no stamp, newest first).

  Raises:
    SectionSkipped: Without ``host_name_ext``.

  Examples:
    >>> collect_late_rows(db, windows, "example.edu")  # doctest: +SKIP
  """
  if host_name_ext is None:
    raise SectionSkipped("host_name_ext unknown")  # noqa: F821
  params = {
    "start": windows["fresh_start"],
    "now": windows["now"],
    "host_suffix": "." + host_name_ext.strip("."),
    "min_runtime": MIN_RUNTIME_S,
    "limit": LATE_ROWS_JOB_LIMIT,
  }
  rows = db.query("late_rows", "late_rows", params)
  return {
    "jobs": len(rows),
    "late": [
      {"jid": str(r.get("jid")), "end_time": _iso(r.get("end_time"))}
      for r in rows
      if r.get("late")
    ],
  }


def collect_opa_traffic(db: DbRun, now: datetime) -> dict:
  """Per Omni-Path port, whether ``port_xmit_data`` counts in the window.

  ``port_xmit_data`` is a cumulative flit counter and the monitor collects
  only ports whose link is up, which always carry subnet-manager traffic,
  so a port whose value is 0 on every sample (no positive reading; some
  sentinels allowed) is not measured. A monitor with no working source
  for the counter sends that flat 0 (monitors without the CN5000 fix) or
  ``READ_FAILED`` (-3), so a port with only sentinel rows is not measured
  either.

  Index: the time-leading ``host_data`` unique key over the
  ``nvidia_gpu_flops_rows`` window (one hypertable chunk, never a full
  scan; ``type`` and ``event`` filter that range, the same cost as that
  template). Output is one row of counts plus ``OPA_TRAFFIC_EXAMPLES``
  names per failing class.

  Args:
    db (DbRun): Read-only session of the run.
    now (datetime): Aware collection time.

  Returns:
    dict: ``window_start`` / ``window_end`` (ISO), ``event``, ``ports``
    ((host, dev) pairs with rows), ``rows``, ``sentinel_rows``,
    ``counting`` (a value above 0), ``flat_zero`` (largest value 0),
    ``sentinel_only`` (every row a sentinel), ``flat_zero_examples`` and
    ``sentinel_only_examples``.

  Examples:
    >>> collect_opa_traffic(db, now)  # doctest: +SKIP
  """
  start, end = _host_data_window(now)
  params = {
    "start": start,
    "end": end,
    "event": OPA_TRAFFIC_EVENT,
    "examples": OPA_TRAFFIC_EXAMPLES,
  }
  row = db.query("opa_traffic", "opa_traffic", params)[0]
  out: dict[str, Any] = {
    "window_start": _iso(start),
    "window_end": _iso(end),
    "event": OPA_TRAFFIC_EVENT,
  }
  for key in (
    "ports",
    "rows",
    "sentinel_rows",
    "counting",
    "flat_zero",
    "sentinel_only",
  ):
    out[key] = _int(row.get(key)) or 0
  for key in ("flat_zero_examples", "sentinel_only_examples"):
    out[key] = [str(e) for e in (row.get(key) or [])]
  return out


def collect_power_metrics(db: DbRun, contract: int | None) -> dict:
  """Power metric rows of the newest jobs stamped at the deployed contract.

  Every persist writes a row (a value or a ``no_data_reason``) for each
  catalog metric of the job: a compute, a window-coverage gate failure
  and a failed_final close-out alike, so a job at the contract with
  neither for a ``POWER_METRICS`` member lost it. ``node_gflop_per_wh`` is
  a value whenever the job stored ``avg_flops`` and a
  ``job_cpu_gpu_watt_hours`` of at least ``POWER_MIN_ENERGY_WH`` (the same
  node energy is its denominator).

  Index: ``job_data_metrics_version_idx`` (``metrics_version`` equality,
  ``end_time`` descending, ``POWER_METRICS_JOB_LIMIT`` rows), then
  ``metrics_data_jid_metric_idx`` probes per job: at most
  ``POWER_METRICS_JOB_LIMIT`` x (``len(POWER_METRICS)`` + 5) probes.

  Args:
    db (DbRun): Read-only session of the run.
    contract (int | None): ``METRICS_CONTRACT_VERSION``.

  Returns:
    dict: ``contract``, ``limit``, ``jobs``, ``metrics`` (name ->
    ``with_value`` / ``with_reason`` / ``neither``), ``node_expected``,
    ``node_missing``, ``node_missing_example``, ``cpu_expected`` and
    ``cpu_with_value``.

  Raises:
    SectionSkipped: Without a contract, or below
      ``POWER_METRICS_CONTRACT`` (the metrics do not exist yet).

  Examples:
    >>> collect_power_metrics(db, 20)  # doctest: +SKIP
  """
  if contract is None or contract < POWER_METRICS_CONTRACT:
    raise SectionSkipped(  # noqa: F821
      f"contract {contract} below {POWER_METRICS_CONTRACT}"
    )
  params = {"contract": contract, "limit": POWER_METRICS_JOB_LIMIT}
  jobs = db.query(
    "power_metrics",
    "power_metrics_jobs",
    dict(params, min_wh=POWER_MIN_ENERGY_WH, module_reason=POWER_MODULE_REASON),
  )[0]
  out: dict[str, Any] = {"contract": contract, "limit": params["limit"]}
  for key in (
    "jobs",
    "node_expected",
    "node_missing",
    "cpu_expected",
    "cpu_with_value",
  ):
    out[key] = _int(jobs.get(key)) or 0
  example = jobs.get("node_missing_example")
  out["node_missing_example"] = None if example is None else str(example)
  rows = {
    r["metric"]: r
    for r in db.query("power_metrics", "power_metrics_rows", params)
  }
  out["metrics"] = {}
  for name in POWER_METRICS:
    row = rows.get(name, {})
    value = _int(row.get("with_value")) or 0
    reason = _int(row.get("with_reason")) or 0
    out["metrics"][name] = {
      "with_value": value,
      "with_reason": reason,
      "neither": out["jobs"] - value - reason,
    }
  return out


def collect_last_exit(archive_dir: str | None) -> dict:
  """Read ``{archive_dir}/.update_metrics_last_exit.json`` (byte-capped).

  Args:
    archive_dir (str | None): Archive directory.

  Returns:
    dict: ``present``, ``mtime``, ``size``, ``record`` (the JSON object or
    None) and ``invalid`` (reason or None); or ``skipped``.

  Examples:
    >>> collect_last_exit(None)
    {'skipped': 'archive_dir unknown'}
  """
  if not archive_dir:
    return {"skipped": "archive_dir unknown"}
  return read_capped_json(  # noqa: F821
    os.path.join(archive_dir, LAST_EXIT_BASENAME), LAST_EXIT_MAX_BYTES
  )


def collect_db(
  db: DbRun,
  windows: dict,
  contract: int | None,
  reason: str | None,
  gate_reason: str | None,
  host_name_ext: str | None = None,
) -> dict:
  """Run every DB section in order on one read-only session.

  Args:
    db (DbRun): Read-only session of the run.
    windows (dict): ``compute_windows`` result.
    contract (int | None): ``METRICS_CONTRACT_VERSION``.
    reason (str | None): ``METRICS_FAILED_FINAL_REASON``.
    gate_reason (str | None): ``INSUFFICIENT_DATA_FOR_METRICS_PROCESSING``.
    host_name_ext (str | None): ``[DEFAULT] host_name_ext``; None skips
      ``late_rows``.

  Returns:
    dict: The DB sections keyed by name.

  Examples:
    >>> collect_db(db, windows, 19, "x", "y")  # doctest: +SKIP
  """
  guard = db.col.guard
  return {
    "fresh_coverage": guard(
      "fresh_coverage",
      collect_fresh_coverage,
      db,
      windows,
      contract,
      gate_reason,
    ),
    "backfill": guard("backfill", collect_backfill, db, contract),
    "failed_final": guard(
      "failed_final", collect_failed_final, db, windows, reason
    ),
    "partial_final": guard(
      "partial_final", collect_partial_final, db, windows, contract
    ),
    "artifacts": guard(
      "artifacts", collect_artifacts, db, windows, gate_reason
    ),
    "backfill_cursor": guard("backfill_cursor", collect_backfill_cursor, db),
    "nvidia_gpu_flops_rows": guard(
      "nvidia_gpu_flops_rows",
      collect_nvidia_gpu_flops_rows,
      db,
      windows["now"],
    ),
    "opa_traffic": guard(
      "opa_traffic", collect_opa_traffic, db, windows["now"]
    ),
    "power_metrics": guard(
      "power_metrics", collect_power_metrics, db, contract
    ),
    "late_rows": guard(
      "late_rows", collect_late_rows, db, windows, host_name_ext
    ),
  }


def build_document(
  db: DbRun,
  *,
  windows: dict,
  contract: int | None,
  reason: str | None,
  gate_reason: str | None,
  quiescence_days: float | None,
  archive_dir: str | None,
  collected_at: float,
  host_name_ext: str | None = None,
) -> dict:
  """Assemble the facts document (header, DB sections, last exit, queries).

  Args:
    db (DbRun): Read-only session of the run (its ``db_down`` may
      already be set).
    windows (dict): ``compute_windows`` result.
    contract (int | None): ``METRICS_CONTRACT_VERSION``.
    reason (str | None): ``METRICS_FAILED_FINAL_REASON``.
    gate_reason (str | None): ``INSUFFICIENT_DATA_FOR_METRICS_PROCESSING``.
    quiescence_days (float | None): ``metrics_backfill_quiescence_days``.
    archive_dir (str | None): Archive directory.
    collected_at (float): Unix time of the collection.
    host_name_ext (str | None): ``[DEFAULT] host_name_ext``; None skips
      ``late_rows``.

  Returns:
    dict: The document ``facts_schema.json`` describes.

  Examples:
    >>> build_document(
    ...   db,
    ...   windows=w,
    ...   contract=19,
    ...   reason="x",
    ...   gate_reason="y",
    ...   quiescence_days=7,
    ...   archive_dir="/a",
    ...   collected_at=0.0,
    ... )  # doctest: +SKIP
  """
  doc: dict[str, Any] = {
    "schema_version": SCHEMA_VERSION,
    "collected_at": collected_at,
    "collector_pid": os.getpid(),
    "archive_dir": archive_dir,
    "config": {
      "contract_version": contract,
      "failed_final_reason": reason,
      "gate_failed_reason": gate_reason,
      "quiescence_days": quiescence_days,
      "host_name_ext": host_name_ext,
      "fresh_window_days": FRESH_WINDOW_DAYS,
      "coverage_window_h": [COVERAGE_WINDOW_START_H, COVERAGE_WINDOW_END_H],
      "backfill_count_cap": BACKFILL_COUNT_CAP,
      "statement_timeout_ms": STATEMENT_TIMEOUT_MS,
    },
    "windows": {k: _iso(v) for k, v in windows.items()},
  }
  doc.update(
    collect_db(db, windows, contract, reason, gate_reason, host_name_ext)
  )
  doc["last_exit"] = db.col.guard("last_exit", collect_last_exit, archive_dir)
  doc["queries"] = list(getattr(db.session, "executed", []))
  doc["errors"] = db.col.errors
  return doc


def _resolve_archive_dir(col: _Collector) -> str | None:  # noqa: F821
  """Return ``archive_dir`` from the environment override or conf_parser.

  Args:
    col (_Collector): Error sink (a getter failure is noted).

  Returns:
    str | None: The directory, or None when it cannot be resolved.

  Examples:
    >>> _resolve_archive_dir(_Collector())  # doctest: +SKIP
  """
  override = os.environ.get(ENV_ARCHIVE_DIR, "").strip()
  if override:
    return override
  try:
    from hpcperfstats.dbload.lib import conf_parser

    return conf_parser.get_archive_dir_path() or None
  except Exception as exc:
    col.note("config", f"archive_dir: {type(exc).__name__}: {exc}")
    return None


def _quiescence_days(col: _Collector) -> float | None:  # noqa: F821
  """Return ``metrics_backfill_quiescence_days`` via conf_parser, or None.

  Args:
    col (_Collector): Error sink (a getter failure is noted).

  Returns:
    float | None: Days, or None when the getter failed.

  Examples:
    >>> _quiescence_days(_Collector())  # doctest: +SKIP
  """
  try:
    from hpcperfstats.dbload.lib import conf_parser

    return float(conf_parser.get_metrics_backfill_quiescence_days())
  except Exception as exc:
    col.note("config", f"quiescence_days: {type(exc).__name__}: {exc}")
    return None


def _host_name_ext(col: _Collector) -> str | None:  # noqa: F821
  """Return ``[DEFAULT] host_name_ext`` via conf_parser, or None.

  Args:
    col (_Collector): Error sink (a getter failure is noted).

  Returns:
    str | None: The domain suffix, or None when the getter failed.

  Examples:
    >>> _host_name_ext(_Collector())  # doctest: +SKIP
  """
  try:
    from hpcperfstats.dbload.lib import conf_parser

    return str(conf_parser.get_host_name_ext() or "")
  except Exception as exc:
    col.note("config", f"host_name_ext: {type(exc).__name__}: {exc}")
    return None


def _metrics_constants(
  col: _Collector,  # noqa: F821
) -> tuple[int | None, str | None, str | None]:
  """Import the contract version and the no-data markers after setup.

  Args:
    col (_Collector): Error sink (an import failure is noted).

  Returns:
    tuple[int | None, str | None, str | None]:
    ``(METRICS_CONTRACT_VERSION, METRICS_FAILED_FINAL_REASON,
    INSUFFICIENT_DATA_FOR_METRICS_PROCESSING)``, or Nones when the import
    failed.

  Examples:
    >>> _metrics_constants(_Collector())  # doctest: +SKIP
  """
  try:
    from hpcperfstats.analysis.metrics.lib import metrics

    return (
      int(metrics.METRICS_CONTRACT_VERSION),
      str(metrics.METRICS_FAILED_FINAL_REASON),
      str(metrics.INSUFFICIENT_DATA_FOR_METRICS_PROCESSING),
    )
  except Exception as exc:
    col.note("config", f"metrics constants: {type(exc).__name__}: {exc}")
    return None, None, None


def main() -> int:
  """Set up Django like the pipeline, collect, print one JSON document.

  Returns:
    int: 0 (failures are reported in the document, never as the exit).

  Examples:
    >>> main()  # doctest: +SKIP
    0
  """
  col = _Collector()  # noqa: F821
  db = DbRun(col, None)
  archive_dir = _resolve_archive_dir(col)
  quiescence = _quiescence_days(col)
  host_name_ext = _host_name_ext(col)
  collected_at = datetime.now().timestamp()
  connection = None
  contract = reason = gate_reason = None
  try:
    from hpcperfstats.dbload.lib.django_bootstrap import ensure_django

    ensure_django()
    from django.db import connection
    from django.utils import timezone

    contract, reason, gate_reason = _metrics_constants(col)
    now = timezone.now()
    today_start = timezone.localtime(now).replace(
      hour=0, minute=0, second=0, microsecond=0
    )
    db.session = ReadOnlySession(connection, STATEMENT_TIMEOUT_MS)  # noqa: F821
  except Exception as exc:
    col.note("django", exc)
    db.db_down = f"django setup failed: {type(exc).__name__}"
    now = datetime.now().astimezone()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
  windows = compute_windows(now, today_start, quiescence)
  try:
    doc = build_document(
      db,
      windows=windows,
      contract=contract,
      reason=reason,
      gate_reason=gate_reason,
      quiescence_days=quiescence,
      archive_dir=archive_dir,
      collected_at=collected_at,
      host_name_ext=host_name_ext,
    )
  finally:
    if connection is not None:
      connection.close()
  sys.stdout.write(json.dumps(doc, sort_keys=True, default=str) + "\n")
  return 0


if __name__ == "__main__":
  sys.exit(main())
