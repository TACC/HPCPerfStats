import { expect } from "vitest";
import type { PageState } from "@/utils/page-state";

/** Assert exactly one element in `root` carries `data-page-state`, with value `state`. */
export function expectSinglePageState(root: ParentNode, state: PageState): void {
  const carriers = root.querySelectorAll("[data-page-state]");
  expect(carriers).toHaveLength(1);
  expect(carriers[0]).toHaveAttribute("data-page-state", state);
}
