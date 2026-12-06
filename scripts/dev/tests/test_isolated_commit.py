#!/usr/bin/env python3
"""Tests for scripts/dev/isolated_commit.py (git isolated-commit).

Run: ../.venv/bin/python3 -m pytest scripts/dev/tests/test_isolated_commit.py
Each test builds a throwaway repo in its own parent dir (slots are created next
to it) with a pre-commit hook that can pause, fail, or auto-fix (BAD -> GOOD,
exit 1, like ruff --fix). Global and system git config are masked so a
developer's isolated-commit.lockmodule cannot leak into the tests.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(os.path.dirname(HERE), "isolated_commit.py")
LOCK_ENV = "HPC_ISOLATED_COMMIT_LOCKMODULE"
LOCK_CONFIG = "isolated-commit.lockmodule"

HOOK = """#!/bin/sh
[ -f "$IC_CTL/fail" ] && { echo hook-fail; exit 3; }
if [ -f "$IC_CTL/pause" ]; then
  touch "$IC_CTL/paused"
  while [ -f "$IC_CTL/pause" ]; do sleep 0.05; done
fi
[ -f ../sibling.txt ] || { echo "slot is not a sibling of the checkout"; exit 4; }
fixed=0
for f in $(git diff --cached --name-only --diff-filter=AM); do
  if grep -q BAD "$f"; then sed -i s/BAD/GOOD/ "$f"; fixed=1; fi
done
exit $fixed
"""

# Stand-in for the session-presence lock API; logs every call to IC_LOCK_LOG.
# It imports a sibling module, as a real lock module may.
FAKE_LOCK = """import os
import fake_lock_sibling

def _log(s):
  with open(os.environ["IC_LOCK_LOG"], "a") as f:
    f.write(s + "\\n")

_log("imported " + fake_lock_sibling.NAME)

class Valkey:
  def close(self):
    _log("close")

def find_claude_pid():
  return 4242

def sid_for_pid(v, pid):
  return "sid-test-0001"

def owner(v, sid):
  return {"sid": sid}

class _Store:
  def acquire(self, res, me, kind, ttl, **kw):
    _log("acquire " + res)
    return True, {}

  def release(self, res, sid, call=None):
    _log("release " + res)

def store(v):
  return _Store()
"""


def sh(*a, cwd, env=None, check=True):
  return subprocess.run(
    a, cwd=cwd, env=env, check=check, capture_output=True, text=True
  )


class Base(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.parent = os.path.realpath(self.tmp.name)
    self.r = os.path.join(self.parent, "repo")
    self.ctl = os.path.join(self.parent, "ctl")
    os.makedirs(self.r)
    os.makedirs(self.ctl)
    open(os.path.join(self.parent, "sibling.txt"), "w").close()
    empty_cfg = os.path.join(self.parent, "empty.gitconfig")
    open(empty_cfg, "w").close()
    self.env = dict(
      os.environ,
      IC_CTL=self.ctl,
      GIT_CONFIG_GLOBAL=empty_cfg,
      GIT_CONFIG_NOSYSTEM="1",
    )
    self.env.pop(LOCK_ENV, None)
    self.git("init", "-q", "-b", "main")
    self.git("config", "user.email", "t@example.invalid")
    self.git("config", "user.name", "t")
    for f in ("a.py", "b.py", "z.py"):
      self.write(f, f"{f} = 0\n")
    self.git("add", ".")
    self.git("commit", "-qm", "init")
    hook = os.path.join(self.r, ".git", "hooks", "pre-commit")
    with open(hook, "w") as f:
      f.write(HOOK)
    os.chmod(hook, 0o755)

  def tearDown(self):
    sh("git", "worktree", "prune", cwd=self.r, env=self.env, check=False)
    self.tmp.cleanup()

  def git(self, *args):
    return sh("git", *args, cwd=self.r, env=self.env)

  def write(self, rel, text):
    with open(os.path.join(self.r, rel), "w") as f:
      f.write(text)

  def read(self, rel, rev=None):
    if rev:
      return self.git("show", f"{rev}:{rel}").stdout
    with open(os.path.join(self.r, rel)) as f:
      return f.read()

  def head(self):
    return self.git("rev-parse", "HEAD").stdout.strip()

  def status(self):
    return self.git("status", "--porcelain").stdout

  def ic(self, *args):
    return subprocess.run(
      [sys.executable, TOOL, *args],
      cwd=self.r,
      env=self.env,
      capture_output=True,
      text=True,
      timeout=60,
    )

  def start_paused(self, *args):
    open(os.path.join(self.ctl, "pause"), "w").close()
    p = subprocess.Popen(
      [sys.executable, TOOL, *args],
      cwd=self.r,
      env=self.env,
      stdout=subprocess.PIPE,
      stderr=subprocess.PIPE,
      text=True,
    )
    deadline = time.time() + 30
    while not os.path.exists(os.path.join(self.ctl, "paused")):
      if p.poll() is not None:
        self.fail(f"helper exited before the hook paused: {p.communicate()}")
      self.assertLess(time.time(), deadline, "hook never paused")
      time.sleep(0.05)
    return p

  def resume(self, p):
    os.unlink(os.path.join(self.ctl, "pause"))
    out, err = p.communicate(timeout=60)
    return p.returncode, out, err


class IsolatedCommitTest(Base):
  def test_commits_named_paths_and_never_touches_other_work(self):
    self.write("a.py", "a = 1\n")
    self.write("b.py", "b = 'unstaged work of another session'\n")
    base = self.head()
    p = self.start_paused("-m", "change a", "--", "a.py")
    # the other session keeps editing while our hooks run (this is what
    # pre-commit's stash broke)
    self.assertEqual(
      self.read("b.py"), "b = 'unstaged work of another session'\n"
    )
    self.write("b.py", "b = 'saved during the hook window'\n")
    rc, _out, err = self.resume(p)
    self.assertEqual(rc, 0, err)
    self.assertEqual(self.read("b.py"), "b = 'saved during the hook window'\n")
    self.assertEqual(self.git("rev-parse", "HEAD^").stdout.strip(), base)
    self.assertEqual(self.read("a.py", "HEAD"), "a = 1\n")
    self.assertEqual(self.read("b.py", "HEAD"), "b.py = 0\n")
    self.assertEqual(self.status(), " M b.py\n")
    self.assertEqual(
      self.git("log", "-1", "--format=%s").stdout.strip(), "change a"
    )
    self.assertIn(
      "commit (isolated): change a", self.git("reflog", "-1", "HEAD").stdout
    )

  def test_tracked_dir_replaced_by_nested_repo_becomes_gitlink(self):
    """Regression: a copied tree swapped for a submodule stayed a tree.

    With identical file contents ``git add -A`` saw no change, so the
    commit kept the old tree instead of the submodule pointer.
    """
    os.makedirs(os.path.join(self.r, "sub"))
    self.write("sub/f.txt", "same\n")
    self.git("add", "sub")
    self.git("commit", "-qm", "copied tree")
    shutil.rmtree(os.path.join(self.r, "sub"))
    sub = os.path.join(self.r, "sub")
    sh("git", "init", "-q", sub, cwd=self.r, env=self.env)
    self.write("sub/f.txt", "same\n")
    sh("git", "add", "f.txt", cwd=sub, env=self.env)
    sh(
      "git",
      "-c",
      "user.email=t@x",
      "-c",
      "user.name=t",
      "commit",
      "-qm",
      "s",
      cwd=sub,
      env=self.env,
    )
    sub_head = sh(
      "git", "rev-parse", "HEAD", cwd=sub, env=self.env
    ).stdout.strip()
    self.write(
      ".gitmodules", '[submodule "sub"]\n\tpath = sub\n\turl = ./sub\n'
    )
    r = self.ic("-m", "submodule", "--", "sub", ".gitmodules")
    self.assertEqual(r.returncode, 0, r.stderr)
    entry = self.git("ls-tree", "HEAD", "sub").stdout.split()
    self.assertEqual(entry[:3], ["160000", "commit", sub_head])

  def test_moved_submodule_with_link_at_old_path(self):
    """Regression: a link into the moved submodule counted as a nested repo.

    ``<link>/.git`` resolves through the link, so the snapshot ran
    ``git rm --cached`` on the old gitlink and git refused it while
    ``.gitmodules`` was unstaged (the ``.claude/vendor/unlazy`` move).
    """
    sub = os.path.join(self.r, "u")
    sh("git", "init", "-q", sub, cwd=self.r, env=self.env)
    with open(os.path.join(sub, "f.txt"), "w") as fh:
      fh.write("x\n")
    sh("git", "add", "f.txt", cwd=sub, env=self.env)
    sh(
      "git",
      "-c",
      "user.email=t@x",
      "-c",
      "user.name=t",
      "commit",
      "-qm",
      "s",
      cwd=sub,
      env=self.env,
    )
    self.write(".gitmodules", '[submodule "u"]\n\tpath = u\n\turl = ./u\n')
    self.git("add", "u", ".gitmodules")
    self.git("commit", "-qm", "submodule u")
    os.makedirs(os.path.join(self.r, "vendor"))
    self.git("mv", "u", "vendor/u")
    self.git("reset", "-q")
    os.symlink("vendor/u", os.path.join(self.r, "u"))
    r = self.ic("-m", "move", "--", ".gitmodules", "u", "vendor/u")
    self.assertEqual(r.returncode, 0, r.stderr)
    self.assertEqual(
      self.git("ls-tree", "HEAD", "u").stdout.split()[0], "120000"
    )
    self.assertEqual(
      self.git("ls-tree", "HEAD", "vendor/u").stdout.split()[0], "160000"
    )

  def test_slot_is_sibling_worktree_and_reused(self):
    self.write("a.py", "a = 1\n")
    self.assertEqual(self.ic("-m", "one", "--", "a.py").returncode, 0)
    slot = os.path.join(self.parent, ".repo-commit-0")
    self.assertTrue(os.path.isfile(os.path.join(slot, ".git")))
    self.write("a.py", "a = 2\n")
    self.assertEqual(self.ic("-m", "two", "--", "a.py").returncode, 0)
    wts = self.git("worktree", "list", "--porcelain").stdout
    self.assertEqual(wts.count("worktree "), 2)  # main + one reused slot

  def test_hook_autofix_copied_back(self):
    self.write("a.py", "a = 'BAD'\n")
    r = self.ic("-m", "fix", "--", "a.py")
    self.assertEqual(r.returncode, 0, r.stderr)
    self.assertEqual(self.read("a.py", "HEAD"), "a = 'GOOD'\n")
    self.assertEqual(self.read("a.py"), "a = 'GOOD'\n")
    self.assertEqual(self.status(), "")

  def test_autofix_aborts_when_shared_file_changed_meanwhile(self):
    self.write("a.py", "a = 'BAD'\n")
    base = self.head()
    p = self.start_paused("-m", "fix", "--", "a.py")
    self.write("a.py", "a = 'BAD'  # edited during hooks\n")
    rc, _, err = self.resume(p)
    self.assertEqual(rc, 1)
    self.assertIn("changed in the shared checkout", err)
    self.assertEqual(self.head(), base)
    self.assertEqual(self.read("a.py"), "a = 'BAD'  # edited during hooks\n")

  def test_head_moved_on_disjoint_paths_replays(self):
    self.write("a.py", "a = 1\n")
    p = self.start_paused("-m", "mine", "--", "a.py")
    self.write("z.py", "z = 9\n")
    self.git("add", "z.py")
    self.git("commit", "-q", "--no-verify", "-m", "theirs")
    theirs = self.head()
    rc, _, err = self.resume(p)
    self.assertEqual(rc, 0, err)
    self.assertIn("replayed", err)
    self.assertEqual(self.git("rev-parse", "HEAD^").stdout.strip(), theirs)
    self.assertEqual(self.read("a.py", "HEAD"), "a = 1\n")
    self.assertEqual(self.read("z.py", "HEAD"), "z = 9\n")
    self.assertEqual(
      self.git("log", "-1", "--format=%s%n%an").stdout, "mine\nt\n"
    )
    self.assertEqual(self.status(), "")

  def test_head_moved_on_same_path_aborts(self):
    self.write("a.py", "a = 1\n")
    p = self.start_paused("-m", "mine", "--", "a.py")
    self.write("a.py", "a = 'theirs'\n")
    self.git("commit", "-q", "--no-verify", "-am", "theirs")
    theirs = self.head()
    rc, _, err = self.resume(p)
    self.assertEqual(rc, 1)
    self.assertIn("also change a.py", err)
    self.assertEqual(self.head(), theirs)

  def test_hook_failure_publishes_nothing(self):
    self.write("a.py", "a = 1\n")
    open(os.path.join(self.ctl, "fail"), "w").close()
    base = self.head()
    r = self.ic("-m", "x", "--", "a.py")
    self.assertEqual(r.returncode, 1)
    self.assertIn("commit hooks failed", r.stderr)
    self.assertEqual(self.head(), base)
    self.assertEqual(self.status(), " M a.py\n")

  def test_dry_run_does_not_publish(self):
    self.write("a.py", "a = 1\n")
    base = self.head()
    r = self.ic("--dry-run", "-m", "x", "--", "a.py")
    self.assertEqual(r.returncode, 0, r.stderr)
    self.assertIn("dry run OK", r.stderr)
    self.assertEqual(self.head(), base)

  def test_dry_run_never_writes_hook_fixes_to_shared_tree(self):
    self.write("a.py", "a = 'BAD'\n")
    r = self.ic("--dry-run", "-m", "x", "--", "a.py")
    self.assertEqual(r.returncode, 0, r.stderr)
    self.assertEqual(self.read("a.py"), "a = 'BAD'\n")
    slot = os.path.join(self.parent, ".repo-commit-0")
    self.assertEqual(
      sh("git", "show", "HEAD:a.py", cwd=slot, env=self.env).stdout,
      "a = 'GOOD'\n",
    )

  def test_deletion_and_new_file(self):
    os.unlink(os.path.join(self.r, "z.py"))
    self.write("new.py", "n = 1\n")
    self.write("b.py", "b = 'other'\n")
    r = self.ic("-m", "del+add", "--", "z.py", "new.py")
    self.assertEqual(r.returncode, 0, r.stderr)
    files = self.git("ls-tree", "--name-only", "HEAD").stdout.split()
    self.assertNotIn("z.py", files)
    self.assertIn("new.py", files)
    self.assertEqual(self.status(), " M b.py\n")

  def test_concurrent_commits_on_disjoint_paths_both_land(self):
    self.write("a.py", "a = 1\n")
    self.write("b.py", "b = 1\n")
    ps = [
      subprocess.Popen(
        [sys.executable, TOOL, "-m", f"c-{f}", "--", f],
        cwd=self.r,
        env=self.env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
      )
      for f in ("a.py", "b.py")
    ]
    for p in ps:
      _, err = p.communicate(timeout=60)
      self.assertEqual(p.returncode, 0, err)
    log = self.git("log", "--format=%s").stdout.split()
    self.assertEqual(sorted(log[:2]), ["c-a.py", "c-b.py"])
    self.assertEqual(self.read("a.py", "HEAD"), "a = 1\n")
    self.assertEqual(self.read("b.py", "HEAD"), "b = 1\n")
    self.assertEqual(self.status(), "")

  def test_link_config_symlinks_into_slot(self):
    os.makedirs(os.path.join(self.r, "web", "node_modules"))
    with open(os.path.join(self.r, ".gitignore"), "w") as f:
      f.write("node_modules/\n")
    self.git("config", "--add", "isolated-commit.link", "web/node_modules")
    self.write("a.py", "a = 1\n")
    self.assertEqual(self.ic("-m", "x", "--", "a.py").returncode, 0)
    link = os.path.join(self.parent, ".repo-commit-0", "web", "node_modules")
    self.assertEqual(
      os.readlink(link), os.path.join(self.r, "web", "node_modules")
    )

  def test_link_dir_with_tracked_file_links_only_ignored_entries(self):
    # regression: frontend src/api/generated{,-zod}/ hold a tracked
    # .gitignore, so the dir exists in the slot and was never linked;
    # pre-push typecheck saw no generated API
    gen = os.path.join(self.r, "gen")
    os.makedirs(gen)
    with open(os.path.join(gen, ".gitignore"), "w") as f:
      f.write("*\n!.gitignore\n!kept.ts\n")
    self.write("gen/kept.ts", "tracked\n")
    self.git("add", "gen/.gitignore", "gen/kept.ts")
    self.git("commit", "-qm", "gen")
    os.makedirs(os.path.join(gen, "jobs"))
    self.write("gen/index.ts", "generated\n")
    self.git("rm", "-q", "--cached", "gen/kept.ts")
    self.git("commit", "-qm", "drop kept")
    self.git("config", "--add", "isolated-commit.link", "gen")
    self.write("a.py", "a = 1\n")
    self.assertEqual(self.ic("-m", "x", "--", "a.py").returncode, 0)
    sgen = os.path.join(self.parent, ".repo-commit-0", "gen")
    self.assertFalse(os.path.islink(sgen))
    self.assertEqual(
      os.readlink(os.path.join(sgen, "index.ts")),
      os.path.join(gen, "index.ts"),
    )
    self.assertEqual(
      os.readlink(os.path.join(sgen, "jobs")), os.path.join(gen, "jobs")
    )
    # untracked, not ignored
    self.assertFalse(os.path.lexists(os.path.join(sgen, "kept.ts")))
    self.assertEqual(self.status().strip(), "?? gen/kept.ts")

  def test_usage_errors(self):
    self.assertIn("nothing to commit", self.ic("-m", "x", "--", "a.py").stderr)
    self.assertIn("outside", self.ic("-m", "x", "--", "../sibling.txt").stderr)
    self.assertIn("whole tree", self.ic("-m", "x", "--", ".").stderr)
    self.assertEqual(self.ic("--", "a.py").returncode, 2)  # no message


class LockModuleTest(Base):
  """Session lock module loaded from env var / git config, else a warning."""

  def setUp(self):
    super().setUp()
    self.lockdir = os.path.join(self.parent, "locks")
    os.makedirs(self.lockdir)
    self.lockmod = os.path.join(self.lockdir, "fake_presence.py")
    with open(self.lockmod, "w") as f:
      f.write(FAKE_LOCK)
    with open(os.path.join(self.lockdir, "fake_lock_sibling.py"), "w") as f:
      f.write("NAME = 'sibling'\n")
    self.lock_log = os.path.join(self.ctl, "lock.log")
    self.env["IC_LOCK_LOG"] = self.lock_log

  def lock_calls(self):
    if not os.path.exists(self.lock_log):
      return []
    with open(self.lock_log) as f:
      return f.read().splitlines()

  def warnings(self, stderr):
    return [ln for ln in stderr.splitlines() if "WARNING" in ln]

  def commit_a(self):
    self.write("a.py", "a = 1\n")
    base = self.head()
    r = self.ic("-m", "change a", "--", "a.py")
    self.assertEqual(r.returncode, 0, r.stderr)
    self.assertEqual(self.git("rev-parse", "HEAD^").stdout.strip(), base)
    self.assertEqual(self.read("a.py", "HEAD"), "a = 1\n")
    return r

  def assert_lock_held_around_publish(self, r):
    self.assertEqual(self.warnings(r.stderr), [])
    self.assertEqual(
      self.lock_calls(),
      [
        "imported sibling",
        f"acquire git:{self.r}",
        f"release git:{self.r}",
        "close",
      ],
    )

  def assert_one_cas_warning(self, r, fragment):
    warns = self.warnings(r.stderr)
    self.assertEqual(len(warns), 1, r.stderr)
    self.assertIn(fragment, warns[0])
    self.assertIn(LOCK_ENV, warns[0])
    self.assertIn(LOCK_CONFIG, warns[0])
    self.assertIn("compare-and-swap", warns[0])

  def test_lock_module_from_env_var_is_loaded_and_held(self):
    self.env[LOCK_ENV] = self.lockmod
    self.assert_lock_held_around_publish(self.commit_a())

  def test_lock_module_from_git_config_is_loaded_and_held(self):
    self.git("config", LOCK_CONFIG, self.lockmod)
    self.assert_lock_held_around_publish(self.commit_a())

  def test_lock_module_relative_git_config_path_is_from_checkout_root(self):
    self.git("config", LOCK_CONFIG, "../locks/fake_presence.py")
    self.assert_lock_held_around_publish(self.commit_a())

  def test_lock_env_var_wins_over_git_config(self):
    self.git("config", LOCK_CONFIG, os.path.join(self.lockdir, "missing.py"))
    self.env[LOCK_ENV] = self.lockmod
    self.assert_lock_held_around_publish(self.commit_a())

  def test_lock_module_unset_warns_and_commit_lands_via_cas(self):
    r = self.commit_a()
    self.assert_one_cas_warning(r, "is not set")
    self.assertEqual(self.lock_calls(), [])

  def test_lock_module_missing_path_warns_and_commit_lands_via_cas(self):
    missing = os.path.join(self.lockdir, "missing.py")
    self.env[LOCK_ENV] = missing
    r = self.commit_a()
    self.assert_one_cas_warning(r, f"{missing} (from {LOCK_ENV}) does not")
    self.assertEqual(self.lock_calls(), [])

  def test_lock_module_import_error_warns_and_commit_lands_via_cas(self):
    with open(self.lockmod, "w") as f:
      f.write("raise RuntimeError('lock backend\\nexploded')\n")
    self.git("config", LOCK_CONFIG, self.lockmod)
    r = self.commit_a()
    self.assert_one_cas_warning(
      r, "failed to import: RuntimeError: lock backend exploded"
    )

  def test_lock_module_not_consulted_on_dry_run(self):
    self.env[LOCK_ENV] = self.lockmod
    self.write("a.py", "a = 1\n")
    r = self.ic("--dry-run", "-m", "x", "--", "a.py")
    self.assertEqual(r.returncode, 0, r.stderr)
    self.assertEqual(self.lock_calls(), [])

  def test_lock_head_moved_on_same_path_still_aborts_without_module(self):
    self.write("a.py", "a = 1\n")
    p = self.start_paused("-m", "mine", "--", "a.py")
    self.write("a.py", "a = 'theirs'\n")
    self.git("commit", "-q", "--no-verify", "-am", "theirs")
    theirs = self.head()
    rc, _, err = self.resume(p)
    self.assertEqual(rc, 1)
    self.assert_one_cas_warning(
      subprocess.CompletedProcess([], rc, "", err), "is not set"
    )
    self.assertIn("also change a.py", err)
    self.assertEqual(self.head(), theirs)


class TestHelpersAreExecutable(unittest.TestCase):
  """Regression: git found no isolated-commit subcommand after the cut-over.

  The dev setup doc links both helpers into ~/.local/bin as git
  subcommands; git runs only executable files, and the index held 100644.
  """

  def test_helpers_tracked_executable(self) -> None:
    out = subprocess.run(
      ["git", "ls-files", "-s", "isolated_commit.py", "isolated_push.py"],
      cwd=os.path.dirname(HERE),
      capture_output=True,
      text=True,
      check=True,
    ).stdout.split("\n")
    modes = {line.split("\t")[1]: line.split()[0] for line in out if line}
    self.assertEqual(
      modes,
      {"isolated_commit.py": "100755", "isolated_push.py": "100755"},
    )


if __name__ == "__main__":
  unittest.main(verbosity=1)
