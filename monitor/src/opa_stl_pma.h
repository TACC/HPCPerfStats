/* STL PMA DataPortCounters (attribute 0x0042) wire codec for host_opa, shared by the liboib_utils
 * and libibumad MAD paths. Every multi-byte wire field is big-endian; the codec swaps with
 * portable byte operations, so it is right on any host byte order. */
#ifndef OPA_STL_PMA_H_
#define OPA_STL_PMA_H_

#include <stddef.h>
#include <stdint.h>

struct stats;

/* MAD class and class version an agent registers for these requests. */
#define OPA_STL_PMA_MGMT_CLASS 0x04 /* PERF */
#define OPA_STL_PMA_CLASS_VERSION 0x80

/* STL MAD size and the PERF class layout: the MAD common header, then the attribute. */
#define OPA_STL_PMA_MAD_SIZE 2048
#define OPA_STL_PMA_HDR_LEN 24
/* Request: header + PortSelectMask[4] (u64) + VLSelectMask (u32) + Resolution (u32). */
#define OPA_STL_PMA_REQ_LEN (OPA_STL_PMA_HDR_LEN + 40)
/* Response port block after the request fields: PortNumber (u8), 3 reserved, LinkQuality (u32),
 * then 16 u64 counters in host_opa.h KEYS order; VLSelectMask 0 asks for no per-VL blocks. */
#define OPA_STL_PMA_NKEYS 16
#define OPA_STL_PMA_PORT_OFF OPA_STL_PMA_REQ_LEN
#define OPA_STL_PMA_CTR_OFF (OPA_STL_PMA_PORT_OFF + 8)
#define OPA_STL_PMA_RSP_LEN (OPA_STL_PMA_CTR_OFF + 8 * OPA_STL_PMA_NKEYS)
/* Highest port a PortSelectMask can name (256 bits). */
#define OPA_STL_PMA_PORT_MAX 255

/* opa_stl_pma_decode_response results besides 0. */
#define OPA_STL_PMA_BAD (-1)   /* malformed, wrong attribute or port, or MAD status != 0 */
#define OPA_STL_PMA_STALE (-2) /* a well-formed answer to another transaction */

/* One port's DataPortCounters, in host_opa.h KEYS order (8-byte flits for the data keys). */
struct opa_stl_dpc {
  uint64_t v[OPA_STL_PMA_NKEYS];
};

/* host_opa.h KEYS names in wire order. */
extern const char *const opa_stl_pma_keys[OPA_STL_PMA_NKEYS];

/* Next transaction id (process-wide counter). */
uint64_t opa_stl_pma_next_tid(void);

/*
 * Write a DataPortCounters Get for `port` (PortSelectMask bit = port number, one port in the
 * attribute modifier, VLSelectMask 0) into buf. Returns the request length, or 0 when buf is
 * NULL, cap is below OPA_STL_PMA_REQ_LEN or port is out of range; bytes past the length are 0.
 */
size_t opa_stl_pma_build_request(uint8_t *buf, size_t cap, unsigned port, uint64_t tid);

/*
 * Decode a GetResp to the request built with `port` and `tid` into out. Only the low 32 bits of
 * the transaction id are compared: the kernel MAD layer owns the high half. Returns 0,
 * OPA_STL_PMA_BAD or OPA_STL_PMA_STALE.
 */
int opa_stl_pma_decode_response(const uint8_t *buf, size_t len, unsigned port, uint64_t tid,
                                struct opa_stl_dpc *out);

/* stats_set every KEYS key from dpc, unconverted. */
void opa_stl_pma_publish(struct stats *stats, const struct opa_stl_dpc *dpc);

#endif
