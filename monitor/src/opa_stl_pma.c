/* STL PMA DataPortCounters wire codec (opa_stl_pma.h). Layout: STL PA / hfi1 driver
 * opa_port_data_counters_msg; header: IB MAD common header with STL base and class version. */
#include "opa_stl_pma.h"

#include <string.h>

#include "host_opa.h"
#include "stats.h"

#define STL_BASE_VERSION 0x80
#define MMTHD_GET 0x01
#define MMTHD_GET_RESP 0x81
#define STL_PM_ATTRIB_ID_DATA_PORT_COUNTERS 0x0042

#define HDR_BASE_VERSION 0
#define HDR_MGMT_CLASS 1
#define HDR_CLASS_VERSION 2
#define HDR_METHOD 3
#define HDR_STATUS 4
#define HDR_TID 8
#define HDR_ATTR_ID 16
#define HDR_ATTR_MOD 20
#define REQ_PORT_SELECT OPA_STL_PMA_HDR_LEN

#define X(n, r...) #n
const char *const opa_stl_pma_keys[] = {KEYS};
#undef X
_Static_assert(sizeof(opa_stl_pma_keys) / sizeof(opa_stl_pma_keys[0]) == OPA_STL_PMA_NKEYS,
               "host_opa KEYS must match the DataPortCounters counter block");

static uint64_t g_opa_stl_pma_tid = 0xffffffff12340000ULL;

static void put_be(uint8_t *p, uint64_t v, unsigned nbytes)
{
  while (nbytes-- > 0) {
    p[nbytes] = (uint8_t)v;
    v >>= 8;
  }
}

static uint64_t get_be(const uint8_t *p, unsigned nbytes)
{
  uint64_t v = 0;
  unsigned i;

  for (i = 0; i < nbytes; i++)
    v = (v << 8) | p[i];
  return v;
}

uint64_t opa_stl_pma_next_tid(void)
{
  return ++g_opa_stl_pma_tid;
}

size_t opa_stl_pma_build_request(uint8_t *buf, size_t cap, unsigned port, uint64_t tid)
{
  if (buf == NULL || cap < OPA_STL_PMA_REQ_LEN || port > OPA_STL_PMA_PORT_MAX)
    return 0;
  memset(buf, 0, cap);
  buf[HDR_BASE_VERSION] = STL_BASE_VERSION;
  buf[HDR_MGMT_CLASS] = OPA_STL_PMA_MGMT_CLASS;
  buf[HDR_CLASS_VERSION] = OPA_STL_PMA_CLASS_VERSION;
  buf[HDR_METHOD] = MMTHD_GET;
  put_be(buf + HDR_TID, tid, 8);
  put_be(buf + HDR_ATTR_ID, STL_PM_ATTRIB_ID_DATA_PORT_COUNTERS, 2);
  put_be(buf + HDR_ATTR_MOD, (uint64_t)1 << 24, 4); /* number of ports in bits 31:24 */
  /* 256-bit mask, most significant word first: port p is bit p % 64 of word 3 - p / 64. */
  put_be(buf + REQ_PORT_SELECT + 8 * (3 - port / 64), (uint64_t)1 << (port % 64), 8);
  return OPA_STL_PMA_REQ_LEN;
}

int opa_stl_pma_decode_response(const uint8_t *buf, size_t len, unsigned port, uint64_t tid,
                                struct opa_stl_dpc *out)
{
  unsigned i;

  if (buf == NULL || out == NULL || len < OPA_STL_PMA_RSP_LEN ||
      buf[HDR_BASE_VERSION] != STL_BASE_VERSION || buf[HDR_MGMT_CLASS] != OPA_STL_PMA_MGMT_CLASS ||
      buf[HDR_METHOD] != MMTHD_GET_RESP ||
      get_be(buf + HDR_ATTR_ID, 2) != STL_PM_ATTRIB_ID_DATA_PORT_COUNTERS)
    return OPA_STL_PMA_BAD;
  if ((uint32_t)get_be(buf + HDR_TID + 4, 4) != (uint32_t)tid)
    return OPA_STL_PMA_STALE;
  if (get_be(buf + HDR_STATUS, 2) != 0 || buf[OPA_STL_PMA_PORT_OFF] != port)
    return OPA_STL_PMA_BAD;
  for (i = 0; i < OPA_STL_PMA_NKEYS; i++)
    out->v[i] = get_be(buf + OPA_STL_PMA_CTR_OFF + 8 * i, 8);
  return 0;
}

void opa_stl_pma_publish(struct stats *stats, const struct opa_stl_dpc *dpc)
{
  unsigned i;

  if (stats == NULL || dpc == NULL)
    return;
  for (i = 0; i < OPA_STL_PMA_NKEYS; i++)
    stats_set(stats, opa_stl_pma_keys[i], dpc->v[i]);
}
