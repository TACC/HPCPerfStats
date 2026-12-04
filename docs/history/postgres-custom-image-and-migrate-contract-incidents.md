# PostgreSQL custom image and PG18 migrate incidents

Historical record, 2026-12-04. Not maintained.

Dated evidence moved out of the rule `.claude/rules/postgres-custom-image-and-migrate-contract.md` (source: `hpcperfstats/cursor-rules/postgres-custom-image-and-migrate-contract.mdc`).
The laws, flags, symbols and values stay in the rule; this file keeps the dates, hosts and figures.

## Image bake: Configure

- io_uring was removed from the PG18 image on 2026-11-15.
  The PG 18.6 `io_method=io_uring` read failures (`could not read blocks …: Operation canceled`, upstream BUG #19725) hit hpcperfstats02 and 04 during index builds, autovacuum and catalog reads.
- ICU was removed from the PG18 image on 2026-11-11.

## Logical migrate: `host_data` copy

- The one allowed widening (`host_data.value` / `delta` / `arc`: `real` on PG15, `double precision` on PG18) dates from 2026-11-21.

## Logical migrate: chunk creation outside COPY

- hpcperfstats04, 2026-11-11: a day chunk created inside its COPY serialized every other worker behind the longest COPY; three workers were blocked 31 h, effectively 1 worker at ~1.6k rows/s.
- TS 2.31: a new-chunk insert waited out a 29 s compress (`compress_chunk` blocks chunk creation while it runs), which is why all missing target chunks are pre-created up front.
