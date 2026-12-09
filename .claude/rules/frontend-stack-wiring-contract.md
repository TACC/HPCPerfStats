---
paths:
  - "**/hpcperfstats/site/frontend/app/**"
  - "**/hpcperfstats/site/frontend/scripts/audit-wire-drift.mts"
  - "**/hpcperfstats/site/frontend/src/api/fetch-mutator.ts"
  - "**/hpcperfstats/site/frontend/src/api/parse-api-response*"
  - "**/hpcperfstats/site/frontend/src/api/response-schema-registry.ts"
  - "**/hpcperfstats/site/frontend/src/components/**"
  - "**/hpcperfstats/site/frontend/src/hooks/**"
  - "**/hpcperfstats/site/frontend/src/utils/machine-route-params.ts"
  - "**/hpcperfstats/site/frontend/src/views/**"
  - "**/hpcperfstats/site/frontend/test/**"
  - "hpcperfstats/site/frontend/**"
  - "hpcperfstats/site/frontend/orval.config.ts"
  - "hpcperfstats/site/frontend/src/api/**"
  - "hpcperfstats/site/lib/machine/openapi_schema.py"
  - "hpcperfstats/site/lib/machine/openapi_serializers.py"
  - "hpcperfstats/site/lib/machine/tests/test_*/**/*openapi_wire_contract*.py"
  - "hpcperfstats/site/lib/machine/tests/test_*/**/*openapi_wire_contract*/**/*.py"
  - "hpcperfstats/site/lib/machine/tests/test_*openapi_wire_contract*.py"
  - "hpcperfstats/site/lib/machine/tests/test_*openapi_wire_contract*/**/*.py"
  - "hpcperfstats/site/openapi/**"
---
# Frontend Stack Wiring Contract

Keep SPA routing, thin hooks, Orval clients, and response-schema-registry wired together

Activation: when adding or changing SPA routes, views, thin hooks, Orval usage, or API validation boundaries.

## Stack layers (must stay connected)

```text
Django view Response
  → openapi_serializers.py + @extend_schema
  → openapi/openapi.yaml
  → npm run generate:api
       ├─ src/api/generated/**     (TanStack Query hooks)
       └─ src/api/generated-zod/** (Zod response schemas)
  → fetch-mutator.ts customFetch
  → parse-api-response.ts
  → response-schema-registry.ts
  → thin hook (src/hooks/use-*.ts)
  → view/component (src/views/**, src/components/**)
  → machine-route-client.tsx + machine-route-params.ts (routing)
```

Wire drift in any hop breaks runtime validation, stale UI, or untested routes. Fix upstream contracts first; do not bypass layers.

## Canonical view -> hook -> API map

Update this table mentally when adding surfaces. Each row must have all columns wired in the same task.

| View (`MachineRouteView`) | Thin hook(s) | Orval / API route(s) |
| --- | --- | --- |
| `search` | `useHomeOptions` | `GET /api/home/` |
| `jobList` | `useJobListQuery`, `useJobListFilterOptions`, `useJobListHistograms` | `GET /api/jobs/` (`include_filter_options=0` on critical path), `GET /api/jobs/filter_options/` (deferred header chips), `GET /api/jobs/histograms/batch/` (distributions default open / always fetch on JobList mount; Collapsible may collapse after first paint) |
| `jobDetail` | `useJobDetailQuery`, `useJobPlotsQuery` | `GET /api/jobs/{pk}/`, `GET /api/jobs/{pk}/plots/` |
| `typeDetail` | `useTypeDetailQuery` | `GET /api/jobs/{jid}/{typeName}/` |
| `hostDetail` | `useHostPlotQuery` | `GET /api/host_plot/` |
| `adminMonitor` | `useAdminMonitorSectionQuery` | `GET /api/admin_monitor/` |
| `jobMonitor` | `useJobMonitorQuery` | `GET /api/job_monitor/`, `GET /api/job_monitor/gpu/` |
| `powerEfficiency` | `usePowerEfficiencySection` | `GET /api/power_efficiency/` (`?section=` one of `summary`, `energy_efficiency`, `machine_use`, `precision`, `indicators`; `&days=`; `&bucket=auto\|day\|week\|month`), one request per section, chart sections fetched when opened |
| `pageApiKey` | `useUserApiKey` | `GET /api/user-api-key/`, `POST /api/user-api-key/rotate/` |

Shared chrome (layout, session, extended search) also uses `useHomeOptions`, session Orval hooks, and routes registered in `response-schema-registry.ts`.

## Law

1. Views consume thin hooks only - do not call `@/api/generated/**` directly from `src/views/**` except through a colocated thin hook in `src/hooks/`. API requests go through the Orval client only, whose mutator is `customFetch` in `src/api/fetch-mutator.ts`.
2. Thin hooks wrap Orval - map generated hook results to view-friendly `{ data, error, loading }` shapes; keep TanStack Query options in the hook, not the view. Loading flags must follow `interactive-ready-controls.md`: `initialLoading` (first paint), `tableBusy` / `sectionBusy` (stale-data refetch), scoped `optionsLoading` for secondary panels.
3. Routing is canonical - `/machine/**` views read `useMachineRouteParams().flatParams` and `view`; every new `MachineRouteView` needs `parseMachineSlug`, `matchMachineView` in `machine-route-client.tsx`, and a pathname test in `machine-route-client.test.tsx`.
4. Validation registry is mandatory - any JSON validated by `customFetch` must resolve in `response-schema-registry.ts` (exact key or dynamic matcher). Unregistered routes skip Zod and hide wire drift.
5. Tests mock at the same layer the view uses - view tests mock thin hooks (`@/hooks/use-*`); hook unit tests mock `@/api/generated/**`. Do not mock `fetch` or `customFetch` in view tests when a thin hook exists.
6. Shared test infra - use `renderWithProviders` and `configureNextNavigationFromPath` from `test/vitest/test-utils/` for route-aware views; use `bokeh-fixtures.ts` for Bokeh surfaces. Prod/test build boundaries - `frontend-prod-test-build-boundary.md`.

## Required actions (same task)

### New `/machine/**` view or route segment

1. Extend `MachineRouteView` + `parseMachineSlug` in `machine-route-params.ts` (and unit tests).
2. Add case to `matchMachineView` + import view in `machine-route-client.tsx`.
3. Add pathname case to `machine-route-client.test.tsx` (and `machine-route-params.test.ts` when slug parsing changes).
4. Wire thin hook(s) + view; add `src/views/__tests__/<View>.test.tsx` mocking hooks.
5. If the view fetches new JSON, complete `openapi-spa-wire-validation-contract.md` (OpenAPI, registry, wire tests).

### New or changed API consumed by SPA

1. `openapi-orval-sync.md` - regenerate `openapi.yaml` + `npm run generate:api`.
2. Register Zod in `response-schema-registry.ts` (exact or dynamic matcher aligned with Orval schema import).
3. Add or extend thin hook; migrate view to the hook if it called generated client directly.
4. `openapi-spa-wire-validation-contract.md` - Python wire contract + `parse-api-response.test.ts` case.
5. Add or update row in `scripts/audit-wire-drift.mts` for the same route + wire example.
6. Run `npx tsx scripts/audit-wire-drift.mts` (expect all aligned) and affected Vitest.
7. If adding tests under `app/**`, ensure `vitest.config.ts` `test.include` covers them.

### Hook signature or loading/error shape change

1. Update every importing view and component.
2. Update view tests and hook tests (`use-*.test.ts(x)`) in the same task.
3. Re-run Vitest for touched `src/views/__tests__/` and `src/hooks/`.

## Drift guards (run when touching wiring)

| Guard | Command / file |
| --- | --- |
| Registry route keys | `src/api/response-schema-registry.test.ts` |
| OpenAPI ↔ yaml | `pytest …/test_openapi_schema_drift.py` |
| Wire JSON ↔ Zod | `pytest …/test_*openapi_wire_contract*.py`, `parse-api-response.test.ts` |
| Full registry audit | `npx tsx scripts/audit-wire-drift.mts` |
| Route -> view | `machine-route-client.test.tsx`, `machine-route-params.test.ts` |
| Interactive-ready controls | `src/utils/interactive-ready-drift.test.ts` |

Keep `audit-wire-drift.mts` case list in sync with `EXACT_RESPONSE_SCHEMAS` and dynamic matchers in `response-schema-registry.ts`.

## Forbidden shortcuts

- Skipping `response-schema-registry.ts` because Orval generated the client.
- Weakening or bypassing `parseApiResponse` / Zod to silence validation errors.
- Reading legacy `useParams()` keys in views instead of `useMachineRouteParams().flatParams`.
- View tests that mock `@/api/generated/**` when the view imports a thin hook (tests pass but hook wiring regresses).
- Adding API data fetching with raw `fetch` or `useEffect` when Orval exposes the endpoint.

## SPA performance / manual-fetch hooks

- Unstable hook deps: Never pass inline array/object literals from views into manual-fetch hook dependency arrays (regression: `JobList` histogram refetch loop). Export stable module-level constants from the hook (`JOB_LIST_HISTOGRAM_METRICS`) or memoize in the view with `useMemo`.
- `searchParams` memo/effect deps: Use `useStableSearchParamsKey()` / `useStableURLSearchParams()` (or `searchParams.toString()` in dependency arrays), not the Next.js `searchParams` object reference. Enforced by `unstable-search-params-deps.test.ts`.
- `isFetching` / `jobsFetching` wait gates: When a manual-fetch hook only needs to wait until a sibling query is idle, keep that flag in a ref and poll/wait inside the effect. Do not put `isFetching` / `jobsFetching` in the effect dependency array (regression: Job List distribution remount loop when sort/page toggled `isFetching`). Effect deps stay filter identity / reload key / enabled.
- Stable Bokeh `item` refs: Do not replace React state holding Bokeh `json_item` payloads when the semantic plot fingerprint is unchanged (`useJobListHistograms` fingerprint skip; same idea as `jobPlotStatesEqual` in `useJobPlotsQuery`). New object identity forces `BokehEmbed` dispose + re-`embed_item`.
- Job Detail progressive plots: `mergeProgressiveJobPlotsState` must not re-mark any completed `JOB_PLOT_CONFIGS` kind as `loading` when a later `partial` omits that kind's item field. Equality uses semantic `fingerprintBokehJsonItem` (not weak `root_id`/`target_id` alone). Progressive polls are capped (`JOB_PLOTS_MAX_PROGRESSIVE_ATTEMPTS`); on cap set `plotsFetchFailed`, clear loading flags, keep last good items - `retryJobPlots` is the recovery path.
- `/pub/` expansion histograms: Job List hist fingerprint/`previewMode` fixes do not cover `/pub/`. `usePubExpansionPeriod` must sync `initialBlock` only when its fingerprint changes (keep prior block/item refs otherwise); `LazyExpansionHistogram` must set `previewMode` on multi-chart dashboard embeds (same law as Job List thumbs).
- Manual-fetch hooks (`useJobListHistograms`, `useJobPlotsQuery`, and similar `useEffect`+Orval retrieve patterns) must ship colocated `use-*.test.ts` with fetch/call-count guards (one wave per stable input; no refetch on benign rerender / `isFetching` flicker).
- Presentation-key strip inside secondary hooks: Manual-fetch secondary hooks whose request key must ignore sort/page/tab (`useJobListHistograms` and same-pattern secondaries) must call `stripPresentationParams` (or equivalent) inside the hook before serializing `paramsKey` and before building the Orval request - do not rely on the view alone (regression: Job List distributions regenerating on `order_by` when full `listApiParams` leaked into the hook).
- Bokeh embed chain: `BokehEmbed` uses sharded locks (`BOKEH_EMBED_LOCK_SHARDS`) and aborts in-flight work on unmount; avoid `deferEmbedUntilVisible={false}` for multiple simultaneous embeds unless user-gesture driven. Job-list histogram thumbs must not gate remount on plot-item identity (`thumbLayoutReady` depends on shell size / breakpoint only) and must not use `maximizeInContainer` on fixed-size backend thumbs.
- Parallel per-item `setState` in hooks must batch into one update after `Promise.all` (or equivalent) so parent views do not re-render in a loop while fetches are in flight.

## Overlap

- `end-to-end-feature-wiring-contract.md` - multi-layer backend + frontend feature changes.
- `openapi-orval-sync.md` - OpenAPI commit and Orval regen workflow.
- `openapi-spa-wire-validation-contract.md` - wire JSON vs OpenAPI vs Zod validation.
- `testing-best-practices.md` - RTL, mock layers, pre-merge matrix.
- `interactive-ready-controls.md` - hide/skeleton until ready; shown controls immediately interactive; URL scoped updates (filter identity vs presentation keys; every refetching view in the map must use `*Busy` / keepPreviousData and must not clear secondary UI on sort/page/tab).
- `web-pages-e2e-test-maintenance.md` - Playwright when user-visible flows change.
- `react-nextjs-frontend.md` - stack conventions and parse boundary.
