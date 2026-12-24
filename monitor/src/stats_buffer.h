#ifndef _STATS_BUFFER_H_
#define _STATS_BUFFER_H_
#include <stdio.h>
#include <stddef.h>

#include "stats_text_format.h"

/* Soft max AMQP body size for merged ring samples (~32 MiB). Fuzzy: one sample over/under OK.
 * Outer resend loop still publishes many such messages in one call. */
#define STATS_BUFFER_RMQ_SOFT_MAX_BYTES ((size_t)32 << 20)

struct stats_buffer {
  char *sf_mark;
  char *sf_data;
  size_t sf_data_len;
  size_t sf_data_cap;
  char *sf_host;
  char *sf_queue;
  char *sf_port;
  char *sf_user;
  char *sf_password;
};

struct sf_queue {
  struct sf_queue *forward;
  struct sf_queue *backward;
  struct stats_buffer *sf;
};

struct sf_ring_buffer {
  struct sf_queue *q;            // the lastest stats in buffer
  struct sf_queue *q_first;      // the head stats in buffer
  int status;                    // send_stats_buffer status
  int q_count;                   // # of stats in buffer
  int b_count;                   // # of stats processed (accumulated)
  int d_count;                   // # of stats deleted (accumulated)
  int s_count;                   // # of successful sent stats (accumulated)
  int r_count;                   // # of successful resent stats (accumulated)
  int f_count;                   // # of stats moved to the spool (accumulated)
  int q_inflight;                // # of the oldest stats published and awaiting the broker's ack
  unsigned long long in_records; // # of stats inserted (accumulated)
  unsigned long long in_bytes;   // bytes inserted with their spool framing (accumulated)
};

struct stats_spool;

int stats_buffer_open(struct stats_buffer *sf, const char *host, const char *port,
                      const char *queue, const char *user, const char *password);
int stats_buffer_close(struct stats_buffer *sf);
int stats_buffer_mark(struct stats_buffer *sf, const char *fmt, ...)
    __attribute__((format(printf, 2, 3)));
/* Appends the sample header and rows, then sizes the payload to its text plus
 * SPOOL_HEADROOM_MARK_MAX bytes of room for the send-time `%spool` line. */
int stats_buffer_collect(struct stats_buffer *sf);

/*! Freeze sample header timestamp for a multi-payload burst; NULL clears.
 *  When set, stats_buffer_collect reuses *ts instead of clock_gettime. */
void stats_buffer_set_frozen_time(const struct timespec *ts);
enum stats_row_tier stats_buffer_payload_row_tier(const struct stats_buffer *sf);
int stats_wr_hdr(struct stats_buffer *sf);

/*! Read the broker's frames and settle confirms (ring_buffer_settle_confirms), then send cached
 *  samples not yet published, oldest first: (sp and conn non-NULL) spooled records, then, once
 *  the spool has nothing unread or cannot be read, the RAM ring, together within max_batches AMQP
 *  bodies and max_runtime_us (<= 0: no limit), and while fewer than
 *  STATS_BUFFER_RMQ_RESEND_MAX_BATCHES messages await an ack. A send skipped because the broker
 *  blocks publishers ends the call; a failed publish ends it and returns every unacked message to
 *  unsent. A body holds a `$` alone or up to RING_BATCH_ENTRIES (stats_buffer.c) samples under
 *  the soft max. Spooled records publish with conn's host, port, queue and credentials. A
 *  published ring entry stays in the ring and a published spool batch stays uncommitted until
 *  the broker acks it. trailer (NULL: none) is the send-time `%spool` line, "\n" included, that
 *  every body of the call ends with: it is written in place into the room each buffer reserves
 *  (the soft max counts it), and a ring entry's own NUL is restored after the publish. w->status
 *  keeps the last send status (0 for a blocked skip); processed_entries (may be NULL) counts the
 *  records published. */
void ring_buffer_resend_limited(struct sf_ring_buffer *w, struct stats_spool *sp,
                                const struct stats_buffer *conn, const char *trailer,
                                int max_batches, long max_runtime_us, int *processed_entries);

/*! Full ring: overwrite the oldest non-`$` entry not awaiting an ack, which becomes the newest;
 *  -1 when not allowed or no entry qualifies (the caller keeps sf). max_buffer_size -1: no cap. A successful insert
 *  adds to in_records and in_bytes (stats_spool_record_bytes of the payload). */
int ring_buffer_insert(struct stats_buffer *sf, struct sf_ring_buffer *w, int max_buffer_size,
                       int allow_ring_buffer_overwrite);

/*! Append the oldest entries not awaiting an ack to the spool and free them until at most keep
 *  remain or every entry left awaits an ack. Returns 0, or the -errno of the failed append (that
 *  entry and the newer ones stay in the ring). */
int ring_buffer_spill(struct sf_ring_buffer *w, struct stats_spool *sp, int keep);

/*! Apply the confirms read so far, in publish order: acked ring entries are dropped and acked
 *  spool batches committed. A nack, a lost connection, or an ack overdue by rmq_confirm_timeout
 *  seconds (not counting time the broker blocks publishers; the connection is then dropped)
 *  returns every unacked message to unsent. sp may be NULL when nothing spooled was sent. */
void ring_buffer_settle_confirms(struct sf_ring_buffer *w, struct stats_spool *sp);

/*! Return every message awaiting an ack to unsent (they are sent again, or spooled at shutdown). */
void ring_buffer_rewind_unconfirmed(struct sf_ring_buffer *w, struct stats_spool *sp);

void stats_buffer_rmq_shutdown(void);
void stats_buffer_runtime_caches_reset(void);
/* Non-blocking AMQP I/O so rabbitmq-c can emit heartbeats between publishes (see amqp_login heartbeat note). */
void stats_buffer_rmq_service_io(void);

/*! Snapshot process-lifetime RMQ failure counters (connect / queue / publish). */
void stats_buffer_rmq_get_failure_counts(unsigned long *connect_failures,
                                         unsigned long *queue_failures,
                                         unsigned long *publish_failures);

/*! Non-zero while fail streak > 0 (post-outage / reconnect recovery). */
int stats_buffer_rmq_in_recovery(void);

/*! 1 from the broker's connection.blocked until connection.unblocked or a reconnect. */
int stats_buffer_rmq_blocked(void);

/*! Effective soft max for merge sizing (honors test override when set). */
size_t stats_buffer_rmq_soft_max_bytes(void);

/*! Return 1 if next_len may join a batch that already has batch_count entries and
 *  batch_len bytes (including the trailing NUL slot). First sample (batch_count==0)
 *  always returns 1 so a single oversize sample may publish alone. */
int stats_buffer_rmq_batch_can_add(size_t batch_len, int batch_count, size_t next_len,
                                   size_t soft_max);

#ifdef STATS_BUFFER_TEST_SEND_HOOK
/* Hook return: published; the test delivers the broker's confirm (stats_buffer_rmq_handle_method).
 * 0 means published and confirmed at once. */
#define STATS_BUFFER_TEST_SEND_UNCONFIRMED 2
/* Unit tests provide this to exercise ring_buffer_resend_limited without a live broker. */
int stats_buffer_test_send_hook(struct stats_buffer *sf);
/* 0 restores production STATS_BUFFER_RMQ_SOFT_MAX_BYTES. */
void stats_buffer_rmq_test_set_soft_max_bytes(size_t n);
/* Fix the monotonic clock at us microseconds; a negative value restores CLOCK_MONOTONIC. */
void stats_buffer_test_set_monotonic_us(long us);
#endif

#endif
