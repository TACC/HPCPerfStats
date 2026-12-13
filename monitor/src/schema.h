/* Schema dictionary: parse metric keys/options and resolve indices by name. */
#ifndef _SCHEMA_H_
#define _SCHEMA_H_
#include <stddef.h>
#include "dict.h"

#define SE_EVENT 1
#define SE_CONTROL 2

/* Collection/emission tier for a schema key (two-tier sampling).
 * FAST keys are collected and emitted on every (fast) sample; SLOW keys are
 * only collected/emitted on the slower full sample. Default is FAST so the
 * schema behaves exactly as before unless a tier is assigned. */
enum collect_tier {
  COLLECT_TIER_FAST = 0,
  COLLECT_TIER_SLOW = 1,
};

struct schema_entry {
  char *se_unit;
  unsigned int se_index;
  unsigned int se_type;
  unsigned int se_width;
  unsigned int se_collect_tier;
  /* Self-rotation group count of the key's perf group (schema option G=<n>, printed when > 1);
   * set at runtime by schema_set_rotation_groups, never by KEYS. */
  unsigned int se_rotated_g;
  char se_key[];
};

struct schema {
  size_t sc_len;
  struct schema_entry **sc_ent;
  struct dict sc_dict;
};

static inline struct schema_entry *key_to_schema_entry(const char *key)
{
  /* Cannot use sizeof(*se): flexible se_key offset varies by alignment (e.g. gcc 3.4.6).
   * offsetof, not NULL-pointer subtraction (undefined behavior). */
  return (struct schema_entry *)(key - offsetof(struct schema_entry, se_key));
}

struct schema_entry *parse_schema_entry(char *str);

int schema_init(struct schema *sc, const char *def);
void schema_destroy(struct schema *sc);

/* Sets schema option G=<g> on @p key (0 or 1 clears it: the key is not rotated).
 * @return 0, or -1 when @p sc or @p key is NULL or the schema has no such key. */
int schema_set_rotation_groups(struct schema *sc, const char *key, unsigned int g);

static inline int schema_ref(struct schema *sc, const char *key)
{
  char *sk;

  if (sc == NULL || key == NULL)
    return -1;

  sk = dict_ref(&sc->sc_dict, key);
  if (sk == NULL)
    return -1;

  return (int)key_to_schema_entry(sk)->se_index;
}

#endif
