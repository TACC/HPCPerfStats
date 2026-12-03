/* lustre_obd_to_mnt: the /proc/fs/lustre/lov directory scan maps `<fs>-clilov-<16 hex>` to the
 * `<fs>-clilov` mount prefix keyed by the hex super block. Includes lustre_obd_to_mnt.c to drive
 * the static directory loader over a TMPDIR fixture instead of /proc, and swaps its clock hook
 * to step the miss-path rebuild interval. */
#include <assert.h>
#include <malloc.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

#include "test_rm_tree.h"

#include "lustre_obd_to_mnt.c"

#define SB_HEX "ffff8803ab12cd00"

#define LATE_SB_HEX "ffff9900aa11bb22"
#define MISSING_OBD "gone-OST0001-osc-ffff000011112222"

static char g_root[] = "/tmp/hps_lustre_lovXXXXXX";
static char g_lov[sizeof(g_root) + 8];
static uint64_t g_fake_us;

static uint64_t fake_clock_us(void)
{
  return g_fake_us;
}

static void load_lov_dir(const char *name)
{
  char path[256];
  DIR *d;

  snprintf(path, sizeof(path), "%s/%s", g_root, name);
  assert(mkdir(path, 0700) == 0);
  d = opendir(g_root);
  assert(d != NULL);
  lustre_sb_dict_load_lov_dir(d);
  closedir(d);
  assert(rmdir(path) == 0);
}

/* A name that is only the 16-char super block has no `<fs>-clilov-` prefix: rejected, and the
 * loader never writes before its copy buffer. */
static void test_bare_super_block_name_rejected(void)
{
  size_t before = sb_dict.d_count;

  load_lov_dir(SB_HEX);
  assert(sb_dict.d_count == before);
  assert(dict_ref(&sb_dict, SB_HEX) == NULL);
  assert(lustre_obd_to_mnt(SB_HEX) == NULL);
}

static void test_real_lov_name_maps_to_mount(void)
{
  const char *mnt;

  load_lov_dir("scratch-clilov-ffff88207f3c5800");
  mnt = lustre_obd_to_mnt("scratch-OST0004-osc-ffff88207f3c5800");
  assert(mnt != NULL && strcmp(mnt, "scratch-clilov") == 0);
  mnt = lustre_obd_to_mnt("scratch-MDT0000-mdc-ffff88207f3c5800");
  assert(mnt != NULL && strcmp(mnt, "scratch-clilov") == 0);
}

static void test_short_names_rejected(void)
{
  size_t before = sb_dict.d_count;

  load_lov_dir("clilov-ffff");
  assert(sb_dict.d_count == before);
  assert(lustre_obd_to_mnt("osc-ffff") == NULL);
  assert(lustre_obd_to_mnt("") == NULL);
  assert(lustre_obd_to_mnt(NULL) == NULL);
}

/* Lustre without a lov dir: a miss rebuilds at most once per interval, the missing dir is not
 * latched as failed, and a lov entry that appears later is read on the next allowed rebuild. */
static void test_miss_rebuild_rate_limited_and_lov_read_later(void)
{
  const char *obd = "late-OST0000-osc-" LATE_SB_HEX;
  char entry[sizeof(g_lov) + 64];
  const char *mnt;

  lustre_sb_clock_us = fake_clock_us;
  lustre_lov_dir_path = g_lov;
  g_fake_us = 1000ULL * 1000000ULL;
  lustre_sb_last_build_us = g_fake_us - LUSTRE_SB_REBUILD_MIN_US;

  assert(lustre_obd_to_mnt(obd) == NULL);
  assert(lustre_sb_last_build_us == g_fake_us);

  assert(mkdir(g_lov, 0700) == 0);
  snprintf(entry, sizeof(entry), "%s/late-clilov-%s", g_lov, LATE_SB_HEX);
  assert(mkdir(entry, 0700) == 0);

  g_fake_us += LUSTRE_SB_REBUILD_MIN_US - 1;
  assert(lustre_obd_to_mnt(obd) == NULL);
  assert(lustre_sb_last_build_us == g_fake_us - (LUSTRE_SB_REBUILD_MIN_US - 1));

  g_fake_us += 1;
  mnt = lustre_obd_to_mnt(obd);
  assert(mnt != NULL && strcmp(mnt, "late-clilov") == 0);
  assert(lustre_sb_last_build_us == g_fake_us);
}

static size_t live_heap_bytes(void)
{
#if defined(__GLIBC__) && (__GLIBC__ > 2 || (__GLIBC__ == 2 && __GLIBC_MINOR__ >= 33))
  return mallinfo2().uordblks;
#else
  return 0;
#endif
}

/* Every allowed rebuild replaces the dict, so 200 rebuilds keep live heap flat; a leaked table
 * alone is 256 bytes per rebuild. The slack covers chunks parked in the malloc thread cache,
 * which mallinfo2 counts as in use. Valgrind's definite-leak gate covers libcs without
 * mallinfo2. Needs the lov fixture from the test above. */
static void test_repeated_miss_rebuilds_do_not_grow_heap(void)
{
  size_t before;
  int i;

  for (i = 0; i < 4; i++) {
    g_fake_us += LUSTRE_SB_REBUILD_MIN_US;
    assert(lustre_obd_to_mnt(MISSING_OBD) == NULL);
  }
  before = live_heap_bytes();
  for (i = 0; i < 200; i++) {
    g_fake_us += LUSTRE_SB_REBUILD_MIN_US;
    assert(lustre_obd_to_mnt(MISSING_OBD) == NULL);
    assert(lustre_sb_last_build_us == g_fake_us);
  }
  assert(live_heap_bytes() < before + 4096);
  assert(sb_dict.d_count == 1);
}

int main(void)
{
  assert(mkdtemp(g_root) != NULL);
  snprintf(g_lov, sizeof(g_lov), "%s/lov", g_root);
  test_bare_super_block_name_rejected();
  test_real_lov_name_maps_to_mount();
  test_short_names_rejected();
  test_miss_rebuild_rate_limited_and_lov_read_later();
  test_repeated_miss_rebuilds_do_not_grow_heap();
  dict_destroy(&sb_dict, free);
  assert(test_rm_tree(g_root) == 0);
  printf("test_lustre_obd_to_mnt passed\n");
  return 0;
}
