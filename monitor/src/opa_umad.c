/* host_opa STL PMA over libibumad (opa_umad.h). */
#include "opa_umad.h"

#include <dirent.h>
#include <errno.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "monitor_release_log.h"
#include "opa_mad_backoff.h"
#include "opa_stl_pma.h"
#include "opa_umad_dyn.h"
#include "pscanf.h"
#include "stats.h"

#define OPA_UMAD_QP1 1
#define OPA_UMAD_QP1_QKEY 0x80010000
/* Largest umad_size() accepted (64 on the current kernel ABI). */
#define OPA_UMAD_HDR_MAX 256
/* P_Key table entries scanned for the management key (hfi1 has 16). */
#define OPA_UMAD_PKEY_SCAN_MAX 64
#define OPA_FULL_MGMT_PKEY 0xffff
#define OPA_LIM_MGMT_PKEY 0x7fff

/* One umad buffer (kernel header + MAD) for all ports: collect is single-threaded. */
static uint64_t g_umad_buf[(OPA_UMAD_HDR_MAX + OPA_STL_PMA_MAD_SIZE) / sizeof(uint64_t)];
static char g_umad_error[256];

static void
#if defined(__GNUC__) || defined(__clang__)
    __attribute__((format(printf, 1, 2)))
#endif
    set_error(const char *fmt, ...)
{
  va_list ap;

  va_start(ap, fmt);
  vsnprintf(g_umad_error, sizeof(g_umad_error), fmt, ap);
  va_end(ap);
}

const char *opa_umad_last_error(void)
{
  return g_umad_error[0] != '\0' ? g_umad_error : "opa_umad: no error recorded";
}

int opa_umad_find_dev(const char *hfi, int port, char *dev, size_t devlen)
{
  char path[512];
  char ibdev[64];
  int mad_port;
  struct dirent *ent;
  DIR *d;
  int found = -1;

  if (hfi == NULL || dev == NULL || devlen == 0)
    return -1;
  snprintf(path, sizeof(path), "%s/class/infiniband_mad", opa_sysfs_root());
  d = opendir(path);
  if (d == NULL)
    return -1;
  while (found < 0 && (ent = readdir(d)) != NULL) {
    if (strncmp(ent->d_name, "umad", 4) != 0)
      continue;
    snprintf(path, sizeof(path), "%s/class/infiniband_mad/%s/ibdev", opa_sysfs_root(), ent->d_name);
    if (pscanf(path, "%63s", ibdev) != 1 || strcmp(ibdev, hfi) != 0)
      continue;
    snprintf(path, sizeof(path), "%s/class/infiniband_mad/%s/port", opa_sysfs_root(), ent->d_name);
    if (pscanf(path, "%d", &mad_port) == 1 && mad_port == port) {
      snprintf(dev, devlen, "%s", ent->d_name);
      found = 0;
    }
  }
  closedir(d);
  return found;
}

static int read_port_hex(const char *hfi, int port, const char *rel, unsigned *val)
{
  char path[256];

  snprintf(path, sizeof(path), "%s/class/infiniband/%s/ports/%d/%s", opa_sysfs_root(), hfi, port,
           rel);
  return pscanf(path, "%x", val) == 1 ? 0 : -1;
}

/* Index of the full (else limited) management P_Key: the hfi1 PMA answers only MADs sent with
 * one. -1 when the table has neither. */
static int mgmt_pkey_index(const char *hfi, int port)
{
  char rel[32];
  unsigned pkey;
  int i;
  int limited = -1;

  for (i = 0; i < OPA_UMAD_PKEY_SCAN_MAX; i++) {
    snprintf(rel, sizeof(rel), "pkeys/%d", i);
    if (read_port_hex(hfi, port, rel, &pkey) < 0)
      break;
    if (pkey == OPA_FULL_MGMT_PKEY)
      return i;
    if (pkey == OPA_LIM_MGMT_PKEY && limited < 0)
      limited = i;
  }
  return limited;
}

int opa_umad_port_open(struct opa_umad_port *p, const char *hfi, int port)
{
  const struct opa_umad_ops *ops;
  int fd;
  int agent;

  if (p == NULL || hfi == NULL)
    return -1;
  p->fd = -1;
  p->agent = -1;
  p->pkey_index = -1;
  if (opa_umad_find_dev(hfi, port, p->dev, sizeof(p->dev)) < 0) {
    set_error("no umad device for %s port %d", hfi, port);
    return -1;
  }
  ops = opa_umad_dyn_ops();
  if (ops == NULL) {
    set_error("%s", opa_umad_dyn_last_error());
    return -1;
  }
  if (ops->size() > OPA_UMAD_HDR_MAX) {
    set_error("umad_size %zu above %d", ops->size(), OPA_UMAD_HDR_MAX);
    return -1;
  }
  fd = ops->open_port(hfi, port);
  if (fd < 0) {
    set_error("umad_open_port %s %d (%s): %s", hfi, port, p->dev, strerror(-fd));
    return -1;
  }
  agent = ops->register_agent(fd, OPA_STL_PMA_MGMT_CLASS, OPA_STL_PMA_CLASS_VERSION, 0, NULL);
  if (agent < 0) {
    set_error("umad_register %s %d: %s", hfi, port, strerror(-agent));
    (void)ops->close_port(fd);
    return -1;
  }
  p->fd = fd;
  p->agent = agent;
  return 0;
}

void opa_umad_port_close(struct opa_umad_port *p)
{
  const struct opa_umad_ops *ops;

  if (p == NULL || p->fd < 0 || (ops = opa_umad_dyn_ops()) == NULL)
    return;
  (void)ops->unregister_agent(p->fd, p->agent);
  (void)ops->close_port(p->fd);
  p->fd = -1;
  p->agent = -1;
}

/* Send one request and read its reply; a reply to an older transaction is skipped once. */
static int exchange(const struct opa_umad_ops *ops, const struct opa_umad_port *p, unsigned lid,
                    int port, struct opa_stl_dpc *out)
{
  void *umad = g_umad_buf;
  uint8_t *mad;
  uint64_t tid = opa_stl_pma_next_tid();
  size_t req_len;
  int len;
  int rc;
  int i;

  memset(g_umad_buf, 0, sizeof(g_umad_buf));
  mad = ops->get_mad(umad);
  req_len = opa_stl_pma_build_request(mad, OPA_STL_PMA_MAD_SIZE, (unsigned)port, tid);
  if (req_len == 0 || ops->set_addr(umad, (int)lid, OPA_UMAD_QP1, 0, OPA_UMAD_QP1_QKEY) < 0 ||
      ops->set_pkey(umad, p->pkey_index) < 0 ||
      ops->send(p->fd, p->agent, umad, (int)req_len, OPA_UMAD_TIMEOUT_MS, OPA_UMAD_RETRIES) < 0)
    return -1;
  for (i = 0; i < 2; i++) {
    len = OPA_STL_PMA_MAD_SIZE;
    if (ops->recv(p->fd, umad, &len, OPA_UMAD_RECV_TIMEOUT_MS) < 0 || ops->status(umad) != 0)
      return -1;
    rc = opa_stl_pma_decode_response(mad, (size_t)len, (unsigned)port, tid, out);
    if (rc != OPA_STL_PMA_STALE)
      return rc == 0 ? 0 : -1;
  }
  return -1;
}

static int query(struct opa_umad_port *p, const char *hfi, int port, struct opa_stl_dpc *out)
{
  const struct opa_umad_ops *ops = opa_umad_dyn_ops();
  unsigned lid;

  if (ops == NULL || p->fd < 0)
    return -1;
  if (read_port_hex(hfi, port, "lid", &lid) < 0 || lid == 0 || lid > 0xffff) {
    opa_mad_report_fail("host_opa umad: no LID on HFI %s port %d\n", hfi, port);
    return -1;
  }
  if (p->pkey_index < 0 && (p->pkey_index = mgmt_pkey_index(hfi, port)) < 0) {
    opa_mad_report_fail("host_opa umad: no management P_Key on HFI %s port %d\n", hfi, port);
    return -1;
  }
  if (exchange(ops, p, lid, port, out) < 0) {
    p->pkey_index = -1;
    opa_mad_report_fail("host_opa umad: DataPortCounters query failed on HFI %s port %d (%s)\n",
                        hfi, port, p->dev);
    return -1;
  }
  return 0;
}

enum opa_reg opa_umad_collect(struct stats *stats, struct opa_umad_port *p, const char *hfi,
                              int port)
{
  struct opa_stl_dpc dpc;

  if (stats == NULL || p == NULL || hfi == NULL)
    return OPA_REG_NONE;
  if (!opa_mad_collect_cycle_ok()) {
    stats_set_missing_all(stats, STATS_SENTINEL_BACKOFF);
    return OPA_REG_NONE;
  }
  if (query(p, hfi, port, &dpc) < 0) {
    opa_mad_note_failure();
    stats_set_missing_all(stats, STATS_SENTINEL_BACKEND_ERROR);
    return OPA_REG_NONE;
  }
  opa_mad_note_success();
  monitor_release_fail_clear(MONITOR_REL_FAIL_OPA_MAD);
  opa_stl_pma_publish(stats, &dpc);
  return OPA_REG_UMAD;
}
