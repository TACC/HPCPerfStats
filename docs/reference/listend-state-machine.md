# listend state machine

This page lists the steps a monitor message takes through `listend.py`, the thread roles that run them, and every operator log line and token listend prints.
It is for listend developers and for operators reading the listend census and the listend deploy smoke report.

The companion pages are the [sync_timedb state machine](sync-timedb-state-machine.md) and the [update_metrics state machine](update-metrics-state-machine.md).

Code:

- `hpcperfstats/listend.py` (consumers, archive pool, idle monitor, census, boot and exit)
- `hpcperfstats/dbload/lib/listend_db_ingest.py` (live DB ingest pool, off unless `listend_db_ingest_enabled`)
- `hpcperfstats/dbload/lib/daemon_telemetry.py`, `daemon_last_exit.py` (shared telemetry helpers)

## Section 1 Message steps

| Step        | What happens                                                                                                                                                                                                                                                                 | Thread role                         |
| ----------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------- |
| Boot        | single-instance flock, last-exit record, archive pool and live DB pool start, broker wait, AMQP consumers start                                                                                                                                                              | `main`                              |
| Connect     | each consumer opens its connection, declares or attaches its quorum queue and starts consuming                                                                                                                                                                               | `amqp-consumer-N`                   |
| Receive     | a delivery is peeked for its host and enqueued to the archive worker that owns the host                                                                                                                                                                                      | `amqp-consumer-N`                   |
| Archive     | the payload is appended to the host's `current` file; duplicate samples are skipped; a `$` line rotates the file, and so does a sample whose local day differs from the day of the segment's digit name (the new segment starts with the schema of the host's last live `$`) | `archive-N`                         |
| Ack         | the delivery is acked after a durable append, or nacked (requeue) on error or backpressure                                                                                                                                                                                   | `archive-N`                         |
| Recent host | the host's `recent_host` and `monitor_identity` Valkey keys are written                                                                                                                                                                                                      | `recent-host-worker`                |
| Live DB     | with live DB ingest on, the appended range is parsed and written to `host_data`                                                                                                                                                                                              | `listend-db-N`, `ingest-write-pool` |
| Census      | one `listend census` line every `IDLE_CHECK_INTERVAL`, one consume and queue-depth line every `MESSAGE_WINDOW_SECONDS`                                                                                                                                                       | `idle-monitor`                      |
| Exit        | SIGTERM sets a flag; the main loop stops the consumers, drains the pools and records the exit                                                                                                                                                                                | `main`                              |

`LISTEND_THREAD_ROLES` lists the role families; `N` is the worker index.
Each family logs `listend thread_start role=<family>` once per process, at its first thread.

## Section 2 Boot and exit

`LISTEND_LAST_EXIT` keeps `{archive_dir}/.listend_last_exit.json` behind a sidecar flock: `running` at boot, `stopping` when shutdown starts, `exited` with the code and reason at the end.
A second process that exits on `listend is already running` never holds the flock and writes nothing.

Before it starts any AMQP consumer, `main` waits for the broker: it opens and closes one connection every `BROKER_PROBE_INTERVAL_S` until the broker accepts.
The wait has no deadline, because listend has nothing to do without the broker; SIGTERM ends it within one probe and exits 143 with no consumer started.
While the broker refuses, listend logs `listend broker_wait waited_s= attempts= suppressed_n= error_type= error=` at most once per `BROKER_WAIT_LOG_INTERVAL_S` (`suppressed_n=` counts the refused attempts not logged); when it accepts, one `listend broker_ready waited_s= attempts=` line.
The `BOOT_READY_WAIT_S` window for `boot_ready` starts after `broker_ready`, so the per-consumer start stagger runs against an accepting broker.

Exit codes:

| Exit                                  | Code | Reason        |
| ------------------------------------- | ---- | ------------- |
| SIGTERM (supervisord stop or restart) | 143  | `shutdown`    |
| KeyboardInterrupt                     | 0    | `interrupted` |
| Uncaught exception                    | 1    | `error`       |

The next boot classifies the record it found as `previous_exit=`:

| Value          | Meaning                                                                                          |
| -------------- | ------------------------------------------------------------------------------------------------ |
| `clean`        | the last process recorded `exited`; `exit_code=`, `exit_reason=` and `drain_s=` carry its record |
| `crashed`      | the record still said `running`: the process died without its shutdown path                      |
| `drain_killed` | the record said `stopping`: the process was killed during shutdown (supervisord `stopwaitsecs`)  |
| `none`         | no record, or one this code cannot read                                                          |

## Section 3 Operator log lines

All lines carry the `[listend:<role>]` prefix.

- `listend boot_ready pid= process_id= build= abi= gil= queue= consumers= consuming=k/n prefetch= archive_threads= db_ingest=on|off db_workers= codon_parse=enabled|disabled backpressure= valkey= previous_exit= exit_code= exit_reason= drain_s=` once per process, when every consumer is consuming or `BOOT_READY_WAIT_S` after `broker_ready` with `consuming=` below `consumers=`.
  `codon_parse=` is present only with `db_ingest=on`: the `status=` word of the Codon bridge's `codon_parse status=` line, so `enabled` means the live DB parse threads run the Codon parse path and `disabled` means the CPython twin.
- `listend broker_wait waited_s= attempts= suppressed_n= error_type= error=` and `listend broker_ready waited_s= attempts=` around the boot broker wait ([section 2](#section-2-boot-and-exit)).
- `listend thread_start role=<family>` once per role family per process.
- `listend census` every `IDLE_CHECK_INTERVAL` (tokens in [section 4](#section-4-listend-census)); `listend census census_error=<Type>` when building the line raised.
- `Messages consumed in the last 10 minutes: ...; messages waiting to be consumed: ...` every `MESSAGE_WINDOW_SECONDS`, with the archive and live DB suffix groups.
- `ACTION_REQUIRED kind=<kind> ...` on the existing line of each terminal state in `LISTEND_ACTION_REQUIRED_KINDS`:

| Kind                        | Line                                                                                                                |
| --------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| `archive_write_failed`      | archive nack for an operator errno (`ARCHIVE_OPERATOR_ERRNOS`: disk full, quota, permission, read-only file system) |
| `queue_declare_rejected`    | queue declare refused with 404 or 406, which closes the channel                                                     |
| `archive_pool_start_failed` | the archive pool did not start                                                                                      |
| `db_pool_start_failed`      | the live DB ingest pool did not start                                                                               |

Error lines of those paths carry `error_type=<class>`.

## Section 4 listend census

`listend census uptime_s= census_gap_s=` then:

| Token                                                        | Meaning                                                                                                                                                                                                                                 |
| ------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `<name>_total=` for each `_LISTEND_TOTAL_KEYS` name          | process-lifetime counts: `consumed`, `archived`, `acked`, `nack_error`, `nack_backpressure`, `dup_skipped`, `stale_unarchived`, `rotate`, `archive_err`, `valkey_write`, `valkey_drop`, `db_submit`, `reconnect`; a restart resets them |
| `db_ok_total=` `db_err_total=` `db_drop_total=`              | live DB ingest outcomes and queue drops (0 with live DB ingest off)                                                                                                                                                                     |
| `db_parse_err_total=`                                        | live samples whose parse raised; each stays out of `host_data` until sync_timedb ingests its archived segment (0 with live DB ingest off)                                                                                               |
| `consuming=k/n`                                              | consumers that started consuming / consumer sessions                                                                                                                                                                                    |
| `alive=consume:,archive:,db:`                                | live threads / started threads per pool                                                                                                                                                                                                 |
| `busy_idle_s=consume:,archive:,db:`                          | seconds a pool with work waiting has gone without finishing any (0 when it has no work)                                                                                                                                                 |
| `recent_host_idle_s=` `last_msg_age_s=` `last_rotate_age_s=` | seconds since the last Valkey write, message and rotation (`-` before the first)                                                                                                                                                        |

`census_gap_s=` above a few `IDLE_CHECK_INTERVAL` means the idle monitor was blocked; the totals tell a quiet broker (`consumed_total` flat, `last_msg_age_s` rising) from a stuck pool (`busy_idle_s` rising).

## Section 5 Error and broker lines

The deploy smoke (`tests/listend_smoke/`) grades these lines.
A healthy listend logs none of the error lines.
All consumers share one `Starting Connection` line and one `Error establishing RabbitMQ connection` line per `AMQP_CONNECT_ERROR_LOG_INTERVAL_S`; each line's `suppressed_n=` counts the attempts or failures not logged.
Each consumer keeps its own reconnect backoff: a 541, a peer reset or handshake timeout, or any pika `AMQPConnectionError` (refused, closed by the broker) doubles its sleep from `AMQP_RECONNECT_BACKOFF_INITIAL_SECONDS` up to `AMQP_RECONNECT_BACKOFF_CAP_SECONDS`, and the sleep resets once the consumer has consumed for `AMQP_RECONNECT_STABLE_CONSUME_SECONDS`.

| Line                                                                                             | Meaning                                                                                                        |
| ------------------------------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------- |
| `Starting Connection` (`suppressed_n=`), `listend amqp consumer=<i> prefetch= frame_max= queue=` | a consumer connects and binds; a second bind of the same consumer in one process is a rebind                   |
| `Beginning Consume from queue:`                                                                  | the consumer started consuming                                                                                 |
| `Error establishing RabbitMQ connection` (`error_type=`, `suppressed_n=`)                        | consumers could not connect; one line per `AMQP_CONNECT_ERROR_LOG_INTERVAL_S`                                  |
| `Error while consuming from RabbitMQ:`                                                           | the consume loop raised and the consumer reconnects                                                            |
| `AMQP quorum consume-setup timeout (541):`, `AMQP peer reset / stream lost`                      | the broker failed consume setup or the stream; the consumer reconnects                                         |
| `AMQP reconnect requested (channel/connection dead):`                                            | a dead channel or connection was found; the consumer reconnects                                                |
| `Error processing message; leaving on server`                                                    | the archive write failed and the message was nacked                                                            |
| `unknown delivery tag`, `threadsafe basic_ack failed:`, `add_callback_threadsafe ack failed:`    | an ack or nack did not reach the broker                                                                        |
| `Failed to nack message after processing error:`                                                 | the nack after an archive error failed                                                                         |
| `Failed to get queue depth via management API:`                                                  | the broker probe failed; the `MESSAGE_WINDOW_SECONDS` line says `waiting to be consumed: n/a`                  |
| `listend dup_samples skipped= ... stale_unarchived=`                                             | redelivered duplicate samples and stale items of the last window, logged only when non-zero                    |
| `ERROR: listend db ingest worker dead; respawning index=`                                        | a live DB worker thread died and was replaced                                                                  |
| `ERROR: listend db ingest submit failed host=`                                                   | a payload could not be queued for the live DB pool                                                             |
| `WARN: listend db ingest sample parse failed host= error_type= error= suppressed_n=`             | a live sample's parse raised; at most one line per `PARSE_ERROR_LOG_INTERVAL_S` across the parse threads       |
| `listend db ingest queue_max_gb clipped`                                                         | the live DB queue budget was clipped at boot                                                                   |
| `WARN: estimated Django PG slot peak`                                                            | the boot Postgres slot estimate exceeds the server budget                                                      |
| `listend is already running`                                                                     | a second listend found the flock held and exited                                                               |
| `[rabbitmq-watcher] ... mem_used_gib=`                                                           | broker memory every `POLL_INTERVAL_S`; `[ERROR threshold_gib=N]` marks a crossed band                          |
| `[rabbitmq-watcher] fetch_failed reason=`                                                        | the watcher could not read broker memory                                                                       |
| `BOOT FAILED`, `ra_log_segment_writer,await` (rabbitmq container log)                            | a broker boot step failed (a Ra WAL replay past its fixed await) and `restart: always` starts the broker again |

### Section 5.1 Deploy smoke checks

The deploy smoke grades each tier's listend log, the broker queue capture and the read-only facts with the checks in `tests/listend_smoke/checks.py` and writes `listend_t<N>/report.json` (`python3 -m listend_smoke.analyze`).
The line and token table is `tests/listend_smoke/signatures.py`; the component registry and the thresholds named below are in `tests/listend_smoke/components.py`.
A check that cannot read its input is `skipped`, never a pass; a T0 that ends before the first census is `skipped` with the `too-early` tag.

| Check                             | Tiers  | Fails (or warns) on                                                                                                                                                                                                                                                                                                        |
| --------------------------------- | ------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `LISTEND-BOOT-READY`              | T0     | `boot_ready` with `consuming=` below `consumers=`, or no `boot_ready` `BOOT_READY_FAIL_S` after `broker_ready` (the first listend line without one; the fail names the `broker_wait` lines when the broker still refuses)                                                                                                  |
| `LISTEND-ONE-INSTANCE`            | all    | two or more `listend is already running` lines (warn: one)                                                                                                                                                                                                                                                                 |
| `LISTEND-PREVIOUS-EXIT`           | T0     | the process before the deploy `crashed` or exited 1 (warn: `drain_killed` or another code)                                                                                                                                                                                                                                 |
| `LISTEND-LAST-EXIT-RECORD`        | all    | the last-exit record missing, invalid, or not `running` for the live pid                                                                                                                                                                                                                                                   |
| `LISTEND-T0-ROLES`                | T0     | a required role family logs no `thread_start`, or logs it more often than the window has processes                                                                                                                                                                                                                         |
| `LISTEND-CONFIG`                  | T0     | `frame_max=` other than `FRAME_MAX`, or a consumer prefetch that differs from `boot_ready` (warn: the Postgres slot and queue budget clip lines)                                                                                                                                                                           |
| `LISTEND-T0-PSYCOPG-IMPL`         | T0     | the boot `python_abi` line of the free-threaded process reports `psycopg_impl=python` or `absent` (warn: on a GIL process)                                                                                                                                                                                                 |
| `LISTEND-ARCHIVE-POOL`            | all    | an archive pool start failure, other than two archive threads per consumer, or fewer alive than started                                                                                                                                                                                                                    |
| `LISTEND-DB-POOL`                 | T0     | a live DB pool start failure, or a pool line that disagrees with `db_ingest=`                                                                                                                                                                                                                                              |
| `LISTEND-QUEUE-DECLARE`           | all    | `queue_declare_rejected`, or a broker queue type other than quorum                                                                                                                                                                                                                                                         |
| `LISTEND-CONSUMING`               | all    | `consuming=` below the consumer count on `CONSUMING_SHORT_CENSUS` census lines in a row                                                                                                                                                                                                                                    |
| `LISTEND-BROKER-BOOT`             | T0     | a `BOOT FAILED` or `ra_log_segment_writer,await` line in the rabbitmq container log (warn: a restart with neither; n/a when the container predates the pipeline StartedAt by more than `BROKER_RECREATE_SLACK_S`)                                                                                                          |
| `LISTEND-BROKER-CONSUMERS`        | all    | the ingest queue's broker consumer count differs from listend's                                                                                                                                                                                                                                                            |
| `LISTEND-BROKER-UNCONSUMED`       | all    | a queue with ready messages and no consumer other than a measurement campaign queue (`CAMPAIGN_QUEUE_SUFFIX`; warn: one above `CAMPAIGN_QUEUE_READY_WARN` ready)                                                                                                                                                           |
| `LISTEND-CONSUME-PROGRESS`        | all    | nothing consumed while the broker holds ready messages                                                                                                                                                                                                                                                                     |
| `LISTEND-CONSUME-STALL`           | all    | `busy_idle_s` consume above `CONSUME_IDLE_FAIL_S`, or `last_msg_age_s` above `LAST_MSG_FAIL_S` with ready messages                                                                                                                                                                                                         |
| `LISTEND-BROKER-BACKLOG`          | all    | messages waiting above `WAITING_FAIL_CONSUME_S` seconds of the line's own consume rate (any waiting when nothing was consumed), or `archive_q_depth` above `ARCHIVE_Q_DEPTH_FAIL`, on two 600 s lines in a row, or (T1, T2) the ingest queue's ready count grew since the previous tier                                    |
| `LISTEND-ARCHIVE-STALL`           | all    | `busy_idle_s` archive above `ARCHIVE_IDLE_FAIL_S`                                                                                                                                                                                                                                                                          |
| `LISTEND-ARCHIVE-PROGRESS`        | all    | nothing archived while messages were consumed, or a rising `archive_err_total`                                                                                                                                                                                                                                             |
| `LISTEND-DUP-RATIO`               | all    | duplicate or stale-unarchived share of consumed above `DUP_RATIO_FAIL`                                                                                                                                                                                                                                                     |
| `LISTEND-ACK`                     | all    | `unknown delivery tag` or ack scheduling failure lines, acks outrunning archived plus duplicates, or archived rising with acks flat                                                                                                                                                                                        |
| `LISTEND-UNACKED-PINNED`          | all    | broker unacked at consumers x prefetch at this and the previous tier (warn: this tier only)                                                                                                                                                                                                                                |
| `LISTEND-NACK`                    | all    | `Error processing message` lines, `ACTION_REQUIRED kind=archive_write_failed` or a rising `nack_error_total`                                                                                                                                                                                                               |
| `LISTEND-ROTATION`                | T1, T2 | `last_rotate_age_s` above `ROTATE_AGE_FAIL_S`, or messages flowed with no rotation                                                                                                                                                                                                                                         |
| `LISTEND-ROTATION-SEGMENTS`       | T2     | newest hosts with no digit segment, or a rising `rotate_total` with no unlinks logged                                                                                                                                                                                                                                      |
| `LISTEND-VALKEY`                  | all    | `valkey=err` at boot, a rising `valkey_drop_total`, `recent_host_idle_s` above `RECENT_HOST_IDLE_FAIL_S`, or no write while messages flowed                                                                                                                                                                                |
| `LISTEND-VALKEY-FACTS`            | all    | a Valkey key family short of `recent_host` by more than `VALKEY_DEFICIT_FAIL_FRAC`, or fresh `current` files without a fresh `recent_host` above `RECENT_HOST_JOIN_FAIL_FRAC` (warn: below it; a host whose `current` file predates StartedAt does not count, since the redeploy's Valkey restart emptied its key)         |
| `LISTEND-LIVE-DB-SUBMIT`          | all    | submit failures, `busy_idle_s` db above `DB_IDLE_FAIL_S`, drops above `DB_DROP_FAIL_FRAC` of submits, or no submit while messages flowed (n/a with live DB ingest off)                                                                                                                                                     |
| `LISTEND-LIVE-DB-WRITE`           | all    | a rising `db_err_total`, `DB_RESPAWN_FAIL_N` worker respawns, `flush_elapsed_max_s` above `FLUSH_ELAPSED_FAIL_S`, or no `db_ok` while submits flowed (warn: `schema_miss`)                                                                                                                                                 |
| `LISTEND-LIVE-DB-BACKPRESSURE`    | T1, T2 | `paused=1` on two 600 s lines in a row, a pause in `drop` mode, or more than `PAUSE_SHARE_FAIL` of the window paused                                                                                                                                                                                                       |
| `LISTEND-LIVE-DB-COMPLETE`        | T1, T2 | a checked sample second from a closed raw segment written after listend started is in `host_data` with fewer `(type, event, dev)` keys than the archived-file ingest writes for it (sync_timedb never backfills a present second); skipped when no such segment exists or nothing could be read (facts `live_db_complete`) |
| `LISTEND-LIVE-DB-CODON`           | all    | `boot_ready` with `codon_parse=` other than `enabled` on the free-threaded interpreter (warn: on another ABI), a `sample parse failed` line, or a rising `db_parse_err_total`; skipped when `boot_ready` has no `codon_parse=`                                                                                             |
| `LISTEND-CENSUS-ALIVE`            | all    | a census gap above `CENSUS_GAP_FAIL_S`, a 600 s line gap above `STATUS_GAP_FAIL_S`, a `census_error` line, or no census while `boot_ready` shows the telemetry                                                                                                                                                             |
| `LISTEND-CENSUS-TOTALS`           | all    | a `*_total` falls between census lines with no `boot_ready` between them                                                                                                                                                                                                                                                   |
| `LISTEND-QUEUE-PROBE`             | all    | more than half the 600 s lines say `waiting to be consumed: n/a` (warn: any, or a probe failure line)                                                                                                                                                                                                                      |
| `LISTEND-RECONNECT-RISING`        | all    | `reconnect_total` rose at each of the last `RECONNECT_RISING_N` census lines                                                                                                                                                                                                                                               |
| `LISTEND-AMQP-ERRORS`             | all    | an `Error establishing RabbitMQ connection` not before a full `boot_ready` (counted with `suppressed_n=`; info: `boot_connect_errors`, `broker_wait_lines`), or consume, 541 and peer-reset lines above `CONSUME_ERRORS_FAIL_PER_H` (warn: fewer)                                                                          |
| `LISTEND-REBIND`                  | all    | rebinds above one round of the consumer count (warn: fewer)                                                                                                                                                                                                                                                                |
| `LISTEND-WATCHER`                 | all    | a watcher ERROR band line, a watcher gap above `WATCHER_GAP_FAIL_S`, or no watcher line in a long window (warn: `fetch_failed`)                                                                                                                                                                                            |
| `LISTEND-COMPONENT-ERROR`         | all    | ERROR lines no other check grades, one per class (warn: WARN classes)                                                                                                                                                                                                                                                      |
| `LISTEND-LOG-VOLUME`              | all    | more than `LOG_LINES_FAIL_PER_H` steady-state lines per hour                                                                                                                                                                                                                                                               |
| `LISTEND-RESTARTED-BETWEEN-TIERS` | T1, T2 | a restart whose `boot_ready` does not report a clean previous exit (warn: a clean restart)                                                                                                                                                                                                                                 |
| `LISTEND-LOG-WINDOW-SHORT`        | all    | warn: the capture starts after the window start, or is empty                                                                                                                                                                                                                                                               |

## Related

- [sync_timedb stall signatures](sync-timedb-stall-signatures.md)
- [Recover RabbitMQ](../how-to/operate/recover-rabbitmq.md)
