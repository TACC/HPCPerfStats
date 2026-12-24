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

- Do not apply the container rules (`.claude/rules/`, outside `.claude/rules/monitor/`) for default monitor-only work. When the user explicitly authorizes edits outside `HPCPerfStats/monitor/`, a container agent makes them under the container rules (*One agent per stack* below); the monitor agent never loads those rules.
- Make code changes only under `HPCPerfStats/monitor/` (primarily `HPCPerfStats/monitor/src/` for C sources).
- You may analyze files outside `HPCPerfStats/monitor/` when needed to understand interfaces, behavior, or integration points.
- Do not modify non-monitor code unless the user explicitly overrides this rule in the current chat.
- Dual workspace exception: when `HPCPERFSTATS_AGENT_PROFILE` is `dual` (`.claude/settings.local.json` `env`), the workspace is set up for both container and monitor work, so the edit-scope bullets above apply only to edits under `HPCPerfStats/monitor/`. Non-monitor edits need no per-chat override and follow `.claude/rules/` (the container rules) per `workspace-guardrails.md`, made by a container agent, never by the monitor agent. The integration context, message contract, and change-validation sections below still apply to every monitor emit change, including when the same task also edits `listend.py`.

## One agent per stack

Monitor work runs only in the `monitor` agent (`.claude/agents/monitor.md`, `subagent_type: "monitor"`); the law, the briefs and the edit-gate enforcement are in `workspace-guardrails.md` -> *One agent per stack*. For the monitor agent:

- It works under the shared rules (`.claude/rules/shared/`, general laws for both stacks, Read first) and `.claude/rules/monitor/`. It starts without `CLAUDE.md` and without any container rule, follows the monitor copies of the container laws (`agent-discipline-core.md`, `plan-completion-gate.md`, `every-error-regression-test.md` in this tree), and never Reads a container rule: loading one ends its monitor work (the edit gate then denies its monitor edits). Container rules that Claude Code attaches only because it read a neutral file (`.plans/`, `.unlazy/`, `.claude/`, `CLAUDE.local.md`, `docs/plans/PLAN_TEMPLATE.md`) are not its rules: it disregards them and follows the monitor copies. The edit gate does not count those loads; a Read of a container rule, or a load triggered by a container file, still ends its monitor work.
- It edits nothing outside `HPCPerfStats/monitor/` (live plans and unlazy scopes excepted), in every profile. A needed consumer change goes back to the session as the consumer plan in `monitor-consumer-side-plan.md`, and a container agent implements it.
- It inspects container code read-only with Bash (`grep -n`, `sed -n`), never with the Read tool, which would auto-load container rules; the consumer facts it needs from `listend.py` should come in its brief.
- It closes with the monitor close sequence (`plan-completion-gate.md` in this tree) and reports the shared and monitor rules it loaded, its tests and its review to the session.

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
- Every published body ends with exactly one `%spool v=1 ...` line (send-time spool headroom); the first line stays the sample header or `$`.
- Host extraction must remain stable because consumer writes to `archive_dir/<host>/current`.
- `$` messages trigger rotation semantics on the consumer side; non-`$` messages append to the active `current` file.
- Two-tier samples (when `enable_slow_tier 1`): rows may include `@fast` or `@full` after the device field; schema lines may include `,R=S` on slow keys. `$`/schema payloads remain full always (monitor-collect-tier-gating). Coordinate consumer deploy with monitor-consumer-schema-migration.

## Change Validation Expectation

- For monitor-side message format changes, validate compatibility against `listend.py` parsing logic before finalizing edits.
- If a monitor change would require consumer changes, produce a secondary consumer plan (what + why) per monitor-consumer-side-plan - do not only mention a vague "contract break."

## Precedence and overrides

- This rule does not grant permission to edit `HPCPerfStats/hpcperfstats/listend.py` or other non-monitor code; those edits still require an explicit user override in the current chat (see first bullet list above).
- If the user explicitly authorizes a given path or repo area in the current message, a container agent does that work under the container rules; the monitor agent reports what it needs and stays in `monitor/`.
