# Unlocking from inside disarms the Guard

Date: 2026-12-30. Status: approved in conversation, 2026-12-30. Extends the [lock link design](2026-12-23-lock-link-design.md), whose rules hold unless this document changes them.

## Why

Someone who leaves in the morning while the Guard is armed Home sets off the alarm. Turning the inside knob is a good sign that a person in the house is on their way out, so it should disarm the Guard. It is a weaker sign than a code, so it counts only at times that the user chooses.

## Goals

- Each lock has two settings: disarm when unlocked with a code (as today), and disarm when unlocked from inside. Either, both or neither can be on.
- An inside unlock disarms only a Guard that is armed Home, and only on the days and between the times set for that lock.
- It has the saved, retried disarm that a code unlock has.

## Non-goals

- Different rules per person: the lock does not say who turned the knob.
- Telling a key from the knob. Z-Wave reports both as a manual unlock, and a key counts as an authorised user (user, 2026-12-30).
- A Locks screen in the iOS app. There is none for code unlocks either.
- Unlocking from Home Assistant. It still never disarms.

## Must never happen

- An inside unlock gives up, or undoes, an arm to Away that the app knows of.
- An inside unlock stops an alarm or entry countdown that was already running.
- An inside unlock replaces, or takes the place of, a disarm for a code unlock.
- An upgrade changes the code setting of a lock, or loses a pending disarm.

## Approaches

| Approach | For | Against |
|---|---|---|
| **Extend the saved disarm job (chosen)** | One set of retry and ordering rules; survives restarts | Touches code that already works |
| A second job beside it | The code path stays as it is | Two jobs could send at once, and their messages would compete |
| A Home Assistant automation | No app change | Tries once. The user ruled this out for code unlocks |

## Design

### Settings

```
Front Door Lock
Entryway
  Disarm when unlocked with a code       [on]
  Disarm when unlocked from inside       [on]
    Days    Mon Tue Wed Thu Fri Sat Sun
    From    07:00
    Until   11:00
```

- The inside setting is off at first, after an upgrade too. Turning it on saves every day, 07:00 to 11:00, which the user can then change.
- A window has `days` (1 is Monday), `start_min` and `end_min`, with the meaning they have in a PIN's schedule: the start counts and the end does not, and a window past midnight looks at the day on which the unlock happens. At least one day is needed, and the two times must differ.
- It is saved in `sac/lock-links.json` under a new key, `inside`, beside `locks` and `phone`. `locks` keeps its meaning, "unlocked with a code", and its form.
- Turning the setting on, or changing its window, counts from that moment: an earlier unlock found in the logbook does not use it.

### Which unlocks count

A Z-Wave Access Control notification with `command_class` 113, `type` 6 and `event` 2; in the logbook, the text `'Manual unlock operation'`. The user's lock has reported that text.

The window is judged once, by the time of the unlock in Home Assistant's own time zone, read from Home Assistant when the app connects, when the *Locks* screen is open, and every hour while an inside setting is on. A retry may therefore go out after the window ends. While the time zone is unknown, no inside unlock disarms and the page says so. If the time zone is read within 15 minutes of connecting, the catch-up judges those unlocks after all.

### What the Guard was doing at that moment

A job is made only if the app knows that, when the knob was turned, the Guard was armed Home with no alarm, entry countdown or panic running. Otherwise nothing is sent and there is no message; the reason goes to the app's log.

- The app already reads the Guard's state every second while a lock is linked. It now also reads the alarm state (`0x235a0301` and `0x235a0307`, field 1) from the same report, and remembers in memory what it saw and when.
- A reading counts if the Guard was heard from in the 180 seconds before it. The Guard makes contact about every 120 seconds.
- The last reading at or before the unlock decides, if it is at most 5 seconds older than the unlock.
- **An alarm that starts after the unlock does not stop the disarm.** Opening the door starts the countdown, so this is the normal case when the first attempt is slow. The same goes for a full alarm or a panic that starts while the app is still trying.
- After a restart of the app nothing is known about the time before it, so an inside unlock from then does nothing. A code unlock from then still disarms.
- A missing alarm state never affects code unlocks.

An alarm that started within about a second before the unlock may not have been read yet, so the disarm goes ahead. In the other direction, if the lock's report arrives later than the opened door's, the unlock does nothing and the countdown runs. A hardware check looks for this.

### The job

There is still one job. It is marked `inside` or not.

- An inside unlock is ignored while a disarm for a code unlock is pending. A code unlock always replaces a pending inside one, even if its report arrives late.
- The rule against handling an unlock twice compares unlocks of the same kind only. A code entered within 2 seconds of a turn of the knob counts.
- Turning a setting off drops a pending job of that kind only.
- Files saved by 0.13.0 and older load as code unlocks.

For an inside job, these rules differ from those for a code unlock:

| Situation | Code | Inside |
|---|---|---|
| An arm from before the unlock is still being sent | Given up | Left alone |
| An arm through the app has no newer report from the Guard yet, or had no answer in the last 60 seconds | Send | Wait |
| An arm through the app is waiting for its turn to be sent | Given up | Wait |
| A panic was asked for through the app in the 15 minutes before the unlock, and not refused | Send | Leave it alone; end silently |
| An arm to Away was sent through the app and not refused, and that was less than 60 seconds ago or the Guard's counter is still the one from before it | Send | Wait |
| The time of the last report is in the future, after the clock was set back | Send | Wait |
| The Guard is armed, and its counter differs or its mode is not Home | Depends on the order; may send a message | End, without a message unless "still trying" was sent |
| The Guard has not been heard from since the unlock | Send again for 60 seconds | Send once, then wait for a report |

An inside attempt never queues for its turn to send: if another command is being sent, it tries again a moment later. Otherwise it would hold up a code entered meanwhile.

Hearing from the Guard after an arm does not prove that it has reported the arm: a sign of life counts as hearing from it. That is why the counter decides.

**What remains:** if the Guard loses contact, somebody arms it Away at the keypad, and the knob is turned before it reports again, that one send can switch Away off. It needs all three within about 3 minutes, inside the window. In the same way, an alarm that starts while the Guard is out of contact, shortly before the knob is turned, is not known to the app, which sends once.

### What the user sees

- **Page:** under the list, "With a code, the Guard is disarmed from Home or Away. From inside, only at the times you choose, and it is meant only for a Guard armed Home. It then stays off until somebody arms it again."
- **While pending:** "Front Door Lock was unlocked from inside at 7:42 AM: not disarmed yet."
- **Activity:** "disarmed by Front Door Lock (from inside)".
- **Messages:** as for a code unlock. The one for a setting turned off becomes "The setting for Front Door Lock was turned off, so the app stopped trying."

## Testing

- **Unit:** the window at both ends, past midnight, across a clock change, and against upstream's own schedule function; every row of the table above; an alarm before, at and after the unlock; saved files from 0.13.0.
- **Simulator:** an inside unlock with the Guard off, Home, Away, arming Away, in a countdown and in an alarm; a countdown that starts during a retry; an Away arm waiting to be resent.
- **Real lock and Guard,** with the window set around the time of the test:
  1. Armed Home, turn the knob and open the door at once: the Guard is disarmed and no alarm sounds. Read the log for which report came first.
  2. Armed Away, turn the knob: still armed.
  3. Armed Home outside the window, turn the knob without opening the door: still armed.
  4. A code still disarms from Home and Away.

## Calls made here, open to correction

- The days, which the user did not ask for but approved.
- 180 seconds, 5 seconds, and sending only once to a silent Guard.
- No message when an inside unlock does nothing.
