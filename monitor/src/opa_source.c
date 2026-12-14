/* host_opa per-port source latch and register-change marker (opa_source.h). */
#include "opa_source.h"

#include <stdio.h>
#include <string.h>

#include "monitor_log.h"
#include "opa_stl_pma.h"
#include "stats.h"

static struct opa_port_src g_ports[OPA_SOURCE_PORTS_MAX];
static size_t g_nports;

static void latch(struct opa_port_src *p)
{
  if (opa_sysfs_classic_data_readable(p->hfi, p->port)) {
    p->src = OPA_SRC_CLASSIC;
    return;
  }
  if (opa_umad_port_open(&p->umad, p->hfi, p->port) == 0) {
    p->src = OPA_SRC_UMAD;
    monitor_log_info("host_opa %s/%d: classic sysfs data counters unusable; reading the STL PMA "
                     "over libibumad (%s)\n",
                     p->hfi, p->port, p->umad.dev);
    return;
  }
  p->src = OPA_SRC_HW;
  monitor_log_warn("host_opa %s/%d: classic sysfs data counters unusable and no umad source (%s); "
                   "hw_counters while they count, else READ_FAILED\n",
                   p->hfi, p->port, opa_umad_last_error());
}

struct opa_port_src *opa_source_port(const char *hfi, int port)
{
  struct opa_port_src *p = NULL;
  size_t i;

  if (hfi == NULL)
    return NULL;
  for (i = 0; i < g_nports && p == NULL; i++)
    if (g_ports[i].port == port && strcmp(g_ports[i].hfi, hfi) == 0)
      p = &g_ports[i];
  if (p == NULL) {
    if (g_nports == OPA_SOURCE_PORTS_MAX || strlen(hfi) >= sizeof(p->hfi))
      return NULL;
    p = &g_ports[g_nports++];
    memset(p, 0, sizeof(*p));
    snprintf(p->hfi, sizeof(p->hfi), "%s", hfi);
    p->port = port;
    p->last_reg = OPA_REG_NONE;
    p->umad.fd = -1;
  }
  if (p->src == OPA_SRC_UNLATCHED)
    latch(p);
  return p;
}

void opa_source_note_register(struct stats *stats, struct opa_port_src *p, enum opa_reg reg)
{
  size_t i;

  if (p == NULL || reg == OPA_REG_NONE)
    return;
  if (p->last_reg != OPA_REG_NONE && p->last_reg != reg)
    for (i = 0; i < OPA_STL_PMA_NKEYS; i++)
      stats_set_missing(stats, opa_stl_pma_keys[i], STATS_SENTINEL_COUNTER_RESET);
  p->last_reg = reg;
}

void opa_source_collect(struct stats *stats, struct opa_port_src *p, const char *hfi, int port,
                        enum stats_sentinel mad_code)
{
  enum opa_reg reg;

  if (p == NULL) {
    (void)opa_sysfs_collect_port_without_mad(stats, hfi, port, mad_code);
    return;
  }
  switch (p->src) {
  case OPA_SRC_UMAD:
    reg = opa_umad_collect(stats, &p->umad, p->hfi, p->port);
    break;
  case OPA_SRC_HW:
    reg = opa_sysfs_collect_hw_only(stats, p->hfi, p->port);
    stats_set_missing_all(stats, mad_code);
    break;
  default:
    reg = opa_sysfs_collect_port_without_mad(stats, p->hfi, p->port, mad_code);
    break;
  }
  opa_source_note_register(stats, p, reg);
}

void opa_source_end(void)
{
  size_t i;

  for (i = 0; i < g_nports; i++) {
    if (g_ports[i].src == OPA_SRC_UMAD)
      opa_umad_port_close(&g_ports[i].umad);
    g_ports[i].src = OPA_SRC_UNLATCHED;
  }
}

void opa_source_test_reset(void)
{
  opa_source_end();
  memset(g_ports, 0, sizeof(g_ports));
  g_nports = 0;
}
