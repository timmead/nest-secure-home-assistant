#!/usr/bin/env bash
# Builds the iOS app's client and runs it against a real Home Assistant (tests/ios).
# Needs Swift 6.2 or later, and Python 3.14 with requirements-integration.txt as $PYTHON.
set -euo pipefail
cd "$(dirname "$0")/.."
swift build --package-path ios/CompanionKit --product companion-probe
SAC_PROBE="$(swift build --package-path ios/CompanionKit --show-bin-path)/companion-probe"
export SAC_PROBE
exec "${PYTHON:-python}" -m pytest -c tests/integration/pytest.ini tests/ios -v "$@"
