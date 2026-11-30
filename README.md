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

Design: `docs/superpowers/specs/`. Plans: `docs/superpowers/plans/`.
