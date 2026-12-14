---
paths:
  - "monitor/src/**/*ib*"
  - "monitor/src/**/*ib*/**"
  - "monitor/src/ib_common.*"
  - "monitor/src/ib_port_state.*"
  - "monitor/src/opa.c"
  - "monitor/src/opa_sysfs.*"
  - "monitor/src/opa_sysfs.*/**"
  - "monitor/src/opa_source.*"
  - "monitor/src/opa_umad*"
  - "monitor/src/opa_stl_pma.*"
  - "monitor/tests/test_ib_hca_is_opa_hfi.c"
  - "monitor/tests/test_ib_port_state.c"
---
# Monitor: IB port sysfs parsing

IB sysfs line parsers - avoid substring false positives

## `ib_port_logic_active`

- Prefer numeric prefix (`strtoul` -> value `4` == ACTIVE).
- Before substring checks: if line contains `inactive`, return not active (`"inactive"` contains `"active"`).
- Text fallback `strstr(..., "active")` only after ruling out inactive.
- Numeric 4 wins: `"4: INACTIVE"` may still be active if the prefix parses as 4 - document in tests.

## Tests (`test_ib_port_state.c`)

- Cover: `"4"`, `"4: ACTIVE"`, `"inactive"`, `"3: DOWN"`, NULL/empty.
- Regression: `"inactive"` must not be treated as active.

## MAD eligibility

Port collectibility uses these parsers - false positives cause extra MAD I/O. Fix parsers at source, not only in `ib_mad.c`.

## `link_layer` (InfiniBand vs Ethernet)

- Sysfs: `/sys/class/infiniband/<hca>/ports/<N>/link_layer` - kernel strings `InfiniBand` or `Ethernet` (Horizon may expose Ethernet as a separate mlx5 HCA, e.g. `mlx5_2`, not a second port under one card).
- Pure parser: `ib_port_link_layer_is_infiniband` - accept InfiniBand (case-insensitive, trimmed); reject Ethernet / empty / NULL / unknown.
- `ib_port_collectible`: after ACTIVE (`state` 4) or phys LinkUp, if `link_layer` exists require InfiniBand; if the file is missing, allow (legacy / HFI-compatible).
- ACTIVE Ethernet (e.g. `state=4` + `link_layer=Ethernet`) must not enter `host_ib` sysfs/MAD - otherwise MAD failures poison the global fail streak for good IB HCAs.
- Keep MAD PortInfo / PMA on true InfiniBand ports; filter at enumeration, not only inside `ib_mad.c`.
- Sync `probe_ib_devices()` with the same collectible + link_layer rules (monitor-shm-validation-probe-parity).

## HFI / Omni-Path routing (`ib_hca_is_opa_hfi`)

- Devices named `hfi1` / `hfi1_*` are Cornelis CN5000 / Intel Omni-Path and belong to `host_opa`, not `host_ib`.
- `ib_foreach_hca_port` skips OPA HFIs; `opa.c` walks only those names.
- `hwdetect` treats `cornelis` / `cn5000` / `omnipath` / `hfi` lspci tokens and `/sys/class/infiniband/hfi1_*` as OPA present; IB sysfs fallback ignores HFI-only nodes.
- Parse MAD HFI unit via `opa_hfi_unit_from_name` (`hfi1_N` -> N; bare `hfi1` -> 0).

## `host_opa` MAD vs sysfs

- Healthy ACTIVE/LinkUp HFI does not imply STL MAD works. The liboib_utils path (`--enable-opa-mad-dlopen`) needs `liboib_utils` at runtime; `opa-basic-tools` alone is insufficient. When it is absent: skip it (sticky after one probe), no per-sample `cannot open MAD port`.
- Per-port source is latched once in `st_begin` (and SIGHUP re-begin) by `opa_source.c`: classic sysfs when `port_xmit_data` and `port_rcv_data` read (OPA100), else STL PMA DataPortCounters over runtime-dlopened `libibumad.so.3` (CN5000; umad device from `/sys/class/infiniband_mad/umad*/{ibdev,port}`), else hw_counters only. Never open umad on a port whose classic data counters read; never retry a ruled-out source per sample.
- Both MAD paths share `opa_stl_pma.c` (real big-endian codec; PortSelectMask bit = sysfs port; low 32 TID bits compared) and `opa_mad_backoff.c` (first-fail logging, >=300s backoff; umad 100 ms timeout, 1 retry, each failure counts). MAD failure: every key BACKEND_ERROR, BACKOFF while backing off.
- A change of register between samples that carried values (oib, classic, umad, hw) makes every key COUNTER_RESET for that sample; a sentinel gap on the same register is not a change.

## `host_opa` sysfs counters (`opa_sysfs.c`)

- Primary: `ports/N/counters/` IB-style names (`port_xmit_data`, `port_*_packets` -> `*_pkts`, ...).
- CN5000 NDR: classic `counters/` files exist but read EINVAL, and the hfi1 638 driver keeps every hw_counters traffic file at 0. hw_counters (`TxWords`->`port_xmit_data`, `RxWords`->`port_rcv_data`, `TxPkt`->`port_xmit_pkts`, `RxPkt`->`port_rcv_pkts`, `TxWait`->`port_xmit_wait`) are used only when a data or packet counter is non-zero; all zero is no source: the traffic keys carry READ_FAILED (-3), never 0.
- If classic already set any key, do not overwrite with hw (OPA100 stays primary); a classic non-data file that reads leaves the failed data keys at their READ_FAILED code.
- Every source counts the data keys in 8-byte flits; publish them unconverted.
- Do not map `DmaWait`, `RcvHdrOvr*`, or comma-named hw files into KEYS (v1). Bounded hot-path: only the five utilization files above.

Cross-links: monitor-c-new-function-unittests, traceback-fix-discipline, monitor-debug-vs-symbols.
