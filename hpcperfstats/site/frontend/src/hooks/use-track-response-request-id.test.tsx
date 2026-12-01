import { renderHook, waitFor } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { describe, expect, it } from "vitest";
import { createTestQueryClient } from "@test/vitest/test-utils/render-with-providers";
import { lastSeenRequestId } from "@/utils/request-id";
import { useTrackResponseRequestId } from "./use-track-response-request-id";

function envelopeWithId(id: string) {
  return { status: 200, data: { ok: true }, headers: new Headers({ "X-Request-ID": id }) };
}

function setup() {
  const client = createTestQueryClient();
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  const hook = renderHook(() => useTrackResponseRequestId(), { wrapper });
  return { client, hook };
}

describe("useTrackResponseRequestId", () => {
  it("remembers X-Request-ID from successful queries and mutations", async () => {
    const { client } = setup();

    await client.fetchQuery({ queryKey: ["q1"], queryFn: async () => envelopeWithId("q-1") });
    await waitFor(() => expect(lastSeenRequestId()).toBe("q-1"));

    await client
      .getMutationCache()
      .build(client, { mutationFn: async () => envelopeWithId("m-1") })
      .execute(undefined);
    await waitFor(() => expect(lastSeenRequestId()).toBe("m-1"));
  });

  it("stops listening after unmount", async () => {
    const { client, hook } = setup();
    await client.fetchQuery({ queryKey: ["q2"], queryFn: async () => envelopeWithId("before") });
    await waitFor(() => expect(lastSeenRequestId()).toBe("before"));
    hook.unmount();
    await client.fetchQuery({ queryKey: ["q3"], queryFn: async () => envelopeWithId("after") });
    expect(lastSeenRequestId()).toBe("before");
  });
});
