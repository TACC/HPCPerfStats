# Pipeline processes and introspection tools

Reference for the `operator-commands` skill: In-image tools (`py-spy`, `gdb`, `lsof`, `ps`, `strace`, `nc`), process/thread census, thread titles and `comm`, py-spy on 3.14t. Read this file in full while a plan's `## Operator discovery` is `in progress`. Blocks keep their original command text: before pasting one, re-wrap any line over 68 characters and switch a `docker compose` form to `podman-compose -p hpcperfstats` (the rule `compose-operator-terminal-commands.md` is authoritative).

## Metrics thread titles contain brackets

`ps` / thread titles like `update_metrics.py [thread:metrics-pool]` contain `[`. Passing that string to BRE `grep -c '…[thread:metrics-pool]…'` opens a character class and can fail. Use `grep -F` / `fgrep`, or escape brackets.

| Do | Don't |
| --- | --- |
| `ps -eT -o pid,tid,args \| grep -F '[thread:metrics-pool]' \| grep -v grep` | `grep -c '[thread:metrics-pool]'` (BRE) |
| `grep -Fc '[thread:metrics-pool]'` | Unescaped `[` in basic `grep` patterns |

## Container introspection tools (pipeline / web image)

The `hpcperfstats-base` image ( `pipeline`, `web`, and siblings built from `services-conf/pipeline_web.Dockerfile`) ships these read-only diagnostic tools. Prefer them over asking the operator to install packages on the host.

| Tool | Package / install | Typical use |
| --- | --- | --- |
| `py-spy` | SHA-pinned cargo binary in `python-build` (0.4.2 + [PR #860](https://github.com/benfred/py-spy/pull/860) until official >0.4.2 advertises `libpython3.14t`); copied with GIL `/opt/python3.14` | Sample Python stacks for `sync_timedb`, gunicorn, or pool workers without stopping the process (`py-spy top --pid …`, `py-spy dump --pid …`). Attach works on GIL 3.14 and pipeline 3.14t. Never `--gil` on FT. Dump as container root on podman. Prefer `/proc/<pid>/task/*/comm` or `ps -T -p <pid>` for `setthreadtitle` names (15-char `comm`) |
| `gdb` | `apt` (`gdb`) | Attach to a stuck worker when stacks are insufficient (short, targeted sessions; paste backtrace only) |
| `lsof` | `apt` (`lsof`) | Open files / sockets for a PID (`lsof -p <pid>`) - archive dirs, log fds, stale locks |
| `ps`, `top`, `pgrep` | `apt` (`procps`) | Process tree, RSS/CPU, worker PIDs (`ps auxf`, `top -b -n1`) |
| `strace` | `apt` (`strace`) | Syscall trace for hang diagnosis - short captures only (`strace -p <pid> -f -tt -e trace=…` for 10-30 s, not unbounded) |
| `nc` | `apt` (`netcat-openbsd`) | TCP reachability (`nc -zv db 5432`, `nc -zv valkey 6379`) from inside the compose network |

## Anti-pattern - treat sole `[worker:populate-pool]` under supervisord as a dead orphan (hpcperfstats02 2026-09-13)

Anti-pattern - treat sole `[worker:populate-pool]` under supervisord as a dead orphan (hpcperfstats02 2026-09-13): when populate threads called `setproctitle`, live main argv became `[worker:populate-pool]` (PPID=supervisord, large `nlwp`, GiB RSS) while census `ingest=` was thread-pool occupancy and logs still showed ingest/reconstruct coordinators. Corrected: after the title fix, expect process `[main]` and thread `populate-pool`. Pre-fix images: sole populate title + large `nlwp` is retitled main, not a kill target. Absence of `[worker:ingest-pool]` processes is expected (in-process ThreadPool). Do not `pgrep -f worker:ingest` inside a script that greps the same string.

## Anti-pattern - process-level `ps -eo` for `setthreadtitle` workers (hpcperfstats01 2026-09-04)

Anti-pattern - process-level `ps -eo` for `setthreadtitle` workers (hpcperfstats01 2026-09-04): `ps -eo pid,nlwp,rss,etime,cmd` matching `[thread:listend-db-` counts processes, not threads. `setthreadtitle` / `set_daemon_thread_title` does not change process argv, so titled `listend-db-N` / `archive-N` / `idle-monitor` threads are invisible. Use `/proc/<pid>/task/*/comm` or `ps -T -p <pid>` (thread view; no `-e`). Product liveness must use `Thread.is_alive()`, not `ps` argv.

## Anti-pattern - `ps -eT -p PID` for a single-PID thread dump (hpcperfstats02 2026-09-13)

Anti-pattern - `ps -eT -p PID` for a single-PID thread dump (hpcperfstats02 2026-09-13): on this procps, `-e` (all processes) wins over `-p`, so `ps -eT -p 67` dumps the entire container (listend, update_metrics, zstd, ...). Operators then misread foreign TIDs as sync_timedb ingest. Corrected: `ps -T -p <pid>` (no `-e`). Filter COMMAND for `sync_timedb.py` when needed.

Anti-pattern - `REPLACE_WITH_*` / manual PID placeholders in live paste (hpcperfstats02 2026-09-13): operators paste the literal token -> `ps` "process ID list syntax error" / `/proc/REPLACE_…`. Corrected: resolve `SUP` inside the container from `ps` lines that contain `sync_timedb.py [main]` (no placeholders).

## Anti-pattern - `pgrep -f worker:ingest-…` inside a script that also greps that string (hpcperfstats02 2026-09-13)

Anti-pattern - `pgrep -f worker:ingest-…` inside a script that also greps that string (hpcperfstats02 2026-09-13): `pgrep` matched the diagnostic `sh` cmdline -> fake `SAMPLE_WORKER`, `SUP=0`, `ps` "process ID out of range". Corrected: do not use `pgrep` for this census. Use `exec pipeline sh -c '…'` with host single quotes (no `su`, no `\$`), `grep '[s]ync_timedb'` / `grep '[w]orker:ingest-pool'`, and `SUP` from the `[main]` `ps` line.

## Anti-pattern - `su … "sh -lc '…\$…'"` for sync_timedb ps census (hpcperfstats02 2026-09-13)

Anti-pattern - `su … "sh -lc '…\$…'"` for sync_timedb ps census (hpcperfstats02 2026-09-13): nested `\$` through podman-compose is fragile. Corrected: `docker compose … exec pipeline sh -c '…'` (container root is fine for read-only `ps`).

## Anti-pattern - `python3 -c` ingest-supervisor census through podman-compose (hpcperfstats02 2026-09-13)

Anti-pattern - `python3 -c` ingest-supervisor census through podman-compose (hpcperfstats02 2026-09-13): string-literal title matching often prints nothing. Corrected: shell `ps` + self-excluding `grep '[s]ync_timedb'` only.

## Anti-pattern - assume `py-spy` is on PATH (hpcperfstats02 2026-09-13)

Anti-pattern - assume `py-spy` is on PATH (hpcperfstats02 2026-09-13): `sh: py-spy: not found` on this pipeline image. Corrected: classify with `ps`/`wchan`/`pcpu` first; treat `py-spy` as optional only when `command -v py-spy` succeeds.

## Anti-pattern - treat bake `Failed to copy Py_Version` Permission denied as missing 3.14t support (hpcperfstats01 2026-09-14)

Anti-pattern - treat bake `Failed to copy Py_Version` Permission denied as missing 3.14t support (hpcperfstats01 2026-09-14): podman/buildah `RUN` seccomp blocks `process_vm_readv`, so dump can find `Py_Version` then fail `Failed to copy Py_Version symbol` / Permission denied. That is not `Failed to find python version` and not proof the cargo pin is absent. Corrected: pin proof is `sha256sum -c` of the cargo tarball; bake dump skip `PYSPY_BUILD_PTRACE_UNAVAILABLE` is expected under buildah seccomp. Dump as container root after `up` (runtime ptrace). Never `2>/dev/null` under stacks.

## Anti-pattern - bake `grep -aF libpython3.14t` on stripped `/opt/python3.14/bin/py-spy` (hpcperfstats01 2026-09-14)

Anti-pattern - bake `grep -aF libpython3.14t` on stripped `/opt/python3.14/bin/py-spy` (hpcperfstats01 2026-09-14): python-build prune `strip --strip-unneeded` runs before dump smoke. Exact `grep -aF` of that token on the stripped cargo binary can exit 1 with no dump output (STEP 27 silent fail). That is not missing PR #860. Corrected: do not fail-closed on binary `grep`; prove the pin with tarball `sha256sum`; prove attach after `up` as container root.

## Anti-pattern - block classify on `py-spy` against free-threaded 3.14t (hpcperfstats01/02 2026-09-14)

Anti-pattern - block classify on `py-spy` against free-threaded 3.14t (hpcperfstats01/02 2026-09-14): on pre-fix images (unpinned pip 0.4.2), `py-spy dump` / `top` against `/opt/python3.14t/bin/python` fails `Failed to find python version from target process`. That is not undeployed code or a dead daemon. After the SHA-pinned 0.4.2 + PR #860 image, dump as container root should print Python frames on 3.14t; do not pass `--gil`. Prefer `/proc/<pid>/task/*/comm` / `ps -T -p <pid>` for thread titles. Corrected: require `readlink /proc/<pid>/exe`; classify ACK-moving worker-futex with `ps`/`wchan` + `futex_comm` tally (below); never silence `py-spy` stderr (`2>/dev/null`) under a stacks label - keep the failure visible. Pre-fix images: continue classify without blocking on py-spy.

## Anti-pattern - process-level wchan alone for ACK-moving futex (hpcperfstats01/02 2026-09-14)

Anti-pattern - process-level wchan alone for ACK-moving futex (hpcperfstats01/02 2026-09-14): a single `wchan=futex_do_wait` count mixes ingest workers, jemalloc helpers, and discover. Corrected: after the Good census block, tally futex by truncated `comm` (exclude jemalloc when measuring the &lt;50% non-jemalloc gate):

```bash
docker compose -p hpcperfstats -f docker-compose.yaml exec pipeline sh -c '
SUP=$(ps -eo pid=,args= | grep "[s]ync_timedb.py \[main\]" | grep -v "\[worker:" | awk "{print \$1; exit}")
echo SUP=$SUP NLWP=$(ps -p "$SUP" -o nlwp=) CPU=$(ps -p "$SUP" -o pcpu=)
echo === wchan ===
ps -T -p "$SUP" -o wchan:32= | sort | uniq -c | sort -nr | head -10
echo === futex_comm_tally ===
ps -T -p "$SUP" -o wchan:32=,comm= | awk "\$1 ~ /futex/ {print \$2}" | sort | uniq -c | sort -nr
'
```

## Good - sync_timedb process/thread census (hpcperfstats02 2026-09-13)

Good - sync_timedb process/thread census (hpcperfstats02 2026-09-13):

```bash
docker compose -p hpcperfstats -f docker-compose.yaml exec pipeline sh -c '
echo === sync_timedb processes ===
ps -eo pid,ppid,pcpu,rss,nlwp,stat,wchan:32,args | grep "[s]ync_timedb" || true
echo === SUP from main ===
SUP=$(ps -eo pid=,args= | grep "[s]ync_timedb.py \[main\]" | grep -v "\[worker:" | awk "{print \$1; exit}")
echo SUP=$SUP
if [ -n "$SUP" ] && [ "$SUP" -gt 1 ]; then
  echo === supervisor ===
  ps -p "$SUP" -o pid,ppid,nlwp,pcpu,rss,stat,wchan:32,args=
  readlink /proc/"$SUP"/exe || true
  echo === supervisor threads ===
  ps -T -p "$SUP" -o pid,spid,pcpu,stat,wchan:32,comm=
fi
echo === ingest-pool workers ===
ps -eo pid,ppid,pcpu,rss,stat,wchan:32,args | grep "[w]orker:ingest-pool" | sort -k3 -nr || true
echo === ingest-pool wchan tally ===
ps -eo wchan:32,args | grep "[w]orker:ingest-pool" | awk "{print \$1}" | sort | uniq -c | sort -nr || true
echo === populate-pool ===
ps -eo pid,ppid,pcpu,rss,stat,wchan:32,args | grep "[w]orker:populate-pool" || true
'
```

## Anti-pattern - treating Linux `comm` as a unique thread name (hpcperfstats01 2026-09-04)

Anti-pattern - treating Linux `comm` as a unique thread name (hpcperfstats01 2026-09-04): Linux `comm` is 15 characters. `listend.py [thread:listend-db-N]`, `listend.py [thread:archive-N]`, and `listend.py [thread:idle-monitor]` all print as `listend.py [thr`. A census of 66x that string is not one thread and is not proof that `listend-db-*` workers are dead or that they can be split from archive/idle-monitor. Prefer idle-monitor `alive_db_threads=` after deploy of the liveness suffix.

## Anti-pattern - blocking classify on `py-spy dump` CPython 3.14.7 version-detect (hpcperfstats01 2026-09-04)

Anti-pattern - blocking classify on `py-spy dump` CPython 3.14.7 version-detect (hpcperfstats01 2026-09-04): on pre-fix images, `py-spy dump --pid <listend>` failed with `Failed to find python version from target process` even as container root because 0.4.2 never matched `libpython3.14t`. Do not treat that as a dead process. After the cargo-pin image, the same dump should print frames; if version-detect returns, treat it as a pin/strip bake regression, not as expected. Continue with idle-monitor counters, `/proc` task `comm`, and `pg_stat_activity` when dump fails. Never `py-spy dump 2>/dev/null`.

## Anti-pattern - unlabeled PATH `python3` as daemon ABI (hpcperfstats02 2026-09-13)

Anti-pattern - unlabeled PATH `python3` as daemon ABI (hpcperfstats02 2026-09-13): `exec … python3 -c` (including unlabeled `print(cfg.get_…())` and `sys._is_gil_enabled()`) is GIL `/usr/local/bin/python3`. Pipeline daemons are `/opt/python3.14t/bin/python`. Corrected: `readlink /proc/<sync_timedb pid>/exe`, then unlabeled `/opt/python3.14t/bin/python -c` for GIL. Do not treat PATH `python3` as the ingest interpreter (`python-image-interpreter-contract.md`).

## Anti-pattern - `ps -eT | grep -F reconstruct` for reconstruct-coordinator (hpcperfstats04 2026-09-09)

Anti-pattern - `ps -eT | grep -F reconstruct` for reconstruct-coordinator (hpcperfstats04 2026-09-09): empty output is a false negative, not thread death. `set_daemon_thread_title` / `setthreadtitle` does not change argv; Linux `comm` is 15 characters so `sync_timedb.py [thread:reconstruct-coordinator]` truncates before `reconstruct`; `grep -F reconstruct` also matches the `su`/`sh`/`grep` wrapper. Corrected: treat `[sync_timedb:thread:reconstruct-coordinator]` log lines (`queue_orchestrator status` / `census` cadence) as liveness. If a thread `comm` census is required, read `/proc/<pid>/task/*/comm` for the orchestrator PID (same family as listend `setthreadtitle` anti-patterns).

## Anti-pattern - `py-spy dump --tid` (hpcperfstats01/02/04 2026-09-14)

Anti-pattern - `py-spy dump --tid` (hpcperfstats01/02/04 2026-09-14): pinned image py-spy has no `--tid`. Corrected: full `py-spy dump --pid "$SUP"` then extract with `awk '$1=="Thread" && $2==tid'` - headers are `Thread N (idle|active)`, not `Thread N:`.

## Anti-pattern - top-5 `pcpu` SPIDs as sole RCA (hpcperfstats01/02/04 2026-09-14)

Anti-pattern - top-5 `pcpu` SPIDs as sole RCA (hpcperfstats01/02/04 2026-09-14): momentary top TIDs miss discover-bg mark JSON reload and under-count coexisting RCAs. Corrected: always pair top-SPID extract with a frame-class tally (`json.load`, `build_remaining_raw`/`iter_find`, `decompress`/`zstd`, `merge_proc`/`parse`, `CDLL`/`malloc_trim`) and host-side day_close stage greps.

## Anti-pattern - selecting `py-spy dump` threads by role name (hpcperfstats02 2026-12-24)

`grep -E '^Thread.*(amqp-con|archive-)'` on a listend dump matched nothing: the headers do not carry the log's thread roles. Tally the top frames of every thread instead:

```bash
C=hpcperfstats_pipeline_1
P=$(podman logs $C 2>&1 \
  | grep -F 'listend boot_ready pid=' | tail -n 1 \
  | sed 's/.*boot_ready pid=\([0-9]*\).*/\1/')
podman exec $C py-spy dump --nonblocking --pid "$P" 2>&1 \
  | awk '/^Thread/{getline a; getline b; print a " <" b}' \
  | sort | uniq -c | sort -rn | head -n 30
```

## Anti-pattern - py-spy "discover frames" awk matches every `iter_find` (hpcperfstats01 2026-09-17)

Anti-pattern - py-spy "discover frames" awk matches every `iter_find` (hpcperfstats01 2026-09-17): filtering a full dump on `/discover|iter_find|claim_list/` also selects concurrent day_close remaining-raw stacks (`run_find_stats` -> `build_day_scoped_closed_raw_by_gz`) and can hide the 0%-CPU `discover-bg` thread blocked in `pipe_read`. Corrected: identify `discover-bg` from `ps -T -p "$SUP"` / wchan first, retain the full dump, and extract only the thread block containing `_run_background_discover` or `_boot_stream_discover`; report day_close `iter_find` stacks separately as contention evidence.

## Example - pipeline block after stall hypothesis

Example - pipeline block after stall hypothesis:

```bash
docker compose -f docker-compose.yaml exec pipeline sh -c '
SUP=$(ps -eo pid=,args= | grep "[s]ync_timedb.py \[main\]" | grep -v "\[worker:" | awk "{print \$1; exit}")
echo "sync_timedb pid=$SUP"
ps -o pid,ppid,rss,etime,cmd -p "$SUP"
py-spy dump --pid "$SUP" 2>&1 | tee /tmp/pyspy-sup.dump >/dev/null
echo === frame_class_tally ===
grep -c "json.load\|JSONDecoder" /tmp/pyspy-sup.dump || true
grep -c "iter_find_printf_records_streaming\|build_remaining_raw_for_daily_tar" /tmp/pyspy-sup.dump || true
grep -c "decompress_compressed_to_tar\|_run_zstd" /tmp/pyspy-sup.dump || true
grep -c "merge_proc_row_dicts\|parse_stats_file_streaming" /tmp/pyspy-sup.dump || true
grep -c "CDLL\|malloc_trim\|release_spawn_pool_worker_memory" /tmp/pyspy-sup.dump || true
'
```

Host-side (same paste session - not inside `exec`):

```bash
docker compose -p hpcperfstats -f docker-compose.yaml logs pipeline 2>&1 | grep -E 'queue_orchestrator day_close (vacate|stage_)' | tail -60
```

## Good - ingest-pool parent for py-spy (not `pgrep … [main] | head -1`)

Good - ingest-pool parent for py-spy (not `pgrep … [main] | head -1`):

```bash
docker compose -p hpcperfstats -f docker-compose.yaml exec pipeline \
  su hpcperfstats -c 'python3 -c "
import subprocess
out = subprocess.check_output([\"ps\", \"-eo\", \"pid,ppid,args\"], text=True)
rows = []
kids = {}
for line in out.splitlines()[1:]:
  parts = line.split(None, 2)
  if len(parts) < 3:
    continue
  pid, ppid, args = parts[0], parts[1], parts[2]
  kids.setdefault(ppid, []).append(args)
  if \"sync_timedb.py [main]\" in args and \"[worker:\" not in args:
    rows.append((pid, ppid, args))
for pid, ppid, args in rows:
  titles = kids.get(pid, [])
  if any(\"[worker:ingest-pool]\" in t for t in titles):
    print(\"INGEST_SUP\", pid, \"ppid\", ppid)
"'
```

Then dump each printed `INGEST_SUP` (a site may have two ingest trees; one may lack janitor/day-close). Confirm `ps` args before `py-spy`.
