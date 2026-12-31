# Lock link: a keypad unlock disarms the Guard

Date: 2026-12-23. Status: approved 2026-12-23; the retry and missing-counter rules were corrected while planning, the same day. Updated 2026-12-24 for the arm resend of app 0.4.1: see "Arms through the app that arrive late". Updated the same day after the final review: a Guard report from before a restart is not believed, and jobs more than 24 hours old are dropped.
Replaces the "Disarm when a lock is unlocked by code" blueprint in §6.6 of the [main design](2026-11-29-nest-secure-home-assistant-design.md).

## Why

When someone unlocks the front door with a valid code, the Guard should disarm. A Home Assistant automation can do this, but it tries once: if that attempt fails, the door is open and the alarm is still armed. The Guard panel was unavailable several times on 2026-12-22 and 23, usually for about 15 seconds and once for 3.5 hours, so a lost attempt is realistic.

## Goals

- The app page lists the locks Home Assistant knows about, and the user ticks the ones to link.
- A code unlock on a linked lock disarms the Guard, from Home or Away.
- The app saves the disarm to disk and retries until the Guard is confirmed disarmed.
- The user is told when a disarm is not getting through.

## Non-goals

- Shared users and PINs across Home Assistant, the lock and the Guard. That is the next project; see "What comes next".
- Locks other than Z-Wave ones. They are listed but cannot be ticked yet.
- Locking the door, or arming when the door locks.
- Choosing which codes disarm. Any valid keypad code does.
- Ending a panic alarm.
- Changing the user's existing Alarmo automation.

## Must never happen

- An unlock from Home Assistant disarms the Guard, or one from inside does outside the rules of the [inside unlock design](2026-12-30-inside-unlock-design.md).
- An old unlock switches off an alarm that was set after it.
- The app reports success from out-of-date Guard data.
- A PIN is read, stored or logged by this feature.

## What the design rests on

Checked on the user's system or in the pinned upstream code (89077bf):

- **Lock:** Yale YRD430-ZW3, Z-Wave node 30, Home Assistant 2026.12.3. A keypad unlock fires the event `zwave_js_notification` with `command_class: 113`, `type: 6`, `event: 6` and `parameters: {"userId": 2}`, where `userId` is the code slot. A manual unlock has a different label, "Manual unlock operation".
- **PIN lockout:** the Guard API's disarm route needs a PIN. Five wrong PINs from any client block every disarm through it for 15 minutes, correct PINs included.
- **False "already off":** that route answers `ALREADY_APPLIED` from the saved state without checking that the Guard is connected. The status also shows `DISARMED` when the arm mode is missing.
- **A dropped connection looks connected:** the gateway's connection flags stay set when the Guard silently goes away, so only the age of its last message shows it. A command sent then times out after about 8 seconds.
- **Commands can take effect late:** the gateway deletes each command when it picks it up, and OpenWeave resends an unanswered message 3 times, 2 seconds apart. That suggested a limit of about 8 seconds, but it is not one: while app 0.4.1 was being prepared, a real Guard carried out an arm about 30 seconds after the app sent it, although the app had long reported a timeout. In one such stall the Guard's reports kept arriving while commands did not get through, so a fresh report does not show that commands do.
- **Freshness:** upstream treats Guard data as fresh for up to 300 seconds.
- **Arm state:** trait `0x235a0303` holds the mode in field 1 (1 = disarmed), a counter in field 2 and a time in milliseconds in field 7. The app 0.3.7 log from the real Guard shows field 2 rising by exactly one at each change of mode, disarms included, and the Guard accepting app disarms sent as the owner. Not seen yet: a disarm as the "Home Assistant" user, the end of the exit delay, a door opened while armed, and how far field 7's clock is from Home Assistant's.
- **App access to Home Assistant:** `homeassistant_api: true` lets the app use `ws://supervisor/core/websocket` with its `SUPERVISOR_TOKEN`. [Home Assistant's docs](https://contributors.home-assistant.io/apps/guides/communication/) say the app then acts as an administrator.

## Approaches considered

| Approach | For | Against |
|---|---|---|
| **The app listens and disarms (chosen by the user)** | Matches the tick-box page; one component owns the saved job and the retries; avoids the PIN lockout | The app gains administrator access to Home Assistant |
| The integration listens and disarms | No new permission; lock events are in-process | Uses the PIN route and its lockout; settings live away from the app page |
| The app connects to the Z-Wave JS server | Works while Home Assistant restarts | Z-Wave only; a second connection to configure |

## Design

### Parts

All parts are in the app. The integration does not change.

| Part | Runs in | Job |
|---|---|---|
| Home Assistant connection | controller | Keeps the websocket open, lists locks, receives unlock events, sends notifications |
| Lock links | controller | Stores which locks are ticked |
| Disarm job | controller | Saves, retries and finishes the pending disarm |
| Local disarm route | guard-api | Makes one attempt and reports the Guard's real state |
| Page section | controller page | Tick-boxes, connection status, last result |

### Listing and linking locks

- The list comes from Home Assistant's entity and device registries: every enabled entity in the `lock` domain, with its name and area.
- A lock can be ticked if its integration is `zwave_js`. Others show "Keypad unlocks from this type of lock aren't supported yet".
- A link stores the device ID and last known name in `sac/lock-links.json`. If the device disappears, the link stays and the page shows "Not found in Home Assistant", with the option to untick it.
- Nothing is linked by default. An unlock found in the logbook from before a lock was ticked never disarms, and unticking a lock drops its pending disarm. If two linked locks were unlocked while the Guard was unreachable, the job belongs to the later one, and unticking that lock drops it for both.

```
Locks that disarm the Guard

[x] Front Door Lock      Entry Hall
[ ] Garage Lock          Garage    Not supported yet

Notify   [ Tim's iPhone          v ]
Status   Listening for unlocks
Last     5:20 PM  Front Door Lock, code slot 2: disarmed in 1.4 s
```

The screen's text about what disarms has changed: each lock's row now names its two settings. See the [inside unlock design](2026-12-30-inside-unlock-design.md).

### Recognising a code unlock

An event counts only if all of these hold: it is `zwave_js_notification`, its `device_id` is linked, `command_class` is 113, `type` is 6 and `event` is 6. Live events are matched by number, not label. The lock's `unlocked` state is never enough.

### The disarm job

1. **Save.** Write the job to `sac/pending-disarm.json` (unlock time from the event's `time_fired`, lock, slot) and flush it to disk before the first attempt. There is one job at a time; a newer unlock replaces the unlock time on it.
2. **Check.** If the Guard is confirmed disarmed (below), finish without sending anything.
3. **Send.** Call the local route. An attempt that gets no answer takes about 9 seconds. Wait 1 second between failed attempts for the first minute, then 5 seconds, and try within a second of the Guard being heard from again.
4. **Finish** in one of three ways:
   - **Disarmed:** the Guard is confirmed disarmed.
   - **Cancelled:** the Guard was armed after the unlock, or the app cannot rule that out.
   - **Expired:** 15 minutes have passed since the unlock.

A job left by an app restart resumes from step 2, treating the moment of the restart as an unanswered attempt. A job whose unlock is more than 24 hours old when the app starts, as after restoring a backup, is dropped without a message. The result of the last job is kept for the page.

**Confirmed disarmed** means the gateway reports an active, confirmed Guard connection, field 1 is exactly 1, the Guard has been heard from since the last arm command sent through the app, and one of:
- before sending: the Guard was last heard from within 120 seconds; if not, a disarm is sent anyway;
- after sending: the Guard accepted the command, or its state was updated after the send.

**A report from before a restart does not count.** The gateway rewrites its state file only when the Guard subscribes again, so after a restart the file still holds the last report from before it, and says confirmed. When the Guard API starts, it remembers which report is in the file, by its three times as written: last notify, last keepalive and subscribed. While the file still holds exactly that report, or has no time in it, the state counts as not readable yet, both for the decision and in `GET /sac/v1/arm-state`. So the job waits, and nothing is sent, also in the first minute after an unlock. The times are not compared with the time of the start, because a clock set back after boot would then block every disarm. The cost: if only the Guard API restarted, or the Guard reported just before the start, the job waits for the next report, up to about 2 minutes.

For 60 seconds after an older arm that got no answer, only the Guard accepting a disarm counts. See "Arms through the app that arrive late".

**Armed after the unlock** is decided from the arming counter (field 2), not by comparing clocks. The app keeps the last counter and mode it received from a live Guard, with the time it received them, and saves them to disk. Before every attempt:

| What the app knows | Action |
|---|---|
| Counter unchanged since before the unlock | Send |
| Counter rose, and the app saw the arming before the unlock | Send |
| Counter rose after the unlock while the Guard was connected, or someone armed through the app after the unlock, even if the Guard was already armed | Cancel |
| Counter changed, and the app cannot tell whether that was before or after the unlock | Hold back: cancel and tell the user |
| Counter changed, and an arm asked for through the app before the unlock was sent in the last 60 seconds | Hold back: cancel and tell the user |
| No counter saved from before the unlock | Hold back: cancel and tell the user |
| Guard reconnecting, its counter not readable yet, or no new report since the Guard API started | Keep the job and wait |

"Rose" means "is different", because a Guard restart may reset the counter. A change that leaves field 1 at 1 is a disarm and finishes the job once the Guard is confirmed disarmed.

**When the Guard is silent**, the app retries blindly for the first minute after the unlock only, and not before the first new report after a restart. After that it sends only when the Guard has been heard from since both the unlock and the last unanswered attempt, so its counter has been read again. Otherwise a retry could reach a returning Guard before the app learns it was armed at the keypad. The first minute keeps a small risk: a disarm sent up to a minute after the unlock can take effect about 30 seconds later, so it could switch off an alarm set at the keypad within about a minute and a half of the unlock, if the Guard has not reported that arm yet.

**If the host's clock is set back,** the app does not count anything stamped in the future as recent: it sends nothing until the clock has passed the time of the unlock, and does not treat a future "last heard" time as confirmation. Two small risks remain: a clock set back to a time still later than the unlock makes the first minute of blind retries last longer; and an unlock found only in the logbook, after the clock has been set back and has caught up again, may be put in the wrong order.

**Known limits around arming from Home Assistant.** Upstream answers "already armed" from its last report without sending anything. If someone presses Arm for the mode that is already on, after a disarm has gone out but before the Guard has reported it, the alarm ends up off although the press seemed to work; Home Assistant shows it as off once the report arrives. And if any other report from the Guard arrives between an arm through the app and the report of that arm, the app can take the alarm to be off and end the job, leaving it on.

Field 7 is shown in the log only, unless hardware check 2 proves its clock can be trusted.

The user chose holding back over disarming anyway (2026-12-23). It keeps an old unlock from switching off a newer alarm, at the cost of sometimes leaving the alarm on after a real unlock.

### Arms through the app that arrive late

Since 0.4.1 the app sends an arm or disarm from Home Assistant a second time if the Guard did not answer and then reconnects. An arm can also take effect about 30 seconds after it was sent. So an arm asked for before the unlock could switch the alarm on after the door was opened.

**An arm has two times.** `asked_at`, when the request came, is compared with the unlock: an arm is "after the unlock" only if it was asked for after it. `sent_at`, the start of its latest send, decides whether a "disarmed" report is new enough to believe.

**An unlock gives up older arms.** When a lock disarm is requested, every arm still being handled that was asked for at or before the unlock is marked, before waiting for the command lock. A marked arm is not sent, or not sent again, and Home Assistant shows it as failed. A newer arm is never given up. If the unlock seems to be in the future, because the clock was set back, nothing is marked.

**The 60-second rule.** The app remembers the last arm that got no answer, until the Guard answers any arm or disarm by accepting or refusing it. For 60 seconds from its `sent_at`, if it was asked for at or before the unlock:
- a "disarmed" report does not end the job. If the counter is unchanged, a disarm is sent although the Guard says it is off, and the job ends when the Guard accepts it. Without a saved counter the job is cancelled and the user is told;
- if the Guard turns out to be armed with a changed counter, the job is cancelled and the user is told. That may be the old arm or a new one at the keypad, and an unlock must never switch off an alarm set after it. This part also covers an arm that was answered;
- if the counter has changed and the Guard says it is off, the job waits until the 60 seconds are over. "Still trying" can therefore be sent although the Guard is off.

If the Guard refuses a command while an arm is remembered, the arm may have landed just before the refusal, without its report. So `sent_at` moves up to the time of the refusal: an older "disarmed" report no longer counts, and the next attempt sends again, as the owner if the Guard refused the "Home Assistant" user. An acceptance does not move it.

**Longer waits.** A lock disarm is sent once per attempt and is never resent by the 0.4.1 mechanism; the saved job does the retrying. But a disarm from Home Assistant, or an arm asked for after the unlock, may hold the command lock for up to about 45 seconds while it is resent. Attempts then answer "waiting" after 10 seconds and are repeated.

**Not proven:**
- That a real Guard carries out two commands in the order they were sent. If a stuck arm can arrive after a disarm that the Guard has accepted, the alarm still comes on. Hardware check 8 in the plan looks for this after a reconnect. It does not cover a one-way stall, where reports arrive but commands do not.
- That a late disarm cannot switch off a new alarm. The risk described under "When the Guard is silent" also exists while the Guard still reports "off" after an unanswered arm, because a disarm is then sent although nothing seems wrong: a keypad arm within about a minute and a half of the unlock could be switched off if the Guard has not reported it.
- That 60 seconds is long enough. The longest delay seen is about 30 seconds.
- The memory of arms is lost when the Guard API restarts. A stuck arm from before the restart is then not known.

### The local disarm route

`POST /sac/v1/lock-disarm` is added to our API launcher, beside the fabric-secret route.

- It accepts calls only from inside the container (loopback) and with the API token.
- It builds the disarm with upstream's own function and sends it with upstream's `dispatch_guard_command` while holding `_cmd_lock`, so it cannot collide with another command. It does not touch the PIN check or its lockout.
- It holds `_cmd_lock` for one attempt only, so an arm or disarm from Home Assistant waits about 9 seconds for it at most. It may itself wait longer for a command that is being resent; see "Arms through the app that arrive late".
- It applies the "confirmed disarmed" and "armed after the unlock" checks inside that lock, immediately before sending.
- `GET /sac/v1/arm-state`, with the same access rules, lets the controller keep its record of the counter.
- It answers with the outcome, connection state, arm mode, and fields 2 and 7.

**Who the Guard sees disarming:** the "Home Assistant" service user (name "Home Assistant", role "Service") if it exists, otherwise the owner. If the Guard refuses that user, the app sends as the owner from then on, and Guard history shows the owner's name. Guard history then reads "Disarmed by Home Assistant via App". The app page shows the lock and slot. Showing the person needs the slot-to-person mapping in the next project.

### Missed events

The controller reconnects with increasing waits, up to 30 seconds. After each reconnect it subscribes first, then asks Home Assistant's logbook for keypad unlocks on linked locks in the last 15 minutes, and handles any it has not already processed. This covers app restarts and backups, which stop the app.

The logbook gives the time and a text message but not the event numbers or the slot. Catch-up therefore matches the exact text 'Keypad unlock operation', and these jobs show no slot. The logbook command is not in the developer docs; if it fails, the app logs that and carries on with live events.

An unlock is lost if Home Assistant or Z-Wave JS was down when it happened. The app does not guess from the door being unlocked.

### Telling the user

- If a job is unfinished 20 seconds after the unlock, and the app has worked on it for 10 seconds, send: "Front Door Lock was unlocked, but the Guard isn't disarmed yet. Still trying. Use the Guard's keypad if you're there."
- If it expires, send: "The Guard could not be disarmed after Front Door Lock was unlocked."
- If it is cancelled because the order is unknown, send: "Front Door Lock was unlocked, but the Guard may have been armed since, so it was left armed." If it is cancelled because the Guard was clearly armed again after the unlock (seen while connected, or asked for through the app), send nothing, unless a "still trying" message is showing; then replace it with "The Guard was armed again, so it was left armed."
- If a job that caused a notification later succeeds, replace the notification with "The Guard is now disarmed."
- If a lock is unticked while "still trying" is showing, replace it with "Front Door Lock no longer disarms the Guard, so the app stopped trying."
- Messages always go to Home Assistant's notification list. The page has one optional choice of phone, taken from the `notify.mobile_app_*` actions.
- If Home Assistant is unreachable the message waits; it never delays the disarm.
- **Activity entry (0.5.1, asked for by the user after the first test):** when the Guard accepts a disarm and had last reported itself armed, the app calls `logbook.log` on the Guard's alarm entity: "disarmed by Front Door Lock (code slot 1)", without the slot if it is unknown. It names the unlock the disarm was sent for, even if a newer one has replaced it. It is tried once and not saved, because Home Assistant stamps the entry with the time it arrives. There is no entry when nothing was sent, when the last report said the alarm was off, or when an attempt went unanswered and the Guard was later found off: something else may have disarmed it.
- The page shows "Not listening" with the reason while the connection is down.

### Security

- The app becomes an administrator of Home Assistant. It uses this only to read registries, subscribe to `zwave_js_notification`, read the logbook, send notifications and write the activity entry. DOCS.md and the changelog say so.
- Anyone with a working lock code can disarm the alarm. That is the purpose, and the page says it.
- Changing links goes through the ingress page, which only Home Assistant administrators can open.

## Testing

- **Unit:** event matching (manual, wrong device, wrong type), job rules with a fake clock, restart in the middle of a job, a job from an old backup, stale and missing Guard data, every row of the armed-after-unlock table, notification timing.
- **Fake Home Assistant websocket:** sign-in, reconnect, catch-up without handling an unlock twice, a refused logbook command.
- **Simulator:** armed Home and Away to disarmed; Guard silently offline then back; armed at the keypad during the outage, or while the whole app was down; PIN lockout active while the lock link still works; an older arm that is stuck, queued or waiting to be resent.
- **Real Guard and lock**, before release:
  1. The Guard accepts the disarm from the chosen user.
  2. Fields 2 and 7 through arm Home, arm Away, the end of the exit delay, and disarm, noting how far field 7 is from Home Assistant's clock. If the end of the exit delay raises field 2, an unlock during the exit delay would be cancelled wrongly, and the rule must change.
  3. The time from code entry to disarmed, against the Guard's entry delay.
  4. A door opened while armed, then disarmed within the entry delay. If that alone changes field 2, retries would cancel themselves, and the rule must change.
  5. App restarted just after an unlock; Guard's Wi-Fi interrupted during an unlock.
  6. Turning the thumbturn does not disarm.

Checks 1, 2 and 4 come first, because they can change the design.

## Calls made here, open to correction

- Expiry at 15 minutes, and the first notification at 20 seconds.
- Which cancelled jobs send a message.
- The optional phone choice on the page.
- Guard history shows "Home Assistant" until people are mapped to slots.
- The feature ships as app 0.5.0, after 0.4.0 is released.

## Left to the builder

Module names, the websocket library (it must work on Ubuntu 22.04's Python 3.10), the page's exact layout, and the controller endpoints for reading and saving links (ingress only).

## What comes next

Shared users and PINs get their own design. This project leaves it the Home Assistant connection and the slot number of each unlock. That design must first solve:

- Guard user changes reach the Guard only when Finish setup runs, so a removed PIN keeps working until then.
- Home Assistant lists no users on this lock although slot 2 works, so picking the "first free" slot could overwrite a real code.
- The Guard API does not reject duplicate PINs.
- The lock stores no names, and Home Assistant people have no PIN. PINs must be 4 to 8 digits to work on both devices.
