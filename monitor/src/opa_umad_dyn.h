/* opa_umad_dyn - runtime dlopen of rdma-core libibumad for host_opa STL PMA MADs (no link-time
 * dependency, no RPM Requires). */
#ifndef OPA_UMAD_DYN_H_
#define OPA_UMAD_DYN_H_

#include <stddef.h>
#include <stdint.h>

/* Bare soname, resolved through ld.so (/usr/lib64 on RHEL). */
#define OPA_UMAD_LIB "libibumad.so.3"
/* Absolute override, accepted only when dyn_lib_path_allowed(); a refused value fails closed. */
#define OPA_UMAD_LIB_ENV "HPCPERFSTATS_UMAD_LIB"

/*
 * The libibumad calls host_opa makes. Prototypes as declared in rdma-core
 * <infiniband/umad.h> (ABI libibumad.so.3; tests/test_opa_umad_dyn.c checks them against the
 * header when it is installed). umad_size() is the user header the kernel puts before each MAD;
 * umad_set_addr takes host-order dlid / dqp / qkey; umad_recv returns the agent id or a negative
 * errno, and umad_status() then holds the kernel's send status (ETIMEDOUT when every retry
 * timed out).
 */
struct opa_umad_ops {
  int (*init)(void);
  int (*open_port)(const char *ca_name, int portnum);
  int (*close_port)(int portid);
  int (*register_agent)(int portid, int mgmt_class, int mgmt_version, uint8_t rmpp_version,
                        long method_mask[]);
  int (*unregister_agent)(int portid, int agentid);
  int (*send)(int portid, int agentid, void *umad, int length, int timeout_ms, int retries);
  int (*recv)(int portid, void *umad, int *length, int timeout_ms);
  void *(*get_mad)(void *umad);
  size_t (*size)(void);
  int (*set_addr)(void *umad, int dlid, int dqp, int sl, int qkey);
  int (*set_pkey)(void *umad, int pkey_index);
  int (*status)(void *umad);
};

/*
 * The bound libibumad calls, loading the library on the first call (umad_init once). NULL when
 * it cannot load; that failure is sticky until opa_umad_dyn_unload, so a node without the
 * library probes once per process.
 */
const struct opa_umad_ops *opa_umad_dyn_ops(void);
void opa_umad_dyn_unload(void);
const char *opa_umad_dyn_last_error(void);

/* Test hooks: replace dlopen / dlsym / dlclose (NULL restores the real ones). */
struct opa_umad_dyn_test_hooks {
  void *(*dlopen_fn)(const char *file, int mode);
  void *(*dlsym_fn)(void *handle, const char *name);
  int (*dlclose_fn)(void *handle);
};
void opa_umad_dyn_test_set_hooks(const struct opa_umad_dyn_test_hooks *hooks);

#endif
