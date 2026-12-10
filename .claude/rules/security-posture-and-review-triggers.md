---
paths:
  - "**/api.py"
  - "**/docker-compose*.yaml"
  - "**/middleware.py"
  - "**/nginx*.conf"
  - "**/oauth2.py"
  - "**/package-lock.json"
  - "**/package.json"
  - "**/pyproject.toml"
  - "**/settings.py"
  - "**/urls.py"
  - "**/views.py"
---
# Security Posture And Review Triggers

Security posture checks when touching auth, HTTP surface, or dependencies

When editing files that affect authentication, authorization, browser security headers, CORS, TLS/proxy behavior, dependency pins, or high-risk primitives (`subprocess`, raw SQL), explicitly review the items below before finishing the task.

## Trigger conditions (non-exhaustive)

- Django `SECRET_KEY`, `DEBUG`, `ALLOWED_HOSTS`, session/cookie flags, `CORS_*`, `REST_FRAMEWORK`, cache/Valkey settings.
- Middleware: CSP, Permissions-Policy, COOP, cache-control, or new security headers.
- OAuth / API keys: [`oauth2.py`](hpcperfstats/site/lib/machine/oauth2.py), [`ApiKey`](hpcperfstats/site/lib/machine/models.py), [`_require_auth`](hpcperfstats/site/lib/machine/api.py) / `_require_staff`, new API routes.
- Public or unusual HTTP methods: `csrf_exempt` (justify and bound abuse: size limits, rate limits where appropriate), `/csp-report/` (browsers do not send Django CSRF tokens).
- nginx / compose: `client_max_body_size`, TLS versions, proxy headers, secrets in env (no committed credentials).
- OCSP stapling checklist: `ssl_stapling on`, `ssl_stapling_verify on`, `ssl_trusted_certificate` (CA bundle), runtime `resolver` include from `/etc/resolv.conf`, and operator merge of those directives into gitignored `services-conf/nginx.conf`. Leaf certificates without an AIA OCSP URL will not staple - that must not fail closed at TLS handshake time.
- Static-export CSP hash contract: Embed per-document CSP via HTML `<meta http-equiv="Content-Security-Policy">` at export/heal (`spa_csp_meta.py` / `copy-next-export`). Nginx `/machine/` and `/pub/` must not send an enforcing `Content-Security-Policy` header (stale header ∩ document policy blocks Next inline scripts); they must send `Content-Security-Policy-Report-Only` with `report-uri /csp-report/` from `nginx-csp-{machine,pub}-report-only.inc` (same builder and hashes as the meta; written by `proxy_entrypoint.sh` under `/etc/nginx`), included beside `nginx-edge-security-headers.inc` so the location keeps the edge headers. Never write `nginx-csp-*.inc` under `/srv/static`. `script-src` must not contain `unsafe-inline` (hashes + path-justified `unsafe-eval` for Bokeh on machine and pub SPA). `style-src` on machine/pub SPA may use path-justified `'unsafe-inline'` for BokehJS runtime `<style>` tags and must omit style hashes when that exception is on (CSP3 ignores `unsafe-inline` if hashes are present). HTTP must not serve `*.inc` (`frontend-static-prod-serve-only.md`).
- Dependencies: `pyproject.toml`, `package.json` / lockfiles - run or schedule `pip-audit` and `npm audit`; document upgrades that fix CVEs.
- `subprocess`, `cursor.execute`: confirm no user-controlled strings in commands or SQL text; keep worker/thread limits configuration-driven per project rules.

## Minimum review checklist

1. AuthZ: Who may call this path (anonymous, user, staff, API key)? Is the check shared and tested?
2. AuthN edge cases: Session vs API key; CSRF for session-mutating POST from browsers.
3. Data exposure: Errors and logs must not leak secrets (`SECRET_KEY`, raw API keys, OAuth tokens); stack traces only when appropriate for operators.
4. SSRF / outbound HTTP: Validate URLs and hosts for any user-influenced `requests` targets.
5. Injection: ORM preferred; parameterized SQL only; template/HTML from user input avoided or escaped.
6. Rate / size: Large bodies and expensive queries need limits (nginx + app where applicable).
7. Tests: Add or extend assertions for status codes, auth failures, and security-sensitive headers when behavior changes.
8. Django: Apply Django's security best practices (e.g., CSRF protection, SQL injection protection, XSS prevention).

## Invariants (never break without a security review)

- Identity-keyed page cache: an authenticated view is never cached without an identity key. `dynamic_cache_page` (`cache_middleware.py`) runs `_require_auth` before the cache lookup, discards any client-sent `X-Hpc-Cache-Identity`, sets it server-side to `username|is_staff`, and the stored entry varies on it (`Vary` contains `X-Hpc-Cache-Identity`). No other cache path (`cache_page`, a hand-rolled `cache.get`/`set` of a response) may serve authenticated content. Tests: `test_cache_middleware.py`; live: the deployed-site smoke check `CACHE-CROSS-ROLE`.
- `/healthz` is internal-only: shallow (`ok`, no detail), with no nginx `location`, so the edge answers the catch-all 404. Dependency detail lives only in staff-only `/api/health/ready/`. Tests: `test_nginx_static_wsgi_contract.py` (no location mentions `healthz`; internal-only route list); live: `EDGE-HEALTHZ-HIDDEN`.
- Smoke staff key: the unattended deployed-site smoke signs in as staff only with a `site-smoke-staff` API key minted per run by `manage.py site_smoke_staff_key mint` (`expires_at` at most `SMOKE_STAFF_KEY_MAX_TTL_SEC` ahead; `ApiKey.create_from_raw_key` refuses that username without `expires_at`), held in wrapper memory, sent on stdin, and revoked from the wrapper's EXIT trap; no staff key is ever written to disk. `check_for_tokens` ends a `site-smoke-staff` session as soon as the key that opened it (`session["api_key_id"]`) is revoked or expired; every other `api-key:` session lasts until the session itself ends. Tests: `test_site_smoke_staff_key_command.py`, `test_oauth2.py`, `test_run_site_smoke_wrapper.py`.

## Overlap (do not duplicate)

- [`no-cdn-in-production.md`](no-cdn-in-production.md) - no production asset CDNs.
- [`pipeline-endpoint-matrix-drift-guard.md`](pipeline-endpoint-matrix-drift-guard.md) - route catalog and endpoint smoke matrix when URLs change.
- [`logic-change-checklist.md`](logic-change-checklist.md) - invariants, failure modes, regression tests.
- [`react-nextjs-frontend.md`](react-nextjs-frontend.md) - SPA CSP: minimal `connect-src` and third-party origins when frontend code adds a network dependency.

## Documentation

- Substantive security findings or process changes: update [`docs/reference/security-posture.md`](docs/reference/security-posture.md) (open items, F1-F12 status, controls, scan methods) in the same task when behavior or recommended practices change.
- That page is current state only (`docs-current-state-only.md`): edit the item, status or control in place; never add dated "fixed X" rows, a History table or links into `test_runs/`. The commit message and Dependabot/CodeQL records hold the history.
