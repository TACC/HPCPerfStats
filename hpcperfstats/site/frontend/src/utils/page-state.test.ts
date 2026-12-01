import { describe, expect, it } from "vitest";
import { PAGE_STATES, contentPageState } from "./page-state";

describe("page-state", () => {
  it("lists the four states the site smoke harness waits on", () => {
    expect(PAGE_STATES).toEqual(["loading", "ready", "empty", "error"]);
  });

  it.each([
    { busy: false, empty: false, expected: "ready" },
    { busy: false, empty: true, expected: "empty" },
    { busy: true, empty: false, expected: "loading" },
    { busy: true, empty: true, expected: "loading" },
  ] as const)("busy=$busy empty=$empty -> $expected", ({ busy, empty, expected }) => {
    expect(contentPageState({ busy, empty })).toBe(expected);
  });
});
