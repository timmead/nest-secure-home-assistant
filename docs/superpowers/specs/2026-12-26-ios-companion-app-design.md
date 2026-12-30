# iOS companion app: high-level plan

Date: 2026-12-26, revised the same day after the user's review. Status: **direction agreed**. Decisions are in section 13.

Covers roadmap plans 5 to 8. Builds on the [original design](2026-11-29-nest-secure-home-assistant-design.md) and replaces parts of its sections 5.5, 5.6, 6.7 and 7 (listed in section 12). Task-level plans follow once the spikes in section 10 have reported.

How to read the evidence: statements about code were checked against this repository at `224e46f`, upstream at the pinned `89077bf`, or OpenWeave at its pinned commit. **[UNVERIFIED]** marks anything that needs hardware, an iPhone or Apple documentation to settle. Section 14 collects them.

## 1. Summary

The app is a client of Home Assistant that also owns one job nothing else can do: talking to a factory-reset Guard over Bluetooth. Everything after that goes through Home Assistant.

| # | Decision | Recommendation | Rework if we get it wrong |
|---|---|---|---|
| D1 | What comes first | Sign in to Home Assistant, then ask it whether a Guard exists, then provision | High: decides app state, recovery and hand-off |
| D2 | Where BLE and crypto run | Natively on the phone, ported from upstream's iOS code. Drop the relay | High: two different architectures |
| D3 | Transport after BLE | HA websocket, integration as proxy. Never expose the API port on the LAN | High: decides auth, remote access, contract |
| D4 | Who owns the setup flow | One state machine in the HA app, with iOS and the ingress page as two front ends | High: parity otherwise means building it twice |
| D5 | Source of truth | HA app holds desired state, Guard holds reported state, phone holds neither | High |
| D6 | Applying settings | Automatic, incremental push with a visible pending or applied status | High: Configuration does not work without it |
| D7 | New-phone recovery | Sign in to Home Assistant. No Guard credential to exchange | Medium |
| D8 | People and PINs | One list of people in the HA app, each with one PIN, pushed to the Guard and chosen locks. Phone actions are attributed through it | High: it replaces the Guard's own user list as the master |
| D9 | Platform | iOS 27 minimum, SwiftUI, Swift 6, same repository | Low |

Three findings change the shape of the project:

1. **Upstream now has a native iOS app** (`.upstream/ios`, Apache-2.0) with a complete Swift implementation of the Guard's BLE provisioning, Tag reading and the operation screens. The original design ruled out native crypto because CryptoKit lacks secp224r1. Upstream uses Weave PASE config 1 instead, which is plain modular arithmetic. The Python script we used on the real Guard uses the same config.
2. **Most of the risk is in the HA app, not the iOS app.** Setup is only reachable from the ingress page, settings reach the Guard only when *Finish setup* is pressed, there is no way to replace a reset Guard, and Detect pairing has never been run on the real system.
3. **A serial number is not enough to pair a Detect or, with what we know today, to add a Tag.** Tags are added with the iPhone's NFC; section 3 has the evidence and 8.1 the alternatives left open.

## 2. Architecture

```
 iPhone                                     Home Assistant host
┌──────────────────────┐                  ┌──────────────────────────────────────────┐
│ Operation, Setup,    │  HA websocket    │ Integration                              │
│ Configuration UI     │◀────────────────▶│  auth, permissions, allow-list, events   │
│                      │  (LAN now,       │      │ bearer token, internal network    │
│ Camera (QR)          │   Nabu Casa      │      ▼                                   │
│ NFC (Tag)            │   later)         │ HA app                                   │
│                      │                  │  setup state machine, jobs, settings     │
│ Guard BLE client     │                  │  outbox, enrolment, pairing, gateway     │
└─────────┬────────────┘                  └──────┬──────────────────▲────────────────┘
          │ BLE, first-time setup only           │ Weave over LAN   │ ingress page
          ▼                                      ▼                  │ (same API)
       ┌─────────────────────  Guard  ─────────────────────┐     browser
       └────────── Thread ──▶ Detects        Tags ◀── NFC ─┘
```

Rules that follow:

- The phone never opens an IP connection to the Guard. It uses BLE before the Guard is on Wi-Fi and Home Assistant afterwards.
- The phone never talks to the HA app's ports directly. Port 8420 stays off the LAN.
- The integration contains no setup logic. It authenticates, authorises, validates and forwards.
- Anything both front ends need lives in the HA app.

## 3. Where the brief needs to change

**Provisioning cannot come first.** The brief has the app go straight to Provisioning when no Guard is known, using state held in the app. A fresh install has no state, so it cannot tell a new household from a new phone, and it would offer to provision a Guard that is already running. Home Assistant can answer that. Provisioning also has to hand its result to the HA app, so the connection must work before we change anything on the Guard. Local state becomes a cache, plus a marker for an interrupted hand-off.

**A serial number is not enough to pair a Detect.** The pairing API takes the 6-character Entry Key, because that key is the password in the Weave handshake with the Detect. Nothing in the code maps a serial number to it. The HA app should ask for the Entry Key. OpenWeave's device-label format has separate fields for serial number (`S`), device ID (`E`) and pairing code (`C`), so the QR code probably carries the Entry Key and one scan is enough. **[UNVERIFIED]** until we scan a real label.

**Tags are added with the iPhone's NFC, and other ways stay open.** NFC is the only method known to work today: upstream's phone apps and USB reader tool all read the Tag this way. The brief's idea of using the label, or tapping the Tag on the Guard, may also work but is deferred.

- The Guard needs a Tag's ID **and** its P-256 public key. Upstream sends both in the settings trait `0x00000e0f`, and its API rejects a Tag without a valid key.
- The Tag ID is a 64-bit Weave device ID starting `18b430`. The serial number is a separate text field, and nothing in the code converts one to the other. OpenWeave's label format has a field for each (`E` and `S`), so a Tag's QR code may contain the ID. **[UNVERIFIED]**
- Third-party guides show the original Nest app scanning the Tag's QR code, naming it, then holding it to the Guard. One forum user reports entering a 6-digit key instead of scanning. So a code on the label was enough for *Nest's servers*. The likely explanation is that they looked up the public key, which we cannot do. **[UNVERIFIED]**
- A Tag gives its public key to any reader that asks; upstream's Android, iOS and USB readers all get it without a password. The Guard's reader could therefore do the same. Whether its firmware can report the key of an unknown Tag is **[UNVERIFIED]**.

**Read from a real Tag on 2026-12-28 (T1):** its QR code is OpenWeave's list of fields: vendor, product, revision, date, serial number and device ID (`1V:…$P:…$R:…$D:…$S:…$E:…$`). There is no public key and no pairing code. The printed text is the serial number alone. So the label can name a Tag, but it cannot replace NFC unless the Guard accepts an ID without a key (T3).

Adding a Tag is one command, `tags/add`, with what the Tag answered over NFC. It is not a job: nothing has to be paired, so there is nothing to wait for. A new method gets a command and a capability of its own, without a breaking change.

**The Guard cannot be the main source of truth today.** The gateway sees live state from the Guard (arm state, alarms, sensors, the facts it reports about its Detects), but it does not subscribe to the settings traits. It only writes them. Section 6 has the working model; spike I9 tests how much can be read back.

**"Reduced Motion Sensitivity" is Guard-wide in upstream.** The setting (`pet_rejection_enabled`) is one switch, but the gateway already sends the resulting trait to each Detect separately. Making it per Detect is a small gateway patch plus one API field.

**"Quiet Open" has two switches.** The per-Detect setting only works if the Guard-wide `bypass_feature_enabled` is also on (it is by default), and it is always off for `wall`. The UI must show the dependency.

**"No Rush"** is not a term upstream uses. It is the arming countdown (confirmed), `exit_allowance_sec` (0 to 300 seconds). Upstream has separate Home and Away entry delays as well.

## 4. Provisioning

### 4.1 Which flow the app opens

After sign-in the app asks the HA app for its setup state. That alone picks the flow in most cases. BLE adds what the Guard itself says.

| HA app says | Guard over BLE says | App does |
|---|---|---|
| No Guard | Unprovisioned | Provision |
| No Guard | Already provisioned | Reject. Offer *adopt* if I4 succeeds, otherwise reset instructions |
| Guard known, setup incomplete | Not checked | Resume at the reported step |
| Guard ready | Not checked | Operation |
| Guard known but offline | Unprovisioned, same device ID | The Guard was reset: offer *replace Guard* |
| Unreachable | Not checked | Connection error. Never Provisioning |

### 4.2 Is the Guard provisionable?

Two checks, because the first is a hint and the second is proof:

1. **Before connecting.** The Guard's BLE service data ends in a pairing-status byte (0 unpaired, 1 paired, per OpenWeave). Upstream's Swift code parses it as `statusFlags` and does nothing with it. Whether our firmware sets it, and whether a provisioned Guard advertises at all, is **[UNVERIFIED]** (I1).
2. **After the secure handshake.** The Guard reports its fabric ID. Zero means unprovisioned. Anything else is rejected before any write.

Upstream's app skips this rejection: if a fabric exists it carries on and changes the Wi-Fi. We must add it.

### 4.3 Flow

1. Preflight through Home Assistant: app and integration present, compatible, no Guard, host address known. The HA app opens a provisioning session.
2. Collect **everything** first: Guard Entry Key, Wi-Fi name and password. The Guard drops the link if a prompt waits for the user.
3. BLE: connect, handshake, check fabric, create fabric, add network, enable, test.
4. Send the node ID and fabric ID to the HA app. It generates its keys, starts its services, and returns the signed service configuration and a pairing token.
5. BLE: register the Guard with our service. The Guard then connects to the HA app by itself.
6. Create the owner and PIN, sync the fabric secret, push the first settings. The Guard is ready.

**Enrolment moves to BLE (step 5).** The [Guard address design](2026-12-24-guard-discovery-design.md) decided against a LAN scan and expected the phone to help. App 0.5.3 now learns the Guard's address from its own connection. Registering over BLE completes that: nobody types an address, nothing is scanned, and the Entry Key never leaves the phone.

Upstream's Python tool has this step (`--register-service`), but it has not been run on our Guard (I2). The keys can only be made once the fabric ID is known, so the Guard has to wait or the phone has to reconnect. The fallback is today's LAN enrolment, which is proven. It would need the scan that design rejected, limited to a Guard whose node ID the phone has already confirmed.

### 4.4 Changes to upstream's Swift BLE code

| Change | Why |
|---|---|
| Fall back to AddNetwork v1 | Our Guard rejects AddNetworkV2 |
| Reject a provisioned Guard | Section 4.2 |
| Check acknowledgement and fragment handling against our Python fixes | The real Guard was stricter than upstream expected |
| Split protocol from CoreBluetooth | So the exchange can be replayed in tests without a radio |
| Add service registration | Section 4.3, step 5 |
| Record a redacted trace | Field failures are otherwise impossible to diagnose |

**Done on 2026-12-29** in `ios/CompanionKit/Sources/GuardBLE`, and tried only with a simulated Guard. What was found on the way:

- OpenWeave ends the connection when a packet number is acknowledged twice, or a packet is not acknowledged within 15 seconds. Its own side acknowledges after 2.5 seconds. Ours does so after 0.15 seconds, as the Python tool does, and at once within a message.
- Upstream's texts for a failed Wi-Fi join do not fit OpenWeave's codes. Code 2 is "too many networks" and not "network not found", and 3 is "invalid configuration" and not "wrong password". A failed join is 9 or 10, and neither says whether the name or the password is wrong.
- A wrong Entry Key shows only in the last step. An earlier failure means something else.
- Upstream's arithmetic divides bit by bit, which is slow in a debug build. Ours uses Montgomery's method.

Upstream's code only joins WPA2-Personal networks with a password of 8 to 63 characters. Open, enterprise, WPA3-only and hidden networks are out of scope for the first version, and the app must say so before it starts.

### 4.5 Interrupted provisioning

The dangerous gap is after the Guard has a fabric and before the HA app knows about it. The phone therefore saves the node ID and fabric ID as soon as it reads them, and retries the hand-off on next launch. It also saves the node ID before it asks the Guard for a fabric. Otherwise a Guard whose answer is lost would look like somebody else's, and only a factory reset would help. The Entry Key is not saved; the user scans or types it again. If the phone is lost at that point, another phone can take over with the Entry Key, if *adopt* works (I4).

If joining Wi-Fi fails, the app removes the network and lets the user retry. The Guard then has a fabric but no Wi-Fi, which the check in 4.2 would reject. The retry must be allowed when the fabric ID matches the one this phone just saved.

## 5. Recovery

**New phone or reinstall.** Sign in to Home Assistant. The app reads the setup state and opens Operation. This is the credential exchange: Home Assistant's own login decides who may control the Guard, a lost phone is handled by revoking its session there, and no Guard secret ever lived on the phone.

**Lost HA app data.** This is the case that hurts, because the HA app holds the keys the Guard trusts. In order of preference:

1. Restore a Home Assistant backup. The app is already included in backups.
2. *Adopt* the existing Guard using its Entry Key: connect over the LAN, unregister the old service, enrol again. The pieces exist in upstream's tools, including unregistering with the Entry Key. The sequence is **[UNVERIFIED]** (I4).
3. Factory reset and provision again. Detects would probably need resetting too, because they belong to the old fabric.

**Home Assistant host changes address.** The address is inside the signed configuration held by the Guard, and the same configuration is given to every Detect at pairing. A new address therefore strands all of them. OpenWeave has an UpdateService message that might fix this in place; upstream does not use it (I4 covers it for the Guard). The HA app should detect the change and say so.

**Replacing or resetting a Guard.** The HA app refuses to provision twice and has no way back. It needs a *forget Guard* operation: admin only, blocked while armed, archives the old identity, keeps users and settings so they can be pushed to the new Guard.

## 6. State and configuration

### 6.1 Who owns what

| Data | Owner | Phone holds |
|---|---|---|
| Arm state, alarms, sensor state, battery | Guard, live | Display copy, marked stale when disconnected |
| Paired Detects | Guard's reported list, reconciled with the HA app's records | Display copy |
| Detect name, room, placement, chime, Quiet Open, sensitivity | HA app, pushed to the device | Nothing |
| People and PINs | HA app, pushed to the Guard and chosen locks | Nothing |
| Tags, delays | HA app, pushed to the Guard | Nothing |
| Setup progress | HA app | Cache |
| Interrupted hand-off | Phone, until acknowledged | Node ID, fabric ID |
| Home Assistant URL and tokens | Phone Keychain | Yes |

When the Guard and the HA app disagree about Detects, show the difference and let the user resolve it. Upstream shows only the saved list once one exists, so a Detect known to the Guard but missing from settings disappears silently.

### 6.2 Settings must apply themselves

This is the largest missing piece in the HA app. Settings are saved immediately, but they reach the Guard only through a push of up to 13 stages, each allowed up to 150 seconds, started by *Finish setup*. Until then a removed user's PIN still works at the keypad, and PIN schedules would not be enforced, because the Guard is only told whether a user is enabled at the time of the push.

There is a second problem. The gateway reads Detect settings from a file that exists only while a push is running. A Detect that connects at any other time gets no settings. Whether Detects remember their previous ones is **[UNVERIFIED]** (I3).

What to build:

- An **outbox**: each change marks the affected traits as dirty, changes are merged, and only the core traits plus the dirty ones are sent.
- A status per setting: *pending*, *applied*, *refused*. "Applied" means the device acknowledged it.
- That status is for the system, not a list for the user. See "Showing delivery" below.
- Automatic retry after the Guard reconnects or the app restarts.
- Separate delivery to each Detect, with its own status, since they sleep and connect on their own schedule.
- Removing a user or PIN goes first, and the UI says it is not finished until the Guard confirms.

**Showing delivery** (user's direction, 2026-12-26). Neither front end lists the settings groups and their delivery states. A saved change simply looks saved. Something appears only when it needs attention, next to the item it concerns:

| Situation | What the user sees |
|---|---|
| Delivered, or sent within the normal time | Nothing |
| A removed or changed PIN that may still work | Always shown on that person, from the first moment |
| A new PIN that does not work yet | Shown on that person |
| Waiting: Guard offline, or alarm on | One line on the screen where the change was made |
| Refused, or late | A warning on the item, with *Try again* |

The full list stays available in diagnostics. The HA app's page shows it today as a development aid, and loses it when that page is redesigned as a wizard.

### 6.3 People and PINs

> **Superseded in part by the [People and PINs design](2026-12-26-people-and-pins-design.md)** (2026-12-26). Home Assistant's users are the source of truth, and our app stores only a PIN and settings against them. An administrator decides who may disarm.

The goal is one person, one PIN, everywhere. This is the "next project" named by the [lock link design](2026-12-23-lock-link-design.md). It is bigger than the iOS app, so it gets its own design, but the app's API must be shaped for it from the start.

**The record.** A person has a name, one PIN of 4 to 8 digits, an optional link to a Home Assistant user, a schedule, Tags, and the places the PIN goes: the Guard and any chosen locks. The link is optional because a cleaner or a child may need a PIN without a Home Assistant login. The HA app stores it. The Guard's user list becomes a copy.

**The base for locks: [Lock Code Manager](https://github.com/raman325/lock_code_manager).** Neither the repository nor our notes name the project found in the lock-link research, so I compared the two main candidates.

| | Lock Code Manager | Keymaster |
|---|---|---|
| Organised by | User; slots are hidden | Slot |
| Managed from outside | Actions to add, delete, enable and disable users and set PINs | Actions to set and clear PINs |
| Codes already on the lock | Never overwrites them | Not checked |
| Duplicate PINs | Refused before writing | No check found |
| Who used a code | Event with the user's name | Event with slot and name |

Both are MIT licensed and active. Neither links a PIN to a Home Assistant user, so that part is ours. Lock Code Manager 10 requires Home Assistant 2026.12.

**How it fits.** Our app owns the people and calls Lock Code Manager's actions; it handles the locks. It cannot treat the Guard as a lock, because its list of lock types is fixed in its own code. So we use it beside our Guard push and do not fork it. It stays optional: without it, PINs go to the Guard only. Its "code used" event would also give lock link the person's name.

**Consequences**

- The outbox tracks the Guard and each lock separately. "PIN removed" is shown only when every target confirms.
- Changes flow one way. An edit made in Lock Code Manager is reported as a difference and not copied back.
- Our app must reject duplicate PINs, since the Guard API does not.
- Lock Code Manager keeps each PIN in a Home Assistant entity, which its own code says non-admin users can read. A PIN pushed to a lock this way is therefore visible to other users of the house's Home Assistant. That needs an explicit decision in the people design.
- PINs already on a lock without an owner stay untouched until the user assigns them.

### 6.4 Two clients at once

Every settings document carries a revision. A write names the revision it started from and gets a conflict error if it is out of date. Long operations are jobs with an ID; a second client that starts the same job is attached to the running one. Only one hardware job runs at a time, because upstream has a single command slot and one Guard session.

## 7. The contract between iOS and Home Assistant

### 7.1 Connection and sign-in

- Find Home Assistant by Bonjour (`_home-assistant._tcp`), or type the URL.
- Sign in with Home Assistant's OAuth flow in a system browser sheet. Tokens go in the Keychain.
- **Home Assistant itself hosts the sign-in return page.** Home Assistant accepts any return address on the same host as the app's client ID, without fetching anything. So the client ID is the Home Assistant URL, and our integration serves a small page there that passes the result to the app. No GitHub Pages, and no internet needed.
- The app checks that page before opening the sign-in sheet. If it is missing, the integration is not installed, or installed but not added, and the app says so.
- The client ID is a label saved with the tokens. It must stay as it was at sign-in, even if the app later uses another URL, or refreshing the session fails.
- The app uses PKCE, as the original design wanted. This plan first said that Home Assistant has none; that was true of the older release read for it. Release 2026.10.4 and its sign-in page support it, and the integration needs 2026.10. The app also checks `state`.
- With an HTTPS address, the app uses the system sign-in sheet, which returns the result only to the app that opened it, and where the app cannot see what is typed. With HTTP it shows the page in a web view of its own that keeps nothing: iOS 27 warns that the sheet will stop opening HTTP pages, and most Home Assistants have no HTTPS at home.
- `info` says Home Assistant's own ID, the one it announces on the network. Comparing addresses would not do: a typed `homeassistant.local` is announced as an IP address.
- Store internal and external URLs from the start, even though only the LAN is in scope. Adding Nabu Casa then means choosing a URL, not changing the protocol. Provisioning is the exception: the phone has to be next to the Guard anyway.

### 7.2 Websocket commands

The integration has none today. Proposed set, under `secure_alarm_companion/`:

| Command | Who | Purpose |
|---|---|---|
| `info` | Any user | Versions, capabilities, setup state |
| `activity` | Any user | What has happened to the alarm lately: arming, disarming and alarms, with who and how. Doors and motion are left out |
| `subscribe` | Any user | Snapshot, then changes: status, jobs, settings status, and what the user may do |
| `arm`, `disarm`, `panic` | Any user allowed to control the panel | Operation |
| `setup/*` | Admin | Provisioning session, enrol, forget Guard |
| `detects/*`, `tags/*`, `people/*`, `options/*` | Admin | Setup and Configuration |
| `test/*` | Admin | Placement, open/close and motion tests |
| `jobs/*` | Admin | Status and cancel |

Named commands, not a generic "forward this path" tunnel. A tunnel would expose upstream's unstable API to an app that updates on a different schedule.

### 7.3 Versioning

Three parts update separately: the HA app, the integration and the iOS app. `info` returns a contract version and a list of capabilities. Additions are free. A breaking change raises the version, and the HA side supports the previous version for one release. If something is too old, the app names the part that needs updating.

One schema and one set of recorded examples in `contract/` are tested by the HA app, the integration and Swift. The existing simulator becomes the backend for iOS development, so most of the app can be built without hardware.

### 7.4 Changes to the HA app's own API

The controller accepts management calls only from the ingress page. They move to shared handlers that also accept the integration's token. Permission checks for phone users happen in the integration, because the HA app cannot see which Home Assistant user is calling.

Detect pairing blocks a request for up to 85 seconds. It becomes a job with progress: *waiting for Detect*, *found*, *joining*, *registering*, *done*. Test modes get an automatic timeout, so a phone that disappears does not leave a Detect in test mode.

## 8. The four areas in the app

### 8.1 Setup

| Task | iOS | HA app |
|---|---|---|
| Provision Guard over BLE | Yes | No, by design |
| Enrol a Guard already on Wi-Fi, set owner, forget Guard | Yes | Yes |
| Pair a Detect | Scan QR or type Entry Key | Type Entry Key |
| Choose door, window or wall; room; name | Yes | Yes |
| Remove a Detect | Yes | Yes |
| Add a Tag | NFC | Not at first; see below |
| Assign, rename, remove a Tag | Yes | Yes |
| People and PINs | Yes | Yes |

**Other ways to add a Tag (deferred).** None of these block the first version. They are recorded so the work can resume, cheapest first:

| Test | How | If it works |
|---|---|---|
| T1. Read the label | Scan a Tag's QR code with any scanner. Look for a device ID (`E:`) or something long enough to be a key | A key in the code would make scanning enough, on both front ends |
| T2. Tap an unknown Tag | With the alarm off, hold a new Tag to the Guard. Arm and disarm once, so the Guard uploads its logs, then download them from the app page | If the logs show the Tag's ID or key, *tap it on the Guard* could work on both front ends |
| T3. Send a Tag without a key | Push the ID alone, then tap the Tag | If the Guard accepts it and reads the key itself, the ID is enough |

T2 would be the best outcome: no phone hardware, and the same steps on both front ends. The gateway does not subscribe to any Tag trait today, so the Guard's own logs are where to look. T3 needs a test build and an ID from T1 or T2, because upstream's API and gateway both drop a Tag without a key.

Until one of them works, the HA app lists, renames, reassigns and removes Tags but cannot add them. This is the one gap in Setup parity.

**Other rules**

- A Tag must belong to a person, so people are part of Setup even though the brief does not mention them.
- Pairing and removal are blocked while the Guard is armed. Upstream already refuses removal.
- Pairing ends with choosing the placement and running the open/close test, because placement decides how the Detect behaves.
- The HA app's page becomes a staged wizard that hides finished steps, using the same setup API.

### 8.2 Configuration

| Setting | Scope | State today |
|---|---|---|
| Arming countdown ("No Rush") | Guard | In the API |
| Entry delay, Home and Away | Guard | In the API |
| Chime on open: sound and mode | Detect | In the API |
| Quiet Open | Detect, plus Guard switch | In the API |
| Reduced motion sensitivity | Detect | Guard-wide; needs a patch |
| Placement, room, name, pathlight, motion | Detect | In the API |
| Magnet and motion tests | Detect | In the API |

All of them depend on 6.2. Limits and choices come from the HA app, so the two front ends cannot disagree about what is valid.

### 8.3 Operation

- Home screen: mode dial for Off, Home and Away; countdowns; open sensors; alarm state; panic; recent activity.
- Works with the integration alone, without Alarmo: see [People and PINs, 4.1](2026-12-26-people-and-pins-design.md#41-alarmo-as-a-requirement).
- An accepted command is not a state change. The dial shows *in progress* until the Guard reports the new state. The real Guard has completed an arm request after we reported a timeout, so a timeout must read as "not confirmed" and never as "failed".
- When the connection drops, the last state is shown as old, with its time. Arm state is never guessed.

**Who disarmed (D8, agreed).** Upstream requires a PIN to disarm and records the action under its owner. Our app instead uses the person linked to the signed-in Home Assistant user (6.3). No PIN is typed or stored on the phone, and access is revoked in one place.

This needs an API patch. The command sent to the Guard carries a user ID and not a PIN, so it looks small. The integration takes the user from the authenticated websocket, never from the phone's message. A person whose PIN is disabled or outside its schedule cannot disarm this way either. Users without a link type a PIN. Face ID can be offered as a confirmation, but Home Assistant's login is the actual control.

### 8.4 Alerts

An alarm app that cannot wake the phone will surprise people. The brief does not mention alerts, so I assume the original decision stands: the official Home Assistant app delivers them. Our app says this during setup and offers a test alert. Our own alerts would need a push server and a special permission from Apple.

## 9. iOS app structure

- **iOS 27 minimum, Xcode 27, SwiftUI, Swift 6 strict concurrency.** You asked for the latest version, and a new app has no older users to support. Apple also requires the iOS 27 SDK for uploads from April 2027.
- **Same repository, under `ios/`**, with the project file generated by XcodeGen as upstream does. Contract changes then land in one commit across all three parts.
- **Local Swift package**, `ios/CompanionKit`, with separate modules: `HAClient`, `CompanionAPI`, `AlarmCore`, and later `GuardBLE` (ported), `TagReader` and `LabelScanner`. The stores are in the package too (`AlarmCore`), so that they are tested without a simulator, also on Linux. The app target holds only screens and what needs an iPhone.
- Bluetooth, NFC, camera and network sit behind protocols, each with a fake, so previews and tests run without hardware.
- One store per area, fed by the subscription. No local database.
- **Copy and adapt upstream's Swift; do not track it as a dependency.** It assumes a direct connection with its own token. Keep the Apache licence text and attribution, and send our BLE fixes back.
- **Original artwork and wording.** Upstream's app uses the Nest name and product photos. We can follow the interaction design, but not the assets.
- Accessibility, Dark Mode and localisable strings from the first screen. English only at launch.
- Never log Entry Keys, PINs, Wi-Fi passwords, tokens or the fabric secret.
- CI needs a macOS runner to build and test. NFC and BLE need a physical iPhone.

## 10. Spikes

Numbered I1 to I9 so they are not confused with S1 to S7 in the original design. Each one can change a decision above, so they come before the task-level plans. I1 to I4 touch the live Guard. I1, I2 and I4 involve a factory reset, so run them together and agree a time with the lock-link work.

| # | Question | Decides | Needs |
|---|---|---|---|
| I1 | What does the Guard advertise before and after provisioning? Does the pairing byte change? | 4.2 | Guard, existing Python script |
| I2 | Does the ported Swift code provision our firmware, and does registration over BLE work? | D2 and 4.3. If the first fails, the relay returns; if the second fails, LAN enrolment stays | iPhone, Mac, reset Guard |
| I3 | Does Detect pairing work end to end, and does a Detect keep its settings between connections? | 6.2, 7.4 | Detect, Guard |
| I4 | Can we adopt an enrolled Guard with its Entry Key? Can the service address be updated in place? | Section 5 | Guard |
| I5 | Does iOS accept the Tag's NFC identifier, which starts with `FF`? | Whether the iPhone can add Tags at all | iPhone, Tag, paid developer account |
| I6 | What is in the QR codes on the Guard, Detect and Tag? | 3, 8.1 | Any QR scanner |
| I7 | Does sign-in work with the return page served by our integration? | 7.1 | HA, iPhone |
| I8 | Does the Guard accept a push of only the changed traits? | Speed only: the outbox sends the core traits plus one changed group, which is known to work | Guard |
| I9 | Which settings can be read back from the Guard and Detects? | 6.1 | Guard, Detect |

I6 takes minutes and needs no code. If a label contains an Entry Key, share the format and not the key.

**I5 passed on 2026-12-28:** an iPhone read a real Tag. The ID and the serial number are those on the label, and the signature is right. That took 2.25 seconds. Whether the Guard then accepts the Tag is still to be tried.

I5 mattered most for Tags, because NFC is the chosen method. The Tag itself takes the place of a label or a key, so T2 and T3 in 8.1 are now only for adding a Tag without an iPhone.

## 11. Phases

| Phase | Delivers | Depends on |
|---|---|---|
| 0. Spikes | Section 10 answered, this document updated | Hardware access |
| 1. HA foundations ([design](2026-12-26-ha-foundations-design.md)) | Websocket commands, contract and versioning, shared management API, jobs, settings outbox | I3 for Detect settings only |
| 1b. People and PINs | Its own design: people list, Guard and lock targets, Lock Code Manager | Phase 1 outbox; agreed with the lock-link stream |
| 2. iOS shell and Operation | Sign-in, home screen, arm and disarm, activity, demo backend | Phase 1 contract, and the person link from 1b |
| 3. Provisioning | BLE flow, registration, hand-off, forget Guard, adopt | I1, I2, I4; phase 1 |
| 4. Setup | Detects, Tags, users on iOS, and the HA app wizard | I3, I5, I6; phase 1 |
| 5. Configuration | All settings and test modes on both front ends | Outbox, phase 4 |
| 6. Release | Recovery tests, accessibility, documentation, TestFlight | All |

**Phase 2 so far** (2026-12-26, see [ios/README.md](../../../ios/README.md)): sign-in, the alarm screen with arm, disarm and panic, the demo, finding Home Assistant again after its address has changed, and recent activity. Still missing: spike I7 on a real iPhone, and a look at which arming events the real Guard reports, because the simulator's are made up.

**Phase 3 so far** (2026-12-29): the Bluetooth part, without screens and without the hand-off to the HA app. A test screen in debug builds only reads from a Guard. If a Guard that is set up still advertises, it answers I1 and most of I2 without a reset.

**Phases 4 and 5 so far** (2026-12-27): the phone has people, PINs, the right to disarm and the Guard's options, as the HA app does. They came before phase 3 because that needs the spikes on a reset Guard. Since 2026-12-28 both front ends also add, set up and remove Detects. That was built before spike I3, because nothing else could start a pairing with a real Detect. The label's code is not known either (I6), so the phone takes a key from it only if it is the key alone or OpenWeave's own format, and otherwise from the print when it is tapped. Still missing: spikes I3 and I6, and the test modes with the open and close test that ends a pairing. Tags came once I5 had passed: the phone adds them, and both front ends rename, hand over, turn off and remove them. Upstream leaves a Tag on outside the times of its person's PIN; the HA app turns it off then.

Operation comes before Provisioning because it exercises sign-in, the proxy, the contract and versioning against a Guard that already works. Those are the parts everything else sits on. Phases 2 and 3 can overlap after phase 1.

Phase 1 is useful without the phone: it fixes removed PINs that keep working, and gives the HA page the API its wizard needs.

**Done means:** from a factory-reset Guard, one person with an iPhone and Home Assistant gets to a working system with a Detect and a Tag, without typing an IP address or using a computer. A second iPhone then signs in and sees everything.

## 12. Effect on the original design

| Original | Now |
|---|---|
| 5.5 Wizard includes BLE | BLE steps are on iOS only |
| 5.6 BLE relay through the HA app | Dropped, kept as the fallback if I2 fails |
| 6.7 `ble_relay` and generic `request` commands | Replaced by named commands (7.2) |
| 7.1 iOS 18 minimum | iOS 27 |
| 7.1 OAuth with PKCE | The same, with the return page served by the integration |
| 6.3 and 6.4 Guard users linked to HA people | One people list in the HA app is the master |
| 7.1 `BLERelay` module | Replaced by `GuardBLE` |
| Roadmap plan 5, provisioning engine before iOS | Split between phases 1 and 3 |

The earlier direction was for the iOS app to own Detect pairing, with the HA app mainly acting as a bridge. The brief now asks for parity in Setup, and this plan follows the brief.

## 13. Decisions

| # | Question | Answer (2026-12-26) |
|---|---|---|
| 1 | Sign in to Home Assistant before provisioning? | Yes. The app is tightly coupled to Home Assistant and relies on it for authentication |
| 2 | Add Tags on iPhone only? | Yes for now, with NFC. Label and tap-on-Guard methods are deferred, and the contract leaves room for them (8.1) |
| 3 | Disarm through a link between HA users and Guard users? | Yes, as part of one list of people and PINs for the Guard and door locks (6.3) |
| 4 | Distribution | TestFlight now, App Store eventually. Name, artwork and demo mode are built to App Store rules from the start |
| 5 | Where the sign-in page lives | In Home Assistant, served by our integration (7.1) |
| 6 | "No Rush" | The arming countdown |

Still to decide, in the people design: whether PINs may be readable through Lock Code Manager's entities.

## 14. Assumptions

**Agreed or taken from the brief**

- Phone, Guard and Home Assistant are on the same LAN. The Guard can reach the HA host, and the HA host can reach the Guard's subnet. Separate IoT networks are not supported at first.
- One Home Assistant, one Guard. IDs are carried in the contract so that more could be added later.
- The HA app and integration are installed before the phone app is used. The phone app detects that they are missing and explains, but cannot install them.
- iPhone only. No iPad layout, Watch, widgets or Siri in the first version.
- A paid Apple Developer account is available.
- The Guard goes on alarming by itself if Home Assistant is down.

**Not verified**

- **[UNVERIFIED]** Our firmware sets the BLE pairing byte, and a provisioned Guard advertises (I1).
- **[UNVERIFIED]** Upstream's Swift BLE code works with our firmware once patched (I2).
- **[UNVERIFIED]** Detect pairing works on the real system (I3).
- **[UNVERIFIED]** Detects keep settings between connections (I3).
- **[UNVERIFIED]** A Guard can be adopted with its Entry Key, or its service address updated in place (I4).
- **[UNVERIFIED]** Detects need a reset after the Guard is reset (I4).
- **[UNVERIFIED]** The Guard accepts a Tag from its ID and key alone, disarms when it is tapped, and forgets it when it is removed.
- **[UNVERIFIED]** The Detect QR code contains the Entry Key (I6).
- **[UNVERIFIED]** The Guard can report or learn an unknown Tag, or a Tag's label is enough to enrol it (T1 to T3).
- **[UNVERIFIED]** The Guard accepts registration over BLE (I2).
- **[UNVERIFIED]** Lock Code Manager works with the household's lock. Its documentation lists Z-Wave.
- **[UNVERIFIED]** The Guard accepts commands under a linked user when no PIN was entered. The message format suggests it. Related to S7 in the original design; test it with the first patched build.
- **[UNVERIFIED]** iOS allows plain HTTP to a local Home Assistant address with the local-networking exception, including when the address is an IP.
- **[UNVERIFIED]** Third-party sign-in and websockets behave the same through Nabu Casa. Home Assistant's code has one sign-in path, but this has not been tried.

## 15. Risks

| Risk | Response |
|---|---|
| A bug in our BLE code leaves the Guard half provisioned | Read before writing, undo a failed Wi-Fi join, resume by matching fabric ID |
| Upstream changes its API often | The contract is ours; upstream stays behind the HA app |
| An alarm app shows a wrong state | State comes only from the Guard's reports; old data is marked as old |
| A phone session gives control of the alarm | Home Assistant permissions, admin for management, revocation in one place |
| Parity slips | Shared API and limits; a feature is done when both front ends have it |
| Work collides with the lock-link stream | Separate branches; agree app version numbers and controller changes first |

## Sources

- [Apple: iOS 27 release](https://developer.apple.com/news/releases/release-20260914a/) and [SDK requirement from April 2027](https://www.macobserver.com/news/april-2027-sdk-requirement-five-platforms/)
- [Home Assistant: instance discovery](https://developers.home-assistant.io/docs/api/instance_discovery), [extending the websocket API](https://developers.home-assistant.io/docs/frontend/extending/websocket-api)
- Home Assistant sign-in rules: `homeassistant/components/auth/indieauth.py`, read in release 2026.2.3, which is older than the version we target. I7 confirms them
- Original Tag setup: [Support.com guide](https://www.techsolutions.support.com/how-to/how-to-add-a-nest-tag-to-a-nest-secure-11899), [How-To Geek](https://www.howtogeek.com/334086/how-to-install-and-set-up-the-nest-secure-security-system/), and a [Nest Community thread](https://www.googlenestcommunity.com/t5/Nest-Aware/Nest-tag-cannot-be-assigned-to-one-of-my-home-members/m-p/324508). Read as search extracts, not in full
- PIN managers: [Lock Code Manager](https://github.com/raman325/lock_code_manager) and its [architecture notes](https://github.com/raman325/lock_code_manager/wiki/Architecture), [Keymaster](https://github.com/FutureTense/keymaster)
- Upstream: `ios/Packages/NestGuardCore`, `ios/NestSecureResurrection/Data/GuardBLEProvisioner.swift`, `server/enrollment/detect_enroll.py`, `server/enrollment/guard_alarm.py`, `server/owner-service/wyse_guard_api.py`, `server/owner-service/wyse_owner_service_v2.cpp`
- OpenWeave: `src/ble/WeaveBleServiceData.h`, `src/lib/profiles/device-description/DeviceDescription.cpp`, `src/lib/profiles/service-provisioning/ServiceProvisioning.h`
