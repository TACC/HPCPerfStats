#ifndef STATS_BUFFER_RMQ_INTERNAL_H_
#define STATS_BUFFER_RMQ_INTERNAL_H_

#include <stdint.h>

/* stats_buffer_send_payload: the broker blocks publishers, nothing was written. */
#define STATS_BUFFER_SEND_BLOCKED 1

struct stats_buffer;
/* Publish sf_data. 0: published, *tag holds its delivery tag on the confirm channel (0: the test
 * send hook confirmed it already); STATS_BUFFER_SEND_BLOCKED: skipped while the broker blocks
 * publishers (no disconnect, no backoff); -1: failed (the connection is dropped). */
int stats_buffer_send_payload(struct stats_buffer *sf, uint64_t *tag);

/* Changes on every disconnect: tags published under another value never get an ack. */
unsigned long stats_buffer_rmq_conn_gen(void);
/* Monotonic microseconds that do not advance while the broker blocks publishers. */
long stats_buffer_rmq_confirm_clock_us(void);
/* An ack is overdue past rmq_confirm_timeout: count it and drop the connection. */
void stats_buffer_rmq_confirm_timed_out(void);
/* One method frame from the broker: connection.blocked / unblocked set the blocked flag,
 * basic.ack / basic.nack go to stats_buffer_confirm. decoded is the rabbitmq-c method struct. */
void stats_buffer_rmq_handle_method(uint32_t id, const void *decoded);

/* Mark unacked messages acked (ack 1) or nacked: tag alone, or every tag up to it (multiple). */
void stats_buffer_confirm(int ack, uint64_t tag, int multiple);
/* CLOCK_MONOTONIC in microseconds (-1 on error); the test hook can set it. */
long stats_buffer_monotonic_us(void);

#endif
