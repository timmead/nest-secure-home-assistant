# People and PINs

Date: 2026-12-26. Status: agreed. Step E is built (app 0.9.0, integration 0.3.0), not yet tested on the real Guard. Phase 1b of the [iOS companion plan](2026-12-26-ios-companion-app-design.md), built on the [HA foundations](2026-12-26-ha-foundations-design.md) (app 0.8.0, integration 0.2.0).

## 1. Summary

**Home Assistant's users are the source of truth.** An administrator gives a Home Assistant user a PIN, and the app keeps the Guard and the chosen door locks in step with it. Deleting the user in Home Assistant removes the PIN everywhere. There is no second list of people to maintain.

An administrator also decides who may disarm. Home Assistant has no such permission (section 4), so the app adds it.

| Step | Delivers | Needs |
|---|---|---|
| E | PINs for Home Assistant users, on the Guard. View a PIN. Removal follows Home Assistant | Nothing new |
| F | The right to disarm, and arm and disarm as the signed-in user | E. **The iOS app can start after this** |
| G | PINs on door locks, through Lock Code Manager | E, and check L1 on the real lock |

## 2. What must never happen

- A client shows "removed" while the PIN still works somewhere.
- A user deleted in Home Assistant keeps a working PIN without anyone being told.
- A fault in Home Assistant, or a restored backup, removes everybody's PIN.
- A code already on a lock is overwritten or deleted.
- A PIN is logged, or shown to anyone who is not an administrator, by our app or integration.
- A phone disarms as someone other than the signed-in user.

## 3. What exists today

- **The Guard's users** live in upstream's settings file with their PINs. Upstream validates 4 to 8 digits, accepts duplicates, and gives a new user the lowest free number, so a removed user's ID is reused.
- **User number 1 is the Guard's owner.** Upstream does not allow a schedule for it, and our app sends nothing without it.
- **Schedules** are evaluated by upstream every 30 seconds and sent as a per-user on/off flag, which the outbox delivers.
- **The integration has its own Guard user**, "Home Assistant", for actions without a code. It can be turned off in the integration's options.

## 4. What Home Assistant and Alarmo offer

**Home Assistant** has three fixed groups: Administrators, Users and Read Only. Administrators and Users have the same rights over entities, so every normal user may operate every entity, the alarm panel included. The code can evaluate finer rules per entity, but it has no way to create such a group; a comment in its source says "until we get group management". So Home Assistant alone can say "administrator or not" and "may look only", but not "may disarm".

**Alarmo** has what you describe. Each of its users has `can_arm`, `can_disarm` and a limit to certain areas. Two differences matter:

- Its users are its own list. Its README suggests using the same name as the Home Assistant account, but nothing connects the two.
- The rights belong to the *code* that is typed. If Alarmo is set to need no code, it checks nobody.

We take Alarmo's idea and attach it to the Home Assistant user instead of to a code.

### 4.1 Alarmo as a requirement

**Decided: we do not rely on Alarmo** (option A; user, 2026-12-26). The user had first made it a requirement for the integration and the iOS app, for its user roles. Reading and testing Alarmo 1.10.20 for that showed that its roles cannot do this job:

- **Any signed-in user can change them.** Alarmo's web addresses for users and settings check for a login and not for an administrator. In a test with Home Assistant 2026.10.4, a normal user *and* a read-only user each created an Alarmo user with a code of their choice and the right to disarm. Both could also turn off the setting that asks for a code. Only the page in the side bar is limited to administrators.
- **They belong to a code and not to a Home Assistant user.** A phone that disarms without a PIN has no code to check.
- **Alarmo cannot say whether the Guard is disarmed.** It is its own state machine. A disarm changes its state at once, without waiting for any hardware.
- **Its codes are stored as hashes,** so it cannot show a PIN to an administrator.

So the integration has to check the right to disarm itself (section 6), with or without Alarmo.

| Option | For | Against |
|---|---|---|
| **A. Rights in our integration, Alarmo optional (recommended)** | One place decides, and only administrators can change it. One alarm state, the Guard's | No Alarmo features unless the user installs it |
| B. Alarmo required, and the Guard leads | Alarmo's areas, automations and card for everyone | Two alarm states to keep equal, with a period of disagreement at each change. Our rights must be copied into Alarmo, where any user can change the copy. One more thing to install before the phone works |
| C. Alarmo required, and Alarmo leads | One set of rules for Home Assistant | The keypad and the Guard's own alarm work without Home Assistant, so Alarmo would be wrong whenever they act. Any user can give themselves the right to disarm |

With B, the Guard's state always wins: Alarmo follows it, and a disarm in Alarmo is a request that counts only once the Guard reports it.

## 5. The model

### 5.1 Who can have a PIN

| In Home Assistant | Example | PIN | Can use the phone app |
|---|---|---|---|
| A user who can sign in | Family member | Optional | Yes |
| A person *without* a login | Cleaner, child | Optional | No |

Home Assistant's own *People* page creates both, so the second kind does not need a list of ours either. System accounts are left out.

What we store per user is only what Home Assistant has no place for: PIN, schedule, right to disarm, and which devices get the PIN. **Name and existence always come from Home Assistant.** The page links there to add, rename or delete someone.

### 5.2 Following Home Assistant

The integration sends the app the full list when it starts and after each change. Home Assistant fires an event when a user is added, changed or removed.

| In Home Assistant | On the Guard and locks |
|---|---|
| User deleted | PIN removed at once |
| User deactivated | PIN turned off, back on when reactivated |
| Login deleted, person entry kept | PIN removed. The entry can be given a new PIN |
| Person entry without a login deleted | PIN removed |
| Person entry deleted, login kept | Nothing. The user still exists |
| Renamed | Renamed |

**Protection against wiping everyone.** A list counts only if it is complete and comes from a Home Assistant that has finished starting. If *none* of the users from the last list is in it, as after a fresh installation, the app removes no PIN. The Guard's users become "not in Home Assistant", and a Repair issue asks to connect or remove them. The rule looks at all users and not only at those with a PIN, so deleting the only other person who has one still works. A backup from before a user was created also removes that user, and so the PIN. That is what "source of truth" means, and the page's history says it happened.

**If a removal cannot reach a device,** the user stays on the page as "Removed. The PIN may still work on the Guard" until it is confirmed. After 15 minutes a Repair issue appears, as for every PIN change today. This also answers how an administrator deactivates such a PIN later: they do not have to, because the app keeps trying.

### 5.3 The Guard's owner

User number 1 is always **Home Assistant's owner account**, which Home Assistant refuses to delete. The Guard therefore can never lose its owner, and no rule for handing the role over is needed. That account must have a PIN, and *Finish setup* asks for it.

At the first start after the update, the existing Guard owner is connected to that account and takes its name. The PIN does not change. Any other existing Guard user keeps working and is listed as "not in Home Assistant", with two choices: connect to a user, or remove. The integration's "Home Assistant" user is a system user and is not listed there.

### 5.4 Storage

`sac/people.json`, a private file. It keeps Home Assistant's IDs, and the last list, so that the page works while Home Assistant restarts. PINs of users who are on the Guard stay in upstream's settings file only, so that two copies cannot disagree. A PIN for locks only is stored in `people.json`.

When a PIN moves between the two, the new place is written first and the old one cleared after. A crash leaves two copies and never none.

A record is matched to a Guard user by upstream's ID *and* name, because upstream reuses IDs.

### 5.5 PINs

- **4 to 8 digits**, valid on both kinds of device. One PIN per user, the same everywhere.
- **Unique**, including turned-off users. The answer `pin_not_unique` does not say who has it.
- **Suggest a PIN** gives a free one of 6 digits.
- **An administrator can view a PIN**, to share it with a person. It is a separate action for one user, and lists never contain PINs. The app records who viewed whose PIN and when, and not the PIN. On the phone the action asks for Face ID, and the PIN is hidden again when the app leaves the screen.

## 6. The right to disarm

An administrator chooses one per user:

| Setting | From the phone or a dashboard | At the keypad and by lock link |
|---|---|---|
| **No** | Refused, even with a valid PIN | Their PIN works |
| **With a PIN** | Asks for a PIN each time | Their PIN works |
| **Yes** | No PIN needed | Their PIN works |

- **Defaults:** *Yes* for administrators, who could grant it to themselves anyway. *No* for everyone else until an administrator changes it.
- ***With a PIN*** is for a shared account, such as a wall tablet. The PIN decides who disarmed.
- **The keypad column does not change.** The Guard knows a PIN or it does not. To stop someone there, turn off or remove their PIN.
- **Arming** stays open to everyone who may operate the alarm panel. Alarmo has a separate right for it, and one can be added here if you want it.
- **Schedules** also apply to disarming without a PIN.

### 6.1 Where it is enforced

In the integration, for the phone's commands *and* for the existing alarm panel. If the panel did not check, any user could call its disarm action and get around the rule. Home Assistant passes the calling user along with each action, so the panel can check it.

| Who asks | Result |
|---|---|
| Phone app | Checked. The user comes from the authenticated connection, and the message has no field for it |
| Dashboard, or an action called by a user | Checked. This changes today's behaviour |
| Script run by a user | Checked as that user |
| Automation | Not checked, because no user is behind it. Administrators write automations |
| Apple Home through Home Assistant's HomeKit bridge | Not checked. The bridge sends no user, so this looks like an automation. Turning off actions without a code in the integration's options stops both |

**What this cannot stop:**

- A user can start an automation that disarms, if one exists.
- If Alarmo is connected to the Guard by automations, its own codes decide. Alarmo without a code lets any user disarm.
- A user who knows a valid PIN can use it at the keypad. This matters for section 8.2.

### 6.2 Disarming without a PIN

1. The phone sends `disarm` without a PIN.
2. The integration takes the user from the connection and passes its ID to the app.
3. The app checks the right, that the user is active and on the Guard, and the schedule.
4. It sends the disarm through upstream's own route, with the PIN that the app already has for that user. The Guard's command carries the user and no PIN, so its history shows who it was.

A user who has the right but no PIN is not on the Guard. Their disarm is sent as "Home Assistant". The app does not record the name yet. If actions without a code are turned off, there is no such user, and they are asked for a PIN.

Errors: `not_allowed`, `pin_required`, `pin_disabled`, `outside_schedule`. The phone asks for Face ID before a disarm by default. Home Assistant cannot check that this happened, so it protects against a borrowed phone and not against a stolen login.

Arming uses the same path. If *Ask for a PIN to arm* is on, *Yes* counts as the PIN.

**It uses the same command lock, retry and late-arm rules as today.** The first plan was a new route in the Guard API process. Going through upstream's route with the saved PIN needs none, and upstream also checks the schedule and a turned-off PIN at that moment. One effect: after five wrong PINs, disarming without a PIN is locked for 15 minutes too.

**As built in step F:**

- The decision is made in the app (`alarm.py`). The integration only passes on who asks. If the app cannot be reached, nothing is sent another way. An app from before 0.9.0 keeps the old behaviour.
- A code that Home Assistant fills in by itself (the panel's *default code*) does not count as typed.
- Home Assistant's own accounts are treated like automations: add-ons, and Nabu Casa's voice assistants.
- Arming is open to everyone. If the user's own PIN is off or outside its schedule, the Guard records "Home Assistant".
- If *Ask for a PIN to arm* is on, Home Assistant's panel itself asks everyone for a code. Only the phone lets a user with *Yes* arm without one.
- Open, for a check on the real Guard: whether arming during the entry delay or an alarm silences it. If it does, arming would be a way around the right to disarm.

## 7. Delivery and commands

Each device reports on its own, and the user's state is the worst of them: `active`, `off`, `changing` (the old PIN may still work), `not_yet_active`, `removing` (may still work). A refusal by the Guard raises the Repair issue that exists already. The Guard uses the outbox from step A, with one correction: a renamed user no longer counts as removed.

**What users see:** nothing for `active`. The other states appear on the person they concern, in plain words. A PIN that may still work is always shown. There is no list of settings groups, following "Showing delivery" in the iOS plan.

**Schedules are evaluated in one place,** upstream's function, for the Guard and for locks. If the HA host is down when a schedule ends, the PIN keeps working on both until it is back. The page says so next to the schedule.

| Command | Does |
|---|---|
| `people/list` | Home Assistant's users and people with their settings and delivery states, users "not in Home Assistant", and the devices that can be chosen. No PINs |
| `people/set` | One user, with `revision` and only the changed fields: PIN, schedule, right to disarm, devices |
| `people/clear` | Removes the PIN and settings. The Home Assistant user stays |
| `people/view_pin` | One user's PIN. Recorded |
| `people/suggest_pin` | A free PIN |
| `people/connect` | Connects a Guard user "not in Home Assistant" to a person. The PIN stays |
| `people/remove_other` | Removes such a Guard user |

The integration has one more, `people/sync`, for the list itself. Clients cannot call it. The app repeats a digest of the last list, and the integration sends the list whenever the digest differs, so a missed event does no harm.

Step E has the PIN, the schedule and an on/off switch. The right to disarm comes with F and the devices with G.

All are for administrators. The contract stays at version 1, because it only gains commands and fields. `revision` is random and not derived from the PIN, which is short enough to find by trying them all. New error codes: `pin_not_unique`, `owner_required`, `not_allowed`, `pin_required`.

`info` gains `disarm` for the signed-in user: `no`, `pin` or `yes`. The phone shows the matching control, and the integration decides again on every command.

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
- Our app manages only the users that it added, and remembers which those are. Others stay untouched and are shown as "added in Lock Code Manager".
- If someone edits one of our users there, the page shows the difference and offers *Send again*. Nothing is copied back.

### 8.2 The cost: PINs become readable in Home Assistant

Accepted by the user on 2026-12-26. Letting an administrator view a PIN (5.5) is a different thing from what happens here, because this reaches **every** user:

1. **Every user of your Home Assistant can read the PIN.** It is the state of a text entity. The project's own code says so: "the PIN entities' states remain readable to them", meaning non-administrators.
2. **It is stored in the history database and in backups that include it.** The recorder stores that state, and also each action call with its data. By default it excludes neither.
3. **Reading it leaves no trace, and it keeps working** after that person loses access to Home Assistant.

**It weakens the right to disarm.** A user set to *No* cannot disarm through Home Assistant, even with a PIN. But they can read someone else's PIN and type it at the keypad. So once a PIN is on a lock this way, *No* limits remote use only.

| Option | For | Against |
|---|---|---|
| **A. Lock Code Manager, off per user until chosen (accepted)** | Does the hard part, and supports far more than Z-Wave | The exposure above |
| B. Our integration writes to Z-Wave locks itself | No entity, no action call, no history. Only administrators can see a PIN | Z-Wave only. We would own slot choice, reading back and repairs, for locks that we cannot test |

B stays possible later: a lock is a delivery target, and what is behind it can be changed without touching the rest.

The page warns about this before the first lock is ticked. It also gives the recorder settings that keep the PINs out of the database:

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
People                                        Add or remove people in Home Assistant >
Jo       Owner     Disarm: yes                                      [Edit]
Alex     Mon-Fri   Disarm: no    PIN not yet active on Front door   [Edit]
Tablet   No PIN    Disarm: with a PIN                               [Edit]
Sam      Removed. The PIN may still work on the Guard
```

*Edit* holds the PIN (view, change, suggest, remove), schedule, right to disarm and devices. The phone shows the same in phase 4.

## 10. Failure and mixed versions

| Case | Result |
|---|---|
| Home Assistant is restarting or unreachable | Nothing changes. PINs keep working |
| None of the known users exists any more | Nothing changes, and a Repair issue asks (5.2) |
| `people.json` is damaged | It is set aside. The Guard's users appear as "not in Home Assistant" and keep working. Everyone but administrators loses the right to disarm, and a Repair issue says so |
| Lock Code Manager is removed | Its locks show as unreachable. PINs may still work there, and the page says so |
| Old integration, new app | The app never gets a list, so nothing is removed. Everything works as today |
| New integration, old app | `people/*` answers `app_too_old`. The alarm panel works as today |

**The update changes who can disarm.** Users who are not administrators can disarm from dashboards today, without a code while that option is on. After step F they cannot until an administrator allows it. The changelog says this first, and a Repair issue lists it once if such users exist.

## 11. Testing

- **Following Home Assistant:** each row of 5.2, changes made while the app is stopped, an incomplete list, a list with nobody known in it.
- **The right to disarm:** each setting, through the phone's command, the alarm panel, a script and an automation, and a message that tries to name another user.
- **App:** connecting existing users, reused IDs, a crash at each write, duplicate PINs, two clients editing at once.
- **No PIN** in any log line, event, list or record. Only `people/view_pin` and `people/suggest_pin` return one.
- **Locks:** a fake Lock Code Manager that accepts, refuses, stays silent and disappears. Then the real one with its virtual lock.

**Hardware checks**

| Step | Check |
|---|---|
| E | Give a user a PIN: it works at the keypad. Give them a schedule that ends in 5 minutes: it stops. Delete the user in Home Assistant: it stops |
| F | Disarm as a user who is **not** the owner. The Guard accepts it, and its history shows the right name |
| G | L1, then give and remove a PIN on both the Guard and the lock |

## 12. Decisions

| # | Question | Decision |
|---|---|---|
| 1 | May PINs be readable in Home Assistant through Lock Code Manager? | **Yes** (user, 2026-12-26). Administrators can also view a PIN in the app and on the phone |
| 2 | Disarm from the phone without a PIN? | **Yes for now** (user), for users an administrator allows |
| 3 | Does deleting a Home Assistant user stop the PIN? | **Yes** (user). Home Assistant's users are the source of truth |
| 4 | People without a login, such as a cleaner | **Home Assistant's own person entries** (user, 2026-12-26; 5.1) |
| 5 | Users who are not administrators, after the update | **No disarming until an administrator allows it** (user, 2026-12-26; section 10) |
| 6 | Is Alarmo required? | **No** (user, 2026-12-26, after the test in 4.1) |

## 13. Not verified

- **[UNVERIFIED]** The Guard accepts a disarm from a user who is not the owner without a PIN having been entered. Disarms sent as the owner work.
- **[UNVERIFIED]** The Guard obeys the per-user *enabled* flag that schedules rely on (step A, check 5).
- **[UNVERIFIED]** Lock Code Manager sees the code in slot 2 (L1), and works with this lock at all.
- **[UNVERIFIED]** The pattern `text.*_pin` matches its PIN entities.
- **[UNVERIFIED]** Home Assistant 2026.12 behaves like the 2026.10.4 source I read, for the recorder, users, people and the calling user of an action.

## Sources

- Users, schedules and the arm command: `.upstream/server/owner-service/wyse_guard_api.py`
- Delivery states: `app/secure_alarm_companion/controller/sac_controller/outbox.py`
- Lock Code Manager: `README.md`, `services.yaml`, `text.py`, `binary_sensor.py`, `websocket.py`, `ha/services.py`, `ha/slot_coordinator.py`, `model/events.py`
- Home Assistant 2026.10.4: `auth/permissions/system_policies.py` and `auth/auth_store.py` (groups), `auth/__init__.py` (user events, the owner cannot be removed), `components/person/__init__.py`, `components/automation/__init__.py` (no user in an automation's context), `core.py` and `components/recorder/core.py` (action data is stored)
- [Alarmo](https://github.com/nielsfaber/alarmo) 1.10.20: `store.py`, `alarm_control_panel.py`, `websockets.py`, `README.md`. The access test ran its real web views in Home Assistant 2026.10.4's test environment
- Slot 2 and the empty user list: [lock link design](2026-12-23-lock-link-design.md)
