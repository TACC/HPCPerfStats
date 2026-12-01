"use client";

import { QueryProvider } from "@/providers/query-provider";
import { useTrackResponseRequestId } from "@/hooks/use-track-response-request-id";

function ResponseRequestIdTracker() {
  useTrackResponseRequestId();
  return null;
}

export default function AppProviders({ children }: { children: React.ReactNode }) {
  return (
    <QueryProvider>
      <ResponseRequestIdTracker />
      {children}
    </QueryProvider>
  );
}
