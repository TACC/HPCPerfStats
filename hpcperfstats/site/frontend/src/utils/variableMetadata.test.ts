import { describe, expect, it } from "vitest";
import {
  EXTENDED_SEARCH_PARAMETER_DEFINITIONS,
  EXTENDED_SEARCH_ALLOWED_PARAM_NAMES,
} from "./extended-search-parameters";
import { JOB_METRIC_SHORT_LABELS } from "./jobMetricDisplayLabels";
import {
  getVariableTooltipContent,
  normalizeVariableKey,
  VARIABLE_METADATA,
} from "./variableMetadata";

describe("normalizeVariableKey", () => {
  it("strips units suffix in brackets", () => {
    expect(normalizeVariableKey("avg_cpuusage [#cores]")).toBe("avg_cpuusage");
  });

  it("returns bare metric names unchanged", () => {
    expect(normalizeVariableKey("mem_hwm")).toBe("mem_hwm");
  });
});

describe("getVariableTooltipContent", () => {
  it("returns researcherUse for metrics documented in the web UI metrics reference", () => {
    const cpu = getVariableTooltipContent("avg_cpuusage");
    expect(cpu?.description).toMatch(/busy CPU cores|busy-core/i);
    expect(cpu?.researcherUse).toMatch(/parallel efficiency|OpenMP|MPI/i);
    const jid = getVariableTooltipContent("jid");
    expect(jid?.researcherUse).toEqual(
      expect.stringMatching(/logs|tickets/i),
    );
  });

  it("returns null researcherUse when only a technical definition exists", () => {
    const ev = getVariableTooltipContent("CAS_READS");
    expect(ev?.description).toBeTruthy();
    expect(ev?.researcherUse).toBeNull();
  });

  it("keeps the definition and the researcher guidance in separate fields", () => {
    const runtime = getVariableTooltipContent("runtime");
    expect(runtime?.description).toMatch(/Elapsed runtime/);
    expect(runtime?.description).not.toMatch(/requested time|timing out/i);
    expect(runtime?.researcherUse).toMatch(/requested time|timing out/i);
  });
});

describe("getVariableTooltipContent description", () => {
  it("returns a description for a documented metric", () => {
    expect(getVariableTooltipContent("avg_cpuusage")?.description).toBeTruthy();
    expect(getVariableTooltipContent("mem_hwm")?.description).toBeTruthy();
    expect(getVariableTooltipContent("avg_fabric_mb_per_gflops")?.description).toMatch(
      /fabric bandwidth/i,
    );
    expect(getVariableTooltipContent("flops_node_imbalance")?.description).toMatch(/FLOP/i);
    expect(getVariableTooltipContent("avg_tensor_active")?.description).toMatch(/tensor/i);
    expect(getVariableTooltipContent("avg_fp16_active")?.description).toMatch(/FP16/i);
    expect(getVariableTooltipContent("avg_fp32_active")?.description).toMatch(/FP32/i);
    expect(getVariableTooltipContent("avg_fp64_active")?.description).toMatch(/FP64/i);
    expect(getVariableTooltipContent("dram_bw_node_imbalance")?.description).toMatch(/DRAM/i);
    expect(getVariableTooltipContent("max_node_power_est_w")?.description).toMatch(
      /node power/i,
    );
    expect(getVariableTooltipContent("avg_node_power_est_w")?.description).toMatch(
      /Mean estimated on-node power/i,
    );
  });

  it("documents shared filesystem metrics with the job detail section", () => {
    expect(getVariableTooltipContent("avg_sharedfs_bw")?.description).toMatch(
      /Lustre llite, NFS, and BeeGFS/i,
    );
    expect(getVariableTooltipContent("avg_sharedfs_iops")?.description).toMatch(/BeeGFS/i);
    expect(getVariableTooltipContent("detail_fsio_llite_read_mb")?.description).toMatch(
      /Lustre llite/i,
    );
    expect(getVariableTooltipContent("detail_fsio_nfs_read_mb")?.description).toMatch(/NFS/i);
    expect(getVariableTooltipContent("detail_fsio_beegfs_read_mb")?.description).toMatch(
      /BeeGFS/i,
    );
    expect(getVariableTooltipContent("beegfs_read_mb_s")?.description).toMatch(
      /BeeGFS client read/i,
    );
    expect(getVariableTooltipContent("beegfs_iops")?.description).toMatch(
      /BeeGFS client metadata/i,
    );
  });

  it("documents metrics_distinct_time_count for staff Sample Count help", () => {
    expect(getVariableTooltipContent("metrics_distinct_time_count")?.description).toMatch(
      /distinct sample timestamps/i,
    );
  });

  it("documents staff_artifact_contract for staff Artifact schema help", () => {
    expect(getVariableTooltipContent("staff_artifact_contract")?.description).toMatch(
      /artifact schema/i,
    );
    expect(getVariableTooltipContent("staff_artifact_contract")?.researcherUse).toMatch(
      /current and DB differ/i
    );
  });

  it("documents every Extended Search parameter metadata key", () => {
    expect(EXTENDED_SEARCH_ALLOWED_PARAM_NAMES).toHaveLength(
      EXTENDED_SEARCH_PARAMETER_DEFINITIONS.length,
    );
    for (const param of EXTENDED_SEARCH_PARAMETER_DEFINITIONS) {
      const content = getVariableTooltipContent(param.metadataKey);
      expect(content?.description, param.name).toBeTruthy();
      expect(VARIABLE_METADATA[param.metadataKey], param.name).toBeDefined();
    }
  });

  it("documents every Job Detail metric label used by Extended Search", () => {
    for (const metric of Object.keys(JOB_METRIC_SHORT_LABELS)) {
      const content = getVariableTooltipContent(metric);
      expect(content?.description, metric).toBeTruthy();
      expect(VARIABLE_METADATA[metric], metric).toBeDefined();
    }
  });

  it("documents the power and efficiency job metrics with researcher guidance", () => {
    const metrics = [
      "cpu_gflop_per_wh",
      "gpu_gflop_per_wh",
      "node_gflop_per_wh",
      "cpu_energy_wh",
      "gpu_energy_wh",
      "gpu_clock_reasons_or",
      "gpu_thr_sw_power_cap_pct",
      "gpu_thr_hw_slowdown_pct",
      "gpu_thr_sw_thermal_pct",
      "gpu_thr_hw_thermal_pct",
      "gpu_thr_hw_power_brake_pct",
      "gpu_pcie_replays",
      "cpu_flop_peak_pct",
    ];
    for (const metric of metrics) {
      const content = getVariableTooltipContent(metric);
      expect(VARIABLE_METADATA[metric], metric).toBeDefined();
      expect(JOB_METRIC_SHORT_LABELS[metric], metric).toBeTruthy();
      expect(content?.description, metric).toBeTruthy();
      expect(content?.researcherUse, metric).toBeTruthy();
      expect(content?.description, metric).not.toMatch(/\de[+-]?\d/i);
    }
    expect(getVariableTooltipContent("gpu_gflop_per_wh")?.description).toMatch(/estimated/i);
    expect(getVariableTooltipContent("cpu_gflop_per_wh")?.description).toMatch(/GH200/);
    expect(getVariableTooltipContent("node_gflop_per_wh")?.description).toMatch(
      /including combined CPU\+GPU module power on GH200/,
    );
    expect(getVariableTooltipContent("cpu_flop_peak_pct")?.description).toMatch(/all precisions/);
    for (const metric of ["cpu_energy_wh", "gpu_energy_wh"]) {
      expect(getVariableTooltipContent(metric)?.description, metric).toMatch(
        /GFLOP per Wh divides by/,
      );
    }
    expect(getVariableTooltipContent("gpu_clock_reasons_or")?.description).toMatch(
      /without the GPU idle flag/i,
    );
  });

  it("returns a description for code-derived definitions", () => {
    expect(getVariableTooltipContent("utilization")?.description).toMatch(/GPU utilization/i);
    expect(getVariableTooltipContent("read_bytes")?.description).toMatch(/Bytes read/i);
  });

  it("merges monitor event metadata from variableMetadataMonitorEvents", () => {
    expect(getVariableTooltipContent("CAS_READS")?.description).toMatch(
      /DRAM|memory controller/i,
    );
    expect(getVariableTooltipContent("port_xmit_data")?.description).toMatch(
      /InfiniBand|fabric/i,
    );
  });

  it("falls back for unknown variables", () => {
    expect(getVariableTooltipContent("unknown_metric_xyz")?.description).toMatch(
      /Telemetry variable/i,
    );
  });

  it("returns null for empty or non-string names", () => {
    expect(getVariableTooltipContent("")).toBeNull();
    expect(getVariableTooltipContent(undefined)).toBeNull();
  });

  it("documents job summary Bokeh subplot metric column names", () => {
    expect(getVariableTooltipContent("cpu")?.description).toMatch(/CPU cores in use/i);
    expect(getVariableTooltipContent("nfs_iops")?.description).toMatch(/NFS client read/i);
    expect(getVariableTooltipContent("lustre_read_mb_s")?.description).toMatch(
      /Lustre client read/i,
    );
    expect(getVariableTooltipContent("summary_hardware_error_rates")?.description).toMatch(
      /each subplot is one InfiniBand/i,
    );
    expect(getVariableTooltipContent("summary_hardware_error_rates")?.description).toMatch(
      /Each line is one host/i,
    );
  });

  it("falls back for metrics with no doc text (sf evictrate)", () => {
    expect(VARIABLE_METADATA.avg_sf_evictrate).toBeUndefined();
    expect(getVariableTooltipContent("avg_sf_evictrate")?.description).toMatch(
      /Telemetry variable/i,
    );
  });
});
