# Valkey and RabbitMQ

Reference for the `operator-commands` skill: `valkey-cli -n N`, cache-key census, `rabbitmqctl` shapes. Read this file in full while a plan's `## Operator discovery` is `in progress`. Blocks keep their original command text: before pasting one, re-wrap any line over 68 characters and switch a `docker compose` form to `podman-compose -p hpcperfstats` (the rule `compose-operator-terminal-commands.md` is authoritative).

## Anti-pattern - `rabbitmqctl … 2>/dev/null` hides failures (hpcperfstats04)

Piping or redirecting `rabbitmqctl` / `rabbitmq-plugins` stderr to `/dev/null` yields empty pastes when the CLI fails (wrong user, node not ready, cookie mismatch) while `ss`/`netstat` listeners still print. Operators then cannot tell whether plugins/queues were queried.

| Do | Don't |
| --- | --- |
| Print `rabbitmqctl` stdout and stderr (`2>&1`), or omit redirects | `rabbitmqctl status 2>/dev/null \| head` |
| Prefer unfiltered `exec rabbitmq rabbitmqctl list_queues name messages consumers` | Assume empty CLI output means "no queues" |
| `exec rabbitmq rabbitmqctl …` as the container command | Wrap `rabbitmqctl` in `sh -lc` / `bash -lc` |

## Anti-pattern - `exec rabbitmq sh -lc 'rabbitmqctl…'` -> `not found` (hpcperfstats04 2026-08-11)

Login shells inside the `rabbitmq:*-management-alpine` image do not put `rabbitmqctl` on `PATH` (`/usr/sbin` / RabbitMQ sbin omitted). `exec rabbitmq sh -lc 'rabbitmqctl list_queues …'` prints `rabbitmqctl: not found`. Direct exec uses the image entrypoint PATH and works (may print a 60s CLI timeout banner, then the table).

| Do | Don't |
| --- | --- |
| `docker compose … exec rabbitmq rabbitmqctl list_queues name messages consumers` | `exec rabbitmq sh -lc 'rabbitmqctl …'` |
| `exec rabbitmq rabbitmqctl status` for node health | Assume wrapping `sh` preserves sbin `PATH` |

## Anti-pattern - `rabbitmqctl list_alarms` (hpcperfstats01 2026-08-25)

RabbitMQ 4.3.4 has no `list_alarms` CLI (`Command 'list_alarms' not found` / exit 64). Chaining it with `&&` after `rabbitmqctl status` short-circuits queues / conf.d / cgroup / mnesia probes. Alarms already appear under the `Alarms` section of `rabbitmqctl status`.

| Do | Don't |
| --- | --- |
| Read `Alarms` from `rabbitmqctl status` | `rabbitmqctl list_alarms` |
| Chain follow-up `list_queues` / `cat conf.d` / cgroup with `;` (or separate `exec`) so a failed CLI cannot hide later probes | `status && list_alarms && list_queues …` |

With the `rabbitmq:*-management-alpine` image, `rabbitmq-plugins list -e` should show `rabbitmq_management`. Absence of the management plugin means the non-management image is still running.

```bash
docker compose -p hpcperfstats -f docker-compose.yaml exec rabbitmq rabbitmqctl list_queues name messages consumers
```

## Anti-pattern - bare `valkey-cli` without `-n N`

Anti-pattern - bare `valkey-cli` without `-n N`: Django cache `valkey_location` often ends in `/1`. Bare `valkey-cli` (or `valkey-cli` without `-n`) defaults to DB0, which can be empty while DB1 has hundreds of `recent_host:*` keys. Always:

```bash
docker compose -p hpcperfstats -f docker-compose.yaml exec valkey sh -lc 'valkey-cli -n 1 DBSIZE; valkey-cli -n 1 --scan --pattern "recent_host:*" | wc -l; valkey-cli -n 1 --scan --pattern "recent_host:*" | head -5'
```

Resolve `N` from `valkey://…/N` in INI / Django settings when unsure.

## Anti-pattern - Valkey `job:v1` census after the in-process cutover

Anti-pattern - Valkey `job:v1` census after the in-process cutover: durable ingest/append/discover/day_close queues live in `.sync_timedb_job_store.json` and process heap. Django `[CACHE]` Valkey remains for web/listend only (`recent_host:*`, plots). Compose Valkey `volatile-lru` still matters for those TTL cache keys. Post-deploy only - a pre-deploy empty snapshot is a false negative.

## Failures recorded by the old lessons-learned rule

- `from …sync_timedb_job_queue import get_archive_members_redis_client` - `ImportError` (2026-08-30); that client is gone. Use `sync_timedb_archive_members_coord` / `SyncTimedbArchiveMembersStore`. Use `valkey-cli -n 1` (never bare `valkey-cli`) for Django/listend cache keys on DB1 (see bare `valkey-cli` without `-n N` in the `operator-commands` skill). Do not census `sync_timedb` via `job:v1` cache keys.
