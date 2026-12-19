/* Allowlisted GPU/CPU peak identity tables and nvidia-smi CSV parsers (no live GPU). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "roofline_hw_peak_identity.h"

static void trim_inplace(char *s)
{
  char *end;
  char *start = s;

  while (*start == ' ' || *start == '\t')
    start++;
  if (start != s)
    memmove(s, start, strlen(start) + 1);
  end = s + strlen(s);
  while (end > s && (end[-1] == ' ' || end[-1] == '\t' || end[-1] == '\n' || end[-1] == '\r'))
    end--;
  *end = '\0';
}

/* Split line on commas into up to max_fields; returns field count. */
static int split_csv_fields(const char *line, char fields[][256], int max_fields)
{
  const char *p = line;
  int n = 0;

  if (line == NULL || fields == NULL || max_fields <= 0)
    return 0;
  while (n < max_fields && *p != '\0') {
    const char *comma = strchr(p, ',');
    size_t len;

    if (comma != NULL)
      len = (size_t)(comma - p);
    else
      len = strlen(p);
    if (len >= 256)
      len = 255;
    memcpy(fields[n], p, len);
    fields[n][len] = '\0';
    trim_inplace(fields[n]);
    n++;
    if (comma == NULL)
      break;
    p = comma + 1;
  }
  return n;
}

static int name_is_rtx_pro_6000(const char *name)
{
  return name != NULL && (strstr(name, "RTX PRO 6000") != NULL || strstr(name, "GB202") != NULL);
}

static int model_name_is_xeon_max(const char *model_name)
{
  return model_name != NULL && strstr(model_name, "Max") != NULL;
}

/*
 * A name matches when it holds family with form after it (case-insensitive; NULL form: nothing
 * follows family) and memory.total lies in [mem_mib_min, mem_mib_max) whenever mem_mib_max > 0.
 * sm_count 0 means NVIDIA publishes no SM count for the variant.
 */
struct nvidia_variant {
  const char *family;
  const char *form;
  double mem_mib_min;
  double mem_mib_max;
  int sm_count;
  double hbm_bw;
};

/* Most specific first. */
static const struct nvidia_variant nvidia_variants[] = {
    {"H100", "NVL", 0.0, 0.0, 0, ROOFLINE_H100_NVL_HBM_BW_BYTES_PER_S},
    {"H100", "PCIe", 0.0, 0.0, ROOFLINE_H100_PCIE_SM_COUNT, ROOFLINE_H100_PCIE_HBM_BW_BYTES_PER_S},
    {"H100", "HBM3", 0.0, 0.0, ROOFLINE_H100_SXM_SM_COUNT, ROOFLINE_H100_SXM_HBM_BW_BYTES_PER_S},
    /* Stampede3 H100 SXM5 94GB; no NVIDIA datasheet lists it, it keeps the H100 SXM figures. */
    {"H100", NULL, 0.0, 0.0, ROOFLINE_H100_SXM_SM_COUNT, ROOFLINE_H100_SXM_HBM_BW_BYTES_PER_S},
    {"A100", "PCIE", ROOFLINE_A100_40GB_MEM_MIB_MIN, ROOFLINE_A100_80GB_MEM_MIB_MIN,
     ROOFLINE_A100_SM_COUNT, ROOFLINE_A100_40GB_HBM_BW_BYTES_PER_S},
    {"A100", "SXM", ROOFLINE_A100_40GB_MEM_MIB_MIN, ROOFLINE_A100_80GB_MEM_MIB_MIN,
     ROOFLINE_A100_SM_COUNT, ROOFLINE_A100_40GB_HBM_BW_BYTES_PER_S},
    {"A100", "PCIE", ROOFLINE_A100_80GB_MEM_MIB_MIN, ROOFLINE_A100_80GB_MEM_MIB_MAX,
     ROOFLINE_A100_SM_COUNT, ROOFLINE_A100_80GB_PCIE_HBM_BW_BYTES_PER_S},
    {"A100", "SXM", ROOFLINE_A100_80GB_MEM_MIB_MIN, ROOFLINE_A100_80GB_MEM_MIB_MAX,
     ROOFLINE_A100_SM_COUNT, ROOFLINE_A100_80GB_SXM_HBM_BW_BYTES_PER_S},
};

/* First matching variant; mem_total_mib < 0 skips the memory bands (SM count needs none). */
static const struct nvidia_variant *nvidia_variant_from_name(const char *name, double mem_total_mib)
{
  size_t i;

  for (i = 0; i < sizeof(nvidia_variants) / sizeof(nvidia_variants[0]); i++) {
    const struct nvidia_variant *v = &nvidia_variants[i];
    const char *rest = strstr(name, v->family);

    if (rest == NULL)
      continue;
    rest += strlen(v->family);
    if (v->form == NULL ? *rest != '\0' : strcasestr(rest, v->form) == NULL)
      continue;
    if (mem_total_mib >= 0.0 && v->mem_mib_max > 0.0 &&
        (mem_total_mib < v->mem_mib_min || mem_total_mib >= v->mem_mib_max))
      continue;
    return v;
  }
  return NULL;
}

int roofline_nvidia_sm_count_from_name(const char *name)
{
  const struct nvidia_variant *v;

  if (name == NULL)
    return 0;
  /* Match order: GH200, GB200/B200, RTX PRO 6000/GB202, then the H100 / A100 variants */
  if (strstr(name, "GH200") != NULL)
    return ROOFLINE_GH200_SM_COUNT;
  if (strstr(name, "GB200") != NULL || strstr(name, "B200") != NULL)
    return ROOFLINE_GB200_SM_COUNT;
  if (name_is_rtx_pro_6000(name))
    return ROOFLINE_RTX_PRO_6000_SM_COUNT;
  v = nvidia_variant_from_name(name, -1.0);
  return v != NULL ? v->sm_count : 0;
}

double roofline_nvidia_hbm_bw_from_name_mem(const char *name, double mem_total_mib)
{
  const struct nvidia_variant *v;

  if (name == NULL)
    return 0.0;
  if (strstr(name, "GH200") != NULL) {
    if (mem_total_mib >= ROOFLINE_GH200_HBM3E_MEM_MIB_MIN)
      return ROOFLINE_GH200_HBM3E_BW_BYTES_PER_S;
    return ROOFLINE_GH200_HBM_BW_BYTES_PER_S;
  }
  if (strstr(name, "GB200") != NULL || strstr(name, "B200") != NULL)
    return ROOFLINE_GB200_HBM_BW_BYTES_PER_S;
  if (name_is_rtx_pro_6000(name))
    return ROOFLINE_RTX_PRO_6000_GDDR_BW_BYTES_PER_S;
  /* A negative or NaN size would skip the bands, so it becomes 0, which no band holds. */
  v = nvidia_variant_from_name(name, mem_total_mib > 0.0 ? mem_total_mib : 0.0);
  return v != NULL ? v->hbm_bw : 0.0;
}

double roofline_nvidia_c2c_bw_from_name(const char *name)
{
  if (name == NULL)
    return 0.0;
  if (strstr(name, "GH200") != NULL)
    return ROOFLINE_GH200_C2C_BW_BYTES_PER_S;
  return 0.0;
}

double roofline_grace_dram_bw_from_cpu_part(unsigned int cpu_part)
{
  if (cpu_part == ROOFLINE_GRACE_CPU_PART)
    return ROOFLINE_GRACE_DRAM_BW_BYTES_PER_S;
  return 0.0;
}

int roofline_cpu_mem_bw_from_processor(processor_t p, const char *model_name, double *ddr_bw_out,
                                       double *hbm_bw_out)
{
  double ddr = 0.0;
  double hbm = 0.0;

  if (ddr_bw_out == NULL || hbm_bw_out == NULL)
    return -1;

  switch (p) {
  case SKYLAKE_X:
    ddr = ROOFLINE_SKYLAKE_X_DRAM_BW_BYTES_PER_S;
    break;
  case CASCADE_LAKE:
    ddr = ROOFLINE_CASCADE_LAKE_DRAM_BW_BYTES_PER_S;
    break;
  case ICELAKE_SERVER:
    ddr = ROOFLINE_ICELAKE_SERVER_DRAM_BW_BYTES_PER_S;
    break;
  case SAPPHIRE_RAPIDS:
    if (model_name_is_xeon_max(model_name))
      hbm = ROOFLINE_SAPPHIRE_RAPIDS_MAX_HBM_BW_BYTES_PER_S;
    else
      ddr = ROOFLINE_SAPPHIRE_RAPIDS_DDR_BW_BYTES_PER_S;
    break;
  case AMD_MILAN:
    ddr = ROOFLINE_AMD_MILAN_DRAM_BW_BYTES_PER_S;
    break;
  case AMD_GENOA:
    ddr = ROOFLINE_AMD_GENOA_DRAM_BW_BYTES_PER_S;
    break;
  case AMD_TURIN:
    ddr = ROOFLINE_AMD_TURIN_DRAM_BW_BYTES_PER_S;
    break;
  default:
    *ddr_bw_out = 0.0;
    *hbm_bw_out = 0.0;
    return -1;
  }

  *ddr_bw_out = ddr;
  *hbm_bw_out = hbm;
  return (ddr > 0.0 || hbm > 0.0) ? 0 : -1;
}

double roofline_pcie_gen_lane_bytes_per_s(int gen)
{
  if (gen >= 6)
    return 7.877e9;
  if (gen >= 5)
    return 3.938e9;
  if (gen >= 4)
    return 1.969e9;
  if (gen >= 3)
    return 0.985e9;
  if (gen >= 2)
    return 0.500e9;
  if (gen >= 1)
    return 0.250e9;
  return 0.0;
}

double roofline_nvidia_fp64_ratio_from_cc(int major, int minor, const char *name)
{
  /* RTX PRO / GeForce-class: reduced FP64 even on CC >= 9. */
  if (name != NULL && strstr(name, "RTX") != NULL)
    return 1.0 / 64.0;
  if (major >= 9)
    return 0.5;
  if (major == 8)
    return (minor == 0) ? 0.5 : (1.0 / 64.0);
  if (major == 7)
    return (minor == 0) ? 0.5 : (1.0 / 32.0);
  if (major == 6)
    return (minor == 0) ? 0.5 : (1.0 / 32.0);
  /* Kepler: GK110/GK210 (Tesla, Quadro, GeForce TITAN) vs GeForce and GK10x/GK208. */
  if (major == 3)
    return (minor >= 5 &&
            (name == NULL || strstr(name, "GeForce") == NULL || strstr(name, "TITAN") != NULL))
               ? (1.0 / 3.0)
               : (1.0 / 24.0);
  return 1.0 / 32.0;
}

int roofline_nvidia_cuda_cores_per_sm(int major, int minor, const char *name)
{
  (void)name;
  if (major >= 9)
    return 128;
  if (major == 8) {
    if (minor == 0)
      return 64;
    return 128;
  }
  if (major == 7)
    return 64;
  if (major == 6)
    return (minor == 0) ? 64 : 128;
  if (major == 5)
    return 128;
  if (major == 3)
    return 192;
  return 128;
}

double roofline_nvidia_fp64_flops_from_sm(int sm_count, int cores_per_sm, double sm_mhz,
                                          double fp64_ratio)
{
  if (sm_count <= 0 || cores_per_sm <= 0 || sm_mhz <= 0.0 || fp64_ratio <= 0.0)
    return 0.0;
  return (double)sm_count * (double)cores_per_sm * (sm_mhz * 1.0e6) * 2.0 * fp64_ratio;
}

int roofline_parse_smi_flops_line(const char *line, char *name, size_t name_cap, double *sm_mhz,
                                  int *cc_major, int *cc_minor)
{
  char fields[4][256];
  int n;
  int maj = 0, min = 0;

  if (line == NULL || name == NULL || name_cap == 0 || sm_mhz == NULL || cc_major == NULL ||
      cc_minor == NULL)
    return -1;
  n = split_csv_fields(line, fields, 4);
  if (n < 3)
    return -1;
  snprintf(name, name_cap, "%s", fields[0]);
  *sm_mhz = strtod(fields[1], NULL);
  if (sscanf(fields[2], "%d.%d", &maj, &min) != 2)
    return -1;
  *cc_major = maj;
  *cc_minor = min;
  return (*sm_mhz > 0.0 && name[0] != '\0') ? 0 : -1;
}

int roofline_parse_smi_mem_pcie_line(const char *line, char *name, size_t name_cap,
                                     double *mem_total_mib, double *mem_clock_mhz, int *pcie_gen,
                                     int *pcie_width)
{
  char fields[5][256];
  int n;

  if (line == NULL || name == NULL || name_cap == 0 || mem_total_mib == NULL ||
      mem_clock_mhz == NULL || pcie_gen == NULL || pcie_width == NULL)
    return -1;
  n = split_csv_fields(line, fields, 5);
  if (n < 5)
    return -1;
  snprintf(name, name_cap, "%s", fields[0]);
  *mem_total_mib = strtod(fields[1], NULL);
  *mem_clock_mhz = strtod(fields[2], NULL);
  *pcie_gen = (int)strtol(fields[3], NULL, 10);
  *pcie_width = (int)strtol(fields[4], NULL, 10);
  return (name[0] != '\0' && *pcie_gen > 0 && *pcie_width > 0) ? 0 : -1;
}
