import { describe, expect, it } from "vitest";
import {
  CLIENT_ERROR_MAX_BODY_BYTES,
  buildClientErrorReport,
  clientErrorReportKey,
} from "./client-error-report";

function bodyBytes(value: unknown): number {
  return new TextEncoder().encode(JSON.stringify(value)).length;
}

describe("buildClientErrorReport", () => {
  it("keeps short fields as-is and maps requestId to request_id", () => {
    expect(
      buildClientErrorReport({
        message: "boom",
        digest: "d1",
        path: "/machine/job/1/",
        requestId: "r1",
      }),
    ).toEqual({ message: "boom", digest: "d1", path: "/machine/job/1/", request_id: "r1" });
  });

  it("sends null for missing digest and request id, and a fallback message", () => {
    expect(
      buildClientErrorReport({ message: "  ", digest: undefined, path: "/pub/", requestId: null }),
    ).toEqual({ message: "Unknown client error", digest: null, path: "/pub/", request_id: null });
  });

  it.each([
    ["ascii", "x"],
    ["multi-byte", "é中"],
    ["emoji", "\u{1F4A5}"],
  ])("keeps the JSON body within the server cap for a huge %s message", (_label, unit) => {
    const report = buildClientErrorReport({
      message: unit.repeat(20_000),
      digest: "d".repeat(5_000),
      path: `/machine/${"p".repeat(5_000)}`,
      requestId: "r".repeat(5_000),
    });
    expect(bodyBytes(report)).toBeLessThanOrEqual(CLIENT_ERROR_MAX_BODY_BYTES);
    expect(report.message.length).toBeGreaterThan(0);
    expect(report.message.endsWith("…")).toBe(true);
  });
});

describe("clientErrorReportKey", () => {
  it("is the same for the same error and differs by message or digest", () => {
    const a = clientErrorReportKey({ message: "boom", digest: "d1" });
    expect(clientErrorReportKey({ message: "boom", digest: "d1" })).toBe(a);
    expect(clientErrorReportKey({ message: "boom", digest: "d2" })).not.toBe(a);
    expect(clientErrorReportKey({ message: "bang", digest: "d1" })).not.toBe(a);
  });
});
