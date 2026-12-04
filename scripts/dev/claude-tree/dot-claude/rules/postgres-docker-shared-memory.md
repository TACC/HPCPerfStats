---
paths:
  - "**/docker-compose*.yaml"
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
# PostgreSQL Container Shared Memory (`/dev/shm`)

PostgreSQL in Docker — /dev/shm "No space left on device" and shm_size tuning

## What the error means

- Message like **`could not resize shared memory segment "/PostgreSQL.<digits>"`** with **`No space left on device`** refers to the **container’s tmpfs `/dev/shm`**, not necessarily host disk space on `/var/lib/postgresql/data`.
- PostgreSQL uses shared memory segments backed by **`shm_size`** on the **db** service in Compose.

## What to do

- Increase **`shm_size`** on the Timescale/Postgres service (`docker-compose.defaults.yaml` `db`; on a PG15 site also `db` and `db_pg18` in `docker-compose.pg15-primary.yaml`) until heavy queries and parallel workers stop failing. Canonical compose today sets **`shm_size: "16gb"`** with **`shared_buffers=64GB`** on every database service (PG18 `db`, and on a PG15 site the Hub `db` and the copy target **`db_pg18`**, which becomes `db` at cutover) — keep **`docs/reference/compose-services.md`** (`db`, Migration services) and **`docs/how-to/operate/migrate-to-postgresql-18.md`** (dual-run **`db_pg18`**) aligned when changing either. Smaller dev hosts may need a lower pair; document the tradeoff rather than silently shrinking production defaults.
- After changing **`shm_size`**, recreate the db container so the limit applies. Copy-target **`db_pg18`** recreate and migrate steps live in **`docs/how-to/operate/migrate-to-postgresql-18.md`** (not the install tutorial).

## Overlap

- **`postgres-custom-image-and-migrate-contract.mdc`** — homemade PG18 dual-run also keeps **`shm_size: "16gb"`**.
- Composes with **`local-compose-db-lifecycle-for-web-tests.mdc`** / **`full-test-with-db-valkey.mdc`** when validating DB health after compose edits.
