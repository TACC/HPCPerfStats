/* opa_umad_dyn - runtime dlopen of libibumad for host_opa STL PMA MADs. */
#include "opa_umad_dyn.h"

#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "dyn_lib_path.h"

/* ops field, libibumad symbol */
#define OPA_UMAD_SYM_LIST                                                                          \
  X(init, umad_init)                                                                               \
  X(open_port, umad_open_port)                                                                     \
  X(close_port, umad_close_port)                                                                   \
  X(register_agent, umad_register)                                                                 \
  X(unregister_agent, umad_unregister)                                                             \
  X(send, umad_send)                                                                               \
  X(recv, umad_recv)                                                                               \
  X(get_mad, umad_get_mad)                                                                         \
  X(size, umad_size)                                                                               \
  X(set_addr, umad_set_addr)                                                                       \
  X(set_pkey, umad_set_pkey)                                                                       \
  X(status, umad_status)

static struct opa_umad_ops g_ops;
static void *g_handle;
static int g_loaded;
static int g_load_failed; /* sticky: do not re-dlopen every sample */
static char g_last_error[256];
static struct opa_umad_dyn_test_hooks g_hooks;

static void set_error(const char *what, const char *detail)
{
  snprintf(g_last_error, sizeof(g_last_error), "%s%s%s", what, detail != NULL ? ": " : "",
           detail != NULL ? detail : "");
}

const char *opa_umad_dyn_last_error(void)
{
  return g_last_error[0] != '\0' ? g_last_error : "opa_umad_dyn: no error recorded";
}

void opa_umad_dyn_test_set_hooks(const struct opa_umad_dyn_test_hooks *hooks)
{
  memset(&g_hooks, 0, sizeof(g_hooks));
  if (hooks != NULL)
    g_hooks = *hooks;
}

static void *call_dlopen(const char *file)
{
  return g_hooks.dlopen_fn != NULL ? g_hooks.dlopen_fn(file, RTLD_LAZY | RTLD_LOCAL)
                                   : dlopen(file, RTLD_LAZY | RTLD_LOCAL);
}

static void *call_dlsym(const char *name)
{
  return g_hooks.dlsym_fn != NULL ? g_hooks.dlsym_fn(g_handle, name) : dlsym(g_handle, name);
}

static void close_handle(void)
{
  if (g_handle != NULL) {
    if (g_hooks.dlclose_fn != NULL)
      (void)g_hooks.dlclose_fn(g_handle);
    else
      (void)dlclose(g_handle);
  }
  g_handle = NULL;
  memset(&g_ops, 0, sizeof(g_ops));
}

static int bind_symbols(void)
{
  void *sym;

#define X(field, name)                                                                             \
  if ((sym = call_dlsym(#name)) == NULL) {                                                         \
    set_error("missing symbol", #name);                                                            \
    return -1;                                                                                     \
  }                                                                                                \
  *(void **)&g_ops.field = sym;
  OPA_UMAD_SYM_LIST
#undef X
  return 0;
}

static int load(void)
{
  const char *override = getenv(OPA_UMAD_LIB_ENV);
  const char *path = OPA_UMAD_LIB;

  if (override != NULL && override[0] != '\0') {
    if (!dyn_lib_path_allowed(override)) {
      set_error(OPA_UMAD_LIB_ENV " path not allowed", override);
      return -1;
    }
    path = override;
  }
  g_handle = call_dlopen(path);
  if (g_handle == NULL) {
    set_error(path, g_hooks.dlopen_fn != NULL ? "cannot open" : dlerror());
    return -1;
  }
  if (bind_symbols() < 0) {
    close_handle();
    return -1;
  }
  if (g_ops.init() < 0) {
    set_error("umad_init failed", NULL);
    close_handle();
    return -1;
  }
  return 0;
}

const struct opa_umad_ops *opa_umad_dyn_ops(void)
{
  if (!g_loaded && !g_load_failed) {
    g_last_error[0] = '\0';
    if (load() == 0)
      g_loaded = 1;
    else
      g_load_failed = 1;
  }
  return g_loaded ? &g_ops : NULL;
}

void opa_umad_dyn_unload(void)
{
  close_handle();
  g_loaded = 0;
  g_load_failed = 0;
}
