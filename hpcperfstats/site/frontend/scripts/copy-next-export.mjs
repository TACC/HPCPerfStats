import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

/** Next static export dirs omitted from production deploy (Playwright / test-only routes). */
export const PRODUCTION_EXCLUDED_EXPORT_DIRS = ["bokeh-playwright-smoke"];

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendRoot = path.resolve(__dirname, "..");
const outDir = path.join(frontendRoot, "out");
const targetDir = path.resolve(frontendRoot, "../hpcperfstats_site/static/frontend");

const INLINE_SCRIPT_RE = /<script\b(?![^>]*\bsrc\s*=)[^>]*>([\s\S]*?)<\/script>/gi;
const INLINE_STYLE_RE = /<style\b[^>]*>([\s\S]*?)<\/style>/gi;
const STYLE_ATTR_RE = /\sstyle\s*=\s*(["'])([\s\S]*?)\1/gi;
/** Directives the CSP spec ignores (with a console error) in a `<meta http-equiv>` policy. */
const META_UNSUPPORTED_CSP_DIRECTIVES = ["frame-ancestors", "report-uri", "report-to", "sandbox"];
/** Directives browsers ignore (with a console warning) in a Content-Security-Policy-Report-Only header. */
const REPORT_ONLY_UNSUPPORTED_CSP_DIRECTIVES = ["sandbox", "upgrade-insecure-requests"];
/** Private SPA CSP include basenames: enforcing (validation only) and Report-Only (nginx-included). */
export const SPA_CSP_INCLUDE_NAMES = [
  "nginx-csp-machine.inc",
  "nginx-csp-machine-report-only.inc",
  "nginx-csp-pub.inc",
  "nginx-csp-pub-report-only.inc",
];

/**
 * @param {string} content
 * @returns {string}
 */
export function sha256CspHash(content) {
  const digest = crypto.createHash("sha256").update(content, "utf8").digest("base64");
  return `'sha256-${digest}'`;
}

/**
 * @param {string} html
 * @returns {{ scriptHashes: string[], styleHashes: string[], styleAttrHashes: string[] }}
 */
export function extractInlineCspHashesFromHtml(html) {
  const scriptHashes = new Set();
  const styleHashes = new Set();
  const styleAttrHashes = new Set();

  for (const match of html.matchAll(INLINE_SCRIPT_RE)) {
    scriptHashes.add(sha256CspHash(match[1]));
  }
  for (const match of html.matchAll(INLINE_STYLE_RE)) {
    styleHashes.add(sha256CspHash(match[1]));
  }
  for (const match of html.matchAll(STYLE_ATTR_RE)) {
    styleAttrHashes.add(sha256CspHash(match[2]));
  }

  return {
    scriptHashes: [...scriptHashes].sort(),
    styleHashes: [...styleHashes].sort(),
    styleAttrHashes: [...styleAttrHashes].sort(),
  };
}

/**
 * @param {string} rootDir
 * @returns {string[]}
 */
function listHtmlFiles(rootDir) {
  /** @type {string[]} */
  const files = [];
  if (!fs.existsSync(rootDir)) {
    return files;
  }
  const stack = [rootDir];
  while (stack.length) {
    const current = stack.pop();
    if (!current) {
      continue;
    }
    for (const entry of fs.readdirSync(current, { withFileTypes: true })) {
      const full = path.join(current, entry.name);
      if (entry.isDirectory()) {
        stack.push(full);
        continue;
      }
      if (entry.isFile() && entry.name.endsWith(".html")) {
        files.push(full);
      }
    }
  }
  return files.sort();
}

/**
 * @param {string} rootDir
 * @returns {{ scriptHashes: string[], styleHashes: string[], styleAttrHashes: string[] }}
 */
export function collectInlineCspHashes(rootDir) {
  const scriptHashes = new Set();
  const styleHashes = new Set();
  const styleAttrHashes = new Set();
  for (const file of listHtmlFiles(rootDir)) {
    const html = fs.readFileSync(file, "utf8");
    const extracted = extractInlineCspHashesFromHtml(html);
    for (const hash of extracted.scriptHashes) {
      scriptHashes.add(hash);
    }
    for (const hash of extracted.styleHashes) {
      styleHashes.add(hash);
    }
    for (const hash of extracted.styleAttrHashes) {
      styleAttrHashes.add(hash);
    }
  }
  return {
    scriptHashes: [...scriptHashes].sort(),
    styleHashes: [...styleHashes].sort(),
    styleAttrHashes: [...styleAttrHashes].sort(),
  };
}

/**
 * @param {{
 *   scriptHashes?: string[],
 *   styleHashes?: string[],
 *   styleAttrHashes?: string[],
 *   allowUnsafeEval?: boolean,
 *   allowBokehStyleInline?: boolean,
 *   meta?: boolean,
 *   reportOnly?: boolean,
 * }} options `meta` drops directives a `<meta>` CSP cannot carry; SPA
 *   framing is enforced by the nginx X-Frame-Options header instead.
 *   `reportOnly` drops directives a Report-Only header ignores (keeps
 *   `report-uri` and `frame-ancestors`).
 * @returns {string}
 */
export function buildCspPolicy({
  scriptHashes = [],
  styleHashes = [],
  styleAttrHashes = [],
  allowUnsafeEval = false,
  allowBokehStyleInline = false,
  meta = false,
  reportOnly = false,
} = {}) {
  const scriptParts = ["'self'", ...scriptHashes];
  if (allowUnsafeEval) {
    scriptParts.push("'unsafe-eval'");
  }
  /** @type {string[]} */
  let styleParts;
  if (allowBokehStyleInline) {
    // CSP3: style hashes disable 'unsafe-inline'; omit them for Bokeh embeds.
    styleParts = ["'self'", "'unsafe-inline'"];
  } else {
    styleParts = ["'self'", ...styleHashes];
    if (styleAttrHashes.length) {
      styleParts.push("'unsafe-hashes'", ...styleAttrHashes);
    }
  }
  return [
    "default-src 'self'",
    "base-uri 'self'",
    "object-src 'none'",
    "frame-ancestors 'self'",
    "form-action 'self'",
    "img-src 'self' data:",
    "font-src 'self' data:",
    `style-src ${styleParts.join(" ")}`,
    `script-src ${scriptParts.join(" ")}`,
    "connect-src 'self'",
    "upgrade-insecure-requests",
    "report-uri /csp-report/",
  ]
    .filter((d) => {
      const name = d.split(" ")[0];
      return (
        !(meta && META_UNSUPPORTED_CSP_DIRECTIVES.includes(name)) &&
        !(reportOnly && REPORT_ONLY_UNSUPPORTED_CSP_DIRECTIVES.includes(name))
      );
    })
    .join("; ");
}

/**
 * @param {{
 *   scriptHashes?: string[],
 *   styleHashes?: string[],
 *   styleAttrHashes?: string[],
 *   allowUnsafeEval?: boolean,
 *   allowBokehStyleInline?: boolean,
 *   reportOnly?: boolean,
 * }} options `reportOnly` emits Content-Security-Policy-Report-Only.
 * @returns {string}
 */
export function buildNginxCspInclude(options = {}) {
  const policy = buildCspPolicy(options);
  const header = options.reportOnly
    ? "Content-Security-Policy-Report-Only"
    : "Content-Security-Policy";
  return `add_header ${header} "${policy}" always;\n`;
}

const CSP_META_RE =
  /<meta\s+http-equiv=(['"])Content-Security-Policy\1[^>]*>\s*/gi;

/**
 * @param {string} html
 * @param {string} policy
 * @returns {string}
 */
export function injectCspMetaIntoHtml(html, policy) {
  const cleaned = html.replace(CSP_META_RE, "");
  const attr = policy.replaceAll("&", "&amp;").replaceAll('"', "&quot;");
  const meta = `<meta http-equiv="Content-Security-Policy" content="${attr}">`;
  const headMatch = cleaned.match(/<head([^>]*)>/i);
  if (headMatch && headMatch.index != null) {
    const insertAt = headMatch.index + headMatch[0].length;
    return cleaned.slice(0, insertAt) + meta + cleaned.slice(insertAt);
  }
  return meta + cleaned;
}

/**
 * Embed per-document CSP meta into every HTML file under frontendRoot.
 * @param {string} frontendRoot
 * @returns {number}
 */
export function injectCspMetaIntoFrontendTree(frontendRoot) {
  let updated = 0;
  for (const full of listHtmlFiles(frontendRoot)) {
    const raw = fs.readFileSync(full, "utf8");
    const withoutMeta = raw.replace(CSP_META_RE, "");
    const hashes = extractInlineCspHashesFromHtml(withoutMeta);
    const rel = path.relative(frontendRoot, full).split(path.sep).join("/");
    const allowUnsafeEval =
      rel === "machine" ||
      rel.startsWith("machine/") ||
      rel === "pub" ||
      rel.startsWith("pub/");
    const policy = buildCspPolicy({
      ...hashes,
      allowUnsafeEval,
      allowBokehStyleInline: allowUnsafeEval,
      meta: true,
    });
    const next = injectCspMetaIntoHtml(withoutMeta, policy);
    if (next !== raw) {
      fs.writeFileSync(full, next, "utf8");
      updated += 1;
    }
  }
  return updated;
}

/**
 * @param {string} htmlRoot Directory containing machine/ and pub/ HTML trees
 * @param {string} outDir Private directory for nginx-csp-*.inc (NOT under static/)
 */
export function writeNginxCspIncludes(htmlRoot, outDir = htmlRoot) {
  fs.mkdirSync(outDir, { recursive: true });
  for (const seg of ["machine", "pub"]) {
    const hashes = collectInlineCspHashes(path.join(htmlRoot, seg));
    for (const [suffix, reportOnly] of [
      ["", false],
      ["-report-only", true],
    ]) {
      fs.writeFileSync(
        path.join(outDir, `nginx-csp-${seg}${suffix}.inc`),
        buildNginxCspInclude({
          ...hashes,
          allowUnsafeEval: true,
          allowBokehStyleInline: true,
          reportOnly,
        }),
        "utf8",
      );
    }
  }
}

/** Private CSP artifact dir beside Django static/, never under STATIC_URL. */
export function defaultEdgeNginxCspDir(staticFrontendTarget = targetDir) {
  return path.resolve(staticFrontendTarget, "..", "..", "edge_nginx");
}

export function isProductionStaticCopy(argv = process.argv, env = process.env) {
  return env.HPCPERFSTATS_PRODUCTION_STATIC === "1" || argv.includes("--production");
}

export function copyRecursive(src, dest, { productionStatic = false } = {}) {
  if (!fs.existsSync(src)) {
    throw new Error(`copy-next-export: source missing: ${src}`);
  }
  const stat = fs.statSync(src);
  if (stat.isDirectory()) {
    fs.mkdirSync(dest, { recursive: true });
    for (const entry of fs.readdirSync(src)) {
      if (productionStatic && PRODUCTION_EXCLUDED_EXPORT_DIRS.includes(entry)) {
        continue;
      }
      copyRecursive(path.join(src, entry), path.join(dest, entry), { productionStatic });
    }
    return;
  }
  fs.mkdirSync(path.dirname(dest), { recursive: true });
  fs.copyFileSync(src, dest);
}

export function runCopyNextExport({
  out = outDir,
  target = targetDir,
  productionStatic = isProductionStaticCopy(),
  edgeNginxDir = defaultEdgeNginxCspDir(target),
} = {}) {
  if (!fs.existsSync(out)) {
    throw new Error("copy-next-export: run `next build` first — out/ not found");
  }
  if (fs.existsSync(target)) {
    fs.rmSync(target, { recursive: true, force: true });
  }
  const skipped = productionStatic ? [...PRODUCTION_EXCLUDED_EXPORT_DIRS] : [];
  copyRecursive(out, target, { productionStatic });
  // Never publish nginx config into the public static/frontend tree.
  for (const name of SPA_CSP_INCLUDE_NAMES) {
    const leaked = path.join(target, name);
    if (fs.existsSync(leaked)) {
      fs.rmSync(leaked, { force: true });
    }
  }
  // Per-document CSP meta travels with HTML (avoids stale nginx hash headers).
  injectCspMetaIntoFrontendTree(target);
  writeNginxCspIncludes(target, edgeNginxDir);
  return {
    out,
    target,
    edgeNginxDir,
    mode: productionStatic ? "production" : "full",
    skipped,
  };
}

const isDirectRun =
  process.argv[1] && path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url));

if (isDirectRun) {
  try {
    const productionStatic = isProductionStaticCopy();
    const { out, target, edgeNginxDir, mode, skipped } = runCopyNextExport({
      productionStatic,
    });
    for (const entry of skipped) {
      if (fs.existsSync(path.join(out, entry))) {
        console.log(`copy-next-export: skipping production-excluded dir ${entry}/`);
      }
    }
    console.log(`copy-next-export (${mode}): copied ${out} → ${target}`);
    console.log(
      `copy-next-export: wrote edge CSP includes under ${edgeNginxDir} (not under static/)`,
    );
  } catch (err) {
    console.error(err instanceof Error ? err.message : err);
    process.exit(1);
  }
}
