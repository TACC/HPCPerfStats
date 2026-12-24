/*
 * Broker block handling and publisher confirms (STATS_BUFFER_TEST_SEND_HOOK): the hook stands
 * for the socket and stats_buffer_rmq_handle_method for the frames the broker sends
 * (connection.blocked / unblocked, basic.ack / basic.nack). The monotonic clock is set by the
 * test. Covers: a send while blocked is skipped without a write, a disconnect or a backoff;
 * ring entries drop and spool batches commit only on ack (multiple too); nack, disconnect and
 * rmq_confirm_timeout expiry rewind and resend; the timeout clock stops while blocked; the
 * in-flight table holds at most STATS_BUFFER_RMQ_RESEND_MAX_BATCHES messages; spill and a full
 * ring's overwrite skip in-flight entries; the rmq_confirm_timeout conf key.
 */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <rabbitmq-c/amqp.h>
#include <rabbitmq-c/framing.h>

#include "cpuid.h"
#include "monitor_daemon.h"
#include "monitor_options.h"
#include "spool_headroom.h"
#include "stats_buffer.h"
#include "stats_buffer_rmq_internal.h"
#include "stats_buffer_rmq_policy.h"
#include "stats_spool.h"
#include "test_rm_tree.h"

char jobid[80] = "-";
int nr_cpus = 1;
int n_pmcs = 0;
processor_t processor = PROCESSOR_UNKNOWN;

#define TRAILER "%spool v=1 t=1.000000 left_s=60 bind=records\n"
#define SEC 1000000L

static int g_nsent;   /* bodies the hook was handed */
static int g_confirm; /* 1: the hook confirms each publish itself (tag 0) */
static char g_last[256];

int stats_buffer_test_send_hook(struct stats_buffer *sf)
{
  g_nsent++;
  snprintf(g_last, sizeof(g_last), "%s", sf->sf_data);
  return g_confirm ? 0 : STATS_BUFFER_TEST_SEND_UNCONFIRMED;
}

static void ack(uint64_t tag, int multiple)
{
  amqp_basic_ack_t m = {.delivery_tag = tag, .multiple = multiple};

  stats_buffer_rmq_handle_method(AMQP_BASIC_ACK_METHOD, &m);
}

static void nack(uint64_t tag, int multiple)
{
  amqp_basic_nack_t m = {.delivery_tag = tag, .multiple = multiple, .requeue = 0};

  stats_buffer_rmq_handle_method(AMQP_BASIC_NACK_METHOD, &m);
}

static void set_blocked(int on)
{
  amqp_connection_blocked_t m = {.reason = amqp_cstring_bytes("low on memory")};

  stats_buffer_rmq_handle_method(on ? AMQP_CONNECTION_BLOCKED_METHOD
                                    : AMQP_CONNECTION_UNBLOCKED_METHOD,
                                 on ? (const void *)&m : NULL);
}

static struct stats_buffer *make_entry(const char *payload)
{
  struct stats_buffer *sf = calloc(1, sizeof(*sf));
  size_t len = strlen(payload);

  assert(sf != NULL);
  assert(stats_buffer_open(sf, "127.0.0.1", "5672", "q", "u", "p") == 0);
  free(sf->sf_data);
  sf->sf_data = malloc(len + 1 + SPOOL_HEADROOM_MARK_MAX);
  assert(sf->sf_data != NULL);
  memcpy(sf->sf_data, payload, len + 1);
  sf->sf_data_len = len;
  sf->sf_data_cap = len + 1 + SPOOL_HEADROOM_MARK_MAX;
  return sf;
}

static void insert_samples(struct sf_ring_buffer *w, int first, int n)
{
  char text[64];

  for (int i = first; i < first + n; i++) {
    snprintf(text, sizeof(text), "\n%d.000000 - h1\nt - %d\n", i, i);
    assert(ring_buffer_insert(make_entry(text), w, -1, 1) == 0);
  }
}

/* `$` payloads go out one per message. */
static void insert_schemas(struct sf_ring_buffer *w, int n)
{
  for (int i = 0; i < n; i++)
    assert(ring_buffer_insert(make_entry("$hpcperfstats 3\n!t a\n"), w, -1, 1) == 0);
}

static void resend(struct sf_ring_buffer *w, struct stats_spool *sp, struct stats_buffer *conn)
{
  ring_buffer_resend_limited(w, sp, conn, TRAILER, -1, -1, NULL);
}

/* Fresh connection state (delivery tags restart at 1), a set clock, unconfirmed publishes. */
static void setup(void)
{
  stats_buffer_rmq_shutdown();
  stats_buffer_test_set_monotonic_us(100 * SEC);
  g_nsent = 0;
  g_confirm = 0;
}

/* Rewind what is in flight and send the rest with hook-confirmed publishes, so the ring is
 * empty (its entries freed) and the in-flight table clear for the next case. */
static void teardown(struct sf_ring_buffer *w, struct stats_spool *sp, struct stats_buffer *conn)
{
  set_blocked(0);
  ring_buffer_rewind_unconfirmed(w, sp);
  g_confirm = 1;
  while (w->q_count > 0 || (sp != NULL && !stats_spool_empty(sp)))
    resend(w, sp, conn);
  g_confirm = 0;
  assert(w->q_inflight == 0);
}

static struct stats_spool *open_spool(char *dir, size_t dir_len)
{
  const char *tmp = getenv("TMPDIR");
  struct stats_spool_config cfg = {0};
  struct stats_spool *sp;

  assert(snprintf(dir, dir_len, "%s/test_rmq_blocked.XXXXXX",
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

static unsigned long spooled(const struct stats_spool *sp)
{
  struct stats_spool_counters c;

  stats_spool_get_counters(sp, &c);
  return c.spooled;
}

/* connection.blocked: the send is skipped (no write), the connection stays and no backoff is
 * armed; connection.unblocked resumes sending. */
static void test_blocked_send_skipped_without_disconnect_or_backoff(void)
{
  struct sf_ring_buffer w = {0};
  struct stats_buffer *sf = make_entry("\n1.000000 - h1\nt - 1\n");
  unsigned long gen;
  uint64_t tag = 99;

  setup();
  gen = stats_buffer_rmq_conn_gen();
  set_blocked(1);
  assert(stats_buffer_rmq_blocked());
  assert(stats_buffer_send_payload(sf, &tag) == STATS_BUFFER_SEND_BLOCKED);
  assert(g_nsent == 0 && tag == 0);
  assert(stats_buffer_rmq_conn_gen() == gen && !stats_buffer_rmq_in_recovery());

  insert_samples(&w, 2, 2);
  resend(&w, NULL, NULL);
  assert(g_nsent == 0 && w.status == 0 && w.q_count == 2 && w.q_inflight == 0);
  assert(stats_buffer_rmq_conn_gen() == gen && !stats_buffer_rmq_in_recovery());

  set_blocked(0);
  assert(!stats_buffer_rmq_blocked());
  resend(&w, NULL, NULL);
  assert(g_nsent == 1 && w.q_count == 2 && w.q_inflight == 2);
  teardown(&w, NULL, NULL);
  stats_buffer_close(sf);
  free(sf);
}

/* Ring entries leave only on the broker's ack; one multiple ack releases every tag up to it. */
static void test_ring_dropped_only_on_ack(void)
{
  struct sf_ring_buffer w = {0};

  setup();
  insert_schemas(&w, 3);
  resend(&w, NULL, NULL);
  assert(g_nsent == 3 && w.q_count == 3 && w.q_inflight == 3);

  ring_buffer_settle_confirms(&w, NULL);
  assert(w.q_count == 3);
  ack(1, 0);
  ring_buffer_settle_confirms(&w, NULL);
  assert(w.q_count == 2 && w.q_inflight == 2);
  ack(3, 1);
  ring_buffer_settle_confirms(&w, NULL);
  assert(w.q_count == 0 && w.q_inflight == 0);
  teardown(&w, NULL, NULL);
}

/* A later tag acked first waits for the older one: entries leave oldest first. */
static void test_out_of_order_ack_waits_for_oldest(void)
{
  struct sf_ring_buffer w = {0};

  setup();
  insert_schemas(&w, 2);
  resend(&w, NULL, NULL);
  ack(2, 0);
  ring_buffer_settle_confirms(&w, NULL);
  assert(w.q_count == 2 && w.q_inflight == 2);
  ack(1, 0);
  ring_buffer_settle_confirms(&w, NULL);
  assert(w.q_count == 0);
  teardown(&w, NULL, NULL);
}

/* A spool batch stays unsent on disk until its ack commits it. */
static void test_spool_committed_only_on_ack(void)
{
  char dir[512];
  struct stats_spool *sp = open_spool(dir, sizeof(dir));
  struct stats_buffer *conn = make_entry("");
  struct sf_ring_buffer w = {0};

  setup();
  insert_samples(&w, 10, 3);
  assert(ring_buffer_spill(&w, sp, 0) == 0);
  assert(spooled(sp) == 3);
  resend(&w, sp, conn);
  assert(g_nsent == 1 && spooled(sp) == 3);
  resend(&w, sp, conn);
  assert(g_nsent == 1); /* nothing unread is left to publish */
  ack(1, 0);
  ring_buffer_settle_confirms(&w, sp);
  assert(spooled(sp) == 0 && stats_spool_empty(sp));
  teardown(&w, sp, conn);
  stats_buffer_close(conn);
  free(conn);
  close_spool(sp, dir);
}

/* basic.nack returns every unacked message to unsent; the next call publishes them again. */
static void test_nack_rewinds_and_resends(void)
{
  char dir[512];
  struct stats_spool *sp = open_spool(dir, sizeof(dir));
  struct stats_buffer *conn = make_entry("");
  struct sf_ring_buffer w = {0};

  setup();
  insert_samples(&w, 20, 2);
  assert(ring_buffer_spill(&w, sp, 1) == 0);
  resend(&w, sp, conn);
  assert(g_nsent == 2 && w.q_inflight == 1 && spooled(sp) == 1);
  nack(1, 0);
  resend(&w, sp, conn);
  assert(g_nsent == 4 && w.q_count == 1 && w.q_inflight == 1 && spooled(sp) == 1);
  assert(strstr(g_last, "\n21.000000 - h1\n") != NULL && strstr(g_last, TRAILER) != NULL);
  ack(4, 1);
  ring_buffer_settle_confirms(&w, sp);
  assert(w.q_count == 0 && spooled(sp) == 0);
  teardown(&w, sp, conn);
  stats_buffer_close(conn);
  free(conn);
  close_spool(sp, dir);
}

/* A lost connection (SIGHUP, publish failure) rewinds: an ack never comes on the new one. */
static void test_disconnect_rewinds_and_resends(void)
{
  struct sf_ring_buffer w = {0};
  unsigned long gen;

  setup();
  insert_schemas(&w, 2);
  resend(&w, NULL, NULL);
  assert(g_nsent == 2 && w.q_inflight == 2);
  gen = stats_buffer_rmq_conn_gen();
  stats_buffer_rmq_shutdown();
  assert(stats_buffer_rmq_conn_gen() != gen);
  resend(&w, NULL, NULL);
  assert(g_nsent == 4 && w.q_count == 2 && w.q_inflight == 2);
  /* Tags restarted at 1 on the new connection. */
  ack(2, 1);
  ring_buffer_settle_confirms(&w, NULL);
  assert(w.q_count == 0);
  teardown(&w, NULL, NULL);
}

/* An ack overdue by rmq_confirm_timeout rewinds and drops the connection. */
static void test_confirm_timeout_rewinds_and_disconnects(void)
{
  struct sf_ring_buffer w = {0};
  unsigned long gen;

  setup();
  rmq_confirm_timeout = 60;
  insert_schemas(&w, 1);
  resend(&w, NULL, NULL);
  gen = stats_buffer_rmq_conn_gen();
  stats_buffer_test_set_monotonic_us(159 * SEC);
  ring_buffer_settle_confirms(&w, NULL);
  assert(w.q_inflight == 1 && stats_buffer_rmq_conn_gen() == gen);
  stats_buffer_test_set_monotonic_us(161 * SEC);
  ring_buffer_settle_confirms(&w, NULL);
  assert(w.q_inflight == 0 && w.q_count == 1 && stats_buffer_rmq_conn_gen() != gen);
  resend(&w, NULL, NULL);
  assert(g_nsent == 2 && w.q_inflight == 1);
  teardown(&w, NULL, NULL);
}

/* The confirm clock stops while the broker blocks publishers: 10 s before the block plus 40 s
 * after it is 50 s of waiting, 55 s more is past 60. */
static void test_timeout_clock_paused_while_blocked(void)
{
  struct sf_ring_buffer w = {0};

  setup();
  rmq_confirm_timeout = 60;
  insert_schemas(&w, 1);
  resend(&w, NULL, NULL);
  stats_buffer_test_set_monotonic_us(110 * SEC);
  set_blocked(1);
  stats_buffer_test_set_monotonic_us(300 * SEC);
  ring_buffer_settle_confirms(&w, NULL);
  assert(w.q_inflight == 1);
  set_blocked(0);
  stats_buffer_test_set_monotonic_us(340 * SEC);
  ring_buffer_settle_confirms(&w, NULL);
  assert(w.q_inflight == 1);
  stats_buffer_test_set_monotonic_us(355 * SEC);
  ring_buffer_settle_confirms(&w, NULL);
  assert(w.q_inflight == 0);
  teardown(&w, NULL, NULL);
}

/* At STATS_BUFFER_RMQ_RESEND_MAX_BATCHES unacked messages nothing more is published. */
static void test_inflight_table_full_stops_publishing(void)
{
  struct sf_ring_buffer w = {0};
  const int max = STATS_BUFFER_RMQ_RESEND_MAX_BATCHES;

  setup();
  insert_schemas(&w, max + 6);
  resend(&w, NULL, NULL);
  assert(g_nsent == max && w.q_inflight == max);
  resend(&w, NULL, NULL);
  assert(g_nsent == max);
  ack((uint64_t)max, 1);
  resend(&w, NULL, NULL);
  assert(g_nsent == max + 6 && w.q_count == 6 && w.q_inflight == 6);
  teardown(&w, NULL, NULL);
}

/* Spill moves only entries not in flight; a full ring overwrites only such an entry. */
static void test_spill_and_overwrite_skip_inflight(void)
{
  char dir[512];
  struct stats_spool *sp = open_spool(dir, sizeof(dir));
  struct stats_buffer *conn = make_entry("");
  struct sf_ring_buffer w = {0};

  setup();
  insert_samples(&w, 30, 2);
  resend(&w, NULL, NULL);
  assert(w.q_inflight == 2);
  insert_samples(&w, 32, 2);
  assert(ring_buffer_spill(&w, sp, 0) == 0);
  assert(w.q_count == 2 && w.q_inflight == 2 && spooled(sp) == 2);
  assert(strstr(w.q_first->sf->sf_data, "30.000000") != NULL);

  insert_samples(&w, 34, 1);
  /* Full at 3: the only entry not in flight (34) is replaced by the newest. */
  assert(ring_buffer_insert(make_entry("\n35.000000 - h1\nt - 35\n"), &w, 3, 1) == 0);
  assert(w.q_count == 3 && w.q_inflight == 2);
  assert(strstr(w.q_first->sf->sf_data, "30.000000") != NULL);
  assert(strstr(w.q->sf->sf_data, "35.000000") != NULL);
  ack(1, 0);
  ring_buffer_settle_confirms(&w, sp);
  assert(w.q_count == 1 && w.q_inflight == 0);
  teardown(&w, sp, conn);
  stats_buffer_close(conn);
  free(conn);
  close_spool(sp, dir);
}

/* rmq_confirm_timeout: seconds, default 60; a value that is not a positive number is ignored. */
static void test_confirm_timeout_conf_key(void)
{
  assert(STATS_BUFFER_RMQ_CONFIRM_TIMEOUT_DEFAULT_SEC == 60);
  rmq_confirm_timeout = STATS_BUFFER_RMQ_CONFIRM_TIMEOUT_DEFAULT_SEC;
  monitor_options_apply_daemon_conf_kv("rmq_confirm_timeout", "90");
  assert(rmq_confirm_timeout == 90.0);
  monitor_options_apply_daemon_conf_kv("rmq_confirm_timeout", "abc");
  assert(rmq_confirm_timeout == 90.0);
  monitor_options_apply_daemon_conf_kv("rmq_confirm_timeout", "0");
  assert(rmq_confirm_timeout == 90.0);
  monitor_options_apply_daemon_conf_kv("rmq_confirm_timeout", "-5");
  assert(rmq_confirm_timeout == 90.0);
  monitor_options_apply_daemon_conf_kv("rmq_confirm_timeout", "2.5");
  assert(rmq_confirm_timeout == 2.5);
  rmq_confirm_timeout = STATS_BUFFER_RMQ_CONFIRM_TIMEOUT_DEFAULT_SEC;
}

int main(void)
{
  test_blocked_send_skipped_without_disconnect_or_backoff();
  test_ring_dropped_only_on_ack();
  test_out_of_order_ack_waits_for_oldest();
  test_spool_committed_only_on_ack();
  test_nack_rewinds_and_resends();
  test_disconnect_rewinds_and_resends();
  test_confirm_timeout_rewinds_and_disconnects();
  test_timeout_clock_paused_while_blocked();
  test_inflight_table_full_stops_publishing();
  test_spill_and_overwrite_skip_inflight();
  test_confirm_timeout_conf_key();
  stats_buffer_rmq_shutdown();
  printf("test_stats_buffer_rmq_blocked passed\n");
  return 0;
}
