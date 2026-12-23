"""Home Assistant's update dialog shows the app's CHANGELOG.md. Without one it
prints "[object Object]", so every released version needs an entry."""
import re

from tests.app.conftest import ROOT

APP = ROOT / "app/secure_alarm_companion"


def test_changelog_has_an_entry_for_the_current_version():
    version = re.search(r'^version:\s*"([^"]+)"', (APP / "config.yaml").read_text(), re.M).group(1)
    changelog = (APP / "CHANGELOG.md").read_text()
    assert re.search(rf"^## {re.escape(version)}\s*$", changelog, re.M), version
