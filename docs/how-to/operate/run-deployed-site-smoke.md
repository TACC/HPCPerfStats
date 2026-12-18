# Run the deployed-site smoke test

This page runs the read-only smoke and consistency test against the live site from its own deploy host.
It is for operators with root on the deploy host.
Use it when users report a broken page, or to repeat a deploy's run by hand.

Deploys run it for you: `scripts/rebuild_pipeline.sh` and `scripts/rebuild_full_site.sh` start the deploy suite `tests/run_deploy_smoke.sh`, which runs this site smoke at deploy time and again at the T1 and T2 follow-ups.
Those runs are non-interactive, so they need the stored non-staff test key; see [Store the test key before a deploy](#store-the-test-key-before-a-deploy).
They also sign in as staff with a key minted for that run only; see [The per-run staff key](#the-per-run-staff-key).

The test runs in a one-shot `site_smoke` container built from the running `web` image plus Playwright and Chromium.
It signs in as the real roles, walks every API route and SPA view, compares what the site shows with the database, and checks the nginx edge.
With the operator key it also reads every section of the staff Power Usage and Efficiency of Computation page against the OpenAPI schema (`API-POWER-EFFICIENCY-SECTIONS`) and recounts the jobs and prorated node-hours of the oldest full day in that page's 7-day window from the database (`C15`).
Every finding carries a `why_live` reason (`edge`, `real-auth`, `real-data`, `deploy-skew`, `cross-layer`, `browser-runtime` or `data-quality`): checks a unit test can cover live in the unit suite instead.

## Prerequisites

- A root shell on the deploy host, in the checkout base directory (the directory that holds `docker-compose.yaml` and `tests/run_site_smoke.sh`).
  The wrapper refuses to run anywhere else, and as any other user.
- The stack running under project `hpcperfstats`, with `web` up; `db` and `proxy` are discovered too and only warned about when missing.
- `podman-compose` with `--profile` support, and about 20 GB free under the Podman storage root (the wrapper warns below that).
- The deployed web image serves authenticated cached pages keyed by identity (`Vary` contains `X-Hpc-Cache-Identity`); without it `CACHE-CROSS-ROLE` fails.
- Build identity on staff `GET /api/session/`, the `X-Request-ID` header and the SPA `data-page-state` ready signals deployed.
  When one is missing the run records `H1-ABSENT`, `H3-ABSENT` or `H7-ABSENT` as `info` and falls back to a heuristic.
- The operator's staff API key at hand; the wrapper reads it with a hidden prompt.
- Optional: a browser `sessionid` cookie from a fresh real login, for the one real OAuth check (`AUTH-OAUTH-CALLBACK`); leave the prompt empty to skip it.

## Run the smoke tier

To run the default tier and profile:

1. From the checkout base directory, start the wrapper:

   ```bash
   tests/run_site_smoke.sh --tier smoke
   ```

2. Paste the operator API key at the `Operator API key` prompt.

3. Paste the `sessionid` cookie at the next prompt, or press Enter to skip the OAuth check.

4. On the first run, copy the minted non-staff test key it prints once; it is also stored 0600 in the key directory.

The last two lines name the report and summarize the run:

```text
Report: <CHECKOUT>/test_runs/site_smoke/<TS>/report.md
site-smoke: exit=0 tier=smoke profile=full image=match deploy_skew=ok report=test_runs/site_smoke/<TS>/report.json
```

The smoke tier takes about 5 minutes; the first run after a deploy also builds the smoke image.

## Choose the tier, profile and flags

| Flag                  | Effect                                                                                                                                           |
| --------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| `--tier smoke`        | Default: preflight, auth, every route once, one day, one job, every view once, `CACHE-CROSS-ROLE`, `EDGE-*` and `DEPLOY-*`; at most 500 requests |
| `--tier deep`         | Every check, more sampled days and jobs; at most 2000 requests                                                                                   |
| `--profile full`      | Default: operator, non-staff, anonymous and OAuth roles                                                                                          |
| `--profile non-staff` | No operator session; staff-only checks report `n/a`, so a clean run exits 0                                                                      |
| `--preflight`         | Wrapper and container preflight only (no sessionid prompt)                                                                                       |
| `--remint`            | Rotate the stored non-staff test key                                                                                                             |
| `--mint-only`         | Prompt for the operator API key, store the non-staff test key, run no checks (terminal only)                                                     |
| `--allow-writes`      | Also call the side-effect routes (test key rotate, page invalidate, `refresh=1`)                                                                 |
| `--seed N`            | Replay the sampler of an earlier run (`seed` in its report)                                                                                      |
| `--non-interactive`   | No prompts: the stored test key plus a staff key minted for this run only; profile `non-staff` when the mint fails                               |
| `--base-url URL`      | Site URL; default `https://` plus the first `[DEFAULT] server` in `./hpcperfstats.ini`                                                           |
| `--keep N`            | Keep only the newest N report directories                                                                                                        |

Request caps include browser sub-requests but not `/static/` assets, which nginx serves without Django; expensive reads run at most 2 per second.
The site part never calls `api/sacct/ingest/`; the `tools` part calls it only with keys it refuses before any write ([Read the tools part report](#read-the-tools-part-report)).

## What a default run writes

A run without `--allow-writes` writes no user-visible data.
It does write:

- session rows for the roles it signs in as, refreshed by every page load;
- `last_used_at` on the API keys it uses;
- plot artifacts that its plot polling makes the site generate, for at most 2 sampled jobs;
- the non-staff test key, on the first run only;
- under `--non-interactive`, one `site-smoke-staff` key row per run (revoked at the end, deleted by a later mint after 30 days).

The API-key page is rendered only for roles that already hold a key, because the page's `GET /api/user-api-key/` mints a key otherwise.
The report header lists the writes the run made under `Side effects`.

## Keys and secrets

The key directory is `/root/.config/hpcperfstats-site-smoke/`, mode 0700 and owned by root; the wrapper creates it and refuses to run when the directory or a key file has another mode or owner, or is a symlink.

The directory holds one file, `nonstaff.key` (0600): the minted non-staff test key, the only key a test ever rotates.
The operator (staff) key is never written to disk: the wrapper reads it with a hidden prompt for each run and keeps it in memory.
The wrapper refuses to run (`HARNESS-KEY-DIR-EXTRA`, exit 3) when any other file is in the key directory, because the directory is bind-mounted read-only into the smoke container at `/srv/site_smoke_keys`.

The operator key, the `sessionid` and the test key reach the container only as framed lines on stdin, never as an argument or environment variable, and are redacted from every artifact.

## The per-run staff key

A `--non-interactive` run with profile `full` (the deploy suite's T0, T1 and T2 runs) signs in as staff without a stored staff key.
After it takes the lock, the wrapper runs `manage.py site_smoke_staff_key mint` in the `web` container, which creates a staff API key for the username `site-smoke-staff` that expires after the run's wall clock limit plus 15 minutes (never more than 4 hours).
`site-smoke-staff` exists only as the username on these key rows: it has no user record, no password and no OAuth login.
The wrapper keeps the key in a shell variable, sends it as the operator key frame on stdin, and runs `manage.py site_smoke_staff_key revoke` when the run ends, from its exit trap as well, so a failed or timed-out run revokes it too.
A session opened from a `site-smoke-staff` key stops working as soon as its key is revoked or expired.
Staff-only findings of these runs grade like a manual `--profile full` run.

Each mint and revoke writes one audit line to the wrapper's stderr (the deploy suite's journal), with the first 12 characters of the key's stored hash and never the key itself:

- `site-smoke-staff-key mint id=<KEY_ID_12> user=site-smoke-staff expires_at=<UTC_TIME> purged=<N>`
- `site-smoke-staff-key revoke id=<KEY_ID_12> result=revoked` (or `result=absent`)

`purged` counts the `site-smoke-staff` key rows older than 30 days that were revoked or expired; each mint deletes at most 500 of them.
No other username's keys are ever deleted.
`--profile non-staff`, `--preflight` and `--remint` mint no staff key.

## Store the test key before a deploy

The deploy suite runs the site smoke without prompts, so it needs `nonstaff.key`.
When the file is missing, the rebuild scripts' pre-deploy step (`tests/run_deploy_smoke.sh --pre-deploy`, before the build) runs `--mint-only` against the still-running site, which prompts for the operator API key.
Without a terminal the pre-deploy step prints one `WARN` line instead, and every deploy suite tier skips its site part until a key is stored.
To store the key yourself before a deploy:

1. From the checkout base directory, in an interactive root shell, run:

   ```bash
   tests/run_site_smoke.sh --mint-only
   ```

2. Paste the operator API key at the `Operator API key` prompt.

It runs the preflight and the auth bootstrap only (about 30 seconds, no checks), mints the non-staff test key and stores it 0600 as `nonstaff.key`.
When the operator already owns one active non-staff key but no file holds it, `--mint-only` rotates that key into a new stored one; with more than one it refuses (`AUTH-REMINT-REFUSED`).
The operator key is only held in memory; it is never stored.
Without a terminal on stdin it prints one `WARN MINT-NO-TTY` line with this instruction and exits 1.
`--mint-only` cannot be combined with `--non-interactive` or `--preflight`.

## Rotate the test key

To rotate the test key (it refuses when the operator owns more than one active non-staff key):

```bash
tests/run_site_smoke.sh --remint --tier smoke
```

## Read the report

Each run writes `test_runs/site_smoke/<TS>/` in the checkout (UTC timestamp, mode 0700, root-owned because it holds other users' data):

| Path                                     | Content                                                                                                                                |
| ---------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| `report.json`                            | Meta (base URL, checkout and deployed commit, seed, tier, profile, side effects, test key prefix), summary, findings, samples, timings |
| `report.md`                              | Summary, failures and warnings grouped by layer, wrapper notes, and the Hand to Claude line                                            |
| `log_windows.tsv`                        | One line per failing or warning finding with a log window                                                                              |
| `logs/<N>-web.log`, `logs/<N>-proxy.log` | `podman logs` for that window, filtered by request id when the finding has one                                                         |
| `artifacts/`                             | Screenshots                                                                                                                            |

Each finding has its id, severity, layer, `why_live`, URL, role, expected and actual values, database truth with a `fault_layer`, a curl `repro` that reads `$HPCPERFSTATS_API_KEY`, suspect files and the SQL that ran.

To hand a run to Claude, give it the line at the end of `report.md`:

```text
Diagnose test_runs/site_smoke/<TS>/report.json
```

Wrapper exit codes:

| Code | Meaning                                                                                                        |
| ---- | -------------------------------------------------------------------------------------------------------------- |
| 0    | Pass; `info` and `n/a` findings allowed                                                                        |
| 1    | Any `warn` or `skipped` finding (a database query timeout included)                                            |
| 2    | Any `fail`                                                                                                     |
| 3    | Harness error: refusal, lock busy, image build, preflight, login, coverage gate, database unreachable, timeout |

## Read the tools part report

The `tools` part runs `hpcperfstats-jobstats` and `hpcperfstats-sacct-gen` against the site, after the site part at every tier of the deploy smoke.
To run it by hand:

```bash
tests/run_site_smoke.sh --part tools --tier smoke
```

It always runs with the stored non-staff test key and no prompt (`--non-interactive --profile non-staff`); with no stored key it is skipped with the same reason as the site part.
The jobstats checks run on the newest jobs with metrics (and, for the GPU check, with GPU telemetry) of the last 30 days that the non-staff key's user can see; when that user has no such job they report `n/a`.
It installs both tools from the checkout's `hpcperfstats-tools/` into a temporary directory, passes the key on stdin (`--api-key-stdin`), and runs each tool with an empty temporary home directory, so no key reaches argv, the environment or a cache file.
Each run writes `test_runs/tools_smoke/<TS>/` with the same files as the site part; in the deploy smoke it is `tools_t<N>/report.json`.

| Check id                     | Fails when                                                                                                 |
| ---------------------------- | ---------------------------------------------------------------------------------------------------------- |
| `TOOLS-INSTALL`              | The tools do not install or a command does not start (the other checks then report `n/a`)                  |
| `TOOLS-JOBSTATS-CPU-JOB`     | `hpcperfstats-jobstats` fails on a job with metrics, or its CPU line differs from the job detail API       |
| `TOOLS-JOBSTATS-GPU-JOB`     | The GPU line of a GPU job is not the per-GPU utilization, or "Selected Metrics" shows the GPU sum or count |
| `TOOLS-JOBSTATS-UNKNOWN-JOB` | An unknown job id exits 0 or prints a traceback instead of "No job found"                                  |
| `TOOLS-JOBSTATS-BAD-KEY`     | An invalid key exits 0, or prints "No job found" instead of the API keys page pointer                      |
| `TOOLS-SACCT-GEN-NONSTAFF`   | The non-staff key's ingest POST does not exit 1 with HTTP 403                                              |
| `TOOLS-SACCT-GEN-BAD-KEY`    | An invalid key's ingest POST does not exit 1 with HTTP 401                                                 |
| `TOOLS-SACCT-GEN-FILE`       | File mode with a stub `sacct` does not write the stub's output byte for byte                               |
| `TOOLS-NO-KEY-CACHE`         | A run left a `.hpcperfstats-api` key cache in the temporary home directory                                 |

The part never writes on the server: the ingest route refuses both keys before any write.
Smoke: not automatable - needs write access to production accounting data (a staff `hpcperfstats-sacct-gen` ingest of a real day).

## Check the deploy smoke and get help from Claude

`tests/check_deploy_smoke.sh` turns every part (site, tools, sync, listend, metrics) of every tier of one deploy smoke into one bounded text that you paste into Claude.
Run it after T2, or at any time to see the state so far.

To get the digest:

1. As root, from the checkout base directory, run:

   ```bash
   tests/check_deploy_smoke.sh
   ```

2. Paste the whole output into Claude and ask it to diagnose the deploy.

3. Send Claude the files the `Send Claude next` section lists when it asks for them.

The digest covers the newest deploy under `test_runs/deploy_smoke/`; `--deploy-id <DEPLOY_ID>` picks another.
It writes `test_runs/deploy_smoke/<DEPLOY_ID>/digest.md` (mode 0600, always complete) and prints it cut at 400 lines or 40 KB; `--full` prints all of it.
`--report-dir <DIR>` digests one `<part>_t<N>` report directory on its own and writes nothing.

The digest holds, in order:

1. A header: deploy id, image, deploy kind, pipeline `StartedAt`, checkout commit, digest time, suite exit and digest exit, then `Harness problems` when a report is missing or unreadable.
2. `Tiers`: each tier's status (done, scheduled, running, running-stale, overdue, superseded, skipped), its due time and each part's exit or skip reason.
3. `Scheduler`: the timers and the filtered journal of the tier units, for tiers not done.
4. `Findings`: every fail, warn and skipped finding of every part, worst first, grouped by part and id across tiers, with its message, actual and expected values, components, `doc:` section and a log excerpt; info findings only as counts, except threshold margins within 20 % of their limit.
5. `Coverage`, then `Trends` (T0 -> T1 -> T2 of each part).
6. `Compared with previous deploy`: each part's rates against the newest older deploy on this host ([Compare rates with the previous deploy](#compare-rates-with-the-previous-deploy)).
7. `Containers now`: state, start time and restart count of the stack containers.
8. `Send Claude next`: the report and excerpt paths, the replaced pipeline's `pipeline_previous.log` and `previous_last_exit/<DAEMON>.json` records when the rebuild saved them ([Deploy smoke](upgrade-the-stack.md#deploy-smoke)), and the paste blocks from the reports.

The renderer runs in a one-shot container with no network on the running pipeline image, else on the deploy's recorded pipeline image.
When neither runs, the digest falls back to `suite.md`, the head of each part's `report.md` and the host facts under a `renderer unavailable` header, and exits 3.

The last line is `deploy-smoke-digest: exit=<N> deploy_id=<DEPLOY_ID> digest=<PATH>`:

| Code | Meaning                                                                                                         |
| ---- | --------------------------------------------------------------------------------------------------------------- |
| 0    | Pass, or no deploy smoke runs yet (`deploy_id=none`)                                                            |
| 1    | Any warn or skipped finding, an overdue or running-stale tier, or a rate that warns against the previous deploy |
| 2    | Any fail                                                                                                        |
| 3    | Harness error, an unreadable report, or the renderer unavailable                                                |

With `--report-dir` the exit is that report's exit code.

The deploy suite also renders `digest.md` by itself: after a tier, when no tier of the deploy is still scheduled or running (after T2 for the default deploy kind), `tests/run_deploy_smoke.sh` runs `tests/check_deploy_smoke.sh` and keeps its output in `digest.log` beside it.
A failed render logs one `WARN HARNESS-DIGEST` line and leaves the tier exit unchanged.
`tests/run_deploy_smoke.sh --status` prints the digest path last, or the command to render it when none exists yet.

## Compare rates with the previous deploy

The digest's `Compared with previous deploy <DEPLOY_ID>` section answers whether a deploy made the pipeline faster or slower.
It compares this deploy with the newest older deploy directory under `test_runs/deploy_smoke/` that holds part summaries (the directory is per host, so both ran on the same host), tier by tier.

Each daemon tier analysis writes `rates` into its `<PART>_t<N>/summary.json` (`tests/smoke_core/rates.py`):

- `per_h`: census counters per hour (`total_*` and `*_total` values of the report trend, diffed against the previous tier, or counted from the daemon start at T0 or after a restart), plus window counts per hour.
- `counts`: sync_timedb window counts from its `ingest file path=` lines: `ingest_files`, `ingest_files_wrote` (`stats_rows` above 0), `db_skip_no`, `db_skip_head_tail`, `db_skip_tail_window`, `db_skip_full_scan`, `db_skip_other`, `stats_rows`, and the summed `elapsed_s`, `parse_elapsed_s` and `postgres_s`.
- `gauges`: values at the capture end. sync_timedb: `ingest_queued` (census `ingest=` queued) and, from `RATE_MEAN_MIN_FILES` files, `file_elapsed_mean_s`, `file_parse_elapsed_mean_s` and `file_postgres_mean_s`. update_metrics: `fresh_coverage_pct`, `backfill_remaining` and `readiness_not_ready`.

A summary without `rates` (a deploy analysed before they existed) gets its counter rates from its report trend and census timestamps the same way, without window counts or the sync gauges.

The section holds, in order:

1. `live DB ingest <BEFORE> -> <NOW>` when listend's `boot_ready db_ingest=` differs between the two deploys, else `live DB ingest <NOW> in both`.
2. While live DB ingest is on, `Data dropped`: listend's newest `db_drop_total` (samples it shed, left for sync_timedb to ingest from the files), and over every tier the sync_timedb ingest files that still wrote rows against those `db_skip=full_scan` found complete, with the `host_data` rows sync_timedb wrote.
3. `host_data_freshness_min (site Q1)`: minutes since the newest `host_data` sample, from the site part's `Q1` finding, per tier.
4. One line per graded daemon: `SYNC-RATE-VS-PREVIOUS` (`total_completed` per hour with backlog `ingest_queued`, and `file_elapsed_mean_s`), `LISTEND-RATE-VS-PREVIOUS` (`consumed_total` per hour with backlog RabbitMQ `ready`) and `METRICS-RATE-VS-PREVIOUS` (`done_total` per hour with backlog `backfill_remaining`).
5. A table per part: every rate and gauge as `previous -> now (change)` per tier.

A daemon line is `warn` when a key rate falls by more than `RATE_SLOWDOWN_WARN_FRAC` at the same tier, unless its backlog shows less work (0 now, or below `BACKLOG_SHRINK_FRAC` of the previous deploy's, printed as `not comparable (less work)`), or when `file_elapsed_mean_s` grows by more than that fraction.
It is `info` otherwise, and `n/a` without a previous deploy or a tier both deploys measured.
A slowdown warns and never fails, because a smaller backlog or a quieter cluster also lowers a raw rate: read the backlog printed beside each rate.

## Verify the result

```bash
tests/run_site_smoke.sh --tier smoke; echo "rc=$?"
```

Expect a last wrapper line with `exit=0` (or `exit=1` with documented warns) and a matching `rc=`.

## Troubleshooting

- `HARNESS-BUSY`: another run (a deploy suite run, a manual run, `--remint` or `--mint-only`) held `/run/hpcperfstats-site-smoke.lock` for 10 minutes.
  Wait for it to finish.
- A long first run after a deploy: the smoke image is tagged `hpcperfstats-site-smoke:<WEB_IMAGE_ID_12>` and built `FROM` the running web container's image ID, so a new web image triggers a rebuild (Chromium download); the newest 2 smoke tags are kept.
  `HARNESS-IMAGE-BUILD` means that `podman build` failed; its output is on stderr.
- `EDGE-PATH-NOT-TESTED` (warn): the container could not reach the public hostname, so requests went to the proxy container IP with the real hostname kept for TLS, SNI and cookies.
  The nginx edge was still tested, the external network path was not.
- `PREFLIGHT-OAUTH-CALLBACK`: `info` when the slashless `/oauth_callback` redirects to `/oauth_callback/` (one extra hop); `fail` when it returns 404, which means a real Tapis login cannot complete.
- `AUTH-NONSTAFF-KEY-EXISTS`: the operator already owns a non-staff key that is not in `nonstaff.key`; run `--mint-only` (or `--remint`) to rotate it into a stored key.
- `HARNESS-MINT-NO-KEY` (exit 3): `--mint-only` finished without a stored `nonstaff.key`; the report names the failing auth step.
- `INFO SITE-STAFF-KEY-UNAVAILABLE` in the wrapper notes: the `web` container minted no staff key (it was down, or its image predates `site_smoke_staff_key`), so the run used profile `non-staff`; the deploy smoke is not failed for it.
- `WARN SITE-STAFF-KEY-REVOKE-FAILED`: the wrapper could not revoke the run's staff key; it stops working at its expiry.
- `DEPLOY-SKEW` in the wrapper notes: the checkout `HEAD` differs from the deployed commit; reports name suspect files from the checkout, so update the checkout first.
  `DEPLOY-SKEW unknown` names the container's reason and the profile: `no staff session` (profile `non-staff`, or no operator key) or `H1 build.commit absent` (the staff `/api/session/` carries no build commit).
- The container runs out of memory: its limit is `HPCPERFSTATS_SITE_SMOKE_MEM` (default `6g`); raise it on the command, for example `HPCPERFSTATS_SITE_SMOKE_MEM=8g tests/run_site_smoke.sh --tier deep`.

## Related

- [Compose services](../../reference/compose-services.md#site_smoke)
- [Security posture](../../reference/security-posture.md)
- [Test layout](../../reference/test-layout.md#deployed-site-smoke)
- [Upgrade the stack](upgrade-the-stack.md)
- [Verify sync_timedb after a deploy](verify-sync-timedb.md)
- [Verify listend after a deploy](verify-listend.md)
- [Verify update_metrics after a deploy](verify-update-metrics.md)
