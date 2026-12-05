---
paths:
  - "hpcperfstats/site/frontend/orval.config.ts"
  - "hpcperfstats/site/frontend/src/api/**"
  - "hpcperfstats/site/hpcperfstats_site/api_urls.py"
  - "hpcperfstats/site/hpcperfstats_site/urls.py"
  - "hpcperfstats/site/lib/machine/api.py"
  - "hpcperfstats/site/lib/machine/openapi_schema.py"
  - "hpcperfstats/site/lib/machine/openapi_serializers.py"
  - "hpcperfstats/site/lib/machine/tests/test_*/**/*openapi_wire_contract*.py"
  - "hpcperfstats/site/lib/machine/tests/test_*/**/*openapi_wire_contract*/**/*.py"
  - "hpcperfstats/site/lib/machine/tests/test_*openapi_wire_contract*.py"
  - "hpcperfstats/site/lib/machine/tests/test_*openapi_wire_contract*/**/*.py"
  - "hpcperfstats/site/openapi/**"
  - "hpcperfstats/tests/test_endpoint_route_snapshot.py"
  - "hpcperfstats/tests/urlconf_route_catalog.py"
  - "tests/pipeline_e2e/test_all_endpoints_browser.py"
---
# API Breaking-Change Contract

API HTTP/status and route contract changes require client and doc sync

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

When changing machine API behavior visible to scripts, API keys, or external tools, treat it as a breaking contract change-not an SPA-only tweak.

## Trigger conditions

- Changing HTTP status bands for success paths (for example empty search 404 -> 200).
- Removing or renaming root or `/api/` routes (`api_urls.py`, `urls.py`).
- Changing empty-result JSON shape (`nj`, `job_list`, `filter_summary`, error keys).
- Changing auth/throttle semantics on expensive or staff endpoints.

## Required actions (same task)

1. Clients: update in-tree `hpcperfstats-tools/` and any in-repo scripts that call the endpoint; grep for old paths/status handling.
2. Route catalog: update `hpcperfstats/tests/urlconf_route_catalog.py` and pipeline endpoint matrix when routes change.
3. Docs: add a short blurb to `HPCPerfStats/README.md` (REST API section) or release notes when status/route semantics change.
4. Tests:
   - Host mock matrix (`test_api_view_matrix.py`) for branch coverage.
   - At least one view-level test for throttle/status contracts (for example `test_api_security_throttles.py`), not only throttle-class unit tests.
   - When status behavior depends on DB/Valkey, add or extend a compose-backed smoke test per `.claude/rules/testing-best-practices.md`.

## Overlap

- `.claude/rules/end-to-end-feature-wiring-contract.md` - multi-layer wiring for user-visible fields.
- `.claude/rules/pipeline-endpoint-matrix-drift-guard.md` - route snapshot and browser matrix.
- `.claude/rules/security-posture-and-review-triggers.md` - throttle and auth changes.
