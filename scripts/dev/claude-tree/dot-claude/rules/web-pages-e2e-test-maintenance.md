---
paths:
  - "hpcperfstats/site/**/*"
  - "hpcperfstats/site/lib/machine/tests/test_bokeh_job_list_embed_browser_e2e.py"
  - "hpcperfstats/site/lib/machine/tests/test_web_pages*.py"
  - "hpcperfstats/site/lib/machine/tests/test_web_pages*/**/*.py"
  - "hpcperfstats/tests/test_site_smoke_frontend_contract.py"
  - "hpcperfstats/tests/test_site_smoke_page_map.py"
  - "tests/site_smoke/**"
---
# Web Pages E2E Test Maintenance

Keep web pages end-to-end coverage current

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

When changing any web-facing page, route, or rendered HTML/SPA behavior, update
both:
- `HPCPerfStats/hpcperfstats/site/lib/machine/tests/test_web_pages_e2e.py`
- `HPCPerfStats/hpcperfstats/site/lib/machine/tests/test_web_pages_browser_e2e.py`
in the same task.

Also follow **`pub-surface-and-robots-sync.mdc`** when changing anonymous **`/pub/`** routes or **`robots.txt`** `Allow` entries.

## Trigger conditions
- Django URL/view changes affecting page navigation or rendered page content.
- React SPA route/page behavior changes under `/machine/` or **`/pub/`**.
- API-key page, robots, or CSP-report page behavior changes.

## Required actions
- Update/add assertions in both web-page E2E tests for changed page behavior.
- Keep coverage for:
  - Root redirect and SPA shell serving.
  - Representative SPA deep links.
  - API-key page auth gate and key lifecycle UI behavior.
  - `robots.txt` and `csp-report` endpoints.
- Before each E2E run, use **`tests/run_web_e2e_workflow.sh`**. It verifies
  rootless Podman, resets only the isolated test project, builds `web`, starts
  `db`/`valkey`, and waits for health.
- After the workflow, **`podman_compose_teardown`** removes only project-owned
  containers and volumes unless `--keep-env`; global prune is forbidden.
- Recreate/seed any data required by the E2E scenario before running the tests.
- Prefer the single workflow runner:
  - `tests/run_web_e2e_workflow.sh`
  - optionally pass seed recreation logic: `tests/run_web_e2e_workflow.sh --seed-cmd "<seed command>"`

## Required Assertion Coverage For Page Changes
- For changed page/header/layout behavior, include explicit assertions for:
  - responsive/topbar non-overlap and center alignment expectations
  - role-gated visibility differences (staff vs non-staff) for controls and error actions
- Apply these assertions in both required E2E files.

## Browser E2E runtime notes
- `test_web_pages_browser_e2e.py` uses Playwright and requires browser binaries.
- If Playwright is unavailable, the browser E2E module may be skipped; this is acceptable only in environments where browser tooling cannot be installed.

## Playwright axe (SPA vs harness)

- **`test_web_pages_browser_e2e.py`** runs axe on a **minimal empty HTML document** after `robots.txt` checks — this validates the Playwright axe harness only; it does **not** scan the React SPA (WSGI direct hits do not serve `/machine/` shells per production contract).
- **Real SPA axe** runs in compose-backed modules: [`test_a11y_axe_browser.py`](tests/pipeline_e2e/test_a11y_axe_browser.py) (`_AXE_SMOKE_PATHS` + Extended Search open) and [`test_job_detail_browser.py`](tests/pipeline_e2e/test_job_detail_browser.py).
- When adding a new primary SPA route, extend `_AXE_SMOKE_PATHS` in the same task (see **`frontend-a11y-regression.mdc`**).

## Deployed-site smoke coverage (`tests/site_smoke/`)

The deployed-site smoke harness fails closed on coverage: every route template in `EXPECTED_ROUTE_TEMPLATES` and every view in `tests/site_smoke/page_map.json` needs at least one registered check (`@check(..., covers_routes=..., covers_views=...)` in `tests/site_smoke/checks/`), or a live run exits 3 with `COVERAGE-UNCOVERED-<X>`.

In the same task as a new or renamed SPA view or route:

- Add or update its `page_map.json` entry (URL pattern, ready signal and fallback selector, suspect files) and the check that covers it.
- Keep `hpcperfstats/tests/test_site_smoke_page_map.py` green: page-map views must equal the `parseMachineSlug` heads in `machine-route-params.ts` plus the pub views.
- Keep `hpcperfstats/tests/test_site_smoke_frontend_contract.py` green: every `data-testid`, `data-*` attribute, element id, h1 and placeholder the harness waits on must exist in the SPA, so rename both sides together.
- Keep `hpcperfstats/tests/test_site_smoke_routes.py` green (coverage gate and route snapshot drift).

The operator procedure is `docs/how-to/operate/run-deployed-site-smoke.md`; the modules are listed in `docs/reference/test-layout.md`.

## Bokeh job-list `json_item` fixtures (Playwright embed regression)

`HPCPerfStats/hpcperfstats/site/lib/machine/tests/test_bokeh_job_list_embed_browser_e2e.py`
embeds **committed** Bokeh `json_item` payloads with real BokehJS in Chromium. The
JSON files live under:

`HPCPerfStats/hpcperfstats/site/frontend/test/fixtures/`

The module includes **two** tests: one embeds each fixture alone; a second loads **both** fixtures on one page, **scrolls** the second plot into view, then embeds it—guarding multi-embed + viewport layout without Bokeh console/pageerror failure substrings.

Current files (keep names stable unless the test is updated):

- `bokeh-job-hist-single-value.json` — from `job_hist(...)` (single finite metric value; exercises histogram y-range / quad path).
- `bokeh-queue-bars-all-zero.json` — from the test-only `job_list_queue_bar_chart(...)` (`hpcperfstats/site/lib/machine/tests/support/queue_bar_chart.py`) with mocked queryset rows whose bar tops are all zero (exercises explicit queue `y_range`).

### When to regenerate

Regenerate and **commit** updated JSON in the **same task** as you change any of:

- `hpcperfstats/site/lib/machine/views.py` → `job_hist` (figure shape, ranges, glyphs).
- `hpcperfstats/site/lib/machine/tests/support/queue_bar_chart.py` → `job_list_queue_bar_chart` (ranges, data source, dimensions).
- Bokeh major/minor used by the SPA (`package.json` `@bokeh/bokehjs`) if the serialized `json_item` schema or the Playwright test’s CDN pin (`test_bokeh_job_list_embed_browser_e2e.py`) changes.

When changing **`_BOKEH_CDN_JS`** or **`@bokeh/bokehjs`**, follow **`bokeh-version-and-vendor-patch-upgrade.mdc`** (JS/Python pin sync, Vitest + Playwright). Run **`npm run build`** (full export, not `build:prod`) in `hpcperfstats/site/frontend` so **`bokeh-playwright-smoke/index.html`** exists under **`hpcperfstats_site/static/frontend/`** for the Next-bundle Playwright test in the same module. See **`frontend-prod-test-build-boundary.mdc`**.

Also regenerate if the Playwright test’s **failure substrings** or embed harness change in a way that assumes a specific payload shape.

### How to regenerate (canonical)

1. Run from the **Django project root** (directory containing `pyproject.toml`), with test extras installed (`pip install -e ".[test]"`).
2. Set `DJANGO_SETTINGS_MODULE=hpcperfstats.site.hpcperfstats_site.settings`, call `django.setup()`, then build figures and `json_item(plot)` as the test module describes.
3. Write **pretty or compact JSON** consistently; avoid embedding the literal substring `</script>` inside the serialized JSON body (the HTML harness wraps the payload in `<script type="application/json">`).
4. Run `pytest hpcperfstats/site/lib/machine/tests/test_bokeh_job_list_embed_browser_e2e.py` (requires `python -m playwright install chromium` and network for the Bokeh CDN).
5. Keep **Python contract tests** in `test_job_hist_bokeh_ranges.py` green in the same change.

The steps above are the only regeneration procedure; no doc carries a generator snippet. `HPCPerfStats/docs/how-to/develop/run-tests.md` documents the browser runner (`tests/run_bokeh_browser_workflow.sh`); update it when that runner, its prerequisites or the fixture paths change (`testing-doc-sync.mdc`).

### Overlap

- **`web-pages-full-e2e-completion-gate.mdc`** — tasks that change web-facing behavior must pass **`tests/run_web_e2e_workflow.sh`** before completion (runs web-pages E2E modules plus **`test_nginx_static_wsgi_contract.py`**, with compose **`migrate`** + **`HPCPERFSTATS_COMPOSE_NETWORK=1`**; see that rule for exceptions and Bokeh embed add-ons).
- Complements `testing-doc-sync.mdc` (document workflow in `docs/how-to/develop/run-tests.md`).
- Complements `test-first-discipline.mdc` and `test_job_hist_bokeh_ranges.py` (server-side range invariants).
- The Playwright harness’s **jsDelivr** Bokeh script URL is **test-only**; do not copy this pattern into production UI. See **`no-cdn-in-production.mdc`**.
