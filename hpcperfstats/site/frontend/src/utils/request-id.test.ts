import { beforeEach, describe, expect, it, vi } from "vitest";

type RequestIdModule = typeof import("./request-id");

async function freshModule(): Promise<RequestIdModule> {
  vi.resetModules();
  return import("./request-id");
}

function envelope(requestId: string | null) {
  const headers = new Headers();
  if (requestId !== null) headers.set("X-Request-ID", requestId);
  return { status: 200, data: {}, headers };
}

describe("request-id", () => {
  let mod: RequestIdModule;

  beforeEach(async () => {
    mod = await freshModule();
  });

  it("starts with no remembered request id", () => {
    expect(mod.lastSeenRequestId()).toBeNull();
  });

  it("remembers the X-Request-ID of the latest Orval envelope", () => {
    mod.rememberResponseRequestId(envelope("abc123"));
    mod.rememberResponseRequestId(envelope("def456"));
    expect(mod.lastSeenRequestId()).toBe("def456");
  });

  it("keeps the previous id when a response has no header or is not an envelope", () => {
    mod.rememberResponseRequestId(envelope("abc123"));
    mod.rememberResponseRequestId(envelope(null));
    mod.rememberResponseRequestId({ some: "payload" });
    mod.rememberResponseRequestId(undefined);
    expect(mod.lastSeenRequestId()).toBe("abc123");
  });

  it("ignores blank header values", () => {
    mod.rememberResponseRequestId(envelope("   "));
    expect(mod.lastSeenRequestId()).toBeNull();
  });

  it("prefers a requestId carried by the error over the last seen response", () => {
    mod.rememberResponseRequestId(envelope("from-response"));
    const err = Object.assign(new Error("boom"), { requestId: "from-error" });
    expect(mod.requestIdForError(err)).toBe("from-error");
    expect(mod.requestIdForError(new Error("plain"))).toBe("from-response");
    expect(mod.requestIdForError(null)).toBe("from-response");
  });

  it("returns the failed request's id from an ApiError over the last successful one", async () => {
    const { ApiError } = await import("@/api/api-error");
    mod.rememberResponseRequestId(envelope("last-success"));
    const err = new ApiError("HTTP 500", 500, {}, "failed-request");
    expect(mod.requestIdForError(err)).toBe("failed-request");
    // A failed response without its own id must not borrow an unrelated one.
    expect(mod.requestIdForError(new ApiError("HTTP 500", 500, {}))).toBeNull();
  });

  it.each([
    ["valid nginx id", "3f2a9c0d4b6e8f1a2c3d4e5f60718293", "3f2a9c0d4b6e8f1a2c3d4e5f60718293"],
    ["64 chars", "a".repeat(64), "a".repeat(64)],
    ["65 chars", "a".repeat(65), null],
    ["bad characters", "bad id;x", null],
    ["blank", "  ", null],
  ])("requestIdFromHeaders accepts only a [A-Za-z0-9-]{1,64} token (%s)", (_l, value, want) => {
    expect(mod.requestIdFromHeaders(new Headers({ "X-Request-ID": value }))).toBe(want);
  });

  it("requestIdFromHeaders returns null without a Headers object or header", () => {
    expect(mod.requestIdFromHeaders(undefined)).toBeNull();
    expect(mod.requestIdFromHeaders(new Headers())).toBeNull();
  });
});
