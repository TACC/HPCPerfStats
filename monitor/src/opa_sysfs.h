#ifndef _OPA_SYSFS_H_
#define _OPA_SYSFS_H_

#include "stats_sentinel.h"

struct stats;

/*
 * Counter register a host_opa sample came from. A change between two samples that carried values
 * makes the cumulative keys COUNTER_RESET for one sample (opa_source.c); OPA_REG_NONE (nothing
 * read) is a gap, not a change.
 */
enum opa_reg {
  OPA_REG_NONE = -1,
  OPA_REG_CLASSIC = 0, /* ports/N/counters (OPA100) */
  OPA_REG_HW,          /* ports/N/hw_counters */
  OPA_REG_UMAD,        /* STL PMA DataPortCounters over libibumad */
  OPA_REG_OIB          /* STL PMA DataPortCounters over liboib_utils */
};

/*
 * Read ports/<port>/counters into stats. When no classic file reads (CN5000 EINVAL stubs), fall
 * back to ports/<port>/hw_counters if they count. Returns the register that supplied values, or
 * OPA_REG_NONE when neither did: the traffic keys then keep the failed classic reads' codes
 * (READ_FAILED for EINVAL), never 0.
 */
enum opa_reg opa_sysfs_collect_port(struct stats *stats, const char *hca, int port);

/* Classic-only collect (no hw fallback). Returns 0 if any key set, else -1. */
int opa_sysfs_collect_classic_counters(struct stats *stats, const char *hca, int port);

/*
 * hw_counters utilization map only. Returns 0 when the counters count (a data or packet counter
 * is non-zero), else -1 with no key set: all zeros means the driver does not count (CN5000).
 */
int opa_sysfs_collect_hw_counters(struct stats *stats, const char *hca, int port);

/*
 * hw_counters for a port whose classic data counters failed at begin (no classic read per
 * sample): OPA_REG_HW when they count, else OPA_REG_NONE with the hw-mapped traffic keys
 * READ_FAILED.
 */
enum opa_reg opa_sysfs_collect_hw_only(struct stats *stats, const char *hca, int port);

/* 1 when both classic data counters (port_xmit_data, port_rcv_data) read a number, else 0. */
int opa_sysfs_classic_data_readable(const char *hca, int port);

/*
 * opa_sysfs_collect_port for a cycle without STL MAD counters: every key sysfs did not supply or
 * mark (the STL-only keys) gets `mad_code` (NOT_BUILT, NOT_PRESENT, BACKOFF or BACKEND_ERROR).
 */
enum opa_reg opa_sysfs_collect_port_without_mad(struct stats *stats, const char *hca, int port,
                                                enum stats_sentinel mad_code);

/* sysfs root host_opa reads class/infiniband and class/infiniband_mad under. */
const char *opa_sysfs_root(void);
/* Test hook: override sysfs root (default "/sys"). Pass NULL to restore. */
void opa_sysfs_test_set_root(const char *root);

#endif
