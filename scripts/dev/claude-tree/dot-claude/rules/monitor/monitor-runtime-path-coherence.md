---
paths:
  - "monitor/hpcperfstats.spec"
  - "monitor/src/hpcperfstats.service"
  - "monitor/src/monitor_cli.c"
  - "monitor/src/monitor_options.c"
  - "monitor/tests/test_hpcperfstats_service*.sh"
  - "monitor/tests/test_hpcperfstats_service*/**/*.sh"
  - "monitor/tests/test_monitor_cli.c"
---
# Monitor runtime path coherence

Synchronize monitor runtime path defaults across CLI, security, systemd, RPM, docs, and tests

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory. Also read it before changing a matched runtime default, package
path, writable-path allowlist, or path contract test.

A persistent path is a cross-layer contract. A default change is incomplete until
every producer, permission boundary, package owner, operator-facing string, and test
agrees.

## Required synchronization

For a default dump, pid, config, or other persistent/runtime path, inspect and update:

1. Canonical default literal in `src/monitor_cli.c`.
2. CLI help and override behavior in `src/monitor_options.c`.
3. Startup creation/validation and mode (`ensure_private_dir(..., 0700)` for
   sensitive spool directories).
4. `hpcperfstats.service` writable-path allowlists under `ProtectSystem=strict`.
5. RPM `%install` creation, explicit mode, and `%files` ownership in
   `hpcperfstats.spec`.
6. Privilege text in `docs/explanation/design.md`, install and deploy text in `README.md` (Install the RPM) and `docs/how-to/build-the-rpm.md` (What the spec installs, Deploy to nodes), and the smallest literal/unit/spec regression
   tests.

## Safety and verification

- Sensitive persistent defaults belong under `/var/lib/hpcperfstats`, not shared
  `/tmp`; command-line overrides remain supported unless deliberately deprecated.
- Never widen `ReadWritePaths` to `/`, `/etc`, `/home`, or an unconstrained parent to
  make one path work.
- Run the targeted CLI and service shell contracts plus
  `rpmspec -P hpcperfstats.spec`; packaging/build verification remains governed by
  `monitor-static-build-verification.md`.

Cross-links: monitor-security-hardening, monitor-systemd-service-contract,
monitor-static-build-verification, monitor-version-and-packaging.
