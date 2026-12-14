---
paths:
  - "monitor/hpcperfstats.spec"
  - "monitor/scripts/check_unsafe_c_patterns*"
  - "monitor/scripts/check_unsafe_c_patterns*/**"
  - "monitor/src/**/*_dyn.c"
  - "monitor/src/*_dyn.c"
  - "monitor/src/beegfs*"
  - "monitor/src/beegfs*/**"
  - "monitor/src/daemonize.c"
  - "monitor/src/dyn_lib_path.*"
  - "monitor/src/dyn_lib_path.*/**"
  - "monitor/src/fileio.h"
  - "monitor/src/hwdetect.c"
  - "monitor/src/intel_gpu_xpumcli.c"
  - "monitor/src/monitor_daemon.c"
  - "monitor/src/roofline_hw_peak*"
  - "monitor/src/roofline_hw_peak*/**"
  - "monitor/src/secure_path.*"
  - "monitor/src/secure_path.*/**"
  - "monitor/src/stats_buffer_debug_shm.*"
  - "monitor/src/stats_buffer_debug_shm.*/**"
---
# Monitor security hardening

Privileged FS/exec/dlopen hardening for hpcperfstatsd (dump, shm, paths)

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

Root-privileged daemon paths must not trust world-writable directories, PATH lookups, or unrestricted env `dlopen`.

## Required contracts

| Area | Law |
| --- | --- |
| Dump / stats dirs | Sensitive directories use `ensure_private_dir(..., 0700)`; default-path synchronization is governed by `monitor-runtime-path-coherence.md` |
| Append / create | `O_NOFOLLOW` (+ `O_CLOEXEC`); create mode `0600` (or tighter) - never `0666` |
| Daemon umask | Prefer restrictive `umask(0077)` after fork; do not rely on umask alone |
| Dumpfile list | Single-pass growable list with authoritative `out_n`; no precount/`calloc(n)` TOCTOU |
| DEBUG shm | `ensure_private_dir`; atomic writes `O_CREAT\|O_EXCL\|O_NOFOLLOW`; env dir only under `/dev/shm/` without `..` |
| Env `dlopen` | Gate overrides with `dyn_lib_path_allowed()` (`/usr/lib64/`, `/usr/lib/` absolute regular files; reject `..`); non-empty disallowed override fail-closes (do not fall back to defaults). Overrides: HPCPERFSTATS_IBMAD_LIB, HPCPERFSTATS_OIB_LIB, HPCPERFSTATS_UMAD_LIB (host_opa libibumad.so.3, opa_umad_dyn.c) |
| Child exec | Absolute `execv` paths (`/usr/bin/xpumcli`, ...); no `execvp` on PATH |
| `popen` | Absolute binary path in the command string; allowlist via `check_unsafe_c_patterns.sh` |
| BeeGFS | No child exec: I/O comes from `NETLINK_SOCK_DIAG`; procfs listings parsed with bounded buffers |
| Conf install | `hpcperfstats.conf` RPM install mode `0600` (holds broker secrets) |

## Out of scope here

- F12 default RabbitMQ sample credentials - won't-fix

## Tests / scripts

- Unit: `tests/test_secure_path.c`, `tests/test_dyn_lib_path.c`, `tests/test_opa_umad_dyn.c` (refused override never dlopens), overflow cases in `test_stats_buffer_data_append.c`, BeeGFS listing parser in `test_beegfs_tcp.c`
- `scripts/check_unsafe_c_patterns.sh` - forbid new `system` / `execvp` / relative `popen`

Cross-links: monitor-debug-shm, monitor-c-conventions,
monitor-runtime-path-coherence, monitor-systemd-service-contract,
monitor-version-and-packaging.
