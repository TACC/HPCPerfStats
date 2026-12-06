#!/usr/bin/env python3
"""git isolated-commit: commit chosen paths without touching the shared tree.

Why: pre-commit stashes *every* unstaged change in the checkout while its hooks
run and puts it back afterwards. When several agents/editors share one
checkout, an edit saved during that window can conflict with the restore and
be rolled back or lost. This helper never stashes, checks out or resets files
in the shared checkout.

How:
  1. Snapshot: a throwaway index (GIT_INDEX_FILE) = HEAD + the named paths read
     from the working tree. The shared index and files are only read.
  2. Commit in a private slot worktree (<parent>/.<repo>-commit-<N>, a detached
     worktree that sits next to the checkout so hooks resolving `../.venv`,
     `../.build` keep working). The real `git commit` and its hooks run there;
     nothing of anyone else is unstaged there, so pre-commit has nothing to
     stash. Slots are reused (flock), so builds/caches stay warm.
     Hook auto-fixes (ruff --fix/format) are copied back to the shared file
     only if that file still matches the snapshot, then the commit is retried
     once.
  3. Publish: under the optional session git lock (see Lock module below) the
     branch is advanced with a compare-and-swap `update-ref`. If another commit
     landed meanwhile and touched none of our paths, our change is replayed
     onto it (no hook re-run); overlapping paths abort.
  4. The shared index entries of exactly those paths are refreshed to the new
     HEAD (`git reset -q -- <paths>`, index only). Other staged/unstaged work
     is untouched.

Usage: git isolated-commit -m MSG [-m MSG2] [-F FILE] [--dry-run] -- PATH...
Config (git config, optional):
  isolated-commit.link        repeatable; checkout-relative path symlinked from
                              the shared checkout into each slot when missing
                              there (e.g. hpcperfstats/site/frontend/node_modules)
  isolated-commit.slots       number of slots (default 3)
  isolated-commit.lockmodule  path to the session lock module (.py file);
                              the env var HPC_ISOLATED_COMMIT_LOCKMODULE wins
                              over it. A relative path is taken from the
                              checkout root; `~` is expanded.
Lock module: a Python file providing Valkey(), find_claude_pid(),
  sid_for_pid(v, pid), store(v) and owner(v, sid) (the recall session-presence
  API). Its directory is put on sys.path so its sibling imports work. When the
  setting is unset, the file is missing or it fails to import, one WARNING line
  is printed and publishing relies on the compare-and-swap alone, which still
  protects HEAD.
Exit: 0 committed (or dry-run passed), 1 failure (branch untouched unless
stated), 2 usage.

Attributes:
  SLOT_WAIT_S: Seconds to wait for a free commit slot before failing.
  LOCK_WAIT_S: Default seconds to wait for the session git lock.
  LOCKMODULE_CONFIG: git config key naming the session lock module path.
  LOCKMODULE_ENV: Environment variable naming the session lock module path;
    takes precedence over LOCKMODULE_CONFIG.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from types import ModuleType

SLOT_WAIT_S = 30 * 60
LOCK_WAIT_S = 10 * 60
LOCKMODULE_CONFIG = "isolated-commit.lockmodule"
LOCKMODULE_ENV = "HPC_ISOLATED_COMMIT_LOCKMODULE"


class Fail(Exception):
  """Expected failure of the helper, reported as one FAILED line and exit 1.

  Subclasses ``Exception`` without adding state; ``main`` catches it so the
  user sees the message instead of a traceback.

  Examples:
    >>> str(Fail("nothing to commit: the named paths match HEAD"))
    'nothing to commit: the named paths match HEAD'
  """


def git(
  *args: str,
  cwd: str,
  env: dict[str, str] | None = None,
  check: bool = True,
  capture: bool = True,
  stdin: str | None = None,
) -> str | subprocess.CompletedProcess[str]:
  """Run one git command in ``cwd`` and return its output or process result.

  Args:
    *args (str): git arguments after ``git`` (e.g. ``"rev-parse", "HEAD"``).
    cwd (str): Directory to run git in (checkout or slot).
    env (dict[str, str] | None): Full environment for git, or None to inherit
      the current one (used to point GIT_INDEX_FILE at a private index).
    check (bool): When True, a non-zero exit raises ``Fail`` and the stripped
      stdout string is returned; when False the CompletedProcess is returned
      whatever the exit status.
    capture (bool): Capture stdout/stderr; when False they go to the terminal.
    stdin (str | None): Text fed to git's stdin, or None for no input.

  Returns:
    str | subprocess.CompletedProcess[str]: The stripped stdout string when
    ``check`` and ``capture`` are both True; otherwise the CompletedProcess.

  Raises:
    Fail: When ``check`` is True and git exits non-zero.

  Examples:
    >>> git("rev-parse", "HEAD", cwd=".")  # doctest: +SKIP
    '3f2c1d0e9b8a7f6e5d4c3b2a1f0e9d8c7b6a5f4e'
  """
  r = subprocess.run(
    ["git", *args],
    cwd=cwd,
    env=env,
    text=True,
    input=stdin,
    stdout=subprocess.PIPE if capture else None,
    stderr=subprocess.PIPE if capture else None,
  )
  if check and r.returncode != 0:
    raise Fail(
      f"git {' '.join(args)} failed ({r.returncode}): "
      f"{(r.stderr or '').strip()}"
    )
  return r if not check else (r.stdout or "").strip() if capture else r


def say(msg: str) -> None:
  """Print one progress or error line, prefixed with the tool name, to stderr.

  Args:
    msg (str): Message text without the ``isolated-commit:`` prefix.

  Returns:
    None

  Examples:
    >>> say("2 path(s) on 3f2c1d0e9b8a: a.py, b.py")
  """
  print(f"isolated-commit: {msg}", file=sys.stderr, flush=True)


def blob_of(top: str, rel: str) -> str | None:
  """Hash the shared working-tree file as a git blob without storing it.

  A symlink hashes its target string, as git stores it.

  Args:
    top (str): Checkout root.
    rel (str): Checkout-relative path.

  Returns:
    str | None: The blob id, or None when the path does not exist.

  Examples:
    >>> blob_of("/work/HPCPerfStats", "README.md")  # doctest: +SKIP
    'e69de29bb2d1d6434b8b29ae775ad8c2e48c5391'
  """
  p = os.path.join(top, rel)
  if not os.path.lexists(p):
    return None
  if os.path.islink(p):
    return git("hash-object", "--stdin", cwd=top, stdin=os.readlink(p))
  return git("hash-object", "--", rel, cwd=top)


def tree_entries(
  top: str, tree: str, paths: list[str]
) -> dict[str, tuple[str, str]]:
  """List the mode and object id of each of ``paths`` present in a tree.

  Args:
    top (str): Checkout root (any directory of the repository).
    tree (str): Tree or commit id to read.
    paths (list[str]): Checkout-relative paths to look up; absent ones are
      left out of the result.

  Returns:
    dict[str, tuple[str, str]]: ``{path: (mode, object id)}`` for the paths
    found in ``tree``; empty when ``paths`` is empty.

  Examples:
    >>> tree_entries("/work/repo", "HEAD", ["a.py"])  # doctest: +SKIP
    {'a.py': ('100644', 'e69de29bb2d1d6434b8b29ae775ad8c2e48c5391')}
  """
  out = {}
  if not paths:
    return out
  r = git("ls-tree", "-r", "-z", tree, "--", *paths, cwd=top, check=False)
  for rec in (r.stdout or "").split("\0"):
    if not rec:
      continue
    meta, path = rec.split("\t", 1)
    mode, _typ, obj = meta.split()
    out[path] = (mode, obj)
  return out


def tmp_index_env(tmpdir: str, name: str) -> dict[str, str]:
  """Build an environment whose GIT_INDEX_FILE is a private index file.

  Args:
    tmpdir (str): Directory that holds the private index.
    name (str): File name of the index inside ``tmpdir``.

  Returns:
    dict[str, str]: Copy of ``os.environ`` with GIT_INDEX_FILE set.

  Examples:
    >>> tmp_index_env("/tmp/ic", "snap.index")["GIT_INDEX_FILE"]
    '/tmp/ic/snap.index'
  """
  env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tmpdir, name))
  return env


def slot_paths(top: str, n: int) -> list[str]:
  """Name the ``n`` slot worktree directories that sit next to the checkout.

  Args:
    top (str): Checkout root.
    n (int): Number of slots.

  Returns:
    list[str]: ``<parent>/.<repo>-commit-<i>`` for i in ``range(n)``.

  Examples:
    >>> slot_paths("/work/HPCPerfStats", 2)
    ['/work/.HPCPerfStats-commit-0', '/work/.HPCPerfStats-commit-1']
  """
  parent, base = os.path.dirname(top), os.path.basename(top)
  return [os.path.join(parent, f".{base}-commit-{i}") for i in range(n)]


@contextlib.contextmanager
def acquire_slot(
  top: str, common: str, n: int, wait_s: float = SLOT_WAIT_S
) -> Iterator[str]:
  """Hold an exclusive flock on the first free slot while the block runs.

  Lock files live in ``<git common dir>/isolated-commit/slot-<i>.lock``; one
  "waiting" line is printed when every slot is busy.

  Args:
    top (str): Checkout root (slots are its siblings).
    common (str): Absolute git common dir.
    n (int): Number of slots to try.
    wait_s (float): Seconds to wait for a free slot before failing.

  Yields:
    str: Path of the locked slot directory (it may not exist yet).

  Raises:
    Fail: When every slot stays busy for ``wait_s`` seconds.

  Examples:
    >>> with acquire_slot("/work/repo", "/work/repo/.git", 3) as slot:
    ...   print(slot)  # doctest: +SKIP
    /work/.repo-commit-0
  """
  lockdir = os.path.join(common, "isolated-commit")
  os.makedirs(lockdir, exist_ok=True)
  paths = slot_paths(top, n)
  deadline, told = time.time() + wait_s, False
  while True:
    for i, path in enumerate(paths):
      fd = os.open(
        os.path.join(lockdir, f"slot-{i}.lock"), os.O_RDWR | os.O_CREAT, 0o644
      )
      try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
      except OSError:
        os.close(fd)
        continue
      try:
        yield path
      finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
      return
    if time.time() > deadline:
      raise Fail(f"all {n} commit slots busy for {wait_s}s")
    if not told:
      say(f"all {n} commit slots busy; waiting")
      told = True
    time.sleep(1)


def prepare_slot(top: str, slot: str, base_commit: str) -> None:
  """Create or reset a slot worktree at ``base_commit`` and add its links.

  A missing slot is added as a detached worktree; an existing one is checked
  out at ``base_commit`` and cleaned of untracked files (ignored build dirs
  and caches stay). Each ``isolated-commit.link`` path is symlinked from the
  checkout when missing in the slot, or has its ignored entries linked when
  the directory exists there because it holds tracked files.

  Args:
    top (str): Checkout root.
    slot (str): Slot worktree directory.
    base_commit (str): Commit to check out (detached) in the slot.

  Returns:
    None

  Raises:
    Fail: When ``slot`` exists, is not empty and is not a worktree of ``top``.

  Examples:
    >>> prepare_slot(
    ...   "/work/repo", "/work/.repo-commit-0", "HEAD"
    ... )  # doctest: +SKIP
  """
  ok = os.path.isdir(slot) and git(
    "rev-parse", "--show-toplevel", cwd=slot, check=False
  )
  if not (
    ok
    and ok.returncode == 0
    and os.path.realpath(ok.stdout.strip()) == os.path.realpath(slot)
  ):
    if os.path.exists(slot) and os.listdir(slot):
      raise Fail(
        f"{slot} exists and is not a worktree of {top}; remove it or set "
        "isolated-commit.slots"
      )
    git("worktree", "prune", cwd=top, check=False)
    say(f"creating commit slot {slot}")
    git("worktree", "add", "-q", "--detach", slot, base_commit, cwd=top)
  git("checkout", "-q", "-f", "--detach", base_commit, cwd=slot)
  git("clean", "-fdq", cwd=slot)
  links = git(
    "config", "--get-all", "isolated-commit.link", cwd=top, check=False
  )
  for rel in (links.stdout or "").split():
    src, dst = os.path.join(top, rel), os.path.join(slot, rel)
    if os.path.exists(src) and not os.path.lexists(dst):
      os.makedirs(os.path.dirname(dst), exist_ok=True)
      os.symlink(src, dst)
    elif os.path.isdir(src) and os.path.isdir(dst) and not os.path.islink(dst):
      link_ignored_entries(slot, rel, src, dst)


def link_ignored_entries(slot: str, rel: str, src: str, dst: str) -> None:
  """Symlink the git-ignored entries of a linked dir that exists in the slot.

  The dir exists in the slot because it holds tracked files (e.g.
  generated/.gitignore), so its missing entries are linked instead, but only
  ones git ignores there: a tracked path absent from the slot's commit was
  deleted by that commit and must stay absent.

  Args:
    slot (str): Slot worktree directory.
    rel (str): Checkout-relative path of the linked directory.
    src (str): The directory in the shared checkout.
    dst (str): The same directory in the slot.

  Returns:
    None

  Examples:
    >>> link_ignored_entries(  # doctest: +SKIP
    ...   "/work/.repo-commit-0",
    ...   "gen",
    ...   "/work/repo/gen",
    ...   "/work/.repo-commit-0/gen",
    ... )
  """
  missing = [
    e
    for e in sorted(os.listdir(src))
    if not os.path.lexists(os.path.join(dst, e))
  ]
  if not missing:
    return
  r = git(
    "check-ignore",
    "-z",
    "--stdin",
    cwd=slot,
    check=False,
    stdin="\0".join(os.path.join(rel, e) for e in missing) + "\0",
  )
  for p in (r.stdout or "").split("\0"):
    if p:
      name = os.path.basename(p)
      os.symlink(os.path.join(src, name), os.path.join(dst, name))


def lock_module_setting(top: str) -> tuple[str, str]:
  """Read the configured session lock module path and where it came from.

  The ``HPC_ISOLATED_COMMIT_LOCKMODULE`` environment variable wins when it is
  non-empty; otherwise ``git config isolated-commit.lockmodule`` of ``top``
  is used.

  Args:
    top (str): Checkout root whose git config is read.

  Returns:
    tuple[str, str]: ``(raw path, source name)``; the path is ``""`` when
    neither setting is present.

  Examples:
    >>> os.environ[LOCKMODULE_ENV] = "/opt/locks/session_presence.py"
    >>> lock_module_setting(".")
    ('/opt/locks/session_presence.py', 'HPC_ISOLATED_COMMIT_LOCKMODULE')
    >>> del os.environ[LOCKMODULE_ENV]
  """
  env = os.environ.get(LOCKMODULE_ENV, "").strip()
  if env:
    return env, LOCKMODULE_ENV
  r = git("config", "--get", LOCKMODULE_CONFIG, cwd=top, check=False)
  return (r.stdout or "").strip(), f"git config {LOCKMODULE_CONFIG}"


def import_file(path: str) -> ModuleType:
  """Import a Python file as a module named after its stem.

  The file's directory is put first on ``sys.path`` (if absent) so the module
  can import its siblings, and the module is registered in ``sys.modules``.

  Args:
    path (str): Absolute path of the ``.py`` file.

  Returns:
    ModuleType: The executed module.

  Raises:
    ImportError: When no import spec can be built for ``path``.
    Exception: Whatever executing the module raises is re-raised after the
      half-loaded module is removed from ``sys.modules``.

  Examples:
    >>> import_file("/opt/locks/session_presence.py")  # doctest: +SKIP
    <module 'session_presence' from '/opt/locks/session_presence.py'>
  """
  name = os.path.splitext(os.path.basename(path))[0]
  spec = importlib.util.spec_from_file_location(name, path)
  if spec is None or spec.loader is None:
    raise ImportError(f"cannot build an import spec for {path}")
  here = os.path.dirname(path)
  if here not in sys.path:
    sys.path.insert(0, here)
  mod = importlib.util.module_from_spec(spec)
  sys.modules[name] = mod
  try:
    spec.loader.exec_module(mod)
  except BaseException:
    sys.modules.pop(name, None)
    raise
  return mod


def load_lock_module(top: str) -> ModuleType | None:
  """Load the configured session lock module, or warn once and return None.

  Exactly one WARNING line naming both settings is printed when the setting
  is unset, the file is missing, or importing it raises; publishing then
  relies on the compare-and-swap alone.

  Args:
    top (str): Checkout root (git config source and base of relative paths).

  Returns:
    ModuleType | None: The lock module, or None when it is unavailable.

  Examples:
    >>> load_lock_module("/work/repo")  # doctest: +SKIP
    <module 'session_presence' from '/opt/locks/session_presence.py'>
  """
  raw, source = lock_module_setting(top)
  if not raw:
    reason = "is not set"
  else:
    path = os.path.join(top, os.path.expanduser(raw))
    if not os.path.isfile(path):
      reason = f"{path} (from {source}) does not exist"
    else:
      try:
        return import_file(path)
      except (Exception, SystemExit) as e:
        detail = " ".join(str(e).split())
        reason = (
          f"{path} (from {source}) failed to import: "
          f"{type(e).__name__}: {detail}"
        )
  say(
    f"WARNING: session git lock module {reason} (set git config "
    f"{LOCKMODULE_CONFIG} or {LOCKMODULE_ENV}); publishing with "
    "compare-and-swap only"
  )
  return None


@contextlib.contextmanager
def session_git_lock(top: str, wait_s: float = LOCK_WAIT_S) -> Iterator[None]:
  """Hold the session ``git:<top>`` lock while publishing, when available.

  Uses the configured lock module (``load_lock_module``). Without the module,
  without Valkey, or outside a Claude Code session this is a no-op; the
  compare-and-swap in ``publish`` still protects HEAD.

  Args:
    top (str): Checkout root; the lock resource is ``git:<top>``.
    wait_s (float): Seconds to wait for another session to release the lock.

  Yields:
    None: Control returns to the caller while the lock (if any) is held.

  Raises:
    Fail: When another session holds the lock for ``wait_s`` seconds.

  Examples:
    >>> with session_git_lock("/work/repo", 60):  # doctest: +SKIP
    ...   pass
  """
  sp = load_lock_module(top)
  if sp is None:
    yield
    return
  try:
    v = sp.Valkey()
  except Exception:
    yield
    return
  try:
    pid = sp.find_claude_pid()
    sid = sp.sid_for_pid(v, pid) if pid else None
    if not sid:
      yield
      return
    st, me = sp.store(v), sp.owner(v, sid)
    res, call = f"git:{top}", f"isolated-commit-{os.getpid()}"
    deadline, told = time.time() + wait_s, False
    while True:
      ok, rec = st.acquire(
        res,
        me,
        "auto",
        300,
        reason="git isolated-commit",
        call=call,
        cmd="git isolated-commit (publish)",
      )
      if ok:
        break
      if time.time() > deadline:
        raise Fail(
          f"{res} held by session {(rec.get('sid') or '?')[:8]} for "
          f"{wait_s}s; nothing was published"
        )
      if not told:
        say(
          f"waiting for {res} (held by session {(rec.get('sid') or '?')[:8]})"
        )
        told = True
      time.sleep(2)
    try:
      yield
    finally:
      st.release(res, sid, call=call)
  finally:
    v.close()


def snapshot(
  top: str, base: str, paths: list[str], tmpdir: str
) -> tuple[str, list[str]]:
  """Write a tree of ``base`` plus the named working-tree paths.

  Uses a private index, so the shared index and files are only read.

  Args:
    top (str): Checkout root.
    base (str): Commit the snapshot starts from (HEAD).
    paths (list[str]): Checkout-relative paths to take from the working tree
      (additions, modifications and deletions).
    tmpdir (str): Directory for the private index.

  Returns:
    tuple[str, list[str]]: ``(tree id, paths that differ from base)``.

  Examples:
    >>> snapshot("/work/repo", "HEAD", ["a.py"], "/tmp/ic")  # doctest: +SKIP
    ('4b825dc642cb6eb9a060e54bf8d69288fbee4904', ['a.py'])
  """
  env = tmp_index_env(tmpdir, "snap.index")
  git("read-tree", base, cwd=top, env=env)
  # A tracked tree now replaced by a nested repo (a new submodule): drop the
  # old files so ``add`` records a gitlink even when the contents match. A
  # link into a submodule is not one: its ``.git`` resolves through the link.
  nested = [
    p
    for p in paths
    if not os.path.islink(os.path.join(top, p))
    and os.path.exists(os.path.join(top, p, ".git"))
  ]
  if nested:
    git(
      "rm",
      "-r",
      "-q",
      "--cached",
      "--ignore-unmatch",
      "--",
      *nested,
      cwd=top,
      env=env,
    )
  git("add", "-A", "--", *paths, cwd=top, env=env)
  tree = git("write-tree", cwd=top, env=env)
  changed = [
    p
    for p in git(
      "diff-tree",
      "-r",
      "-z",
      "--name-only",
      "--no-renames",
      base,
      tree,
      cwd=top,
    ).split("\0")
    if p
  ]
  return tree, changed


def commit_in_slot(
  top: str,
  slot: str,
  msgfile: str,
  changed: list[str],
  snap_blobs: dict[str, str | None],
  extra_args: list[str],
  copy_back: bool = True,
) -> str:
  """Run ``git commit`` and its hooks in the slot, retrying once after fixes.

  When the hooks fail but modified only files of this commit (auto-fixers),
  the fixes are copied back to the shared checkout (only if each shared file
  still matches its snapshot blob) and the commit is retried once. In dry-run
  mode (``copy_back`` False) fixes stay in the slot.

  Args:
    top (str): Checkout root.
    slot (str): Prepared slot worktree holding the snapshot.
    msgfile (str): File with the commit message.
    changed (list[str]): Paths in this commit.
    snap_blobs (dict[str, str | None]): Snapshot blob id per changed path
      (None for deletions); updated in place after a copy-back.
    extra_args (list[str]): Extra ``git commit`` arguments.
    copy_back (bool): Copy hook fixes to the shared checkout (False in dry
      runs).

  Returns:
    str: Id of the commit built in the slot.

  Raises:
    Fail: When hooks fail without fixing anything, modify files outside the
      commit, keep modifying after one retry, or a shared file changed while
      hooks ran.

  Examples:
    >>> commit_in_slot(  # doctest: +SKIP
    ...   "/work/repo",
    ...   "/work/.repo-commit-0",
    ...   "/tmp/ic/MSG",
    ...   ["a.py"],
    ...   {"a.py": "e69de29b"},
    ...   [],
    ... )
    '9fceb02d0ae598e95dc970b74767f19372d61af8'
  """
  for attempt in (1, 2):
    r = subprocess.run(
      ["git", "commit", "-q", "-F", msgfile, *extra_args], cwd=slot
    )
    if r.returncode == 0:
      return git("rev-parse", "HEAD", cwd=slot)
    fixed = [
      p for p in git("diff", "--name-only", "-z", cwd=slot).split("\0") if p
    ]
    if not fixed:
      raise Fail(
        f"commit hooks failed (exit {r.returncode}); nothing was published. "
        f"Inspect the slot: {slot}"
      )
    outside = [p for p in fixed if p not in snap_blobs]
    if outside:
      raise Fail(
        f"hooks modified files outside this commit: {', '.join(outside)}; "
        "nothing was published"
      )
    if attempt == 2:
      raise Fail(
        f"hooks still modifying files after one retry: {', '.join(fixed)}"
      )
    if not copy_back:
      say(
        f"hooks auto-fixed {', '.join(fixed)} "
        f"(dry run: fixes kept in {slot} only)"
      )
      git("add", "--", *fixed, cwd=slot)
      continue
    for p in fixed:
      if blob_of(top, p) != snap_blobs[p]:
        raise Fail(
          f"{p} changed in the shared checkout while hooks ran; its hook "
          f"fixes are left in {slot}. Nothing was published; rerun."
        )
    for p in fixed:
      src, dst = os.path.join(slot, p), os.path.join(top, p)
      mode = os.stat(dst).st_mode
      shutil.copyfile(src, dst)
      os.chmod(dst, mode)
      snap_blobs[p] = blob_of(top, p)
    say(f"hooks auto-fixed {', '.join(fixed)}; copied fixes back and retrying")
    git("add", "--", *fixed, cwd=slot)
  raise Fail("unreachable")


def replay(
  top: str, new: str, onto: str, changed: list[str], tmpdir: str
) -> str:
  """Recreate commit ``new`` (limited to ``changed``) on top of ``onto``.

  Author name, email, date and message are kept; hooks are not re-run.

  Args:
    top (str): Checkout root.
    new (str): Commit built in the slot.
    onto (str): Commit HEAD moved to meanwhile.
    changed (list[str]): Paths the commit changes (none overlap ``onto``).
    tmpdir (str): Directory for the private index.

  Returns:
    str: Id of the replayed commit.

  Raises:
    Fail: When ``git commit-tree`` fails.

  Examples:
    >>> replay(  # doctest: +SKIP
    ...   "/work/repo", "9fceb02d", "1a2b3c4d", ["a.py"], "/tmp/ic"
    ... )
    '5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f'
  """
  env = tmp_index_env(tmpdir, "replay.index")
  git("read-tree", onto, cwd=top, env=env)
  ents = tree_entries(top, new, changed)
  info = "".join(f"{m} {o}\t{p}\n" for p, (m, o) in ents.items())
  if info:
    git("update-index", "--index-info", cwd=top, env=env, stdin=info)
  gone = [p for p in changed if p not in ents]
  if gone:
    git("update-index", "--force-remove", "--", *gone, cwd=top, env=env)
  tree = git("write-tree", cwd=top, env=env)
  an, ae, ad = git(
    "log", "-1", "--format=%an%x00%ae%x00%aD", new, cwd=top
  ).split("\0")
  raw = git("cat-file", "commit", new, cwd=top, capture=True)
  msg = raw.split("\n\n", 1)[1]
  cenv = dict(
    os.environ, GIT_AUTHOR_NAME=an, GIT_AUTHOR_EMAIL=ae, GIT_AUTHOR_DATE=ad
  )
  r = subprocess.run(
    ["git", "commit-tree", tree, "-p", onto],
    cwd=top,
    env=cenv,
    text=True,
    input=msg,
    capture_output=True,
  )
  if r.returncode != 0:
    raise Fail(f"commit-tree failed: {r.stderr.strip()}")
  return r.stdout.strip()


def publish(
  top: str,
  head_ref: str,
  base: str,
  new: str,
  changed: list[str],
  subject: str,
  tmpdir: str,
  lock_wait: float,
) -> str:
  """Advance the branch to the new commit by compare-and-swap.

  Runs under ``session_git_lock``. When HEAD moved on paths disjoint from
  ``changed`` the commit is replayed onto it (a few races at most); overlapping
  paths abort. Afterwards only the index entries of ``changed`` are refreshed
  to the new HEAD.

  Args:
    top (str): Checkout root.
    head_ref (str): Branch ref HEAD pointed at when the run started.
    base (str): Commit the snapshot was taken from.
    new (str): Commit built in the slot.
    changed (list[str]): Paths in the commit.
    subject (str): Commit subject for the reflog entry.
    tmpdir (str): Directory for private indexes.
    lock_wait (float): Seconds to wait for the session git lock.

  Returns:
    str: Id of the published commit (``new`` or its replay).

  Raises:
    Fail: When HEAD switched branch, HEAD moved on overlapping paths, or
      HEAD kept moving through every retry.

  Examples:
    >>> publish(  # doctest: +SKIP
    ...   "/work/repo",
    ...   "refs/heads/main",
    ...   "1a2b3c4d",
    ...   "9fceb02d",
    ...   ["a.py"],
    ...   "change a",
    ...   "/tmp/ic",
    ...   600,
    ... )
    '9fceb02d0ae598e95dc970b74767f19372d61af8'
  """
  with session_git_lock(top, lock_wait):
    for _ in range(5):
      ref = git("symbolic-ref", "-q", "HEAD", cwd=top, check=False)
      if ref.stdout.strip() != head_ref:
        raise Fail(
          f"HEAD no longer points at {head_ref}; commit {new[:12]} "
          "not published"
        )
      cur = git("rev-parse", "HEAD", cwd=top)
      target = new
      if cur != base:
        overlap = [
          p
          for p in git(
            "diff",
            "--name-only",
            "-z",
            "--no-renames",
            base,
            cur,
            "--",
            *changed,
            cwd=top,
          ).split("\0")
          if p
        ]
        if overlap:
          raise Fail(
            f"HEAD moved and the new commits also change "
            f"{', '.join(overlap)}; commit {new[:12]} (on {base[:12]}) "
            "not published"
          )
        target = replay(top, new, cur, changed, tmpdir)
        say(f"HEAD moved to {cur[:12]}; replayed onto it")
      r = git(
        "update-ref",
        "-m",
        f"commit (isolated): {subject}",
        "HEAD",
        target,
        cur,
        cwd=top,
        check=False,
      )
      if r.returncode == 0:
        break
      # raced again: retry from the commit we just built
      base, new = cur, target
    else:
      raise Fail("HEAD kept moving; nothing was published")
    # index-only refresh of our paths; another git may hold index.lock
    for _i in range(50):
      r = git("reset", "-q", "--", *changed, cwd=top, check=False)
      if r.returncode == 0:
        break
      time.sleep(0.2)
    else:
      say(
        f"WARNING: committed {target[:12]} but could not refresh the index "
        f"for {', '.join(changed)}: {r.stderr.strip()}. Run: git reset -q "
        "-- <those paths>"
      )
  return target


def run(argv: list[str] | None = None) -> int:
  """Parse arguments, snapshot, commit in a slot and publish (or dry-run).

  Args:
    argv (list[str] | None): Command-line arguments without the program
      name, or None to read ``sys.argv``.

  Returns:
    int: 0 on success (argparse exits 2 itself on usage errors).

  Raises:
    Fail: When HEAD is detached, a path is outside the checkout or is the
      whole tree, nothing changed, or any later step fails.

  Examples:
    >>> run(["-m", "Fix typo", "--", "README.md"])  # doctest: +SKIP
    0
  """
  ap = argparse.ArgumentParser(
    prog="git isolated-commit", description=__doc__.split("\n")[0]
  )
  ap.add_argument("-m", "--message", action="append", default=[])
  ap.add_argument("-F", "--file")
  ap.add_argument(
    "--dry-run",
    action="store_true",
    help="run the commit and its hooks in a slot but do not publish",
  )
  ap.add_argument("--slots", type=int)
  ap.add_argument("--lock-wait", type=float, default=LOCK_WAIT_S)
  ap.add_argument("--slot-wait", type=float, default=SLOT_WAIT_S)
  ap.add_argument("paths", nargs="+")
  a = ap.parse_args(argv)
  if bool(a.message) == bool(a.file):
    ap.error("give exactly one of -m (repeatable) or -F")

  cwd = os.getcwd()
  top = os.path.realpath(git("rev-parse", "--show-toplevel", cwd=cwd))
  common = git(
    "rev-parse", "--path-format=absolute", "--git-common-dir", cwd=top
  )
  head_ref = git(
    "symbolic-ref", "-q", "HEAD", cwd=top, check=False
  ).stdout.strip()
  if not head_ref:
    raise Fail("HEAD is detached; isolated-commit needs a checked-out branch")
  rels = []
  for p in a.paths:
    ab = os.path.normpath(os.path.join(cwd, p))
    rel = os.path.relpath(ab, top)
    if rel == ".." or rel.startswith("../"):
      raise Fail(f"{p} is outside {top}")
    if rel == ".":
      raise Fail("refusing to commit the whole tree; name the paths")
    rels.append(rel)
  slots_cfg = git(
    "config", "--get", "isolated-commit.slots", cwd=top, check=False
  )
  n = a.slots or int((slots_cfg.stdout or "3").strip() or 3)

  with tempfile.TemporaryDirectory(prefix="isolated-commit-") as tmpdir:
    msgfile = os.path.join(tmpdir, "MSG")
    if a.file:
      shutil.copyfile(
        a.file if os.path.isabs(a.file) else os.path.join(cwd, a.file),
        msgfile,
      )
    else:
      with open(msgfile, "w") as f:
        f.write("\n\n".join(a.message) + "\n")
    with open(msgfile) as f:
      subject = next((ln.strip() for ln in f if ln.strip()), "")

    base = git("rev-parse", "HEAD", cwd=top)
    tree, changed = snapshot(top, base, rels, tmpdir)
    if not changed:
      raise Fail("nothing to commit: the named paths match HEAD")
    snap = tree_entries(top, tree, changed)
    snap_blobs = {p: (snap[p][1] if p in snap else None) for p in changed}
    say(f"{len(changed)} path(s) on {base[:12]}: {', '.join(changed)}")

    with acquire_slot(top, common, n, a.slot_wait) as slot:
      prepare_slot(top, slot, base)
      git("read-tree", "--reset", "-u", tree, cwd=slot)
      new = commit_in_slot(
        top, slot, msgfile, changed, snap_blobs, [], copy_back=not a.dry_run
      )
      if a.dry_run:
        say(
          f"dry run OK: hooks passed, commit {new[:12]} built in {slot}; "
          "not published"
        )
        return 0
      target = publish(
        top, head_ref, base, new, changed, subject, tmpdir, a.lock_wait
      )
  print(git("log", "-1", "--stat", "--format=%h %s", target, cwd=top))
  return 0


def main() -> None:
  """Run the CLI and exit 0, or print one FAILED line and exit 1 on ``Fail``.

  Returns:
    None: The process always exits through ``sys.exit``.

  Examples:
    >>> main()  # doctest: +SKIP
  """
  try:
    sys.exit(run())
  except Fail as e:
    say(f"FAILED: {e}")
    sys.exit(1)


if __name__ == "__main__":
  main()
