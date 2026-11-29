/*
 * Ring buffer / stats_buffer integration tests (STATS_BUFFER_TEST_SEND_HOOK in stats_buffer_rmq.c).
 * Exercises ring_buffer_insert, ring_buffer_resend_limited, ring_buffer_load_file,
 * ring_buffer_truncate without a live broker.
 */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>

#include "cpuid.h"
#include "collect_tier.h"
#include "stats.h"
#include "stats_buffer.h"
#include "stats_buffer_rows.h"
#include "test_stats_buffer_collect_stubs.h"

char jobid[80] = "-";
double send_freq = 1.0;
int nr_cpus = 1;
int n_pmcs = 0;
processor_t processor = PROCESSOR_UNKNOWN;

static unsigned g_send_hook_calls;
static char *g_last_payload;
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
  return 0;
}

/* With -Wl,--wrap=calloc, a positive count makes the Nth calloc from now return NULL. Ring node
 * allocation is the only calloc on the load path. */
static int g_calloc_fail_at;

void *__real_calloc(size_t n, size_t size);
void *__wrap_calloc(size_t n, size_t size);

void *__wrap_calloc(size_t n, size_t size)
{
  if (g_calloc_fail_at > 0 && --g_calloc_fail_at == 0)
    return NULL;
  return __real_calloc(n, size);
}

static void reset_hook(void)
{
  g_send_hook_calls = 0;
  free(g_last_payload);
  g_last_payload = NULL;
  g_fail_after_n = -1;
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
  ring_buffer_resend_limited(w, -1, -1, NULL);
  assert(w->q_count == 0);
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

static void test_insert_full_overwrite(void)
{
  struct sf_ring_buffer w;
  memset(&w, 0, sizeof(w));
  assert(ring_buffer_insert(make_payload_buf("a\n"), &w, 1, 1) == 0);
  assert(ring_buffer_insert(make_payload_buf("b\n"), &w, 1, 1) == 0);
  assert(w.q_count == 1);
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
  ring_buffer_resend_limited(&w, -1, -1, NULL);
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
  ring_buffer_resend_limited(&w, -1, -1, NULL);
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
  ring_buffer_resend_limited(&w, -1, -1, NULL);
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
  ring_buffer_resend_limited(&w, -1, -1, NULL);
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

  ring_buffer_resend_limited(&w, 1, -1, &processed);
  assert(processed > 0);
  assert(w.q_count > 0);
  assert(g_send_hook_calls == 1u);

  ring_buffer_resend_limited(&w, -1, -1, NULL);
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
  ring_buffer_resend_limited(&w, -1, -1, NULL);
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
  ring_buffer_resend_limited(&w, -1, -1, NULL);
  assert(w.q_count == 0);
  assert(g_send_hook_calls == 1u);
  assert(strcmp(g_last_payload, "aaaaaaaaaaaaaaaaaaa\nbbbbbbbbbbbbbbbbbbb\n") == 0);
  stats_buffer_rmq_test_set_soft_max_bytes(0);
}

static void test_load_file_two_records(void)
{
  struct sf_ring_buffer w;
  FILE *f = tmpfile();
  assert(f != NULL);
  assert(fputs("line1\n", f) >= 0);
  assert(fputs("\n", f) >= 0);
  assert(fputs("line2\n", f) >= 0);
  rewind(f);
  memset(&w, 0, sizeof(w));
  assert(ring_buffer_load_file(f, &w, "127.0.0.1", "5672", "q", "u", "p", -1, 1) == 0);
  /* Two records: line1 block, blank separator, line2 block; final insert flushes last. */
  assert(w.q_count == 2);
  assert(w.l_count == 2);
  fclose(f);
  drain_ring(&w);
}

static void test_load_file_leading_blank_skipped(void)
{
  struct sf_ring_buffer w;
  FILE *f = tmpfile();
  assert(f != NULL);
  assert(fputs("\n\n", f) >= 0);
  assert(fputs("a\n", f) >= 0);
  /* No blank line after the record: only the final ring_buffer_insert flushes "a". */
  rewind(f);
  memset(&w, 0, sizeof(w));
  assert(ring_buffer_load_file(f, &w, "127.0.0.1", "5672", "q", "u", "p", -1, 1) == 0);
  assert(w.q_count == 1);
  fclose(f);
  drain_ring(&w);
}

static void test_load_file_open_fails(void)
{
  struct sf_ring_buffer w;
  FILE *f = tmpfile();
  memset(&w, 0, sizeof(w));
  assert(ring_buffer_load_file(f, &w, NULL, "5672", "q", "u", "p", -1, 1) == -1);
  fclose(f);
}

/* Entries queued before a failed load stay; nothing from the file does. */
static void test_load_file_partial_failure_rolls_back(void)
{
  struct sf_ring_buffer w;
  FILE *f = tmpfile();
  assert(f != NULL);
  assert(fputs("r1\n\nr2\n\nr3\n", f) >= 0);
  rewind(f);
  memset(&w, 0, sizeof(w));
  reset_hook();
  assert(ring_buffer_insert(make_payload_buf("$ old\n"), &w, -1, 1) == 0);
  /* r1 links a ring node; the node calloc for r2 fails. */
  g_calloc_fail_at = 2;
  assert(ring_buffer_load_file(f, &w, "127.0.0.1", "5672", "q", "u", "p", -1, 1) == -1);
  g_calloc_fail_at = 0;
  fclose(f);
  assert(w.q_count == 1);
  assert(w.l_count == 0);
  ring_buffer_resend_limited(&w, -1, -1, NULL);
  assert(g_send_hook_calls == 1u);
  assert(strcmp(g_last_payload, "$ old\n") == 0);
}

static void test_truncate_drops_newest(void)
{
  struct sf_ring_buffer w;

  memset(&w, 0, sizeof(w));
  reset_hook();
  assert(ring_buffer_insert(make_payload_buf("a\n"), &w, -1, 1) == 0);
  assert(ring_buffer_insert(make_payload_buf("b\n"), &w, -1, 1) == 0);
  assert(ring_buffer_insert(make_payload_buf("c\n"), &w, -1, 1) == 0);
  ring_buffer_truncate(&w, 5);
  assert(w.q_count == 3);
  ring_buffer_truncate(&w, 1);
  assert(w.q_count == 1);
  assert(w.q == w.q_first);
  assert(ring_buffer_insert(make_payload_buf("d\n"), &w, -1, 1) == 0);
  ring_buffer_resend_limited(&w, -1, -1, NULL);
  assert(w.q_count == 0);
  assert(strcmp(g_last_payload, "a\nd\n") == 0);

  assert(ring_buffer_insert(make_payload_buf("e\n"), &w, -1, 1) == 0);
  ring_buffer_truncate(&w, 0);
  assert(w.q_count == 0);
  assert(w.q == NULL && w.q_first == NULL);
  ring_buffer_truncate(&w, 0);
  assert(w.q_count == 0);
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
  test_load_file_two_records();
  test_load_file_leading_blank_skipped();
  test_load_file_open_fails();
  test_load_file_partial_failure_rolls_back();
  test_truncate_drops_newest();
  reset_hook();
  printf("test_ring_buffer passed\n");
  return 0;
}
