# Recover RabbitMQ

This page diagnoses and recovers the `rabbitmq` broker while keeping its data.
It is for operators; use it after an Erlang `binary_alloc` OOM, a storm of quorum consume errors 541, or when `rabbitmqctl` reports node not running.

> [!WARNING]
> Never delete mnesia or message-store data, including a `rabbit@<ID>` tree that looks orphaned, without an explicit written OK from the owner.
> Never convert durable monitor ingest queues (`stampede3` and the other `rmq_queue` names) to classic to clear errors.

## Prerequisites

- The broker settings in [Compose services](../../reference/compose-services.md#rabbitmq): the 96g cgroup, the 64GiB watermark (a publisher throttle, not a hard RSS ceiling), `warning` console logs, crash dumps off, the static node name, and the `rabbitmq-watcher` program.
- Alarms come from `rabbitmqctl status`; `rabbitmqctl list_alarms` does not exist on 4.4.x.

## Diagnose a node that is not running

`epmd` can still answer while Erlang is down, so check configuration, cgroup and mnesia before you suspect a cookie mismatch.

To read them in one paste:

```bash
podman-compose -p hpcperfstats exec rabbitmq sh -c '
echo === conf.d ===
for f in /etc/rabbitmq/conf.d/*.conf; do
  echo "---- $f ----"; cat "$f"
done
echo === cgroup ===
G=/sys/fs/cgroup
echo CGROUP_MAX=$(cat $G/memory.max 2>/dev/null \
  || cat $G/memory/memory.limit_in_bytes)
echo CGROUP_CUR=$(cat $G/memory.current 2>/dev/null \
  || cat $G/memory/memory.usage_in_bytes)
echo === mnesia ===
du -sh /var/lib/rabbitmq/mnesia/* 2>/dev/null | sort -h | tail -20
echo === nodename ===
echo $RABBITMQ_NODENAME; hostname
'
```

Expect `CGROUP_MAX` to be the numeric 96g (`103079215104`), the watermark `64GiB`, and console logging `warning` (not `info`, not `error` only).

## Preserve and extract stale `rabbit@*` directories

After container recreates, `/var/lib/rabbitmq/mnesia/` can hold several `rabbit@<ID>` trees beside `rabbit@rabbitmq-prod`.
The static node name stops new orphans; the old ones stay until an authorized cleanup.

To keep them safe:

1. Inventory every tree with `du -sh` (the `mnesia` section above) and treat each one as preserve.
2. Copy the trees off the volume, to a host bind or a tarball, before any offline work.
3. Extract and inspect only the copy, offline.
4. Never delete a unique production copy without explicit OK, including hex node-name directories left by past hostname changes.

## Recreate the broker and check consume

To recreate `rabbitmq` and confirm that `listend` consumes again:

1. Recreate the broker and read its status:

   ```bash
   podman-compose -p hpcperfstats up -d --force-recreate rabbitmq
   podman-compose -p hpcperfstats exec rabbitmq rabbitmqctl status
   ```

   Check Alarms and memory against the 64 GiB watermark.

2. Filter the pipeline AMQP lines; `listend` must reach consume, not only `Starting Connection`:

   ```bash
   podman-compose -p hpcperfstats logs pipeline 2>&1 \
     | grep -E -e 'AMQP quorum consume-setup|Begin+ing Consume' \
       -e 'Starting Connection|timed out consuming' \
     | tail -80
   ```

   While the broker is down, `listend` waits before its consumers start (`listend broker_wait`) or, once running, retries with a growing per-consumer backoff.
   `Starting Connection` and `Error establishing RabbitMQ connection` print at most once per `AMQP_RECONNECT_LOG_INTERVAL_S` across all consumers; `suppressed_n=` counts the attempts not printed ([error and broker lines](../../reference/listend-state-machine.md#section-5-error-and-broker-lines)).

3. Read the newest `listend census` lines; they print once a minute:

   ```bash
   podman-compose -p hpcperfstats logs pipeline 2>&1 \
     | grep -F 'listend census' | tail -n 5
   ```

   Expect `consuming=k/n` with `k` equal to `n`, and `consumed_total=` and `archived_total=` rising between lines while monitors send.
   `reconnect_total=` rising on every line means the consumers keep reconnecting ([listend census](../../reference/listend-state-machine.md#section-4-listend-census)).

4. Follow the memory trajectory; the watcher logs `mem_used` every 5 minutes and prints `ERROR` at 40 GiB and every +10 GiB above it:

   ```bash
   podman-compose -p hpcperfstats logs pipeline 2>&1 \
     | grep '\[rabbitmq-watcher\]' | tail -40
   ```

After an OOM, no new `Crash dump is being written to: .../erl_crash.dump` line appears, because dumps are off.
To recreate `pipeline` after a watcher change, see [Upgrade the stack](upgrade-the-stack.md#recreate-the-pipeline-after-a-supervisord-change).

## Capture a one-off crash dump

To capture one dump for debugging:

1. In a local compose override, unset `ERL_CRASH_DUMP_SECONDS`, and remove `ulimits.core: 0` if you also need an OS core.
2. Recreate `rabbitmq` and capture the dump.
3. Restore the production compose and recreate `rabbitmq` again.

## Troubleshooting

### The broker logs BOOT FAILED after a deploy

At boot Ra replays every quorum write-ahead log file and waits a fixed 60 s for its segment writer to flush them.
When the replay takes longer, the broker logs `BOOT FAILED` with `{timeout,{gen_server,call,[ra_log_segment_writer,await,60000]}}` and exits; `restart: always` starts it again until a boot finishes.
Publishers and `listend` wait meanwhile, so the ingest queue holds a backlog once the broker is up.
`services-conf/rabbitmq_quorum_wal.conf` caps the log at `quorum_queue.wal_max_size_bytes = 64000000` ([broker settings](../../reference/compose-services.md#broker-settings)).
A broker that last ran without that cap can still replay a larger log once, on its first boot with the cap.

To count the failed boots in the broker log:

```bash
podman-compose -p hpcperfstats logs rabbitmq 2>&1 \
  | grep -c -e 'BOOT FAILED' -e 'ra_log_segment_writer,await'
```

Let `restart: always` finish the replay.
Do not delete the `quorum/` directory under `/var/lib/rabbitmq/mnesia/` to speed up a boot: it holds the quorum queue messages.

### Every publisher is blocked by a disk alarm

The free space of the broker's filesystem is below `disk_free_limit` ([Disk limit](../../reference/compose-services.md#disk-limit)).
Nodes keep their samples in their own spool meanwhile, and the broker accepts them again by itself once the space is back.

To read the free space, the limit and the alarm:

```bash
podman-compose -p hpcperfstats logs pipeline 2>&1 \
  | grep 'rabbitmq-watcher.*disk_alarm=' | tail -n 3
```

Free space on that filesystem.
Do not lower the limit to clear the alarm: a full disk stops the broker itself.

## Related

- [Compose services: rabbitmq](../../reference/compose-services.md#rabbitmq)
- [Upgrade the stack](upgrade-the-stack.md#recreate-the-broker-after-a-config-change)
- [Verify listend after a deploy](verify-listend.md)
- `.claude/rules/rabbitmq-memory-cgroup-contract.md`
