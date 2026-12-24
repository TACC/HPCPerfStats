/*
 * Send-time `%spool` trailer on every published body (STATS_BUFFER_TEST_SEND_HOOK): ring single
 * entry, merged ring batch, `$` alone and spool batches; written in place into reserved room.
 */
#include <assert.h>
#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cpuid.h"
#include "collect_tier.h"
#include "spool_headroom.h"
#include "stats.h"
#include "stats_buffer.h"
#include "stats_spool.h"
#include "test_rm_tree.h"
#include "test_stats_buffer_collect_stubs.h"

char jobid[80] = "-";
double send_freq = 1.0;
double rmq_confirm_timeout = 60;
int nr_cpus = 1;
int n_pmcs = 0;
processor_t processor = PROCESSOR_UNKNOWN;

#define TRAILER "%spool v=1 t=1767225660.500000 left_s=172500 bind=records\n"
#define MAX_SENT 16

struct sent_body {
  char *text;       /* copy of the published bytes */
  const char *data; /* the sf_data pointer the sender handed over */
  size_t len;       /* sf_data_len */
};

static struct sent_body g_sent[MAX_SENT];
static int g_nsent;
static int g_fail_next;

int stats_buffer_test_send_hook(struct stats_buffer *sf)
{
  assert(sf != NULL && sf->sf_data != NULL);
  if (g_fail_next) {
    g_fail_next = 0;
    return -1;
  }
  assert(g_nsent < MAX_SENT);
  g_sent[g_nsent].text = strdup(sf->sf_data);
  assert(g_sent[g_nsent].text != NULL);
  g_sent[g_nsent].data = sf->sf_data;
  g_sent[g_nsent].len = sf->sf_data_len;
  g_nsent++;
  return 0;
}

static void reset_sent(void)
{
  for (int i = 0; i < g_nsent; i++)
    free(g_sent[i].text);
  g_nsent = 0;
  g_fail_next = 0;
}

/* A ring entry built like stats_buffer_collect leaves it: room for a trailer after the NUL. */
static struct stats_buffer *make_entry(const char *payload, size_t spare)
{
  struct stats_buffer *sf = calloc(1, sizeof(*sf));
  size_t len = strlen(payload);

  assert(sf != NULL);
  assert(stats_buffer_open(sf, "127.0.0.1", "5672", "q", "u", "p") == 0);
  free(sf->sf_data);
  sf->sf_data = malloc(len + 1 + spare);
  assert(sf->sf_data != NULL);
  memcpy(sf->sf_data, payload, len + 1);
  sf->sf_data_len = len;
  sf->sf_data_cap = len + 1 + spare;
  return sf;
}

static void free_entry(struct stats_buffer *sf)
{
  stats_buffer_close(sf);
  free(sf);
}

/* The body ends with exactly one `%spool v=1 ` line followed by "\n", strlen matches the length
 * the sender passed, and the first non-blank line is a sample header or `$`. */
static void assert_trailed(const struct sent_body *b)
{
  const char *p = b->text;
  const char *last;
  size_t n = strlen(b->text);

  assert(n == b->len);
  assert(n > 0 && b->text[n - 1] == '\n');
  assert(strstr(b->text, "%spool ") == strstr(b->text, "\n%spool v=1 ") + 1);
  last = strrchr(b->text, '%');
  assert(last != NULL && last > b->text && last[-1] == '\n');
  assert(strcmp(last, TRAILER) == 0);
  while (*p != '\0' && isspace((unsigned char)*p))
    p++;
  assert(*p == '$' || isdigit((unsigned char)*p));
}

static struct stats_spool *open_spool(char *dir, size_t dir_len)
{
  const char *tmp = getenv("TMPDIR");
  struct stats_spool_config cfg = {0};
  struct stats_spool *sp;

  assert(snprintf(dir, dir_len, "%s/test_trailer_spool.XXXXXX",
                  tmp != NULL && tmp[0] != '\0' ? tmp : "/tmp") < (int)dir_len);
  assert(mkdtemp(dir) != NULL);
  cfg.dir = dir;
  cfg.record_cap = 100;
  sp = stats_spool_open(&cfg);
  assert(sp != NULL);
  return sp;
}

static void close_spool(struct stats_spool *sp, const char *dir)
{
  assert(stats_spool_close(sp) == 0);
  assert(test_rm_tree(dir) == 0);
}

/* A single entry is published from its own buffer (no copy) with the trailer appended. */
static void test_single_entry_in_place(void)
{
  struct sf_ring_buffer w = {0};
  struct stats_buffer *sf = make_entry("\n1.000000 - h1\nt - 1\n", SPOOL_HEADROOM_MARK_MAX);
  const char *data = sf->sf_data;

  assert(ring_buffer_insert(sf, &w, -1, 1) == 0);
  reset_sent();
  ring_buffer_resend_limited(&w, NULL, NULL, TRAILER, -1, -1, NULL);
  assert(g_nsent == 1 && w.q_count == 0);
  assert(g_sent[0].data == data);
  assert_trailed(&g_sent[0]);
  assert(strncmp(g_sent[0].text, "\n1.000000 - h1\nt - 1\n%spool ", 28) == 0);
  reset_sent();
}

/* After a failed publish the entry reads back byte-identical, and a spill stores those bytes. */
static void test_failed_send_restores_entry(void)
{
  char dir[512];
  struct stats_spool *sp = open_spool(dir, sizeof(dir));
  struct stats_buffer *conn = make_entry("", 0);
  struct sf_ring_buffer w = {0};
  const char *body = "\n2.000000 - h1\nt - 2\n";

  assert(ring_buffer_insert(make_entry(body, SPOOL_HEADROOM_MARK_MAX), &w, -1, 1) == 0);
  reset_sent();
  g_fail_next = 1;
  ring_buffer_resend_limited(&w, NULL, NULL, TRAILER, -1, -1, NULL);
  assert(w.status != 0 && w.q_count == 1);
  assert(strcmp(w.q_first->sf->sf_data, body) == 0);
  assert(w.q_first->sf->sf_data_len == strlen(body));

  assert(ring_buffer_spill(&w, sp, 0) == 0);
  reset_sent();
  ring_buffer_resend_limited(&w, sp, conn, TRAILER, -1, -1, NULL);
  assert(g_nsent == 1);
  assert_trailed(&g_sent[0]);
  assert(strncmp(g_sent[0].text, body, strlen(body)) == 0);
  assert(strlen(g_sent[0].text) == strlen(body) + strlen(TRAILER));
  reset_sent();
  free_entry(conn);
  close_spool(sp, dir);
}

/* Merged ring samples and a `$` alone each carry one trailer; one call shares one trailer. */
static void test_merged_and_schema(void)
{
  struct sf_ring_buffer w = {0};
  int processed = 0;

  assert(ring_buffer_insert(make_entry("\n1.0 - h\nt - 1\n", SPOOL_HEADROOM_MARK_MAX), &w, -1, 1) ==
         0);
  assert(ring_buffer_insert(make_entry("\n2.0 - h\nt - 2\n", SPOOL_HEADROOM_MARK_MAX), &w, -1, 1) ==
         0);
  assert(ring_buffer_insert(
             make_entry("$hpcperfstats 3\n!t a\n\n3.0 - h\nt - 3\n", SPOOL_HEADROOM_MARK_MAX), &w,
             -1, 1) == 0);
  reset_sent();
  ring_buffer_resend_limited(&w, NULL, NULL, TRAILER, -1, -1, &processed);
  assert(g_nsent == 2 && processed == 3 && w.q_count == 0);
  assert(strcmp(g_sent[0].text, "\n1.0 - h\nt - 1\n\n2.0 - h\nt - 2\n" TRAILER) == 0);
  assert(strcmp(g_sent[1].text, "$hpcperfstats 3\n!t a\n\n3.0 - h\nt - 3\n" TRAILER) == 0);
  for (int i = 0; i < g_nsent; i++)
    assert_trailed(&g_sent[i]);
  reset_sent();
}

/* Spool batches (samples, and a `$` record alone) carry the trailer too. */
static void test_spool_batches(void)
{
  char dir[512];
  struct stats_spool *sp = open_spool(dir, sizeof(dir));
  struct stats_buffer *conn = make_entry("", 0);
  struct sf_ring_buffer w = {0};

  assert(ring_buffer_insert(make_entry("\n1.0 - h\nt - 1\n", 0), &w, -1, 1) == 0);
  assert(ring_buffer_insert(make_entry("\n2.0 - h\nt - 2\n", 0), &w, -1, 1) == 0);
  assert(ring_buffer_insert(make_entry("$x 1\n!t a\n\n3.0 - h\nt - 3\n", 0), &w, -1, 1) == 0);
  assert(ring_buffer_spill(&w, sp, 0) == 0);
  reset_sent();
  ring_buffer_resend_limited(&w, sp, conn, TRAILER, -1, -1, NULL);
  assert(g_nsent == 2 && stats_spool_empty(sp));
  assert(strcmp(g_sent[0].text, "\n1.0 - h\nt - 1\n\n2.0 - h\nt - 2\n" TRAILER) == 0);
  assert(strcmp(g_sent[1].text, "$x 1\n!t a\n\n3.0 - h\nt - 3\n" TRAILER) == 0);
  for (int i = 0; i < g_nsent; i++)
    assert_trailed(&g_sent[i]);
  reset_sent();
  free_entry(conn);
  close_spool(sp, dir);
}

/* With a trailer, ring and spool bodies stay within the soft max (the trailer counts). */
static void test_soft_max_counts_trailer(void)
{
  char dir[512];
  struct stats_spool *sp = open_spool(dir, sizeof(dir));
  struct stats_buffer *conn = make_entry("", 0);
  struct sf_ring_buffer w = {0};
  /* Room for two 15-byte samples, a trailer and the NUL, not three. */
  size_t soft_max = 2 * 15 + strlen(TRAILER) + 1;

  stats_buffer_rmq_test_set_soft_max_bytes(soft_max);
  for (int i = 0; i < 3; i++) {
    char body[32];

    snprintf(body, sizeof(body), "\n%d.0 - h\nt - %d\n", i, i);
    assert(strlen(body) == 15);
    assert(ring_buffer_insert(make_entry(body, SPOOL_HEADROOM_MARK_MAX), &w, -1, 1) == 0);
  }
  reset_sent();
  ring_buffer_resend_limited(&w, NULL, NULL, TRAILER, -1, -1, NULL);
  assert(g_nsent == 2);
  for (int i = 0; i < g_nsent; i++) {
    assert_trailed(&g_sent[i]);
    assert(g_sent[i].len + 1 <= soft_max);
  }

  for (int i = 0; i < 3; i++) {
    char body[32];

    snprintf(body, sizeof(body), "\n%d.0 - h\nt - %d\n", i, i);
    assert(ring_buffer_insert(make_entry(body, 0), &w, -1, 1) == 0);
  }
  assert(ring_buffer_spill(&w, sp, 0) == 0);
  reset_sent();
  ring_buffer_resend_limited(&w, sp, conn, TRAILER, -1, -1, NULL);
  assert(g_nsent == 2);
  for (int i = 0; i < g_nsent; i++) {
    assert_trailed(&g_sent[i]);
    assert(g_sent[i].len + 1 <= soft_max);
  }
  stats_buffer_rmq_test_set_soft_max_bytes(0);
  reset_sent();
  free_entry(conn);
  close_spool(sp, dir);
}

/* A NULL trailer sends today's bytes. */
static void test_null_trailer_unchanged(void)
{
  struct sf_ring_buffer w = {0};

  assert(ring_buffer_insert(make_entry("\n1.0 - h\nt - 1\n", SPOOL_HEADROOM_MARK_MAX), &w, -1, 1) ==
         0);
  reset_sent();
  ring_buffer_resend_limited(&w, NULL, NULL, NULL, -1, -1, NULL);
  assert(g_nsent == 1 && strcmp(g_sent[0].text, "\n1.0 - h\nt - 1\n") == 0);
  reset_sent();
}

/* An entry without reserved room is sent whole, never cut, and without a trailer. */
static void test_no_room_sends_body_whole(void)
{
  struct sf_ring_buffer w = {0};

  assert(ring_buffer_insert(make_entry("\n1.0 - h\nt - 1\n", 0), &w, -1, 1) == 0);
  reset_sent();
  ring_buffer_resend_limited(&w, NULL, NULL, TRAILER, -1, -1, NULL);
  assert(g_nsent == 1 && strcmp(g_sent[0].text, "\n1.0 - h\nt - 1\n") == 0);
  assert(g_sent[0].len == strlen(g_sent[0].text));
  reset_sent();
}

/* Inserts are counted with their spool framing, so the byte rate matches the spool writes. */
static void test_insert_counters(void)
{
  struct sf_ring_buffer w = {0};
  const char *body = "\n1.0 - h\nt - 1\n";

  assert(ring_buffer_insert(make_entry(body, 0), &w, -1, 1) == 0);
  assert(ring_buffer_insert(make_entry(body, 0), &w, -1, 1) == 0);
  assert(w.in_records == 2);
  assert(w.in_bytes == 2 * stats_spool_record_bytes(strlen(body)));
  assert(stats_spool_record_bytes(15) == strlen("#spool 15\n") + 15);
  assert(stats_spool_record_bytes(1234567) == strlen("#spool 1234567\n") + 1234567);
  reset_sent();
  ring_buffer_resend_limited(&w, NULL, NULL, NULL, -1, -1, NULL);
  reset_sent();
}

/* stats_buffer_collect leaves room for the trailer after the payload's NUL. */
static void test_collect_reserves_trailer_room(void)
{
  struct stats_buffer_collect_fixture fx;
  const unsigned long long vals[2] = {5, 6};
  struct stats_buffer *sf = make_entry("", 0);

  assert(stats_buffer_collect_fixture_init(&fx, "a,E b,E", vals, 2) == 0);
  assert(stats_buffer_collect(sf) == 0);
  assert(sf->sf_data_cap == sf->sf_data_len + 1 + SPOOL_HEADROOM_MARK_MAX);
  free_entry(sf);
  stats_buffer_collect_fixture_teardown(&fx);
}

int main(void)
{
  test_single_entry_in_place();
  test_failed_send_restores_entry();
  test_merged_and_schema();
  test_spool_batches();
  test_soft_max_counts_trailer();
  test_null_trailer_unchanged();
  test_no_room_sends_body_whole();
  test_insert_counters();
  test_collect_reserves_trailer_room();
  printf("test_stats_buffer_trailer: ok\n");
  return 0;
}
