/* host_opa - Omni-Path / Cornelis HFI port counters (STL PMA MAD, sysfs). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "stats.h"
#include "trace.h"
#include "sys_iter.h"
#include "ib_common.h"
#include "host_opa.h"
#include "opa_source.h"
#include "opa_mad_backoff.h"
#include "monitor_release_log.h"
#include "monitor_log.h"

#if defined(MONITOR_WITH_OPA)
#include "opa_mad_api.h"
#include "opa_stl_pma.h"
#if defined(MONITOR_OPA_MAD_DLOPEN)
#include "opa_mad_dyn.h"
#endif

#define RESP_WAIT_TIME 1000
#define OPA_QP1_QKEY 0x80010000

static void opa_mad_note_disabled_once(void)
{
  static int latched;

  if (!monitor_release_log_should_emit(&latched, 1))
    return;
#if defined(MONITOR_OPA_MAD_DLOPEN)
  monitor_log_warn("host_opa liboib_utils MAD unavailable (%s); per-port source latched at begin\n",
                   opa_mad_dyn_last_error());
#else
  monitor_log_warn("host_opa liboib_utils MAD unavailable; per-port source latched at begin\n");
#endif
}

/* One DataPortCounters Get through liboib_utils; the buffer holds the request, then the reply. */
static int opa_query_port_counters(struct oib_port *mad_port, IB_LID lid, const char *hfi,
                                   uint32_t port, struct opa_stl_dpc *dpc)
{
  uint8_t mad[OPA_STL_PMA_MAD_SIZE];
  uint64_t tid = opa_stl_pma_next_tid();
  struct oib_mad_addr addr;
  size_t recv_size = sizeof(mad);
  size_t req_len;
  uint16_t pkey;

  pkey = oib_get_mgmt_pkey(mad_port, lid, 0);
  if (pkey == 0) {
    opa_mad_report_fail("Local port does not have management privileges on HFI %s port %u\n", hfi,
                        port);
    return -1;
  }
  req_len = opa_stl_pma_build_request(mad, sizeof(mad), port, tid);
  memset(&addr, 0, sizeof(addr));
  addr.lid = lid;
  addr.qpn = 1;
  addr.qkey = OPA_QP1_QKEY;
  addr.pkey = pkey;
  if (req_len == 0 ||
      oib_send_recv_mad_no_alloc(mad_port, mad, req_len, &addr, mad, &recv_size, RESP_WAIT_TIME,
                                 0) != FSUCCESS ||
      opa_stl_pma_decode_response(mad, recv_size, port, tid, dpc) != 0) {
    opa_mad_report_fail("OPA MAD send/recv failed on HFI %s port %u\n", hfi, port);
    return -1;
  }
  return 0;
}

static int collect_hfi_port_mad(struct stats *stats, const char *hfi, uint32_t port)
{
  struct oib_port *mad_port = NULL;
  struct opa_stl_dpc dpc;
  int hfi_unit;
  int rc = -1;

  if (stats == NULL || hfi == NULL)
    return -1;

  hfi_unit = opa_hfi_unit_from_name(hfi);
  if (hfi_unit < 0)
    hfi_unit = 0;

  if (oib_open_port_by_num(&mad_port, (uint8)hfi_unit, port) != 0) {
#if defined(MONITOR_OPA_MAD_DLOPEN)
    opa_mad_report_fail("cannot open MAD port %u on HFI %s (unit %d): %s\n", port, hfi, hfi_unit,
                        opa_mad_dyn_last_error());
#else
    opa_mad_report_fail("cannot open MAD port %u on HFI %s (unit %d)\n", port, hfi, hfi_unit);
#endif
    goto out;
  }

  if (oib_get_port_state(mad_port) != IB_PORT_ACTIVE) {
    opa_mad_report_fail("skipping inactive MAD port %u on HFI %s\n", port, hfi);
    goto out;
  }

  if (opa_query_port_counters(mad_port, oib_get_port_lid(mad_port), hfi, port, &dpc) != 0)
    goto out;
  opa_stl_pma_publish(stats, &dpc);
  rc = 0;

out:
  if (mad_port != NULL)
    oib_close_port(mad_port);
  return rc;
}
#endif /* MONITOR_WITH_OPA */

typedef void (*opa_port_fn)(struct stats_type *type, const char *hfi, int port);

struct opa_port_ctx {
  struct stats_type *type;
  const char *hfi;
  opa_port_fn fn;
};

/* Source order per port: STL MAD over liboib_utils when it loads, else the port's latched
 * source (classic sysfs, STL PMA over libibumad, hw_counters; opa_source.h). */
static void opa_collect_one_port(struct stats *stats, const char *hfi, int port)
{
  enum stats_sentinel mad_code = STATS_SENTINEL_NOT_BUILT;
  struct opa_port_src *src;

  if (stats == NULL || hfi == NULL)
    return;
  src = opa_source_port(hfi, port);

#if defined(MONITOR_WITH_OPA)
#if defined(MONITOR_OPA_MAD_DLOPEN)
  if (!opa_mad_dyn_available()) {
    opa_mad_note_disabled_once();
    mad_code = STATS_SENTINEL_NOT_PRESENT;
  } else
#endif
      if (!opa_mad_collect_cycle_ok()) {
    mad_code = STATS_SENTINEL_BACKOFF;
  } else if (collect_hfi_port_mad(stats, hfi, (uint32_t)port) == 0) {
    opa_mad_note_success();
    monitor_release_fail_clear(MONITOR_REL_FAIL_OPA_MAD);
    mad_code = STATS_SENTINEL_OK;
  } else {
    opa_mad_note_failure();
    mad_code = STATS_SENTINEL_BACKEND_ERROR;
  }
#endif
  if (mad_code == STATS_SENTINEL_OK)
    opa_source_note_register(stats, src, OPA_REG_OIB);
  else
    opa_source_collect(stats, src, hfi, port, mad_code);
}

static void opa_port_collect(struct stats_type *type, const char *hfi, int port)
{
  char dev[80];
  struct stats *stats;

  snprintf(dev, sizeof(dev), "%s/%d", hfi, port);
  TRACE("OPA HFI `%s', port %d, dev `%s'\n", hfi, port, dev);
  stats = get_current_stats(type, dev);
  if (stats != NULL)
    opa_collect_one_port(stats, hfi, port);
}

static void opa_port_latch(struct stats_type *type, const char *hfi, int port)
{
  (void)type;
  (void)opa_source_port(hfi, port);
}

static void opa_port_each(const char *base, const char *name, void *ctx)
{
  struct opa_port_ctx *pc = (struct opa_port_ctx *)ctx;
  int port;
  char *endp = NULL;

  (void)base;
  if (pc == NULL || name == NULL)
    return;
  port = (int)strtol(name, &endp, 10);
  if (endp == name || *endp != '\0' || port <= 0)
    return;
  if (!ib_port_collectible(pc->hfi, port))
    return;
  pc->fn(pc->type, pc->hfi, port);
}

static void opa_hfi_each(const char *base, const char *name, void *ctx)
{
  const struct opa_port_ctx *hc = (const struct opa_port_ctx *)ctx;
  char ports_path[160];
  struct opa_port_ctx pc;

  if (hc == NULL || name == NULL || !ib_hca_is_opa_hfi(name))
    return;
  pc.type = hc->type;
  pc.hfi = name;
  pc.fn = hc->fn;
  snprintf(ports_path, sizeof(ports_path), "%s/%s/ports", base, name);
  sys_iter_for_each(ports_path, opa_port_each, &pc);
}

/* Calls fn for every collectible port of every hfi1 device. */
static void opa_for_each_port(struct stats_type *type, opa_port_fn fn)
{
  struct opa_port_ctx hc = {type, NULL, fn};

  sys_iter_for_each("/sys/class/infiniband", opa_hfi_each, &hc);
}

static void collect_opa(struct stats_type *type)
{
  if (type == NULL || !type->st_enabled)
    return;
  opa_for_each_port(type, opa_port_collect);
}

/* Latches each collectible port's source once (also on SIGHUP re-begin); a port that becomes
 * collectible later latches on its first sample. */
static int opa_begin(struct stats_type *type)
{
  opa_for_each_port(type, opa_port_latch);
  return 0;
}

static void opa_end(struct stats_type *type)
{
  (void)type;
  opa_source_end();
}

struct stats_type opa_stats_type = {
    .st_name = "host_opa",
    .st_begin = &opa_begin,
    .st_collect = &collect_opa,
    .st_end = &opa_end,
#define X SCHEMA_DEF
    .st_schema_def = JOIN(KEYS),
#undef X
};
