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
from hpcperfstats.analysis.metrics.lib.metrics import (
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
    PIPELINE_E2E_X86_FIT_JOB,
    PIPELINE_E2E_X86_JOBS,
)
from .monitor_payloads import (
    PMU_SHARING_E2E_OUTSIDE_PCT,
    PMU_SHARING_E2E_RUNNING_PCT,
    X86_E2E_AMD_EXPECTED,
    X86_E2E_DISABLED,
    X86_E2E_INTEL_EXPECTED,
    X86_E2E_INTEL_FIT_EXPECTED,
    X86_E2E_INTEL_FP_LANES,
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


@pytest.mark.django_db(transaction=True)
def test_fit_mode_capture_stores_disabled_and_keeps_total_flops():
  """An Intel ``cpu_counter_mode fit`` capture end to end.

  The banner carries ``$sentinels 2`` and ``$cpu_counter_mode fit auto``; the
  eight per-width FP_ARITH keys are DISABLED (-12) and ``fp_ops_retired``
  carries the lane-weighted total. host_data keeps -12 with no delta / arc on
  every sample, the precision metrics are not collected (researcher reason,
  -12 code), and ``avg_flops`` comes from ``fp_ops_retired``.
  """
  _require_pipeline_e2e()
  jid, short = PIPELINE_E2E_X86_FIT_JOB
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
  epoch_samples = [
      (start_job + timedelta(minutes=m)).timestamp()
      for m in (0, 40, 95, 115)
  ] + [(end_job + timedelta(minutes=10)).timestamp()]
  _publish_and_ingest(
      pipeline_e2e_x86_publish_bodies(
          fqdn=fqdn,
          jid=jid,
          vendor="intel",
          epoch_samples=epoch_samples,
          mode="fit",
      )
  )
  day = django_timezone.localtime(end_job).date().isoformat()
  update_metrics_main([sys.argv[0], day, day], sleep_after=False)

  lanes = [key for key, _lanes in X86_E2E_INTEL_FP_LANES]
  lane_rows = list(
      host_data.objects.filter(host=fqdn, type="host_cpu_hw", event__in=lanes)
  )
  assert len(lane_rows) == len(lanes) * len(epoch_samples)
  assert all(
      r.value == X86_E2E_DISABLED and r.delta is None and r.arc is None
      for r in lane_rows
  ), [(r.event, r.time, r.value, r.delta, r.arc) for r in lane_rows]
  runs = {
      (r.event, r.code)
      for r in host_sentinel_summary.objects.filter(host=fqdn, type="host_cpu_hw")
  }
  assert {(lane, X86_E2E_DISABLED) for lane in lanes} <= runs
  assert host_data.objects.filter(
      host=fqdn, type="host_cpu_hw", event="fp_ops_retired", value__gt=0,
  ).exists()

  rows = {r.metric: r for r in metrics_data.objects.filter(jid_id=jid)}
  for metric in ("avg_flops64b", "avg_flops32b"):
    row = rows[metric]
    assert row.value is None, (metric, row.value)
    assert row.no_data_reason == (
        f"{DISABLED_REASON}{DISABLED_STAFF_NOTE}: 1/1 hosts not collected"
    ), (metric, row.no_data_reason)
    assert researcher_reason(row.no_data_reason) == (
        f"{DISABLED_REASON}: 1/1 hosts not collected"
    )
    assert row.no_data_codes == {"codes": {"-12": 1}}, row.no_data_codes
  for metric, want in X86_E2E_INTEL_FIT_EXPECTED.items():
    got = rows[metric].value
    assert got is not None and abs(float(got) - want) <= 0.01 * abs(want), (
        f"{jid} {metric}: expected ~{want:.3f}, got {got!r}"
    )
