---
paths:
  - "**/hpcperfstats/site/frontend/orval.config.ts"
  - "**/hpcperfstats/site/frontend/src/api/parse-api-response*"
  - "**/hpcperfstats/site/frontend/src/api/response-schema-registry.ts"
  - "**/hpcperfstats/site/lib/machine/openapi_schema.py"
  - "**/hpcperfstats/site/lib/machine/openapi_serializers.py"
  - "**/hpcperfstats/site/lib/machine/tests/test_*openapi_wire_contract*.py"
  - "**/hpcperfstats/site/openapi/**"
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
# OpenAPI SPA Wire Validation Contract

OpenAPI serializers must match live SPA JSON; wire contract tests lock Orval Zod validation

**Activation:** when SPA-facing API response JSON, OpenAPI serializers, Orval Zod schemas, or `parseApiResponse` validation changes.

## Why this rule exists

The SPA validates **live HTTP JSON** in `customFetch` → `parseApiResponse` against Orval-generated Zod from committed OpenAPI. **`test_openapi_schema_drift.py` only proves spectacular matches `openapi.yaml`** — it does **not** prove the YAML matches what Django actually returns.

Failure mode (2026-06): `GET /api/jobs/` threw `API response validation failed` because `openapi_serializers.py` documented wrong shapes while `job_list` returned `JobListSerializer` output.

## Law

1. **`openapi_serializers.py` documents the wire JSON** returned by the view’s `Response(...)`, not an alternate or simplified shape.
2. If the view uses a **different serializer** than the OpenAPI entry (for example `JobListSerializer` vs `JobListEntrySerializer`), that is a defect until OpenAPI matches runtime output.
3. **Do not** “fix” validation by weakening Zod, skipping `parseApiResponse`, or patching generated files. Fix the OpenAPI source, regenerate, and add a wire contract test.
4. **Orval `dateTimeOptions`** in `orval.config.ts` must stay `{ local: true, offset: true }` so DRF naive ISO datetimes (`2024-01-01T12:00:00`) and offset forms both validate.

## Required actions (same task)

When adding or changing JSON fields on an endpoint registered in `response-schema-registry.ts`:

1. **Compare wire vs OpenAPI** — inspect the view + runtime serializer (`.data` from a representative row, fixture, or compose-backed test); update `openapi_serializers.py` field types to match (arrays vs strings, nested objects vs lists, nullable).
2. **Wire contract test (Python)** — add or extend `hpcperfstats/site/lib/machine/tests/test_<feature>_openapi_wire_contract.py`:
   - Build a **representative dict** copied from real API output (not invented from OpenAPI).
   - Assert `SomeResponseSerializer(data=wire).is_valid()` with a clear failure message.
   - Canonical example: `test_job_list_openapi_wire_contract.py` + `JOB_LIST_WIRE_EXAMPLE`.
3. **Regenerate** OpenAPI + Orval per **`openapi-orval-sync.mdc`** (`openapi.yaml`, `npm run generate:api`).
4. **Frontend regression** — add or update a case in `parse-api-response.test.ts` for routes in `response-schema-registry.ts` using the same wire example.
5. **Run** `pytest hpcperfstats/site/lib/machine/tests/test_openapi_schema_drift.py` and the new wire contract test; run affected Vitest (`parse-api-response.test.ts` minimum).

## Known drift traps (job list family)

| Wire field | Actual Django shape | Wrong OpenAPI guess |
|------------|---------------------|---------------------|
| `job_list[].host_list` | `string[]` (`ArrayField`) | `string` |
| `filter_summary` | `string[]` from `build_job_list_qname_and_filter_summary` | `{ nj, filter_text }` object |
| `job_list[].performance` | `{ label, tone, aria_label, sort_rank }` from `summarize_performance` | `{ labels[], tone, sort_rank }` |
| `job_list[].account`, `queue`, `state`, `QOS`, `jobname` | JSON `null` when DB columns are null (`blank=True, null=True`) | `string` without `nullable: true` → Zod rejects `null` |
| `job_list[].sample_count` | JSON `null` for staff rows when `metrics_distinct_time_count` is null | `integer` without `nullable: true` → Zod rejects `null` |
| Top-level extras | `aggregates`, `pagination`, `qname`, `order_by`, `current_path` on `job_list` | Omitted from schema |

Apply the same discipline to **job detail** (`job_data` extends list entry fields), histograms, and any new Orval-backed route.

## Known drift traps (pub cluster dashboard family)

| Wire field | Actual Django shape | Wrong OpenAPI guess |
|------------|---------------------|---------------------|
| Default meta bundle | `sections.expansion_factor.{monthly_period_keys,yearly_period_keys}` from `assemble_public_dashboard_meta_bundle()` | Legacy-only schema with `expansion_factors` / `monthly_metrics` only → Zod strips `sections` |
| Lazy period query (`section`, `grouping`, `period`) | `{ block, section, grouping, period_key, status, … }` from `public_api.py` | Omitting `block` → lazy histogram payload stripped |
| Meta loading state | `detail`, `retry_hint`, `schema_version` on meta responses | Missing optional meta fields on loading/retry paths |

Wire tests: `PUB_DASHBOARD_META_WIRE`, `PUB_DASHBOARD_LAZY_PERIOD_WIRE`, `PUB_DASHBOARD_LEGACY_FULL_WIRE` in `test_openapi_wire_contracts.py`; audit cases in `audit-wire-drift.mts`.

## Known drift traps (job monitor GPU family)

| Wire field | Actual Django shape | Wrong OpenAPI guess |
|------------|---------------------|---------------------|
| Batch request (`len(usernames) > 1`) | `{ results: [ { username, gpu_count_total, … }, … ] }` from `job_monitor_gpu_for_user` | Single-user flat shape only → Zod strips `results`, client falls back to N parallel requests |

Wire tests: `JOB_MONITOR_GPU_BATCH_WIRE` in `test_openapi_wire_contracts.py`; batch audit case in `audit-wire-drift.mts`.

## Known drift traps (job detail family)

| Wire field | Actual Django shape | Wrong OpenAPI guess |
|------------|---------------------|---------------------|
| `metrics_list[]` | `{ type, metric, units, value: number\|null, no_data_reason: string\|null }` from `build_job_metrics_display_list` | `Dict[str, string]` / `zod.record(string, string)` → Zod rejects numeric `value` |
| `job_data.*` nullable columns | Same as job list (`account`, `queue`, `sample_count`, …) | See job list traps above |

## Known drift traps (Bokeh json_item family)

| Wire field | Actual Django shape | Wrong OpenAPI guess |
|------------|---------------------|---------------------|
| `*_plot_item`, `plot_item_thumb/full`, `bokeh_histogram_json_item` | Full Bokeh `json_item` tree (`doc.roots[]` with `type` / `attributes`, `root_id`, …) | Thin nested Serializer modeling only `{ doc: { roots: [{ id }] } }` → Orval Zod **strips** embed fields → BokehJS `reference p… isn't known`. Use opaque **`JSONField`** (`BokehJsonItemField` in `openapi_serializers.py`) so Zod is `unknown()` and preserves the tree. Wire fixtures must include at least `type` on a root (`OPENAPI_BOKEH_JSON_ITEM` / `VALID_BOKEH_JSON_ITEM`). |
| Bokeh trust boundary | Structural validation via `parseBokehJsonItem` before `Bokeh.embed` | Not an HTML sanitizer — trusted HTTPS + auth server content |

## New SPA endpoint checklist

- `@extend_schema` response → `openapi_serializers.py` entry
- Register Zod in `response-schema-registry.ts`
- Wire contract test + `parse-api-response.test.ts` case
- Drift test green after regen

## Overlap

- **`openapi-orval-sync.mdc`** — regen commands and drift test
- **`frontend-stack-wiring-contract.mdc`** — thin hook + view + registry wiring for registry routes
- **`api-breaking-change-contract.mdc`** — intentional HTTP/route/status contract changes
- **`every-error-regression-test.mdc`** — every fixed validation failure needs a wire or parse-api-response test
