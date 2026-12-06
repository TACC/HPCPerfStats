# FLOP-weight check: Intel `fit` row on SKX, ICX and SPR

Historical record, 2026-12-05. Not maintained.

## Summary

The five FLOP-weighted `FP_ARITH_INST_RETIRED` events that the Intel `cpu_counter_mode fit` row opens count exactly the FLOPs of a known GEMM on Stampede3 SKX, ICX and SPR nodes.
Every build (scalar, SSE, AVX2 and AVX-512), in both double and single precision, gave a ratio of 1.000 between the weighted event sum and the GEMM's exact FLOP count.

## Method

`monitor/scripts/perf_raw_flops_check.sh` (perf only, no MSR) ran a bounded OpenMP GEMM under `perf stat` with these events and weights (FLOPs per count; the events count both precisions):

| Event | Weight | Covers |
| --- | --- | --- |
| `cpu/event=0xc7,umask=0x03/` | 1 | scalar double and single |
| `cpu/event=0xc7,umask=0x04/` | 2 | 128-bit packed double |
| `cpu/event=0xc7,umask=0x18/` | 4 | 128-bit packed single, 256-bit packed double |
| `cpu/event=0xc7,umask=0x60/` | 8 | 256-bit packed single, 512-bit packed double |
| `cpu/event=0xc7,umask=0x80/` | 16 | 512-bit packed single |

Four GEMM builds exercised every umask bit: `-O2 -fno-tree-vectorize` (scalar), `-mno-avx` (SSE), the default `-march=native` (AVX2 widths) and `-mprefer-vector-width=512` (AVX-512).
A run passes when the ratio is within 10% of 1.00.
The `hpcperfstats` daemon was inactive on all three nodes.

## Results

| Node | Class | CPU | Scalar | SSE | AVX2 | AVX-512 |
| --- | --- | --- | --- | --- | --- | --- |
| c492-081 | SKX | Xeon Platinum 8160 | 1.000 | 1.000 | 1.000 | 1.000 |
| c460-220 | ICX | Xeon Platinum 8380 | 1.000 | 1.000 | 1.000 | 1.000 |
| c512-122 | SPR | Xeon CPU Max 9480 | 1.000 | 1.000 | 1.000 | 1.000 |

Each cell holds both the dp and the sp ratio (equal here), and every run printed `RESULT: PASS`.

All three nodes ran kernel 5.14.0-687.66.1.el9_8 with hyperthreading off (1 thread per core), 8 general counters, `nmi_watchdog` 1, `CONFIG_HZ=1000` and `perf_event_mux_interval_ms` 1.
perf's event list on these kernels gives the same widths for `.4_FLOPS` and `.8_FLOPS` as the umasks above.

## What this supports

- The Intel `fit` row's `fp_ops_retired` (the weighted sum of the five events) is an exact FLOP count on SKX, ICX and SPR for scalar through AVX-512 code.

## Limits

- One node per class and one GEMM kernel.
- `fit` gives total FLOPs only; the FP64 / FP32 split needs `full` mode, which this check does not cover.
- Hyperthreading was off on every node.

## Suggested citation wording

"On Stampede3 SKX, ICX and SPR nodes, the five FLOP-weighted FP_ARITH_INST_RETIRED events used by the monitor's counter-fit mode matched a reference GEMM's FLOP count exactly (ratio 1.000) for scalar, SSE, AVX2 and AVX-512 builds in both precisions."
