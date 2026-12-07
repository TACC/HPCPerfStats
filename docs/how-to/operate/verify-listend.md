# Verify listend after a deploy

This page shows an operator how to read the listend part of the deploy smoke at T0, T1 and T2.
It is for operators with root on the deploy host.
Use it when a deploy smoke tier reports a `LISTEND-*` finding, or when you suspect listend stopped consuming or archiving.

The checks, log lines and thresholds are listed in the [listend state machine](../../reference/listend-state-machine.md#section-51-deploy-smoke-checks); this page shows how to find and read the results.

## Prerequisites

- A root shell on the deploy host, in the checkout base directory (the directory that holds `docker-compose.yaml` and `tests/run_deploy_smoke.sh`).
- A deploy made with `./scripts/rebuild_pipeline.sh` or `./scripts/rebuild_full_site.sh`, which run the deploy smoke suite ([Deploy smoke](upgrade-the-stack.md#deploy-smoke)).
- The stack running under project `hpcperfstats`, with `pipeline` and `rabbitmq` up.

## Read the listend report

The deploy smoke suite runs the listend part in every tier, after the site and `sync_timedb` parts.
To read it:

1. Print the suite summary of the newest deploy:

   ```bash
   tests/run_deploy_smoke.sh --status
   ```

2. Open `test_runs/deploy_smoke/<DEPLOY_ID>/listend_t<N>/report.md` for the tier you want (`t0`, `t1` or `t2`).

3. Read the `Fail` and `Warn` sections first, then `Skipped`.

`<DEPLOY_ID>`: the pipeline `StartedAt` as UTC `YYYYMMDDTHHMMSSZ`, a dash, and the first 12 characters of the image id.
`<N>`: the tier number.

To hand every part of every tier to Claude at once, run the digest instead ([Check the deploy smoke and get help from Claude](run-deployed-site-smoke.md#check-the-deploy-smoke-and-get-help-from-claude)).

## What each tier checks

Each tier grades the listend lines of the pipeline log window since the previous tier, a read-only facts snapshot and the broker queue table:

| Tier | When                                 | Checks                                                                                                                                                                                            |
| ---- | ------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| T0   | 15 minutes after the pipeline starts | Boot: `boot_ready`, the previous process's exit, the thread roles, `frame_max` and prefetch, the archive and live DB pools; plus every all-tier check                                             |
| T1   | 4 hours after the pipeline starts    | Every all-tier check, plus a restart since T0, `$` rotation age and live DB backpressure                                                                                                          |
| T2   | 24 hours after the pipeline starts   | The T1 checks, plus rotated segments on the newest hosts                                                                                                                                          |
| All  | Every tier                           | Consume and archive progress and stalls, broker consumers and backlog, acks and nacks, duplicates, Valkey writes, live DB submits and writes, census health, reconnects, AMQP errors, the watcher |

The deploy kind limits the tiers: `interpreter` runs T0 only and `pool` runs T0 and T1 (default `full`: all three).

The snapshot (`facts.json`) is collected read-only inside `pipeline`: the `current` file census of `archive_dir`, the last-exit record `.listend_last_exit.json`, and the Valkey `recent_host:` key ages compared with the fresh `current` files.
The broker table comes from `rabbitmqctl list_queues` in the `rabbitmq` service, under a timeout.

## Read a finding

Each fail, warn and skipped finding in `report.md` has:

- the finding id as its heading and a one-line message;
- `expected` and `actual` values, for example a threshold and the observed value;
- `covers`: the listend components the check evaluated (thread roles, pools, subsystems);
- `doc`: the reference section that explains the check;
- `log excerpt`: a file under `logs/` with the finding's evidence lines, or the listend lines of its window when it has none (fail and warn only);
- a `bash` paste block that re-reads the same window from the live container, with `podman logs --since ... --until ...`.

Severities and what they mean:

| Severity  | Meaning                                                                                                  |
| --------- | -------------------------------------------------------------------------------------------------------- |
| `fail`    | A broken contract: listend stalled, lost messages, failed to start a pool or needs an operator           |
| `warn`    | A degraded state worth a look; the tier still completes                                                  |
| `skipped` | The check could not read its input; never a pass                                                         |
| `info`    | A pass (tagged `pass`) or a recorded value such as a threshold margin (tagged `threshold-margin`)        |
| `n/a`     | The check does not apply, with the reason, for example the live DB checks with live DB ingest turned off |

A `skipped` finding tagged `too-early` means T0 ended before listend could log `boot_ready` and one census.
On an image without the listend census, `boot_ready`, `thread_start` or last-exit telemetry, the checks that need them report `skipped`.

The coverage gate requires a finding for every listend component in `tests/listend_smoke/components.py`.
A component no check evaluated is `LISTEND-COVERAGE-<COMPONENT>`, a harness failure (exit 3): fix the harness, not the site.
The same component is `skipped` with the `too-early` tag when T0 came before listend could show it.
Checks the deploy kind schedules at no tier are listed in one `info` finding, `LISTEND-COVERAGE-NOT-SCHEDULED`.

A pre-existing problem that needs an operator goes in `tests/listend_smoke/acknowledged.json`, with the same fields and expiry as the `sync_timedb` list ([Run the scripted smoke](verify-sync-timedb.md#run-the-scripted-smoke)).

## Exit codes

The part prints `Report: <TIER_DIR>/report.md` and, last, `listend-smoke: exit=<N> tier=<TIER> report=<TIER_DIR>/report.json`.

| Code | Meaning                                                                                      |
| ---- | -------------------------------------------------------------------------------------------- |
| 0    | Pass; `info` and `n/a` findings allowed                                                      |
| 1    | Any `warn` or `skipped` finding                                                              |
| 2    | Any `fail`                                                                                   |
| 3    | Harness error: `LISTEND-HARNESS-*`, `LISTEND-COVERAGE-<COMPONENT>`, lock busy, missing facts |

The tier exit in `suite.md` is the worst part's exit.

## Run the listend part by hand

To grade one tier of listend into an existing deploy directory without the T0 start delay:

```bash
tests/run_daemon_smoke.sh --daemon listend --tier t0 --now \
  --deploy-dir test_runs/deploy_smoke/<DEPLOY_ID>
```

It captures the pipeline log since the previous tier's capture end, collects the facts and the broker table, and writes `test_runs/deploy_smoke/<DEPLOY_ID>/listend_t0/`.
It waits for the shared smoke lock `/run/hpcperfstats-site-smoke.lock` only while it captures and analyzes.

The tier directory holds:

| Path                                        | Content                                                       |
| ------------------------------------------- | ------------------------------------------------------------- |
| `pipeline.log`, `log_capture_end`           | The pipeline log window and where it ends                     |
| `facts.json`                                | The read-only facts snapshot                                  |
| `rabbitmq_queues.txt`, `rabbitmq_queues.rc` | The broker queue table and the exit status of `rabbitmqctl`   |
| `summary.json`, `report.json`, `report.md`  | The analyzer's summary (read by the next tier) and the report |
| `logs/<N>-pipeline.log`                     | The log excerpt of each fail or warn finding                  |

## Verify the result

To read the newest listend census and boot lines yourself (pipeline, paste the output):

```bash
podman-compose -p hpcperfstats logs pipeline 2>&1 \
  | grep -F -e 'listend census' -e 'listend boot_ready' \
  | tail -n 20
```

Expect one `listend census` line a minute with `consuming=k/n` where `k` equals `n`, and `consumed_total=` and `archived_total=` rising while monitors send.

## Troubleshooting

- `LISTEND-HARNESS-FACTS` (exit 3): the facts collection in `pipeline` failed or timed out; the wrapper's `WARN facts collection` line names it.
- `LISTEND-BROKER-*` findings `skipped` with `rabbitmq list_queues error`: `rabbitmqctl list_queues` failed (`rabbitmq_queues.rc` holds its exit status); check the broker ([Recover RabbitMQ](recover-rabbitmq.md)).
- `LISTEND-BROKER-UNCONSUMED` warn on a `<QUEUE>_measure` queue: a monitor measurement harness run published to it and stopped before it drained and deleted the queue; rerun the harness restore step or delete the queue.
- `LISTEND-VALKEY-FACTS` skipped with `valkey location is not a unix socket`: the collector reads Valkey only over its unix socket.
- `LISTEND-RESTARTED-BETWEEN-TIERS`: the pipeline restarted between tiers; a restart after a clean exit is a warn, any other restart fails.
- `LISTEND-HARNESS-BUSY` (exit 3): another smoke run still held the shared smoke lock after the wait; let it finish and rerun the tier.

## Related

- [listend state machine](../../reference/listend-state-machine.md)
- [Verify update_metrics after a deploy](verify-update-metrics.md)
- [Verify sync_timedb after a deploy](verify-sync-timedb.md)
- [Run the deployed-site smoke test](run-deployed-site-smoke.md)
- [Recover RabbitMQ](recover-rabbitmq.md)
- [Upgrade the stack](upgrade-the-stack.md#deploy-smoke)
