---
paths:
  - "**/docker-compose*.yaml"
  - "**/hpcperfstats.ini*"
  - "**/hpcperfstats.ini.example"
  - ".claude/**/README.md"
  - ".github/**/README.md"
  - ".plans/**"
  - ".plans/**/README.md"
  - ".unlazy-retired/**/README.md"
  - ".unlazy/**/README.md"
  - ".vale/**/README.md"
  - "README.md"
  - "docker-compose*/**/*.yaml"
  - "docs/**/README.md"
  - "docs/explanation/pipeline-concurrency.md"
  - "docs/how-to/operate/**/*.md"
  - "docs/how-to/operate/upgrade-the-stack.md"
  - "docs/how-to/operate/verify-sync-timedb.md"
  - "docs/reference/compose-services.md"
  - "docs/reference/pipeline-configuration.md"
  - "docs/reference/release-notes.md"
  - "docs/tutorials/install-hpcperfstats.md"
  - "hpcperfstats-tools/**/README.md"
  - "hpcperfstats.ini*/**"
  - "hpcperfstats/**/README.md"
  - "hpcperfstats/dbload/lib/conf_parser.py"
  - "hpcperfstats/dbload/lib/sync_timedb_parsing.py"
  - "hpcperfstats/dbload/sync_timedb.py"
  - "hpcperfstats/hpcperfstats.ini*"
  - "hpcperfstats/hpcperfstats.ini*/**"
  - "scripts/**/README.md"
  - "scripts/lib/podman_runtime.sh"
  - "services-conf/**/README.md"
  - "services-conf/resolve_proxy_ssl_certs_dir.py"
  - "test_runs/**/README.md"
  - "tests/**/README.md"
  - "tests/compose_test_cmd.sh"
  - "tests/podman_*.sh"
  - "tests/podman_*/**/*.sh"
  - "tests/run_*/**/*_workflow.sh"
  - "tests/run_*_workflow.sh"
---
# No Production `.env` For INI Config

Production must not require .env or shell env flags for site config already in hpcperfstats.ini

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

## Law (non-negotiable)

**Production deploys must not require operators to create a Compose `.env` file, export shell environment variables, or add pipeline `environment:` entries for site/pipeline configuration that belongs in `hpcperfstats.ini` or `docker-compose.yaml`.**

If a knob belongs in INI or settings — for example **`server=`**, paths, pool sizes, **ingest telemetry**, or TLS **`proxy_ssl_source.device`** — Compose / install / soak docs must consume it from those files. Do **not** make **`export FOO=…`**, **`.env`**, **`${FOO:?…}`**, or **“set `HPCPERFSTATS_*=1` on the pipeline container”** the production contract for that knob.

**Operator law (hpcperfstats04 2026-09-26):** production operators do **not** use environment variables for soak/telem toggles. Agents must not invent env-only production contracts for knobs that should be `[PIPELINE]` INI keys.

## Pipeline / soak telemetry (canonical)

| Knob | Production surface | Forbidden as production contract |
|------|--------------------|----------------------------------|
| Parse-stage **and** write/COPY shares on `ingest file` lines | **`[PIPELINE] sync_ingest_telemetry`** (default **no**) — one knob for both token families | Dual INI keys; `HPCPERFSTATS_SYNC_INGEST_TELEMETRY` (or retired PARSE/WRITE env names) for overnight/prod enable |
| Memory attribution lines (`sync_timedb_mem_telemetry:`) | **`[PIPELINE] sync_timedb_mem_telemetry`** (default **no**) | New env-only memory telem |

Ship INI keys + `conf_parser` getters + commented `# key = no` in **`hpcperfstats.ini.example`** in the **same task** as the telem feature (`hpcperfstats-ini-format.mdc`, `deploy-ini-with-code-no-phase-zero.mdc`). Overnight enable = bake **`sync_ingest_telemetry = yes`** into site INI on the **same redeploy** as the CODE that needs it — not compose `environment:`. Test/CI may set **`HPCPERFSTATS_SYNC_INGEST_TELEMETRY=1`** to override INI default-off.

**Incident — overnight decision soak (04, 2026-09-26):** write telem was documented as env-only while parse used a separate INI key; operator left env empty; parse stages appeared while write phases were absent. Do not ship multiple outcome-line telem toggles or env as the production enable path.

## Proxy TLS (canonical example)

| Allowed | Forbidden in production docs / base compose |
|---------|-----------------------------------------------|
| Set **`proxy_ssl_source.device`** in **`docker-compose.yaml`** | Requiring **`HPCPERFSTATS_SSL_CERTS_DIR`** for `up` / `down` / `build` |
| Optional **`HPCPERFSTATS_SSL_CERTS_REL`** in settings for LE **`live/hostname`** only | Teaching operators to maintain a project **`.env`** or mandatory pre-start resolve for TLS |
| **`docker compose up --build`** (entrypoint materializes PEMs at start) | Defaulting production settings to the CI self-signed fixture |
| Test/CI: **`test_proxy_ssl_source`** overlay bind to **`tests/fixtures/proxy-ssl`** | Build-time host **`/`** bind or **`additional_contexts`** for TLS |

**`resolve_proxy_ssl_certs_dir.py`** runs inside **`proxy_entrypoint.sh`** at container start so Compose needs **no** ``additional_contexts`` and **no** operator ``.env``. That is **not** an excuse to ``rm -rf`` paths that might symlink into ``/etc/letsencrypt``.

## Allowed env uses (narrow)

- **Process titles / container runtime** already set in compose (`HPCPERFSTATS_INI=…` inside the image path).
- **Optional LE subpath** via **`HPCPERFSTATS_SSL_CERTS_REL`** in **`docker-compose.yaml`** (commented in `.example`); unset for flat PEM dirs.
- **Test/CI-only** exports inside **`tests/compose_test_cmd.sh`** / workflow scripts / Podman A/B arms (never the production install or overnight soak path). Env may **override** an INI telem default inside unit tests; it must **not** be the documented production enable path.
- **One-shot diagnostics** where the operator pastes a command that substitutes a resolved path — prefer the resolve helper over a standing env var.

## Agent requirements

- When adding Compose interpolation for site identity/paths, prefer settings + INI over new **`HPCPERFSTATS_*`** production env contracts.
- When adding **opt-in telemetry / soak / closed-book** toggles for pipeline daemons, add **`[PIPELINE]` INI** + getter first; document enable as INI `= yes` on redeploy.
- Update **`docs/tutorials/install-hpcperfstats.md`** in the same task when install steps change (`readme-installation-sync.mdc`).
- Dual-register this rule when triggers change (`agent-discipline-core.mdc` + `hook_task_router.py`).

## Overlap

- **`immutable-image-ini-policy.mdc`** — bake INI into images; no runtime INI bind; TLS via settings volume + entrypoint.
- **`hpcperfstats-ini-format.mdc`** — INI is the site config surface (TLS path is **not** in INI).
- **`minimal-compose-install-footprint.mdc`** — keep operator compose edits minimal.
- **`deploy-ini-with-code-no-phase-zero.mdc`** — INI change ships with CODE redeploy; no env workaround.
- **`compose-operator-terminal-commands.mdc`** — Pending soak commands must ask for INI telem keys, not pipeline env.
