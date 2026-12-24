---
paths:
  - "**/docker-compose.yaml"
  - "**/services-conf/rabbitmq_*.conf"
  - "**/services-conf/rabbitmq_vm_memory.conf"
  - "docs/how-to/operate/recover-rabbitmq.md"
  - "services-conf/rabbitmq_*.conf"
  - "services-conf/rabbitmq_*/**/*.conf"
  - "services-conf/rabbitmq_vm_memory.conf"
---
# RabbitMQ Memory Cgroup Contract

RabbitMQ compose mem_limit and vm_memory watermark must ship together with headroom

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

## Law

1. Compose `mem_limit` and `memswap_limit` on the `rabbitmq` service must both be set (canonical production: `96g`).
2. `vm_memory_high_watermark.absolute` in `services-conf/rabbitmq_vm_memory.conf` must be strictly below that cgroup limit (canonical: `64GiB` under `96g` - ~32 GiB headroom). Watermark is a publisher throttle, not a hard Erlang RSS ceiling.
3. Never ship absolute watermark equal to the cgroup wall - publishers must block before Erlang `binary_alloc` hits the hard limit.
4. Prefer absolute watermarks over relative so huge hosts cannot use 40% of all RAM.
5. After changing compose limits, the watermark conf, `ERL_FLAGS`, logging conf, or crash-dump knobs, recreate the `rabbitmq` service (`docker compose up -d --force-recreate rabbitmq` or podman equivalent). Canonical `ERL_FLAGS=+MBas aobf +MBlmbcs 512 +MHlmbcs 512` (address-order best fit + 512 KiB largest mbc for binary and heap allocators).
6. Do not "fix" quorum OOM / consume timeouts by converting durable monitor ingest queues to classic.
7. On hosts with less than 96 GiB RAM, lower mem_limit and watermark together.
8. Console logging: `services-conf/rabbitmq_logging.conf` must use `log.console.level = warning` (not `error`-only, which hides memory alarms; not `info`, which floods under thousands of publisher connections). Pin `log.connection.level` and `log.channel.level` to `error`. Canonical alarm check remains `rabbitmqctl status` -> Alarms.
9. Crash dumps: rabbitmq compose must set `ERL_CRASH_DUMP_SECONDS=0` and `ulimits.core: 0` so production OOMs do not write `erl_crash.dump` / OS cores (one-off debug override only - see `docs/how-to/operate/recover-rabbitmq.md`).
10. Stale mnesia: preserve/extract `rabbit@*` dirs; never delete without explicit OK. When the node is down, use `sh -c` conf.d/cgroup/mnesia diagnostics - do not assume cookie mismatch first.
11. Pipeline memory scream: supervisord program `rabbitmq-watcher` (`hpcperfstats/rabbitmq_watcher.py`) polls management `/api/nodes` every 5 minutes, always logs a line prefixed `[rabbitmq-watcher]`, and inserts literal `ERROR` when `mem_used` is at/above 40 GiB and at each +10 GiB band (50/60/...). Soft-fails on HTTP errors without ERROR paging. Recreate pipeline after shipping. Does not replace `rabbitmqctl status` Alarms.
12. Quorum WAL: compose mounts `services-conf/rabbitmq_quorum_wal.conf` at `/etc/rabbitmq/conf.d/27-quorum_wal.conf` with `quorum_queue.wal_max_size_bytes = 64000000`. Ra waits at most 60 s (fixed `AWAIT_TIMEOUT`) at boot for the segment writer to flush the replayed WAL; the 512 MiB default failed boot after deploys (hpcperfstats01/02 2026-12). Use the `quorum_queue.*` key: `raft.wal_max_size_bytes` does not reach the quorum_queues Ra system on 4.3+. Do not raise it back, and do not tune `segment_max_entries`.
13. Disk limit: `scripts/lib/rabbitmq_disk_limit.sh`, called by both rebuild scripts, writes `disk_free_limit.absolute` to `services-conf/rabbitmq_site/disk_limit.conf` (site-sized, gitignored) and applies it live. The value is the broker tier of `archive_space_budget`, so the broker blocks publishers and node spools keep the samples before the disk is full. Never fall back to the built-in 50 MB.
14. The pipeline container mounts `rabbitmq_messages` read-only at `/mnt/rabbitmq-data` only to measure its bytes; nothing in the pipeline may write there or read message contents.

## Operator verification

- Prefer `docker compose exec rabbitmq rabbitmqctl status` - read Alarms and Memory sections.
- Confirm cgroup: `memory.max` is numeric (not `max`) and matches the compose limit.
- Do not use `rabbitmqctl list_alarms` on RabbitMQ 4.4.x, the pinned image (command does not exist) - see `.claude/rules/compose-operator-terminal-commands.md`.
- Recovery playbook: `docs/how-to/operate/recover-rabbitmq.md`.
- Watcher correlation: `docker compose logs pipeline 2>&1 | grep '\[rabbitmq-watcher\]'`.

## Regression tests

- `test_docker_compose_rabbitmq_vm_memory_cap_is_96gib` asserts compose `96g` limits + 64GiB watermark + docs sync.
- `test_docker_compose_rabbitmq_sets_erl_flags_allocator_tuning` asserts `ERL_FLAGS=+MBas aobf +MBlmbcs 512 +MHlmbcs 512` + docs sync.
- `test_docker_compose_rabbitmq_logging_warning_not_info` asserts warning console + connection/channel error.
- `test_docker_compose_rabbitmq_disables_crash_dumps` asserts `ERL_CRASH_DUMP_SECONDS=0` + `core: 0`.
- `test_docker_compose_stateful_service_stop_grace_periods` asserts `stop_grace_period: 60m` on `rabbitmq`, `db` and legacy `db_pg18`, `20m` on `valkey`, plus the `docs/reference/compose-services.md` table.
- `test_docker_compose_rabbitmq_caps_quorum_wal_size` asserts the 27-quorum_wal mount, the 64000000 value and the docs row.
- `test_rabbitmq_disk_limit.py` asserts the limit's size, its file, the live apply and that a failure never stops a rebuild.
- `test_operator_rabbitmq_recovery_runbook_exists` asserts preserve/extract runbook.
- `test_rabbitmq_watcher.py` + supervisord tests assert 5 min / 40 GiB / +10 GiB scream + GIL program wire.

## Overlap

- `.claude/rules/readme-installation-sync.md` / `docs/reference/compose-services.md` (rabbitmq section) - operator wording for limits.
- `.claude/rules/compose-required-for-data-services-changes.md` - RabbitMQ wiring changes.
- `.claude/rules/compose-operator-terminal-commands.md` - rabbitmqctl paste shapes.
- `.claude/rules/runtime-resource-and-metrics-safety.md` - broader resource safety.
