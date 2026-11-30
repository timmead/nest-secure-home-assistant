# Plan 2 (App packaging) — results and inputs for plans 3–4

Branch `app-packaging`. Decisions: `docs/decisions/0003-app-packaging.md`, `docs/decisions/0004-openssl.md`.

## Outcome

- The image builds with the system OpenSSL 3 (`--with-openssl=/usr`, `libssl3`). The vendored 1.1.0e is gone from the three shipped binaries (ADR 0004). This resolves plan 1's OpenSSL input for the build.
- An s6-rc tree runs `init-sac`, the controller, the upstream API and the three Weave roles. Every non-root process runs as uid 990. CapEff is 0 for directory, pairing, `guard-api` and the controller. The gateway has `0x1000` (`NET_ADMIN`) in CapEff and CapBnd. No `setpriv` fallback was needed.
- `app/tests/container.sh` on the Mac Mini (amd64) printed seven `ok:` stages and `CONTAINER-OK`. The controller reran `smoke.sh` and `container.sh` on a clean rsync of the tree: `SMOKE-OK` and `CONTAINER-OK`. This is also the reproduction command ADR 0001 lacked.
- 99 tests pass (`.venv/bin/python -m pytest -q`). The controller review added hardening beyond the plan's code, each with a test that failed first: exception guards on the refresh loop and discovery, byte-wise bearer comparison, every provisioning failure as 500, probes outside the lock, a 120 s subprocess timeout and `Content-Length` validation.
- Task 1 found that `WeaveDeviceMgr` imports `six`, so `python3-six` is in the runtime stage.
- `.github/workflows/publish.yml` pushes per-arch images to GHCR on `main`. Its first push creates private packages. It skips versions that already exist, so bump `version` to republish.
- Upstream got no new source patch. Paths and `/ghome/*` are handled in our launcher and the image layout (ADR 0003).

## Not verified

- **arm64.** Only the CI `ubuntu-24.04-arm` job can confirm it, once a pull request is open.
- **A real Home Assistant Green** (HAOS): `/dev/net/tun`, `NET_ADMIN`, and the Supervisor network's IPv6 defaults.
- **The Supervisor's handling of the port map** (different container and host numbers, TCP and UDP) and **the discovery round trip.** The code is tested against a fake Supervisor only.
- **The default AppArmor profile** with this app.
- **A real Guard** (spike S1), under OpenSSL 3.
- **Unit tests on Python 3.10.** The controller ran on the image's Python 3.10 in `container.sh` (`smoke.sh` asserts the version), but local pytest runs on a newer interpreter.
- The s6 log warns that user bundles in `s6-rc.d` are deprecated (use `user-bundles.d`). It is harmless and unaddressed.

## Inputs for plan 3 (integration MVP)

- Discovery config keys: `host` (the app's hostname), `port` (8420, the upstream API), `token` (the API bearer token) and `controller_port` (8099). The discovery service is `secure_alarm_companion`.
- `GET /controller/v1/state` returns JSON with `state` (`UNPROVISIONED`, `PROVISIONED`, `ENROLLED` or `FAULT`), `problems` (list of strings), `guard_node_id`, `fabric_id`, `advertise_host`, `guard_connected` and `version`. It is served on the controller port to the ingress peer or to a request with the bearer token.
- The API host is the app hostname on port 8420. Port 8420 is not published to the LAN.
- The app is announced while still `UNPROVISIONED`, so the integration must set up with no Guard and no entities.

## Inputs for plan 4 (hardware baseline)

- Adapt `guard_enroll.py`. It checks for upstream's three Docker containers, which do not exist in this layout.
- Run spike S1 on the single-container layout, now also under OpenSSL 3. Confirm that the Guard's tunnel, WDM, time and pairing traffic reaches the gateway on container port 11095.
- The provisioning record is write-once (a second provision answers 409). Re-provisioning comes with the wizard.
- The OpenSSL decision is closed for the build. Reopen it only if S1 shows a regression (ADR 0004 says how to revert).

## Manual acceptance checklist for the Green

1. Merge the PR, wait for Publish, and make both GHCR packages public.
2. Add the repository, install the app, set *Advertised host*, turn on *Start on boot* and *Watchdog* on the Info tab (the Supervisor's default for Watchdog is off, so without it a crash is not recovered), and start it.
3. Open the app page and expect `UNPROVISIONED`, with no problems listed.
4. In Settings → Devices & services, expect a discovered "Secure Alarm Companion" once plan 3's integration is installed. Before that, the Supervisor log shows the discovery message.
5. The app log shows `waiting for the Guard to be provisioned` for each role, and no restarts.
