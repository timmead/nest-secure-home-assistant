# Releasing

The app and the integration have separate version numbers and reach Home Assistant in different ways. A change to either needs a version bump and a changelog entry in the same PR, or users will never be offered it.

## The app (Secure Alarm Companion, Home Assistant app store)

1. Bump `version` in `app/secure_alarm_companion/config.yaml`, `app/secure_alarm_companion/controller/sac_controller/__init__.py` and the version assertion in `tests/app/test_controller.py`.
2. Add a `## <version>` entry at the top of `app/secure_alarm_companion/CHANGELOG.md`. Home Assistant shows it in the update dialog. `tests/app/test_changelog.py` fails without it.
3. Merge to `main`. `.github/workflows/publish.yml` builds and tests both architectures and pushes `ghcr.io/timmead/{arch}-secure-alarm-companion:<version>`. Home Assistant offers the update once it refreshes the app store.

## The integration (HACS)

HACS offers an update only when there is a new **GitHub release**. Commits on `main` alone are not offered.

1. Bump `version` in `custom_components/secure_alarm_companion/manifest.json`.
2. Add a `## <version>` entry to `docs/integration-changelog.md`. `tests/test_integration_release.py` fails without it.
3. Merge to `main`. `.github/workflows/release-integration.yml` sees a manifest version with no release, then tags `v<version>` on the merge commit and publishes a release whose notes are that changelog section. You can also run it by hand from the Actions tab (workflow_dispatch).

Tags `v<version>` belong to the integration. App versions are not tagged.
