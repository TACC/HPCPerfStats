/* host_opa sysfs source - map hfi1 ports/N/counters (+ hw_counters) to KEYS. */
#include <errno.h>
#include <stdio.h>

#include "opa_sysfs.h"
#include "pscanf.h"
#include "stats.h"

struct opa_sysfs_map_entry {
  const char *sysfs_name;
  const char *schema_key;
};

/* Upper bound of map entries; both tables below stay under it. */
#define OPA_SYSFS_MAP_MAX 8

/*
 * Classic IB-style filenames under ports/N/counters (Stampede3 OPA100; data counts 8-byte
 * flits). Schema uses *_pkts not *_packets. Multicast files may be absent (NOT_PRESENT). On
 * Cornelis CN5000 these files exist but read EINVAL. The two data files come first
 * (opa_sysfs_classic_data_readable).
 */
static const struct opa_sysfs_map_entry opa_sysfs_map[] = {
    {"port_xmit_data", "port_xmit_data"},
    {"port_rcv_data", "port_rcv_data"},
    {"port_xmit_packets", "port_xmit_pkts"},
    {"port_rcv_packets", "port_rcv_pkts"},
    {"multicast_xmit_packets", "port_multicast_xmit_pkts"},
    {"multicast_rcv_packets", "port_multicast_rcv_pkts"},
    {"port_xmit_wait", "port_xmit_wait"},
    {NULL, NULL}};

/*
 * Utilization files under ports/N/hw_counters, used only when they count: the CN5000 driver
 * (hfi1 638, c512-122) keeps every one at 0 while traffic flows. The four data and packet files
 * come first (hw_counting). Do not map DmaWait / RcvHdrOvr* / comma-named files into KEYS (v1).
 */
static const struct opa_sysfs_map_entry opa_sysfs_hw_map[] = {
    {"TxWords", "port_xmit_data"}, {"RxWords", "port_rcv_data"}, {"TxPkt", "port_xmit_pkts"},
    {"RxPkt", "port_rcv_pkts"},    {"TxWait", "port_xmit_wait"}, {NULL, NULL}};

/* One map read: per entry the value, or the sentinel of the failed read. */
struct opa_sysfs_read {
  unsigned long long val[OPA_SYSFS_MAP_MAX];
  enum stats_sentinel code[OPA_SYSFS_MAP_MAX];
  int n_ok;
};

static const char *g_opa_sysfs_root = "/sys";

void opa_sysfs_test_set_root(const char *root)
{
  g_opa_sysfs_root = (root != NULL && root[0] != '\0') ? root : "/sys";
}

const char *opa_sysfs_root(void)
{
  return g_opa_sysfs_root;
}

static int read_counter(const char *hca, int port, const char *subdir, const char *name,
                        unsigned long long *val)
{
  char path[256];

  snprintf(path, sizeof(path), "%s/class/infiniband/%s/ports/%d/%s/%s", g_opa_sysfs_root, hca, port,
           subdir, name);
  errno = 0;
  return pscanf(path, "%llu", val) == 1 ? 0 : -1;
}

static int read_map(const char *hca, int port, const char *subdir,
                    const struct opa_sysfs_map_entry *table, struct opa_sysfs_read *r)
{
  size_t i;

  if (hca == NULL || port < 1)
    return -1;
  r->n_ok = 0;
  for (i = 0; table[i].sysfs_name != NULL; i++) {
    if (read_counter(hca, port, subdir, table[i].sysfs_name, &r->val[i]) < 0) {
      r->code[i] = stats_sentinel_for_errno(errno);
      continue;
    }
    r->code[i] = STATS_SENTINEL_OK;
    r->n_ok++;
  }
  return 0;
}

static void apply_map(struct stats *stats, const struct opa_sysfs_map_entry *table,
                      const struct opa_sysfs_read *r)
{
  size_t i;

  for (i = 0; table[i].sysfs_name != NULL; i++) {
    if (r->code[i] == STATS_SENTINEL_OK)
      stats_set(stats, table[i].schema_key, r->val[i]);
    else
      stats_set_missing(stats, table[i].schema_key, r->code[i]);
  }
}

/* A link that was up since boot always carried SM traffic, so all-zero data and packet counters
 * mean the driver does not count them. */
static int hw_counting(const struct opa_sysfs_read *r)
{
  size_t i;

  for (i = 0; i < 4; i++)
    if (r->code[i] == STATS_SENTINEL_OK && r->val[i] != 0)
      return 1;
  return 0;
}

int opa_sysfs_collect_classic_counters(struct stats *stats, const char *hca, int port)
{
  struct opa_sysfs_read r;

  if (stats == NULL || read_map(hca, port, "counters", opa_sysfs_map, &r) < 0)
    return -1;
  apply_map(stats, opa_sysfs_map, &r);
  return r.n_ok > 0 ? 0 : -1;
}

int opa_sysfs_collect_hw_counters(struct stats *stats, const char *hca, int port)
{
  struct opa_sysfs_read r;

  if (stats == NULL || read_map(hca, port, "hw_counters", opa_sysfs_hw_map, &r) < 0 ||
      !hw_counting(&r))
    return -1;
  apply_map(stats, opa_sysfs_hw_map, &r);
  return 0;
}

enum opa_reg opa_sysfs_collect_port(struct stats *stats, const char *hca, int port)
{
  if (opa_sysfs_collect_classic_counters(stats, hca, port) == 0)
    return OPA_REG_CLASSIC;
  return opa_sysfs_collect_hw_counters(stats, hca, port) == 0 ? OPA_REG_HW : OPA_REG_NONE;
}

enum opa_reg opa_sysfs_collect_hw_only(struct stats *stats, const char *hca, int port)
{
  size_t i;

  if (stats == NULL)
    return OPA_REG_NONE;
  if (opa_sysfs_collect_hw_counters(stats, hca, port) == 0)
    return OPA_REG_HW;
  for (i = 0; opa_sysfs_hw_map[i].sysfs_name != NULL; i++)
    stats_set_missing(stats, opa_sysfs_hw_map[i].schema_key, STATS_SENTINEL_READ_FAILED);
  return OPA_REG_NONE;
}

int opa_sysfs_classic_data_readable(const char *hca, int port)
{
  unsigned long long val;

  return hca != NULL &&
         read_counter(hca, port, "counters", opa_sysfs_map[0].sysfs_name, &val) == 0 &&
         read_counter(hca, port, "counters", opa_sysfs_map[1].sysfs_name, &val) == 0;
}

enum opa_reg opa_sysfs_collect_port_without_mad(struct stats *stats, const char *hca, int port,
                                                enum stats_sentinel mad_code)
{
  enum opa_reg reg = opa_sysfs_collect_port(stats, hca, port);

  stats_set_missing_all(stats, mad_code);
  return reg;
}
