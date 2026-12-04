---
paths:
  - "**/docker-compose*.yaml"
  - "**/hpcperfstats.ini*"
  - "**/hpcperfstats.ini.example"
  - "docker-compose*/**/*.yaml"
  - "docs/explanation/pipeline-concurrency.md"
  - "docs/reference/pipeline-configuration.md"
  - "hpcperfstats.ini"
  - "hpcperfstats.ini*/**"
  - "hpcperfstats.ini.example"
  - "hpcperfstats/dbload/lib/conf_parser.py"
  - "hpcperfstats/dbload/lib/ini_section_placement.py"
  - "hpcperfstats/hpcperfstats.ini*"
  - "hpcperfstats/hpcperfstats.ini*/**"
  - "services-conf/resolve_proxy_ssl_certs_dir.py"
---
# hpcperfstats.ini Format And Wiring

Format and wiring contract for hpcperfstats.ini and hpcperfstats.ini.example

Canonical example: **`HPCPerfStats/hpcperfstats.ini.example`**. Runtime path is **`/home/hpcperfstats/hpcperfstats.ini`** (image build or operator copy); see **`immutable-image-ini-policy.mdc`**.

## Layout (mandatory)

- One **`#` comment line** immediately above each key (active or commented optional).
- **Blank line** between each comment+key block.
- Use **`key = value`** with single spaces (no wide tab alignment).
- **No** multi-paragraph essays, install walkthroughs, or external URLs in the ini file. Put prose in **`docs/reference/pipeline-configuration.md`** or **`docs/explanation/pipeline-concurrency.md`**.

Example:

```ini
# One-line description of this key (include default when helpful).
option_name = value

# Next key comment.
next_option = value
```

## Example cleanliness (mandatory)

Active (uncommented) keys in **`hpcperfstats.ini.example`** must be either:

- **Required** — registry default is `None` (site identity, paths, secrets, integration endpoints), or
- **Intentional overrides** — value differs from `INI_OPTION_DEFAULTS` / `INI_OPTION_REGISTRY` (for example `debug = True` while the code default is `no`).

Do **not** leave an active line whose value equals the registry default (exact string match, or float-equal such as `24` vs `24.0`). Document those tunables as commented `# key = <default>` so operators see the default without duplicating it as an override.

Enforcement: `test_hpcperfstats_ini_example.py::test_ini_example_active_keys_do_not_equal_registry_defaults`.

When adding a new tunable whose example value is the registry default, add it **commented** in the example (still documented). Soften deploy guidance in **`deploy-ini-with-code-no-phase-zero.mdc`** accordingly.

## Section taxonomy

| Section | Put keys here when… | Examples |
|---------|---------------------|----------|
| **`[DEFAULT]`** | Install/site identity; PostgreSQL connection; **`total_cores`** | `machine`, `server`, `secret_key`, `engine_name`, `dbname`, `host`, `port`, `total_cores` |
| **`[PORTAL]`** | Gunicorn, Django web stack, CORS, API thread pools, Django session PG timeouts — **not** ingest/archive/metrics | `gunicorn_workers`, `parallel_db_prefetch_max`, `db_conn_max_age`, `cors_origin_scheme` |
| **`[PIPELINE]`** | `sync_timedb`, archive/seal, `update_metrics`, `sync_acct`, `listend` paths and tuning | `sync_ingest_pool_processes`, `metrics_pool_processes`, `sync_*`, `metrics_*`, `archive_*`, `acct_path` |
| **`[OAUTH2]`** | OAuth2 client/tenant URLs only | `client_id`, `authorize_url`, … |
| **`[RMQ]`** | RabbitMQ monitor ingest only | `rmq_server`, `rmq_queue` |
| **`[SYSLOG]`** | Pipeline syslog-ng allowlist/listeners only | `allow_from`, `listen_tcp`, … |
| **`[CACHE]`** | Django Valkey cache URL only | `valkey_location` |
| **`[XALT]`** | Optional XALT DB integration only | `xalt_*` |

**`[DEFAULT]` block order:** install/site identity → PostgreSQL connection → **`total_cores`** (and other site-wide non-pipeline keys).

## Section placement

- Each option must live in the **same `[section]`** as its `conf_parser` reader and **`ini_section_placement.expected_section()`**.
- Example: **`sync_archive_require_db_ingest`** is **`[PIPELINE]`**, not `[DEFAULT]` or `[PORTAL]`.

**Prefix heuristics (enforced in `ini_section_placement.py`):**

- `sync_*`, `metrics_*`, `ingest_*` → **`[PIPELINE]`**
- `archive_*` → **`[PIPELINE]`**
- **`sync_pipeline_drop_page_cache`** → **`[PIPELINE]`** (default **`yes`**)
- `gunicorn_*`, `parallel_db_*`, `api_small_*`, `db_conn_*`, `db_statement_*`, `db_idle_*`, `cors_*` → **`[PORTAL]`**
- `xalt_*` → **`[XALT]`**; `rmq_*` → **`[RMQ]`**

When ambiguous, ask the operator/product owner; do not guess.

## When adding or changing a tunable

In the **same task**:

1. Classify using the taxonomy above.
2. Add or update the getter in **`hpcperfstats/dbload/lib/conf_parser.py`**, reading the key from its one section only (no old-section fallback; sites move keys with **`scripts/rewrite_hpcperfstats_ini.sh`**, see **`docs/reference/release-notes.md`**, INI keys read only from their own section).
3. Append **`(section, option, default)`** to **`INI_OPTION_REGISTRY`** (`default` is a str code fallback, or `None` when required).
4. Ensure **`ini_section_placement.py`** covers the option (explicit map or prefix rule).
5. Document the key in **`hpcperfstats.ini.example`** in the correct section and **`[DEFAULT]`** order. If the example value equals the registry default, use a **commented** `# key = <default>` line (see **Example cleanliness** above); keep the key **active** only when it is required (`default is None`) or an intentional non-default override.
6. Run **`test_hpcperfstats_ini_example.py`**, **`test_ini_section_placement_contract.py`**, and relevant **`test_conf_parser.py`** cases.

## Getter naming

- Prefer **`get_<option>`** matching the INI key (path getters may use a `_path` suffix).
- Do not leave orphan getters for removed options; remove registry, example, and getter together.

## Registry and drift tests

- **`hpcperfstats/dbload/lib/conf_parser.py`** → **`INI_OPTION_REGISTRY`**: every ini-backed `(section, option, default)` tuple; getters load fallbacks via **`ini_registry_default()`** / **`_pipeline_get()`**.
- **`hpcperfstats/ini_section_placement.py`** → **`expected_section()`** / **`validate_registry_sections()`**.
- **`hpcperfstats/tests/test_hpcperfstats_ini_example.py`**: example documents every registry entry; **no active key equals registry default** (exact or float-normalize).
- **`hpcperfstats/tests/test_ini_section_placement_contract.py`**: registry matches placement contract.

## Env-only overrides (not ini keys)

Do **not** add ini entries for knobs that are **environment-only** unless you also wire a `conf_parser` reader. Document env vars in **`docs/how-to/develop/run-tests.md`** or **`docs/reference/pipeline-configuration.md`** (Environment overrides) (for example `HPCPERFSTATS_LARGE_JOB_*`, `WEB_CONCURRENCY`, `HPCPERFSTATS_METRICS_*` overrides).

## Overlap

- **`readme-installation-sync.mdc`** — Installation copy/edit steps for `hpcperfstats.ini`.
- **`immutable-image-ini-policy.mdc`** — no runtime bind-mount of ini in compose.
- **`sync-timedb-db-before-archive-contract.mdc`** — `sync_archive_require_db_ingest` semantics.
