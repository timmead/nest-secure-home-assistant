# People and PINs

Date: 2026-12-26. Status: draft for review. Phase 1b of the [iOS companion plan](2026-12-26-ios-companion-app-design.md), built on the [HA foundations](2026-12-26-ha-foundations-design.md) (app 0.8.0, integration 0.2.0).

## 1. Summary

One list of people in the HA app. Each person has a name, one PIN, an optional schedule, an optional link to a Home Assistant user, and the places the PIN goes: the Guard and any chosen door locks.

It ships in three steps, and only the last one touches a lock:

| Step | Delivers | Needs |
|---|---|---|
| E | People in the app and on its page, sent to the Guard | Nothing new |
| F | `people/*` commands, and arm and disarm as the signed-in person | E. **The iOS app can start after this** |
| G | PINs on door locks, through Lock Code Manager | E, and check L1 on the real lock |

Lock work comes last because it carries the most unknowns and nothing in the phone app waits for it.

## 2. What must never happen

- A client shows "removed" while the PIN still works somewhere.
- A code already on a lock is overwritten or deleted.
- Someone's PIN is returned, logged, or confirmed as in use by a named person.
- A phone disarms as a person other than the one signed in.
- The last way to disarm at the keypad, the owner's PIN, is removed.

## 3. What exists today

- **The Guard's users** live in upstream's settings file with their PINs. Upstream validates 4 to 8 digits, accepts duplicates, and gives a new user the lowest free number. A removed user's ID is therefore reused.
- **The first user is the owner.** Upstream lets that user have no schedule. Our app needs an owner before it sends anything.
- **Schedules** are evaluated by upstream every 30 seconds and sent to the Guard as a per-user on/off flag. The outbox delivers that change.
- **The integration has its own Guard user**, "Home Assistant", for actions without a code. It can be turned off in the integration's options.
- **There is no page for managing people.** *Finish setup* creates the owner, and nothing else can be edited.

## 4. The person

```json
{"id": "p-4c1f", "name": "Alex", "owner": false, "has_pin": true, "enabled": true,
 "schedule": {"mode": "scheduled", "days": [1, 2, 3], "start_min": 540, "end_min": 1020,
              "start_date": null, "end_date": null},
 "ha_user": "…", "targets": {"guard": true, "locks": ["…"]}, "revision": "…"}
```

- **ID:** random and never reused, unlike upstream's.
- **PIN:** 4 to 8 digits, so that it is valid on both devices. Clients can set it and never read it.
- **Home Assistant user:** optional, and at most one person per user. A cleaner or a child can have a PIN without a login.
- **Owner:** exactly one. Always enabled, always on the Guard, no schedule, cannot be removed. The name, PIN and link can change.
- **Revision:** random, and changed on each write. It is not derived from the PIN, because a PIN is short enough to find by trying them all.

### 4.1 Where it is stored

`sac/people.json`, a private file next to the outbox's records. It holds everything except the PIN of a person who is on the Guard. That PIN stays only in upstream's settings file, so that two copies cannot disagree. A PIN for locks only is stored in `people.json`.

Moving a person onto or off the Guard moves the PIN. The new place is written first and the old one cleared after, so a crash leaves two copies and never none. At start, the Guard's copy wins.

### 4.2 Taking over existing users

At the first start, and whenever the list is read, each Guard user without a person becomes one. The user with number 1 becomes the owner. "Home Assistant" is not a person: it is shown as a system user that is changed in the integration's options.

A person is matched to a Guard user by upstream's ID *and* name, because IDs are reused. A user renamed directly through the Guard API therefore appears as a new person without a Home Assistant link. That fails safely: a link is lost, and never moved to someone else.

### 4.3 PINs

- A PIN must be unique among all people and "Home Assistant", including disabled ones. The answer is `pin_not_unique` and does not say who has it.
- That answer still reveals that a PIN is in use. Only administrators can ask, and they can set any PIN anyway.
- The page and the phone offer *Suggest a PIN*: random, unique, 6 digits.
- Changing a PIN changes it everywhere it goes. There is no separate PIN per lock.

## 5. Delivery

Each target reports on its own, and the person's state is the worst of them:

| State | Meaning |
|---|---|
| `active` | Every target confirmed the PIN |
| `off` | Every target confirmed that it is off (disabled or outside the schedule) |
| `changing` | Some target may still accept the old PIN |
| `not_yet_active` | Some target does not have it yet |
| `removing` | Removed here, but some target may still accept it |
| `refused` | A target rejected it. The reason is shown |

A removed person stays in the list as `removing` until the last target confirms. The record keeps the name and targets, and the PIN only where a lock needs it for the removal.

**What users see:** nothing for `active`. The other states appear on the person they concern, in plain words. A PIN that may still work is always shown. There is no list of targets and groups, following "Showing delivery" in the iOS plan.

**The Guard** uses the outbox from step A without changes. Its per-user states already have these meanings.

**Schedules are evaluated in one place,** upstream's function, for the Guard and for locks. If the HA host is down when a schedule ends, the PIN keeps working on both devices until it is back. The page says so next to the schedule.

## 6. Commands

All are for administrators and are added to the existing table, so the page and the phone use the same ones. The contract stays at version 1, because it only gains commands and fields.

| Command | Does |
|---|---|
| `people/list` | People, their delivery states, system users, possible targets, Home Assistant users that can be linked |
| `people/add` | Name, PIN and optional fields |
| `people/update` | `id`, `revision`, and only the changed fields |
| `people/remove` | `id`, `revision` |
| `people/suggest_pin` | A free PIN. The only answer that contains one, and it belongs to nobody yet |

The app cannot list Home Assistant users by itself in a form it can trust to stay current, so the integration adds them to `people/list` and checks the ID on a write. The page lists them through the app's existing Home Assistant connection.

New error codes: `pin_not_unique`, `owner_required`, `ha_user_taken`.

`info` gains `person`: the name and ID of the person linked to the signed-in user, or `null`. The phone uses it to decide whether to ask for a PIN.

## 7. Arm and disarm as the signed-in person

1. The phone sends `disarm` without a PIN.
2. The integration takes the user ID from the authenticated connection. The message has no field for it.
3. It passes that ID to the app. The app finds the person and checks that they are enabled, on the Guard and inside their schedule.
4. The app sends the disarm with that person's Guard user ID. The Guard's command carries a user and no PIN.

| Case | Answer |
|---|---|
| No person linked | `pin_required`. The phone asks for a PIN, as today |
| Person disabled | `pin_disabled` |
| Outside the schedule | `outside_schedule` |
| A PIN was sent | The PIN decides, and the link is ignored |

Arming works the same way, except that a user without a link arms as "Home Assistant", as today. If the Guard option *Ask for a PIN to arm* is on, a link counts as the PIN.

**Why this is acceptable.** Home Assistant's login is the control, as agreed on 2026-12-26. Someone with an unlocked phone can disarm. The phone therefore asks for Face ID before a disarm by default. Home Assistant cannot check that this happened, so it protects against a borrowed phone and not against a stolen login.

**The command goes through the same path as today's:** the same command lock, the same single retry, and the same rules about arms that arrive late. It is a new local route in the Guard API process. `lock_disarm.py` belongs to the lock-link stream and is not changed.

The Home Assistant alarm panel keeps its behaviour: with a code, or as "Home Assistant" without one.

## 8. Door locks

### 8.1 Lock Code Manager

[Lock Code Manager](https://github.com/raman325/lock_code_manager) chooses the slot, writes the code, reads it back, retries, and raises a repair if the lock does not take it. I read its source again for this design (`main`, 2026-12-26; newest release 10.0.0, which needs Home Assistant 2026.12).

| Our need | What it offers |
|---|---|
| Add, remove, turn on and off, change a PIN | `add_user`, `delete_user`, `enable_user`, `disable_user`, `set_credential`, all by name |
| Rename | No action. It is a write to the user's name entity |
| Confirmation | An *in sync* sensor per user and lock |
| Who opened the door | `lock_code_manager_credential_used`, with the person's name and no PIN |
| Protect codes already on the lock | A new user gets a number that is free on every lock |

The user installs it and creates its entry with their locks. We do not automate that. Our app then lists that entry's locks as targets. Without it, the page explains what to install, and everything else works.

- Locks in one entry share all of its users. A person who should be on one lock only needs a second entry. The page shows entries as targets, named after their locks.
- Our app manages only the users that it added, and remembers which those are. Others are shown as "managed in Lock Code Manager" and can be taken over by typing their PIN here.
- If someone edits one of our users there, the page shows the difference and offers *Send again*. Nothing is copied back.

### 8.2 The cost: PINs become readable in Home Assistant

This is the decision for you, because the same PIN disarms the alarm. Today no Guard PIN can be read from Home Assistant. With Lock Code Manager:

1. **Every user of your Home Assistant can read the PIN.** It is the state of a text entity. The project's own code says so: "the PIN entities' states remain readable to them", meaning non-administrators.
2. **It is stored in the history database and in backups that include it.** The recorder stores that state, and also each action call with its data. By default it excludes neither.
3. **Reading it leaves no trace, and it keeps working** after that person loses access to Home Assistant.

What a non-administrator could already do matters here: open the lock from Home Assistant, and disarm without a code while that option is on. So what they gain is a code that works at the door and the keypad, away from Home Assistant.

| Option | For | Against |
|---|---|---|
| **A. Lock Code Manager, off per person until chosen (recommended)** | Does the hard part, and supports far more than Z-Wave | The exposure above |
| B. Our integration writes to Z-Wave locks itself | No entity, no action call, no history. PINs stay in the app | Z-Wave only. We would own slot choice, reading back and repairs, for locks that we cannot test |
| C. A different PIN for locks | A leaked lock PIN does not disarm at the keypad | Gives up "one person, one PIN". With lock link on, the lock PIN disarms anyway |

With A, the page warns about this before the first lock is ticked. It also gives the recorder settings that keep the PINs out of the database:

```yaml
recorder:
  exclude:
    entity_globs:
      - text.*_pin
    event_types:
      - call_service
```

The entity pattern must be checked against the real names (L1). Excluding `call_service` also removes which action caused a change from the logbook. This setting does not stop other users from reading the live state.

### 8.3 Your lock

Two findings from the lock-link work matter: slot 2 opens the door, and Home Assistant lists no users on the lock. Lock Code Manager never picks a number it can see is taken. For a lock that cannot report its codes, its documentation says that it warns about the slots it will use, which means that it could overwrite one.

**Check L1, before step G is planned:**

1. Install Lock Code Manager and start adding the lock. Stop at any warning that the lock cannot report its codes.
2. Note what it shows for slot 2. It must be *occupied*, even if it cannot show the code.
3. Add a test user with a new PIN. It must get another number, become *in sync* and open the door. The old code must still work.
4. Turn the user off. The PIN must stop working. Delete the user.
5. Note the name of the PIN entity.

Steps 1, 2 and 5 can be done from anywhere. Steps 3 and 4 need someone at the door.

## 9. Page

A *People* section replaces the user list under *Settings on the Guard*. The rest of that list stays as a development aid until the page is redesigned.

```
People
Jo       Owner                                       [Edit]
Alex     Mon-Fri   PIN not yet active on Front door  [Edit]
Sam                Removed. The PIN may still work on the Guard

[Add person]
System: Home Assistant, used for actions without a code
```

*Edit* holds name, new PIN, schedule, enabled, Home Assistant user, targets and *Remove*. The phone shows the same fields in phase 4.

## 10. Failure and mixed versions

| Case | Result |
|---|---|
| `people.json` is damaged | It is set aside, and people are rebuilt from the Guard's users. Links and lock targets are lost, and a Repair issue says so |
| The app stops between writing the PIN and the record | The next read takes over the user. No PIN is lost |
| Lock Code Manager is removed | Locks show `unreachable`. PINs may still work there, and the page says so |
| Old integration, new app | Works as today. No commands for people, and disarm needs a PIN |
| New integration, old app | `people/*` answers `app_too_old`. Disarm needs a PIN |

## 11. Testing

- **App:** taking over users, reused IDs, a crash at each write, duplicate PINs, the owner's rules, two clients editing at once.
- **Disarm:** each case in section 7 against the simulated Guard, and a message that tries to name another user.
- **No PIN** in any answer, log line, event or record, using the existing scan with known PINs.
- **Locks:** a fake Lock Code Manager that accepts, refuses, stays silent and disappears. Then the real one with its virtual lock.
- **Contract:** new examples recorded from a real run.

**Hardware checks**

| Step | Check |
|---|---|
| E | Add a person: the PIN works at the keypad. Give them a schedule that ends in 5 minutes: it stops. Remove them: it stops |
| F | Disarm as a linked user who is **not** the owner. The Guard accepts it, and its history shows the right name |
| G | L1, then add and remove a person on both the Guard and the lock |

## 12. Decisions for you

| # | Question | Recommendation |
|---|---|---|
| 1 | May PINs be readable in Home Assistant through Lock Code Manager? | Yes, off per person until chosen, with the warning (option A). Steps E and F do not depend on the answer |
| 2 | Disarm from the phone without a PIN for linked people? | Yes, with Face ID on by default. You agreed to the link on 2026-12-26, and this adds the Face ID default |
| 3 | Should removing the Home Assistant user also disable the person? | No. Remove only the link, and raise a Repair issue. The person may still need the keypad |

## 13. Not verified

- **[UNVERIFIED]** The Guard accepts a disarm from a user who is not the owner without a PIN having been entered. Disarms sent as the owner work.
- **[UNVERIFIED]** The Guard obeys the per-user *enabled* flag that schedules rely on (step A, check 5).
- **[UNVERIFIED]** Lock Code Manager sees the code in slot 2 (L1), and works with this lock at all.
- **[UNVERIFIED]** The pattern `text.*_pin` matches its PIN entities.
- **[UNVERIFIED]** The recorder findings hold in Home Assistant 2026.12. I read them in 2026.10.4.

## Sources

- Users, schedules and the arm command: `.upstream/server/owner-service/wyse_guard_api.py`
- Delivery states: `app/secure_alarm_companion/controller/sac_controller/outbox.py`
- Lock Code Manager: `README.md`, `services.yaml`, `text.py`, `binary_sensor.py`, `websocket.py`, `ha/services.py`, `ha/slot_coordinator.py`, `model/events.py`
- Home Assistant 2026.10.4: `core.py` (the action event carries the data), `components/recorder/core.py` (every event type not excluded is stored)
- Slot 2 and the empty user list: [lock link design](2026-12-23-lock-link-design.md)
