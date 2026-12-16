# Podman-compose sites

Reference for the `operator-commands` skill: Command shapes that differ on podman-compose: quoting through `exec`, `ps`/`rm`/`up`, volumes, Valkey startup, long lines, good/bad examples. Read this file in full while a plan's `## Operator discovery` is `in progress`. Blocks keep their original command text: before pasting one, re-wrap any line over 68 characters and switch a `docker compose` form to `podman-compose -p hpcperfstats` (the rule `compose-operator-terminal-commands.md` is authoritative).

## Anti-pattern - long web `python3 -c` census (podman-compose)

Long one-liners through web `python3 -c` are truncated by podman-compose (hpcperfstats04 2026-08-11, cut at `int("samples"…`). Prefer a short pipeline one-liner, or a tiny in-container script file - not a multi-hundred-character web `-c`.

## Anti-pattern - fragile nested `manage.py shell -c` pastes

Anti-pattern - fragile nested `manage.py shell -c` pastes: multi-line `python … manage.py shell -c "…"` with nested escaped quotes through podman-compose often mangles trailing queries on paste (hpcperfstats03, 2026-07-23). Prefer a short script file in the container, or one `su hpcperfstats -c 'python3 -c "…"'` with minimal nesting (see Podman-compose sites nested-quoting rows).

## Example - compose DNS / port check from pipeline

Example - compose DNS / port check from pipeline:

```bash
docker compose exec pipeline su hpcperfstats -c 'nc -zv db 5432 && nc -zv valkey 6379'
```

## Bad - host assumes compose DNS; three separate pastes for one service

Bad - host assumes compose DNS; three separate pastes for one service:

```bash
python3 -m pytest hpcperfstats/site/lib/machine/tests/<TEST_FILE>.py -q
cd HPCPerfStats && python hpcperfstats/site/manage.py shell -c "…"
psql -h db -U hpcperfstats -c "SELECT 1"
```

## Good - one paste per service

Good - one paste per service:

```bash
docker compose exec web bash -lc '
python -m pytest hpcperfstats/site/lib/machine/tests/<TEST_FILE>.py -q &&
python hpcperfstats/site/manage.py shell -c "from hpcperfstats.site.lib.machine.models import job_data; print(job_data.objects.count())"
'

docker compose exec db psql -h localhost -U hpcperfstats -c "SELECT COUNT(*) FROM job_data;"
```

## Good - filtered logs + in-container check (after INI paths known)

Good - filtered logs + in-container check (after INI paths known):

```bash
docker compose -p hpcperfstats logs pipeline 2>&1 | \
  grep -E 'startup drain blocked|ingest file path=' | tail -20 && \
docker compose exec pipeline su hpcperfstats -c 'ls -la "${archive_dir:-/hpcperfstats/archive}" 2>/dev/null | tail -5'
```

(Resolve `archive_dir` from INI first - see Resolve paths from INI first above.)

## Podman-compose sites (anti-patterns)

Some production hosts use podman-compose with project name `-p hpcperfstats`. Command shapes differ from Docker Compose v2 plugins.

| Anti-pattern | Why it fails | Corrected pattern |
| --- | --- | --- |
| `docker compose ps pipeline` | podman-compose treats `pipeline` as an unrecognized positional argument | `docker compose -p hpcperfstats ps \| grep pipeline` (or full `ps` table) |
| `docker compose ps -q pipeline` then `podman inspect $(…)` | Same unrecognized `pipeline` positional (hpcperfstats02 2026-09-24 OOM forensics); empty ID / failed inspect | `podman inspect hpcperfstats_pipeline_1 --format '{{.State.OOMKilled}} {{.State.StartedAt}} {{.State.Status}}'` (or resolve name via `podman ps --filter name=pipeline`) |
| Multi-line `su hpcperfstats -c 'tail … \| grep …'` with no matches | Non-zero exit when grep finds nothing; fragile quoting through podman-compose | `docker compose exec pipeline su hpcperfstats -c "sh -lc 'tail -200 /path/to/sync_timedb.log \| grep -E \"pattern1\|pattern2\" \|\| true'"` |
| `docker compose exec pipeline su hpcperfstats -c 'python3 …'` as root | `su: Authentication failure` on hpcperfstats01 (2026-10-05) | `docker compose -p hpcperfstats -f docker-compose.yaml exec -u hpcperfstats pipeline python3 -c "…"` |
| Host `$MAIN_PID` passed to `py-spy` inside `exec` | PID namespaces differ; host PID is invalid in container | Resolve the ingest-pool parent inside the container (selector in the Good block below), `ps -p "$SUP" -o pid,ppid,nlwp,args=`, then `py-spy dump --pid "$SUP"` in the same `su … sh -lc` (no `--nonblocking` on older py-spy) |
| `exec pipeline su hpcperfstats … py-spy dump` of `listend.py [main]` | Permission Denied / elevated-permissions hint on podman (hpcperfstats01 2026-09-01) - non-root cannot ptrace | Dump as container root (no `su`): resolve PID inside `exec pipeline` then `py-spy dump`; never pass `--pid` as a compose `exec` flag (podman-compose eats it) |
| `py-spy dump` of listend / CPython 3.14.7 / 3.14t | Pre-fix images: `Failed to find python version from target process` even as container root (hpcperfstats01 2026-09-04) because pip 0.4.2 cannot see `libpython3.14t`. `--gil` on FT is unsupported | After the SHA-pinned 0.4.2 + PR #860 image: dump as container root (no `su`); never `--gil` on 3.14t; never `2>/dev/null` under stacks. Pre-fix images: do not block classify; use idle-monitor + `/proc/<pid>/task/*/comm` + `pg_stat_activity`. `ps -eo` still cannot see `setthreadtitle` workers |
| Unlabeled `python3 -c` GIL / `sys._is_gil_enabled()` as daemon ABI | PATH `python3` is GIL `/usr/local/bin/python3` (hpcperfstats02 2026-09-13) | `readlink /proc/<sync_timedb pid>/exe`; unlabeled `/opt/python3.14t/bin/python -c` for GIL. Never treat PATH `python3` as ingest interpreter |
| `ps -eo … [thread:listend-db-` as worker census | Thread titles are not process argv; Linux `comm` truncates all `listend.py [thread:…]` to `listend.py [thr` | `ps -T -p <pid>` (no `-e`) or `/proc/<pid>/task/*/comm`; product liveness is `Thread.is_alive()` / idle-monitor `alive_db_threads=` |
| `ps -eT -p PID` for one process's threads | procps `-e` wins over `-p` -> dumps the whole container (hpcperfstats02 2026-09-13) | `ps -T -p <pid>` only; do not treat listend/update_metrics/zstd rows as that PID's ingest tids |
| Nested `awk "/sync_timedb.py/"` through podman-compose | `awk: line 1: runaway string constant "/sync_time …` (hpcperfstats02 2026-09-13) - nested quotes break the outer shell | Prefer `ps -T -p <pid>` / `grep -F` / Python `subprocess` census; never nest `awk "/…/"` inside podman-compose `exec` quoting |
| `awk '… END{for (k in c) …}'` wchan tally through podman-compose | dash `sh: … Syntax error: "(" unexpected` on `END{for (k in c)}` (hpcperfstats04 2026-09-13 frozen-ACK) - awk for-in through podman-compose/`sh -c` is unsafe | Prefer `ps -T -p PID -o wchan:32= \| grep -v "^$" \| sort \| uniq -c \| sort -nr`; never reuse awk for-in tallies in operator paste blocks |
| `pgrep -f sync_timedb \| head -1` for MainThread / py-spy | Matches an ingest/archive pool worker first on multi-process sites | Never use lowest `sync_timedb` PID; use the ingest-pool-parent selector below |
| `pgrep -f 'sync_timedb.py .[m]ain.' \| head -1` as the py-spy target | hpcperfstats03 2026-08-19: lowest `[main]` was leftover multiprocessing.Manager PID 458 (`Thread-1 (accepter)`, PPID 1, nlwp=2). Live ingest supervisors were 208452 (janitor + `day-close_*`) and 1579581 (ingest-only). py-spy of 458 is idle MainThread + accepter only | Select `sync_timedb.py [main]` whose children include `grep -F '[worker:ingest-pool]'`. Skip PPID=1 leftovers with only an accepter thread. Do not py-spy Manager leftovers. Python thread names are executor `archive-janitor_0` / `day-close_N` (not argv `[thread:archive-janitor]`). `supervisorctl` uses `unix:///tmp/supervisor.sock` - do not use it as a liveness probe; use `podman-compose -p hpcperfstats` + process titles. Compose `Archive janitor tick done` count 0 can mean the tick is in progress in discover `isfile`, not a dead janitor |
| `pgrep -f` matching its own `su … -c` / `sh -lc` wrapper | Wrapper is often root-owned non-Python -> `py-spy` Permission Denied | Use a bracket class in the pattern (`.[m]ain.`, `worker:ingest-[p]ool`) so the `pgrep` command line does not match itself; always `ps -p "$SUP" -o args=` before `py-spy` |
| Stale log token `ingest file completed` | Current outcome line is `ingest file path=… outcome=… elapsed_s=… size_bytes=… parse_elapsed_s=… stats_rows=… proc_rows=…` | Grep `ingest file path=` (optional `stats_rows_parsed=`) |
| `podman-compose exec … --pid "$SUP"` as a separate exec | podman-compose eats `--pid` - flag never reaches `py-spy` (`ParseIntError` / `InvalidDigit`) | Single `su hpcperfstats -c "sh -lc 'SUP=\$(pgrep …); py-spy dump --pid \"\$SUP\"'"` in one exec |
| Nested `python3 -c \"…\"` inside `sh -lc` through podman-compose `exec` | Escaped quotes stripped -> `c.read(/path/ini)` SyntaxError | Read INI with a single-quoted outer `su -c 'python3 -c "…"'` block, or `grep`/`awk` keys directly |
| `print(\"label\", cfg.get_…())` labels inside `python3 -c` through podman-compose | Escaped `\"` stripped -> `NameError: name 'archive_dir' is not defined` (hpcperfstats03 2026-08-27 ingest-db-lock-timeout discovery) | Prefer unlabeled sequential `print(cfg.get_…())` (one value per line), or bare `print("label", …)` with single-quoted outer `su -c '…'` and unescaped inner double quotes - never `print(\"label\", …)` through podman-compose |
| Any Python string literal inside `python3 -c` through podman-compose (`if "listend.py" in cmd`, `'update_metrics'`, f-strings, `.endswith(".tar")`, `queued_count("ingest")`) | Quotes stripped -> `SyntaxError` / `if listend.py in cmd` (hpcperfstats02 2026-09-07 too-many-clients; hpcperfstats02 2026-09-08 H20c census `.endswith(".tar")` / `queued_count("ingest")`) | Keep `python3 -c` to unlabeled `print(cfg.get_…())` only (no string literals). Do not pass `.tar` / day tokens as `sys.argv` after `python3 -c` (hpcperfstats04 2026-09-10: tokens became compose args -> `IndexError` on `sys.argv[1]`). Use `os.listdir` + `chr()` suffix, or skip argv. Use `JOB_KIND_*` constants. Run `ps` / `hostname -i` as separate `exec` commands. Chain fallible Python to logs as a second host-side line in the same fence, not `&&` and not a lone `;` after a broken exec |
| `getattr(m, \"PEAK_…\")` / `hasattr(m, \"can_admit…\")` size-aware fingerprint | Quotes stripped -> `NameError: name 'PEAK_CGROUP_PER_RAW_FILE_BYTE' is not defined` (hpcperfstats02 2026-09-25 OOM classify) | Direct attrs only: `print(m.PEAK_CGROUP_PER_RAW_FILE_BYTE)`; `print(m.compute_ingest_inflight_raw_bytes_budget)`; `print(m.can_admit_ingest_raw_bytes)`. Prefer census `budget_mib=` / `ingest_mem_blocked=` as live-gate proof when Python fingerprint fails |
| `for f in memory.current …; do printf \"%s: \" \"$f\"; cat /sys/fs/cgroup/\$f` | Escaped `printf`/`$f` through podman-compose -> paths like `"":""memory.current"` and n/a (hpcperfstats02 2026-09-25) | Unescaped: `for f in memory.current memory.max memory.high memory.peak; do echo $f; cat /sys/fs/cgroup/$f; done` (or plain `cat` lines). Neither rebuild script writes `memory.high`, so expect `memory.high` = `max`. Trust `memory.events` `oom_kill` when current/max/peak print fails |
| `podman exec hpcperfstats_pipeline_1 …` hangs or fails `container creation timeout: internal libpod error`; product logs a subprocess probe as "rejected" (e.g. `GNU stat --printf is required … (rejected /usr/bin/stat)`) | Not pids, fds or disk (hpcperfstats04 2026-11-02: `pids.current` 876/2048, disk 27% util). The pipeline scope's `memory.high` (⅔ of `memory.max`, written by the old `rebuild_pipeline.sh`) was below `memory.current`, so every new process in the cgroup sat in kernel reclaim (a test shell moved into the cgroup spent 60 s sys time starting `stat`; outside it took 5 ms). Exec still hangs, so diagnose from the host | Host-only, read-only: `CPID=$(podman inspect hpcperfstats_pipeline_1 --format '{{.State.Pid}}'); SCOPE=$(dirname /sys/fs/cgroup$(awk -F: '$1=="0"{print $3}' /proc/$CPID/cgroup)); cat $SCOPE/memory.high $SCOPE/memory.current; grep -E '^(high\|max) ' $SCOPE/memory.events`. A `high` count that keeps rising and current > high confirms it. Clear with `echo max > $SCOPE/memory.high` (operator write). Host has no `strace`, `bc` or `/usr/bin/time`: time with bash `time ( … )` |
| remaining_raw / closed_raw / has_closed_raw for every daily tar before `print(name)` | ~60 min at 99% CPU after queues printed on ~38 giant days (hpcperfstats04 2026-09-10). Ctrl-C the diagnostic `python3 -c` only - not `sync_timedb` | Print name/size/mtime/zst/phase/manifest counts first; remaining_raw only for a shortlist |
| `sys.argv` after `python3 -c` through podman-compose `exec` (`.tar` / day tokens) | Tokens became compose args -> `IndexError` on `sys.argv[1]`, then `bash: syntax error near unexpected token ';'` (hpcperfstats04 2026-09-10) | No argv; `os.listdir` + `chr()` suffix; logs as a second host-side line in the same `#### pipeline` fence |
| Nested multi-layer quoting for census (`sh -lc` + `python3 -c` + f-strings / mixed `'`/`"`) | podman-compose: `unexpected EOF while looking for matching '"'` (hpcperfstats03 2026-07-22 janitor stall census) | Prefer one `su hpcperfstats -c 'python3 -c "…"'` with a single Python string; avoid nested `sh -lc` around that python one-liner; or split INI path resolve then a second simple find block |
| Nested `sh -lc` wrapping a deploy fingerprint `python3 -c` (die-zombies / Branch R) | Same EOF quoting failure on hpcperfstats01 2026-07-25 | Split into two `podman exec` blocks: (1) `su hpcperfstats -c 'python3 -c "…"'` for `inspect.getsource` fingerprint - no outer `sh -lc`; (2) separate `su hpcperfstats -c 'sh -lc "…ps…"'` for PID/PPID zombie census |
| Treat an RC-JT `reap_zombie_children_of_self` source fingerprint as proof idle hygiene is scheduled | Fingerprint True only proves symbols exist on disk - overnight dual-site 2026-07-26 had RC-JT True + multi-hour `STAT=Z` with hygiene log count 0 (Branch Z-H2 starvation) | Always pair fingerprint with full-buffer hygiene signature counts (`Zombie child reap` / `unreaped zombie children` / `idle_day_close_poll` / `archive_finalize_*`); count 0 + hour-scale zombies ⇒ starved/silent hygiene, not "undeployed only" |
| `… \| grep -E '…' \| tail -N && next_cmd` for hygiene / exit forensics | When grep finds 0 matches, `grep` exits 1 -> `&&` short-circuits and hides the next census/count; operators paste a truncated failure instead of `count 0` | Use `grep -cE '…' \|\| true` (or `;`) for counts; run census/`ps` in a separate block - never chain "grep\|tail && census" when empty is a valid finding |
| Tail-only hygiene greps (`tail -200 LOG \| grep …`) for overnight silence | Hygiene may be absent for hours; a short tail cannot prove count 0 over the incident window | Full `docker compose logs pipeline 2>&1 \| grep -cE '…'` (no `--tail` before grep); optional `\| tail` after grep for samples only |
| `docker compose exec pipeline python3 - <<'PY'` (heredoc through exec) | podman-compose passes stdin to interactive Python REPL (`>>>`) - script echoed line-by-line, hangs at `...`; not a pipeline hang | Forbidden. Use `su hpcperfstats -c 'python3 -c "…"'` one-liner (single-quoted outer shell) for pipeline introspection |
| `docker compose logs pipeline --tail=N` (any N) | Empty or stale grep on long-running pipeline - stall lines are often outside the tail window (podman-compose retains full stdout buffer) | `docker compose logs pipeline 2>&1` without `--tail`, then `grep -E '…'`; optional `\| tail -40` after grep |
| `docker compose … exec valkey` with a missing compose file or wrong cwd | Compose cannot load `docker-compose.yaml` (or volume binds fail) | From the checkout: ensure operator compose exists (`cp docker-compose.yaml.example docker-compose.yaml`), then `podman-compose -p hpcperfstats exec valkey …` (test overlay is workflow-only) |
| Empty/null top-level volume stubs in `docker-compose.yaml` (`hpcperfstatsdata:` with no body) merged with settings dicts | podman-compose `rec_merge`: `ValueError: can't merge value of [hpcperfstatsdata] of type NoneType and dict` on `up`/`down` (hpcperfstats04 2026-08-29) | Define named volumes only in `docker-compose.yaml` (dicts with `driver` / `driver_opts`). Base compose mounts by name; do not reintroduce bare volume stubs in base. `valkey_runtime` is the exception: a named volume in base compose (Unix socket dir), not a settings bind |
| `depends_on` `condition:` for valkey (`service_healthy` or `service_started`) on web/pipeline | podman-compose creates `hpcperfstats_valkey_1` then waits forever; the cache server never starts; `logs valkey` is empty (2026-09-06). `service_started` still hangs | Do not list Valkey under web/pipeline `depends_on`. Keep the Valkey healthcheck for `ps`. Startup wait remaps hostname `valkey` to the Unix socket in `valkeywait.py`. If already stuck: interrupt `up`, then `podman start hpcperfstats_valkey_1` |
| `git checkout -- service-conf/valkey_entrypoint.sh` (or no whitelist) | Path is `services-conf/`. Root `*.sh` ignored the script, so Git never shipped it; Podman created a directory at the bind path and the cache server exited 0 in <1ms (hpcperfstats04 2026-09-06) | Keep `!services-conf/valkey_entrypoint.sh` in `.gitignore`. On a host that already has the directory: `rmdir` it, write the script file, `podman rm -f hpcperfstats_valkey_1`, then `up -d valkey` |
| `redis-server` as the valkey container command | Runs as root: the image `docker-entrypoint.sh` drops privileges only when the command is `valkey-server` (the `redis-*` names are symlinks it does not match) | Always `valkey-server …` in compose `command:` |
| Async DAY_CLOSE manifest: `entries[:15]` | `entries` is a dict keyed by tar path, not a list -> KeyError | `sorted(data.get('entries', {}).items())[:15]` or filter by on-disk `.tar` days |
| `find … \| wc -l` under nested `sh -lc` / podman quoting | False zero - pipeline/quoting can drop find stdout; `wc -l` reports 0 while find never ran | Prefer `find … -printf '.' \| wc -c` (one byte per match) inside `bash -lc` |
| `/usr/bin/time find …` inside pipeline image | `/usr/bin/time: No such file or directory` - find never runs; printed counts are fake | Use bash builtin: `TIMEFORMAT='elapsed_sec=%R'; { time find …; } 2>&1` |
| Treat `find: …fnctl.lock: No such file or directory` as fatal | Concurrent ingest unlinks lock sidecars mid-walk; find exit 1 with usable stdout is expected | Count/parse stdout records; treat fnctl.lock ENOENT stderr as non-fatal noise |
| Treat `ls *.fnctl.lock` / sidecar presence as held flock | Sidecar may be an uncontended orphan (read-lock leave-behind); `fuser` is often absent in the pipeline image (`which fuser` -> None) | Authoritative probe: in-container `try_file_write_lock` on the daily `.tar` (or `lsof` on the sidecar fd). `OK_uncontended` + unlock removing the sidecar ⇒ orphan, not `write_lock_contended` |
| `try_file_write_lock(path, timeout_seconds=0)` or `.release()` / treat as plain lock object | `TypeError: unexpected keyword argument 'timeout_seconds'` - `try_file_write_lock` is a `@contextmanager` with no kwargs; contended -> `TimeoutError` inside `with` | `with try_file_write_lock(tar): pass` (or print OK); `except TimeoutError: …`. Blocking waits use `file_write_lock(path, timeout_seconds=…)` instead |
| `docker compose … up -d web` after a crash-loop | podman-compose may fail with name already in use / exit 125 when `hpcperfstats_web_1` still exists | Prefer `podman start hpcperfstats_web_1` (or `podman rm -f hpcperfstats_web_1` then `up -d web`). SPA shell missing after Vite->Next upgrade is auto-healed by `django_startup` / `spa_static_root_heal` once `web` actually starts with a Next package image |
| `podman rm -f hpcperfstats_proxy_1 hpcperfstats_web_1` (dependent and its dependency in one call) | podman checks web's dependents before the proxy removal in the same call has finished: `container ... has dependent containers which must be removed before it: <proxy id>`; proxy goes, web stays, and the next `up` builds the new proxy against the old web again (hpcperfstats02 2026-12-14) | One `podman rm` per container, dependents first: pipeline, then proxy, then web, each on its own line |
| `docker compose rm -sf pipeline web` (rebuild_pipeline podman path) | podman-compose: `invalid choice: 'rm'` / exit 2 - no Compose `rm` subcommand (hpcperfstats rebuild 2026-08-21) | Use `podman rm -f hpcperfstats_pipeline_1 hpcperfstats_web_1` (or IDs from `compose ps -q`); scripts use `compose_podman_rm_service_containers` in `scripts/lib/compose_frontend_helpers.sh` |
| Nested `podman-compose -p hpcperfstats …` inside an already-running `podman-compose -p hpcperfstats exec …` shell | Pipeline/web images do not carry the host runtime CLI, so the nested command fails with command not found / exit 127 (hpcperfstats04 2026-08-04). Host compose cannot be re-entered from inside the container | Keep one host-side `podman-compose -p hpcperfstats exec` per paste. Chain only in-container commands (`python3`, `ls`, `grep`). For host logs use host `podman-compose -p hpcperfstats logs …` (not nested inside `exec`) |
| Long web `python3 -c` census (f-strings, nested quotes, 20+ statements) | podman-compose truncates the `-c` payload (hpcperfstats04 2026-08-11, cut at `int("samples"…)`) | Short pipeline `su hpcperfstats -c 'python3 -c "…"'` one-liner, or a tiny script file in the container |
| Mix listend `hardlink` + update_metrics tokens then `tail -80` | Hardlink flood drowns `Date Range` / `candidate_jids` (hpcperfstats04 2026-08-11) | Metrics-only `grep -E 'Date Range\|candidate_jids\|window_rollover\|empty_pass'` on the full log buffer, `tail` after grep |
| `exec rabbitmq sh -lc 'rabbitmqctl …'` | Login `PATH` omits RabbitMQ sbin -> `rabbitmqctl: not found` (hpcperfstats04 2026-08-11) | `exec rabbitmq rabbitmqctl list_queues name messages consumers` (no wrapping shell) |
| `rabbitmqctl list_alarms` (+ `&&` chain) | Not found exit 64 on RabbitMQ 4.3.4; short-circuits later probes (hpcperfstats01 2026-08-25) | Read `Alarms` from `rabbitmqctl status`; chain follow-ups with `;` |
| `exec pipeline supervisorctl stop listend` (or `status` / `start` against `unix:///var/run/supervisor.sock`) | `unix:///var/run/supervisor.sock no such file` (hpcperfstats01 2026-09-17 RabbitMQ OOM stabilize). Socket is `unix:///tmp/supervisor.sock`. Program is `hpcperfstats-rabbitmq-listener`, not `listend` | Do not use supervisorctl as a liveness probe. Census with `ps -eo … \| grep listend`. Graceful stop is `supervisorctl -c /home/hpcperfstats/services-conf/supervisord.conf shutdown`. Prefer `list_queues` consumers column first |
| Host mega-block chaining `su -c 'python3 -c … && sh -lc … && python …'` then host `docker compose logs` in one nested paste | Host shell stops at a `>` continuation prompt (nested quotes / unfinished `'`/`"`); census, fingerprint, and logs never run (hpcperfstats04 2026-08-12 update_metrics zombie discovery) | Four separate host-side blocks: (1) config getters `su -c 'python3 -c "…"'`; (2) in-container PPID/`ps` census `su -c 'sh -lc "…"'`; (3) source fingerprint `su -c 'python3 -c "…"'` (no outer `sh -lc`); (4) host `docker compose logs pipeline 2>&1 \| grep -cE '…' \|\| true`. Never nest host logs inside `exec`, and never wrap fingerprint Python in `sh -lc` |
| Escaped-grep mega-block (`grep -E \"a\|b(c)\"` inside double-quoted host `bash -lc` / nested `\"`) | `syntax error near '('` or empty paste (hpcperfstats03 2026-08-21 skip-only append thrash census) | Tee full pipeline logs once (`… logs pipeline 2>&1 \| tee /tmp/pipeline-full.log`), then separate host lines: `grep -cE 'pattern' /tmp/pipeline-full.log \|\| true` and `grep -E '…' … \| tail -80` - no nested escaped-quote mega-block |
| Nested `sh -lc` + `awk "/[s]ync_timedb.py \\[main\\]/"` + `for … done` census | **`syntax error near unexpected token \`done'`** through podman-compose (hpcperfstats03 2026-08-26 post-boot silence) — bracket/`done` quoting breaks the outer shell | **One** `su hpcperfstats -c 'python3 -c "..."'` that runs `ps` via `subprocess`, selects ingest/populate-pool parents, and calls `py-spy dump` (same shape as the Good ingest-pool-parent block). No nested `sh -lc` / `awk` / `for done` |
| `grep -o "day_skip.: *{.kind.: *…"` (or any grep that assumes JSON field insertion order) on sync_timedb sidecars | Empty histogram (hpcperfstats01 2026-10-25 members census): `save_persistence_document` defaults to `compact=True` -> `json.dump(…, separators=(",", ":"), sort_keys=True)`, so keys are alphabetical with no spaces (`"day_skip":{"detail":…,"kind":…}`; dead-letter entries `attempt, identity, kind, reason, recorded_at`) | Match the whole object, e.g. `grep -ho "day_skip.:{[^}]*}" "$A"/.sync_timedb_archive_members/*.json \| cut -c1-240 \| sort \| uniq -c`, or anchor on alphabetical neighbours (`identity.:.[^,]*,.kind.:.ingest.,.reason.:.X`). Never assume code insertion order for sidecar JSON |
| Bucketing queue dead-letter ingest identities with `grep -o "/[0-9]\{9,\}[\|]"` (assuming `path\|size\|mtime`) | Empty ingest-by-day buckets on hpcperfstats01/02 (2026-10-25) while append buckets worked: `ingest_identity()` returns the bare normalized path (`sync_timedb_job_store.py`), the same as append | Anchor on the alphabetical neighbour instead: `grep -o "/[0-9]\{9,\}.,.kind.:.ingest.,.reason.:.[A-Za-z_]*" "$DL" \| sed "s/^.\([0-9]*\).*reason.:.\(.*\)$/\1 \2/" \| while read e r; do echo "$(date -d @$e +%F) $r"; done \| sort \| uniq -c` |
| Very long single-line `sh -c '…'` census (1300+ chars) copied from chat or a plan into a terminal | The copy path hard-wrapped the line mid-token: `date` became `da` / `te` -> `sh: 1: da: not found` (hpcperfstats02 + hpcperfstats04 2026-10-25 dead-letter `recorded_at` section) | Put each `echo == section` statement on its own physical line inside the single-quoted `sh -c` script (newlines are legal inside `'…'`), keeping every line short (< ~200 chars). Never rely on one giant line surviving copy/paste. Multi-line `python3 -c '…'` too (hpcperfstats04 2026-11-05): every line longer than ~80 chars lost its middle on paste (`make_interval(days => 2) ORDER BY time` -> `make_inme DESC`; `round(time.monotonic() - s0, 1))` cut off) -> `SyntaxError` at the first damaged line. Keep every line of a pasted script <= 68 chars: split SQL into adjacent string literals in parentheses, alias long imports (`import … as hl`), name intermediates instead of nesting calls |
| Host-side `grep daily_archive_dir /home/hpcperfstats/hpcperfstats.ini` | The INI exists only inside the container (`HPCPERFSTATS_INI`) -> `No such file`, empty `DAILY`, every later path empty (hpcperfstats01 2026-11-01 append-throughput) | `podman exec hpcperfstats_pipeline_1 python3 -c "import hpcperfstats.dbload.lib.conf_parser as c; print(c.get_daily_archive_dir_path())"` (unlabeled print), captured into a host var |
| Container->host path via `podman inspect` mounts with `s=$1 substr(p,length($2)+1)` | Mount destination is `/hpcperfstats/` (trailing slash) -> host path glued as `…/_dataarchive` (hpcperfstats01 2026-11-01); `df`/`ls`/`findmnt` then hit a nonexistent path | Strip trailing slashes from both source and destination and match on `d` or `d"/"` prefix (see Good - container path to host path below) |
| `iostat -xm` / `cat /proc/pressure/io` for device busy on the host | `iostat` (sysstat) not installed and PSI disabled on the EL9 kernel -> no output (hpcperfstats01 2026-11-01) | Two `/proc/diskstats` samples 10 s apart; per-device read/write MB/s and `io_ticks` util% (see Good - device busy from `/proc/diskstats` below) |
| `A=$(podman-compose -p hpcperfstats exec pipeline python3 -c "...get_archive_dir_path()...")`, then host `awk`/`ls` on `"$A/..."` | podman-compose `exec` allocates a terminal, so the captured value ends in a carriage return (`'/hpcperfstats/archive'$'\r'`); every later path is wrong and the awk profile printed nothing (hpcperfstats02 2026-12-15 replay-segment profile) | Do the whole job in one in-container `python3 -c` that calls the getter itself (see Good - sample-time profile of one raw file below). When a host variable is unavoidable, capture with plain `podman exec hpcperfstats_pipeline_1 ...` (no `-t`, no CR) or pipe through `tr -d '\r'` |
| Operator classify / day-resolve paste with `SAMPLE_PATH` / `REPLACE_WITH_PATH` / `REPLACE_WITH` literals | Commands fail or classify nonsense; empty-ingest root-cause hunt stalls (hpcperfstats03 2026-08-26 ingest-empty-append-flood) | Resolve a real path first (`LLEN`/`LRANGE` append LIST, or `find` under INI `archive_dir`); bake that absolute path into the `python3 -c` classify / day-resolve one-liner - never leave placeholders |

## Good - podman service check + filtered log tail (paths from INI first)

Good - podman service check + filtered log tail (paths from INI first):

```bash
docker compose -p hpcperfstats -f docker-compose.yaml ps | grep pipeline

docker compose -p hpcperfstats -f docker-compose.yaml exec pipeline \
  su hpcperfstats -c "sh -lc 'LOG=\${HPCPERFSTATS_SYNC_TIMEDB_LOG:-/home/hpcperfstats/log/sync_timedb.log}; tail -200 \"\$LOG\" | grep -E \"populate_prewarm|chunk prewarm|ingest may begin|populate stalled\" || true'"
```

## Good - sample-time profile of one raw file

Prints the sample count, first and last sample time, earliest and latest sample time, the number of backward jumps over 300 s, then samples per Chicago day. Plain `podman exec` passes argv unchanged, so Python string literals survive (podman-compose strips them, row above). Change only the host directory and file name literals. Tested as written and with a 2-space indent (2026-12-15).

```bash
P='import os,datetime as d,collections as k'
P=$P';import hpcperfstats.dbload.lib.conf_parser as c'
P=$P';f=os.path.join(c.get_archive_dir_path(),'
P=$P'"c303-013.ls6.tacc.utexas.edu","1794890842")'
P=$P';R=(l.split() for l in open(f,errors="replace"))'
P=$P';T=[int(float(x[0])) for x in R'
P=$P' if len(x)>=3 and x[0][:1].isdigit()]'
P=$P';B=sum(T[i]<T[i-1]-300 for i in range(1,len(T)))'
P=$P';g=d.datetime.fromtimestamp'
P=$P';print(len(T),g(T[0]),g(T[-1]),g(min(T)),g(max(T)),B)'
P=$P';D=k.Counter(str(g(t).date()) for t in T)'
P=$P';[print(*x) for x in sorted(D.items())]'
podman exec -e TZ=America/Chicago hpcperfstats_pipeline_1 \
  python3 -c "$P"
```

## Anti-pattern - host `cd` before Compose

Anti-pattern - host `cd` before Compose:

```bash
cd HPCPerfStats

docker compose exec pipeline …
```

Operators already know their compose checkout; leading `cd` adds noise and breaks copy/paste when cwd differs.
