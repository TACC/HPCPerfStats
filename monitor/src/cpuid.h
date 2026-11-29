#ifndef _CPUID_H_
#define _CPUID_H_

typedef enum {
  /* First, so a zero-initialised processor_t is unknown: before signature(), or no match. */
  PROCESSOR_UNKNOWN,
  AMD_ROME,  /* EPYC Zen2 Fam17h Models 30h-3Fh */
  AMD_MILAN, /* EPYC Zen3 Fam19h Models 00h-0Fh */
  AMD_GENOA, /* EPYC Zen4 Genoa/Bergamo/Siena */
  AMD_TURIN, /* EPYC Zen5 Fam1Ah Models 00h-1Fh */
  NEHALEM,
  WESTMERE,
  SKYLAKE,      /* client 06_4e / 06_5e */
  SKYLAKE_X,    /* server 06_55 stepping < 5 */
  CASCADE_LAKE, /* server 06_55 stepping >= 5 (also Cooper Lake) */
  ICELAKE_SERVER,
  SAPPHIRE_RAPIDS,
  EMERALD_RAPIDS,
  GRANITE_RAPIDS,
  SIERRA_FOREST
} processor_t;

processor_t signature(int *n_pmcs);

#endif
