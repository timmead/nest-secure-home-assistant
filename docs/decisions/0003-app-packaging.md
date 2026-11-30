# 0003: Packaging the OpenWeave server as a Home Assistant app

Status: accepted. Verified on linux/amd64 (Docker Desktop on a Mac Mini) with
`app/tests/smoke.sh` and `app/tests/container.sh`. The linux/arm64 image is
verified only by the CI `ubuntu-24.04-arm` job once a pull request is open. A
real Home Assistant Green, a real Guard and the Supervisor's own handling of
the port map and discovery were not tested.
Date: 2026-11-29

## Decision

One image runs the three Weave roles, the upstream API and our controller under
s6-overlay 3.2.3.2. The decisions below were made while writing plan 2 and are
recorded here with the Home Assistant sources they rest on.

1. **No path patch.** Spec section 5.7 asked for configurable paths. Two
   mechanisms do it with no upstream diff:
   - Our launcher (`sac_controller/api_launcher.py`) starts upstream's API and
     passes every path to `GuardApiContext` explicitly. Upstream's `main()`
     never passes `accounts_db`, `detect_enroll_script`, `gateway_container` or
     `ghome_enabled`.
   - The image symlinks `/var/lib/nest-guard-controller` to
     `/data/nest-guard-controller` and installs the enrollment scripts and the
     `openweave` package at `/opt/nest-guard-enrollment`, which is upstream's
     install path. The hard-coded defaults in `detect_enroll.py` (called by the
     API with no path arguments) and `guard_enroll.py` then resolve.

   The gateway derives its command and result files from
   `dirname(WYSE_WDM_STATE_PATH)` (`GetStateDir()` in
   `wyse_owner_service_v2.cpp`). They therefore equal `Layout.command_file`
   and `Layout.command_result_file`.
2. **`/ghome/*` is off without a patch.** Upstream already answers 404 when
   `GoogleHomeBridge.enabled` is false. The launcher forces
   `ghome_enabled=False` and also rejects those paths itself, so a future
   upstream change cannot re-open them.
3. **One service user.** Upstream code `chmod`s keys, the accounts database and
   the token to `0600`, so every non-root process runs as one `sac` user
   (uid and gid 990), which owns `/data/nest-guard-controller`. Separate uids
   per role would be stronger but would mean patching those `chmod` calls.
4. **Controller on the standard library.** It uses `http.server` and `urllib`.
   Plan 5 needs a websocket relay and may then move the HTTP layer to
   `python3-aiohttp`, which exists for jammy on both architectures. That would
   rewrite about 150 lines of `server.py`.
5. **`advertise_host` is optional in the schema (`str?`).** The app starts with
   it blank, reports `UNPROVISIONED` with a problem message, and provisioning
   refuses until it is set. A required option would stop the Supervisor from
   starting the app at all.
6. **No custom AppArmor profile.** The Supervisor's default profile applies.
   Tightening is plan 9. A wrong custom profile stops the app from starting.
7. **Images come from GHCR.** `config.yaml` sets
   `image: ghcr.io/timmead/{arch}-secure-alarm-companion`. The publish workflow
   (`.github/workflows/publish.yml`) pushes `<version>` tags on `main`. It skips
   a version that already exists, so a bump of `version` is needed to republish.
   The first push creates the packages as private. The user must make both
   public, or the Supervisor cannot pull them.
8. **Out of scope here.** LAN enrollment, re-provisioning and the wizard.
   `guard_enroll.py` checks for upstream's three Docker containers and is
   adapted in plan 4, when a Guard exists to test against. The provisioning
   record is write-once: a second provision answers 409.
9. **OpenSSL.** The plan left the exposure of the vendored OpenSSL 1.1.0e as a
   user decision. Task 2 resolved it for the build: the system OpenSSL 3 works,
   the vendored copy is gone from the binaries, and the build uses
   `--with-openssl=/usr` plus `libssl3` in the runtime stage. The user decision
   is no longer needed for the build. See ADR 0004.

### Facts checked against Home Assistant sources

- **`ports`.** The form is `"container-port/protocol": host-port`.
  https://contributors.home-assistant.io/apps/reference/configuration/
  So the config reads `11098/tcp: 11095`, `11095/tcp: 11096`,
  `11097/tcp: 11097`, and the same three for UDP. This is the mapping from
  ADR 0001, written container to host. The Supervisor's behaviour with
  different container and host numbers was **not tested** (see Not verified).
- **`watchdog`.** `[PORT:n]` is a container port, and the watchdog connects to
  the app's own IP address (same page). `http://[HOST]:[PORT:8420]/api/v1/health`
  therefore works with 8420 unpublished.
- **Discovery.**
  - `POST http://supervisor/discovery` with
    `{"service": <domain>, "config": {...}}` and
    `Authorization: Bearer $SUPERVISOR_TOKEN`. The answer is
    `{"result": "ok", "data": {"uuid": ...}}`.
  - The domain must be listed under `discovery:`.
  - `/discovery.*` is on the Supervisor's app API bypass list
    (`supervisor/api/middleware/security.py`), so `hassio_api` is not needed.
  - The host is the app's `hostname`
    (https://contributors.home-assistant.io/apps/guides/services-discovery/).
  - The config we send is `host`, `port` (8420), `token` and
    `controller_port` (8099). No live Supervisor was available, so the round
    trip is untested; the code is tested against a fake Supervisor.
- **Options.** `str?` makes a key optional and `list(a|b)` is an enum. Options
  are written to `/data/options.json` at every start
  (https://contributors.home-assistant.io/apps/guides/options/).
- **Image labels.** `io.hass.type` is `app` (the legacy value is `addon`), plus
  `io.hass.arch`, `io.hass.version`, `io.hass.name` and `io.hass.url`
  (`supervisor/const.py`).
- **How the Supervisor finds apps.** It globs `**/config.*` with suffix
  `.json`, `.yaml` or `.yml`, skipping any path containing a dot-directory or
  `rootfs` (`supervisor/store/data.py`). **No other file in this repository may
  be named `config.yaml`, `config.yml` or `config.json`** outside
  dot-directories and `rootfs/`.
- Publishing guide: https://contributors.home-assistant.io/apps/guides/publishing/

## Evidence

**Build.** The first cold build passed the ldd checks but failed the
`openweave` import: `WeaveDeviceMgr.py` line 42 does `import six`. The fix is
`python3-six` in the runtime stage. Changing the import to the `.so` would have
hidden a real dependency of the enrollment scripts. The bootstrap now runs once
(our patch is applied before it), `.dockerignore` is an allow-list, and the CI
actions are pinned by SHA. Only `six` was proven missing; other pure-Python
dependencies of the enrollment scripts could still surface.

**Container test.** `app/tests/container.sh` on the Mac Mini (amd64), image
`sac-dev:local`. Rerun on the Mac Mini (amd64) from a clean rsync of 060a3b6:
`SMOKE-OK` and `CONTAINER-OK`. Output:

```
ok: UNPROVISIONED
ok: access rules, API health, no roles yet
ok: provisioned, three roles ready
ok: privileges
ok: ports and tunnel ULAs
ok: survives restart
ok: crash stops the app
CONTAINER-OK
```

The controller ran on the image's Python 3.10 throughout `container.sh`, and
`smoke.sh` asserts that interpreter version. Local `pytest` runs on a newer
interpreter, so unit tests alone do not cover 3.10.

What each stage checks:
1. The state reaches `UNPROVISIONED`.
2. Access rules: from outside the ingress peer, the page answers 403, the state
   without a token 401, `provision` is refused, the state with the token 200,
   and `/ghome/oauth/authorize` on port 8420 is 404. The API health answers and
   no `owner-service-v2` process runs yet.
3. `provision` answers 200 `PROVISIONED`, and directory, pairing and gateway
   log "ready".
4. Privileges: see the table below.
5. Host ports 11095, 11096 and 11097 accept TCP. After the controller's 30 s
   tunnel grace period the state is `PROVISIONED` with zero problems. The ULA
   check is inferred from that: the script does not list the addresses.
6. After `docker restart`, the roles log ready again and the state is
   `PROVISIONED`.
7. Killing the gateway stops the container. This shows only that the container
   stops; that the Supervisor restarts it was not tested. It does so only when
   the user has turned on *Watchdog* on the app's Info tab, because the Supervisor's per-app user option `watchdog` defaults to `false` (`supervisor/apps/validate.py`, `SCHEMA_APP_USER`, `vol.Optional(ATTR_WATCHDOG, default=False)`, line 632 of `main` on 2026-11-29).

`container.sh` needed two fixes while it was written, both in its `proc_field`
helper and neither weakening an assertion. It matched its own
`docker exec python3 -c ...` process, which contained the needle in its argv,
so it now skips its own pid. The needle `directory` also matched
`s6-supervise directory`, which runs as root, so `s6-supervise` is excluded.
`smoke.sh` gained two checks: `/init`, `setpriv` and `openssl` exist, and
`id sac` is uid and gid 990.

**Privilege model, as `container.sh` verified it.**

| Process | uid | CapEff | CapBnd |
|---|---|---|---|
| directory | 990 | 0 | 0 |
| pairing | 990 | 0 | 0 |
| guard-api | 990 | 0 | not asserted |
| controller | 990 | 0 | not asserted |
| gateway | 990 | `0x1000` (NET_ADMIN) | `0x1000` |

Only `init-sac` and the role launcher (`exec_role`) run as root. `exec_role`
waits as root while the app is `UNPROVISIONED`, polling files only, then execs
`setpriv`. No `setpriv`/ambient-capability fallback was needed.

**Hardening added in review of the controller (Task 6).** The plan's code did
not have these, and tests were added that failed without them:
- Exception guards around the refresh loop and discovery, so one bad probe or
  one bad response cannot end the thread. The tunnel check turning into a
  FAULT state is covered by a test.
- The bearer token is compared as UTF-8 bytes with `hmac.compare_digest`. A
  non-ASCII header used to raise and drop the connection with no response.
- Every provisioning failure, whatever its type, answers 500 with a JSON error.
- The API health probe and the tunnel probe run outside the controller lock.
  Provisioning still holds it deliberately, to prevent double provisioning, so
  the state page waits while a provision runs (up to 120 s per subprocess).
- The enrollment subprocess has a 120 s timeout.
- A malformed or negative `Content-Length` answers 400.

**Why ten ULAs appear and only five are checked.** The gateway adds one `/128`
on `service-tun0` per entry of `kGatewayEndpoints` in
`wyse_owner_service_v2.cpp`: log upload, software update, time, pairing,
tunnel, router, file download, bastion, device CA and WDM. That is ten
addresses. Upstream's `start_v2_containers()` checks five of them (suffixes
`:11 :12 :10 :3 :5`), and `TUNNEL_SUFFIXES` in `lifecycle.py` uses the same
five. The check looks for those addresses by value, not for a count, and
reports a missing or `tentative` address as a problem. `container.sh` stage 5
checks them.

**What replaced ADR 0001's "no copy-paste reproduction command".**
`app/tests/container.sh <image>` starts the single container exactly as the app
runs (NET_ADMIN, `/dev/net/tun`, no sysctls, the port map above) and drives it
through the stages listed. It uses the s6 tree in
`app/secure_alarm_companion/rootfs/etc/s6-overlay`.

## Consequences

- The app has no upstream source patch beyond the two plan 1 patches.
- `SUPERVISOR_TOKEN` is readable through `/proc/<controller pid>/environ` by
  every uid-990 process, because all services share one uid. The impact is
  bounded: the app has no `hassio_api`, so only the Supervisor's bypass
  endpoints such as `/discovery` are reachable with it.
- The controller uses `SUPERVISOR_TOKEN` for discovery. With no token it logs
  a warning and skips discovery, as in the container test. That the token does
  not reach the role processes was not tested.
- Until the packages are public, the Supervisor cannot install the app.
- s6 warns that defining user bundles in `s6-rc.d` is deprecated (use
  `user-bundles.d`). It is harmless and the layout was left as briefed.
- The runtime packages are `libstdc++6 libsqlite3-0 libssl3 iproute2 python3
  python3-six openssl`.

## Not verified

- arm64. Only the CI `ubuntu-24.04-arm` job can confirm it, after a PR is open.
- A real Home Assistant Green (HAOS), including `/dev/net/tun`, `NET_ADMIN`
  and the Supervisor network's IPv6 defaults.
- The Supervisor honouring different container and host ports for TCP and UDP,
  and the discovery round trip against a real Supervisor.
- The default AppArmor profile with this app.
- A real Guard (spike S1) under OpenSSL 3.
