---
paths:
  - ".claude/**/README.md"
  - ".github/**/README.md"
  - ".plans/**"
  - ".plans/**/README.md"
  - ".unlazy-retired/**/README.md"
  - ".unlazy/**/README.md"
  - ".vale/**/README.md"
  - "README.md"
  - "docs/**/README.md"
  - "docs/how-to/develop/diagnose-update-metrics.md"
  - "docs/how-to/develop/run-sync-timedb-benchmarks.md"
  - "docs/how-to/develop/run-tests.md"
  - "docs/how-to/operate/**"
  - "docs/how-to/operate/**/*.md"
  - "docs/plans/**"
  - "docs/reference/compose-services.md"
  - "docs/reference/release-notes.md"
  - "docs/reference/test-layout.md"
  - "docs/tutorials/install-hpcperfstats.md"
  - "hpcperfstats-tools/**/README.md"
  - "hpcperfstats/**/README.md"
  - "scripts/**/README.md"
  - "services-conf/**/README.md"
  - "test_runs/**/README.md"
  - "tests/**/README.md"
---
# Compose Operator Terminal Commands

Operator diagnostics must use copy/paste Compose blocks per service

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Also **Read** when a plan or implementation is **blocked** and you need the operator to run terminal commands to gather facts (logs, DB rows, Valkey keys, queue depth, config inside a service).

When a **plan**, **implementation**, or **diagnostic step** needs more information from a terminal and the agent cannot run it locally, give the operator **copy/paste-ready** commands that run **inside the correct Compose service** — not bare host commands that assume `db` / `valkey` / Django settings resolve on the Linux host.

## Mandatory format

1. **Working directory (prose only)** — state once in plan/chat prose that the operator runs compose from the checkout containing `docker-compose.yaml` (typically `HPCPerfStats/`). **Do not** put `cd …` before `podman-compose` in operator paste blocks.
2. **No host `cd` before Compose** — on this Linux workspace, fenced operator blocks start with `podman-compose -p hpcperfstats …`. Do not substitute another runtime's command form. **`cd` inside** an `exec`/`run` shell is fine when the path is inside the container.
3. **One block per service** — if multiple commands target the same container (`web`, `db`, `valkey`, `rabbitmq`, `pipeline`, `proxy`), **combine them into a single command** (chain with `&&`, or wrap in `sh -lc '…'` / `bash -lc '…'`).
4. **Copy/paste** — each service gets **one fenced `bash` block** the operator can run as-is; label the block with the **service name** and **what output to paste back**.
5. **Prefer `exec` on a running stack** — `podman-compose -p hpcperfstats exec <service> …` when services are already up; use `run --rm` only for one-off tasks that do not need the full running stack.
6. **Do not split** — avoid numbered micro-steps like “run A, then run B, then run C” on the same service when they can be one block.
7. **Compose entry** — **`docker-compose.yaml`** (from **`docker-compose.yaml.example`**, gitignored) **`include:`** **`docker-compose.defaults.yaml`** and merges site overrides on top. Prefer `podman-compose -p hpcperfstats …` with no extra **`-f`** (default file discovery) — **never** `-f docker-compose.app.yaml` (obsolete). Ensure **`docker-compose.yaml`** exists before commands that need the full stack (`cp docker-compose.yaml.example docker-compose.yaml`).
8. **Test overlay** — workflow scripts use **`tests/docker-compose.test-overlay.yaml`** (gitignored). Committed template is **`tests/docker-compose.test-overlay.yaml.example`**; **`compose_test_cmd.sh`** copies it when missing. Do not commit local overlay edits without backporting the example.

## Resolve paths from INI first (mandatory)

Before operator commands touch archive, accounting, logs, or other on-disk data:

1. **Do not hardcode** `/hpcperfstats/...`, `/opt/hpcperfstats_data/...`, or site-specific paths unless the operator already pasted the resolved values.
2. **First block (pipeline service)** — read paths from production INI inside the container via **`conf_parser` getters** (not raw ConfigParser), then use those variables in all later commands in the plan:

```bash
podman-compose -p hpcperfstats exec pipeline su hpcperfstats -c 'python3 -c "
from hpcperfstats.dbload.lib import conf_parser as cfg
print(\"data_dir\", cfg.get_data_dir_path())
print(\"archive_dir\", cfg.get_archive_dir_path())
print(\"daily_archive_dir\", cfg.get_daily_archive_dir_path())
print(\"acct_path\", cfg.get_accounting_path())
"'
```

3. **Substitute** printed values into subsequent `exec`/`grep`/`stat` commands in the same plan (shell vars in the operator paste, or inline after the INI block in **Completed findings**).
4. Key names and sections — **`hpcperfstats-ini-format.mdc`** (`data_dir`, `archive_dir`, `daily_archive_dir`, `acct_path`, etc.).

**Anti-pattern — production `.env` / `HPCPERFSTATS_SSL_CERTS_DIR` for proxy TLS (hpcperfstats04 2026-08-29):** site TLS path is **`proxy_ssl_source.device`** in **`docker-compose.yaml`**. Do **not** require operators to `export HPCPERFSTATS_SSL_CERTS_DIR=…` or maintain a Compose **`.env`** for proxy startup (`no-production-env-for-ini-config.mdc`). PEMs materialize at container start via **`resolve_proxy_ssl_certs_dir.py`** in **`proxy_entrypoint.sh`**. Fail-closed `${VAR:?…}` also broke bare **`compose down`** when unset.

**Anti-pattern — bind only Let’s Encrypt `live/hostname` or `rm -rf` on a symlink into it (hpcperfstats04 2026-08-29):** mount parent **`/etc/letsencrypt`** with optional **`HPCPERFSTATS_SSL_CERTS_REL=live/hostname`**; never bind the leaf alone (archive symlinks break). Never **`rm -rf`** paths that might be symlinks into **`/etc/letsencrypt/live/...`**. After renew: **`podman-compose -p hpcperfstats restart proxy`** (no image rebuild).

**Anti-pattern — sync_timedb checkpoint path:** Do **not** assume checkpoint lives at `{data_dir}/.sync_timedb_state.json`. The supervisor checkpoint is **`os.path.join(conf_parser.get_archive_dir_path(), '.sync_timedb_state.json')`** (same **`archive_dir`** as sealed archive root from INI). Resolve **`archive_dir`** from INI first, then grep/stat that path.

### Use `conf_parser` for sync_timedb paths (mandatory)

Operator Python one-liners inside **`pipeline`** that touch **`archive_dir`**, **`daily_archive_dir`**, accounting paths, or **`sync_timedb` sidecars** must use **`hpcperfstats.dbload.lib.conf_parser`** getters — the same module the supervisor uses — **not** raw **`ConfigParser().get('PIPELINE', 'archive_dir')`**.

| Getter | Use |
|--------|-----|
| `get_archive_dir_path()` | Raw archive tree, checkpoint `.sync_timedb_state.json`, `.sync_timedb_day_raw_removal/` |
| `get_daily_archive_dir_path()` | Daily `.tar` / sealed siblings |
| `get_accounting_path()` | Sacct / accounting file |

Getters honor **`PIPELINE`** + legacy **`PORTAL`** sections and normalization; bare **`ConfigParser`** often returns **`None`** for interpolated keys (e.g. `%(data_dir)s/archive`) — **`TypeError: join … NoneType`** on sidecar paths.

**Anti-pattern — hardcoded data roots** (`/hpcperfstats/…`, `/opt/hpcperfstats_data/…`) in Pending `python3 -c` / `ls` without `conf_parser` getters — Cursor **`preToolUse`** `check-live-plan-operator-discovery.py` **denies** Write/StrReplace to the live plan.

**Anti-pattern — raw ConfigParser for `archive_dir`:**

```python
c = ConfigParser(); c.read("/home/hpcperfstats/hpcperfstats.ini")
arch = c["PIPELINE"].get("archive_dir", c["DEFAULT"].get("archive_dir"))  # often None
```

**Anti-pattern — inventing `calendar_date_from_stats_path`:** that symbol **does not exist**. Public helpers are `calendar_date_from_daily_tar_path` (daily `.tar` basename) and `daily_tar_path_for_stats_path` (raw → daily tar). For a raw stats epoch path day hint, use:

```python
from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    daily_tar_path_for_stats_path,
    calendar_date_from_daily_tar_path,
)
tgz = cfg.get_daily_archive_dir_path()
tar = daily_tar_path_for_stats_path(p, tgz) if os.path.isfile(p) else None
day = calendar_date_from_daily_tar_path(tar) if tar else None
```

**Anti-pattern — inventing unparsable-raw `manifest.json`:** do **not** probe `os.path.join(archive_dir, ".sync_timedb_unparsable_raw", "manifest.json")`. Quarantine **files** live under **`.sync_timedb_unparsable_raw/`**; the JSON sidecar is **`{archive_dir}/.sync_timedb_unparsable_raw.json`** via **`manifest_path_for_archive(archive_dir)`** (`sync_timedb_archive_helpers`). Wrong path prints `manifest_exists False` even when quarantine moves are happening (hpcperfstats03, 2026-07-17).

```bash
podman-compose -p hpcperfstats exec pipeline su hpcperfstats -c 'python3 -c "
from hpcperfstats.dbload.lib import conf_parser as cfg
from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    manifest_path_for_archive,
    quarantine_dir_for_archive,
)
import json, os
arch = cfg.get_archive_dir_path()
mf = manifest_path_for_archive(arch)
qd = quarantine_dir_for_archive(arch)
print(\"archive_dir\", arch, \"manifest\", mf, \"exists\", os.path.isfile(mf))
print(\"quarantine_dir\", qd, \"isdir\", os.path.isdir(qd))
if os.path.isfile(mf):
  doc = json.load(open(mf))
  print(\"manifest_keys\", list(doc)[:20] if isinstance(doc, dict) else type(doc).__name__)
"'
```

**Anti-pattern — Valkey archive-member census after the in-process cutover:** `sync_timedb` no longer stores member maps or job queues in Valkey. Census durable maps on disk:

| Concern | Sidecar |
|---------|---------|
| Job snapshot | `{archive_dir}/.sync_timedb_job_store.json` |
| Day member map / skip / degraded | `{archive_dir}/.sync_timedb_archive_members/{day}.json` |
| Populate workers | `[thread:populate-pool]` titles |

```bash
podman-compose -p hpcperfstats exec pipeline \
  su hpcperfstats -c 'python3 -c "
from hpcperfstats.dbload.lib import conf_parser as cfg
import os
arch = cfg.get_archive_dir_path()
print(\"job_store\", os.path.join(arch, \".sync_timedb_job_store.json\"), os.path.isfile(os.path.join(arch, \".sync_timedb_job_store.json\")))
print(\"members_dir\", os.path.join(arch, \".sync_timedb_archive_members\"), os.path.isdir(os.path.join(arch, \".sync_timedb_archive_members\")))
"'
```

**Anti-pattern — Django/ORM imports without bootstrap (hpcperfstats03 / web hpcperfstats04 2026-08-06; live-distinct fingerprint web hpcperfstats04 2026-10-21):** importing `sync_timedb_ingest_readiness`, `host_data`, **`sync_timedb_day_raw_removal`** (pulls readiness → models), **`job_data` / `proc_data` / other `machine.models`**, **`job_plot_artifacts`** (imports `jid_table` → models), or related ORM helpers from bare `python3 -c` inside **pipeline or web** raises **`ImproperlyConfigured`** (`Requested setting INSTALLED_APPS…`). The former Python gz migrate script hit the same failure before it called **`ensure_django()`**; gz days now go through the day_close `migrate_legacy_gz` stage or the offline `scripts/migrate_daily_archive_gz_to_zst.sh`, which imports no Django. Call **`ensure_django()`** first. Prefer `from hpcperfstats.dbload.lib.django_bootstrap import ensure_django` over hand-rolling `DJANGO_SETTINGS_MODULE` + `django.setup()`. For **deploy fingerprints** of constants in `job_plot_artifacts` / `metrics_host_data_sql`, prefer **source-only** package-root `Path.read_text` (no module import) — see corrected block below.

**Corrected — web source-only live-distinct / probe fingerprint (hpcperfstats04 2026-10-21):**

```bash
podman-compose -p hpcperfstats exec web su hpcperfstats -c 'python3 -c "
import hpcperfstats
from pathlib import Path
root = Path(hpcperfstats.__file__).resolve().parent
jp = (root / \"site\" / \"lib\" / \"machine\" / \"job_plot_artifacts.py\").read_text()
sp = (root / \"analysis\" / \"metrics\" / \"lib\" / \"metrics_host_data_sql.py\").read_text()
for line in jp.splitlines():
  if line.startswith(\"LIVE_DISTINCT_SQL_PROBE_ENABLED\") or line.startswith(\"LIVE_DISTINCT_MAX_HOSTS\") or line.startswith(\"LIVE_DISTINCT_MAX_HOST_HOURS\"):
    print(line)
for line in sp.splitlines():
  if line.startswith(\"LIVE_DISTINCT_STATEMENT_TIMEOUT_MS\"):
    print(line)
needle = \"SET\" + \" LOCAL\"
print(\"jid_scoped_has_SET_LOCAL\", needle in sp and \"jid_scoped_distinct_host_time_count\" in sp)
"'
```


**Anti-pattern — migrate gz-only unlinks gzip after empty mkstemp dest (hpcperfstats02 2026-09-10):** a temp-tar migrate created an empty `mkstemp` dest, the decompress treated the existing file as success and skipped zstd, and the gzip was removed before any seal. No code writes a temp tar for a gz day now:

- **Online (pipeline running):** the day_close **`migrate_legacy_gz`** stage converts a gz-only day (streamed gzip -> zst, whole-stream sha256 equal to the gzip stream's), drops the gz of a gz + zst day when every chosen gz member is in the zst by name, size and sha256, and union-merges the day otherwise. The gz is removed only by `unlink_legacy_gz_verified`, after pass 2 (re-read of the placed zst) and a gz and zst identity recheck. Watch it with the `stage_exit ... stage=migrate_legacy_gz` lines and the census `legacy_gz_days=` / `legacy_gz_kept=` / `legacy_gz_merged=` tokens (`docs/reference/sync-timedb-stall-signatures.md`).
- **Offline (pipeline stopped, bulk runs):** **`scripts/migrate_daily_archive_gz_to_zst.sh`**, dry run unless `--apply`; `--allow-running` is for the dry run only and `--apply --allow-running` exits 2. It streams gzip -> zst into `<day>.tar.zst.offline.tmp`, requires the recompressed stream's sha256 to equal the gzip stream's, places the `.tar.zst` with a no-clobber `ln`, and removes a gz only inside `rm_gz_verified` (re-read of the placed zst, every chosen gz member by name, size and sha256, gz size, mtime and inode recheck); days with an open `.tar` are left alone.

Ranch is **not** a complete backup of every gz day, so "restore from Ranch" is not a fallback that makes a gz unlink safe: treat every `.tar.gz` as the last copy of its members. When a day is already missing and Ranch holds it, restore it from Ranch (`sharrell@ranch:`) into INI `get_daily_archive_dir_path()` with `--ignore-existing`. Never unlink the only production `.tar.gz` / `.tar.zst` / open `.tar` until a verified replacement exists (`workspace-guardrails.mdc`, `sync-timedb-lock-and-archive-contract.mdc` A–D).

**Anti-pattern — migrate gz-only drop nested-locks gzip (hpcperfstats02 2026-09-10):** a canary migrate of `2025-03-20` sealed `.tar.zst`, then hit `Timed out waiting 180.0s for read lock: …/YYYY-MM-DD.tar.gz.fnctl.lock` on the gz its own write lock already held and kept the gzip (`gzip_members=0` while locked). The stage and the gate pass `already_locked=True` for that gz. Do **not** `rm` a gzip by hand. Do not chain `canary && full` in one podman-compose `-c` (canary exit 1 skips the full run).

**Anti-pattern — `DayRawRemovalCoordinator(...)` missing required kwargs (hpcperfstats02 2026-09-04):** constructing with only `archive_data_dir=` / `tgz_archive_dir=` raises **`TypeError: missing … host_name_ext … get_quarantine_skip_paths`**. Always pass **`host_name_ext`** (from `cfg.get_host_name_ext() or ""`) and **`get_quarantine_skip_paths`** (e.g. `lambda: set()` for read-only census), plus **`ensure_django()`** before import:

```bash
docker compose exec pipeline su hpcperfstats -c 'python3 -c "
from hpcperfstats.dbload.lib.django_bootstrap import ensure_django
ensure_django()
from hpcperfstats.dbload.lib import conf_parser as cfg
from hpcperfstats.dbload.lib.sync_timedb_day_raw_removal import DayRawRemovalCoordinator
arch = cfg.get_archive_dir_path()
daily = cfg.get_daily_archive_dir_path()
coord = DayRawRemovalCoordinator(
  archive_data_dir=arch,
  host_name_ext=cfg.get_host_name_ext() or \"\",
  tgz_archive_dir=daily,
  log_fn=None,
  get_quarantine_skip_paths=lambda: set(),
)
print(\"ok\", type(coord).__name__)
"'
```

```bash
docker compose exec pipeline su hpcperfstats -c 'python3 -c "
from hpcperfstats.dbload.lib.django_bootstrap import ensure_django
ensure_django()
from hpcperfstats.dbload.lib import conf_parser as cfg
from hpcperfstats.dbload.lib.sync_timedb_ingest_readiness import (
    stats_file_head_ingested_in_db,
)
import os
arch = cfg.get_archive_dir_path()
path = os.path.join(arch, \"HOST\", \"EPOCH\")
print(\"exists\", os.path.isfile(path), \"gate_ready\", stats_file_head_ingested_in_db(path))
"'
```

**Corrected — web ORM sample (`proc_data` / `job_data`, hpcperfstats04 2026-08-06):**

```bash
docker compose exec web su hpcperfstats -c 'python3 -c "
from hpcperfstats.dbload.lib.django_bootstrap import ensure_django
ensure_django()
from hpcperfstats.site.lib.machine.models import proc_data, job_data
import json
j = job_data.objects.order_by(\"-end_time\").values_list(\"jid\", flat=True).first()
print(\"jid\", j)
rows = list(proc_data.objects.filter(jid=j).values(
  \"host\",\"proc\",\"uid\",\"vm_peak\",\"vm_hwm\",\"vm_stk\",\"vm_exe\",\"vm_lib\",\"threads\")[:5])
print(json.dumps(rows, default=str, indent=2))
"'
```

**Anti-pattern — Branch C / day_raw_removal fingerprint via `inspect.getsource` import (hpcperfstats03 2026-07-31):** `from hpcperfstats.dbload.lib import sync_timedb_day_raw_removal` without `ensure_django()` aborts the whole forensics block after manifests already printed. For **source-only** deploy fingerprints, **read the `.py` file text** (no module import):

```bash
docker compose -p hpcperfstats -f docker-compose.yaml exec pipeline su hpcperfstats -c 'python3 -c "
from pathlib import Path
p = Path(\"/home/hpcperfstats/hpcperfstats/dbload/lib/sync_timedb_day_raw_removal.py\")
src = p.read_text(encoding=\"utf-8\", errors=\"replace\")
fn = \"_reclassify_retryable_skips_on_disk\"
print(\"src_exists\", p.is_file())
print(\"branch_c_reclassify_allows_deleting\", \"PHASE_DELETING\" in src and fn in src)
print(\"reclassify_src_has_done_only_guard\", \"delete_phase_done\" in src and fn in src)
"'
```

**Corrected — day raw removal manifest (05-22 example):**

```bash
docker compose -p hpcperfstats exec pipeline su hpcperfstats -c 'python3 -c "
import json, os
from hpcperfstats.dbload.lib import conf_parser as cfg
arch = cfg.get_archive_dir_path()
assert arch, \"archive_dir unset\"
mf = os.path.join(arch, \".sync_timedb_day_raw_removal\", \"2026-05-22.json\")
doc = json.load(open(mf))
entries = doc.get(\"entries\", {})
verified_not_deleted = sum(
    1 for e in entries.values()
    if isinstance(e, dict) and e.get(\"status\") == \"verified\"
    and not e.get(\"deleted\") and os.path.isfile(e.get(\"path\", \"\"))
)
print(\"archive_dir\", arch)
print(\"phase\", doc.get(\"phase\"), \"entries\", len(entries),
      \"verified_not_deleted\", verified_not_deleted,
      \"deleted_count\", doc.get(\"deleted_count\"),
      \"verified_count\", doc.get(\"verified_count\"))
"'
```

**Lessons learned (hpcperfstats03, 2026-06):** `phase=done` + `verified_not_deleted=0` + janitor `closed_raw_on_disk` ⇒ likely **ghost delete** (`deleted=True` in manifest, files still on disk) and/or **unmanifested** closed raw — not “1578 verified-not-deleted”. Prefer printing **`deleted_count`** / **`verified_count`** manifest fields alongside the per-entry scan.

When the operator already pasted the relevant `[PIPELINE]` / `[DEFAULT]` lines, skip the INI block and use their values.

## Service-specific logs (not raw pipeline firehose)

**Pipeline logs are noisy** — janitor ticks, unrelated days, imap deferrals, and routine ingest lines drown the signal. **Do not** ask for unfiltered `docker compose logs pipeline` (full firehose with no `grep`) as the primary diagnostic.

**Anti-pattern — ingest flood drowning day_close:** grepping full pipeline logs for mixed tokens (`chunk ingest` + `day_close`) returns mostly ingest lines. Prefer **day_close-only** patterns:

```bash
docker compose -p hpcperfstats logs pipeline 2>&1 | grep -E \
  'janitor: day_close|discover_ready_day_close|immediate day_close|handoff_priority|handoff_cross_day|handoff_priority_age' | tail -80
```

**Anti-pattern — bare ISO date tokens in grep:** patterns like `2026-06-07|2026-07-04` match **`populate_wait identity_drift`** (and other day-keyed members-store lines) far more often than day_close. Use day_close / handoff signatures above, or require `day_close` / `handoff` in the same `grep -E`.

**Anti-pattern — handoff requeue day+count only:** older logs printed `day_close handoff requeue day=… paths=N` without the sticky path. Prefer grepping **`sample_path=`** / **`derived_day=`** / **`handoff_priority_age`** after this fix.

### No `--tail` on `compose logs` (mandatory)

**Do not** use `docker compose logs … --tail=N` (or podman-compose equivalent) in operator discovery blocks, plans, or chat diagnostics.

Long-running **`pipeline`** containers accumulate **days** of `[sync_timedb]` stdout. Compose/Podman **`--tail`** reads only the **last N lines of the retained buffer** — often **before** the stall window — so `grep` returns **empty or stale** results even when matching lines exist earlier in the log.

| Do | Don't |
|----|-------|
| **Full log + grep:** `docker compose -p hpcperfstats logs pipeline 2>&1 \| grep -E 'sig1\|sig2'` | `docker compose logs pipeline --tail=500` (with or without grep) |
| **Limit after grep:** `… \| grep -E '…' \| tail -40` when operator should paste only recent matches | `--tail` before `grep` |
| **Separate service blocks** — `pipeline` vs `proxy` vs `web` vs `db`; one hypothesis per labeled block | One giant mixed log paste |
| **In-container** `grep`/`tail` on a **known** log file path (after INI/`ls` confirms it exists) | Assume `/home/hpcperfstats/log/sync_timedb.log` exists (often missing — stdout only) |
| State **what signal** you need in the `#### <service> — …` label | "Paste pipeline logs" |

**Good** — full compose log stream, filtered, then tail matches only:

```bash
docker compose -p hpcperfstats logs pipeline 2>&1 | \
  grep -E 'startup drain blocked|chunk_wait_day_raw_delete|ingest file path=|day_close complete' | tail -40
```

**Bad** — `--tail` truncates before the stall window (empty grep on podman-compose sites):

```bash
docker compose logs pipeline --tail=500 | grep -E 'stall signature'
docker compose logs pipeline --tail=200
```

**Bad** — unfiltered firehose:

```bash
docker compose logs pipeline
```

## Service mapping (default)

| Need | Service | Example shell |
|------|---------|---------------|
| Django / pytest / manage.py / app Python | `web` | `docker compose exec web bash -lc '…'` |
| PostgreSQL / Timescale | `db` | `docker compose exec db psql -h localhost -U hpcperfstats -c "…"` |
| Valkey | `valkey` | `podman-compose -p hpcperfstats exec valkey valkey-cli -n 1 …` |
| RabbitMQ | `rabbitmq` | `docker compose exec rabbitmq rabbitmqctl …` |
| Ingest / sync_timedb / pipeline data | `pipeline` | `docker compose exec pipeline su hpcperfstats -c '…'` |
| nginx / proxy logs | `proxy` | `docker compose logs proxy 2>&1 \| grep -E 'error\|warn' \| tail -40` |

Match **`docs/reference/compose-services.md`** *Common commands* and **`readme-installation-sync.mdc`** (`docker compose exec <service>` over hardcoded container names).

### Anti-pattern — `psql -U postgres` (hpcperfstats04)

The compose **`db`** role is **`hpcperfstats`**, not the stock Postgres superuser. `psql -U postgres` fails with **`FATAL: role "postgres" does not exist`** (hpcperfstats04 2026-08-12). Always pass **`-h localhost -U hpcperfstats`**.

| Do | Don't |
|----|-------|
| `docker compose exec db psql -h localhost -U hpcperfstats -c "…"` | `psql -U postgres …` / omit `-h localhost` when the peer map expects TCP |

### Anti-pattern — `exec db psql` without `-h localhost` (Unix socket needs a password)

`db` loads the committed **`services-conf/postgres_pg_hba.conf`** (`-c hba_file=/etc/postgresql/pg_hba.conf`). **Unix-socket** logins (`local`) use **`scram-sha-256`**, the same as network logins from `web` / `pipeline`; only **loopback** (`127.0.0.1` / `::1`) inside `db` stays `trust`. `psql` / `pg_dump` with no `-h` use the socket, so a bare `exec db psql -U hpcperfstats` prompts **`Password for user hpcperfstats:`** (with `-T`: **`fe_sendauth: no password supplied`**), and the paste hangs or comes back empty. Same for `podman exec hpcperfstats_db_1 psql …` and in-container scripts.

| Do | Don't |
|----|-------|
| `podman-compose -p hpcperfstats exec -T db psql -h localhost -U hpcperfstats -c "…"` | `exec db psql -U hpcperfstats -c "…"` (no `-h`, socket → password prompt) |
| `exec -T db pg_dump -h localhost -U hpcperfstats …` | `exec db pg_dump -U hpcperfstats …` |
| From `web` / `pipeline` (socket at `/run/postgresql`): Django ORM / `manage.py dbshell` (password from INI) | `psql -h db` from the host (no compose DNS) |

### Anti-pattern — `psql` census when `db` is at `max_connections` (hpcperfstats01)

When backends are exhausted, `psql` itself is refused with **`FATAL: sorry, too many clients already`** (hpcperfstats01 2026-10 census), so a `pg_stat_activity` query yields no rows. Count backends from the process table instead and map client IPs to services.

| Do | Don't |
|----|-------|
| `docker compose exec db sh -c "ps -eo args \| grep -c '^postgres: hpcperfstats'"` plus `docker compose exec pipeline hostname -i` / `docker compose exec web hostname -i` to attribute `postgres: … <ip>(…) idle` lines | `psql … -c "SELECT … FROM pg_stat_activity"` as the only census when slots are full |

### Anti-pattern — heredoc SQL in a pasted block (hpcperfstats01 2026-11-17)

A `psql -f - <<'SQL' … SQL` block pasted with leading spaces never ends: the indented `  SQL` is not the terminator, the shell sits at `>`, the operator presses Ctrl-C, and nothing runs. The indent is not the operator's doing: **copying a code block out of the Claude Code TUI adds 2 leading spaces to every line, every time** (hpcperfstats04 2026-11-21, the `schema_rows_near_bounds` EXPLAIN block failed the same way). Every heredoc in a chat block is therefore broken; `<<-` does not help (it strips tabs only). One long `-c "…"` line instead breaks the 68-character paste limit (copy/paste hard-wraps it). The Claude Code Stop hook (`.claude/hooks/hpc_claude_hooks.py`, `shell_block_issues`) rejects a final message whose `bash`/`sh` fence has a heredoc or a line over 68 characters (`PASTE_LINE_MAX`). A double-quoted `Q="…"` built over several short lines also works when the SQL needs shell variables: use `'…'` SQL literals inside it, never `$$` (bash expands it to the PID).

| Do | Don't |
|----|-------|
| SQL in a single-quoted shell variable with short lines, `$$…$$` string literals (no nested quotes), `${Q//TT/$t}` substitution, one `psql -c "$Q"` per item | `psql -f - <<'SQL'` heredocs; one 400-character `-c` line |
| Placeholder tokens that cannot occur in the substituted values (`XHOSTX`, `XSTARTX`, `XENDX`) | `T0`/`T1` tokens: an ISO time `…T18:00…` contains `T1`, so `${q//T1/$T1}` corrupts the start time |
| When a block uses variables that the operator sets from another block's output (`H=… T0=… T1=…`), check they are set first: `if [ -z "$H" ] …; then echo STOP …; else …; fi` | Sending the query with empty values: `invalid input syntax for type timestamp with time zone: ""` (hpcperfstats02 2026-11-17, block run before the node output existed) |

The query shape matters as much as the quoting. The same `Q=` block with a host picked by `WHERE type = … AND event = … ORDER BY time DESC LIMIT 1` over every host hit **`canceling statement due to statement timeout`** at 120 s (hpcperfstats01 2026-11-17): `host_data` has no index that leads with `type`/`event`. Pick the job (and its window) from `job_data`, which is small, then read `host_data` by **`host` + time window** (the `(host, time)` index). Do not key on `jid`: host rows often carry no accounting jid (see the `host_data.filter(jid=…)` GPU anti-pattern), so a jid lookup can come back empty with data present. `job_data.host_list` may hold short names while `host_data.host` stores the FQDN; add the suffix (taken here from one newest `host_data` row) before comparing.

Corrected pattern (indentation-safe, every line ≤ 68 chars, indexed):

```bash
Q='SET statement_timeout = 120000;
WITH sfx AS (
  SELECT substring(host from $$\.(.*)$$) AS s FROM host_data
  WHERE time > now() - make_interval(days => 7) LIMIT 1),
j AS (
  SELECT DISTINCT ON (queue) queue, jid, end_time,
    greatest(start_time, end_time - make_interval(mins => 30))
      AS t0,
    CASE WHEN host_list[1] LIKE $$%.%$$ THEN host_list[1]
      ELSE host_list[1] || $$.$$ || (SELECT s FROM sfx)
    END AS host
  FROM job_data
  WHERE end_time > now() - make_interval(days => 2)
    AND telemetry_last_time IS NOT NULL
  ORDER BY queue, end_time DESC)
SELECT j.queue, j.jid, d.host, d.type, d.dev, d.time,
  d.value, d.delta,
  round((d.arc / 1000.0)::numeric, 1) AS watts
FROM j CROSS JOIN LATERAL (
  SELECT * FROM host_data h
  WHERE h.host = j.host
    AND h.time BETWEEN j.t0 AND j.end_time
    AND h.type IN ($$intel_x86_rapl$$, $$amd_x86_rapl$$)
    AND h.event = $$pkg_energy$$
  ORDER BY h.dev, h.time LIMIT 6) d
ORDER BY 1, 5, 6 LIMIT 60;'
podman-compose -p hpcperfstats exec -T db psql -h localhost \
  -U hpcperfstats -P footer=off -c "$Q"
```

### Anti-pattern — multi-line `if … then … else … fi` in a long node block (c122-018 2026-11-21)

A monitor correctness block wrapped prep and verify in `if timeout … $PREP …; then … else echo STOP …; fi`. After the copy and paste, bash reported `syntax error near unexpected token 'else'` and then `'fi'`, so nothing ran. The `else` branch's `echo "STOP prep failed rc=$?"` then ran on its own and printed the syntax error's status. The block also printed the `prep.log` tail and the newest fault report from an **earlier** run, which made the paste look like a real failed run. A compound statement fails as a whole when one of its lines is lost or altered in the copy. Artifact pickups by "newest file" read stale results.

| Do | Don't |
|----|-------|
| One standalone statement per step: `timeout … >"$L/prep.log" 2>&1`, then `PRC=$?; echo "== prep rc=$PRC"`, then `test "$PRC" -eq 0 && … verify …` and `test "$PRC" -ne 0 && tail -n 20 "$L/prep.log"` | `if …; then …; else …; fi` spanning a long command in a pasted block |
| Clear the run's own logs at the start (`rm -f "$L/prep.log" "$L/verify.log"`), and pick results with `find "$R" -maxdepth 1 -newer "$L/start" -name …` | `ls -t "$R"/report_*.txt \| head -n 1` (picks an older run's file when this run wrote none) |
| First line prints a checkout check (`grep -q <new symbol> <file> && echo ok \|\| echo STOP`), so a partial or old paste shows | Starting the block with the run itself |

### Anti-pattern — monitor unit vs package vs binary name (LS6 c317-016 2026-11-17)

`systemctl is-active` prints `inactive` for a unit that does not exist, so `systemctl is-active hpcperfstatsd` reads like a stopped monitor on every node. The names differ by object:

| Object | Name | Source |
|--------|------|--------|
| systemd unit | `hpcperfstats` (`hpcperfstats.service`) | `monitor/hpcperfstats.spec:117` |
| RPM package | `hpcperfstatsd` | `monitor/hpcperfstats.spec` `Name:` |
| binary / process | `/usr/sbin/hpcperfstatsd` | `src/hpcperfstats.service` `ExecStart` |

| Do | Don't |
|----|-------|
| `systemctl status hpcperfstats --no-pager`, `journalctl -u hpcperfstats`, `rpm -q hpcperfstatsd`, `ps … \| grep '[h]pcperfstatsd'` | `systemctl is-active hpcperfstatsd` (unit not found reads as `inactive`); `rpm -q hpcperfstats` |

### Anti-pattern — monitor DEBUG build on an LS6 node without `cmake` on root's PATH (c313-031 2026-11-23)

`prepare_rpmbuild_ls6.sh --debug-build` stopped with **`prep rc=127`** and `./scripts/build_static_bundle.sh: line 506: cmake: command not found`. LS6 compute nodes keep cmake under `/opt/apps/cmake/<version>/bin` (3.21.3 and 3.24.2 on c313-031), and a root shell has neither it nor Lmod on PATH. The operator had to add it by hand and paste the block again.

| Do | Don't |
|----|-------|
| In the node block, before the build: `CM=$(ls -d /opt/apps/cmake/*/bin 2>/dev/null \| sort -V \| tail -n 1)`, then `command -v cmake >/dev/null \|\| export PATH=$PATH:$CM`, then `echo "cmake=$(command -v cmake)"` so a missing cmake shows before the build | Assume a root shell on a compute node has the build tools the dev host has (`module load` does not work as root there) |

### Anti-pattern — `journalctl -b -1` for a site that "went down" (hpcperfstats01 2026-11-30)

The operator said 01 "went down", and the block looked for OOM kills in the previous boot (`journalctl -k -b -1`). `last -x` showed no reboot since 2026-10-26: only the stack had stopped, so `-b -1` was a clean poweroff a month earlier and the grep found nothing. `podman logs` of the old pipeline container also saved 1 line, because the container had already been removed.

| Do | Don't |
|----|-------|
| Check `uptime` and `last -x reboot shutdown \| head -n 6` first; search the boot that covers the outage (`journalctl -k -b 0 --since -4d`) | Assume "down" means a host reboot and read `-b -1` |
| Read container exit state with `podman inspect <c> --format "$T"`, building `T` over short lines (`T="$T rc={{.State.ExitCode}}"`) for `OOMKilled`, `ExitCode`, `FinishedAt`; plus `podman events --since 72h --until 1s --filter event=died` | Rely on `podman logs` of a container that `up` may already have recreated |

### Anti-pattern — hard-coded pipeline container name in a log-rate block (hpcperfstats04 2026-12-01)

A lines-per-hour block ran `podman logs --timestamps hpcperfstats_pipeline_1` on a host whose pipeline was not started. `podman logs` printed one `Error:` line, the awk counted it as a log line, `date -d 'Error:'` failed twice, and the block printed `lines=1 lines_per_h=3600` as if it were a measurement.

| Do | Don't |
|----|-------|
| Find the container first (`podman ps -a --format '{{.Names}}' \| grep -E '(^\|[_-])pipeline([_-][0-9]+)?$'`), print `container=` (or `NONE`), count only lines whose first field is a timestamp (`$1 ~ /^[0-9][0-9][0-9][0-9]-/`), send the rest to stderr as `skip:`, and call `date -d` only when the count is above 0 | Hard-code `hpcperfstats_pipeline_1`, count every line `podman logs` prints, or turn an error line into a rate |

### Anti-pattern — `nohup` notice read as the first sample of a node log (c313-031 2026-12-02)

A monitor soak started its RSS logger with `nohup sh rsslog.sh "$P" >rss.log 2>&1 &`. `nohup` wrote `nohup: ignoring input` into `rss.log` before the first sample. The check block's slope awk took line 1 as the start (`NR==1{t=$1;…}`), so `t` was 0 and it printed `hours 498950 … MiB_per_h 1.4e-06`, which looks like a measurement.

| Do | Don't |
|----|-------|
| Start background loggers with `</dev/null` (`nohup sh x.sh "$P" </dev/null >log 2>&1 &`), and have every reader take only lines whose first field is the timestamp: `A='$1 ~ /^[0-9]+$/ {if (!n++) {t=$1; a=$6}; e=$1; b=$6}'`, printing the sample count `n` with the rate | Take `NR==1` as the first sample, or compute a rate from a log that another process's notices can also write to |

### Anti-pattern — host block assumes `zstd` and an exact mount destination (hpcperfstats01 2026-12-02)

A block that checked moved `.tar.zst` files on the hpcperfstats01 host printed `command -v zstd tar` (only `/bin/tar` came back) and still ran `zstd -t` and `zstd -dc | tar -tvf -` in the background: every log read `zstd: command not found`, `zt=127`, `ps=127 2 0`. Earlier, `podman inspect` mounts were matched with `$2 == "/hpcperfstats"` while the destination is `/hpcperfstats/`, so the host path came back empty and a host `find` searched `/`. The site hosts have no `zstd`; the pipeline image does.

| Do | Don't |
|----|-------|
| Run `zstd` / `tar` checks in the pipeline image: `I=$(podman inspect "$C" --format '{{.Image}}')`, then `podman run -d --rm --network none --user 0 --entrypoint bash -v "$T:/t:ro" -v "$O:/o" "$I" -c '...'` (add `,z` to both volumes when `getenforce` is `Enforcing`), writing one result line per file with `zt=` and `${PIPESTATUS[*]}` | Call `zstd` on a site host, or print `command -v` and carry on when it is missing |
| Branch on a host tool before using it (`if command -v X >/dev/null; then ...; else echo "NO X"; fi`; never `exit` in a paste block, it closes the operator's shell) | Treat `command -v` output as information only |
| Map a container path to the host with the trailing slash stripped (`{d = $2; sub(/\/$/, "", d)}`) and print `NOT FOUND` when nothing matched; a host path known from the operator (for example `/data/hpcperfstats_data/site_data/daily_archive` on hpcperfstats01) beats a lookup | Compare `$2` to `/hpcperfstats` exactly, or run `find` on an empty or guessed path |

### Anti-pattern — redirect after an `&&`/`||` list (hpcperfstats02 2026-12-02)

A detached placement ran `podman exec -d ... sh -c "$P >/tmp/place.log 2>&1"` with `P='a && b && c || { echo FAIL; rm -f part; }'`. A redirect binds to the last simple command or group only, so the log existed only when the `||` branch ran; on success the operator's `tail -f /tmp/place.log` failed with `No such file or directory`.

| Do | Don't |
|----|-------|
| Group the whole list before redirecting: `sh -c "{ $P; } >/tmp/x.log 2>&1"`, and end the list with an explicit `echo OK` / `echo FAIL` so the log always gets a verdict line; test that the success path writes the log | Append `>log` after `a && b || c`, or test only the failure branch of a detached block |

### Anti-pattern — GPU node discovery commands (GPU field response, 2026-11-18)

Four GPU-node commands failed on real nodes during the GPU discovery round:

| Failed | Why | Do instead |
|--------|-----|------------|
| One `dcgmi dmon -e 1002,…,1015,1016` on A100 (DCGM 3.1.8) | Every watch failed with `Error setting watches. Result: -6: Feature not supported`: A100 lacks 1015/1016 and keeps profiling fields in separate groups (A.1 / A.2 / A.3, `dcgmi profile -l`), so a mixed list fails as a whole | One `dmon` per profiling group (`1002,1003,1004,1006` / `1008,1013,1014` / `1007` / `1015,1016`); a failing group then costs one line, not the run |
| `journalctl -b -o cat -u hpcperfstats \| grep …` | `timeout 30` killed it (`Terminated`) on nodes with a long boot journal | `journalctl -u hpcperfstats --since -12h` (bounded window) |
| `xpumcli version` | Not a subcommand on XPUM 1.2.33 (`The following argument was not expected`) | `xpumcli discovery -d 0` for versions |
| `xpumcli diag -d 0 -l 2` as a GPU load | Finished in under 10 s, before sampling started, so EU metrics saw no load | `xpumcli diag -d 0 --stress --stresstime 1` (one minute) |
| Per-group `dcgmi dmon` on A100 with the monitor running | `Result: -37: The third-party Profiling module returned an unrecoverable error` for every group: the monitor's DCGM profiling watch holds the module | Read the monitor's own `nvidia_gpu` row from `/dev/shm/hpcperfstatsd-debug/fast` (debug builds) as the evidence; do not stop the service for discovery |

`dcgmproftester1N --no-dcgm-validation -t <field>` exits 253 for 1013 / 1014 / 1015 (no direct IMMA / HMMA / DFMA load); its tensor load (1004) is HMMA. Print `--help | grep -A14 -- '-t <'` before relying on a target field.

### Anti-pattern — `rabbitmqctl … 2>/dev/null` hides failures (hpcperfstats04)

Piping or redirecting **`rabbitmqctl` / `rabbitmq-plugins` stderr to `/dev/null`** yields empty pastes when the CLI fails (wrong user, node not ready, cookie mismatch) while **`ss`/`netstat` listeners still print**. Operators then cannot tell whether plugins/queues were queried.

| Do | Don't |
|----|-------|
| Print `rabbitmqctl` stdout **and** stderr (`2>&1`), or omit redirects | `rabbitmqctl status 2>/dev/null \| head` |
| Prefer unfiltered `exec rabbitmq rabbitmqctl list_queues name messages consumers` | Assume empty CLI output means “no queues” |
| `exec rabbitmq rabbitmqctl …` as the container command | Wrap `rabbitmqctl` in `sh -lc` / `bash -lc` |

### Anti-pattern — `exec rabbitmq sh -lc 'rabbitmqctl…'` → `not found` (hpcperfstats04 2026-08-11)

Login shells inside the **`rabbitmq:*-management-alpine`** image do **not** put `rabbitmqctl` on `PATH` (`/usr/sbin` / RabbitMQ sbin omitted). `exec rabbitmq sh -lc 'rabbitmqctl list_queues …'` prints **`rabbitmqctl: not found`**. Direct exec uses the image entrypoint PATH and works (may print a 60s CLI timeout banner, then the table).

| Do | Don't |
|----|-------|
| `docker compose … exec rabbitmq rabbitmqctl list_queues name messages consumers` | `exec rabbitmq sh -lc 'rabbitmqctl …'` |
| `exec rabbitmq rabbitmqctl status` for node health | Assume wrapping `sh` preserves sbin `PATH` |

### Anti-pattern — `rabbitmqctl list_alarms` (hpcperfstats01 2026-08-25)

RabbitMQ **4.3.4** has **no** `list_alarms` CLI (`Command 'list_alarms' not found` / exit **64**). Chaining it with **`&&`** after `rabbitmqctl status` **short-circuits** queues / conf.d / cgroup / mnesia probes. Alarms already appear under the **`Alarms`** section of **`rabbitmqctl status`**.

| Do | Don't |
|----|-------|
| Read **`Alarms`** from `rabbitmqctl status` | `rabbitmqctl list_alarms` |
| Chain follow-up `list_queues` / `cat conf.d` / cgroup with **`;`** (or separate `exec`) so a failed CLI cannot hide later probes | `status && list_alarms && list_queues …` |

With the **`rabbitmq:*-management-alpine`** image, `rabbitmq-plugins list -e` should show **`rabbitmq_management`**. Absence of the management plugin means the non-management image is still running.

```bash
docker compose -p hpcperfstats -f docker-compose.yaml exec rabbitmq rabbitmqctl list_queues name messages consumers
```

### Anti-pattern — reading app files from the checkout tree instead of the installed package

The image runs `pip install --no-deps .` so `web` / `pipeline` import `hpcperfstats` from **site-packages**. `/home/hpcperfstats/hpcperfstats/` under the container cwd is often a stale `COPY . .` snapshot. `showmigrations` can list a migration that `ls hpcperfstats/site/lib/machine/migrations/` never shows (hpcperfstats04, 2026-07-31 — ephemeral `0031` written by startup `makemigrations` into site-packages).

| Do | Don't |
|----|-------|
| Resolve `importlib.import_module(…).__path__[0]` / `__file__` then `ls` / `cat` | `ls hpcperfstats/site/lib/machine/migrations/` relative to container cwd |
| Source fingerprints via installed package path | Assume checkout tree matches running code |

```bash
docker compose -p hpcperfstats -f docker-compose.yaml exec web bash -lc 'python3 -c "
import importlib
m = importlib.import_module(\"hpcperfstats.site.lib.machine.migrations\")
print(m.__path__[0])
" && ls -la "$(python3 -c "import importlib; print(importlib.import_module(\"hpcperfstats.site.lib.machine.migrations\").__path__[0])")"/003*.py'
```

### Anti-pattern — `timescaledb_information.hypertable_compression_stats` is not a view

Compression sizes are **functions**, not views: `hypertable_compression_stats('host_data')`, `chunk_compression_stats('host_data')`. Querying `timescaledb_information.hypertable_compression_stats` raises **`relation … does not exist`** on every fleet host (2026-07-31). The `timescaledb_information` schema exposes `hypertables`, `chunks`, `jobs`, `compression_settings` — not compression byte totals. Function name is valid across catalog **2.17.2–2.28.2** on this fleet (no `*_columnstore_stats` rename required for operator pastes).

| Do | Don't |
|----|-------|
| `FROM hypertable_compression_stats('host_data')` | `FROM timescaledb_information.hypertable_compression_stats` |
| Fallback: `pg_total_relation_size` on chunk regclasses from `timescaledb_information.chunks` | Invent a view under `timescaledb_information` for compression bytes |

```bash
docker compose -p hpcperfstats -f docker-compose.yaml exec db psql -h localhost -U hpcperfstats -c "SELECT pg_size_pretty(sum(before_compression_total_bytes)) AS before_compression, pg_size_pretty(sum(after_compression_total_bytes)) AS after_compression, round(sum(before_compression_total_bytes)::numeric / NULLIF(sum(after_compression_total_bytes), 0), 1) AS compression_ratio, pg_size_pretty(sum(before_compression_total_bytes) - sum(after_compression_total_bytes)) AS extra_space_needed_to_decompress FROM hypertable_compression_stats('host_data');"
```

### Anti-pattern — inventing `conf_parser.get_metrics_pool`

`hpcperfstats.dbload.lib.conf_parser` has **no** `get_metrics_pool()`. Operator `cfg.get_metrics_pool()` raises **`AttributeError`** (hpcperfstats04 2026-08-06). Use **`get_metrics_pool_processes()`**; despite the compatibility key name, it now returns the in-process thread count. Do **not** chain `python3 -c … && docker compose logs …` when the Python can fail — empty exit short-circuits and **drops the log paste**.

| Do | Don't |
|----|-------|
| `print(cfg.get_metrics_pool_processes())` | `cfg.get_metrics_pool()` |
| Separate host-side `logs … \| grep` block **or** `;` before logs | `python … && logs …` after a fallible one-liner |

```bash
docker compose -p hpcperfstats -f docker-compose.yaml exec pipeline su hpcperfstats -c 'python3 -c "
from hpcperfstats.dbload.lib import conf_parser as cfg
print(\"metrics_pool_threads\", cfg.get_metrics_pool_processes())
"'
```

### Anti-pattern — assuming `get_sync_ingest_telemetry` on every image

Pre–`ingest-telemetry-single-ini` images have **no** `conf_parser.get_sync_ingest_telemetry` (hpcperfstats04 2026-09-26 — `AttributeError`). Do **not** `&&`-chain pipeline logs after that getter. Fingerprint with `getattr(cfg, "get_sync_ingest_telemetry", None)` (or call only after redeploy that ships the getter). Production enable remains INI **`sync_ingest_telemetry=yes`** on the same CODE redeploy (`no-production-env-for-ini-config.mdc`) — not env.

| Do | Don't |
|----|-------|
| `fn = getattr(cfg, "get_sync_ingest_telemetry", None); print("missing" if fn is None else fn())` | Bare `cfg.get_sync_ingest_telemetry()` on unknown image age |
| `python3 -c '…' ; podman-compose … logs --timestamps …` | `python3 -c '…get_sync_ingest_telemetry…' && logs …` |

```bash
podman-compose -p hpcperfstats -f docker-compose.yaml exec pipeline su hpcperfstats -c 'python3 -c "
from hpcperfstats.dbload.lib import conf_parser as cfg
print(cfg.get_sync_ingest_pool_processes())
fn = getattr(cfg, \"get_sync_ingest_telemetry\", None)
print(\"get_sync_ingest_telemetry\", \"missing\" if fn is None else fn())
"' ; podman-compose -p hpcperfstats -f docker-compose.yaml logs --timestamps pipeline 2>&1 | rg -m 5 'ingest file path=.*(delta_s=|orm_materialize_s=)' || true
```

### Anti-pattern — inventing `conf_parser.get_listend_pool_processes`

`conf_parser` has **no** `get_listend_pool_processes()`. Operator pastes that call it raise **`AttributeError`** (hpcperfstats04 2026-09-24 rate-match classify). The real getter is **`get_listend_db_ingest_pool_processes()`** (listend live DB ingest thread pool). Ingest width for `sync_timedb` remains **`get_sync_ingest_pool_processes()`**.

| Do | Don't |
|----|-------|
| `print(cfg.get_listend_db_ingest_pool_processes())` | `cfg.get_listend_pool_processes()` |
| `print(cfg.get_sync_ingest_pool_processes())` for sync width | Invent a shortened `get_listend_pool_*` name |

```bash
docker compose -p hpcperfstats -f docker-compose.yaml exec pipeline su hpcperfstats -c 'python3 -c "
from hpcperfstats.dbload.lib import conf_parser as cfg
print(cfg.get_listend_db_ingest_pool_processes())
print(cfg.get_sync_ingest_pool_processes())
"'
```

### Anti-pattern — inventing `job_data.metrics_complete`

`job_data` has **no** `metrics_complete` field. Operator ORM `.values("metrics_complete")` raises **`FieldError: Cannot resolve keyword 'metrics_complete'`** (hpcperfstats03, 2026-07-23). Use **`metrics_distinct_time_count`** (and related telemetry fields) for metrics readiness.

| Do | Don't |
|----|-------|
| `job_data.objects.filter(...).values("jid", "metrics_distinct_time_count", …)` | `.values("metrics_complete")` |

### Anti-pattern — `_jobs_queryset(day_lo, day_hi)` (hpcperfstats04 2026-08-11)

`_jobs_queryset(date, min_time, rerun)` takes **three** required positionals. The second arg is **runtime seconds** (typically **300**), **not** an end datetime. Calling `_jobs_queryset(day_lo, day_hi)` raises **`TypeError: missing a required argument: 'rerun'`**. Run listing census on **pipeline** as `_jobs_queryset(day, 300, False)`.

| Do | Don't |
|----|-------|
| `_jobs_queryset(day_lo, 300, False)` | `_jobs_queryset(day_lo, day_hi)` |

### Anti-pattern — mix listend hardlink + update_metrics grep then `tail`

Pipeline logs mix **listend** hardlink floods with **update_metrics** scheduler lines. A combined `grep -E 'hardlink|update_metrics|Date Range'` then `tail -80` drowns the metrics window (hpcperfstats04 2026-08-11). Use a **metrics-only** pattern (`Date Range` / `candidate_jids` / `window_rollover` / `empty_pass`) and `grep` the full buffer before any `tail`.

| Do | Don't |
|----|-------|
| `logs pipeline 2>&1 \| grep -E 'Date Range\|candidate_jids\|window_rollover\|empty_pass' \| tail -80` | Mix `hardlink` + metrics tokens then `tail -80` |

### Anti-pattern — grepping retired update_metrics heartbeat lines (hpcperfstats04 2026-11-23)

`grep -E 'metrics (scheduler: admit paused|admission:)'` and `grep -E 'metrics progress'` printed **nothing** after the d9 rebuild: the hourly `metrics progress:` line and the per-minute `metrics admission:` line no longer exist. One `metrics census` line every `CENSUS_LOG_INTERVAL_S` (`update_metrics._format_metrics_census`, stdout, so `logs pipeline`) carries them as `group=key:value,...` tokens: memory and admission are `mem_gib=handoff:,rss:,est:,meas:,budget:` and `admit=inflight:,rows_hmin:,grid_b_hmin:` (only while a sliding session reported in-flight work recently), finished jobs `jobs=done_1h:,...`. `metrics scheduler: admit paused` still exists but prints only while the headroom gate refuses a job, so empty is normal with memory fine. Grep the code (`log_print(` in `update_metrics.py`) for the current text before writing a log grep.

| Do | Don't |
|----|-------|
| `grep -E "$P"` with `P` = `metrics (census\|progress:\|admission:` + `\|scheduler: admit paused)` (matches images before and after the census) | `grep -E 'metrics (scheduler: admit paused\|admission:)'` / `grep 'metrics progress'` alone |
| `grep -F 'metrics census' \| grep -oE '(jobs\|mem_gib\|admit\|fail)=[^ ]+'` for the memory picture | `rss_gib=` / `est_gib=` tokens (retired with the admission line) |

```bash
P='metrics (census|progress:|admission:'
P="$P|scheduler: admit paused)"
podman-compose -p hpcperfstats logs pipeline 2>&1 \
  | grep -E "$P" | tail -n 3 | cut -c1-700
podman-compose -p hpcperfstats logs pipeline 2>&1 \
  | grep -F 'metrics census' \
  | grep -oE '(jobs|mem_gib|admit|fail)=[^ ]+' | tail -n 12
```

### Metrics thread titles contain brackets

`ps` / thread titles like `update_metrics.py [thread:metrics-pool]` contain **`[`**. Passing that string to BRE `grep -c '…[thread:metrics-pool]…'` opens a character class and can fail. Use **`grep -F`** / `fgrep`, or escape brackets.

| Do | Don't |
|----|-------|
| `ps -eT -o pid,tid,args \| grep -F '[thread:metrics-pool]' \| grep -v grep` | `grep -c '[thread:metrics-pool]'` (BRE) |
| `grep -Fc '[thread:metrics-pool]'` | Unescaped `[` in basic `grep` patterns |

### Anti-pattern — long web `python3 -c` census (podman-compose)

Long one-liners through **web** `python3 -c` are truncated by podman-compose (hpcperfstats04 2026-08-11, cut at `int("samples"…`). Prefer a **short pipeline** one-liner, or a tiny in-container script file — not a multi-hundred-character web `-c`.

### Anti-pattern — inventing `job_data.nnodes`

`job_data` has **no** `nnodes` field (Slurm accounting name). Operator ORM `.values("nnodes")` raises **`FieldError`** (hpcperfstats04 2026-08-04). Use **`nhosts`** (model field) and/or **`len(host_list)`** / SQL **`cardinality(host_list)`**; core count is **`ncores`**.

| Do | Don't |
|----|-------|
| `.values("jid", "nhosts", "ncores", "host_list", …)` | `.values("nnodes")` |
| `cardinality(host_list) AS nhosts` in `psql` | invent Slurm column names on `job_data` |

### Anti-pattern — inventing Django model `Job`

There is **no** `Job` class in `hpcperfstats.site.lib.machine.models`. The accounting table model is **`job_data`**. `from …models import Job` raises **`ImportError: cannot import name 'Job'`** (hpcperfstats04 2026-08-04). Prefer string `jid` values (`CharField` PK).

| Do | Don't |
|----|-------|
| `from hpcperfstats.site.lib.machine.models import job_data` | `from …models import Job` |
| `job_data.objects.filter(jid__in=[…]).values("jid", "nhosts", …)` | `Job.objects.…` |

### Anti-pattern — inventing `job_detail_artifact.schema_version` / `fingerprint`

`job_detail_artifact` fields are **`artifact_kind`**, **`artifact_schema`**, **`artifact_scope`**, **`input_fingerprint`**, payload columns — not `schema_version` or `fingerprint`. Selecting invented names raises **`FieldError`** (hpcperfstats03, 2026-07-23).

| Do | Don't |
|----|-------|
| `.values("artifact_kind", "artifact_schema", "artifact_scope", "input_fingerprint")` | `.values("schema_version", "fingerprint")` |

### Anti-pattern — inventing `job_plot_artifact.artifact_kind` / `load_job_plot_artifact`

`job_plot_artifact` uses **`plot_kind`** + **`layout`** (not detail’s `artifact_kind` / `artifact_scope`). Load helpers: **`load_cached_job_plot_entry`**. Selecting `artifact_kind` raises **`FieldError`**; importing `load_job_plot_artifact` raises **`ImportError`** (hpcperfstats04, 2026-08-05).

| Do | Don't |
|----|-------|
| `.values("plot_kind", "layout", "artifact_schema", "input_fingerprint")` | `.values("artifact_kind", "artifact_scope", …)` |
| `load_cached_job_plot_entry(jid, kind, layout, fp)` | `load_job_plot_artifact(...)` |

### Anti-pattern — `job_data.host_list` is `text[]`, not a CSV string

`job_data.host_list` is Django **`ArrayField`** → Postgres **`text[]`**. Operator SQL that does `trim(host_list)` / `string_to_array(host_list, ',')` fails with **`function pg_catalog.btrim(text[]) does not exist`** (hpcperfstats03, 2026-07-23).

| Do | Don't |
|----|-------|
| `hd.host = ANY (j.host_list)` | `trim(both from j.host_list)` |
| `unnest(j.host_list)` when you need one row per host | `string_to_array(j.host_list, ',')` |

**Corrected — host_data poison / event probe (cheapest first):**

`host_data` is a Timescale hypertable with **`(host, time DESC)`**. Even **one-host + exact `type`/`event` `GROUP BY` over full accounting `start_time`/`end_time`** can still hit **`canceling statement due to statement timeout`** at 120s on long jobs (hpcperfstats03, 2026-07-23, JID 857260, `metrics_distinct_time_count≈2745`). Prefer:

1. Print **`job_data`** metadata only (instant).
2. Use **`COALESCE(telemetry_first_time, start_time)` / `COALESCE(telemetry_last_time, end_time)`**.
3. Probe **one** `(type, event)` with **`ORDER BY time DESC LIMIT N`** (no full-window aggregate).
4. If poison is already confirmed in **`metrics_data`**, skip raw `host_data` and use the **web** cohort instead.

```bash
docker compose -p hpcperfstats -f docker-compose.yaml exec db psql -h localhost -U hpcperfstats -c "
SELECT jid, start_time, end_time, telemetry_first_time, telemetry_last_time,
       host_list[1] AS host0, cardinality(host_list) AS nhosts,
       metrics_distinct_time_count
FROM job_data WHERE jid = 'REPLACE_WITH_JOB_ID';
" -c "
SET statement_timeout = '60s';
WITH j AS (
  SELECT COALESCE(telemetry_first_time, start_time) AS t0,
         COALESCE(telemetry_last_time, end_time) AS t1,
         host_list[1] AS host0
  FROM job_data WHERE jid = 'REPLACE_WITH_JOB_ID'
)
SELECT hd.time, hd.host, hd.type, hd.event, hd.value, hd.arc
FROM host_data hd CROSS JOIN j
WHERE hd.host = j.host0
  AND hd.time >= j.t0 AND hd.time <= j.t1
  AND hd.type = 'nvidia_gpu'
  AND hd.event = 'gpu_io_link_total_bytes'
ORDER BY hd.time DESC
LIMIT 20;
"
```

**Anti-pattern — `host_data.filter(jid=…)` for GPU power/util samples:** returns **empty** even when Job Detail shows GPU poison (hpcperfstats01, 2026-07-30, JID `3351747` — `power_usage`/`gpu_util`/`gpu_count` by `jid` printed nothing; `gpu_count distinct []`). Analysis and Job Detail use **`host__in` + accounting/telemetry time window** (`gpu_job_detail_summary.py`); many host stats rows do **not** carry the accounting `jid`. **Do not** treat empty jid-scoped GPU queries as “no GPU telemetry.”

**Corrected — GPU poison probe (pipeline ORM, cheapest first):**

1. `job_data` metadata (`host_list`, telemetry bounds, `metrics_distinct_time_count`).
2. `metrics_data` for the jid (`max_gpu_power`, `avg_gpuutil`, `max_node_power_est_w`, …) — poison often already persisted here.
3. Only then `host_data` by **`host_list[0]` + telemetry window** + exact `type`/`event`, `ORDER BY time DESC` / slice `[:N]` (same cheap path as the `db` psql block above).

```bash
docker compose exec pipeline su hpcperfstats -c 'python3 -c "
from hpcperfstats.dbload.lib.django_bootstrap import ensure_django
ensure_django()
from hpcperfstats.site.lib.machine.models import job_data, host_data, metrics_data
jid = \"REPLACE_WITH_JOB_ID\"
j = job_data.objects.filter(jid=jid).values(
    \"jid\", \"start_time\", \"end_time\", \"telemetry_first_time\", \"telemetry_last_time\",
    \"host_list\", \"metrics_distinct_time_count\",
).first()
print(\"job\", j)
if not j:
    raise SystemExit(0)
print(\"metrics\", list(metrics_data.objects.filter(jid=jid).filter(
    metric__in=[\"max_gpu_power\", \"avg_gpuutil\", \"max_node_power_est_w\",
                \"avg_node_power_est_w\", \"detail_gpu_util_max\", \"detail_gpu_util_mean\"],
).values_list(\"metric\", \"value\", \"units\", \"no_data_reason\")))
hosts = j.get(\"host_list\") or []
host0 = hosts[0] if hosts else None
t0 = j.get(\"telemetry_first_time\") or j.get(\"start_time\")
t1 = j.get(\"telemetry_last_time\") or j.get(\"end_time\")
print(\"probe_host\", host0, \"t0\", t0, \"t1\", t1)
if host0 and t0 and t1:
    qs = host_data.objects.filter(
        host=host0, type=\"nvidia_gpu\", event=\"power_usage\",
        time__gte=t0, time__lte=t1,
    ).order_by(\"-time\")[:20]
    for r in qs:
        print(r.time, r.host, r.dev, r.event, r.value)
"'
```

**Anti-pattern — raw SQL `metrics_data.jid_id` (hpcperfstats04 2026-10-22):** FK column is **`metrics_data.jid`** (`db_column="jid"`). `SELECT … FROM metrics_data m WHERE m.jid_id = …` → **`column m.jid_id does not exist`**. Use **`m.jid`** in raw SQL/`psql`; ORM filter is **`metrics_data.objects.filter(jid=…)`** (not inventing a separate `jid_id` column name in SQL).

**Anti-pattern — broad `host_data` discovery with `ILIKE` / multi-host `ANY` / full-window `GROUP BY`:** do not ship Pending `db` blocks that `ILIKE '%gpu%'`, scan all job hosts, or aggregate every sample in a multi-day accounting window; use the cheapest-first pattern above.

**Anti-pattern — assume telemetry+LIMIT always finishes:** even the corrected one-host `ORDER BY time DESC LIMIT 20` probe can still hit **`statement timeout`** at 60s on large hypertables (hpcperfstats03, 2026-07-23, finding #7). When **`metrics_data` already shows poison** (e.g. `max_gpu_link_gbps≈2^63/1e9` or `≈2^64/1e9`, `max_packetrate≫1e11`, `detail_gpu_count` N×N, `avg_gpu_mem_bw_gbps` ≫1e5), **abandon raw `host_data`** for that diagnosis and continue from **`metrics_data` / web ORM** only.

**Anti-pattern — `EXPLAIN ANALYZE` / JOIN+COALESCE for `host_data.dev = 'j:…'` EXISTS (hpcperfstats04 2026-10-20):** unbounded `EXPLAIN (COSTS)` Append-scans all compressed chunks (bloom ColumnarScan; partial `host_data_dev_j_prefix_idx` unused). `EXPLAIN ANALYZE` of `JOIN job_data` + `COALESCE(telemetry_*, start/end)` hit **`canceling statement due to statement timeout`**. For Pending **db** proofs of shared-node EXISTS: use **`EXPLAIN (COSTS, BUFFERS)` only** (no ANALYZE) with **literal** `time >= … AND time <= …` from a prior `job_data` row paste — not runtime JOIN/COALESCE under prod `statement_timeout`. Literal bounds plan as Index Only Scan on one chunk (jid 62901, cost ~2835).

### Anti-pattern — Admin Monitor / freshness: 8-day `GROUP BY host, max(time)` (hpcperfstats04)

On large hypertables, **`SELECT host, max(time) FROM host_data WHERE time >= now() - interval '8 days' GROUP BY host`** costs ~**2e7+** and can hang ~10 minutes under a **600s** statement timeout. Admin Monitor now uses Valkey **`recent_host:*`** + LATERAL **`ORDER BY time DESC LIMIT 1`**, with a **3h** `GROUP BY` only when Valkey is empty.

| Do | Don't |
|----|-------|
| `SELECT time FROM host_data WHERE time > now() - interval '3 hours' ORDER BY time DESC LIMIT 1` | `SELECT max(time) …` over multi-day windows without LIMIT |
| Per-host: LATERAL / index probe for known FQDNs from Valkey DB `/1` | 8-day `GROUP BY host, max(time)` for Admin Monitor |
| 3h `GROUP BY` only as last-resort fallback (≤60s timeout) | Floor statement_timeout at **600000** ms for host freshness |

### Anti-pattern — Admin Monitor telemetry_health: site-wide 12h `GROUP BY type, event` (hpcperfstats04 2026-08-12)

On large hypertables, **`SELECT type, event, COUNT(*), BOOL_OR(...) FROM host_data WHERE time >= now() - interval '12 hours' … GROUP BY type, event`** plans at cost ~**5.79e6** (tens of millions of rows via time-index / seq scan) and hits **`canceling statement due to statement timeout`**. Admin Monitor `telemetry_health` now samples Valkey **`recent_host:*`** (cap 16 FQDNs) and runs **`WHERE host = ANY(%s::text[])`** batches of 8 so Timescale uses host+time indexes (EXPLAIN ~**1.88e6** for 8 hosts). Empty Valkey → soft-fail incomplete payload — **no** site-wide fallback. UI defaults to **actionable** findings only (core missing / core all-zero); informational idle IB/GPU/PMC zeros are collapsed. Use **Copy monitor handoff report** for monitor-focused Cursor paste (server `monitor_handoff_markdown`). listend may also SET Valkey **`monitor_identity:{fqdn}`** on `$` schema rotation (`$build` optional until RPM).

| Do | Don't |
|----|-------|
| Valkey `recent_host:*` → cap ≤16 → `host = ANY` + 12h `GROUP BY type, event` in batches of 8 | Site-wide 12h `GROUP BY type, event` for Admin Monitor telemetry health |
| Soft-fail when Valkey inventory is empty | Fall back to unscoped type/event aggregate |

**Anti-pattern — `time >= max(range_start)` as a “cheap” bound:** joining or filtering with **`max(range_start)` from `timescaledb_information.chunks`** still scans many chunks (cost ~**1.5e7** on hpcperfstats04). Prefer **`ORDER BY time DESC LIMIT 1`** in a short wall-clock window.

**Anti-pattern — bare `valkey-cli` without `-n N`:** Django cache `valkey_location` often ends in **`/1`**. Bare `valkey-cli` (or `valkey-cli` without `-n`) defaults to **DB0**, which can be empty while **DB1** has hundreds of `recent_host:*` keys. Always:

```bash
docker compose -p hpcperfstats -f docker-compose.yaml exec valkey sh -lc 'valkey-cli -n 1 DBSIZE; valkey-cli -n 1 --scan --pattern "recent_host:*" | wc -l; valkey-cli -n 1 --scan --pattern "recent_host:*" | head -5'
```

Resolve **`N`** from `valkey://…/N` in INI / Django settings when unsure.

**Anti-pattern — Valkey `job:v1` census after the in-process cutover:** durable ingest/append/discover/day_close queues live in `.sync_timedb_job_store.json` and process heap. Django `[CACHE]` Valkey remains for web/listend only (`recent_host:*`, plots). Compose Valkey **`volatile-lru`** still matters for those TTL cache keys. **Post-deploy only** — a pre-deploy empty snapshot is a false negative.

**Anti-pattern — `count_inflight_by_band(client, kind=…)` (hpcperfstats04 2026-08-29):** API is **`hot_infl, catch_infl = count_inflight_by_band(store)`** on the in-process job store — ingest-only, **no** `kind=` kwarg.

**Anti-pattern — importing `sync_timedb_job_store` on pre-in-process soak (hpcperfstats02 2026-09-03):** images **before** the in-process cutover have **no** `hpcperfstats.dbload.lib.sync_timedb_job_store` module. `from …sync_timedb_job_store import SyncTimedbJobStore` raises **`ModuleNotFoundError`** and aborts the whole census block. Use `conf_parser` getters + `importlib` / `Path.read_text` of installed `sync_timedb_archive_helpers.py` and `sync_timedb_queue_orchestrator.py` for source fingerprints; skip job-store queue depths when the module is absent.

**Anti-pattern — importing deleted `sync_timedb_archive_members_redis`:** member maps live on `SyncTimedbArchiveMembersStore`. Correct live census (in-process cutover **only** — skip when `sync_timedb_job_store` is missing):

```bash
docker compose exec pipeline su hpcperfstats -c 'python3 -c "
from hpcperfstats.dbload.lib import conf_parser as cfg
from hpcperfstats.dbload.lib.sync_timedb_job_store import SyncTimedbJobStore
arch = cfg.get_archive_dir_path()
store = SyncTimedbJobStore(arch)
print(\"ingest\", store.queued_count(\"ingest\"), \"append\", store.queued_count(\"append\"))
print(\"discover\", store.queued_count(\"discover\"), \"day_close\", store.queued_count(\"day_close\"))
"'
```

**Anti-pattern — empty host+telemetry GPU probe means “no GPU job”:** a correct `host`+telemetry+`LIMIT` probe can return **0 rows** while `metrics_data` still has GPU poison (hpcperfstats01 JID `3351747`, 2026-07-31 — `detail_gpu_count=16`, `avg_gpu_mem_bw_gbps≈7.09e10` with units `GB/s`, but zero `nvidia_gpu` samples in window). Treat empty raw rows as **retention/purge or missing samples**, not absence of the job’s GPU metrics; ground the diagnosis on `metrics_data`.

**Anti-pattern — no-artifact cohorts without metrics readiness:** listing jobs with empty `job_detail_artifact` ordered only by `-end_time` is dominated by **metrics-incomplete** rows (`metrics_distinct_time_count` None/0). Filter **`metrics_distinct_time_count__gte=N`** (site ops used **N=100**) to measure the **metrics-ready missing-detail** gap (857260-class).

**Anti-pattern — fragile nested `manage.py shell -c` pastes:** multi-line `python … manage.py shell -c "…"` with nested escaped quotes through podman-compose often **mangles trailing queries** on paste (hpcperfstats03, 2026-07-23). Prefer a **short script file** in the container, or **one** `su hpcperfstats -c 'python3 -c "…"'` with minimal nesting (see **Podman-compose sites** nested-quoting rows).

**Anti-pattern — `host_data` recent-window probe anchored on `now()` (hpcperfstats04 2026-11-05):** `… WHERE time > now() - interval '5 minutes'` returned **0 hosts / 0 rows** while Valkey listed 981 recent hosts. `host_data` was about **8 min** behind real time (`now()` 21:28:55, newest sample 21:20:59), so the window was empty. An empty result there means the window is too short for the ingest lag, not "no data". **Corrected:** first print the lag with `SELECT now(), (SELECT time FROM host_data WHERE time > now() - interval '7 days' ORDER BY time DESC LIMIT 1)` (99 ms on 04), then anchor windows on that newest sample.

**Anti-pattern — per-host `GROUP BY host, type, event` with hosts/bounds from a CTE (hpcperfstats04 2026-11-05):** a `psql` probe that picked 8 hosts with a fleet-wide `GROUP BY host` over 5 min and passed the window bounds and host array from `WITH t AS (…), h AS (…)` CTE columns hit **`canceling statement due to statement timeout` at 60 s**. The same 8-host 1 h aggregate with **literal** client-side parameters and hosts from Valkey finished in **< 0.05 s** (1 host 15 min: 214 pairs; 8 hosts 60 min: 649 host-pair rows). Do not pick hosts by scanning `host_data` fleet-wide, and do not feed bounds through CTE/JOIN columns; take hosts from Valkey `recent_host:*` and pass literal bounds. **Corrected (pipeline, Django client-side params):**

```bash
podman-compose -p hpcperfstats exec -u hpcperfstats pipeline python3 -c '
from hpcperfstats.dbload.lib.django_bootstrap import ensure_django
ensure_django()
import time, datetime
from django.db import connection
from hpcperfstats.site.lib.machine import host_data_latest as hl
f = sorted(set(hl.list_recent_host_fqdns_from_valkey()))
h = f[:: max(1, len(f) // 8)][:8]
print("fqdns", len(f), h)
c = connection.cursor()
c.execute("SET statement_timeout = 120000")
c.execute("SET max_parallel_workers_per_gather = 0")
c.execute("SELECT time FROM host_data"
          " WHERE time > now() - make_interval(days => 7)"
          " ORDER BY time DESC LIMIT 1")
t1 = c.fetchone()[0]
print("latest", t1)
q = ("SELECT count(*), count(DISTINCT (type, event))"
     " FROM (SELECT host, type, event FROM host_data"
     " WHERE host = ANY(%s) AND time >= %s AND time <= %s"
     " GROUP BY host, type, event) x")
td = datetime.timedelta
for hosts, mins in ((h[:1], 15), (h[:1], 60), (h, 15), (h, 60)):
    s = time.monotonic()
    try:
        c.execute(q, [hosts, t1 - td(minutes=mins), t1])
        dt = round(time.monotonic() - s, 1)
        print(len(hosts), mins, c.fetchone(), dt)
    except Exception as e:
        dt = round(time.monotonic() - s, 1)
        print(len(hosts), mins, "ERR", type(e).__name__, dt)
'
```

(Every line ≤ 68 chars: longer lines lost their middle on paste, see the long-line row under **Podman-compose sites**.)

`exec -u hpcperfstats … python3 -c '…'` with a single-quoted outer string keeps the inner double quotes intact (no nested `su`/`sh`). Keep the Python free of single quotes: use `make_interval(days => 7)` instead of `interval '7 days'`.

## Container introspection tools (pipeline / web image)

The **`hpcperfstats-base`** image ( **`pipeline`**, **`web`**, and siblings built from **`services-conf/pipeline_web.Dockerfile`**) ships these **read-only diagnostic** tools. Prefer them over asking the operator to install packages on the host.

| Tool | Package / install | Typical use |
|------|-------------------|-------------|
| **`py-spy`** | SHA-pinned cargo binary in **`python-build`** (0.4.2 + [PR #860](https://github.com/benfred/py-spy/pull/860) until official **>0.4.2** advertises **`libpython3.14t`**); copied with GIL **`/opt/python3.14`** | Sample Python stacks for `sync_timedb`, gunicorn, or pool workers without stopping the process (`py-spy top --pid …`, `py-spy dump --pid …`). Attach works on GIL **3.14** and pipeline **3.14t**. **Never** `--gil` on FT. Dump as **container root** on podman. Prefer **`/proc/<pid>/task/*/comm`** or **`ps -T -p <pid>`** for `setthreadtitle` names (15-char `comm`) |
| **`gdb`** | `apt` (`gdb`) | Attach to a stuck worker when stacks are insufficient (short, targeted sessions; paste backtrace only) |
| **`lsof`** | `apt` (`lsof`) | Open files / sockets for a PID (`lsof -p <pid>`) — archive dirs, log fds, stale locks |
| **`ps`**, **`top`**, **`pgrep`** | `apt` (`procps`) | Process tree, RSS/CPU, worker PIDs (`ps auxf`, `top -b -n1`) |
| **`strace`** | `apt` (`strace`) | Syscall trace for hang diagnosis — **short** captures only (`strace -p <pid> -f -tt -e trace=…` for 10–30 s, not unbounded) |
| **`nc`** | `apt` (`netcat-openbsd`) | TCP reachability (`nc -zv db 5432`, `nc -zv valkey 6379`) from inside the compose network |

**Rules:**

1. Run on **`pipeline`** (or **`web`**) via `docker compose exec … su hpcperfstats -c '…'` unless the target is another service’s port (then `nc` from `pipeline` or `web` is fine).
2. **Read-only** — do not ask operators to `kill -9`, modify processes, or leave `gdb`/`strace` attached indefinitely.
3. Combine with **INI-resolved paths** and **filtered logs** — e.g. `py-spy` on the `sync_timedb` supervisor PID after grep confirms a stall signature.
4. Label the block with **which signal** you need (stack sample, open files, port open, syscall on `open`/`read`).

**Anti-pattern — treat sole `[worker:populate-pool]` under supervisord as a dead orphan (hpcperfstats02 2026-09-13):** when populate threads called `setproctitle`, live main argv became `[worker:populate-pool]` (PPID=supervisord, large `nlwp`, GiB RSS) while census `ingest=` was thread-pool occupancy and logs still showed ingest/reconstruct coordinators. **Corrected:** after the title fix, expect process `[main]` and thread `populate-pool`. Pre-fix images: sole populate title + **large `nlwp`** is retitled main, not a kill target. Absence of `[worker:ingest-pool]` **processes** is expected (in-process ThreadPool). Do not `pgrep -f worker:ingest` inside a script that greps the same string.

**Anti-pattern — process-level `ps -eo` for `setthreadtitle` workers (hpcperfstats01 2026-09-04):** `ps -eo pid,nlwp,rss,etime,cmd` matching `[thread:listend-db-` counts **processes**, not threads. `setthreadtitle` / `set_daemon_thread_title` does **not** change process argv, so titled `listend-db-N` / `archive-N` / `idle-monitor` threads are invisible. Use **`/proc/<pid>/task/*/comm`** or **`ps -T -p <pid>`** (thread view; **no** `-e`). Product liveness must use **`Thread.is_alive()`**, not `ps` argv.

**Anti-pattern — `ps -eT -p PID` for a single-PID thread dump (hpcperfstats02 2026-09-13):** on this procps, **`-e` (all processes) wins over `-p`**, so `ps -eT -p 67` dumps the **entire container** (listend, update_metrics, zstd, …). Operators then misread foreign TIDs as sync_timedb ingest. **Corrected:** `ps -T -p <pid>` (no `-e`). Filter COMMAND for `sync_timedb.py` when needed.

**Anti-pattern — `REPLACE_WITH_*` / manual PID placeholders in live paste (hpcperfstats02 2026-09-13):** operators paste the literal token → `ps` “process ID list syntax error” / `/proc/REPLACE_…`. **Corrected:** resolve `SUP` inside the container from `ps` lines that contain `sync_timedb.py [main]` (no placeholders).

**Anti-pattern — `pgrep -f worker:ingest-…` inside a script that also greps that string (hpcperfstats02 2026-09-13):** `pgrep` matched the diagnostic `sh` cmdline → fake `SAMPLE_WORKER`, `SUP=0`, `ps` “process ID out of range”. **Corrected:** do **not** use `pgrep` for this census. Use `exec pipeline sh -c '…'` with **host single quotes** (no `su`, no `\$`), `grep '[s]ync_timedb'` / `grep '[w]orker:ingest-pool'`, and `SUP` from the `[main]` `ps` line.

**Anti-pattern — `su … "sh -lc '…\$…'"` for sync_timedb ps census (hpcperfstats02 2026-09-13):** nested `\$` through podman-compose is fragile. **Corrected:** `docker compose … exec pipeline sh -c '…'` (container root is fine for read-only `ps`).

**Anti-pattern — `python3 -c` ingest-supervisor census through podman-compose (hpcperfstats02 2026-09-13):** string-literal title matching often prints **nothing**. **Corrected:** shell `ps` + self-excluding `grep '[s]ync_timedb'` only.

**Anti-pattern — assume `py-spy` is on PATH (hpcperfstats02 2026-09-13):** `sh: py-spy: not found` on this pipeline image. **Corrected:** classify with `ps`/`wchan`/`pcpu` first; treat `py-spy` as optional only when `command -v py-spy` succeeds.

**Anti-pattern — per-thread CPU snapshot `join` with comm in both files (monitor node c122-018, 2026-11-05):** two `tid comm utime stime run_ns` snapshots joined on tid give `tid comm0 u0 s0 r0 comm1 u1 s1 r1`; the awk used `$6-$3` / `$7-$4` / `$8-$5` (comm minus utime, …), so every rate was negative, the "hot" list was the idlest threads, and gdb/perf/strace targeted idle tids. `perf report … 2>/dev/null` then printed nothing with no reason shown. Same class applies to any host root shell or container. **Corrected:** keep comm out of the joined files (it may also contain spaces), read utime/stime after the `) ` of `stat` (fields 12/13 there), add comm after the join, and keep perf stderr:

```bash
snap() { for t in /proc/$PID/task/*; do echo "$(basename $t) $(sed 's/^.*) //' $t/stat | cut -d' ' -f12,13) $(cut -d' ' -f1 $t/schedstat)"; done; }
snap > "$OUT/t0.txt"; sleep 60; snap > "$OUT/t1.txt"
join <(sort "$OUT/t0.txt") <(sort "$OUT/t1.txt") | awk '{printf "%s utime_s_h=%.1f stime_s_h=%.1f run_s_h=%.1f\n", $1, ($5-$2)*0.6, ($6-$3)*0.6, ($7-$4)*6e-8}' | while read tid rest; do echo "$tid $(cat /proc/$PID/task/$tid/comm) $rest"; done | sort -t= -k4 -nr
```

**Anti-pattern — `perf report --sort tid` (perf on c122-018 EL10, 2026-11-05):** `Unknown --sort key: 'tid'`. **Corrected:** `--sort pid,dso,sym` (perf's `pid` key is per thread).

**Anti-pattern — blaming a measurement tool for a CPU gap without an A/B (c122-018, 2026-11-05):** a ~15× gap between a harness leg and a live process was blamed on `perf stat -p` and written into this rule. The A/B/A paste (120 s clean / 120 s with the same 8-event `perf stat -p` / 120 s clean: 8.7 / 9.3 / 8.1 core-s/h) disproved it. **Corrected:** before attributing overhead to an attached tool, run clean / attached / clean windows of equal length on the same PID and compare schedstat sums:

```bash
run() { cat /proc/$PID/task/*/schedstat | awk '{s+=$1} END {printf "%.0f\n", s}'; }
r0=$(run); sleep 120; r1=$(run); awk -v a=$r0 -v b=$r1 'BEGIN {printf "core_s_h=%.2f\n", (b-a)/1e9*30}'
```

**Anti-pattern — `nvidia-smi --query-gpu=…,clocks.sm` and `cpuinfo_cur_freq` on Grace (c122-018, 2026-11-05):** `clocks.sm` → `ERROR: Option clocks.sm is not recognized` and the whole query prints nothing; `cpuinfo_cur_freq` read 6,282,000 kHz on a 3.33 GHz part (CPPC feedback glitch), while `scaling_cur_freq` matched DCGM field 1120 exactly. **Corrected:** `nvidia-smi --query-gpu=index,power.draw,utilization.gpu,clocks.current.sm --format=csv`; use `scaling_cur_freq` for Grace core clock.

**Anti-pattern — treat bake `Failed to copy Py_Version` Permission denied as missing 3.14t support (hpcperfstats01 2026-09-14):** podman/buildah **`RUN`** seccomp blocks `process_vm_readv`, so dump can find `Py_Version` then fail **`Failed to copy Py_Version symbol` / Permission denied**. That is **not** `Failed to find python version` and **not** proof the cargo pin is absent. **Corrected:** pin proof is **`sha256sum -c`** of the cargo tarball; bake dump skip **`PYSPY_BUILD_PTRACE_UNAVAILABLE`** is expected under buildah seccomp. Dump as **container root** after `up` (runtime ptrace). Never `2>/dev/null` under stacks.

**Anti-pattern — bake `grep -aF libpython3.14t` on stripped `/opt/python3.14/bin/py-spy` (hpcperfstats01 2026-09-14):** python-build prune `strip --strip-unneeded` runs before dump smoke. Exact `grep -aF` of that token on the stripped cargo binary can exit 1 with **no dump output** (STEP 27 silent fail). That is **not** missing PR #860. **Corrected:** do not fail-closed on binary `grep`; prove the pin with tarball **`sha256sum`**; prove attach after `up` as container root.

**Anti-pattern — block classify on `py-spy` against free-threaded 3.14t (hpcperfstats01/02 2026-09-14):** on **pre-fix** images (unpinned pip **0.4.2**), `py-spy dump` / `top` against `/opt/python3.14t/bin/python` fails **`Failed to find python version from target process`**. That is **not** undeployed code or a dead daemon. **After** the SHA-pinned **0.4.2 + PR #860** image, dump as **container root** should print Python frames on **3.14t**; do **not** pass **`--gil`**. Prefer **`/proc/<pid>/task/*/comm`** / **`ps -T -p <pid>`** for thread titles. **Corrected:** require `readlink /proc/<pid>/exe`; classify ACK-moving worker-futex with `ps`/`wchan` + **`futex_comm` tally** (below); never silence `py-spy` stderr (`2>/dev/null`) under a stacks label — keep the failure visible. Pre-fix images: continue classify without blocking on py-spy.

**Anti-pattern — process-level wchan alone for ACK-moving futex (hpcperfstats01/02 2026-09-14):** a single `wchan=futex_do_wait` count mixes ingest workers, jemalloc helpers, and discover. **Corrected:** after the Good census block, tally futex by truncated `comm` (exclude jemalloc when measuring the &lt;50% non-jemalloc gate):

```bash
docker compose -p hpcperfstats -f docker-compose.yaml exec pipeline sh -c '
SUP=$(ps -eo pid=,args= | grep "[s]ync_timedb.py \[main\]" | grep -v "\[worker:" | awk "{print \$1; exit}")
echo SUP=$SUP NLWP=$(ps -p "$SUP" -o nlwp=) CPU=$(ps -p "$SUP" -o pcpu=)
echo === wchan ===
ps -T -p "$SUP" -o wchan:32= | sort | uniq -c | sort -nr | head -10
echo === futex_comm_tally ===
ps -T -p "$SUP" -o wchan:32=,comm= | awk "\$1 ~ /futex/ {print \$2}" | sort | uniq -c | sort -nr
'
```

**Good — sync_timedb process/thread census (hpcperfstats02 2026-09-13):**

```bash
docker compose -p hpcperfstats -f docker-compose.yaml exec pipeline sh -c '
echo === sync_timedb processes ===
ps -eo pid,ppid,pcpu,rss,nlwp,stat,wchan:32,args | grep "[s]ync_timedb" || true
echo === SUP from main ===
SUP=$(ps -eo pid=,args= | grep "[s]ync_timedb.py \[main\]" | grep -v "\[worker:" | awk "{print \$1; exit}")
echo SUP=$SUP
if [ -n "$SUP" ] && [ "$SUP" -gt 1 ]; then
  echo === supervisor ===
  ps -p "$SUP" -o pid,ppid,nlwp,pcpu,rss,stat,wchan:32,args=
  readlink /proc/"$SUP"/exe || true
  echo === supervisor threads ===
  ps -T -p "$SUP" -o pid,spid,pcpu,stat,wchan:32,comm=
fi
echo === ingest-pool workers ===
ps -eo pid,ppid,pcpu,rss,stat,wchan:32,args | grep "[w]orker:ingest-pool" | sort -k3 -nr || true
echo === ingest-pool wchan tally ===
ps -eo wchan:32,args | grep "[w]orker:ingest-pool" | awk "{print \$1}" | sort | uniq -c | sort -nr || true
echo === populate-pool ===
ps -eo pid,ppid,pcpu,rss,stat,wchan:32,args | grep "[w]orker:populate-pool" || true
'
```

**Anti-pattern — treating Linux `comm` as a unique thread name (hpcperfstats01 2026-09-04):** Linux `comm` is **15 characters**. `listend.py [thread:listend-db-N]`, `listend.py [thread:archive-N]`, and `listend.py [thread:idle-monitor]` all print as **`listend.py [thr`**. A census of 66× that string is **not** one thread and is **not** proof that `listend-db-*` workers are dead or that they can be split from archive/idle-monitor. Prefer idle-monitor **`alive_db_threads=`** after deploy of the liveness suffix.

**Anti-pattern — blocking classify on `py-spy dump` CPython 3.14.7 version-detect (hpcperfstats01 2026-09-04):** on **pre-fix** images, `py-spy dump --pid <listend>` failed with **`Failed to find python version from target process`** even as **container root** because **0.4.2** never matched **`libpython3.14t`**. Do not treat that as a dead process. **After** the cargo-pin image, the same dump should print frames; if version-detect returns, treat it as a **pin/strip bake regression**, not as expected. Continue with idle-monitor counters, `/proc` task `comm`, and `pg_stat_activity` when dump fails. Never `py-spy dump 2>/dev/null`.

**Anti-pattern — unlabeled PATH `python3` as daemon ABI (hpcperfstats02 2026-09-13):** `exec … python3 -c` (including unlabeled `print(cfg.get_…())` and `sys._is_gil_enabled()`) is **GIL** `/usr/local/bin/python3`. Pipeline daemons are **`/opt/python3.14t/bin/python`**. **Corrected:** `readlink /proc/<sync_timedb pid>/exe`, then unlabeled `/opt/python3.14t/bin/python -c` for GIL. Do **not** treat PATH `python3` as the ingest interpreter (`python-image-interpreter-contract.mdc`).

**Anti-pattern — `ps -eT | grep -F reconstruct` for reconstruct-coordinator (hpcperfstats04 2026-09-09):** empty output is a **false negative**, not thread death. `set_daemon_thread_title` / `setthreadtitle` does **not** change argv; Linux `comm` is 15 characters so `sync_timedb.py [thread:reconstruct-coordinator]` truncates **before** `reconstruct`; `grep -F reconstruct` also matches the `su`/`sh`/`grep` wrapper. **Corrected:** treat `[sync_timedb:thread:reconstruct-coordinator]` log lines (`queue_orchestrator status` / `census` cadence) as liveness. If a thread `comm` census is required, read `/proc/<pid>/task/*/comm` for the orchestrator PID (same family as listend `setthreadtitle` anti-patterns).

**Anti-pattern — remaining_raw before `print(name)` over all daily tars (hpcperfstats04 2026-09-10):** calling `remaining_raw_paths_blocking_tar_drop` / `closed_raw_paths_on_disk` / `has_closed_raw_on_disk` for every daily tar **before** printing the tar name on a backlog site (~38 giant days) hung ~**60 min at 99% CPU** after queues printed. Plan 15-minute hang guidance is exceeded. **Ctrl-C the diagnostic `python3 -c` only** (PID under `su hpcperfstats -c python3 -c`; not `sync_timedb`). **Corrected:** print name/size/mtime/zst/phase/manifest counts first; call remaining_raw only for a shortlist of days. The same remaining-raw class includes `_only_waiting_on_ingest_blocks_completion` / `needs_ghost_delete_retry` after cheap fields — do not add those after a name-first census.

**Anti-pattern — grepping reconstruct `progress day=` with claim/vacate (hpcperfstats04 2026-09-11):** `tail -120` of reconstruct-coordinator / `queue_orchestrator progress day=` drowns `day_close vacate|stage_enter` (the vacate line carries the claim's `day=`, `identity=` and `held_s=`). **Corrected:** grep `queue_orchestrator day_close (vacate|stage_)` **without** `progress day=`.

**Anti-pattern — python `SyncTimedbJobStore` `inflight_count` as live heap (hpcperfstats04 2026-09-11):** persist omits inflight/leases; a new store always prints inflight **0**. Live truth is reconstruct `day_close=inflight/queued` plus claim identities.

**Anti-pattern — `from hpcperfstats.dbload.lib import sync_timedb_job_queue` (hpcperfstats04 2026-09-11):** there is **no** `sync_timedb_job_queue` module → **`ImportError`**. **Corrected:** `from hpcperfstats.dbload.lib import sync_timedb_job_store as jq` (same as the orchestrator). Do not reuse the failed import.

**Anti-pattern — empty `stage_` / `vacate` / `janitor: day_close` after leftover claims is a failed grep (hpcperfstats04 2026-09-11):** claims without `stage_enter` mean hang **before** first `_stage_enter` (job-entry remaining-raw / `has_closed_raw_on_disk`), not log-rotation of expected verify soak and not job-entry yield (yield vacates). Empty paste is a **valid** finding.

**Anti-pattern — leftover `stage_enter disk_remaining_raw` without vacate is expected verify soak (hpcperfstats04 2026-09-11):** after H22, leftover claims **do** emit `stage_enter disk_remaining_raw`. No following `vacate` / `wait_on_ingest` without `pre_seal_verify` is remaining-raw **complete_handoff** hang (`complete_handoff_to_ingest` after cheap `needs_wait` — H24), not GNU tvf/merge soak. H23 skipped the remaining-raw **kick** only. **Corrected:** grep `queue_orchestrator day_close (vacate|stage_)` without `progress day=`; pass is yield/`skip_yield`/`vacate` without occupying inflight on that remaining-raw walk. Do not raise `sync_day_close_max_inflight`. Do not call remaining_raw over all tars.

**Anti-pattern — `py-spy dump --tid` (hpcperfstats01/02/04 2026-09-14):** pinned image py-spy has **no `--tid`**. **Corrected:** full `py-spy dump --pid "$SUP"` then extract with `awk '$1=="Thread" && $2==tid'` — headers are **`Thread N (idle|active)`**, not `Thread N:`.

**Anti-pattern — top-5 `pcpu` SPIDs as sole RCA (hpcperfstats01/02/04 2026-09-14):** momentary top TIDs miss discover-bg mark JSON reload and under-count coexisting RCAs. **Corrected:** always pair top-SPID extract with a **frame-class tally** (`json.load`, `build_remaining_raw`/`iter_find`, `decompress`/`zstd`, `merge_proc`/`parse`, `CDLL`/`malloc_trim`) and host-side day_close stage greps.

**Anti-pattern — py-spy “discover frames” awk matches every `iter_find` (hpcperfstats01 2026-09-17):** filtering a full dump on `/discover|iter_find|claim_list/` also selects concurrent day_close remaining-raw stacks (`run_find_stats` → `build_day_scoped_closed_raw_by_gz`) and can hide the 0%-CPU `discover-bg` thread blocked in `pipe_read`. **Corrected:** identify `discover-bg` from `ps -T -p "$SUP"` / wchan first, retain the full dump, and extract only the thread block containing `_run_background_discover` or `_boot_stream_discover`; report day_close `iter_find` stacks separately as contention evidence.

**Anti-pattern — nested `docker compose logs` inside `exec pipeline` (hpcperfstats01/04 2026-09-14):** stage_counts always **0**. **Corrected:** run `docker compose … logs pipeline` on the **host**; use `exec` only for in-container `ps`/`py-spy`.

**Anti-pattern — treat `parse_elapsed_s≈elapsed_s` on giant files as a parse-algo bug (hpcperfstats02 2026-09-14):** multi‑MiB / 100k+ `stats_rows_parsed` files are expected CPU; small files with high parse wall-time under full fill are **contention**. Do **not** raise ingest pool size or rewrite streaming parse as a stall fix; reduce competing mark/find/gate work first. Distinct-day `daily_tar_restore … reason=missing_tar` is **expected** unseal, not same-day restore thrash.

**Anti-pattern — mid-cohort size-before-elapsed order (hpcperfstats02 2026-09-15):** a Python filter that requires the log substring `size_bytes=` to appear *before* `elapsed_s=` (or any fixed token order) yields **`mid_cohort_n 0`** even when mid files are present — outcome tokens are unordered. **Corrected:** named-field regex, e.g. `elapsed_s=(?P<elapsed>[0-9.]+)` and `size_bytes=(?P<size>[0-9]+)`, then filter on the groups. Exhaustive stage fields (`lock_s`…`parse_unaccounted_s`) appear when `sync_ingest_telemetry=yes`; do **not** ship another coarse three-bucket telem soak — use closed-book residual.

**Anti-pattern — Wave 3 three-bucket telem as closed-book (hpcperfstats02 2026-09-15):** `feed_s`+`collapse_s`+`build_df_s` ≪ `parse_elapsed_s` on combined ingest because ORM (`postgres_s`) nests inside the parse wall and several holds were missing. **Corrected:** exhaustive hold set + `parse_unaccounted_s = parse_elapsed_s - stages_sum_s - postgres_s`.

**Anti-pattern — `sys.argv` after `python3 -c` through podman-compose `exec` (hpcperfstats04 2026-09-10):** `.tar` and day tokens after the `-c` payload became **compose args**, not Python argv → **`IndexError: list index out of range`** on `sys.argv[1]`, then `bash: syntax error near unexpected token ';'`. **Corrected:** no argv; `os.listdir` + `chr()` suffix (or skip argv entirely). Chain fallible Python to logs as a **second host-side line** in the same `#### pipeline` fence, not a lone `;` after a broken exec.

**Example** — pipeline block after stall hypothesis:

```bash
docker compose -f docker-compose.yaml exec pipeline sh -c '
SUP=$(ps -eo pid=,args= | grep "[s]ync_timedb.py \[main\]" | grep -v "\[worker:" | awk "{print \$1; exit}")
echo "sync_timedb pid=$SUP"
ps -o pid,ppid,rss,etime,cmd -p "$SUP"
py-spy dump --pid "$SUP" 2>&1 | tee /tmp/pyspy-sup.dump >/dev/null
echo === frame_class_tally ===
grep -c "json.load\|JSONDecoder" /tmp/pyspy-sup.dump || true
grep -c "iter_find_printf_records_streaming\|build_remaining_raw_for_daily_tar" /tmp/pyspy-sup.dump || true
grep -c "decompress_compressed_to_tar\|_run_zstd" /tmp/pyspy-sup.dump || true
grep -c "merge_proc_row_dicts\|parse_stats_file_streaming" /tmp/pyspy-sup.dump || true
grep -c "CDLL\|malloc_trim\|release_spawn_pool_worker_memory" /tmp/pyspy-sup.dump || true
'
```

Host-side (same paste session — **not** inside `exec`):

```bash
docker compose -p hpcperfstats -f docker-compose.yaml logs pipeline 2>&1 | grep -E 'queue_orchestrator day_close (vacate|stage_)' | tail -60
```

**Example** — compose DNS / port check from pipeline:

```bash
docker compose exec pipeline su hpcperfstats -c 'nc -zv db 5432 && nc -zv valkey 6379'
```

## Examples

**Bad** — host assumes compose DNS; three separate pastes for one service:

```bash
python3 -m pytest hpcperfstats/site/lib/machine/tests/<TEST_FILE>.py -q
cd HPCPerfStats && python hpcperfstats/site/manage.py shell -c "…"
psql -h db -U hpcperfstats -c "SELECT 1"
```

**Good** — one paste per service:

```bash
docker compose exec web bash -lc '
python -m pytest hpcperfstats/site/lib/machine/tests/<TEST_FILE>.py -q &&
python hpcperfstats/site/manage.py shell -c "from hpcperfstats.site.lib.machine.models import job_data; print(job_data.objects.count())"
'

docker compose exec db psql -h localhost -U hpcperfstats -c "SELECT COUNT(*) FROM job_data;"
```

**Good** — filtered logs + in-container check (after INI paths known):

```bash
docker compose -p hpcperfstats logs pipeline 2>&1 | \
  grep -E 'startup drain blocked|ingest file path=' | tail -20 && \
docker compose exec pipeline su hpcperfstats -c 'ls -la "${archive_dir:-/hpcperfstats/archive}" 2>/dev/null | tail -5'
```

(Resolve `archive_dir` from INI first — see **Resolve paths from INI first** above.)

## Podman-compose sites (anti-patterns)

Some production hosts use **podman-compose** with project name `-p hpcperfstats`. Command shapes differ from Docker Compose v2 plugins.

| Anti-pattern | Why it fails | Corrected pattern |
|--------------|--------------|-------------------|
| `docker compose ps pipeline` | podman-compose treats `pipeline` as an unrecognized positional argument | `docker compose -p hpcperfstats ps \| grep pipeline` (or full `ps` table) |
| `docker compose ps -q pipeline` then `podman inspect $(…)` | Same unrecognized `pipeline` positional (hpcperfstats02 2026-09-24 OOM forensics); empty ID / failed inspect | `podman inspect hpcperfstats_pipeline_1 --format '{{.State.OOMKilled}} {{.State.StartedAt}} {{.State.Status}}'` (or resolve name via `podman ps --filter name=pipeline`) |
| Multi-line `su hpcperfstats -c 'tail … \| grep …'` with no matches | Non-zero exit when grep finds nothing; fragile quoting through podman-compose | `docker compose exec pipeline su hpcperfstats -c "sh -lc 'tail -200 /path/to/sync_timedb.log \| grep -E \"pattern1\|pattern2\" \|\| true'"` |
| `docker compose exec pipeline su hpcperfstats -c 'python3 …'` as **root** | **`su: Authentication failure`** on hpcperfstats01 (2026-10-05) | `docker compose -p hpcperfstats -f docker-compose.yaml exec -u hpcperfstats pipeline python3 -c "…"` |
| Host `$MAIN_PID` passed to `py-spy` inside `exec` | PID namespaces differ; host PID is invalid in container | Resolve the ingest-pool parent **inside** the container (selector in the Good block below), `ps -p "$SUP" -o pid,ppid,nlwp,args=`, then `py-spy dump --pid "$SUP"` in the **same** `su … sh -lc` (no `--nonblocking` on older py-spy) |
| `exec pipeline su hpcperfstats … py-spy dump` of `listend.py [main]` | **Permission Denied** / elevated-permissions hint on podman (hpcperfstats01 2026-09-01) — non-root cannot ptrace | Dump as **container root** (no `su`): resolve PID inside `exec pipeline` then `py-spy dump`; never pass `--pid` as a compose `exec` flag (podman-compose eats it) |
| `py-spy dump` of listend / CPython **3.14.7** / **3.14t** | **Pre-fix** images: **`Failed to find python version from target process`** even as container root (hpcperfstats01 2026-09-04) because pip **0.4.2** cannot see **`libpython3.14t`**. **`--gil`** on FT is unsupported | **After** the SHA-pinned **0.4.2 + PR #860** image: dump as **container root** (no `su`); never **`--gil`** on 3.14t; never `2>/dev/null` under stacks. Pre-fix images: do not block classify; use idle-monitor + `/proc/<pid>/task/*/comm` + `pg_stat_activity`. `ps -eo` still cannot see `setthreadtitle` workers |
| Unlabeled `python3 -c` GIL / `sys._is_gil_enabled()` as daemon ABI | PATH `python3` is GIL `/usr/local/bin/python3` (hpcperfstats02 2026-09-13) | `readlink /proc/<sync_timedb pid>/exe`; unlabeled `/opt/python3.14t/bin/python -c` for GIL. Never treat PATH `python3` as ingest interpreter |
| `ps -eo … [thread:listend-db-` as worker census | Thread titles are not process argv; Linux `comm` truncates all `listend.py [thread:…]` to **`listend.py [thr`** | `ps -T -p <pid>` (no `-e`) or `/proc/<pid>/task/*/comm`; product liveness is `Thread.is_alive()` / idle-monitor `alive_db_threads=` |
| `ps -eT -p PID` for one process's threads | procps **`-e` wins over `-p`** → dumps the **whole container** (hpcperfstats02 2026-09-13) | `ps -T -p <pid>` only; do not treat listend/update_metrics/zstd rows as that PID's ingest tids |
| Nested `awk "/sync_timedb.py/"` through podman-compose | **`awk: line 1: runaway string constant "/sync_time …`** (hpcperfstats02 2026-09-13) — nested quotes break the outer shell | Prefer `ps -T -p <pid>` / `grep -F` / Python `subprocess` census; never nest `awk "/…/"` inside podman-compose `exec` quoting |
| `awk '… END{for (k in c) …}'` wchan tally through podman-compose | dash **`sh: … Syntax error: "(" unexpected`** on `END{for (k in c)}` (hpcperfstats04 2026-09-13 frozen-ACK) — awk for-in through podman-compose/`sh -c` is unsafe | Prefer `ps -T -p PID -o wchan:32= \| grep -v "^$" \| sort \| uniq -c \| sort -nr`; never reuse awk for-in tallies in operator paste blocks |
| `pgrep -f sync_timedb \| head -1` for MainThread / py-spy | Matches an **ingest/archive pool worker** first on multi-process sites | Never use lowest `sync_timedb` PID; use the ingest-pool-parent selector below |
| `pgrep -f 'sync_timedb.py .[m]ain.' \| head -1` as the py-spy target | **hpcperfstats03 2026-08-19:** lowest `[main]` was leftover **multiprocessing.Manager PID 458** (`Thread-1 (accepter)`, PPID 1, nlwp=2). Live ingest supervisors were **208452** (janitor + `day-close_*`) and **1579581** (ingest-only). py-spy of 458 is idle MainThread + accepter only | Select `sync_timedb.py [main]` whose **children** include `grep -F '[worker:ingest-pool]'`. Skip PPID=1 leftovers with only an accepter thread. **Do not py-spy Manager leftovers.** Python thread **names** are executor `archive-janitor_0` / `day-close_N` (not argv `[thread:archive-janitor]`). **`supervisorctl`** uses **`unix:///tmp/supervisor.sock`** — do not use it as a liveness probe; use `podman-compose -p hpcperfstats` + process titles. Compose `Archive janitor tick done` count **0** can mean the tick is **in progress** in discover `isfile`, not a dead janitor |
| `pgrep -f` matching its own `su … -c` / `sh -lc` wrapper | Wrapper is often root-owned non-Python → `py-spy` **Permission Denied** | Use a **bracket class** in the pattern (`.[m]ain.`, `worker:ingest-[p]ool`) so the `pgrep` command line does not match itself; always `ps -p "$SUP" -o args=` before `py-spy` |
| Stale log token `ingest file completed` | Current outcome line is `ingest file path=… outcome=… elapsed_s=… size_bytes=… parse_elapsed_s=… stats_rows=… proc_rows=…` | Grep `ingest file path=` (optional `stats_rows_parsed=`) |
| `podman-compose exec … --pid "$SUP"` as a separate exec | **podman-compose eats `--pid`** — flag never reaches `py-spy` (`ParseIntError` / `InvalidDigit`) | Single `su hpcperfstats -c "sh -lc 'SUP=\$(pgrep …); py-spy dump --pid \"\$SUP\"'"` in one exec |
| Nested `python3 -c \"…\"` inside `sh -lc` through podman-compose `exec` | Escaped quotes stripped → `c.read(/path/ini)` **SyntaxError** | Read INI with a single-quoted outer `su -c 'python3 -c "…"'` block, or `grep`/`awk` keys directly |
| `print(\"label\", cfg.get_…())` labels inside `python3 -c` through podman-compose | Escaped `\"` stripped → **`NameError: name 'archive_dir' is not defined`** (hpcperfstats03 2026-08-27 ingest-db-lock-timeout discovery) | Prefer **unlabeled** sequential `print(cfg.get_…())` (one value per line), or bare `print("label", …)` with **single-quoted** outer `su -c '…'` and **unescaped** inner double quotes — never `print(\"label\", …)` through podman-compose |
| Any Python **string literal** inside `python3 -c` through podman-compose (`if "listend.py" in cmd`, `'update_metrics'`, f-strings, `.endswith(".tar")`, `queued_count("ingest")`) | Quotes stripped → **`SyntaxError`** / `if listend.py in cmd` (hpcperfstats02 2026-09-07 too-many-clients; **hpcperfstats02 2026-09-08** H20c census `.endswith(".tar")` / `queued_count("ingest")`) | Keep `python3 -c` to **unlabeled** `print(cfg.get_…())` only (no string literals). Do **not** pass `.tar` / day tokens as `sys.argv` after `python3 -c` (hpcperfstats04 2026-09-10: tokens became compose args → `IndexError` on `sys.argv[1]`). Use `os.listdir` + `chr()` suffix, or skip argv. Use `JOB_KIND_*` constants. Run `ps` / `hostname -i` as **separate** `exec` commands. Chain fallible Python to logs as a **second host-side line** in the same fence, not `&&` and not a lone `;` after a broken exec |
| `getattr(m, \"PEAK_…\")` / `hasattr(m, \"can_admit…\")` size-aware fingerprint | Quotes stripped → **`NameError: name 'PEAK_CGROUP_PER_RAW_FILE_BYTE' is not defined`** (hpcperfstats02 2026-09-25 OOM classify) | Direct attrs only: `print(m.PEAK_CGROUP_PER_RAW_FILE_BYTE)`; `print(m.compute_ingest_inflight_raw_bytes_budget)`; `print(m.can_admit_ingest_raw_bytes)`. Prefer census **`budget_mib=`** / **`ingest_mem_blocked=`** as live-gate proof when Python fingerprint fails |
| `for f in memory.current …; do printf \"%s: \" \"$f\"; cat /sys/fs/cgroup/\$f` | Escaped `printf`/`$f` through podman-compose → paths like `"":""memory.current"` and **n/a** (hpcperfstats02 2026-09-25) | Unescaped: `for f in memory.current memory.max memory.high memory.peak; do echo $f; cat /sys/fs/cgroup/$f; done` (or plain `cat` lines). Neither rebuild script writes **`memory.high`**, so expect **`memory.high`** = **`max`**. Trust **`memory.events` `oom_kill`** when current/max/peak print fails |
| `podman exec hpcperfstats_pipeline_1 …` hangs or fails **`container creation timeout: internal libpod error`**; product logs a subprocess probe as "rejected" (e.g. `GNU stat --printf is required … (rejected /usr/bin/stat)`) | Not pids, fds or disk (hpcperfstats04 2026-11-02: `pids.current` 876/2048, disk 27% util). The pipeline scope's **`memory.high`** (⅔ of `memory.max`, written by the old `rebuild_pipeline.sh`) was below `memory.current`, so every new process in the cgroup sat in kernel reclaim (a test shell moved into the cgroup spent 60 s **sys** time starting `stat`; outside it took 5 ms). Exec still hangs, so diagnose from the **host** | Host-only, read-only: `CPID=$(podman inspect hpcperfstats_pipeline_1 --format '{{.State.Pid}}'); SCOPE=$(dirname /sys/fs/cgroup$(awk -F: '$1=="0"{print $3}' /proc/$CPID/cgroup)); cat $SCOPE/memory.high $SCOPE/memory.current; grep -E '^(high\|max) ' $SCOPE/memory.events`. A `high` count that keeps rising and current > high confirms it. Clear with `echo max > $SCOPE/memory.high` (operator write). Host has no `strace`, `bc` or `/usr/bin/time`: time with bash `time ( … )` |
| remaining_raw / closed_raw / has_closed_raw for every daily tar **before** `print(name)` | **~60 min at 99% CPU** after queues printed on ~38 giant days (hpcperfstats04 2026-09-10). Ctrl-C the diagnostic `python3 -c` only — not `sync_timedb` | Print name/size/mtime/zst/phase/manifest counts first; remaining_raw only for a shortlist |
| `sys.argv` after `python3 -c` through podman-compose `exec` (`.tar` / day tokens) | Tokens became compose args → **`IndexError`** on `sys.argv[1]`, then `bash: syntax error near unexpected token ';'` (hpcperfstats04 2026-09-10) | No argv; `os.listdir` + `chr()` suffix; logs as a second host-side line in the same `#### pipeline` fence |
| Nested multi-layer quoting for census (`sh -lc` + `python3 -c` + f-strings / mixed `'`/`"`) | podman-compose: **`unexpected EOF while looking for matching '"'`** (hpcperfstats03 2026-07-22 janitor stall census) | Prefer **one** `su hpcperfstats -c 'python3 -c "…"'` with a **single** Python string; avoid nested `sh -lc` around that python one-liner; or split INI path resolve then a second simple find block |
| Nested `sh -lc` wrapping a deploy fingerprint `python3 -c` (die-zombies / Branch R) | Same EOF quoting failure on hpcperfstats01 2026-07-25 | **Split into two `podman exec` blocks:** (1) `su hpcperfstats -c 'python3 -c "…"'` for `inspect.getsource` fingerprint — **no** outer `sh -lc`; (2) separate `su hpcperfstats -c 'sh -lc "…ps…"'` for PID/PPID zombie census |
| Treat an RC-JT `reap_zombie_children_of_self` source fingerprint as proof **idle hygiene is scheduled** | Fingerprint True only proves symbols exist on disk — overnight dual-site 2026-07-26 had RC-JT True + multi-hour `STAT=Z` with **hygiene log count 0** (Branch Z-H2 starvation) | Always pair fingerprint with **full-buffer hygiene signature counts** (`Zombie child reap` / `unreaped zombie children` / `idle_day_close_poll` / `archive_finalize_*`); count **0** + hour-scale zombies ⇒ starved/silent hygiene, not “undeployed only” |
| `… \| grep -E '…' \| tail -N && next_cmd` for hygiene / exit forensics | When grep finds **0** matches, `grep` exits 1 → **`&&` short-circuits** and hides the next census/count; operators paste a truncated failure instead of `count 0` | Use **`grep -cE '…' \|\| true`** (or `;`) for counts; run census/`ps` in a **separate** block — never chain “grep\|tail && census” when empty is a valid finding |
| Tail-only hygiene greps (`tail -200 LOG \| grep …`) for overnight silence | Hygiene may be absent for hours; a short tail cannot prove count 0 over the incident window | Full `docker compose logs pipeline 2>&1 \| grep -cE '…'` (no `--tail` before grep); optional `\| tail` **after** grep for samples only |
| `docker compose exec pipeline python3 - <<'PY'` (heredoc through exec) | podman-compose passes stdin to **interactive Python REPL** (`>>>`) — script echoed line-by-line, hangs at `...`; **not** a pipeline hang | **Forbidden.** Use `su hpcperfstats -c 'python3 -c "…"'` one-liner (single-quoted outer shell) for pipeline introspection |
| `docker compose logs pipeline --tail=N` (any N) | **Empty or stale grep** on long-running pipeline — stall lines are often **outside** the tail window (podman-compose retains full stdout buffer) | `docker compose logs pipeline 2>&1` **without `--tail`**, then `grep -E '…'`; optional `\| tail -40` **after** grep |
| `docker compose … exec valkey` with a missing compose file or wrong cwd | Compose cannot load **`docker-compose.yaml`** (or volume binds fail) | From the checkout: ensure operator compose exists (`cp docker-compose.yaml.example docker-compose.yaml`), then `podman-compose -p hpcperfstats exec valkey …` (test overlay is workflow-only) |
| Empty/null top-level volume stubs in **`docker-compose.yaml`** (`hpcperfstatsdata:` with no body) merged with settings dicts | **podman-compose** `rec_merge`: **`ValueError: can't merge value of [hpcperfstatsdata] of type NoneType and dict`** on `up`/`down` (hpcperfstats04 2026-08-29) | Define named volumes **only** in **`docker-compose.yaml`** (dicts with `driver` / `driver_opts`). Base compose mounts by name; do **not** reintroduce bare volume stubs in base. **`valkey_runtime`** is the exception: a named volume in **base** compose (Unix socket dir), not a settings bind |
| `depends_on` **`condition:`** for **valkey** (`service_healthy` or `service_started`) on web/pipeline | **podman-compose** creates `hpcperfstats_valkey_1` then waits forever; the cache server never starts; `logs valkey` is empty (2026-09-06). `service_started` still hangs | Do **not** list Valkey under web/pipeline `depends_on`. Keep the Valkey healthcheck for `ps`. Startup wait remaps hostname `valkey` to the Unix socket in `valkeywait.py`. If already stuck: interrupt `up`, then `podman start hpcperfstats_valkey_1` |
| `git checkout -- service-conf/valkey_entrypoint.sh` (or no whitelist) | Path is **`services-conf/`**. Root **`*.sh`** ignored the script, so Git never shipped it; Podman created a **directory** at the bind path and the cache server exited 0 in <1ms (hpcperfstats04 2026-09-06) | Keep **`!services-conf/valkey_entrypoint.sh`** in `.gitignore`. On a host that already has the directory: `rmdir` it, write the script file, `podman rm -f hpcperfstats_valkey_1`, then `up -d valkey` |
| `redis-server` as the **valkey** container command | Runs as **root**: the image `docker-entrypoint.sh` drops privileges only when the command is `valkey-server` (the `redis-*` names are symlinks it does not match) | Always `valkey-server …` in compose `command:` |
| Async DAY_CLOSE manifest: `entries[:15]` | **`entries` is a dict** keyed by tar path, not a list → **KeyError** | `sorted(data.get('entries', {}).items())[:15]` or filter by on-disk `.tar` days |
| `find … \| wc -l` under nested `sh -lc` / podman quoting | **False zero** — pipeline/quoting can drop find stdout; `wc -l` reports 0 while find never ran | Prefer **`find … -printf '.' \| wc -c`** (one byte per match) inside `bash -lc` |
| `/usr/bin/time find …` inside pipeline image | **`/usr/bin/time: No such file or directory`** — find never runs; printed counts are fake | Use bash builtin: `TIMEFORMAT='elapsed_sec=%R'; { time find …; } 2>&1` |
| Treat `find: …fnctl.lock: No such file or directory` as fatal | Concurrent ingest unlinks lock sidecars mid-walk; find exit 1 with usable stdout is expected | Count/parse stdout records; treat fnctl.lock ENOENT stderr as non-fatal noise |
| Treat `ls *.fnctl.lock` / sidecar presence as held flock | Sidecar may be an uncontended orphan (read-lock leave-behind); `fuser` is often **absent** in the pipeline image (`which fuser` → None) | Authoritative probe: in-container `try_file_write_lock` on the daily `.tar` (or `lsof` on the sidecar fd). `OK_uncontended` + unlock removing the sidecar ⇒ orphan, not `write_lock_contended` |
| `try_file_write_lock(path, timeout_seconds=0)` or `.release()` / treat as plain lock object | **`TypeError: unexpected keyword argument 'timeout_seconds'`** — `try_file_write_lock` is a **`@contextmanager`** with **no kwargs**; contended → **`TimeoutError`** inside `with` | `with try_file_write_lock(tar): pass` (or print OK); `except TimeoutError: …`. Blocking waits use `file_write_lock(path, timeout_seconds=…)` instead |
| `docker compose … up -d web` after a crash-loop | **podman-compose** may fail with **name already in use** / exit **125** when `hpcperfstats_web_1` still exists | Prefer `podman start hpcperfstats_web_1` (or `podman rm -f hpcperfstats_web_1` then `up -d web`). SPA shell missing after Vite→Next upgrade is auto-healed by `django_startup` / `spa_static_root_heal` once `web` actually starts with a Next package image |
| `docker compose rm -sf pipeline web` (rebuild_pipeline podman path) | **podman-compose:** `invalid choice: 'rm'` / exit **2** — no Compose ``rm`` subcommand (hpcperfstats rebuild 2026-08-21) | Use **`podman rm -f hpcperfstats_pipeline_1 hpcperfstats_web_1`** (or IDs from `compose ps -q`); scripts use **`compose_podman_rm_service_containers`** in `scripts/lib/compose_frontend_helpers.sh` |
| Nested `podman-compose -p hpcperfstats …` **inside** an already-running `podman-compose -p hpcperfstats exec …` shell | Pipeline/web images do not carry the host runtime CLI, so the nested command fails with **command not found** / exit **127** (hpcperfstats04 2026-08-04). Host compose cannot be re-entered from inside the container | Keep **one** host-side `podman-compose -p hpcperfstats exec` per paste. Chain only **in-container** commands (`python3`, `ls`, `grep`). For host logs use **host** `podman-compose -p hpcperfstats logs …` (not nested inside `exec`) |
| Long **web** `python3 -c` census (f-strings, nested quotes, 20+ statements) | podman-compose **truncates** the `-c` payload (hpcperfstats04 2026-08-11, cut at `int("samples"…)`) | Short **pipeline** `su hpcperfstats -c 'python3 -c "…"'` one-liner, or a tiny script file in the container |
| Mix listend `hardlink` + update_metrics tokens then `tail -80` | Hardlink flood drowns `Date Range` / `candidate_jids` (hpcperfstats04 2026-08-11) | Metrics-only `grep -E 'Date Range\|candidate_jids\|window_rollover\|empty_pass'` on the full log buffer, `tail` **after** grep |
| `exec rabbitmq sh -lc 'rabbitmqctl …'` | Login `PATH` omits RabbitMQ sbin → **`rabbitmqctl: not found`** (hpcperfstats04 2026-08-11) | `exec rabbitmq rabbitmqctl list_queues name messages consumers` (no wrapping shell) |
| `rabbitmqctl list_alarms` (+ `&&` chain) | **Not found** exit **64** on RabbitMQ **4.3.4**; short-circuits later probes (hpcperfstats01 2026-08-25) | Read **`Alarms`** from `rabbitmqctl status`; chain follow-ups with `;` |
| `exec pipeline supervisorctl stop listend` (or `status` / `start` against **`unix:///var/run/supervisor.sock`**) | **`unix:///var/run/supervisor.sock no such file`** (hpcperfstats01 2026-09-17 RabbitMQ OOM stabilize). Socket is **`unix:///tmp/supervisor.sock`**. Program is **`hpcperfstats-rabbitmq-listener`**, not `listend` | Do **not** use supervisorctl as a liveness probe. Census with `ps -eo … \| grep listend`. Graceful stop is `supervisorctl -c /home/hpcperfstats/services-conf/supervisord.conf shutdown`. Prefer `list_queues` **consumers** column first |
| Host mega-block chaining `su -c 'python3 -c … && sh -lc … && python …'` then host `docker compose logs` in one nested paste | Host shell stops at a `>` continuation prompt (nested quotes / unfinished `'`/`"`); census, fingerprint, and logs never run (hpcperfstats04 2026-08-12 update_metrics zombie discovery) | **Four separate host-side blocks:** (1) config getters `su -c 'python3 -c "…"'`; (2) in-container PPID/`ps` census `su -c 'sh -lc "…"'`; (3) source fingerprint `su -c 'python3 -c "…"'` (**no** outer `sh -lc`); (4) **host** `docker compose logs pipeline 2>&1 \| grep -cE '…' \|\| true`. Never nest host logs inside `exec`, and never wrap fingerprint Python in `sh -lc` |
| Escaped-grep mega-block (`grep -E \"a\|b(c)\"` inside double-quoted host `bash -lc` / nested `\"`) | **`syntax error near '('`** or empty paste (hpcperfstats03 2026-08-21 skip-only append thrash census) | Tee full pipeline logs once (`… logs pipeline 2>&1 \| tee /tmp/pipeline-full.log`), then **separate** host lines: `grep -cE 'pattern' /tmp/pipeline-full.log \|\| true` and `grep -E '…' … \| tail -80` — **no** nested escaped-quote mega-block |
| Nested `sh -lc` + `awk "/[s]ync_timedb.py \\[main\\]/"` + `for … done` census | **`syntax error near unexpected token \`done'`** through podman-compose (hpcperfstats03 2026-08-26 post-boot silence) — bracket/`done` quoting breaks the outer shell | **One** `su hpcperfstats -c 'python3 -c "…"'` that runs `ps` via `subprocess`, selects ingest/populate-pool parents, and calls `py-spy dump` (same shape as the Good ingest-pool-parent block). No nested `sh -lc` / `awk` / `for done` |
| `grep -o "day_skip.: *{.kind.: *…"` (or any grep that assumes JSON field **insertion** order) on sync_timedb sidecars | **Empty histogram** (hpcperfstats01 2026-10-25 members census): `save_persistence_document` defaults to `compact=True` → `json.dump(…, separators=(",", ":"), sort_keys=True)`, so keys are **alphabetical with no spaces** (`"day_skip":{"detail":…,"kind":…}`; dead-letter entries `attempt, identity, kind, reason, recorded_at`) | Match the whole object, e.g. `grep -ho "day_skip.:{[^}]*}" "$A"/.sync_timedb_archive_members/*.json \| cut -c1-240 \| sort \| uniq -c`, or anchor on **alphabetical** neighbours (`identity.:.[^,]*,.kind.:.ingest.,.reason.:.X`). Never assume code insertion order for sidecar JSON |
| Bucketing queue dead-letter **ingest** identities with `grep -o "/[0-9]\{9,\}[\|]"` (assuming `path\|size\|mtime`) | **Empty** ingest-by-day buckets on hpcperfstats01/02 (2026-10-25) while append buckets worked: `ingest_identity()` returns the **bare normalized path** (`sync_timedb_job_store.py`), the same as append | Anchor on the alphabetical neighbour instead: `grep -o "/[0-9]\{9,\}.,.kind.:.ingest.,.reason.:.[A-Za-z_]*" "$DL" \| sed "s/^.\([0-9]*\).*reason.:.\(.*\)$/\1 \2/" \| while read e r; do echo "$(date -d @$e +%F) $r"; done \| sort \| uniq -c` |
| Very long **single-line** `sh -c '…'` census (1300+ chars) copied from chat or a plan into a terminal | The copy path **hard-wrapped** the line mid-token: `date` became `da` / `te` → **`sh: 1: da: not found`** (hpcperfstats02 + hpcperfstats04 2026-10-25 dead-letter `recorded_at` section) | Put each `echo == section` statement on **its own physical line inside the single-quoted `sh -c` script** (newlines are legal inside `'…'`), keeping every line short (< ~200 chars). Never rely on one giant line surviving copy/paste. **Multi-line `python3 -c '…'` too (hpcperfstats04 2026-11-05):** every line longer than ~80 chars lost its **middle** on paste (`make_interval(days => 2) ORDER BY time` → `make_inme DESC`; `round(time.monotonic() - s0, 1))` cut off) → `SyntaxError` at the first damaged line. Keep **every** line of a pasted script **≤ 68 chars**: split SQL into adjacent string literals in parentheses, alias long imports (`import … as hl`), name intermediates instead of nesting calls |
| Host-side `grep daily_archive_dir /home/hpcperfstats/hpcperfstats.ini` | The INI exists **only inside the container** (`HPCPERFSTATS_INI`) → `No such file`, empty `DAILY`, every later path empty (hpcperfstats01 2026-11-01 append-throughput) | `podman exec hpcperfstats_pipeline_1 python3 -c "import hpcperfstats.dbload.lib.conf_parser as c; print(c.get_daily_archive_dir_path())"` (unlabeled print), captured into a host var |
| Container→host path via `podman inspect` mounts with `s=$1 substr(p,length($2)+1)` | Mount destination is **`/hpcperfstats/`** (trailing slash) → host path glued as **`…/_dataarchive`** (hpcperfstats01 2026-11-01); `df`/`ls`/`findmnt` then hit a nonexistent path | Strip trailing slashes from **both** source and destination and match on `d` or `d"/"` prefix (see **Good — container path to host path** below) |
| `iostat -xm` / `cat /proc/pressure/io` for device busy on the host | `iostat` (sysstat) not installed and PSI disabled on the EL9 kernel → **no output** (hpcperfstats01 2026-11-01) | Two `/proc/diskstats` samples 10 s apart; per-device read/write MB/s and `io_ticks` util% (see **Good — device busy from `/proc/diskstats`** below) |
| Operator classify / day-resolve paste with `SAMPLE_PATH` / `REPLACE_WITH_PATH` / `REPLACE_WITH` literals | Commands fail or classify nonsense; empty-ingest root-cause hunt stalls (hpcperfstats03 2026-08-26 ingest-empty-append-flood) | Resolve a **real** path first (`LLEN`/`LRANGE` append LIST, or `find` under INI `archive_dir`); bake that absolute path into the `python3 -c` classify / day-resolve one-liner — never leave placeholders |

**Good** — ingest-pool parent for py-spy (not `pgrep … [main] | head -1`):

```bash
docker compose -p hpcperfstats -f docker-compose.yaml exec pipeline \
  su hpcperfstats -c 'python3 -c "
import subprocess
out = subprocess.check_output([\"ps\", \"-eo\", \"pid,ppid,args\"], text=True)
rows = []
kids = {}
for line in out.splitlines()[1:]:
  parts = line.split(None, 2)
  if len(parts) < 3:
    continue
  pid, ppid, args = parts[0], parts[1], parts[2]
  kids.setdefault(ppid, []).append(args)
  if \"sync_timedb.py [main]\" in args and \"[worker:\" not in args:
    rows.append((pid, ppid, args))
for pid, ppid, args in rows:
  titles = kids.get(pid, [])
  if any(\"[worker:ingest-pool]\" in t for t in titles):
    print(\"INGEST_SUP\", pid, \"ppid\", ppid)
"'
```

Then dump **each** printed `INGEST_SUP` (a site may have two ingest trees; one may lack janitor/day-close). Confirm `ps` args before `py-spy`.

**Good** — container path to host path (INI via `conf_parser` inside the container; trailing-slash-safe mount map):

```bash
DAILY_C=$(podman exec hpcperfstats_pipeline_1 python3 -c "import hpcperfstats.dbload.lib.conf_parser as c; print(c.get_daily_archive_dir_path())" 2>/dev/null | tail -n1)
MAP=$(podman inspect hpcperfstats_pipeline_1 --format '{{range .Mounts}}{{.Source}}|{{.Destination}}{{println}}{{end}}')
to_host() { echo "$MAP" | awk -F'|' -v p="$1" '{s=$1; d=$2; sub(/\/+$/,"",s); sub(/\/+$/,"",d)} d!="" && (p==d || index(p,d"/")==1) && length(d)>m {m=length(d); r=s substr(p,length(d)+1)} END{print r}'; }
DAILY_H=$(to_host "$DAILY_C"); echo "DAILY_C=$DAILY_C DAILY_H=$DAILY_H"; ls -ld "$DAILY_H"
```

**Good** — device busy from `/proc/diskstats` (no `iostat` / PSI needed):

```bash
sort -k3,3 /proc/diskstats | awk '{print $3, $6, $10, $13}' > /tmp/hps_ds1; sleep 10; sort -k3,3 /proc/diskstats | awk '{print $3, $6, $10, $13}' > /tmp/hps_ds2
join /tmp/hps_ds1 /tmp/hps_ds2 | awk '{rd=($5-$2)*512/1e7; wr=($6-$3)*512/1e7; u=($7-$4)/100; if (rd+wr>0) printf "%-14s read_MBps=%.1f write_MBps=%.1f util_pct=%.0f\n", $1, rd, wr, u}'
```

**Good** — podman service check + filtered log tail (paths from INI first):

```bash
docker compose -p hpcperfstats -f docker-compose.yaml ps | grep pipeline

docker compose -p hpcperfstats -f docker-compose.yaml exec pipeline \
  su hpcperfstats -c "sh -lc 'LOG=\${HPCPERFSTATS_SYNC_TIMEDB_LOG:-/home/hpcperfstats/log/sync_timedb.log}; tail -200 \"\$LOG\" | grep -E \"populate_prewarm|chunk prewarm|ingest may begin|populate stalled\" || true'"
```

**Anti-pattern — host `cd` before Compose:**

```bash
cd HPCPerfStats

docker compose exec pipeline …
```

Operators already know their compose checkout; leading `cd` adds noise and breaks copy/paste when cwd differs.

## Postgres checkpointer / high iowait (host + db)

When **`postgres: checkpointer`** tops **`iotop -o`** or host **`top`** shows sustained high **iowait**, gather **both** filesystem layout and PG15 checkpoint stats before changing compose GUCs.

**Anti-pattern — assuming PGDATA shares the archive data mount:** production often binds **`postgres_data`** under **`/data/hpcperfstats_db/pg15`** while pipeline **`archive_dir`** / **`daily_archive_dir`** live under **`/data/hpcperfstats_data/site_data`**. A full **data** NVMe does not imply a full **PG** volume — run **`df`** on both.

#### host — PG vs archive mount use% (paste output)

```bash
df -h /data/hpcperfstats_db/pg15 /data/hpcperfstats_data 2>/dev/null || df -h
```

#### db — checkpoint census (PG15; paste output)

PG17+ has **`pg_stat_checkpointer`**: on PG18 `db` (the default) replace the `pg_stat_bgwriter` query below with `SELECT num_timed, num_requested, buffers_written FROM pg_stat_checkpointer` plus `SELECT maxwritten_clean FROM pg_stat_bgwriter`. On a **PG15** site (`include:` lists `docker-compose.pg15-primary.yaml`) use **`pg_stat_bgwriter`** + **`pg_stat_wal`** as written:

```bash
podman-compose -p hpcperfstats -f docker-compose.yaml exec db psql -h localhost -U hpcperfstats -d hpcperfstats -c "SHOW wal_compression;" -c "SHOW max_wal_size;" -c "SHOW min_wal_size;" -c "SHOW bgwriter_lru_maxpages;" -c "SHOW bgwriter_lru_multiplier;" -c "SHOW checkpoint_timeout;" -c "SHOW maintenance_io_concurrency;" -c "SELECT checkpoints_timed, checkpoints_req, maxwritten_clean, buffers_checkpoint FROM pg_stat_bgwriter;" -c "SELECT wal_buffers_full FROM pg_stat_wal;"
```

On a PG15 site's copy target **`db_pg18`** (profile **`pg18-migrate`**), repeat the PG18 form with `--profile pg18-migrate exec db_pg18`; expect **`wal_compression`** = **`lz4`**.

**WAL directory size (PG15):**

```bash
podman-compose -p hpcperfstats -f docker-compose.yaml exec db psql -h localhost -U hpcperfstats -d hpcperfstats -c "SELECT pg_size_pretty(sum(size)) FROM pg_ls_waldir();"
```

Do **not** use **`pg_ls_waldir()`** column alias forms that PG15 rejects; aggregate with **`sum(size)`** only.

## Narrow exceptions (host is OK)

- **Podman availability/storage** — `podman_runtime_require` per
  **`podman-runtime.mdc`**.
- **Starting or stopping the stack** — `podman-compose -p hpcperfstats up`,
  `down`, or `logs` without `exec` (see **`README.md`**).
- **Committed workflow scripts** — point operators at `tests/run_*_workflow.sh` instead of re-deriving long `compose_test` invocations when a script already encodes the overlay (`docker-compose-non-unit-testing.mdc`).

## Plans and blocked work

- In **`.cursor/plans/*.plan.md`** (live plans), record operator commands under **`## Operator discovery`** → **`### Pending commands`** with service-labeled blocks and **expected output** to return. On results, append **`### Completed findings`** (asked vs found), **remove** the spent command block, and update **Problem and facts** if needed (`plan-live-disk-sync.mdc`).
- **Pending `bash` fences must be fully executable as pasted.** Forbidden inside fences: `#` comments, “Operator: …”, placeholders that require the operator to invent steps, or prose that is not a shell command. Intent / paste-back expectations live only in the `#### service — …` label and prose **outside** the fence.
- In committed **`docs/plans/`** design baselines, use the same **Operator discovery** shape when the baseline documents operator steps.
- **Proactively request read-only pastes** during planning when logs, RSS, cgroup stats, file sizes, or DB/Valkey facts would improve root-cause analysis or fix design — **no redeploy required** (`deploy-ini-with-code-no-phase-zero.mdc`).
- Also use commands when **blocked** mid-implementation or for **post-deploy verification** after a release redeploy.
- **Do not** use command blocks to ask for production **INI edits or container restart** before code ships — that is a redeploy, not data gathering.
- When facts are missing and would change the plan, **do not guess** — ask for the paste (`plan-creation-contract.mdc` → *Grounding*).
- When a command **fails**, update this file in the **same task** per **`operator-command-lessons-learned.mdc`** — do not repeat broken patterns in new plans.

**Anti-pattern — host `python3` analyzer on hpcperfstats04 (2026-10-14):** host `/usr/lib64/python3.9` cannot import `datetime.UTC` from `scripts/measure_pipeline_ingest_rate.py`. Copy the existing host capture and the script into the pipeline container, then run image Python. Do not recapture the log. Do not point `--log-file` at a host `/tmp` path from inside `exec`.

```bash
podman cp /tmp/pipeline-ingest-health.log hpcperfstats_pipeline_1:/tmp/pipeline-ingest-health.log
podman cp /data/hpcperfstats_site/source/scripts/measure_pipeline_ingest_rate.py hpcperfstats_pipeline_1:/tmp/measure_pipeline_ingest_rate.py
podman-compose -p hpcperfstats exec -u hpcperfstats pipeline python3 /tmp/measure_pipeline_ingest_rate.py --log-file /tmp/pipeline-ingest-health.log --since-minutes 480
```

**Anti-pattern — `measure_pipeline_ingest_rate.py` positional log path (hpcperfstats02 2026-09-17):** `scripts/measure_pipeline_ingest_rate.py /tmp/….log` fails with `unrecognized arguments`. **Corrected:** pass `--log-file PATH`, or `--fetch-compose`, or stdin — never a bare positional path.

```bash
podman-compose -p hpcperfstats -f docker-compose.yaml exec pipeline \
  su hpcperfstats -c 'python3 scripts/measure_pipeline_ingest_rate.py --log-file /tmp/pipeline-rates.log'
```

**Anti-pattern — analyzer source using unparenthesized multiple exceptions (hpcperfstats04 2026-10-10):** `except TypeError, ValueError:` is accepted only by Python 3.14+ and raises `SyntaxError: except expressions without parentheses are only supported in Python 3.14 and greater` on older production Python. Use `except (TypeError, ValueError):`. Until corrected code is deployed, copy a sed-fixed script and the existing host capture into the pipeline container, then run it with container Python; do not recapture the log.

**Anti-pattern — grep `Throughput telemetry:` or `active_workers=` on a 04 pipeline capture (hpcperfstats04 2026-10-09):** those strings are parsed by `scripts/measure_pipeline_ingest_rate.py` and appear in its tests, but current product code does not emit them. A count of 0 is not an idle pool. **Corrected:** median `ingest_hot=` and `ingest_catchup=` on `queue_orchestrator status` lines (`inflight/queued`). `local_inflight=` is logged only on `ingest fill under-capacity` and `ingest fill empty`.

**Anti-pattern — host `/tmp` capture as `--log-file` inside `exec pipeline` (hpcperfstats04 2026-10-08):** a host file such as `/tmp/measure-overnight-*.txt` or a host `podman-compose logs` redirect is not visible at the same path in the container. `wc` or `--log-file` inside `exec pipeline` then reports `No such file`, and `--fetch-compose` inside exec has no podman binary. **Corrected:** keep the census on the host (`podman-compose -p hpcperfstats -f docker-compose.yaml logs pipeline`) or pass that stream on stdin to the host venv analyzer. A `/tmp` path inside exec is only a file the container itself wrote.

**Anti-pattern — write telem on but no write-phase tokens on `ingest file` lines (04 overnight plan 2026-09-25):** INI `sync_ingest_telemetry=yes` (or a pre-fix image that claimed telem-on) with outcome lines missing `orm_materialize_s=` / `db_execute_s=` / `copy_s=` means the image predates log-plumbing (phases lived in meta only) — **not** “forgot a second env”. **Corrected:** redeploy CODE that promotes `INGEST_WRITE_LOG_KEYS` onto the outcome log; confirm with a fresh ingested line. Do not treat flat files/s as proof the write path is unchanged. Do not document dual PARSE/WRITE env as the production enable path (`no-production-env-for-ini-config.mdc`).

**Anti-pattern — obsolete `tail -N` with several files (monitor canary c122-018 / c642-041 / i618-141, 2026-11-13):** `tail -3 /tmp/p1-prep.log /tmp/p1-rpmbuild.log` prints only `tail: option used in invalid context -- 3` on GNU coreutils 9 (EL9 / EL10): the `-N` shorthand is accepted only for a single file. The failed `prepare_rpmbuild_horizon.sh` log on c122-018 was therefore never shown and the step needed a second round trip. **Corrected:** always spell the count as `-n N` in pasted blocks.

```bash
tail -n 20 /tmp/p1-prep.log /tmp/p1-rpmbuild.log
```

**Anti-pattern — monitor debug-shm header read as line 1, or rates from `full` (monitor canary c122-018 / c642-041 / i618-141, 2026-11-13):** every monitor sample payload starts with a newline (`stats_buffer.c` writes `"\n%f %s %s\n"`), so line 1 of `/dev/shm/hpcperfstatsd-debug/fast` / `full` is **blank**. Reading the timestamp with `FNR==1` / `head -n 1` gave an empty string: rates hit `awk: division by zero`, and an unbounded "wait for a new timestamp" loop compared two empty strings and hung for 2 h with the GEMM load still running. Separately, `full` is rewritten only every `sample_freq_slow` and `fast` only on the other ticks: README default 600 s / 30 s, but the canary nodes run `sample_freq_slow 60`, so each file refreshes every 60 s there. Read the installed `/etc/hpcperfstats/hpcperfstats.conf` (`sample_freq`, `sample_freq_slow`, `enable_slow_tier`) before assuming a cadence. **Corrected:** take the header from the **first non-blank line**, read `fast`, index only schema keys without `,R=S`, **bound every wait** and say when it timed out, and guard Δt = 0; stop any background load before Ctrl-C leaves it running:

```bash
SHM=/dev/shm/hpcperfstatsd-debug
fast_ts() { awk 'NF { print $1; exit }' "$SHM/fast"; }
wait_new() {
  t=$(fast_ts); i=0
  while [ "$(fast_ts)" = "$t" ] && [ $i -lt 120 ]; do
    sleep 1; i=$((i+1))
  done
  [ $i -lt 120 ] || echo "fast unchanged for 120 s (ts $t)"
}
snap() {
  awk -v want="$1" '
    FNR==NR { if ($1=="!host_cpu_hw") { n=0
                for (i=2;i<=NF;i++) { if ($i ~ /,R=S/) continue
                  n++; split($i,a,","); if (a[1]==want) k=n } }
              next }
    !h && NF { print "TS", $1; h=1; next }
    $1=="host_cpu_hw" && $3=="@fast" && k { print $2, $(3+k) }
  ' "$SHM/schema" "$SHM/fast"
}
wait_new; snap instr_retired
```

**Anti-pattern — multi-line `python3 -c '…'` in a pasted block (monitor correctness campaign c122-018 / c561-009 / c571-002, 2026-11-19):** the operator's terminal pasted every line of the block with 2 leading spaces. Inside the single-quoted program, line 2 (`d = json.load(…)`) then started with spaces and Python stopped with **`IndentationError: unexpected indent`**, so the JSON summary never printed on all three nodes. The shell lines were unaffected, and the stub test had missed it because it ran the block from a file with no indent. **Corrected:** open the program with `if 1:` and indent every following line by 4 spaces. Any uniform paste indent then keeps the block valid. Test a block by also running it with `sed 's/^/  /'` applied:

```bash
test -n "$J" && python3 -c 'if 1:
    import json, sys
    d = json.load(open(sys.argv[1]))
    print(d["overall"], d["counts"])' "$J"
```

**Superseded (c561-009 2026-11-22):** the `if 1:` form failed again with **`IndentationError: unexpected indent`** on a paste that changed the relative indentation of its lines (a nested `for` body), while the same block printed fine on another node. Uniform indent is not guaranteed. **Corrected:** write the program as `;`-separated statements on the first line and put every continuation line inside an open bracket, where Python ignores indentation. No `if`, no `for` block, no line that starts a statement. Test it as written, with `sed 's/^/  /'`, with leading spaces stripped, and with uneven indentation:

```bash
test -n "$J" && python3 -c 'import json, sys; d = json.load(
    open(sys.argv[1])); print(d["overall"], d["counts"],
    d["capability_slug"]); print("\n".join("%-8s %-16s %s %s" % (
    c["status"], c["name"], "-" if c["ratio"] is None
    else "%.3f" % c["ratio"], (c["reason"] or "")[:80])
    for c in d["checks"]))' "$J"
```

## Overlap

- **`podman-runtime.mdc`** — rootless runtime, `/data` storage, project
  isolation, and conservative cleanup.
- **`docker-compose-non-unit-testing.mdc`** — agents run `tests/run_*_workflow.sh`; operators doing the same follow those scripts or the one-block `compose_test` pattern inside them.
- **`readme-installation-sync.mdc`** — long-lived operator docs in `README.md` / `docs/how-to/develop/run-tests.md` use the same `docker compose exec` shape.
- **`workspace-layout-and-python-env.mdc`** — host `.venv` is for agent-side unit work, not operator production diagnostics.
- **`plan-live-disk-sync.mdc`** — operator discovery findings table; retire pending blocks when results arrive; disk-only plan authority.
- **`deploy-ini-with-code-no-phase-zero.mdc`** — read-only operator data gathering anytime; INI change + restart only with code redeploy.
- **`operator-command-lessons-learned.mdc`** — when operator commands fail, write the fix back into this file in the same task.
- **`hpcperfstats-ini-format.mdc`** — INI keys for path resolution before `exec`/`grep` on data dirs.
- **Cursor hooks (`hpc_hook_lib.operator_discovery_issues`)** — **`preToolUse` `check-live-plan-operator-discovery.py` denies** Write/StrReplace to `.cursor/plans/*.plan.md` when Pending commands violate content anti-patterns (multi same-service `####`, host `cd`, `--tail`/`--since` before grep, unfiltered logs, heredoc through exec, hardcoded `/hpcperfstats/` without `conf_parser`, raw ConfigParser for `archive_dir`). When Operator discovery is **`in progress`** or Pending has bash blocks, the same hook also **denies** unless this turn has a **full-file** Read (no `limit`/`offset`) of **this file** and **`operator-command-lessons-learned.mdc`** — partial Read does not count. stop-gate still validates plan disk content when CreatePlan ran. Reading this rule alone is not sufficient; the plan disk file must pass those checks (`cursor-hooks/README.md`).
