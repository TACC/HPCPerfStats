import { describe, expect, it } from "vitest";
import {
  GITHUB_TREE_BASE,
  gitCommitHref,
  gitCommitMenuLabel,
  isDisplayableGitCommit,
  siteBuildMetaContent,
  shortGitCommitLabel,
  staffBuildLines,
} from "./site-git-commit";

describe("site-git-commit", () => {
  it("accepts full and short hex SHAs", () => {
    expect(isDisplayableGitCommit("abcdef1")).toBe(true);
    expect(
      isDisplayableGitCommit("abcdef1234567890abcdef1234567890abcdef12"),
    ).toBe(true);
  });

  it("rejects empty, unknown, and non-hex", () => {
    expect(isDisplayableGitCommit("")).toBe(false);
    expect(isDisplayableGitCommit("unknown")).toBe(false);
    expect(isDisplayableGitCommit("not-a-sha!")).toBe(false);
    expect(isDisplayableGitCommit(null)).toBe(false);
  });

  it("builds short label, menu label, and GitHub tree href", () => {
    const full = "Abcdef1234567890abcdef1234567890abcdef12";
    expect(shortGitCommitLabel(full)).toBe("abcdef1");
    expect(gitCommitMenuLabel(full)).toBe("Current github commit: abcdef1");
    expect(gitCommitHref(full)).toBe(
      `${GITHUB_TREE_BASE}abcdef1234567890abcdef1234567890abcdef12`,
    );
    expect(gitCommitHref(full)).toContain("/tree/");
    expect(gitCommitHref(full)).not.toContain("/commit/");
  });

  it.each([
    ["code ahead of the tag", "2.4", 1204, "3.1", ["Version 2.4 +1204 commits", "3.1 candidate"]],
    ["v-prefixed tag, one commit", "v2.3.5", 1, "3.0", ["Version 2.3.5 +1 commit", "3.0 candidate"]],
    ["patch ahead", "2.4", 3, "2.4.1", ["Version 2.4 +3 commits", "2.4.1 candidate"]],
    ["numeric, not lexical, compare", "2.9", 3, "2.10", ["Version 2.9 +3 commits", "2.10 candidate"]],
    ["code version equals the tag", "2.4", 1204, "2.4", ["Version 2.4"]],
    ["trailing zero equals the tag", "2.4", 5, "2.4.0", ["Version 2.4"]],
    ["built on the tag", "2.4", 0, "2.3", ["Version 2.4"]],
    ["built on the tag, code ahead", "2.4", 0, "3.0", ["Version 2.4", "3.0 candidate"]],
    ["code behind the tag", "2.4", 9, "2.3", ["Version 2.4 +9 commits"]],
    ["suffixed tag equal numerically", "1.0.3-ls4", 7, "1.0.3", ["Version 1.0.3-ls4"]],
    ["no code version", "2.4", 9, "", ["Version 2.4 +9 commits"]],
    ["no tag", "", 12, "3.0", []],
  ])("staff build lines: %s", (_case, tag, commits, codeVersion, expected) => {
    expect(staffBuildLines(tag, commits, codeVersion)).toEqual(expected);
  });

  it("uses the baked commit for the build meta and 'unknown' when it is unset", () => {
    expect(siteBuildMetaContent(" abcdef1234 ")).toBe("abcdef1234");
    expect(siteBuildMetaContent("")).toBe("unknown");
    expect(siteBuildMetaContent("   ")).toBe("unknown");
  });
});
