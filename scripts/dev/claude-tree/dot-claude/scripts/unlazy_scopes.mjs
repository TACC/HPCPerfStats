#!/usr/bin/env node
// List unlazy scopes under <root>/.unlazy/ with gate counts and a suggested lifecycle action
// (keep / retire / delete) per .claude/rules/unlazy-scope-lifecycle.md.
// Advisory only: it never moves or deletes anything.
//
//   node .claude/scripts/unlazy_scopes.mjs [--plans <dir>] [--days N] [--json] [<root>...]
//
// Default root: the project dir (CLAUDE_PROJECT_DIR, else the checkout that holds this
// .claude/scripts/ dir). Default plans dir: <project>/.plans. The unlazy skill lib is the one
// next to this script (.claude/skills/unlazy/scripts/lib); UNLAZY_LIB overrides it (tests).

import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const PROJECT = resolve(process.env.CLAUDE_PROJECT_DIR || join(HERE, "..", ".."));
const LIB = process.env.UNLAZY_LIB || join(HERE, "..", "skills", "unlazy", "scripts", "lib");
const { listScopes, scopeFiles, scopeRoot, parseGates, gateState } =
  await import(pathToFileURL(join(LIB, "gates.mjs")).href);

const args = process.argv.slice(2);
const opt = (name, fallback) => {
  const i = args.indexOf(name);
  if (i === -1) return fallback;
  const value = args[i + 1];
  args.splice(i, 2);
  return value;
};
const plansDir = opt("--plans", join(PROJECT, ".plans"));
const days = Number(opt("--days", "14"));
const asJson = args.includes("--json");
const roots = args.filter((a) => a !== "--json");
if (!roots.length) roots.push(PROJECT);

// scope name -> { any: bool, open: bool } from `.unlazy/<scope>` references in live plans.
function planRefs() {
  const refs = new Map();
  if (!existsSync(plansDir)) return refs;
  for (const name of readdirSync(plansDir).filter((n) => n.endsWith(".plan.md"))) {
    const text = readFileSync(join(plansDir, name), "utf8");
    const open = /^\s+status:\s*(pending|in_progress)\b/m.test(text);
    for (const m of text.matchAll(/\.unlazy\/([A-Za-z0-9][A-Za-z0-9._-]*)/g)) {
      const cur = refs.get(m[1]) || { any: false, open: false };
      refs.set(m[1], { any: true, open: cur.open || open });
    }
  }
  return refs;
}

function newestMtime(dir) {
  let newest = 0;
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name);
    newest = Math.max(newest, entry.isDirectory() ? newestMtime(path) : statSync(path).mtimeMs);
  }
  return newest;
}

const refs = planRefs();
const cutoff = Date.now() - days * 86400000;
const rows = [];
for (const root of roots) {
  for (const scope of listScopes(root)) {
    const dir = scopeRoot(root, scope);
    const counts = {};
    for (const file of scopeFiles(root, scope)) {
      const doc = parseGates(readFileSync(file, "utf8"));
      if (doc.errors.length) counts.invalid = (counts.invalid || 0) + 1;
      for (const gate of doc.gates) {
        const state = gateState(gate, doc.abandoned).replace("unmet-no-evidence", "unmet");
        counts[state] = (counts[state] || 0) + 1;
      }
    }
    const bound = existsSync(join(dir, "session"));
    const recent = newestMtime(dir) >= cutoff;
    const ref = refs.get(scope) || { any: false, open: false };
    const open = Boolean(counts.unmet || counts.invalid);
    const hasGates = Object.keys(counts).length > 0;
    let action, why;
    if (bound) [action, why] = ["keep", "bound to a session"];
    else if (ref.open) [action, why] = ["keep", "referenced by a plan with open todos"];
    else if (recent && hasGates) [action, why] = ["keep", "touched in the last " + days + " days"];
    else if (open) [action, why] = ["retire", "unmet or invalid gates (unfinished work)"];
    else if (ref.any) [action, why] = ["retire", "evidence referenced by a plan"];
    else [action, why] = ["delete", hasGates ? "closed, unreferenced" : "no gate ledger"];
    rows.push({ root, scope, counts, action, why });
  }
}

if (asJson) console.log(JSON.stringify(rows, null, 2));
else for (const r of rows) {
  const c = Object.entries(r.counts).map(([k, v]) => k + "=" + v).join(",") || "-";
  console.log([r.action, join(r.root, ".unlazy", r.scope), c, r.why].join("\t"));
}
