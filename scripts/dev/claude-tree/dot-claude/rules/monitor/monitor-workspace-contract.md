---
paths:
  - "monitor/**"
  - "monitor/src/**/KEYS*"
  - "monitor/src/**/KEYS*/**"
  - "monitor/src/rabbitmq*"
  - "monitor/src/rabbitmq*/**"
  - "monitor/src/stats*"
  - "monitor/src/stats*/**"
---
# Monitor-Only Workspace Rule

Workspace guardrails for monitor-only code changes and RabbitMQ contract

- Do **not** apply `HPCPerfStats/hpcperfstats/cursor-rules/` for default monitor-only work. When the user explicitly authorizes edits outside `HPCPerfStats/monitor/`, follow **out-of-monitor-hpcperfstats-rules** (those `.mdc` files become mandatory for that work).
- Make code changes only under `HPCPerfStats/monitor/` (primarily `HPCPerfStats/monitor/src/` for C sources).
- You may analyze files outside `HPCPerfStats/monitor/` when needed to understand interfaces, behavior, or integration points.
- Do not modify non-monitor code unless the user explicitly overrides this rule in the current chat.
- **Dual workspace exception:** when `<workspace_root>/.cursor/workspace-profile` exists and its first word is `dual`, the workspace is set up for both container and monitor work, so the edit-scope bullets above apply only to edits under `HPCPerfStats/monitor/`. Non-monitor edits need no per-chat override and follow `HPCPerfStats/hpcperfstats/cursor-rules/` (the workspace `.cursor/rules`) per **out-of-monitor-hpcperfstats-rules**. The integration context, message contract, and change-validation sections below still apply to every monitor emit change, including when the same task also edits `listend.py`.

## Integration Context

- The monitor is C-only (no C++ sources or C++ compiler required for the daemon).
- The monitor C program writes host statistics and publishes payloads to RabbitMQ.
- RabbitMQ service topology is defined in `HPCPerfStats/docker-compose.yaml`.
- Downstream ingestion is performed by `HPCPerfStats/hpcperfstats/listend.py` and then the pipeline/app stack.

## Message Contract (Source of Truth: listend.py)

- Treat `HPCPerfStats/hpcperfstats/listend.py` as the canonical consumer contract for monitor output.
- Monitor payloads must be UTF-8 decodable text and follow one of these shapes:
  - Schema/rotation message: starts with `$`; must include a line where split fields identify host (consumer expects host from the second line, second token).
  - Stats sample message: whitespace-separated fields where host is the 3rd token (`<timestamp> <jobid> <host> ...`).
- Host extraction must remain stable because consumer writes to `archive_dir/<host>/current`.
- `$` messages trigger rotation semantics on the consumer side; non-`$` messages append to the active `current` file.
- **Two-tier samples** (when `enable_slow_tier 1`): rows may include `@fast` or `@full` after the device field; schema lines may include `,R=S` on slow keys. `$`/schema payloads remain **full** always (**monitor-collect-tier-gating**). Coordinate consumer deploy with **monitor-consumer-schema-migration**.

## Change Validation Expectation

- For monitor-side message format changes, validate compatibility against `listend.py` parsing logic before finalizing edits.
- If a monitor change would require consumer changes, produce a **secondary consumer plan** (what + why) per **monitor-consumer-side-plan** — do not only mention a vague “contract break.”

## Precedence and overrides

- This rule **does not** grant permission to edit `HPCPerfStats/hpcperfstats/listend.py` or other non-monitor code; those edits still require an **explicit user override in the current chat** (see first bullet list above).
- If the user explicitly authorizes a given path or repo area in the current message, follow that authorization for that turn and apply **out-of-monitor-hpcperfstats-rules** for implementation and verification in those areas.
