# GPU nodes and GPU job probes

Reference for the `operator-commands` skill: `dcgmi` / `nvidia-smi` / `xpumcli` discovery, GPU poison probes. Read this file in full while a plan's `## Operator discovery` is `in progress`. Blocks keep their original command text: before pasting one, re-wrap any line over 68 characters and switch a `docker compose` form to `podman-compose -p hpcperfstats` (the rule `compose-operator-terminal-commands.md` is authoritative).

## Anti-pattern - GPU node discovery commands (GPU field response, 2026-11-18)

Four GPU-node commands failed on real nodes during the GPU discovery round:

| Failed | Why | Do instead |
| --- | --- | --- |
| One `dcgmi dmon -e 1002,…,1015,1016` on A100 (DCGM 3.1.8) | Every watch failed with `Error setting watches. Result: -6: Feature not supported`: A100 lacks 1015/1016 and keeps profiling fields in separate groups (A.1 / A.2 / A.3, `dcgmi profile -l`), so a mixed list fails as a whole | One `dmon` per profiling group (`1002,1003,1004,1006` / `1008,1013,1014` / `1007` / `1015,1016`); a failing group then costs one line, not the run |
| `journalctl -b -o cat -u hpcperfstats \| grep …` | `timeout 30` killed it (`Terminated`) on nodes with a long boot journal | `journalctl -u hpcperfstats --since -12h` (bounded window) |
| `xpumcli version` | Not a subcommand on XPUM 1.2.33 (`The following argument was not expected`) | `xpumcli discovery -d 0` for versions |
| `xpumcli diag -d 0 -l 2` as a GPU load | Finished in under 10 s, before sampling started, so EU metrics saw no load | `xpumcli diag -d 0 --stress --stresstime 1` (one minute) |
| Per-group `dcgmi dmon` on A100 with the monitor running | `Result: -37: The third-party Profiling module returned an unrecoverable error` for every group: the monitor's DCGM profiling watch holds the module | Read the monitor's own `nvidia_gpu` row from `/dev/shm/hpcperfstatsd-debug/fast` (debug builds) as the evidence; do not stop the service for discovery |

`dcgmproftester1N --no-dcgm-validation -t <field>` exits 253 for 1013 / 1014 / 1015 (no direct IMMA / HMMA / DFMA load); its tensor load (1004) is HMMA. Print `--help | grep -A14 -- '-t <'` before relying on a target field.

## Anti-pattern - `host_data.filter(jid=…)` for GPU power/util samples

Anti-pattern - `host_data.filter(jid=…)` for GPU power/util samples: returns empty even when Job Detail shows GPU poison (hpcperfstats01, 2026-07-30, JID `3351747` - `power_usage`/`gpu_util`/`gpu_count` by `jid` printed nothing; `gpu_count distinct []`). Analysis and Job Detail use `host__in` + accounting/telemetry time window (`gpu_job_detail_summary.py`); many host stats rows do not carry the accounting `jid`. Do not treat empty jid-scoped GPU queries as "no GPU telemetry."

## Corrected - GPU poison probe (pipeline ORM, cheapest first)

Corrected - GPU poison probe (pipeline ORM, cheapest first):

1. `job_data` metadata (`host_list`, telemetry bounds, `metrics_distinct_time_count`).

2. `metrics_data` for the jid (`max_gpu_power`, `avg_gpuutil`, `max_node_power_est_w`, ...) - poison often already persisted here.

3. Only then `host_data` by `host_list[0]` + telemetry window + exact `type`/`event`, `ORDER BY time DESC` / slice `[:N]` (same cheap path as the `db` psql block above).

```bash
docker compose exec pipeline su hpcperfstats -c 'python3 -c "
from hpcperfstats.dbload.lib.django_bootstrap import ensure_django
ensure_django()
from hpcperfstats.site.lib.machine.models import job_data, host_data, metrics_data
jid = \"REPLACE_WITH_JOB_ID\"
j = job_data.objects.filter(jid=jid).values(
    \"jid\", \"start_time\", \"end_time\", \"telemetry_first_time\", \"telemetry_last_time\",
    \"host_list\", \"metrics_distinct_time_count\",
).first()
print(\"job\", j)
if not j:
    raise SystemExit(0)
print(\"metrics\", list(metrics_data.objects.filter(jid=jid).filter(
    metric__in=[\"max_gpu_power\", \"avg_gpuutil\", \"max_node_power_est_w\",
                \"avg_node_power_est_w\", \"detail_gpu_util_max\", \"detail_gpu_util_mean\"],
).values_list(\"metric\", \"value\", \"units\", \"no_data_reason\")))
hosts = j.get(\"host_list\") or []
host0 = hosts[0] if hosts else None
t0 = j.get(\"telemetry_first_time\") or j.get(\"start_time\")
t1 = j.get(\"telemetry_last_time\") or j.get(\"end_time\")
print(\"probe_host\", host0, \"t0\", t0, \"t1\", t1)
if host0 and t0 and t1:
    qs = host_data.objects.filter(
        host=host0, type=\"nvidia_gpu\", event=\"power_usage\",
        time__gte=t0, time__lte=t1,
    ).order_by(\"-time\")[:20]
    for r in qs:
        print(r.time, r.host, r.dev, r.event, r.value)
"'
```

## Anti-pattern - empty host+telemetry GPU probe means "no GPU job"

Anti-pattern - empty host+telemetry GPU probe means "no GPU job": a correct `host`+telemetry+`LIMIT` probe can return 0 rows while `metrics_data` still has GPU poison (hpcperfstats01 JID `3351747`, 2026-07-31 - `detail_gpu_count=16`, `avg_gpu_mem_bw_gbps≈7.09e10` with units `GB/s`, but zero `nvidia_gpu` samples in window). Treat empty raw rows as retention/purge or missing samples, not absence of the job's GPU metrics; ground the diagnosis on `metrics_data`.

## Anti-pattern - `nvidia-smi --query-gpu=…,clocks.sm` and `cpuinfo_cur_freq` on Grace (c122-018, 2026-11-05)

Anti-pattern - `nvidia-smi --query-gpu=…,clocks.sm` and `cpuinfo_cur_freq` on Grace (c122-018, 2026-11-05): `clocks.sm` -> `ERROR: Option clocks.sm is not recognized` and the whole query prints nothing; `cpuinfo_cur_freq` read 6,282,000 kHz on a 3.33 GHz part (CPPC feedback glitch), while `scaling_cur_freq` matched DCGM field 1120 exactly. Corrected: `nvidia-smi --query-gpu=index,power.draw,utilization.gpu,clocks.current.sm --format=csv`; use `scaling_cur_freq` for Grace core clock.
