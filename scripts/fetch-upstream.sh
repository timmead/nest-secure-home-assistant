#!/usr/bin/env bash
# Check out the pinned upstream commit into .upstream/ (git-ignored).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=/dev/null
source "$ROOT/upstream.lock"
DEST="$ROOT/.upstream"
if [[ ! -d "$DEST/.git" ]]; then
  git init -q "$DEST"
  git -C "$DEST" remote add origin "$UPSTREAM_REPO"
fi
git -C "$DEST" fetch -q --depth 1 origin "$UPSTREAM_COMMIT"
git -C "$DEST" checkout -q --detach FETCH_HEAD
echo "upstream at $(git -C "$DEST" rev-parse HEAD)"
