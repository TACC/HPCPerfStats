import { describe, expect, it } from "vitest";
import { HISTOGRAM_EMBED_VERSION } from "./api-paths";

describe("HISTOGRAM_EMBED_VERSION", () => {
  it("is a non-empty version string for histogram cache busting", () => {
    expect(HISTOGRAM_EMBED_VERSION).toMatch(/^\d+$/);
  });
});
