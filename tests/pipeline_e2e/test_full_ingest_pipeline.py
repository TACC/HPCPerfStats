"""Phase 1: RabbitMQ -> listend_drain -> sync_timedb once -> update_metrics."""
from __future__ import annotations

import os
import sys
from datetime import timedelta

import pika
import pytest
from datetime import timezone as dt_timezone
from django.utils import timezone as django_timezone

import hpcperfstats.dbload.lib.conf_parser as cfg
from hpcperfstats.analysis.metrics.lib.columnar.job_table import open_job_table
from hpcperfstats.analysis.metrics.lib.metrics import (
    NOT_MEASURED_BY_MONITOR_BUILD_MSG,
    expected_job_metric_row_count,
    job_metrics_catalog_entries,
)
from hpcperfstats.analysis.metrics.lib.sentinel_reasons import (
    DISABLED_REASON,
    DISABLED_STAFF_NOTE,
    researcher_reason,
)
from hpcperfstats.analysis.metrics.update_metrics import main as update_metrics_main
from hpcperfstats.dbload.sync_timedb import run_ingest_entire_archive_once_for_tests
from hpcperfstats.listend_drain import drain_queue_to_archive
from hpcperfstats.site.lib.machine.models import (
    ApiKey,
    host_data,
    host_sentinel_summary,
    job_data,
    job_plot_artifact,
    metrics_data,
)

from .constants import (
    PIPELINE_E2E_API_RAW_KEY,
    PIPELINE_E2E_HOST_SHORT,
    PIPELINE_E2E_JID,
    PIPELINE_E2E_USERNAME,
    PIPELINE_E2E_GRACE_REDUCED_JOB,
    PIPELINE_E2E_X86_FIT_JOB,
    PIPELINE_E2E_X86_JOBS,
    PIPELINE_E2E_X86_REDUCED_JOB,
)
from .monitor_payloads import (
    GRACE_3_0_E2E_NOT_MEASURED,
    GRACE_E2E_DISABLED_KEYS,
    GRACE_E2E_NOT_COLLECTED,
    GRACE_E2E_REDUCED_EXPECTED,
    PMU_SHARING_E2E_OUTSIDE_PCT,
    PMU_SHARING_E2E_RUNNING_PCT,
    X86_E2E_AMD_EXPECTED,
    X86_E2E_CONTENDED,
    X86_E2E_DISABLED,
    X86_E2E_INTEL_EXPECTED,
    X86_E2E_INTEL_FIT_EXPECTED,
    X86_E2E_INTEL_FP_LANES,
    X86_E2E_PMU_CONTENDED,
    PIPELINE_E2E_GRACE_3_0_JOB,
    pipeline_e2e_grace_3_0_publish_bodies,
    pipeline_e2e_grace_publish_bodies,
    pipeline_e2e_publish_bodies_multihost,
    pipeline_e2e_x86_publish_bodies,
)

_X86_EXPECTED = {"intel": X86_E2E_INTEL_EXPECTED, "amd": X86_E2E_AMD_EXPECTED}


def _require_pipeline_e2e() -> None:
  """Skip unless the workflow script runs this on the compose network."""
  if os.environ.get("HPCPERFSTATS_COMPOSE_NETWORK", "").strip() != "1":
    pytest.skip("Requires compose network (db, rabbitmq, valkey); run workflow script.")
  if os.environ.get("HPCPERFSTATS_PIPELINE_E2E", "").strip().lower() not in (
      "1", "yes", "true"):
    pytest.skip("Pipeline E2E gate is disabled (set HPCPERFSTATS_PIPELINE_E2E=1).")


def _publish_and_ingest(bodies: list[str]) -> None:
  """Publish monitor bodies to RabbitMQ, drain them to the archive, ingest."""
  os.makedirs(cfg.get_daily_archive_dir_path(), exist_ok=True)
  queue_name = cfg.get_rmq_queue()
  connection = pika.BlockingConnection(pika.ConnectionParameters(cfg.get_rmq_server()))
  channel = connection.channel()
  channel.queue_declare(queue=queue_name, durable=True)
  for text in bodies:
    channel.basic_publish(
        exchange="",
        routing_key=queue_name,
        body=text.encode("utf-8"),
        properties=pika.BasicProperties(delivery_mode=2),
    )
  connection.close()
  assert drain_queue_to_archive() == len(bodies)
  # In-process ingest so workers use pytest-django's test DB (a subprocess would
  # follow [DEFAULT] dbname from ini and write to the non-test database).
  run_ingest_entire_archive_once_for_tests()


@pytest.mark.django_db(transaction=True)
def test_full_rabbitmq_ingest_metrics_pipeline():
  _require_pipeline_e2e()

  host_ext = cfg.get_host_name_ext().strip().lstrip(".")
  fqdn = "{}.{}".format(PIPELINE_E2E_HOST_SHORT, host_ext)
  fqdn2 = "{}.{}".format(PIPELINE_E2E_HOST_SHORT + "b", host_ext)
  x86_fqdn = {
      vendor: f"{short}.{host_ext}"
      for vendor, (_jid, short) in PIPELINE_E2E_X86_JOBS.items()
  }
  x86_jids = [jid for jid, _short in PIPELINE_E2E_X86_JOBS.values()]

  kh = ApiKey.hash_raw_key(PIPELINE_E2E_API_RAW_KEY)
  ApiKey.objects.filter(key=kh).delete()
  ApiKey.objects.create(
      key=kh,
      key_prefix=PIPELINE_E2E_API_RAW_KEY[:12],
      username=PIPELINE_E2E_USERNAME,
      is_staff=True,
  )

  # Keep this test restart-safe/idempotent across repeated workflow runs.
  all_jids = [PIPELINE_E2E_JID, *x86_jids]
  metrics_data.objects.filter(jid_id__in=all_jids).delete()
  job_plot_artifact.objects.filter(jid_id__in=all_jids).delete()
  host_data.objects.filter(host__in=[fqdn, fqdn2, *x86_fqdn.values()]).delete()
  job_data.objects.filter(jid__in=all_jids).delete()
  now = django_timezone.now()
  if now.tzinfo is None:
    now = now.replace(tzinfo=dt_timezone.utc)
  end_job = now - timedelta(days=3)
  start_job = end_job - timedelta(hours=2)
  margin = timedelta(minutes=10)
  job_data.objects.create(
      jid=PIPELINE_E2E_JID,
      submit_time=start_job,
      start_time=start_job,
      end_time=end_job,
      username=PIPELINE_E2E_USERNAME,
      host_list=[PIPELINE_E2E_HOST_SHORT, PIPELINE_E2E_HOST_SHORT + "b"],
      state="COMPLETED",
      runtime=7200.0,
      nhosts=2,
      ncores=4,
  )
  for jid, short in PIPELINE_E2E_X86_JOBS.values():
    job_data.objects.create(
        jid=jid,
        submit_time=start_job,
        start_time=start_job,
        end_time=end_job,
        username=PIPELINE_E2E_USERNAME,
        host_list=[short],
        state="COMPLETED",
        runtime=7200.0,
        nhosts=1,
        ncores=2,
    )

  epoch_samples = [
      start_job.timestamp(),
      (start_job + timedelta(minutes=40)).timestamp(),
      (start_job + timedelta(minutes=95)).timestamp(),
      (start_job + timedelta(minutes=150)).timestamp(),
      (end_job - timedelta(minutes=5)).timestamp(),
      (end_job + margin).timestamp(),
  ]

  bodies = pipeline_e2e_publish_bodies_multihost(
      fqdns=[fqdn, fqdn2],
      jid=PIPELINE_E2E_JID,
      epoch_samples=epoch_samples,
  )
  for vendor, (jid, _short) in PIPELINE_E2E_X86_JOBS.items():
    bodies += pipeline_e2e_x86_publish_bodies(
        fqdn=x86_fqdn[vendor],
        jid=jid,
        vendor=vendor,
        epoch_samples=epoch_samples,
    )

  _publish_and_ingest(bodies)

  local_end = django_timezone.localtime(end_job)
  day = local_end.date().isoformat()
  update_metrics_main(
      [sys.argv[0], day, day],
      sleep_after=False,
  )

  assert host_data.objects.filter(host=fqdn).exists()
  assert host_data.objects.filter(host=fqdn2).exists()
  assert host_data.objects.filter(type="amd_x86_pmc").exists()
  assert host_data.objects.filter(type="amd_x86_uncore_df").exists()
  assert host_data.objects.filter(type="arm_aarch64_imc").exists()
  assert host_data.objects.filter(type="amd_gpu").exists()
  assert host_data.objects.filter(
      type="nvidia_gpu", event="gpu_mem_util",
  ).exists()
  assert host_data.objects.filter(
      type="nvidia_gpu", event="gpu_util",
  ).exists()
  # Two-tier ingest: fast samples omit slow-tier events; full samples include them.
  assert not host_data.objects.filter(
      type="nvidia_gpu", event="gpu_mem_used_mb",
  ).filter(value__isnull=True).exists()
  assert job_plot_artifact.objects.filter(jid_id=PIPELINE_E2E_JID).count() >= 1

  catalog_metrics = {e["metric"] for e in job_metrics_catalog_entries()}
  rows = list(metrics_data.objects.filter(jid_id=PIPELINE_E2E_JID))
  assert len(rows) == expected_job_metric_row_count()
  assert {r.metric for r in rows} == catalog_metrics
  half_baked = [
      r for r in rows
      if r.value is None
      and (r.no_data_reason is None or str(r.no_data_reason).strip() == "")
  ]
  assert not half_baked, "metrics_data rows need value or no_data_reason: %r" % (
      [(x.metric, x.value, x.no_data_reason) for x in half_baked],
  )
  # A type the job schema lacks says "collector not found" (with
  # schema_absent codes); every code-backed reason names a type.
  schema = job_data.objects.get(pk=PIPELINE_E2E_JID).host_data_schema_json or {}
  for r in rows:
    codes = r.no_data_codes or {}
    if codes.get("schema_absent"):
      typ = str(r.no_data_reason).split(" ", 1)[0]
      assert r.value is None and typ not in schema, (r.metric, r.no_data_reason)
      assert r.no_data_reason == typ + " collector not found on this node's monitor"
    elif codes.get("codes") and r.value is None:
      assert ": " in str(r.no_data_reason) and "hosts)" in str(r.no_data_reason)
  # Grace PMU sharing (monitor 3.1 Phase 1b, D6): ratios of summed host_cpu_hw rates.
  by_metric = {r.metric: r.value for r in rows}
  for metric, want in (
      ("avg_pmu_running_pct", PMU_SHARING_E2E_RUNNING_PCT),
      ("avg_pmu_outside_pct", PMU_SHARING_E2E_OUTSIDE_PCT),
  ):
    got = by_metric.get(metric)
    assert got is not None and abs(float(got) - want) < 0.5, (
        "%s: expected ~%.1f from synthetic PMU counters, got %r"
        % (metric, want, got)
    )
  # Power and efficiency metrics (contract 20) from the synthetic
  # gpu_flops_rate, gpu_pcie_replay_counter, clocks_event_reasons (host a
  # 0x3, host b 0x5) and host_roofline_peak rows.
  assert by_metric["gpu_clock_reasons_or"] == float(0x4 | 0x2)
  assert abs(float(by_metric["gpu_thr_sw_power_cap_pct"]) - 50.0) < 0.5
  for metric in (
      "gpu_thr_hw_slowdown_pct",
      "gpu_thr_sw_thermal_pct",
      "gpu_thr_hw_thermal_pct",
      "gpu_thr_hw_power_brake_pct",
  ):
    assert by_metric[metric] == 0.0, metric
  assert float(by_metric["gpu_pcie_replays"]) >= 2.0
  for metric in ("cpu_gflop_per_wh", "gpu_gflop_per_wh", "node_gflop_per_wh"):
    assert by_metric[metric] is not None and float(by_metric[metric]) > 0, (
        metric,
        [(r.no_data_reason) for r in rows if r.metric == metric],
    )
  assert 0.0 < float(by_metric["cpu_flop_peak_pct"]) < 100.0
  assert by_metric["gpu_mem_bw_peak_pct"] is not None
  assert float(by_metric["gpu_mem_bw_peak_pct"]) >= 0.0
  # x86 direct perf (monitor 3.1 Phases 2+3): Intel SPR Max FP_ARITH
  # instructions + HBM CAS + wrapping RAPL, AMD Zen5 FLOP lifetimes. The
  # same numbers are proven on the host by test_pipeline_e2e_x86_payloads.
  assert host_data.objects.filter(
      type="host_cpu_hw", event="amd_fp_dp_ops", value__gt=0,
  ).exists()
  assert host_data.objects.filter(
      type="intel_x86_uncore_imc_spr", event="hbm_cas_reads",
  ).exists()
  for vendor, (jid, _short) in PIPELINE_E2E_X86_JOBS.items():
    x86_rows = list(metrics_data.objects.filter(jid_id=jid))
    assert {r.metric for r in x86_rows} == catalog_metrics, jid
    x86_values = {r.metric: r.value for r in x86_rows}
    for metric, want in _X86_EXPECTED[vendor].items():
      got = x86_values.get(metric)
      assert got is not None and abs(float(got) - want) <= 0.01 * abs(want), (
          f"{jid} {metric}: expected ~{want:.3f}, got {got!r}"
      )
  numeric = sum(1 for r in rows if r.value is not None)
  # NFS detail + a few ratio/imbalance metrics may stay ``None`` with reasons.
  assert numeric >= 35, (
      "Expected most catalog metrics numeric from rich synthetic telemetry; "
      "got %d / %d. Nulls: %s"
      % (
          numeric,
          len(rows),
          sorted(r.metric for r in rows if r.value is None),
      )
  )


@pytest.mark.django_db(transaction=True)
def test_sentinel_values_ingest_end_to_end():
  """Monitor value sentinels through RabbitMQ -> listend -> sync_timedb.

  A bridgeable code (-3 READ_FAILED) on one IB sample keeps the code in
  ``value`` with NULL delta/arc and the next sample's delta spans the gap; an
  all-device chain-breaking code (-2) on host_cpu is stored once as the code;
  ``host_sentinel_summary`` gets the runs.
  """
  _require_pipeline_e2e()
  host_ext = cfg.get_host_name_ext().strip().lstrip(".")
  fqdn = "{}s.{}".format(PIPELINE_E2E_HOST_SHORT, host_ext)
  host_data.objects.filter(host=fqdn).delete()
  host_sentinel_summary.objects.filter(host=fqdn).delete()
  header = (
      "$hpcperfstats 3.1\n$hostname {h}\n$uname Linux x86_64 5.14.0 test\n"
      "$uptime 1\n$build x86_64-ver3.1-hw-ib-likwid-full\n"
      "!host_ib port_xmit_data,E port_rcv_data,E\n"
      "!host_cpu user,E,U=cs idle,E,U=cs\n"
  ).format(h=fqdn)
  base = (django_timezone.now() - timedelta(days=3)).timestamp()
  ib = ["1000 2000", "-3 -3", "1600 2600", "1700 2700"]
  cpu = [("10 90", "11 91"), ("-2 -2", "-2 -2"), ("30 70", "31 71"), ("40 60", "41 61")]
  bodies = [header]
  for i, (ib_v, (c0, c1)) in enumerate(zip(ib, cpu, strict=True)):
    bodies.append(
        "%.6f sjob %s\nhost_ib mlx5_0.1 %s\nhost_cpu 0 %s\nhost_cpu 1 %s\n"
        % (base + 60 * i, fqdn, ib_v, c0, c1)
    )
  bodies.append(header)

  _publish_and_ingest(bodies)

  ib_rows = {
      round(r.time.timestamp() - base): r
      for r in host_data.objects.filter(host=fqdn, type="host_ib", event="port_xmit_data")
  }
  assert ib_rows[60].value == -3
  assert ib_rows[60].delta is None and ib_rows[60].arc is None
  assert ib_rows[120].delta == 600  # bridged: 1600 - 1000 over the gap
  assert ib_rows[120].arc == pytest.approx(600 / 120)
  cpu_rows = {
      round(r.time.timestamp() - base): r
      for r in host_data.objects.filter(host=fqdn, type="host_cpu", event="user")
  }
  assert cpu_rows[60].value == -2
  assert cpu_rows[120].delta is None  # -2 breaks the chain
  assert cpu_rows[180].delta == 20
  assert not host_data.objects.filter(host=fqdn, value__lt=0, delta__isnull=False).exists()
  runs = {
      (r.type, r.event, r.code, r.device_count, r.total_devices)
      for r in host_sentinel_summary.objects.filter(host=fqdn)
  }
  assert ("host_ib", "port_xmit_data", -3, 1, 1) in runs
  assert ("host_cpu", "user", -2, 2, 2) in runs


def _run_single_host_job(job, bodies_for):
  """Publish one host's capture in its own job, ingest it and run metrics.

  ``bodies_for(fqdn, jid, epoch_samples)`` returns the AMQP bodies. Returns
  the host FQDN, the sample count and the job's metric rows by name.
  """
  _require_pipeline_e2e()
  jid, short = job
  fqdn = "{}.{}".format(short, cfg.get_host_name_ext().strip().lstrip("."))
  for model in (metrics_data, job_plot_artifact):
    model.objects.filter(jid_id=jid).delete()
  host_data.objects.filter(host=fqdn).delete()
  host_sentinel_summary.objects.filter(host=fqdn).delete()
  job_data.objects.filter(jid=jid).delete()
  now = django_timezone.now()
  if now.tzinfo is None:
    now = now.replace(tzinfo=dt_timezone.utc)
  end_job = now - timedelta(days=3)
  start_job = end_job - timedelta(hours=2)
  job_data.objects.create(
      jid=jid,
      submit_time=start_job,
      start_time=start_job,
      end_time=end_job,
      username=PIPELINE_E2E_USERNAME,
      host_list=[short],
      state="COMPLETED",
      runtime=7200.0,
      nhosts=1,
      ncores=2,
  )
  # Enough in-window samples that the contended sample and the one after it
  # (gaps in a reduced capture) leave the fold above its coverage floor.
  epoch_samples = [
      (start_job + timedelta(minutes=m)).timestamp()
      for m in (0, 20, 40, 60, 80, 95, 115)
  ] + [(end_job + timedelta(minutes=10)).timestamp()]
  _publish_and_ingest(bodies_for(fqdn, jid, epoch_samples))
  day = django_timezone.localtime(end_job).date().isoformat()
  update_metrics_main([sys.argv[0], day, day], sleep_after=False)
  rows = {r.metric: r for r in metrics_data.objects.filter(jid_id=jid)}
  return fqdn, len(epoch_samples), rows


def _assert_disabled_keys(fqdn, events, n_samples):
  """-12 with no delta / arc on every sample, and a -12 side run per key."""
  rows = list(
      host_data.objects.filter(host=fqdn, type="host_cpu_hw", event__in=events)
  )
  assert len(rows) == len(events) * n_samples
  assert all(
      r.value == X86_E2E_DISABLED and r.delta is None and r.arc is None
      for r in rows
  ), [(r.event, r.time, r.value, r.delta, r.arc) for r in rows]
  runs = {
      (r.event, r.code)
      for r in host_sentinel_summary.objects.filter(host=fqdn, type="host_cpu_hw")
  }
  assert {(ev, X86_E2E_DISABLED) for ev in events} <= runs


def _assert_not_collected(rows, metrics):
  """The researcher-visible -12 reason alone, with the staff mode note."""
  for metric in metrics:
    row = rows[metric]
    assert row.value is None, (metric, row.value)
    assert row.no_data_reason == (
        f"{DISABLED_REASON}{DISABLED_STAFF_NOTE}: 1/1 hosts not collected"
    ), (metric, row.no_data_reason)
    assert researcher_reason(row.no_data_reason) == (
        f"{DISABLED_REASON}: 1/1 hosts not collected"
    )
    assert row.no_data_codes == {"codes": {"-12": 1}}, row.no_data_codes


def _assert_expected(jid, rows, expected):
  """Each expected metric within 1 % of its synthetic value."""
  for metric, want in expected.items():
    got = rows[metric].value
    assert got is not None and abs(float(got) - want) <= 0.01 * abs(want), (
        f"{jid} {metric}: expected ~{want:.3f}, got {got!r}"
    )


def _assert_contended_run(fqdn, event):
  """Ingest marked the PMU_CONTENDED run of one of the two CPUs."""
  runs = {
      (r.event, r.code, r.device_count, r.total_devices)
      for r in host_sentinel_summary.objects.filter(host=fqdn, type="host_cpu_hw")
  }
  assert (event, X86_E2E_PMU_CONTENDED, 1, 2) in runs, runs


def _assert_summary_flops_gap(jid, event):
  """The Summary per-sample FLOP sum leaves out the contended samples.

  Read from the job's table (host_data plus its host_sentinel_summary
  runs): the sample under the -13 run and the one after it are missing,
  never the other CPU's lower sum, and every measured sample reads the
  same two-CPU rate.
  """
  table = open_job_table(jid)
  agg = table.get_aggregate("host_cpu_hw", "arc", [event], fill=False)
  start = job_data.objects.get(jid=jid).start_time
  gaps = {
      int((start + timedelta(minutes=m)).timestamp() * 1_000_000)
      for m in (40, 60)
  }
  times = set(agg.time_us.tolist())
  assert not gaps & times, sorted(times)
  measured = [v for v in agg.sum_val.tolist() if v > 0]
  assert measured and max(measured) <= 1.01 * min(measured), measured


@pytest.mark.django_db(transaction=True)
def test_fit_mode_capture_stores_disabled_and_keeps_total_flops():
  """An archived Intel ``cpu_counter_mode fit`` capture end to end.

  The banner carries ``$sentinels 2`` and ``$cpu_counter_mode fit auto`` (an
  old monitor; ``fit`` is ``reduced``); the eight per-width FP_ARITH keys
  are DISABLED (-12) and ``fp_ops_retired`` carries the lane-weighted total.
  host_data keeps -12 with no delta / arc on every sample, the precision
  metrics are not collected (researcher reason, -12 code), and ``avg_flops``
  comes from ``fp_ops_retired``.
  """
  jid = PIPELINE_E2E_X86_FIT_JOB[0]
  fqdn, n, rows = _run_single_host_job(
      PIPELINE_E2E_X86_FIT_JOB,
      lambda fqdn, jid, ep: pipeline_e2e_x86_publish_bodies(
          fqdn=fqdn, jid=jid, vendor="intel", epoch_samples=ep, mode="fit"
      ),
  )
  _assert_disabled_keys(fqdn, [key for key, _l in X86_E2E_INTEL_FP_LANES], n)
  assert host_data.objects.filter(
      host=fqdn, type="host_cpu_hw", event="fp_ops_retired", value__gt=0,
  ).exists()
  _assert_not_collected(rows, ("avg_flops64b", "avg_flops32b"))
  _assert_expected(jid, rows, X86_E2E_INTEL_FIT_EXPECTED)


@pytest.mark.django_db(transaction=True)
def test_reduced_mode_capture_with_contended_cpu_keeps_total_flops():
  """An Intel ``cpu_counter_mode reduced`` capture with PMU_CONTENDED.

  ``$sentinels 3``, ``$cpu_counter_mode reduced auto``; one of the two CPUs
  publishes -13 for ``fp_ops_retired`` on one sample. Ingest keeps the
  other CPU's rate in the collapsed row and marks the -13 run; the metric
  fold treats that sample and the next as gaps, so ``avg_flops`` is the
  full rate (no dip) and the precision metrics read the -12 reason.
  """
  jid = PIPELINE_E2E_X86_REDUCED_JOB[0]
  fqdn, n, rows = _run_single_host_job(
      PIPELINE_E2E_X86_REDUCED_JOB,
      lambda fqdn, jid, ep: pipeline_e2e_x86_publish_bodies(
          fqdn=fqdn, jid=jid, vendor="intel", epoch_samples=ep, mode="reduced"
      ),
  )
  _assert_disabled_keys(fqdn, [key for key, _l in X86_E2E_INTEL_FP_LANES], n)
  _assert_contended_run(fqdn, "fp_ops_retired")
  _assert_not_collected(rows, ("avg_flops64b", "avg_flops32b"))
  _assert_expected(jid, rows, X86_E2E_INTEL_FIT_EXPECTED)
  _assert_summary_flops_gap(jid, "fp_ops_retired")
  assert rows["avg_flops"].no_data_codes["transient"] == {
      str(X86_E2E_PMU_CONTENDED): 2 * len(X86_E2E_CONTENDED)
  }, rows["avg_flops"].no_data_codes


@pytest.mark.django_db(transaction=True)
def test_grace_reduced_capture_disables_precision_and_keeps_flops():
  """A Grace ``cpu_counter_mode reduced`` capture end to end.

  The five precision / int keys store -12 and read "not collected";
  ``arm_est_flops`` is the FLOP source and a -13 CPU sample is a gap.
  """
  jid = PIPELINE_E2E_GRACE_REDUCED_JOB[0]
  fqdn, n, rows = _run_single_host_job(
      PIPELINE_E2E_GRACE_REDUCED_JOB,
      lambda fqdn, jid, ep: pipeline_e2e_grace_publish_bodies(
          fqdn=fqdn, jid=jid, epoch_samples=ep
      ),
  )
  _assert_disabled_keys(fqdn, list(GRACE_E2E_DISABLED_KEYS), n)
  _assert_contended_run(fqdn, "arm_est_flops")
  _assert_not_collected(rows, GRACE_E2E_NOT_COLLECTED)
  _assert_expected(jid, rows, GRACE_E2E_REDUCED_EXPECTED)
  _assert_summary_flops_gap(jid, "arm_est_flops")


@pytest.mark.django_db(transaction=True)
def test_grace_3_0_capture_reports_hard_zero_flop_keys_as_not_measured():
  """A monitor 3.0 Grace capture end to end.

  ``arm_est_flops`` / ``arm_int*_ops`` are a never-measured constant 0 and
  no PMU sharing key exists, so ingest stores the zeros while the gated
  metrics store no value with ``NOT_MEASURED_BY_MONITOR_BUILD_MSG``.
  """
  fqdn, _n, rows = _run_single_host_job(
      PIPELINE_E2E_GRACE_3_0_JOB,
      lambda fqdn, jid, ep: pipeline_e2e_grace_3_0_publish_bodies(
          fqdn=fqdn, jid=jid, epoch_samples=ep
      ),
  )
  assert host_data.objects.filter(
      host=fqdn, type="host_cpu_hw", event="instr_retired", arc__gt=0,
  ).exists()
  for metric in GRACE_3_0_E2E_NOT_MEASURED:
    row = rows[metric]
    assert row.value is None, (metric, row.value)
    assert row.no_data_reason == NOT_MEASURED_BY_MONITOR_BUILD_MSG, (
        metric, row.no_data_reason,
    )
