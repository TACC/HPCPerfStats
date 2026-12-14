/* opa_umad_dyn: libibumad.so.3 loader through dlopen / dlsym hooks (no libibumad needed), the
 * gated override, sticky failure, and the bound prototypes against rdma-core's umad.h when the
 * header is installed. */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "opa_umad_dyn.h"

#if defined(__has_include)
#if __has_include(<infiniband/umad.h>)
#include <infiniband/umad.h>
#endif
#endif
/* Only rdma-core's umad.h declares the calls; the empty ibmad-shim umad.h on some include paths
 * does not define UMAD_CA_NAME_LEN. */
#if defined(UMAD_CA_NAME_LEN)
#define OPA_UMAD_ABI_CHECKED "rdma-core infiniband/umad.h"
#define SAME_TYPE(fn, field)                                                                       \
  _Static_assert(__builtin_types_compatible_p(__typeof__(&fn),                                     \
                                              __typeof__(((struct opa_umad_ops *)0)->field)),      \
                 #fn " prototype differs from rdma-core umad.h")
SAME_TYPE(umad_init, init);
SAME_TYPE(umad_open_port, open_port);
SAME_TYPE(umad_close_port, close_port);
SAME_TYPE(umad_register, register_agent);
SAME_TYPE(umad_unregister, unregister_agent);
SAME_TYPE(umad_send, send);
SAME_TYPE(umad_recv, recv);
SAME_TYPE(umad_get_mad, get_mad);
SAME_TYPE(umad_size, size);
SAME_TYPE(umad_set_addr, set_addr);
SAME_TYPE(umad_set_pkey, set_pkey);
SAME_TYPE(umad_status, status);
#else
#define OPA_UMAD_ABI_CHECKED "skipped (no rdma-core infiniband/umad.h)"
#endif

static char g_opened[128];
static int g_dlopen_calls;
static int g_dlclose_calls;
static int g_init_calls;
static int g_init_rc;
static const char *g_missing_sym;
static int g_lib_present;

static int fake_init(void)
{
  g_init_calls++;
  return g_init_rc;
}

static int fake_other(void)
{
  return 0;
}

static void *fake_dlopen(const char *file, int mode)
{
  (void)mode;
  g_dlopen_calls++;
  snprintf(g_opened, sizeof(g_opened), "%s", file);
  return g_lib_present ? (void *)g_opened : NULL;
}

static void *fake_dlsym(void *handle, const char *name)
{
  assert(handle == (void *)g_opened);
  if (g_missing_sym != NULL && strcmp(name, g_missing_sym) == 0)
    return NULL;
  if (strcmp(name, "umad_init") == 0)
    return (void *)(uintptr_t)&fake_init;
  assert(strncmp(name, "umad_", 5) == 0);
  return (void *)(uintptr_t)&fake_other;
}

static int fake_dlclose(void *handle)
{
  assert(handle == (void *)g_opened);
  g_dlclose_calls++;
  return 0;
}

static void reset(int lib_present)
{
  static const struct opa_umad_dyn_test_hooks hooks = {fake_dlopen, fake_dlsym, fake_dlclose};

  opa_umad_dyn_unload();
  opa_umad_dyn_test_set_hooks(&hooks);
  unsetenv(OPA_UMAD_LIB_ENV);
  g_opened[0] = '\0';
  g_dlopen_calls = g_dlclose_calls = g_init_calls = g_init_rc = 0;
  g_missing_sym = NULL;
  g_lib_present = lib_present;
}

static void test_loads_libibumad_so3(void)
{
  const struct opa_umad_ops *ops;

  reset(1);
  ops = opa_umad_dyn_ops();
  assert(ops != NULL);
  assert(strcmp(g_opened, "libibumad.so.3") == 0);
  assert(ops->init == fake_init && g_init_calls == 1);
  assert(ops->open_port != NULL && ops->register_agent != NULL && ops->status != NULL);
  /* Loaded once per process: later calls reuse the handle. */
  assert(opa_umad_dyn_ops() == ops);
  assert(g_dlopen_calls == 1 && g_init_calls == 1);
  opa_umad_dyn_unload();
  assert(g_dlclose_calls == 1);
  printf("PASS loads_libibumad_so3\n");
}

static void test_override_env_gated(void)
{
  reset(1);
  assert(setenv(OPA_UMAD_LIB_ENV, "/tmp/../tmp/libibumad.so.3", 1) == 0);
  assert(opa_umad_dyn_ops() == NULL);
  assert(g_dlopen_calls == 0); /* refused override fails closed, no fallback to the soname */
  assert(strstr(opa_umad_dyn_last_error(), "not allowed") != NULL);
  unsetenv(OPA_UMAD_LIB_ENV);
  assert(opa_umad_dyn_ops() == NULL); /* sticky */
  assert(g_dlopen_calls == 0);
  printf("PASS override_env_gated\n");
}

static void test_missing_lib_not_present(void)
{
  reset(0);
  assert(opa_umad_dyn_ops() == NULL);
  assert(g_dlopen_calls == 1);
  assert(strstr(opa_umad_dyn_last_error(), "libibumad.so.3") != NULL);
  assert(opa_umad_dyn_ops() == NULL); /* sticky: one probe per process */
  assert(g_dlopen_calls == 1);

  reset(1);
  g_missing_sym = "umad_status";
  assert(opa_umad_dyn_ops() == NULL);
  assert(g_dlclose_calls == 1);
  assert(strstr(opa_umad_dyn_last_error(), "umad_status") != NULL);

  reset(1);
  g_init_rc = -1;
  assert(opa_umad_dyn_ops() == NULL);
  assert(g_dlclose_calls == 1);
  assert(strstr(opa_umad_dyn_last_error(), "umad_init") != NULL);
  opa_umad_dyn_unload();
  opa_umad_dyn_test_set_hooks(NULL);
  printf("PASS missing_lib_not_present\n");
}

int main(void)
{
  printf("umad prototype check: %s\n", OPA_UMAD_ABI_CHECKED);
  test_loads_libibumad_so3();
  test_override_env_gated();
  test_missing_lib_not_present();
  printf("test_opa_umad_dyn passed\n");
  return 0;
}
