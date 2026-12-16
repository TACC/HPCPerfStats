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
#include "stats_buffer_uts.h"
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

static long stats_buffer_monotonic_us(void)
{
  struct timespec ts;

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
  stats_buffer_data_shrink(&sf->sf_data, sf->sf_data_len, &sf->sf_data_cap);
out:
  return rc;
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
      victim = w->q->forward;
      struct sf_queue *node = w->q_first;
      int scanned = 0;

      while (node != NULL && scanned < w->q_count) {
        if (node->sf != NULL && !stats_buffer_is_schema_payload(node->sf)) {
          victim = node;
          break;
        }
        node = node->forward;
        scanned++;
        if (node == w->q_first)
          break;
      }

      if (victim->sf != NULL && stats_buffer_is_schema_payload(victim->sf)) {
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
  while (w->q_count > 0 && w->q_count > keep) {
    const struct stats_buffer *sf = w->q_first->sf;
    int rc = stats_spool_append(sp, sf->sf_data, sf->sf_data_len);

    if (rc < 0)
      return rc;
    w->f_count++;
    ring_buffer_drop_node(w, w->q_first);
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

/* Send the oldest ring entries as one body: a `$` alone, else up to RING_BATCH_ENTRIES samples
 * under the soft max. Returns the entries sent and dropped, 0 when none could be batched, or -1
 * after a failed send (w->status). */
static int ring_buffer_send_head(struct sf_ring_buffer *w)
{
  struct sf_queue *head = w->q_first;
  struct sf_queue *node;
  size_t batch_len = 1;
  int batch_count = 0;

  if (head == NULL || head->sf == NULL)
    return 0;

  /* Keep schema/header payloads isolated: listend.py treats `$` specially. */
  if (stats_buffer_is_schema_payload(head->sf)) {
    w->status = stats_buffer_send_payload(head->sf);
    if (w->status != 0)
      return -1;
    ring_buffer_drop_node(w, head);
    return 1;
  }

  node = head;
  while (batch_count < w->q_count && batch_count < RING_BATCH_ENTRIES) {
    if (node == NULL || node->sf == NULL || node->sf->sf_data == NULL)
      break;
    if (stats_buffer_is_schema_payload(node->sf))
      break;
    if (!stats_buffer_rmq_batch_can_add(batch_len, batch_count, node->sf->sf_data_len,
                                        stats_buffer_rmq_soft_max_bytes()))
      break;
    batch_len += node->sf->sf_data_len;
    batch_count++;
    node = node->forward;
    if (node == head)
      break;
  }

  if (batch_count <= 0)
    return 0;

  if (batch_count == 1) {
    w->status = stats_buffer_send_payload(head->sf);
  } else {
    char *merged = (char *)malloc(batch_len);
    struct stats_buffer merged_sf;

    if (merged == NULL) {
      w->status = -1;
      ERROR("ring_buffer_resend_limited: merged batch malloc failed (%zu bytes, batch=%d)\n",
            batch_len, batch_count);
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

    merged_sf = *head->sf;
    merged_sf.sf_data = merged;
    merged_sf.sf_data_len = (size_t)(dst - merged);
    w->status = stats_buffer_send_payload(&merged_sf);
    free(merged);
  }

  if (w->status != 0)
    return -1;
  for (int i = 0; i < batch_count; i++)
    ring_buffer_drop_node(w, w->q_first);
  return batch_count;
}

/* Send the next spool batch (same body rules as the ring) with conn's connection settings and
 * commit it. Returns the records sent, 0 when nothing is unsent or the spool cannot be read (it
 * logs that), or -1 after a failed send (w->status). */
static int ring_buffer_send_spool_batch(struct sf_ring_buffer *w, struct stats_spool *sp,
                                        const struct stats_buffer *conn)
{
  struct stats_spool_batch b;
  struct stats_buffer msg;

  if (stats_spool_next_batch(sp, RING_BATCH_ENTRIES, stats_buffer_rmq_soft_max_bytes() - 1, &b) <=
      0)
    return 0;
  msg = *conn;
  msg.sf_mark = NULL;
  msg.sf_data = (char *)b.data;
  msg.sf_data_len = b.len;
  msg.sf_data_cap = b.len + 1;
  w->status = stats_buffer_send_payload(&msg);
  if (w->status != 0)
    return -1;
  (void)stats_spool_commit(sp);
  return b.count;
}

void ring_buffer_resend_limited(struct sf_ring_buffer *w, struct stats_spool *sp,
                                const struct stats_buffer *conn, int max_batches,
                                long max_runtime_us, int *processed_entries)
{
  int batches = 0;
  long started_us = max_runtime_us > 0 ? stats_buffer_monotonic_us() : -1;

  if (processed_entries != NULL)
    *processed_entries = 0;

  for (;;) {
    int sent = 0;

    /* Spill moves the ring's oldest entries to the spool tail, so the spool drains first; once
     * it is empty or unreadable (0) it is skipped for the rest of the call and the ring follows. */
    if (sp != NULL && conn != NULL && (sent = ring_buffer_send_spool_batch(w, sp, conn)) == 0)
      sp = NULL;
    if (sent == 0 && w->q_count > 0)
      sent = ring_buffer_send_head(w);
    if (sent <= 0)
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
