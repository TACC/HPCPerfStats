/* STL PMA DataPortCounters codec: big-endian request and response bytes built here from the STL
 * PA field layout (hfi1 opa_port_data_counters_msg), independent of the codec's own offsets. */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "opa_stl_pma.h"
#include "stats.h"

/* STL PA layout, field by field (bytes). */
enum {
  /* BaseVersion, MgmtClass, ClassVersion, Method, Status(2), ClassSpecific(2),
   * TransactionID(8), AttributeID(2), Reserved(2), AttributeModifier(4) */
  L_HDR = 24,
  L_PORT_SELECT = 32, /* PortSelectMask[4], u64 each, word 0 most significant */
  L_VL_SELECT = 4,    /* VLSelectMask */
  L_RESOLUTION = 4,   /* LocalLinkIntegrity / LinkErrorRecovery resolution */
  L_PORT_NUMBER = 1,
  L_PORT_RESERVED = 3,
  L_LINK_QUALITY = 4,
  OFF_PORT_SELECT = L_HDR,
  OFF_VL_SELECT = OFF_PORT_SELECT + L_PORT_SELECT,
  OFF_PORT_NUMBER = OFF_VL_SELECT + L_VL_SELECT + L_RESOLUTION,
  OFF_COUNTERS = OFF_PORT_NUMBER + L_PORT_NUMBER + L_PORT_RESERVED + L_LINK_QUALITY,
};

/* DataPortCounters per-port counters in wire order, with the host_opa key each one fills. */
static const char *const k_wire_counters[][2] = {
    {"PortXmitData", "port_xmit_data"},
    {"PortRcvData", "port_rcv_data"},
    {"PortXmitPkts", "port_xmit_pkts"},
    {"PortRcvPkts", "port_rcv_pkts"},
    {"PortMulticastXmitPkts", "port_multicast_xmit_pkts"},
    {"PortMulticastRcvPkts", "port_multicast_rcv_pkts"},
    {"PortXmitWait", "port_xmit_wait"},
    {"SwPortCongestion", "sw_port_congestion"},
    {"PortRcvFECN", "port_rcv_fecn"},
    {"PortRcvBECN", "port_rcv_becn"},
    {"PortXmitTimeCong", "port_xmit_time_cong"},
    {"PortXmitWastedBW", "port_xmit_wasted_bw"},
    {"PortXmitWaitData", "port_xmit_wait_data"},
    {"PortRcvBubble", "port_rcv_bubble"},
    {"PortMarkFECN", "port_mark_fecn"},
    {"PortErrorCounterSummary", "port_error_counter_summary"},
};
#define N_WIRE (sizeof(k_wire_counters) / sizeof(k_wire_counters[0]))

#define MAX_REC 32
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

static int find_rec(const char *key, unsigned long long *val)
{
  for (int i = 0; i < g_nrec; i++)
    if (strcmp(g_recs[i].key, key) == 0) {
      *val = g_recs[i].val;
      return 1;
    }
  return 0;
}

static void be_put(uint8_t *p, uint64_t v, int n)
{
  for (int i = n - 1; i >= 0; i--, v >>= 8)
    p[i] = (uint8_t)v;
}

static uint64_t be_get(const uint8_t *p, int n)
{
  uint64_t v = 0;

  for (int i = 0; i < n; i++)
    v = v << 8 | p[i];
  return v;
}

/* A GetResp for port 2 / tid, counter i = base + i. */
static size_t make_response(uint8_t *buf, size_t cap, unsigned port, uint64_t tid, uint64_t base)
{
  size_t len = OFF_COUNTERS + 8 * N_WIRE;

  assert(cap >= len);
  memset(buf, 0, cap);
  buf[0] = 0x80; /* STL base version */
  buf[1] = 0x04; /* PERF */
  buf[2] = 0x80; /* STL PM class version */
  buf[3] = 0x81; /* GetResp */
  be_put(buf + 8, tid, 8);
  be_put(buf + 16, 0x0042, 2);
  be_put(buf + 20, 1u << 24, 4);
  be_put(buf + OFF_PORT_SELECT + 24, 1ULL << port, 8);
  buf[OFF_PORT_NUMBER] = (uint8_t)port;
  for (size_t i = 0; i < N_WIRE; i++)
    be_put(buf + OFF_COUNTERS + 8 * i, base + i, 8);
  return len;
}

static void test_request_header_big_endian(void)
{
  uint8_t buf[OPA_STL_PMA_MAD_SIZE];

  memset(buf, 0xa5, sizeof(buf));
  assert(opa_stl_pma_build_request(buf, sizeof(buf), 2, 0x0123456789abcdefULL) ==
         (size_t)OFF_VL_SELECT + L_VL_SELECT + L_RESOLUTION);
  assert(buf[0] == 0x80 && buf[1] == 0x04 && buf[2] == 0x80 && buf[3] == 0x01);
  assert(be_get(buf + 4, 2) == 0); /* status */
  assert(buf[8] == 0x01 && buf[15] == 0xef);
  assert(be_get(buf + 8, 8) == 0x0123456789abcdefULL);
  assert(buf[16] == 0x00 && buf[17] == 0x42); /* AttributeID DataPortCounters */
  assert(buf[20] == 0x01 && be_get(buf + 20, 4) == 1u << 24);
  assert(buf[sizeof(buf) - 1] == 0); /* the rest of the buffer is cleared */

  assert(opa_stl_pma_build_request(NULL, sizeof(buf), 2, 1) == 0);
  assert(opa_stl_pma_build_request(buf, OFF_VL_SELECT, 2, 1) == 0);
  assert(opa_stl_pma_build_request(buf, sizeof(buf), 256, 1) == 0);
  printf("PASS request_header_big_endian\n");
}

static void test_request_port_select_mask(void)
{
  uint8_t buf[OPA_STL_PMA_MAD_SIZE];

  /* CN5000 c512-122: the active port is sysfs port 2 -> mask 0x...04 (opapmaquery -n 0x4). */
  assert(opa_stl_pma_build_request(buf, sizeof(buf), 2, 7) != 0);
  assert(be_get(buf + OFF_PORT_SELECT, 8) == 0);
  assert(be_get(buf + OFF_PORT_SELECT + 8, 8) == 0);
  assert(be_get(buf + OFF_PORT_SELECT + 16, 8) == 0);
  assert(be_get(buf + OFF_PORT_SELECT + 24, 8) == 0x4);
  assert(buf[OFF_PORT_SELECT + 31] == 0x04);
  assert(be_get(buf + OFF_VL_SELECT, 4) == 0); /* port counters only, no per-VL blocks */

  assert(opa_stl_pma_build_request(buf, sizeof(buf), 1, 7) != 0);
  assert(be_get(buf + OFF_PORT_SELECT + 24, 8) == 0x2);
  assert(opa_stl_pma_build_request(buf, sizeof(buf), 65, 7) != 0);
  assert(be_get(buf + OFF_PORT_SELECT + 16, 8) == 0x2);
  assert(be_get(buf + OFF_PORT_SELECT + 24, 8) == 0);
  printf("PASS request_port_select_mask\n");
}

static void test_response_decode_big_endian(void)
{
  uint8_t buf[OPA_STL_PMA_MAD_SIZE];
  struct opa_stl_dpc dpc;
  uint64_t tid = 0xffffffff12345678ULL;
  size_t len = make_response(buf, sizeof(buf), 2, tid, 0x0102030405060700ULL);

  assert(opa_stl_pma_decode_response(buf, len, 2, tid, &dpc) == 0);
  for (size_t i = 0; i < N_WIRE; i++)
    assert(dpc.v[i] == 0x0102030405060700ULL + i);
  /* The kernel MAD layer rewrites the high 32 bits of the transaction id. */
  be_put(buf + 8, 0x00000abcULL << 32 | (tid & 0xffffffffu), 8);
  assert(opa_stl_pma_decode_response(buf, len, 2, tid, &dpc) == 0);
  assert(opa_stl_pma_decode_response(buf, len, 2, tid + 1, &dpc) == OPA_STL_PMA_STALE);
  assert(opa_stl_pma_decode_response(buf, len, 1, tid, &dpc) == OPA_STL_PMA_BAD);
  assert(opa_stl_pma_decode_response(buf, len - 1, 2, tid, &dpc) == OPA_STL_PMA_BAD);
  assert(opa_stl_pma_decode_response(NULL, len, 2, tid, &dpc) == OPA_STL_PMA_BAD);
  buf[5] = 0x1c; /* MAD status: invalid attribute / field */
  assert(opa_stl_pma_decode_response(buf, len, 2, tid, &dpc) == OPA_STL_PMA_BAD);
  buf[5] = 0;
  buf[3] = 0x01; /* a Get, not a GetResp */
  assert(opa_stl_pma_decode_response(buf, len, 2, tid, &dpc) == OPA_STL_PMA_BAD);
  buf[3] = 0x81;
  be_put(buf + 16, 0x0040, 2); /* PortStatus, not DataPortCounters */
  assert(opa_stl_pma_decode_response(buf, len, 2, tid, &dpc) == OPA_STL_PMA_BAD);
  printf("PASS response_decode_big_endian\n");
}

/* On a CN5000 node (c512-122) opapmaquery read Xmit Data 4362771888 flits on port 2; the monitor
 * publishes that count as-is (8-byte flits, same unit as OPA100 sysfs). */
static void test_flits_published_unconverted(void)
{
  uint8_t buf[OPA_STL_PMA_MAD_SIZE];
  struct opa_stl_dpc dpc;
  unsigned long long v = 0;
  size_t len = make_response(buf, sizeof(buf), 2, 9, 0);

  be_put(buf + OFF_COUNTERS, 4362771888ULL, 8);
  be_put(buf + OFF_COUNTERS + 8, 192894510ULL, 8);
  assert(opa_stl_pma_decode_response(buf, len, 2, 9, &dpc) == 0);
  g_nrec = 0;
  opa_stl_pma_publish(ROW, &dpc);
  assert(find_rec("port_xmit_data", &v) && v == 4362771888ULL);
  assert(find_rec("port_rcv_data", &v) && v == 192894510ULL);
  printf("PASS flits_published_unconverted\n");
}

static void test_all_16_keys_published(void)
{
  uint8_t buf[OPA_STL_PMA_MAD_SIZE];
  struct opa_stl_dpc dpc;
  unsigned long long v;
  size_t len = make_response(buf, sizeof(buf), 2, 11, 1000);

  assert(N_WIRE == OPA_STL_PMA_NKEYS);
  assert(opa_stl_pma_decode_response(buf, len, 2, 11, &dpc) == 0);
  g_nrec = 0;
  opa_stl_pma_publish(ROW, &dpc);
  assert(g_nrec == (int)N_WIRE);
  for (size_t i = 0; i < N_WIRE; i++) {
    assert(find_rec(k_wire_counters[i][1], &v));
    assert(v == 1000 + i); /* each key got its own wire field */
  }
  g_nrec = 0;
  opa_stl_pma_publish(ROW, NULL);
  assert(g_nrec == 0);
  printf("PASS all_16_keys_published\n");
}

int main(void)
{
  test_request_header_big_endian();
  test_request_port_select_mask();
  test_response_decode_big_endian();
  test_flits_published_unconverted();
  test_all_16_keys_published();
  printf("test_opa_stl_pma passed\n");
  return 0;
}
