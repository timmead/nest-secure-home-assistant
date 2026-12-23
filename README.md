# Secure Alarm Companion

Runs a discontinued Nest Secure alarm (Nest Guard, Nest Detect, Nest Tag) locally with Home Assistant: a Home Assistant app that hosts the local service, an integration that exposes the alarm, and an iOS app to set it up and operate it.

Status: early development. Not a certified or monitored alarm system. Use at your own risk.

Not affiliated with Google LLC. See `NOTICE` for attribution and trademarks.

## Development

    python3 -m venv .venv && .venv/bin/pip install pytest
    scripts/fetch-upstream.sh
    .venv/bin/python -m pytest

## Install (development)

1. In Home Assistant, open Settings → Apps → Repositories and add `https://github.com/timmead/nest-secure-home-assistant`.
2. Install Secure Alarm Companion.
3. Give the host a fixed LAN IP (a DHCP reservation). The app detects it; set *Advertised host (override)* only if the app page shows the wrong address.
4. On the app's Info tab, turn on *Start on boot* and *Watchdog*. Watchdog is off by default, and without it a crashed app is not restarted.
5. Start the app.
6. Open its page. It shows `UNPROVISIONED`.

Images exist only after the first publish on `main`. The first publish creates the GHCR packages as private, so make them public before installing.

## Install the integration (development)

1. In Home Assistant, open HACS → ⋮ → Custom repositories, add `https://github.com/timmead/nest-secure-home-assistant` with type *Integration*, and install *Secure Alarm Companion*. Without HACS, copy `custom_components/secure_alarm_companion` into your Home Assistant `config/custom_components/`.
2. Restart Home Assistant.
3. Settings → Devices & services shows a discovered *Secure Alarm Companion*; select *Add*. The app state sensor appears at once; the Guard and Detects appear when the Guard is enrolled.

HACS offers integration updates from the repository's GitHub releases (`v<version>`). For how the app and integration are released, see [docs/releasing.md](docs/releasing.md).
4. Optional: in the integration's *Configure* dialog, turn off arming and disarming without a code.

Integration tests: `uv venv -p 3.14 .venv-ha && VIRTUAL_ENV=.venv-ha uv pip install -r requirements-integration.txt`, then `.venv-ha/bin/python -m pytest -c tests/integration/pytest.ini tests/integration`.

Design: `docs/superpowers/specs/`. Plans: `docs/superpowers/plans/`.
