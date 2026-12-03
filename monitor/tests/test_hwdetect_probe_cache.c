/* hwdetect probe cache: a cache hit answers from the cache without spawning lspci, and every
 * lspci stream that is opened is closed. Includes hwdetect.c with popen/pclose routed to stubs
 * that serve a fixture lspci listing. */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>

static int g_popen_calls;
static int g_pclose_calls;
static int g_popen_fail;

static FILE *stub_popen(const char *command, const char *mode)
{
  static const char listing[] =
      "17:00.0 3D controller [0302]: NVIDIA Corporation GH100 [H100 SXM5 80GB] [10de:2330]\n"
      "29:00.0 Infiniband controller [0207]: Mellanox Technologies MT2910 [15b3:1021]\n";

  (void)command;
  (void)mode;
  g_popen_calls++;
  if (g_popen_fail)
    return NULL;
  return fmemopen((void *)listing, sizeof(listing) - 1, "r");
}

static int stub_pclose(FILE *fp)
{
  g_pclose_calls++;
  return fclose(fp);
}

#define popen stub_popen
#define pclose stub_pclose
#include "hwdetect.c"
#undef popen
#undef pclose

struct stats_type *stats_type_get(const char *name)
{
  (void)name;
  return NULL;
}

void ib_family_disable_all(void) {}

static void probe(int *nvidia, int *ib)
{
  int amd = -1;
  int intel = -1;
  int opa = -1;

  hwdetect_probe_optional_stack_presence(nvidia, &amd, &intel, ib, &opa);
  assert(amd == 0);
  assert(intel == 0);
}

static void reset_counts(void)
{
  hwdetect_invalidate_probe_cache();
  g_popen_calls = 0;
  g_pclose_calls = 0;
  g_popen_fail = 0;
}

static void test_cache_hit_skips_popen(void)
{
  int nvidia = -1;
  int ib = -1;

  reset_counts();
  probe(&nvidia, &ib);
  assert(g_popen_calls == 1 && g_pclose_calls == 1);
  assert(nvidia == 1 && ib == 1);

  nvidia = -1;
  ib = -1;
  probe(&nvidia, &ib);
  assert(g_popen_calls == 1);
  assert(g_pclose_calls == 1);
  assert(nvidia == 1 && ib == 1);
}

static void test_invalidated_cache_probes_again(void)
{
  int nvidia = -1;
  int ib = -1;

  reset_counts();
  probe(&nvidia, &ib);
  hwdetect_invalidate_probe_cache();
  probe(&nvidia, &ib);
  assert(g_popen_calls == 2 && g_pclose_calls == 2);
  assert(nvidia == 1 && ib == 1);
}

/* A failed popen falls back to sysfs and caches nothing, so the next probe retries lspci. */
static void test_popen_failure_not_cached(void)
{
  int nvidia = -1;
  int ib = -1;

  reset_counts();
  g_popen_fail = 1;
  probe(&nvidia, &ib);
  probe(&nvidia, &ib);
  assert(g_popen_calls == 2 && g_pclose_calls == 0);
  assert(nvidia == 0 || nvidia == 1);
  assert(ib == 0 || ib == 1);
}

int main(void)
{
  assert(setenv("HPCPERFSTATS_LSPCI_CACHE_TTL_SEC", "300", 1) == 0);
  test_cache_hit_skips_popen();
  test_invalidated_cache_probes_again();
  test_popen_failure_not_cached();
  printf("test_hwdetect_probe_cache passed\n");
  return 0;
}
