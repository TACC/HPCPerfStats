# Monitor (`monitor/**`) dead-code units

The monitor half of the 2026-11 campaign (`<workspace_root>/archive/cursor-era/plans/dead-code-monitor-units.plan.md`,
closed 2026-11-29: 17 commits, 63/63 gates). Monitor paths follow `.claude/rules/monitor/`:
`monitor-no-dead-code-or-stale-comments.md`, `monitor-static-build-verification.md`,
`monitor-dual-verify-cross-and-static.md`, `monitor-valgrind-cpp-linter-gate.md` and whatever
the edit gate names. Python under `monitor/measurement/` and `monitor/scripts/` also follows the
container `no-dead-code-or-stale-comments.md`.

## The seed and the gate

- `scripts/run_warning_gate.sh` (`-Wall -Wextra -Werror`) catches unused statics. With `--push`
  it fails any non-static function unreachable from `main()` in every linked config (default
  x86, DEBUG + shared-node x86, aarch64 Grace).
- `scripts/unreachable_functions.allowlist` lists the accepted ones, all "only tests call these".
  It is the C seed set, and the gate prints stale entries. The campaign took it from 55 to 33
  names; at close the gate reported exactly the 33 allowlisted functions and none stale.
- Python seed: vulture 60 over `monitor/python`, `measurement/lib`, `scripts/lib`.
- Grep `hpcperfstats/` too for names the consumer parses (`listend.py`, `sync_timedb_parsing`).

## Roots and hazards

- Roots: `main()` in `src/monitor.c`; collector function-pointer and type tables; `dlsym`
  symbol-name strings (DCGM, XPUM, MAD); `KEYS` macros; `--enable-*` / `--with-*` configure
  options; `src/hpcperfstats.service`; scripts the RUNBOOK and README tell operators to run;
  `prepare_rpmbuild_*`, the gate scripts, `scripts/fleet/` and `*.allowlist` (roots or data).
- A function only ARM, DEBUG or shared-node code calls is live (gate semantics);
  shared-node multi-jid code is live via `--enable-shared-node-multi-jid`.
- Code under guards the static bundle does not compile (`MONITOR_WITH_OPA`, DCGM, XPUM, ARM)
  needs a `-D<GUARD>` syntax check of the touched file or the gate's arm/debug variant first.
- Keep `KEYS` macros and aliases, emitted `st_name`/event names, text contract tests grep
  (`passive=1`), `ib_mad_dyn` / `opa_mad_dyn` test hooks, public `.h` declarations tests use
  (`lustre_parse_kv_ull`), and `third_party/**` (vendored, out of scope).
- Never remove emitted output in a dead-code pass: a candidate that would change what the daemon
  prints is (b); ask. A real emit change also needs `RAW_DATA_FORMAT.md`,
  `docs/metric_descriptions.tsv`, `METRICS_REFERENCE.md` and a consumer plan.
- Deletions must not move work onto the sample path (jitter).
- A configure option whose code is gone is a dead CLI flag (`--enable-hardware` was removed). A
  conf key the daemon never reads is a (d) question.
- Test-only names that lock live contracts stay (the driver_map constants,
  `SF_DEVICES_CHAR`/`SF_COMMENT_CHAR`, test seams); parsed fields nothing reads can go while the
  documented Python API stays (`hpcperfstats_raw`).
- Real bugs surface (a Lustre out-of-bounds write in `lustre_sb_dict_add_lov`): a separate
  bug-fix commit with a regression test first, never folded into a deletion.

## Units and order

Python tools first, then the C families, then build and packaging, then tests and the
allowlist last, so test-only helpers are pruned after their product callers go.

| Unit | Paths | Verify (minimum) |
| --- | --- | --- |
| M1 raw parser | `monitor/python/` | its `tests/` via `.venv` pytest |
| M2 measurement | `monitor/measurement/` (`bin/*` the RUNBOOK names are roots) | `measurement/tests` pytest |
| M3 scripts | `monitor/scripts/` | `scripts/lib` tests; the changed script's `--help` or dry run |
| M4 core daemon | `src/{monitor.c,collect*,stats*,schema*,daemonize*,dict*,trace*,hwdetect*,path_*,procfile*,pscanf*,secure*,string1*,sys_*,fileio.h,dyn_lib_path*,metric_*,JOIN.h}` | static bundle + `make check` + warning gate; both arches for shared daemon code |
| M5 CPU PMU | `src/{cpu*,intel_*,amd_*,arm_*,x86_*,cpuid*,*rapl*,perf_*,roofline_*}` minus the GPU files | arch-split: x86-only rows skip aarch64, `arm` rows skip x86_64, shared `perf_util` needs both |
| M6 GPU | `src/{nvidia_*,dcgm_*,xpum_*,gpu_*,amd_gpu*,intel_gpu*}` | static + check; `cross_compile_test.sh --force-foreign --fail-fast` for DCGM slices |
| M7 network | `src/{ib*,opa.c,opa_*,net*,lnet*}` | static + check; `-DMONITOR_WITH_OPA` syntax check |
| M8 filesystems | `src/{lustre_*,llite*,mdc*,osc*,beegfs*,nfs*,vfs*,block*,tmpfs*}` | static + check |
| M9 host/job | `src/{host_*,job_*,proc*,ps.c,vm*,mem*,numa*,sysv*}` | static + check; the `debug` gate variant |
| M11 build + packaging | `configure.ac`, `Makefile.am` files, `hpcperfstats.spec`, `src/hpcperfstats.{service,conf}`, `src/hpcperfstatsd.sysconfig`, `src/hpcperfstats_x`, `site/*.example` | `rpmspec -P hpcperfstats.spec`, static bundle, `make check` |
| M10 tests + allowlist (last) | `monitor/tests/`, `scripts/unreachable_functions.allowlist` | `make check`, `run_warning_gate.sh --push` |

C units own their `src` files plus their `test_<stem>*` tests (disjoint `owns-<unit>.txt`). The
leftover tests, `tests/Makefile.am`, the allowlist and every doc belong to M10/M11 and the
driver; a leaf records the exact Makefile, allowlist or doc edit as a held row instead.

## Verify runner (from `monitor/`)

Per unit, before and after the edits; drop the cross line when the unit's row skips foreign:

```bash
./scripts/build_static_bundle.sh
make -C .build-static check
./scripts/run_warning_gate.sh --push
./scripts/cross_compile_test.sh --force-foreign --fail-fast
make -C .build-static distclean
```

At track close: `./scripts/run_valgrind_check.sh` and `./scripts/run_cpp_linter.sh`, logs under
`test_runs/`, then `make distclean` in every build dir used. Long gates need a long Bash
timeout (the 120 s default made builds look failed). Record arches without a sysroot
(ppc64le, riscv64) as residual risk.

## Worktree notes

Each C unit ran in a detached worktree `<workspace_root>/.HPCPerfStats-dc-<unit>` with its own
`.build-static` and `.build-warn`; the scripts resolve `<workspace_root>/.build` prefixes, so
those are shared. Sync the worktree to the current HEAD before the baseline. The rule-read hook
routes worktree paths to the container rules and cannot see `cp` copy-back, so leaf agents Read
the monitor rules in full themselves and edit with the Edit tool; the driver reviews rule
compliance before committing.
