---
paths:
  - "hpcperfstats/analysis/metrics/**"
  - "hpcperfstats/dbload/codon/**"
  - "hpcperfstats/dbload/lib/listend_db_ingest.py"
  - "hpcperfstats/dbload/lib/sync_timedb_*.py"
  - "hpcperfstats/dbload/sync_timedb.py"
  - "hpcperfstats/dbload/sync_timedb_archive.py"
  - "hpcperfstats/listend.py"
---
# host_data holds only real data

What ingest (sync_timedb, listend) may write to `host_data`, and where inferred values go instead. Loads for every ingest and update_metrics file.

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

## Law

`host_data` is ground truth. Ingest (sync_timedb and listend, both engines) stores readings and the deltas and rates between two real readings of the same counter: each delta is computed per device with that device's wrap and then summed over the devices read, also when the two readings bound a gap of missing ones, and sentinel codes are stored as codes. That gap delta is measured, not inferred: update_metrics cannot recompute it, because ingest sums the per-device readings away. Everything that gives a value to a sample without its own reading (bridging a sentinel sample, partial-device scaling, filling, interpolation, rotated-channel handling) and every repair of the data happens in update_metrics and lands in `metrics_data`, artifacts or side tables, never in `host_data`. One exception: a one-time operator repair that recomputes deltas a parser bug wrote wrong, from the stored readings, restores measured data and is allowed (`manage.py repair_jstamp_deltas`); it never infers a value. Regression: `host_data_real_values_only`.

## Overlap

- `host-data-value-sentinel-contract.md` - sentinel codes in `host_data.value`, ingest bridging and collapse in both engines, the fold's sample states.
- `update-metrics-columnar-codon-contract.md` - where update_metrics folds, scales and fills.
