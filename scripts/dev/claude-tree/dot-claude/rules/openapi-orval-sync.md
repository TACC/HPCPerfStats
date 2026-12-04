---
paths:
  - "**/hpcperfstats/site/frontend/orval.config.ts"
  - "**/hpcperfstats/site/frontend/src/api/**"
  - "**/hpcperfstats/site/lib/machine/api.py"
  - "**/hpcperfstats/site/lib/machine/openapi_*.py"
  - "**/hpcperfstats/site/lib/machine/public_api.py"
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
# OpenAPI + Orval Sync

Keep committed OpenAPI, drf-spectacular annotations, and Orval client in sync

**Activation:** when SPA-facing API routes, serializers, or frontend API client change.

## Required actions (same task)

1. **Annotate** FBVs/CBVs with `@extend_schema` (see `openapi_schema.py` / `openapi_serializers.py`).
2. **Regenerate committed schema:**
   ```bash
   cd hpcperfstats/site && python manage.py spectacular \
     --file openapi/openapi.yaml --format openapi
   ```
3. **Regenerate frontend client:**
   ```bash
   cd hpcperfstats/site/frontend && npm run generate:api
   ```
4. **Run drift test:** `pytest hpcperfstats/site/lib/machine/tests/test_openapi_schema_drift.py`
5. **Wire contract:** per **`openapi-spa-wire-validation-contract.mdc`** — representative `test_*_openapi_wire_contract.py` + `parse-api-response.test.ts` for registry routes
6. **Run frontend tests** touching API mocks after hook signature changes.
7. **Parse registry:** when adding endpoints, register Zod response schemas in `src/api/response-schema-registry.ts` (or regenerate if codegen adds a registry).
8. **`orval.config.ts`:** keep `override.zod.version: 4` and `override.zod.dateTimeOptions: { local: true, offset: true }` for DRF datetimes. Orval 8 emits **PascalCase** Zod schema exports — register those names in `response-schema-registry.ts`.
9. **Stack wiring:** per **`frontend-stack-wiring-contract.mdc`** — thin hook, view, registry, and audit script updated together.

## High-risk wire shapes (2026-07 remediation)

When touching these routes, run wire contract + `parse-api-response` + `audit-wire-drift` in the same task:

| Route | Contract pitfall |
|-------|------------------|
| `GET /api/pub/cluster-dashboard/` (default meta) | Must document `sections.expansion_factor.*_period_keys`, not only legacy `full=1` bundle fields |
| `GET /api/pub/cluster-dashboard/?section=…&period=…` | Must document lazy `block` + `period_key` |
| `GET /api/job_monitor/gpu/` (batch) | Must document optional top-level `results[]` wrapper for multi-user requests |

See drift trap tables in **`openapi-spa-wire-validation-contract.mdc`**.

## Overlap

- **`openapi-spa-wire-validation-contract.mdc`** — wire JSON must match OpenAPI serializers; runtime Zod validation tests
- **`frontend-stack-wiring-contract.mdc`** — routing, thin hooks, registry, and test mock layers stay connected
- **`api-breaking-change-contract.mdc`** — HTTP/status/route semantics + `hpcperfstats-tools`.
- **`react-next-ts-cursor-rule.mdc`** — frontend consumption patterns.
