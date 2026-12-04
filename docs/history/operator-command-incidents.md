# Operator command incidents

Historical record, 2026-12-04. Not maintained.

Dated failures of operator paste blocks, moved out of the Cursor rule `operator-command-lessons-learned` when it merged into `.claude/rules/compose-operator-terminal-commands.md`. Each corrected pattern lives in `.claude/skills/operator-commands/reference/<area>.md`; names below are the ones in use at the time (`compose-operator-terminal-commands.mdc` is now that skill).

## Paste indent (hpcperfstats01 2026-11-17, hpcperfstats04 2026-11-21)

A `psql -f - <<'SQL' … SQL` block pasted with leading spaces never ended: the indented `  SQL` was not the terminator, the shell sat at `>`, the operator pressed Ctrl-C and nothing ran (hpcperfstats01 2026-11-17 RAPL probe). On hpcperfstats04 2026-11-21 the `schema_rows_near_bounds` EXPLAIN block failed the same way. The cause is the Claude Code TUI copy, which adds 2 leading spaces to every line; that led to the paste-safety laws (no heredoc, lines of 68 characters or less) and the Stop hook check.

## Failures recorded by the old lessons-learned rule

- **`docker compose exec pipeline su hpcperfstats -c 'python3 …'`** as **root** on hpcperfstats01 → **`su: Authentication failure`** (2026-10-05); use **`docker compose exec -u hpcperfstats pipeline python3 -c "…"`** (no nested `su`).

- Host-side `grep` of **`/home/hpcperfstats/hpcperfstats.ini`** → **`No such file`** (hpcperfstats01 2026-11-01); the INI lives only inside the container — resolve with `conf_parser` via `podman exec`. Mapping that container path to the host with a `podman inspect` mount awk that ignores the **`/hpcperfstats/`** trailing slash produced **`…/_dataarchive`**; host `iostat` and `/proc/pressure/io` were absent (EL9). See the three hpcperfstats01 2026-11-01 rows and the **Good — container path to host path** / **device busy from `/proc/diskstats`** blocks in `compose-operator-terminal-commands.mdc`.

- `docker compose ps pipeline` / `ps -q pipeline` on podman-compose — unrecognized positional (hpcperfstats02 2026-09-24); use `podman inspect hpcperfstats_pipeline_1` (see **Podman-compose sites** `ps` / `ps -q` rows in `compose-operator-terminal-commands.mdc`).

- `docker compose logs pipeline --tail=N` (with or without grep) on long-running pipeline — truncates before stall window; see **No `--tail` on `compose logs`** in `compose-operator-terminal-commands.mdc`.

- Nested `python3 -c` with `print(\"label\", cfg…)` through podman-compose — **`NameError: name 'archive_dir' is not defined`** (hpcperfstats03 2026-08-27); use unlabeled `print(cfg…)` lines (see **Podman-compose sites** `print(\"label\")` row in `compose-operator-terminal-commands.mdc`).

- Any `python3 -c` **string literal** through podman-compose — quotes stripped so `if "listend.py" in cmd` becomes `if listend.py in cmd` → **`SyntaxError`** (hpcperfstats02 2026-09-07); same for `.endswith(".tar")` / `queued_count("ingest")` (hpcperfstats02 2026-09-08 H20c census). Unlabeled `print(cfg.get_…())` only, `JOB_KIND_*` constants, `ps` as a separate `exec` (see **Podman-compose sites** string-literal row in `compose-operator-terminal-commands.mdc`).

- `getattr(m, \"PEAK_…\")` / `hasattr(m, \"…\")` size-aware fingerprint → **`NameError: name 'PEAK_CGROUP_PER_RAW_FILE_BYTE' is not defined`** (hpcperfstats02 2026-09-25); use direct `m.PEAK_…` / function attrs, or census `budget_mib=` / `ingest_mem_blocked=` (see Podman-compose `getattr` row in `compose-operator-terminal-commands.mdc`).

- Escaped `printf \"%s: \" \"$f\"` / `\$f` cgroup loop → mangled `"":""memory.current"` and n/a (hpcperfstats02 2026-09-25); plain `echo $f; cat /sys/fs/cgroup/$f` (see Podman-compose memory.current row).

- **`sys.argv` after `python3 -c` through podman-compose `exec`** — `.tar` and day tokens became compose args → **`IndexError`** on `sys.argv[1]`, then `bash: syntax error near unexpected token ';'` (hpcperfstats04 2026-09-10). No argv; `os.listdir` + `chr()` suffix; logs as a second host-side line in the same `#### pipeline` fence (see **Anti-pattern — `sys.argv` after `python3 -c`** in `compose-operator-terminal-commands.mdc`).

- **remaining_raw / closed_raw / has_closed_raw for every daily tar before `print(name)`** — hung ~**60 min at 99% CPU** on ~38 giant days (hpcperfstats04 2026-09-10). Print name first; remaining_raw only for a shortlist; Ctrl-C the diagnostic `python3 -c` only, not `sync_timedb` (see **Anti-pattern — remaining_raw before `print(name)`** in `compose-operator-terminal-commands.mdc`).

- Leftover `stage_enter disk_remaining_raw` without `vacate` treated as expected verify soak — remaining-raw **complete_handoff** hang after cheap `needs_wait` (H24, hpcperfstats04 2026-09-12; H23 skipped remaining-raw **kick** only; see **Anti-pattern — leftover `stage_enter disk_remaining_raw` without vacate**).

- Nested `docker compose logs` inside `exec` → stage_counts always 0 (hpcperfstats01/04 2026-09-14); host-side logs only (see **Anti-pattern — nested `docker compose logs`** in `compose-operator-terminal-commands.mdc`).

- `exec pipeline supervisorctl stop/status listend` → **`unix:///var/run/supervisor.sock no such file`** (hpcperfstats01 2026-09-17). Socket is **`unix:///tmp/supervisor.sock`**; program is **`hpcperfstats-rabbitmq-listener`**. Shutdown is `supervisorctl -c /home/hpcperfstats/services-conf/supervisord.conf shutdown`. Do not use supervisorctl as a liveness probe; census with `ps` / process titles.

- `py-spy dump --tid` unsupported; headers are `Thread N (idle|active)`; top-5 `pcpu` ≠ sole RCA — use frame-class tally (hpcperfstats01/02/04 2026-09-14).

- py-spy awk `/discover|iter_find|claim_list/` labeled day_close remaining-raw walkers as discover frames and obscured the 0%-CPU `discover-bg` `pipe_read` stack (hpcperfstats01 2026-09-17); anchor the thread block on `_run_background_discover` / `_boot_stream_discover` and report broad `iter_find` matches separately.

- Giant-file `parse_elapsed_s≈elapsed_s` is expected; distinct-day `missing_tar` restore is expected (hpcperfstats02 2026-09-14).

- Mid-cohort `ingest file` filter that requires `size_bytes` *before* `elapsed_s` on the log line → **`mid_cohort_n 0`** (hpcperfstats02 2026-09-15); tokens are unordered — use named-field regex (`elapsed_s=(?P<elapsed>…)`, `size_bytes=(?P<size>…)`) and filter on groups (see **Anti-pattern — mid-cohort size-before-elapsed order** in `compose-operator-terminal-commands.mdc`).

- Coarse `feed_s`/`collapse_s`/`build_df_s`-only soak as closed-book for Wave 4 (hpcperfstats02 2026-09-15) — stages sum ≪ `parse_elapsed_s` because nested `postgres_s` and missing holds; use exhaustive tokens + `parse_unaccounted_s` (see compose anti-pattern).

- **`scripts/measure_pipeline_ingest_rate.py /tmp/….log`** (positional path) → **`unrecognized arguments`** (hpcperfstats02 2026-09-17); use **`--log-file PATH`** (or `--fetch-compose` / stdin) — see **Anti-pattern — `measure_pipeline_ingest_rate.py` positional log path** in `compose-operator-terminal-commands.mdc`.

- **`except TypeError, ValueError:` in `measure_pipeline_ingest_rate.py`** → `SyntaxError` on Python before 3.14 (hpcperfstats04 2026-10-10); parenthesize multiple exceptions. Until the fix is deployed, run a sed-fixed copy under container Python against a capture copied into the same container; do not recapture logs.

- **`--log-file /tmp/…` inside `exec pipeline` for a host capture** → `No such file` (hpcperfstats04 2026-10-08); host `/tmp` is not the container `/tmp`. Census the log on the host — see **Anti-pattern — host `/tmp` capture as `--log-file` inside `exec pipeline`** in `compose-operator-terminal-commands.mdc`.

- **`psql … pg_stat_activity`** as the backend census while `db` is at `max_connections` → **`FATAL: sorry, too many clients already`**, so the paste has no rows (hpcperfstats01 2026-10). Count `postgres:` processes with `ps` inside `db` and attribute client IPs via `exec pipeline hostname -i` / `exec web hostname -i` (see **Anti-pattern — `psql` census when `db` is at `max_connections`** in `compose-operator-terminal-commands.mdc`).

- **`exec db psql -U hpcperfstats`** (or `pg_dump`) **without `-h localhost`** → **`Password for user hpcperfstats:`** prompt / **`fe_sendauth: no password supplied`** under `-T` (2026-10-31, `postgres_pg_hba.conf`): the Unix socket needs `scram-sha-256` like the network; loopback stays `trust`. Always `-h localhost` (see **Anti-pattern — `exec db psql` without `-h localhost`** in `compose-operator-terminal-commands.mdc`).

- Pending `bash` fences with `#` comments / “Operator: …” prose inside the fence — operators will not uncomment; fences must be **fully executable** as pasted (see **Plans and blocked work** in `compose-operator-terminal-commands.mdc`).

- Nested multi-layer `sh -lc` + `python3 -c` quoting through podman-compose — **`unexpected EOF while looking for matching '"'`** (hpcperfstats03 2026-07-22); use a single `su hpcperfstats -c 'python3 -c "…"'` (see **Podman-compose sites** nested-quoting row in `compose-operator-terminal-commands.mdc`).- Nested `sh -lc` around a deploy-fingerprint `python3 -c` (die-zombies / Branch R) — same EOF on hpcperfstats01 2026-07-25; **split** Python fingerprint and shell PID census into two `podman exec` blocks (see **Podman-compose sites** fingerprint row).

- Treating RC-JT terminate/reap **source fingerprint True** as proof idle hygiene runs — overnight dual-site 2026-07-26 (Branch Z-H2) had fingerprint True + hygiene **count 0** + multi-hour zombies; always count full-buffer hygiene signatures (see **Podman-compose sites** hygiene rows).

- `grep | tail && next_cmd` for hygiene/exit forensics — empty grep exits 1 and **short-circuits** the census; use `grep -cE … || true` and separate blocks (see **Podman-compose sites** `grep|tail &&` row).

- `docker compose exec pipeline python3 - <<'PY'` (heredoc through exec) on podman-compose — opens interactive REPL instead of running script; use `su hpcperfstats -c 'python3 -c "…"'` per **Podman-compose sites** anti-patterns in `compose-operator-terminal-commands.mdc`.

- `find … | wc -l` under nested quoting / `/usr/bin/time` missing in pipeline — false-zero counts; use bash `TIMEFORMAT` + `find … -printf '.' | wc -c` (see **Podman-compose sites** find rows in `compose-operator-terminal-commands.mdc`).

- Bare `python3 -c` importing `sync_timedb_ingest_readiness` / `host_data` / **`job_data` / `proc_data`** (or other Django models) without **`ensure_django()`** — `ImproperlyConfigured` (hpcperfstats03; **web** hpcperfstats04 2026-08-06); see **Django bootstrap** anti-pattern in `compose-operator-terminal-commands.mdc`. The former Python gz migrate script showed the same signature before its bootstrap fix; gz days now go through the day_close `migrate_legacy_gz` stage or the offline `scripts/migrate_daily_archive_gz_to_zst.sh` (no Django import).

- Bare `python3 -c` importing **`job_plot_artifacts`** (pulls `jid_table` → models) for live-distinct fingerprint without **`ensure_django()`** / source-only `Path.read_text` — `ImproperlyConfigured` (**web** hpcperfstats04 2026-10-21); use **Corrected — web source-only live-distinct / probe fingerprint** in `compose-operator-terminal-commands.mdc` (package-root paths via `hpcperfstats.__file__`).

- Bare `python3 -c` importing **`sync_timedb_day_raw_removal`** (pulls readiness → models) without **`ensure_django()`** / source-only `Path.read_text` — `ImproperlyConfigured` (**hpcperfstats02** 2026-09-14 deploy fingerprint); use **source-only** fingerprints for mark/memo/gate symbols (see **Branch C / day_raw_removal fingerprint** in `compose-operator-terminal-commands.mdc`).

- The former Python gz migrate skipped zstd on an empty `mkstemp` dest and unlinked the gzip (hpcperfstats02 2026-09-10). Gz days now convert online in the day_close `migrate_legacy_gz` stage, or offline with the pipeline stopped through `scripts/migrate_daily_archive_gz_to_zst.sh` (`--apply --allow-running` refused); both remove a gz only after a two-pass name+size+sha256 gate. Ranch is not a complete backup of every gz day, so a Ranch restore does not make a gz unlink safe (see **Anti-pattern — migrate gz-only unlinks gzip after empty mkstemp dest** in `compose-operator-terminal-commands.mdc`).

- A canary gz migrate kept the gzip: `Timed out waiting 180.0s for read lock` on the same `.tar.gz` its write lock already held (hpcperfstats02 2026-09-10, `2025-03-20`). The stage and the gate pass `already_locked=True`; never `rm` a gzip by hand (see **Anti-pattern — migrate gz-only drop nested-locks gzip** in `compose-operator-terminal-commands.mdc`).

- Inventing `calendar_date_from_stats_path` — **ImportError** on hpcperfstats03; use `daily_tar_path_for_stats_path` + `calendar_date_from_daily_tar_path` (see **Anti-pattern — inventing `calendar_date_from_stats_path`** in `compose-operator-terminal-commands.mdc`).

- Inventing `{archive}/.sync_timedb_unparsable_raw/manifest.json` — **`manifest_exists False`** while quarantine moves still run; real sidecar is **`{archive}/.sync_timedb_unparsable_raw.json`** via **`manifest_path_for_archive`** (see **Anti-pattern — inventing unparsable-raw `manifest.json`** in `compose-operator-terminal-commands.mdc`).

- Census `sync_timedb` member maps via cache keys — `sync_timedb` keeps none in Valkey. Use `{archive_dir}/.sync_timedb_archive_members/{day}.json` and `{archive_dir}/.sync_timedb_job_store.json` (see **Anti-pattern — Valkey archive-member census after the in-process cutover** in `compose-operator-terminal-commands.mdc`).

- Hardcoded `/hpcperfstats/…` or raw ConfigParser for `archive_dir` in Pending blocks — preToolUse deny (`check-live-plan-operator-discovery.py`).

- Per-thread CPU snapshot `join` with comm in both files → awk field offsets off by one column, negative rates, hot-tid list = idlest threads, so gdb/perf/strace aimed at idle tids; `perf report 2>/dev/null` hid the empty report (monitor node c122-018 2026-11-05). See **Anti-pattern — per-thread CPU snapshot `join`** under **Container introspection tools** in `compose-operator-terminal-commands.mdc`.

- `perf report --sort tid` → `Unknown --sort key` (c122-018 2026-11-05); use `--sort pid,dso,sym`. A 15× harness-vs-live CPU gap was wrongly blamed on `perf stat -p` until an A/B/A paste showed perf adds ~0.5 core-s/h — see **Anti-pattern — blaming a measurement tool for a CPU gap without an A/B** in `compose-operator-terminal-commands.mdc`.

- `nvidia-smi --query-gpu=…,clocks.sm` → `Option clocks.sm is not recognized`, no output; use `clocks.current.sm`. Grace `cpuinfo_cur_freq` read 6.28 GHz on a 3.33 GHz part; use `scaling_cur_freq` (c122-018 2026-11-05; see **Anti-pattern — `nvidia-smi … clocks.sm` and `cpuinfo_cur_freq` on Grace** in `compose-operator-terminal-commands.mdc`).

- Introspection misuse — unbounded `strace`, `gdb` left attached, or `py-spy` without a target PID when `pgrep`/`ps` should run first (see **Container introspection tools** in `compose-operator-terminal-commands.mdc`).

- Treating sole **`[worker:populate-pool]`** under supervisord (large `nlwp`) as a dead orphan — retitled main before the populate title fix; ingest fill is **thread-pool** occupancy (hpcperfstats02 2026-09-13; see **Anti-pattern — treat sole `[worker:populate-pool]`** in `compose-operator-terminal-commands.mdc`).

- Process-level **`ps -eo`** matching `[thread:listend-db-` — `setthreadtitle` is not argv; use **`/proc/<pid>/task/*/comm`** or **`ps -T -p <pid>`** (no `-e`) (hpcperfstats01 2026-09-04; see **Anti-pattern — process-level `ps -eo` for `setthreadtitle` workers**).

- **`ps -eT -p PID`** as a single-PID thread dump — procps **`-e` wins over `-p`**, dumps the whole container (hpcperfstats02 2026-09-13; see **Anti-pattern — `ps -eT -p PID`** and Podman-compose row).

- Nested **`awk "/sync_timedb.py/"`** through podman-compose — **`awk: runaway string constant`** (hpcperfstats02 2026-09-13; see Podman-compose row).

- **`REPLACE_WITH_*` PID placeholders** in live paste — operator ran the literal token (hpcperfstats02 2026-09-13).

- **`pgrep -f worker:ingest-…` inside a script that greps the same string** — matched diagnostic `sh` → `SUP=0` (hpcperfstats02 2026-09-13); use **Good — sync_timedb process/thread census** (`exec pipeline sh -c` + `[s]ync_timedb` grep).

- **`su … "sh -lc '…\$…'"`** for that census — fragile under podman-compose (hpcperfstats02 2026-09-13).

- **`python3 -c` title-match census** — empty paste (hpcperfstats02 2026-09-13).

- Assume **`py-spy`** on PATH — **`not found`** on hpcperfstats02 pipeline (2026-09-13); `ps`/`wchan` first.

- **`ps -eT | grep -F reconstruct`** as reconstruct-coordinator liveness — empty output matched the grep wrapper and cannot see `setthreadtitle`; Linux `comm` truncates before `reconstruct` (hpcperfstats04 2026-09-09; see **Anti-pattern — `ps -eT | grep -F reconstruct` for reconstruct-coordinator**).

- Treating Linux **`comm`** `listend.py [thr` as one thread or as a split of db vs archive — 15-char truncate of every `listend.py [thread:…]` title (hpcperfstats01 2026-09-04; see **Anti-pattern — treating Linux `comm` as a unique thread name**).

- Treating **image bake** **`Failed to copy Py_Version symbol` / Permission denied** as missing **`libpython3.14t`** (hpcperfstats01 2026-09-14 podman/buildah `RUN` seccomp); pin proof is tarball **`sha256sum`**, not binary `grep`; dump as container root after `up` (see **Anti-pattern — treat bake `Failed to copy Py_Version`** in `compose-operator-terminal-commands.mdc`).

- Bake **`grep -aF libpython3.14t`** on stripped `/opt/python3.14/bin/py-spy` exiting 1 with **no dump output** (hpcperfstats01 2026-09-14 STEP 27); that is not missing PR #860 (see **Anti-pattern — bake `grep -aF libpython3.14t`** in `compose-operator-terminal-commands.mdc`).

- Blocking classify on **`py-spy dump`** **`Failed to find python version from target process`** against CPython **3.14.7** / **`libpython3.14t`** listend on **pre-fix** images, even as container root (hpcperfstats01 2026-09-04; see **Anti-pattern — blocking classify on `py-spy dump` CPython 3.14.7**). After the SHA-pinned **0.4.2 + PR #860** image, dump should print frames; do **not** pass **`--gil`** on 3.14t; never `2>/dev/null` under stacks.

- Blocking classify on **`py-spy`** against free-threaded **3.14t** `sync_timedb` on **pre-fix** images (hpcperfstats01/02 2026-09-14); use `wchan` + **`futex_comm`** tally and never silence py-spy stderr (see **Anti-pattern — block classify on `py-spy` against free-threaded 3.14t** in `compose-operator-terminal-commands.mdc`).

- Treating unlabeled PATH **`python3`** GIL getters as the pipeline daemon ABI (hpcperfstats02 2026-09-13); require **`readlink /proc/<pid>/exe`** (see **Anti-pattern — unlabeled PATH `python3` as daemon ABI**).

- Constructing **`DayRawRemovalCoordinator(...)`** without **`host_name_ext`** and **`get_quarantine_skip_paths`** — **`TypeError`** (hpcperfstats02 2026-09-04); see **Anti-pattern — `DayRawRemovalCoordinator(...)` missing required kwargs** in `compose-operator-terminal-commands.mdc`.

- Missing **`docker-compose.yaml`** (or running compose from the wrong checkout) when production uses **`-f docker-compose.yaml`** (settings **`include:`** base) — ensure `cp docker-compose.yaml.example docker-compose.yaml` before `up`. Do **not** pass obsolete `-f docker-compose.app.yaml`.

- Bare null volume stubs in base compose merged with settings dicts — **`ValueError: can't merge value of [hpcperfstatsdata] of type NoneType and dict`** (hpcperfstats04 2026-08-29); site bind volumes live only in settings (see **Podman-compose sites** null-volume row in `compose-operator-terminal-commands.mdc`). **`valkey_runtime`** stays a named volume in **base** compose.

- `depends_on` **`condition:`** for the cache service (`service_healthy` or `service_started`) — **podman-compose** creates the container and never starts it; `logs` empty, `up` hangs (2026-09-06, then `hpcperfstats_redis_1`). Do **not** put `valkey` on web/pipeline `depends_on`; if already stuck, interrupt `up` then `podman start hpcperfstats_valkey_1` (see **Podman-compose sites** valkey `condition:` row).

- `git checkout -- service-conf/<entrypoint>.sh` — wrong dirname, and root **`*.sh`** hid the real **`services-conf/`** entrypoint, so Git never shipped it; Podman created a directory at the bind path (hpcperfstats04 2026-09-06, then named `redis_entrypoint.sh`). Whitelist **`!services-conf/valkey_entrypoint.sh`**.

- Requiring **`export HPCPERFSTATS_SSL_CERTS_DIR=…`** / Compose **`${…:?}`** for proxy TLS — blocked **`compose down`** (hpcperfstats04 2026-08-29); TLS path belongs in **`proxy_ssl_source.device`** settings volume (`no-production-env-for-ini-config.mdc`).

- Binding only Let’s Encrypt **`live/`** or **`rm -rf`** on a symlink into it — can wipe live cert links (hpcperfstats04 2026-08-29); mount **`/etc/letsencrypt`** parent + optional **`HPCPERFSTATS_SSL_CERTS_REL`**.

- Treat `ls *.fnctl.lock` / sidecar presence as a held lock — orphans are common; `fuser` often missing in pipeline image; use `try_file_write_lock` (see **Podman-compose sites** `fnctl.lock` row in `compose-operator-terminal-commands.mdc`).

- `docker compose … up -d web` after a crash-loop on **podman-compose** — **name already in use** / exit **125**; use `podman start hpcperfstats_web_1` or `podman rm -f` then up (see **Podman-compose sites** in `compose-operator-terminal-commands.mdc`).

- `docker compose rm -sf …` on **podman-compose** — **`invalid choice: 'rm'`** / exit **2** (rebuild_pipeline 2026-08-21); use **`podman rm -f hpcperfstats_<service>_1`** / `compose_podman_rm_service_containers` (see **Podman-compose sites** `compose rm` row).

- Treating `job_data.host_list` as a CSV `text` — **`btrim(text[]) does not exist`** (hpcperfstats03 2026-07-23); column is **`text[]`** — use `hd.host = ANY (j.host_list)` / `unnest(host_list)` (see **Anti-pattern — `job_data.host_list` is `text[]`** in `compose-operator-terminal-commands.mdc`).

- Broad `host_data` wall-clock scans with **`ILIKE '%…%'`** / multi-host **`ANY(host_list)`** / **`OR hd.jid`** — **`canceling statement due to statement timeout`** (hpcperfstats03 2026-07-23); use **one host** (`host_list[1]`), exact `type`/`event` lists, and `SET statement_timeout` (see **Corrected — host_data …** in `compose-operator-terminal-commands.mdc`).

- One-host exact-event **`GROUP BY` over full accounting `start`/`end`** still timed out at **120s** on a long job (hpcperfstats03 2026-07-23 JID 857260); use **telemetry time bounds** + **single event** + **`ORDER BY time DESC LIMIT N`**, or rely on **`metrics_data`** when already poisoned (see **Corrected — host_data poison / event probe** in `compose-operator-terminal-commands.mdc`).

- Even **telemetry+LIMIT 20** one-host probes can **still timeout at 60s** (hpcperfstats03 2026-07-23 finding #7); when poison is already in **`metrics_data`**, skip raw `host_data` entirely (see **Anti-pattern — assume telemetry+LIMIT always finishes**).

- Empty host+telemetry GPU probes while **`metrics_data` shows GPU poison** (hpcperfstats01 JID `3351747`, 2026-07-31) are **not** “no GPU telemetry” — ground on `metrics_data` (see **Anti-pattern — empty host+telemetry GPU probe** in `compose-operator-terminal-commands.mdc`).

- No-artifact prevalence cohorts without **`metrics_distinct_time_count__gte=N`** measure incomplete-metrics noise, not 857260-class gaps (see **Anti-pattern — no-artifact cohorts without metrics readiness**).

- Nested multi-line `manage.py shell -c` pastes can **mangle trailing queries** on podman-compose (hpcperfstats03 2026-07-23); prefer short scripts / fewer nested escapes (see **Anti-pattern — fragile nested `manage.py shell -c` pastes**).

- Inventing `conf_parser.get_metrics_pool` — **`AttributeError`** (hpcperfstats04 2026-08-06); use **`get_metrics_pool_processes()`** for the compatibility-named metrics thread count; do not `python && logs` after a fallible one-liner (see **Anti-pattern — inventing `conf_parser.get_metrics_pool`** in `compose-operator-terminal-commands.mdc`).

- Inventing `conf_parser.get_listend_pool_processes` — **`AttributeError`** (hpcperfstats04 2026-09-24); use **`get_listend_db_ingest_pool_processes()`** (see **Anti-pattern — inventing `conf_parser.get_listend_pool_processes`** in `compose-operator-terminal-commands.mdc`).

- Inventing `job_data.metrics_complete` — **`FieldError`**; use **`metrics_distinct_time_count`** (see **Anti-pattern — inventing `job_data.metrics_complete`** in `compose-operator-terminal-commands.mdc`).

- Raw SQL **`metrics_data.jid_id`** — **`column m.jid_id does not exist`** (hpcperfstats04 2026-10-22 Sample Count census); use **`m.jid`** / ORM **`filter(jid=…)`** (see **Anti-pattern — raw SQL `metrics_data.jid_id`** in `compose-operator-terminal-commands.mdc`).

- `_jobs_queryset(day_lo, day_hi)` — **`TypeError` missing `rerun`**; second arg is **`min_time`** (seconds), not an end datetime (hpcperfstats04 2026-08-11; see **Anti-pattern — `_jobs_queryset(day_lo, day_hi)`**).

- Mixing listend **hardlink** + update_metrics grep then **`tail -80`** drowns `Date Range` / `candidate_jids` lines (hpcperfstats04 2026-08-11; see **Anti-pattern — mix listend hardlink + update_metrics grep**).

- Long **web** `python3 -c` census one-liners truncated by podman-compose (hpcperfstats04 2026-08-11; see **Anti-pattern — long web `python3 -c` census**). Use a short **pipeline** one-liner.

- Inventing `job_data.nnodes` — **`FieldError`** (hpcperfstats04 2026-08-04); use **`nhosts`** / `cardinality(host_list)` / **`ncores`** (see **Anti-pattern — inventing `job_data.nnodes`** in `compose-operator-terminal-commands.mdc`).

- Inventing Django model `Job` — **`ImportError: cannot import name 'Job'`** (hpcperfstats04 2026-08-04); use **`job_data`** (see **Anti-pattern — inventing Django model `Job`** in `compose-operator-terminal-commands.mdc`).

- Nested `docker compose` inside `docker compose exec` — **`docker: not found`** / exit **127** (hpcperfstats04 2026-08-04); one host-side `exec` only; host `logs` stay on the host (see **Podman-compose sites** nested-docker row).

- Inventing `job_detail_artifact.schema_version` / `fingerprint` — **`FieldError`**; use **`artifact_schema`** / **`input_fingerprint`** (see **Anti-pattern — inventing `job_detail_artifact.schema_version` / `fingerprint`** in `compose-operator-terminal-commands.mdc`).

- Inventing `job_plot_artifact.artifact_kind` / `artifact_scope` — **`FieldError`**; plot rows use **`plot_kind`** + **`layout`** (detail rows use `artifact_kind` / `artifact_scope`). Load L2 with **`load_cached_job_plot_entry`**, not a fictional `load_job_plot_artifact`.

- `host_data.filter(jid=…, type=\"nvidia_gpu\", event__in=[power/util/count])` returning **empty** while Job Detail shows GPU poison — host stats often lack accounting `jid`; use `job_data` → `metrics_data` by jid, then `host`+telemetry window (hpcperfstats01 JID `3351747`, 2026-07-30; see **Anti-pattern — `host_data.filter(jid=…)` for GPU** in `compose-operator-terminal-commands.mdc`).

- Reading app/migration files from the **checkout tree** inside `web`/`pipeline` while Django loads the **pip-installed** package — `showmigrations` lists files `ls` under cwd cannot see (hpcperfstats04 2026-07-31); resolve `m.__path__[0]` first (see **Anti-pattern — reading app files from the checkout tree** in `compose-operator-terminal-commands.mdc`).

- Querying `timescaledb_information.hypertable_compression_stats` as a view — **`relation does not exist`**; use function `hypertable_compression_stats('host_data')` (valid 2.17–2.28.2 on this fleet; see **Anti-pattern — `timescaledb_information.hypertable_compression_stats` is not a view** in `compose-operator-terminal-commands.mdc`).

- **`rabbitmqctl … 2>/dev/null`** (or `rabbitmq-plugins … 2>/dev/null`) — empty status/plugins/queue pastes while listeners still show (hpcperfstats04 2026-08-03); keep stderr (`2>&1`) — see **Anti-pattern — `rabbitmqctl … 2>/dev/null`** in `compose-operator-terminal-commands.mdc`.

- **`exec rabbitmq sh -lc 'rabbitmqctl …'`** — **`rabbitmqctl: not found`** (hpcperfstats04 2026-08-11); login `PATH` omits RabbitMQ sbin. Use **`exec rabbitmq rabbitmqctl list_queues name messages consumers`** with no wrapping shell (see **Anti-pattern — `exec rabbitmq sh -lc 'rabbitmqctl…'`** in `compose-operator-terminal-commands.mdc`).

- **`rabbitmqctl list_alarms`** — **not found** / exit **64** on RabbitMQ **4.3.4** (hpcperfstats01 2026-08-25); **`&&`** then skips queues/cgroup/mnesia. Use **`Alarms`** from **`rabbitmqctl status`**; do not chain fallible `list_alarms` (see **Anti-pattern — `rabbitmqctl list_alarms`** in `compose-operator-terminal-commands.mdc`).

- Host mega-block nesting `su -c 'python && sh -lc && python'` plus host logs — shell stuck at `>` continuation; no census/fingerprint/logs (hpcperfstats04 2026-08-12); use **four separate** host-side blocks (see **Podman-compose sites** mega-block row in `compose-operator-terminal-commands.mdc`).

- Escaped-grep mega-block with `\"` inside double-quoted host `bash -lc` / nested `grep -E \"…\"` — **`syntax error near '('`** or empty paste (hpcperfstats03 2026-08-21 skip-only append thrash census); use **separate** host `grep -cE` / `grep -E … | tail` on a teed full log (no mega-block of escaped quotes) — see **Podman-compose sites** escaped-grep mega-block row in `compose-operator-terminal-commands.mdc`.

- Nested `sh -lc` + `awk` `/[main]/` + `for … done` for sync_timedb MainThread census — **`syntax error near unexpected token \`done'`** (hpcperfstats03 2026-08-26); use single `su … python3 -c` subprocess census (see **Podman-compose sites** row in `compose-operator-terminal-commands.mdc`).

- Sidecar JSON grep assuming field **insertion** order (`day_skip.: *{.kind`) → **empty** histogram (hpcperfstats01 2026-10-25); persistence sidecars are `sort_keys=True` compact, so match the whole object or alphabetical neighbours (see **Podman-compose sites** sidecar-key-order row in `compose-operator-terminal-commands.mdc`).

- Queue dead-letter ingest identities grepped as `path|size|mtime` → **empty** ingest-by-day buckets (hpcperfstats01/02 2026-10-25); `ingest_identity()` is the bare path like append (see **Podman-compose sites** ingest-identity row in `compose-operator-terminal-commands.mdc`).

- 1300+ char single-line `sh -c` census hard-wrapped by copy/paste mid-word (`da`/`te` → `sh: da: not found`, hpcperfstats02/04 2026-10-25); write multi-line single-quoted scripts with short lines (see **Podman-compose sites** long-single-line row in `compose-operator-terminal-commands.mdc`). Multi-line `python3 -c` pastes are affected too: lines over ~80 chars lost their middle → `SyntaxError` (hpcperfstats04 2026-11-05); keep every pasted line ≤ 68 chars.

- `host_data` window anchored on **`now()`** → **0 rows** while Valkey listed 981 recent hosts, because ingest was ~8 min behind (hpcperfstats04 2026-11-05). Print `now()` vs `ORDER BY time DESC LIMIT 1` first and anchor on the newest sample (see **Anti-pattern — `host_data` recent-window probe anchored on `now()`** in `compose-operator-terminal-commands.mdc`).

- Per-host `GROUP BY host, type, event` with hosts/bounds from **CTE columns** and a fleet-wide 5-min `GROUP BY host` host picker → **statement timeout at 60 s**; the same query with literal params and Valkey hosts took < 0.05 s (hpcperfstats04 2026-11-05). See **Anti-pattern — per-host `GROUP BY host, type, event` with hosts/bounds from a CTE** and its corrected pipeline block in `compose-operator-terminal-commands.mdc`.

- `tail -3 fileA fileB` → **`tail: option used in invalid context -- 3`** with no log shown (monitor canary nodes 2026-11-13; hid a failed `prepare_rpmbuild_horizon.sh` log). The `-N` shorthand works for one file only on GNU coreutils 9; always write `tail -n N` (see **Anti-pattern — obsolete `tail -N` with several files** in `compose-operator-terminal-commands.mdc`).

- Monitor debug-shm header read as **line 1** (`FNR==1` / `head -n 1`) → **`awk: division by zero`**, then an unbounded wait-for-new-timestamp loop **hung 2 h** with the GEMM load left running (monitor canary nodes 2026-11-13): payloads start with `\n`, so line 1 is blank (that alone caused both failures; the canary conf has `sample_freq_slow 60`, so neither file was stale). Read the installed conf before assuming a cadence. Use the first non-blank line, read **`fast`**, bound every wait loop (see **Anti-pattern — monitor debug-shm header read as line 1, or rates from `full`** in `compose-operator-terminal-commands.mdc`).

- `psql -f - <<'SQL' … SQL` pasted with leading spaces → the indented terminator never matched, the shell waited at `>`, Ctrl-C, nothing ran (hpcperfstats01 2026-11-17 RAPL probe; again hpcperfstats04 2026-11-21). The Claude Code TUI adds the 2-space indent to every copied line, so no heredoc in a chat block can work; the Stop hook rejects heredocs and lines over 68 chars (`PASTE_LINE_MAX`) in `bash` fences. Use a single-quoted `Q='…'` variable with short lines, `$$…$$` literals and `psql -c "$Q"` per item (see **Anti-pattern — heredoc SQL in a pasted block** in `compose-operator-terminal-commands.mdc`).

- The fixed `Q=` RAPL block then hit **`canceling statement due to statement timeout`** for both types (hpcperfstats01 2026-11-17). Its host picker was `WHERE type = … AND event = … ORDER BY time DESC LIMIT 1` across every host, and no `host_data` index leads with `type`/`event`. Take the job and its window from `job_data`, then read `host_data` by FQDN host + time window through `(host, time)`. A jid lookup can come back empty, because host rows often carry no jid, and `host_list` may hold short names (same anti-pattern section).

- A db block that takes `H`/`T0`/`T1` from a node block's output was run before that output existed. The empty variables reached psql as `$$$$` → **`invalid input syntax for type timestamp with time zone: ""`** (hpcperfstats02 2026-11-17). Make the block check that its variables are set and print STOP instead of querying. Use placeholder tokens that cannot occur in the values: `T1` occurs inside ISO times (same anti-pattern section).

- `systemctl is-active hpcperfstatsd` printed **`inactive`** on LS6 node c317-016 (2026-11-17), and `status` printed `Unit … could not be found`. That unit does not exist. The node was read as having no monitor, and a rebuild was nearly started for nothing. The RPM installs unit **`hpcperfstats.service`** (`monitor/hpcperfstats.spec:117`). The package is **`hpcperfstatsd`** (`Name:`) and so is the binary `/usr/sbin/hpcperfstatsd`. Use `systemctl … hpcperfstats` and `rpm -q hpcperfstatsd` (see **Anti-pattern — monitor unit vs package vs binary name** in `compose-operator-terminal-commands.mdc`).

- GPU discovery round (2026-11-18): one `dcgmi dmon` over fields from several A100 profiling groups (plus unsupported 1015/1016) failed whole with `Result: -6: Feature not supported`; `journalctl -b` grep was killed by `timeout 30`; `xpumcli version` is not a subcommand; `xpumcli diag -l 2` ended before sampling and gave no load. See **Anti-pattern — GPU node discovery commands** in `compose-operator-terminal-commands.mdc` (per-group `dmon`, `--since`, `discovery -d 0`, `diag --stress --stresstime 1`).

- Multi-line `python3 -c '…'` pasted with a uniform 2-space indent → **`IndentationError: unexpected indent`** on line 2, so the summary never printed (monitor correctness campaign c122-018 / c561-009 / c571-002, 2026-11-19). Start the program with `if 1:` and indent its lines by 4 spaces; stub-test pasted blocks with a `sed 's/^/  /'` indent (see **Anti-pattern — multi-line `python3 -c '…'` in a pasted block** in `compose-operator-terminal-commands.mdc`).

- Monitor correctness block with prep and verify inside a multi-line `if … then … else … fi` → **`syntax error near unexpected token 'else'`** / `'fi'`, nothing ran, and the block printed an earlier run's `prep.log` tail and fault report, so it read like a real failed run (c122-018 2026-11-21). Use standalone statements gated by `test "$RC" -eq 0 &&`, clear the run's logs first, pick results with `find -newer "$L/start"`, and print a checkout check first (see **Anti-pattern — multi-line `if … then … else … fi` in a long node block** in `compose-operator-terminal-commands.mdc`).

- The `if 1:` multi-line `python3 -c` summary failed again with **`IndentationError: unexpected indent`** on c561-009 (2026-11-22) after the copy changed its lines' relative indentation; uniform paste indent is not guaranteed. Use one bracketed statement whose continuation lines are all inside brackets (see the **Superseded** note under **Anti-pattern — multi-line `python3 -c '…'`** in `compose-operator-terminal-commands.mdc`).

- `grep -E 'metrics (scheduler: admit paused|admission:)'` and `grep 'metrics progress'` on the pipeline log printed **nothing** (hpcperfstats04 2026-11-23, d9): both lines were replaced by the once-a-minute `metrics census` line (`mem_gib=` / `admit=` / `jobs=` groups). Grep current `log_print(` text in the code first (see **Anti-pattern — grepping retired update_metrics heartbeat lines** in `compose-operator-terminal-commands.mdc`).

- LS6 monitor DEBUG block: **`prep rc=127`**, `build_static_bundle.sh: line 506: cmake: command not found` (c313-031 2026-11-23). cmake lives in `/opt/apps/cmake/<ver>/bin`, not on root's PATH. Node blocks add the newest one to PATH and print `cmake=` before the build (see **Anti-pattern — monitor DEBUG build on an LS6 node without `cmake` on root's PATH** in `compose-operator-terminal-commands.mdc`).

- "01 went down" read as a host reboot: the block grepped `journalctl -k -b -1` for OOM kills and found nothing, because `last -x` showed no reboot since 2026-10-26 (only the stack had stopped); `podman logs` of the old pipeline container saved 1 line (hpcperfstats01 2026-11-30). Check `uptime` / `last -x` first, search the current boot, and read container exit state with `podman inspect` (see **Anti-pattern — `journalctl -b -1` for a site that "went down"** in `compose-operator-terminal-commands.mdc`).

- Log-rate block with a hard-coded `hpcperfstats_pipeline_1` on a host whose pipeline was not started: `podman logs` printed one `Error:` line, `date: invalid date 'Error:'`, and the block reported `lines=1 lines_per_h=3600` (hpcperfstats04 2026-12-01). Find the container by name pattern, count only timestamped lines, and skip the rate when none (see **Anti-pattern — hard-coded pipeline container name in a log-rate block** in `compose-operator-terminal-commands.mdc`).

- Monitor soak RSS log started with `nohup … >rss.log 2>&1 &`: `nohup: ignoring input` landed on line 1, the `NR==1` slope awk used it as the start time, and the check printed `hours 498950 MiB_per_h 1.4e-06` (c313-031 2026-12-02). Start loggers with `</dev/null` and read only lines whose first field is the numeric timestamp (see **Anti-pattern — `nohup` notice read as the first sample of a node log** in `compose-operator-terminal-commands.mdc`).

- Archive check block run on the hpcperfstats01 host: `command -v zstd tar` printed only `/bin/tar`, the block went on, and every check logged `zstd: command not found`, `zt=127`, `ps=127 2 0` (2026-12-02). The same session's mount awk matched `$2 == "/hpcperfstats"` against the destination `/hpcperfstats/` and printed an empty host path, so a host `find` searched `/` instead of the data disk. Run `zstd` in the pipeline image, branch on each host tool before using it, and strip the trailing slash from mount destinations (see **Anti-pattern — host block assumes `zstd` and an exact mount destination** in `compose-operator-terminal-commands.mdc`).

- Detached `podman exec -d ... sh -c "$P >/tmp/place.log 2>&1"` where `$P` was `a && b && c || { echo FAIL; }`: the redirect bound only to the `{ ... }` group, so on success no log was created and `tail /tmp/place.log` said `No such file or directory` (hpcperfstats02 2026-12-02). Group the whole list before redirecting (see **Anti-pattern — redirect after an `&&`/`||` list** in `compose-operator-terminal-commands.mdc`).

- **`pgrep -f 'sync_timedb.py .[m]ain.' | head -1`** — hpcperfstats03 2026-08-19 hit leftover Manager PID 458; corrected ingest-pool-parent selector lives in **`compose-operator-terminal-commands.mdc`** (Podman-compose anti-patterns).
