---
paths:
  - "monitor/**"
---
# Python Virtual Environment Rule

Require project .venv for all Python execution

- Use the virtual environment at `<repository-root>/.venv` (the workspace root, the directory that contains the `HPCPerfStats/` checkout, is the repo root; resolve paths from there).
- Prefer direct invocation: `<repo-root>/.venv/bin/python3` and `<repo-root>/.venv/bin/python3 -m pip` instead of system `python`/`pip`.
- If activation is needed: `source <repo-root>/.venv/bin/activate` before Python tooling commands.
- Run tests, linters, formatters, scripts, and package installs only through this `.venv`.
- Do not install Python packages globally for this project.

If the repo is checked out elsewhere, substitute that checkout path for `<repo-root>`; do not assume a fixed home-directory path.
