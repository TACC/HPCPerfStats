#!/usr/bin/env python3
"""isolated-push: run pre-push hooks without stashing the shared working tree.

Why: pre-commit's pre-push stage stashes *every* unstaged change in the
checkout while its hooks run (monitor builds, vulture, frontend typecheck:
minutes) and restores them afterwards. In a checkout shared by several
sessions/editors an edit saved in that window can be rolled back, and if the
push is killed (tool timeout, Ctrl-C, SIGKILL) the restore never happens: the
work is left only in ~/.cache/pre-commit/patch*, and other sessions' edits
are lost from the checkout.

How: `install` puts this wrapper at .git/hooks/pre-push and keeps pre-commit's
generated stub as pre-push.stock. On push, for every ref being pushed, the
stock stub runs inside a private slot worktree (the same flock'd
`.<repo>-commit-N` slots as git isolated-commit, so `../.venv`, `../.build`
and warm caches work) checked out at exactly the commit being pushed. That
tree has no unstaged changes, so pre-commit has nothing to stash, and the
hooks check the pushed content instead of whatever happens to be in the
working tree. The shared checkout is only read.

Usage:
  isolated_push.py install [REPO]   install/refresh the wrapper (idempotent;
                                    also repairs a later `pre-commit install`
                                    that overwrote it)
  isolated_push.py status [REPO]    print installed|stock|none
  isolated_push.py hook REMOTE URL  (called by .git/hooks/pre-push; refs on
                                    stdin)
Env: ISOLATED_PUSH_INNER=1 marks the run inside the slot (execs the stock stub
directly).

Attributes:
  HERE: Real directory of this script; the wrapper runs the copy found here.
  MARKER: Text that identifies the wrapper inside a hook file.
  ZERO: All-zero object id git sends for a deleted ref.
  WRAPPER: Shell script installed as .git/hooks/pre-push.
  _GIT_LOCATION_ENV: Variables git exports to hooks that pin
    repo/worktree/index; they must not leak into the slot.
"""

from __future__ import annotations

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)
import isolated_commit as ic  # noqa: E402  (slots, git helper)

MARKER = "isolated_push.py"
ZERO = "0" * 40
WRAPPER = f"""#!/bin/sh
# {MARKER} wrapper: runs pre-commit's pre-push hooks in a private worktree so the shared
# checkout is never stashed. Real stub: pre-push.stock. Reinstall: python3 {os.path.join(HERE, MARKER)} install
exec python3 {os.path.join(HERE, MARKER)} hook "$@"
"""
_GIT_LOCATION_ENV = (
  "GIT_DIR",
  "GIT_WORK_TREE",
  "GIT_INDEX_FILE",
  "GIT_COMMON_DIR",
  "GIT_PREFIX",
  "GIT_OBJECT_DIRECTORY",
  "GIT_ALTERNATE_OBJECT_DIRECTORIES",
  "GIT_NAMESPACE",
  "GIT_CEILING_DIRECTORIES",
)


def say(msg: str) -> None:
  """Print one progress or error line, prefixed with the tool name, to stderr.

  Args:
    msg (str): Message text without the ``isolated-push:`` prefix.

  Returns:
    None

  Examples:
    >>> say("installed .git/hooks/pre-push")
  """
  print(f"isolated-push: {msg}", file=sys.stderr, flush=True)


def hooks_dir(top: str) -> str:
  """Resolve the repository's hooks directory (honors core.hooksPath).

  Args:
    top (str): Checkout root.

  Returns:
    str: Absolute path of the hooks directory.

  Examples:
    >>> hooks_dir("/work/repo")  # doctest: +SKIP
    '/work/repo/.git/hooks'
  """
  return ic.git(
    "rev-parse", "--path-format=absolute", "--git-path", "hooks", cwd=top
  )


def state(top: str) -> str:
  """Classify the installed pre-push hook.

  Args:
    top (str): Checkout root.

  Returns:
    str: ``"installed"`` (wrapper in place), ``"stock"`` (an executable
    pre-push hook that would stash), or ``"none"`` (no executable or
    readable pre-push hook).

  Examples:
    >>> state("/work/repo")  # doctest: +SKIP
    'installed'
  """
  p = os.path.join(hooks_dir(top), "pre-push")
  if not os.access(p, os.X_OK):
    return "none"
  try:
    with open(p, errors="replace") as f:
      body = f.read()
  except OSError:
    return "none"
  return "installed" if MARKER in body else "stock"


def _read_text(path: str) -> str:
  """Read a hook file as text, replacing undecodable bytes.

  Args:
    path (str): File to read.

  Returns:
    str: The whole file content.

  Examples:
    >>> _read_text("/work/repo/.git/hooks/pre-push")  # doctest: +SKIP
    '#!/bin/sh\\n# isolated_push.py wrapper: ...'
  """
  with open(path, errors="replace") as f:
    return f.read()


def install(top: str) -> None:
  """Install the wrapper as pre-push, keeping the stub as pre-push.stock.

  Idempotent: a wrapper already in place is rewritten and the stock stub
  kept. A pre-push.legacy copy of the wrapper (left when ``pre-commit
  install`` moved it aside) is deleted, and a fresh pre-commit stub at
  pre-push becomes the new pre-push.stock.

  Args:
    top (str): Checkout root.

  Returns:
    None

  Raises:
    ic.Fail: When there is no executable pre-push.stock to wrap.

  Examples:
    >>> install("/work/repo")  # doctest: +SKIP
  """
  hd = hooks_dir(top)
  hook, stock, legacy = (
    os.path.join(hd, n)
    for n in ("pre-push", "pre-push.stock", "pre-push.legacy")
  )
  if os.path.exists(legacy) and MARKER in _read_text(legacy):
    os.unlink(legacy)
  if os.path.exists(hook) and MARKER not in _read_text(hook):
    os.replace(hook, stock)
  if not os.access(stock, os.X_OK):
    raise ic.Fail(
      f"no pre-push stub to wrap ({stock}); run `pre-commit install "
      "--hook-type pre-push` first, then install again"
    )
  tmp = hook + ".tmp"
  with open(tmp, "w") as f:
    f.write(WRAPPER)
  os.chmod(tmp, 0o755)  # noqa: S103  (git runs hooks only if executable)
  os.replace(tmp, hook)
  say(f"installed {hook} (stock stub: {stock})")


def clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
  """Copy the environment without git location variables, plus extras.

  Args:
    extra (dict[str, str] | None): Variables to add after filtering, or None.

  Returns:
    dict[str, str]: ``os.environ`` minus ``_GIT_LOCATION_ENV``, updated with
    ``extra``.

  Examples:
    >>> "GIT_DIR" in clean_env({"ISOLATED_PUSH_INNER": "1"})
    False
    >>> clean_env({"ISOLATED_PUSH_INNER": "1"})["ISOLATED_PUSH_INNER"]
    '1'
  """
  env = {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_ENV}
  env.update(extra or {})
  return env


def hook(argv: list[str]) -> int:
  """Run the stock pre-push stub in a slot at each pushed commit.

  Reads git's pre-push ref lines from stdin, skips deletions, and for each
  pushed commit prepares a slot at that commit and runs pre-push.stock there
  with a clean environment and ``ISOLATED_PUSH_INNER=1``.

  Args:
    argv (list[str]): Hook arguments from git (remote name and URL).

  Returns:
    int: 0 when every stub run passed (or nothing to check), otherwise the
    first failing exit status.

  Raises:
    ic.Fail: When run inside its own slot (pre-push.stock is the wrapper) or
      pre-push.stock is missing.

  Examples:
    >>> hook(["origin", "git@example.org:org/repo.git"])  # doctest: +SKIP
    0
  """
  if os.environ.get("ISOLATED_PUSH_INNER") == "1":
    raise ic.Fail(
      "wrapper re-entered inside its own slot; pre-push.stock is not the "
      "pre-commit stub. Re-run `isolated_push.py install`."
    )
  env = clean_env()
  os.environ.clear()
  os.environ.update(env)
  top = os.path.realpath(
    ic.git("rev-parse", "--show-toplevel", cwd=os.getcwd())
  )
  common = ic.git(
    "rev-parse", "--path-format=absolute", "--git-common-dir", cwd=top
  )
  stock = os.path.join(hooks_dir(top), "pre-push.stock")
  if not os.access(stock, os.X_OK):
    raise ic.Fail(
      f"{stock} missing; run `python3 {os.path.join(HERE, MARKER)} install`"
    )
  lines = [ln for ln in sys.stdin.read().splitlines() if ln.strip()]
  todo = []
  for ln in lines:
    parts = ln.split()
    if len(parts) == 4 and parts[1] != ZERO:
      todo.append((parts[1], ln))
  if not todo:
    return 0
  # main worktree (for isolated-commit.link)
  main = os.path.realpath(os.path.dirname(common))
  link_top = main if os.path.isdir(main) else top
  slots_cfg = ic.git(
    "config", "--get", "isolated-commit.slots", cwd=top, check=False
  )
  n = int((slots_cfg.stdout or "3").strip() or 3)
  with ic.acquire_slot(link_top, common, n) as slot:
    for sha, ln in todo:
      ic.prepare_slot(link_top, slot, sha)
      say(
        f"pre-push hooks for {sha[:12]} in {slot} (shared checkout untouched)"
      )
      r = subprocess.run(
        [stock, *argv],
        cwd=slot,
        input=ln + "\n",
        text=True,
        env=clean_env({"ISOLATED_PUSH_INNER": "1"}),
      )
      if r.returncode != 0:
        say(
          f"pre-push hooks failed (exit {r.returncode}) for {sha[:12]}; "
          f"push refused. Inspect: {slot}"
        )
        return r.returncode
  return 0


def main() -> None:
  """Dispatch the install, status and hook subcommands and exit.

  Exits 0 on success, 1 on ``ic.Fail``, 2 on usage errors, or the hook's
  failing status.

  Returns:
    None: The process always exits through ``sys.exit``.

  Examples:
    >>> main()  # doctest: +SKIP
  """
  args = sys.argv[1:]
  try:
    if not args or args[0] in ("-h", "--help"):
      print(__doc__)
      sys.exit(0 if args else 2)
    cmd, rest = args[0], args[1:]
    if cmd == "hook":
      sys.exit(hook(rest))
    if cmd in ("install", "status"):
      top = os.path.realpath(
        ic.git(
          "rev-parse", "--show-toplevel", cwd=rest[0] if rest else os.getcwd()
        )
      )
      if cmd == "install":
        install(top)
      else:
        print(state(top))
      sys.exit(0)
    print(__doc__, file=sys.stderr)
    sys.exit(2)
  except ic.Fail as e:
    say(f"FAILED: {e}")
    sys.exit(1)


if __name__ == "__main__":
  main()
