# Set up a dev environment

This page shows developers how to build a HPCPerfStats development environment on an Enterprise Linux 9 host, from the host packages to Claude Code and a green test run.
Use it when you set up a new development host or a fresh clone, and `scripts/dev/check_dev_env.sh` checks every stage when you are done.

## Prerequisites

- An Enterprise Linux 9 host (tested on Rocky Linux 9.8) with root access through `sudo` for stage 1 and the Podman setup in stage 5.
- A login account for development; every stage except stage 1 and the Podman root steps runs as that account.
- A directory you choose as the workspace root, written `<WORKSPACE_ROOT>` below. The checkout is `<WORKSPACE_ROOT>/HPCPerfStats` and the virtualenv is `<WORKSPACE_ROOT>/.venv`; scripts and hooks find the virtualenv as `../.venv` from the checkout, so keep both names.

The versions below are the ones this page was tested with.

## 1. Host packages

This stage runs as root.

**Do:** enable EPEL and CRB, enable the Node.js 24 module stream, then install the toolchain:

```bash
sudo dnf install -y epel-release
sudo dnf config-manager --set-enabled crb
sudo dnf module enable -y nodejs:24
sudo dnf install -y git-core gcc gcc-c++ make cmake \
  pkgconf-pkg-config autoconf automake libtool clang \
  python3.14 python3 podman podman-compose nodejs npm
```

`podman-compose` comes from EPEL.
The system `python3` (3.9 or later) runs the Claude Code hooks and the `git isolated-commit` helpers; Python 3.14 runs everything else.

**Verify:** each tool prints its version and `crb` is enabled:

```bash
python3.14 --version
python3 --version
podman --version
podman-compose version
node --version
clang --version | head -n 1
dnf repolist --enabled | grep -i crb
```

Expected output (tested versions):

```text
Python 3.14.8
Python 3.9.25
podman version 5.8.2
podman version 5.8.2
podman-compose version 1.5.0
v24.22.3
clang version 21.1.8 (RESF 21.1.8-2.el9)
crb                 Rocky Linux 9 - CRB
```

## 2. Workspace layout

**Do:** from `<WORKSPACE_ROOT>`, clone the repository with its submodules as `HPCPerfStats` and create the virtualenv next to it:

```bash
git clone --recurse-submodules \
  https://github.com/TACC/hpcperfstats.git HPCPerfStats
python3.14 -m venv .venv
```

The submodules are the vendored agent skills (see [Skills](#skills)).
In a clone made without `--recurse-submodules`, run `git -C HPCPerfStats submodule update --init`.

**Verify:** from `<WORKSPACE_ROOT>`:

```bash
.venv/bin/python3 --version
git -C HPCPerfStats rev-parse --show-toplevel
git -C HPCPerfStats submodule status
```

Expected output: `Python 3.14.8` (or later), then `<WORKSPACE_ROOT>/HPCPerfStats`, then one line per submodule that starts with a space (a leading `-` means it was not checked out).

## 3. Dev tools and git hooks

**Do:** from the checkout, install the dev extras, the pre-commit and pre-push hooks and the frontend packages (`npm ci`), then the test extras:

```bash
./scripts/install-git-hooks.sh
../.venv/bin/pip install -e ".[test]"
```

`install-git-hooks.sh` stops with `workspace venv missing` when `../.venv/bin/python3` does not exist.
[Run tests](run-tests.md#run-git-hooks-and-static-analysis) lists what each hook stage runs.

**Verify:** from the checkout:

```bash
../.venv/bin/pre-commit --version
../.venv/bin/pytest --version
grep -l pre-commit .git/hooks/pre-commit .git/hooks/pre-push
ls -d hpcperfstats/site/frontend/node_modules
```

Expected output: the `pre-commit` and `pytest` versions, both hook paths and the `node_modules` path, with no error.

## 4. Monitor build

**Do:** from `HPCPerfStats/monitor`, build the pinned static dependencies into `<WORKSPACE_ROOT>/.build/prefix-static` and `hpcperfstatsd` into `monitor/.build-static`, then run the monitor tests:

```bash
./scripts/build_static_bundle.sh
make -C .build-static check
```

[Build and test](../../../monitor/README.md#build-and-test) in the monitor README describes the build options.

**Verify:** from `HPCPerfStats/monitor`:

```bash
ls ../../.build/prefix-static/lib/libev.a \
  ../../.build/prefix-static/lib/librabbitmq.a
ls .build-static/src/hpcperfstatsd
```

Expected output: the three paths, with no error; `make -C .build-static check` above exits 0 and every test summary shows `# FAIL:  0`.

## 5. Dev compose stack

Development and test stacks run under rootless Podman, with every storage, cache and temporary path below `/data`.
The Podman setup has root steps; they are the same as for a site install.

**Do:** set up rootless Podman, then the local Compose file and INI:

1. Set up rootless Podman as in [Install rootless Podman](../../tutorials/install-hpcperfstats.md#step-1-install-rootless-podman), [Keep Podman storage under `/data`](../../tutorials/install-hpcperfstats.md#step-2-keep-podman-storage-under-data) and [Allocate subordinate IDs](../../tutorials/install-hpcperfstats.md#step-3-allocate-subordinate-ids-and-enable-linger), for your login account.

2. From the checkout, create the local Compose file and INI from their templates:

   ```bash
   cp docker-compose.yaml.example docker-compose.yaml
   cp hpcperfstats.ini.example hpcperfstats.ini
   ```

3. Start the development project `hpcperfstats-dev` on unprivileged ports:

   ```bash
   tests/run_podman_development_stack_verify.sh
   ```

**Verify:** from the checkout:

```bash
F='{{.Host.Security.Rootless}} {{.Store.GraphRoot}}'
F="$F {{.Store.VolumePath}}"
podman info --format "$F"
```

Expected output: `true /data/podman/<USER>/storage /data/podman/<USER>/volumes`, where `<USER>` is your login name.
`tests/run_podman_development_stack_verify.sh` ends with `PODMAN_DEVELOPMENT_STACK_OK`.

## 6. Commit helpers

`pre-commit` stashes every unstaged change in the checkout while its hooks run, so an edit another agent or editor saves in that window can be lost.
`git isolated-commit` runs the commit and its hooks in a worktree slot next to the checkout (`<WORKSPACE_ROOT>/.HPCPerfStats-commit-<N>`) and touches only the paths you name.
`git isolated-push install` replaces the `pre-push` hook with a wrapper that runs the pre-push hooks the same way, in a slot checked out at the pushed commit; you then push with plain `git push`.

**Do:** from the checkout, link both helpers into `~/.local/bin` (which must be on `PATH`), add the ignored files that hooks need inside a slot, and install the pre-push wrapper (after step 3, because `pre-commit install` overwrites it):

```bash
mkdir -p ~/.local/bin
ln -s "$PWD/scripts/dev/isolated_commit.py" \
  ~/.local/bin/git-isolated-commit
ln -s "$PWD/scripts/dev/isolated_push.py" \
  ~/.local/bin/git-isolated-push
git config --add isolated-commit.link hpcperfstats.ini
git config --add isolated-commit.link \
  hpcperfstats/site/frontend/node_modules
git isolated-push install
```

Point the helpers at the module that provides the session git lock, so concurrent sessions wait for each other (`check_dev_env.sh` stage 6 fails while it is unset on a host where `~/.claude/hooks/session_presence.py` is installed):

```bash
git config isolated-commit.lockmodule <LOCK_MODULE>
```

`<LOCK_MODULE>`: the path of the lock module's `.py` file (absolute, `~/`, or relative to the checkout).
The environment variable `HPC_ISOLATED_COMMIT_LOCKMODULE` sets the same path.
Without a lock module the helpers print a warning and still advance the branch by compare-and-swap, so a moved `HEAD` aborts the commit instead of overwriting it.

To commit, name every path you changed:

```bash
git isolated-commit -m "<MESSAGE>" -- <PATHS>
```

`<MESSAGE>`: the commit message; `<PATHS>`: the paths you changed.

**Verify:** from the checkout:

```bash
readlink -f ~/.local/bin/git-isolated-commit
readlink -f ~/.local/bin/git-isolated-push
command -v git-isolated-commit git-isolated-push
git config --get-all isolated-commit.link
git isolated-push status
```

Expected output: `<WORKSPACE_ROOT>/HPCPerfStats/scripts/dev/isolated_commit.py` and `.../isolated_push.py`, then the two `~/.local/bin` paths, then a list that contains `hpcperfstats.ini` and `hpcperfstats/site/frontend/node_modules`, then `installed`.
`stock` means a later `pre-commit install` replaced the wrapper; run `git isolated-push install` again.

## 7. Claude Code

The checkout holds the agent configuration: `CLAUDE.md`, `.claude/settings.json`, `.claude/hooks/`, `.claude/rules/` and `.claude/skills/`.
The hooks in `.claude/settings.json` run as your account on every prompt, edit, shell command and stop once you trust the folder.

> [!WARNING]
> Read `.claude/settings.json` and every script under `.claude/hooks/` before you accept the trust dialog, and again after a pull that changes them.
> Project settings and hooks run code on your host.

**Do:** install and configure Claude Code for the checkout:

1. Install Claude Code 2.1.295 or later (tested with 2.1.335); 2.1.295 is the first release with the hook `onFailure` setting, and it includes the 2.1.84 fix for project settings that took effect before the trust dialog.

2. From the checkout, create your local, gitignored copies:

   ```bash
   cp CLAUDE.local.md.example CLAUDE.local.md
   cp .claude/settings.local.json.example \
     .claude/settings.local.json
   ```

3. In `.claude/settings.local.json`, set `env.HPCPERFSTATS_AGENT_PROFILE` to the trees you work on:

   | Value       | Edits                                                                                  |
   | ----------- | -------------------------------------------------------------------------------------- |
   | `container` | Default. `monitor/` is read-only; a monitor edit asks for your confirmation.           |
   | `monitor`   | Monitor work; an edit outside `monitor/` asks for your authorization.                  |
   | `dual`      | Both trees; each path follows its own rules (`.claude/rules/monitor/` for `monitor/`). |

4. Start Claude Code in the checkout, not in `<WORKSPACE_ROOT>`, and accept the trust dialog after the review above:

   ```bash
   claude
   ```

The permission rules in `.claude/settings.json` (ask before a plain `git commit` or `--no-verify`, deny `git add -A`) are not a security boundary: they match command text, so forms such as `git -C <DIR> commit` or `sh -c '...'` pass them.
The project PreToolUse Bash hook is the real commit check: it denies a plain `git commit` whenever `pre-commit` would stash other work.

**Verify:** run these checks from the checkout:

```bash
claude --version
```

Expected output: `2.1.335 (Claude Code)` or any version from 2.1.295 on.
In the Claude Code session:

1. `/hooks` lists the project hooks, which run scripts under `.claude/hooks/`.
2. `/context` lists `CLAUDE.md` and the always-on rules from `.claude/rules/`.
3. Ask for an edit to `README.md` without loading any rule: the edit is denied and the message names the rules to read first.

### Skills

The checkout installs the skills the project works with: each is a directory under `.claude/skills/`, and Claude Code loads project skills from there with no install step and no personal copy.
Two of them come from upstream repositories as git submodules pinned to a commit, which the `--recurse-submodules` clone in step 2 checks out:

- `unlazy` is the submodule `.claude/skills/unlazy` (`https://github.com/Leonxlnx/unlazy`).
- `awesome-code-cleanup` lives in a repository of many skills, the submodule `vendor/awesome-agent-skills` (`https://github.com/khasky/awesome-agent-skills`); `.claude/skills/awesome-code-cleanup` is a relative symlink to its `skills/awesome-code-cleanup/`, because Claude Code loads only `.claude/skills/<name>/SKILL.md`.

| Skill                  | Use                                                                                                   |
| ---------------------- | ----------------------------------------------------------------------------------------------------- |
| `unlazy`               | Gates before work and verified evidence before a done report; required to implement every plan.       |
| `awesome-code-cleanup` | The behavior-preserving code cleanup pass that every non-trivial change runs before its close review. |
| `operator-commands`    | Copy/paste command shapes for operator diagnostics on the site hosts and compute nodes.               |
| `close`, `todo`        | The close sequence (`/close`) and the workspace backlog (`/todo`).                                    |

The `unlazy` scripts run with the Node.js from step 1, and the project Stop hook (`.claude/hooks/unlazy_stop_gate.py`) runs its stop check, so the skill's own `install-hooks.mjs` is not used.
To update a submodule skill, check out the new upstream commit inside the submodule and commit the changed submodule pointer on its own; the other skills are plain files in the checkout.

**Verify:** from the checkout:

```bash
ls .claude/skills/unlazy/SKILL.md \
  .claude/skills/awesome-code-cleanup/SKILL.md
node .claude/skills/unlazy/scripts/gate-check.mjs --help \
  | head -n 1
```

Expected output: both `SKILL.md` paths, then the first usage line of `gate-check.mjs`.
In the Claude Code session, `/skills` lists `unlazy` and `awesome-code-cleanup` as project skills.

## 8. Tests

**Do:** from the checkout, run the host suite, the hook and helper tests, and one compose database workflow:

```bash
../.venv/bin/python3 scripts/run_tests.py --no-django
../.venv/bin/python3 -m pytest -q \
  hpcperfstats/tests/test_claude_hooks.py scripts/dev/tests
tests/run_db_pytest_workflow.sh
```

`--no-django` deselects the tests that need the default database; `tests/run_db_pytest_workflow.sh` runs them in the test compose project `hpcperfstats-test`.
[Run tests](run-tests.md) covers the complete check and every workflow.

**Verify:** both pytest runs end with a summary line that reports `passed` and no `failed` or `error`, and the workflow ends with `DB pytest workflow completed.` and exits 0.

## Verify the result

To check every stage at once, run the checker from the checkout:

```bash
scripts/dev/check_dev_env.sh
```

It prints one line per stage, `PASS <N>-<SLUG> <DETAIL>` or `FAIL <N>-<SLUG> <DETAIL>`, and exits 0 only when all eight pass.
It is read-only: it starts no container and runs no test; stage 5 checks the Compose file, the INI and the Podman storage, and stage 8 only collects the host suite (`pytest --co`).
The interactive checks of stage 7 (`/hooks`, `/context`, the denied edit) and the test runs of stage 8 stay manual.

`--prefix <WORKSPACE_ROOT>` checks another layout; the stage 6 links are looked up in `$HOME/.local/bin`, so a scratch `HOME` checks a scratch layout.

## Troubleshooting

- `FAIL 1-host-packages CRB repository not enabled`: run `sudo dnf config-manager --set-enabled crb`; the checker reads the cached repository list (`dnf -C`), so run `sudo dnf makecache` once after enabling it.
- `install-git-hooks.sh` fails with `workspace venv missing`: create `<WORKSPACE_ROOT>/.venv` (stage 2) first.
- `FAIL 5-compose podman storage not under /data`: the rootless `storage.conf` or `containers.conf` still uses the default paths; redo the `/data` storage step in stage 5 and run `podman system migrate`.
- `git: 'isolated-commit' is not a git command`: `~/.local/bin` is not on `PATH`.
- `FAIL 6-isolated-commit ... want ...`: `~/.local/bin/git-isolated-commit` points at another copy of the helper; replace the link as in stage 6.
- Claude Code edits files without asking for rules, or `/hooks` lists no project hook: the session was started outside the checkout, or the trust dialog was declined; restart `claude` in the checkout.

## Related

- [Run tests](run-tests.md)
- [Install HPCPerfStats](../../tutorials/install-hpcperfstats.md)
- [Monitor build and test](../../../monitor/README.md#build-and-test)
- [Documentation style](../../reference/documentation-style.md)
