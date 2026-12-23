# Safe Settings Push (0.3.2) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Settings reach the Guard only through an app-run job. The job sends them in stages and rolls back on its own, so a settings push can never again leave the Guard without a live subscription.

**Architecture:**
- The gateway stops reading upstream's `guard-settings.json`. It reads an app-owned `sac/gateway-settings.json`, which exists only while a push job is running.
- Gateway patch 0004 makes three changes:
  - it never holds up the Guard's SubscribeRequest with an initial settings notify;
  - it honours a per-file trait allowlist;
  - it records the phase, timeouts and completion of each push in the WDM live-state file.
- A controller module, `settings_push.py`, pushes in stages: setup complete, then app keys, then passcodes, then everything. It writes the gateway file, watches the live-state file for the Guard's answer and for subscription health, and removes the file after every attempt.

**Tech Stack:** Python 3.10 (controller; stdlib only, pytest), C++ (upstream `wyse_owner_service_v2.cpp` via a git patch), Docker, s6.

**Spec:** No separate spec doc. The design was approved in the conversation on 2026-12-23. The evidence is in the memory file `real-guard-findings.md` (entry "The Guard drops upstream's settings notification") and is summarised under "Evidence" below. Rulings made without a spec are provisional.

## Evidence (from the real Guard's app log, app 0.3.1)

```
WDM guard SubscribeRequest src=0x18b43000004052c7 subId=0x0000000000001001 timeout=120
WDM settings initial notify sent traits=12 subId=0x...1001 ver=3 err=0
(Guard: WRM ack only, no StatusReport)
WDM settings initial notify timed out subId=0x...1001
WDM SubscribeResponse subId=0x...1001 timeout=120 err=0
WDM counter SubscribeRequest traits=14 subId=0x...1001 err=0
WDM counter-sub StatusReport(profile=0x0000000b code=0x0028)   <- WDM InvalidSubscriptionID
```

- `/api/v1/status` has returned 503 ever since, and every Home Assistant entity is unavailable.
- Live data stopped at the first press of Finish setup (10:29). That is when the settings file first appeared and the gateway pushed settings into a live subscription.

## Global Constraints

- Version **0.3.2**: `config.yaml`, `sac_controller/__init__.py`, the version test in `tests/app/test_controller.py`, and a `## 0.3.2` entry in `app/secure_alarm_companion/CHANGELOG.md`. The test in `tests/app/test_changelog.py` enforces the changelog entry.
- Never edit `.upstream/`. Upstream changes go in `app/secure_alarm_companion/patches/`, applied in the Dockerfile.
- The passcode, fabric secret and app keys are never logged, never returned in an API or status response, and never put in argv or env. The gateway file holds them, so it is written with mode `0600` by the controller, which runs as user `sac`, the same user as the gateway.
- Write files atomically: mkstemp in the same directory, chmod 0600, fsync, `os.replace`. `staging._copy` shows the pattern.
- Trait IDs are written as 8 lowercase hex digits, no `0x`, comma-separated, e.g. `00001401,0000001d`.
- Stages, in order and exactly:
  - `setup_complete` → `00001401`
  - `app_keys` → `00001401,0000001d`
  - `passcodes` → `00001401,0000001d,00000e01,00000d02`
  - `all` → no allowlist, so the gateway sends every trait (upstream behaviour)
- Success ack: `ack_profile == "0x00000000"` and `ack_code == "0x0000"`.
- Timings in `settings_push.py`:
  - `LIVE_WAIT_S = 300`: wait for live data before the first stage;
  - `ACK_WAIT_S = 30`: per stage;
  - `LOST_GRACE_S = 20`: live data may be missing this long within a stage before the stage counts as `lost_subscription`;
  - `RECOVER_WAIT_S = 600`: after a rollback;
  - `POLL_S = 2`;
  - stale threshold `STALE_S = 300` (upstream's `STALE_THRESHOLD_SECONDS`).
- Commits end with:
  ```
  Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
  Claude-Session: https://claude.ai/code/session_01WFFvignLnRMHhNN7hR3oN4
  ```
- Tests: `.venv/bin/python -m pytest tests/app -q` (currently 226 pass).

## Review Focus

1. **The app restarts mid-push.** A leftover `gateway-settings.json` must be removed at controller start, and by the lifecycle loop whenever no push is running. Otherwise the gateway would push settings with nobody watching. Pinned in Task 3.
2. **The Guard accepts part 1 but times out on part 2** (or the reverse). The stage counts as accepted only when `settings_push.complete` is true for this push's version. Pinned in Task 2, test `test_part_two_timeout_is_no_reply`.
3. **A stale ack from an earlier push sits in the state file.** Only an ack whose `data_version` equals the version this stage wrote counts. Pinned in Task 2, test `test_stale_ack_from_older_version_is_ignored`.
4. **The live-state file is missing or half-written while the gateway restarts.** It must read as "not live", never as an exception that kills the job. Pinned in Task 2, test `test_unreadable_state_is_not_live`.
5. **An allowlist leaves part 1 or part 2 with no traits**, as stage `setup_complete` does with part 2. The gateway must skip that empty part rather than send an empty notify, and still set `complete`. Pinned in Task 1 by a patch-content test. Proven only on hardware.

---

### Task 1: Gateway patch 0004 (no initial notify, trait allowlist, push phase in the live state)

**Files:**
- Create: `app/secure_alarm_companion/patches/0004-safe-settings-push.patch`
- Modify: `app/secure_alarm_companion/Dockerfile`: apply 0004 in step 3c/3d, from `/build`, after `0002` (same `git apply` chain as 0001/0002)
- Modify: `app/tests/smoke.sh`: `grep -aq "sac_push_traits" /usr/local/bin/owner-service-v2` (exit 1 when missing, written as `if ! grep ...; then echo ...; exit 1; fi`). The `smoke.sh` body is inside a single-quoted `bash -euc '...'`, so **no apostrophes** anywhere in added lines, comments included.
- Test: `tests/app/test_patches.py`

**Interfaces:**
- Produces, for Task 2: the gateway reads `WYSE_GUARD_SETTINGS_PATH`, the same env var as now. Two new things in that JSON file:
  - a top-level string `"sac_push_traits"`: the allowlist; absent or empty means all traits;
  - the existing `"version"`, which upstream already honours as the data version when it is greater than the gateway's counter.
- Produces: `settings_push` in the live-state JSON gains:
  - `"phase"`: `"update-p1"` | `"update-p2"` | `"update-p1-timeout"` | `"update-p2-timeout"`;
  - `"complete"`: bool;
  - `"traits"`: the allowlist string used, `""` for all.
  - On a timeout, `ack_profile` is `"0xffffffff"` and `ack_code` is `"0xffff"`, with `data_version` set to the push's version.

Source: `.upstream/server/owner-service/wyse_owner_service_v2.cpp`. The Dockerfile copies it to `/build/owner-service/` and applies `0001-listen-address.patch` to it first. Generate 0004 against the post-0001 file, as patch 0003 was generated: inside the `sac-builder:local` image on the Mac Mini (`ssh timmead@192.168.1.225`, prefix `export PATH=/usr/local/bin:$PATH;`), at `/build`, commit the current state, edit, `git diff`. If `/build` is not a git repo there, `git init` and commit first.

Required behaviour:
1. **Inbound Guard SubscribeRequest** (the `gPendingInboundSub` branch, around line 3745 upstream):
   - always reply straight away, via `SendSubscribeResponseAndLaunchCounter(ec)`;
   - never send the initial settings notify;
   - do not touch `gLastSettingsStamp` there, so the periodic loop (around line 3245) pushes the file once `guardReady`.
   - Leave the Detect inbound path unchanged.
2. **Allowlist**:
   - `LoadGuardSettings` parses `sac_push_traits` into `GuardSettingsConfig` (new field `std::set<uint32_t> pushTraits`; empty means all).
   - `BuildServiceSettingsNotification` writes a trait only when it is allowed. Every trait-writing call is gated: `WriteApplicationKeysTrait` (`0x0000001d`), each `BeginServiceDataElement`, and each `WriteEmptyDictServiceTrait`.
3. **Empty parts**: in the periodic push and in `HandleWdmSettingsPushAck`, a part that builds with `traitCount == 0` is not sent. An empty part 1 goes straight on to part 2. An empty part 2 means the push is complete.
4. **Live state**:
   - `RecordSettingsAckStatus` stores the phase.
   - It sets `complete = true` when the ack is a Common success (`profile 0`, `code 0`) and this is the last non-empty part.
   - It sets `complete = false` on a non-success ack.
   - `HandleWdmSettingsPushTimeout` records the timeout as `<phase>-timeout` with `0xffffffff`/`0xffff`, `complete = false`, and writes the live state.
   - `WriteWdmLiveStateJson` emits `phase`, `complete` and `traits`.
   - A new push resets `complete = false` when it is sent.
5. Keep upstream's log lines and add `part=%d` to the "update notify sent" lines.

- [ ] **Step 1: Write the failing test.** In `tests/app/test_patches.py`:
  - add `test_0004_applies_after_0001`, which copies `.upstream/server/owner-service/wyse_owner_service_v2.cpp` to `tmp/owner-service/`, then runs `git apply` 0001 then 0004 from `tmp`, and expects both to succeed. Skip when upstream is not fetched. Look at how 0001 is laid out (`--directory`) to mirror the paths.
  - add `test_0004_content`, which asserts the patched source:
    - contains `sac_push_traits`;
    - contains `-timeout`;
    - contains `"complete"`;
    - and no longer contains `"WDM settings initial notify sent` inside the Guard inbound-subscribe branch. Simplest form: the patched text has no `BuildServiceSettingsNotification(notifBuf, subId, gLiveState.guardNodeId` call.
  - add `test_0004_applied_in_dockerfile`: `0002-sqlite-3.37-unixepoch.patch` comes before `0004-safe-settings-push.patch` in the Dockerfile.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/app/test_patches.py -q`. Expected: the three new tests FAIL, because the patch file does not exist.
- [ ] **Step 3: Write the patch** in the builder image as described, then make the Dockerfile and smoke.sh changes.
- [ ] **Step 4: Run** the tests again. Expected: PASS, and the full app suite passes.
- [ ] **Step 5: Build on the Mac Mini.** This proves the patch compiles:
  ```bash
  rsync -a --delete --exclude .git --exclude .superpowers --exclude '.venv*' ./ timmead@192.168.1.225:~/sac-build/
  ssh timmead@192.168.1.225 'export PATH=/usr/local/bin:$PATH; cd ~/sac-build && docker build -q -f app/secure_alarm_companion/Dockerfile --build-arg BUILD_VERSION=0.3.2 --build-arg BUILD_ARCH=aarch64 -t sac-dev:0.3.2 . && app/tests/smoke.sh sac-dev:0.3.2'
  ```
  Expected: an image sha, then `SMOKE-OK`. Do not use `${PIPESTATUS}`; the remote shell is zsh.
- [ ] **Step 6: Commit** with the message `fix(app): gateway patch 0004, settings never delay the Guard subscription`.

### Task 2: `settings_push.py`, the staged push with rollback

**Files:**
- Modify: `app/secure_alarm_companion/controller/sac_controller/paths.py`: add the `Layout.gateway_settings_file` property → `self.sac_dir / "gateway-settings.json"`, and `Layout.push_result_file` → `self.sac_dir / "settings-push.json"`
- Modify: `app/secure_alarm_companion/controller/sac_controller/roles.py`: the gateway's `WYSE_GUARD_SETTINGS_PATH` becomes `str(layout.gateway_settings_file)`
- Create: `app/secure_alarm_companion/controller/sac_controller/settings_push.py`
- Test: `tests/app/test_settings_push.py`; update the existing roles test that asserts the gateway env

**Interfaces:**
- Consumes, from Task 1: the gateway file format and the live-state `settings_push` fields, both described in Task 1's Interfaces.
- Produces:
  - `STAGES: tuple[tuple[str, Optional[str]], ...]`, holding the four stages from Global Constraints (`None` for `all`).
  - `ACK_OK = ("0x00000000", "0x0000")`.
  - `is_live(state: dict, now: float) -> bool`. True when:
    - `state.get("counter_sub_confirmed") is True`; and
    - the newest of `last_notify_utc`, `last_keepalive_utc` and `subscribed_at_utc` is within `STALE_S` of `now`. These are ISO 8601 UTC strings; ignore None and unparsable values.
  - `remove_gateway_file(layout) -> bool`: True if a file was removed. Never raises when the file is absent.
  - `write_gateway_file(layout, settings: dict, traits: Optional[str], version: int) -> None`: writes a copy of `settings` plus `"version": version`, and `"sac_push_traits": traits` when traits is not None. Written atomically, mode 0600.
  - `class SettingsPush`, constructed as `__init__(self, layout, *, read_settings: Callable[[], dict], read_state: Callable[[], dict], clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep)`. It has:
    - `run(self, on_progress: Callable[[list[dict]], None] = lambda s: None) -> dict`, which returns `{"stages": [{"stage": str, "state": str, "detail": str}], "accepted": Optional[str], "live_after": Optional[bool]}`;
    - `state` ∈ `pending`, `accepted`, `refused`, `no_reply`, `lost_subscription`, `not_live`, `skipped`;
    - `accepted` is the name of the last accepted stage;
    - `live_after` reports whether live data was seen again after a rollback, and is None when there was no rollback.
    - It writes the returned dict, plus `"finished_at"` (epoch int), to `layout.push_result_file` atomically. This file holds no secrets.
  - `load_result(layout) -> dict`: the last result, or `{}`.

Algorithm for `run`:
1. Wait for live data, polling `read_state` every `POLL_S` and up to `LIVE_WAIT_S`. If it never comes: every stage becomes `not_live` (first stage: detail "The Guard is not connected"; the rest `skipped`). Return without writing any file.
2. For each stage, in order:
   - `version = max(int(clock()), last_version + 1)`;
   - write the gateway file;
   - poll until `ACK_WAIT_S` runs out.
   - Only consider `push = state.get("settings_push") or {}` when `push.get("data_version") == version`.
   - **accepted**: `push.get("complete") is True` and (`ack_profile`, `ack_code`) == `ACK_OK`.
   - **refused**: an ack for this version with `phase` not ending in `-timeout` and the ack not `ACK_OK`. Detail `"Guard answered <profile>:<code>"`.
   - **no_reply**: `phase` ends in `-timeout`, or the time ran out with no ack for this version. Detail `"No answer from the Guard"`.
   - **lost_subscription**: `is_live` has been false for longer than `LOST_GRACE_S` during the stage. Detail `"The Guard dropped its connection"`.
   - Always `remove_gateway_file` when the stage ends, whatever the outcome. On accepted, go on to the next stage.
3. On the first stage that is not accepted, mark the rest `skipped`, then wait up to `RECOVER_WAIT_S` for `is_live`. Set `live_after` from the result.
4. Call `on_progress(stages)` after every state change. Never log settings contents.

- [ ] **Step 1: Write the failing tests.** In `tests/app/test_settings_push.py`, use a fake clock and sleep that advance a counter, and a scripted `read_state` that is a function of fake time and the last version written. Read the version back from the gateway file. Tests:
  - `test_is_live_requires_confirmed_and_fresh`: confirmed + notify 10 s ago → True; confirmed + 301 s ago → False; unconfirmed → False.
  - `test_unreadable_state_is_not_live`: `is_live({}, now)` is False, as are garbage timestamps.
  - `test_all_stages_accepted`: the scripted Guard completes every version. Result: all four `accepted`, `accepted == "all"`, `live_after is None`, and the gateway file is absent afterwards.
  - `test_gateway_file_has_allowlist_and_version`: during stage 1 the file holds `sac_push_traits == "00001401"` and an int `version`, and keeps the passed settings' keys. Mode is `0o600`. During stage `all` there is no `sac_push_traits` key.
  - `test_refusal_stops_and_rolls_back`: stage `app_keys` gets ack `0x0000000b`/`0x0020`. Result: `setup_complete` accepted, `app_keys` refused with detail containing `0x0000000b:0x0020`, the rest skipped, `accepted == "setup_complete"`, file removed, `live_after is True`.
  - `test_part_two_timeout_is_no_reply`: phase `update-p2-timeout` → `no_reply`.
  - `test_stale_ack_from_older_version_is_ignored`: the state holds a success ack with `complete` for `version - 1`. Result: `no_reply` after `ACK_WAIT_S`.
  - `test_lost_subscription`: live goes false 1 s into stage 1 and stays false for 25 s → `lost_subscription`, and `live_after` follows the script.
  - `test_not_live_at_start_writes_nothing`: never live → first stage `not_live`, no gateway file ever created.
  - `test_result_file_written_without_secrets`: settings containing `fabric_secret_hex` and `users[].pin`. The push result file contains neither value.
  - In the roles test: the gateway env `WYSE_GUARD_SETTINGS_PATH` ends with `sac/gateway-settings.json`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/app/test_settings_push.py -q`. Expected: FAIL, because the module does not exist.
- [ ] **Step 3: Implement** `paths.py`, `roles.py` and `settings_push.py` to the Interfaces above.
- [ ] **Step 4: Run** the new tests and the full app suite. Expected: all PASS.
- [ ] **Step 5: Commit** with the message `feat(app): staged settings push with rollback; gateway reads an app-owned settings file`.

### Task 3: Wire the push into Finish setup, with cleanup, the page and release 0.3.2

**Files:**
- Modify: `app/secure_alarm_companion/controller/sac_controller/finish_setup.py`
- Modify: `app/secure_alarm_companion/controller/sac_controller/main.py`
- Modify: `app/secure_alarm_companion/controller/sac_controller/page.html`
- Modify: version files, `CHANGELOG.md` and `DOCS.md`, per Global Constraints
- Test: `tests/app/test_finish_setup.py`, `tests/app/test_page_script.py` (already runs `node --check`), and `tests/app/test_server.py` if the status shape is asserted there

**Interfaces:**
- Consumes, from Task 2: `SettingsPush`, `load_result`, `remove_gateway_file`, `Layout.push_result_file`, `Layout.gateway_settings_file`.
- Produces:
  - `STEPS = ("settings", "fabric_secret", "owner", "send")`.
  - The `FinishSetup.__init__` signature gains a `push_factory: Callable[[], SettingsPush]` parameter. Tests inject a fake whose `run(on_progress)` returns a scripted result.
  - `FinishSetup.push_running() -> bool`.
  - `status()` gains `"push": list[dict]`, the live stage list of the current or last job.
  - `checklist(layout)` changes as follows:
    - `config_done`: True if the last result's `accepted` is any stage; None if there is no result.
    - `pincodes_configured`: True if `accepted` is in (`passcodes`, `all`); None if there is no result.
    - `settings_accepted`: True if `accepted == "all"`; False if a result exists and `accepted != "all"`; None if there is no result.
    - `settings_ack`: the first non-accepted stage's detail, or `"0x00000000:0x0000"` when all are accepted, or None.
    - `settings_saved`, `fabric_secret` and `owner` are unchanged.
- The "send" step:
  - runs `push_factory().run(on_progress=...)` inside the job thread;
  - is `done` when `accepted == "all"`;
  - is `failed` when no stage was accepted;
  - is otherwise `done` with a detail naming the last accepted stage and the first failure, e.g. `"setup_complete accepted; app_keys: Guard answered 0x0000000b:0x0020"`.
  - Job state is `succeeded` unless the step is `failed`.
  - Re-running Finish setup always runs "send" again; the other steps keep their skip rules.
- `main.py`:
  - call `remove_gateway_file(layout)` once at startup, before the lifecycle loop;
  - in the loop, `if not setup.push_running(): remove_gateway_file(layout)`, logged at INFO only when something was removed: `"removed a leftover gateway settings file"`.
- `page.html`:
  - show the `push` stages under the step list, as `stage: state (detail)`;
  - checklist labels:
    - "Guard left setup mode" (`config_done`);
    - "Passcodes sent to the Guard" (`pincodes_configured`);
    - "All settings accepted" (`settings_accepted`).
  - Keep the existing formless-panel rules: no `<form>`, no `type=password`.
- `CHANGELOG.md` `## 0.3.2`, in plain words:
  - live data returns after updating;
  - settings are now sent in stages, with automatic rollback;
  - the gateway no longer delays the Guard's connection for settings.
- `DOCS.md`, Finish setup section:
  - what each stage means;
  - that a refused stage rolls back automatically;
  - that live data can drop for a few minutes during a refused stage.

- [ ] **Step 1: Write the failing tests** in `tests/app/test_finish_setup.py`:
  - `test_send_step_runs_push_and_reports_partial`: the fake push returns `accepted="setup_complete"` with `app_keys` refused. The step is `done`, its detail names both, job `succeeded`, and `status()["push"]` lists four stages.
  - `test_send_step_fails_when_nothing_accepted`: the job is `failed` at `send`.
  - `test_checklist_reads_push_result`: covers each of the three result cases above. Write `push_result_file` directly.
  - `test_push_running_true_only_during_send`.
  - `test_pin_never_in_push_detail_or_status`: owner pin `482915` appears in no status JSON.
  - A main-loop helper test: if the loop logic is in a function, e.g. `cleanup_gateway_file(layout, push_running)`, test it removes the file when not running and keeps it when running.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement**, then bump the version and update the changelog and docs.
- [ ] **Step 4: Run** the full app suite, including `test_page_script.py` and `test_changelog.py`. Expected: all PASS.
- [ ] **Step 5: Commit** with the message `feat(app): Finish setup sends settings in stages and recovers on its own (0.3.2)`.

### Task 4: Build, container checks and runtime check (controller)

- [ ] **Step 1:** Run Task 1, Step 5's build. Expected: `SMOKE-OK`, then `app/tests/container.sh sac-dev:0.3.2` → `CONTAINER-OK`.
- [ ] **Step 2: Runtime check without a Guard.** Start the container as `container.sh` does and provision fake IDs. Then confirm:
  - the gateway env points at `sac/gateway-settings.json` (`/proc/<pid>/environ` of the gateway);
  - a leftover `gateway-settings.json` placed in `sac/` is gone within 10 s;
  - a Finish setup run reports `send` failed with `not_live` after `LIVE_WAIT_S`, and no gateway file remains. To keep this short, set `SAC_PUSH_LIVE_WAIT_S` only if Task 2 added such an override; otherwise just observe the file is never created during the first 30 s.
- [ ] **Step 3:** Record the results in the ledger. The real check is the hardware checkpoint below.

## Hardware checkpoint (the user)

1. Update to 0.3.2. Within a few minutes, **live data returns** and the integration shows the Guard again, with no action needed. In the app log, look for `WDM counter SubscribeResponse ... confirmed`.
2. Press **Finish setup**. The passcode can be left empty, because an owner exists. Watch the stages.
3. Report:
   - each stage's state and detail;
   - whether live data stayed or recovered;
   - whether the Guard still says "Use your Nest app to begin setup";
   - the app log lines containing `WDM settings`.
4. If `passcodes` or `all` is accepted, test the Master Passcode at the keypad. A failed disarm can sound the siren.
