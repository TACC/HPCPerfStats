# Monitor compute nodes

Reference for the `operator-commands` skill: Root shells on Vista / LS6 / Horizon nodes: unit and package names, build tools, debug shm, pasted Python and shell shapes, per-thread CPU. Read this file in full while a plan's `## Operator discovery` is `in progress`. Blocks keep their original command text: before pasting one, re-wrap any line over 68 characters and switch a `docker compose` form to `podman-compose -p hpcperfstats` (the rule `compose-operator-terminal-commands.md` is authoritative).

## Anti-pattern - scp to a dev-host directory that does not exist (Horizon c122-018 2026-12-07)

The campaign post-run printed `scp <archive> <host>:/data/HPCPerfStats/paper_data/campaign_v31fit/` before that directory existed. After the operator typed a password and a TACC token, scp failed with `dest open ".../campaign_v31fit/": Failure`, and the copy had to be repeated with another login.

| Do | Don't |
| --- | --- |
| Create the destination directory on the dev host before giving the copy command (the agent runs on the dev host: `mkdir -p <DIR>`), or give one connection that creates it and writes the file: `ssh <USER>@<HOST> "mkdir -p <DIR> && cat > <DIR>/<FILE>" < <ARCHIVE>`. Always name the dev-host user in the target (`<USER>@<HOST>`, the account the agent runs as on the dev host): the copy runs from a root shell on the node, where a bare host means `root@` | Give an `scp` to a new directory and assume it exists, or a target without the user; every connection to the dev host costs a password and a token |

## Anti-pattern - bare words like `failed` in a debug-daemon journal filter (LS6 c318-005, Vista c642-041 2026-12-21)

A diagnostic filtered `journalctl -u hpcperfstats` with `grep -E 'Started|...|failed'` on a node running the DEBUG RPM. The debug daemon logs every unread key each collect (`stats_active_slot:235: host_vm - zone_reclaim_failed -1`, `thp_split_page_failed`, ...), so `failed` matched key names and `tail -n 60` showed only that flood; the systemd start/stop lines and the daemon's own WARN/Config lines never reached the paste.

| Do | Don't |
| --- | --- |
| Take systemd lifecycle lines from the unit's systemd records (`journalctl -u hpcperfstats -o cat _COMM=systemd`, or `systemctl show -p ActiveEnterTimestamp,NRestarts,ExecMainStatus hpcperfstats`), and filter daemon lines with anchored phrases and an exclusion: `grep -vE 'stats_active_slot' \| grep -E 'Config:|WARN|PMU counters|ERROR'` | Bare words (`failed`, `error`, `start`) that occur inside DEBUG key names or per-key trace lines |

## Anti-pattern - a fixed checkout path in a node block (Vista i618-141 2026-12-06)

A joint-campaign visit block set `M=/root/taccstatstesting/HPCPerfStats/monitor` because an LS6 node had its checkout there (2026-11-23). On i618-141 the operator's freshly pulled checkout lived elsewhere, so the guard printed `grep: ...: No such file or directory` and `STOP: stale`, and the visit needed a second round trip. The checkout path differs per node and per operator.

| Do | Don't |
| --- | --- |
| Start the block with `M=$PWD` and say in the prose to paste it from the checkout's `monitor/` directory; keep the guard on a symbol of the needed commit (`grep -q <SYMBOL> $F && $F ... \|\| echo STOP: stale`) | Hard-code one node's checkout path (`/root/taccstatstesting/...`, `~/hpcperfstats/...`) into a block meant for every node of a type |

## Anti-pattern - `!` inside double quotes in a pasted block (c317-016 2026-12-05)

A per-reload RssAnon table built its awk program in double-quoted pieces such as `A="$A if (!b && s[i] >= r[k] - 5) b = v[i];"`. The operator's root shell is interactive, so bash history expansion replaced `!b`, `!a` and `!c` with the last commands starting with those letters (`beegfs-eventlistener.service disabled`, `alias python3=python3.9`, `cd hpcperfstats/monitor/`), and awk stopped with `syntax error`. The stub test missed it because a non-interactive `bash` has history expansion off.

| Do | Don't |
| --- | --- |
| Keep `!` out of double-quoted text: write `b == 0` for `!b` and `x != y` only inside single quotes; test a block with `bash -i` (or `set -o history; set -H`) as well as with `sed 's/^/  /'` | `"... !b ..."`, `"... !=..."` or any `!word` inside `"..."` in a block a person pastes |

## Anti-pattern - multi-line `if … then … else … fi` in a long node block (c122-018 2026-11-21)

A monitor correctness block wrapped prep and verify in `if timeout … $PREP …; then … else echo STOP …; fi`. After the copy and paste, bash reported `syntax error near unexpected token 'else'` and then `'fi'`, so nothing ran. The `else` branch's `echo "STOP prep failed rc=$?"` then ran on its own and printed the syntax error's status. The block also printed the `prep.log` tail and the newest fault report from an earlier run, which made the paste look like a real failed run. A compound statement fails as a whole when one of its lines is lost or altered in the copy. Artifact pickups by "newest file" read stale results.

| Do | Don't |
| --- | --- |
| One standalone statement per step: `timeout … >"$L/prep.log" 2>&1`, then `PRC=$?; echo "== prep rc=$PRC"`, then `test "$PRC" -eq 0 && … verify …` and `test "$PRC" -ne 0 && tail -n 20 "$L/prep.log"` | `if …; then …; else …; fi` spanning a long command in a pasted block |
| Clear the run's own logs at the start (`rm -f "$L/prep.log" "$L/verify.log"`), and pick results with `find "$R" -maxdepth 1 -newer "$L/start" -name …` | `ls -t "$R"/report_*.txt \| head -n 1` (picks an older run's file when this run wrote none) |
| First line prints a checkout check (`grep -q <new symbol> <file> && echo ok \|\| echo STOP`), so a partial or old paste shows | Starting the block with the run itself |

## Anti-pattern - monitor unit vs package vs binary name (LS6 c317-016 2026-11-17)

`systemctl is-active` prints `inactive` for a unit that does not exist, so `systemctl is-active hpcperfstatsd` reads like a stopped monitor on every node. The names differ by object:

| Object | Name | Source |
| --- | --- | --- |
| systemd unit | `hpcperfstats` (`hpcperfstats.service`) | `monitor/hpcperfstats.spec:117` |
| RPM package | `hpcperfstatsd` | `monitor/hpcperfstats.spec` `Name:` |
| binary / process | `/usr/sbin/hpcperfstatsd` | `src/hpcperfstats.service` `ExecStart` |
| Do | Don't |
| --- | --- |
| `systemctl status hpcperfstats --no-pager`, `journalctl -u hpcperfstats`, `rpm -q hpcperfstatsd`, `ps … \| grep '[h]pcperfstatsd'` | `systemctl is-active hpcperfstatsd` (unit not found reads as `inactive`); `rpm -q hpcperfstats` |

## Anti-pattern - monitor DEBUG build on an LS6 node without `cmake` on root's PATH (c313-031 2026-11-23)

`prepare_rpmbuild_ls6.sh --debug-build` stopped with `prep rc=127` and `./scripts/build_static_bundle.sh: line 506: cmake: command not found`. LS6 compute nodes keep cmake under `/opt/apps/cmake/<version>/bin` (3.21.3 and 3.24.2 on c313-031), and a root shell has neither it nor Lmod on PATH. The operator had to add it by hand and paste the block again.

| Do | Don't |
| --- | --- |
| In the node block, before the build: `CM=$(ls -d /opt/apps/cmake/*/bin 2>/dev/null \| sort -V \| tail -n 1)`, then `command -v cmake >/dev/null \|\| export PATH=$PATH:$CM`, then `echo "cmake=$(command -v cmake)"` so a missing cmake shows before the build | Assume a root shell on a compute node has the build tools the dev host has (`module load` does not work as root there) |

## Anti-pattern - `nohup` notice read as the first sample of a node log (c313-031 2026-12-02)

A monitor soak started its RSS logger with `nohup sh rsslog.sh "$P" >rss.log 2>&1 &`. `nohup` wrote `nohup: ignoring input` into `rss.log` before the first sample. The check block's slope awk took line 1 as the start (`NR==1{t=$1;…}`), so `t` was 0 and it printed `hours 498950 … MiB_per_h 1.4e-06`, which looks like a measurement.

| Do | Don't |
| --- | --- |
| Start background loggers with `</dev/null` (`nohup sh x.sh "$P" </dev/null >log 2>&1 &`), and have every reader take only lines whose first field is the timestamp: `A='$1 ~ /^[0-9]+$/ {if (!n++) {t=$1; a=$6}; e=$1; b=$6}'`, printing the sample count `n` with the rate | Take `NR==1` as the first sample, or compute a rate from a log that another process's notices can also write to |

## Anti-pattern - a Slurm job guard in a node block (SPR c512-122 2026-12-05)

A FLOP-weight node block guarded with `pgrep -x slurmstepd >/dev/null && { ok=0; echo "STOP: job"; }`. The operator ran it on a node held by their own allocation, so `slurmstepd` was present, the guard stopped every step and the four GEMM runs never started (`scalar rc=1` ... `z512 rc=1`, `list.log: No such file`). The node needed a second round trip. User 2026-12-05: the operator is responsible for reservations and node choice, not the block.

| Do | Don't |
| --- | --- |
| Guard only on what the block itself needs (checkout path, `gcc`, the script); state "idle or drained node" in the prose | `pgrep slurmstepd` / `squeue` guards, or an override variable the operator must set to get past one |

## Anti-pattern - per-thread CPU snapshot `join` with comm in both files (monitor node c122-018, 2026-11-05)

Anti-pattern - per-thread CPU snapshot `join` with comm in both files (monitor node c122-018, 2026-11-05): two `tid comm utime stime run_ns` snapshots joined on tid give `tid comm0 u0 s0 r0 comm1 u1 s1 r1`; the awk used `$6-$3` / `$7-$4` / `$8-$5` (comm minus utime, ...), so every rate was negative, the "hot" list was the idlest threads, and gdb/perf/strace targeted idle tids. `perf report … 2>/dev/null` then printed nothing with no reason shown. Same class applies to any host root shell or container. Corrected: keep comm out of the joined files (it may also contain spaces), read utime/stime after the `) ` of `stat` (fields 12/13 there), add comm after the join, and keep perf stderr:

```bash
snap() { for t in /proc/$PID/task/*; do echo "$(basename $t) $(sed 's/^.*) //' $t/stat | cut -d' ' -f12,13) $(cut -d' ' -f1 $t/schedstat)"; done; }
snap > "$OUT/t0.txt"; sleep 60; snap > "$OUT/t1.txt"
join <(sort "$OUT/t0.txt") <(sort "$OUT/t1.txt") | awk '{printf "%s utime_s_h=%.1f stime_s_h=%.1f run_s_h=%.1f\n", $1, ($5-$2)*0.6, ($6-$3)*0.6, ($7-$4)*6e-8}' | while read tid rest; do echo "$tid $(cat /proc/$PID/task/$tid/comm) $rest"; done | sort -t= -k4 -nr
```

## Anti-pattern - `perf report --sort tid` (perf on c122-018 EL10, 2026-11-05)

Anti-pattern - `perf report --sort tid` (perf on c122-018 EL10, 2026-11-05): `Unknown --sort key: 'tid'`. Corrected: `--sort pid,dso,sym` (perf's `pid` key is per thread).

## Anti-pattern - blaming a measurement tool for a CPU gap without an A/B (c122-018, 2026-11-05)

Anti-pattern - blaming a measurement tool for a CPU gap without an A/B (c122-018, 2026-11-05): a ~15x gap between a harness leg and a live process was blamed on `perf stat -p` and written into this rule. The A/B/A paste (120 s clean / 120 s with the same 8-event `perf stat -p` / 120 s clean: 8.7 / 9.3 / 8.1 core-s/h) disproved it. Corrected: before attributing overhead to an attached tool, run clean / attached / clean windows of equal length on the same PID and compare schedstat sums:

```bash
run() { cat /proc/$PID/task/*/schedstat | awk '{s+=$1} END {printf "%.0f\n", s}'; }
r0=$(run); sleep 120; r1=$(run); awk -v a=$r0 -v b=$r1 'BEGIN {printf "core_s_h=%.2f\n", (b-a)/1e9*30}'
```

## Anti-pattern - obsolete `tail -N` with several files (monitor canary c122-018 / c642-041 / i618-141, 2026-11-13)

Anti-pattern - obsolete `tail -N` with several files (monitor canary c122-018 / c642-041 / i618-141, 2026-11-13): `tail -3 /tmp/p1-prep.log /tmp/p1-rpmbuild.log` prints only `tail: option used in invalid context -- 3` on GNU coreutils 9 (EL9 / EL10): the `-N` shorthand is accepted only for a single file. The failed `prepare_rpmbuild_horizon.sh` log on c122-018 was therefore never shown and the step needed a second round trip. Corrected: always spell the count as `-n N` in pasted blocks.

```bash
tail -n 20 /tmp/p1-prep.log /tmp/p1-rpmbuild.log
```

## Anti-pattern - monitor debug-shm header read as line 1, or rates from `full` (monitor canary c122-018 / c642-041 / i618-141, 2026-11-13)

Anti-pattern - monitor debug-shm header read as line 1, or rates from `full` (monitor canary c122-018 / c642-041 / i618-141, 2026-11-13): every monitor sample payload starts with a newline (`stats_buffer.c` writes `"\n%f %s %s\n"`), so line 1 of `/dev/shm/hpcperfstatsd-debug/fast` / `full` is blank. Reading the timestamp with `FNR==1` / `head -n 1` gave an empty string: rates hit `awk: division by zero`, and an unbounded "wait for a new timestamp" loop compared two empty strings and hung for 2 h with the GEMM load still running. Separately, `full` is rewritten only every `sample_freq_slow` and `fast` only on the other ticks: README default 600 s / 30 s, but the canary nodes run `sample_freq_slow 60`, so each file refreshes every 60 s there. Read the installed `/etc/hpcperfstats/hpcperfstats.conf` (`sample_freq`, `sample_freq_slow`, `enable_slow_tier`) before assuming a cadence. Corrected: take the header from the first non-blank line, read `fast`, index only schema keys without `,R=S`, bound every wait and say when it timed out, and guard Δt = 0; stop any background load before Ctrl-C leaves it running:

```bash
SHM=/dev/shm/hpcperfstatsd-debug
fast_ts() { awk 'NF { print $1; exit }' "$SHM/fast"; }
wait_new() {
  t=$(fast_ts); i=0
  while [ "$(fast_ts)" = "$t" ] && [ $i -lt 120 ]; do
    sleep 1; i=$((i+1))
  done
  [ $i -lt 120 ] || echo "fast unchanged for 120 s (ts $t)"
}
snap() {
  awk -v want="$1" '
    FNR==NR { if ($1=="!host_cpu_hw") { n=0
                for (i=2;i<=NF;i++) { if ($i ~ /,R=S/) continue
                  n++; split($i,a,","); if (a[1]==want) k=n } }
              next }
    !h && NF { print "TS", $1; h=1; next }
    $1=="host_cpu_hw" && $3=="@fast" && k { print $2, $(3+k) }
  ' "$SHM/schema" "$SHM/fast"
}
wait_new; snap instr_retired
```

## Anti-pattern - multi-line `python3 -c '…'` in a pasted block (monitor correctness campaign c122-018 / c561-009 / c571-002, 2026-11-19)

Anti-pattern - multi-line `python3 -c '…'` in a pasted block (monitor correctness campaign c122-018 / c561-009 / c571-002, 2026-11-19): the operator's terminal pasted every line of the block with 2 leading spaces. Inside the single-quoted program, line 2 (`d = json.load(…)`) then started with spaces and Python stopped with `IndentationError: unexpected indent`, so the JSON summary never printed on all three nodes. The shell lines were unaffected, and the stub test had missed it because it ran the block from a file with no indent. Corrected: open the program with `if 1:` and indent every following line by 4 spaces. Any uniform paste indent then keeps the block valid. Test a block by also running it with `sed 's/^/  /'` applied:

```bash
test -n "$J" && python3 -c 'if 1:
    import json, sys
    d = json.load(open(sys.argv[1]))
    print(d["overall"], d["counts"])' "$J"
```

## Superseded (c561-009 2026-11-22)

Superseded (c561-009 2026-11-22): the `if 1:` form failed again with `IndentationError: unexpected indent` on a paste that changed the relative indentation of its lines (a nested `for` body), while the same block printed fine on another node. Uniform indent is not guaranteed. Corrected: write the program as `;`-separated statements on the first line and put every continuation line inside an open bracket, where Python ignores indentation. No `if`, no `for` block, no line that starts a statement. Test it as written, with `sed 's/^/  /'`, with leading spaces stripped, and with uneven indentation:

```bash
test -n "$J" && python3 -c 'import json, sys; d = json.load(
    open(sys.argv[1])); print(d["overall"], d["counts"],
    d["capability_slug"]); print("\n".join("%-8s %-16s %s %s" % (
    c["status"], c["name"], "-" if c["ratio"] is None
    else "%.3f" % c["ratio"], (c["reason"] or "")[:80])
    for c in d["checks"]))' "$J"
```
