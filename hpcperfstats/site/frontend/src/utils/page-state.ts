/**
 * `data-page-state` values on each routed view root. The site smoke harness
 * (`tests/site_smoke/page_map.json` `ready_signal`) waits until a view leaves
 * `loading`.
 */
export const PAGE_STATES = ["loading", "ready", "empty", "error"] as const;

export type PageState = (typeof PAGE_STATES)[number];

/**
 * State of a view whose content is on screen: a refetch in flight (`busy`) means
 * the shown data may not match the URL yet, so it reports `loading`.
 */
export function contentPageState({ busy, empty }: { busy: boolean; empty: boolean }): PageState {
  if (busy) return "loading";
  return empty ? "empty" : "ready";
}
