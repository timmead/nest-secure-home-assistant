# Tunnel keepalive fix (app 0.4.1, integration 0.1.4) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Commands from Home Assistant reach the Guard straight away. To get there:
- stop the tunnel server dropping the sleeping Guard's connection;
- record every tunnel event and every command timeout, with a timestamp and the TCP state, in a file that outlasts HA's log window;
- resend an arm/disarm once after a reconnect, but only when the Guard has not already acted on it.

**Architecture:**
- **Patch 0005:** a new gateway patch changes upstream's `MockTunnelServer.cpp` and `wyse_owner_service_v2.cpp`. The kernel keepalive idle time becomes longer than the Guard's own liveness interval. Timestamped `[sac-tunnel]` lines go to stdout and to a size-capped file. A command timeout logs the tunnel socket's `TCP_INFO`.
- **Diagnostics download:** the controller tells the gateway where that file is and adds it to the Guard logs zip.
- **Resend:** a Python wrapper in the Guard API process resends an arm/disarm once. It checks the Guard's arm-session counter first, so it never repeats a command the Guard already carried out. The integration waits long enough for this.

**Tech Stack:** C++ (OpenWeave at `OPENWEAVE_COMMIT` in `upstream.lock`, applied with `git apply` in the Dockerfile), Python 3.10 stdlib, pytest, Home Assistant integration (aiohttp).

**Spec:** none written; this plan carries the decisions.

**Evidence (2026-12-24):**
- **Drop rate:** Guard logs on 0.4.0 show 11 tunnel drops in 68 min (16:15–17:23 UTC). Each is `WTunlMgr: Tunnel status, reason 2, err 2104` (likely ECONNRESET), and the tunnel is back up in 5–10 s. On 0.3.x (pinned upstream 5da33b4) there was 1 drop in about 2 h.
- **When drops happen:** each one comes when the Guard writes after about 110 s of quiet. The Guard deep-sleeps when idle.
- **What upstream changed:** 89077bf (v1.1.5) added to `server/patches/MockTunnelServer.cpp`:
  - `con->EnableKeepAlive(kTunnelKeepAliveIntervalSec=20, kTunnelKeepAliveProbeCount=3)` in `HandleConnectionReceived`, and again after TunOpen;
  - `SetIdleTimeout(kPreTunnelIdleTimeoutMs=60000)` before TunOpen and `SetIdleTimeout(0)` after.

  A sleeping Guard that does not answer probes loses its tunnel after about 80 s of quiet.
- **Not confirmed app-side:** no app log so far covers a 2104 moment, so no `Connection ABORTED` line has been seen.
- **06:56 does not fit the same pattern.** The Guard's messages kept arriving over the existing tunnel and there was no tunnel reconnect, yet the app's replies and commands did not reach the Guard until it re-subscribed. Removing keepalive probes may not fix that stall. The `cmd-timeout` TCP_INFO line exists to tell these causes apart:
  - TCP backed off behind a sleeping Guard;
  - the route points at a stale connection;
  - the message was sent and delivered but not answered.

## Global Constraints

- **Never edit `.upstream/`.** Change upstream code only through patches in `app/secure_alarm_companion/patches/`.
- **Keep upstream's other v1.1.5 tunnel protections:** the 60 s pre-tunnel idle timeout, `SetIdleTimeout(0)` after TunOpen, `replaced-by-tunopen` eviction, and the too-many-connections eviction.
- **Keepalive:** keep `EnableKeepAlive`, but set `kTunnelKeepAliveIntervalSec = 300` (probe count stays 3). A live Guard writes at least every 120 s (its subscription liveness), so it is never probed; a dead one is still noticed. If OpenWeave's `EnableKeepAlive(interval, count)` at the pinned commit does not set the idle time (`TCP_KEEPIDLE`) from `interval`, stop and report.
- **Secrets:** no PIN, Entry Key, token or fabric secret in any log line or file. Tunnel lines carry only node ids, IP addresses and ports, connection pointers, error numbers, liveness values, TCP_INFO numbers and timestamps.
- **Log line format:** `[sac-tunnel] <UTC ISO-8601 with ms, e.g. 2026-12-24T17:05:03.136Z> <event> key=value ...`, one line.
  - Each line goes to stdout (then `fflush(stdout)`).
  - Each line is also appended to the file named by env `SAC_TUNNEL_LOG` when it is set.
  - When that file reaches 512 KiB, rename it to `<path>.1`, replacing any old one, and start a new file.
  - File errors are ignored.
- **Tunnel log file:** `state_dir / "sac-tunnel.log"`, exposed as `Layout.tunnel_log`.
- **Retry scope:**
  - only profile `0x235a0303` (arm/disarm);
  - only details `timeout`, `guard_not_connected`, `gateway_command_timeout`;
  - at most once, only after a new confirmed subscription is seen within 20 s;
  - only if the arm trait's session counter (`0x235a0303` `field_2`) has not changed since before the first send.
- **Versions:** app `0.4.1`; integration `0.1.4`. Lock Link (another stream) will take app 0.5.0; do not touch its files (`docs/superpowers/*lock-link*`).
- **Commits end with** the two attribution lines given in the controller's dispatch.

## Review Focus

1. **A real tunnel break (Guard power loss):** the stale connection must still be replaced when the Guard reconnects (`replaced-by-tunopen` stays), and a 300 s keepalive still reaps a dead peer. Covered by patch-content tests.
2. **A resend must never repeat a command the Guard carried out.** On 06:56 the Guard armed although its answer timed out; resending after a keypad disarm would re-arm it. Tests cover a counter change with matching mode (success, no resend) and with a different mode (first result, no resend).
3. **A resend never fires for a command the Guard answered** (accepted or rejected). Tests use `command_rejected` and `ok: true`.
4. **Bad state files don't raise:** a missing, empty or half-written `guard-wdm-state.json`, or a `read_status` that raises, must not break the request. Tests cover a missing file, invalid JSON and a raising reader.
5. **The integration must not give up before the API's worst case** (9 s + 20 s + 9 s). A test pins `COMMAND_TIMEOUT.total >= 45`.

---

### Task 1: Gateway patch 0005: long keepalive, timestamped tunnel log, TCP state on command timeout

**Files:**
- Create: `app/secure_alarm_companion/patches/0005-tunnel-keepalive.patch`, touching two files:
  - `openweave-src/src/test-apps/MockTunnelServer.cpp`;
  - `owner-service/wyse_owner_service_v2.cpp`.
- Modify: `app/secure_alarm_companion/Dockerfile`. In step 3c, after `0004-safe-settings-push.patch`, add `&& git apply /build/sac-patches/0005-tunnel-keepalive.patch`. It applies from `/build`, so paths keep their `openweave-src/` and `owner-service/` prefixes, like 0001. No re-bootstrap is needed (no `Makefile.am` change).
- Test: `tests/app/test_patches.py`

**Interfaces:**
- Consumes:
  - upstream `.upstream/server/patches/MockTunnelServer.cpp`, which the Dockerfile copies to `openweave-src/src/test-apps/`;
  - the gateway source after 0001 and 0004;
  - env `SAC_TUNNEL_LOG`, set by Task 2.
- Produces:
  - log events `conn-received`, `conn-closed`, `tun-open`, `route-install`, `evict`, `no-route`, `send-failed`, `cmd-timeout`;
  - C++ function `void SacTunnelLogCommandTimeout(uint64_t guardNodeId)`, defined in `MockTunnelServer.cpp` and declared and called in `wyse_owner_service_v2.cpp`.

- [ ] **Step 1: Write the failing tests.**
  - Add a fixture `gateway_0005(tmp_path)`. It copies the gateway source to `tmp_path/owner-service/wyse_owner_service_v2.cpp` and upstream `MockTunnelServer.cpp` to `tmp_path/openweave-src/src/test-apps/MockTunnelServer.cpp`. It applies 0001 (`--include=owner-service/*`), then 0004, then 0005, all from `tmp_path` like the Dockerfile. It returns `(tunnel_text, owner_text)`, and skips if upstream is not fetched.
  - Add these tests:

```python
PATCH_0005 = ROOT / "app/secure_alarm_companion/patches/0005-tunnel-keepalive.patch"
TUNNEL_SOURCE = UPSTREAM_SERVER / "patches/MockTunnelServer.cpp"

def test_upstream_tunnel_keepalive_is_20s():
    # guards the meaning of the next test
    assert "kTunnelKeepAliveIntervalSec = 20;" in TUNNEL_SOURCE.read_text()

def test_0005_keepalive_idle_outlasts_guard_liveness(gateway_0005):
    tunnel, _ = gateway_0005
    assert "kTunnelKeepAliveIntervalSec = 300;" in tunnel
    assert "kTunnelKeepAliveIntervalSec = 20;" not in tunnel

def test_0005_keeps_upstream_protections(gateway_0005):
    tunnel, _ = gateway_0005
    assert "SetIdleTimeout(kPreTunnelIdleTimeoutMs)" in tunnel
    assert "SetIdleTimeout(0)" in tunnel
    assert '"replaced-by-tunopen"' in tunnel
    assert '"too-many-connections-no-route"' in tunnel

def test_0005_logs_tunnel_events_with_time(gateway_0005):
    tunnel, _ = gateway_0005
    for event in ("conn-received", "conn-closed", "tun-open", "route-install",
                  "evict", "no-route", "send-failed", "cmd-timeout"):
        assert event in tunnel, event
    assert "[sac-tunnel]" in tunnel and "gmtime_r" in tunnel
    assert "SAC_TUNNEL_LOG" in tunnel and "TCP_INFO" in tunnel
    assert "liveness_timeout=" in tunnel

def test_0005_logs_tcp_state_on_command_timeout(gateway_0005):
    _, owner = gateway_0005
    body = owner.split("static void HandleGuardCommandTimeout(", 1)[1].split("\n}", 1)[0]
    assert "SacTunnelLogCommandTimeout(" in body

def test_0005_applied_in_dockerfile():
    d = DOCKERFILE.read_text()
    assert (d.index("0004-safe-settings-push.patch")
            < d.index("0005-tunnel-keepalive.patch")
            < d.index("/build/openweave-src/configure"))
```

- [ ] **Step 2: Run them, expect FAIL.** Run `python -m pytest tests/app/test_patches.py -k "0005 or keepalive" -v`. Expected: FAIL (patch missing).

- [ ] **Step 3: Write the patch.**
  - Build it in a scratch tree laid out like `/build` (`openweave-src/src/test-apps/`, `owner-service/` with 0001 and 0004 applied), edit, and `git diff`.
  - Start the file with a comment header in the style of `0001-listen-address.patch`: its purpose, the evidence in two lines, and the Apache-2.0 / OpenWeave derivation notice.

  **In `MockTunnelServer.cpp`:**
  - Add `#include <time.h>`, `<sys/socket.h>`, `<netinet/tcp.h>` (and `<sys/stat.h>`, `<stdio.h>` as needed).
  - Add a helper `static void SacTunLog(const char *fmt, ...)`. It prefixes `[sac-tunnel] <stamp> `, where the stamp comes from `clock_gettime(CLOCK_REALTIME)` + `gmtime_r` + `strftime` + ms. It prints to stdout with `fflush`, then appends to `getenv("SAC_TUNNEL_LOG")` with the 512 KiB rotate to `.1`, ignoring any file error.
  - Set `kTunnelKeepAliveIntervalSec = 300`. Verify OpenWeave's `TCPEndPoint::EnableKeepAlive` at the pinned commit sets `TCP_KEEPIDLE` from `interval`. Update the comments: the sleeping Guard does not answer probes, and it writes at least every 120 s.
  - Add these `SacTunLog` calls:

    | Where | Line |
    |---|---|
    | `HandleConnectionReceived` | `conn-received con=%p addr=%s` |
    | `HandleConnectionClosed` (both branches) | `conn-closed con=%p node=0x%016llx addr=%s err=%ld` |
    | TunOpenV2, after liveness is decoded | `tun-open con=%p node=0x%016llx liveness_strategy=%u liveness_timeout=%u` |
    | Where a route's `outgoingCon[...] = conn` is set | `route-install con=%p node=0x%016llx index=%d priority=%d` |
    | `EvictConnection` (replaces its printf) | `evict con=%p node=0x%016llx addr=%s reason=%s` |
    | Each "no route" / "no appropriate outgoing connection" branch | `no-route dst=%s` (`"?"` when no address is at hand) |
    | Both `SendTunneledMessage` calls, on error, before returning | `send-failed con=%p node=0x%016llx err=%ld` |

  - Define `void SacTunnelLogCommandTimeout(uint64_t guardNodeId)`. For each connection in `gTunServer.mConTable`, log one line: `cmd-timeout con=%p node=0x%016llx routed=%d state=%u unacked=%u retransmits=%u backoff=%u rto_us=%u last_data_recv_ms=%u last_ack_recv_ms=%u`.
    - `routed=1` marks the connection a valid route entry currently returns via `GetOutgoingConn`.
    - Get the socket fd through the connection's TCP endpoint if OpenWeave exposes it at the pinned commit. Otherwise scan fds 0–1023 for `SOCK_STREAM` sockets whose `getpeername` IP equals `con->PeerAddr`.
    - Use `getsockopt(fd, IPPROTO_TCP, TCP_INFO, ...)` for the numbers.
    - With no connections, log `cmd-timeout no-connections`.

  **In `wyse_owner_service_v2.cpp`:**
  - Declare `void SacTunnelLogCommandTimeout(uint64_t guardNodeId);` near `extern WeaveTunnelServer gTunServer;`.
  - Call it at the start of `HandleGuardCommandTimeout` with `gLiveState.guardNodeId`.

- [ ] **Step 4: Apply it in the Dockerfile** as described under Files, with a one-line comment naming 0005's purpose.

- [ ] **Step 5: Run tests, expect PASS.** Run `python -m pytest tests/app/test_patches.py -v`. Expected: all pass.

- [ ] **Step 6: Compile-check on the builder.** On the Mac Mini (see repo docs for the build command; remote PATH needs `/usr/local/bin`), build the image. Expected: it compiles; `app/tests/smoke.sh` and `app/tests/container.sh` both pass. Report the commands and outcome lines.

- [ ] **Step 7: Commit** with the message `fix(app): keepalive idle 300 s on the Guard's tunnel; timestamped tunnel log and TCP state on command timeout (patch 0005)`.

### Task 2: Tunnel log file: gateway env and Guard logs zip

**Files:**
- Modify: `app/secure_alarm_companion/controller/sac_controller/paths.py` (add `Layout.tunnel_log`), `roles.py` (the `gateway` branch of `role_env` sets `SAC_TUNNEL_LOG`), `guard_logs.py` (`build_zip` also adds `sac-tunnel.log` and `sac-tunnel.log.1` when they are regular files; never follow symlinks), the Diagnostics panel text in the page HTML (one phrase: the zip also holds the app's connection log)
- Test: `tests/app/test_roles.py`, `tests/app/test_guard_logs.py`, `tests/app/test_paths_options.py`

**Interfaces:**
- Produces: `Layout.tunnel_log -> Path` (`state_dir / "sac-tunnel.log"`); zip entries named `sac-tunnel.log` / `sac-tunnel.log.1`.

- [ ] **Step 1: Write the failing tests.**
  - `test_tunnel_log_path`: `layout.tunnel_log == layout.state_dir / "sac-tunnel.log"`.
  - `test_gateway_env_names_tunnel_log`: `role_env("gateway", ...)["SAC_TUNNEL_LOG"] == str(layout.tunnel_log)`, and the other roles have no `SAC_TUNNEL_LOG`.
  - `test_zip_includes_tunnel_logs`: write both files plus one BDX `.bin`; the zip names include `sac-tunnel.log`, `sac-tunnel.log.1` and the `.bin`.
  - `test_zip_skips_symlinked_tunnel_log`: `sac-tunnel.log` as a symlink to a file outside → not in the zip.
  - `test_zip_without_tunnel_logs`: unchanged behaviour (only `.bin`).
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** the four changes. The Guard-log file limit (`MAX_FILES`) still counts only `.bin` files.
- [ ] **Step 4: Run `python -m pytest tests -q`, expect PASS.**
- [ ] **Step 5: Commit** with the message `feat(app): keep the tunnel log in a file and include it in the Guard logs zip`.

### Task 3: Resend arm/disarm once after a reconnect, never twice; integration waits for it

**Files:**
- Create: `app/secure_alarm_companion/controller/sac_controller/command_retry.py`
- Modify:
  - `app/secure_alarm_companion/controller/sac_controller/api_launcher.py` (after `diag.install(api)`);
  - the contract simulator harness function `_install_app_wrappers` (find it under `tests/contract/`);
  - `custom_components/secure_alarm_companion/api.py` (`COMMAND_TIMEOUT`);
  - `custom_components/secure_alarm_companion/manifest.json` (`0.1.4`);
  - the integration changelog (where 0.1.3 was added).
- Test: `tests/app/test_command_retry.py`, plus the integration's api test file (find where timeouts are tested; else add `tests/integration/test_api_timeouts.py`).

**Interfaces:**
- Consumes:
  - upstream `dispatch_guard_command(command_file, result_file, *, profile_id, command_type, schema_version, args_tlv_hex, target_node_id=None, timeout_s=9.0) -> dict`;
  - the gateway state file `guard-wdm-state.json` in the same directory as `command_file` (keys `subscribed_at_utc: str`, `counter_sub_confirmed: bool`);
  - `api.guard_alarm.read_status(state_file, include_raw=True, allow_stale=True) -> dict`. Its `["security"]["0x235a0303"]["fields"]` has `field_1` (arm mode: 1 disarmed, 2 home, 3 away) and `field_2` (session counter that changes on every arm-state change). It may raise.
  - `diag.install(api)` already wraps `api.dispatch_guard_command` for logging.
- Produces:
  - `command_retry.wrap(dispatch, *, read_arm, wait_s: float = 20.0, poll_s: float = 0.25, clock=time.monotonic, sleep=time.sleep, write=<stderr line writer>) -> Callable[..., dict]`. Here `read_arm(state_file: Path) -> tuple[int, int] | None` returns `(mode, counter)` or `None`.
  - `command_retry.install(api, **kw) -> None`. It is idempotent, marks the wrapper with `__sac_retry__ = True`, and builds `read_arm` from `api.guard_alarm.read_status`.
  - `command_retry.requested_mode(args_tlv_hex: str) -> int | None`. It parses the leading `15 24 01 <mode>` (structure, context tag 1, uint8) and returns `None` otherwise.

- [ ] **Step 1: Write the failing tests** in `tests/app/test_command_retry.py`.
  - **Fakes:**
    - a fake dispatch that records calls and returns queued results;
    - a fake `read_arm` that returns queued or scripted `(mode, counter)` values;
    - a fake `sleep` that advances a fake clock and, at chosen times, rewrites the state file and/or changes what `read_arm` returns.
  - **Files and call:** `command_file = tmp_path / "guard-command.json"`, state at `tmp_path / "guard-wdm-state.json"`. Call the wrapper as upstream does, with arm-away args: `wrapped(command_file, result_file, profile_id="0x235a0303", command_type=1, schema_version=5, args_tlv_hex="15240103...")`.
  - **Tests:**
    - `test_success_is_not_retried`: an accepted result gives 1 call.
    - `test_rejection_is_not_retried`: `command_rejected` gives 1 call.
    - `test_timeout_then_resubscribe_resends_once`:
      - before: state `A`/confirmed, arm `(1, 28)`;
      - first result: `timeout`;
      - at t=6: state `B`/confirmed, arm still `(1, 28)`;
      - second result: accepted;
      - expect 2 calls, the accepted result, and a written line containing `retry after reconnect`.
    - `test_guard_acted_and_mode_matches_returns_success`: after the timeout, arm becomes `(3, 29)` (requested away). Expect no resend and `ok: True` with detail `confirmed_by_state`, plus a written line containing `confirmed by state`.
    - `test_guard_acted_mode_differs_no_resend`: after the timeout, arm becomes `(1, 30)` (the user disarmed at the keypad). Expect no resend and the first (timeout) result.
    - `test_resubscribe_not_yet_confirmed_waits`: confirmation arrives at t=8; the resend happens only after t=8.
    - `test_timeout_without_reconnect_returns_first_result`: expect 1 call, fake time ≥ 20 s and < 21 s, and the timeout result.
    - `test_other_profiles_are_not_retried`: `0x235a0307` with a timeout gives 1 call.
    - `test_each_retryable_detail`: parametrize `timeout`, `guard_not_connected`, `gateway_command_timeout`.
    - `test_unreadable_state_or_arm_does_not_raise`: a missing state file, invalid JSON, and `read_arm` returning `None` (`install`'s reader catches exceptions from `read_status`). Expect no exception, and no resend when the counter before the send is unknown.
    - `test_requested_mode`: `"15240103..."` gives 3, `"15240101"` gives 1, `"18"` gives None.
    - `test_install_is_idempotent_and_wraps_diag`: use a fake `api` object. Run `diag.install(api)`, then `command_retry.install(api)` twice. `api.dispatch_guard_command.__sac_retry__` is True, and its `__wrapped__` is diag's logged wrapper.
- [ ] **Step 2: Run, expect FAIL** (ImportError).
- [ ] **Step 3: Implement `command_retry.py`.** Before dispatching, read `before_sub = (subscribed_at_utc, counter_sub_confirmed)` (or `None`) and `before_arm = read_arm(state_file)`. After a retryable failure on `0x235a0303`, poll every `poll_s` until `start + wait_s`:
  - **Counter moved and mode matches:** if `read_arm` gives a counter different from `before_arm`'s and its mode equals `requested_mode(args)`, write `[sac-api] guard command confirmed by state profile=<id>` and return the first result with `ok=True, detail="confirmed_by_state"`.
  - **Counter moved, mode differs:** return the first result.
  - **New confirmed subscription:** if there is one (`counter_sub_confirmed` true and `subscribed_at_utc` different from `before_sub`), re-read the arm state. Resend once, writing `[sac-api] guard command retry after reconnect profile=<id>`, only if `before_arm` was known and the counter is unchanged; return the resend's result.
  - **Deadline:** return the first result.

  The state path is `Path(command_file).parent / "guard-wdm-state.json"`, where `command_file` is positional arg 0 or kwarg `command_file`.
- [ ] **Step 4: Install it.** In `api_launcher.py`, call `command_retry.install(api)` right after `diag.install(api)`. Do the same in the contract harness's `_install_app_wrappers`.
- [ ] **Step 5: Integration timeout.**
  - Set `COMMAND_TIMEOUT = aiohttp.ClientTimeout(total=45)`, with the comment `# upstream waits up to 9 s; the app may wait 20 s for a reconnect and resend once`.
  - Add `test_command_timeout_covers_one_resend`, asserting `COMMAND_TIMEOUT.total >= 45`.
  - Set the manifest to `0.1.4`. Add a changelog entry: arm and disarm wait up to 45 s, so a resend after the Guard reconnects can finish.
- [ ] **Step 6: Run both suites, expect PASS:** `python -m pytest tests -q` (root), and the integration suite as run in this repo.
- [ ] **Step 7: Commit** with the message `feat: resend arm/disarm once after the Guard reconnects unless it already acted; integration waits 45 s (0.1.4)`.

### Task 4: Release app 0.4.1

**Files:**
- Modify:
  - `app/secure_alarm_companion/config.yaml` (`version: "0.4.1"`);
  - every other place `a5b42fd` bumped to 0.4.0 (`git show a5b42fd --stat`);
  - `app/secure_alarm_companion/CHANGELOG.md`.

- [ ] **Step 1:** Update the version-assertion test first and see it fail; then bump and see it pass.
- [ ] **Step 2:** Add a CHANGELOG `0.4.1` entry, in plain language:
  - Fixed: Home Assistant commands sometimes took 30 s or more, or failed. Upstream v1.1.5 made the app drop the Guard's connection after about 80 s of quiet, because the sleeping Guard does not answer connection checks. Those checks now wait 5 minutes, longer than the Guard ever stays quiet.
  - Arm and disarm are resent once if the Guard reconnects while a command is in flight, unless the Guard already acted on it.
  - The app keeps a timestamped log of the Guard's connection (`[sac-tunnel]`). It is in the app log and in the Guard logs zip on the app page.
- [ ] **Step 3:** Run `python -m pytest tests -q`. Expected: all pass, including `test_changelog.py`.
- [ ] **Step 4: Commit** with the message `release: app 0.4.1`.

## Hardware checkpoint (after merge, run by the user)

1. Update the app (0.4.1) and integration (0.1.4) in HACS, restart HA, and check live data returns.
2. Over at least an hour, arm and disarm from HA several times, some after 5+ minutes of quiet. Each should respond within about 2 s. Note the time of any slow one.
3. At the end, arm/disarm once at the keypad (this makes the Guard upload its logs), wait a minute, and download the Guard logs zip (it now includes `sac-tunnel.log`).
4. Expected results:
   - **Guard logs:** no `Tunnel status, reason 2` lines after the update.
   - **`sac-tunnel.log`:** after the first `tun-open` there is no `conn-closed` or `evict` for that connection and no new `tun-open`. The pre-tunnel reaper may log a `conn-received` + `conn-closed` pair while the Guard connects, and one TunOpen may log several `route-install` lines; both are fine.
   - **The fix's premise:** the `tun-open` line's `liveness_timeout` is well under 300 s and `liveness_strategy` is not "none". If not, the 300 s keepalive can still probe a live, sleeping Guard; report it.
   - **App log:** search for `guard command retry after reconnect` and `confirmed by state`. Treat any hit like a slow command: note its time and the matching `cmd-timeout` lines.
   - **If a command was slow:** its `cmd-timeout` lines show which of the three stall causes it was.
   - **Limit of the test:** one hour tells 0.4.1 from 0.4.0 (11 drops in 68 min). It cannot tell it from the 0.3.x residual (about 1 drop in 2 h), which may be the separate 06:56-type stall.
