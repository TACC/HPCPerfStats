"""Stop gate: a ``## Waiting on`` run/paste request must print its block in the same message.

The user cannot find blocks in earlier messages (2026-12-15): ``hook_stop.waiting_on_issues``
rejects a ``- you:`` bullet that asks to run, paste or execute something when the message has
no shell fence, and any ``- you:`` bullet that points at an earlier or previous message.
"""

from __future__ import annotations

import sys
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CHECKOUT / ".claude" / "hooks"))

import hook_stop  # noqa: E402

FENCE = "```bash\npodman-compose -p hpcperfstats ps\n```\n"


def test_run_bullet_without_any_block_is_rejected() -> None:
  text = "Status.\n\n## Waiting on\n- you: run the round-6 census block and paste it.\n"
  issues = hook_stop.waiting_on_issues(text)
  assert issues and "round-6 census block" in issues[0]


def test_run_bullet_with_block_in_same_message_passes() -> None:
  text = (
    "Run this:\n\n"
    + FENCE
    + "\n## Waiting on\n- you: run the block above and paste it.\n"
  )
  assert hook_stop.waiting_on_issues(text) == []


def test_pointer_to_earlier_message_is_rejected_even_with_a_block() -> None:
  text = (
    FENCE
    + "\n## Waiting on\n- you: run Block 2 from my previous message and paste the output.\n"
  )
  issues = hook_stop.waiting_on_issues(text)
  assert issues and "previous message" in issues[0]


def test_non_run_bullets_and_running_items_pass() -> None:
  text = (
    "## Waiting on\n"
    "- you: tell me whether to push 74864e29.\n"
    "- running: Group 6 (the day_close fix).\n"
  )
  assert hook_stop.waiting_on_issues(text) == []


def test_only_the_waiting_on_section_is_checked() -> None:
  text = (
    "Earlier I asked you to run the census block from my previous message.\n\n"
    "## Waiting on\n- running: Group 6.\n\n## Other\n- you: run it later.\n"
  )
  assert hook_stop.waiting_on_issues(text) == []


def test_run_stop_blocks_on_waiting_on_issue(tmp_path: Path) -> None:
  payload = {
    "session_id": "waiting-on-test",
    "last_assistant_message": "## Waiting on\n- you: run the census block.\n",
  }
  out = hook_stop.run_stop(payload, tmp_path)
  assert out is not None and "census block" in str(out)
