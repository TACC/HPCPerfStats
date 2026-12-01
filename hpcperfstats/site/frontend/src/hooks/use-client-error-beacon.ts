"use client";

import { useEffect } from "react";
import { clientErrorCreate } from "@/api/generated/session/session";
import { buildClientErrorReport, clientErrorReportKey } from "@/utils/client-error-report";

/** Errors already reported since this page load (module state lives for one document). */
const reportedThisPageLoad = new Set<string>();

/**
 * Post one `POST /api/client-error/` report per distinct error per page load.
 * Goes through the Orval client (CSRF header via `customFetch`); failures are
 * swallowed because a route error boundary must never throw.
 */
export function useClientErrorBeacon(
  error: Error & { digest?: string },
  requestId: string | null,
): void {
  useEffect(() => {
    const key = clientErrorReportKey({ message: error.message, digest: error.digest });
    if (reportedThisPageLoad.has(key)) return;
    reportedThisPageLoad.add(key);
    try {
      const body = buildClientErrorReport({
        message: error.message,
        digest: error.digest,
        path: window.location.pathname,
        requestId,
      });
      clientErrorCreate(body, { keepalive: true }).catch(() => undefined);
    } catch {
      // Reporting is best effort; the boundary UI must still render.
    }
  }, [error, requestId]);
}
