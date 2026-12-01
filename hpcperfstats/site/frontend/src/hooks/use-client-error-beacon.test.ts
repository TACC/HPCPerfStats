import { renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { clientErrorCreate } from "@/api/generated/session/session";
import { useClientErrorBeacon } from "./use-client-error-beacon";

vi.mock("@/api/generated/session/session", () => ({
  clientErrorCreate: vi.fn(),
}));

const mockedCreate = vi.mocked(clientErrorCreate);

function boundaryError(message: string, digest?: string) {
  return Object.assign(new Error(message), digest ? { digest } : {});
}

describe("useClientErrorBeacon", () => {
  afterEach(() => {
    mockedCreate.mockReset();
  });

  it("posts one report with the page path, digest and request id", async () => {
    mockedCreate.mockResolvedValue({ status: 204, data: undefined, headers: new Headers() } as never);
    renderHook(() => useClientErrorBeacon(boundaryError("render failed", "dig-1"), "req-1"));
    await waitFor(() => expect(mockedCreate).toHaveBeenCalledTimes(1));
    expect(mockedCreate).toHaveBeenCalledWith(
      {
        message: "render failed",
        digest: "dig-1",
        path: window.location.pathname,
        request_id: "req-1",
      },
      { keepalive: true },
    );
  });

  it("posts once per error per page load across rerenders and remounts", async () => {
    mockedCreate.mockResolvedValue({ status: 204, data: undefined, headers: new Headers() } as never);
    const error = boundaryError("same failure");
    const first = renderHook(({ e }) => useClientErrorBeacon(e, null), {
      initialProps: { e: error },
    });
    first.rerender({ e: error });
    first.unmount();
    renderHook(() => useClientErrorBeacon(boundaryError("same failure"), null));
    renderHook(() => useClientErrorBeacon(boundaryError("another failure"), null));
    await waitFor(() => expect(mockedCreate).toHaveBeenCalledTimes(2));
    expect(mockedCreate.mock.calls.map(([body]) => body.message)).toEqual([
      "same failure",
      "another failure",
    ]);
  });

  it("swallows a failed post so the boundary never throws", async () => {
    mockedCreate.mockRejectedValue(new Error("CSRF token missing"));
    expect(() =>
      renderHook(() => useClientErrorBeacon(boundaryError("rejected post"), null)),
    ).not.toThrow();
    await waitFor(() => expect(mockedCreate).toHaveBeenCalledTimes(1));
  });

  it("swallows a synchronous throw from the client", () => {
    mockedCreate.mockImplementation(() => {
      throw new Error("sync failure");
    });
    expect(() =>
      renderHook(() => useClientErrorBeacon(boundaryError("sync throw"), null)),
    ).not.toThrow();
    expect(mockedCreate).toHaveBeenCalledTimes(1);
  });
});
