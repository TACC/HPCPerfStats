---
paths:
  - "monitor/src/**/KEYS*"
  - "monitor/src/**/KEYS*/**"
  - "monitor/src/rabbitmq*"
  - "monitor/src/rabbitmq*/**"
  - "monitor/src/stats*"
  - "monitor/src/stats*/**"
  - "monitor/src/{stats_buffer.c,stats_buffer_data_append.c,stats_text_format.c,monitor_daemon.c,monitor.c,monitor_options.c,monitor_cli.c}"
---
# Monitor RabbitMQ integration verification

Require rootless RabbitMQ integration verification for monitor RMQ send-path edits

When changes under these globs can alter monitor -> RabbitMQ behavior, do not stop at unit tests alone.

- Run `make -C HPCPerfStats/monitor/.build-static/tests check-rabbitmq-integration` after the canonical static build path is ready (the target lives in `tests/Makefile.am`; the top-level build dir has no such rule, and `make check` runs it only with `RUN_RMQ_INTEGRATION=1`).
- If `.build-static` is not configured yet, run `HPCPerfStats/monitor/scripts/build_static_bundle.sh` first, then run the integration target.
- Treat this as additive to `monitor-dual-verify-cross-and-static`: this rule adds RabbitMQ message contract verification; it does not replace static bundle or arch-scoped cross-compile verification.
- Consider edits substantive when they can affect connection/login settings, queue declare/bind behavior, payload body formatting, AMQP publish properties, or send/retry orchestration.
- Report integration-test pass/fail status explicitly in the handoff.

## Soft payload size (merge cap)

- Merged non-`$` samples in `ring_buffer_resend_limited` use soft max `STATS_BUFFER_RMQ_SOFT_MAX_BYTES` (~32 MiB). Stop adding the next sample when `batch_len + next` would exceed the soft max; first sample in a batch is always allowed (single-sample overshoot OK).
- Soft max ends one AMQP body only. The outer `while (q_count > 0)` still drains with many messages in the same call (subject to existing `max_batches` / runtime budgets). Do not treat soft max as "one message per send tick."
- `$` schema payloads stay isolated and unsplit.
