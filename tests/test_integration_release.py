"""HACS offers integration updates only through GitHub releases, which the
release-integration workflow publishes from docs/integration-changelog.md."""
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "custom_components/secure_alarm_companion/manifest.json"
NOTES = ROOT / "scripts/integration-release-notes.sh"


def manifest_version() -> str:
    return json.loads(MANIFEST.read_text())["version"]


def notes(version: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(NOTES), version], capture_output=True, text=True)


def test_current_version_has_release_notes():
    result = notes(manifest_version())
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("- "), result.stdout  # the section's bullets, not its heading
    assert "## " not in result.stdout  # stops before the next version's section


def test_missing_version_fails():
    result = notes("9.9.9")
    assert result.returncode != 0
    assert "no changelog entry" in result.stderr


def test_workflow_releases_the_manifest_version():
    workflow = (ROOT / ".github/workflows/release-integration.yml").read_text()
    assert "custom_components/secure_alarm_companion/manifest.json" in workflow
    assert 'gh release create "v$VERSION"' in workflow
    assert "scripts/integration-release-notes.sh" in workflow
