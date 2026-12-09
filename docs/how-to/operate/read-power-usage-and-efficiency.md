# Read Power Usage and Efficiency of Computation

This page explains how to open and read the staff page "Power Usage and Efficiency of Computation".
It is for staff operators of a site; use it when you need energy use over time next to CPU and GPU efficiency, machine use, the floating-point and integer computation mix, or the GPU throttle reasons of a window of jobs.

## Prerequisites

- A staff account on the site.
  Non-staff accounts see "Staff access required" on the page, and the API answers them with HTTP 403.
- Jobs whose metrics `update_metrics` computed.
  A series that no job in the window carries is left out of its table, and the section names it in a "No data in this window" note.

## Open the page

To open the page:

1. Sign in with a staff account.
2. On a wide screen, open Staff actions in the top bar and choose Power Usage and Efficiency of Computation, right below Job Failure Monitor.
   On a narrow screen, open the menu button, then Account and tools, and choose the same entry under the staff tools.
3. Or go straight to `/machine/power_efficiency/` on the site.

## Choose the window and the bucket

- Window (days): a whole number from 1 to 365, default 30; press Apply.
  The window ends now and starts that many days earlier.
- Bucket: Automatic, Day, Week (ISO, Monday start) or Calendar month.
  Automatic picks one bucket per day for windows of up to 60 days and one per ISO week for longer windows.

Buckets start at local midnight in the site time zone (`settings.TIME_ZONE`): days, ISO weeks starting on Monday, and calendar months starting on the 1st.
A bucket's length is its elapsed hours, so a daylight-saving day is 23 or 25 hours.
The first and last buckets are clipped to the window and are marked "(partial)" in the tables.
The line above the summary cards shows the window, the time zone and the bucket in use.

## How job amounts are split over buckets

A job's node-hours, energy and counters (PCIe replays) are split over the buckets its run overlaps, in proportion to the overlap: a job that ran 10 hours with 4 of them inside a bucket gives that bucket 40% of its energy.
This assumes the job drew the same power for its whole run.
A job that started before the window counts only its overlap with the window.
A job with no positive run time counts in the job total of the bucket holding its end time and adds no node-hours or energy.

Means are weighted so that large jobs count more than short single-node jobs:

| Value                                                                                             | Weight                                                                                |
| ------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------- |
| CPU GFLOP per Wh, GPU GFLOP per Wh                                                                | CPU energy (`cpu_energy_wh`) or GPU energy (`gpu_energy_wh`) of the job in the bucket |
| Node GFLOP per Wh, percent of peak, GPU FP64 pipe, instruction and pipe mix, throttle time shares | Energy (Wh) of the job in the bucket                                                  |
| Mean node power, CPU allocation use                                                               | Node-hours of the job in the bucket                                                   |
| GPU utilization per GPU, GPUs active                                                              | Job hours in the bucket times the job's GPU count                                     |

Weighting each job's CPU or GPU GFLOP per Wh by its own CPU or GPU energy makes the bucket value total GFLOP over total CPU or GPU energy: `SUM(share x ratio x device energy) / SUM(share x device energy)`, where share is the part of the job's run inside the bucket.
A job with a ratio but no device energy value is left out of that ratio.

## Read the window summary

The cards cover the whole window:

| Card                                          | Meaning                                                                                                                   |
| --------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------- |
| Jobs                                          | Jobs whose run overlaps the window                                                                                        |
| Node-hours                                    | Prorated node-hours (run time x hosts; queue time excluded)                                                               |
| Energy (kWh)                                  | Prorated `job_cpu_gpu_watt_hours`                                                                                         |
| Node-hours with energy data                   | Percent of node-hours from jobs that have an energy value; jobs without power telemetry count in jobs and node-hours only |
| Mean node power (W)                           | Node-hour weighted mean of `avg_node_power_est_w`                                                                         |
| CPU allocation use                            | Node-hour weighted mean of `avg_cpuusage / ncores x 100`                                                                  |
| GPU utilization per GPU                       | `SUM(job hours x avg_gpuutil) / SUM(job hours x detail_gpu_count)`, capped at 100%                                        |
| GPUs active                                   | `SUM(job hours x detail_gpu_active) / SUM(job hours x detail_gpu_count) x 100`                                            |
| Distinct hosts seen (lower bound of capacity) | Hosts that ran a job in the window                                                                                        |

`avg_gpuutil` is the sum of the job's per-GPU utilizations, so it is divided by the GPU count.
The cap at 100% covers jobs whose GPU count includes GPUs with no utilization samples.

## Read the chart sections

Each section is a chart with a sortable table of the same values under it.
Energy and efficiency opens with the page; open the other sections to load them.

### Energy and efficiency

Per bucket: energy, node-hours with energy data, mean node power, CPU energy, GPU energy, CPU GFLOP per Wh, GPU GFLOP per Wh (estimated), node GFLOP per Wh, CPU allocation use, GPU utilization per GPU, GPU FP64 pipe active (`avg_fp64_active`) and CPU FLOP rate (all precisions) as % of FP64 peak.

GPU GFLOP per Wh is an estimate: GPU FLOP come from the duty cycles of the GPU pipes, not from a FLOP counter.
The per-Wh, device energy and percent-of-peak values are the job metrics `cpu_gflop_per_wh`, `gpu_gflop_per_wh`, `node_gflop_per_wh`, `cpu_energy_wh`, `gpu_energy_wh` and `cpu_flop_peak_pct`, defined in the [job metrics reference](../../reference/web-ui-metrics.md).
CPU and GPU energy are prorated like the node energy and shown in kWh.

### Machine use

Per bucket: distinct hosts seen, capacity (lower bound), machine use, energy and energy per used node-hour.

- Capacity is the distinct hosts that ran a job in the bucket times the bucket hours.
  Nodes that ran no job are not seen, so capacity is a lower bound and machine use an upper bound.
  Short host names and fully qualified names count once.
- Machine use is allocated node-hours over capacity, capped at 100%.
  When jobs that shared nodes add up to more node-hours than the hosts had, the cell shows "(capped; raw `<RAW_PERCENT>`)" and the section notes it.
- Energy per used node-hour is energy over the node-hours of jobs that have an energy value.

### Computation mix (floating point and integer)

Per bucket, energy-weighted means of the CPU instruction rates by precision (FP64, FP32, FP16 instructions, INT8 and INT16 operations, in Ginstr/s) and of the GPU pipe activity (FP64, FP32, FP16, tensor with its HMMA, IMMA and DMMA splits, integer, in percent).
The chart shows each series' share of the bucket's summed activity.
Each series averages only the jobs that report that metric, so the series in one bucket can come from different jobs: a CPU-only job adds to the CPU instruction series and not to the GPU pipe series.
CPU series appear only on systems whose monitor measures them.

### CPU and GPU indicators

The primary indicator is the GPU clock event (throttle) reasons, decoded the same way as on Job Detail: SW power cap, HW slowdown, SW thermal slowdown, HW thermal slowdown, HW power brake, application clocks setting, sync boost and display clocks setting.
GPU idle is not counted, and only NVIDIA GPUs report these reasons.

- The bucket table gives GPU jobs, jobs with a clock event reason, the energy-weighted time share of the five throttle flags (percent of GPU samples with the flag set, from the `gpu_thr_*_pct` metrics) and the prorated GPU PCIe replays.
- The reason table gives, per bucket and reason, the jobs that ever set it and their energy.
  A job counts once per reason.
- A job's reasons come from `gpu_clock_reasons_or`, the OR of its reason masks over every GPU sample.
  For jobs whose metrics were not recomputed with it yet, they come from `max_gpu_clock_event_reasons` on `nvidia_gpu` rows; that value can miss a reason that never appeared in the same sample as the largest one.
  The column "Jobs decoded from the maximum reason value" and a section note count those jobs.
- Monitor read-failure runs (collapsed) lists the monitor read-failure codes per type and code, with runs, hosts and the first and last time.
  It covers only hosts whose monitor build reports read-failure codes, and its title shows how many hosts reported.
- The top-energy table lists the 50 jobs of the window that used the most energy (whole job, not prorated), with node-hours, CPU and GPU energy, mean node power, CPU allocation use, GPU utilization per GPU, GFLOP per Wh and GPU clock event reasons; each job links to its Job Detail page.

## Refresh cached results

Each section result is cached per section, bucket and window for the site content cache timeout.
To recompute now, open the page and choose Invalidate Cache For Page in Staff actions; it clears every cached section of this page.

## Verify the result

- The page heading reads "Power Usage and Efficiency of Computation" and the line above the summary cards shows the window.
- The [deployed-site smoke test](run-deployed-site-smoke.md) opens the page as a staff user, expands every section and compares the Jobs card with the API; a non-staff user must see the staff-required message.

## Troubleshooting

- "Staff access required": the account is not staff, or staff permissions were dropped for this session; sign out and back in.
- "Error loading ..." in one section: that section's query failed (HTTP 503); the other sections still load.
  Retry after a moment, or shorten the window.
- A series is missing and a "No data in this window" note names it: no job in the window carries that metric yet (the backfill has not reached those jobs), or the system does not measure it.
- Machine use near 100% on a lightly used system: capacity counts only hosts that ran jobs, so a few busy hosts look full.

## Related

- [Job metrics reference](../../reference/web-ui-metrics.md)
- [Run the deployed-site smoke test](run-deployed-site-smoke.md)
- [Verify `update_metrics`](verify-update-metrics.md)
