/* host_opa STL PMA DataPortCounters over libibumad: one umad port and PERF agent per HFI port,
 * opened at st_begin and closed at st_end, queried once per sample. */
#ifndef OPA_UMAD_H_
#define OPA_UMAD_H_

#include <stddef.h>

#include "opa_sysfs.h"

struct stats;

/* Per-sample bound: the kernel waits OPA_UMAD_TIMEOUT_MS for the reply and resends
 * OPA_UMAD_RETRIES times; umad_recv then waits one timeout longer than that for the reply or
 * the kernel's timeout status. */
#define OPA_UMAD_TIMEOUT_MS 100
#define OPA_UMAD_RETRIES 1
#define OPA_UMAD_RECV_TIMEOUT_MS (OPA_UMAD_TIMEOUT_MS * (OPA_UMAD_RETRIES + 2))

struct opa_umad_port {
  int fd;         /* umad_open_port id; -1 when closed */
  int agent;      /* umad_register id */
  int pkey_index; /* management P_Key index; -1 until resolved, and again after a failed query */
  char dev[16];   /* umad device (umad<N>) of this HFI port */
};

/*
 * Find the umad device of (hfi, port): the <sysfs root>/class/infiniband_mad/umad<N> whose
 * ibdev and port files name it. Returns 0 with umad<N> in dev, or -1.
 */
int opa_umad_find_dev(const char *hfi, int port, char *dev, size_t devlen);

/*
 * Load libibumad when needed, open the umad port of (hfi, port) and register a PERF agent with
 * the STL class version. Returns 0, or -1 with opa_umad_last_error() set and p closed.
 */
int opa_umad_port_open(struct opa_umad_port *p, const char *hfi, int port);
/* Unregister and close; safe on a closed port. */
void opa_umad_port_close(struct opa_umad_port *p);
const char *opa_umad_last_error(void);

/*
 * One DataPortCounters query to the port's own PMA (its LID read from sysfs on every call): all
 * 16 KEYS on success (OPA_REG_UMAD). Otherwise OPA_REG_NONE with every key BACKOFF while the
 * shared OPA MAD backoff holds, else BACKEND_ERROR, the failure counted toward that backoff.
 */
enum opa_reg opa_umad_collect(struct stats *stats, struct opa_umad_port *p, const char *hfi,
                              int port);

#endif
