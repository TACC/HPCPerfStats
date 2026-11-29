/* lustre_obd_to_mnt: the /proc/fs/lustre/lov directory scan maps `<fs>-clilov-<16 hex>` to the
 * `<fs>-clilov` mount prefix keyed by the hex super block. Includes lustre_obd_to_mnt.c to drive
 * the static directory loader over a TMPDIR fixture instead of /proc. */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

#include "test_rm_tree.h"

#include "lustre_obd_to_mnt.c"

#define SB_HEX "ffff8803ab12cd00"

static char g_root[] = "/tmp/hps_lustre_lovXXXXXX";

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

int main(void)
{
  assert(mkdtemp(g_root) != NULL);
  test_bare_super_block_name_rejected();
  test_real_lov_name_maps_to_mount();
  test_short_names_rejected();
  assert(test_rm_tree(g_root) == 0);
  printf("test_lustre_obd_to_mnt passed\n");
  return 0;
}
