import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "./api-error";
import { customFetch } from "./fetch-mutator";

function errorResponse(status: number, requestId: string | null) {
  const headers = new Headers();
  if (requestId !== null) headers.set("X-Request-ID", requestId);
  return { status, ok: false, headers, json: async () => ({ detail: "boom" }) };
}

async function rejection(status: number, requestId: string | null): Promise<ApiError> {
  global.fetch = vi.fn().mockResolvedValue(errorResponse(status, requestId));
  const err: unknown = await customFetch("/api/home/").catch((e: unknown) => e);
  expect(err).toBeInstanceOf(ApiError);
  return err as ApiError;
}

describe("customFetch error request id", () => {
  const originalFetch = global.fetch;

  beforeEach(() => {
    vi.stubGlobal("location", { href: "", pathname: "/machine/jobs", search: "" });
  });

  afterEach(() => {
    global.fetch = originalFetch;
    vi.unstubAllGlobals();
  });

  it("carries the failed response's X-Request-ID on a 500 ApiError", async () => {
    const err = await rejection(500, "3f2a9c0d4b6e8f1a2c3d4e5f60718293");
    expect(err.status).toBe(500);
    expect(err.requestId).toBe("3f2a9c0d4b6e8f1a2c3d4e5f60718293");
  });

  it("carries the X-Request-ID on a 401 and still redirects to login_prompt", async () => {
    const err = await rejection(401, "req-401");
    expect(err.status).toBe(401);
    expect(err.requestId).toBe("req-401");
    expect(window.location.href).toContain("/login_prompt?next=");
  });

  it.each([
    ["absent", null],
    ["blank", "   "],
    ["bad characters", "bad id;x"],
    ["too long", "a".repeat(65)],
  ])("uses null when the header is %s", async (_label, header) => {
    expect((await rejection(500, header)).requestId).toBeNull();
  });
});
