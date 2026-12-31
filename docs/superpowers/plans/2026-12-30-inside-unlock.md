# Inside Unlock Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An optional setting per lock: turning the inside knob disarms a Guard that is armed Home, on chosen days between chosen times.

**Architecture:** The saved disarm job gains a kind, `inside`. Whether an inside unlock may start a job is decided once, from its time and from what the app saw the Guard doing at that moment. From then on the existing worker, route and messages handle it, with stricter rules in `decide()`.

**Tech Stack:** Python 3.10 standard library (`zoneinfo`; the image has `tzdata`), pytest, plain JavaScript in `page.html` tested through node.

**Spec:** [2026-12-30-inside-unlock-design.md](../specs/2026-12-30-inside-unlock-design.md), which extends [2026-12-23-lock-link-design.md](../specs/2026-12-23-lock-link-design.md)

## Global Constraints

- Code lives in `app/secure_alarm_companion/controller/sac_controller/` ("`sac/`" below); tests in `tests/app/`.
- Existing behaviour of code unlocks does not change. An existing test may change only where a step says so.
- Never edit `.upstream/`. No new dependency. Python 3.10.
- User-visible text says "Guard", never the maker's name. No PIN, token or fabric secret is read, logged or stored.
- `on_event` runs in the websocket reader and holds the lock: it never calls Home Assistant or the Supervisor.
- Tests and subagents never contact a real Home Assistant, lock or Guard.
- Constants: manual unlock `command_class` 113, `type` 6, `event` 2; `FRESH_S = 180`; `LAPSE_S = 5`; default window days 1 to 7, 420 to 660.
- Run a file with `.venv/bin/python -m pytest -q tests/app/test_x.py`.

## Review Focus

1. The first attempt is slow and the opened door has started the countdown: the retry must still disarm (Task 4, `test_countdown_after_the_unlock_does_not_stop_the_retry`; end to end in Task 5).
2. Somebody arms Away from their phone and walks out by the knob: Away must stand, without a message (Task 3 and Task 5).
3. The knob is turned and a code entered within 2 seconds: the code must count (Task 4).
4. An upgrade with a disarm pending: it must go on (Task 4).
5. A time field is being edited when the 5-second refresh arrives: the edit must survive (Task 6).

---

### Task 1: The time window and its storage

**Files:**
- Create: `sac/time_window.py`, `tests/app/test_time_window.py`
- Modify: `sac/lock_links.py` (`LinkStore`, `_load`), `tests/app/test_lock_links.py`

**Interfaces, produced:**
- `Window(days: tuple[int, ...], start_min: int, end_min: int)`, a frozen dataclass
- `parse_window(value: Any) -> Window`: raises `InvalidRequest("Choose at least one day, and two different times", field="inside")`
- `in_window(window: Window, at: float, zone: str) -> bool`: raises `ValueError` for a zone that does not exist
- `Inside(name: str, since: float, window: Window)`, a frozen dataclass in `lock_links.py`
- `LinkStore.insides() -> dict[str, Inside]`; `LinkStore.set_inside(device_id, name, window: Window | None, now)`; `LinkStore.any() -> bool`; `LinkStore.rename(device_id, name)`, for whichever of the two entries exist

- [ ] **Step 1: Write the failing window tests**

```python
LA = "America/Los_Angeles"
MORNING = Window((1, 2, 3, 4, 5, 6, 7), 420, 660)
def at(text, zone=LA): return datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(zone)).timestamp()

@pytest.mark.parametrize("time,expected", [
    ("06:59:59", False), ("07:00:00", True), ("10:59:59", True), ("11:00:00", False)])
def test_the_start_counts_and_the_end_does_not(time, expected):
    assert in_window(MORNING, at(f"2026-12-30T{time}"), LA) is expected

def test_overnight_looks_at_the_day_of_the_unlock():
    friday = Window((5,), 22 * 60, 6 * 60)
    assert in_window(friday, at("2027-01-01T23:00:00"), LA)       # a Friday
    assert in_window(friday, at("2027-01-01T05:00:00"), LA)
    assert not in_window(friday, at("2027-01-02T05:00:00"), LA)   # Saturday

@pytest.mark.parametrize("day", ["2027-03-13", "2027-03-14", "2027-11-07"])  # around both clock changes
def test_local_time_across_a_clock_change(day):
    assert in_window(MORNING, at(f"{day}T07:00:00"), LA)
    assert not in_window(MORNING, at(f"{day}T06:59:00"), LA)

def test_an_unknown_zone_is_an_error():
    with pytest.raises(ValueError): in_window(MORNING, 0.0, "Nowhere/None")
```

Also `test_same_as_upstreams_schedule`: for the windows `MORNING`, `Window((1, 3), 0, 1440)` and `Window((5,), 1320, 360)`, compare every 30 minutes for 8 days from 2026-12-28 with upstream's `is_schedule_active({"mode": "scheduled", ...}, offset, now)` (upstream's module is loaded as in `test_lock_disarm.py`). And `test_parse_window_refuses`: `None`, `[]`, `{}`, no days, day 0, day 8, a repeated day, `True` as a number, start 1440, end 1441, start equal to end, a missing key, an extra key. `parse_window` sorts the days.

- [ ] **Step 2: Run them.** Expected: FAIL, no module `time_window`.
- [ ] **Step 3: Implement `time_window.py`.** `ZoneInfoNotFoundError` and other lookup errors become `ValueError`.
- [ ] **Step 4: Write the failing store tests** in `test_lock_links.py`:

```python
def test_the_two_settings_are_independent(tmp_path):
    path = tmp_path / "links.json"
    store = LinkStore(path)
    assert not store.any()
    store.set_inside("front", "Front", MORNING, 5.0)
    assert store.any() and store.links() == {}
    store.set_linked("front", "Front", True, 6.0)
    store.set_linked("front", "Front", False, 7.0)
    assert LinkStore(path).insides() == {"front": Inside("Front", 5.0, MORNING)}
    store.set_inside("front", "Front", None, 8.0)
    assert not LinkStore(path).any()

def test_a_changed_window_counts_from_then(tmp_path): ...  # since == the later `now`; the same window again keeps `since`

def test_a_file_from_0_13_0_loads(tmp_path):
    path = tmp_path / "links.json"
    path.write_text('{"locks": {"front": {"name": "Front", "linked_at": 5.0}}, "phone": "mobile_app_x"}')
    store = LinkStore(path)
    assert store.links() == {"front": Link("Front", 5.0)} and store.insides() == {}
    assert store.phone() == "mobile_app_x"

def test_a_damaged_inside_part_does_not_lose_the_code_links(tmp_path): ...  # "inside": 5, and a bad window: insides() == {}, links() kept, one warning
```

- [ ] **Step 5: Run them.** Expected: FAIL, no `set_inside`.
- [ ] **Step 6: Implement.** Saved form: `"inside": {device_id: {"name", "since", "days", "start_min", "end_min"}}` beside `locks` and `phone`. A failed save raises `OSError` and changes nothing, as now.
- [ ] **Step 7: Run both files.** Expected: PASS. **Commit** `feat(locks): save when an inside unlock may disarm`.

---

### Task 2: What the Guard was doing at a past moment

**Files:**
- Modify: `sac/arm_decision.py` (`ArmState`), `sac/lock_disarm.py` (`read_arm_state`), `sac/guard_api.py` (`_parse_arm_state`), `sac/arm_history.py`
- Test: `tests/app/test_lock_disarm.py`, `test_guard_api.py`, `test_arm_history.py`

**Interfaces, produced:**
- `ArmState.alarm: bool | None = None`, the last field: an alarm, entry countdown or panic is running; `None` if the report does not say
- `ArmHistory.guard_at(at: float) -> tuple[int, bool] | None`: `(mode, alarm)`

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("wire,alarm", [(1, False), (2, True), (3, True)])
def test_arm_state_says_whether_an_alarm_runs(app, wire, alarm):
    app.gateway.set_guard(alarm=wire)
    assert GuardApi(app.base, lambda: app.token).arm_state().alarm is alarm
```

`test_alarm_from_fabricated_reports` (with `read_fabricated`, extended to take the alarm and panic fields): panic field 1 of 2 or 3 gives `True`; no panic trait and alarm field 1 of 1 gives `False`; a missing, text or unknown alarm field gives `None`. In every case `ready`, `mode` and `counter` are as without it. In `test_guard_api.py`: an answer without `alarm` parses with `alarm=None` and stays ready; `"alarm": 1` is not an exact ArmState, so not ready.

In `test_arm_history.py`:

```python
HOME = ArmState(True, 2, 7, heard_at=990.0, alarm=False)

def test_guard_at(tmp_path):
    history = ArmHistory(tmp_path / "h.json")
    history.observe(HOME, 1000.0)
    history.observe(HOME, 1001.0)
    history.observe(replace(HOME, alarm=True), 1002.0)
    assert history.guard_at(999.0) is None
    assert history.guard_at(1001.9) == (2, False)
    assert history.guard_at(1002.0) == (2, True)
    assert history.guard_at(1007.0) == (2, True)    # 5 s after the last reading
    assert history.guard_at(1007.1) is None

@pytest.mark.parametrize("state", [
    replace(HOME, ready=False), replace(HOME, alarm=None),
    replace(HOME, heard_at=None), replace(HOME, heard_at=819.9)])  # over 180 s before
def test_a_reading_that_says_too_little_is_a_gap(tmp_path, state):
    history = ArmHistory(tmp_path / "h.json")
    history.observe(HOME, 994.0)
    history.observe(state, 1000.0)
    assert history.guard_at(1000.0) is None

def test_readings_are_not_saved(tmp_path): ...            # a new ArmHistory over the same file: guard_at is None, baseline is kept
def test_a_clock_set_back_forgets_the_readings(tmp_path): ...  # observe at 1000 then 900: guard_at(1000) is None, guard_at(900) is known
def test_a_gap_is_remembered(tmp_path): ...               # readings at 1000 and 1020: guard_at(1003) known, guard_at(1010) None
```

- [ ] **Step 2: Run the three files.** Expected: the new tests FAIL.
- [ ] **Step 3: Implement.** Take the alarm fields from the same `read_status` result as the counter. Keep at most 100 spans of `(first, last, mode, alarm)` in memory; a reading extends the last span if it is equal and at most `LAPSE_S` later. Update spans before `observe` returns early for an unchanged counter. A heard-from time in the future counts as fresh only if it is at most 1 second ahead.
- [ ] **Step 4: Run the three files.** Expected: PASS. Existing comparisons of a whole ArmState may gain the `alarm` field. **Commit** `feat(locks): remember the Guard's mode and alarm`.

---

### Task 3: Stricter rules for an inside disarm

**Files:**
- Modify: `sac/arm_decision.py`, `sac/lock_disarm.py` (`parse_request`, `attempt`)
- Test: `tests/app/test_arm_decision.py`, `test_lock_disarm.py`

**Interfaces, produced:** `Request.inside: bool = False`, the last field. No new `Action`.

- [ ] **Step 1: Write the failing decision tests**

```python
HOME = ArmState(True, 2, 7, heard_at=990.0)
INSIDE = Request(UNLOCK, 7, baseline_heard_at=990.0, inside=True)

@pytest.mark.parametrize("state,kwargs,expected", [
    (HOME, {}, Action.SEND),                                            # the first send
    (replace(HOME, mode=1, counter=8, heard_at=1020.0), {}, Action.DISARMED),
    (replace(HOME, mode=3), {}, Action.ARMED_AGAIN),                    # Away, even with the same counter
    (replace(HOME, mode=3, counter=8), {}, Action.ARMED_AGAIN),         # never order_unknown
    (replace(HOME, counter=8), {}, Action.ARMED_AGAIN),
    (replace(HOME, mode=3, counter=8), {"app_arm": 999.0}, Action.ARMED_AGAIN),
    (replace(HOME, mode=1, heard_at=800.0), {}, Action.WAIT),           # an old "off"
    (HOME, {"app_arm": 995.0}, Action.WAIT),                            # no report since that arm
    (replace(HOME, heard_at=996.0), {"app_arm": 995.0}, Action.SEND),
    (replace(HOME, heard_at=1020.0), {"stuck": (995.0, 995.0)}, Action.WAIT),  # it may still land
    (HOME, {"app_arm": 1001.0}, Action.ARMED_AGAIN),
    (replace(HOME, ready=False), {}, Action.WAIT),
    (HOME, {"now": UNLOCK + 60}, Action.WAIT),                          # silent since the unlock
    (HOME, {"now": UNLOCK - 1}, Action.WAIT),
])
def test_inside(state, kwargs, expected):
    assert run(state, INSIDE, **kwargs) is expected

def test_inside_sends_again_only_after_a_new_report():
    req = replace(INSIDE, last_unanswered_at=1005.0)
    assert run(replace(HOME, heard_at=1004.0), req, now=1015.0) is Action.WAIT
    assert run(replace(HOME, heard_at=1006.0), req, now=1015.0) is Action.SEND

def test_an_alarm_does_not_matter_here():
    assert run(replace(HOME, alarm=True), INSIDE) is Action.SEND
```

- [ ] **Step 2: Run.** Expected: FAIL, `Request` has no `inside`.
- [ ] **Step 3: Implement in `decide()`.** The `ready`, `DISARMED` and "arm asked for after the unlock" rules stay first and apply to both kinds. After them, an inside request follows these alone, in order:
  1. no baseline: `ORDER_UNKNOWN`; no counter in the state: `WAIT`
  2. armed, and mode not 2 or counter not the baseline: `ARMED_AGAIN`
  3. mode 1: `WAIT`
  4. an app arm with no report after its `sent_at`, or an unanswered arm that may still land: `WAIT`
  5. `now` before the unlock: `WAIT`
  6. heard from after both the unlock and `last_unanswered_at`: `SEND`
  7. nothing unanswered since the unlock, and less than `BLIND_RETRY_S` after it: `SEND`
  8. `WAIT`
- [ ] **Step 4: Write the failing route tests** in `test_lock_disarm.py`, from the helpers of the matching code-unlock tests:
  - `test_an_inside_unlock_leaves_the_pending_resend_of_an_away_arm`: as `test_an_unlock_cancels_the_pending_resend_of_an_older_arm`, Guard armed Home first, `inside=True`. The Away arm is resent and accepted, no disarm is sent, the last outcome is `armed_again`.
  - `test_inside_disarms_home_only`: Home gives `disarmed` and one sent `1`; Away gives `armed_again` and nothing sent.
  - `test_parse_request_inside`: missing means `False`; `1`, `"true"` and `None` raise `ValueError`.
- [ ] **Step 5: Implement.** `attempt` skips `arms.supersede` and `command_requests.bump()` for an inside request.
- [ ] **Step 6: Run both files.** Expected: PASS, with no change to existing tests. **Commit** `feat(locks): stricter rules for an inside disarm`.

---

### Task 4: The job knows its kind

**Files:** Modify `sac/disarm_job.py`; test `tests/app/test_disarm_job.py`

**Interfaces:**
- Consumes: `ArmHistory.guard_at`, `Request.inside`
- Produces: `Unlock(device_id, lock_name, at, slot, inside=False)`; `DisarmJobs.submit(unlock) -> bool`, true if it was taken into account and not seen before; `DisarmJobs.drop(device_id, inside: bool = False)`, for a job of that kind only; `inside: bool` in the snapshot's `job` and `last` and in `take_activity()`

- [ ] **Step 1: Write the failing tests.** `Rig` gains `inside(at=None)`, which submits an inside unlock, and `see(mode=2, alarm=False)`, which makes the history observe that state now with counter 7.

```python
@pytest.mark.parametrize("seen", [None, dict(mode=1), dict(mode=3), dict(alarm=True)])
def test_an_inside_unlock_needs_a_quiet_guard_armed_home(rig, seen):
    if seen is not None: rig.see(**seen)
    assert rig.inside() is False
    snapshot = rig.jobs.snapshot()
    assert snapshot["job"] is None and snapshot["message"] is None and rig.api.requests == []

def test_an_inside_unlock_becomes_a_job(rig):
    rig.see()
    assert rig.inside() is True
    rig.api.script = [answer("disarmed", attempt_at=T0)]
    rig.jobs.step()
    assert rig.api.requests[0].inside is True
    assert rig.jobs.snapshot()["last"]["inside"] is True
    assert rig.jobs.take_activity() == {"lock_name": "Front Door Lock", "slot": None, "inside": True}

def test_countdown_after_the_unlock_does_not_stop_the_retry(rig):
    rig.see(); rig.inside()
    rig.api.script = ["no_answer", answer("disarmed", attempt_at=T0 + 10)]
    rig.jobs.step()
    rig.clock.t += 10
    rig.see(alarm=True)
    rig.jobs.step()
    assert rig.jobs.snapshot()["last"]["outcome"] == "disarmed"

def test_a_code_within_two_seconds_of_the_knob_counts(rig):
    rig.see(); rig.inside(); rig.clock.t += 1
    assert rig.unlock() is True and rig.jobs.snapshot()["job"]["inside"] is False

def test_the_knob_never_replaces_a_code(rig):
    rig.see(); rig.unlock(); rig.clock.t += 5; rig.see()
    assert rig.inside() is False and rig.jobs.snapshot()["job"]["inside"] is False

@pytest.mark.parametrize("inside", [False, True])
def test_only_the_setting_turned_off_drops_the_job(rig, inside): ...  # drop(other kind) keeps it, drop(same kind) drops it
def test_an_inside_job_survives_a_restart(rig): ...                    # its Request still has inside=True
def test_the_same_knob_turn_is_handled_once(rig): ...                  # also when it was ignored the first time: see(mode=1), inside(), see(), inside(same at) is False
```

`test_files_from_0_13_0_load`: write a file with a pending `job`, a `last`, one `handled` entry `["front", 1000.0]` and no `inside` anywhere. After loading, the job is still pending with `inside` false, `last` has `inside` false, and an unlock with a code at 1000.0 is not handled again. Also the existing damaged-file cases with `inside` as text.

- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Saved `handled` entries become `[device_id, at, inside]`. `_load` fills in `inside: False` for the old forms before the strict check, which then requires the new form. An ignored inside unlock is recorded as handled, and logged at info with its reason: "the Guard was not armed Home", "an alarm was running", "the app did not know the Guard's state" or "a code unlock is under way".
- [ ] **Step 4: Run.** Expected: PASS. Existing tests may change only where they compare a whole saved file, job, last or activity. **Commit** `feat(locks): disarm jobs for inside unlocks`.

---

### Task 5: From the lock's event to the disarm

**Files:**
- Modify: `sac/lock_links.py`, `sac/lock_notify.py`, `sac/main.py` (`observe_arm_state`)
- Test: `tests/app/test_lock_links.py`, `test_lock_notify.py`, `test_lock_link_flow.py`, `test_server.py`

**Interfaces:**
- Consumes: everything above
- Produces, for the page: each row of `status()["locks"]` gains `"inside": null | {"days": [..], "start_min": n, "end_min": n}`; `status()` gains `"time_zone": str | null`; `job` gains `"inside"`; `update()` also accepts exactly `{"device_id": str, "inside": null | window}`

- [ ] **Step 1: Write the failing tests** in `test_lock_links.py`:
  - `match_unlock(event, links, insides)`: event 2 for a lock in `insides` gives `Unlock(..., slot=None, inside=True)`. Event 2 for a lock that is only in `links`, and event 6 for one that is only in `insides`, give `None`. Events 1, 3, 4 and 5 give `None` with both on. The existing `{"event": 2}` case stays, with no insides.
  - `on_event` with a manual unlock inside the window submits it. Outside the window, or with no time zone known, it submits nothing. It never calls Home Assistant: `call` raises in this test.
  - The time zone is `call("get_config")["time_zone"]`. It is read before each catch-up and in `_refresh`. A failure, a non-text answer or a zone that `ZoneInfo` does not know keeps the last good one and logs one warning.
  - `catch_up` finds `'Manual unlock operation'` for locks in `insides`, only after `since`, and only inside the window of the time of the unlock. A lock in both maps is asked about once. A lock whose window was changed during the catch-up is left out, as for `linked_at` now.
  - `list_locks` marks a row for a device that is only in `insides`, also when it is not found in Home Assistant.
  - `update({"device_id", "inside"})`: sets, changes and removes the window. A bad window, an unknown lock or an unsupported lock raises `InvalidRequest`. Removing works for a lock that is gone, and drops a pending inside job only. Unticking the code setting drops a pending code job only.
  - A pending job at the start whose own setting is off is dropped. With the other setting on it is still dropped.
  - `_rename` renames both entries.
- [ ] **Step 2: Write the failing message tests** in `test_lock_notify.py`: the activity text is `disarmed by Front Door Lock (from inside)` for an inside disarm and unchanged for a code; `TEXTS["dropped"]` is `"The setting for {lock} was turned off, so the app stopped trying."`
- [ ] **Step 3: Write the failing flow tests** in `test_lock_link_flow.py`. `HomeSocket` also answers `get_config` with `{"time_zone": "UTC"}`. `Running` gains `tick_inside()`, which posts all days, 0 to 1440. `socket.manual()` sends event 2, label "Manual unlock operation", no parameters. `Running` counts the rounds of `lock-observe` as it does those of `lock-notify`; `looked(run)` waits for two more rounds, because what the app saw is kept in memory only. Call it after each change to the simulated Guard and before the knob is turned.
  - armed Home: disarmed, one command sent, activity "(from inside)"
  - armed Away, and in Away's exit delay: nothing sent, no job, no message
  - alarm 2 or 3 seen before the knob: nothing sent
  - a silent Guard at the first attempt, then alarm 2 and contact again: disarmed
  - code setting only: a manual unlock does nothing. This is the existing `test_manual_unlock_does_nothing`, whose `event=1` is wrong and becomes 2
  - inside setting only: a code does nothing
  - an unlock from Home Assistant (event 4) with both on: nothing
- [ ] **Step 4: Run the four files.** Expected: the new tests FAIL.
- [ ] **Step 5: Implement.** `observe_arm_state` runs while `links.any()`. `on_event` decides on the window under the lock from the cached zone. An unlock left out because the zone is unknown is not marked as handled, so the catch-up can still take it.
- [ ] **Step 6: Run the four files, then all of `tests/app`.** Expected: PASS. **Commit** `feat(locks): disarm when unlocked from inside`.

---

### Task 6: The Locks screen

**Files:** Modify `sac/page.html` (styles near line 114, `view-locks`, the lock script); test `tests/app/test_page_script.py`

**Interfaces, consumed:** the `status()` and `update()` shapes of Task 5

- [ ] **Step 1: Write the failing tests.** Existing helpers follow the new row: name and area, then the two labelled checkboxes "Disarm when unlocked with a code" and "Disarm when unlocked from inside", then the window, then the note.
  - The window (seven day boxes, *From*, *Until*) is shown only while the setting is on, and shows the saved values.
  - Turning the setting on posts `{device_id, inside: {days: [1,2,3,4,5,6,7], start_min: 420, end_min: 660}}`; turning it off posts `{device_id, inside: null}`.
  - A day posts at once. A time posts when the field is left, and only if it differs from what is saved.
  - An empty time, equal times or no day post nothing and show "Choose at least one day, and two different times" in `lockerror`. A valid change clears it.
  - A refresh while a time field has the focus leaves both fields as they are, and still updates the checkboxes and the status.
  - After a failed save the saved values are back.
  - An unsupported lock has both boxes disabled. A linked one that is gone can be turned off, not on.
  - `lockjob` says "Front was unlocked from inside at …: not disarmed yet." for an inside job.
  - `lockstatus` says "Unlocking from inside does nothing yet: Home Assistant's time zone is not known" if listening, a window is set and `time_zone` is null.
  - Each control has an accessible name that includes the lock's name.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Reuse `DAYS`, `clock`, `minutes`, and the day styles of `#persondays`, turned into a class. The text under the list: "With a code, the Guard is disarmed from Home or Away. From inside, only from Home and only at the times you choose. It then stays off until somebody arms it again."
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Look at it.** Serve the page with a stubbed API in the built-in browser at 375 px and at full width, light and dark, with the setting on and off. Nothing overflows or overlaps.
- [ ] **Step 6: Commit** `feat(locks): settings for unlocking from inside`.

---

### Task 7: Documents and version

**Files:** Modify `app/secure_alarm_companion/DOCS.md`, `CHANGELOG.md`, `config.yaml`, `sac/__init__.py`, `tests/app/test_controller.py`, `docs/superpowers/specs/2026-12-23-lock-link-design.md`

- [ ] **Step 1: DOCS.md, "Locks paired with the Guard".** The two settings; what an inside unlock needs (armed Home, inside the window, no alarm already running); that the Guard stays off for everyone until somebody arms it; that a key can count as an inside unlock; that Home Assistant's unlock never disarms; that an inside unlock while the app is restarting does nothing. Correct "What does not disarm", the list of what the administrator access is used for (it now also reads the time zone) and the catch-up paragraph.
- [ ] **Step 2: The old design.** Its "Must never happen" line becomes "An unlock from Home Assistant disarms the Guard, or one from inside does outside the rules of the [inside unlock design](2026-12-30-inside-unlock-design.md)."
- [ ] **Step 3: Version 0.14.0** in the four places, or the next free number if `main` has taken it. The changelog says that the setting is off at first and has not been tried on a real lock yet.
- [ ] **Step 4: Run everything:** `tests/app`, `tests/contract`, `tests/hw`, `tests/test_integration_release.py`, `tests/test_upstream_pin.py`, and `tests/integration` with the `.venv-ha` of the main checkout. Expected: PASS.
- [ ] **Step 5: Build the image** in `~/sac-build-lock-link` on the Mac Mini and run `smoke.sh` and `container.sh`. Expected: SMOKE-OK and CONTAINER-OK.
- [ ] **Step 6: Commit** `docs(locks): unlocking from inside; release 0.14.0`.

**Then stop.** Pushing, the pull request and publishing need the user's go-ahead. The hardware checks in the spec come after publishing, together with the open checks 5 to 8 of the lock link.
