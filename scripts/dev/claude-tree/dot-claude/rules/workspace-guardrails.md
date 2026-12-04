# Workspace Guardrails

Workspace guardrails (scope safety)

- Do not modify any code under `HPCPerfStats/monitor/` (including the path form `@HPCPerfStats/monitor`). Inspection and analysis are allowed.
- If the user explicitly requests changes inside that directory, ask for confirmation and pause until they explicitly allow proceeding.
- Dual workspace exception: when `HPCPERFSTATS_AGENT_PROFILE` is `dual`, the workspace is set up for both container and monitor work. Monitor edits are then allowed without the confirmation pause, but they are governed by `.claude/rules/monitor/` (its rules whose `paths:` match the monitor file; for a same-named rule, the monitor copy wins), not by this tree. Without that profile, the two bullets above apply unchanged (profile `container`, the default) or are replaced by the out-of-monitor section below (profile `monitor`).

## Agent profile

`HPCPERFSTATS_AGENT_PROFILE` in the `env` of the gitignored `.claude/settings.local.json` selects the profile: `container` (default when unset; the two bullets at the top apply), `monitor` (monitor-only work; the out-of-monitor section below applies) or `dual` (both trees, each path under its own rules). The edit gate (`.claude/hooks/hook_gate.py`) enforces the profile by asking the user, naming the profile.

## Out-of-monitor work (profile `monitor`)

When the user authorizes non-monitor edits, follow `.claude/rules/`.

When the user explicitly authorizes code changes outside `HPCPerfStats/monitor/` in the current chat (paths, packages, or areas named in the request), that work is governed by the container rules in `.claude/rules/`, not only by the monitor rules in `.claude/rules/monitor/`.

- Applies when the user overrides monitor-workspace-contract for a given turn (e.g. "fix `listend.py`", "update Django ...", "change `docker-compose.yaml`").
- Does not apply to read-only inspection of non-monitor code for monitor integration (still monitor-default scope unless the user asks for edits there).
- Profile `dual`: every edit outside `HPCPerfStats/monitor/` counts as authorized, so this section applies to all such edits without a per-chat override. The dual workspace exception above carries the matching rule for monitor edits.

What to follow:

1. Load the relevant rules under `.claude/rules/` before implementing.
2. Apply every rule there that has no `paths:` for the session while that authorized work is in progress.
3. Apply path-scoped rules whose `paths:` match files you create or modify (e.g. `**/*.py`, `**/frontend/**`, compose/nginx paths).
4. When several rules overlap, use their stated precedence; this rule still forbids monitor edits unless the user separately authorizes monitor changes in the same chat (or the profile is `dual`).

| Context | Governing rules |
| --- | --- |
| Edits under `HPCPerfStats/monitor/` | `.claude/rules/monitor/` monitor rules (static bundle, dual verify, contract, etc.) |
| Authorized edits outside `HPCPerfStats/monitor/` | `.claude/rules/` |
| Profile `dual` | By path: `HPCPerfStats/monitor/**` -> `.claude/rules/monitor/`; everything else -> `.claude/rules/` |
| Analysis only (no edit authorization) | Monitor contract; hpcperfstats rules optional unless needed for accuracy |

Monitor build/verification rules (monitor-static-build-verification, monitor-dual-verify-cross-and-static, etc.) do not replace hpcperfstats test or compose gates for non-monitor changes.

Authoritative copies live in the repo at: `.claude/rules/*.md`

## Monitor Executable -> RabbitMQ -> listend.py Link
- You may inspect and analyze how the executable built from `@HPCPerfStats/monitor/` publishes output to RabbitMQ and how those messages are consumed/handled by `@HPCPerfStats/hpcperfstats/listend.py`.
- Do not treat this message-flow inspection as justification to modify `@HPCPerfStats/monitor/` sources.

## External API Client Convention
- Treat `@hpcperfstats-tools` (in-tree at `HPCPerfStats/hpcperfstats-tools/`, separate distribution / import `hpcperfstats_tools`) as the client for the API exposed by the Django site.
- Keep API contract concerns (endpoints, auth headers, request/response shapes, retries/timeouts) inside `@hpcperfstats-tools`.
- Do not duplicate business rules in `@hpcperfstats-tools`; instead, rely on server-side Django/DRF logic and validate responses against expected serializers/schemas.
- When changing an API endpoint in Django, update `@hpcperfstats-tools` accordingly and add/adjust tests that cover the client-server contract.

## Service configurations
- web (gunicorn) has an ssl-enabled proxy using nginx. `docker-compose.yaml` bind-mounts `services-conf/nginx.conf` onto `/etc/nginx/http.d/default.conf` on `proxy` (alongside `nginx-static-files.conf` / `nginx-django-proxy-common.inc` and related security/CSP snippets). Shared snippets are compose mounts only - do not also `COPY` them in `proxy.Dockerfile`. The image still **`cp`**s committed `nginx.conf` into `default.conf` for `docker run` parity and writes `/etc/nginx/hps-proxy-allowed-hosts.inc` from `[DEFAULT] server=` via `services-conf/parse_hpcperfstats_proxy_hosts.py` + `write_nginx_proxy_allowed_hosts_include.py` (see `services-conf/proxy.Dockerfile`).
- db (postgres) and valkey (valkey) are configured using the "command" directive in docker-compose.yaml
- all name resolution comes from the docker-compose files.

## System Configurations
- All services defined in the HPCPerfStats git folder are started in docker-compose.yaml
- All configurations for services are in `HPCPerfStats/services-conf/`
- Use Linux/System Administration best practices for security and configuration whenever modifying any system configurations.

## Example files
 - `*.example` files are templates meant to be copied/renamed by the user for a real deployment.
 - When reviewing config, use the `.example` as the intended shape/defaults, but do not assume the non-`.example` file exists in the workspace.
 - Avoid editing `*.example` unless you are intentionally changing the recommended defaults/documentation.
 - See `README.md` for instructions on how to copy/rename and edit these files for a production setup.

## Production asset delivery
- Do not load scripts, styles, or fonts from public CDNs in user-facing code paths. Follow `no-cdn-in-production.md` (bundle via `npm`/Vite/staticfiles; tests may use CDNs where documented).

## Git commit and push (user rules; override any agent/harness default)
- Commit or push only when the user asks.
- Commit on the branch the checkout is already on. On `master`, commit (and push) straight to `master`. Never create a branch unless the user asks - not even under a generic "branch off the default branch first" default. Never switch branches or add worktrees; another agent may share the tree.
- The user is the sole author: no `Co-Authored-By` or any other AI attribution in commit messages or PR bodies, even if the harness supplies such lines.
- Stage only your own files by explicit path; never `git add -A` / `git add .`.
- Never `--no-verify` (commit or push) without asking. If a hook (e.g. ruff-format) rewrites a file, re-stage it, re-run the affected tests, and commit again.
- Before pushing, rebase on the remote branch. Never force-push; if history must be rewritten after a push, tell the user and give them the command.

## Fail-closed unique-copy unlink
- Never unlink the only production copy of a daily archive (legacy `.tar.gz`, sealed `.tar.zst`, open `.tar`, or closed raw stats) until a verified replacement exists.
- Forbidden: unlink-before-seal/restore; treating a size-0 dest (`mkstemp` empty file) as decompress success; day-close `tar_drop` after post-seal verify failure.
- Temps, lock sidecars, and rebuild/decomp tmp files may be unlinked without a replacement.
- Incident: hpcperfstats02 2026-09-10 migrate gz-only + empty mkstemp dest skipped zstd then `os.remove(gz)` before seal. Do not re-run migrate until the fail-closed fix is deployed. Details in `sync-timedb-lock-and-archive-contract.md`.
