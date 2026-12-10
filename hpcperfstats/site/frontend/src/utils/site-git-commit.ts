/** GitHub tree URLs for the staff actions menu (baked SITE_GIT_COMMIT). */

export const GITHUB_TREE_BASE = "https://github.com/TACC/HPCPerfStats/tree/";

export function isDisplayableGitCommit(value: string | undefined | null): boolean {
  const v = (value ?? "").trim();
  return /^[0-9a-f]{7,40}$/i.test(v);
}

export function shortGitCommitLabel(fullSha: string): string {
  return fullSha.trim().slice(0, 7).toLowerCase();
}

export function gitCommitMenuLabel(fullSha: string): string {
  return `Current github commit: ${shortGitCommitLabel(fullSha)}`;
}

export function gitCommitHref(fullSha: string): string {
  return `${GITHUB_TREE_BASE}${fullSha.trim().toLowerCase()}`;
}

/** A version without surrounding space or a leading `v` before a digit. */
function displayVersion(raw: string): string {
  return raw.trim().replace(/^v(?=\d)/i, "");
}

/**
 * Compare the leading dotted numbers of two versions (`2.10` > `2.9`,
 * `2.4.0` == `2.4`, suffixes like `-ls4` ignored).
 * Returns the sign of `a - b`, or null when either has no leading number.
 */
function compareVersions(a: string, b: string): number | null {
  const parse = (raw: string) =>
    displayVersion(raw).match(/^\d+(?:\.\d+)*/)?.[0].split(".").map(Number) ?? [];
  const left = parse(a);
  const right = parse(b);
  if (!left.length || !right.length) return null;
  for (let i = 0; i < Math.max(left.length, right.length); i += 1) {
    const diff = (left[i] ?? 0) - (right[i] ?? 0);
    if (diff !== 0) return Math.sign(diff);
  }
  return 0;
}

/**
 * Staff menu lines under the commit link, from the newest version tag, the
 * commits past it and the code version (pyproject.toml):
 * - code version equal to the tag: `Version 2.4` alone
 * - otherwise `Version 2.4 +1204 commits` (`Version 2.4` when built on the
 *   tag), then `3.0 candidate` when the code version is higher than the tag.
 * Empty when no version tag was baked.
 */
export function staffBuildLines(
  tag: string,
  commitsSinceTag: number,
  codeVersion: string,
): string[] {
  const version = displayVersion(tag);
  if (!version) return [];
  const codeVsTag = compareVersions(codeVersion, tag);
  const commits = `+${commitsSinceTag} ${commitsSinceTag === 1 ? "commit" : "commits"}`;
  const lines = [
    codeVsTag !== 0 && commitsSinceTag > 0 ? `Version ${version} ${commits}` : `Version ${version}`,
  ];
  if (codeVsTag === 1) lines.push(`${displayVersion(codeVersion)} candidate`);
  return lines;
}

/** `<meta name="hpcperfstats-build">` content: the baked commit, or `unknown` when unset. */
export function siteBuildMetaContent(commit: string): string {
  return commit.trim() || "unknown";
}
