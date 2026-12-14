/* host_opa per-port counter source: latched once per port at st_begin (and SIGHUP re-begin),
 * so no failed classic read or umad open happens per sample, plus the COUNTER_RESET marker when
 * the register behind the cumulative keys changes. */
#ifndef OPA_SOURCE_H_
#define OPA_SOURCE_H_

#include "opa_sysfs.h"
#include "opa_umad.h"
#include "stats_sentinel.h"

struct stats;

/* Ports tracked (each HFI has 1 or 2); a port past the cap is read statelessly through
 * opa_sysfs_collect_port_without_mad. */
#define OPA_SOURCE_PORTS_MAX 16

/*
 * Latched source, in the order host_opa tries them after the liboib_utils MAD path:
 * classic sysfs data counters when they read (OPA100), else STL PMA over libibumad when the port
 * opens (CN5000), else hw_counters while they count, else READ_FAILED.
 */
enum opa_src { OPA_SRC_UNLATCHED = 0, OPA_SRC_CLASSIC, OPA_SRC_UMAD, OPA_SRC_HW };

struct opa_port_src {
  char hfi[32];
  int port;
  enum opa_src src;
  enum opa_reg last_reg; /* register of the last sample that carried values; kept across SIGHUP */
  struct opa_umad_port umad;
};

/* The entry of (hfi, port), latched now when it is not; NULL when the table is full. */
struct opa_port_src *opa_source_port(const char *hfi, int port);

/*
 * One sample from the latched source when the liboib_utils MAD path gave nothing: keys no
 * source supplied get mad_code (that path's NOT_BUILT / NOT_PRESENT / BACKOFF / BACKEND_ERROR).
 * p NULL (table full): the classic + hw_counters chain without state.
 */
void opa_source_collect(struct stats *stats, struct opa_port_src *p, const char *hfi, int port,
                        enum stats_sentinel mad_code);

/*
 * Record that this sample's values came from reg. When an earlier sample carried values from a
 * different register, every KEYS key is COUNTER_RESET this sample. OPA_REG_NONE (a gap) changes
 * nothing.
 */
void opa_source_note_register(struct stats *stats, struct opa_port_src *p, enum opa_reg reg);

/* Close every umad port and unlatch every entry (registers kept); safe without a begin. */
void opa_source_end(void);

/* Test hook: opa_source_end, then forget every entry. */
void opa_source_test_reset(void);

#endif
