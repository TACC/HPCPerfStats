---
paths:
  - "**/hpcperfstats/site/frontend/**"
  - "hpcperfstats/site/frontend/**"
---
# React / Next.js / TypeScript Frontend

Next.js App Router, TypeScript, TanStack Query, Orval, and RHF+Zod frontend standards

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

## Stack

- Next.js 16 App Router with `output: 'export'` (static export via Turbopack default bundler; nginx serves `/machine/` and `/pub/` shells). No custom Bokeh webpack loader - stock `@bokeh/bokehjs` bundles under Turbopack.
- Shadcn/ui + Tailwind CSS v4 - components in `src/components/ui/`; theme in `src/globals.css`; see `shadcn-ui-frontend.md`.
- Strict TypeScript - `strict: true` in `tsconfig.json`; avoid `any`; use generated OpenAPI types where available.
- TanStack Query - server state via Orval-generated hooks; do not add ad hoc `useEffect`+`fetch` for API data unless Orval lacks an endpoint.
- Orval 8 - client generated from committed `hpcperfstats/site/openapi/openapi.yaml`; Zod 4 response schemas use PascalCase exports (for example `HomeRetrieveResponse`); custom mutator in `src/api/fetch-mutator.ts` (credentials, CSRF, `ApiError` on non-2xx, 401 redirect).
- Parse boundary - success JSON validated in `parse-api-response.ts` / `response-schema-registry.ts`; views reach the API through thin hooks in `src/hooks/` that wrap the Orval client (`src/api/generated/**`), whose every request goes through `customFetch` in `src/api/fetch-mutator.ts`. Use `isDevEnvironment()` from `src/utils/is-dev-environment.ts` for dev-only logging - never raw `import.meta.env.DEV` (undefined in Next static export bundles). Validation failures throw `Error` messages that include `METHOD /api/path/` for operator diagnosis.
- VariableInfoLabel help - use Base UI `PopoverTrigger` `openOnHover` + `delay`/`closeDelay` for hover; click toggles pinned open with `modal={false}`. When pinned, call `details.cancel()` in `Popover` `onOpenChange` to ignore outside dismiss. Do not add custom debounced hover state that fights controlled `open`.
- Forms - React Hook Form + Zod schemas (`src/schemas/` or colocated `*-schema.ts`); mirror validation in Zod + drift tests.
- Bokeh - `'use client'` only; embed via `BokehEmbed`; load UMD via `bokehjs-bundle` / `loadBokehRuntime()` (do not Turbopack-import Bokeh lib/ESM); see `bokeh-layout-surface-split.md` and `bokeh-version-and-vendor-patch-upgrade.md`.

## Conventions

- Components: PascalCase `.tsx` under `src/components/` or `src/views/`.
- Non-components: kebab-case `.ts` under `src/utils/`, `src/hooks/`.
- App routes: `app/machine/**`, `app/pub/**`; dynamic client routing uses catch-all `[[...slug]]` with client pathname/slug view selection (`useMachineRouteParams()` in `src/hooks/use-machine-route-params.ts`).
- `/machine/**` views must read flat route params from `useMachineRouteParams().flatParams`, not raw `useParams()` legacy keys.
- Tests: colocated `*.test.ts(x)` or `src/views/__tests__/`; Vitest + RTL + jest-axe for page shells.
- Create unittests for all new code and any existing code that is missing unittests. Follow `testing-best-practices.md` for layer selection (Vitest/RTL unit vs Playwright E2E), colocation (`*.test.jsx` beside source), drift guards, and refactor-for-testability.
- All pages must have a mobile view.

Naming Conventions
- Use kebab-case for directories.
- Use camelCase for variables and functions.
- Use PascalCase for components.
- File names for components must be in PascalCase. Non-component frontend files must use kebab-case.
- Prefix component names with their type (e.g. ButtonAccount.jsx and ButtonSignin.jsx, CardAnalyticsMain.jsx and CardAnalyticsData.jsx, etc.)

## Incremental adoption (this repository)

See `frontend-naming-incremental.md` for the canonical table of legacy SPA files mapped to `Page*` filenames and the guardrails for those renames. For any other short-named component, apply the same discipline when touched: align naming and structure within the task scope (component + imports + tests), and do not perform broad repo-wide renames unless explicitly requested.

## Bokeh plots in the SPA

- Use `BokehEmbed` for every Bokeh `json_item` from the API; do not call `Bokeh.embed.embed_item` directly from page components unless there is a documented exception.
- Respect viewport deferral and post-idle settle defaults documented in `bokeh-layout-surface-split.md`. Override `deferEmbedUntilVisible` / `intersectionRootMargin` / `embedSettleAfterIdleMs` only when necessary.

## CSP when adding network dependencies

- Whenever a React/JavaScript/HTML page is touched, review CSP impacts and update CSP minimally:
  - Add only the specific origins required, scoped to the correct directive (`script-src`, `style-src`, `font-src`, `img-src`, `connect-src`, etc.).
  - Do not add broad allowlists like `*`, `https:`, or entire CDNs unless unavoidable; prefer self-hosting or nonces/hashes when feasible.
  - Prefer CSP Report-Only first, then enforce once reports are clean.

When introducing new third-party scripts or API hosts, extend CSP by the smallest directive necessary (`connect-src`, `script-src`, etc.); do not add `*` or bare `https:` allowlists. Update Django/CSP configuration under `hpcperfstats/site/` in the same task as the frontend change.

Asset CDNs (scripts, bundled stylesheets that pull fonts from a vendor URL, webfonts): do not add new CDN origins in production. Self-host or bundle from `npm` per `no-cdn-in-production.md`. Use `connect-src` only for intentional API hosts, not for loading JS/CSS/fonts from `cdn.*`, `jsdelivr`, `unpkg`, etc., in user-facing pages.

## API changes

When Django API shapes or routes change:

1. Regenerate `openapi.yaml` (`manage.py spectacular --file … --format openapi`).
2. Run `npm run generate:api` in frontend.
3. Fix drift test `test_openapi_schema_drift.py`.
4. See `openapi-orval-sync.md`.

## Overlap

- `openapi-orval-sync.md` - OpenAPI commit + Orval regen workflow.
- `frontend-stack-wiring-contract.md` - view -> thin hook -> registry wiring and route tests.
- `shadcn-ui-frontend.md`, `bokeh-layout-surface-split.md`, `no-cdn-in-production.md`, `testing-best-practices.md`.
