# iOS companion app: high-level plan

Date: 2026-12-26. Status: **proposed, awaiting decisions in section 13**.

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
| D8 | Who disarmed | Map HA users to Guard users in the HA app; do not store PINs on the phone | Medium |
| D9 | Platform | iOS 27 minimum, SwiftUI, Swift 6, same repository | Low |

Three findings change the shape of the project:

1. **Upstream now has a native iOS app** (`.upstream/ios`, Apache-2.0) with a complete Swift implementation of the Guard's BLE provisioning, Tag reading and the operation screens. The original design ruled out native crypto because CryptoKit lacks secp224r1. Upstream uses Weave PASE config 1 instead, which is plain modular arithmetic. The Python script we used on the real Guard uses the same config.
2. **Most of the risk is in the HA app, not the iOS app.** Setup is only reachable from the ingress page, settings reach the Guard only when *Finish setup* is pressed, there is no way to replace a reset Guard, and Detect pairing has never been run on the real system.
3. **Two parts of the brief cannot be met as written**: pairing by serial number, and adding a Tag from the HA app. Section 3 has the reasons and alternatives.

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

**A Tag cannot be added by typing.** Enrolment needs the Tag's token ID and its P-256 public key, both read over NFC. Options:

| Option | Result |
|---|---|
| Enrol on the iPhone only; the HA app can list, rename, reassign and remove Tags | **Recommended.** One documented gap in parity |
| Support a USB NFC reader on the HA host | Upstream has a variant of this. Extra hardware, and extra access for our container |

**The Guard cannot be the main source of truth today.** The gateway sees live state from the Guard (arm state, alarms, sensors, the facts it reports about its Detects), but it does not subscribe to the settings traits. It only writes them. Section 6 has the working model; spike I9 tests how much can be read back.

**"Reduced Motion Sensitivity" is Guard-wide in upstream.** The setting (`pet_rejection_enabled`) is one switch, but the gateway already sends the resulting trait to each Detect separately. Making it per Detect is a small gateway patch plus one API field.

**"Quiet Open" has two switches.** The per-Detect setting only works if the Guard-wide `bypass_feature_enabled` is also on (it is by default), and it is always off for `wall`. The UI must show the dependency.

**"No Rush"** is not a term upstream uses. I have mapped it to the arming countdown, `exit_allowance_sec` (0 to 300 seconds). Upstream has separate Home and Away entry delays as well.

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
4. Hand node ID, fabric ID and Entry Key to the HA app over the websocket.
5. HA app job: generate keys, start services, find the Guard on the LAN, enrol it.
6. Create the owner and PIN, sync the fabric secret, push the first settings. The Guard is ready.

**Enrolment stays over the LAN (step 5)**, because that path is proven on the real Guard. It could also be done over BLE, and upstream's Python tool has the option, but the HA app would still need the Guard's address for other operations.

**Finding the Guard without typing an IP.** Upstream's setup tool sweeps the local /24 with an unsecured Weave identify and gets back node and fabric IDs. We reuse it and match on node ID. Reading the ARP table will not work from the app's bridged container network. After enrolment, the address comes from the Guard's own connection.

### 4.4 Changes to upstream's Swift BLE code

| Change | Why |
|---|---|
| Fall back to AddNetwork v1 | Our Guard rejects AddNetworkV2 |
| Reject a provisioned Guard | Section 4.2 |
| Check acknowledgement and fragment handling against our Python fixes | The real Guard was stricter than upstream expected |
| Split protocol from CoreBluetooth | So the exchange can be replayed in tests without a radio |
| Record a redacted trace | Field failures are otherwise impossible to diagnose |

Upstream's code only joins WPA2-Personal networks with a password of 8 to 63 characters. Open, enterprise, WPA3-only and hidden networks are out of scope for the first version, and the app must say so before it starts.

### 4.5 Interrupted provisioning

The dangerous gap is after the Guard has a fabric and before the HA app knows about it. The phone therefore saves the node ID and fabric ID as soon as it reads them, and retries the hand-off on next launch. The Entry Key is not saved; the user scans or types it again. If the phone is lost at that point, the HA app can still find the Guard on the LAN and adopt it with the Entry Key.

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
| Guard users, PINs, Tags, delays | HA app, pushed to the Guard | Nothing |
| Setup progress | HA app | Cache |
| Interrupted hand-off | Phone, until acknowledged | Node ID, fabric ID |
| Home Assistant URL and tokens | Phone Keychain | Yes |

When the Guard and the HA app disagree about Detects, show the difference and let the user resolve it. Upstream shows only the saved list once one exists, so a Detect known to the Guard but missing from settings disappears silently.

### 6.2 Settings must apply themselves

This is the largest missing piece in the HA app. Settings are saved immediately, but they reach the Guard only through a push of up to 13 stages, each allowed up to 150 seconds, started by *Finish setup*. Until then a removed user's PIN still works at the keypad.

There is a second problem. The gateway reads Detect settings from a file that exists only while a push is running. A Detect that connects at any other time gets no settings. Whether Detects remember their previous ones is **[UNVERIFIED]** (I3).

What to build:

- An **outbox**: each change marks the affected traits as dirty, changes are merged, and only the core traits plus the dirty ones are sent.
- A status per setting: *pending*, *applied*, *refused*. "Applied" means the device acknowledged it.
- Automatic retry after the Guard reconnects or the app restarts.
- Separate delivery to each Detect, with its own status, since they sleep and connect on their own schedule.
- Removing a user or PIN goes first, and the UI says it is not finished until the Guard confirms.

### 6.3 Two clients at once

Every settings document carries a revision. A write names the revision it started from and gets a conflict error if it is out of date. Long operations are jobs with an ID; a second client that starts the same job is attached to the running one. Only one hardware job runs at a time, because upstream has a single command slot and one Guard session.

## 7. The contract between iOS and Home Assistant

### 7.1 Connection and sign-in

- Find Home Assistant by Bonjour (`_home-assistant._tcp`), or type the URL.
- Sign in with Home Assistant's OAuth flow in a system browser sheet. Tokens go in the Keychain.
- Home Assistant requires a third-party app's client ID to be a web page that lists the app's redirect address. Home Assistant fetches that page during sign-in. So **we must host one small static page, and the HA host needs internet access when a phone signs in**. A long-lived token is the developer fallback.
- Store internal and external URLs from the start, even though only the LAN is in scope. Adding Nabu Casa then means choosing a URL, not changing the protocol. Provisioning is the exception: the phone has to be next to the Guard anyway.

### 7.2 Websocket commands

The integration has none today. Proposed set, under `secure_alarm_companion/`:

| Command | Who | Purpose |
|---|---|---|
| `info` | Any user | Versions, capabilities, setup state |
| `subscribe` | Any user | Snapshot, then changes: status, jobs, settings status |
| `arm`, `disarm`, `panic` | Any user allowed to control the panel | Operation |
| `setup/*` | Admin | Provisioning session, enrol, forget Guard |
| `detects/*`, `tags/*`, `users/*`, `options/*` | Admin | Setup and Configuration |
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
| Add a Tag | NFC | No (section 3) |
| Assign, rename, remove a Tag | Yes | Yes |
| Users and PINs | Yes | Yes |

- A Tag must belong to a Guard user, so users are part of Setup even though the brief does not mention them.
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
- Works with the integration alone. Alarmo is neither required nor called.
- An accepted command is not a state change. The dial shows *in progress* until the Guard reports the new state. The real Guard has completed an arm request after we reported a timeout, so a timeout must read as "not confirmed" and never as "failed".
- When the connection drops, the last state is shown as old, with its time. Arm state is never guessed.

**Who disarmed (D8).** Upstream requires a PIN to disarm and records the action under that PIN's owner.

| Option | For | Against |
|---|---|---|
| Type the PIN every time | Simple, matches the keypad | Slow |
| Use the integration's service user | Exists today | Every action says "Home Assistant" |
| Store the PIN on the phone behind Face ID | Correct name | Copies a keypad secret onto phones |
| **Link HA users to Guard users in the HA app** | Correct name, no PIN on the phone, revoked in one place | Needs an API patch |

The patch looks small: the command sent to the Guard carries a user ID, not a PIN. The integration would pass the linked user, taken from the authenticated websocket and never from the phone's message. Users without a link type a PIN. Face ID can be offered as a confirmation, but it is a convenience; Home Assistant's login is the actual control.

### 8.4 Alerts

An alarm app that cannot wake the phone will surprise people. The brief does not mention alerts, so I assume the original decision stands: the official Home Assistant app delivers them. Our app says this during setup and offers a test alert. Our own alerts would need a push server and a special permission from Apple.

## 9. iOS app structure

- **iOS 27 minimum, Xcode 27, SwiftUI, Swift 6 strict concurrency.** You asked for the latest version, and a new app has no older users to support. Apple also requires the iOS 27 SDK for uploads from April 2027.
- **Same repository, under `ios/`**, with the project file generated by XcodeGen as upstream does. Contract changes then land in one commit across all three parts.
- **Local Swift package** with separate modules: `GuardBLE` (ported), `HAClient`, `CompanionAPI`, `TagReader`, `LabelScanner`. The app target holds only UI and state.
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
| I2 | Does the ported Swift code provision our firmware? | D2. If not, the relay returns | iPhone, Mac, reset Guard |
| I3 | Does Detect pairing work end to end, and does a Detect keep its settings between connections? | 6.2, 7.4 | Detect, Guard |
| I4 | Can we adopt an enrolled Guard with its Entry Key? Can the service address be updated in place? | Section 5 | Guard |
| I5 | Does iOS accept the Tag's NFC identifier, which starts with `FF`? | Whether iOS can add Tags at all | iPhone, Tag, paid developer account |
| I6 | What is in the QR codes on the Guard, Detect and Tag? | 3, 8.1 | Any QR scanner |
| I7 | Does Home Assistant sign-in work with our hosted page and an app redirect? | 7.1 | HA, iPhone |
| I8 | Does the Guard accept a push of only the changed traits? | 6.2 | Guard |
| I9 | Which settings can be read back from the Guard and Detects? | 6.1 | Guard, Detect |

I6 takes minutes and needs no code. If a label contains an Entry Key, share the format and not the key.

If I5 fails, Tags have to be enrolled with an Android phone or a USB reader.

## 11. Phases

| Phase | Delivers | Depends on |
|---|---|---|
| 0. Spikes | Section 10 answered, this document updated | Hardware access |
| 1. HA foundations | Websocket commands, contract and versioning, shared management API, jobs, settings outbox | I8 for the outbox |
| 2. iOS shell and Operation | Sign-in, home screen, arm and disarm, activity, demo backend | Phase 1 contract |
| 3. Provisioning | BLE flow, Guard discovery, hand-off, forget Guard, adopt | I1, I2, I4; phase 1 |
| 4. Setup | Detects, Tags, users on iOS, and the HA app wizard | I3, I5, I6; phase 1 |
| 5. Configuration | All settings and test modes on both front ends | Outbox, phase 4 |
| 6. Release | Recovery tests, accessibility, documentation, TestFlight | All |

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
| 7.1 `BLERelay` module | Replaced by `GuardBLE` |
| Roadmap plan 5, provisioning engine before iOS | Split between phases 1 and 3 |

The earlier direction was for the iOS app to own Detect pairing, with the HA app mainly acting as a bridge. The brief now asks for parity in Setup, and this plan follows the brief.

## 13. Decisions needed

1. **Sign in to Home Assistant before provisioning?** Recommended: yes.
2. **Tags are added on iPhone only?** Recommended: yes, with everything else about Tags on both.
3. **Disarm by linking HA users to Guard users?** Recommended: yes, with a PIN for unlinked users.
4. **Distribution: TestFlight only, or the App Store?** Recommended: TestFlight first. The App Store brings review of the name, artwork and a demo mode.
5. **May we host the sign-in page on GitHub Pages for this repository?** Its address becomes the app's permanent client ID, so changing it later signs everyone out.
6. **Is "No Rush" the arming countdown?** If not, which behaviour do you mean?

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
- **[UNVERIFIED]** iOS accepts an NFC identifier starting with `FF` (I5).
- **[UNVERIFIED]** The Detect QR code contains the Entry Key (I6).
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
- Upstream: `ios/Packages/NestGuardCore`, `ios/NestSecureResurrection/Data/GuardBLEProvisioner.swift`, `server/enrollment/detect_enroll.py`, `server/enrollment/guard_alarm.py`, `server/owner-service/wyse_guard_api.py`, `server/owner-service/wyse_owner_service_v2.cpp`
- OpenWeave: `src/ble/WeaveBleServiceData.h`, `src/lib/profiles/device-description/DeviceDescription.cpp`, `src/lib/profiles/service-provisioning/ServiceProvisioning.h`
