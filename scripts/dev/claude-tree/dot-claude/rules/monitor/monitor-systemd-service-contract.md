---
paths:
  - "monitor/hpcperfstats.spec"
  - "monitor/src/hpcperfstats.service"
  - "monitor/tests/test_hpcperfstats_service*.sh"
  - "monitor/tests/test_hpcperfstats_service*/**/*.sh"
  - "monitor/tests/test_service_unit_contract.sh"
  - "monitor/tests/test_service_unit_lshw.sh"
---
# Monitor systemd service contract

Keep the privileged monitor systemd sandbox, device access, packaging, docs, and tests coherent

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

`hpcperfstatsd` remains root-by-design for perf_event (core, uncore, power PMUs), IB/OPA MAD, and GPU access. Limit its blast radius in the shipped unit without hiding required devices.

## Required unit invariants

- Keep `PrivateTmp=true`, `ProtectSystem=strict`, `ProtectHome=true`,
  `ProtectKernelTunables=true`, `ProtectControlGroups=true`, and
  `NoNewPrivileges=true`.
- Keep `RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK`.
- Keep writable paths explicit with `ReadWritePaths=/var/lib/hpcperfstats /run`.
- Do not add `PrivateDevices=true`: collectors require IB, GPU, and perf devices.
- Preserve the DCGM `lshw` `BindReadOnlyPaths` mappings and stub-first `PATH`.
- Do not claim privilege dropping or add `User=` / `CapabilityBoundingSet=` without a
  dedicated, fleet-validated design.
- Keep the memory cap: `MemoryAccounting=yes`, `MemoryHigh=256M` (reclaim pressure) and
  `MemoryMax=512M` (OOM kill, then `Restart=always` restarts the daemon). Page cache
  charged to the unit, including the disk spool under `/var/lib/hpcperfstats/dump`,
  counts against both (`monitor-memory-bounds.md`). On cgroup v1 hosts (RHEL/Rocky 8
  default) systemd maps only `MemoryMax` (to `memory.limit_in_bytes`) and ignores
  `MemoryHigh`, so the 512M OOM cap is the only limit in effect there.

## Coupled updates

- If writable paths change, update the RPM-owned directories, runtime defaults,
  privilege model in `docs/explanation/design.md`, and `monitor-runtime-path-coherence.md`.
- Keep `tests/test_hpcperfstats_service_sandbox.sh`,
  `tests/test_service_unit_lshw.sh` and `tests/test_service_unit_contract.sh` (memory
  cap and `Restart=always`) registered in `tests/Makefile.am`.
- Verify the shell contracts and `rpmspec -P hpcperfstats.spec`; use
  `systemd-analyze verify` when available, then leave fleet restart/collector smoke
  as an explicit operator handoff when it cannot run locally.

Cross-links: monitor-security-hardening, monitor-dcgm-integration,
monitor-runtime-path-coherence, monitor-version-and-packaging,
monitor-memory-bounds.
