#include <assert.h>
#include <stdio.h>
#include "intel_cpuid_match.h"
#include "amd_cpuid_match.h"
#include "amd_processor.h"
#include "intel_processor.h"

static int is_intel_class(processor_t p)
{
  return intel_processor_is_skx_server(p) || intel_processor_is_icx(p) ||
         intel_processor_is_spr(p) || intel_processor_is_emr(p) || intel_processor_is_gnr(p) ||
         intel_processor_is_srf(p);
}

static void test_intel_signatures(void)
{
  /* SKX vs CLX: model 0x55 splits by stepping. */
  assert(intel_cpuid_sig_to_processor("GenuineIntel", "06_55", 0) == SKYLAKE_X);
  assert(intel_cpuid_sig_to_processor("GenuineIntel", "06_55", 4) == SKYLAKE_X);
  assert(intel_cpuid_sig_to_processor("GenuineIntel", "06_55", 5) == CASCADE_LAKE);
  assert(intel_cpuid_sig_to_processor("GenuineIntel", "06_55", 7) == CASCADE_LAKE);

  assert(intel_cpuid_sig_to_processor("GenuineIntel", "06_4e", 0) == SKYLAKE);
  assert(intel_cpuid_sig_to_processor("GenuineIntel", "06_6a", 0) == ICELAKE_SERVER);
  assert(intel_cpuid_sig_to_processor("GenuineIntel", "06_6c", 0) == ICELAKE_SERVER);
  assert(intel_cpuid_sig_to_processor("GenuineIntel", "06_8f", 0) == SAPPHIRE_RAPIDS);
  assert(intel_cpuid_sig_to_processor("GenuineIntel", "06_cf", 0) == EMERALD_RAPIDS);
  assert(intel_cpuid_sig_to_processor("GenuineIntel", "06_ad", 0) == GRANITE_RAPIDS);
  assert(intel_cpuid_sig_to_processor("GenuineIntel", "06_af", 0) == SIERRA_FOREST);
}

static void test_retired_generations_unknown(void)
{
  assert(intel_cpuid_sig_to_processor("GenuineIntel", "06_2a", 0) == PROCESSOR_UNKNOWN);
  assert(intel_cpuid_sig_to_processor("GenuineIntel", "06_3a", 0) == PROCESSOR_UNKNOWN);
  assert(intel_cpuid_sig_to_processor("GenuineIntel", "06_3c", 0) == PROCESSOR_UNKNOWN);
  assert(intel_cpuid_sig_to_processor("GenuineIntel", "06_3d", 0) == PROCESSOR_UNKNOWN);
}

static void test_unknown(void)
{
  assert(intel_cpuid_sig_to_processor("AuthenticAMD", "06_55", 5) == PROCESSOR_UNKNOWN);
  assert(intel_cpuid_sig_to_processor("GenuineIntel", "06_99", 0) == PROCESSOR_UNKNOWN);
  assert(intel_cpuid_sig_to_processor(NULL, "06_55", 5) == PROCESSOR_UNKNOWN);
  assert(amd_cpuid_sig_to_processor("GenuineIntel", "8f_31") == PROCESSOR_UNKNOWN);
}

/* The default (zero-initialised, before signature() runs) class is unknown: neither AMD nor
 * any Intel class. Every real class keeps its vendor. */
static void test_unknown_default_has_no_vendor(void)
{
  static processor_t zero_init;
  static const struct {
    processor_t p;
    int amd;
  } classes[] = {
      {AMD_ROME, 1},       {AMD_MILAN, 1},      {AMD_GENOA, 1},       {AMD_TURIN, 1},
      {NEHALEM, 0},        {WESTMERE, 0},       {SKYLAKE, 0},         {SKYLAKE_X, 0},
      {CASCADE_LAKE, 0},   {ICELAKE_SERVER, 0}, {SAPPHIRE_RAPIDS, 0}, {EMERALD_RAPIDS, 0},
      {GRANITE_RAPIDS, 0}, {SIERRA_FOREST, 0},
  };
  size_t k;

  assert(zero_init == PROCESSOR_UNKNOWN);
  assert(!amd_processor_is_epyc(PROCESSOR_UNKNOWN) && !is_intel_class(PROCESSOR_UNKNOWN));
  for (k = 0; k < sizeof(classes) / sizeof(classes[0]); k++) {
    assert(classes[k].p != PROCESSOR_UNKNOWN);
    assert(amd_processor_is_epyc(classes[k].p) == classes[k].amd);
    if (classes[k].amd)
      assert(!is_intel_class(classes[k].p));
  }
}

int main(void)
{
  test_intel_signatures();
  test_retired_generations_unknown();
  test_unknown();
  test_unknown_default_has_no_vendor();
  return 0;
}
