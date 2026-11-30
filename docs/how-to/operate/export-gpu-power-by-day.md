# Export GPU power by day

This page exports every GPU `power_usage` sample of the last few days to one CSV file, with the job that ran on each GPU.
It is for operators of a site with GPU nodes; use it when you need raw GPU wattage for analysis outside the web UI.

## Prerequisites

- The `db` service is running.
- The host has `podman` and `podman-compose`: `scripts/export_gpu_watts_by_day.sh` runs `psql` through `podman-compose --project-name hpcperfstats exec -T db`, the `PODMAN_COMPOSE` command of `scripts/lib/podman_runtime.sh`, and exits with status 69 when either command is missing.
- Enough free disk for the CSV in the directory you write it to; every sample is one line.

## Export the samples

Run the script from the checkout that holds `docker-compose.yaml`; it writes the CSV on the host, relative to that directory.

To export the samples:

1. Run the script with the number of days and the output file:

   ```bash
   ./scripts/export_gpu_watts_by_day.sh <DAYS> <OUTFILE>
   ```

   `<DAYS>`: a positive whole number of days, default `7`.
   `<OUTFILE>`: the CSV path, default `gpu_watts_last_week.csv`.

2. Wait for one `exporting day YYYY-MM-DD...` line per day, then `wrote <OUTFILE>`.

The window is today and the `<DAYS> - 1` days before it, by the database's current date, exported oldest day first.
For each day the script selects the `host_data` rows with type `nvidia_gpu`, `amd_gpu` or `intel_gpu` and event `power_usage`, without a statement timeout.
The CSV columns are `time,host,device,jid,wattage`.

The `jid` comes from a job lookup the script builds first: the unlogged table `tmp_export_gpu_job_lookup`, one row per host of each `job_data` row that ended in the last `<DAYS>` days, with the job's telemetry window (its start and end time when telemetry times are missing).
A sample gets the job whose window on that host contains it, the latest-ending one when several do; hosts are compared by their first DNS label, because `job_data.host_list` holds short names and `host_data.host` holds full names.
A sample outside every job window is still exported, with an empty `jid`.
The script drops the lookup table when it exits, unless you keep it (see the next section).

## Tune the run

Two environment variables change a run:

| Variable                               | Default | Effect                                        |
| -------------------------------------- | ------- | --------------------------------------------- |
| `HPCPERFSTATS_GPU_EXPORT_WORK_MEM`     | `512MB` | PostgreSQL `work_mem` for the lookup and COPY |
| `HPCPERFSTATS_GPU_EXPORT_KEEP_STAGING` | `0`     | `1` keeps `tmp_export_gpu_job_lookup` on exit |

```bash
HPCPERFSTATS_GPU_EXPORT_KEEP_STAGING=1 \
  ./scripts/export_gpu_watts_by_day.sh 14 gpu_watts.csv
```

## Verify the result

The script prints `lookup rows: <N>`, then the file size after each day, then `columns: time,host,device,jid,wattage`.
The first line of the CSV is that header; later days append rows without a header.

## Troubleshooting

- `days must be a positive integer` and exit status 2: the first argument is not a whole number above zero.
- `Required Podman runtime command not found` and exit status 69: `podman` or `podman-compose` is not on `PATH`.
- `job lookup is empty` and exit status 1: no `job_data` row ended in the window, or every such row has an empty `host_list`; nothing is exported.
- Every `jid` is empty: the GPU hosts ran no job that ended in the window, or their telemetry windows miss the samples.

## Related

- [Compose services](../../reference/compose-services.md)
- [List XALT executables per job](list-xalt-executables.md)
