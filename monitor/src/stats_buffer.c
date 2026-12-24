/* Stats buffer orchestration, ring buffer, and payload collect/write. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <ctype.h>
#include <stdarg.h>
#include <time.h>
#include <search.h>
#include <stdint.h>

#include "stats.h"
#include "collect.h"
#include "collect_tier.h"
#include "stats_buffer.h"
#include "stats_buffer_data_append.h"
#include "stats_buffer_rows.h"
#include "stats_buffer_rmq_internal.h"
#include "stats_buffer_rmq_policy.h"
#include "stats_buffer_uts.h"
#include "spool_headroom.h"
#include "stats_spool.h"
#include "stats_text_format.h"
#if defined(__has_include)
#if __has_include("monitor_capability_slug.h")
#include "monitor_capability_slug.h"
#endif
#endif
#ifndef MONITOR_CAPABILITY_SLUG
#define MONITOR_CAPABILITY_SLUG ""
#endif
#include "trace.h"
#include "monitor_log.h"
#include "pscanf.h"
#include "string1.h"

#define SF_SCHEMA_CHAR '!'
#define SF_DEVICES_CHAR '@'
#define SF_COMMENT_CHAR '#'
#define SF_PROPERTY_CHAR '$'
#define SF_MARK_CHAR '%'

/* Seconds a published message may wait for the broker's ack (conf rmq_confirm_timeout). */
extern double rmq_confirm_timeout;

#ifdef STATS_BUFFER_TEST_SEND_HOOK
static long g_test_monotonic_us = -1;

void stats_buffer_test_set_monotonic_us(long us)
{
  g_test_monotonic_us = us;
}
#endif

long stats_buffer_monotonic_us(void)
{
  struct timespec ts;

#ifdef STATS_BUFFER_TEST_SEND_HOOK
  if (g_test_monotonic_us >= 0)
    return g_test_monotonic_us;
#endif
  if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0)
    return -1;
  return (long)ts.tv_sec * 1000000L + (long)ts.tv_nsec / 1000L;
}

static void stats_buf_emit(void *opaque, const char *fmt, ...)
{
  struct stats_buffer *sf = opaque;
  va_list ap;

  va_start(ap, fmt);
  if (stats_buffer_data_append_vfmt(&sf->sf_data, &sf->sf_data_len, &sf->sf_data_cap, fmt, ap) <
      0) {
    /* Best-effort on OOM (buffer unchanged). */
  }
  va_end(ap);
}

void stats_buffer_runtime_caches_reset(void)
{
  stats_buffer_rmq_shutdown();
  stats_buffer_uts_cache_reset();
  cpu_stats_invalidate_file_caches();
  net_stats_invalidate_iface_cache();
}

static int stats_buffer_is_schema_payload(const struct stats_buffer *sf)
{
  const char *p;

  if (sf == NULL || sf->sf_data == NULL)
    return 0;

  p = sf->sf_data;
  while (*p != '\0' && isspace((unsigned char)*p))
    p++;
  return *p == SF_PROPERTY_CHAR;
}

int stats_wr_hdr(struct stats_buffer *sf)
{
  unsigned long long uptime = 0;

  const struct utsname *uts = stats_buffer_cached_uts();
  pscanf("/proc/uptime", "%llu", &uptime);

  stats_format_emit_property_banner(stats_buf_emit, sf, SF_PROPERTY_CHAR, STATS_PROGRAM,
                                    STATS_VERSION, uts->nodename, uts->sysname, uts->machine,
                                    uts->release, uts->version, uptime, MONITOR_CAPABILITY_SLUG);

  {
    size_t i = 0;
    struct stats_type *type;

    while ((type = stats_type_for_each(&i)) != NULL) {
      if (!type->st_enabled)
        continue;

      TRACE("type %s, schema_len %zu\n", type->st_name, type->st_schema.sc_len);
      stats_format_emit_schema_line(stats_buf_emit, sf, SF_SCHEMA_CHAR, type);
    }
  }

  return 0;
}

int stats_buffer_open(struct stats_buffer *sf, const char *host, const char *port,
                      const char *queue, const char *user, const char *password)
{
  memset(sf, 0, sizeof(*sf));
  if (host == NULL || port == NULL || queue == NULL || user == NULL || password == NULL)
    return -1;
  sf->sf_data = strdup("");
  if (sf->sf_data == NULL)
    return -1;
  sf->sf_data_len = 0;
  sf->sf_data_cap = 1;
  sf->sf_host = strdup(host);
  sf->sf_port = strdup(port);
  sf->sf_queue = strdup(queue);
  sf->sf_user = strdup(user);
  sf->sf_password = strdup(password);
  if (sf->sf_host == NULL || sf->sf_port == NULL || sf->sf_queue == NULL || sf->sf_user == NULL ||
      sf->sf_password == NULL) {
    stats_buffer_close(sf);
    return -1;
  }
  /* Strip whitespace/tabs so getaddrinfo sees a valid host (config/CLI copy-paste). */
  str_trim_inplace(sf->sf_host);
  str_trim_inplace(sf->sf_port);
  str_trim_inplace(sf->sf_queue);
  str_trim_inplace(sf->sf_user);
  if (sf->sf_host[0] == '\0' || sf->sf_port[0] == '\0' || sf->sf_queue[0] == '\0' ||
      sf->sf_user[0] == '\0') {
    stats_buffer_close(sf);
    return -1;
  }
  return 0;
}

int stats_buffer_close(struct stats_buffer *sf)
{
  free(sf->sf_data);
  free(sf->sf_host);
  free(sf->sf_port);
  free(sf->sf_queue);
  free(sf->sf_user);
  free(sf->sf_password);
  free(sf->sf_mark);
  memset(sf, 0, sizeof(*sf));
  return 0;
}

int stats_buffer_mark(struct stats_buffer *sf, const char *fmt, ...)
{
  va_list args;
  va_start(args, fmt);
  (void)stats_format_append_mark_va(&sf->sf_mark, fmt, args);
  va_end(args);
  return 0;
}

static void stats_buffer_append_mark_lines(struct stats_buffer *sf)
{
  if (sf->sf_mark == NULL)
    return;

  stats_format_emit_mark_multiline(stats_buf_emit, sf, SF_MARK_CHAR, sf->sf_mark);
}

/* Schema/rotation (`$`) payloads always get full rows so they never go sparse. */
enum stats_row_tier stats_buffer_payload_row_tier(const struct stats_buffer *sf)
{
  return stats_buffer_row_tier_decide(stats_buffer_is_schema_payload(sf), collect_tier_enabled(),
                                      (int)collect_tier_get_phase());
}

static int g_have_frozen_time;
static struct timespec g_frozen_time;

void stats_buffer_set_frozen_time(const struct timespec *ts)
{
  if (ts == NULL) {
    g_have_frozen_time = 0;
    return;
  }
  g_frozen_time = *ts;
  g_have_frozen_time = 1;
}

int stats_buffer_collect(struct stats_buffer *sf)
{
  int rc = 0;
  char header[256];
  int header_len;
  struct timespec time;

#ifdef STATS_BUFFER_TEST_TIME_HOOK
  time.tv_sec = 1234567890;
  time.tv_nsec = 0;
  (void)g_have_frozen_time;
#else
  if (g_have_frozen_time) {
    time = g_frozen_time;
  } else if (clock_gettime(CLOCK_REALTIME, &time) != 0) {
    monitor_log_error("cannot clock_gettime(): %m\n");
    rc = -1;
    goto out;
  }
#endif
  header_len = snprintf(header, sizeof(header), "\n%f %s %s\n", time.tv_sec + 1e-9 * time.tv_nsec,
                        jobid, stats_buffer_cached_uts()->nodename);
  if (header_len < 0 || (size_t)header_len >= sizeof(header) ||
      stats_buffer_data_append_bytes(&sf->sf_data, &sf->sf_data_len, &sf->sf_data_cap, header,
                                     (size_t)header_len) < 0) {
    rc = -1;
    goto out;
  }

  stats_buffer_append_mark_lines(sf);
  stats_buffer_append_enabled_type_rows(sf, stats_buffer_payload_row_tier(sf));
  stats_buffer_data_shrink(&sf->sf_data, sf->sf_data_len, SPOOL_HEADROOM_MARK_MAX,
                           &sf->sf_data_cap);
out:
  return rc;
}

/* The oldest entry not awaiting an ack (the q_inflight oldest do). When every entry awaits one
 * this wraps to w->q_first, so callers check q_count - q_inflight first. */
static struct sf_queue *ring_buffer_first_unsent(const struct sf_ring_buffer *w)
{
  struct sf_queue *node = w->q_first;

  for (int i = 0; i < w->q_inflight; i++)
    node = node->forward;
  return node;
}

int ring_buffer_insert(struct stats_buffer *sf, struct sf_ring_buffer *w, int max_buffer_size,
                       int allow_ring_buffer_overwrite)
{
  int rc = 0;
  struct sf_queue *q_new;
  struct sf_queue *victim = NULL;

  /* Empty ring: node links to itself. */
  if (w->q_count == 0) {
    q_new = (struct sf_queue *)calloc(1, sizeof(struct sf_queue));
    if (q_new == NULL) {
      rc = -1;
      goto out;
    }
    q_new->sf = sf;
    q_new->forward = q_new;
    q_new->backward = q_new;
    insque(q_new, q_new);
    w->q = q_new;
    w->q_first = w->q;
    w->q_count += 1;
    goto out;
  }

  /* Full ring: overwrite the oldest non-schema entry; schema payloads are never dropped. */
  if (w->q_count >= max_buffer_size && max_buffer_size != -1) {
    if (!allow_ring_buffer_overwrite) {
      rc = -1;
      goto out;
    }
    {
      struct sf_queue *node = ring_buffer_first_unsent(w);

      for (int left = w->q_count - w->q_inflight; left > 0 && victim == NULL; left--) {
        if (node->sf != NULL && !stats_buffer_is_schema_payload(node->sf))
          victim = node;
        node = node->forward;
      }
      if (victim == NULL) {
        rc = -1;
        goto out;
      }

      if (victim->sf != NULL) {
        stats_buffer_close(victim->sf);
        free(victim->sf);
      }
      victim->sf = sf;
    }
    /* The reused node becomes the newest; unless it already is, relink it after w->q. */
    if (victim != w->q) {
      if (victim == w->q_first)
        w->q_first = victim->forward;
      remque(victim);
      insque(victim, w->q);
    }
    w->q = victim;
    w->d_count += 1;
    goto out;
  }

  q_new = (struct sf_queue *)calloc(1, sizeof(struct sf_queue));
  if (q_new == NULL) {
    rc = -1;
    goto out;
  }
  q_new->sf = sf;
  insque(q_new, w->q);
  w->q = q_new;
  w->q_count += 1;

out:
  if (rc == 0) {
    w->in_records += 1;
    w->in_bytes += stats_spool_record_bytes(sf->sf_data_len);
  }
  return rc;
}

static void ring_buffer_drop_node(struct sf_ring_buffer *w, struct sf_queue *node)
{
  if (w->q_count == 1) {
    w->q = NULL;
    w->q_first = NULL;
  } else {
    if (w->q_first == node)
      w->q_first = node->forward;
    if (w->q == node)
      w->q = node->backward;
  }
  stats_buffer_close(node->sf);
  free(node->sf);
  remque(node);
  free(node);
  w->q_count -= 1;
}

int ring_buffer_spill(struct sf_ring_buffer *w, struct stats_spool *sp, int keep)
{
  while (w->q_count > keep && w->q_count > w->q_inflight) {
    struct sf_queue *node = ring_buffer_first_unsent(w);
    int rc = stats_spool_append(sp, node->sf->sf_data, node->sf->sf_data_len);

    if (rc < 0)
      return rc;
    w->f_count++;
    ring_buffer_drop_node(w, node);
  }
  return 0;
}

static size_t g_rmq_soft_max_override; /* 0 = use STATS_BUFFER_RMQ_SOFT_MAX_BYTES */

size_t stats_buffer_rmq_soft_max_bytes(void)
{
  if (g_rmq_soft_max_override != 0)
    return g_rmq_soft_max_override;
  return STATS_BUFFER_RMQ_SOFT_MAX_BYTES;
}

int stats_buffer_rmq_batch_can_add(size_t batch_len, int batch_count, size_t next_len,
                                   size_t soft_max)
{
  size_t new_len;

  /* First sample always allowed (single-entry overshoot is intentional). */
  if (batch_count <= 0)
    return 1;
  if (soft_max == 0)
    return 1;
  if (next_len > SIZE_MAX - batch_len)
    return 0;
  new_len = batch_len + next_len;
  return new_len <= soft_max;
}

#if defined(STATS_BUFFER_TEST_SEND_HOOK)
void stats_buffer_rmq_test_set_soft_max_bytes(size_t n)
{
  g_rmq_soft_max_override = n;
}
#endif

enum { RING_BATCH_ENTRIES = 10 };

/* Largest body the batching may build before the trailer: the soft max less the trailer. */
static size_t ring_buffer_body_max(const char *trailer)
{
  size_t soft_max = stats_buffer_rmq_soft_max_bytes();
  size_t tlen = trailer != NULL ? strlen(trailer) : 0;

  return soft_max > tlen + 1 ? soft_max - tlen : 1;
}

/* A published message awaiting the broker's ack: ring_entries oldest ring entries, or (0) a
 * spool batch. */
struct inflight_msg {
  uint64_t tag;
  unsigned long gen; /* stats_buffer_rmq_conn_gen() when published */
  long sent_us;      /* stats_buffer_rmq_confirm_clock_us() when published */
  int state;
  int ring_entries;
  struct stats_spool_batch batch;
};

enum { INFLIGHT_SENT, INFLIGHT_ACKED, INFLIGHT_NACKED };

/* Unacked messages of the one ring and spool, oldest first; capped at
 * STATS_BUFFER_RMQ_RESEND_MAX_BATCHES (the resend loop stops publishing when it is full). */
static struct inflight_msg g_inflight[STATS_BUFFER_RMQ_RESEND_MAX_BATCHES];
static int g_inflight_n;

void stats_buffer_confirm(int ack, uint64_t tag, int multiple)
{
  unsigned long gen = stats_buffer_rmq_conn_gen();

  for (int i = 0; i < g_inflight_n; i++) {
    struct inflight_msg *m = &g_inflight[i];

    if (m->state == INFLIGHT_SENT && m->gen == gen && (multiple ? m->tag <= tag : m->tag == tag))
      m->state = ack ? INFLIGHT_ACKED : INFLIGHT_NACKED;
  }
}

/* Drop the ring entries and commit the spool batches of the acked messages at the head. */
static void inflight_release_acked(struct sf_ring_buffer *w, struct stats_spool *sp)
{
  int n = 0;

  for (; n < g_inflight_n && g_inflight[n].state == INFLIGHT_ACKED; n++) {
    const struct inflight_msg *m = &g_inflight[n];

    if (m->ring_entries == 0) {
      /* -ESTALE: retention dropped the file meanwhile (counted in spool_dropped). */
      (void)stats_spool_commit(sp, &m->batch);
      continue;
    }
    for (int i = 0; i < m->ring_entries; i++)
      ring_buffer_drop_node(w, w->q_first);
    w->q_inflight -= m->ring_entries;
  }
  g_inflight_n -= n;
  memmove(g_inflight, g_inflight + n, (size_t)g_inflight_n * sizeof(*g_inflight));
}

/* Record a published message (batch NULL: ring entries); tag 0 was confirmed on publish. */
static void inflight_add(struct sf_ring_buffer *w, struct stats_spool *sp, uint64_t tag,
                         int ring_entries, const struct stats_spool_batch *batch)
{
  struct inflight_msg *m = &g_inflight[g_inflight_n++];

  *m = (struct inflight_msg){.tag = tag,
                             .gen = stats_buffer_rmq_conn_gen(),
                             .sent_us = stats_buffer_rmq_confirm_clock_us(),
                             .state = tag == 0 ? INFLIGHT_ACKED : INFLIGHT_SENT,
                             .ring_entries = batch != NULL ? 0 : ring_entries};
  if (batch != NULL) {
    m->batch = *batch;
    stats_spool_mark_sent(sp, batch);
  }
  w->q_inflight += m->ring_entries;
  inflight_release_acked(w, sp);
}

void ring_buffer_rewind_unconfirmed(struct sf_ring_buffer *w, struct stats_spool *sp)
{
  g_inflight_n = 0;
  w->q_inflight = 0;
  stats_spool_rewind(sp);
}

void ring_buffer_settle_confirms(struct sf_ring_buffer *w, struct stats_spool *sp)
{
  unsigned long gen = stats_buffer_rmq_conn_gen();
  int lost = 0;

  inflight_release_acked(w, sp);
  if (g_inflight_n == 0)
    return;
  for (int i = 0; i < g_inflight_n; i++)
    lost |= g_inflight[i].state == INFLIGHT_NACKED || g_inflight[i].gen != gen;
  if (!lost && (double)(stats_buffer_rmq_confirm_clock_us() - g_inflight[0].sent_us) >
                   rmq_confirm_timeout * 1e6) {
    stats_buffer_rmq_confirm_timed_out();
    lost = 1;
  }
  if (lost)
    ring_buffer_rewind_unconfirmed(w, sp);
}

/* Publish len bytes of data with conn's connection settings and the trailer written in place
 * after them (data holds cap bytes), then put the body's NUL back so the buffer reads as before.
 * A buffer without room for the trailer is published whole, without it (logged once). Returns 1
 * when published (*tag set), 0 when skipped because the broker blocks publishers, -1 when the
 * publish failed; w->status is 0 or -1. */
static int ring_buffer_publish(struct sf_ring_buffer *w, const struct stats_buffer *conn,
                               char *data, size_t len, size_t cap, const char *trailer,
                               uint64_t *tag)
{
  static int logged_no_room;
  struct stats_buffer msg = *conn;
  size_t tlen = trailer != NULL ? strlen(trailer) : 0;
  int status;

  if (tlen > 0 && len + tlen + 1 > cap) {
    if (!logged_no_room++)
      monitor_log_warn(
          "send: no room for the %%spool line after a %zu-byte body; sent without it\n", len);
    tlen = 0;
  }
  if (tlen > 0)
    memcpy(data + len, trailer, tlen + 1);
  msg.sf_mark = NULL;
  msg.sf_data = data;
  msg.sf_data_len = len + tlen;
  msg.sf_data_cap = cap;
  status = stats_buffer_send_payload(&msg, tag);
  data[len] = '\0';
  w->status = status < 0 ? -1 : 0;
  return status < 0 ? -1 : status == 0;
}

/* Send the oldest ring entries not yet published as one body: a `$` alone, else up to
 * RING_BATCH_ENTRIES samples under the soft max. They stay in the ring until the broker acks
 * them. Returns the entries published, 0 when none could be batched or the broker blocks
 * publishers, or -1 after a failed send (w->status). */
static int ring_buffer_send_head(struct sf_ring_buffer *w, struct stats_spool *sp,
                                 const char *trailer)
{
  struct sf_queue *head = ring_buffer_first_unsent(w);
  struct sf_queue *node;
  size_t batch_len = 1;
  size_t body_max = ring_buffer_body_max(trailer);
  int unsent = w->q_count - w->q_inflight;
  int batch_count = 0;
  uint64_t tag;
  int rc;

  if (unsent <= 0 || head->sf == NULL)
    return 0;

  /* Keep schema/header payloads isolated: listend.py treats `$` specially. */
  if (stats_buffer_is_schema_payload(head->sf)) {
    rc = ring_buffer_publish(w, head->sf, head->sf->sf_data, head->sf->sf_data_len,
                             head->sf->sf_data_cap, trailer, &tag);
    if (rc <= 0)
      return rc;
    inflight_add(w, sp, tag, 1, NULL);
    return 1;
  }

  node = head;
  while (batch_count < unsent && batch_count < RING_BATCH_ENTRIES) {
    if (node == NULL || node->sf == NULL || node->sf->sf_data == NULL)
      break;
    if (stats_buffer_is_schema_payload(node->sf))
      break;
    if (!stats_buffer_rmq_batch_can_add(batch_len, batch_count, node->sf->sf_data_len, body_max))
      break;
    batch_len += node->sf->sf_data_len;
    batch_count++;
    node = node->forward;
  }

  if (batch_count <= 0)
    return 0;

  if (batch_count == 1) {
    rc = ring_buffer_publish(w, head->sf, head->sf->sf_data, head->sf->sf_data_len,
                             head->sf->sf_data_cap, trailer, &tag);
  } else {
    size_t cap = batch_len + (trailer != NULL ? strlen(trailer) : 0);
    char *merged = (char *)malloc(cap);

    if (merged == NULL) {
      w->status = -1;
      ERROR("ring_buffer_resend_limited: merged batch malloc failed (%zu bytes, batch=%d)\n", cap,
            batch_count);
      return -1;
    }
    char *dst = merged;
    node = head;
    for (int i = 0; i < batch_count; i++) {
      size_t n = node->sf->sf_data_len;
      memcpy(dst, node->sf->sf_data, n);
      dst += n;
      node = node->forward;
    }
    *dst = '\0';
    rc = ring_buffer_publish(w, head->sf, merged, (size_t)(dst - merged), cap, trailer, &tag);
    free(merged);
  }

  if (rc <= 0)
    return rc;
  inflight_add(w, sp, tag, batch_count, NULL);
  return batch_count;
}

/* Send the next unread spool batch (same body rules as the ring) with conn's connection
 * settings; it is committed when the broker acks it. Returns the records published, 0 when
 * nothing is unread, the spool cannot be read (it logs that) or the broker blocks publishers,
 * or -1 after a failed send (w->status). */
static int ring_buffer_send_spool_batch(struct sf_ring_buffer *w, struct stats_spool *sp,
                                        const struct stats_buffer *conn, const char *trailer)
{
  struct stats_spool_batch b;
  uint64_t tag;
  int rc;

  /* While blocked the read would be wasted; the ring's send records the skip. */
  if (stats_buffer_rmq_blocked() ||
      stats_spool_next_batch(sp, RING_BATCH_ENTRIES, ring_buffer_body_max(trailer) - 1, &b) <= 0)
    return 0;
  rc = ring_buffer_publish(w, conn, b.data, b.len, b.cap, trailer, &tag);
  if (rc <= 0)
    return rc;
  inflight_add(w, sp, tag, 0, &b);
  return b.count;
}

void ring_buffer_resend_limited(struct sf_ring_buffer *w, struct stats_spool *sp,
                                const struct stats_buffer *conn, const char *trailer,
                                int max_batches, long max_runtime_us, int *processed_entries)
{
  struct stats_spool *unread = conn != NULL ? sp : NULL;
  int batches = 0;
  long started_us = max_runtime_us > 0 ? stats_buffer_monotonic_us() : -1;

  if (processed_entries != NULL)
    *processed_entries = 0;
  stats_buffer_rmq_service_io();
  ring_buffer_settle_confirms(w, sp);

  while (g_inflight_n < STATS_BUFFER_RMQ_RESEND_MAX_BATCHES) {
    int sent = 0;

    /* Spill moves the ring's oldest entries to the spool tail, so the spool drains first; once
     * it has nothing unread or is unreadable (0) it is skipped for the rest of the call and the
     * ring follows. */
    if (unread != NULL && (sent = ring_buffer_send_spool_batch(w, unread, conn, trailer)) == 0)
      unread = NULL;
    if (sent == 0)
      sent = ring_buffer_send_head(w, sp, trailer);
    if (sent < 0) {
      /* The connection is gone, and with it every ack still due. */
      ring_buffer_rewind_unconfirmed(w, sp);
      break;
    }
    if (sent == 0)
      break;
    w->r_count += sent;
    if (processed_entries != NULL)
      *processed_entries += sent;
    batches++;
    if (max_batches > 0 && batches >= max_batches)
      break;
    if (max_runtime_us > 0 && started_us > 0) {
      long now_us = stats_buffer_monotonic_us();
      if (now_us > 0 && now_us - started_us >= max_runtime_us)
        break;
    }
  }
}
