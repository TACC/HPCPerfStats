import path from "node:path";
import { describe, expect, it } from "vitest";
import {
  GIT_DESCRIBE_TAG_GLOBS,
  parseGitDescribe,
  readProjectVersion,
  resolveGitDescribe,
} from "./site-git-commit.mjs";

const SHA = "6f620cd72abcdef1234567890abcdef123456789";

describe("parseGitDescribe", () => {
  it("splits the long form into tag and commits past it", () => {
    expect(parseGitDescribe("2.4-3326-g6f620cd72\n")).toEqual({ tag: "2.4", commitsSinceTag: 3326 });
    expect(parseGitDescribe("v2.3.5-0-gabcdef1")).toEqual({ tag: "v2.3.5", commitsSinceTag: 0 });
    expect(parseGitDescribe("1.0.3-ls4-7-gabcdef1")).toEqual({
      tag: "1.0.3-ls4",
      commitsSinceTag: 7,
    });
  });

  it("rejects short form, empty and garbage", () => {
    expect(parseGitDescribe("2.4")).toBeNull();
    expect(parseGitDescribe("")).toBeNull();
    expect(parseGitDescribe(undefined)).toBeNull();
    expect(parseGitDescribe("fatal: No names found")).toBeNull();
  });
});

describe("resolveGitDescribe", () => {
  it("prefers HPCPERFSTATS_GIT_DESCRIBE without calling git", () => {
    expect(
      resolveGitDescribe({
        env: { HPCPERFSTATS_GIT_DESCRIBE: "2.4-12-gabcdef1" },
        gitCheckoutRoot: "/repo",
        execFileSyncImpl: () => {
          throw new Error("git should not run");
        },
      }),
    ).toEqual({ tag: "2.4", commitsSinceTag: 12 });
  });

  it("describes the baked commit against version tags only", () => {
    let seen: string[] = [];
    const result = resolveGitDescribe({
      env: {},
      gitCheckoutRoot: "/repo",
      commit: SHA,
      execFileSyncImpl: ((_cmd: string, args: string[]) => {
        seen = args;
        return "2.4-3326-g6f620cd72\n";
      }) as never,
    });
    expect(result).toEqual({ tag: "2.4", commitsSinceTag: 3326 });
    expect(seen).toEqual([
      "-C",
      "/repo",
      "describe",
      "--tags",
      "--long",
      ...GIT_DESCRIBE_TAG_GLOBS.flatMap((glob) => ["--match", glob]),
      SHA,
    ]);
  });

  it("describes HEAD when no commit was resolved", () => {
    let target = "";
    resolveGitDescribe({
      env: {},
      gitCheckoutRoot: "/repo",
      execFileSyncImpl: ((_cmd: string, args: string[]) => {
        target = args[args.length - 1];
        return "2.4-1-gabcdef1";
      }) as never,
    });
    expect(target).toBe("HEAD");
  });

  it("returns null when git fails or no version tag is reachable", () => {
    expect(
      resolveGitDescribe({
        env: { HPCPERFSTATS_GIT_DESCRIBE: "unknown" },
        gitCheckoutRoot: "/repo",
        execFileSyncImpl: () => {
          throw new Error("fatal: No names found, cannot describe anything.");
        },
      }),
    ).toBeNull();
  });
});

describe("readProjectVersion", () => {
  const read = (text: string) => ({
    readFileSync: ((p: string) => {
      expect(p).toBe(path.join("/repo", "pyproject.toml"));
      return text;
    }) as never,
  });

  it("reads [project] version, not a version key in another table", () => {
    const toml = [
      "[build-system]",
      'requires = ["setuptools"]',
      "[tool.other]",
      'version = "9.9"',
      "[project]",
      'name = "hpcperfstats"',
      'version = "3.0"',
      "",
    ].join("\n");
    expect(readProjectVersion("/repo", read(toml))).toBe("3.0");
  });

  it("returns empty when the file or key is missing", () => {
    expect(readProjectVersion("/repo", read('[project]\nname = "x"\n'))).toBe("");
    expect(
      readProjectVersion("/repo", {
        readFileSync: (() => {
          throw new Error("ENOENT");
        }) as never,
      }),
    ).toBe("");
  });

  it("reads the checkout's real pyproject.toml", () => {
    expect(readProjectVersion(path.resolve(__dirname, "../../../.."))).toMatch(/^\d+(\.\d+)*/);
  });
});
