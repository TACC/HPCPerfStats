# Pipeline logs

Reference for the `operator-commands` skill: Filtered `logs pipeline` greps by signal, retired log lines, ingest-rate analyzer use. Read this file in full while a plan's `## Operator discovery` is `in progress`. Blocks keep their original command text: before pasting one, re-wrap any line over 68 characters and switch a `docker compose` form to `podman-compose -p hpcperfstats` (the rule `compose-operator-terminal-commands.md` is authoritative).

## Anti-pattern - ingest flood drowning day_close

Anti-pattern - ingest flood drowning day_close: grepping full pipeline logs for mixed tokens (`chunk ingest` + `day_close`) returns mostly ingest lines. Prefer day_close-only patterns:

```bash
docker compose -p hpcperfstats logs pipeline 2>&1 | grep -E \
  'janitor: day_close|discover_ready_day_close|immediate day_close|handoff_priority|handoff_cross_day|handoff_priority_age' | tail -80
```

## Anti-pattern - bare ISO date tokens in grep

Anti-pattern - bare ISO date tokens in grep: patterns like `2026-06-07|2026-07-04` match `populate_wait identity_drift` (and other day-keyed members-store lines) far more often than day_close. Use day_close / handoff signatures above, or require `day_close` / `handoff` in the same `grep -E`.

## Anti-pattern - handoff requeue day+count only

Anti-pattern - handoff requeue day+count only: older logs printed `day_close handoff requeue day=… paths=N` without the sticky path. Prefer grepping `sample_path=` / `derived_day=` / `handoff_priority_age` after this fix.

## Good - full compose log stream, filtered, then tail matches only

Good - full compose log stream, filtered, then tail matches only:

```bash
docker compose -p hpcperfstats logs pipeline 2>&1 | \
  grep -E 'startup drain blocked|chunk_wait_day_raw_delete|ingest file path=|day_close complete' | tail -40
```

## Bad - `--tail` truncates before the stall window (empty grep on podman-compose sites)

Bad - `--tail` truncates before the stall window (empty grep on podman-compose sites):

```bash
docker compose logs pipeline --tail=500 | grep -E 'stall signature'
docker compose logs pipeline --tail=200
```

## Bad - unfiltered firehose

Bad - unfiltered firehose:

```bash
docker compose logs pipeline
```

## Anti-pattern - mix listend hardlink + update_metrics grep then `tail`

Pipeline logs mix listend hardlink floods with update_metrics scheduler lines. A combined `grep -E 'hardlink|update_metrics|Date Range'` then `tail -80` drowns the metrics window (hpcperfstats04 2026-08-11). Use a metrics-only pattern (`Date Range` / `candidate_jids` / `window_rollover` / `empty_pass`) and `grep` the full buffer before any `tail`.

| Do | Don't |
| --- | --- |
| `logs pipeline 2>&1 \| grep -E 'Date Range\|candidate_jids\|window_rollover\|empty_pass' \| tail -80` | Mix `hardlink` + metrics tokens then `tail -80` |

## Anti-pattern - grepping retired update_metrics heartbeat lines (hpcperfstats04 2026-11-23)

`grep -E 'metrics (scheduler: admit paused|admission:)'` and `grep -E 'metrics progress'` printed nothing after the d9 rebuild: the hourly `metrics progress:` line and the per-minute `metrics admission:` line no longer exist. One `metrics census` line every `CENSUS_LOG_INTERVAL_S` (`update_metrics._format_metrics_census`, stdout, so `logs pipeline`) carries them as `group=key:value,...` tokens: memory and admission are `mem_gib=handoff:,rss:,est:,meas:,budget:` and `admit=inflight:,rows_hmin:,grid_b_hmin:` (only while a sliding session reported in-flight work recently), finished jobs `jobs=done_1h:,...`. `metrics scheduler: admit paused` still exists but prints only while the headroom gate refuses a job, so empty is normal with memory fine. Grep the code (`log_print(` in `update_metrics.py`) for the current text before writing a log grep.

| Do | Don't |
| --- | --- |
| `grep -E "$P"` with `P` = `metrics (census\|progress:\|admission:` + `\|scheduler: admit paused)` (matches images before and after the census) | `grep -E 'metrics (scheduler: admit paused\|admission:)'` / `grep 'metrics progress'` alone |
| `grep -F 'metrics census' \| grep -oE '(jobs\|mem_gib\|admit\|fail)=[^ ]+'` for the memory picture | `rss_gib=` / `est_gib=` tokens (retired with the admission line) |

```bash
P='metrics (census|progress:|admission:'
P="$P|scheduler: admit paused)"
podman-compose -p hpcperfstats logs pipeline 2>&1 \
  | grep -E "$P" | tail -n 3 | cut -c1-700
podman-compose -p hpcperfstats logs pipeline 2>&1 \
  | grep -F 'metrics census' \
  | grep -oE '(jobs|mem_gib|admit|fail)=[^ ]+' | tail -n 12
```

## Anti-pattern - stall grep that matches the census, and clock filters on pipeline lines (hpcperfstats01/04 2026-12-12)

`grep -E 'sliding_session_stall|MetricsSlidingStall|abandoned task'` returned only `metrics census` lines, because the census carries `fail_kinds=sliding_session_stall:N`; a second `grep -E 'T(23:..|00:..)'` printed nothing, because `logs pipeline` lines have no timestamp. A stall shows as a `metrics scheduler: jid=... first failure kind=sliding_session_stall` line (rate-limited, `suppressed_n=`) and a `run_with_db_retry: abandoned task after pool reset` line; whether one happened in a window shows as a change in the census `fail_kinds=sliding_session_stall:N` count between lines.

```bash
P='first failure kind=sliding_session_stall'
P="$P|abandoned task after pool reset"
podman-compose -p hpcperfstats logs pipeline 2>&1 \
  | grep -E "$P" | grep -v 'metrics census' | tail -n 20
podman-compose -p hpcperfstats logs pipeline 2>&1 \
  | grep -F 'metrics census' \
  | grep -oE 'fail_kinds=[^ ]+' | uniq -c | tail -n 20
```

## Anti-pattern - grepping reconstruct `progress day=` with claim/vacate (hpcperfstats04 2026-09-11)

Anti-pattern - grepping reconstruct `progress day=` with claim/vacate (hpcperfstats04 2026-09-11): `tail -120` of reconstruct-coordinator / `queue_orchestrator progress day=` drowns `day_close vacate|stage_enter` (the vacate line carries the claim's `day=`, `identity=` and `held_s=`). Corrected: grep `queue_orchestrator day_close (vacate|stage_)` without `progress day=`.

## Anti-pattern - empty `stage_` / `vacate` / `janitor

Anti-pattern - empty `stage_` / `vacate` / `janitor: day_close` after leftover claims is a failed grep (hpcperfstats04 2026-09-11): claims without `stage_enter` mean hang before first `_stage_enter` (job-entry remaining-raw / `has_closed_raw_on_disk`), not log-rotation of expected verify soak and not job-entry yield (yield vacates). Empty paste is a valid finding.

## Anti-pattern - leftover `stage_enter disk_remaining_raw` without vacate is expected verify soak (hpcperfstats04 2026-09-11)

Anti-pattern - leftover `stage_enter disk_remaining_raw` without vacate is expected verify soak (hpcperfstats04 2026-09-11): after H22, leftover claims do emit `stage_enter disk_remaining_raw`. No following `vacate` / `wait_on_ingest` without `pre_seal_verify` is remaining-raw complete_handoff hang (`complete_handoff_to_ingest` after cheap `needs_wait` - H24), not GNU tvf/merge soak. H23 skipped the remaining-raw kick only. Corrected: grep `queue_orchestrator day_close (vacate|stage_)` without `progress day=`; pass is yield/`skip_yield`/`vacate` without occupying inflight on that remaining-raw walk. Do not raise `sync_day_close_max_inflight`. Do not call remaining_raw over all tars.

## Anti-pattern - nested `docker compose logs` inside `exec pipeline` (hpcperfstats01/04 2026-09-14)

Anti-pattern - nested `docker compose logs` inside `exec pipeline` (hpcperfstats01/04 2026-09-14): stage_counts always 0. Corrected: run `docker compose … logs pipeline` on the host; use `exec` only for in-container `ps`/`py-spy`.

## Anti-pattern - treat `parse_elapsed_s≈elapsed_s` on giant files as a parse-algo bug (hpcperfstats02 2026-09-14)

Anti-pattern - treat `parse_elapsed_s≈elapsed_s` on giant files as a parse-algo bug (hpcperfstats02 2026-09-14): multi‑MiB / 100k+ `stats_rows_parsed` files are expected CPU; small files with high parse wall-time under full fill are contention. Do not raise ingest pool size or rewrite streaming parse as a stall fix; reduce competing mark/find/gate work first. Distinct-day `daily_tar_restore … reason=missing_tar` is expected unseal, not same-day restore thrash.

## Anti-pattern - mid-cohort size-before-elapsed order (hpcperfstats02 2026-09-15)

Anti-pattern - mid-cohort size-before-elapsed order (hpcperfstats02 2026-09-15): a Python filter that requires the log substring `size_bytes=` to appear *before* `elapsed_s=` (or any fixed token order) yields `mid_cohort_n 0` even when mid files are present - outcome tokens are unordered. Corrected: named-field regex, e.g. `elapsed_s=(?P<elapsed>[0-9.]+)` and `size_bytes=(?P<size>[0-9]+)`, then filter on the groups. Exhaustive stage fields (`lock_s`...`parse_unaccounted_s`) appear when `sync_ingest_telemetry=yes`; do not ship another coarse three-bucket telem soak - use closed-book residual.

## Anti-pattern - Wave 3 three-bucket telem as closed-book (hpcperfstats02 2026-09-15)

Anti-pattern - Wave 3 three-bucket telem as closed-book (hpcperfstats02 2026-09-15): `feed_s`+`collapse_s`+`build_df_s` ≪ `parse_elapsed_s` on combined ingest because ORM (`postgres_s`) nests inside the parse wall and several holds were missing. Corrected: exhaustive hold set + `parse_unaccounted_s = parse_elapsed_s - stages_sum_s - postgres_s`.

## Anti-pattern - host `python3` analyzer on hpcperfstats04 (2026-10-14)

Anti-pattern - host `python3` analyzer on hpcperfstats04 (2026-10-14): host `/usr/lib64/python3.9` cannot import `datetime.UTC` from `scripts/measure_pipeline_ingest_rate.py`. Copy the existing host capture and the script into the pipeline container, then run image Python. Do not recapture the log. Do not point `--log-file` at a host `/tmp` path from inside `exec`.

```bash
podman cp /tmp/pipeline-ingest-health.log hpcperfstats_pipeline_1:/tmp/pipeline-ingest-health.log
podman cp /data/hpcperfstats_site/source/scripts/measure_pipeline_ingest_rate.py hpcperfstats_pipeline_1:/tmp/measure_pipeline_ingest_rate.py
podman-compose -p hpcperfstats exec -u hpcperfstats pipeline python3 /tmp/measure_pipeline_ingest_rate.py --log-file /tmp/pipeline-ingest-health.log --since-minutes 480
```

## Anti-pattern - `measure_pipeline_ingest_rate.py` positional log path (hpcperfstats02 2026-09-17)

Anti-pattern - `measure_pipeline_ingest_rate.py` positional log path (hpcperfstats02 2026-09-17): `scripts/measure_pipeline_ingest_rate.py /tmp/….log` fails with `unrecognized arguments`. Corrected: pass `--log-file PATH`, or `--fetch-compose`, or stdin - never a bare positional path.

```bash
podman-compose -p hpcperfstats -f docker-compose.yaml exec pipeline \
  su hpcperfstats -c 'python3 scripts/measure_pipeline_ingest_rate.py --log-file /tmp/pipeline-rates.log'
```

## Anti-pattern - analyzer source using unparenthesized multiple exceptions (hpcperfstats04 2026-10-10)

Anti-pattern - analyzer source using unparenthesized multiple exceptions (hpcperfstats04 2026-10-10): `except TypeError, ValueError:` is accepted only by Python 3.14+ and raises `SyntaxError: except expressions without parentheses are only supported in Python 3.14 and greater` on older production Python. Use `except (TypeError, ValueError):`. Until corrected code is deployed, copy a sed-fixed script and the existing host capture into the pipeline container, then run it with container Python; do not recapture the log.

## Anti-pattern - grep `Throughput telemetry:` or `active_workers=` on a 04 pipeline capture (hpcperfstats04 2026-10-09)

Anti-pattern - grep `Throughput telemetry:` or `active_workers=` on a 04 pipeline capture (hpcperfstats04 2026-10-09): those strings are parsed by `scripts/measure_pipeline_ingest_rate.py` and appear in its tests, but current product code does not emit them. A count of 0 is not an idle pool. Corrected: median `ingest_hot=` and `ingest_catchup=` on `queue_orchestrator status` lines (`inflight/queued`). `local_inflight=` is logged only on `ingest fill under-capacity` and `ingest fill empty`.

## Anti-pattern - host `/tmp` capture as `--log-file` inside `exec pipeline` (hpcperfstats04 2026-10-08)

Anti-pattern - host `/tmp` capture as `--log-file` inside `exec pipeline` (hpcperfstats04 2026-10-08): a host file such as `/tmp/measure-overnight-*.txt` or a host `podman-compose logs` redirect is not visible at the same path in the container. `wc` or `--log-file` inside `exec pipeline` then reports `No such file`, and `--fetch-compose` inside exec has no podman binary. Corrected: keep the census on the host (`podman-compose -p hpcperfstats -f docker-compose.yaml logs pipeline`) or pass that stream on stdin to the host venv analyzer. A `/tmp` path inside exec is only a file the container itself wrote.

## Anti-pattern - write telem on but no write-phase tokens on `ingest file` lines (04 overnight plan 2026-09-25)

Anti-pattern - write telem on but no write-phase tokens on `ingest file` lines (04 overnight plan 2026-09-25): INI `sync_ingest_telemetry=yes` (or a pre-fix image that claimed telem-on) with outcome lines missing `orm_materialize_s=` / `db_execute_s=` / `copy_s=` means the image predates log-plumbing (phases lived in meta only) - not "forgot a second env". Corrected: redeploy CODE that promotes `INGEST_WRITE_LOG_KEYS` onto the outcome log; confirm with a fresh ingested line. Do not treat flat files/s as proof the write path is unchanged. Do not document dual PARSE/WRITE env as the production enable path (`no-production-env-for-ini-config.md`).
