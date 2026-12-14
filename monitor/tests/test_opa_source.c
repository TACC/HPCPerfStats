/* host_opa per-port source latch (opa_source.c) over a fake sysfs tree and a fake libibumad bound
 * through the opa_umad_dyn dlopen / dlsym hooks: OPA100 stays on classic sysfs and never opens
 * umad, CN5000 latches umad once per begin, register changes give COUNTER_RESET, a failed or
 * timed-out MAD counts toward the shared backoff. */
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "opa_mad_backoff.h"
#include "opa_source.h"
#include "opa_stl_pma.h"
#include "opa_sysfs.h"
#include "opa_umad.h"
#include "opa_umad_dyn.h"
#include "stats.h"
#include "test_rm_tree.h"
#include "test_stats_missing_stub.h"

#define UMAD_HDR 64

/* stats_set recorder */
#define MAX_REC 64
static struct {
  char key[64];
  unsigned long long val;
} g_recs[MAX_REC];
static int g_nrec;
static char g_row[sizeof(struct stats) + 16];
#define ROW ((struct stats *)g_row)

void stats_set(struct stats *stats, const char *key, unsigned long long val)
{
  (void)stats;
  assert(g_nrec < MAX_REC);
  snprintf(g_recs[g_nrec].key, sizeof(g_recs[0].key), "%s", key);
  g_recs[g_nrec++].val = val;
}

static int rec(const char *key, unsigned long long *val)
{
  for (int i = g_nrec - 1; i >= 0; i--)
    if (strcmp(g_recs[i].key, key) == 0) {
      if (val != NULL)
        *val = g_recs[i].val;
      return 1;
    }
  return 0;
}

static void new_sample(void)
{
  g_nrec = 0;
  test_stats_missing_reset();
}

/* Fake libibumad */
static struct {
  int open_calls, register_calls, unregister_calls, close_calls, send_calls, recv_calls;
  char open_ca[32];
  int open_port, reg_class, reg_version;
  int dlid, qkey, pkey_index, timeout_ms, retries;
  uint64_t sent_tid;
  int timeout; /* 1: the kernel reports ETIMEDOUT */
  int stale;   /* replies still to answer an older transaction id first */
  int status;
  uint64_t base; /* counter i answers base + i */
  int dlopen_calls;
} g_umad;

static int f_init(void)
{
  return 0;
}

static int f_open_port(const char *ca, int port)
{
  g_umad.open_calls++;
  snprintf(g_umad.open_ca, sizeof(g_umad.open_ca), "%s", ca);
  g_umad.open_port = port;
  return 3;
}

static int f_close_port(int fd)
{
  assert(fd == 3);
  g_umad.close_calls++;
  return 0;
}

static int f_register(int fd, int cls, int ver, uint8_t rmpp, long *mask)
{
  assert(fd == 3 && rmpp == 0 && mask == NULL);
  g_umad.register_calls++;
  g_umad.reg_class = cls;
  g_umad.reg_version = ver;
  return 5;
}

static int f_unregister(int fd, int agent)
{
  assert(fd == 3 && agent == 5);
  g_umad.unregister_calls++;
  return 0;
}

static void *f_get_mad(void *umad)
{
  return (char *)umad + UMAD_HDR;
}

static size_t f_size(void)
{
  return UMAD_HDR;
}

static int f_set_addr(void *umad, int dlid, int dqp, int sl, int qkey)
{
  (void)umad;
  assert(dqp == 1 && sl == 0);
  g_umad.dlid = dlid;
  g_umad.qkey = qkey;
  return 0;
}

static int f_set_pkey(void *umad, int idx)
{
  (void)umad;
  g_umad.pkey_index = idx;
  return 0;
}

static uint64_t be_get(const uint8_t *p, int n)
{
  uint64_t v = 0;

  for (int i = 0; i < n; i++)
    v = v << 8 | p[i];
  return v;
}

static void be_put(uint8_t *p, uint64_t v, int n)
{
  for (int i = n - 1; i >= 0; i--, v >>= 8)
    p[i] = (uint8_t)v;
}

static int f_send(int fd, int agent, void *umad, int len, int timeout_ms, int retries)
{
  const uint8_t *mad = f_get_mad(umad);

  assert(fd == 3 && agent == 5 && len == OPA_STL_PMA_REQ_LEN);
  g_umad.send_calls++;
  g_umad.timeout_ms = timeout_ms;
  g_umad.retries = retries;
  g_umad.sent_tid = be_get(mad + 8, 8);
  return 0;
}

/* GetResp in the STL PA layout: header 24, PortSelectMask 32, VLSelectMask 4, Resolution 4,
 * PortNumber at 64, counters from 72. */
static int f_recv(int fd, void *umad, int *len, int timeout_ms)
{
  uint8_t *mad = f_get_mad(umad);

  assert(fd == 3 && *len >= 200 && timeout_ms > OPA_UMAD_TIMEOUT_MS * (OPA_UMAD_RETRIES + 1));
  g_umad.recv_calls++;
  g_umad.status = g_umad.timeout ? ETIMEDOUT : 0;
  memset(mad, 0, 256);
  mad[0] = 0x80;
  mad[1] = 0x04;
  mad[2] = 0x80;
  mad[3] = 0x81;
  be_put(mad + 8, (0x1234ULL << 32) | ((g_umad.sent_tid - (g_umad.stale > 0)) & 0xffffffffu), 8);
  if (g_umad.stale > 0)
    g_umad.stale--;
  be_put(mad + 16, 0x42, 2);
  mad[64] = (uint8_t)g_umad.open_port;
  for (int i = 0; i < 16; i++)
    be_put(mad + 72 + 8 * i, g_umad.base + (uint64_t)i, 8);
  *len = 200;
  return 5;
}

static int f_status(void *umad)
{
  (void)umad;
  return g_umad.status;
}

static void *fake_dlopen(const char *file, int mode)
{
  (void)mode;
  assert(strcmp(file, OPA_UMAD_LIB) == 0);
  g_umad.dlopen_calls++;
  return &g_umad;
}

static void *fake_dlsym(void *handle, const char *name)
{
  static const struct {
    const char *name;
    void *fn;
  } syms[] = {
      {"umad_init", (void *)(uintptr_t)&f_init},
      {"umad_open_port", (void *)(uintptr_t)&f_open_port},
      {"umad_close_port", (void *)(uintptr_t)&f_close_port},
      {"umad_register", (void *)(uintptr_t)&f_register},
      {"umad_unregister", (void *)(uintptr_t)&f_unregister},
      {"umad_send", (void *)(uintptr_t)&f_send},
      {"umad_recv", (void *)(uintptr_t)&f_recv},
      {"umad_get_mad", (void *)(uintptr_t)&f_get_mad},
      {"umad_size", (void *)(uintptr_t)&f_size},
      {"umad_set_addr", (void *)(uintptr_t)&f_set_addr},
      {"umad_set_pkey", (void *)(uintptr_t)&f_set_pkey},
      {"umad_status", (void *)(uintptr_t)&f_status},
  };

  assert(handle == &g_umad);
  for (size_t i = 0; i < sizeof(syms) / sizeof(syms[0]); i++)
    if (strcmp(syms[i].name, name) == 0)
      return syms[i].fn;
  return NULL;
}

static int fake_dlclose(void *handle)
{
  (void)handle;
  return 0;
}

/* Fake sysfs */
static char g_root[256];

static void path_of(char *out, size_t len, const char *rel)
{
  snprintf(out, len, "%s/%s", g_root, rel);
}

static void mk(const char *rel)
{
  char path[512];

  path_of(path, sizeof(path), rel);
  assert(mkdir(path, 0700) == 0 || errno == EEXIST);
}

static void put(const char *rel, const char *text)
{
  char path[512];
  FILE *f;

  path_of(path, sizeof(path), rel);
  f = fopen(path, "w");
  assert(f != NULL);
  fputs(text, f);
  assert(fclose(f) == 0);
}

static void rm(const char *rel)
{
  char path[512];

  path_of(path, sizeof(path), rel);
  assert(access(path, F_OK) != 0 || test_rm_tree(path) == 0);
}

static const char *const k_classic[] = {
    "port_xmit_data",         "port_rcv_data",         "port_xmit_packets", "port_rcv_packets",
    "multicast_xmit_packets", "multicast_rcv_packets", "port_xmit_wait"};
static const char *const k_hw[] = {"TxWords", "RxWords", "TxPkt", "RxPkt", "TxWait"};

/* ports/<port> with classic files that read `classic` (NULL: unreadable, the CN5000 EINVAL
 * stubs), hw_counters all `hw`, LID 0x22e and a P_Key table whose full management key is at 1. */
static void make_port(int port, const char *classic, const char *hw)
{
  char rel[256];

  snprintf(rel, sizeof(rel), "class/infiniband/hfi1_0/ports/%d", port);
  mk(rel);
  snprintf(rel, sizeof(rel), "class/infiniband/hfi1_0/ports/%d/counters", port);
  rm(rel);
  mk(rel);
  for (size_t i = 0; i < sizeof(k_classic) / sizeof(k_classic[0]); i++) {
    snprintf(rel, sizeof(rel), "class/infiniband/hfi1_0/ports/%d/counters/%s", port, k_classic[i]);
    if (classic != NULL)
      put(rel, classic);
    else
      mk(rel);
  }
  snprintf(rel, sizeof(rel), "class/infiniband/hfi1_0/ports/%d/hw_counters", port);
  mk(rel);
  for (size_t i = 0; i < sizeof(k_hw) / sizeof(k_hw[0]); i++) {
    snprintf(rel, sizeof(rel), "class/infiniband/hfi1_0/ports/%d/hw_counters/%s", port, k_hw[i]);
    put(rel, hw);
  }
  snprintf(rel, sizeof(rel), "class/infiniband/hfi1_0/ports/%d/lid", port);
  put(rel, "0x22e\n");
  snprintf(rel, sizeof(rel), "class/infiniband/hfi1_0/ports/%d/pkeys", port);
  mk(rel);
  snprintf(rel, sizeof(rel), "class/infiniband/hfi1_0/ports/%d/pkeys/0", port);
  put(rel, "0x7fff\n");
  snprintf(rel, sizeof(rel), "class/infiniband/hfi1_0/ports/%d/pkeys/1", port);
  put(rel, "0xffff\n");
}

/* c512-122: umad0 = hfi1_0 port 1, umad1 = hfi1_0 port 2. */
static void make_umad_map(void)
{
  mk("class/infiniband_mad");
  mk("class/infiniband_mad/umad0");
  put("class/infiniband_mad/umad0/ibdev", "hfi1_0\n");
  put("class/infiniband_mad/umad0/port", "1\n");
  mk("class/infiniband_mad/umad1");
  put("class/infiniband_mad/umad1/ibdev", "hfi1_0\n");
  put("class/infiniband_mad/umad1/port", "2\n");
  put("class/infiniband_mad/abi_version", "5\n");
}

static void setup(void)
{
  static const struct opa_umad_dyn_test_hooks hooks = {fake_dlopen, fake_dlsym, fake_dlclose};
  const char *tmp = getenv("TMPDIR");

  opa_source_test_reset();
  opa_umad_dyn_unload();
  opa_umad_dyn_test_set_hooks(&hooks);
  opa_mad_test_reset_backoff();
  memset(&g_umad, 0, sizeof(g_umad));
  g_umad.base = 1000;
  snprintf(g_root, sizeof(g_root), "%s/opa_source_XXXXXX", tmp != NULL && tmp[0] ? tmp : "/tmp");
  assert(mkdtemp(g_root) != NULL);
  mk("class");
  mk("class/infiniband");
  mk("class/infiniband/hfi1_0");
  mk("class/infiniband/hfi1_0/ports");
  make_umad_map();
  opa_sysfs_test_set_root(g_root);
}

static void teardown(void)
{
  opa_source_test_reset();
  opa_umad_dyn_unload();
  opa_umad_dyn_test_set_hooks(NULL);
  opa_sysfs_test_set_root(NULL);
  assert(test_rm_tree(g_root) == 0);
}

static void collect(struct opa_port_src *p)
{
  new_sample();
  opa_source_collect(ROW, p, "hfi1_0", 2, STATS_SENTINEL_NOT_PRESENT);
}

static void test_opa100_latches_classic_umad_not_opened(void)
{
  struct opa_port_src *p;
  unsigned long long v;

  setup();
  make_port(2, "41\n", "0\n");
  p = opa_source_port("hfi1_0", 2);
  assert(p != NULL && p->src == OPA_SRC_CLASSIC);
  collect(p);
  assert(rec("port_xmit_data", &v) && v == 41);
  assert(test_stats_missing_code(TEST_STATS_MISSING_ALL_KEY) == STATS_SENTINEL_NOT_PRESENT);
  assert(p->last_reg == OPA_REG_CLASSIC);
  assert(g_umad.dlopen_calls == 0 && g_umad.open_calls == 0);
  teardown();
  printf("PASS opa100_latches_classic_umad_not_opened\n");
}

static struct opa_port_src *latch_cn5000(void)
{
  struct opa_port_src *p;

  make_port(2, NULL, "0\n");
  p = opa_source_port("hfi1_0", 2);
  assert(p != NULL && p->src == OPA_SRC_UMAD);
  return p;
}

static void test_cn5000_latches_umad(void)
{
  struct opa_port_src *p;
  unsigned long long v;

  setup();
  p = latch_cn5000();
  assert(strcmp(g_umad.open_ca, "hfi1_0") == 0 && g_umad.open_port == 2);
  assert(g_umad.reg_class == 0x04 && g_umad.reg_version == 0x80);
  collect(p);
  assert(g_nrec == OPA_STL_PMA_NKEYS);
  for (int i = 0; i < OPA_STL_PMA_NKEYS; i++)
    assert(rec(opa_stl_pma_keys[i], &v) && v == 1000ULL + (unsigned)i);
  assert(test_stats_missing_count() == 0);
  assert(g_umad.dlid == 0x22e && (unsigned)g_umad.qkey == 0x80010000u);
  assert(g_umad.pkey_index == 1); /* the full management P_Key */
  assert(p->last_reg == OPA_REG_UMAD);
  teardown();
  printf("PASS cn5000_latches_umad\n");
}

static void test_rebegin_relatches(void)
{
  struct opa_port_src *p;

  setup();
  p = latch_cn5000();
  opa_source_end(); /* SIGHUP: st_end then st_begin */
  assert(g_umad.unregister_calls == 1 && g_umad.close_calls == 1);
  assert(p->src == OPA_SRC_UNLATCHED);
  make_port(2, "7\n", "0\n"); /* the driver now serves classic counters */
  assert(opa_source_port("hfi1_0", 2) == p);
  assert(p->src == OPA_SRC_CLASSIC);
  assert(g_umad.open_calls == 1);
  opa_source_end();
  assert(g_umad.close_calls == 1); /* a classic port has nothing to close */
  teardown();
  printf("PASS rebegin_relatches\n");
}

static void test_end_safe_without_begin(void)
{
  opa_source_test_reset();
  memset(&g_umad, 0, sizeof(g_umad));
  opa_source_end();
  opa_source_end();
  assert(g_umad.close_calls == 0);
  printf("PASS end_safe_without_begin\n");
}

static void assert_all_reset(int want)
{
  for (int i = 0; i < OPA_STL_PMA_NKEYS; i++)
    assert((test_stats_missing_code(opa_stl_pma_keys[i]) == STATS_SENTINEL_COUNTER_RESET) == want);
}

static void test_switch_emits_counter_reset(void)
{
  struct opa_port_src *p;

  setup();
  make_port(2, "41\n", "0\n");
  p = opa_source_port("hfi1_0", 2);
  collect(p);
  assert(p->last_reg == OPA_REG_CLASSIC);
  assert_all_reset(0);

  /* Classic reads now fail and hw_counters count: values come from another register. */
  make_port(2, NULL, "9\n");
  collect(p);
  assert(p->last_reg == OPA_REG_HW);
  assert_all_reset(1);
  collect(p);
  assert_all_reset(0);
  assert(rec("port_xmit_data", NULL));

  /* liboib_utils answering is a change of register too. */
  new_sample();
  opa_source_note_register(ROW, p, OPA_REG_OIB);
  assert_all_reset(1);
  teardown();
  printf("PASS switch_emits_counter_reset\n");
}

static void test_same_register_gap_no_reset(void)
{
  struct opa_port_src *p;

  setup();
  p = latch_cn5000();
  collect(p);
  g_umad.timeout = 1;
  collect(p);
  assert(g_nrec == 0);
  assert(test_stats_missing_code(TEST_STATS_MISSING_ALL_KEY) == STATS_SENTINEL_BACKEND_ERROR);
  assert(p->last_reg == OPA_REG_UMAD);
  g_umad.timeout = 0;
  collect(p);
  assert(g_nrec == OPA_STL_PMA_NKEYS);
  assert_all_reset(0);
  teardown();
  printf("PASS same_register_gap_no_reset\n");
}

static void test_umad_timeout_counts_toward_backoff(void)
{
  struct opa_port_src *p;
  int sends;

  setup();
  p = latch_cn5000();
  g_umad.timeout = 1;
  for (int i = 0; i < OPA_MAD_FAIL_STREAK_MAX; i++) {
    collect(p);
    assert(test_stats_missing_code(TEST_STATS_MISSING_ALL_KEY) == STATS_SENTINEL_BACKEND_ERROR);
  }
  assert(g_umad.timeout_ms == 100 && g_umad.retries == 1);
  sends = g_umad.send_calls;
  assert(sends == OPA_MAD_FAIL_STREAK_MAX);
  collect(p);
  assert(test_stats_missing_code(TEST_STATS_MISSING_ALL_KEY) == STATS_SENTINEL_BACKOFF);
  assert(g_umad.send_calls == sends); /* no MAD while backing off */
  opa_mad_test_reset_backoff();
  teardown();
  printf("PASS umad_timeout_counts_toward_backoff\n");
}

static void test_umad_device_from_sysfs_map(void)
{
  char dev[16];
  struct opa_port_src *p;

  setup();
  assert(opa_umad_find_dev("hfi1_0", 2, dev, sizeof(dev)) == 0 && strcmp(dev, "umad1") == 0);
  assert(opa_umad_find_dev("hfi1_0", 1, dev, sizeof(dev)) == 0 && strcmp(dev, "umad0") == 0);
  assert(opa_umad_find_dev("hfi1_1", 1, dev, sizeof(dev)) < 0);
  assert(opa_umad_find_dev("hfi1_0", 3, dev, sizeof(dev)) < 0);

  /* A port with no umad device never opens umad: hw_counters, here all 0 -> READ_FAILED. */
  make_port(3, NULL, "0\n");
  p = opa_source_port("hfi1_0", 3);
  assert(p != NULL && p->src == OPA_SRC_HW);
  assert(g_umad.open_calls == 0);
  new_sample();
  opa_source_collect(ROW, p, "hfi1_0", 3, STATS_SENTINEL_NOT_PRESENT);
  assert(g_nrec == 0);
  assert(test_stats_missing_code("port_xmit_data") == STATS_SENTINEL_READ_FAILED);
  assert(test_stats_missing_code(TEST_STATS_MISSING_ALL_KEY) == STATS_SENTINEL_NOT_PRESENT);
  teardown();
  printf("PASS umad_device_from_sysfs_map\n");
}

/* A late reply to an older transaction is skipped once; two in a row fail the query. */
static void test_umad_stale_reply_skipped(void)
{
  struct opa_port_src *p;

  setup();
  p = latch_cn5000();
  g_umad.stale = 1;
  collect(p);
  assert(g_nrec == OPA_STL_PMA_NKEYS && g_umad.recv_calls == 2);
  g_umad.stale = 2;
  collect(p);
  assert(g_nrec == 0 && g_umad.recv_calls == 4);
  assert(test_stats_missing_code(TEST_STATS_MISSING_ALL_KEY) == STATS_SENTINEL_BACKEND_ERROR);
  teardown();
  printf("PASS umad_stale_reply_skipped\n");
}

static void test_umad_open_once_per_begin(void)
{
  struct opa_port_src *p;

  setup();
  p = latch_cn5000();
  for (int i = 0; i < 3; i++) {
    assert(opa_source_port("hfi1_0", 2) == p);
    collect(p);
  }
  assert(g_umad.open_calls == 1 && g_umad.register_calls == 1 && g_umad.dlopen_calls == 1);
  assert(g_umad.send_calls == 3);
  teardown();
  printf("PASS umad_open_once_per_begin\n");
}

/* The table holds OPA_SOURCE_PORTS_MAX ports; past it a port is read without state. */
static void test_port_table_capped(void)
{
  char hfi[32];
  unsigned long long v;

  setup();
  make_port(2, "41\n", "0\n");
  for (int i = 0; i < OPA_SOURCE_PORTS_MAX; i++) {
    snprintf(hfi, sizeof(hfi), "hfi1_%d", 10 + i);
    assert(opa_source_port(hfi, 1) != NULL);
  }
  assert(opa_source_port("hfi1_0", 2) == NULL);
  collect(NULL);
  assert(rec("port_xmit_data", &v) && v == 41);
  teardown();
  printf("PASS port_table_capped\n");
}

int main(void)
{
  test_opa100_latches_classic_umad_not_opened();
  test_cn5000_latches_umad();
  test_rebegin_relatches();
  test_end_safe_without_begin();
  test_switch_emits_counter_reset();
  test_same_register_gap_no_reset();
  test_umad_timeout_counts_toward_backoff();
  test_umad_device_from_sysfs_map();
  test_umad_open_once_per_begin();
  test_umad_stale_reply_skipped();
  test_port_table_capped();
  printf("test_opa_source passed\n");
  return 0;
}
