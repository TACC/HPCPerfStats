#ifndef HOST_EDAC_MEM_TOPOLOGY_H_
#define HOST_EDAC_MEM_TOPOLOGY_H_

typedef void (*host_edac_dimm_fn)(long long mtps, int is_hbm, void *ctx);

/* Invoke fn for each dimm with dimm_mem_speed > 0; is_hbm is 1 when dimm_mem_type names HBM.
 * Returns -1 for NULL fn, else 0 (a missing EDAC root visits nothing). */
int host_edac_foreach_dimm(host_edac_dimm_fn fn, void *ctx);

#endif
