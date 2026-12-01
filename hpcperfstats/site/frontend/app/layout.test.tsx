import { describe, expect, it } from "vitest";
import { SITE_GIT_COMMIT } from "@/config/site-identity";
import { siteBuildMetaContent } from "@/utils/site-git-commit";
import { metadata } from "./layout";

describe("root layout metadata", () => {
  it("emits the hpcperfstats-build meta with the baked SITE_GIT_COMMIT", () => {
    expect(metadata.other).toEqual({ "hpcperfstats-build": siteBuildMetaContent(SITE_GIT_COMMIT) });
    if (SITE_GIT_COMMIT.trim()) {
      expect(metadata.other?.["hpcperfstats-build"]).toBe(SITE_GIT_COMMIT.trim());
    }
  });
});
