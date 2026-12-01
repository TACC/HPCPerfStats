import type { ClientErrorReportRequest } from "@/api/generated/models/clientErrorReportRequest";

/** `POST /api/client-error/` rejects bodies above this size with 413. */
export const CLIENT_ERROR_MAX_BODY_BYTES = 4096;

const MAX_PATH_CHARS = 512;
const MAX_ID_CHARS = 128;
const MAX_MESSAGE_CHARS = 2048;
const ELLIPSIS = "…";

export type ClientErrorReportInput = {
  message: string;
  digest?: string | null;
  path: string;
  requestId?: string | null;
};

/** Cut to at most `maxPoints` code points (never splits a surrogate pair). */
function truncatePoints(points: string[], maxPoints: number): string {
  if (points.length <= maxPoints) return points.join("");
  return points.slice(0, Math.max(0, maxPoints - 1)).join("") + ELLIPSIS;
}

function truncate(value: string, maxPoints: number): string {
  return truncatePoints(Array.from(value), maxPoints);
}

function optional(value: string | null | undefined): string | null {
  const trimmed = value?.trim();
  return trimmed ? truncate(trimmed, MAX_ID_CHARS) : null;
}

function jsonBytes(value: unknown): number {
  return new TextEncoder().encode(JSON.stringify(value)).length;
}

/** Client error beacon body, truncated so its JSON stays within the server cap. */
export function buildClientErrorReport(input: ClientErrorReportInput): ClientErrorReportRequest {
  const messagePoints = Array.from(input.message.trim() || "Unknown client error");
  const report: ClientErrorReportRequest = {
    message: truncatePoints(messagePoints, MAX_MESSAGE_CHARS),
    digest: optional(input.digest),
    path: truncate(input.path, MAX_PATH_CHARS),
    request_id: optional(input.requestId),
  };
  let maxPoints = Math.min(messagePoints.length, MAX_MESSAGE_CHARS);
  // Each code point is at least one byte, so dropping `overflow` points frees at least `overflow` bytes.
  for (let overflow = jsonBytes(report) - CLIENT_ERROR_MAX_BODY_BYTES; overflow > 0; ) {
    maxPoints = Math.max(1, maxPoints - overflow);
    report.message = truncatePoints(messagePoints, maxPoints);
    overflow = maxPoints === 1 ? 0 : jsonBytes(report) - CLIENT_ERROR_MAX_BODY_BYTES;
  }
  return report;
}

/** Identity of one error for once-per-page-load reporting. */
export function clientErrorReportKey({
  message,
  digest,
}: Pick<ClientErrorReportInput, "message" | "digest">): string {
  return `${digest ?? ""}\n${message}`;
}
