---
name: xalt-correctness-checks
description: "Verify XALT facts against upstream sources"
---
# XALT Correctness Checks

Verify XALT facts against upstream sources

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.
- Whenever the assistant deals with `XALT` (setup, configuration, environment variables, linker wrapping, tracking behavior, CLI/config keys, or troubleshooting), verify correctness against:
  - https://github.com/xalt/
  - https://xalt.readthedocs.org/
- If the upstream sources conflict with existing local assumptions, defer to the upstream sources and call out the discrepancy.
