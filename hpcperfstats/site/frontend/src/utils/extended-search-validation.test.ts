import { describe, expect, it } from "vitest";
import {
  EXTENDED_SEARCH_ALLOWED_PARAM_NAMES,
  EXTENDED_SEARCH_DATE_RANGE_PAIRS,
  EXTENDED_SEARCH_PARAMETER_DEFINITIONS,
  EXTENDED_SEARCH_NUMERIC_RANGE_PAIRS,
} from "./extended-search-parameters";
import {
  buildExtendedSearchZodSchema,
  type ExtendedSearchMetricOption,
} from "./extended-search-schema";

function validateExtendedSearchForm(
  params: Record<string, string>,
  options: { metrics?: ExtendedSearchMetricOption[] } = {},
) {
  const result = buildExtendedSearchZodSchema(options.metrics || []).safeParse(params);
  const invalidHtmlIds = new Set<string>();
  const messages: string[] = [];
  for (const issue of result.success ? [] : result.error.issues) {
    if (issue.message) messages.push(issue.message);
    const id = issue.path[0];
    if (typeof id === "string") invalidHtmlIds.add(id);
  }
  return { ok: messages.length === 0, invalidHtmlIds, messages: [...new Set(messages)] };
}

describe("validateExtendedSearchForm", () => {
  it("keeps the search parameter allowlist in sync with the parameter definitions", () => {
    expect(new Set(EXTENDED_SEARCH_ALLOWED_PARAM_NAMES)).toEqual(
      new Set(EXTENDED_SEARCH_PARAMETER_DEFINITIONS.map((param) => param.name)),
    );
    const rangeKeys = [
      ...EXTENDED_SEARCH_NUMERIC_RANGE_PAIRS.flatMap((range) => [range.gteKey, range.lteKey]),
      ...EXTENDED_SEARCH_DATE_RANGE_PAIRS.flatMap((range) => [range.gteKey, range.lteKey]),
    ];
    for (const key of rangeKeys) {
      expect(EXTENDED_SEARCH_ALLOWED_PARAM_NAMES).toContain(key);
    }
  });

  it("rejects completely empty criteria", () => {
    const r = validateExtendedSearchForm({});
    expect(r.ok).toBe(false);
    expect(r.messages.length).toBeGreaterThan(0);
  });

  it("accepts when at least one field is set", () => {
    const r = validateExtendedSearchForm({ host: "n1" });
    expect(r.ok).toBe(true);
  });

  it("rejects non-numeric runtime bounds", () => {
    const r = validateExtendedSearchForm({ runtime__gte: "x" });
    expect(r.ok).toBe(false);
    expect(r.invalidHtmlIds.has("ext-runtime-gte")).toBe(true);
  });

  it("rejects runtime min greater than max", () => {
    const r = validateExtendedSearchForm({
      runtime__gte: "100",
      runtime__lte: "10",
    });
    expect(r.ok).toBe(false);
    expect(r.invalidHtmlIds.has("ext-runtime-gte")).toBe(true);
  });

  it.each(EXTENDED_SEARCH_NUMERIC_RANGE_PAIRS)(
    "validates numeric bounds for $label",
    (range) => {
      const invalid = validateExtendedSearchForm({ [range.gteKey]: "not-a-number" });
      expect(invalid.ok).toBe(false);
      expect(invalid.invalidHtmlIds.has(range.gteId)).toBe(true);

      const reversed = validateExtendedSearchForm({
        [range.gteKey]: "20",
        [range.lteKey]: "10",
      });
      expect(reversed.ok).toBe(false);
      expect(reversed.invalidHtmlIds.has(range.gteId)).toBe(true);
      expect(reversed.invalidHtmlIds.has(range.lteId)).toBe(true);
    },
  );

  it.each(EXTENDED_SEARCH_DATE_RANGE_PAIRS)("validates date bounds for $label", (range) => {
    const invalid = validateExtendedSearchForm({ [range.gteKey]: "2024-02-31" });
    expect(invalid.ok).toBe(false);
    expect(invalid.invalidHtmlIds.has(range.gteId)).toBe(true);

    const reversed = validateExtendedSearchForm({
      [range.gteKey]: "2024-02-02",
      [range.lteKey]: "2024-02-01",
    });
    expect(reversed.ok).toBe(false);
    expect(reversed.invalidHtmlIds.has(range.gteId)).toBe(true);
    expect(reversed.invalidHtmlIds.has(range.lteId)).toBe(true);
  });

  it("validates derived metric min and max fields", () => {
    const options = { metrics: [{ metric: "avg_freq" }] };
    const invalid = validateExtendedSearchForm({ metrics_avg_freq__gte: "x" }, options);
    expect(invalid.ok).toBe(false);
    expect(invalid.invalidHtmlIds.has("ext-metric-0-gte")).toBe(true);

    const reversed = validateExtendedSearchForm(
      { metrics_avg_freq__gte: "3.0", metrics_avg_freq__lte: "2.0" },
      options,
    );
    expect(reversed.ok).toBe(false);
    expect(reversed.invalidHtmlIds.has("ext-metric-0-gte")).toBe(true);
    expect(reversed.invalidHtmlIds.has("ext-metric-0-lte")).toBe(true);
  });

  it("validates power and efficiency metric ranges like other derived metrics", () => {
    const options = {
      metrics: [{ metric: "cpu_gflop_per_wh" }, { metric: "gpu_thr_hw_thermal_pct" }],
    };
    const ok = validateExtendedSearchForm(
      { metrics_cpu_gflop_per_wh__gte: "10.5", metrics_gpu_thr_hw_thermal_pct__lte: "25" },
      options,
    );
    expect(ok.ok).toBe(true);

    const reversed = validateExtendedSearchForm(
      { metrics_gpu_thr_hw_thermal_pct__gte: "50", metrics_gpu_thr_hw_thermal_pct__lte: "10" },
      options,
    );
    expect(reversed.ok).toBe(false);
    expect(reversed.invalidHtmlIds.has("ext-metric-1-gte")).toBe(true);
    expect(reversed.invalidHtmlIds.has("ext-metric-1-lte")).toBe(true);
  });

  it("validates CPU and GPU energy ranges, with 0 Wh a valid bound", () => {
    const options = {
      metrics: [{ metric: "cpu_energy_wh" }, { metric: "gpu_energy_wh" }],
    };
    const ok = validateExtendedSearchForm(
      { metrics_cpu_energy_wh__gte: "0", metrics_gpu_energy_wh__lte: "1500" },
      options,
    );
    expect(ok.ok).toBe(true);

    const reversed = validateExtendedSearchForm(
      { metrics_cpu_energy_wh__gte: "900", metrics_cpu_energy_wh__lte: "100" },
      options,
    );
    expect(reversed.ok).toBe(false);
    expect(reversed.invalidHtmlIds.has("ext-metric-0-gte")).toBe(true);
    expect(reversed.invalidHtmlIds.has("ext-metric-0-lte")).toBe(true);
  });
});
