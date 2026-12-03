/*
 * Free counter for test_ring_buffer (linked with -Wl,--wrap=free): counts frees of watched
 * pointers so a test can prove that a replaced ring payload was released.
 */
#include <stddef.h>

void __real_free(void *p);
void __wrap_free(void *p);
void test_free_watch(const void *a, const void *b);
unsigned test_free_watched_count(void);

static const void *g_watched[2];
static unsigned g_watched_frees;

void __wrap_free(void *p)
{
  if (p != NULL && (p == g_watched[0] || p == g_watched[1]))
    g_watched_frees++;
  __real_free(p);
}

/* Count frees of a and b (either may be NULL) from now on. */
void test_free_watch(const void *a, const void *b)
{
  g_watched[0] = a;
  g_watched[1] = b;
  g_watched_frees = 0;
}

unsigned test_free_watched_count(void)
{
  return g_watched_frees;
}
