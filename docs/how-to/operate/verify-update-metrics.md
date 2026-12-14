# Verify update_metrics after a deploy

This page shows an operator how to read the `update_metrics` part of the deploy smoke at T0, T1 and T2.
It is for operators with root on the deploy host.
Use it when a deploy smoke tier reports a `METRICS-*` finding, or when you suspect `update_metrics` stopped computing or backfilling metrics.

The checks, log lines and thresholds are listed in the [update_metrics state machine](../../reference/update-metrics-state-machine.md#section-71-deploy-smoke-checks); this page shows how to find and read the results.

## Prerequisites

- A root shell on the deploy host, in the checkout base directory (the directory that holds `docker-compose.yaml` and `tests/run_deploy_smoke.sh`).
- A deploy made with `./scripts/rebuild_pipeline.sh` or `./scripts/rebuild_full_site.sh`, which run the deploy smoke suite ([Deploy smoke](upgrade-the-stack.md#deploy-smoke)).
- The stack running under project `hpcperfstats`, with `pipeline` and `db` up.

## Read the update_metrics report

The deploy smoke suite runs the metrics part in every tier, after the site, `sync_timedb` and listend parts.
To read it:

1. Print the suite summary of the newest deploy:

   ```bash
   tests/run_deploy_smoke.sh --status
   ```

2. Open `test_runs/deploy_smoke/<DEPLOY_ID>/metrics_t<N>/report.md` for the tier you want (`t0`, `t1` or `t2`).

3. Read the `Fail` and `Warn` sections first, then `Skipped`.

`<DEPLOY_ID>`: the pipeline `StartedAt` as UTC `YYYYMMDDTHHMMSSZ`, a dash, and the first 12 characters of the image id.
`<N>`: the tier number.

To hand every part of every tier to Claude at once, run the digest instead ([Check the deploy smoke and get help from Claude](run-deployed-site-smoke.md#check-the-deploy-smoke-and-get-help-from-claude)).

## What each tier checks

Each tier grades the `update_metrics` lines of the pipeline log window since the previous tier and a read-only database facts snapshot:

| Tier | When                                 | Checks                                                                                                                                                                 |
| ---- | ------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| T0   | 15 minutes after the pipeline starts | Boot: `boot_ready`, the previous process's exit, the pool and contract config, the thread roles; listing progress; plus every all-tier check                           |
| T1   | 4 hours after the pipeline starts    | Every all-tier check, plus listing progress, fresh-job coverage, artifacts, Phase B, backfill progress, slots and cursor, and stale dirty stamps                       |
| T2   | 24 hours after the pipeline starts   | The T1 checks except listing progress, plus `partial_final` rows and the day rollover                                                                                  |
| All  | Every tier                           | Census health and totals, pass cadence, listing and rescan stalls, admission and compute stalls, failing jobs, stall exits, prewarm, `/pub/` EF, GC and memory, errors |

The deploy kind limits the tiers: `interpreter` runs T0 only and `pool` runs T0 and T1 (default `full`: all three).

The snapshot (`facts.json`) is collected inside `pipeline` on one database session that is set read-only and proved read-only with a write probe before the first query; every query runs under a statement timeout.
It holds fresh-job coverage, artifact counts, backfill counts (capped on large sites and compared through the planner estimate), `failed_final` and `partial_final` rows, the backfill cursor and the last-exit record `.update_metrics_last_exit.json`.

## Read a finding

Each fail, warn and skipped finding in `report.md` has:

- the finding id as its heading and a one-line message;
- `expected` and `actual` values, for example a threshold and the observed value;
- `covers`: the `update_metrics` components the check evaluated (thread roles, lanes, subsystems);
- `doc`: the reference section that explains the check;
- `log excerpt`: a file under `logs/` with the finding's evidence lines, or the `update_metrics` lines of its window when it has none (fail and warn only);
- a `bash` paste block that re-reads the same window from the live container, with `podman logs --since ... --until ...`.

Severities and what they mean:

| Severity  | Meaning                                                                                               |
| --------- | ----------------------------------------------------------------------------------------------------- |
| `fail`    | A broken contract: a stall, a crash, lost coverage, or a state that needs an operator                 |
| `warn`    | A degraded state worth a look; the tier still completes                                               |
| `skipped` | The check could not read its input; never a pass                                                      |
| `info`    | A pass (tagged `pass`) or a recorded value such as a threshold margin (tagged `threshold-margin`)     |
| `n/a`     | The check does not apply, with the reason, for example a continuous-only check on a `strict_date` run |

A `skipped` finding tagged `too-early` means T0 ended before `update_metrics` could log: it starts after a supervisord sleep and logs its first census one interval later.
On an image without the `update_metrics` telemetry (`boot_ready`, `thread_start` or census `uptime_s`), the checks that read it report `skipped` and `METRICS-TELEMETRY` warns.
A facts section the collector could not read is `skipped` with its reason.

The coverage gate requires a finding for every `update_metrics` component in `tests/metrics_smoke/components.py`.
A component no check evaluated is `METRICS-COVERAGE-<COMPONENT>`, a harness failure (exit 3): fix the harness, not the site.
The same component is `skipped` with the `too-early` tag when T0 came before `update_metrics` could show it.
Checks the deploy kind schedules at no tier are listed in one `info` finding, `METRICS-COVERAGE-NOT-SCHEDULED`.

A pre-existing problem that needs an operator goes in `tests/metrics_smoke/acknowledged.json`, with the same fields and expiry as the `sync_timedb` list ([Run the scripted smoke](verify-sync-timedb.md#run-the-scripted-smoke)).

## Exit codes

The part prints `Report: <TIER_DIR>/report.md` and, last, `metrics-smoke: exit=<N> tier=<TIER> report=<TIER_DIR>/report.json`.

| Code | Meaning                                                                                      |
| ---- | -------------------------------------------------------------------------------------------- |
| 0    | Pass; `info` and `n/a` findings allowed                                                      |
| 1    | Any `warn` or `skipped` finding                                                              |
| 2    | Any `fail`                                                                                   |
| 3    | Harness error: `METRICS-HARNESS-*`, `METRICS-COVERAGE-<COMPONENT>`, lock busy, missing facts |

The tier exit in `suite.md` is the worst part's exit.

## Run the metrics part by hand

To grade one tier of `update_metrics` into an existing deploy directory without the T0 start delay:

```bash
tests/run_daemon_smoke.sh --daemon metrics --tier t0 --now \
  --deploy-dir test_runs/deploy_smoke/<DEPLOY_ID>
```

It captures the pipeline log since the previous tier's capture end, collects the facts, and writes `test_runs/deploy_smoke/<DEPLOY_ID>/metrics_t0/`.
It waits for the shared smoke lock `/run/hpcperfstats-site-smoke.lock` only while it captures and analyzes.

The tier directory holds:

| Path                                       | Content                                                       |
| ------------------------------------------ | ------------------------------------------------------------- |
| `pipeline.log`, `log_capture_end`          | The pipeline log window and where it ends                     |
| `facts.json`                               | The read-only facts snapshot, with every query it ran         |
| `summary.json`, `report.json`, `report.md` | The analyzer's summary (read by the next tier) and the report |
| `logs/<N>-pipeline.log`                    | The log excerpt of each fail or warn finding                  |

## Verify the result

To read the newest `update_metrics` census and boot lines yourself (pipeline, paste the output):

```bash
podman-compose -p hpcperfstats logs pipeline 2>&1 \
  | grep -F -e 'metrics census' -e 'update_metrics boot_ready' \
  | tail -n 20
```

Expect one `metrics census` line a minute, with `uptime_s=` rising and the `totals=` counts never falling without a `boot_ready` between them.

## Troubleshooting

- `METRICS-HARNESS-FACTS` (exit 3): the facts collection in `pipeline` failed or timed out; the wrapper's `WARN facts collection` line names it.
- `METRICS-HARNESS-FACTS-ERRORS` (warn): the collector ran but some sections failed; `facts.json` lists them under `errors`.
- `METRICS-T0-BOOT-CONFIG` fails on `contract=`: the `boot_ready` line of the running process names another metrics contract than the code installed in the pipeline image.
- `METRICS-BACKFILL-*` findings on a large site: the counts are capped, so they compare through the planner estimate, not exact rows.
- `METRICS-HARNESS-BUSY` (exit 3): another smoke run still held the shared smoke lock after the wait; let it finish and rerun the tier.
- `METRICS-OPA-TRAFFIC-NOT-MEASURED`: the Omni-Path ports it names do not measure traffic (`port_xmit_data` 0 on every sample, or only the sentinel codes after `codes=`).
  The cause is the `hpcperfstatsd` monitor on those compute nodes; check the node's monitor log for the `host_opa` source it uses.

## Related

- [update_metrics state machine](../../reference/update-metrics-state-machine.md)
- [Diagnose update_metrics](../develop/diagnose-update-metrics.md)
- [Verify listend after a deploy](verify-listend.md)
- [Verify sync_timedb after a deploy](verify-sync-timedb.md)
- [Run the deployed-site smoke test](run-deployed-site-smoke.md)
- [Upgrade the stack](upgrade-the-stack.md#deploy-smoke)
