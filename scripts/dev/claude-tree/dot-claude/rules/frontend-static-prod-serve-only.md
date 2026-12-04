---
paths:
  - ".dockerignore"
  - "hpcperfstats/site/frontend/app/bokeh-playwright-smoke/**"
  - "hpcperfstats/site/frontend/next.config.ts"
  - "hpcperfstats/site/frontend/package.json"
  - "hpcperfstats/site/frontend/scripts/copy-next-export.mjs"
  - "hpcperfstats/site/frontend/test/**"
  - "hpcperfstats/site/frontend/tsconfig*.json"
  - "hpcperfstats/site/frontend/tsconfig*/**/*.json"
  - "hpcperfstats/site/hpcperfstats_site/static/frontend/**"
  - "hpcperfstats/site/lib/compress_static_sidecars.py"
  - "hpcperfstats/site/lib/staticfiles_ram_publish.py"
  - "scripts/rebuild_frontend.sh"
  - "services-conf/django_startup.sh"
  - "services-conf/nginx*.conf"
  - "services-conf/nginx*/**/*.conf"
  - "services-conf/nginx-static-files.conf"
  - "services-conf/pipeline_web.Dockerfile"
  - "services-conf/proxy_entrypoint.sh"
---
# Frontend / static: serve only production web assets

Production static trees must only contain web-required assets; strip config/test before nginx serves

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

## Law

> Under every path nginx serves to browsers (`/static/`, `/machine/`, `/pub/`, `/media/` as applicable), ship **only** files the website must fetch in production. Configuration, build intermediates, tests, docs, and operator leftovers must be **gone before nginx comes online** (or denied at the edge).

## Public trees

| URL prefix | Disk | Allowed |
|------------|------|---------|
| `/static/` | `/srv/static/` (tmpfs published from disk `STATIC_ROOT`) | Hashed SPA under `frontend/_next/`, Django admin/app static, `frontend/robots.txt` via dedicated location |
| `/machine/`, `/pub/` | `/srv/static/frontend/{machine,pub}/` | HTML shells, Next RSC `.txt` payloads, assets referenced by those shells |
| `/media/` | `/srv/media/` (tmpfs published from disk `MEDIA_ROOT`) | User/media objects only |

## Forbidden on the public volume (non-exhaustive)

Remove or never publish under served trees:

- **Edge/nginx config:** `nginx-csp-*.inc`, any `*.inc`
- **Source maps / VCS / docs / samples:** `*.map`, `*.md`, `*.example`, `.git*`, `Dockerfile*`. Django **`HPCStaticFilesConfig`** (`hpcperfstats_site/staticfiles_config.py`) adds `*.map` to collectstatic `ignore_patterns` so maps never land in `STATIC_ROOT`. Startup and image **`collectstatic --noinput --clear`** wipe unused leftovers (including stale hashed chunks and sidecars) before copying the current tree. SPA heal still purges leftover `*.map` under `frontend/`.
- **Scripts / config dumps:** `*.sh`, `*.py`, `*.toml`, `*.ini`, `*.yml` / `*.yaml` (unless a product feature explicitly serves that MIME under a documented path)
- **Test-only export routes:** dirs in `PRODUCTION_EXCLUDED_EXPORT_DIRS` (`frontend-prod-test-build-boundary.mdc`)

## Required (do not strip)

- Next App Router static-export **`index.txt` / `__next.*.txt`** — RSC flight payloads used by client navigation.
- `index.html`, `_next/static/**` JS/CSS/fonts/media, `robots.txt`, `404.html` as emitted by the production export.
- **Precompressed sidecars** **`*.br`** and **`*.gz`** beside HTTP-served text assets (JS/CSS/SVG/JSON/txt/xml). Written by [`compress_static_sidecars.py`](hpcperfstats/site/lib/compress_static_sidecars.py) after `collectstatic` and SPA heal (`django_startup.sh` and both Dockerfile `collectstatic` RUNs). **Allowed on disk**; nginx **`brotli_static` / `gzip_static`** serve them when the client asks for the **original URL**. Direct **`*.br` / `*.gz` / `*.zst` HTTP URLs** under `/static/` **404**. Do **not** write sidecars for SPA **`machine/**/*.html`** / **`pub/**/*.html`** (heal rewrites those files). Do **not** purge `.br`/`.gz` in `spa_static_root_heal` or `proxy_entrypoint`. **`copy-next-export.mjs`** does **not** compress.

## Runtime contract (proxy)

1. **Never** place nginx config (`nginx-csp-*.inc`, any `*.inc`) under `/srv/static` / `STATIC_ROOT` / package `static/frontend`.
2. **SPA CSP authority is the HTML document:** `copy-next-export` and SPA heal embed a per-document `<meta http-equiv="Content-Security-Policy">` whose script hashes match that file’s inline scripts.
3. **`/machine/` and `/pub/` nginx locations must not send an enforcing `Content-Security-Policy` header** — a stale header intersects with the document policy and blocks Next.js (production forever-load / React #412). They **must** send a **`Content-Security-Policy-Report-Only`** header carrying **`report-uri /csp-report/`** (the meta cannot carry `report-uri`), via the one-file glob `include /etc/nginx/nginx-csp-{machine,pub}-report-only.in[c]` (an older proxy image without the writer then starts without the header instead of failing `nginx -t`) next to the edge include in the same location (location-level `add_header` replaces inherited headers, so the edge include must stay in that location). The Report-Only policy is built by the same builder and hashes as the meta (`build_csp_policy(report_only=True)` / `buildCspPolicy({ reportOnly: true })`), keeps `frame-ancestors` and `report-uri`, and drops what Report-Only ignores (`upgrade-insecure-requests`, `sandbox`). `scripts/rebuild_frontend.sh` refreshes the includes and reloads nginx through `proxy_entrypoint.sh --refresh-csp` (an older proxy image without that mode needs `restart proxy`); a stale Report-Only header only produces false reports, and the smoke check `EDGE-HEADERS` flags it.
4. `copy-next-export.mjs` may still write private artifacts under `hpcperfstats_site/edge_nginx/` (not collected as `/static/`).
5. **`proxy_entrypoint.sh`** regenerates private `/etc/nginx/nginx-csp-{machine,pub}.inc` (enforcing, validation only, **not** included) and `/etc/nginx/nginx-csp-{machine,pub}-report-only.inc` (included by the SPA locations) from the served HTML before `nginx -t`, and again on `--refresh-csp` before `nginx -s reload`. Validation requires the right header name and `report-uri`, and rejects **`script-src 'unsafe-inline'`** only — path-justified **`style-src 'unsafe-inline'`** for Bokeh is required and must not crash-loop the proxy.
6. **`spa_static_root_heal`** purges leaked `*.inc` from `STATIC_ROOT/frontend` and injects CSP meta after verify/heal.
7. **`/static/`** **404**s denylisted suffixes including `*.inc` and direct sidecar `*.br` / `*.gz` / `*.zst`.

## Agent checklist (same task)

When adding anything under `hpcperfstats_site/static/frontend/` or changing export/copy/proxy static wiring:

1. Ask: **does a browser need this URL in prod?** If no → do not leave it on a served path after proxy start.
2. Extend entrypoint strip denylist and/or nginx `/static/` deny regex in the **same** change.
3. Add/extend regression tests (`test_nginx_static_wsgi_contract.py`, `test_compress_static_sidecars.py`, `copy-next-export.production.test.ts`, entrypoint string/order asserts).
4. Cross-check **`frontend-prod-test-build-boundary.mdc`** for test-route exclusions.

## Scan baseline (2026-08-05)

Package `static/frontend` non-web leftovers found: **`nginx-csp-machine.inc`**, **`nginx-csp-pub.inc`** only (handoff files). No `.map` / `.md` / test routes in the production tree at scan time. Next `*.txt` under `machine/` / `pub/` are **required**, not leftovers.

## Overlap

- **`frontend-prod-test-build-boundary.mdc`** — `build:prod` vs full build; excluded export dirs; CSP **generation**.
- **`nginx-static-url-prefix.mdc`** — who answers `/static/`; SPA heal.
- **`security-posture-and-review-triggers.mdc`** — CSP hash contract and proxy install/remove.
- **`dockerignore-test-artifacts-sync.mdc`** — keep test trees out of the image context.
