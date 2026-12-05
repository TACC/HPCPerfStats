"""Plan-file checks for writes to ``.plans/*.plan.md``.

``plan_write_issues(rel_path, new_text)`` returns one message per problem (empty = the write may
proceed); ``hpc_claude_hooks.py pre-edit`` denies the write with them. stdlib only, system
python3 3.9. The checks and the functions that run them:

- template sections (``PLAN_CONTENT_SECTIONS`` / ``plan_content_issues``; the
  rules/docs heading is ``## 5. Rules / docs sync``);
- closing todo order (``PLAN_CLOSING_TODO_ORDER`` / ``closing_todo_order_issues``), plus
  ``post-implementation-review`` as the last todo;
- sync_timedb todo ids (``sync_timedb_plan_todo_issues``), triggered only by sync_timedb paths
  named in the Implementation section or on ``Target File`` lines, not by mentions;
- operator discovery shape (``operator_discovery_issues`` and
  ``_validate_pending_commands_subsection``: status, findings, labels, one block per service,
  exec/run/logs only, no host ``cd``, no ``--tail``/``--since`` before grep, logs piped to grep,
  no heredoc python through exec, no hardcoded data roots, ``conf_parser`` getters);
- no operator commands outside that section (``operator_commands_outside_discovery_issues``).
"""

from __future__ import annotations

import re

PLAN_PATH_RE = re.compile(r"^\.plans/[^/]+\.plan\.md$")
SKILL = "operator-commands skill"

PLAN_CONTENT_SECTIONS = (
  (re.compile(r"^##\s*Plan disk file", re.I | re.M), "## Plan disk file (authority - chat does not count)"),
  (re.compile(r"^##\s*Operator discovery", re.I | re.M), "## Operator discovery"),
  (re.compile(r"^##\s*(?:\d+\.\s*)?Problem and facts", re.I | re.M), "## 1. Problem and facts"),
  (re.compile(r"^##\s*(?:\d+\.\s*)?Approach", re.I | re.M), "## 2. Approach"),
  (re.compile(r"^##\s*(?:\d+\.\s*)?Testing", re.I | re.M), "## 3. Testing"),
  (
    re.compile(r"^##\s*(?:\d+\.\s*)?(?:Implementation|Implementation touch list)", re.I | re.M),
    "## 4. Implementation",
  ),
  (re.compile(r"^##\s*(?:\d+\.\s*)?Rules\s*/\s*docs sync", re.I | re.M), "## 5. Rules / docs sync"),
  (re.compile(r"^##\s*Final code review", re.I | re.M), "## Final code review (mandatory before implementation close)"),
  (re.compile(r"^##\s*Post-implementation review", re.I | re.M), "## Post-implementation review (required before close)"),
  (re.compile(r"id:\s*code-cleanup\b", re.I), "code-cleanup todo"),
  (re.compile(r"id:\s*git-hooks-pre-close\b", re.I), "git-hooks-pre-close todo"),
  (re.compile(r"id:\s*post-implementation-review\b", re.I), "post-implementation-review todo"),
)
PLAN_CLOSING_TODO_ORDER = ("code-cleanup", "git-hooks-pre-close", "post-implementation-review")
TODO_ID_RE = re.compile(r"^\s*-\s*id:\s*([\w.-]+)", re.M)

SYNC_TIMEDB_PLAN_MARKERS = ("sync_timedb", "sync-timedb", "day-close", "day_close", "chunk_gate")
PATH_TOKEN_RE = re.compile(r"[\w.{},*-]*(?:/[\w.{},*-]+)+|[\w-]+\.(?:py|sh|md|sql|toml|ya?ml|ini|json)\b")
SYNC_TIMEDB_PLAN_BATTERY_TODO_RE = re.compile(
  r"id:\s*(?:run-full-battery|regression-battery-script|cross-plan-regression-battery)\b", re.I
)
SYNC_TIMEDB_PLAN_VERIFY_TODO_RE = re.compile(
  r"id:\s*(?:operator-stall-verify-doc|operator-stall-verify|tiered-verify)\b", re.I
)

OPERATOR_DISCOVERY_STATUS_RE = re.compile(r"\*\*Status:\*\*\s*`?(not needed|in progress|complete)`?", re.I)
COMPOSE_FLAGS = r"(?:(?:-p|--project-name|-f|--file)\s+\S+\s+)*"
COMPOSE_SUBCMD_RE = re.compile(
  r"(?:docker(?:-compose)?\s+compose|(?:docker|podman)-compose)\s+" + COMPOSE_FLAGS + r"(exec|run|logs)\b",
  re.I,
)
COMPOSE_LOGS_RE = re.compile(
  r"(?:docker(?:-compose)?\s+(?:compose\s+)?|(?:docker|podman)-compose\s+)" + COMPOSE_FLAGS + r"logs\b",
  re.I,
)
COMPOSE_LOGS_LINE_RE = re.compile(
  r"docker(?:-compose)?\s+(?:compose\s+)?.*\blogs\b|(?:docker|podman)-compose\s+.*\blogs\b", re.I
)
TAIL_SINCE_RE = re.compile(r"--tail(?:=|\s)|--since(?:=|\s)", re.I)
GREP_PIPE_RE = re.compile(r"\|\s*grep\b", re.I)
HEREDOC_PY_RE = re.compile(r"python3?\s+-?\s*<<", re.I)
DATA_ROOT_RE = re.compile(r"/(?:hpcperfstats|opt/hpcperfstats_data)(?:/|\b)", re.I)
CONF_PARSER_RE = re.compile(r"conf_parser|get_archive_dir_path|get_daily_archive_dir_path|get_accounting_path", re.I)
RAW_CONFIG_KEYS_RE = re.compile(r"hpcperfstats\.ini|archive_dir|daily_archive_dir|acct_path", re.I)
BASH_FENCE_RE = re.compile(r"```bash\s*\n(.*?)```", re.S | re.I)


def plan_write_issues(rel_path: str, new_text: str) -> list:
  """Problems with the proposed content of a live plan; [] for non-plan paths or a clean plan."""
  rel = str(rel_path or "").replace("\\", "/")
  while rel.startswith("./"):
    rel = rel[2:]
  if not PLAN_PATH_RE.match(rel):
    return []
  text = new_text or ""
  if not text.strip():
    return [f"{rel_path}: plan is empty"]
  issues = [f"missing plan section: {label} (PLAN_TEMPLATE.md)" for rx, label in PLAN_CONTENT_SECTIONS if not rx.search(text)]
  issues += operator_discovery_issues(text)
  issues += sync_timedb_plan_todo_issues(text)
  issues += closing_todo_order_issues(text)
  return issues


def h2_section(text: str, heading_re: str) -> str:
  """Body under the first ``##`` heading matching ``heading_re`` up to the next ``##``."""
  match = re.search(r"^##\s*" + heading_re + r".*$", text or "", re.I | re.M)
  if not match:
    return ""
  rest = text[match.end() :]
  nxt = re.search(r"^##\s", rest, re.M)
  return rest[: nxt.start()] if nxt else rest


def h3_section(body: str, heading: str) -> str:
  """Body under ``### <heading>`` up to the next ``###`` heading ("" when absent)."""
  match = re.search(rf"^###\s*{re.escape(heading)}\b.*$", body or "", re.I | re.M)
  if not match:
    return ""
  rest = body[match.end() :]
  nxt = re.search(r"^###\s", rest, re.M)
  return rest[: nxt.start()] if nxt else rest


def frontmatter(text: str) -> str:
  """YAML frontmatter between the leading ``---`` lines ("" when absent)."""
  match = re.match(r"---\s*\n(.*?)\n---\s*(?:\n|$)", text or "", re.S)
  return match.group(1) if match else ""


def closing_todo_order_issues(text: str) -> list:
  """Closing todos in ``PLAN_CLOSING_TODO_ORDER`` and ``post-implementation-review`` last."""
  ids = TODO_ID_RE.findall(frontmatter(text) or text)
  if not all(t in ids for t in PLAN_CLOSING_TODO_ORDER):
    return []
  issues = []
  positions = [ids.index(t) for t in PLAN_CLOSING_TODO_ORDER]
  if positions != sorted(positions):
    issues.append(
      "closing todos out of order: need " + " -> ".join(PLAN_CLOSING_TODO_ORDER) + " (plan-completion-gate)"
    )
  if ids[-1] != "post-implementation-review":
    issues.append(f"post-implementation-review must be the last todo (last is {ids[-1]}; plan-completion-gate)")
  return issues


def planned_paths(text: str) -> list:
  """Path tokens in the Implementation section and on ``Target File`` lines, minus ``test_runs/`` run artifacts."""
  scope = h2_section(text, r"(?:\d+\.\s*)?Implementation")
  scope += "\n" + "\n".join(line for line in (text or "").splitlines() if re.search(r"Target File", line, re.I))
  return [p for p in PATH_TOKEN_RE.findall(scope) if "test_runs/" not in p]


def plan_touches_sync_timedb(text: str) -> bool:
  """True when the plan's planned edits name a sync_timedb path."""
  return any(m in p.lower() for p in planned_paths(text) for m in SYNC_TIMEDB_PLAN_MARKERS)


def sync_timedb_plan_todo_issues(text: str) -> list:
  """Battery and operator-verify todo ids a plan editing sync_timedb paths must carry."""
  if not plan_touches_sync_timedb(text):
    return []
  issues = []
  if not SYNC_TIMEDB_PLAN_BATTERY_TODO_RE.search(text):
    issues.append(
      "plan edits sync_timedb paths (Implementation / Target File): todos need run-full-battery "
      "or regression-battery-script (sync-timedb-change-regression-gate)"
    )
  if not SYNC_TIMEDB_PLAN_VERIFY_TODO_RE.search(text):
    issues.append(
      "plan edits sync_timedb paths (Implementation / Target File): todos need "
      "operator-stall-verify-doc (docs/how-to/operate/verify-sync-timedb.md; "
      "sync-timedb-change-regression-gate)"
    )
  return issues


def operator_discovery_issues(text: str) -> list:
  """Shape of ``## Operator discovery`` plus operator blocks placed outside it."""
  if not re.search(r"^##\s*Operator discovery\b", text or "", re.I | re.M):
    return []
  section = h2_section(text, r"Operator discovery\b")
  match = OPERATOR_DISCOVERY_STATUS_RE.search(section)
  if not match:
    return ["Operator discovery: needs **Status:** `not needed` | `in progress` | `complete`"]
  status = match.group(1).lower()
  has_pending = bool(re.search(r"^###\s*Pending commands\b", section, re.I | re.M))
  pending = h3_section(section, "Pending commands")
  pending_has_bash = bool(re.search(r"```bash\b", pending, re.I))
  issues = []
  if status == "not needed" and pending_has_bash:
    issues.append("Operator discovery: Status `not needed` but ### Pending commands has bash blocks")
  if status != "not needed" and not re.search(r"^###\s*Completed findings\b", section, re.I | re.M):
    issues.append(f"Operator discovery: Status `{status}` needs ### Completed findings")
  if status == "in progress":
    if not has_pending:
      issues.append("Operator discovery: Status `in progress` needs ### Pending commands")
    else:
      issues += pending_commands_issues(pending)
  if status == "complete" and pending_has_bash:
    issues.append("Operator discovery: Status `complete` but ### Pending commands still has bash blocks")
  return issues + operator_commands_outside_discovery_issues(text)


def _service_label(section: str) -> str:
  match = re.match(r"####\s*(\S+)", section)
  token = match.group(1).rstrip("-") if match else "?"
  return re.split(r"\s+|--", token, maxsplit=1)[0]


def pending_commands_issues(pending: str) -> list:
  """Content checks on ### Pending commands (one fenced block per labeled service)."""
  if not pending.strip():
    return ["Operator discovery: ### Pending commands is empty while Status is `in progress`"]
  sections = [s.strip() for s in re.split(r"(?=^####\s+\S)", pending, flags=re.M) if s.strip().startswith("####")]
  if not sections:
    return [f"Operator discovery: ### Pending commands needs `#### <service> - <what to paste>` labels ({SKILL})"]
  issues = []
  counts = {}
  for section in sections:
    service = _service_label(section)
    counts[service] = counts.get(service, 0) + 1
    block = BASH_FENCE_RE.search(section)
    if not block:
      issues.append(f"Operator discovery: #### {service} has no fenced bash block")
      continue
    issues += [f"Operator discovery: #### {service} {msg} ({SKILL})" for msg in service_block_issues(block.group(1))]
  issues += [
    f"Operator discovery: #### {s} appears {n} times; combine into one block per service ({SKILL})"
    for s, n in counts.items()
    if n > 1
  ]
  return issues


def service_block_issues(body: str) -> list:
  """Anti-patterns in one service's bash block (message tails without the service prefix)."""
  if not COMPOSE_SUBCMD_RE.search(body):
    return ["must use docker compose / podman-compose exec|run|logs (-p/-f allowed before the subcommand)"]
  issues = []
  lines = [ln.strip() for ln in body.splitlines() if ln.strip() and not ln.strip().startswith("#")]
  if any(re.match(r"cd\s+", ln) and not COMPOSE_SUBCMD_RE.search(ln) for ln in lines):
    issues.append("must not use a host `cd` before the compose command")
  for line in lines:
    if not COMPOSE_LOGS_LINE_RE.search(line):
      continue
    flag, grep = TAIL_SINCE_RE.search(line), GREP_PIPE_RE.search(line)
    if flag and (not grep or flag.start() < grep.start()):
      issues.append("must not use --tail/--since on compose logs before grep")
      break
  if COMPOSE_LOGS_RE.search(body) and not re.search(r"\bgrep\b", body, re.I):
    issues.append("compose logs must pipe to grep (no unfiltered firehose)")
  if HEREDOC_PY_RE.search(body) and re.search(r"\bexec\b", body, re.I):
    issues.append("must not pipe a heredoc into python3 through compose exec")
  has_conf_parser = bool(CONF_PARSER_RE.search(body))
  if DATA_ROOT_RE.search(body) and not has_conf_parser:
    issues.append("must not hardcode /hpcperfstats/ or /opt/hpcperfstats_data/ data roots without conf_parser getters")
  if re.search(r"\bConfigParser\b", body) and RAW_CONFIG_KEYS_RE.search(body) and not has_conf_parser:
    issues.append("must use hpcperfstats.dbload.lib.conf_parser getters, not raw ConfigParser")
  return issues


def operator_commands_outside_discovery_issues(text: str) -> list:
  """Compose exec/run/logs bash blocks anywhere but ``## Operator discovery``."""
  match = re.search(r"^##\s*Operator discovery\b.*$", text or "", re.I | re.M)
  if not match:
    return []
  rest = text[match.end() :]
  nxt = re.search(r"^##\s", rest, re.M)
  end = match.end() + nxt.start() if nxt else len(text)
  outside = text[: match.start()] + text[end:]
  for block in BASH_FENCE_RE.findall(outside):
    if COMPOSE_SUBCMD_RE.search(block):
      line = next((ln.strip() for ln in block.splitlines() if COMPOSE_SUBCMD_RE.search(ln)), block.strip())
      return [
        f"operator command outside ## Operator discovery -> ### Pending commands: `{line[:80]}` ({SKILL})"
      ]
  return []
