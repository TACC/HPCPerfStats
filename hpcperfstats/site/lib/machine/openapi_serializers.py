"""
OpenAPI schema serializers for drf-spectacular (SPA-facing machine API).
"""

from __future__ import annotations

from rest_framework import serializers

from hpcperfstats.dbload.lib.archive_space_forecast import (
  ARCHIVE_SPACE_ALERT_KINDS,
)


class ErrorDetailSerializer(serializers.Serializer):
  """
  Hold ErrorDetailSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  detail = serializers.CharField(required=False)
  error = serializers.CharField(required=False)
  login_url = serializers.CharField(required=False)


class BokehJsonItemField(serializers.JSONField):
  """
  Opaque Bokeh ``json_item`` document for ``Bokeh.embed.embed_item``.

  Must stay free-form JSON so Orval Zod does not strip ``type`` /
    ``attributes``
  from ``doc.roots[]``. SPA embed-time validation is ``parseBokehJsonItem``.
  Do not replace with a nested Serializer that only models ``{id}`` roots.
  """


class SessionBuildSerializer(serializers.Serializer):
  """
  Staff-only deploy identity nested in ``GET /api/session/`` as ``build``.

  Subclasses ``Serializer`` with the ``session_build_payload`` shape; every
  field is null when the image has no identity file or the migration table
  is unreadable.
  """

  commit = serializers.CharField(allow_null=True)
  built_at = serializers.CharField(allow_null=True)
  migration_head = serializers.CharField(allow_null=True)


class SessionInfoSerializer(serializers.Serializer):
  """
  Hold SessionInfoSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  logged_in = serializers.BooleanField()
  username = serializers.CharField()
  is_staff = serializers.BooleanField()
  # Optional in schema: SPA uses build-time site-identity.ts; field still sent for compatibility.
  machine_name = serializers.CharField(required=False)
  # Always sent by session_info; optional so older documented payloads still parse.
  separate_test_login = serializers.BooleanField(required=False)
  # Staff sessions only; absent for non-staff.
  build = SessionBuildSerializer(required=False)


class TestLoginUserSerializer(serializers.Serializer):
  """
  Staff-visible test-login configuration (never includes a password).

  Subclasses ``Serializer`` with the GET/POST response shape for
  ``/api/test-login/user/``.
  """

  configured = serializers.BooleanField()
  username = serializers.CharField(allow_null=True)
  login_url = serializers.CharField()


class TestLoginUserWriteSerializer(serializers.Serializer):
  """
  Staff POST body for creating or replacing the singleton test user.

  Subclasses ``Serializer`` with username and password write fields.
  """

  username = serializers.CharField()
  password = serializers.CharField(write_only=True)


class UserApiKeySerializer(serializers.Serializer):
  """
  Hold UserApiKeySerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  username = serializers.CharField()
  raw_key = serializers.CharField(allow_null=True, required=False)
  key_prefix = serializers.CharField()


class DropStaffResponseSerializer(serializers.Serializer):
  """
  Hold DropStaffResponseSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  ok = serializers.BooleanField()
  message = serializers.CharField()
  is_staff = serializers.BooleanField()


class InvalidateCacheRequestSerializer(serializers.Serializer):
  """
  Hold InvalidateCacheRequestSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  page_path = serializers.CharField()


class InvalidateCacheResponseSerializer(serializers.Serializer):
  """
  Hold InvalidateCacheResponseSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  ok = serializers.BooleanField()
  page_path = serializers.CharField()
  deleted_keys = serializers.IntegerField()
  scanned_keys = serializers.IntegerField(required=False)
  matched_sample = serializers.ListField(
    child=serializers.CharField(), required=False
  )
  truncated_scan = serializers.BooleanField(required=False)


class HomeMetricOptionSerializer(serializers.Serializer):
  """
  Hold HomeMetricOptionSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  type = serializers.CharField()
  metric = serializers.CharField()
  units = serializers.CharField()


class HomeOptionsSerializer(serializers.Serializer):
  """
  Hold HomeOptionsSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  machine_name = serializers.CharField()
  year_list = serializers.ListField(child=serializers.IntegerField())
  date_list = serializers.ListField(
    child=serializers.ListField(
      child=serializers.JSONField(),
      min_length=2,
      max_length=2,
    )
  )
  metrics = HomeMetricOptionSerializer(many=True)
  queues = serializers.ListField(child=serializers.CharField())
  states = serializers.ListField(child=serializers.CharField())


class JobPerformanceSerializer(serializers.Serializer):
  """
  Job list performance column from job_list_performance.summarize_performance.
  """

  label = serializers.CharField(required=False)
  tone = serializers.CharField(required=False)
  aria_label = serializers.CharField(required=False)
  sort_rank = serializers.IntegerField(required=False)


class JobListEntrySerializer(serializers.Serializer):
  """
  Hold JobListEntrySerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  jid = serializers.CharField()
  submit_time = serializers.DateTimeField(allow_null=True, required=False)
  start_time = serializers.DateTimeField(allow_null=True, required=False)
  end_time = serializers.DateTimeField(allow_null=True, required=False)
  runtime = serializers.FloatField(allow_null=True, required=False)
  timelimit = serializers.FloatField(allow_null=True, required=False)
  node_hrs = serializers.FloatField(allow_null=True, required=False)
  nhosts = serializers.IntegerField(allow_null=True, required=False)
  ncores = serializers.IntegerField(allow_null=True, required=False)
  username = serializers.CharField(required=False)
  account = serializers.CharField(required=False, allow_null=True)
  sample_count = serializers.IntegerField(required=False, allow_null=True)
  queue = serializers.CharField(required=False, allow_null=True)
  state = serializers.CharField(required=False, allow_null=True)
  QOS = serializers.CharField(required=False, allow_null=True)
  jobname = serializers.CharField(required=False, allow_null=True)
  host_list = serializers.ListField(
    child=serializers.CharField(), required=False
  )
  performance = JobPerformanceSerializer(required=False)
  color = serializers.CharField(required=False)


class JobListAggregatesSerializer(serializers.Serializer):
  """
  Hold JobListAggregatesSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  total_node_hours = serializers.FloatField(required=False)
  queue_wait_mean_hours = serializers.FloatField(required=False)


class JobListPaginationSerializer(serializers.Serializer):
  """
  Hold JobListPaginationSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  page = serializers.IntegerField(required=False)
  num_pages = serializers.IntegerField(required=False)
  has_previous = serializers.BooleanField(required=False)
  has_next = serializers.BooleanField(required=False)
  previous_page_number = serializers.IntegerField(
    required=False, allow_null=True
  )
  next_page_number = serializers.IntegerField(required=False, allow_null=True)


class JobListPerformanceStatusOptionSerializer(serializers.Serializer):
  """
  Hold JobListPerformanceStatusOptionSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  sort_rank = serializers.IntegerField()
  label = serializers.CharField()


class JobListFilterOptionsTruncatedSerializer(serializers.Serializer):
  """
  Hold JobListFilterOptionsTruncatedSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  usernames = serializers.BooleanField(required=False)
  accounts = serializers.BooleanField(required=False)
  queues = serializers.BooleanField(required=False)


class JobListFilterOptionsSerializer(serializers.Serializer):
  """
  Hold JobListFilterOptionsSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  usernames = serializers.ListField(
    child=serializers.CharField(), required=False
  )
  accounts = serializers.ListField(
    child=serializers.CharField(), required=False
  )
  queues = serializers.ListField(child=serializers.CharField(), required=False)
  states = serializers.ListField(child=serializers.CharField(), required=False)
  performance_statuses = JobListPerformanceStatusOptionSerializer(
    many=True, required=False
  )
  truncated = JobListFilterOptionsTruncatedSerializer(required=False)


class JobListFilterOptionsResponseSerializer(serializers.Serializer):
  """
  Hold JobListFilterOptionsResponseSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  filter_options = JobListFilterOptionsSerializer(
    required=False, allow_null=True
  )


class JobListHistogramEnvelopeSerializer(serializers.Serializer):
  """
  Histogram metadata without embedded Bokeh plot_item payloads.
  """

  title = serializers.CharField(required=False, allow_blank=True)
  metric = serializers.CharField(required=False, allow_blank=True)
  queue = serializers.CharField(required=False, allow_blank=True)
  unavailable_reason = serializers.CharField(required=False, allow_null=True)


class JobListResponseSerializer(serializers.Serializer):
  """
  Hold JobListResponseSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  nj = serializers.IntegerField(required=False)
  job_list = JobListEntrySerializer(many=True, required=False)
  filter_summary = serializers.ListField(
    child=serializers.CharField(), required=False
  )
  filter_options = JobListFilterOptionsSerializer(
    required=False, allow_null=True
  )
  histograms = serializers.DictField(
    child=JobListHistogramEnvelopeSerializer(), required=False
  )
  aggregates = JobListAggregatesSerializer(required=False)
  pagination = JobListPaginationSerializer(required=False)
  qname = serializers.CharField(required=False)
  order_by = serializers.CharField(required=False)
  current_path = serializers.CharField(required=False, allow_null=True)


class JobDetailJobSerializer(JobListEntrySerializer):
  """
  Job detail primary job_data row (extends list entry fields).
  """

  derived_data_status = serializers.CharField(required=False)
  client_url = serializers.CharField(required=False, allow_null=True)
  server_url = serializers.CharField(required=False, allow_null=True)


class JobMetricRowSerializer(serializers.Serializer):
  """
  One row from build_job_metrics_display_list (metrics_data catalog + value).
  """

  type = serializers.CharField(required=False, allow_blank=True)
  metric = serializers.CharField(required=False, allow_blank=True)
  units = serializers.CharField(
    required=False, allow_blank=True, allow_null=True
  )
  value = serializers.FloatField(required=False, allow_null=True)
  no_data_reason = serializers.CharField(
    required=False, allow_blank=True, allow_null=True
  )


class ProcListEntrySerializer(serializers.Serializer):
  """
  One proc_data row returned in job_detail proc_list (host_proc KEYS).
  """

  host = serializers.CharField(
    required=False, allow_null=True, allow_blank=True
  )
  proc = serializers.CharField(
    required=False, allow_null=True, allow_blank=True
  )
  device = serializers.CharField(
    required=False, allow_null=True, allow_blank=True
  )
  uid = serializers.IntegerField(required=False, allow_null=True)
  vm_peak = serializers.IntegerField(required=False, allow_null=True)
  vm_size = serializers.IntegerField(required=False, allow_null=True)
  vm_lck = serializers.IntegerField(required=False, allow_null=True)
  vm_hwm = serializers.IntegerField(required=False, allow_null=True)
  vm_rss = serializers.IntegerField(required=False, allow_null=True)
  vm_data = serializers.IntegerField(required=False, allow_null=True)
  vm_stk = serializers.IntegerField(required=False, allow_null=True)
  vm_exe = serializers.IntegerField(required=False, allow_null=True)
  vm_lib = serializers.IntegerField(required=False, allow_null=True)
  vm_pte = serializers.IntegerField(required=False, allow_null=True)
  vm_swap = serializers.IntegerField(required=False, allow_null=True)
  threads = serializers.IntegerField(required=False, allow_null=True)


class StaffArtifactContractSerializer(serializers.Serializer):
  """
  Staff Job Detail: runtime vs stored plot/detail artifact schema versions.
  """

  current_plot = serializers.IntegerField()
  current_detail = serializers.IntegerField()
  db_plot = serializers.ListField(child=serializers.IntegerField())
  db_detail = serializers.ListField(child=serializers.IntegerField())


class GpuInventoryEntrySerializer(serializers.Serializer):
  """
  Per-(host,dev) GPU util/power for Job Detail Resources inventory.
  """

  host = serializers.CharField()
  dev = serializers.CharField()
  type = serializers.CharField(required=False, allow_blank=True)
  util_max = serializers.FloatField(required=False, allow_null=True)
  util_mean = serializers.FloatField(required=False, allow_null=True)
  power_max_w = serializers.FloatField(required=False, allow_null=True)
  sample_count = serializers.IntegerField(required=False, allow_null=True)


class JobDetailResponseSerializer(serializers.Serializer):
  """
  Hold JobDetailResponseSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  job_data = JobDetailJobSerializer(required=False)
  host_list = serializers.ListField(
    child=serializers.CharField(), required=False
  )
  metrics_list = serializers.ListField(
    child=JobMetricRowSerializer(),
    required=False,
  )
  metrics = serializers.JSONField(required=False)
  gpu = serializers.JSONField(required=False)
  fsio = serializers.JSONField(required=False)
  xalt_data = serializers.DictField(required=False)
  schema = serializers.DictField(required=False)
  proc_list = serializers.ListField(
    child=ProcListEntrySerializer(), required=False
  )
  derived_data_status = serializers.CharField(required=False)
  client_url = serializers.CharField(required=False, allow_null=True)
  server_url = serializers.CharField(required=False, allow_null=True)
  gpu_active = serializers.IntegerField(required=False, allow_null=True)
  gpu_utilization_max = serializers.FloatField(required=False, allow_null=True)
  gpu_utilization_mean = serializers.FloatField(required=False, allow_null=True)
  gpu_count = serializers.IntegerField(required=False, allow_null=True)
  gpu_inventory = serializers.ListField(
    child=GpuInventoryEntrySerializer(),
    required=False,
  )
  multiprecision_cpu_plot_item = BokehJsonItemField(
    required=False, allow_null=True
  )
  multiprecision_cpu_unavailable_reason = serializers.CharField(
    required=False, allow_null=True
  )
  multiprecision_gpu_plot_item = BokehJsonItemField(
    required=False, allow_null=True
  )
  multiprecision_gpu_unavailable_reason = serializers.CharField(
    required=False, allow_null=True
  )
  staff_metrics_distinct_time_count = serializers.IntegerField(
    required=False, allow_null=True
  )
  staff_artifact_contract = StaffArtifactContractSerializer(required=False)
  is_shared_node = serializers.BooleanField(required=False)


class JobPlotsResponseSerializer(serializers.Serializer):
  """
  Legacy plot keys returned by job_plots (summary, roofline, GPU roofline).
  """

  mscript = serializers.CharField(required=False, allow_blank=True)
  mdiv = serializers.CharField(required=False, allow_blank=True)
  mplot_item = BokehJsonItemField(required=False, allow_null=True)
  mplot_unavailable_reason = serializers.CharField(
    required=False, allow_null=True
  )
  rscript = serializers.CharField(required=False, allow_blank=True)
  rdiv = serializers.CharField(required=False, allow_blank=True)
  rplot_item = BokehJsonItemField(required=False, allow_null=True)
  rplot_unavailable_reason = serializers.CharField(
    required=False, allow_null=True
  )
  grscript = serializers.CharField(required=False, allow_blank=True)
  grdiv = serializers.CharField(required=False, allow_blank=True)
  grplot_item = BokehJsonItemField(required=False, allow_null=True)
  grplot_unavailable_reason = serializers.CharField(
    required=False, allow_null=True
  )
  grplot_bw_axis = serializers.ChoiceField(
    choices=["memory_bw", "pcie_nvlink"],
    required=False,
    allow_null=True,
  )
  status = serializers.CharField(required=False)
  detail = serializers.CharField(required=False)
  retry_after_seconds = serializers.IntegerField(required=False)
  loading_plots = serializers.ListField(
    child=serializers.CharField(), required=False
  )
  progressive = serializers.BooleanField(required=False)
  plot = serializers.CharField(required=False)
  plot_item = BokehJsonItemField(required=False, allow_null=True)
  unavailable_reason = serializers.CharField(required=False, allow_null=True)


class JobListHistogramResponseSerializer(serializers.Serializer):
  """
  Per-metric histogram envelope from job_list_histograms.
  """

  group = serializers.CharField(required=False)
  metric = serializers.CharField(required=False, allow_null=True)
  nj = serializers.IntegerField(required=False)
  histogram_nj = serializers.IntegerField(required=False)
  histogram_sampled = serializers.BooleanField(required=False)
  title = serializers.CharField(required=False, allow_blank=True)
  plot_item_thumb = BokehJsonItemField(required=False, allow_null=True)
  plot_item_full = BokehJsonItemField(required=False, allow_null=True)
  plot_unavailable_reason = serializers.CharField(
    required=False, allow_null=True
  )


class JobListHistogramBatchResponseSerializer(serializers.Serializer):
  """
  Batch histogram envelope from job_list_histograms_batch.
  """

  nj = serializers.IntegerField(required=False)
  histogram_nj = serializers.IntegerField(required=False)
  histogram_sampled = serializers.BooleanField(required=False)
  histograms = JobListHistogramResponseSerializer(many=True, required=False)


class TypeDetailResponseSerializer(serializers.Serializer):
  """
  Hold TypeDetailResponseSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  type_name = serializers.CharField(required=False)
  jobid = serializers.CharField(required=False)
  tplot_item = BokehJsonItemField(required=False, allow_null=True)
  tplot_unavailable_reason = serializers.CharField(
    required=False, allow_null=True
  )
  stats_data = serializers.ListField(
    child=serializers.JSONField(), required=False
  )
  schema = serializers.ListField(child=serializers.JSONField(), required=False)
  status = serializers.CharField(required=False)


class HostPlotResponseSerializer(serializers.Serializer):
  """
  Hold HostPlotResponseSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  host = serializers.CharField()
  plot_item = BokehJsonItemField(allow_null=True)
  plot_unavailable_reason = serializers.CharField(
    allow_null=True, required=False
  )
  end_time__gte = serializers.CharField()
  end_time__lte = serializers.CharField()


class AdminMonitorHostStatSerializer(serializers.Serializer):
  """
  Hold AdminMonitorHostStatSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  host = serializers.CharField(required=False, allow_blank=True)
  last_time = serializers.CharField(required=False, allow_null=True)
  age_bucket = serializers.CharField(required=False, allow_blank=True)


class AdminMonitorDataQualityCheckSerializer(serializers.Serializer):
  """
  One Q1-Q4 data-quality check from ``admin_monitor_data_quality``.

  Subclasses ``Serializer`` with the per-check wire shape: the measured
  ``value`` in ``unit`` against the ``warn`` / ``fail`` thresholds.
  """

  id = serializers.ChoiceField(choices=["Q1", "Q2", "Q3", "Q4"])
  value = serializers.FloatField(allow_null=True)
  unit = serializers.CharField()
  warn = serializers.FloatField(allow_null=True)
  fail = serializers.FloatField(allow_null=True)
  status = serializers.ChoiceField(choices=["ok", "warn", "fail", "unknown"])
  detail = serializers.CharField(allow_blank=True)


class AdminMonitorDataQualitySerializer(serializers.Serializer):
  """
  ``section=data_quality`` payload: the four checks and their compute time.

  Subclasses ``Serializer``; ``computed_at`` is an ISO-8601 timestamp.
  """

  checks = AdminMonitorDataQualityCheckSerializer(many=True)
  computed_at = serializers.CharField()


class AdminMonitorArchiveSpaceSerializer(serializers.Serializer):
  """
  ``section=archive_space`` payload: ``archive_space_forecast.Forecast``.

  Subclasses ``Serializer``; times are Unix seconds and a null value is one
  that is not measured or not heading towards the limit.
  """

  version = serializers.IntegerField()
  at = serializers.FloatField()
  free_bytes = serializers.IntegerField()
  free_rate = serializers.FloatField(allow_null=True)
  reclaim_per_h = serializers.FloatField(allow_null=True)
  node_spool_s = serializers.FloatField()
  node_spool_reported = serializers.BooleanField()
  blocked_since = serializers.FloatField(allow_null=True)
  loss_s = serializers.FloatField(allow_null=True)
  sealed_full_days = serializers.FloatField(allow_null=True)
  alerts = serializers.ListField(
    child=serializers.ChoiceField(choices=ARCHIVE_SPACE_ALERT_KINDS)
  )


class AdminMonitorResponseSerializer(serializers.Serializer):
  """
  Section keys at top level; only one or a combined bundle is present per.
  """

  host_stats = AdminMonitorHostStatSerializer(many=True, required=False)
  rabbitmq_host_stats = AdminMonitorHostStatSerializer(
    many=True, required=False
  )
  cache_stats = serializers.DictField(required=False)
  rabbitmq_stats = serializers.DictField(required=False)
  timescaledb_stats = serializers.DictField(required=False)
  xalt_stats = serializers.DictField(required=False)
  telemetry_health = serializers.DictField(required=False)
  ingest_coverage = serializers.DictField(required=False)
  data_quality = AdminMonitorDataQualitySerializer(required=False)
  archive_space = AdminMonitorArchiveSpaceSerializer(
    required=False, allow_null=True
  )


class HealthCheckSerializer(serializers.Serializer):
  """
  One dependency check returned by ``GET /api/health/ready/``.

  Subclasses ``Serializer``; ``detail`` never carries exception text.
  """

  name = serializers.CharField()
  ok = serializers.BooleanField()
  detail = serializers.CharField(allow_blank=True)


class HealthReadySerializer(serializers.Serializer):
  """
  Staff readiness response: overall ``ok`` plus per-dependency checks.

  Subclasses ``Serializer``; the same body is sent with 200 and 503.
  """

  ok = serializers.BooleanField()
  checks = HealthCheckSerializer(many=True)


class ClientErrorReportSerializer(serializers.Serializer):
  """
  Request body of ``POST /api/client-error/`` (at most 4096 bytes).

  Subclasses ``Serializer``; documents the fields ``client_error`` parses.
  """

  message = serializers.CharField(allow_blank=True)
  digest = serializers.CharField(allow_null=True, allow_blank=True)
  path = serializers.CharField(allow_blank=True)
  request_id = serializers.CharField(allow_null=True, allow_blank=True)


class JobMonitorRowSerializer(serializers.Serializer):
  """
  Hold JobMonitorRowSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  username = serializers.CharField(required=False, allow_blank=True)
  total_jobs = serializers.IntegerField(required=False)
  failed_jobs = serializers.IntegerField(required=False)
  failed_rate = serializers.FloatField(required=False)
  timedout_jobs = serializers.IntegerField(required=False)
  timedout_rate = serializers.FloatField(required=False)


class JobMonitorResponseSerializer(serializers.Serializer):
  """
  Hold JobMonitorResponseSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  window_days = serializers.IntegerField(required=False)
  start_time = serializers.CharField(required=False)
  end_time = serializers.CharField(required=False)
  results = JobMonitorRowSerializer(many=True, required=False)


class JobMonitorGpuRowSerializer(serializers.Serializer):
  """
  Hold JobMonitorGpuRowSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  username = serializers.CharField(required=False, allow_blank=True)
  gpu_count_total = serializers.IntegerField(required=False, allow_null=True)
  gpu_active_total = serializers.IntegerField(required=False, allow_null=True)
  gpu_active_percentage = serializers.FloatField(
    required=False, allow_null=True
  )
  has_data = serializers.BooleanField(required=False)


class JobMonitorGpuResponseSerializer(JobMonitorGpuRowSerializer):
  """
  Single-user GPU rollup or batch wrapper with ``results``.
  """

  results = JobMonitorGpuRowSerializer(many=True, required=False)


def _nullable_float() -> serializers.FloatField:
  """
  A required float field that may be JSON null (no data for the bucket).

  Returns:
    serializers.FloatField: New field instance.

  Examples:
    >>> _nullable_float().allow_null
    True
  """
  return serializers.FloatField(allow_null=True)


class PowerEfficiencySeriesSerializer(serializers.Serializer):
  """
  One table series of a power efficiency section that holds a value.
  """

  key = serializers.CharField()
  label = serializers.CharField()
  units = serializers.CharField()


class PowerEfficiencyBucketRowSerializer(serializers.Serializer):
  """
  Bucket identity, job count and prorated node-hours shared by every row.
  """

  bucket_start = serializers.DateTimeField()
  bucket_end = serializers.DateTimeField()
  label = serializers.CharField()
  partial = serializers.BooleanField()
  hours = serializers.FloatField()
  jobs = serializers.IntegerField()
  node_hours = serializers.FloatField()


class PowerEfficiencyEnergyRowSerializer(PowerEfficiencyBucketRowSerializer):
  """
  ``energy_efficiency`` bucket row: energy, power and efficiency means.

  Extends the bucket row with nullable energy-, node-hour- and GPU-hour
  weighted means.
  """

  energy_kwh = _nullable_float()
  energy_coverage_pct = _nullable_float()
  mean_node_power_w = _nullable_float()
  cpu_energy_kwh = _nullable_float()
  gpu_energy_kwh = _nullable_float()
  cpu_gflop_per_wh = _nullable_float()
  gpu_gflop_per_wh = _nullable_float()
  node_gflop_per_wh = _nullable_float()
  cpu_allocation_use_pct = _nullable_float()
  gpu_util_pct = _nullable_float()
  gpu_fp64_active = _nullable_float()
  cpu_flop_peak_pct = _nullable_float()


class PowerEfficiencyMachineUseRowSerializer(
  PowerEfficiencyBucketRowSerializer
):
  """
  ``machine_use`` bucket row: distinct hosts, capacity and machine use.

  Extends the bucket row with the lower-bound capacity, the capped and raw
  use percent and the over-capacity flag.
  """

  energy_kwh = _nullable_float()
  energy_per_node_hour_wh = _nullable_float()
  distinct_hosts = serializers.IntegerField()
  capacity_node_hours = serializers.FloatField()
  machine_use_pct = _nullable_float()
  machine_use_raw_pct = _nullable_float()
  over_capacity = serializers.BooleanField()


class PowerEfficiencyPrecisionRowSerializer(PowerEfficiencyBucketRowSerializer):
  """
  ``precision`` bucket row: energy-weighted CPU and GPU computation mix.

  Extends the bucket row with nullable instruction rates (Ginstr/s) and
  GPU pipe activity percents.
  """

  energy_kwh = _nullable_float()
  cpu_fp64_instr = _nullable_float()
  cpu_fp32_instr = _nullable_float()
  cpu_fp16_instr = _nullable_float()
  cpu_int8_ops = _nullable_float()
  cpu_int16_ops = _nullable_float()
  gpu_fp64_active = _nullable_float()
  gpu_fp32_active = _nullable_float()
  gpu_fp16_active = _nullable_float()
  gpu_tensor_active = _nullable_float()
  gpu_tensor_hmma_active = _nullable_float()
  gpu_tensor_imma_active = _nullable_float()
  gpu_tensor_dmma_active = _nullable_float()
  gpu_integer_active = _nullable_float()


class PowerEfficiencyIndicatorRowSerializer(PowerEfficiencyBucketRowSerializer):
  """
  ``indicators`` bucket row: GPU throttle counts, time shares and replays.

  Extends the bucket row with job counts per throttle source, the five
  energy-weighted flag time shares and prorated PCIe replays.
  """

  energy_kwh = _nullable_float()
  gpu_jobs = serializers.IntegerField()
  throttled_jobs = serializers.IntegerField()
  or_source_jobs = serializers.IntegerField()
  fallback_source_jobs = serializers.IntegerField()
  gpu_thr_sw_power_cap_pct = _nullable_float()
  gpu_thr_hw_slowdown_pct = _nullable_float()
  gpu_thr_sw_thermal_pct = _nullable_float()
  gpu_thr_hw_thermal_pct = _nullable_float()
  gpu_thr_hw_power_brake_pct = _nullable_float()
  gpu_pcie_replays = _nullable_float()


class PowerEfficiencyFlagRowSerializer(serializers.Serializer):
  """
  Jobs and energy for one decoded GPU clock event reason in one bucket.
  """

  bucket_start = serializers.DateTimeField()
  label = serializers.CharField()
  flag = serializers.IntegerField()
  flag_label = serializers.CharField()
  jobs = serializers.IntegerField()
  energy_kwh = _nullable_float()
  fallback_jobs = serializers.IntegerField()


class PowerEfficiencySentinelRowSerializer(serializers.Serializer):
  """
  Monitor read-failure runs of one (type, sentinel code) in the window.
  """

  type = serializers.CharField()
  code = serializers.IntegerField()
  code_name = serializers.CharField()
  description = serializers.CharField()
  runs = serializers.IntegerField()
  hosts = serializers.IntegerField()
  first_start = serializers.DateTimeField()
  last_end = serializers.DateTimeField()


class PowerEfficiencyTopJobSerializer(serializers.Serializer):
  """
  One of the top-energy jobs of the window with efficiency and throttle.
  """

  jid = serializers.CharField()
  username = serializers.CharField()
  start_time = serializers.DateTimeField()
  end_time = serializers.DateTimeField()
  nhosts = serializers.IntegerField(allow_null=True)
  node_hours = _nullable_float()
  energy_kwh = _nullable_float()
  cpu_energy_kwh = _nullable_float()
  gpu_energy_kwh = _nullable_float()
  mean_node_power_w = _nullable_float()
  cpu_allocation_use_pct = _nullable_float()
  gpu_util_pct = _nullable_float()
  cpu_gflop_per_wh = _nullable_float()
  gpu_gflop_per_wh = _nullable_float()
  node_gflop_per_wh = _nullable_float()
  throttle_mask = serializers.IntegerField(allow_null=True)
  throttle_flags = serializers.ListField(child=serializers.CharField())
  throttle_source = serializers.ChoiceField(
    choices=["or", "max_fallback"], allow_null=True
  )


class PowerEfficiencyTotalsSerializer(serializers.Serializer):
  """
  ``summary`` window totals.
  """

  jobs = serializers.IntegerField()
  node_hours = serializers.FloatField()
  energy_kwh = _nullable_float()
  energy_coverage_pct = _nullable_float()
  mean_node_power_w = _nullable_float()
  cpu_allocation_use_pct = _nullable_float()
  gpu_util_pct = _nullable_float()
  gpu_active_pct = _nullable_float()
  distinct_hosts = serializers.IntegerField()


class PowerEfficiencyEnvelopeSerializer(serializers.Serializer):
  """
  Fields every ``GET /api/power_efficiency/`` section response carries.
  """

  days = serializers.IntegerField()
  bucket = serializers.ChoiceField(choices=["day", "week", "month"])
  bucket_requested = serializers.ChoiceField(
    choices=["auto", "day", "week", "month"]
  )
  window_start = serializers.DateTimeField()
  window_end = serializers.DateTimeField()
  timezone = serializers.CharField()


class PowerEfficiencySummarySerializer(PowerEfficiencyEnvelopeSerializer):
  """
  ``section=summary``: the envelope plus window ``totals``.
  """

  section = serializers.ChoiceField(choices=["summary"])
  totals = PowerEfficiencyTotalsSerializer()


class _PowerEfficiencyChartSerializer(PowerEfficiencyEnvelopeSerializer):
  """
  Envelope plus the chart section fields: series, Bokeh plot and notes.

  Subclasses add ``section`` and typed ``rows``.
  """

  series = PowerEfficiencySeriesSerializer(many=True)
  plot = BokehJsonItemField(allow_null=True)
  notes = serializers.ListField(child=serializers.CharField())


class PowerEfficiencyEnergySerializer(_PowerEfficiencyChartSerializer):
  """
  ``section=energy_efficiency``: per-bucket energy and efficiency rows.
  """

  section = serializers.ChoiceField(choices=["energy_efficiency"])
  rows = PowerEfficiencyEnergyRowSerializer(many=True)


class PowerEfficiencyMachineUseSerializer(_PowerEfficiencyChartSerializer):
  """
  ``section=machine_use``: per-bucket capacity and machine use rows.
  """

  section = serializers.ChoiceField(choices=["machine_use"])
  rows = PowerEfficiencyMachineUseRowSerializer(many=True)


class PowerEfficiencyPrecisionSerializer(_PowerEfficiencyChartSerializer):
  """
  ``section=precision``: per-bucket computation mix rows.
  """

  section = serializers.ChoiceField(choices=["precision"])
  rows = PowerEfficiencyPrecisionRowSerializer(many=True)


class PowerEfficiencyIndicatorsSerializer(_PowerEfficiencyChartSerializer):
  """
  ``section=indicators``: throttle rows plus flag, read-failure and
  top-energy job tables.
  """

  section = serializers.ChoiceField(choices=["indicators"])
  rows = PowerEfficiencyIndicatorRowSerializer(many=True)
  flag_rows = PowerEfficiencyFlagRowSerializer(many=True)
  sentinel_rows = PowerEfficiencySentinelRowSerializer(many=True)
  sentinel_host_count = serializers.IntegerField()
  top_jobs = PowerEfficiencyTopJobSerializer(many=True)


class PowerEfficiencyErrorSerializer(ErrorDetailSerializer):
  """
  Error body of ``GET /api/power_efficiency/``: the shared error keys plus
  the allowed values (400) or the failed section (503).
  """

  allowed = serializers.ListField(child=serializers.CharField(), required=False)
  section = serializers.CharField(required=False)


class SacctIngestResponseSerializer(serializers.Serializer):
  """
  Hold SacctIngestResponseSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  ok = serializers.BooleanField(required=False)
  message = serializers.CharField(required=False)
  detail = serializers.CharField(required=False)


class PublicClusterMetricBlockSerializer(serializers.Serializer):
  """
  Hold PublicClusterMetricBlockSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  title = serializers.CharField(required=False, allow_blank=True)
  bokeh_histogram_json_item = BokehJsonItemField(
    required=False, allow_null=True
  )


class PublicExpansionFactorHistogramBlockSerializer(serializers.Serializer):
  """
  Hold PublicExpansionFactorHistogramBlockSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  scheduler_expansion_factor_daily_means_in_month_count = (
    serializers.IntegerField(required=False)
  )
  scheduler_expansion_factor_weekly_means_in_year_count = (
    serializers.IntegerField(required=False)
  )
  histogram_bin_edges = serializers.ListField(required=False)
  histogram_counts = serializers.ListField(required=False)
  expansion_factor_definition = serializers.CharField(
    required=False, allow_blank=True
  )
  bokeh_histogram_json_item = BokehJsonItemField(
    required=False, allow_null=True
  )


class PublicDashboardExpansionFactorSectionSerializer(serializers.Serializer):
  """
  Hold PublicDashboardExpansionFactorSectionSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  monthly_period_keys = serializers.ListField(
    child=serializers.CharField(), required=False
  )
  yearly_period_keys = serializers.ListField(
    child=serializers.CharField(), required=False
  )
  monthly_daily_histograms = serializers.DictField(required=False)
  yearly_weekly_histograms = serializers.DictField(required=False)


class PublicDashboardSectionsSerializer(serializers.Serializer):
  """
  Hold PublicDashboardSectionsSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  expansion_factor = PublicDashboardExpansionFactorSectionSerializer(
    required=False
  )


class PublicClusterDashboardSerializer(serializers.Serializer):
  """
  Hold PublicClusterDashboardSerializer state and behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.

  Subclasses ``Serializer``, extending that type with this class's fields and
  behavior.
  """

  status = serializers.CharField(required=False)
  machine_name = serializers.CharField(required=False)
  detail = serializers.CharField(
    required=False, allow_null=True, allow_blank=True
  )
  retry_hint = serializers.CharField(
    required=False, allow_null=True, allow_blank=True
  )
  schema_version = serializers.IntegerField(required=False)
  sections = PublicDashboardSectionsSerializer(required=False)
  section = serializers.CharField(required=False, allow_blank=True)
  grouping = serializers.CharField(required=False, allow_blank=True)
  period_key = serializers.CharField(required=False, allow_blank=True)
  block = PublicExpansionFactorHistogramBlockSerializer(required=False)
  expansion_factors = serializers.DictField(required=False)
  monthly_metrics = PublicClusterMetricBlockSerializer(
    many=True, required=False
  )
