#!/usr/bin/env bash
# repo-clean-check.sh — strict "is this repo fully landed?" check.
# Prints one BLOCK/WARN line per problem; exits 1 only if there is a BLOCK. Read-only apart from `git fetch`.
#
# BLOCK (exit 1): not on main, uncommitted/untracked files, unpushed commits on main.
# WARN (exit 0): extra worktrees, local branches with commits on no remote.
# INFO: the same, but reviewed (held) or with Git activity in the last 24 hours.
#
# Usage:   scripts/repo-clean-check.sh <repo-path> [--block-key]
# Remote:  ssh host "sudo -u user -H bash -s -- <repo-path>" < scripts/repo-clean-check.sh
set -uo pipefail
r="${1:?usage: repo-clean-check.sh <repo-path>}"
g() { git -c safe.directory="$r" -C "$r" "$@"; }
bad=0
block_evidence=""
# BLOCK = would lose or leave work out of a release (fails the check).
# WARN  = housekeeping (stale worktrees, side branches); reported, never blocks.
p() {
  echo "BLOCK $r: $1"
  bad=1
  block_evidence="$block_evidence"$'\n'"${2:-$1}"
}
w() { echo "WARN $r: $*"; }
finish() {
  if [ "$bad" = 1 ] && [ "${1:-}" = "--block-key" ]; then
    printf '%s\0%s' "$r" "$block_evidence" | python3 -c '
import hashlib
import sys

print("BLOCK-KEY", hashlib.sha256(sys.stdin.buffer.read()).hexdigest())'
  fi
  exit "$bad"
}
g rev-parse --git-dir >/dev/null 2>&1 || { p "not a git repo"; finish "${2:-}"; }
g fetch --quiet origin 2>/dev/null || p "cannot fetch origin"
branch="$(g branch --show-current)"
[ "$branch" = "main" ] || p "on '$branch', not main"
dirty="$(g status --porcelain)"
if [ -n "$dirty" ]; then
  full_dirty="$dirty"
  if [ "${2:-}" = "--block-key" ]; then
    full_dirty="$(g status --porcelain --untracked-files=all)"
  fi
  p "$(echo "$dirty" | wc -l | tr -d ' ') uncommitted/untracked file(s): $(echo "$dirty" | head -5 | tr '\n' ';')" \
    "uncommitted/untracked: $full_dirty"
fi
if commits="$(g rev-list @{u}..HEAD 2>/dev/null)"; then
  if [ -n "$commits" ]; then
    ahead="$(printf '%s\n' "$commits" | wc -l | tr -d ' ')"
    p "$ahead unpushed commit(s) on main" "unpushed commits: $commits"
  fi
else
  p "? unpushed commit(s) on main"
fi
# Record reviewed holds only in local Git config. Use one value per tip:
# git config --local --add releaseCheck.hold '<full SHA> refs/heads/topic'
# Append ' /absolute/worktree/path' in a separate value for a clean checkout.
# Remove with git config --local --unset-all releaseCheck.hold
holds="$(g config --local --get-all releaseCheck.hold || true)"
held() { grep -Fxq -- "$1" <<< "$holds"; }
# Work in progress is not stale. Creating a worktree or branch, committing and
# resetting all write its reflog; a missing reflog counts as old, so it warns.
recent() {  # $1=checkout $2=reflog path inside the git dir
  local log
  log="$(g -C "$1" rev-parse --path-format=absolute --git-path "$2" 2>/dev/null)" &&
    [ -n "$(find "$log" -mtime -1 2>/dev/null)" ]
}
extra="$(g worktree list --porcelain | grep '^worktree ' | tail -n +2 | sed 's/^worktree //')"
while IFS= read -r path; do
  [ -n "$path" ] || continue
  if [ -n "$holds" ] && ref="$(g -C "$path" symbolic-ref -q HEAD)" &&
     tip="$(g -C "$path" rev-parse HEAD)" && held "$tip $ref $path" &&
     changes="$(g -C "$path" status --porcelain -uall)" && [ -z "$changes" ]; then
    echo "INFO $r: reviewed worktree $path at $tip"
  elif recent "$path" logs/HEAD; then
    echo "INFO $r: worktree active in the last 24h: $path"
  else
    w "open worktree(s): $path"
  fi
done <<< "$extra"
# Only local commits unreachable from every remote need review.
unpushed=""
while read -r tip ref; do
  [ "$(g rev-list --count "$tip" --not --remotes 2>/dev/null)" != 0 ] || continue
  if held "$tip $ref"; then
    echo "INFO $r: reviewed branch $ref at $tip"
  elif recent "$r" "logs/$ref"; then
    echo "INFO $r: branch active in the last 24h: ${ref#refs/heads/}"
  else
    unpushed="$unpushed ${ref#refs/heads/}"
  fi
done < <(g for-each-ref --format='%(objectname) %(refname)' refs/heads)
[ -z "$unpushed" ] || w "local branch(es) with commits on no remote:$unpushed"
finish "${2:-}"
