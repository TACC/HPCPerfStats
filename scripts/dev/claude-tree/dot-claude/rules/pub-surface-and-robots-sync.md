---
paths:
  - "**/frontend/app/pub/**"
  - "**/nginx-edge-security-headers.inc"
  - "**/nginx-static-files.conf"
  - "**/public_robots_js_registry.py"
  - "**/scripts/generate-robots-txt.mjs"
  - "**/test_public_robots_js_registry.py"
  - "**/test_web_pages_browser_e2e.py"
  - "**/test_web_pages_e2e.py"
  - "hpcperfstats/site/frontend/app/pub/**"
  - "hpcperfstats/site/frontend/scripts/generate-robots-txt.mjs"
  - "hpcperfstats/site/lib/machine/tests/test_web_pages_browser_e2e.py"
  - "hpcperfstats/site/lib/machine/tests/test_web_pages_e2e.py"
  - "hpcperfstats/tests/public_robots_js_registry.py"
  - "hpcperfstats/tests/test_public_robots_js_registry.py"
  - "services-conf/nginx-edge-security-headers.inc"
  - "services-conf/nginx-static-files.conf"
---
# Public `/pub/` Surface And robots.txt Sync

Keep robots Allow paths aligned with anonymous `/pub/` SPA routes

## Trigger conditions

- Any new user-facing route or bookmark URL under the **`/pub/`** basename (Next App Router tree [`app/pub/`](hpcperfstats/site/frontend/app/pub/), client view selection in `app/pub/[[...slug]]/pub-route-client.tsx`).
- Django/nginx/top-level URL changes that expose another crawlable HTML path under **`/pub/`**.
- Changes to [`nginx-static-files.conf`](services-conf/nginx-static-files.conf) SPA shell routing for **`/pub/`** or static **`/robots.txt`**.

## Required actions (same task)

1. Append the browser path (no hostname; include a trailing slash when it is the canonical directory URL) to **`PUBLIC_ROBOTS_ALLOW_PREFIXES`** in [`generate-robots-txt.mjs`](hpcperfstats/site/frontend/scripts/generate-robots-txt.mjs), the single source, and run a frontend build (`npm run build` runs the script after `copy-next-export.mjs`) so **`robots.txt`** is regenerated under **`hpcperfstats_site/static/frontend/`**.
2. Confirm the emitted body is **`User-agent: *`**, each **`Allow:`** line from that list (stable order), then **`Disallow: /`** (`formatRobotsTxtBody` in the same script).
3. Update assertions in [`test_web_pages_e2e.py`](hpcperfstats/site/lib/machine/tests/test_web_pages_e2e.py) and [`test_web_pages_browser_e2e.py`](hpcperfstats/site/lib/machine/tests/test_web_pages_browser_e2e.py) if needed: **`Allow:`** expectations are parsed from the script by [`public_robots_js_registry.py`](hpcperfstats/tests/public_robots_js_registry.py), and [`test_public_robots_js_registry.py`](hpcperfstats/tests/test_public_robots_js_registry.py) runs the script with `node` and checks its output against that body. WSGI must return **404** for **`/robots.txt`** and for **`/pub/`** HTML deep links (nginx-only shell), matching **`/machine/`** behavior.
4. Do **not** add **`Allow:`** entries for **`/api/pub/`** JSON unless product/security explicitly requires crawler access (default: APIs remain disallowed by the blanket **`Disallow: /`** except as overridden).

## Overlap

- [`web-pages-e2e-test-maintenance.mdc`](hpcperfstats/cursor-rules/web-pages-e2e-test-maintenance.mdc) — robots and SPA shell expectations for web E2E modules.
- [`security-posture-and-review-triggers.mdc`](hpcperfstats/cursor-rules/security-posture-and-review-triggers.mdc) — review when crawler or anonymous HTTP surface changes.
