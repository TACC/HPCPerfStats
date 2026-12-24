# Site host shell

Reference for the `operator-commands` skill: Host-side blocks: reboot vs stack stop, container exit state, host tools, container-to-host paths, device busy, TLS certificates. Read this file in full while a plan's `## Operator discovery` is `in progress`. Blocks keep their original command text: before pasting one, re-wrap any line over 68 characters and switch a `docker compose` form to `podman-compose -p hpcperfstats` (the rule `compose-operator-terminal-commands.md` is authoritative).

## Anti-pattern - production `.env` / `HPCPERFSTATS_SSL_CERTS_DIR` for proxy TLS (hpcperfstats04 2026-08-29)

Anti-pattern - production `.env` / `HPCPERFSTATS_SSL_CERTS_DIR` for proxy TLS (hpcperfstats04 2026-08-29): site TLS path is `proxy_ssl_source.device` in `docker-compose.yaml`. Do not require operators to `export HPCPERFSTATS_SSL_CERTS_DIR=…` or maintain a Compose `.env` for proxy startup (`no-production-env-for-ini-config.md`). PEMs materialize at container start via `resolve_proxy_ssl_certs_dir.py` in `proxy_entrypoint.sh`. Fail-closed `${VAR:?…}` also broke bare `compose down` when unset.

## Anti-pattern - bind only Let's Encrypt `live/hostname` or `rm -rf` on a symlink into it (hpcperfstats04 2026-08-29)

Anti-pattern - bind only Let's Encrypt `live/hostname` or `rm -rf` on a symlink into it (hpcperfstats04 2026-08-29): mount parent `/etc/letsencrypt` with optional `HPCPERFSTATS_SSL_CERTS_REL=live/hostname`; never bind the leaf alone (archive symlinks break). Never `rm -rf` paths that might be symlinks into `/etc/letsencrypt/live/...`. After renew: `podman-compose -p hpcperfstats restart proxy` (no image rebuild).

## Anti-pattern - `journalctl -b -1` for a site that "went down" (hpcperfstats01 2026-11-30)

The operator said 01 "went down", and the block looked for OOM kills in the previous boot (`journalctl -k -b -1`). `last -x` showed no reboot since 2026-10-26: only the stack had stopped, so `-b -1` was a clean poweroff a month earlier and the grep found nothing. `podman logs` of the old pipeline container also saved 1 line, because the container had already been removed.

| Do | Don't |
| --- | --- |
| Check `uptime` and `last -x reboot shutdown \| head -n 6` first; search the boot that covers the outage (`journalctl -k -b 0 --since -4d`) | Assume "down" means a host reboot and read `-b -1` |
| Read container exit state with `podman inspect <c> --format "$T"`, building `T` over short lines (`T="$T rc={{.State.ExitCode}}"`) for `OOMKilled`, `ExitCode`, `FinishedAt`; plus `podman events --since 72h --until 1s --filter event=died` | Rely on `podman logs` of a container that `up` may already have recreated |

## Anti-pattern - hard-coded pipeline container name in a log-rate block (hpcperfstats04 2026-12-01)

A lines-per-hour block ran `podman logs --timestamps hpcperfstats_pipeline_1` on a host whose pipeline was not started. `podman logs` printed one `Error:` line, the awk counted it as a log line, `date -d 'Error:'` failed twice, and the block printed `lines=1 lines_per_h=3600` as if it were a measurement.

| Do | Don't |
| --- | --- |
| Find the container first (`podman ps -a --format '{{.Names}}' \| grep -E '(^\|[_-])pipeline([_-][0-9]+)?$'`), print `container=` (or `NONE`), count only lines whose first field is a timestamp (`$1 ~ /^[0-9][0-9][0-9][0-9]-/`), send the rest to stderr as `skip:`, and call `date -d` only when the count is above 0 | Hard-code `hpcperfstats_pipeline_1`, count every line `podman logs` prints, or turn an error line into a rate |

## Anti-pattern - host block assumes `zstd` and an exact mount destination (hpcperfstats01 2026-12-02)

A block that checked moved `.tar.zst` files on the hpcperfstats01 host printed `command -v zstd tar` (only `/bin/tar` came back) and still ran `zstd -t` and `zstd -dc | tar -tvf -` in the background: every log read `zstd: command not found`, `zt=127`, `ps=127 2 0`. Earlier, `podman inspect` mounts were matched with `$2 == "/hpcperfstats"` while the destination is `/hpcperfstats/`, so the host path came back empty and a host `find` searched `/`. The site hosts have no `zstd`; the pipeline image does.

| Do | Don't |
| --- | --- |
| Run `zstd` / `tar` checks in the pipeline image: `I=$(podman inspect "$C" --format '{{.Image}}')`, then `podman run -d --rm --network none --user 0 --entrypoint bash -v "$T:/t:ro" -v "$O:/o" "$I" -c '...'` (add `,z` to both volumes when `getenforce` is `Enforcing`), writing one result line per file with `zt=` and `${PIPESTATUS[*]}` | Call `zstd` on a site host, or print `command -v` and carry on when it is missing |
| Branch on a host tool before using it (`if command -v X >/dev/null; then ...; else echo "NO X"; fi`; never `exit` in a paste block, it closes the operator's shell) | Treat `command -v` output as information only |
| Map a container path to the host with the trailing slash stripped (`{d = $2; sub(/\/$/, "", d)}`) and print `NOT FOUND` when nothing matched; a host path known from the operator (for example `/data/hpcperfstats_data/site_data/daily_archive` on hpcperfstats01) beats a lookup | Compare `$2` to `/hpcperfstats` exactly, or run `find` on an empty or guessed path |

## Anti-pattern - redirect after an `&&`/`||` list (hpcperfstats02 2026-12-02)

A detached placement ran `podman exec -d ... sh -c "$P >/tmp/place.log 2>&1"` with `P='a && b && c || { echo FAIL; rm -f part; }'`. A redirect binds to the last simple command or group only, so the log existed only when the `||` branch ran; on success the operator's `tail -f /tmp/place.log` failed with `No such file or directory`.

| Do | Don't |
| --- | --- |
| Group the whole list before redirecting: `sh -c "{ $P; } >/tmp/x.log 2>&1"`, and end the list with an explicit `echo OK` / `echo FAIL` so the log always gets a verdict line; test that the success path writes the log | Append `>log` after `a && b || c`, or test only the failure branch of a detached block |

## Anti-pattern - generated watch script with a continued `$( ... )` (hpcperfstats01 2026-12-04)

A block wrote `/tmp/rv/merge_watch.sh` with `printf '%s\n' '...' >"$F"`, one argument per script line, and two of those lines were `'C=$(podman ps --format "{{.Names}}" \'` and `'  | grep -E "(^|[_-])pipeline([_-][0-9]+)?$" | head -n 1)'`. The same text passed `bash -n` and ran on the dev host, but on 01 `watch bash /tmp/rv/merge_watch.sh` printed `line 10: syntax error near unexpected token ')'`: the generated script's line continuation did not survive the paste.

| Do | Don't |
| --- | --- |
| Resolve values such as the container name in the pasted block and write them into the generated script as a plain assignment (`"C=$C"`); give the generated script one complete command per line (short variables such as `L=`, `R=`, `P=` keep each line short), and run `bash -n "$F"` before `watch` starts it | Put a backslash continuation, a multi-line `$( ... )` or a regex ending in `$"` inside a `printf`-generated script |

## Anti-pattern - unguarded recovery block run on the wrong host (hpcperfstats01 2026-12-14)

A recovery block written for hpcperfstats02 (`podman rm` the exited pipeline, `podman rm -f` the stale web, then `podman-compose up -d --no-build --no-deps web pipeline`) was pasted on hpcperfstats01, where the pipeline was running and healthy. The `rm` lines were refused, but `up` recreated the running web and pipeline containers from 01's current image: an unplanned restart.

| Do | Don't |
| --- | --- |
| Wrap a state-changing block in `if [ "$(hostname -s)" = <HOST> ] && [ "$S" = exited ]; then ... else echo "SKIP host=... pipeline=..."; fi`, with `S` read from `podman inspect --format '{{.State.Status}}'` first; never `exit` (it closes the operator's shell) | Give a recovery block that only names its host in the prose label, or that runs `up` whatever state the containers are in |
| Remember that podman-compose `up` recreates a listed service's existing container, running or not | Treat `up -d <service>` as a no-op for a running service |

```bash
S=$(podman inspect --format '{{.State.Status}}' \
  hpcperfstats_pipeline_1 2>&1)
H=$(hostname -s)
if [ "$H" = hpcperfstats02 ] && [ "$S" = exited ]; then
  podman rm hpcperfstats_pipeline_1
  podman rm -f hpcperfstats_web_1
  podman-compose -p hpcperfstats up -d --no-build --no-deps \
    web pipeline
else
  echo "SKIP host=$H pipeline=$S"
fi
```

## Anti-pattern - plain `rm` in a root move loop (hpcperfstats02 2026-12-21)

A block that offloaded the oldest sealed `.tar.zst` days to the database disk ran `cp -p`, `cmp -s`, then `rm "$A/$f"` per file. Root's shell aliases `rm` to `rm -i`, so the first `rm` stopped at `remove regular file ...?` and the operator's `^C` ended the loop with that day copied twice. The same block's `xargs stat | awk '... {exit}'` printed `xargs: stat: terminated by signal 13`, which is harmless (awk stopped reading at the size cap).

| Do | Don't |
| --- | --- |
| Call `command rm -- "$path"` (no alias, no option parsing of the name); skip the copy when `cmp -s` already matches so a rerun resumes; send `xargs` stderr to `/dev/null` when `awk` exits early on purpose | Use bare `rm` in a host block run as root, or re-copy every file on a rerun |

```bash
A=/data/hpcperfstats_data/site_data/daily_archive
O=/data/hpcperfstats_db/archive_offload
mkdir -p "$O"
L=$(cd "$A" && ls -1 | grep -E "^20[0-9-]{8}\.tar\.zst$" | sort \
  | xargs stat -c "%s %n" 2>/dev/null | awk '{t += $1; print $2}
  t > 1.5e12 {exit}')
echo "$L" | wc -l
for f in $L; do
  { cmp -s "$A/$f" "$O/$f" || cp -p "$A/$f" "$O/$f"; } \
    && cmp -s "$A/$f" "$O/$f" && command rm -- "$A/$f" \
    && echo "moved $f" || { echo "STOP $f"; break; }
done | tail -n 4
df -h "$A" "$O" | tail -n 2
```

## Good - container path to host path (INI via `conf_parser` inside the container; trailing-slash-safe mount map)

Good - container path to host path (INI via `conf_parser` inside the container; trailing-slash-safe mount map):

```bash
DAILY_C=$(podman exec hpcperfstats_pipeline_1 python3 -c "import hpcperfstats.dbload.lib.conf_parser as c; print(c.get_daily_archive_dir_path())" 2>/dev/null | tail -n1)
MAP=$(podman inspect hpcperfstats_pipeline_1 --format '{{range .Mounts}}{{.Source}}|{{.Destination}}{{println}}{{end}}')
to_host() { echo "$MAP" | awk -F'|' -v p="$1" '{s=$1; d=$2; sub(/\/+$/,"",s); sub(/\/+$/,"",d)} d!="" && (p==d || index(p,d"/")==1) && length(d)>m {m=length(d); r=s substr(p,length(d)+1)} END{print r}'; }
DAILY_H=$(to_host "$DAILY_C"); echo "DAILY_C=$DAILY_C DAILY_H=$DAILY_H"; ls -ld "$DAILY_H"
```

## Anti-pattern - `/proc/diskstats` filtered to NVMe partitions (hpcperfstats02 2026-12-24)

`awk '/nvme1n[12]p1 /'` printed `0 0 0` for both partitions while the disk was busy: this host keeps the counters on other device rows. Read every row and print only the busy ones (the block below).

## Good - device busy from `/proc/diskstats` (no `iostat` / PSI needed)

Good - device busy from `/proc/diskstats` (no `iostat` / PSI needed):

```bash
sort -k3,3 /proc/diskstats | awk '{print $3, $6, $10, $13}' > /tmp/hps_ds1; sleep 10; sort -k3,3 /proc/diskstats | awk '{print $3, $6, $10, $13}' > /tmp/hps_ds2
join /tmp/hps_ds1 /tmp/hps_ds2 | awk '{rd=($5-$2)*512/1e7; wr=($6-$3)*512/1e7; u=($7-$4)/100; if (rd+wr>0) printf "%-14s read_MBps=%.1f write_MBps=%.1f util_pct=%.0f\n", $1, rd, wr, u}'
```
