/* opa_sysfs classic + hw_counters filename maps and collect fallback. */
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

#include "opa_sysfs.h"
#include "stats.h"
#include "test_stats_missing_stub.h"
#include "test_rm_tree.h"

#define MAX_REC 16

struct rec {
  char key[64];
  unsigned long long val;
};

static struct rec g_recs[MAX_REC];
static int g_nrec;

void stats_set(struct stats *stats, const char *key, unsigned long long val)
{
  (void)stats;
  if (key == NULL || g_nrec >= MAX_REC)
    return;
  snprintf(g_recs[g_nrec].key, sizeof(g_recs[g_nrec].key), "%s", key);
  g_recs[g_nrec].val = val;
  g_nrec++;
}

static void reset_recs(void)
{
  g_nrec = 0;
  memset(g_recs, 0, sizeof(g_recs));
}

static unsigned long long find_rec(const char *key)
{
  int i;

  for (i = 0; i < g_nrec; i++) {
    if (strcmp(g_recs[i].key, key) == 0)
      return g_recs[i].val;
  }
  return (unsigned long long)-1;
}

static int has_rec(const char *key)
{
  int i;

  for (i = 0; i < g_nrec; i++) {
    if (strcmp(g_recs[i].key, key) == 0)
      return 1;
  }
  return 0;
}

static void write_ull(const char *path, unsigned long long v)
{
  FILE *f = fopen(path, "w");

  assert(f != NULL);
  assert(fprintf(f, "%llu\n", v) > 0);
  assert(fclose(f) == 0);
}

static void mkdir_p(const char *path)
{
  assert(mkdir(path, 0755) == 0 || errno == EEXIST);
}

/* <TMPDIR>/opa_sysfs_XXXXXX with class/infiniband/hfi1_0/ports/2/{counters,hw_counters}. */
static char *make_fixture_root(void)
{
  static const char *const dirs[] = {
      "class",
      "class/infiniband",
      "class/infiniband/hfi1_0",
      "class/infiniband/hfi1_0/ports",
      "class/infiniband/hfi1_0/ports/2",
      "class/infiniband/hfi1_0/ports/2/counters",
      "class/infiniband/hfi1_0/ports/2/hw_counters",
  };
  const char *tmpdir = getenv("TMPDIR");
  char tmpl[256];
  char path[512];
  char *root;

  if (tmpdir == NULL || tmpdir[0] == '\0')
    tmpdir = "/tmp";
  snprintf(tmpl, sizeof(tmpl), "%s/opa_sysfs_XXXXXX", tmpdir);
  root = mkdtemp(tmpl);
  assert(root != NULL);
  for (size_t i = 0; i < sizeof(dirs) / sizeof(dirs[0]); i++) {
    snprintf(path, sizeof(path), "%s/%s", root, dirs[i]);
    mkdir_p(path);
  }
  return strdup(root);
}

/* Write ports/2/<subdir>/<name> under the fixture root. */
static void write_counter(const char *root, const char *subdir, const char *name,
                          unsigned long long v)
{
  char path[512];

  snprintf(path, sizeof(path), "%s/class/infiniband/hfi1_0/ports/2/%s/%s", root, subdir, name);
  write_ull(path, v);
}

static void rm_tree(const char *root)
{
  if (root == NULL)
    return;
  (void)test_rm_tree(root);
}

/* ports/2/<subdir>/<name> as a directory: open works, read fails like the CN5000 EINVAL stubs. */
static void write_unreadable(const char *root, const char *subdir, const char *name)
{
  char path[512];

  snprintf(path, sizeof(path), "%s/class/infiniband/hfi1_0/ports/2/%s/%s", root, subdir, name);
  mkdir_p(path);
}

static const char *const k_classic_files[] = {
    "port_xmit_data",         "port_rcv_data",         "port_xmit_packets", "port_rcv_packets",
    "multicast_xmit_packets", "multicast_rcv_packets", "port_xmit_wait"};

/* c512-122 (CN5000, hfi1 638): every hw_counters traffic file stays 0, only lifespan counts. */
static void write_cn5000_hw_zeros(const char *root)
{
  write_counter(root, "hw_counters", "TxWords", 0ULL);
  write_counter(root, "hw_counters", "RxWords", 0ULL);
  write_counter(root, "hw_counters", "TxPkt", 0ULL);
  write_counter(root, "hw_counters", "RxPkt", 0ULL);
  write_counter(root, "hw_counters", "TxWait", 0ULL);
  write_counter(root, "hw_counters", "lifespan", 400ULL);
}

/* CN5000 with no MAD: classic reads fail and hw_counters stay 0, so the traffic keys carry
 * READ_FAILED, never a 0 reading; the latched hw-only read says the same. */
static void test_cn5000_no_source_read_failed(void)
{
  char *root = make_fixture_root();
  char buf[sizeof(struct stats) + 64];
  struct stats *stats = (struct stats *)buf;

  for (size_t i = 0; i < sizeof(k_classic_files) / sizeof(k_classic_files[0]); i++)
    write_unreadable(root, "counters", k_classic_files[i]);
  write_cn5000_hw_zeros(root);

  reset_recs();
  test_stats_missing_reset();
  opa_sysfs_test_set_root(root);
  assert(opa_sysfs_collect_port(stats, "hfi1_0", 2) == OPA_REG_NONE);
  assert(g_nrec == 0);
  assert(test_stats_missing_code("port_xmit_data") == STATS_SENTINEL_READ_FAILED);
  assert(test_stats_missing_code("port_rcv_data") == STATS_SENTINEL_READ_FAILED);
  assert(test_stats_missing_code("port_xmit_pkts") == STATS_SENTINEL_READ_FAILED);

  reset_recs();
  test_stats_missing_reset();
  assert(opa_sysfs_collect_hw_only(stats, "hfi1_0", 2) == OPA_REG_NONE);
  assert(g_nrec == 0);
  assert(test_stats_missing_code("port_xmit_data") == STATS_SENTINEL_READ_FAILED);
  assert(test_stats_missing_code("port_rcv_data") == STATS_SENTINEL_READ_FAILED);
  assert(test_stats_missing_code("port_xmit_wait") == STATS_SENTINEL_READ_FAILED);
  assert(opa_sysfs_classic_data_readable("hfi1_0", 2) == 0);
  opa_sysfs_test_set_root(NULL);

  rm_tree(root);
  free(root);
  printf("PASS cn5000_no_source_read_failed\n");
}

/* OPA100 idle port: classic counters read 0, which is a real 0 (not a sentinel). */
static void test_opa100_idle_real_zero(void)
{
  char *root = make_fixture_root();
  char buf[sizeof(struct stats) + 64];
  struct stats *stats = (struct stats *)buf;

  for (size_t i = 0; i < sizeof(k_classic_files) / sizeof(k_classic_files[0]); i++)
    write_counter(root, "counters", k_classic_files[i], 0ULL);
  write_cn5000_hw_zeros(root);

  reset_recs();
  test_stats_missing_reset();
  opa_sysfs_test_set_root(root);
  assert(opa_sysfs_classic_data_readable("hfi1_0", 2) == 1);
  assert(opa_sysfs_collect_port(stats, "hfi1_0", 2) == OPA_REG_CLASSIC);
  opa_sysfs_test_set_root(NULL);
  assert(has_rec("port_xmit_data") && find_rec("port_xmit_data") == 0ULL);
  assert(has_rec("port_rcv_data") && find_rec("port_rcv_data") == 0ULL);
  assert(g_nrec == 7);
  assert(test_stats_missing_count() == 0);

  rm_tree(root);
  free(root);
  printf("PASS opa100_idle_real_zero\n");
}

/* Classic reads fail but hw_counters count: the hw values are published (register HW). */
static void test_classic_miss_nonzero_hw_used(void)
{
  char *root = make_fixture_root();
  char buf[sizeof(struct stats) + 64];
  struct stats *stats = (struct stats *)buf;

  for (size_t i = 0; i < sizeof(k_classic_files) / sizeof(k_classic_files[0]); i++)
    write_unreadable(root, "counters", k_classic_files[i]);
  write_counter(root, "hw_counters", "TxWords", 0ULL);
  write_counter(root, "hw_counters", "RxWords", 7ULL);
  write_counter(root, "hw_counters", "TxPkt", 0ULL);
  write_counter(root, "hw_counters", "RxPkt", 1ULL);
  write_counter(root, "hw_counters", "TxWait", 0ULL);

  reset_recs();
  opa_sysfs_test_set_root(root);
  assert(opa_sysfs_collect_port(stats, "hfi1_0", 2) == OPA_REG_HW);
  assert(find_rec("port_xmit_data") == 0ULL);
  assert(find_rec("port_rcv_data") == 7ULL);
  assert(find_rec("port_rcv_pkts") == 1ULL);
  reset_recs();
  assert(opa_sysfs_collect_hw_only(stats, "hfi1_0", 2) == OPA_REG_HW);
  assert(find_rec("port_rcv_data") == 7ULL);
  assert(g_nrec == 5);
  opa_sysfs_test_set_root(NULL);

  rm_tree(root);
  free(root);
  printf("PASS classic_miss_nonzero_hw_used\n");
}

/* A classic non-data file that reads does not turn the failed data keys into 0: they keep the
 * classic READ_FAILED code, and the readable packet counter keeps its classic value. */
static void test_classic_nondata_reads_data_stays_read_failed(void)
{
  char *root = make_fixture_root();
  char buf[sizeof(struct stats) + 64];
  struct stats *stats = (struct stats *)buf;

  write_unreadable(root, "counters", "port_xmit_data");
  write_unreadable(root, "counters", "port_rcv_data");
  write_counter(root, "counters", "port_xmit_packets", 5ULL);
  write_cn5000_hw_zeros(root);

  reset_recs();
  test_stats_missing_reset();
  opa_sysfs_test_set_root(root);
  assert(opa_sysfs_classic_data_readable("hfi1_0", 2) == 0);
  assert(opa_sysfs_collect_port(stats, "hfi1_0", 2) == OPA_REG_CLASSIC);
  opa_sysfs_test_set_root(NULL);
  assert(!has_rec("port_xmit_data"));
  assert(!has_rec("port_rcv_data"));
  assert(find_rec("port_xmit_pkts") == 5ULL);
  assert(test_stats_missing_code("port_xmit_data") == STATS_SENTINEL_READ_FAILED);
  assert(test_stats_missing_code("port_rcv_data") == STATS_SENTINEL_READ_FAILED);

  rm_tree(root);
  free(root);
  printf("PASS classic_nondata_reads_data_stays_read_failed\n");
}

/* Every classic counters/ file maps to its schema key; other names in counters/ are ignored. */
static void test_classic_map_keys(void)
{
  char *root = make_fixture_root();
  char buf[sizeof(struct stats) + 64];
  struct stats *stats = (struct stats *)buf;

  write_counter(root, "counters", "port_xmit_data", 1ULL);
  write_counter(root, "counters", "port_rcv_data", 2ULL);
  write_counter(root, "counters", "port_xmit_packets", 3ULL);
  write_counter(root, "counters", "port_rcv_packets", 4ULL);
  write_counter(root, "counters", "multicast_xmit_packets", 5ULL);
  write_counter(root, "counters", "multicast_rcv_packets", 6ULL);
  write_counter(root, "counters", "port_xmit_wait", 7ULL);
  write_counter(root, "counters", "port_rcv_fecn", 90ULL);
  write_counter(root, "counters", "DmaWait", 91ULL);
  write_counter(root, "counters", "TxWords", 92ULL);

  reset_recs();
  opa_sysfs_test_set_root(root);
  assert(opa_sysfs_collect_classic_counters(stats, "hfi1_0", 2) == 0);
  opa_sysfs_test_set_root(NULL);

  assert(find_rec("port_xmit_data") == 1ULL);
  assert(find_rec("port_rcv_data") == 2ULL);
  assert(find_rec("port_xmit_pkts") == 3ULL);
  assert(find_rec("port_rcv_pkts") == 4ULL);
  assert(find_rec("port_multicast_xmit_pkts") == 5ULL);
  assert(find_rec("port_multicast_rcv_pkts") == 6ULL);
  assert(find_rec("port_xmit_wait") == 7ULL);
  assert(g_nrec == 7);

  rm_tree(root);
  free(root);
}

/* The five hw_counters/ utilization files map to schema keys; other names are ignored. */
static void test_hw_map_keys(void)
{
  char *root = make_fixture_root();
  char buf[sizeof(struct stats) + 64];
  struct stats *stats = (struct stats *)buf;

  write_counter(root, "hw_counters", "TxWords", 11ULL);
  write_counter(root, "hw_counters", "RxWords", 12ULL);
  write_counter(root, "hw_counters", "TxPkt", 13ULL);
  write_counter(root, "hw_counters", "RxPkt", 14ULL);
  write_counter(root, "hw_counters", "TxWait", 15ULL);
  write_counter(root, "hw_counters", "DmaWait", 93ULL);
  write_counter(root, "hw_counters", "port_xmit_data", 94ULL);
  write_counter(root, "hw_counters", "RcvOverflow,32", 95ULL);

  reset_recs();
  opa_sysfs_test_set_root(root);
  assert(opa_sysfs_collect_hw_counters(stats, "hfi1_0", 2) == 0);
  opa_sysfs_test_set_root(NULL);

  assert(find_rec("port_xmit_data") == 11ULL);
  assert(find_rec("port_rcv_data") == 12ULL);
  assert(find_rec("port_xmit_pkts") == 13ULL);
  assert(find_rec("port_rcv_pkts") == 14ULL);
  assert(find_rec("port_xmit_wait") == 15ULL);
  assert(g_nrec == 5);

  rm_tree(root);
  free(root);
}

static void test_collect_classic_success_skips_hw(void)
{
  char *root = make_fixture_root();
  char buf[sizeof(struct stats) + 64];
  struct stats *stats = (struct stats *)buf;

  write_counter(root, "counters", "port_xmit_data", 111ULL);
  write_counter(root, "counters", "port_rcv_data", 222ULL);
  write_counter(root, "hw_counters", "TxWords", 999999ULL);

  reset_recs();
  opa_sysfs_test_set_root(root);
  assert(opa_sysfs_collect_port(stats, "hfi1_0", 2) == OPA_REG_CLASSIC);
  opa_sysfs_test_set_root(NULL);

  assert(has_rec("port_xmit_data"));
  assert(find_rec("port_xmit_data") == 111ULL);
  assert(find_rec("port_rcv_data") == 222ULL);
  /* Must not overwrite with hw when classic succeeded. */
  assert(find_rec("port_xmit_data") != 999999ULL);

  rm_tree(root);
  free(root);
}

static void test_collect_classic_miss_uses_hw(void)
{
  char *root = make_fixture_root();
  char buf[sizeof(struct stats) + 64];
  struct stats *stats = (struct stats *)buf;

  /* Empty classic counters dir: classic collect sets nothing (CN5000 EINVAL case). */
  write_counter(root, "hw_counters", "TxWords", 1001ULL);
  write_counter(root, "hw_counters", "RxWords", 1002ULL);
  write_counter(root, "hw_counters", "TxPkt", 1003ULL);
  write_counter(root, "hw_counters", "RxPkt", 1004ULL);
  write_counter(root, "hw_counters", "TxWait", 1005ULL);
  write_counter(root, "hw_counters", "DmaWait", 777ULL);

  reset_recs();
  opa_sysfs_test_set_root(root);
  assert(opa_sysfs_collect_port(stats, "hfi1_0", 2) == OPA_REG_HW);
  opa_sysfs_test_set_root(NULL);

  assert(find_rec("port_xmit_data") == 1001ULL);
  assert(find_rec("port_rcv_data") == 1002ULL);
  assert(find_rec("port_xmit_pkts") == 1003ULL);
  assert(find_rec("port_rcv_pkts") == 1004ULL);
  assert(find_rec("port_xmit_wait") == 1005ULL);
  assert(!has_rec("DmaWait"));

  /* Without STL MAD the MAD-only keys get the MAD code after the sysfs read. */
  test_stats_missing_reset();
  opa_sysfs_test_set_root(root);
  assert(opa_sysfs_collect_port_without_mad(stats, "hfi1_0", 2, STATS_SENTINEL_BACKOFF) ==
         OPA_REG_HW);
  opa_sysfs_test_set_root(NULL);
  assert(test_stats_missing_code(TEST_STATS_MISSING_ALL_KEY) == STATS_SENTINEL_BACKOFF);

  rm_tree(root);
  free(root);
}

static void test_collect_null_and_bad_port(void)
{
  char buf[sizeof(struct stats) + 64];
  struct stats *stats = (struct stats *)buf;

  assert(opa_sysfs_collect_port(NULL, "hfi1_0", 2) == -1);
  assert(opa_sysfs_collect_port(stats, NULL, 2) == -1);
  assert(opa_sysfs_collect_port(stats, "hfi1_0", 0) == -1);
  assert(opa_sysfs_collect_hw_counters(NULL, "hfi1_0", 2) == -1);
  assert(opa_sysfs_collect_classic_counters(stats, "hfi1_0", -1) == -1);
}

int main(void)
{
  test_classic_map_keys();
  test_hw_map_keys();
  test_collect_null_and_bad_port();
  test_collect_classic_success_skips_hw();
  test_collect_classic_miss_uses_hw();
  test_cn5000_no_source_read_failed();
  test_opa100_idle_real_zero();
  test_classic_miss_nonzero_hw_used();
  test_classic_nondata_reads_data_stays_read_failed();
  printf("test_opa_sysfs_map passed\n");
  return 0;
}
