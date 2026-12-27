#!/usr/bin/env bash
# Keep source inspection and imports on one revision while other sessions edit.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCE_SHA="$(git -C "$REPO_ROOT" rev-parse HEAD)"
TEST_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/ccc-release-tests.XXXXXX")"
trap 'rm -rf "$TEST_ROOT"' EXIT

git clone --quiet --shared --no-checkout "$REPO_ROOT" "$TEST_ROOT/repo"
git -C "$TEST_ROOT/repo" checkout --quiet --detach "$SOURCE_SHA"
echo "Testing release source $SOURCE_SHA in $TEST_ROOT/repo"
cd "$TEST_ROOT/repo"
status=0
python3 -m pytest -q --tb=short tests/ || status=$?
if [ "$status" = 1 ]; then
  # One timing-sensitive test among thousands must not cost a release day.
  # Only a few failures qualify, and each must pass alone in a fresh process.
  LAST_FAILED=.pytest_cache/v/cache/lastfailed
  FAILURES="$(grep -c '::' "$LAST_FAILED" 2>/dev/null || true)"
  if [ "${FAILURES:-0}" -ge 1 ] && [ "$FAILURES" -le 3 ]; then
    FLAKY="$(grep '::' "$LAST_FAILED")"
    echo "Rerunning $FAILURES failed test(s) once in a fresh process"
    status=0
    python3 -m pytest -q --tb=short --lf --lfnf=none tests/ || status=$?
    [ "$status" != 0 ] || printf 'FLAKY (failed, then passed alone; needs a fix):\n%s\n' "$FLAKY"
  fi
fi
cd "$REPO_ROOT"
[ "$status" = 0 ] || exit "$status"

if [ "$(git -C "$REPO_ROOT" rev-parse HEAD)" != "$SOURCE_SHA" ]; then
  echo "Release source changed during tests; retry on the new revision." >&2
  exit 1
fi

DIRTY="$(git -C "$REPO_ROOT" status --porcelain --untracked-files=all | grep -vE 'README.md|docs/images' || true)"
if [ -n "$DIRTY" ]; then
  echo "Working tree changed during tests; commit changes and retry." >&2
  exit 1
fi
