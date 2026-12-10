import { describe, expect, it } from "vitest";
import {
  SITE_GIT_COMMITS_SINCE_TAG,
  SITE_GIT_VERSION_TAG,
  SITE_MACHINE_NAME,
  SITE_MACHINE_SHORT_NAME,
} from "./site-identity";

describe("site-identity", () => {
  it("exports build-time machine identity strings", () => {
    expect(typeof SITE_MACHINE_NAME).toBe("string");
    expect(typeof SITE_MACHINE_SHORT_NAME).toBe("string");
  });

  it("exports the baked version tag and a non-negative commit count", () => {
    expect(typeof SITE_GIT_VERSION_TAG).toBe("string");
    expect(Number.isInteger(SITE_GIT_COMMITS_SINCE_TAG)).toBe(true);
    expect(SITE_GIT_COMMITS_SINCE_TAG).toBeGreaterThanOrEqual(0);
  });
});
