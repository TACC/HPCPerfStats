# Pipeline Python one-liners

Reference for the `operator-commands` skill: `conf_parser` getters, sync_timedb sidecar paths, Django bootstrap, source-only fingerprints, invented symbols, job store, gz migrate. Read this file in full while a plan's `## Operator discovery` is `in progress`. Blocks keep their original command text: before pasting one, re-wrap any line over 68 characters and switch a `docker compose` form to `podman-compose -p hpcperfstats` (the rule `compose-operator-terminal-commands.md` is authoritative).

## Anti-pattern - sync_timedb checkpoint path

Anti-pattern - sync_timedb checkpoint path: Do not assume checkpoint lives at `{data_dir}/.sync_timedb_state.json`. The supervisor checkpoint is `os.path.join(conf_parser.get_archive_dir_path(), '.sync_timedb_state.json')` (same `archive_dir` as sealed archive root from INI). Resolve `archive_dir` from INI first, then grep/stat that path.

## Anti-pattern - raw ConfigParser for `archive_dir`

Anti-pattern - raw ConfigParser for `archive_dir`:

```python
c = ConfigParser(); c.read("/home/hpcperfstats/hpcperfstats.ini")
arch = c["PIPELINE"].get("archive_dir", c["DEFAULT"].get("archive_dir"))  # often None
```

## Anti-pattern - inventing `calendar_date_from_stats_path`

Anti-pattern - inventing `calendar_date_from_stats_path`: that symbol does not exist. Public helpers are `calendar_date_from_daily_tar_path` (daily `.tar` basename) and `daily_tar_path_for_stats_path` (raw -> daily tar). For a raw stats epoch path day hint, use:

```python
from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    daily_tar_path_for_stats_path,
    calendar_date_from_daily_tar_path,
)
tgz = cfg.get_daily_archive_dir_path()
tar = daily_tar_path_for_stats_path(p, tgz) if os.path.isfile(p) else None
day = calendar_date_from_daily_tar_path(tar) if tar else None
```

## Anti-pattern - inventing unparsable-raw `manifest.json`

Anti-pattern - inventing unparsable-raw `manifest.json`: do not probe `os.path.join(archive_dir, ".sync_timedb_unparsable_raw", "manifest.json")`. Quarantine files live under `.sync_timedb_unparsable_raw/`; the JSON sidecar is `{archive_dir}/.sync_timedb_unparsable_raw.json` via `manifest_path_for_archive(archive_dir)` (`sync_timedb_archive_helpers`). Wrong path prints `manifest_exists False` even when quarantine moves are happening (hpcperfstats03, 2026-07-17).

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

## Anti-pattern - Valkey archive-member census after the in-process cutover

Anti-pattern - Valkey archive-member census after the in-process cutover: `sync_timedb` no longer stores member maps or job queues in Valkey. Census durable maps on disk:

| Concern | Sidecar |
| --- | --- |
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

## Anti-pattern - Django/ORM imports without bootstrap (hpcperfstats03 / web hpcperfstats04 2026-08-06; live-distinct fingerprint web ...

Anti-pattern - Django/ORM imports without bootstrap (hpcperfstats03 / web hpcperfstats04 2026-08-06; live-distinct fingerprint web hpcperfstats04 2026-10-21): importing `sync_timedb_ingest_readiness`, `host_data`, `sync_timedb_day_raw_removal` (pulls readiness -> models), `job_data` / `proc_data` / other `machine.models`, `job_plot_artifacts` (imports `jid_table` -> models), or related ORM helpers from bare `python3 -c` inside pipeline or web raises `ImproperlyConfigured` (`Requested setting INSTALLED_APPS…`). The former Python gz migrate script hit the same failure before it called `ensure_django()`; gz days now go through the day_close `migrate_legacy_gz` stage or the offline `scripts/migrate_daily_archive_gz_to_zst.sh`, which imports no Django. Call `ensure_django()` first. Prefer `from hpcperfstats.dbload.lib.django_bootstrap import ensure_django` over hand-rolling `DJANGO_SETTINGS_MODULE` + `django.setup()`. For deploy fingerprints of constants in `job_plot_artifacts` / `metrics_host_data_sql`, prefer source-only package-root `Path.read_text` (no module import) - see corrected block below.

## Corrected - web source-only live-distinct / probe fingerprint (hpcperfstats04 2026-10-21)

Corrected - web source-only live-distinct / probe fingerprint (hpcperfstats04 2026-10-21):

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

## Anti-pattern - migrate gz-only unlinks gzip after empty mkstemp dest (hpcperfstats02 2026-09-10)

Anti-pattern - migrate gz-only unlinks gzip after empty mkstemp dest (hpcperfstats02 2026-09-10): a temp-tar migrate created an empty `mkstemp` dest, the decompress treated the existing file as success and skipped zstd, and the gzip was removed before any seal. No code writes a temp tar for a gz day now:

- Online (pipeline running): the day_close `migrate_legacy_gz` stage converts a gz-only day (streamed gzip -> zst, whole-stream sha256 equal to the gzip stream's), drops the gz of a gz + zst day when every chosen gz member is in the zst by name, size and sha256, and union-merges the day otherwise. The gz is removed only by `unlink_legacy_gz_verified`, after pass 2 (re-read of the placed zst) and a gz and zst identity recheck. Watch it with the `stage_exit ... stage=migrate_legacy_gz` lines and the census `legacy_gz_days=` / `legacy_gz_kept=` / `legacy_gz_merged=` tokens (`docs/reference/sync-timedb-stall-signatures.md`).

- Offline (pipeline stopped, bulk runs): `scripts/migrate_daily_archive_gz_to_zst.sh`, dry run unless `--apply`; `--allow-running` is for the dry run only and `--apply --allow-running` exits 2. It streams gzip -> zst into `<day>.tar.zst.offline.tmp`, requires the recompressed stream's sha256 to equal the gzip stream's, places the `.tar.zst` with a no-clobber `ln`, and removes a gz only inside `rm_gz_verified` (re-read of the placed zst, every chosen gz member by name, size and sha256, gz size, mtime and inode recheck); days with an open `.tar` are left alone.

Ranch is not a complete backup of every gz day, so "restore from Ranch" is not a fallback that makes a gz unlink safe: treat every `.tar.gz` as the last copy of its members. When a day is already missing and Ranch holds it, restore it from Ranch (`sharrell@ranch:`) into INI `get_daily_archive_dir_path()` with `--ignore-existing`. Never unlink the only production `.tar.gz` / `.tar.zst` / open `.tar` until a verified replacement exists (`workspace-guardrails.md`, `sync-timedb-lock-and-archive-contract.md` A-D).

## Anti-pattern - migrate gz-only drop nested-locks gzip (hpcperfstats02 2026-09-10)

Anti-pattern - migrate gz-only drop nested-locks gzip (hpcperfstats02 2026-09-10): a canary migrate of `2025-03-20` sealed `.tar.zst`, then hit `Timed out waiting 180.0s for read lock: …/YYYY-MM-DD.tar.gz.fnctl.lock` on the gz its own write lock already held and kept the gzip (`gzip_members=0` while locked). The stage and the gate pass `already_locked=True` for that gz. Do not `rm` a gzip by hand. Do not chain `canary && full` in one podman-compose `-c` (canary exit 1 skips the full run).

## Anti-pattern - `DayRawRemovalCoordinator(...)` missing required kwargs (hpcperfstats02 2026-09-04)

Anti-pattern - `DayRawRemovalCoordinator(...)` missing required kwargs (hpcperfstats02 2026-09-04): constructing with only `archive_data_dir=` / `tgz_archive_dir=` raises `TypeError: missing … host_name_ext … get_quarantine_skip_paths`. Always pass `host_name_ext` (from `cfg.get_host_name_ext() or ""`) and `get_quarantine_skip_paths` (e.g. `lambda: set()` for read-only census), plus `ensure_django()` before import:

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

## Corrected - web ORM sample (`proc_data` / `job_data`, hpcperfstats04 2026-08-06)

Corrected - web ORM sample (`proc_data` / `job_data`, hpcperfstats04 2026-08-06):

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

## Anti-pattern - Branch C / day_raw_removal fingerprint via `inspect.getsource` import (hpcperfstats03 2026-07-31)

Anti-pattern - Branch C / day_raw_removal fingerprint via `inspect.getsource` import (hpcperfstats03 2026-07-31): `from hpcperfstats.dbload.lib import sync_timedb_day_raw_removal` without `ensure_django()` aborts the whole forensics block after manifests already printed. For source-only deploy fingerprints, read the `.py` file text (no module import):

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

## Corrected - day raw removal manifest (05-22 example)

Corrected - day raw removal manifest (05-22 example):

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

## Lessons learned (hpcperfstats03, 2026-06)

Lessons learned (hpcperfstats03, 2026-06): `phase=done` + `verified_not_deleted=0` + janitor `closed_raw_on_disk` ⇒ likely ghost delete (`deleted=True` in manifest, files still on disk) and/or unmanifested closed raw - not "1578 verified-not-deleted". Prefer printing `deleted_count` / `verified_count` manifest fields alongside the per-entry scan.

## Anti-pattern - reading app files from the checkout tree instead of the installed package

The image runs `pip install --no-deps .` so `web` / `pipeline` import `hpcperfstats` from site-packages. `/home/hpcperfstats/hpcperfstats/` under the container cwd is often a stale `COPY . .` snapshot. `showmigrations` can list a migration that `ls hpcperfstats/site/lib/machine/migrations/` never shows (hpcperfstats04, 2026-07-31 - ephemeral `0031` written by startup `makemigrations` into site-packages).

| Do | Don't |
| --- | --- |
| Resolve `importlib.import_module(…).__path__[0]` / `__file__` then `ls` / `cat` | `ls hpcperfstats/site/lib/machine/migrations/` relative to container cwd |
| Source fingerprints via installed package path | Assume checkout tree matches running code |

```bash
docker compose -p hpcperfstats -f docker-compose.yaml exec web bash -lc 'python3 -c "
import importlib
m = importlib.import_module(\"hpcperfstats.site.lib.machine.migrations\")
print(m.__path__[0])
" && ls -la "$(python3 -c "import importlib; print(importlib.import_module(\"hpcperfstats.site.lib.machine.migrations\").__path__[0])")"/003*.py'
```

## Anti-pattern - inventing `conf_parser.get_metrics_pool`

`hpcperfstats.dbload.lib.conf_parser` has no `get_metrics_pool()`. Operator `cfg.get_metrics_pool()` raises `AttributeError` (hpcperfstats04 2026-08-06). Use `get_metrics_pool_processes()`; despite the compatibility key name, it now returns the in-process thread count. Do not chain `python3 -c … && docker compose logs …` when the Python can fail - empty exit short-circuits and drops the log paste.

| Do | Don't |
| --- | --- |
| `print(cfg.get_metrics_pool_processes())` | `cfg.get_metrics_pool()` |
| Separate host-side `logs … \| grep` block or `;` before logs | `python … && logs …` after a fallible one-liner |

```bash
docker compose -p hpcperfstats -f docker-compose.yaml exec pipeline su hpcperfstats -c 'python3 -c "
from hpcperfstats.dbload.lib import conf_parser as cfg
print(\"metrics_pool_threads\", cfg.get_metrics_pool_processes())
"'
```

## Anti-pattern - assuming `get_sync_ingest_telemetry` on every image

Pre-`ingest-telemetry-single-ini` images have no `conf_parser.get_sync_ingest_telemetry` (hpcperfstats04 2026-09-26 - `AttributeError`). Do not `&&`-chain pipeline logs after that getter. Fingerprint with `getattr(cfg, "get_sync_ingest_telemetry", None)` (or call only after redeploy that ships the getter). Production enable remains INI `sync_ingest_telemetry=yes` on the same CODE redeploy (`no-production-env-for-ini-config.md`) - not env.

| Do | Don't |
| --- | --- |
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

## Anti-pattern - inventing `conf_parser.get_listend_pool_processes`

`conf_parser` has no `get_listend_pool_processes()`. Operator pastes that call it raise `AttributeError` (hpcperfstats04 2026-09-24 rate-match classify). The real getter is `get_listend_db_ingest_pool_processes()` (listend live DB ingest thread pool). Ingest width for `sync_timedb` remains `get_sync_ingest_pool_processes()`.

| Do | Don't |
| --- | --- |
| `print(cfg.get_listend_db_ingest_pool_processes())` | `cfg.get_listend_pool_processes()` |
| `print(cfg.get_sync_ingest_pool_processes())` for sync width | Invent a shortened `get_listend_pool_*` name |

```bash
docker compose -p hpcperfstats -f docker-compose.yaml exec pipeline su hpcperfstats -c 'python3 -c "
from hpcperfstats.dbload.lib import conf_parser as cfg
print(cfg.get_listend_db_ingest_pool_processes())
print(cfg.get_sync_ingest_pool_processes())
"'
```

## Anti-pattern - `_jobs_queryset(day_lo, day_hi)` (hpcperfstats04 2026-08-11)

`_jobs_queryset(date, min_time, rerun)` takes three required positionals. The second arg is runtime seconds (typically 300), not an end datetime. Calling `_jobs_queryset(day_lo, day_hi)` raises `TypeError: missing a required argument: 'rerun'`. Run listing census on pipeline as `_jobs_queryset(day, 300, False)`.

| Do | Don't |
| --- | --- |
| `_jobs_queryset(day_lo, 300, False)` | `_jobs_queryset(day_lo, day_hi)` |

## Anti-pattern - `count_inflight_by_band(client, kind=…)` (hpcperfstats04 2026-08-29)

Anti-pattern - `count_inflight_by_band(client, kind=…)` (hpcperfstats04 2026-08-29): API is `hot_infl, catch_infl = count_inflight_by_band(store)` on the in-process job store - ingest-only, no `kind=` kwarg.

## Anti-pattern - importing `sync_timedb_job_store` on pre-in-process soak (hpcperfstats02 2026-09-03)

Anti-pattern - importing `sync_timedb_job_store` on pre-in-process soak (hpcperfstats02 2026-09-03): images before the in-process cutover have no `hpcperfstats.dbload.lib.sync_timedb_job_store` module. `from …sync_timedb_job_store import SyncTimedbJobStore` raises `ModuleNotFoundError` and aborts the whole census block. Use `conf_parser` getters + `importlib` / `Path.read_text` of installed `sync_timedb_archive_helpers.py` and `sync_timedb_queue_orchestrator.py` for source fingerprints; skip job-store queue depths when the module is absent.

## Anti-pattern - importing deleted `sync_timedb_archive_members_redis`

Anti-pattern - importing deleted `sync_timedb_archive_members_redis`: member maps live on `SyncTimedbArchiveMembersStore`. Correct live census (in-process cutover only - skip when `sync_timedb_job_store` is missing):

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

## Anti-pattern - remaining_raw before `print(name)` over all daily tars (hpcperfstats04 2026-09-10)

Anti-pattern - remaining_raw before `print(name)` over all daily tars (hpcperfstats04 2026-09-10): calling `remaining_raw_paths_blocking_tar_drop` / `closed_raw_paths_on_disk` / `has_closed_raw_on_disk` for every daily tar before printing the tar name on a backlog site (~38 giant days) hung ~60 min at 99% CPU after queues printed. Plan 15-minute hang guidance is exceeded. Ctrl-C the diagnostic `python3 -c` only (PID under `su hpcperfstats -c python3 -c`; not `sync_timedb`). Corrected: print name/size/mtime/zst/phase/manifest counts first; call remaining_raw only for a shortlist of days. The same remaining-raw class includes `_only_waiting_on_ingest_blocks_completion` / `needs_ghost_delete_retry` after cheap fields - do not add those after a name-first census.

## Anti-pattern - python `SyncTimedbJobStore` `inflight_count` as live heap (hpcperfstats04 2026-09-11)

Anti-pattern - python `SyncTimedbJobStore` `inflight_count` as live heap (hpcperfstats04 2026-09-11): persist omits inflight/leases; a new store always prints inflight 0. Live truth is reconstruct `day_close=inflight/queued` plus claim identities.

## Anti-pattern - `from hpcperfstats.dbload.lib import sync_timedb_job_queue` (hpcperfstats04 2026-09-11)

Anti-pattern - `from hpcperfstats.dbload.lib import sync_timedb_job_queue` (hpcperfstats04 2026-09-11): there is no `sync_timedb_job_queue` module -> `ImportError`. Corrected: `from hpcperfstats.dbload.lib import sync_timedb_job_store as jq` (same as the orchestrator). Do not reuse the failed import.

## Anti-pattern - `sys.argv` after `python3 -c` through podman-compose `exec` (hpcperfstats04 2026-09-10)

Anti-pattern - `sys.argv` after `python3 -c` through podman-compose `exec` (hpcperfstats04 2026-09-10): `.tar` and day tokens after the `-c` payload became compose args, not Python argv -> `IndexError: list index out of range` on `sys.argv[1]`, then `bash: syntax error near unexpected token ';'`. Corrected: no argv; `os.listdir` + `chr()` suffix (or skip argv entirely). Chain fallible Python to logs as a second host-side line in the same `#### pipeline` fence, not a lone `;` after a broken exec.
