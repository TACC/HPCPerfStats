# HPCPerfStats Frontend (Next.js + React)

This directory holds the Next.js 16 static-export SPA (React 19) that talks to the Django REST API under `/api/`.
It is for developers who build or change the web UI.

To build the full static export from this directory:

```bash
npm ci && npm run build
```

Tests, the production export, API client regeneration and the stack are in [Run tests](../../../docs/how-to/develop/run-tests.md#run-frontend-tests).

## Setup

On Rocky Linux, use the DNF-managed Node 24 stream.
Keep npm downloads, global tools, Playwright browsers and temporary files under `/data`:

```bash
sudo dnf module reset -y nodejs
sudo dnf module enable -y nodejs:24
sudo dnf install -y nodejs npm

export XDG_CACHE_HOME=/data/user/$USER/cache
export TMPDIR=/data/user/$USER/tmp
export npm_config_cache=/data/user/$USER/cache/npm
export npm_config_prefix=/data/user/$USER/tools/npm
export PLAYWRIGHT_BROWSERS_PATH=/data/user/$USER/cache/ms-playwright
npm ci
```

Persist those exports in the login environment before you run npm, npx or Playwright.
`node_modules` stays in this checkout under `/data/HPCPerfStats`.
Do not create growth-prone caches or tool installs under `$HOME` or `/tmp`.

## Development

The SPA reaches the API only on the origin that serves the page.
API calls use relative `/api/` URLs (Orval clients through `src/api/fetch-mutator.ts`, with the session cookie and CSRF header).
No API base URL variable exists and `next.config.ts` defines no rewrites.

To test a change against a live API:

1. Start the podman-compose stack with `proxy`; [Development launch overrides](../../../docs/reference/compose-services.md#development-launch-overrides) gives unprivileged ports.

2. Build the export and deploy it into the running stack:

   ```bash
   ../../../scripts/rebuild_frontend.sh --skip-npm-ci
   ```

   The script runs `npm run build:prod`, copies the export into `web` and republishes it to `proxy`; the pipeline keeps running.

3. Open `/machine/` on the `proxy` ports (80 and 443, or the override ports), then hard-refresh the browser.
   Gunicorn on `web:8000` does not serve `/machine/`.

`npm run dev` starts the Next server on port 3000, but no API is reachable from it.
Its `/api/` requests reach the Next server, which has no API routes, so `/machine/` fails the `/api/session/` check and redirects to `/login_prompt`.
The Vitest suite covers component behavior without a server ([Run tests](../../../docs/how-to/develop/run-tests.md#run-frontend-tests)).

In production and in the stack, nginx in `proxy` serves `/static/*` from collected static files, not Django or Gunicorn.

## Production build

Production container builds use `npm run build:prod`, which omits test-only static export routes such as `bokeh-playwright-smoke/`.
The full export (`npm run build`) is for local development and CI before Playwright.
Both commands are in [Build the static export](../../../docs/how-to/develop/run-tests.md#build-the-static-export).

Output goes to `../hpcperfstats_site/static/frontend/`.
After `collectstatic`, nginx serves hashed files under `/static/` and the `index.html` shells for `/machine/` and `/pub/`.
Deep links fall back to the segment `index.html` (`services-conf/nginx-static-files.conf`); Django serves no SPA shell.

The Playwright Next-bundle check (third test in `test_bokeh_job_list_embed_browser_e2e.py`) needs `npm run build`, not `build:prod`, so `bokeh-playwright-smoke/index.html` is copied to `../hpcperfstats_site/static/frontend/`.
The smoke route is a Next App Router page used only for regression testing.
It is not linked from the production UI and is excluded from production deploy (`.claude/rules/frontend-prod-test-build-boundary.md`).
