#!/usr/bin/env python3
"""Tests for isolated_push.py (pre-push hooks in a private worktree, never stashing).

Run: ../.venv/bin/python3 -m pytest scripts/dev/tests/test_isolated_push.py
Regression: pre-commit's pre-push stage stashed every unstaged change in the
shared checkout; a push cut short never ran the restore and the edits were lost.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(os.path.dirname(HERE), "isolated_push.py")

# Stand-in for pre-commit's generated stub: records where it ran and what it saw.
STOCK = """#!/bin/sh
ctl="$IP_CTL"
pwd -P > "$ctl/cwd"
git rev-parse --show-toplevel > "$ctl/toplevel"
git rev-parse HEAD > "$ctl/head"
git status --porcelain --untracked-files=no > "$ctl/status"
cat > "$ctl/stdin"
echo "$@" > "$ctl/args"
[ -f ../sibling.txt ] || { echo "slot is not a sibling"; exit 4; }
if [ -f "$ctl/pause" ]; then
  touch "$ctl/paused"
  while [ -f "$ctl/pause" ]; do sleep 0.05; done
fi
[ -f "$ctl/fail" ] && { echo hook-fail; exit 3; }
grep -q BAD a.py && { echo "BAD content pushed"; exit 5; }
exit 0
"""


def sh(*a, cwd, env=None, check=True, inp=None):
  return subprocess.run(
    a, cwd=cwd, env=env, check=check, capture_output=True, text=True, input=inp
  )


class Base(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.parent = os.path.realpath(self.tmp.name)
    self.r = os.path.join(self.parent, "repo")
    self.remote = os.path.join(self.parent, "remote.git")
    self.ctl = os.path.join(self.parent, "ctl")
    os.makedirs(self.r)
    os.makedirs(self.ctl)
    open(os.path.join(self.parent, "sibling.txt"), "w").close()
    sh(
      "git", "init", "-q", "--bare", "-b", "main", self.remote, cwd=self.parent
    )
    sh("git", "init", "-q", "-b", "main", cwd=self.r)
    sh("git", "config", "user.email", "t@example.invalid", cwd=self.r)
    sh("git", "config", "user.name", "t", cwd=self.r)
    sh("git", "remote", "add", "origin", self.remote, cwd=self.r)
    self.write("a.py", "a = 0\n")
    self.write("b.py", "b = 0\n")
    sh("git", "add", ".", cwd=self.r)
    sh("git", "commit", "-qm", "init", cwd=self.r)
    sh("git", "push", "-q", "origin", "main", cwd=self.r)
    self.hooks = os.path.join(self.r, ".git", "hooks")
    self.write_stock()
    self.env = dict(os.environ, IP_CTL=self.ctl)
    self.env.pop("ISOLATED_PUSH_INNER", None)

  def tearDown(self):
    sh("git", "worktree", "prune", cwd=self.r, check=False)
    self.tmp.cleanup()

  def write(self, rel, text):
    with open(os.path.join(self.r, rel), "w") as f:
      f.write(text)

  def read(self, rel):
    with open(os.path.join(self.r, rel)) as f:
      return f.read()

  def write_stock(self, name="pre-push"):
    p = os.path.join(self.hooks, name)
    with open(p, "w") as f:
      f.write(STOCK)
    os.chmod(p, 0o755)

  def tool(self, *a):
    return sh(sys.executable, TOOL, *a, cwd=self.r, env=self.env, check=False)

  def ctlf(self, name):
    with open(os.path.join(self.ctl, name)) as f:
      return f.read().strip()

  def commit(self, rel, text, msg):
    self.write(rel, text)
    sh("git", "add", rel, cwd=self.r)
    sh("git", "commit", "-qm", msg, cwd=self.r)
    return sh("git", "rev-parse", "HEAD", cwd=self.r).stdout.strip()

  def push(self, *extra):
    return sh(
      "git",
      "push",
      "origin",
      "main",
      *extra,
      cwd=self.r,
      env=self.env,
      check=False,
    )

  def remote_head(self):
    return sh("git", "rev-parse", "main", cwd=self.remote).stdout.strip()


class Install(Base):
  def test_install_wraps_stock_and_is_idempotent(self):
    self.assertEqual(self.tool("status").stdout.strip(), "stock")
    self.assertEqual(self.tool("install").returncode, 0)
    self.assertEqual(self.tool("status").stdout.strip(), "installed")
    with open(os.path.join(self.hooks, "pre-push.stock")) as f:
      self.assertEqual(f.read(), STOCK)
    self.assertEqual(
      self.tool("install").returncode, 0
    )  # second run keeps the stock stub
    with open(os.path.join(self.hooks, "pre-push.stock")) as f:
      self.assertEqual(f.read(), STOCK)

  def test_install_repairs_after_pre_commit_reinstall(self):
    self.tool("install")
    # `pre-commit install` moves a foreign hook to .legacy and writes its own stub
    os.replace(
      os.path.join(self.hooks, "pre-push"),
      os.path.join(self.hooks, "pre-push.legacy"),
    )
    self.write_stock()
    self.assertEqual(self.tool("status").stdout.strip(), "stock")
    self.assertEqual(self.tool("install").returncode, 0)
    self.assertEqual(self.tool("status").stdout.strip(), "installed")
    self.assertFalse(
      os.path.exists(os.path.join(self.hooks, "pre-push.legacy"))
    )

  def test_install_without_any_hook_fails(self):
    os.unlink(os.path.join(self.hooks, "pre-push"))
    self.assertEqual(self.tool("status").stdout.strip(), "none")
    r = self.tool("install")
    self.assertEqual(r.returncode, 1)
    self.assertIn("pre-commit install", r.stderr)


class Push(Base):
  def setUp(self):
    super().setUp()
    self.assertEqual(self.tool("install").returncode, 0)

  def test_hooks_run_in_slot_at_pushed_commit_and_never_touch_shared_tree(self):
    sha = self.commit("a.py", "a = 1\n", "c1")
    self.write("b.py", "b = 'unstaged work of another session'\n")
    self.write(
      "a.py", "a = 'BAD unstaged edit on top'\n"
    )  # hook must see pushed a.py
    before = {
      p: os.stat(os.path.join(self.r, p)).st_mtime_ns for p in ("a.py", "b.py")
    }
    r = self.push()
    self.assertEqual(r.returncode, 0, r.stderr)
    self.assertEqual(self.remote_head(), sha)
    slot = os.path.join(self.parent, ".repo-commit-0")
    self.assertEqual(self.ctlf("cwd"), slot)
    self.assertEqual(
      self.ctlf("toplevel"), slot
    )  # GIT_DIR etc. did not leak from git push
    self.assertEqual(self.ctlf("head"), sha)
    self.assertEqual(self.ctlf("status"), "")  # nothing for pre-commit to stash
    self.assertEqual(self.ctlf("stdin").split()[1], sha)
    self.assertEqual(self.ctlf("args").split()[0], "origin")
    self.assertEqual(
      self.read("b.py"), "b = 'unstaged work of another session'\n"
    )
    self.assertEqual(self.read("a.py"), "a = 'BAD unstaged edit on top'\n")
    after = {
      p: os.stat(os.path.join(self.r, p)).st_mtime_ns for p in ("a.py", "b.py")
    }
    self.assertEqual(before, after)

  def test_edit_saved_while_hooks_run_survives(self):
    sha = self.commit("a.py", "a = 2\n", "c2")
    self.write("b.py", "b = 'v1'\n")
    open(os.path.join(self.ctl, "pause"), "w").close()
    res = {}
    t = threading.Thread(target=lambda: res.setdefault("r", self.push()))
    t.start()
    deadline = time.time() + 30
    while not os.path.exists(os.path.join(self.ctl, "paused")):
      self.assertLess(time.time(), deadline, "hook never started")
      time.sleep(0.05)
    self.assertEqual(
      self.read("b.py"), "b = 'v1'\n"
    )  # not stashed away mid-hook
    self.write("b.py", "b = 'v2 saved during hooks'\n")
    os.unlink(os.path.join(self.ctl, "pause"))
    t.join(60)
    self.assertEqual(res["r"].returncode, 0, res["r"].stderr)
    self.assertEqual(self.remote_head(), sha)
    self.assertEqual(self.read("b.py"), "b = 'v2 saved during hooks'\n")

  def test_killed_push_leaves_shared_tree_intact(self):
    # A push killed mid-hook would never restore a stash.
    self.commit("a.py", "a = 3\n", "c3")
    self.write("b.py", "b = 'must survive a kill'\n")
    open(os.path.join(self.ctl, "pause"), "w").close()
    p = subprocess.Popen(
      ["git", "push", "origin", "main"],
      cwd=self.r,
      env=self.env,
      stdout=subprocess.DEVNULL,
      stderr=subprocess.DEVNULL,
      start_new_session=True,
    )
    deadline = time.time() + 30
    while not os.path.exists(os.path.join(self.ctl, "paused")):
      self.assertLess(time.time(), deadline, "hook never started")
      time.sleep(0.05)
    os.killpg(p.pid, 9)
    p.wait()
    os.unlink(os.path.join(self.ctl, "pause"))
    self.assertEqual(self.read("b.py"), "b = 'must survive a kill'\n")

  def test_hook_failure_refuses_push(self):
    old = self.remote_head()
    self.commit("a.py", "a = 4\n", "c4")
    open(os.path.join(self.ctl, "fail"), "w").close()
    r = self.push()
    self.assertNotEqual(r.returncode, 0)
    self.assertIn("push refused", r.stderr)
    self.assertEqual(self.remote_head(), old)

  def test_bad_committed_content_is_caught_even_if_working_tree_is_fixed(self):
    old = self.remote_head()
    self.commit("a.py", "a = 'BAD'\n", "bad")
    self.write("a.py", "a = 'fixed but not committed'\n")
    self.assertNotEqual(self.push().returncode, 0)
    self.assertEqual(self.remote_head(), old)

  def test_branch_deletion_skips_hooks(self):
    sh("git", "push", "-q", "--no-verify", "origin", "main:tmp", cwd=self.r)
    r = sh(
      "git", "push", "origin", ":tmp", cwd=self.r, env=self.env, check=False
    )
    self.assertEqual(r.returncode, 0, r.stderr)
    self.assertFalse(os.path.exists(os.path.join(self.ctl, "cwd")))

  def test_missing_stock_stub_refuses_push(self):
    os.unlink(os.path.join(self.hooks, "pre-push.stock"))
    self.commit("a.py", "a = 5\n", "c5")
    r = self.push()
    self.assertNotEqual(r.returncode, 0)
    self.assertIn("install", r.stderr)


if __name__ == "__main__":
  unittest.main()
