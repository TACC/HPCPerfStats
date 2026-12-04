#!/usr/bin/env bash
# Undo the workspace-root cut-over of the Claude-only dev install (plan
# Group J steps 4-6) from the archive tar that step 2 wrote. Together with
# `git revert <commit-4>` in the checkout it returns the old setup.
#
# Usage: reverse_cutover.sh [--apply] ARCHIVE_TAR
#   ARCHIVE_TAR  archive/cursor-era/ws-config-<date>.tar under the workspace
#                root (holds the old workspace config dir, .claude/ with its
#                settings.local.json, CLAUDE.md and the files step 6 deleted)
#   --apply      make the changes; without it every action is only printed
#
# Environment: WS overrides the workspace root (default: the parent of the
# checkout holding this script); BIN_DIR overrides ~/.local/bin.
#
# What it does, in order:
#   1. refuses when the archive is missing or unreadable, or when any path it
#      would restore already exists in the workspace root (nothing is
#      overwritten);
#   2. extracts the archive into the workspace root (undoes step 6 and brings
#      back .claude/settings.local.json);
#   3. moves live plans from HPCPerfStats/.plans/ back into the old plans dir,
#      HPCPerfStats/.plans/TODO.md back to <ws>/TODO.md, every scope under
#      HPCPerfStats/.unlazy/ except locks/ and HPCPerfStats/.unlazy-retired/
#      back to <ws>/, and archive/cursor-era/{plans,exported chats} back to
#      their old places (undoes step 4);
#   4. points ~/.local/bin/git-isolated-commit and git-isolated-push back at
#      ~/.claude/hooks/isolated_{commit,push}.py when those files exist.
# It does not touch git history, the auto-memory copy (step 5 only added a
# directory) or recall memories.
set -euo pipefail

usage() {
  sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'
  exit "${1:-0}"
}

APPLY=0
ARCHIVE=""
for arg in "$@"; do
  case "$arg" in
    --apply) APPLY=1 ;;
    -h | --help) usage 0 ;;
    -*) echo "unknown option: $arg" >&2; usage 2 ;;
    *) ARCHIVE="$arg" ;;
  esac
done
[[ -n "$ARCHIVE" ]] || usage 2

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
CHECKOUT="$(cd "$SCRIPT_DIR/../.." && pwd -P)"
WS="${WS:-$(dirname "$CHECKOUT")}"
BIN_DIR="${BIN_DIR:-$HOME/.local/bin}"
OLD_NAME="cur""sor"
OLD_DIR="$WS/.$OLD_NAME"
OLD_PLANS="$OLD_DIR/plans"
ERA="$WS/archive/$OLD_NAME-era"

run() {
  echo "+ $*"
  if [[ "$APPLY" -eq 1 ]]; then
    "$@"
  fi
}

die() {
  echo "reverse_cutover: $*" >&2
  exit 1
}

[[ -r "$ARCHIVE" ]] || die "archive not readable: $ARCHIVE"
mapfile -t TOP < <(tar -tf "$ARCHIVE" | sed 's|^\./||; s|/.*||' | sort -u)
[[ "${#TOP[@]}" -gt 0 ]] || die "archive is empty: $ARCHIVE"
for name in "${TOP[@]}"; do
  [[ -n "$name" && "$name" != "." ]] || continue
  if [[ -e "$WS/$name" ]]; then
    die "$WS/$name exists; move it away first (nothing is overwritten)"
  fi
done

echo "workspace root: $WS"
echo "checkout:       $CHECKOUT"
[[ "$APPLY" -eq 1 ]] || echo "dry run: pass --apply to make these changes"

run tar -xf "$ARCHIVE" -C "$WS"

if [[ -d "$CHECKOUT/.plans" ]]; then
  run mkdir -p "$OLD_PLANS"
  for plan in "$CHECKOUT"/.plans/*.plan.md; do
    [[ -e "$plan" ]] || continue
    run mv -n "$plan" "$OLD_PLANS/"
  done
  if [[ -e "$CHECKOUT/.plans/TODO.md" ]]; then
    run mv -n "$CHECKOUT/.plans/TODO.md" "$WS/TODO.md"
  fi
fi

if [[ -d "$CHECKOUT/.unlazy" ]]; then
  run mkdir -p "$WS/.unlazy"
  for scope in "$CHECKOUT"/.unlazy/*; do
    [[ -e "$scope" && "$(basename "$scope")" != "locks" ]] || continue
    run mv -n "$scope" "$WS/.unlazy/"
  done
fi
if [[ -d "$CHECKOUT/.unlazy-retired" && ! -e "$WS/.unlazy-retired" ]]; then
  run mv "$CHECKOUT/.unlazy-retired" "$WS/.unlazy-retired"
fi

if [[ -d "$ERA/plans" ]]; then
  run mkdir -p "$OLD_PLANS"
  for plan in "$ERA"/plans/*; do
    [[ -e "$plan" ]] || continue
    run mv -n "$plan" "$OLD_PLANS/"
  done
fi
CHATS="exported-$OLD_NAME-chats"
if [[ -d "$ERA/$CHATS" && ! -e "$WS/$CHATS" ]]; then
  run mv "$ERA/$CHATS" "$WS/$CHATS"
fi

for tool in commit push; do
  src="$HOME/.claude/hooks/isolated_$tool.py"
  if [[ -f "$src" ]]; then
    run mkdir -p "$BIN_DIR"
    run ln -sfn "$src" "$BIN_DIR/git-isolated-$tool"
  fi
done

echo "next: git -C \"$CHECKOUT\" revert <commit-4 sha> (not done here)"
