# Database (db service, PostgreSQL / Timescale)

Reference for the `operator-commands` skill: psql shapes, `host_data` / `job_data` / `metrics_data` queries, ORM field names, Timescale functions, Admin Monitor query costs, PG checkpointer census. Read this file in full while a plan's `## Operator discovery` is `in progress`. Blocks keep their original command text: before pasting one, re-wrap any line over 68 characters and switch a `docker compose` form to `podman-compose -p hpcperfstats` (the rule `compose-operator-terminal-commands.md` is authoritative).

## Anti-pattern - `psql -U postgres` (hpcperfstats04)

The compose `db` role is `hpcperfstats`, not the stock Postgres superuser. `psql -U postgres` fails with `FATAL: role "postgres" does not exist` (hpcperfstats04 2026-08-12). Always pass `-h localhost -U hpcperfstats`.

| Do | Don't |
| --- | --- |
| `docker compose exec db psql -h localhost -U hpcperfstats -c "…"` | `psql -U postgres …` / omit `-h localhost` when the peer map expects TCP |

## Anti-pattern - `exec db psql` without `-h localhost` (Unix socket needs a password)

`db` loads the committed `services-conf/postgres_pg_hba.conf` (`-c hba_file=/etc/postgresql/pg_hba.conf`). Unix-socket logins (`local`) use `scram-sha-256`, the same as network logins from `web` / `pipeline`; only loopback (`127.0.0.1` / `::1`) inside `db` stays `trust`. `psql` / `pg_dump` with no `-h` use the socket, so a bare `exec db psql -U hpcperfstats` prompts `Password for user hpcperfstats:` (with `-T`: `fe_sendauth: no password supplied`), and the paste hangs or comes back empty. Same for `podman exec hpcperfstats_db_1 psql …` and in-container scripts.

| Do | Don't |
| --- | --- |
| `podman-compose -p hpcperfstats exec -T db psql -h localhost -U hpcperfstats -c "…"` | `exec db psql -U hpcperfstats -c "…"` (no `-h`, socket -> password prompt) |
| `exec -T db pg_dump -h localhost -U hpcperfstats …` | `exec db pg_dump -U hpcperfstats …` |
| From `web` / `pipeline` (socket at `/run/postgresql`): Django ORM / `manage.py dbshell` (password from INI) | `psql -h db` from the host (no compose DNS) |

## Anti-pattern - `psql` census when `db` is at `max_connections` (hpcperfstats01)

When backends are exhausted, `psql` itself is refused with `FATAL: sorry, too many clients already` (hpcperfstats01 2026-10 census), so a `pg_stat_activity` query yields no rows. Count backends from the process table instead and map client IPs to services.

| Do | Don't |
| --- | --- |
| `docker compose exec db sh -c "ps -eo args \| grep -c '^postgres: hpcperfstats'"` plus `docker compose exec pipeline hostname -i` / `docker compose exec web hostname -i` to attribute `postgres: … <ip>(…) idle` lines | `psql … -c "SELECT … FROM pg_stat_activity"` as the only census when slots are full |

## Anti-pattern - heredoc SQL in a pasted block (hpcperfstats01 2026-11-17)

| Do | Don't |
| --- | --- |
| SQL in a single-quoted shell variable with short lines, `$$…$$` string literals (no nested quotes), `${Q//TT/$t}` substitution, one `psql -c "$Q"` per item | `psql -f - <<'SQL'` heredocs; one 400-character `-c` line |
| Placeholder tokens that cannot occur in the substituted values (`XHOSTX`, `XSTARTX`, `XENDX`) | `T0`/`T1` tokens: an ISO time `…T18:00…` contains `T1`, so `${q//T1/$T1}` corrupts the start time |
| When a block uses variables that the operator sets from another block's output (`H=… T0=… T1=…`), check they are set first: `if [ -z "$H" ] …; then echo STOP …; else …; fi` | Sending the query with empty values: `invalid input syntax for type timestamp with time zone: ""` (hpcperfstats02 2026-11-17, block run before the node output existed) |

The query shape matters as much as the quoting. The same `Q=` block with a host picked by `WHERE type = … AND event = … ORDER BY time DESC LIMIT 1` over every host hit `canceling statement due to statement timeout` at 120 s (hpcperfstats01 2026-11-17): `host_data` has no index that leads with `type`/`event`. Pick the job (and its window) from `job_data`, which is small, then read `host_data` by `host` + time window (the `(host, time)` index). Do not key on `jid`: host rows often carry no accounting jid (see the `host_data.filter(jid=…)` GPU anti-pattern), so a jid lookup can come back empty with data present. `job_data.host_list` may hold short names while `host_data.host` stores the FQDN; add the suffix (taken here from one newest `host_data` row) before comparing.

Corrected pattern (indentation-safe, every line <= 68 chars, indexed):

```bash
Q='SET statement_timeout = 120000;
WITH sfx AS (
  SELECT substring(host from $$\.(.*)$$) AS s FROM host_data
  WHERE time > now() - make_interval(days => 7) LIMIT 1),
j AS (
  SELECT DISTINCT ON (queue) queue, jid, end_time,
    greatest(start_time, end_time - make_interval(mins => 30))
      AS t0,
    CASE WHEN host_list[1] LIKE $$%.%$$ THEN host_list[1]
      ELSE host_list[1] || $$.$$ || (SELECT s FROM sfx)
    END AS host
  FROM job_data
  WHERE end_time > now() - make_interval(days => 2)
    AND telemetry_last_time IS NOT NULL
  ORDER BY queue, end_time DESC)
SELECT j.queue, j.jid, d.host, d.type, d.dev, d.time,
  d.value, d.delta,
  round((d.arc / 1000.0)::numeric, 1) AS watts
FROM j CROSS JOIN LATERAL (
  SELECT * FROM host_data h
  WHERE h.host = j.host
    AND h.time BETWEEN j.t0 AND j.end_time
    AND h.type IN ($$intel_x86_rapl$$, $$amd_x86_rapl$$)
    AND h.event = $$pkg_energy$$
  ORDER BY h.dev, h.time LIMIT 6) d
ORDER BY 1, 5, 6 LIMIT 60;'
podman-compose -p hpcperfstats exec -T db psql -h localhost \
  -U hpcperfstats -P footer=off -c "$Q"
```

## Anti-pattern - aggregating `host_data` over a LATERAL window whose bounds come from `job_data` (hpcperfstats01 2026-12-08)

The block above survives only because each LATERAL stops at `LIMIT 6`. Switching it to a `GROUP BY type` / `count(*)` census of one job's host over its last 30 min (bounds `j.t0` / `j.end_time` from a `job_data` CTE) hit `canceling statement due to statement timeout` at 120 s on hpcperfstats01 (job 3798666, 4 hosts, 3.5 h). Bounds that arrive as runtime columns give Timescale no chunk exclusion at plan time, so the aggregate reads every chunk of the host's history. Same law as the per-host `GROUP BY` anti-pattern below: paste the `job_data` row first, then send literal time bounds.

| Do | Don't |
| --- | --- |
| `time BETWEEN $$2026-12-07 03:37:05+00$$ AND $$…$$` literals from the pasted `job_data` row; the FQDN suffix in a scalar subquery bounded by the same literals | `h.time BETWEEN j.t0 AND j.end_time` with `j` a `job_data` CTE, under `GROUP BY` / `count` |

Corrected (one job's first host, literal bounds from its `job_data` row):

```bash
A='$$2026-12-07 03:37:05+00$$'
B='$$2026-12-07 04:07:05+00$$'
W="SET statement_timeout = 120000;
WITH x AS (
  SELECT type, dev, event, value, arc FROM host_data
  WHERE host = \$\$c511-031.\$\$ || (
      SELECT substring(host from \$\$\.(.*)\$\$)
      FROM host_data WHERE time BETWEEN $A AND $B LIMIT 1)
    AND time BETWEEN $A AND $B)"
T="$W"'
SELECT type, count(DISTINCT dev) AS devs, count(*) AS n
FROM x GROUP BY 1 ORDER BY 1 LIMIT 80;'
podman-compose -p hpcperfstats exec -T db psql -h localhost \
  -U hpcperfstats -P footer=off -c "$T"
```

## Anti-pattern - correlated subquery on an outer column under `GROUP BY` (hpcperfstats04 2026-12-08)

A per-day census that put `(SELECT count(DISTINCT h) FROM job_data j2, unnest(j2.host_list) h WHERE date_trunc(...j2.end_time) = date_trunc(...j.end_time))` in the select list of a query grouped by `date_trunc($$day$$, end_time)` failed with `ERROR: subquery uses ungrouped column "j.end_time" from outer query`. PostgreSQL does not match the subquery's expression on the outer column to the `GROUP BY` expression. Group each measure in its own subquery, then join on the bucket.

| Do | Don't |
| --- | --- |
| Two grouped subqueries joined `USING (d)` | A correlated subquery in the select list that reads an outer column the query groups by an expression of |

Corrected (jobs, node-hours and distinct hosts per day, tested on the dev DB):

```bash
J='SET statement_timeout = 120000;
SELECT a.d, a.jobs, a.nh, b.hosts FROM (
  SELECT date_trunc($$day$$, end_time) AS d, count(*) AS jobs,
    round(sum(node_hrs)::numeric) AS nh
  FROM job_data
  WHERE end_time > now() - make_interval(days => 30)
  GROUP BY 1) a
LEFT JOIN (
  SELECT date_trunc($$day$$, end_time) AS d,
    count(DISTINCT h) AS hosts
  FROM job_data, unnest(host_list) h
  WHERE end_time > now() - make_interval(days => 30)
  GROUP BY 1) b USING (d)
ORDER BY 1;'
podman-compose -p hpcperfstats exec -T db psql -h localhost \
  -U hpcperfstats -P footer=off -c "$J"
```

## Anti-pattern - correlated `EXISTS` twin probe over a whole-day window (hpcperfstats04 2026-12-18)

A census of one host's rows in a 22 h window, with `count(*) FILTER (WHERE EXISTS (SELECT 1 FROM host_data r WHERE r.host = p.host AND r.time = p.time + interval ...))` per row, hit `canceling statement due to statement timeout` at 120 s: about 12,000 rows per host-hour, each running its own index probe into compressed chunks. Slice by hour and join the two literal-bounded windows instead; one statement per hour, so one slow hour prints its error and the loop goes on.

| Do | Don't |
| --- | --- |
| One statement per host-hour: `host_data p JOIN host_data r ON ... r.time = p.time + interval` with literal bounds on both `p.time` and `r.time` | A correlated `EXISTS` per row over a multi-hour window |
| `${Q//XAX/...}` tokens filled from `date -u -d "<START> UTC + N hour"` in a loop | One statement over the whole window |
| The loop body in a function and the whole loop on the last line (`for i in ...; do r $i; done`) | A multi-line `for` whose lone `done` is the last pasted line: the copy dropped it and the shell sat at `>` with nothing run (hpcperfstats04 2026-12-18) |
| When the paste stops short (the last two lines went missing twice on hpcperfstats04 2026-12-18), re-paste only the missing tail in the same shell: the variables and functions already defined stay set | Typing the missing keyword by hand: `done` after a half-pasted function gave `syntax error near unexpected token 'done'` |

Corrected (per-hour rows and twins 21600 s later, one host; run on the dev DB):

```bash
DB="podman-compose -p hpcperfstats exec -T db"
PS="psql -h localhost -U hpcperfstats -d hpcperfstats -Atq"
H=c101-001.horizon.tacc.utexas.edu
Q='SET statement_timeout = 60000;
SELECT $$XAX$$,
 (SELECT count(*) FROM host_data WHERE host = $$XHX$$
   AND time >= $$XAX$$ AND time < $$XBX$$),
 (SELECT count(*) FROM host_data p JOIN host_data r
   ON r.host = p.host AND r.type = p.type
   AND r.event = p.event
   AND r.dev IS NOT DISTINCT FROM p.dev
   AND r.time = p.time + interval $$21600 seconds$$
  WHERE p.host = $$XHX$$ AND r.host = $$XHX$$
   AND p.time >= $$XAX$$ AND p.time < $$XBX$$
   AND r.time >= $$XCX$$ AND r.time < $$XDX$$)'
t() { date -u -d "2026-12-17 23:00 UTC + $1 hour" '+%F %T+00'; }
r() { q=${Q//XHX/$H}; q=${q//XAX/$(t $1)}
  q=${q//XBX/$(t $(($1+1)))}; q=${q//XCX/$(t $(($1+6)))}
  q=${q//XDX/$(t $(($1+7)))}; $DB $PS -c "$q"; }
for i in $(seq -1 21); do r $i; done
```

## Anti-pattern - multi-line single-quoted SQL variable lost on paste (hpcperfstats01 2026-12-23)

A `Q='SET ...` value spread over six lines, ending `GROUP BY 1, 2 ORDER BY 2, 1;'`, lost every line but the last on two pastes in a row (the operator's terminal kept `H=...` and the closing line only). The lone closing `'` then opened a new string, the shell sat at `>` and nothing ran. A multi-line quoted string turns any lost line into a hang; a per-line fragment turns it into a visible psql syntax error. The same holds for a function body split over two lines.

| Do | Don't |
| --- | --- |
| One complete statement per line: `Q='SET ...;'` then `Q=$Q' SELECT ...'` per SQL fragment, each line closing its own quote | `Q='...` opened on one line and closed several lines later |
| Every shell function on one line (split the work into two short functions rather than continue a body on the next line) | `r() { ...` with its body continued on a second line |

Corrected (hourly -13 / -14 counts for one host; tested as written, with a 2-space indent and with the SQL lines deleted):

```bash
H=c460-220.stampede3.tacc.utexas.edu
Q='SET statement_timeout = 60000;'
Q=$Q' SELECT event, value AS code, count(*) AS n,'
Q=$Q' count(DISTINCT dev) AS devs, min(time), max(time)'
Q=$Q' FROM host_data WHERE host = $$XHX$$'
Q=$Q' AND time >= $$XAX$$ AND time < $$XBX$$'
Q=$Q' AND type = $$host_cpu_hw$$ AND value IN (-13, -14)'
Q=$Q' GROUP BY 1, 2 ORDER BY 2, 1;'
DB="podman-compose -p hpcperfstats exec -T db"
PS="psql -h localhost -U hpcperfstats -Atq"
t() { date -u -d "2026-12-21 22:00 UTC + $1 hour" '+%F %T+00'; }
s() { echo "== $(t $1)"; $DB $PS -c "${2//XBX/$(t $(($1+1)))}"; }
r() { q=${Q//XHX/$H}; q=${q//XAX/$(t $1)}; s "$1" "$q"; }
for i in $(seq 0 18); do r $i; done
```

## Anti-pattern - `timescaledb_information.hypertable_compression_stats` is not a view

Compression sizes are functions, not views: `hypertable_compression_stats('host_data')`, `chunk_compression_stats('host_data')`. Querying `timescaledb_information.hypertable_compression_stats` raises `relation … does not exist` on every fleet host (2026-07-31). The `timescaledb_information` schema exposes `hypertables`, `chunks`, `jobs`, `compression_settings` - not compression byte totals. Function name is valid across catalog 2.17.2-2.28.2 on this fleet (no `*_columnstore_stats` rename required for operator pastes).

| Do | Don't |
| --- | --- |
| `FROM hypertable_compression_stats('host_data')` | `FROM timescaledb_information.hypertable_compression_stats` |
| Fallback: `pg_total_relation_size` on chunk regclasses from `timescaledb_information.chunks` | Invent a view under `timescaledb_information` for compression bytes |

```bash
docker compose -p hpcperfstats -f docker-compose.yaml exec db psql -h localhost -U hpcperfstats -c "SELECT pg_size_pretty(sum(before_compression_total_bytes)) AS before_compression, pg_size_pretty(sum(after_compression_total_bytes)) AS after_compression, round(sum(before_compression_total_bytes)::numeric / NULLIF(sum(after_compression_total_bytes), 0), 1) AS compression_ratio, pg_size_pretty(sum(before_compression_total_bytes) - sum(after_compression_total_bytes)) AS extra_space_needed_to_decompress FROM hypertable_compression_stats('host_data');"
```

## Anti-pattern - inventing `job_data.metrics_complete`

`job_data` has no `metrics_complete` field. Operator ORM `.values("metrics_complete")` raises `FieldError: Cannot resolve keyword 'metrics_complete'` (hpcperfstats03, 2026-07-23). Use `metrics_distinct_time_count` (and related telemetry fields) for metrics readiness.

| Do | Don't |
| --- | --- |
| `job_data.objects.filter(...).values("jid", "metrics_distinct_time_count", …)` | `.values("metrics_complete")` |

## Anti-pattern - inventing `job_data.nnodes`

`job_data` has no `nnodes` field (Slurm accounting name). Operator ORM `.values("nnodes")` raises `FieldError` (hpcperfstats04 2026-08-04). Use `nhosts` (model field) and/or `len(host_list)` / SQL `cardinality(host_list)`; core count is `ncores`.

| Do | Don't |
| --- | --- |
| `.values("jid", "nhosts", "ncores", "host_list", …)` | `.values("nnodes")` |
| `cardinality(host_list) AS nhosts` in `psql` | invent Slurm column names on `job_data` |

## Anti-pattern - inventing Django model `Job`

There is no `Job` class in `hpcperfstats.site.lib.machine.models`. The accounting table model is `job_data`. `from …models import Job` raises `ImportError: cannot import name 'Job'` (hpcperfstats04 2026-08-04). Prefer string `jid` values (`CharField` PK).

| Do | Don't |
| --- | --- |
| `from hpcperfstats.site.lib.machine.models import job_data` | `from …models import Job` |
| `job_data.objects.filter(jid__in=[…]).values("jid", "nhosts", …)` | `Job.objects.…` |

## Anti-pattern - inventing `job_detail_artifact.schema_version` / `fingerprint`

`job_detail_artifact` fields are `artifact_kind`, `artifact_schema`, `artifact_scope`, `input_fingerprint`, payload columns - not `schema_version` or `fingerprint`. Selecting invented names raises `FieldError` (hpcperfstats03, 2026-07-23).

| Do | Don't |
| --- | --- |
| `.values("artifact_kind", "artifact_schema", "artifact_scope", "input_fingerprint")` | `.values("schema_version", "fingerprint")` |

## Anti-pattern - inventing `job_plot_artifact.artifact_kind` / `load_job_plot_artifact`

`job_plot_artifact` uses `plot_kind` + `layout` (not detail's `artifact_kind` / `artifact_scope`). Load helpers: `load_cached_job_plot_entry`. Selecting `artifact_kind` raises `FieldError`; importing `load_job_plot_artifact` raises `ImportError` (hpcperfstats04, 2026-08-05).

| Do | Don't |
| --- | --- |
| `.values("plot_kind", "layout", "artifact_schema", "input_fingerprint")` | `.values("artifact_kind", "artifact_scope", …)` |
| `load_cached_job_plot_entry(jid, kind, layout, fp)` | `load_job_plot_artifact(...)` |

## Anti-pattern - `job_data.host_list` is `text[]`, not a CSV string

`job_data.host_list` is Django `ArrayField` -> Postgres `text[]`. Operator SQL that does `trim(host_list)` / `string_to_array(host_list, ',')` fails with `function pg_catalog.btrim(text[]) does not exist` (hpcperfstats03, 2026-07-23).

| Do | Don't |
| --- | --- |
| `hd.host = ANY (j.host_list)` | `trim(both from j.host_list)` |
| `unnest(j.host_list)` when you need one row per host | `string_to_array(j.host_list, ',')` |

## Corrected - host_data poison / event probe (cheapest first)

Corrected - host_data poison / event probe (cheapest first):

`host_data` is a Timescale hypertable with `(host, time DESC)`. Even one-host + exact `type`/`event` `GROUP BY` over full accounting `start_time`/`end_time` can still hit `canceling statement due to statement timeout` at 120s on long jobs (hpcperfstats03, 2026-07-23, JID 857260, `metrics_distinct_time_count≈2745`). Prefer:

1. Print `job_data` metadata only (instant).

2. Use `COALESCE(telemetry_first_time, start_time)` / `COALESCE(telemetry_last_time, end_time)`.

3. Probe one `(type, event)` with `ORDER BY time DESC LIMIT N` (no full-window aggregate).

4. If poison is already confirmed in `metrics_data`, skip raw `host_data` and use the web cohort instead.

```bash
docker compose -p hpcperfstats -f docker-compose.yaml exec db psql -h localhost -U hpcperfstats -c "
SELECT jid, start_time, end_time, telemetry_first_time, telemetry_last_time,
       host_list[1] AS host0, cardinality(host_list) AS nhosts,
       metrics_distinct_time_count
FROM job_data WHERE jid = 'REPLACE_WITH_JOB_ID';
" -c "
SET statement_timeout = '60s';
WITH j AS (
  SELECT COALESCE(telemetry_first_time, start_time) AS t0,
         COALESCE(telemetry_last_time, end_time) AS t1,
         host_list[1] AS host0
  FROM job_data WHERE jid = 'REPLACE_WITH_JOB_ID'
)
SELECT hd.time, hd.host, hd.type, hd.event, hd.value, hd.arc
FROM host_data hd CROSS JOIN j
WHERE hd.host = j.host0
  AND hd.time >= j.t0 AND hd.time <= j.t1
  AND hd.type = 'nvidia_gpu'
  AND hd.event = 'gpu_io_link_total_bytes'
ORDER BY hd.time DESC
LIMIT 20;
"
```

## Anti-pattern - raw SQL `metrics_data.jid_id` (hpcperfstats04 2026-10-22)

Anti-pattern - raw SQL `metrics_data.jid_id` (hpcperfstats04 2026-10-22): FK column is `metrics_data.jid` (`db_column="jid"`). `SELECT … FROM metrics_data m WHERE m.jid_id = …` -> `column m.jid_id does not exist`. Use `m.jid` in raw SQL/`psql`; ORM filter is `metrics_data.objects.filter(jid=…)` (not inventing a separate `jid_id` column name in SQL).

## Anti-pattern - broad `host_data` discovery with `ILIKE` / multi-host `ANY` / full-window `GROUP BY`

Anti-pattern - broad `host_data` discovery with `ILIKE` / multi-host `ANY` / full-window `GROUP BY`: do not ship Pending `db` blocks that `ILIKE '%gpu%'`, scan all job hosts, or aggregate every sample in a multi-day accounting window; use the cheapest-first pattern above.

## Anti-pattern - assume telemetry+LIMIT always finishes

Anti-pattern - assume telemetry+LIMIT always finishes: even the corrected one-host `ORDER BY time DESC LIMIT 20` probe can still hit `statement timeout` at 60s on large hypertables (hpcperfstats03, 2026-07-23, finding #7). When `metrics_data` already shows poison (e.g. `max_gpu_link_gbps≈2^63/1e9` or `≈2^64/1e9`, `max_packetrate≫1e11`, `detail_gpu_count` NxN, `avg_gpu_mem_bw_gbps` ≫1e5), abandon raw `host_data` for that diagnosis and continue from `metrics_data` / web ORM only.

## Anti-pattern - `EXPLAIN ANALYZE` / JOIN+COALESCE for `host_data.dev = 'j:…'` EXISTS (hpcperfstats04 2026-10-20)

Anti-pattern - `EXPLAIN ANALYZE` / JOIN+COALESCE for `host_data.dev = 'j:…'` EXISTS (hpcperfstats04 2026-10-20): unbounded `EXPLAIN (COSTS)` Append-scans all compressed chunks (bloom ColumnarScan; partial `host_data_dev_j_prefix_idx` unused). `EXPLAIN ANALYZE` of `JOIN job_data` + `COALESCE(telemetry_*, start/end)` hit `canceling statement due to statement timeout`. For Pending db proofs of shared-node EXISTS: use `EXPLAIN (COSTS, BUFFERS)` only (no ANALYZE) with literal `time >= … AND time <= …` from a prior `job_data` row paste - not runtime JOIN/COALESCE under prod `statement_timeout`. Literal bounds plan as Index Only Scan on one chunk (jid 62901, cost ~2835).

## Anti-pattern - Admin Monitor / freshness: 8-day `GROUP BY host, max(time)` (hpcperfstats04)

On large hypertables, `SELECT host, max(time) FROM host_data WHERE time >= now() - interval '8 days' GROUP BY host` costs ~2e7+ and can hang ~10 minutes under a 600s statement timeout. Admin Monitor now uses Valkey `recent_host:*` + LATERAL `ORDER BY time DESC LIMIT 1`, with a 3h `GROUP BY` only when Valkey is empty.

| Do | Don't |
| --- | --- |
| `SELECT time FROM host_data WHERE time > now() - interval '3 hours' ORDER BY time DESC LIMIT 1` | `SELECT max(time) …` over multi-day windows without LIMIT |
| Per-host: LATERAL / index probe for known FQDNs from Valkey DB `/1` | 8-day `GROUP BY host, max(time)` for Admin Monitor |
| 3h `GROUP BY` only as last-resort fallback (<=60s timeout) | Floor statement_timeout at 600000 ms for host freshness |

## Anti-pattern - Admin Monitor telemetry_health: site-wide 12h `GROUP BY type, event` (hpcperfstats04 2026-08-12)

On large hypertables, `SELECT type, event, COUNT(*), BOOL_OR(...) FROM host_data WHERE time >= now() - interval '12 hours' … GROUP BY type, event` plans at cost ~5.79e6 (tens of millions of rows via time-index / seq scan) and hits `canceling statement due to statement timeout`. Admin Monitor `telemetry_health` now samples Valkey `recent_host:*` (cap 16 FQDNs) and runs `WHERE host = ANY(%s::text[])` batches of 8 so Timescale uses host+time indexes (EXPLAIN ~1.88e6 for 8 hosts). Empty Valkey -> soft-fail incomplete payload - no site-wide fallback. UI defaults to actionable findings only (core missing / core all-zero); informational idle IB/GPU/PMC zeros are collapsed. Use Copy monitor handoff report for monitor-focused agent paste (server `monitor_handoff_markdown`). listend may also SET Valkey `monitor_identity:{fqdn}` on `$` schema rotation (`$build` optional until RPM).

| Do | Don't |
| --- | --- |
| Valkey `recent_host:*` -> cap <=16 -> `host = ANY` + 12h `GROUP BY type, event` in batches of 8 | Site-wide 12h `GROUP BY type, event` for Admin Monitor telemetry health |
| Soft-fail when Valkey inventory is empty | Fall back to unscoped type/event aggregate |

## Anti-pattern - `time >= max(range_start)` as a "cheap" bound

Anti-pattern - `time >= max(range_start)` as a "cheap" bound: joining or filtering with `max(range_start)` from `timescaledb_information.chunks` still scans many chunks (cost ~1.5e7 on hpcperfstats04). Prefer `ORDER BY time DESC LIMIT 1` in a short wall-clock window.

## Anti-pattern - no-artifact cohorts without metrics readiness

Anti-pattern - no-artifact cohorts without metrics readiness: listing jobs with empty `job_detail_artifact` ordered only by `-end_time` is dominated by metrics-incomplete rows (`metrics_distinct_time_count` None/0). Filter `metrics_distinct_time_count__gte=N` (site ops used N=100) to measure the metrics-ready missing-detail gap (857260-class).

## Anti-pattern - `host_data` recent-window probe anchored on `now()` (hpcperfstats04 2026-11-05)

Anti-pattern - `host_data` recent-window probe anchored on `now()` (hpcperfstats04 2026-11-05): `… WHERE time > now() - interval '5 minutes'` returned 0 hosts / 0 rows while Valkey listed 981 recent hosts. `host_data` was about 8 min behind real time (`now()` 21:28:55, newest sample 21:20:59), so the window was empty. An empty result there means the window is too short for the ingest lag, not "no data". Corrected: first print the lag with `SELECT now(), (SELECT time FROM host_data WHERE time > now() - interval '7 days' ORDER BY time DESC LIMIT 1)` (99 ms on 04), then anchor windows on that newest sample.

## Anti-pattern - fleet-wide newest-sample probe `ORDER BY time DESC LIMIT 1` (hpcperfstats01 2026-12-08)

The ingest-lag probe above (`SELECT time FROM host_data WHERE time > now() - make_interval(days => 7) ORDER BY time DESC LIMIT 1`, 99 ms on hpcperfstats04) hit `canceling statement due to statement timeout` at 120 s on hpcperfstats01 (F4 fleet MAD census, plan `monitor-opa-cn5000-traffic`), so the whole census aborted before its first per-host query. A fleet-wide probe with no `host` predicate is not reliably cheap on every site. Python's traceback through `exec("\n".join([...]))` shows the outer source line, not the inner one: count the inner list index to find the statement that failed.

| Do | Don't |
| --- | --- |
| Anchor on a few Valkey hosts: `hl.latest_sample_time_by_host(f[:20], since=timezone.now() - timedelta(days=1))` (`host_data_latest`; one index probe per host), then `t1 = max(m.values())` | `ORDER BY time DESC LIMIT 1` over all of `host_data`, with any window |
| Per-batch `try`/`except` with a short `statement_timeout` (30 s) so one slow batch prints instead of aborting the census | One 120 s timeout for the whole census |

Corrected (pipeline; F4 MAD census, every line <= 68 chars, indent-safe because the program is one string per line):

```bash
podman-compose -p hpcperfstats exec -u hpcperfstats pipeline \
  python3 -c 'exec("\n".join([
  "from hpcperfstats.dbload.lib import django_bootstrap as b",
  "b.ensure_django()",
  "import datetime",
  "from django.db import connection",
  "from django.utils import timezone",
  "import hpcperfstats.site.lib.machine.host_data_latest as hl",
  "f = sorted(set(hl.list_recent_host_fqdns_from_valkey()))",
  "d = datetime.timedelta",
  "s = timezone.now() - d(days=1)",
  "m = hl.latest_sample_time_by_host(f[:20], since=s)",
  "t1 = max(m.values())",
  "t0 = t1 - d(minutes=15)",
  "c = connection.cursor()",
  "c.execute(S)",
  "c.execute(P)",
  "r = []",
  "for i in range(0, len(f), 50):",
  "    try:",
  "        c.execute(Q, [f[i:i + 50], t0, t1, T, E])",
  "        r += c.fetchall()",
  "    except Exception as e:",
  "        print(i, type(e).__name__)",
  "print(t0, t1, len(f), len(r))"]), dict(
  S="SET statement_timeout = 30000",
  P="SET max_parallel_workers_per_gather = 0",
  Q=("SELECT host, min(value), max(value) FROM host_data"
     " WHERE host = ANY(%s) AND time >= %s AND time <= %s"
     " AND type = %s AND event = %s GROUP BY host"),
  T="host_opa", E="port_rcv_fecn"))'
```

## Anti-pattern - per-host `GROUP BY host, type, event` with hosts/bounds from a CTE (hpcperfstats04 2026-11-05)

Anti-pattern - per-host `GROUP BY host, type, event` with hosts/bounds from a CTE (hpcperfstats04 2026-11-05): a `psql` probe that picked 8 hosts with a fleet-wide `GROUP BY host` over 5 min and passed the window bounds and host array from `WITH t AS (…), h AS (…)` CTE columns hit `canceling statement due to statement timeout` at 60 s. The same 8-host 1 h aggregate with literal client-side parameters and hosts from Valkey finished in < 0.05 s (1 host 15 min: 214 pairs; 8 hosts 60 min: 649 host-pair rows). Do not pick hosts by scanning `host_data` fleet-wide, and do not feed bounds through CTE/JOIN columns; take hosts from Valkey `recent_host:*` and pass literal bounds. Corrected (pipeline, Django client-side params):

```bash
podman-compose -p hpcperfstats exec -u hpcperfstats pipeline python3 -c '
from hpcperfstats.dbload.lib.django_bootstrap import ensure_django
ensure_django()
import time, datetime
from django.db import connection
from hpcperfstats.site.lib.machine import host_data_latest as hl
f = sorted(set(hl.list_recent_host_fqdns_from_valkey()))
h = f[:: max(1, len(f) // 8)][:8]
print("fqdns", len(f), h)
c = connection.cursor()
c.execute("SET statement_timeout = 120000")
c.execute("SET max_parallel_workers_per_gather = 0")
c.execute("SELECT time FROM host_data"
          " WHERE time > now() - make_interval(days => 7)"
          " ORDER BY time DESC LIMIT 1")
t1 = c.fetchone()[0]
print("latest", t1)
q = ("SELECT count(*), count(DISTINCT (type, event))"
     " FROM (SELECT host, type, event FROM host_data"
     " WHERE host = ANY(%s) AND time >= %s AND time <= %s"
     " GROUP BY host, type, event) x")
td = datetime.timedelta
for hosts, mins in ((h[:1], 15), (h[:1], 60), (h, 15), (h, 60)):
    s = time.monotonic()
    try:
        c.execute(q, [hosts, t1 - td(minutes=mins), t1])
        dt = round(time.monotonic() - s, 1)
        print(len(hosts), mins, c.fetchone(), dt)
    except Exception as e:
        dt = round(time.monotonic() - s, 1)
        print(len(hosts), mins, "ERR", type(e).__name__, dt)
'
```

(Every line <= 68 chars: longer lines lost their middle on paste, see the long-line row under Podman-compose sites.)

`exec -u hpcperfstats … python3 -c '…'` with a single-quoted outer string keeps the inner double quotes intact (no nested `su`/`sh`). Keep the Python free of single quotes: use `make_interval(days => 7)` instead of `interval '7 days'`.

## Postgres checkpointer / high iowait (host + db)

When `postgres: checkpointer` tops `iotop -o` or host `top` shows sustained high iowait, gather both filesystem layout and PG15 checkpoint stats before changing compose GUCs.

## Anti-pattern - assuming PGDATA shares the archive data mount

Anti-pattern - assuming PGDATA shares the archive data mount: production often binds `postgres_data` under `/data/hpcperfstats_db/pg15` while pipeline `archive_dir` / `daily_archive_dir` live under `/data/hpcperfstats_data/site_data`. A full data NVMe does not imply a full PG volume - run `df` on both.

## host - PG vs archive mount use% (paste output)

```bash
df -h /data/hpcperfstats_db/pg15 /data/hpcperfstats_data 2>/dev/null || df -h
```

## db - checkpoint census (PG15; paste output)

PG17+ has `pg_stat_checkpointer`: on PG18 `db` (the default) replace the `pg_stat_bgwriter` query below with `SELECT num_timed, num_requested, buffers_written FROM pg_stat_checkpointer` plus `SELECT maxwritten_clean FROM pg_stat_bgwriter`. On a PG15 site (`include:` lists `docker-compose.pg15-primary.yaml`) use `pg_stat_bgwriter` + `pg_stat_wal` as written:

```bash
podman-compose -p hpcperfstats -f docker-compose.yaml exec db psql -h localhost -U hpcperfstats -d hpcperfstats -c "SHOW wal_compression;" -c "SHOW max_wal_size;" -c "SHOW min_wal_size;" -c "SHOW bgwriter_lru_maxpages;" -c "SHOW bgwriter_lru_multiplier;" -c "SHOW checkpoint_timeout;" -c "SHOW maintenance_io_concurrency;" -c "SELECT checkpoints_timed, checkpoints_req, maxwritten_clean, buffers_checkpoint FROM pg_stat_bgwriter;" -c "SELECT wal_buffers_full FROM pg_stat_wal;"
```

On a PG15 site's copy target `db_pg18` (profile `pg18-migrate`), repeat the PG18 form with `--profile pg18-migrate exec db_pg18`; expect `wal_compression` = `lz4`.

WAL directory size (PG15):

```bash
podman-compose -p hpcperfstats -f docker-compose.yaml exec db psql -h localhost -U hpcperfstats -d hpcperfstats -c "SELECT pg_size_pretty(sum(size)) FROM pg_ls_waldir();"
```

Do not use `pg_ls_waldir()` column alias forms that PG15 rejects; aggregate with `sum(size)` only.
