# Secure Alarm Companion — design and implementation plan

Date: 2026-11-29
Status: draft for review (decisions in section 12 recorded)

Naming: the project, the Home Assistant app, the integration (domain `secure_alarm_companion`) and the iOS app are all called **Secure Alarm Companion**. "Nest", "Nest Secure", "Nest Guard", "Nest Detect" and "Nest Tag" are Google trademarks. They appear only descriptively, to say which hardware is supported and as the manufacturer and model of devices in Home Assistant, alongside a non-affiliation notice. No Google or Nest logos or product imagery are used.
Basis: [osahum/nest-secure-resurrection](https://github.com/osahum/nest-secure-resurrection) at commit `5da33b4` ("upstream" below)

## 1. Summary

Upstream revives the Nest Guard, Detect and Tag on stock firmware by running a private OpenWeave service stack (three Docker containers of one C++ binary), a Python REST + SSE API, and an Android app. This project repackages and extends that into three parts:

1. **Home Assistant app (add-on)** — runs the OpenWeave stack and API in one container, and adds a setup wizard that provisions a factory-reset Guard.
2. **Home Assistant integration** — exposes the Guard as a native `alarm_control_panel`, with Detects and Tags as child devices, and proxies the management API for the iOS app.
3. **iOS app** — a SwiftUI port of the Android app that signs in to Home Assistant and configures and operates the system.

No traffic goes to Google. Guard firmware is not modified.

### Recommendations at a glance

| Question | Recommendation |
|---|---|
| Alarmo or native panel? | Native `alarm_control_panel`; the Guard stays the state machine. Alarmo is supported through the exposed sensors and an optional sync blueprint, not as a dependency. |
| Three LAN IPs? | No. Single-IP mode on ports 11095/11096/11097, add-on on the default bridge network. |
| Upstream code | Fetch at a pinned commit during image build and apply a small patch set; keep new logic in our own code. Offer patches upstream. |
| Bluetooth provisioning | One protocol implementation in the add-on with pluggable BLE transports: host adapter first, iOS phone relay second. |
| iOS connectivity | Through Home Assistant (OAuth + websocket commands on the integration), so remote access uses the existing HA URL. |
| iOS alarm notifications | Delivered by the official HA Companion app (critical alerts), driven by a blueprint. No push infrastructure of our own in v1. |
| Repo layout | One repository holding the add-on repository, the integration and the iOS app. |

## 2. What the research established

Facts that constrain the design. "Unverified" items become spikes in Phase 0.

**Upstream server**
- The three roles (directory, pairing, gateway) each listen on port 11095 in their own network namespace. The binary has no listen-port or bind-address option.
- A single-IP mode exists (ports 11095/11096/11097 on one address, called "VPS mode"), so the Guard accepts non-default ports for the gateway and pairing endpoints.
- The directory host and port are baked into the signed `service-config.weave` provisioned to the Guard. Changing the advertised address means regenerating it and re-enrolling.
- The fabric ID and Guard node ID are inputs to starting the stack, and both come out of BLE provisioning. The stack cannot start before the Guard is provisioned.
- The gateway needs `NET_ADMIN`, `/dev/net/tun` and IPv6. It creates `service-tun0`.
- The API talks to the gateway only through files in a shared state directory (state JSON, a single-slot command file, a settings file). It needs Docker and root on the host only to `nsenter` the gateway namespace for Detect pairing; co-locating in one container removes that.
- The gateway parses `guard-settings.json` with hand-rolled string search. The file must only be written through the upstream API code. User names are not sanitised for `{}[]"` and may break it.
- Guard enrollment and BLE provisioning are interactive CLIs, not API endpoints.
- `fabric_secret_hex` (needed to push passcodes to the Guard) is only fetched by `guard_alarm.py sync-fabric-secret`, which the setup guide does not mention. Unverified whether enrollment works end to end without it.
- The Python device-manager binding is built against Ubuntu 22.04's Python 3.10; the runtime interpreter must match.
- Upstream is days old and changing daily. The API is not stable.

**Upstream API semantics**
- Arm levels are Home and Away only. Disarm requires a valid passcode; arm does not. Passcodes are verified by the API, not the Guard.
- `ok` on a command means the Guard accepted it; the state change arrives later on the event stream.
- Status has no "last changed by". History has an actor name and a free-text subtitle ("Disarmed by Alex via Nest Tag"), with no structured user ID or method, and never a tag ID.
- The API sends app commands with method code 4, which history labels "Nest Tag". Unverified whether app actions therefore show as tag actions.
- Motion clearing is computed from the clock and not pushed.
- `/ghome/*` routes bypass bearer auth and the Google Home bridge auto-enables if a linked config exists.
- Passcodes are stored in plaintext in the settings file.

**Home Assistant platform (current as of 2026.11)**
- Add-ons are now "apps"; docs moved to `contributors.home-assistant.io`. `build.yaml` is deprecated. Only `amd64` and `aarch64` are supported.
- App `ports` mappings cannot target a specific host IP. A per-app LAN IP feature is an unmerged draft.
- Supervisor discovery works for custom integrations: the app lists our domain under `discovery:` and the integration implements `async_step_hassio`.
- Ingress supports streaming and websockets; requests arrive only from `172.30.32.2`.
- HACS is now the built-in Marketplace. Its code accepts a repo containing both an integration and an app repository, although the docs say otherwise.
- The `tag` integration has no tag-to-person association. `alarm_control_panel` has `changed_by`.
- Alarmo has no API for external hardware panels; it is its own state machine over HA sensors.

**iOS**
- No background socket. Alarm alerts need push; the HA Companion app already delivers critical alerts with lock-screen actions.
- NFC tag reading needs a paid developer account and the applet AID declared in Info.plist. The Nest Tag AID is `FF 4E 65 73 74 41 75 74 68 00 02`. Unverified whether iOS accepts an AID starting `0xFF`.
- CryptoKit has no secp224r1 and no raw curve arithmetic, so the PASE handshake cannot be done natively without bundling OpenSSL.
- Add-on ingress is not a reliable API surface for third-party apps; proxying through the integration is.
- App Review is likely to object to Nest names and imagery.

## 3. Architecture

```
 Nest Detect ──Thread──▶ Nest Guard ──Wi-Fi, Weave 11095-11097──▶ ┌──────────── HA app container ────────────┐
                              ▲                                    │ directory · pairing · gateway (upstream) │
                              │ BLE (first-time setup)             │ guard API (upstream, patched)  :8420     │
                              │                                    │ controller (ours): wizard, provisioning, │
                    host adapter or iPhone relay ◀────────────────▶│   lifecycle, discovery          :ingress │
                                                                   └───────────────┬──────────────────────────┘
                                                                     REST + SSE, bearer token (internal network)
                                                                   ┌───────────────▼──────────────────────────┐
                                                                   │ HA integration: entities, events,        │
                                                                   │ people mapping, websocket proxy          │
                                                                   └───────┬──────────────────────┬───────────┘
                                                               HA websocket│                      │ entities, services
                                                                    iOS app                automations, dashboards,
                                                                                           Companion notifications
```

Boundaries:
- The **app** owns everything that speaks Weave or BLE, and all persistent alarm state.
- The **integration** owns the Home Assistant model: entities, people mapping, events. It holds no alarm logic.
- The **iOS app** is a client of the integration. It never talks to the add-on directly.
- The contract between app and integration is the upstream REST + SSE API plus our controller's endpoints, described in one OpenAPI file in the repo and exercised by a shared fake server.

## 4. Repository layout

```
repository.yaml                  # HA app repository manifest
app/secure_alarm_companion/                 # the HA app
  config.yaml  Dockerfile  apparmor.txt  DOCS.md  translations/
  patches/                       # our patches against upstream at the pinned commit
  controller/sac_controller/     # our Python service (wizard, provisioning, lifecycle)
  rootfs/etc/s6-overlay/...      # service definitions
custom_components/secure_alarm_companion/   # the integration
blueprints/                      # automation blueprints
ios/                             # Xcode project + local Swift package
contract/openapi.yaml            # API contract
contract/fake_server/            # fake API used by integration and iOS tests
docs/
hacs.json
```

Licensing: this repo is MIT; upstream and OpenWeave are Apache-2.0. Our patches to upstream files and any vendored upstream code stay Apache-2.0, with a `NOTICE` file recording attribution.

## 5. The Home Assistant app

### 5.1 Container

- **Base and build:** multi-stage Dockerfile. The build stage clones openweave-core and upstream at pinned commits, applies upstream's patches then ours, and compiles against the system OpenSSL 3 (ADR 0004). The runtime stage is Ubuntu 22.04 based so the Python 3.10 binding loads, with s6-overlay 3.2.3.2 added. Prebuilt `amd64` and `aarch64` images are published to GHCR by CI using native runners (`image: ghcr.io/timmead/{arch}-secure-alarm-companion`); users never compile. The packages must be made public after the first publish.
- **`config.yaml` essentials (as built, ADR 0003):** `init: false`, `ports` written container-port to host-port as in ADR 0001 (`11098: 11095` directory, `11095: 11096` gateway, `11097: 11097` pairing, each TCP and UDP), `privileged: [NET_ADMIN]`, `devices: [/dev/net/tun]`, `ingress: true`, `discovery: [secure_alarm_companion]`, `hassio_api: true` (default role, for `/network/info`; ADR 0005), `watchdog` on the API health endpoint (`http://[HOST]:[PORT:8420]/api/v1/health`), `backup: cold`. The default AppArmor profile applies until plan 9 adds a custom `apparmor.txt`. Port 8420 is not published to the LAN. Expected security rating: 7 (not yet checked).
- **Options:** `advertise_host` (`str?`) is an override. By default the controller detects the host's LAN IPv4 address from the Supervisor (`/network/info`), shows it on the app page for confirmation, and reports a FAULT if it later changes (ADR 0005). Also log level. Everything else is set through the wizard.
- **Persistence:** all state under `/data` (PKI, accounts database, settings, history, provisioning state). Backups therefore contain passcodes and private keys; the docs say so.

### 5.2 Processes (s6-rc)

| Service | Type | Role |
|---|---|---|
| `init-sac` | oneshot | Create directories, migrate state, generate the API token |
| `controller` | longrun | Ours. Always running. Wizard UI, provisioning, lifecycle, discovery |
| `directory`, `pairing`, `gateway` | longrun | Upstream binary, one per role. Each waits until provisioning state exists |
| `guard-api` | longrun | Upstream API on the internal interface only |

Everything runs as the `sac` user (uid and gid 990). Only `init-sac` and the role launcher (`exec_role`) run as root. `exec_role` waits as root while the app is `UNPROVISIONED`, polling files only, then execs `setpriv`. The capability bounding set is empty for every process except the gateway, which keeps `NET_ADMIN` only.

| Service | User | Capabilities |
|---|---|---|
| `init-sac` | root | n/a (oneshot) |
| `controller`, `guard-api`, `directory`, `pairing` | `sac` | none |
| `gateway` | `sac` | `NET_ADMIN` |

A crash of any longrun stops the container. The Supervisor restarts it only if the user has turned on *Watchdog* (and *Start on boot*) on the app's Info tab: the Supervisor's per-app user option `watchdog` defaults to `false` (`supervisor/apps/validate.py`, `SCHEMA_APP_USER`, `vol.Optional(ATTR_WATCHDOG, default=False)`, line 632 of `main` on 2026-11-29). DOCS.md and the README say so.

### 5.3 Three roles in one container

The three roles all want port 11095. Options, in order of preference, to be settled by spike S2:

1. **Patch the binary** to take a listen port (`WYSE_LISTEN_PORT`), and map host ports straight through. Smallest runtime footprint; needs a change in OpenWeave's message layer.
2. **Targeted listen plus DNAT:** give the container three addresses on a dummy interface, bind each role to one, and DNAT inbound 11095/11096/11097 to them. Needs a bind-address patch and iptables in the container, both within `NET_ADMIN`.
3. **Network namespaces inside the container.** Mirrors upstream exactly but needs `SYS_ADMIN`, which lowers the security rating. Last resort.

### 5.4 Lifecycle states

`UNPROVISIONED` → `PROVISIONED` (node ID and fabric ID known, PKI generated, Weave services running) → `ENROLLED` (Guard bound and tunnel up). The controller owns the state, exposes it at `/controller/v1/state`, and announces the API to Home Assistant through Supervisor discovery once the API is up.

### 5.5 Setup wizard (ingress)

Served by the controller; admin-only sidebar panel.

1. Disclaimer and prerequisites (entry key, stable host address).
2. Find the Guard: BLE scan, or enter node ID and fabric ID by hand if it was provisioned elsewhere, or enter the Guard's LAN IP if it is already on Wi-Fi.
3. Enter the 6-character entry key. Used for the session and never stored.
4. Create the fabric if absent and join Wi-Fi (SSID and password; password not stored).
5. Generate PKI and start the Weave services.
6. Register the Guard with the local service (over BLE, or over LAN when the Guard's IP is known).
7. Sync the fabric secret, set the timezone from Home Assistant, create the owner passcode.
8. Confirm the tunnel is up; hand off to the integration.

The wizard also offers Detect pairing, re-enrollment after an address change, and a factory-reset guide.

### 5.6 Bluetooth

The target host is a Home Assistant Green (HAOS, aarch64), which has no Bluetooth radio. Provisioning is therefore done from the iOS app, with the add-on running the protocol.

The WoBLE framing, PASE handshake and message encryption stay in Python in the controller, refactored from upstream's `guard_ble_provision.py` into a library with a transport interface (`scan`, `connect`, `write`, `indications`). Transports:

- **Relay (primary).** A relay client scans for the Guard (service `0xFEAF`), connects, and tunnels raw characteristic writes and indications to the controller over a websocket. The controller drives the whole exchange; the client does no cryptography and holds no secrets beyond what the user types. Two clients speak the same relay protocol:
  - the **iOS app** (CoreBluetooth), reaching the controller through the integration's `ble_relay` websocket command;
  - a small **Python command-line relay** (`bleak`, runs on macOS or Linux), reaching the controller directly. It exists for development before the iOS app is ready and as a fallback for people without an iPhone.
- **Host adapter** (`bleak` over BlueZ via `host_dbus`) and **HA Bluetooth stack** (ESPHome proxies). Deferred. `host_dbus` is left out of `config.yaml` until one of these is built.

Relay requirements:

- The add-on and integration must be installed and running before provisioning starts. The controller announces itself through discovery while still `UNPROVISIONED`, and the integration sets up with no Guard present and no entities until one is enrolled.
- The phone stays in the foreground and within Bluetooth range for the exchange (a minute or two). The app keeps the screen awake and can resume a dropped session from the last completed wizard step.
- Each relayed packet makes a round trip through Home Assistant. The app recommends being on the home network; S3 measures whether Weave-over-BLE timeouts tolerate the latency, including over a remote URL.

The wizard steps in 5.5 are a state machine in the controller with two front ends: the iOS app for anything involving Bluetooth, and the ingress page for steps that need none (LAN enrollment of a Guard already on Wi-Fi, Detect pairing, re-enrollment, status).

### 5.7 Patches to upstream

Kept minimal and each offered upstream:

- Not needed: configurable paths. The API is started by our launcher with explicit paths, and `/var/lib/nest-guard-controller` is symlinked into `/data` (ADR 0003).
- Listen port or bind address (per S2).
- Structured actor on arm and disarm: `user_id`, `method` code and tag ID if the Guard reports one, in history events, plus `last_change` in status and on the `arm_change` event.
- A distinct method code for commands sent by the API, if S4 shows they are mislabelled as tag actions.
- Sanitise user names before writing the settings file.
- Done without a patch: `/ghome/*` is disabled in the launcher (ADR 0003).
- `--stdin` on the BLE tool is replaced by the library refactor above.

## 6. The Home Assistant integration

Domain `secure_alarm_companion`, `iot_class: local_push`, `integration_type: hub`, `after_dependencies: [hassio]`.

### 6.1 Setup and data flow

- **Config flow:** `hassio` discovery (host, port, token from the app), manual `user` step for servers run outside Home Assistant, `reauth`, `reconfigure`.
- One entry, `unique_id` = the domain. Rediscovery updates host, port and token (a reinstalled app has a new token). Reconfigure is deferred to plan 6.
- **Data:** one coordinator, pushed by the SSE event stream, with a 60 s consistency refresh because `online` staleness and motion end are never pushed. The coordinator holds an SSE connection, replaces its snapshot on each `state` event, refetches on reconnect, and expires motion locally with timers. The app state sensor polls the controller every 30 s. Guard `online: false` or a lost stream marks entities unavailable.
- **Diagnostics** with tokens, serials, tag IDs and passcode lengths redacted.

### 6.2 Devices and entities

**Nest Guard** (hub device)

| Entity | Notes |
|---|---|
| `alarm_control_panel` | Off → `disarmed`, Home → `armed_home`, Away → `armed_away`, exit countdown → `arming`, entry countdown → `pending`, alarm or panic → `triggered`. Features: arm home, arm away, trigger (panic). `code_format: number`. `changed_by` set from the structured actor. |
| `binary_sensor` | tamper, mains power, connectivity, ambient motion, problem (blocking issues or mains loss, with labels as attributes), backup battery low |
| `sensor` | backup battery %, last change method (enum), countdown end (timestamp); diagnostic: battery voltage, firmware |
| `event` | alarm activity. Types: `armed_home`, `armed_away`, `disarmed`, `entry_delay`, `alarm`, `panic`, `tamper`, `glass_break`. Attributes: person, Guard user, method, tag. |
| `switch` (config) | motion detection, glass-break listening, ignore pets, require passcode to arm, quiet open |
| `select` (config) | exit delay, entry delay (home), entry delay (away) |
| `button` (config) | motion walk test |

**Nest Detect** (one device each, via the Guard)

| Entity | Notes |
|---|---|
| `binary_sensor` | open/closed with class `door` or `window` from placement (absent for wall placement), motion, tamper, connectivity, battery low |
| `sensor` | temperature, battery health (enum: ok, degraded, low, critical); diagnostic: battery voltage, internal resistance |
| `event` | button press |
| `select` / `switch` (config) | pathlight brightness, open chime, quiet open, motion sensing, active in Home, active in Away |

**Nest Tag** (one device each, via the Guard)

| Entity | Notes |
|---|---|
| `switch` | enabled |
| `sensor` | assigned person; last used (only if S4 shows the Guard reports tag identity) |

### 6.3 Codes and automation-driven disarm

The API requires a passcode to disarm, and code-less disarm is a requirement so that automations work. Two paths:

- **A code is supplied** (keypad card, service call): passed through; the action is attributed to that passcode's owner.
- **No code is supplied:** the integration uses its own service user.

**Service user.** Once the Guard has an owner (the user with `dict_key` 1), the integration calls `POST /api/v1/users` to create a user named "Home Assistant" with role "Service", an always-active schedule and a random 8-digit passcode from a cryptographic source. The passcode and the returned user ID are stored in the config entry and never shown. The integration removes the user when the integration is removed; this is best effort, and if the app is unreachable at removal a warning asks the user to remove the "Home Assistant" user in the app. History then reads "Disarmed by Home Assistant". It waits for the owner because upstream gives a new user the smallest free `dict_key` and treats `dict_key` 1 as the owner: on an empty Guard, or after the owner is deleted, the user created would become the owner. Until there is an owner, arm and disarm without a code are unavailable. Arm without a code also uses it, so history is attributed to Home Assistant (ADR 0006).

- If the user is missing or its passcode is rejected, the integration recreates it and raises a repair notice.
- A "rotate service passcode" action is offered in the options flow.
- The iOS app and wizard show it as a system user that cannot be edited or deleted.
- An option, on by default, controls whether code-less arm and disarm are allowed. Turning it off removes the service user.

**Limits of this approach.** The upstream API only accepts 4–8 digit passcodes, and every user's passcode is pushed to the Guard, so the service passcode is also a valid keypad code. It is random and never displayed, but it is stored unencrypted in Home Assistant's config storage and in backups, like every other integration credential.

**Planned improvement (Phase 4, needs hardware to confirm).** Patch the API to support an API-only credential: a long random key that authorises commands for a named actor and is not pushed to the Guard as a keypad code. This depends on the Guard accepting a command whose actor is not one of its keypad users, which the code suggests (it has a fallback actor when no users exist) but which is unverified.

`code_arm_required` mirrors the Guard's "require passcode to arm" option.

### 6.4 People and tags

- The Guard's own model is tag → Guard user. The integration adds Guard user → Home Assistant person, stored in the config entry and edited in the options flow.
- Linking a person offers to create the matching Guard user. Tags are then assigned to that user in the iOS app or wizard.
- `changed_by`, the activity event and the logbook all show the person's name.
- Because the Guard reports the person rather than the tag (pending S4), two tags on one person are indistinguishable. The docs recommend one Guard user per person, which matches "tags belong to people".
- Optional, off by default: also fire Home Assistant's `tag_scanned` for a tag use, so generic tag automations work.

### 6.5 Alarmo and alarm primitives

The Guard keeps working when Home Assistant is down, has its own delays, siren and tamper handling, and every comparable hardware-panel integration in core models the hardware as the state machine. So the native panel is the primary interface. It works with the standard alarm card, alarm triggers and conditions, voice assistants and HomeKit/Google bridges.

Alarmo remains available two ways without code in the integration: Detect sensors can be added to Alarmo like any binary sensor, and a blueprint mirrors arm state between Alarmo and the Guard for people who want Alarmo's extra sensors and modes.

### 6.6 Blueprints shipped

- Disarm when a lock is unlocked by code: not a blueprint any more, but part of the app. See the [lock link design](2026-12-23-lock-link-design.md).
- Heating setback while armed away, restore on disarm.
- Alarm notifications to Companion devices: critical alert on alarm and tamper, time-sensitive on entry delay, with Disarm and Silence actions.
- Two-way Alarmo sync.

Presence is left to automations on the panel state. A derived occupancy sensor is provided but disabled by default, since "armed away" is a declaration rather than a measurement.

### 6.7 Proxy for the iOS app

Websocket commands on the HA connection, forwarding to the add-on:

- `secure_alarm_companion/subscribe` — status stream.
- `secure_alarm_companion/request` — allow-listed management calls (users, tags, Detects, options, history, pairing, test modes). Admin-only except arm, disarm and read-only status.
- `secure_alarm_companion/ble_relay` — bidirectional byte stream to the controller's BLE transport.

## 7. The iOS app

### 7.1 Shape

- SwiftUI, Swift 6 strict concurrency, iOS 18 minimum, `@Observable` stores, no local database. Tokens in Keychain.
- A local Swift package holds `HAClient` (OAuth with PKCE via `ASWebAuthenticationSession`, websocket), `NestSecureAPI` (typed commands over the proxy), `TagReader` (CoreNFC), `BLERelay` (CoreBluetooth). CoreNFC and CoreBluetooth sit behind protocols so they can be faked.
- Server discovery by Bonjour (`_home-assistant._tcp`) or typed URL; works on internal, external and Nabu Casa URLs.
- A demo backend built on the contract fake, used for previews, UI tests and App Review.
- Its own name, icon and device artwork. No Nest or Google imagery; "Nest Secure" appears only descriptively.

### 7.2 Screens (ported from Android)

| Screen | Content |
|---|---|
| Home | Mode dial (Off, Home, Away), countdowns, banners, panic, device list, recent activity, PIN pad |
| Guard | Status, power, toggles, name and room, walk test, technical info |
| Detect | State, battery health, settings, test modes, remove |
| Add Detect | Three-step pairing with the entry key |
| People | Guard users, passcodes, schedules; tags per person; link to HA person |
| Add Tag | NFC read (select applet, read public key, sign challenge), assign person |
| Alarm options | Delays, per-mode sensors, require passcode to arm |
| Activity | History with filters |
| Settings | Home Assistant connection, timezone, diagnostics |
| Set up Guard | BLE relay provisioning, mirroring the wizard |

### 7.3 Deliberately different from Android

- No background monitor, in-app siren or full-screen alarm takeover. Alerts come from the Companion app.
- No bedtime reminder or emergency contacts; these are Home Assistant automations.
- Later, not v1: widgets, Control Center toggle, App Intents and Siri, Apple Watch, own push relay with a Critical Alerts entitlement.

## 8. Security

- The API token never leaves the Supervisor network: generated in the app, delivered by discovery, not shown to users unless they ask for standalone access.
- Port 8420 is not exposed on the LAN by default. Weave ports are exposed on the LAN only; the docs say not to forward them.
- Home Assistant permissions gate everything the iOS app does. Management needs an admin user.
- Code-less disarm from Home Assistant is on by default, can be turned off, and is always attributed to the "Home Assistant" service user. Anyone who can call services in Home Assistant can therefore disarm.
- Entry keys and Wi-Fi passwords are used in memory and not persisted.
- The Google Home bridge is removed from the running surface.
- The disclaimer carries over: this is not a certified or monitored alarm system.

## 9. Testing

- **App:** upstream's pytest suite runs in CI against the patched tree. Controller unit tests cover the BLE library against recorded exchanges and a fake transport. A container smoke test starts all services with TUN and checks health. Upstream's simulated-Guard enrollment test is run against the single-container layout if it can be adapted.
- **Contract:** `contract/openapi.yaml` plus a fake server replaying recorded status, events and command results. Recorded from real hardware in Phase 0.
- **Integration:** `pytest-homeassistant-custom-component` against the simulator (upstream's real API in a subprocess, with a control port): config flows, state mapping, motion expiry, reconnect, code handling, people mapping, proxy permissions. Hassfest and Marketplace validation in CI.
- **iOS:** Swift Testing for clients and parsers, APDU vectors from the Android reader, UI tests on the demo backend.
- **Hardware checklist** run before each release: provision from factory reset, enroll, pair a Detect, enroll a tag, arm and disarm from keypad, tag, HA and iOS, trigger and silence an alarm, restore from backup.

## 10. Phased plan

Each phase ends with something usable. Phases 3–4 and 5–6 can overlap once the contract exists.

Hardware arrives about a week after this plan was written, so work is ordered to need none at first.

**Before hardware arrives (no Guard needed).**
- Repo scaffold, CI, and the multi-arch image build of upstream at the pinned commit.
- S2: three roles in one container (section 5.3), checked with upstream's simulated-Guard enrollment test and local Weave clients.
- Contract: `openapi.yaml` and the fake server, written from upstream's code and its test fixtures. Re-validated against recordings once hardware is here.
- Phase 1 packaging (s6 services, path patches, ingress skeleton, discovery) up to the point of enrolling a real Guard.
- Phase 2 integration MVP and the Phase 5 iOS shell, both against the fake server.

**Phase 0 — Hardware baseline and spikes (when hardware arrives).** Answers that the rest depends on.
- S1: Run upstream unmodified on a Linux box with the real Guard, in single-IP mode. Record status, events and history and reconcile the contract fixtures with them.
- S3: Provision the Guard through the relay protocol using the Python command-line relay on a Mac; measure tolerance to added latency.
- S4: Inspect raw arm/disarm events for user ID, method and tag identity; check the method-code-4 ambiguity.
- S5: iOS reads a Nest Tag with the `FF…` AID.
- S6: Whether passcode push works without the fabric-secret sync.
- S7: Whether the Guard accepts a command from an actor that is not a keypad user (for the API-only credential in 6.3).

**Phase 1 — App MVP.** Image build and CI, s6 services, patches for paths and ports, manual configuration (IDs typed in after provisioning with upstream's laptop script), LAN enrollment from a minimal ingress page, discovery announcement. Exit: Guard online against the app; upstream Android app can be pointed at it for comparison.

**Phase 2 — Integration MVP.** Config flow, coordinator, Guard panel and sensors, Detect devices, arm and disarm with codes. Exit: use cases 2 and 4 work from Home Assistant.

**Phase 3 — Provisioning engine.** BLE library refactor, relay transport and protocol, Python command-line relay, wizard state machine, ingress pages for the non-Bluetooth steps, Detect pairing, fabric-secret sync, re-enrollment. Exit: factory reset to working system using the command-line relay on a Mac.

**Phase 4 — Integration complete.** Structured actor patch, `changed_by` and activity events, people mapping, tag devices, config entities, code-less disarm, blueprints, diagnostics, websocket proxy. Exit: goals 4–7 and use case 3.

**Phase 5 — iOS MVP.** Auth, Home, PIN pad, devices, activity, demo backend. Exit: goal 3.

**Phase 6 — iOS management.** People and schedules, alarm options, Detect pairing, NFC tag enrollment, BLE relay provisioning with the full setup flow. Exit: goals 1 and 2, factory reset to working system from the iPhone alone.

**Phase 7 — Release.** Docs, backup and restore verification, AppArmor tightening, upstream pull requests, Marketplace custom-repository instructions, TestFlight.

## 11. Risks

| Risk | Mitigation |
|---|---|
| Upstream changes faster than we can track | Pin a commit; small patch set; contract tests detect drift; upstream what we can |
| Three roles cannot share a container cleanly | Three fallback options in 5.3; worst case costs one security-rating point |
| HA host address changes break the Guard's stored config | Require a stable address up front; wizard supports re-enrollment |
| Relay latency breaks Weave-over-BLE timing | Measured in S3; recommend home network; fallback is a host-side transport via a USB Bluetooth adapter or ESPHome proxy |
| Guard does not report tag identity | Person-level attribution, one Guard user per person |
| iOS rejects the Nest Tag AID | Tag enrollment falls back to the Android app or a USB NFC reader on a laptop; found in Phase 0 |
| App Store rejection over trademarks | Neutral branding; TestFlight public link as the primary channel |
| Combined repo rejected by the Marketplace catalog | Works as a custom repository today; split the integration out if catalog listing is wanted |
| Security depends on a hobby stack | Guard alarms locally regardless of Home Assistant; disclaimer; no claims of monitoring |

## 12. Decisions

Recorded 2026-11-29:

1. **Hardware.** Ordered, arriving in about a week. Work is sequenced accordingly (section 10).
2. **Apple Developer Program.** Paid account available, so NFC tag enrollment and TestFlight are in scope.
3. **Naming.** Secure Alarm Companion.
4. **Code-less disarm.** Required. Implemented with an integration-provisioned service user and stored passcode (section 6.3).
5. **Scope.** No Google Home bridge. The Android app is deferred.

6. **Host.** Home Assistant Green: HAOS on aarch64, no Bluetooth radio. Provisioning is done from the iOS app over the relay (section 5.6).
