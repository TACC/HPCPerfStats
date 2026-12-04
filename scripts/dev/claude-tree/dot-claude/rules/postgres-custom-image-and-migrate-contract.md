---
paths:
  - "**/docker-compose.defaults.yaml"
  - "**/docker-compose.pg15-primary.yaml"
  - "**/docker-compose.yaml"
  - "docs/how-to/operate/migrate-to-postgresql-18.md"
  - "hpcperfstats/tests/test_db_entrypoint_guards.py"
  - "hpcperfstats/tests/test_dockerfile_db_postgres.py"
  - "hpcperfstats/tests/test_pg18_chunk_copy.py"
  - "hpcperfstats/tests/test_pg18_cutover_compose.py"
  - "hpcperfstats/tests/test_pg18_write_primary_marker.py"
  - "scripts/pg18_host_data_chunk_copy.py"
  - "scripts/pg18_relational_copy.sh"
  - "scripts/pg18_write_primary_marker.sh"
  - "services-conf/db-docker-*.sh"
  - "services-conf/db-docker-*/**/*.sh"
  - "services-conf/db-pg15-legacy.Dockerfile"
  - "services-conf/db.Dockerfile"
---
# PostgreSQL custom image and PG18 logical migrate

Homemade Alpine PG18+Timescale image, io_method=worker, logical migrate - not pg_upgrade

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

Dated incidents behind these clauses: [postgres-custom-image-and-migrate-contract-incidents](../../docs/history/postgres-custom-image-and-migrate-contract-incidents.md).

## Image bake (`services-conf/db.Dockerfile`)

- Base: pin `alpine:3.24.x` (e.g. `3.24.4`). Do not use `alpine:latest`, `alpine:edge` or `debian:trixie` for the DB image.
- Stack: source-build under `/opt`: jemalloc, zlib-ng (ZLIB_COMPAT), lz4, zstd; PostgreSQL 18.x SHA pin; TimescaleDB 2.32.x without `APACHE_ONLY`.
  - Do not link postgres/zstd to the apk `zlib` / `zlib-dev` ABI (`ldd` must show `/opt/zlib-ng`).
  - apk `zlib` may still exist as a transitive dep of openssl/libxml2. Do not fail-closed on `apk info -e zlib`.
- Configure: `--without-icu --without-liburing --with-lz4 --with-zstd --with-llvm` (+ openssl/libxml/libxslt/uuid as documented).
  - No io_uring. PG 18.6 `io_method=io_uring` reads fail with `could not read blocks …: Operation canceled` (upstream BUG #19725) during index builds, autovacuum and catalog reads. PG18 runs `io_method=worker`. Fail closed: `ldd postgres` must show no `liburing`. Do not re-add liburing, `/opt/liburing`, io_uring sysctls or `seccomp=unconfined`/`label=disable`/`SYS_ADMIN` on `db_pg18` unless upstream fixes it and it is re-verified.
  - No ICU. Every DB uses the libc provider and nothing uses an ICU collation, while each ICU major changes collator versions (REINDEX risk). Fail closed: `ldd postgres` must show no `libicu`. Do not re-add ICU, `/opt/icu` or `icu-data-full` without a feature that needs ICU collations.
  - Postgres and zstd CLI link `/opt/zlib-ng` + `/opt/lz4`.
  - `timescaledb.so` must not DT_NEEDED jemalloc (or external lz4/zstd on 2.29+). The allocator comes from the postgres process (`LD_PRELOAD` + postgres DT_NEEDED).
  - unset LDFLAGS alone is insufficient (Timescale uses `pg_config --ldflags`). Write a `pg_config` wrap with `printf` inside `RUN` and sed link.txt. Do not use a shell `<<EOF` heredoc there: podman/buildah misparses it as `CHMOD`.
  - Alpine BusyBox sed: do not use `s|…|…|` when the pattern contains `|` (OR); use `#` delimiters / plain `s/-ljemalloc//g`.
  - Fail closed with `if grep …; then exit 1; fi` on `scanelf -n` (bash `set -e` ignores `! grep` when the pattern matches).
  - Do not fail-closed musl `ldd` greps requiring `/opt/lz4` on the extension.
  - Do not pass docker-library `--disable-rpath`.
  - Do not pass removed PG18 flags such as `--enable-thread-safety`.
- CFLAGS: Clang 22 apk (`clang22`, `compiler-rt`, `llvm22-dev`, `lld22`); `CC=clang`. `lld22` installs `ld.lld` at `/usr/bin/ld.lld` (not under `/usr/lib/llvm22/bin/`). Postgres + Timescale: `-O2 -march=native -mprefer-vector-width=512 -mtune=native -flto=thin --ld-path=/usr/bin/ld.lld -g0` via `services-conf/bake_clang_flags.sh`. Supporting `/opt` libs: same ThinLTO baseline without 512-bit prefer. LZ4 bake also passes `-DLZ4_HEAPMODE=0`. No custom Clang profile-guided rebuild path.
- Runtime: `LD_PRELOAD` jemalloc on musl. Fail closed unless `ldd` shows `/opt/...` for jemalloc/zlib-ng/lz4/zstd on `postgres` and zlib-ng+lz4 on `zstd` CLI. Do not apk-add `zlib` ourselves (transitive apk zlib OK).
  - Entrypoints `services-conf/db-docker-entrypoint.sh` + `db-docker-ensure-initdb.sh` must be git-tracked (explicit `!services-conf/db-docker-entrypoint.sh` and `!services-conf/db-docker-ensure-initdb.sh` lines under the root `*.sh` ignore). The bake `COPY` fails on prod if they are ignored.
  - The host bind for `postgres_data_pg18` must be `chown -R 70:70` (Alpine postgres) before first start. The bind replaces image `1777`; an empty `root:root` / NFS `root_squash` bind gives `mkdir …/18/` Permission denied.
- Build host: bake on the prod CPU (`native`). Cross-arch (e.g. aarch64) images are not the ship target for x86_64 production.
- Toolchain image: removed. There is no `gcc-alpine.Dockerfile` / musl GCC pre-build. `db-build` and `proxy-build` install `clang22` in-image. `rebuild_full_site.sh` runs `podman build` for web, proxy and `db`, then compose `up -d --no-build`. The db image tag is `hpcperfstats-db:guard1` (only a guarded build produces it; `:latest` is removed or retagged after the build).

## Compose: PG18 `db` and the legacy PG15 include

- Defaults `db` = homemade PG18 (`image: hpcperfstats-db:guard1`, `pull_policy: never`, build `services-conf/db.Dockerfile`), alias `db`, `postgres_data_pg18:/var/lib/postgresql`, `postgres_runtime` socket, `HPCPERFSTATS_DB_ROLE=primary`, `shm_size: "16gb"`, PG18 GUCs incl. `io_method=worker`, `io_workers=8`. New installs never run PG15. The defaults declare no `postgres_data*` volumes (site file only; a missing bind fails closed) and no `db_pg18`.
- Legacy sites keep PG15 as `db` by listing the tracked `docker-compose.pg15-primary.yaml` after the defaults in the site `include:`; cutover (runbook E1) deletes that line. The overlay sets Hub `timescale/timescaledb:2.28.3-pg15`, `pull_policy: missing`, `build.dockerfile: db-pg15-legacy.Dockerfile` (only `FROM` the Hub tag), `entrypoint: [/bin/sh, /usr/local/bin/hpc-pg15-guard.sh]`, `HPCPERFSTATS_DB_ROLE=pg15-legacy`, the PG15 `command:` list and `volumes: !override` repeating every mount (data, socket, pg_hba, guard). It also defines `db_pg18`: profile `pg18-migrate`, alias `db18`, `guard1` image with `build:` + `pull_policy: never`, `HPCPERFSTATS_DB_ROLE=migrate-target`, no socket (two servers in one socket dir collide on `.s.PGSQL.5432.lock`).
- GUC parity (test-enforced): overlay `db_pg18` `-c` list == defaults `db`; overlay PG15 `db` == defaults `db` minus `io_*`.
- podman-compose 1.5.0 facts: the site file loads first, includes after it (later files win scalars, lists append, `volumes` dedupe by target). An included file's `command:` / `entrypoint:` replace. `!override` / `!reset` work. `build: !reset` and `environment: !override` crash, so override sub-keys or single env values instead. An undeclared named volume is a hard error. Do not cut over with a `docker-compose.override.yaml` (`-f docker-compose.yaml` skips it).
- Do not run `podman-compose build db` on a legacy site expecting PG18; it only re-tags the Hub image.

## Data-dir guards (no server on the wrong data)

- PG18 entrypoint `hpc_guard_data_dir` runs right after `docker_setup_env`, before `docker_create_db_directories` (and in `db-docker-ensure-initdb.sh`): refuse a `PG_VERSION` other than `$PG_MAJOR` from the bind root down to `$PGDATA` or at `<root>/data` before writing anything; role `primary` refuses an existing cluster without `hpcperfstats-primary` or an empty bind with `hpcperfstats-migrate-target`, else writes the marker before initdb; `migrate-target` refuses the marker and leaves the sentinel; `pg15-legacy` always refuses; then `flock -n` on `<root>/.hpc-server.lock` on fd 9 (kept across gosu and the final exec; the re-entry checks `readlink /proc/self/fd/9`). Lock-file creation failure (NFS `root_squash`, read-only) refuses: NFS binds are not supported.
- PG15 wrapper `services-conf/db-docker-pg15-guard.sh` (git-tracked via `!services-conf/db-docker-pg15-guard.sh`): refuse unless `$PGDATA/PG_VERSION` is `15`, refuse any PG18 file (`hpcperfstats-primary`, sentinel, `18/`) and `hpcperfstats-retired`, take the same lock, `exec docker-entrypoint.sh`. No `postmaster.pid` check.
- Marker on a migrated site: only `scripts/pg18_write_primary_marker.sh`, after the stamps (`pg15_readonly_ok` from D2, `verify_ok.json` from D3, `relational_copy_ok` from D4, `pg15_writes_ok` from E1) prove a complete copy of a read-only PG15, with all servers stopped and both locks free. It writes the marker and the PG15 `hpcperfstats-retired`, removes the sentinel; `--rollback` (E2) only before the pipeline starts on PG18.
- Freeze: D2 sets `ALTER SYSTEM SET default_transaction_read_only = on` on PG15; D3 `--verify` and `pg18_relational_copy.sh` refuse unless it is on; E1 compares PG15 write counters with the D2 stamp; E2 resets it. E1 checks PG18 (version, socket, `io_method`, counts, valid UNIQUE `host_data` index) before starting `pipeline`.
- Stop every DB through `podman-compose ... stop` or `podman stop -t 3600` (podman's 10 s default SIGKILLs PostgreSQL).
- Rebuild preflight (`scripts/rebuild_full_site.sh`): refuses before build and shutdown (also `--dry-run`) on a site file naming `docker-compose.pg18-primary.yaml` or defining `db_pg18:`, an unmarked PG18 bind or unretired PG15 bind without the include, a non-PG15 `postgres_data` with the include, or merged wiring that mounts the wrong bind; after `down` it stops every host container on a DB bind and requires both locks free; it restarts `db_pg18` only if it was running.
- Migration/cutover `up` commands name services: after any compose-file edit a bare `podman-compose up -d` recreates every project container (stale config hash), including `rabbitmq`/`valkey`.
- Every DB container keeps `shm_size: "16gb"` (`postgres-docker-shared-memory.md`).

## Logical migrate (not `pg_upgrade`)

- Fresh Django hypertable on PG18; do not restore `_timescaledb_catalog` from PG15.
- `host_data` copy (`scripts/pg18_host_data_chunk_copy.py`, run from a one-shot `web` with the checkout script mounted): binary COPY with an explicit column list that must match source/target names and types (fail closed).
  - One allowed widening: `host_data.value` / `delta` / `arc` are `real` on PG15 and `double precision` on PG18. `matched_copy_columns` allows exactly that pair on exactly those columns (`WIDENING`, `WIDENED_COLUMNS`) and the source `SELECT` casts them (`build_copy_out_sql(widen=…)`). Binary COPY of an uncast float4 into float8 fails (`insufficient data left in message`). Any other difference, including narrowing, still raises.
  - A PG18 created with `real` columns is rebuilt from an empty database (runbook `docs/how-to/operate/migrate-to-postgresql-18.md`, "Troubleshooting"), never retyped in place.
  - Per chunk: read the source signature first (`pg_stat_all_tables` ins/upd/del of the chunk + its compressed relation; Hub 2.28 `_timescaledb_catalog.chunk` shape, source only). Skip when counts match; else decompress target + delete + COPY + recount.
  - `--state-file` + `--changed-only`: chunks whose signature is unchanged since verification get no query.
  - Slice resync (`--slice-minutes 60`): a changed chunk whose upd/del counters did not move since its record re-copies only mismatched slices (ingest is `ON CONFLICT DO NOTHING`); any UPDATE/DELETE -> whole chunk.
  - `--compress-older-than-days 8` compresses copied target chunks immediately (policy stays removed until cutover).
  - `--verify` (freeze) recounts both sides and exits non-zero.
  - A failed chunk is logged, dropped from state, and the run continues (exit 1).
  - Counts retry `QueryCanceled` (statement timeout) only. An `Operation canceled` read error is a real failure and is not retried away.
- Do not create a chunk inside a COPY transaction. TimescaleDB holds `ShareUpdateExclusiveLock` on the hypertable from chunk creation until the creating transaction ends, so a day chunk created inside its COPY serializes every other worker behind the longest COPY.
  - `precreate_target_chunks` first inserts + deletes `__pg18_chunk_precreate__` placeholder rows (autocommit) per target chunk interval; it is skipped when a target chunk already overlaps.
  - Pre-create all of a run's missing target chunks up front (`precreate_all_target_chunks`), because `compress_chunk` also blocks chunk creation while it runs.
- Compression off the copy workers: finished chunks past `--compress-older-than-days` go to a background pool (`--compress-workers`, default 2); the worker moves on. Compress failures are logged and never fail a verified chunk. Each non-freeze run also compresses aged uncompressed target chunks; `--verify` (freeze) never compresses.
- Freeze gate: `--verify` exits 2 (`refusing --verify`) unless every saved index is back and valid and `host_data` has a valid UNIQUE index (ingest `ON CONFLICT`); runbook E1 also refuses to stop PG15 without a valid UNIQUE index on PG18.
- Rerunnable: the same start command re-syncs newer days at any time (new chunks copied, unchanged ones skipped without queries, aged ones compressed).
- PG18 indexes dropped for the bulk copy: `--drop-target-indexes` saves `pg_get_indexdef` of every non-constraint `host_data` index to `<state stem>.indexes.json` (never overwritten) and drops them; `--restore-target-indexes --maintenance-work-mem 2GB` (runbook C2, after the bulk copy, before D1, copy not running) recreates missing or invalid ones: non-unique with `timescaledb.transaction_per_chunk` (before any `WHERE`), UNIQUE plain (TimescaleDB rejects per-chunk for UNIQUE), then fails closed on any invalid `host_data` index. Rebuilding UNIQUE with compressed chunks works on 2.31 and still enforces uniqueness / `ON CONFLICT`.
- Do not gate on a full-table `count(*) FROM host_data` during the freeze window (it decompresses all of PG15); the freeze pass `verified_rows=` total is the gate.
- Relational tables at freeze: `scripts/pg18_relational_copy.sh` inside `db_pg18` (refuses unless PG15 is read-only; writes `relational_copy_ok` on success) (same table set check, parallel `pg_dump -Fd` / `pg_restore --data-only --disable-triggers`, exact per-table counts, ANALYZE). No hand-maintained TRUNCATE list.
- Freeze order and verify steps: `docs/how-to/operate/migrate-to-postgresql-18.md`.
- Do not use `pg_dump -t host_data` alone. Do not cut over without freeze. Do not run `host_data` UPDATE/DELETE repair tools between the catch-up pass and the freeze pass.

## Overlap

- `postgres-docker-shared-memory.md` - shm 16gb on every database container
- `readme-installation-sync.md` / `compose-operator-terminal-commands.md` - fresh install in README; PG18 dual-run operator steps in `docs/how-to/operate/migrate-to-postgresql-18.md`
- `compose-required-for-data-services-changes.md` - validate with compose workflows when DB wiring changes
