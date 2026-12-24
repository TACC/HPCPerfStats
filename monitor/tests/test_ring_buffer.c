/*
 * Ring buffer / stats_buffer integration tests (STATS_BUFFER_TEST_SEND_HOOK in stats_buffer_rmq.c).
 * Exercises ring_buffer_insert, ring_buffer_spill and ring_buffer_resend_limited (a real
 * stats_spool under TMPDIR, then the RAM ring) without a live broker.
 */
#include <assert.h>
#include <dirent.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <sys/stat.h>
#include <unistd.h>

#include "cpuid.h"
#include "collect_tier.h"
#include "spool_headroom.h"
#include "stats.h"
#include "stats_buffer.h"
#include "stats_buffer_rows.h"
#include "stats_spool.h"
#include "test_rm_tree.h"
#include "test_stats_buffer_collect_stubs.h"

/* test_ring_buffer_stubs.c (-Wl,--wrap=free) */
void test_free_watch(const void *a, const void *b);
unsigned test_free_watched_count(void);

char jobid[80] = "-";
double send_freq = 1.0;
double rmq_confirm_timeout = 60;
int nr_cpus = 1;
int n_pmcs = 0;
processor_t processor = PROCESSOR_UNKNOWN;

static unsigned g_send_hook_calls;
static char *g_last_payload;
/* Every published body, each followed by '|'. */
static char g_sent_log[1024];
/* When >= 0, return -1 from hook after this many successful invocations (for failure-path tests). */
static int g_fail_after_n = -1;

int stats_buffer_test_send_hook(struct stats_buffer *sf)
{
  free(g_last_payload);
  g_last_payload = strdup(sf != NULL && sf->sf_data != NULL ? sf->sf_data : "");
  assert(g_last_payload != NULL);
  g_send_hook_calls++;
  if (g_fail_after_n >= 0 && (int)g_send_hook_calls > g_fail_after_n)
    return -1;
  {
    size_t used = strlen(g_sent_log);

    assert(snprintf(g_sent_log + used, sizeof(g_sent_log) - used, "%s|", g_last_payload) <
           (int)(sizeof(g_sent_log) - used));
  }
  return 0;
}

static void reset_hook(void)
{
  g_send_hook_calls = 0;
  free(g_last_payload);
  g_last_payload = NULL;
  g_fail_after_n = -1;
  g_sent_log[0] = '\0';
}

static struct stats_buffer *make_payload_buf(const char *payload)
{
  struct stats_buffer *sf = (struct stats_buffer *)calloc(1, sizeof(*sf));
  assert(sf != NULL);
  assert(stats_buffer_open(sf, "127.0.0.1", "5672", "q", "u", "p") == 0);
  free(sf->sf_data);
  sf->sf_data = strdup(payload);
  assert(sf->sf_data != NULL);
  sf->sf_data_len = strlen(payload);
  sf->sf_data_cap = sf->sf_data_len + 1;
  return sf;
}

/* Caller retains ownership when ring_buffer_insert returns -1. */
static void free_payload_buf(struct stats_buffer *sf)
{
  if (sf == NULL)
    return;
  stats_buffer_close(sf);
  free(sf);
}

/* Drain via successful resend so Memcheck sees no definite leaks at process exit. */
static void drain_ring(struct sf_ring_buffer *w)
{
  reset_hook();
  ring_buffer_resend_limited(w, NULL, NULL, NULL, -1, -1, NULL);
  assert(w->q_count == 0);
}

static struct stats_spool *open_test_spool(char *dir, size_t dir_len)
{
  const char *tmp = getenv("TMPDIR");
  struct stats_spool_config cfg = {0};
  struct stats_spool *sp;

  assert(snprintf(dir, dir_len, "%s/test_ring_spool.XXXXXX",
                  tmp != NULL && tmp[0] != '\0' ? tmp : "/tmp") < (int)dir_len);
  assert(mkdtemp(dir) != NULL);
  cfg.dir = dir;
  cfg.record_cap = 100;
  sp = stats_spool_open(&cfg);
  assert(sp != NULL);
  return sp;
}

static void close_test_spool(struct stats_spool *sp, const char *dir)
{
  assert(stats_spool_close(sp) == 0);
  assert(test_rm_tree(dir) == 0);
}

static unsigned long spooled_count(const struct stats_spool *sp)
{
  struct stats_spool_counters c;

  stats_spool_get_counters(sp, &c);
  return c.spooled;
}

/* Ring payloads from q_first to q, each followed by '|'. */
static void ring_order(const struct sf_ring_buffer *w, char *out, size_t out_len)
{
  const struct sf_queue *node = w->q_first;
  size_t used = 0;

  out[0] = '\0';
  for (int i = 0; i < w->q_count; i++, node = node->forward) {
    int n = snprintf(out + used, out_len - used, "%s|", node->sf->sf_data);

    assert(n > 0 && (size_t)n < out_len - used);
    used += (size_t)n;
  }
}

static void test_insert_empty_and_append(void)
{
  struct sf_ring_buffer w;
  memset(&w, 0, sizeof(w));
  assert(ring_buffer_insert(make_payload_buf("a\n"), &w, 10, 1) == 0);
  assert(w.q_count == 1);
  assert(ring_buffer_insert(make_payload_buf("b\n"), &w, 10, 1) == 0);
  assert(w.q_count == 2);
  drain_ring(&w);
}

static void test_insert_full_no_overwrite(void)
{
  struct sf_ring_buffer w;
  struct stats_buffer *rejected;
  memset(&w, 0, sizeof(w));
  assert(ring_buffer_insert(make_payload_buf("a\n"), &w, 1, 0) == 0);
  rejected = make_payload_buf("b\n");
  assert(ring_buffer_insert(rejected, &w, 1, 0) == -1);
  free_payload_buf(rejected);
  assert(w.q_count == 1);
  drain_ring(&w);
}

/* The replaced entry's payload and buffer are both freed (the overwrite once leaked them). */
static void test_insert_full_overwrite(void)
{
  struct sf_ring_buffer w;
  struct stats_buffer *old = make_payload_buf("a\n");

  memset(&w, 0, sizeof(w));
  assert(ring_buffer_insert(old, &w, 1, 1) == 0);
  test_free_watch(old, old->sf_data);
  assert(ring_buffer_insert(make_payload_buf("b\n"), &w, 1, 1) == 0);
  assert(test_free_watched_count() == 2u);
  test_free_watch(NULL, NULL);
  assert(w.q_count == 1);
  assert(w.d_count == 1);
  assert(strcmp(w.q_first->sf->sf_data, "b\n") == 0);
  drain_ring(&w);
}

/* Overwriting behind a `$` head relinks the new entry as the newest; the order is kept. */
static void test_insert_overwrite_schema_head_keeps_order(void)
{
  struct sf_ring_buffer w;
  char order[256];

  memset(&w, 0, sizeof(w));
  assert(ring_buffer_insert(make_payload_buf("$hdr\n"), &w, 3, 1) == 0);
  assert(ring_buffer_insert(make_payload_buf("a\n"), &w, 3, 1) == 0);
  assert(ring_buffer_insert(make_payload_buf("b\n"), &w, 3, 1) == 0);
  assert(ring_buffer_insert(make_payload_buf("c\n"), &w, 3, 1) == 0);
  assert(w.q_count == 3);
  ring_order(&w, order, sizeof(order));
  assert(strcmp(order, "$hdr\n|b\n|c\n|") == 0);
  assert(strcmp(w.q->sf->sf_data, "c\n") == 0);
  reset_hook();
  ring_buffer_resend_limited(&w, NULL, NULL, NULL, -1, -1, NULL);
  assert(strcmp(g_sent_log, "$hdr\n|b\nc\n|") == 0);
}

/* The only non-`$` entry is already the newest: its payload is swapped in place. */
static void test_insert_overwrite_victim_is_newest(void)
{
  struct sf_ring_buffer w;
  char order[256];

  memset(&w, 0, sizeof(w));
  assert(ring_buffer_insert(make_payload_buf("$hdr\n"), &w, 2, 1) == 0);
  assert(ring_buffer_insert(make_payload_buf("x\n"), &w, 2, 1) == 0);
  assert(ring_buffer_insert(make_payload_buf("y\n"), &w, 2, 1) == 0);
  ring_order(&w, order, sizeof(order));
  assert(strcmp(order, "$hdr\n|y\n|") == 0);
  assert(w.q == w.q_first->forward && w.q->forward == w.q_first);
  assert(ring_buffer_insert(make_payload_buf("z\n"), &w, 2, 1) == 0);
  ring_order(&w, order, sizeof(order));
  assert(strcmp(order, "$hdr\n|z\n|") == 0);
  drain_ring(&w);
}

static void test_insert_full_schema_protected(void)
{
  struct sf_ring_buffer w;
  struct stats_buffer *rejected;
  memset(&w, 0, sizeof(w));
  assert(ring_buffer_insert(make_payload_buf("$hdr\n"), &w, 1, 1) == 0);
  rejected = make_payload_buf("new\n");
  assert(ring_buffer_insert(rejected, &w, 1, 1) == -1);
  free_payload_buf(rejected);
  assert(w.q_count == 1);
  drain_ring(&w);
}

static void test_insert_full_prefers_non_schema_victim(void)
{
  struct sf_ring_buffer w;
  struct sf_queue *node;
  int saw_schema = 0;
  int saw_new = 0;
  int i;
  memset(&w, 0, sizeof(w));
  assert(ring_buffer_insert(make_payload_buf("$hdr\n"), &w, 2, 1) == 0);
  assert(ring_buffer_insert(make_payload_buf("old\n"), &w, 2, 1) == 0);
  assert(ring_buffer_insert(make_payload_buf("new\n"), &w, 2, 1) == 0);
  node = w.q_first;
  for (i = 0; i < w.q_count; i++) {
    if (node->sf != NULL && node->sf->sf_data != NULL) {
      if (strstr(node->sf->sf_data, "$hdr") != NULL)
        saw_schema = 1;
      if (strstr(node->sf->sf_data, "new") != NULL)
        saw_new = 1;
    }
    node = node->forward;
  }
  assert(saw_schema == 1);
  assert(saw_new == 1);
  drain_ring(&w);
}

static void test_resend_single_drains(void)
{
  struct sf_ring_buffer w;
  memset(&w, 0, sizeof(w));
  reset_hook();
  assert(ring_buffer_insert(make_payload_buf("1.0 job host x\n"), &w, -1, 1) == 0);
  ring_buffer_resend_limited(&w, NULL, NULL, NULL, -1, -1, NULL);
  assert(w.q_count == 0);
  assert(w.status == 0);
  assert(g_send_hook_calls == 1u);
}

static void test_resend_batch_merge(void)
{
  struct sf_ring_buffer w;
  memset(&w, 0, sizeof(w));
  reset_hook();
  assert(ring_buffer_insert(make_payload_buf("1.0 job host a\n"), &w, -1, 1) == 0);
  assert(ring_buffer_insert(make_payload_buf("1.0 job host b\n"), &w, -1, 1) == 0);
  assert(ring_buffer_insert(make_payload_buf("1.0 job host c\n"), &w, -1, 1) == 0);
  ring_buffer_resend_limited(&w, NULL, NULL, NULL, -1, -1, NULL);
  assert(w.q_count == 0);
  assert(w.status == 0);
  assert(g_send_hook_calls == 1u);
  assert(strcmp(g_last_payload, "1.0 job host a\n1.0 job host b\n1.0 job host c\n") == 0);
}

static void test_resend_schema_then_stats(void)
{
  struct sf_ring_buffer w;
  memset(&w, 0, sizeof(w));
  reset_hook();
  assert(ring_buffer_insert(make_payload_buf(" $hdr\n"), &w, -1, 1) == 0);
  assert(ring_buffer_insert(make_payload_buf("1.0 job host x\n"), &w, -1, 1) == 0);
  ring_buffer_resend_limited(&w, NULL, NULL, NULL, -1, -1, NULL);
  assert(w.q_count == 0);
  assert(g_send_hook_calls == 2u);
}

static void test_resend_stops_on_send_failure(void)
{
  struct sf_ring_buffer w;
  memset(&w, 0, sizeof(w));
  /* First payload succeeds; second schema send fails (hook fails after one good return). */
  reset_hook();
  g_fail_after_n = 1;
  assert(ring_buffer_insert(make_payload_buf("$hdr\n"), &w, -1, 1) == 0);
  assert(ring_buffer_insert(make_payload_buf("1.0 j h x\n"), &w, -1, 1) == 0);
  ring_buffer_resend_limited(&w, NULL, NULL, NULL, -1, -1, NULL);
  assert(w.status != 0);
  assert(w.q_count == 1);
  drain_ring(&w);
}

static void test_resend_limited_batches(void)
{
  struct sf_ring_buffer w;
  int processed = 0;

  memset(&w, 0, sizeof(w));
  reset_hook();
  assert(ring_buffer_insert(make_payload_buf("$hdr\n"), &w, -1, 1) == 0);
  for (int i = 0; i < 5; i++)
    assert(ring_buffer_insert(make_payload_buf("1.0 job host x\n"), &w, -1, 1) == 0);

  ring_buffer_resend_limited(&w, NULL, NULL, NULL, 1, -1, &processed);
  assert(processed > 0);
  assert(w.q_count > 0);
  assert(g_send_hook_calls == 1u);

  ring_buffer_resend_limited(&w, NULL, NULL, NULL, -1, -1, NULL);
  assert(w.q_count == 0);
}

static void test_rmq_batch_can_add(void)
{
  const size_t soft = 100;

  assert(STATS_BUFFER_RMQ_SOFT_MAX_BYTES == ((size_t)32 << 20));
  assert(stats_buffer_rmq_soft_max_bytes() == STATS_BUFFER_RMQ_SOFT_MAX_BYTES);

  /* First sample always allowed, even if larger than soft max. */
  assert(stats_buffer_rmq_batch_can_add(1, 0, soft + 50, soft) == 1);
  /* Nonempty batch: reject when sum would exceed soft max. */
  assert(stats_buffer_rmq_batch_can_add(1 + 60, 1, 50, soft) == 0);
  assert(stats_buffer_rmq_batch_can_add(1 + 40, 1, 50, soft) == 1);
  /* soft_max 0 disables the byte gate. */
  assert(stats_buffer_rmq_batch_can_add(1, 1, SIZE_MAX / 2, 0) == 1);
}

static void test_resend_soft_max_splits_multi_message(void)
{
  struct sf_ring_buffer w;
  /* Each payload is 20 bytes; soft max 35 allows one sample per message (1+20<=35,
   * 1+20+20>35) so three samples -> three publishes in one unlimited resend. */
  const char *p1 = "aaaaaaaaaaaaaaaaaaa\n"; /* 20 */
  const char *p2 = "bbbbbbbbbbbbbbbbbbb\n";
  const char *p3 = "ccccccccccccccccccc\n";

  assert(strlen(p1) == 20);
  memset(&w, 0, sizeof(w));
  reset_hook();
  stats_buffer_rmq_test_set_soft_max_bytes(35);
  assert(ring_buffer_insert(make_payload_buf(p1), &w, -1, 1) == 0);
  assert(ring_buffer_insert(make_payload_buf(p2), &w, -1, 1) == 0);
  assert(ring_buffer_insert(make_payload_buf(p3), &w, -1, 1) == 0);
  ring_buffer_resend_limited(&w, NULL, NULL, NULL, -1, -1, NULL);
  assert(w.q_count == 0);
  assert(w.status == 0);
  assert(g_send_hook_calls == 3u);
  stats_buffer_rmq_test_set_soft_max_bytes(0);
}

static void test_resend_soft_max_allows_merge_under_cap(void)
{
  struct sf_ring_buffer w;
  const char *p1 = "aaaaaaaaaaaaaaaaaaa\n"; /* 20 */
  const char *p2 = "bbbbbbbbbbbbbbbbbbb\n";

  memset(&w, 0, sizeof(w));
  reset_hook();
  /* 1+20+20 = 41 <= 50 -> one merged publish. */
  stats_buffer_rmq_test_set_soft_max_bytes(50);
  assert(ring_buffer_insert(make_payload_buf(p1), &w, -1, 1) == 0);
  assert(ring_buffer_insert(make_payload_buf(p2), &w, -1, 1) == 0);
  ring_buffer_resend_limited(&w, NULL, NULL, NULL, -1, -1, NULL);
  assert(w.q_count == 0);
  assert(g_send_hook_calls == 1u);
  assert(strcmp(g_last_payload, "aaaaaaaaaaaaaaaaaaa\nbbbbbbbbbbbbbbbbbbb\n") == 0);
  stats_buffer_rmq_test_set_soft_max_bytes(0);
}

/* Spill moves the oldest entries to the spool until the RAM window holds keep entries. */
static void test_spill_keeps_ram_window(void)
{
  char dir[512];
  struct stats_spool *sp = open_test_spool(dir, sizeof(dir));
  struct sf_ring_buffer w;
  struct stats_buffer *conn = make_payload_buf("");
  char order[256];
  char payload[32];

  memset(&w, 0, sizeof(w));
  for (int i = 0; i < 5; i++) {
    snprintf(payload, sizeof(payload), "s%d\n", i);
    assert(ring_buffer_insert(make_payload_buf(payload), &w, -1, 1) == 0);
  }
  assert(ring_buffer_spill(&w, sp, 3) == 0);
  assert(w.q_count == 3 && w.f_count == 2);
  assert(spooled_count(sp) == 2);
  ring_order(&w, order, sizeof(order));
  assert(strcmp(order, "s2\n|s3\n|s4\n|") == 0);

  /* At the window nothing moves; a failed append leaves the entry in RAM. */
  assert(ring_buffer_spill(&w, sp, 3) == 0);
  assert(spooled_count(sp) == 2);
  assert(ring_buffer_spill(&w, NULL, 0) == -EINVAL);
  assert(w.q_count == 3 && w.f_count == 2);

  /* Drain oldest first: the spooled records, then the RAM window. */
  reset_hook();
  ring_buffer_resend_limited(&w, sp, conn, NULL, -1, -1, NULL);
  assert(strcmp(g_sent_log, "s0\ns1\n|s2\ns3\ns4\n|") == 0);
  assert(w.q_count == 0 && stats_spool_empty(sp));
  free_payload_buf(conn);
  close_test_spool(sp, dir);
}

/* The spool (older) is sent before the RAM ring (newer), both share one budget, and the ring's
 * `$` still goes out alone. */
static void test_resend_spool_before_ring(void)
{
  char dir[512];
  struct stats_spool *sp = open_test_spool(dir, sizeof(dir));
  struct sf_ring_buffer w;
  struct stats_buffer *conn = make_payload_buf("");
  int processed = 0;

  memset(&w, 0, sizeof(w));
  assert(ring_buffer_insert(make_payload_buf("old0\n"), &w, -1, 1) == 0);
  assert(ring_buffer_insert(make_payload_buf("old1\n"), &w, -1, 1) == 0);
  assert(ring_buffer_spill(&w, sp, 0) == 0);
  assert(ring_buffer_insert(make_payload_buf("new0\n"), &w, -1, 1) == 0);
  assert(ring_buffer_insert(make_payload_buf("$hdr\n"), &w, -1, 1) == 0);

  reset_hook();
  ring_buffer_resend_limited(&w, sp, conn, NULL, 2, -1, &processed);
  assert(strcmp(g_sent_log, "old0\nold1\n|new0\n|") == 0);
  assert(processed == 3 && w.q_count == 1);
  assert(stats_spool_empty(sp));

  reset_hook();
  ring_buffer_resend_limited(&w, sp, conn, NULL, -1, -1, &processed);
  assert(strcmp(g_sent_log, "$hdr\n|") == 0);
  assert(processed == 1 && w.r_count == 4 && w.q_count == 0);
  free_payload_buf(conn);
  close_test_spool(sp, dir);
}

/* Replace the spool's only segment with a directory so every read of it fails (EISDIR). */
static void break_spool_segment(const char *dir)
{
  char path[1024] = "";
  DIR *d = opendir(dir);
  struct dirent *de;
  int found = 0;

  assert(d != NULL);
  while ((de = readdir(d)) != NULL) {
    if (strncmp(de->d_name, "spool-", 6) != 0)
      continue;
    assert(snprintf(path, sizeof(path), "%s/%s", dir, de->d_name) < (int)sizeof(path));
    found++;
  }
  assert(closedir(d) == 0);
  assert(found == 1);
  assert(unlink(path) == 0);
  assert(mkdir(path, 0700) == 0);
}

/* A spool that cannot be read does not starve the RAM ring; its records stay spooled. */
static void test_resend_unreadable_spool_sends_ring(void)
{
  char dir[512];
  struct stats_spool *sp = open_test_spool(dir, sizeof(dir));
  struct sf_ring_buffer w;
  struct stats_buffer *conn = make_payload_buf("");
  int processed = 0;

  memset(&w, 0, sizeof(w));
  assert(ring_buffer_insert(make_payload_buf("old0\n"), &w, -1, 1) == 0);
  assert(ring_buffer_spill(&w, sp, 0) == 0);
  break_spool_segment(dir);
  assert(ring_buffer_insert(make_payload_buf("new0\n"), &w, -1, 1) == 0);
  assert(ring_buffer_insert(make_payload_buf("new1\n"), &w, -1, 1) == 0);

  reset_hook();
  ring_buffer_resend_limited(&w, sp, conn, NULL, -1, -1, &processed);
  assert(strcmp(g_sent_log, "new0\nnew1\n|") == 0);
  assert(processed == 2 && w.status == 0 && w.q_count == 0);
  assert(spooled_count(sp) == 1);
  free_payload_buf(conn);
  close_test_spool(sp, dir);
}

/* A failed publish commits nothing and ends the call: the records stay spooled and the ring is
 * not sent ahead of them. */
static void test_resend_spool_failure_keeps_records(void)
{
  char dir[512];
  struct stats_spool *sp = open_test_spool(dir, sizeof(dir));
  struct sf_ring_buffer w;
  struct stats_buffer *conn = make_payload_buf("");

  memset(&w, 0, sizeof(w));
  assert(ring_buffer_insert(make_payload_buf("old0\n"), &w, -1, 1) == 0);
  assert(ring_buffer_spill(&w, sp, 0) == 0);
  assert(ring_buffer_insert(make_payload_buf("new0\n"), &w, -1, 1) == 0);
  reset_hook();
  g_fail_after_n = 0;
  ring_buffer_resend_limited(&w, sp, conn, NULL, -1, -1, NULL);
  assert(w.status != 0 && g_send_hook_calls == 1);
  assert(spooled_count(sp) == 1 && w.q_count == 1);

  reset_hook();
  ring_buffer_resend_limited(&w, sp, conn, NULL, -1, -1, NULL);
  assert(w.status == 0 && w.q_count == 0);
  assert(strcmp(g_sent_log, "old0\n|new0\n|") == 0);
  assert(stats_spool_empty(sp));
  free_payload_buf(conn);
  close_test_spool(sp, dir);
}

/* The `$`-always-full invariant and tier selection (stats_buffer_row_tier_decide). */
static void test_collect_assembles_tier_rows(void)
{
  struct stats_buffer_collect_fixture fx;
  struct stats_buffer *sf;
  const unsigned long long vals[2] = {5, 6};

  assert(stats_buffer_collect_fixture_init(&fx, "a,E b,E,R=S", vals, 2) == 0);
  collect_tier_set_enabled(1);
  collect_tier_set_phase(COLLECT_FAST_ONLY);
  reset_hook();
  sf = make_payload_buf("");
  assert(stats_buffer_collect(sf) == 0);
  /* The payload keeps only the room for the send-time `%spool` line once collected. */
  assert(sf->sf_data_cap == sf->sf_data_len + 1 + SPOOL_HEADROOM_MARK_MAX);
  assert(strstr(sf->sf_data, "host_tt dev0 @fast 5") != NULL);
  assert(strstr(sf->sf_data, " 6") == NULL);
  free_payload_buf(sf);

  collect_tier_set_phase(COLLECT_FULL);
  sf = make_payload_buf("");
  assert(stats_buffer_collect(sf) == 0);
  assert(strstr(sf->sf_data, "host_tt dev0 @full 5 6") != NULL);
  free_payload_buf(sf);
  stats_buffer_collect_fixture_teardown(&fx);
}

static void test_row_tier_decision(void)
{
  /* Slow tier disabled -> legacy full-width rows regardless of phase/payload. */
  assert(stats_buffer_row_tier_decide(0, 0, COLLECT_FAST_ONLY) == STATS_ROW_LEGACY);
  assert(stats_buffer_row_tier_decide(1, 0, COLLECT_FULL) == STATS_ROW_LEGACY);

  /* Enabled: regular fast/full samples follow the phase. */
  assert(stats_buffer_row_tier_decide(0, 1, COLLECT_FAST_ONLY) == STATS_ROW_FAST);
  assert(stats_buffer_row_tier_decide(0, 1, COLLECT_FULL) == STATS_ROW_FULL);

  /* `$`/schema payloads are always full, even mid fast phase (never @fast). */
  assert(stats_buffer_row_tier_decide(1, 1, COLLECT_FAST_ONLY) == STATS_ROW_FULL);
  assert(stats_buffer_row_tier_decide(1, 1, COLLECT_FULL) == STATS_ROW_FULL);
}

int main(void)
{
  test_row_tier_decision();
  test_collect_assembles_tier_rows();
  test_insert_empty_and_append();
  test_insert_full_no_overwrite();
  test_insert_full_overwrite();
  test_insert_full_schema_protected();
  test_insert_full_prefers_non_schema_victim();
  test_resend_single_drains();
  test_resend_batch_merge();
  test_resend_schema_then_stats();
  test_resend_stops_on_send_failure();
  test_resend_limited_batches();
  test_rmq_batch_can_add();
  test_resend_soft_max_splits_multi_message();
  test_resend_soft_max_allows_merge_under_cap();
  test_insert_overwrite_schema_head_keeps_order();
  test_insert_overwrite_victim_is_newest();
  test_spill_keeps_ram_window();
  test_resend_spool_before_ring();
  test_resend_unreadable_spool_sends_ring();
  test_resend_spool_failure_keeps_records();
  reset_hook();
  printf("test_ring_buffer passed\n");
  return 0;
}
