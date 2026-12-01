# Plan 3 results — Integration MVP

## Outcome

- Integration suite: 71 passed (`.venv-ha/bin/python -m pytest -c tests/integration/pytest.ini tests/integration -q`, Home Assistant 2026.10.4 on Python 3.14).
- Python 3.10 suite: 143 passed (`.venv/bin/python -m pytest -q`).
- CI jobs added: `integration`, `hassfest`, `hacs`. None has run yet; they run on the pull request.
- Task 1: the Mac Mini built the image and printed SMOKE-OK and CONTAINER-OK for app 0.1.1 (amd64).
- Task 8 history attribution: `history[0]["actor"] == "Home Assistant"` held in the simulator.

## Not verified

- A real Guard, so every state is simulated.
- Supervisor discovery reaching the integration on the Green.
- `/network/info` on the Green.
- HACS install from the custom repository.
- hassfest and HACS until the pull request's CI runs.

## Inputs for plan 4

- Check that `last_motion_utc`, `online`, `combined_alarm_state`, `power.ac_present` and `battery_temperature_c` behave on real hardware as the simulator models them.
- Check that the service user's passcode push reaches the Guard (spike S6).
- Record whether a code-less disarm shows as "Home Assistant" in the Guard's own history.
- Upstream drops Detects that are not listed in the settings file from `/status` whenever any user is saved: enrolment (`write_guard_settings`) writes no `detects` list, and a later user save then writes `detects: []`. Right after enrolment `GET /users` returns the owner, so the integration would create its user at once and that save could hide every Detect. The simulator seed lists its Detect, so the tests do not show this. On real hardware: turn *Actions without a code* off in the integration's Configure dialog before enrolling the Guard; after enrolment, check whether the settings file lists the Detects; only then turn it on. The fix belongs in an upstream patch: `save_settings_with_users` should keep the live Detects when the existing settings file has no `detects` list.
- Upstream answers 503 whenever it cannot read Guard status (no state file yet, or the subscription is unconfirmed, as with `counter_sub_confirmed: false`); the integration treats any 503 as "no Guard status available" (entities unavailable, app state sensor still reports). In the simulator, ordinary offline is a stale subscription and answers 200 with `online: false`. Confirm how a real Guard's offline status looks.
- Upstream reuses a deleted user's id for the next created user, so the integration matches its service user by id and by name and role, and re-reads `GET /users` before replacing, rotating or removing it. Check this on real hardware.
- The service user is deleted when the integration is removed (best effort; if the app is unreachable a warning asks the user to remove it in the app). Turning code-less arm and disarm off removes it, even with an in-flight action. Removal waits for an in-flight action, and a user created while the entry is being removed is deleted by the call that made it.

## Inputs for plan 6

- `changed_by` and events need the structured actor.
- The reconfigure flow.
- Diagnostics redaction of `service_user.pin` and `token`.
- `DeviceInfo(via_device=...)` must become `via_device_id` before Home Assistant 2027.8 (deprecation warning today).
- The service user is created only while a `dict_key` 1 user (the owner) exists; without one, code-less arm and disarm are unavailable and a warning is logged once. Give the user a clearer message than "A code is required".
- If the Guard owner is deleted, the Home Assistant user can become the last user and upstream refuses to delete it; the options flow then reports "Cannot reach the app". Give a better message.

## Manual acceptance on the Green

1. [ ] Update the app to 0.1.1 and check that the page shows the detected address.
2. [ ] Install the integration with HACS or by copying it.
3. [ ] Accept the discovered entry and check that *App state* reads "Waiting for the Guard".
4. [ ] Before enrolling the Guard, open the integration's Configure dialog and turn off *Allow arming and disarming without a code* (*Actions without a code*). Otherwise the integration creates its Guard user as soon as the owner exists, and that save can hide every Detect (see the plan 4 inputs).
5. [ ] After plan 4 enrols the Guard, check that the panel and the sensors appear, and check whether the settings file lists the Detects.
6. [ ] Only if it does, turn *Allow arming and disarming without a code* back on and check that the "Home Assistant" Guard user appears and the Detects stay in `/status`.
