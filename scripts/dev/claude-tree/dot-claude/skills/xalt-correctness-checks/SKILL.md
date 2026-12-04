---
name: xalt-correctness-checks
description: "Verify XALT facts against upstream sources"
---
# XALT Correctness Checks

Verify XALT facts against upstream sources

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.
- Whenever the assistant deals with `XALT` (setup, configuration, environment variables, linker wrapping, tracking behavior, CLI/config keys, or troubleshooting), verify correctness against:
  - https://github.com/xalt/
  - https://xalt.readthedocs.org/
- If the upstream sources conflict with existing local assumptions, defer to the upstream sources and call out the discrepancy.
