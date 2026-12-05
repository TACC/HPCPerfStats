---
name: xalt-correctness-checks
description: "Verify XALT facts against upstream sources"
---
# XALT Correctness Checks

Verify XALT facts against upstream sources

Use this skill when the task matches its description or a rule names it; a skill a rule requires is mandatory.
- Whenever the assistant deals with `XALT` (setup, configuration, environment variables, linker wrapping, tracking behavior, CLI/config keys, or troubleshooting), verify correctness against:
  - https://github.com/xalt/
  - https://xalt.readthedocs.org/
- If the upstream sources conflict with existing local assumptions, defer to the upstream sources and call out the discrepancy.
