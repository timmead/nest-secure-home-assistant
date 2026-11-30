# Secure Alarm Companion

Runs a discontinued Nest Secure alarm (Nest Guard, Nest Detect, Nest Tag) locally with Home Assistant: a Home Assistant app that hosts the local service, an integration that exposes the alarm, and an iOS app to set it up and operate it.

Status: early development. Not a certified or monitored alarm system. Use at your own risk.

Not affiliated with Google LLC. See `NOTICE` for attribution and trademarks.

## Development

    python3 -m venv .venv && .venv/bin/pip install pytest
    scripts/fetch-upstream.sh
    .venv/bin/python -m pytest

Design: `docs/superpowers/specs/`. Plans: `docs/superpowers/plans/`.
