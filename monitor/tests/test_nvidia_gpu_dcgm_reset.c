/* nvidia_gpu DCGM path over fake libdcgm hooks: a fetch, group or watch failure drops only the
 * groups and keeps the embedded engine (refcount 1, no Stop/Shutdown, no warmup rerun); prepare
 * retries on a 1, 2, 4, 8, 16, 20 sample backoff while every GPU row carries a sentinel; an
 * attach failure releases the engine; st_end (SIGHUP, shutdown) drops the groups, keeps the engine
 * and clears the backoff, and only nvidia_gpu_runtime_release (process exit) stops it. Every watch the
 * fake engine accepted (also the partial watch a rejected profile leaves) is unwatched before its
 * field group goes. */
#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "collect_tier.h"
#include "dcgm_gpu_dyn.h"
#include "dcgm_session.h"
#include "schema.h"
#include "stats.h"

/* After stats.h: nvidia_gpu.h defines its own KEYS. */
#include "nvidia_gpu_dcgm_watch.h"

#define NGPU 2
#define FG_SLOTS 64

extern struct stats_type nvidia_gpu_stats_type;
struct stats_type *const stats_type_table[] = {&nvidia_gpu_stats_type};
const size_t stats_type_nr = sizeof(stats_type_table) / sizeof(stats_type_table[0]);

static int g_init_calls, g_shutdown_calls, g_start_calls, g_stop_calls;
static int g_group_creates, g_group_destroys, g_fg_creates, g_fg_destroys;
static int g_warmups, g_fetches;
static int g_fg_next = 9;
static int g_watch_rejects;          /* next N watch calls fail after a partial watch */
static int g_watch_active[FG_SLOTS]; /* active watches per field group handle */
static int g_watch_peak;             /* most watches active at once */
static dcgmReturn_t g_init_rc = DCGM_ST_OK;
static dcgmReturn_t g_fetch_rc = DCGM_ST_OK;

static dcgmReturn_t fake_init(void)
{
  g_init_calls++;
  return g_init_rc;
}

static dcgmReturn_t fake_shutdown(void)
{
  g_shutdown_calls++;
  return DCGM_ST_OK;
}

static dcgmReturn_t fake_start_v2(dcgmStartEmbeddedV2Params_v1 *p)
{
  g_start_calls++;
  p->dcgmHandle = (dcgmHandle_t)0x1234;
  return DCGM_ST_OK;
}

static dcgmReturn_t fake_stop(dcgmHandle_t h)
{
  (void)h;
  g_stop_calls++;
  return DCGM_ST_OK;
}

static dcgmReturn_t fake_devices(dcgmHandle_t h, unsigned int ids[], int *count)
{
  (void)h;
  for (int i = 0; i < NGPU; i++)
    ids[i] = (unsigned int)i;
  *count = NGPU;
  return DCGM_ST_OK;
}

static dcgmReturn_t fake_group_create(dcgmHandle_t h, dcgmGroupType_t t, char *name,
                                      dcgmGpuGrp_t *g)
{
  (void)h;
  (void)t;
  (void)name;
  g_group_creates++;
  *g = (dcgmGpuGrp_t)7;
  return DCGM_ST_OK;
}

static dcgmReturn_t fake_group_destroy(dcgmHandle_t h, dcgmGpuGrp_t g)
{
  (void)h;
  (void)g;
  g_group_destroys++;
  return DCGM_ST_OK;
}

static dcgmReturn_t fake_group_add(dcgmHandle_t h, dcgmGpuGrp_t g, unsigned int id)
{
  (void)h;
  (void)g;
  (void)id;
  return DCGM_ST_OK;
}

static dcgmReturn_t fake_fg_create(dcgmHandle_t h, int n, unsigned short *ids, char *name,
                                   dcgmFieldGrp_t *fg)
{
  (void)h;
  (void)n;
  (void)ids;
  (void)name;
  g_fg_creates++;
  *fg = (dcgmFieldGrp_t)(uintptr_t)g_fg_next;
  g_fg_next = g_fg_next % (FG_SLOTS - 1) + 1;
  return DCGM_ST_OK;
}

static dcgmReturn_t fake_fg_destroy(dcgmHandle_t h, dcgmFieldGrp_t fg)
{
  (void)h;
  (void)fg;
  g_fg_destroys++;
  return DCGM_ST_OK;
}

static int active_watches(void)
{
  int total = 0;

  for (int i = 0; i < FG_SLOTS; i++)
    total += g_watch_active[i];
  return total;
}

/* Like DCGM 3.1 rejecting full-prof: a rejected call still leaves the non-PROF fields watched. */
static dcgmReturn_t fake_watch(dcgmHandle_t h, dcgmGpuGrp_t g, dcgmFieldGrp_t fg, long long f,
                               double age, int n)
{
  (void)h;
  (void)g;
  (void)f;
  (void)age;
  (void)n;
  g_watch_active[(uintptr_t)fg % FG_SLOTS]++;
  if (active_watches() > g_watch_peak)
    g_watch_peak = active_watches();
  if (g_watch_rejects > 0) {
    g_watch_rejects--;
    return DCGM_ST_NOT_SUPPORTED;
  }
  return DCGM_ST_OK;
}

static dcgmReturn_t fake_unwatch(dcgmHandle_t h, dcgmGpuGrp_t g, dcgmFieldGrp_t fg)
{
  int *active = &g_watch_active[(uintptr_t)fg % FG_SLOTS];

  (void)h;
  (void)g;
  if (*active > 0)
    (*active)--;
  return DCGM_ST_OK;
}

static dcgmReturn_t fake_update(dcgmHandle_t h, int wait)
{
  (void)h;
  (void)wait;
  g_warmups++;
  return DCGM_ST_OK;
}

/* GPU util 42 on every GPU, or g_fetch_rc. */
static dcgmReturn_t fake_latest(dcgmHandle_t h, dcgmGpuGrp_t g, dcgmFieldGrp_t fg,
                                dcgmFieldValueEnumeration_f cb, void *user)
{
  dcgmFieldValue_v1 v;

  (void)h;
  (void)g;
  (void)fg;
  g_fetches++;
  if (g_fetch_rc != DCGM_ST_OK)
    return g_fetch_rc;
  memset(&v, 0, sizeof(v));
  v.fieldId = DCGM_FI_DEV_GPU_UTIL;
  v.fieldType = DCGM_FT_INT64;
  v.status = DCGM_ST_OK;
  v.value.i64 = 42;
  for (unsigned int gpu = 0; gpu < NGPU; gpu++)
    cb(gpu, &v, 1, user);
  return DCGM_ST_OK;
}

static struct dcgm_gpu_dyn_test_hooks g_hooks = {
    .dcgmInit = fake_init,
    .dcgmShutdown = fake_shutdown,
    .dcgmStartEmbedded_v2 = fake_start_v2,
    .dcgmStopEmbedded = fake_stop,
    .dcgmGetAllSupportedDevices = fake_devices,
    .dcgmGroupCreate = fake_group_create,
    .dcgmGroupDestroy = fake_group_destroy,
    .dcgmGroupAddDevice = fake_group_add,
    .dcgmFieldGroupCreate = fake_fg_create,
    .dcgmFieldGroupDestroy = fake_fg_destroy,
    .dcgmWatchFields = fake_watch,
    .dcgmUnwatchFields = fake_unwatch,
    .dcgmUpdateAllFields = fake_update,
    .dcgmGetLatestValues = fake_latest,
};

static void tick(void)
{
  stats_type_mark_not_updated(&nvidia_gpu_stats_type);
  nvidia_gpu_stats_type.st_collect(&nvidia_gpu_stats_type);
}

/* Every key of every GPU row is `code` (STATS_SENTINEL_OK: gpu_util read 42). */
static void assert_rows(enum stats_sentinel code)
{
  int util = schema_ref(&nvidia_gpu_stats_type.st_schema, "gpu_util");

  for (int i = 0; i < NGPU; i++) {
    char dev[16];
    struct stats *s;

    snprintf(dev, sizeof(dev), "%d", i);
    s = get_current_stats(&nvidia_gpu_stats_type, dev);
    assert(s != NULL);
    if (code == STATS_SENTINEL_OK) {
      assert(s->s_val_state[util] == STATS_SENTINEL_OK && s->s_val[util] == 42);
      continue;
    }
    for (size_t k = 0; k < nvidia_gpu_stats_type.st_schema.sc_len; k++)
      assert(s->s_val_state[k] == code);
  }
}

/* Fresh engine state: the exit-time release stops the engine, counters and faults cleared. */
static void reset_world(void)
{
  nvidia_gpu_stats_type.st_end(&nvidia_gpu_stats_type);
  nvidia_gpu_runtime_release();
  assert(monitor_dcgm_session_test_refcount() == 0);
  g_init_calls = g_shutdown_calls = g_start_calls = g_stop_calls = 0;
  g_group_creates = g_group_destroys = g_fg_creates = g_fg_destroys = 0;
  g_warmups = g_fetches = 0;
  g_watch_rejects = g_watch_peak = 0;
  memset(g_watch_active, 0, sizeof(g_watch_active));
  g_init_rc = DCGM_ST_OK;
  g_fetch_rc = DCGM_ST_OK;
}

static void test_st_end_before_any_prepare_is_safe(void)
{
  nvidia_gpu_stats_type.st_end(&nvidia_gpu_stats_type);
  assert(g_stop_calls == 0 && g_shutdown_calls == 0);
  assert(monitor_dcgm_session_test_refcount() == 0);
}

/* Regression: a fetch failure stopped and shut down the embedded engine and the next sample
 * started a new one (with libdcgm's lshw/inventory probes and a warmup of up to 10 s). */
static void test_fetch_failure_keeps_session_refcount_one(void)
{
  reset_world();
  tick();
  assert_rows(STATS_SENTINEL_OK);
  assert(g_start_calls == 1 && g_warmups == 1);
  assert(monitor_dcgm_session_test_refcount() == 1);

  g_fetch_rc = DCGM_ST_GENERIC_ERROR;
  tick();
  assert_rows(STATS_SENTINEL_BACKEND_ERROR);
  assert(g_stop_calls == 0 && g_shutdown_calls == 0);
  assert(g_group_destroys == 1 && g_fg_destroys == 1); /* only the groups went */
  assert(monitor_dcgm_session_test_refcount() == 1);

  g_fetch_rc = DCGM_ST_OK;
  tick(); /* first backoff step is one sample: re-prepare now */
  assert_rows(STATS_SENTINEL_OK);
  assert(g_group_creates == 2 && g_fg_creates == 2);
  assert(g_start_calls == 1 && g_init_calls == 1);
  assert(monitor_dcgm_session_test_refcount() == 1);
  /* The warmup is not rerun after a group reset: same engine, same watch profile. */
  assert(g_warmups == 1);
}

/* A fetch that fails forever re-prepares 1, 2, 4, 8, 16, then every 20 samples on one engine;
 * skipped samples carry BACKOFF on every GPU row, attempts BACKEND_ERROR; success resets. */
static void test_fetch_failure_backoff_sentinel_rows(void)
{
  static const int attempts[] = {0, 1, 3, 7, 15, 31, 51, 71};
  size_t next = 0;

  reset_world();
  g_fetch_rc = DCGM_ST_GENERIC_ERROR;
  for (int sample = 0; sample <= attempts[sizeof(attempts) / sizeof(attempts[0]) - 1]; sample++) {
    int fetches = g_fetches;

    tick();
    if (sample == attempts[next]) {
      assert(g_fetches == fetches + 1);
      assert_rows(STATS_SENTINEL_BACKEND_ERROR);
      next++;
    } else {
      assert(g_fetches == fetches);
      assert_rows(STATS_SENTINEL_BACKOFF);
    }
  }
  assert(next == sizeof(attempts) / sizeof(attempts[0]));
  assert(g_start_calls == 1 && g_stop_calls == 0 && g_shutdown_calls == 0);
  assert(monitor_dcgm_session_test_refcount() == 1);
  assert(g_warmups == 1);

  /* The next attempt (20 samples on) succeeds and clears the backoff. */
  g_fetch_rc = DCGM_ST_OK;
  for (int i = 0; i < 20; i++)
    tick();
  assert_rows(STATS_SENTINEL_OK);
  g_fetch_rc = DCGM_ST_GENERIC_ERROR;
  tick();
  assert_rows(STATS_SENTINEL_BACKEND_ERROR);
  g_fetch_rc = DCGM_ST_OK;
  tick(); /* one-sample step again, not 20 */
  assert_rows(STATS_SENTINEL_OK);
}

/* An attach failure leaves no engine behind and backs off like every other stage. */
static void test_attach_failure_releases_and_backs_off(void)
{
  reset_world();
  tick();
  assert_rows(STATS_SENTINEL_OK);
  reset_world();
  g_init_rc = DCGM_ST_INIT_ERROR;
  tick(); /* sample 0: attempt */
  assert(g_init_calls == 1 && g_start_calls == 0);
  assert(monitor_dcgm_session_test_refcount() == 0);
  /* Rows from before keep a code although the GPUs are forgotten. */
  assert_rows(STATS_SENTINEL_BACKEND_ERROR);
  tick(); /* sample 1: attempt */
  assert(g_init_calls == 2);
  tick(); /* sample 2: backoff */
  assert(g_init_calls == 2);
  assert_rows(STATS_SENTINEL_BACKOFF);
  g_init_rc = DCGM_ST_OK;
  tick(); /* sample 3: attempt succeeds */
  assert(g_start_calls == 1 && monitor_dcgm_session_test_refcount() == 1);
  assert_rows(STATS_SENTINEL_OK);
}

/* Regression: st_end stopped and shut down the embedded engine on every SIGHUP and the next begin
 * started a new one; libdcgm keeps ~200 KiB per stop/start (A100, DCGM 3.1: 16 reloads, RssAnon
 * slope 3.06 MiB/h). st_end now drops only the groups and clears the backoff, so the reloaded type
 * prepares on its first sample on the same engine without a new warmup. */
static void test_st_end_keeps_engine_and_resets_backoff(void)
{
  reset_world();
  g_fetch_rc = DCGM_ST_GENERIC_ERROR;
  for (int i = 0; i < 4; i++) /* attempts at 0, 1, 3: the next wait is 4 samples */
    tick();
  assert(g_fetches == 3);
  g_fetch_rc = DCGM_ST_OK;
  for (int reload = 0; reload < 5; reload++) {
    nvidia_gpu_stats_type.st_end(&nvidia_gpu_stats_type);
    assert(g_stop_calls == 0 && g_shutdown_calls == 0);
    assert(monitor_dcgm_session_test_refcount() == 1);
    assert(active_watches() == 0);
    tick();
    assert_rows(STATS_SENTINEL_OK);
    assert(g_fetches == 4 + reload && active_watches() == 1);
  }
  assert(g_start_calls == 1 && g_init_calls == 1 && g_warmups == 1);

  nvidia_gpu_runtime_release(); /* process exit */
  assert(g_stop_calls == 1 && g_shutdown_calls == 1);
  assert(monitor_dcgm_session_test_refcount() == 0);
}

/* A reload that disables nvidia_gpu runs st_end then st_disable: the kept engine stops. */
static void test_st_disable_stops_kept_engine(void)
{
  reset_world();
  tick();
  nvidia_gpu_stats_type.st_end(&nvidia_gpu_stats_type);
  assert(g_stop_calls == 0 && monitor_dcgm_session_test_refcount() == 1);
  nvidia_gpu_stats_type.st_disable(&nvidia_gpu_stats_type);
  assert(g_stop_calls == 1 && g_shutdown_calls == 1);
  assert(monitor_dcgm_session_test_refcount() == 0);
  nvidia_gpu_stats_type.st_disable(&nvidia_gpu_stats_type); /* nothing held: no-op */
  assert(g_stop_calls == 1);
}

/* Regression: reset_groups and the rejected-profile fallback destroyed the field group without
 * dcgmUnwatchFields, so every fault recovery left watches in the kept engine's cache manager
 * (RssAnon grew ~130 KiB per recovery on an A100 under DCGM 3.1). */
static void test_fault_cycles_unwatch_before_destroy(void)
{
  reset_world();
  for (int cycle = 0; cycle < 8; cycle++) {
    g_watch_rejects = 1; /* the first profile tried is rejected, the next one is accepted */
    tick();
    assert_rows(STATS_SENTINEL_OK);
    assert(active_watches() == 1);
    g_fetch_rc = DCGM_ST_GENERIC_ERROR;
    tick(); /* fetch fails: groups reset, engine kept */
    assert_rows(STATS_SENTINEL_BACKEND_ERROR);
    assert(active_watches() == 0);
    g_fetch_rc = DCGM_ST_OK;
  }
  tick();
  assert(active_watches() == 1);
  nvidia_gpu_stats_type.st_end(&nvidia_gpu_stats_type);
  assert(active_watches() == 0);
  assert(g_watch_peak == 1); /* a rejected partial watch is gone before the next profile */
  assert(g_start_calls == 1 && g_stop_calls == 0);
}

int main(void)
{
  dcgm_gpu_dyn_test_set_hooks(&g_hooks);
  monitor_dcgm_session_test_reset();
  assert(stats_type_init(&nvidia_gpu_stats_type) == 0);
  collect_tier_apply_to_type(&nvidia_gpu_stats_type);
  nvidia_gpu_stats_type.st_enabled = 1;

  test_st_end_before_any_prepare_is_safe();
  test_fetch_failure_keeps_session_refcount_one();
  test_fetch_failure_backoff_sentinel_rows();
  test_attach_failure_releases_and_backs_off();
  test_st_end_keeps_engine_and_resets_backoff();
  test_st_disable_stops_kept_engine();
  test_fault_cycles_unwatch_before_destroy();

  nvidia_gpu_stats_type.st_end(&nvidia_gpu_stats_type);
  nvidia_gpu_runtime_release();
  stats_type_destroy(&nvidia_gpu_stats_type);
  dcgm_gpu_dyn_test_set_hooks(NULL);
  printf("test_nvidia_gpu_dcgm_reset passed\n");
  return 0;
}
