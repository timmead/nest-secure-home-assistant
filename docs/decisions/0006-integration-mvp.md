# 0006 — Integration MVP

Date: 2026-11-30. Status: accepted.

## Context

Plan 3 builds the Home Assistant integration against the simulator (upstream's real API running against a fake gateway), before the hardware arrives. Several choices had to be made without a real Guard to check them against.

## Decision

- **The service user is created only when the Guard has an owner, the user with `dict_key` 1.** Upstream gives a new user the smallest free `dict_key` and treats `dict_key` 1 as the owner. On an unprovisioned app `GET /users` is empty, and after the owner is deleted `dict_key` 1 is free, so in both cases ours would become the owner. Without an owner, arm and disarm without a code are unavailable and a warning is logged once.
- **Arm also sends the service passcode when no code is given.** History then reads "Home Assistant" and not "Owner".
- **A 60 s consistency refresh runs alongside the stream, and motion expiry is computed locally.** The `online` flag going stale is never pushed, and `last_motion_utc` is enough to expire motion without another request.
- **One config entry, `unique_id = "secure_alarm_companion"`, and the manifest does not set `single_config_entry`.** That flag would abort rediscovery before `async_step_hassio` runs, so a reinstalled app's new token could never reach the entry.
- **No SSE text fixture and no `expected_arm_time_ms`.** The SSE parser is tested with literal frames in upstream's format and the stream tests run against the live simulator; there is no countdown entity in the MVP.
- **No Guard ambient-motion entity.** The status carries no timestamp for it and it is never pushed, so it would stick on; plan 4 can decide with real recordings.
- **HACS validation ignores `brands`.** A new custom integration has no brand entry; the catalogue listing is deferred to plan 9.

## Also decided

- Upstream answers 503 whenever it cannot read Guard status (no state file yet, or the subscription is unconfirmed). The client treats any 503 as "no Guard status available": entities stay registered but show unavailable, and the app state sensor still reports. Ordinary offline (a stale subscription) answers 200 with `online: false`.
- Entities are added when the Guard and each Detect first appear.
- Guard connectivity stays available while the other entities go unavailable.
- The app state sensor polls the controller every 30 s.

## Consequences

- Code-less arm and disarm need an enrolled Guard with an owner (`dict_key` 1).
- The service passcode is also a keypad code (spec §6.3).
- Detect temperature is the battery temperature reading (`battery_temperature_c`), the only temperature upstream exposes.
