import { isOrvalFetchEnvelope } from "@/api/orval-response";

/** Response header set by nginx on every proxied request. */
const REQUEST_ID_HEADER = "X-Request-ID";
/** Same token rule as the backend `REQUEST_ID_MAX_LEN` / `_REQUEST_ID_RE` in `request_id_logging.py`. */
const REQUEST_ID_RE = /^[A-Za-z0-9-]{1,64}$/;

let lastResponseRequestId: string | null = null;

/** Valid `X-Request-ID` from `headers`, else null (absent, malformed, or not a `Headers`). */
export function requestIdFromHeaders(headers: unknown): string | null {
  if (!(headers instanceof Headers)) return null;
  const value = headers.get(REQUEST_ID_HEADER)?.trim() ?? "";
  return REQUEST_ID_RE.test(value) ? value : null;
}

/**
 * Record the request id of a successful Orval envelope (`{ status, data, headers }`).
 * Fed by `useTrackResponseRequestId` from the TanStack Query caches; an error
 * boundary shows it when the error itself carries no id.
 */
export function rememberResponseRequestId(response: unknown): void {
  if (!isOrvalFetchEnvelope(response)) return;
  lastResponseRequestId = requestIdFromHeaders(response.headers) ?? lastResponseRequestId;
}

export function lastSeenRequestId(): string | null {
  return lastResponseRequestId;
}

/**
 * The failed request's id for an error that records one (`ApiError`), even when
 * that response had none (null): an unrelated earlier id would mislead triage.
 * Errors without a `requestId` field fall back to the last seen response id.
 */
export function requestIdForError(error: unknown): string | null {
  if (error !== null && typeof error === "object" && "requestId" in error) {
    const value = (error as { requestId?: unknown }).requestId;
    return typeof value === "string" && value.trim() ? value.trim() : null;
  }
  return lastResponseRequestId;
}
