/*
 * stats_buffer_debug_shm.c unit tests (DEBUG builds; no-op stub path when !DEBUG).
 */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "collect_tier.h"
#include "stats_buffer.h"
#include "stats_buffer_debug_shm.h"
#include "test_stats_buffer_collect_stubs.h"

char jobid[80] = "job42";
double send_freq = 1.0;
double rmq_confirm_timeout = 60;
int nr_cpus = 1;
int n_pmcs = 0;
processor_t processor = PROCESSOR_UNKNOWN;

int stats_buffer_test_send_hook(struct stats_buffer *sf)
{
  (void)sf;
  return 0;
}

#ifdef DEBUG

static char g_shm_base[256];

static int setup_shm_dir(void)
{
  /* HPCPERFSTATS_DEBUG_SHM_DIR must be under /dev/shm/ (env allowlist). */
  const char *tmpdir = getenv("TMPDIR");

  if (tmpdir == NULL || strncmp(tmpdir, "/dev/shm/", 9) != 0)
    tmpdir = "/dev/shm";
  snprintf(g_shm_base, sizeof(g_shm_base), "%s/hpcperfstats_debug_XXXXXX", tmpdir);
  if (mkdtemp(g_shm_base) == NULL)
    return -1;
  if (setenv("HPCPERFSTATS_DEBUG_SHM_DIR", g_shm_base, 1) != 0)
    return -1;
  stats_buffer_debug_shm_init();
  return 0;
}

static int path_exists(const char *path)
{
  struct stat st;

  return stat(path, &st) == 0;
}

static int read_file_text(const char *path, char *buf, size_t cap)
{
  FILE *f;
  size_t n;

  f = fopen(path, "r");
  if (f == NULL)
    return -1;
  n = fread(buf, 1, cap - 1, f);
  buf[n] = '\0';
  fclose(f);
  return (int)n;
}

static void build_collect_payload(struct stats_buffer *sf, enum collect_phase phase)
{
  collect_tier_set_enabled(1);
  collect_tier_set_phase(phase);
  memset(sf, 0, sizeof(*sf));
  assert(stats_buffer_open(sf, "127.0.0.1", "5672", "q", "u", "p") == 0);
  free(sf->sf_data);
  sf->sf_data = strdup("");
  assert(sf->sf_data != NULL);
  sf->sf_data_cap = 1;
  sf->sf_data_len = 0;
  assert(stats_buffer_collect(sf) == 0);
}

static void test_fast_writes_fast_only(void)
{
  struct stats_buffer_collect_fixture fx;
  struct stats_buffer sf;
  char fast_path[512];
  char full_path[512];
  char buf[1024];
  const unsigned long long vals[2] = {11, 22};

  assert(stats_buffer_collect_fixture_init(&fx, "a,E b,E,R=S", vals, 2) == 0);
  build_collect_payload(&sf, COLLECT_FAST_ONLY);
  assert(stats_buffer_payload_row_tier(&sf) == STATS_ROW_FAST);
  stats_buffer_debug_shm_write_sample(&sf, STATS_ROW_FAST);

  snprintf(fast_path, sizeof(fast_path), "%s/fast", g_shm_base);
  snprintf(full_path, sizeof(full_path), "%s/full", g_shm_base);
  assert(path_exists(fast_path));
  assert(!path_exists(full_path));
  assert(read_file_text(fast_path, buf, sizeof(buf)) > 0);
  assert(strstr(buf, "@fast") != NULL);
  assert(strstr(buf, "job42") != NULL);

  stats_buffer_close(&sf);
  stats_buffer_collect_fixture_teardown(&fx);
}

static void test_full_writes_full_only(void)
{
  struct stats_buffer_collect_fixture fx;
  struct stats_buffer sf;
  char full_path[512];
  char buf[1024];
  const unsigned long long vals[2] = {11, 22};

  assert(stats_buffer_collect_fixture_init(&fx, "a,E b,E,R=S", vals, 2) == 0);
  build_collect_payload(&sf, COLLECT_FULL);
  assert(stats_buffer_payload_row_tier(&sf) == STATS_ROW_FULL);
  stats_buffer_debug_shm_write_sample(&sf, STATS_ROW_FULL);

  snprintf(full_path, sizeof(full_path), "%s/full", g_shm_base);
  assert(path_exists(full_path));
  assert(read_file_text(full_path, buf, sizeof(buf)) > 0);
  assert(strstr(buf, "@full") != NULL);

  stats_buffer_close(&sf);
  stats_buffer_collect_fixture_teardown(&fx);
}

static void test_legacy_writes_full(void)
{
  struct stats_buffer_collect_fixture fx;
  struct stats_buffer sf;
  char full_path[512];
  char buf[1024];
  const unsigned long long vals[2] = {11, 22};

  assert(stats_buffer_collect_fixture_init(&fx, "a,E b,E,R=S", vals, 2) == 0);
  collect_tier_set_enabled(0);
  collect_tier_set_phase(COLLECT_FAST_ONLY);
  memset(&sf, 0, sizeof(sf));
  assert(stats_buffer_open(&sf, "127.0.0.1", "5672", "q", "u", "p") == 0);
  free(sf.sf_data);
  sf.sf_data = strdup("");
  assert(sf.sf_data != NULL);
  sf.sf_data_cap = 1;
  sf.sf_data_len = 0;
  assert(stats_buffer_collect(&sf) == 0);
  assert(stats_buffer_payload_row_tier(&sf) == STATS_ROW_LEGACY);
  stats_buffer_debug_shm_write_sample(&sf, STATS_ROW_LEGACY);

  snprintf(full_path, sizeof(full_path), "%s/full", g_shm_base);
  assert(path_exists(full_path));
  assert(read_file_text(full_path, buf, sizeof(buf)) > 0);
  assert(strstr(buf, "@fast") == NULL);
  assert(strstr(buf, "@full") == NULL);
  assert(strstr(buf, "host_tt dev0") != NULL);

  stats_buffer_close(&sf);
  stats_buffer_collect_fixture_teardown(&fx);
}

static void test_second_write_overwrites(void)
{
  struct stats_buffer sf;
  char fast_path[512];
  char buf[1024];

  memset(&sf, 0, sizeof(sf));
  sf.sf_data = strdup("first-payload\n");
  assert(sf.sf_data != NULL);
  sf.sf_data_len = strlen(sf.sf_data);
  sf.sf_data_cap = sf.sf_data_len + 1;
  stats_buffer_debug_shm_write_sample(&sf, STATS_ROW_FAST);

  free(sf.sf_data);
  sf.sf_data = strdup("second-payload\n");
  assert(sf.sf_data != NULL);
  sf.sf_data_len = strlen(sf.sf_data);
  sf.sf_data_cap = sf.sf_data_len + 1;
  stats_buffer_debug_shm_write_sample(&sf, STATS_ROW_FAST);

  snprintf(fast_path, sizeof(fast_path), "%s/fast", g_shm_base);
  assert(read_file_text(fast_path, buf, sizeof(buf)) > 0);
  assert(strcmp(buf, "second-payload\n") == 0);

  free(sf.sf_data);
}

/* Regression: after an RPM restart the new schema sat next to the old daemon's fast/full
 * until the first tick, and verify validated an old-build fast against the new schema. */
static void test_init_removes_stale_payloads(void)
{
  static const char *const stale[] = {"fast", "full", "fast.burst", "full.burst"};
  static const char *const kept[] = {"schema", "sentinels", "sentinel_sites"};
  char path[512];
  char buf[64];
  size_t i;

  for (i = 0; i < sizeof(stale) / sizeof(stale[0]); i++) {
    snprintf(path, sizeof(path), "%s/%s", g_shm_base, stale[i]);
    stats_buffer_debug_shm_write_file(stale[i], "old\n", 4);
    assert(path_exists(path));
  }
  for (i = 0; i < sizeof(kept) / sizeof(kept[0]); i++)
    stats_buffer_debug_shm_write_file(kept[i], "keep\n", 5);

  stats_buffer_debug_shm_init();
  stats_buffer_debug_shm_init(); /* already absent: ENOENT stays silent */

  for (i = 0; i < sizeof(stale) / sizeof(stale[0]); i++) {
    snprintf(path, sizeof(path), "%s/%s", g_shm_base, stale[i]);
    assert(!path_exists(path));
  }
  for (i = 0; i < sizeof(kept) / sizeof(kept[0]); i++) {
    snprintf(path, sizeof(path), "%s/%s", g_shm_base, kept[i]);
    assert(read_file_text(path, buf, sizeof(buf)) == 5);
    assert(strcmp(buf, "keep\n") == 0);
    if (strcmp(kept[i], "schema") != 0)
      unlink(path);
  }
}

/* Regression: if the mirror dir is removed mid-run, recreate on next write. */
static void test_recreate_dir_after_rm(void)
{
  struct stats_buffer sf;
  char fast_path[512];
  char schema_path[512];
  char full_path[512];
  char buf[256];
  struct stat st;

  snprintf(fast_path, sizeof(fast_path), "%s/fast", g_shm_base);
  snprintf(schema_path, sizeof(schema_path), "%s/schema", g_shm_base);
  snprintf(full_path, sizeof(full_path), "%s/full", g_shm_base);
  unlink(fast_path);
  unlink(schema_path);
  unlink(full_path);
  assert(rmdir(g_shm_base) == 0);
  assert(stat(g_shm_base, &st) != 0);

  memset(&sf, 0, sizeof(sf));
  sf.sf_data = strdup("after-rmdir-payload\n");
  assert(sf.sf_data != NULL);
  sf.sf_data_len = strlen(sf.sf_data);
  sf.sf_data_cap = sf.sf_data_len + 1;
  stats_buffer_debug_shm_write_sample(&sf, STATS_ROW_FAST);

  assert(stat(g_shm_base, &st) == 0);
  assert(S_ISDIR(st.st_mode));
  assert(path_exists(fast_path));
  assert(read_file_text(fast_path, buf, sizeof(buf)) > 0);
  assert(strcmp(buf, "after-rmdir-payload\n") == 0);

  free(sf.sf_data);
}

#endif /* DEBUG */

static void test_daemon_write_hdr_gate(void)
{
  assert(stats_buffer_debug_shm_sample_wanted(0, 1) == 1);
  assert(stats_buffer_debug_shm_sample_wanted(1, 1) == 0);
  assert(stats_buffer_debug_shm_sample_wanted(0, 0) == 0);
  assert(stats_buffer_debug_shm_sample_wanted(1, 0) == 0);
  assert(stats_buffer_debug_shm_schema_wanted(1, 1) == 1);
  assert(stats_buffer_debug_shm_schema_wanted(0, 1) == 0);
}

#ifdef DEBUG

static void test_schema_writes_schema_file(void)
{
  struct stats_buffer sf;
  char schema_path[512];
  char buf[256];

  memset(&sf, 0, sizeof(sf));
  sf.sf_data = strdup("$hpcperfstats 3.0\n");
  assert(sf.sf_data != NULL);
  sf.sf_data_len = strlen(sf.sf_data);
  sf.sf_data_cap = sf.sf_data_len + 1;
  stats_buffer_debug_shm_write_payload(&sf, STATS_BUFFER_DEBUG_SHM_PAYLOAD_SCHEMA);

  snprintf(schema_path, sizeof(schema_path), "%s/schema", g_shm_base);
  assert(path_exists(schema_path));
  assert(read_file_text(schema_path, buf, sizeof(buf)) > 0);
  assert(strncmp(buf, "$hpcperfstats", 13) == 0);
  free(sf.sf_data);
}

/* Shared-node: one tick's N jid + node-wide payloads land in full.burst. */
static void test_burst_concatenates_parts(void)
{
  struct stats_buffer a, b, c;
  char burst_path[512];
  char buf[1024];

  memset(&a, 0, sizeof(a));
  memset(&b, 0, sizeof(b));
  memset(&c, 0, sizeof(c));
  a.sf_data = strdup("1.0 111 host\nrow_a\n");
  b.sf_data = strdup("1.0 222 host\nrow_b\n");
  c.sf_data = strdup("1.0 - host\nrow_host\n");
  assert(a.sf_data && b.sf_data && c.sf_data);
  a.sf_data_len = strlen(a.sf_data);
  b.sf_data_len = strlen(b.sf_data);
  c.sf_data_len = strlen(c.sf_data);

  stats_buffer_debug_shm_burst_begin();
  stats_buffer_debug_shm_burst_append(&a);
  stats_buffer_debug_shm_burst_append(&b);
  stats_buffer_debug_shm_burst_append(&c);
  stats_buffer_debug_shm_burst_commit(STATS_ROW_FULL);

  snprintf(burst_path, sizeof(burst_path), "%s/full.burst", g_shm_base);
  assert(path_exists(burst_path));
  assert(read_file_text(burst_path, buf, sizeof(buf)) > 0);
  assert(strstr(buf, "1.0 111 host") != NULL);
  assert(strstr(buf, "1.0 222 host") != NULL);
  assert(strstr(buf, "1.0 - host") != NULL);
  assert(strstr(buf, "#---burst-part---") != NULL);
  assert(strstr(buf, "row_host") != NULL);

  free(a.sf_data);
  free(b.sf_data);
  free(c.sf_data);
}

#endif /* DEBUG */

int main(void)
{
#ifndef DEBUG
  test_daemon_write_hdr_gate();
  printf("test_stats_buffer_debug_shm: skipped (not a DEBUG build)\n");
  return 0;
#else
  test_daemon_write_hdr_gate();
  assert(setup_shm_dir() == 0);
  test_init_removes_stale_payloads();
  test_schema_writes_schema_file();
  test_second_write_overwrites();
  test_recreate_dir_after_rm();
  test_fast_writes_fast_only();
  test_full_writes_full_only();
  test_legacy_writes_full();
  test_burst_concatenates_parts();
  printf("test_stats_buffer_debug_shm passed\n");
  return 0;
#endif
}
