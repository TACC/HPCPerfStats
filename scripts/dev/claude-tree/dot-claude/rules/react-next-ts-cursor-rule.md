---
paths:
  - "**/hpcperfstats/site/frontend/**"
  - "hpcperfstats/site/frontend/**"
---
# React / Next.js / TypeScript Frontend

Next.js App Router, TypeScript, TanStack Query, Orval, and RHF+Zod frontend standards

**Activation:** triggered when editing `hpcperfstats/site/frontend/**`.

## Stack

- **Next.js 16 App Router** with `output: 'export'` (static export via **Turbopack** default bundler; nginx serves `/machine/` and `/pub/` shells). No custom Bokeh webpack loader — stock `@bokeh/bokehjs` bundles under Turbopack.
- **Shadcn/ui + Tailwind CSS v4** — components in `src/components/ui/`; theme in `src/globals.css`; see **`shadcn-ui-frontend.mdc`**.
- **Strict TypeScript** — `strict: true` in `tsconfig.json`; avoid `any`; use generated OpenAPI types where available.
- **TanStack Query** — server state via Orval-generated hooks; do not add ad hoc `useEffect`+`fetch` for API data unless Orval lacks an endpoint.
- **Orval 8** — client generated from committed `hpcperfstats/site/openapi/openapi.yaml`; Zod 4 response schemas use **PascalCase** exports (for example `HomeRetrieveResponse`); custom mutator in `src/api/fetch-mutator.ts` (credentials, CSRF, `ApiError` on non-2xx, 401 redirect).
- **Parse boundary** — success JSON validated in `parse-api-response.ts` / `response-schema-registry.ts`; views reach the API through thin hooks in `src/hooks/` that wrap the Orval client (`src/api/generated/**`), whose every request goes through `customFetch` in `src/api/fetch-mutator.ts`. Use `isDevEnvironment()` from `src/utils/is-dev-environment.ts` for dev-only logging — never raw `import.meta.env.DEV` (undefined in Next static export bundles). Validation failures throw `Error` messages that include `METHOD /api/path/` for operator diagnosis.
- **VariableInfoLabel help** — use Base UI `PopoverTrigger` `openOnHover` + `delay`/`closeDelay` for hover; click toggles pinned open with `modal={false}`. When pinned, call `details.cancel()` in `Popover` `onOpenChange` to ignore outside dismiss. Do not add custom debounced hover state that fights controlled `open`.
- **Forms** — React Hook Form + Zod schemas (`src/schemas/` or colocated `*-schema.ts`); mirror validation in Zod + drift tests.
- **Bokeh** — `'use client'` only; embed via `BokehEmbed`; load UMD via `bokehjs-bundle` / `loadBokehRuntime()` (do not Turbopack-import Bokeh lib/ESM); see **`bokeh-layout-surface-split.mdc`** and **`bokeh-version-and-vendor-patch-upgrade.mdc`**.

## Conventions

- Components: PascalCase `.tsx` under `src/components/` or `src/views/`.
- Non-components: kebab-case `.ts` under `src/utils/`, `src/hooks/`.
- App routes: `app/machine/**`, `app/pub/**`; dynamic client routing uses catch-all `[[...slug]]` with **client pathname/slug** view selection (`useMachineRouteParams()` in `src/hooks/use-machine-route-params.ts`).
- `/machine/**` views must read flat route params from `useMachineRouteParams().flatParams`, not raw `useParams()` legacy keys.
- Tests: colocated `*.test.ts(x)` or `src/views/__tests__/`; Vitest + RTL + jest-axe for page shells.

## API changes

When Django API shapes or routes change:

1. Regenerate `openapi.yaml` (`manage.py spectacular --file … --format openapi`).
2. Run `npm run generate:api` in frontend.
3. Fix drift test `test_openapi_schema_drift.py`.
4. See **`openapi-orval-sync.mdc`**.

## Overlap

- **`openapi-orval-sync.mdc`** — OpenAPI commit + Orval regen workflow.
- **`frontend-stack-wiring-contract.mdc`** — view → thin hook → registry wiring and route tests.
- **`shadcn-ui-frontend.mdc`**, **`bokeh-layout-surface-split.mdc`**, **`no-cdn-in-production.mdc`**, **`testing-best-practices.mdc`**.
