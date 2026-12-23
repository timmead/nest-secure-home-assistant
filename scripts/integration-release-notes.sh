#!/usr/bin/env bash
# Print the release notes for one integration version from docs/integration-changelog.md.
# Usage: integration-release-notes.sh <version>   (fails if the version has no section)
set -euo pipefail
version="${1:?usage: integration-release-notes.sh <version>}"
changelog="$(dirname "$0")/../docs/integration-changelog.md"
notes="$(awk -v want="## $version" '
  $0 == want { on = 1; next }
  on && /^## / { exit }
  on { print }
' "$changelog")"
if [[ -z "${notes//[[:space:]]/}" ]]; then
  echo "no changelog entry for integration $version in docs/integration-changelog.md" >&2
  exit 1
fi
printf '%s\n\nWorks with the Secure Alarm Companion app; install or update through HACS.\n' \
  "$(printf '%s\n' "$notes" | sed -e '/./,$!d')"
