"""
The database models of hpcperfstats: job_data, metrics_data, host_data,
proc_data and job_affinity. Maps to TimescaleDB/PostgreSQL tables.

Attributes:
  PAYLOAD_ENCODING_GZIP_JSON: ``payload_encoding`` value of the
    ``job_plot_artifact``, ``job_detail_artifact`` and
    ``public_metrics_artifact`` rows: gzip-compressed UTF-8 JSON.
  TOO_FEW_SAMPLES_SORT_RANKS: Performance ranks that share one label (Too few
    samples to complete) and one sort group.
  SITE_SMOKE_STAFF_USERNAME: Username on the short-lived staff API keys the
    unattended deployed-site smoke mints per run (key rows only; no user
    record, password or OAuth login).
"""

from __future__ import annotations

import hashlib
import secrets
from typing import Any

from django.contrib.auth.hashers import check_password, make_password
from django.contrib.postgres.fields import ArrayField
from django.contrib.postgres.indexes import GinIndex
from django.db import models
from django.db.models import Case, F, IntegerField, Q, Value, When
from django.utils import timezone

PAYLOAD_ENCODING_GZIP_JSON = "gzip_json"
TOO_FEW_SAMPLES_SORT_RANKS = (2, 3, 4)
SITE_SMOKE_STAFF_USERNAME = "site-smoke-staff"


def performance_sort_group_expression(
  rank_field: str = "performance_sort_rank",
) -> Case:
  """
  Collapse the Too-few ranks (``TOO_FEW_SAMPLES_SORT_RANKS``) into group 2.

  Over the stored column (the default) this is the expression the
  ``job_data`` Performance sort indexes are built on, so ``order_by`` on it is
  an index scan; NULL (unranked) stays NULL.

  Args:
    rank_field (str): Field or annotation holding the rank.

  Returns:
    Case: The group expression.

  Examples:
    >>> performance_sort_group_expression().default.name
    'performance_sort_rank'
  """
  return Case(
    When(
      **{f"{rank_field}__in": list(TOO_FEW_SAMPLES_SORT_RANKS)},
      then=Value(2),
    ),
    default=F(rank_field),
    output_field=IntegerField(),
  )


class job_data(models.Model):
  """
  Slurm job accounting record plus persisted metrics bookkeeping per jid.
  """

  jid = models.CharField(primary_key=True, max_length=512)
  submit_time = models.DateTimeField()
  start_time = models.DateTimeField()
  end_time = models.DateTimeField(db_index=True)
  runtime = models.FloatField(blank=True, null=True)
  timelimit = models.FloatField(blank=True, null=True)
  node_hrs = models.FloatField(blank=True, null=True)
  nhosts = models.IntegerField(blank=True, null=True)
  ncores = models.IntegerField(blank=True, null=True)
  username = models.CharField(max_length=64)
  account = models.CharField(max_length=64, blank=True, null=True)
  queue = models.CharField(max_length=64, blank=True, null=True)
  state = models.CharField(max_length=64, blank=True, null=True)
  QOS = models.CharField(max_length=64, blank=True, null=True)
  jobname = models.TextField(blank=True, null=True)
  host_list = ArrayField(models.TextField())
  # Sum over hosts of COUNT(DISTINCT time) in host_data for this job window
  # (jid-scoped live check by default; legacy uses accounting FQDNs from host_list).
  # NULL until first persist.
  metrics_distinct_time_count = models.IntegerField(blank=True, null=True)
  # In-window host_data bounds on accounting hosts; written with metrics persist.
  telemetry_first_time = models.DateTimeField(blank=True, null=True)
  telemetry_last_time = models.DateTimeField(blank=True, null=True)
  # Distinct host_data (type -> events) for the job window; written by update_metrics.
  # API uses this before falling back to live jid_table.schema queries.
  host_data_schema_json = models.JSONField(blank=True, null=True)
  # Set by ingest when host_data for this ended job lands after its metrics
  # were persisted; update_metrics recomputes it and clears the stamp.
  metrics_dirty_at = models.DateTimeField(blank=True, null=True)
  # METRICS_CONTRACT_VERSION the persisted metrics were computed under
  # (lib/metrics.py); NULL until the first persist after migration 0043.
  # The backfill lane recomputes every job whose version is NULL or older.
  metrics_version = models.IntegerField(blank=True, null=True)
  # hosts covering the window / hosts in host_list at compute time; < 1.0
  # labels a partial result (a later dirty stamp recomputes it).
  metrics_coverage = models.FloatField(blank=True, null=True)
  # Set when the backfill lane found this old job's host_data incomplete and
  # skipped it; after metrics_backfill_quiescence_days without new data the
  # job is computed with the hosts that reported. Cleared by persist.
  metrics_skipped_since = models.DateTimeField(blank=True, null=True)
  # Job-list Performance rank (0-6, job_list_performance.py), stored so the
  # list sorts and filters through an index. NULL until update_metrics ranks
  # the job; written only from the live annotation.
  performance_sort_rank = models.SmallIntegerField(blank=True, null=True)

  class Meta:
    """
    Django model metadata for the enclosing model.
    """

    db_table = "job_data"
    managed = True
    indexes = [
      models.Index(fields=["username"], name="job_data_username_idx"),
      models.Index(fields=["account"], name="job_data_account_idx"),
      models.Index(fields=["queue"], name="job_data_queue_idx"),
      models.Index(fields=["state"], name="job_data_state_idx"),
      models.Index(fields=["start_time"], name="job_data_start_time_idx"),
      models.Index(
        fields=["end_time", "username"],
        name="job_data_end_time_username_idx",
      ),
      models.Index(
        fields=["queue", "end_time"], name="job_data_queue_end_time_idx"
      ),
      models.Index(
        fields=["end_time", "state"], name="job_data_end_time_state_idx"
      ),
      GinIndex(fields=["host_list"], name="job_data_host_list_gin_idx"),
      models.Index(
        fields=["metrics_dirty_at"],
        name="job_data_metrics_dirty_idx",
        condition=models.Q(metrics_dirty_at__isnull=False),
      ),
      models.Index(
        fields=["metrics_version", "end_time"],
        name="job_data_metrics_version_idx",
      ),
      models.Index(
        fields=["performance_sort_rank"], name="job_data_perf_rank_idx"
      ),
      # Ascending Performance sort (unranked last), forward scan.
      models.Index(
        performance_sort_group_expression().asc(nulls_last=True),
        F("jid"),
        name="job_data_perf_group_asc_idx",
      ),
      # Descending Performance sort (unranked last), backward scan.
      models.Index(
        performance_sort_group_expression().asc(nulls_first=True),
        F("jid"),
        name="job_data_perf_group_desc_idx",
      ),
      # The update_metrics rank thread fills unranked jobs newest first.
      models.Index(
        F("end_time").desc(),
        F("jid").desc(),
        name="job_data_perf_unranked_idx",
        condition=models.Q(performance_sort_rank__isnull=True),
      ),
    ]

  def __str__(self) -> Any:
    """
    Return string representation (jid).

    Returns:
      Any: Open return polymorphism from ``__str__``: concrete type depends on
      inputs and branch (mapping, scalar, handle, or ``None``-like empty).

    Examples:
      >>> __str__()  # doctest: +SKIP
    """
    return str(self.jid)

  def color(self) -> Any:
    """
    Return the row color for this job state (COMPLETED, FAILED, or other).

    Returns:
      Any: Open return polymorphism from ``color``: concrete type depends on
      inputs and branch (mapping, scalar, handle, or ``None``-like empty).

    Examples:
      >>> job_data().color()  # doctest: +SKIP
    """
    if self.state == "COMPLETED":
      ret_val = "E1EDFA"
    elif self.state == "FAILED":
      ret_val = "FFB2B2"
    else:
      ret_val = "silver"
    return ret_val


class metrics_scheduler_state(models.Model):
  """
  Small key/value rows the update_metrics scheduler persists across passes.

  Today the only row is ``backfill_cursor``: the ``(end_time, jid)`` keyset
  position of the backfill lane's version-stale sweep plus the contract
  version it belongs to, so a restart resumes the lap instead of starting
  from the newest job again.

  Attributes:
    key: Row name (primary key).
    value: JSON payload for that key.
    updated_at: Last write time (auto).
  """

  key = models.CharField(primary_key=True, max_length=64)
  value = models.JSONField(blank=True, null=True)
  updated_at = models.DateTimeField(auto_now=True)

  class Meta:
    """
    Django model metadata for the enclosing model.
    """

    db_table = "metrics_scheduler_state"
    managed = True

  def __str__(self) -> str:
    """
    Return the row key.

    Returns:
      str: The ``key`` value.

    Examples:
      >>> str(metrics_scheduler_state(key="backfill_cursor"))
      'backfill_cursor'
    """
    return str(self.key)


class metrics_data(models.Model):
  """
  Derived metric value per job and (type, metric), unique per triple.
  """

  jid = models.ForeignKey(
    job_data,
    on_delete=models.CASCADE,
    db_column="jid",
    related_name="metrics_data_set",
    blank=True,
    null=True,
  )
  type = models.CharField(max_length=32, blank=True, null=True)
  metric = models.CharField(max_length=32, blank=True, null=True)
  units = models.CharField(max_length=16, blank=True, null=True)
  value = models.FloatField(blank=True, null=True)
  # When value is null after a metrics run, explains why (distinguishes
  # "computed, no data" from legacy incomplete rows that still need update_metrics).
  no_data_reason = models.CharField(max_length=512, blank=True, null=True)
  # Machine-readable monitor value-sentinel evidence behind no_data_reason
  # (per-code host counts, partial devices, bridged/filled shares); the API
  # decides the researcher/staff audience from it, never by parsing text.
  no_data_codes = models.JSONField(blank=True, null=True)

  class Meta:
    """
    Django model metadata for the enclosing model.
    """

    managed = True
    db_table = "metrics_data"
    unique_together = (("jid", "type", "metric"),)
    indexes = [
      models.Index(fields=["metric"], name="metrics_data_metric_idx"),
      models.Index(
        fields=["jid", "metric"], name="metrics_data_jid_metric_idx"
      ),
      models.Index(
        fields=["metric", "value"], name="metrics_data_metric_value_idx"
      ),
      models.Index(
        fields=["jid"],
        name="metrics_data_stale_jid_idx",
        condition=Q(value__isnull=True)
        & (Q(no_data_reason__isnull=True) | Q(no_data_reason="")),
      ),
    ]

  def __str__(self) -> Any:
    """
    Return string representation jid_type_metric.

    Returns:
      Any: Open return polymorphism from ``__str__``: concrete type depends on
      inputs and branch (mapping, scalar, handle, or ``None``-like empty).

    Examples:
      >>> __str__()  # doctest: +SKIP
    """
    return (
      str(self.jid_id or "")
      + "_"
      + str(self.type or "")
      + "_"
      + str(self.metric or "")
    )


class host_data(models.Model):
  """
  TimescaleDB hypertable: per (time, host, type, event, dev) value/delta/arc.

  Job/sample scoping in analysis and Job Detail uses job_data.start_time/end_time
  and job_data.host_list (FQDNs) as the primary path. ``jid`` is filled from the
  monitor sample-header jobid on live listend and archive sync_timedb ingest
  (idle ``-`` stored as NULL) and supports jid-scoped live-distinct / ad-hoc
  queries. ``dev`` is the monitor device id for GPU types (``""`` when absent);
  uniqueness includes ``dev`` so multi-GPU samples at the same timestamp are
  insertable. Shared-node non-GPU rows use ``dev=j:<jid>`` (ingest convention,
  not hardware) so two jobs can share a host second. Table: host_data.
  """

  time = models.DateTimeField(primary_key=True)
  host = models.CharField(max_length=64, blank=True, null=True)
  jid = models.CharField(max_length=32, blank=True, null=True)
  type = models.CharField(max_length=32, blank=True, null=True)
  # Prefer empty string over NULL so UNIQUE(time,host,type,event,dev) works in PG.
  dev = models.CharField(max_length=64, blank=True, null=True)
  event = models.CharField(max_length=64, blank=True, null=True)
  unit = models.CharField(max_length=16, blank=True, null=True)
  # double precision; PG15 was created with real and keeps it (0001).
  value = models.FloatField(null=True)
  arc = models.FloatField(null=True)
  delta = models.FloatField(null=True)

  class Meta:
    """
    Django model metadata for the enclosing model.
    """

    db_table = "host_data"
    unique_together = (("time", "host", "type", "event", "dev"),)
    # (host, time) / (jid, time) duplicated the DESC pair below; dropped in
    # 0045 (equality on the leading column, btrees scan either direction).
    indexes = [
      models.Index(
        fields=["host", "-time"], name="host_data_host_time_desc_idx"
      ),
      models.Index(fields=["jid", "-time"], name="host_data_jid_time_desc_idx"),
      models.Index(
        fields=["jid", "type", "event", "time"],
        name="host_data_jid_type_ev_time_idx",
      ),
      models.Index(
        fields=["dev"],
        name="host_data_dev_j_prefix_idx",
        condition=Q(dev__startswith="j:"),
      ),
    ]


class host_sentinel_summary(models.Model):
  """
  Run-length intervals of monitor value sentinels per series and code.

  One row is a contiguous run of samples in which ``device_count`` of the
  ``total_devices`` device rows of ``(host, type, dev, event)`` carried the
  sentinel ``code`` (``hpcperfstats.lib.monitor_sentinel``). A run is extended
  in place while the same code and counts persist on consecutive samples and
  closes on a code change, a count change or recovery, so the table grows with
  transitions, not time. Shares are run time overlapping a window divided by
  the window time. ``dev`` is the collapsed ``host_data`` dev (``''`` for
  host-summed types).

  Attributes:
    host: Sample host name.
    type: Monitor type name.
    dev: Collapsed device (``''`` for host-summed types).
    event: Event name.
    code: Negative sentinel code.
    start_time: First sample of the run.
    end_time: Last sample of the run.
    device_count: Devices carrying ``code`` in each sample of the run.
    total_devices: Device rows of the series in each sample of the run.
  """

  host = models.CharField(max_length=64)
  type = models.CharField(max_length=32)
  dev = models.CharField(max_length=64, default="", blank=True)
  event = models.CharField(max_length=64)
  code = models.SmallIntegerField()
  start_time = models.DateTimeField()
  end_time = models.DateTimeField()
  device_count = models.IntegerField()
  total_devices = models.IntegerField()

  class Meta:
    """
    Django model metadata for the enclosing model.
    """

    db_table = "host_sentinel_summary"
    constraints = [
      models.UniqueConstraint(
        fields=[
          "host",
          "type",
          "dev",
          "event",
          "code",
          "device_count",
          "total_devices",
          "start_time",
        ],
        name="host_sentinel_summary_run_uniq",
      ),
    ]
    indexes = [
      models.Index(
        fields=["host", "start_time", "end_time"],
        name="host_sentinel_host_window_idx",
      ),
    ]


class proc_data(models.Model):
  """
  Per-process host_proc snapshot per (jid, host, proc). Table: proc_data.

  ``device`` is the full monitor device token (name/pid/cmask/mmask); ``proc``
  is the first path component (process name). Numeric columns mirror monitor
  ``KEYS`` in ``monitor/src/proc.c``.
  """

  jid = models.CharField(max_length=32, blank=True, null=True)
  host = models.CharField(max_length=64, blank=True, null=True)
  proc = models.CharField(max_length=512, blank=True, null=True)
  # Unbounded varchar: the monitor emits the full name/pid/cpus/mems token.
  device = models.CharField(max_length=None, blank=True, null=True)
  uid = models.BigIntegerField(blank=True, null=True)
  vm_peak = models.BigIntegerField(blank=True, null=True)
  vm_size = models.BigIntegerField(blank=True, null=True)
  vm_lck = models.BigIntegerField(blank=True, null=True)
  vm_hwm = models.BigIntegerField(blank=True, null=True)
  vm_rss = models.BigIntegerField(blank=True, null=True)
  vm_data = models.BigIntegerField(blank=True, null=True)
  vm_stk = models.BigIntegerField(blank=True, null=True)
  vm_exe = models.BigIntegerField(blank=True, null=True)
  vm_lib = models.BigIntegerField(blank=True, null=True)
  vm_pte = models.BigIntegerField(blank=True, null=True)
  vm_swap = models.BigIntegerField(blank=True, null=True)
  threads = models.IntegerField(blank=True, null=True)

  class Meta:
    """
    Django model metadata for the enclosing model.
    """

    managed = True
    db_table = "proc_data"
    unique_together = (("jid", "host", "proc"),)
    indexes = [
      models.Index(fields=["jid"]),
    ]

  def __str__(self) -> Any:
    """
    Return string representation (jid, host, proc).

    Returns:
      Any: Open return polymorphism from ``__str__``: concrete type depends on
      inputs and branch (mapping, scalar, handle, or ``None``-like empty).

    Examples:
      >>> __str__()  # doctest: +SKIP
    """
    return f"{self.jid}:{self.host}:{self.proc}"


class job_affinity(models.Model):
  """
  Latest per-job CPU and GPU affinity reported by the monitor.

  One row per ``(jid, host)``. ``cpu_list`` stores Linux list pieces from
  ``%affinity cpus=`` (``sched_getaffinity`` union). ``gpu_list`` stores the
  same 0-based index strings as ``nvidia_gpu`` ``dev``. ``cgroup_controls``
  holds provenance such as ``cg=sched``, not a cgroup path.

  Attributes:
    pk: Composite primary key of ``jid`` and ``host``.
    jid: Slurm job id. Not a foreign key.
    host: Sample host name.
    cpu_list: CPU list pieces from ``%affinity``.
    gpu_list: GPU index strings, empty when ``gpus=-``.
    cgroup_controls: Affinity provenance JSON.
    reported_at: Sample time of the latest mark.
    source: Writer name. Monitor ingest uses ``monitor``.
  """

  pk = models.CompositePrimaryKey("jid", "host")
  jid = models.CharField(max_length=32)
  host = models.CharField(max_length=64)
  cpu_list = models.JSONField(default=list)
  gpu_list = models.JSONField(default=list)
  cgroup_controls = models.JSONField(default=dict)
  reported_at = models.DateTimeField()
  source = models.CharField(max_length=32, default="monitor")

  class Meta:
    """
    Django model metadata for the enclosing model.
    """

    db_table = "job_affinity"
    indexes = [
      # Live co-tenancy check in job_exclusive_hosts (migration 0044).
      models.Index(
        fields=["host", "reported_at"], name="job_affinity_host_reported_idx"
      ),
    ]


class job_plot_artifact(models.Model):
  """
  Persisted Bokeh json_item payloads for job-level plots (gzip-compressed JSON).

  One row per (job, plot_kind, layout). Invalidated when host_data changes for
  the job.
  """

  jid = models.ForeignKey(
    job_data,
    on_delete=models.CASCADE,
    db_column="jid",
    related_name="plot_artifacts",
  )
  plot_kind = models.CharField(max_length=32)
  layout = models.CharField(max_length=16)
  payload_compressed = models.BinaryField()
  payload_encoding = models.CharField(max_length=32)
  input_fingerprint = models.CharField(max_length=64)
  # APP_PLOT_ARTIFACT_SCHEMA_VERSION at write time; null = legacy pre-column rows.
  artifact_schema = models.IntegerField(blank=True, null=True)
  created_at = models.DateTimeField(auto_now_add=True)
  updated_at = models.DateTimeField(auto_now=True)

  class Meta:
    """
    Django model metadata for the enclosing model.
    """

    db_table = "job_plot_artifact"
    managed = True
    constraints = [
      models.UniqueConstraint(
        fields=["jid", "plot_kind", "layout"],
        name="job_plot_artifact_jid_kind_layout_uniq",
      ),
    ]

  def __str__(self) -> Any:
    """
    Return the informal string representation.

    Returns:
      Any: Open return polymorphism from ``__str__``: concrete type depends on
      inputs and branch (mapping, scalar, handle, or ``None``-like empty).

    Examples:
      >>> __str__()  # doctest: +SKIP
    """
    return f"{self.jid_id}:{self.plot_kind}:{self.layout}"


class job_detail_artifact(models.Model):
  """
  Persisted derived job detail/type-detail payloads (gzip-compressed JSON).
  """

  jid = models.ForeignKey(
    job_data,
    on_delete=models.CASCADE,
    db_column="jid",
    related_name="detail_artifacts",
  )
  artifact_kind = models.CharField(max_length=32)
  artifact_scope = models.CharField(max_length=128, default="")
  payload_compressed = models.BinaryField()
  payload_encoding = models.CharField(max_length=32)
  input_fingerprint = models.CharField(max_length=64)
  # APP_DETAIL_ARTIFACT_SCHEMA_VERSION at write time; null = legacy pre-column rows.
  artifact_schema = models.IntegerField(blank=True, null=True)
  created_at = models.DateTimeField(auto_now_add=True)
  updated_at = models.DateTimeField(auto_now=True)

  class Meta:
    """
    Django model metadata for the enclosing model.
    """

    db_table = "job_detail_artifact"
    managed = True
    constraints = [
      models.UniqueConstraint(
        fields=["jid", "artifact_kind", "artifact_scope"],
        name="job_detail_artifact_jid_kind_scope_uniq",
      ),
    ]

  def __str__(self) -> Any:
    """
    Return the informal string representation.

    Returns:
      Any: Open return polymorphism from ``__str__``: concrete type depends on
      inputs and branch (mapping, scalar, handle, or ``None``-like empty).

    Examples:
      >>> __str__()  # doctest: +SKIP
    """
    return f"{self.jid_id}:{self.artifact_kind}:{self.artifact_scope}"


class public_metrics_artifact(models.Model):
  """
  Prewarmed gzip-compressed JSON for anonymous public dashboards.
  """

  scope = models.CharField(max_length=64, db_index=True)
  period_key = models.CharField(max_length=64, db_index=True)
  payload_compressed = models.BinaryField()
  payload_encoding = models.CharField(max_length=32)
  input_fingerprint = models.CharField(max_length=64)
  rebuild_required = models.BooleanField(default=False, db_index=True)
  created_at = models.DateTimeField(auto_now_add=True)
  updated_at = models.DateTimeField(auto_now=True)

  class Meta:
    """
    Django model metadata for the enclosing model.
    """

    db_table = "public_metrics_artifact"
    managed = True
    constraints = [
      models.UniqueConstraint(
        fields=["scope", "period_key"],
        name="public_metrics_artifact_scope_period_uniq",
      ),
    ]

  def __str__(self) -> Any:
    """
    Return the informal string representation.

    Returns:
      Any: Open return polymorphism from ``__str__``: concrete type depends on
      inputs and branch (mapping, scalar, handle, or ``None``-like empty).

    Examples:
      >>> __str__()  # doctest: +SKIP
    """
    return f"{self.scope}:{self.period_key}"


class ApiKey(models.Model):
  """
  API key for programmatic access, bound to an authenticated username.

  Keys are created via an OAuth-protected web page and then used by external
  tools (e.g. hpcperfstats-jobstats, hpcperfstats-sacct-gen) via the
  Authorization: Api-Key header.
  """

  key = models.CharField(max_length=64, primary_key=True)
  key_prefix = models.CharField(max_length=12, db_index=True, default="")
  username = models.CharField(max_length=128, db_index=True)
  created_at = models.DateTimeField(auto_now_add=True)
  last_used_at = models.DateTimeField(null=True, blank=True)
  is_active = models.BooleanField(default=True)
  is_staff = models.BooleanField(default=False)
  expires_at = models.DateTimeField(null=True, blank=True)

  class Meta:
    """
    Django model metadata for the enclosing model.
    """

    db_table = "api_keys"
    managed = True
    # username is already db_index=True; the Meta duplicate was dropped in 0045.

  def __str__(self) -> Any:
    """
    Return short representation prefix@username.

    Returns:
      Any: Open return polymorphism from ``__str__``: concrete type depends on
      inputs and branch (mapping, scalar, handle, or ``None``-like empty).

    Examples:
      >>> __str__()  # doctest: +SKIP
    """
    shown = self.key_prefix or self.key[:8]
    return f"{shown}... for {self.username}"

  @staticmethod
  def hash_raw_key(raw_key: str) -> str:
    """
    Return stable SHA-256 hash for persisted API key lookup.

    Args:
      raw_key (str): String for raw key.

    Returns:
      str: str produced by this call.

    Examples:
      >>> ApiKey().hash_raw_key("x")  # doctest: +SKIP
    """
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()

  @staticmethod
  def make_raw_key() -> str:
    """
    Generate a new API key value shown once to the user.

    Returns:
      str: str produced by this call.

    Examples:
      >>> ApiKey().make_raw_key()  # doctest: +SKIP
    """
    return secrets.token_hex(32)

  @classmethod
  def create_from_raw_key(
    cls, username: str, is_staff: bool, expires_at: Any = None
  ) -> Any:
    """
    Create a key row from a generated raw key, returning (obj, raw_key).

    Args:
      username (str): Username the key authenticates as.
      is_staff (bool): Whether sessions opened from the key are staff.
      expires_at (Any): Aware ``datetime`` after which the key stops
        authenticating, or None for a key that never expires.

    Returns:
      Any: ``(ApiKey, str)``: the saved row and the raw key (shown once).

    Raises:
      ValueError: For ``SITE_SMOKE_STAFF_USERNAME`` without ``expires_at``:
        every smoke staff key must expire.

    Examples:
      >>> ApiKey().create_from_raw_key("x", True)  # doctest: +SKIP
    """
    if username == SITE_SMOKE_STAFF_USERNAME and expires_at is None:
      raise ValueError(f"{SITE_SMOKE_STAFF_USERNAME} keys must expire")
    raw_key = cls.make_raw_key()
    key_hash = cls.hash_raw_key(raw_key)
    obj = cls.objects.create(
      key=key_hash,
      key_prefix=raw_key[:12],
      username=username,
      is_staff=is_staff,
      expires_at=expires_at,
    )
    return obj, raw_key

  @classmethod
  def usable(cls, key_hash: str) -> ApiKey | None:
    """
    Return the active, unexpired key row stored under ``key_hash``.

    A null ``expires_at`` never expires.

    Args:
      key_hash (str): SHA-256 hex of the raw key (the row's primary key).

    Returns:
      ApiKey | None: The row, or None when it is missing, revoked or past
      its ``expires_at``.

    Examples:
      >>> ApiKey.usable(ApiKey.hash_raw_key("k"))  # doctest: +SKIP
    """
    return cls.objects.filter(
      Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now()),
      key=key_hash,
      is_active=True,
    ).first()


class TestLoginUser(models.Model):
  """
  Singleton hashed credential for the INI-gated hidden test-login page.

  Subclasses Django ``Model``. Staff create or replace the single row via the
  staff API; plaintext passwords are never stored.

  Attributes:
    username: Staff-chosen test-login username.
    password_hash: Django password hasher output (never returned by the API).
    created_at: When the singleton row was first created.
    updated_at: When the singleton row was last replaced.
    created_by: Staff username that last wrote the row.
  """

  username = models.CharField(max_length=128)
  password_hash = models.CharField(max_length=256)
  created_at = models.DateTimeField(auto_now_add=True)
  updated_at = models.DateTimeField(auto_now=True)
  created_by = models.CharField(max_length=128)

  class Meta:
    """
    Django model metadata for the enclosing model.
    """

    db_table = "test_login_user"

  def __str__(self) -> str:
    """
    Return the configured test-login username.

    Returns:
      str: Username stored on this singleton row.

    Examples:
      >>> TestLoginUser(username="qa").__str__()
      'qa'
    """
    return self.username

  def check_password(self, raw_password: str) -> bool:
    """
    Return True when *raw_password* matches the stored hash.

    Args:
      raw_password (str): Candidate plaintext from the hidden login form.

    Returns:
      bool: True when Django's hasher accepts the candidate.

    Examples:
      >>> TestLoginUser(password_hash="x").check_password("")
      False
    """
    return bool(check_password(raw_password, self.password_hash))

  @classmethod
  def get_singleton(cls) -> TestLoginUser | None:
    """
    Return the single configured test-login row, or None.

    Returns:
      TestLoginUser | None: First row by primary key, if any.

    Examples:
      >>> TestLoginUser.get_singleton()  # doctest: +SKIP
      None
    """
    return cls.objects.order_by("pk").first()

  @classmethod
  def replace_singleton(
    cls,
    username: str,
    password: str,
    created_by: str,
  ) -> TestLoginUser:
    """
    Create or replace the singleton username and password hash.

    Args:
      username (str): Test-login username chosen by staff.
      password (str): New plaintext password; hashed before save.
      created_by (str): Staff username that submitted the replace.

    Returns:
      TestLoginUser: The persisted singleton row.

    Examples:
      >>> from django.contrib.auth.hashers import make_password
      >>> hashed = make_password("secret12")
      >>> hashed.startswith("pbkdf2_") or hashed.startswith("argon2")
      True
    """
    password_hash = make_password(password)
    obj = cls.get_singleton()
    if obj is None:
      return cls.objects.create(
        username=username,
        password_hash=password_hash,
        created_by=created_by,
      )
    obj.username = username
    obj.password_hash = password_hash
    obj.created_by = created_by
    obj.save(
      update_fields=[
        "username",
        "password_hash",
        "created_by",
        "updated_at",
      ]
    )
    return obj
