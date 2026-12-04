---
paths:
  - "**/hpcperfstats/site/frontend/package.json"
  - "**/hpcperfstats/site/frontend/src/bokehInit.ts"
  - "**/hpcperfstats/site/frontend/src/bokehjs-bundle.ts"
  - "**/pyproject.toml"
  - "**/test_bokeh*.py"
  - ".claude/rules/**/bokeh*.md"
  - "hpcperfstats/site/frontend/package.json"
  - "hpcperfstats/site/lib/machine/tests/test_bokeh*.py"
  - "hpcperfstats/site/lib/machine/tests/test_bokeh*/**/*.py"
---
# Bokeh JS/Python version sync

Bokeh JS/Python version sync and bump checklist for `@bokeh/bokehjs` (no patch-package)

The SPA bundles **stock** **`@bokeh/bokehjs`** from npm (no `patch-package` vendor overrides). Embed timing mitigations live in app code: **`patch-resize-observer-for-bokeh.js`**, **`BokehEmbed`** viewport gating, and post-`Document.idle` settle (see **`bokeh-layout-surface-split.mdc`**).

**Load path (3.10+):** do **not** `import("@bokeh/bokehjs")` (package `main` = `build/js/lib/bokeh.js`). That entry uses **bare** internal imports (`main`, `api/main`, `models/.../main`) instead of relative `./…` paths used through 3.9.x; Next/Turbopack cannot resolve them.

**Registration / single module graph (mandatory):** do **not** let Turbopack bundle Bokeh sources at all. `export *` / side-effect imports from `build/js/lib/**` **and** importing prebuilt `bokeh.esm.min.js` still rewrite the graph under Turbopack and split `default_resolver`, so `embed_item` reports **`could not resolve type 'Grid'`** / **`DocumentConfig`**. **`scripts/sync-bokeh-vendor.mjs`** copies stock **`build/js/bokeh.min.js`** (UMD) to **`public/vendor/bokeh.<content hash>.min.js`** (first 16 hex of its sha256, like Next chunk names, so `/static/` stays immutable and any Bokeh change gets a new URL) and writes the name to the generated, gitignored **`src/config/bokeh-vendor.ts`** (`BOKEH_VENDOR_FILE`); **`bokehjs-bundle.ts`** injects `/static/frontend/vendor/${BOKEH_VENDOR_FILE}` via `loadBokehRuntime()`. Never load an unversioned `vendor/bokeh.min.js`. **`bokehInit` / smoke must call `loadBokehRuntime()`** (not `mod.default` from an ESM import). Lock with `scripts/bokehjs-bundle-entry.test.ts`. Keep Playwright `_FAILURE_SUBSTRINGS` including **`could not resolve type`**.

`bokehInit.ts` and `app/bokeh-playwright-smoke/` must use that loader.

**npm graph (3.10+):** `@bokeh/bokehjs` depends on **`slickgrid@^5.19`** (not deprecated `@bokeh/slickgrid`). Do **not** add `slickgrid` as a direct app dependency unless install cannot resolve it transitively. Keep **`overrides.dompurify`** at the floor listed in `docs/reference/security-posture.md` (Frontend controls; satisfies Bokeh's `^3.3.0`). After `npm install`, confirm the lockfile has **one** grid package and `npm audit` is clean (or the residual is an open item on that page).

If Bokeh regressions reappear in the browser console after upgrades, prefer fixing **`json_item`** contracts / React embed timing first; reintroducing a **`patch-package`** patch is a last resort (document why and keep **`postinstall`** + `patches/` in sync).

## Python-side runtime shim (free-threaded pipeline) — re-verify on every bump

`hpcperfstats/analysis/metrics/lib/plot/bokeh_validation_patch.py` monkeypatches one Bokeh internal at import (installed by `update_metrics.py` **before** any `bokeh.models` import, and first in `hpcperfstats/analysis/metrics/lib/plot/__init__.py`):

| Patched | Why (hpcperfstats-dev, 3.14t, Bokeh 3.10.1, 2026-10-31) |
|---------|------|
| `bokeh.core.property.validation.validate` / `bases.validation_on` (**fixed upstream in Bokeh 3.10.2**, shim removed 2026-11-25) | Through 3.10.1 stock `validate()` wrote the **class attribute** `Property._should_validate` per `HasProps._initialize`, invalidating the type cache of `Property` and its subclasses under the interpreter-wide type lock; after 1000 writes every Bokeh property lookup was uncacheable (metrics pool flat at 1.4-1.7 jobs/min). 3.10.2 keeps the override in a `ContextVar` (`bases._validation_override`) plus `set_validation_default`; stock Bokeh handles it now. |
| `bokeh.core.property.descriptors.PropertyDescriptor.is_unstable` | Stock version runs two `import` statements per call; on the FT build every import takes the shared `sys.modules` dict lock (34% of contended lock acquisitions at 28 threads). Shim resolves `FunctionType` / `InstanceDefault` once. |

**On every `bokeh==` bump, in the same task:**

1. `grep -rn "_should_validate\|_validation_override\|def is_unstable" <site-packages>/bokeh/` — a returning class-attribute write (`_should_validate`) means the validation patch must come back; a moved/renamed `InstanceDefault` breaks the shim at import; `is_unstable` without per-call imports means the shim can be deleted.
2. Run `hpcperfstats/analysis/metrics/tests/test_bokeh_validation_patch.py` (upstream: no class write inside `validate(False)`, per-thread isolation, `set_validation_default` honoured; shim: hoisted `is_unstable` parity, fresh-interpreter ordering before `bokeh.models`).
3. Inside the FT image, re-run the version-tag probe: `tp_versions_used` of `bokeh.core.property.bases.Property` must stay far below 1000 after importing `update_metrics` and a prewarm (`test_runs/scaling/type_version_scan.py` style; offsets 400/426 are for the 3.14t `PyTypeObject` layout and move with CPython bumps).
4. If upstream Bokeh fixes either site, delete the corresponding patch function, keep the import-order contract, and record the fixed version here.

## Single-version sync (one table)

| Location | What to sync |
|----------|----------------|
| `hpcperfstats/site/frontend/package.json` | `@bokeh/bokehjs` **exact** version (not `^`) |
| `pyproject.toml` | `bokeh==X.Y.Z` (Python `json_item` / figures must match JS embed major.minor.patch policy) |
| `hpcperfstats/site/lib/machine/job_plot_artifacts.py` | Fingerprint includes `bokeh.__version__` — expect artifact churn / cache behavior on bump |
| `hpcperfstats/site/lib/machine/tests/test_bokeh_job_list_embed_browser_e2e.py` | `_BOKEH_CDN_JS` jsDelivr pin for `@bokeh/bokehjs@X.Y.Z` |
| `hpcperfstats/site/frontend/test/fixtures/bokeh-*.json` | Regenerate if serialized `json_item` / doc schema changes (per `web-pages-e2e-test-maintenance.mdc`) |
| `hpcperfstats/site/frontend/src/bokehjs-bundle.ts` | `loadBokehRuntime()` → UMD script `/static/frontend/vendor/${BOKEH_VENDOR_FILE}` (do **not** import `build/js/lib/**` or `bokeh.esm.min.js` under Turbopack) |
| `hpcperfstats/site/frontend/scripts/sync-bokeh-vendor.mjs` | Copy `@bokeh/bokehjs` `bokeh.min.js` → `public/vendor/bokeh.<content hash>.min.js` and write `src/config/bokeh-vendor.ts` (wired from `write-site-identity.mjs`) |
| `hpcperfstats/site/frontend/src/bokehInit.ts` / `patch-resize-observer-for-bokeh.ts` | Load via `loadBokehRuntime()`; re-validate embed + ResizeObserver after upgrades |

## Workflow (bump checklist)

1. Bump **`@bokeh/bokehjs`** and **`bokeh==…`** together per the table above (exact npm pin).
2. `cd hpcperfstats/site/frontend && npm ci` (or `npm install`). Confirm lockfile: `slickgrid` 5.x present, **no** `@bokeh/slickgrid`, `npm audit` clean or documented.
3. Prefer **`sync-bokeh-vendor` + `loadBokehRuntime()`** (UMD script tag). Do not reintroduce `import("@bokeh/bokehjs")`, `export *` from `build/js/lib/**`, or Turbopack imports of `bokeh.esm.min.js` in app/smoke — duplicate `base` / missing model registration.
4. `npm run build` (full export; syncs vendor via `write-site-identity`) → fix load-path breaks (includes `app/bokeh-playwright-smoke/` for Playwright regression). Production Docker/redeploy uses **`npm run build:prod`** (`frontend-prod-test-build-boundary.mdc`). Confirm **`out/vendor/bokeh.<content hash>.min.js`** (then static copy) exists and is the only Bokeh file there.
5. `npm test -- --run` (Vitest), including `bokehjs-bundle-entry` (UMD vendor assert) + Bokeh embed tests.
6. `pytest hpcperfstats/site/lib/machine/tests/test_bokeh_job_list_embed_browser_e2e.py` (Playwright + CDN Bokeh; see below). For the **third** (Next-bundle) test, run **`npm run build`** first or that test skips. Confirm `_FAILURE_SUBSTRINGS` still includes **`could not resolve type`**.
7. Regenerate **`test/fixtures/bokeh-*.json`** if schema changes; update **`docs/how-to/develop/run-tests.md`** if workflow or commands change (`testing-doc-sync.mdc`).
8. Re-verify the **Python-side runtime shim** (section above): grep the new Bokeh for `_should_validate` / `is_unstable` sites, run `test_bokeh_validation_patch.py`, and confirm `Property` keeps its type version tag in the FT image.
## Playwright vs production bundle

`test_bokeh_job_list_embed_browser_e2e.py` loads Bokeh from **jsDelivr** at the same **version** as `package.json` for two tests, and a third serves the **Next static export** (`hpcperfstats_site/static/frontend/`) via `python3 -m http.server` so **`/static/frontend/bokeh-playwright-smoke/`** exercises the **same UMD vendor load path** as production (requires **`npm run build`** in `hpcperfstats/site/frontend` — or the third test skips). After Bokeh bumps, spot-check real pages (job list distributions, job detail plots) for console cleanliness if Vitest/Playwright are green.

## Overlap

- **`job-plot-artifacts-caching.mdc`** — fingerprints and artifact invalidation on Bokeh version changes.
- **`no-cdn-in-production.mdc`** — CDN only where explicitly test-only; production uses the bundled library.
- **`web-pages-e2e-test-maintenance.mdc`** — fixtures, `_BOKEH_CDN_JS`, and regeneration steps.
- **`bokeh-layout-surface-split.mdc`** — embed layout, `BokehEmbed`, ResizeObserver patch.
- **`frontend-prod-test-build-boundary.mdc`** — full `build` vs `build:prod` for smoke route.
- **`testing-doc-sync.mdc`** — keep `docs/how-to/develop/run-tests.md` aligned with npm commands.
