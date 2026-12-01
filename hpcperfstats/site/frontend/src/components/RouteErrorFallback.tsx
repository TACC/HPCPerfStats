"use client";

import { useMemo } from "react";
import { getErrorMessage } from "@/api/get-error-message";
import { Button } from "@/components/ui/button";
import { useClientErrorBeacon } from "@/hooks/use-client-error-beacon";
import { requestIdForError } from "@/utils/request-id";
import PageStateRoot from "./PageStateRoot";

export type RouteErrorFallbackProps = {
  error: Error & { digest?: string };
  reset: () => void;
  heading: string;
  fallbackMessage: string;
};

/**
 * Body of the `app/machine` and `app/pub` route error boundaries. Renders inside
 * the layout's `<main>`, reports the error once per page load, and shows the
 * request id operators can match against server logs.
 */
export default function RouteErrorFallback({
  error,
  reset,
  heading,
  fallbackMessage,
}: RouteErrorFallbackProps) {
  const message = getErrorMessage(error, fallbackMessage);
  const requestId = useMemo(() => requestIdForError(error), [error]);
  useClientErrorBeacon(error, requestId);

  return (
    <PageStateRoot state="error" className="mx-auto max-w-3xl px-4 py-8">
      <h1 className="mb-3 text-2xl font-semibold tracking-tight">{heading}</h1>
      <p className="mb-2 font-medium">This page failed to load.</p>
      <p className="mb-4 text-muted-foreground" role="alert">
        {message}
      </p>
      {requestId ? (
        <p className="mb-4 text-sm text-muted-foreground">
          Request ID: <code data-testid="error-request-id">{requestId}</code>
        </p>
      ) : null}
      <Button type="button" variant="outline" onClick={() => reset()}>
        Try again
      </Button>
    </PageStateRoot>
  );
}
