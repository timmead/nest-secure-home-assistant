# HA foundations: design

Date: 2026-12-26. Status: **approved** (decisions in section 12). Step A: [implementation plan](../plans/2026-12-26-settings-outbox.md).

This is phase 1 of the [iOS companion plan](2026-12-26-ios-companion-app-design.md). It changes the HA app and the integration only. No iOS code.

Statements about code were checked against this repository at `968a3fd` (app 0.5.3, integration 0.1.5) and upstream at the pinned `89077bf`. **[UNVERIFIED]** marks what still needs hardware or a newer Home Assistant to confirm. Nothing here has been built or run.

## 1. What it delivers

1. **Settings apply themselves.** A changed PIN, option or schedule reaches the Guard without pressing *Finish setup*.
2. **One management API** in the HA app, used by its own page and by the integration.
3. **Jobs** that survive a closed page and can be watched by several clients.
4. **Websocket commands** in the integration, with permissions and versioning.
5. **The sign-in return page** for the iOS app.
6. **A contract**: one schema and one set of examples, tested on each side.

Not included: people and PINs (phase 1b), the BLE hand-off, forget and adopt (phase 3), Detect pairing, Tag enrolment and the page wizard (phase 4), test modes (phase 5). Section 10 shows how each one plugs in.

## 2. What I found in the code

These findings shape the design.

**PIN schedules would not be enforced at the keypad.** Upstream's gateway sends every schedule to the Guard as an empty list. It relies on a per-user *enabled* flag instead, which the API recalculates every 30 seconds as schedules open and close. That works upstream because each change is pushed. We push only on *Finish setup*, so the Guard keeps whatever flag it had at that moment. A cleaner's PIN limited to Tuesday mornings would either work all week or not at all. Nobody is affected yet, because neither our page nor the integration can set a schedule or manage people. It has to be fixed before 1b does.

**The clock change has the same problem, and this one is live.** The Guard's UTC offset is a setting too, so it stays wrong after a daylight-saving change until the next *Finish setup*.

**Detect settings need a gateway patch before any Detect is paired.** The gateway learns which Detects exist, and their settings, from a file that we keep only while a push runs. A Detect that connects at any other time gets no settings.

**The directory service refuses Detects.** It answers only the Guard and a list of allowed device IDs, and we never set that list. Upstream leaves it empty by default as well, so Detects may not need the directory. **[UNVERIFIED]**: spike I3 must check for `Directory denied query` in the log.

**We can avoid spike I8.** The question was whether the Guard accepts a push with only the changed traits. The form it already accepts is *core traits plus one more*. The outbox can send exactly that form, once per changed group. I8 becomes an optimisation.

## 3. Structure

```
 iOS app              browser
    │ HA websocket       │ ingress (admin only)
    ▼                    │
 Integration             │
  permissions,           │
  fan-out                │
    │ bearer token       │
    ▼                    ▼
 Controller :8099 ── command table ── jobs ── hardware lock
    │                                            ▲
    │ reads and writes settings                  │
    ▼                                            │
 Guard API :8420 ──▶ guard-settings.json ──▶ outbox ──▶ gateway ──▶ Guard
  (upstream)          desired state          compares, sends
```

- **Controller:** all management. It is the only place with setup logic.
- **Guard API:** live status, arm, disarm, panic, and every settings write, so upstream's settings lock still protects the file.
- **Integration:** reads status from the Guard API as today and everything else from the controller.

Management goes through the controller rather than straight to the Guard API because it needs jobs, revisions and delivery status, which upstream does not have. Status and commands stay on the Guard API, because an extra hop would only add delay and a second thing that can fail.

## 4. The settings outbox

### 4.1 Compare, do not record

The outbox stores no queue of changes. It compares two things:

- **Desired:** the settings file.
- **Delivered:** a fingerprint per group of settings, saved when the Guard accepted that group.

Any difference is work to do. This is better than marking changes as they are made:

- It catches every writer: the page, the integration's own Guard user, and upstream's schedule timer.
- It survives a crash at any point, because nothing can be lost between saving a setting and recording that it changed.
- Changes merge by themselves. Turning a setting on and off again leaves nothing to send.

The fingerprint is of the exact snapshot that was sent. A change made during a push therefore still shows as a difference afterwards.

### 4.2 Groups

The groups are today's push stages. Each lists the settings that feed its trait, read from the gateway source.

| Group | Trait | Fed by |
|---|---|---|
| `passcodes` (core) | `1401`, `001d`, `0e01`, `0d02` | Users (ID, slot, PIN, enabled), app keys, fabric secret, setup flags |
| `time_zone` | `1103` | Zone name, UTC offset |
| `arm_settings` | `235a0304` | Arming countdown, arming needs PIN |
| `alarm_settings` | `235a0302` | Entry delays |
| `motion` | `235a020b` | Guard motion switch |
| `intrusion` | `235a0212` | Motion, glass break and microphone switches; each Detect's placement, motion, Home and Away switches |
| `detects` | `1301` | Detect IDs |
| `nest_tags` | `0e0f` | Tags |
| `security_030c` | `235a030c` | Guard-wide Quiet Open switch |
| `location` | `235a2103` | Guard room; each Detect's room, name and placement |
| `chimes` | `235a0250` | Each Detect's chime |

A setting missing from this table would never be sent, silently. So a test fails if a key appears in the settings file that is neither in the table nor on a short list of keys the Guard does not need. An upstream bump that adds a setting then breaks the build instead of the alarm.

Each group also has an encoding number, raised when a patch changes how its trait is written. That forces a resend after an app update.

### 4.3 Sending

- **First time**, or when there is no delivery record for this Guard: the full staged push used today, in the same order.
- **After that:** `passcodes` first if it changed, then one push per changed group, each with the core traits.
- Settings are read again before every push. Since the core traits are in all of them, any accepted push also delivers the current PINs.
- Option changes wait 3 seconds so that a burst becomes one push. PIN changes do not wait.
- Records are stored under the Guard's device ID and fabric ID. A replaced or reset Guard starts from nothing.

The outbox starts only when the Guard is enrolled, an owner exists and the fabric secret is saved. Before that, *Finish setup* is in charge. Its last step becomes "wait until everything is delivered".

**On the first start after the update** there is no record, so the app sends everything once by itself. This is the push *Finish setup* does today, which your Guard has accepted.

### 4.4 When it may send

| Situation | PIN and Tag changes | Other changes |
|---|---|---|
| Disarmed | Send | Send |
| Armed Home or Away | Send | Hold until disarmed |
| Exit countdown, entry delay, alarm | Hold | Hold |
| A command was sent in the last 10 seconds | Hold | Hold |
| A hardware job is running (from step B; none can run beside the outbox in step A) | Hold | Hold |
| Guard not connected | Hold | Hold |

The first full push for a Guard also waits until the alarm is off, even its PINs, because it is not one known change. PIN changes go out while armed for two reasons: a removed PIN should stop working at once, and a scheduled PIN often has to start working while the house is empty. Everything else waits, because on this Guard one unwanted trait made it drop its connection, and that is a poor thing to risk while the alarm is on.

The cost is that the Guard is busy for more than 5 seconds while it stores PINs. A disarm sent from Home Assistant in that window may be slow. The keypad's behaviour in that window is **[UNVERIFIED]**; section 11 tests it.

### 4.5 Results

| Guard's answer | Meaning | Next step |
|---|---|---|
| Accepted | Delivered | Save the fingerprint |
| Refused | The value is not acceptable | Stop. Try again only when the value changes or the user asks |
| Reconnected instead of answering | Either a bad trait or an ordinary connection drop | Try twice more, then treat as refused |
| No answer, or connection lost | Unknown. It may have been applied | Try again after 30 s, 2 min, 10 min, then hourly, and after each reconnect |

Sending twice is harmless, because each push carries full values and not changes. Before each push, whatever it changes stops counting as delivered. Otherwise a lost answer followed by undoing the change would look finished, and a removed PIN could stay on the Guard. A refused group does not block the others, except that nothing goes out if `passcodes` is refused.

### 4.6 What users see

Per group: `delivered`, `pending` with a reason (`guard_offline`, `armed`, `busy`, `retrying`), `sending`, or `refused`. "Delivered" means the Guard acknowledged it. We cannot read the values back today (spike I9).

Users get their own status, from a fingerprint per user inside `passcodes`: *active*, *not yet active*, or *removed but may still work*. A removed user stays in the list with that last status until the Guard confirms.

If a PIN change is refused, or stays undelivered for 15 minutes, Home Assistant raises a Repair issue. It says that a PIN may still work, without naming the person.

The page and the API also offer **Send everything again**, which clears the record.

### 4.7 Secrets

A PIN has at most 8 digits, so anyone holding a fingerprint can find the PIN by trying them all. Fingerprints are therefore keyed with a random key, kept in the same private folder as the settings file, and never leave the controller. Nothing derived from a PIN is ever returned, including revisions (5.3).

### 4.8 Detects

This part needs a gateway patch. The Guard's settings file must keep its short life, because its presence triggers a push. So Detects get a file of their own:

- `sac/detect-settings.json` is always present once a Detect is paired. It holds the Detects, the Guard-wide switches they depend on, and the app keys they are sent. No users, no PINs.
- The gateway uses it for the Detect allow-list and for sending settings to Detects, and never for the Guard. A Guard push no longer sends to Detects as a side effect.
- The gateway writes the version each Detect acknowledged into its state file. That gives each Detect its own status.

On connecting, upstream sends a Detect its settings *before* confirming the subscription. The same order broke the connection with our Guard, and patch 0004 had to remove it there. I keep upstream's order for Detects until I3 shows whether ours accept it. The fallback, sending after the subscription is confirmed, already exists in the gateway.

If the settings before the subscription get no answer or a refusal, the gateway sends them once more after it, with the app keys if those were missing. Upstream does not.

Each Detect has its own state: `delivered`, `refused` or `pending`, with the reason `detect_offline` until it connects. The Guard's own state does not depend on it.

Upstream's parser ends a list at a `]` and an entry at a `}`, even inside a name. The app therefore sends the gateway only what it reads, and replaces brackets in room names.

No Detect has ever been paired on the real system. The step was built before I3 at the user's request, so I3 is now the test of it: it must show whether our Detects accept the order on connecting.

## 5. Management API

### 5.1 One command table

The controller gets a table of named commands. Each entry has a name, a parameter check and a function. Both front ends call the same entries:

- `POST /controller/v2/commands/<name>` runs one.
- `GET /controller/v2/events` streams state (5.4).

The caller must be the ingress proxy or hold the API token. Today the token can only read the controller's state, so this widens it. It can already arm, disarm and create users through the Guard API, it is given only to Home Assistant, and neither port is published on the LAN.

Version 1 routes stay where other things use them: `state` for older integrations, `lock-links` and the log download for the page. The version 1 routes for provisioning, enrolment and setup are removed when the page moves over, since the page ships inside the app.

### 5.2 Commands in this phase

| Command | Does |
|---|---|
| `setup/get` | Setup state, checklist, running or last job |
| `setup/provision`, `setup/enrol`, `setup/finish` | Today's three steps. The last two start jobs |
| `options/get`, `options/set` | Guard options, with allowed values and dependencies |
| `settings/get`, `settings/retry`, `settings/resend` | Delivery status; try what was refused again; send everything again |
| `jobs/get` | One job by ID |

`options` is the one Configuration area included now. It exercises the whole path: permission, check, conflict, write, delivery, status. The rest adds commands and not machinery.

`options/get` returns limits with the values, for example the allowed countdowns (0, 10, 15, 30, 45, 60, 120, 180 and 300 seconds). Upstream silently rounds a value that is not allowed to the nearest one. We reject it, so that a client never shows something other than what was saved.

An answer is `{"result": …}` or `{"error": {"code", "message", "field", "job"}}`; the last two only where they apply. An unknown parameter is refused and not ignored, because the caller would think it was used.

| Code | Means |
|---|---|
| `invalid` | A parameter is wrong; `field` names it |
| `not_ready` | An earlier step is missing |
| `already_done` | Provisioned or enrolled already |
| `conflict` | Changed by someone else in the meantime |
| `busy` | A different job is running; `job` names it |
| `not_found`, `unknown_command` | No such job; no such command |
| `failed` | The app or its Guard API had an error |

### 5.3 Two clients editing

Every editable object carries a `revision`. A write sends it back and gets `conflict` if the object has changed since.

The revision belongs to the object and not to the whole file. Upstream's file version also rises when a schedule opens or a service PIN changes, which would cause conflicts nobody made. The controller compares and writes under one lock. Someone calling the Guard API directly bypasses that check. Only our integration does, and only for its own user.

### 5.4 Events

The page polls `setup/get` and does not use the stream, because I have not verified that Home Assistant's ingress proxy passes it on unbuffered. The stream sends one complete state document at connect and after each change, with a keepalive every 15 seconds. There are no partial updates, so a missed event cannot leave a client wrong. The document is small: setup, delivery status and the current job. A thread per stream compares the document twice a second, and at most 8 streams run at once. The integration's existing event-stream parser reads it, and the 30-second poll remains only for older app versions.

## 6. Jobs

One model for everything that takes longer than a request:

```json
{"id": "j-7f3a", "kind": "finish_setup", "state": "running",
 "steps": [{"name": "settings", "state": "done"}, {"name": "send", "state": "running"}],
 "error": null, "started_at": "…", "finished_at": null}
```

States: `running`, `succeeded`, `partial`, `failed`. Errors have a stable code and a readable message.

- **One hardware job at a time**, enforced by one lock that the outbox also takes. A job has priority: the outbox finishes the push it is on and then waits.
- **Starting a kind that is already running** returns that job with `attached: true`. The new parameters are ignored, and the client must say so, because someone may have typed a different PIN.
- **Starting another kind** returns `busy` and names the running job.
- The last job of each kind is saved. A job cut off by a restart is reported as `failed` with code `interrupted`.
- Parameters are never saved, and PINs and Entry Keys are removed from messages, as today.

Enrolment and *Finish setup* move onto this model. There is no cancel yet, because neither can be stopped safely halfway.

## 7. The integration

### 7.1 Commands

All under `secure_alarm_companion/`.

| Command | Who |
|---|---|
| `info`, `subscribe` | Any user who may read the alarm panel |
| `arm`, `disarm`, `panic` | Any user who may control the alarm panel |
| `setup/*`, `options/*`, `settings/*`, `jobs/*` | Admin |

Permissions use Home Assistant's own rules for the alarm panel entity. Before a Guard exists there is no such entity, so `info` and `subscribe` are then admin only.

A command is sent as `{"id", "type", "params": {…}}`. Parameters have an object of their own because Home Assistant repeats anything its schema check refuses, in the answer and in its log, and a misplaced PIN would end up there. The integration therefore checks them itself and never repeats them.

The integration keeps an explicit list of command names and checks the name, the permission and the size. The controller checks the content. A new *field* therefore needs only an app update. A new *command* needs both, which is intended: it is the point where someone decides who may call it.

Commands are registered once and look up the current config entry on each call, so they survive a reload.

### 7.2 Subscribe

The first message is a full snapshot. Each later one replaces whole sections.

| Section | Content | Who |
|---|---|---|
| `guard` | Mode, countdowns, alarm, battery, power, Detect states, connected, time of last report | All |
| `app` | Reachable, setup state | All |
| `setup`, `settings`, `job` | From the controller | Admin |

- `guard` is defined by our contract and built from the status the integration already holds. Upstream's raw status is not passed on, because it changes with upstream.
- Countdowns are end times, and each message carries the server's time, so a phone with a wrong clock still counts down correctly.
- Admin rights are checked at each send, so a user who loses them stops receiving those sections.
- A section becomes `null` when the user loses the right to see it.
- If the HA app stops, `app.reachable` becomes false and the last `guard` section is marked as old. The subscription stays open.

### 7.3 Arm and disarm

The answer is one of three:

- `confirmed`: the Guard reports the new state.
- `not_confirmed`: no answer in time. The command **may still take effect**, which has happened on your Guard.
- An error: refused, wrong PIN, locked out, outside schedule, or Guard offline.

"In time" is 10 seconds after the Guard accepted the command. Waiting for the Guard's own report means that a command it accepted and then dropped is not shown as done.

Arming without a PIN uses the integration's own Guard user, as the alarm panel does, unless the Guard's option asks for a PIN.

In this phase `disarm` needs a PIN. Disarming as the signed-in person arrives with 1b, when people are linked to Home Assistant users. It does not fall back to the integration's own Guard user, because the record would then say "Home Assistant" and not who did it. The existing alarm panel entity keeps its current behaviour.

### 7.4 Errors

`not_configured`, `app_unreachable`, `app_too_old`, `not_ready`, `already_done`, `invalid`, `conflict`, `busy`, `not_found`, `failed`, `refused`, `guard_offline`, `pin_invalid`, `pin_locked_out`, `pin_disabled`, `outside_schedule`, plus Home Assistant's own `unauthorized` and `unknown_command`. Clients act on the code and never on the message text. `invalid` names the field.

### 7.5 Sign-in page

`GET /api/secure_alarm_companion/sign_in`, without login:

- **With a code or an error from Home Assistant:** redirects to `secure-alarm-companion://sign-in` with only `code`, `state` and `error`. The target is a constant, so it cannot be used to redirect anywhere else.
- **Without either:** returns a small JSON answer with the contract version. The app uses it as the check before sign-in.

Responses are not cached and send no referrer. The page never sees a token; the app exchanges the code itself.

This refines the plan. Home Assistant sets up a custom integration only once it has been *added*, so a missing page means "not installed, or installed and not added". The app's message must cover both. **[UNVERIFIED]** until I7.

## 8. Contract and versions

```
contract/companion/
  schema.yaml        commands, sections, errors
  commands.yaml      name, permission, since version
  examples/*.json    one or more per command, section and error
```

- The controller, the integration and later Swift each test themselves against the same examples.
- `commands.yaml` is compared with the integration's list and the controller's table. A command that exists in one and not the other fails the build, and so does a permission mismatch.
- A separate test searches every answer, event, example and log line for the PINs and keys used in the tests.

`info` returns the contract version, the oldest version still supported, a list of capabilities, component versions, setup state and what the caller may do. Capabilities name features (`options`, later `tags.nfc`), so clients ask "can you do this" and not "which version are you".

**Mixed versions.** The three parts update separately:

| Case | Result |
|---|---|
| New integration, old app | Entities work as today. Management answers `app_too_old` |
| Old integration, new app | Works as today. The outbox runs, since it needs no client |
| New app and integration, old phone | Served for one contract version back |

## 9. Testing

- **Simulator.** It runs upstream's real API but has no controller. It gains the real controller with fake child processes, and a Guard that can accept, refuse, stay silent, reconnect in the middle of a push, or be slow with PINs. It then becomes the backend for iOS development.
- **Outbox.** The important cases: a crash at every step, a change during a push, a schedule opening while armed, a removed user while offline, a refused group, a clock set back.
- **Integration.** Each command as admin, as a normal user and as a user without access to the panel. Reload during a subscription. Mixed versions.
- **Existing suites** run unchanged.

## 10. How later phases plug in

| Phase | Adds |
|---|---|
| 1b People and PINs | `people/*`. The outbox gets one target per lock, next to the Guard. Disarm as the linked user |
| 3 Provisioning | Hand-off commands, `setup/forget`. Delivery records are already per Guard |
| 4 Setup | `detects/*`, `tags/*`. Pairing is a job run as a child process like enrolment, replacing upstream's request that blocks for up to 85 seconds |
| 5 Configuration | `test/*`, and per-Detect sensitivity, which is one more field in the Detect file |

## 11. Order of work

Each step can be released by itself.

| Step | Contents | Useful alone because |
|---|---|---|
| A | Outbox for the Guard, status on the page, Repair issue data | Fixes clock changes and the integration's own PIN, and makes removed PINs and schedules work for 1b |
| B | Command table, jobs, events; the page moves onto them | Two browsers can no longer collide |
| C | Contract, integration commands, sign-in page, simulator | iOS work can start |
| D | Detect settings file and gateway patch | Needed before the first Detect is paired. Built before I3, which now tests it |

Step A comes first because people and PINs are unsafe without it, and it depends on nothing else. Today it affects the PIN the integration creates for itself: changing or removing that user in the options does not reach the Guard until *Finish setup*.

**Hardware checks for step A**, on the real Guard. There is no page for managing users yet, so checks 2 to 5 use a short script, run on the Home Assistant machine, that calls the Guard API:

1. Install, and watch the first automatic push finish.
2. Add a user, and use the PIN at the keypad within a minute, without *Finish setup*.
3. Remove the user. The PIN must stop working.
4. Arm Away, remove a second test user from Home Assistant, and check that the alarm stays armed, the PIN stops working and the keypad still disarms, including during the push.
5. Give a test user a schedule that ends in 5 minutes, and check that the PIN stops.
6. Pull the Guard's connection, change a PIN, reconnect, and check that it arrives.

If check 4 fails, PIN changes wait for disarm like everything else, and the page says so.

**Shared files.** Steps A and B change `main.py`, `server.py` and `page.html`, which lock link also uses. Its own modules are not touched. App version numbers are agreed with that stream at release.

## 12. Decisions

Agreed on 2026-12-26.

| # | Question | Decision |
|---|---|---|
| 1 | Send PIN changes while the alarm is armed? | **Yes**, subject to hardware check 4. Otherwise a removed PIN works until someone disarms, and scheduled PINs cannot start while you are away. If the check fails, PIN changes wait for disarm |
| 2 | Send everything once, automatically, after the update? | **Yes.** Without it the app does not know what the Guard holds, and removed or changed PINs could stay |
| 3 | Require a PIN for phone disarm until people are linked to Home Assistant users? | **Yes.** It affects only builds made before 1b |

## 13. Not verified

- **[UNVERIFIED]** The Guard accepts a push while armed, and the keypad responds during it (check 4).
- **[UNVERIFIED]** The Guard obeys the per-user *enabled* flag that schedules rely on (check 5).
- **[UNVERIFIED]** The Guard keeps settings through a full power loss. If not, "delivered" becomes wrong after an outage and the outbox must resend after the Guard restarts.
- **[UNVERIFIED]** Detects accept upstream's order of settings before subscription (I3).
- **[UNVERIFIED]** Detects do not need the directory service (I3).
- **[UNVERIFIED]** Home Assistant loads no routes for an integration that is installed but not added, and the redirect to the app's scheme works in Apple's sign-in sheet (I7).
- **[UNVERIFIED]** The websocket interfaces are unchanged in Home Assistant 2026.12. I read release 2026.2.3.

## Sources

- Schedules sent empty, user flag, directory check, Detect settings: `.upstream/server/owner-service/wyse_owner_service_v2.cpp`. Schedule timer and option rounding: `wyse_guard_api.py` in the same folder
- Push stages and verdicts: `app/secure_alarm_companion/controller/sac_controller/settings_push.py`, `finish_setup.py`; gateway changes in `patches/0004-safe-settings-push.patch`
- Websocket permissions and errors: `homeassistant/components/websocket_api/`, release 2026.2.3
- Guard behaviour (one trait causing a reconnect, slow PIN storage, late commands): this project's own hardware runs of 23 and 24 December 2026
