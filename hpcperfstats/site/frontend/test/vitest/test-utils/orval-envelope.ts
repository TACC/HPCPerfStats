/** A 200 Orval fetch envelope (`{ status, data, headers }`) for mocking generated clients. */
export function orvalOkEnvelope<T>(data: T) {
  return { status: 200 as const, data, headers: new Headers() };
}
