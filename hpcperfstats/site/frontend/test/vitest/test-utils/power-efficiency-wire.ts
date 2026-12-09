/**
 * `GET /api/power_efficiency/` wire bodies, one per section, in the shape the
 * view returns (`test_power_efficiency_openapi_wire_contract.py` validates the
 * live view against the same OpenAPI serializers). Shared by the parse
 * boundary test and the view test.
 */
import { VALID_BOKEH_JSON_ITEM } from "./bokeh-fixtures";
import type {
  PowerEfficiencySectionData,
  PowerEfficiencySectionName,
} from "@/types/view-models";

const ENVELOPE = {
  days: 3,
  bucket: "day",
  bucket_requested: "auto",
  window_start: "2026-12-05T10:00:00-06:00",
  window_end: "2026-12-08T10:00:00-06:00",
  timezone: "America/Chicago",
} as const;

const BUCKET_A = {
  bucket_start: "2026-12-05T10:00:00-06:00",
  bucket_end: "2026-12-06T00:00:00-06:00",
  label: "2026-12-05",
  partial: true,
  hours: 14,
  jobs: 1,
  node_hours: 28,
};

const BUCKET_B = {
  bucket_start: "2026-12-06T00:00:00-06:00",
  bucket_end: "2026-12-07T00:00:00-06:00",
  label: "2026-12-06",
  partial: false,
  hours: 24,
  jobs: 2,
  node_hours: 28,
};

const PRORATION_NOTE =
  "Node-hours, energy and counters of a job are split over the buckets its run overlaps, in proportion to the overlap (uniform power assumed).";

export const POWER_EFFICIENCY_WIRE: {
  [S in PowerEfficiencySectionName]: PowerEfficiencySectionData<S>;
} = {
  summary: {
    ...ENVELOPE,
    section: "summary",
    totals: {
      jobs: 3,
      node_hours: 56,
      energy_kwh: 5.6,
      energy_coverage_pct: 100,
      mean_node_power_w: 100,
      cpu_allocation_use_pct: 50,
      gpu_util_pct: 30,
      gpu_active_pct: 75,
      distinct_hosts: 2,
    },
  },
  energy_efficiency: {
    ...ENVELOPE,
    section: "energy_efficiency",
    series: [
      { key: "energy_kwh", label: "Energy", units: "kWh" },
      { key: "gpu_energy_kwh", label: "GPU energy", units: "kWh" },
      { key: "gpu_gflop_per_wh", label: "GPU GFLOP per Wh (estimated)", units: "GFLOP/Wh" },
      {
        key: "node_gflop_per_wh",
        label: "Node GFLOP per Wh (CPU + estimated GPU)",
        units: "GFLOP/Wh",
      },
    ],
    plot: VALID_BOKEH_JSON_ITEM,
    notes: [
      PRORATION_NOTE,
      "GPU GFLOP per Wh is estimated from GPU pipe duty cycles, not counted.",
    ],
    rows: [
      {
        ...BUCKET_A,
        energy_kwh: 2.8,
        energy_coverage_pct: 100,
        mean_node_power_w: 100,
        cpu_energy_kwh: null,
        gpu_energy_kwh: 1.75,
        cpu_gflop_per_wh: null,
        gpu_gflop_per_wh: 1234567.891,
        node_gflop_per_wh: 850.25,
        cpu_allocation_use_pct: 50,
        gpu_util_pct: 30,
        gpu_fp64_active: 12,
        cpu_flop_peak_pct: null,
      },
      {
        ...BUCKET_B,
        energy_kwh: 0.000012,
        energy_coverage_pct: 100,
        mean_node_power_w: 100,
        cpu_energy_kwh: null,
        gpu_energy_kwh: null,
        cpu_gflop_per_wh: null,
        gpu_gflop_per_wh: 3.5,
        node_gflop_per_wh: null,
        cpu_allocation_use_pct: 50,
        gpu_util_pct: 30,
        gpu_fp64_active: 12,
        cpu_flop_peak_pct: null,
      },
    ],
  },
  machine_use: {
    ...ENVELOPE,
    section: "machine_use",
    series: [
      { key: "capacity_node_hours", label: "Capacity (lower bound)", units: "node-hours" },
      { key: "machine_use_pct", label: "Machine use", units: "%" },
    ],
    plot: VALID_BOKEH_JSON_ITEM,
    notes: [
      "Capacity counts only hosts that ran a job; idle nodes are not seen, so capacity is a lower bound and machine use an upper bound.",
    ],
    rows: [
      {
        ...BUCKET_A,
        energy_kwh: 2.8,
        energy_per_node_hour_wh: 100,
        distinct_hosts: 2,
        capacity_node_hours: 28,
        machine_use_pct: 100,
        machine_use_raw_pct: 112.5,
        over_capacity: true,
      },
      {
        ...BUCKET_B,
        energy_kwh: 2.8,
        energy_per_node_hour_wh: 100,
        distinct_hosts: 2,
        capacity_node_hours: 48,
        machine_use_pct: 58.33,
        machine_use_raw_pct: 58.33,
        over_capacity: false,
      },
    ],
  },
  precision: {
    ...ENVELOPE,
    section: "precision",
    series: [{ key: "gpu_tensor_active", label: "GPU tensor pipe", units: "%" }],
    plot: null,
    notes: [],
    rows: [],
  },
  indicators: {
    ...ENVELOPE,
    section: "indicators",
    series: [{ key: "throttled_jobs", label: "Jobs with a clock event reason", units: "jobs" }],
    plot: VALID_BOKEH_JSON_ITEM,
    notes: ["Read-failure runs come from 1 reporting host(s)."],
    rows: [
      {
        ...BUCKET_B,
        energy_kwh: 2.8,
        gpu_jobs: 1,
        throttled_jobs: 1,
        or_source_jobs: 0,
        fallback_source_jobs: 1,
        gpu_thr_sw_power_cap_pct: null,
        gpu_thr_hw_slowdown_pct: null,
        gpu_thr_sw_thermal_pct: null,
        gpu_thr_hw_thermal_pct: null,
        gpu_thr_hw_power_brake_pct: null,
        gpu_pcie_replays: null,
      },
    ],
    flag_rows: [
      {
        bucket_start: BUCKET_B.bucket_start,
        label: BUCKET_B.label,
        flag: 4,
        flag_label: "SW power cap",
        jobs: 1,
        energy_kwh: 2.8,
        fallback_jobs: 1,
      },
    ],
    sentinel_rows: [
      {
        type: "host_cpu_hw",
        code: -2,
        code_name: "NOT_PRESENT",
        description: "Counter not present on this host",
        runs: 1,
        hosts: 1,
        first_start: "2026-12-05T10:00:00-06:00",
        last_end: "2026-12-07T08:00:00-06:00",
      },
    ],
    sentinel_host_count: 1,
    top_jobs: [
      {
        jid: "pe-wire-1",
        username: "alice",
        start_time: "2026-12-05T10:00:00-06:00",
        end_time: "2026-12-07T08:00:00-06:00",
        nhosts: 2,
        node_hours: 56,
        energy_kwh: 5.6,
        cpu_energy_kwh: null,
        gpu_energy_kwh: null,
        mean_node_power_w: 100,
        cpu_allocation_use_pct: 50,
        gpu_util_pct: 30,
        cpu_gflop_per_wh: null,
        gpu_gflop_per_wh: null,
        node_gflop_per_wh: 640.5,
        throttle_mask: 4 | 0x40,
        throttle_flags: ["SW power cap", "HW thermal slowdown"],
        throttle_source: "max_fallback",
      },
    ],
  },
};
