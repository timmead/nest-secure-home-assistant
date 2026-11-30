# Plan 1 (Foundation) — results and inputs for plans 2–4

Branch `foundation`. Decisions: `docs/decisions/0001-three-roles-one-container.md`, `docs/decisions/0002-amd64-build.md`.

## Outcome

- Upstream, OpenWeave and the four nestlabs dependencies are pinned by SHA in `upstream.lock`.
- The simulator runs upstream's real API against a fake gateway. The history events it produces are **synthetic**: they mirror upstream's decoder and are not a capture from a Guard.
- Contract fixtures are recorded in `contract/fixtures/` and guarded by a drift test.
- The amd64 image builds and passes `smoke.sh` (verified on an Intel Mac Mini). Upstream's published Dockerfile did not build at the pinned commits; six fixes were needed, all recorded in ADR 0002.
- **arm64 (the Home Assistant Green target) has not been verified yet.** Only the CI `ubuntu-24.04-arm` job can do that. It runs on a pull request and needs a public repo for the free runner.
- Three roles share one container using the `WYSE_LISTEN_PORT` patch, with `NET_ADMIN` and `/dev/net/tun` and no sysctls. Host port mapping:

  | Host port | Container port | Role |
  |---|---|---|
  | 11095 | 11098 | directory |
  | 11096 | 11095 | gateway |
  | 11097 | 11097 | pairing |

  The gateway must keep container port 11095 because tunnelled traffic arrives at the Guard's compiled-in port. This still needs confirmation on a real Guard (spike S1).

## Inputs for plan 2 (app packaging)

- Drop privileges per role. Directory and pairing need a non-root UID and an empty capability bounding set (upstream ran them `--cap-drop ALL --read-only`).
- Vendored OpenSSL 1.1.0e (end of life) is statically linked into a network-facing service. Decide how to handle it before any LAN exposure.
- `smoke.sh` should import the `openweave` Python package (`_WeaveDeviceMgr.so`).
- Add `.dockerignore`. Apply our patch before the first `./bootstrap` so the second one isn't needed.
- Pin GitHub Actions to SHAs. Run upstream's baseline tests with `--rootdir=.upstream`.
- Add a startup check that asserts the five service ULA suffixes, not an address count. Explain why ten addresses appear.
- Always set `WYSE_GATEWAY_PORT` explicitly.
- Cite a source for how the Supervisor handles `ports:` when the host and container ports differ.
- Update spec §5.1 port mapping to match ADR 0001.
- ADR 0001 has no copy-paste reproduction command for the single-container layout. Plan 2's s6 services become that.

## Inputs for plan 3 (integration MVP)

- Add fixtures for:
  - SSE frames (`state`, `arm_change`)
  - alarming, pre-alarm and `online: false` states
  - multiple users, and NFC tags
- The simulator should set SecurityArm field 4 (`expected_arm_time_ms`) during ARMING if a countdown entity is planned.
- Seed a second user whose name is distinct from upstream's fallback actor ("Owner", uid = Guard node id).
- History `kind` is `ARMED_*` for both "Arming started" and "Armed"; use the title or arm state to tell them apart.
- Simulator hardening:
  - stop a malformed command from killing the gateway thread
  - None-guard `stop()` and join the API thread
  - handle SIGTERM in `__main__`
  - pop a half-loaded upstream module from `sys.modules`
  - cap the delta list
- If CI flakes, raise `exit_delay_s` above 0.5 s.

## Inputs for plan 4 (hardware baseline)

- Reconcile the synthetic arm-event bytes and the method-4 ("Nest Tag") actor label with recordings from a real Guard (spikes S1 and S4).
- Upstream's simulated-Guard enrollment fails gateway CASE ("Certificate not trusted") in upstream's own layout too. Tunnel and pairing are verified only at the listening and ULA level.
