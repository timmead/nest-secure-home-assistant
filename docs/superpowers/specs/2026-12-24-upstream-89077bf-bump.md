# Upstream bump 5da33b4 → 89077bf: findings and decisions

Upstream: osahum/nest-secure-resurrection. Pinned at 5da33b4; target 89077bf2130c207f527eb2ce574842792f24dbe2 (v1.1.2–v1.1.5, 2026-12-05 to 2026-12-2x). Plan: `docs/superpowers/plans/2026-12-24-plan-4b2-upstream-89077bf.md`.

## Decisions

1. **Patch layer.** Drop 0002 (upstream has the identical `unixepoch` fix) and 0003 (upstream's openweave patch adds `ConnectDirectWithAccessToken`; we lose only our extra `!mUseAccessToken` guard, accepted). Keep `mock-device-tunnel-server.patch` and 0001 (both apply cleanly in a full-tree dry run; do not also run upstream's Makefile.am one-liner). Re-derive 0004 on 89077bf.
2. **0004 on N parts.** Keep: the allowlist (`sac_push_traits`) and `PushTraitAllowed` gates on every trait the service builder writes (same 15 IDs as before), no settings notify before the Guard's SubscribeResponse, `phase`/`complete`/`traits` in the live state, `ResponseTimeout = 30000U`. Change: the push chain walks parts 1..`GetServiceSettingsPartCount(cfg)`, skips empty parts, advances only on a Common success ack, and sets `complete` on the last non-empty part. Phases are `update-p<N>` and `update-p<N>-timeout`.
3. **Controller ACK wait.** `ACK_WAIT_S = 150` (location and chimes stages can span 1 + ceil(detects/4) parts).
4. **Master Passcode gate on user changes (upstream 3b2fa17).** The app turns it off (`ctx.verify_master_pin` always allows). The API token is held only by Home Assistant, and the integration's codeless service user must create, replace and delete its own user without knowing the owner's passcode. The shared wrong-PIN limiter (5 wrong PINs in 15 minutes locks API disarm for 15 minutes, 429 `PIN_LOCKED_OUT`) stays on; the integration explains it.
5. **New upstream routes.** Block `/`, `/setup`, `/api/v1/setup/*`, `/api/v1/homekit/*`, `/api/v1/pairing-qr` (plus the existing ghome block). Construct the context with `homekit_enabled=False`. Do not add pyscard, HAP-python or pip to the image.
6. **SSE keepalive.** The Guard API role runs with `NSR_SSE_KEEPALIVE_SEC=15` (upstream default became 50); the integration's stream read timeout rises from 45 s to 150 s.
7. **command_compat.py** is removed: upstream sends actor method 5 itself, and the compat regex only matches method 4, so it would be silently inert. `diag.py` logging stays.
8. **Out of scope:** HomeKit bridge, upstream setup portal, USB NFC enrolment (needs pcscd), Detect calibration UX, porting upstream tools.

---

# Upstream 5da33b4 -> 89077bf: gateway/build findings

Evidence is from `git -C .upstream diff 5da33b4 89077bf` and `git show 89077bf:<path>`. Paths below are upstream paths. Reproduce the owner-service diff with `git -C .upstream diff 5da33b4 89077bf -- server/owner-service/wyse_owner_service_v2.cpp`. Line numbers for "new" refer to 89077bf `server/owner-service/wyse_owner_service_v2.cpp`.

## 1. openweave-core.patch: 0003 can be dropped entirely

Upstream 89077bf `server/patches/openweave-core.patch` now adds all of the following:
- `WeaveDeviceManager.cpp` (patch lines 1-62): a `ConnectDevice(deviceId, addr, accessToken, len, appReqState, onComplete, onError, bool direct)` overload. The old 7-arg overload forwards to it with `direct=false`. When `direct` is true it validates the arguments and calls `StartConnectDevice(...)` instead of `InitiateConnection()`.
- `WeaveDeviceManager.h`: declares that overload.
- `WeaveDeviceManager-ScriptBinding.cpp`: the extern declaration plus the definition of `nl_Weave_DeviceManager_ConnectDirect_AccessToken`.
- `WeaveDeviceMgr.py` (patch lines ~119-160): `ConnectDirectWithAccessToken(self, deviceId, deviceAddr, accessToken)`, plus argtypes/restype for `nl_Weave_DeviceManager_ConnectDirect_AccessToken`.

Our 0003 adds the same function, binding and method names. These are exactly the names smoke.sh looks for: the `ConnectDirectWithAccessToken` method and the `nl_Weave_DeviceManager_ConnectDirect_AccessToken` symbol. smoke.sh has no `grep` for them by name, but it asserts `ConnectDirectWithAccessToken` is in `called`, and that every `_dmLib.nl_*` symbol bound in WeaveDeviceMgr.py exists in the .so.

Semantic differences, all minor:
- Ours also rejects the call when `!mUseAccessToken`, with the comment "must use CASE with the access token, never fall back to an unauthenticated session". Upstream does not check `mUseAccessToken`.
- Python error message text differs only.
- `ConnectDevice` already sets `mUseAccessToken`/token state later in the function in both versions. Upstream's guard is just null/len/node-id/address checks.
- Applying 0003 on top of 89077bf's patch would double-define the overload and fail, as the dry run showed.

Recommendation: delete 0003, and accept losing the `!mUseAccessToken` check. If the user wants it kept as hardening, re-create a tiny patch that only adds that condition to the validation line. That is optional and not required for function.

Other new content in the upstream openweave patch:
- `src/device-manager/python/openweave/WeaveTLV.py`: the `collections.abc` import fix (try/except on `collections.abc`, then `from collections import OrderedDict`). This replaces our Dockerfile `sed` on `/opt/nest-guard-enrollment/openweave/WeaveTLV.py`. The sed is idempotent-fragile: upstream's new text is `from collections import OrderedDict` followed by `try: from collections.abc import Mapping, Sequence`. Our `sed` pattern `^from collections import Mapping, Sequence, OrderedDict$` will no longer match, which is harmless, but our `grep -q '^from collections.abc import Mapping, Sequence$'` would FAIL because upstream's line is indented inside the `try:`. So the sed step and its grep assertion must be removed, or the assertion changed to `grep -q 'collections.abc' ...`.
- `src/lib/core/WeaveConfig.h`: `WEAVE_CONFIG_DEVICE_MGR_DEMAND_ENABLE_UDP` default 0 -> 1 (UDP Detect enrollment on 11095).
- `src/test-apps/TestWeaveTunnelServer.h`: adds `HandleTunnelAcceptError`, `HasRouteForConnection` and `EvictConnection` declarations. These are needed by the new MockTunnelServer.cpp (section 4).
- All other upstream hunks (ExchangeContext, WeaveConnection, ExchangeMgr, FabricState, MessageLayer, SecurityMgr, CASEOptions, Makefile.am, MockPairingServer, ToolCommon*) are unchanged in content. The dry run confirms the patch applies.

## 2. GuardEnrollment.cpp: 0002 can be dropped

Upstream `server/patches/GuardEnrollment.cpp` now has exactly the substitution in our 0002. `coalesce(bound_at,unixepoch())` becomes `coalesce(bound_at,CAST(strftime('%s','now') AS INTEGER))`, and `expires_at>unixepoch()` becomes `expires_at>CAST(strftime('%s','now') AS INTEGER)`.

The upstream diff is character-identical to our patch's `+` lines. Delete 0002. smoke.sh's `grep -aq "unixepoch()"` check remains valid and must still pass (it will, since the text is gone from the binary). Note that `strings` of the binary may still contain "unixepoch" without the parentheses elsewhere; the check greps only for `unixepoch()`, so that is fine.

## 3. wyse_owner_service_v2.cpp: behavioural changes (357-line diff, two upstream commits 64da9aa and 704557c)

There are no new `getenv` names in the C++ (diffed the sets; empty diff). The command-line options are unchanged. There are no BDX, keepalive or command-handling changes in the C++. Every change is listed below.

A. New `latestTraitPackets` map (`WdmLiveState` and `DetectWdmState`), a new `ExtractWdmDataTraitKeys()` and `WriteLatestTraitPacketsJson()`. The live-state JSON (`WYSE_WDM_STATE_PATH`) gets a new key `latest_trait_packets` (guard top level, and per detect). It is cleared on re-subscribe and filled from `recent_deltas` ingestion. This is additive JSON. Our controller and settings_push.py do not need to change, but `wyse_guard_api.py` upstream now reads it. State file size grows.

B. Placement-aware Detect settings, in `BuildDetectSettingsNotification` (new lines ~1877-1950):
 - `effectiveMotionEnabled` = WALL (`majorFixtureType==3`) always true; WINDOW (`==2`) always false; DOOR uses `dcfg.motionEnabled`.
 - 0x235a020b (AmbientMotion) uses `effectiveMotionEnabled && cfg.motionDetectionEnabled`.
 - 0x235a0211 (quiet open) is forced false for WALL (`(majorFixtureType != 3U) && quietOpenEnabled && bypassFeatureEnabled`).
 - 0x235a020f (pathlight brightness) is forced to 1 for WINDOW, otherwise 1-4 clamped with default 2.
 - The same `effectiveMotionEnabled` is used in the Guard's security-intrusion rule table (0x235a0212 rules, part 2): `detHomeMotion`/`detAwayMotion` use it, and the open-door/window rules are skipped for WALL.
 - 0x235a2103/0204 in the Detect notify: gating by `part == 0||3` and `part == 1||3` is unchanged.
 - `BuildDetectSettingsNotification` is NOT gated by `sac_push_traits` in 0004 (it never was). `PushSettingsToDetect` (new line ~3389) is called from the reload timer on every settings reload, regardless of the allowlist (pre-existing behaviour, unchanged by upstream).

C. Settings notification split is now N parts. New `kDetectsPerSettingsPart = 4` and `GetServiceSettingsPartCount(cfg)` (new lines ~1958-1972). It returns 3 when there are <=4 distinct non-zero detect nodeIds, else `3 + ceil((n-4)/4)`. It depends only on detect count, not on the allowlist. `BuildServiceSettingsNotification(..., part)` (line 1974) now has these parts. Part 0 = everything, for compatibility with callers, and loops all peers.
 - Part 1 (`part==0||1`, line 2007): 0x1d ApplicationKeys, 0x0e01 users, 0x0d02 schedule, 0x1301 peers/detects, 0x0e0f NFC tokens, 0x1103 timezone, 0x1401 setup, 0x235a0304 arm, 0x235a0302 alarming, 0x235a020b ambient motion. This is unchanged from before.
 - Part 2 (`part==0||2`, line 2356): 0x235a0212 intrusion and its rules. This is unchanged except for the placement-aware motion/open-rule changes.
 - Part 3 (`part==0||3`, line 2456) is now only the Guard-level traits: 0x235a030c, 0x235a0802, and 0x235a2103 (when `whereAnnotationId>=0`).
 - Part >= 3 (`part==0||part>=3`, line 2525): per-Detect traits, a window of `[peerStart, peerEnd)` = `(part-3)*4 ... +4` over the sorted `activePeerIds` set. For each peer in the window it writes `WriteDetectLocatedSettingsTrait` (0x235a2103 with the peer resource id) and 0x235a0250 SecurityChimeSettingsTrait. So part 3 = guard 030c/0802/2103 plus detects 0-3; part 4 = detects 4-7; part 5 = detects 8-11.
 - Before, the old part 1 block ("part==0||part==1" second block) carried 030c/0802/2103 plus ALL detects' 2103/0250. That is the "too big" notify the upstream commit message calls out.
 - A part 3+ can come out empty (e.g. a Guard with no detects and no 2103 set); callers must handle `traitCountOut==0`.

D. Part sequencing is by ACK chain, as before. `HandleWdmInboundSubNotifyAck` (initial on-subscribe notify) and `HandleWdmSettingsPushAck` (update push) now loop `while part < GetServiceSettingsPartCount(cfg)`. After any ack they increment the part, build it, and send it on the same exchange (initial) or a new exchange (push). They do not check ack success before sending the next part. Phase names are `initial-p%d` and `update-p%d` (`phaseBuf`), where before they were `initial-p1/p2` and `update-p1/p2`. `RecordSettingsAckStatus` keeps its original signature (no `lastPart`). `ResponseTimeout` is still 5000 ms on the follow-on parts. Build failure now prints "build FAILED err=...", and error values now come from `buildErr` (added in 3 places, plus `WEAVE_ERROR_NO_MEMORY` when `PacketBuffer::New()` fails).
 - Part 2+ is only triggered by the ack of the previous part. The reload timer (`CheckSettingsReloadTimer`, new ~line 3455-3500) still sends only part 1 of the update push; the ack chain (above) sends the rest.
 - `gPendingPushPart` is the global that tracks the current part.

E. Initial-notify-on-subscribe is STILL present upstream (new ~lines 3955-4010, `HandleWdmMessage`): on the Guard's SubscribeRequest the gateway builds part 1, sends it with `ec->ResponseTimeout = 5000`, and only sends the SubscribeResponse (via `SendSubscribeResponseAndLaunchCounter`) from `HandleWdmInboundSubNotifyAck/Timeout`. This is exactly the behaviour our 0004 removes, so 0004's subscribe-path hunk is still needed. Upstream's change here is only logging/`buildErr`.

F. Dropped/unchanged: no changes to command handling (arm/disarm/panic), BDX, keepalive, `SendSubscribeResponseAndLaunchCounter`, or `PushTraitAllowed`-relevant helpers (those are ours only).

### How to redo 0004 on 89077bf

The dry run failed at about line 2294 (`0x235a0212` context moved and the `part==1` second-block hunk, `if (part == 0 || part == 1)` before 030c, now says `part == 0 || part == 3`, so that hunk's context no longer matches). Most hunks still apply. They are listed here with the action for each.

Still correct, keep as-is except for new context:
1. `WdmLiveState`: add `settingsPhase`, `settingsComplete`, `settingsTraits`. The struct is unchanged upstream apart from `latestTraitPackets` being added nearby, so re-diff for the context.
2. `GuardSettingsConfig`: add `pushTraitsSpec`, `pushTraitsRestricted`, `pushTraits`.
3. `WriteWdmLiveStateJson`: write `phase`, `complete`, `traits` in `settings_push`. No functional change, but the surrounding context shifted (upstream added `latest_trait_packets` just before `recent_deltas`).
4. `ParsePushTraits`, `PushTraitAllowed`, `PushTraitsForState` helpers and the `LoadGuardSettings` hook for `sac_push_traits`. Unchanged and needed.
5. All the `PushTraitAllowed(cfg, 0x...U)` wrappers in part 1 (0x1d, 0x0e01, 0x0d02, 0x1301, 0x0e0f, 0x1103, 0x1401, 0x235a0304, 0x235a0302, 0x235a020b) and part 2 (0x235a0212). The code is unchanged upstream, so these should re-apply, but the line numbers have moved by about +150.

Needs rework:
6. The second block (030c, 0802, 2103): the gate lines are identical (`PushTraitAllowed(cfg, 0x235a030cU)`, `...0802U`, and `cfg.whereAnnotationId >= 0 && PushTraitAllowed(cfg, 0x235a2103U)`). But the enclosing condition is now `part == 0 || part == 3`, so the hunk context must be regenerated.
7. The per-Detect loop is now inside `if (part == 0 || part >= 3)` with `peerStart`/`peerEnd` and a `continue` for peers outside the window. Gate both `WriteDetectLocatedSettingsTrait` (0x235a2103) and the chime block (0x235a0250). IDs are unchanged, so the tests' extracted IDs (0x235a2103, 0x235a0250) still appear. Add the gate inside the loop body, after the `continue`.

Superseded or must change:
8. The Guard-subscribe hunk (`HandleWdmMessage`, `SendSubscribeResponseAndLaunchCounter`): still needed, but the context is different (upstream added `buildErr`, `notifLen` and the FAILED branch). Re-do the removal: delete the whole "GuardSettingsConfig cfg ... if (hasCfg && cfg.valid && ec) {...}" block, and call `SendSubscribeResponseAndLaunchCounter(ec)` at once. Also delete `HandleWdmInboundSubNotifyAck`/`...Timeout` as before. Note that `gPendingInboundSub.pendingCfg/pendingVer/notifyPart` become unused.
9. `RecordSettingsAckStatus(..., phase, bool lastPart)`: keep our added `lastPart` param. Upstream passes `phase` as `phaseBuf` now, which is fine since we do the same.
10. The push chain (`SendSettingsPushPart`, `BuildSettingsPushPart`, `HandleWdmSettingsPushAck`, `HandleWdmSettingsPushTimeout`, reload-timer part-1 loop) must be generalised from 2 to N parts:
 - `BuildSettingsPushPart(part, traitCount)` is unchanged.
 - In the reload timer, loop `for (part = 1; part <= totalParts; ++part)` where `totalParts = GetServiceSettingsPartCount(cfg)`. Skip empty (`traitCount == 0`) parts, and send the first non-empty one. If all are empty, send nothing.
 - In `HandleWdmSettingsPushAck`: if `profileId==0 && msgType==1 && payload>=6 && status==0/0`, then look ahead `for (n = ackedPart+1; n <= totalParts; ++n)`, build each, skip empties, and keep the first non-empty `pNext` for sending. `lastPart` = no non-empty later part exists (equivalently `ackedPart == totalParts` or all later builds are empty). Free the unused buffers of any empty ones. Do not send anything on a non-success ack.
 - Set `gPendingPushPart = n` in `SendSettingsPushPart`. Phase string must be `update-p%d` (matching upstream's format). Our controller only checks `phase.endswith("-timeout")`, so `update-p%d-timeout` is fine.
 - `HandleWdmSettingsPushTimeout`: record `"update-p%d-timeout"` with 0xffffffff/0xffff and complete=false, using a `snprintf` buffer.
 - Keep `ResponseTimeout = 30000U` in `SendSettingsPushPart` (upstream still uses 5000 on its follow-on parts, and 5000 on part 1; ours is deliberately different; keep ours).
 - `GetServiceSettingsPartCount` is already upstream and static; call it from the push ack. It needs `#include <set>` (already included for 0004's `std::set<uint32_t>`).
11. The old `gPendingPushCfg` globals: upstream keeps them, so keep ours.

Gating checklist: every trait ID written in `BuildServiceSettingsNotification` must have `PushTraitAllowed(cfg, 0x...U)`. In the 89077bf service builder these are:
- 0x0000001d, 0x00000e01, 0x00000d02, 0x00001301, 0x00000e0f, 0x00001103, 0x00001401, 0x235a0304, 0x235a0302, 0x235a020b (part 1)
- 0x235a0212 (part 2)
- 0x235a030c, 0x235a0802, 0x235a2103 (guard, part 3), and per-detect 0x235a2103 and 0x235a0250 (part >= 3)
The ID set is the same as in 5da33b4; nothing new was added. Our tests extract `PushTraitAllowed(cfg, 0x...U)` IDs from the patch, so they should be fine if the above are all wrapped. Check that nothing else writes a trait. `WriteEmptyDictServiceTrait` calls for 0x0d02/0x1301/0x0e0f must stay inside their gate (they are in the existing blocks). 0x0e01 is only written when `!activeUsers.empty()`.

### ACK_WAIT_S (settings_push.py:58)

Per-stage part count under the new split (stages from settings_push.py:30-55 all include the core traits, which sit in part 1):
- setup_complete / app_keys / passcodes: 1 non-empty part (part 1).
- time_zone / arm_settings / alarm_settings / motion / detects / nest_tags: 1 part. 0x1301 and 0x0e0f are in part 1.
- intrusion (0212): part 1 + part 2 = 2 parts.
- security_030c: part 1 + part 3 = 2 parts (part 2 empty, skipped).
- location (2103): part 1 + part 3 (guard + detects 0-3); with more than 4 detects, parts 4 and 5 as well.
- chimes (0250): part 1 + part 3 (+4, +5 for more than 4 detects).

So the typical worst case is still 2 parts, which fits the current 75 s (2 x 30 s timeout + margin). A timeout on any part returns at once as `-timeout` (our verdict logic), so the deadline is only reached when parts are slow but acking. With more than 4 Detects, the location/chimes stages can have up to 1 + ceil(n/4) non-empty parts. For 12 detects that is 4 parts, which is 120 s of worst-case acks. Recommendation: change `ACK_WAIT_S` to a function of the part count (`30 * parts + 15`), or set it to a flat 150. If the controller can see the detect count, compute `parts = 1 + (2 if stage in (location, chimes) and n_detects>4 ... )`. Otherwise just raise to 150. A flat value is the simplest and safe, because it is only a ceiling. Also update the comment ("a stage can have two parts").

Also note the "complete" semantics still work: `complete` is true only on the last non-empty part's Common success ack, so the controller waits through intermediate acks (ack OK, `complete` false).

## 4. MockTunnelServer.cpp: no conflict with our patches

Upstream adds TCP keepalive (20 s x 3 probes) via `con->EnableKeepAlive`, a 60 s pre-tunnel idle timeout, eviction of stale connections (`EvictConnection`, `HasRouteForConnection`, `HandleTunnelAcceptError` for `WEAVE_ERROR_TOO_MANY_CONNECTIONS`) and eviction of an older connection with the same `PeerNodeId` on TunOpenV2 (`replaced-by-tunopen`). It sets the idle timeout to 0 on active tunnels.

Our `mock-device-tunnel-server.patch` only touches `src/test-apps/Makefile.am` (adds MockTunnelServer.cpp to `mock_device_SOURCES`), and 0001 touches the listen address in owner-service and openweave-src. The dry run showed both apply. No overlap.

Dependency: the new MockTunnelServer.cpp calls `WeaveTunnelServer::HandleTunnelAcceptError` etc., declared in `TestWeaveTunnelServer.h`, which is added by the new upstream openweave-core.patch. The upstream patch applies first in our Dockerfile, so ordering is fine. `WeaveConnection::EnableKeepAlive` and `SetIdleTimeout` must exist in the pinned OpenWeave (e3c8ca3); they are in openweave-core. That's not verified by building. A real build is needed to confirm.

Behavioural note: keepalive uses kernel TCP keepalive, which fits our container with `ip`/sysctl defaults. No env var or capability needed.

## 5. server/Dockerfile changes vs ours (app/secure_alarm_companion/Dockerfile)

Builder stage:
- Upstream added `python-is-python3` and `libtext-template-perl` to apt. Ours already has both.
- Upstream adds, after `git apply openweave-core.patch`, a python one-liner that inserts `MockTunnelServer.cpp \` before `GuardEnrollment.cpp` in `src/test-apps/Makefile.am`. We do that with `mock-device-tunnel-server.patch`; it still applies, so keep ours. Do not also run upstream's python step, or MockTunnelServer.cpp would be listed twice.
- Upstream configure step now runs `make .local-version` first, then makes `third_party`, `src/lib/support`, `src/include`, `src/warm`, `src/ble`, `src/system`, `src/inet`, `src/lib`, `src/tools/weave`, `src/device-manager/python` (we have `device-manager/python`), then `src/test-apps` with `libWeaveTestCommon.a libMockBlePlatformDelegate.a libMockBleApplicationDelegate.a mock_device-*.o`. Ours already matches except that it lacks the explicit `src/warm`, `src/ble`, `src/system` and `src/inet` makes. Recommended edit: add `&& make -j"$(nproc)" -C src/warm && make -j"$(nproc)" -C src/ble && make -j"$(nproc)" -C src/system && make -j"$(nproc)" -C src/inet` before `src/lib`, to mirror upstream (their dependency order may matter on a clean build). Also upstream runs `make .local-version` after `third_party`; ours runs it after, which matches.

Runtime stage (upstream additions, with our decision):
- `libpcsclite1 python3-pyscard python3-pip` plus `pip3 install HAP-python[QRCode]` (and import check): for NFC tag (`nest_tag_pcsc.py`) and HomeKit bridge (`wyse_homekit.py`). I tested `import wyse_guard_api` with plain system Python without those libs: it works, because pyhap/smartcard imports are lazy. So they are optional. Do NOT add them unless we want HomeKit/NFC; our app does not run `wyse_guard_api`'s setup portal anyway. Keep the image lean.
- `python3-six`: already in ours. `openssl`, `tzdata`, `ca-certificates`: ours has openssl and tzdata. `ca-certificates` is not in ours; add only if something needs outbound TLS.
- `/opt/nest-guard-enrollment/openweave.pth` (`echo /opt/openweave-python > /usr/lib/python3/dist-packages/openweave.pth`): not needed for us. We copy the package to `/opt/nest-guard-enrollment/openweave` and scripts put that dir on `sys.path`, and smoke.sh imports with `PYTHONPATH=/opt/nest-guard-enrollment`.
- Copying `owner-service/*.py`: already done (`/opt/sac/upstream/owner-service`). New files `nsr_role_runner.py`, `nsr_setup.py`, `wyse_setup_ui.py`, `wyse_homekit.py`, `nest_tag_pcsc.py`, `nsr_pair_qr.py` are copied automatically by the `*.py` glob. `wyse_guard_api` imports them at top level, so keep the glob rather than a file list.
- Their final build-time check: `python3 -c "... assert any(hasattr(c.cell_contents,'ConnectDirectWithAccessToken') ...); hasattr(lib,'nl_Weave_DeviceManager_ConnectDirect_AccessToken')"`. Ours is equivalent in smoke.sh; optionally add the same one-liner as a RUN in the final stage so a broken build fails at `docker build` rather than in smoke.sh.
- `WeaveTLV.py` collections.abc: now done by the upstream openweave patch. REMOVE our `sed -i ... WeaveTLV.py && grep -q '^from collections.abc import Mapping, Sequence$'` RUN step (the grep would fail on the new indented text). If you want a check, use `python3 -c "import sys; sys.path.insert(0,'/opt/nest-guard-enrollment'); from openweave import WeaveTLV"` (smoke.sh already imports `WeaveTLV` indirectly via `WdmClient`).
- Step 3b in ours (apply 0003) and 3d (apply 0002) must be deleted. Keep `mock-device-tunnel-server.patch`, 0001, and 0004 (re-done).
- Dockerfile ordering: 0004 must still be applied from `/build` after 0001. 0001 applies cleanly to 89077bf.

Concrete edits to our Dockerfile:
1. Remove the `git apply /build/sac-patches/0003-...` step and its comment.
2. Remove the `git apply /build/sac-patches/0002-...` step and its comment.
3. Remove the WeaveTLV.py `sed` RUN and its comment (the fix is upstream).
4. Add explicit makes for `src/warm src/ble src/system src/inet` before `src/lib` (optional, to mirror upstream).
5. Update `upstream.lock`: `UPSTREAM_COMMIT=89077bf...` (the full SHA). OPENWEAVE_COMMIT and the nl* commits are unchanged upstream? The upstream Dockerfile diff shows no change to the pinned OpenWeave commits (it uses `git clone` + the patch), so keep them. Upstream's Dockerfile pins nothing; we pin e3c8ca3, which the new patch is generated against (dry run applied cleanly).

smoke.sh edits:
- The `grep -aq "unixepoch()"` check remains valid with upstream's fix. Keep.
- The `sac_push_traits` check remains valid after 0004 is re-done.
- The `ConnectDirectWithAccessToken in called` assertion and the `_dmLib` symbol check still hold with upstream's version. Check whether new upstream scripts call additional `dev_mgr.X()`/`dm.X()` methods that are not in WeaveDeviceMgr.py. From the guard_alarm.py/detect_enroll.py diff, the only new call forms are `dev_mgr.ConnectDirectWithAccessToken(...)` and `dev_mgr.ConnectDevice(...)`, both of which exist. Another effect: the regex `\b(?:dev_mgr|dm)\.([A-Z]\w+)\(` is applied to every `*.py` in `/opt/nest-guard-enrollment`.
- If the WeaveTLV grep goes, nothing in smoke.sh references it.

## 6. Other server/ changes (setup.sh, env.example, systemd, python)

- `setup.sh`: only echo text changes (`--token-file` instead of `--out` for enrollment.py issue; new `nsr_pair_qr.py` hint and a call to it). enrollment.py changed (2 lines): the CLI flag `--out` -> `--token-file` for `issue`. If our controller calls `enrollment.py issue --out`, it must switch to `--token-file`. Please grep our controller for `enrollment.py` and `--out` before bumping. (Only verified the diff, not our usage.)
- `env.example`: new HomeKit vars `NSR_HOMEKIT_ENABLED/PORT/NAME/PIN/ALLOW_DISARM`. These are for the Python API only, not the gateway C++ binary. `systemd/` unchanged (diffstat empty).
- C++ env vars: none added or removed. `WYSE_*` set by roles.py (`WYSE_ALLOWED_GUARD_NODE_ID`, `WYSE_LISTEN_PORT`, `WYSE_ADVERTISE_HOST`, `WYSE_GATEWAY_HOST/PORT`, `WYSE_PAIRING_HOST/PORT`, `WYSE_CERT_DIR`, `WYSE_WDM_STATE_PATH`, `WYSE_GUARD_SETTINGS_PATH`) are all still read. roles.py needs no change for the C++ binary.
- Python env additions (only matter if we run these scripts): `NSR_GUARD_ENTRY_KEY`, `NSR_GUARD_IP` (detect_enroll.py), `NSR_BLE_DEBUG`, `NSR_BTP_FRAG` (guard_ble_provision.py), `NSR_DIRECTORY_PORT`, `NSR_SKIP_CONTAINER_CHECK` (guard_enroll.py), `NSR_GHOME_ALLOW_PIN_LINK` (wyse_ghome.py), `NSR_SSE_KEEPALIVE_SEC` (wyse_guard_api.py, default 50). `guard_enroll.py` may refuse/complain when it detects a container; check `NSR_SKIP_CONTAINER_CHECK` if our controller shells out to it (not verified).
- New upstream `docker-compose.yml` and `nsr_role_runner.py` are for upstream's own Compose install. Our s6 roles replace them. `nsr_setup.py`/`wyse_setup_ui.py` are the upstream browser portal; we do not run them.
- Detect-side protocol: the upstream openweave patch sets `WEAVE_CONFIG_DEVICE_MGR_DEMAND_ENABLE_UDP=1`; Detect enrollment in Docker needs UDP 11095 reachable. Check whether our app exposes/forwards UDP 11095 (config.yaml ports), since this is a runtime requirement newly called out by the upstream commit message ("Docker OpenWeave/UDP 11095 Detect enrollment"). This was not verified.

## Summary of patch disposition

| patch | action |
|---|---|
| upstream openweave-core.patch | applies cleanly; now includes the direct-access-token connect, WeaveTLV fix, DEMAND_ENABLE_UDP, tunnel-server header declarations |
| mock-device-tunnel-server.patch | keep (Makefile.am only; applies cleanly) |
| 0001-listen-address | keep (applies cleanly) |
| 0002-sqlite-3.37-unixepoch | DROP (upstream identical) |
| 0003-direct-access-token-connect | DROP (upstream has it; only our extra `mUseAccessToken` check is lost) |
| 0004-safe-settings-push | REDO against 89077bf: regenerate context; keep the allowlist/gating, the removal of the initial notify, and the lastPart/complete/phase live state; generalise the 2-part push chain to N parts (skip empties, success-gated advance, ResponseTimeout 30000U) |

---

# Upstream bump 5da33b4 -> 89077bf: Python-side findings

Method: `git diff 5da33b4 89077bf` read in full for wyse_guard_api.py and server/enrollment/*.py; new modules read; the real test suites run against 89077bf in a scratch copy of the repo with `.upstream` checked out at 89077bf.

Empirical result against 89077bf (scratch copy, no code changes):
- `tests/app` + `tests/contract` + `tests/test_upstream_pin.py`: 300 passed, 3 failed, 11 errors.
  - FAILED tests/test_upstream_pin.py::test_fetched_upstream_matches_lock (expected; lock bump)
  - FAILED tests/contract/test_fixtures.py::test_committed_fixtures_match_a_fresh_recording (create_user.json and users_two.json drift, see Q4)
  - FAILED tests/app/test_patches.py::test_upstream_calls_the_direct_access_token_connect_that_0003_adds (upstream's openweave-core.patch now adds ConnectDirectWithAccessToken itself)
  - 11 ERRORs in tests/app/test_patches.py: patch 0002 (and 0004) no longer apply (C++, see "Beyond Python").
- tests/integration: see section Q4 (result appended at the end).

## TOP FINDINGS (things that break or silently change)

1. **Master PIN on user mutations (commit 3b2fa17) is NEW in this range** (it is after 5da33b4; `git log 5da33b4..89077bf` includes it). `POST /api/v1/users`, `PUT /api/v1/users/{id}`, `DELETE /api/v1/users/{id}` now call `ctx.verify_master_pin(auth_pin, users)` (wyse_guard_api.py 89077bf: POST ~3386-3410, PUT ~3975-3990, DELETE ~4089-4100). `auth_pin` comes from body `auth_pin` or header `X-Auth-Pin` (DELETE: header only). When the user list is empty it returns authorised (bootstrap), else it needs the owner's PIN (dict_key==1 or role owner; falls back to first enabled user). Failure responses: 403 `{"ok":false,"outcome":"MASTER_PIN_REQUIRED","error":...}`, 403 `INVALID_MASTER_PIN`, 429 `PIN_LOCKED_OUT` (+`retry_after`).
   - finish_setup.py (owner creation only when no owner exists) keeps working: `guard_api.create_user` (guard_api.py:64) runs against an empty user list. But if any non-owner user exists and no owner, it would 403.
   - The HA integration's service user breaks: `custom_components/secure_alarm_companion/api.py:127` create_user (POST), :132 update_user (PUT), :141 delete_user (DELETE), used by service_user.py `_create` (L147-170), `async_replace` (L114-135, called from alarm_control_panel.py `_without_code` after an INVALID_PIN), `async_rotate` (L174-180), `async_remove` (L182-188) and `async_delete_on_removal`. The owner already exists by then, and the integration does not hold the owner PIN (and should not). Every one of these now gets 403 MASTER_PIN_REQUIRED. `_refusal` turns it into `SacCommandError("MASTER_PIN_REQUIRED", ...)`; `alarm_control_panel._translate` has no mapping so users see the generic "command_failed".
   - Recommended fix (app side, keeps upstream untouched): in api_launcher.build_server, after building `ctx`, replace the instance method: `ctx.verify_master_pin = lambda supplied_pin, users: (True, HTTPStatus.OK, {})` (signature `(supplied_pin: str, users: list) -> tuple[bool, HTTPStatus, dict]`). Rationale: the Bearer token is the same trust level as the integration; the Master PIN gate exists to protect phone apps with a stolen token, and no app-side UI mutates users except finish_setup's owner bootstrap. Alternative if you want to keep the gate for the ingress page: have the Handler set a thread-local flag when a request carries a header only the integration sends (e.g. `X-Sac-Integration: 1`) and let the patched verify_master_pin consult it. Either way add a contract test that `POST /api/v1/users` with an existing owner and no auth_pin succeeds through the app's handler, and one that it 403s through bare upstream (documents the divergence).
   - The same commit adds a **shared PIN brute-force limiter**: `_acquire_pin_attempt/_finalize_pin_failure/_release_pin_attempt_on_success` (ctx._pin_max_fails=5 per 900 s, lockout 900 s). It also gates `/api/v1/command/disarm` and panic END (3617-3735). Five wrong PINs from anyone (HA user typing a wrong code, a phone app) locks out disarm for everyone for 15 minutes (429 `PIN_LOCKED_OUT`). A success clears the counter. The HA integration maps only INVALID_PIN/PASSCODE_DISABLED/... (alarm_control_panel.py:16 `PIN_OUTCOMES`); add PIN_LOCKED_OUT -> a translated "too many attempts" message, and list `PIN_LOCKED_OUT` (HTTP 429) in contract/openapi.yaml CommandError.outcome enum (currently `[INVALID_PIN, PASSCODE_DISABLED, OUTSIDE_SCHEDULE, PIN_REQUIRED, FAILED, BLOCKED_BY_ISSUES]`, openapi.yaml:200) plus `MASTER_PIN_REQUIRED, INVALID_MASTER_PIN` on the users operations (403) and 429.
   - Also the service user does arm with its stored PIN: a codeless arm/disarm that is rejected still counts a failure. async_replace path (INVALID_PIN -> delete+create) now also fails (403) until verify_master_pin is bypassed.

2. **SSE keepalive default went 15 s -> 50 s** (`NSR_SSE_KEEPALIVE_SEC`, clamp 15..120; ctx._sse_keepalive_sec; `/api/v1/events` loop writes `: keepalive` every `ctx._sse_keepalive_sec`). The integration's STREAM_TIMEOUT is `sock_read=45` (custom_components/secure_alarm_companion/api.py:23-25, comment says "every 15 s; three missed means dead"). With 50 s, the stream would time out every ~45 s and reconnect when the Guard is quiet. Also `state` events are now broadcast only when a "UI signature" changes (`_ui_state_sig`: ignores age_seconds jitter, etc.), so quiet periods can be long. Fix: set `NSR_SSE_KEEPALIVE_SEC=15` in the guard-api role env (sac_controller/roles.py `guard_api_command`, where `env` for the guard-api role is built; exec_role.py:49-61) and/or raise STREAM_TIMEOUT sock_read to >= 3 x 50 = 150. Setting the env var (minimum allowed is 15) keeps the integration unchanged; do both for robustness. New query param `GET /api/v1/events?mode=monitor|full` (default full); the integration uses the default (full), which is what it needs (monitor drops many state fields).

3. **command_compat.py is silently dead against 89077bf** (details in Q5): upstream now emits actor method 5; our `_ARGS` regex (command_compat.py:32) only matches method byte `04` (`...350224010430020a...`), so `_parse` returns None and every command passes straight through, with no fallback ladder.

4. **New unauthenticated routes**: `GET /` and `GET /setup` serve upstream's whole Setup Portal HTML (wyse_setup_ui.SETUP_PORTAL_HTML, 3.7k lines) with no auth, before `_require_auth` (wyse_guard_api.py 89077bf ~3077-3088). Our `_is_blocked` (api_launcher.py:48) only blocks ghome. New authenticated routes that act on the host/container: `GET/POST /api/v1/setup/*` (scan, identify, configure, enroll, ble-scan, ble-wifi, state, logs; nsr_setup.SetupManager writes `<data_dir>/nest-secure-resurrection.env`, `setup-config.json`, spawns `owner-service-v2`/enrolment/BLE flows) which would fight our own controller. Block them (see Q1d).

5. **C++/patch layer will not bump cleanly** (beyond Python, but it gates the bump): see last section.

---

## Q1. wyse_guard_api.py (555-line diff)

### (a) GuardApiContext / make_handler / server / helpers we use
- **GuardApiContext.__init__** new optional kwargs: `homekit_config_file: Path|None=None`, `homekit_state_file: Path|None=None`, `homekit_enabled: bool|None=None` (inserted after `ghome_service_account_file` and after `ghome_enabled`; all keyword-only-in-practice defaults). Our explicit-kwargs call (api_launcher.py:98-109, harness.py:63-72) is still valid. **Recommended: pass `homekit_enabled=False` explicitly** (default is env `NSR_HOMEKIT_ENABLED`, default off; if someone sets it, the bridge would start a HAP server in our container). Defaults for the homekit files derive from `token_file.parent` (`homekit-config.json`, `homekit-state.json`); with the bridge disabled nothing is written.
- New attributes/side effects in __init__: `self.log_buffer = nsr_setup.DiagnosticLogBuffer()`, `self.setup = nsr_setup.SetupManager.for_accounts_db(accounts_db, log_buffer=...)` (just derives paths: `data_dir = accounts_db.parent.parent.parent`; no I/O at construction), `self.homekit = wyse_homekit.HomeKitBridge(self, module, cfg, state, enabled=homekit_enabled)` (reads the config if present; `_last_error` logged), `self.record_diag(...)` calls, `_sse_queues` is now `list[tuple[Queue, mode]]` (nothing of ours touches it: grep clean), `_sse_keepalive_sec`, `_pin_rate_lock/_pin_fail_times/_pin_lockout_until/_pin_max_fails=5/_pin_window_sec=900/_pin_lockout_sec=900`.
- New methods: `record_diag`, `_diagnostic_secrets`, `_acquire_pin_attempt`, `_finalize_pin_failure`, `_release_pin_attempt_on_success`, `verify_master_pin`, `_monitor_state_sig`, `_ui_state_sig`; `register_sse(mode="full")`, `broadcast(event, data, *, target_mode=None)`, `stop()` now also stops homekit; `_watch_state_loop` additionally calls `self.homekit.update_state(normalized)` and records diag lines.
- Still present and unchanged in signature (verified by tests passing): `load_settings_raw`, `_atomic_write_json`, `ctx._settings_lock` (RLock), `QuietThreadingHTTPServer`, `make_handler(ctx)` (Handler has `_send_json`, `_require_auth`, `_read_json_body`), `dispatch_guard_command`, `guard_alarm.read_status`. Our `Handler(base)` overrides of `do_GET/do_POST/do_PUT/do_DELETE` still work because upstream's `do_*` only gained branches.
- `main()`/`parse_args` gained `--homekit-config-file/--homekit-state-file` (we do not use upstream main()).
- Arm/panic command args: `_build_arm_command_args_hex` and `_build_panic_command_args_hex` now encode actor method **5** (`...350224010530020a...`); schema_version/profile unchanged.
- `_format_event_record`: event_type 2 on 0x235a0303 (exit-delay timer) is now dropped from history; arm state code prefers field "6" over "5". Affects `/api/v1/history` content only (no shape change).
- `decode_detects_state`: also merges `latest_trait_packets` (new key in the gateway state JSON, written by the 89077bf C++ gateway) and sets `guard_online` on a Detect record; `online` calc uses it. Harmless when the key is absent (our sim does not write it).
- `normalize_detect_entry`: where_id/where_label reconciliation (self-heals where_id=0 with a predefined label), optional new field `motion_custom_threshold` (1..1000) persisted in guard-settings detects; `PUT /api/v1/detects/{id}/settings` drops a stale where_id/where_label when only the other is sent.

### (b) Endpoints/shapes we or the integration use
- `GET /api/v1/status`: **no field change** (the recorded status_*.json fixtures are byte-identical after re-recording). Detect objects still carry `placement` (DOOR/WINDOW/WALL/OBJECT) and `open_close_state`. The "never show wall-mounted Detect as Open" commits (0e9f79a, 64da9aa, 111047a) are **client-side only** (Android/iOS/Web portal, plus a one-line ghome change): the server still reports `open_close_state` for WALL Detects as before. The integration already handles this: binary_sensor.py:65 skips the opening entity when `placement == "WALL"`. Nothing to do.
- `GET /api/v1/users`: unchanged. `POST/PUT/DELETE /api/v1/users*`: need master PIN (above). 201 body for create unchanged (`{"user": ...}`).
- `PUT /api/v1/settings` (our timezone push, guard_api.py:57): handler unchanged in the diff; no auth_pin requirement. `GET/PUT /api/v1/guard-options`, `/guard-options/reset`: unchanged.
- `POST /api/v1/command/arm`: unchanged except args method byte 5. `disarm` and panic END: add 429 PIN_LOCKED_OUT path and the shared limiter (above). Panic TRIGGER needs no PIN (unchanged).
- `GET /api/v1/events`: same frames (`state`, `arm_change`, keepalive comment) but see keepalive/throttling above and new `?mode=`.
- `GET /api/v1/history`: now validates `limit`/`days` ints (400 on bad input), clamps limit 1..1000, days 0..365.
- `GET /api/v1/health`: unchanged (not authenticated).
- NFC: `POST /api/v1/nfc-tags` response now includes `"ok": true`; new `POST /api/v1/nfc-tags/enroll-usb`, `GET /api/v1/nfc-tags/usb-readers`.

### (c) New module-level imports
`import nest_tag_pcsc, nsr_pair_qr, nsr_setup, wyse_homekit, wyse_setup_ui` at the top (wyse_guard_api.py 89077bf lines 42-48), all resolved from the same directory. All are in `server/owner-service/*.py`, which our Dockerfile already copies wholesale (`COPY --from=builder /build/upstream/server/owner-service/*.py /opt/sac/upstream/owner-service/`, Dockerfile:128), so no packaging change. Third-party libs are all optional/lazy:
- wyse_homekit: `pyhap` imported inside try/except at import time (sets `HAP_AVAILABLE=False`, stubs `Accessory=object`). Verified importable here without HAP-python.
- nest_tag_pcsc: `smartcard` (pyscard) imported lazily inside `_import_pcsc_readers()`; reports `pyscard_installed:false`.
- nsr_pair_qr: stdlib only at import; `render_svg_qr` presumably needs `pyqrcode` at call time (Dockerfile upstream installs `HAP-python[QRCode]`); only reachable via POST /api/v1/pairing-qr.
- nsr_setup / wyse_setup_ui / wyse_ghome: stdlib only.
=> No new import can fail in our container. The tests importing the module in a venv without any of them passed (300 pass).
- Our Dockerfile does NOT need `python3-pyscard`, `libpcsclite1`, `HAP-python`, `python3-pip` (upstream's runtime image adds them). Do not add.

### (d) New routes: block or expose
Block in `api_launcher._is_blocked` (all would let a token holder/anyone on the LAN drive host-level setup that conflicts with our controller or exposes pointless UI):
- `GET /` and `GET /setup` (unauthenticated portal HTML) -> 404. (Our own ingress UI is separate: confirm nothing relies on `/` of port 8420.)
- `/api/v1/setup/*` (GET state/logs; POST scan, identify, configure, enroll, ble-scan, ble-wifi).
- `/api/v1/homekit/status`, `/api/v1/homekit/reset-pairing` (HomeKit bridge is off; reset-pairing would touch its state).
- `/api/v1/pairing-qr` (renders a QR embedding the API token for phone apps; our token handling is in the controller; block, or expose later behind ingress only).
- `/api/v1/ghome/link-code` is already covered by the existing `/api/v1/ghome/` prefix check.
Expose/keep (already exposed, harmless or useful): `/api/v1/nfc-tags*` (list/add/update/delete; POST also accepts the Android/iOS-read payload), `/api/v1/detects/*`, `/api/v1/guard-options*`, `/api/v1/test-alarm`, `/api/v1/command/motion-test`. `/api/v1/nfc-tags/usb-readers` and `/nfc-tags/enroll-usb` are inert in our container (no pcscd; they return pyscard_installed:false / 4xx), safe to leave but can be blocked for tidiness.
Rooms/calibration: there are **no new server routes** for either. "Rooms" = `where_id/where_label` on Detect settings (PREDEFINED_WHERES; custom label text is accepted via `PUT /api/v1/detects/{id}/settings` and `POST /detects/pair` body; see normalize_detect_entry fix). "Calibration" = the Android/iOS guided open/close wizard, which uses existing Detect endpoints and the new optional `motion_custom_threshold` persisted detect field.

---

## Q2. server/enrollment/*.py

What our controller calls (grep of sac_controller):
- enroll_child.py uses guard_enroll: `GUARD_NODE_ID`, `FABRIC_ID`, `validate_setup_code`, `validate_service_config`, `query_db_binding`, `issue_token`, `wake_guard`; plus `openweave.WeaveDeviceMgr.WeaveDeviceManager.ConnectDirectWithPairingCode/RegisterServicePairAccount/Close`.
- fabric_secret_child.py uses `guard_alarm.fetch_fabric_secret_hex(node_id_int, guard_ip, access_token_path)` (returns hex string).
- tests (tests/app/test_nsr_env.py, test_provisioning.py, test_lifecycle.py) cross-check against `enrollment/guard_enroll.py`, `enrollment/enrollment.py`, `owner-service/deploy_owner_service_v2.py`.
- nsr_env.py writes `NSR_GUARD_NODE_ID, NSR_FABRIC_ID, NSR_DIRECTORY_IP, NSR_ACCOUNT_ID` and optional `NSR_GUARD_IP`.
All of those signatures are unchanged; tests/app test_enroll_child/test_fabric_secret/test_nsr_env/test_provisioning/test_lifecycle pass on 89077bf.

Per file:
- **guard_alarm.py (137)**:
  - `reconstruct_guard_state` (used inside `read_status`, which diag.py wraps): now merges snapshot keys `initial_notifys`, **`latest_trait_packets`** (new, only keeps a packet if its seq is not already present, and does not add its events), `recent_deltas`, de-duplicated by `seq` rather than concatenated. Output shape of `read_status` is unchanged, so `diag.SecurityWatch.observe` (reads `status["security"][pid]["schema_version"/"fields"]`) is unaffected. Behavioural effect only appears if the new C++ gateway writes `latest_trait_packets`.
  - `write_guard_settings` now starts from `dict(existing)`, i.e. **preserves** unknown keys (users, detects, options, nfc_tokens) instead of rewriting a fixed key set.
  - NEW `merge_fabric_secret(settings_file, *, fabric_secret_hex)`: merges the secret without wiping users/detects/options (reachable from the CLI `sync-fabric-secret`, which no longer requires `set-pin` first). Our controller does not use the CLI; it takes `fetch_fabric_secret_hex` and merges through the API (`/sac/v1/fabric-secret/sync` -> `api._atomic_write_json`). Keep ours (uses the API's settings lock). Could be simplified later but not needed.
  - New helpers `_import_weave_device_mgr`, `_connect_device_with_access_token` (falls back to `ConnectDevice(...accessToken=)` if `ConnectDirectWithAccessToken` is missing); `connect_with_access_token` and `unregister_service` use them. `fetch_fabric_secret_hex` still wakes the Guard over TCP first.
- **detect_enroll.py (74)**: Guard address resolution. `NSR_GUARD_IP` is now read (`GUARD_LAN_IP`); `GUARD_ADDR = NSR_GUARD_ULA or NSR_GUARD_IP or derived ULA`; new `resolve_guard_addresses()` tries LAN IP first (8 s wake), then the derived tunnel ULA (25 s); `--device-addr` default changed from `GUARD_ADDR` to `""`. `NSR_GUARD_ENTRY_KEY` env is accepted as the Guard code when the stdin line 2 is empty. Access-token connect is via `_connect_with_access_token` with the same fallback. `issue_token_for_node` now `DELETE FROM enrollment WHERE node=?` (previously only unbound rows), so re-pairing a Detect that was already bound works. **Our nsr_env.py already writes `NSR_GUARD_IP`**, so Detect pairing now starts with the LAN IP (good for our host-network container; before it only used the derived ULA). The API invokes the script via `_build_detect_pair_command(ctx.detect_enroll_script, ctx.gateway_container)` with `gateway_container=None` (unchanged). Doc note added: factory-reset a Detect = hold button ~15 s until solid yellow.
- **guard_enroll.py (19)**: `validate_service_config` honours `NSR_DIRECTORY_PORT` (if set and != 11095 it must appear in the decoded config; otherwise the legacy 11096 refusal stays). Our env file does not set it, so unchanged for us. New `containers_managed_by_docker()` (False when `NSR_SKIP_CONTAINER_CHECK` truthy or no `docker` binary) used by `check_containers`/log collection; `--capture-pcap` needs a gateway pid. We call individual functions, not `main()`, so none of this matters. No change to `issue_token`, `query_db_binding`, `wake_guard`, `GUARD_NODE_ID`, `FABRIC_ID`, `validate_setup_code`.
- **enrollment.py (2)**: `issue --token-file` also accepts `--out` (alias). No effect.
- **guard_ble_provision.py (127)**: BTP/WoBLE framing fixes (ack piggyback, handshake ack, write-before-notify order, 10 s ack timeout error, `--debug`/`NSR_BLE_DEBUG`, `NSR_BTP_FRAG`, Identify request payload). Needs `bleak`. We do not run it (tests/hw/test_ble_provision.py is hardware-only and not in the default run). Only relevant if you later add BLE Wi-Fi provisioning from HA OS (needs BlueZ/dbus access).
- **Output formats**: `guard_alarm.py` CLI JSON for `sync-fabric-secret` is now `merge_fabric_secret`'s summary (`status, settings_file, version, app_keys_configured, fabric_secret_configured`), previously `write_guard_settings`'s summary; we do not parse it.

---

## Q3. New files under server/owner-service

| file | imported by wyse_guard_api? | by enrollment? | verdict |
|---|---|---|---|
| wyse_setup_ui.py (3691 lines, single `SETUP_PORTAL_HTML` string) | yes (top import; served at `/`, `/setup`) | no | Ignore; block the routes. Source of ideas only (wizard UX). |
| nsr_setup.py (1928) | yes (`GuardApiContext.setup`, `/api/v1/setup/*`, `DiagnosticLogBuffer`) | no | Ignore/block routes. `DiagnosticLogBuffer` + `ctx.record_diag` give a sanitised ring buffer of API/guard events (secrets redacted); `GET /api/v1/setup/logs` would expose it. Possible later: reuse for our "Guard logs" download (guard_logs.py) instead of our own plumbing; not needed now. |
| nsr_role_runner.py (253) | no | no | Upstream's Docker Compose supervisor for the 3 roles + API; we use s6. Ignore. |
| nsr_pair_qr.py (352) | yes (`/api/v1/pairing-qr`) | no | Builds the phone-app pairing URI (`build_pairing_uri(url, token, home_name)`) and an SVG QR (needs `pyqrcode`; add it only if we ever expose a "pair the phone app" QR in the ingress page). Block the route for now. |
| wyse_homekit.py (791) | yes (`ctx.homekit`) | no | Needs HAP-python + host networking/mDNS. Redundant with the HA HomeKit integration. Keep disabled (`homekit_enabled=False`). |
| nest_tag_pcsc.py (214) | yes (`/api/v1/nfc-tags/usb-readers`, `/enroll-usb`) | no | Useful later only if an NFC reader is reachable by the app container: needs `pyscard` + `libpcsclite1` in our image, `pcscd` socket (`/run/pcscd`) passed into the add-on (HA OS add-ons cannot easily; USB device mapping + pcscd required). Cheaper alternative: `tools/nest_tag_enroll.py` run on a laptop against the HA API with the token (it POSTs to the existing `POST /api/v1/nfc-tags`, which we already expose). So **NFC Nest Tag enrollment is already reachable** via the existing endpoint without any new server code; the HA side could add a service/card that calls `POST /api/v1/nfc-tags` with a payload read by the phone or the tool. |

Detect calibration: no server module; client-side wizard only (Android `DetectCalibrationController.kt`, iOS `DetectCalibrationView.swift`), uses `PUT /api/v1/detects/{id}/settings` and `GET /api/v1/status`. A future HA equivalent would live in the integration/ingress page.

---

## Q4. Test/fixture impact

Ran in scratch copy against 89077bf with no code changes:

tests/app (all 24 files):
- test_patches.py: 1 FAILED + 11 ERROR (patch layer, see last section). Everything else passes, including test_api_launcher, test_diag, test_command_compat, test_fabric_secret, test_finish_setup, test_guard_api, test_enroll_child, test_nsr_env.
- test_command_compat.py passes only because its hand-built ARGS use method 4 (`ARGS = "1524010235022401043002..."`, test_command_compat.py:4); it does not exercise upstream's real builder. After removing/loosening compat, delete or rewrite it (Q5).
- test_upstream_pin.py: must change when upstream.lock bumps (expected).

tests/contract:
- `test_committed_fixtures_match_a_fresh_recording` fails: only 2 fixtures drift when re-recorded with `python -m contract.record`:
  - `contract/fixtures/create_user.json`: now `{"ok": false, "outcome": "MASTER_PIN_REQUIRED", "error": "Current Master Passcode is required to modify passcodes"}` (the recorder's `POST /users` with an owner present and no auth_pin).
  - `contract/fixtures/users_two.json`: second user never gets created, so the list changes.
  - All 16 other fixtures (status_*, detects, users, nfc_tags, settings, guard_options, history, arm_result, disarm_invalid_pin, health) are unchanged. Notably `history.json` is stable.
  - Fix in contract/record.py: either send `auth_pin: OWNER_PIN` (contract/simulator/fixtures.py `OWNER_PIN`) when creating the second user (this documents the real upstream behaviour and keeps users_two.json/create_user.json as before), and add a separate fixture e.g. `create_user_needs_master_pin.json` (403 body) + an entry in `EXPECTED` (tests/contract/test_fixtures.py:11-17). Do NOT blindly re-record; the diff would bake the 403 into create_user.json.
- test_simulator.py passes unchanged.
- harness.py (contract/simulator/harness.py:63-72) works unchanged; add `homekit_enabled=False` for parity with api_launcher.
- sim_gateway.py: does not write `latest_trait_packets`; fine (optional key). If the real gateway now writes it, consider adding it to the sim so the new merge branch gets coverage.

tests/integration (HA integration; run with `.venv-ha`, `-c tests/integration/pytest.ini`): uses the simulator via tests/integration/conftest.py `sim`. Expect failures wherever a user is created/updated/deleted while the owner exists: test_api.py:39,43 (`create_user("Home Assistant"...)`, `create_user("Spare"...)`), test_service_user.py:101,232-249 (and anything going through service_user ensure/replace/rotate/remove), test_openapi.py:46 (`create_user("Spec Check"...)` live-response check) and the `create_user.json`/`users_two.json` schema validations in test_openapi.py:26-27 (the 403 body does not match `UserResponse`). They are all resolved by the verify_master_pin bypass in the simulator's context (build the simulator the way the app does) or by passing the owner PIN in test setup. Result of the actual run is appended at the bottom.

contract/openapi.yaml entries that change:
- `/api/v1/users` POST, `/api/v1/users/{user_id}` PUT/DELETE: add optional `auth_pin` (body) / `X-Auth-Pin` header (DELETE header only), responses 403 (`MASTER_PIN_REQUIRED`/`INVALID_MASTER_PIN`) and 429 (`PIN_LOCKED_OUT`, `retry_after`). If the app bypasses the gate, say so in the description: "the app accepts these without auth_pin; bare upstream requires it".
- `CommandError.outcome` enum (openapi.yaml:200): add `PIN_LOCKED_OUT`; `/command/disarm` and `/command/panic` add a 429 response.
- `/api/v1/events`: optional `mode` query param (`full|monitor`), keepalive no longer fixed at 15 s (only if the app does not pin it via env).
- Status schema: no change (fixtures identical). Detect schema may gain optional `motion_custom_threshold` only in `/api/v1/detects` (not in status; check `Detect` schema if modelled).
- `info`/version strings if they mention the pinned commit.

---

## Q5. Is command_compat.py redundant?

Yes, and it is now **broken-but-silent**, not just redundant.
- `command_compat._ARGS = r"^152401([0-9a-f]{2})350224010430020a([0-9a-f]{20})1818$"` (command_compat.py:32) hard-codes actor method byte `04`. 89077bf builds `...350224010530020a...` (method 5). `_parse` returns None => `ArmCommandCompat.__call__` takes the pass-through branch (`if kwargs.get("profile_id") not in PROFILES or parsed is None: return self._dispatch(...)`). So with the bump no rewriting and no retry ladder ever happens; a Guard that rejects method 5 would fail straight through. The existing unit test hides this because it feeds method-4 args.
- The ladder's origin (module docstring): firmware 1.0.1 answered BadRequest to method 4 with "ASSERT: validArmState && validActor"; method 5 was upstream's fix (v1.1.2, 704557c) and our commit 7ec0a41 already sends 5 first. If method 5 is confirmed on the real Guard (the user's hardware notes in memory "real-guard-findings"), nothing in the ladder ever triggers.
- Recommendation: **remove command_compat.py** (and `command_compat.wrap` in diag.install, diag.py:70-72; delete tests/app/test_command_compat.py and update tests/app/test_diag.py / test_api_launcher.py if they assert `compat`; `tests/contract` harness uses `diag.install` so it follows automatically). Keep `diag.wrap_dispatch` (command-result logging) and `SecurityWatch`; they still work on upstream's real function names. Do the removal in the same change as the bump so there is no window where the compat looks active but is not. If you prefer a safety net for firmware variance, instead relax the regex to `0[45]` and keep FORMS order starting with 5, but then keep a test that feeds upstream's real `_build_arm_command_args_hex` output through `_parse` (a test that would have caught this). I recommend removal: fewer moving parts, upstream owns the arg format now.
- Also add one contract test: through the app's handler, POST /command/arm reaches `dispatch_guard_command` with args containing `350224010530020a` (the sim's `command_results` already supports checking args).

---

## Q6. Upstream tools/ and docs

- `tools/guard_watchdog.py` (ntfy; polls `GET /api/v1/status` every 60 s; alerts on server unreachable, Guard offline, AC lost, alarm, tamper, Detect offline; treats Detects with `online=False` and `last_seen_utc=None` right after restart as unknown). For us this is redundant: the HA integration exposes the same facts as entities, and HA notifications/automations cover alerting. Useful as a spec for which status fields matter (online, power.ac_present/battery_pct, combined_alarm_state, tamper_state, detects[].online/last_seen_utc) and for the "unknown after restart" edge case (the integration's Detect `available` should not flap to unavailable right after an app restart; check binary_sensor.py/sensor.py for `last_seen_utc` None handling).
- `tools/starling_keypad_disarm.py` (contributed #9): polls a Starling Home Hub for a Nest x Yale lock `lastLockUnlockMethod == keypad` and then calls `POST /api/v1/command/disarm` with a dedicated user PIN (10 s cooldown). Alternative disarm path = REST disarm with a PIN, nothing new on the Guard side. In HA the same is an automation: lock entity unlocked by keypad -> `alarm_control_panel.alarm_disarm` (the integration's service user covers codeless disarm if `CONF_CODELESS` is enabled). Note the new shared limiter: use a user whose PIN is correct; wrong attempts lock out all disarms for 15 minutes.
- `tools/nest_tag_enroll.py`: laptop-side PC/SC enrollment that POSTs to `/api/v1/nfc-tags`; usable against our app as is (our app already exposes that route).
- Docs: `docs/COMMUNITY_TOOLS.md` (above), `docs/EASY_SETUP.md`, `docs/IOS_AND_HOMEKIT.md`, `docs/REMOTE_ACCESS.md` (only upstream-install guidance). Hidden-SSID Wi-Fi tip (89077bf) relates to BLE Wi-Fi provisioning only.
- `server/env.example` new knobs worth knowing: `NSR_SSE_KEEPALIVE_SEC` (undocumented in env.example but in code), `NSR_HOMEKIT_*`, `NSR_GHOME_ENABLED`, `NSR_GUARD_IP`, `NSR_DIRECTORY_PORT/NSR_GATEWAY_PORT/NSR_PAIRING_PORT` (single-IP VPS mode: three ports on one IP; we already use per-role ports via WYSE_LISTEN_PORT patch 0001).

---

## Beyond Python: the build/patch layer (must be planned with the bump)

Scratch checks with `git apply --check` against 89077bf sources:
- **0003-direct-access-token-connect.patch: DROP.** Upstream's `server/patches/openweave-core.patch` now adds `ConnectDirectWithAccessToken` (WeaveDeviceManager.cpp/.h, ScriptBinding.cpp, WeaveDeviceMgr.py) and its Dockerfile asserts it at build time. Our patch would double-apply. tests/app/test_patches.py::test_upstream_calls_the_direct_access_token_connect_that_0003_adds should be inverted (assert upstream's patch contains it).
- **0002-sqlite-3.37-unixepoch.patch: DROP.** Upstream's GuardEnrollment.cpp now uses `CAST(strftime('%s','now') AS INTEGER)` (commit in range). Patch fails to apply; the `test_bind_sql_*` tests in test_patches.py should be repointed at upstream's unpatched file (they then verify upstream's SQL works on SQLite 3.37).
- **mock-device-tunnel-server.patch (Makefile.am): drop/replace.** Upstream's Dockerfile now does the Makefile.am edit itself with a python one-liner right after `git apply openweave-core.patch`, and openweave-core.patch still touches Makefile.am; our patch would be redundant or conflict. (Not tested here because it needs the openweave-core tree; verify in a real build.)
- **0001-listen-address.patch**: the owner-service (`wyse_owner_service_v2.cpp`) hunk applies cleanly with offsets; the WeaveMessageLayer.cpp/.h hunks target openweave-src, which openweave-core.patch still modifies (WeaveMessageLayer present in both revisions) - must be checked in a real tree.
- **0004-safe-settings-push.patch: FAILS** (hunk 16 at wyse_owner_service_v2.cpp:~2294). Upstream rewrote the multi-part settings push (`GetServiceSettingsPartCount`, `notifyPart < totalParts`, `phaseBuf` "initial-pN"/"update-pN" labels, `latestTraitPackets` in WdmLiveState/DetectWdmState) in the exact area 0004 touches (BuildServiceSettingsNotification, HandleWdmSettingsPush*, RecordSettingsAckStatus). It must be re-derived against the new code; check whether upstream's new multi-part logic already provides the "do not delay the subscription / push one stage at a time" behaviour, and whether the `sac_push_traits` allow-list from 0004 still has a place. The tests in tests/app/test_patches.py (`test_0004_*`) and tests/app/test_settings_push.py describe the required behaviour.
- Dockerfile changes to mirror from upstream's server/Dockerfile: extra `make` steps (`.local-version` before third_party, `-C src/warm`, `src/ble`, `src/system`, `src/inet`, `src/device-manager/python`), `libWeaveTestCommon.a libMockBlePlatformDelegate.a libMockBleApplicationDelegate.a`, `libtext-template-perl`, `python-is-python3` (we already have these two apt entries). Runtime image: add `python3-six` (we have), nothing for pyscard/HAP.
- New python-side asserts in upstream's Dockerfile smoke test (WeaveTLV, WdmClient import; `_WeaveDeviceMgr.so` symbol `nl_Weave_DeviceManager_ConnectDirect_AccessToken`): our image copies `openweave` package + .so into /opt/nest-guard-enrollment; add the same import check to our Dockerfile.
- `upstream.lock`: change `UPSTREAM_COMMIT` to `89077bf2130c207f527eb2ce574842792f24dbe2`; OPENWEAVE_COMMIT and nl* commits: compare upstream's server/Dockerfile for any change (not checked here beyond the apply tests).

---

## Suggested ordering for the implementation plan
1. api_launcher: `homekit_enabled=False`; bypass `ctx.verify_master_pin`; extend `_is_blocked` (`/`, `/setup`, `/api/v1/setup/`, `/api/v1/homekit/`, `/api/v1/pairing-qr`); set `NSR_SSE_KEEPALIVE_SEC=15` in the guard-api env (roles.guard_api_command); harness mirrors it.
2. Remove command_compat (+ tests), keep diag.
3. Contract: recorder passes `auth_pin` for create-user; add 403 fixture; openapi additions; integration: map PIN_LOCKED_OUT; raise STREAM_TIMEOUT.
4. Patches/Dockerfile: drop 0002, 0003, mock-device patch; rebase 0001 (verify) and 0004 (rewrite); bump upstream.lock; real Docker build + gateway state smoke on hardware (the `latest_trait_packets` / multi-part settings change is gateway behaviour that unit tests cannot cover).
5. Later features: NFC tag enrollment via existing `POST /api/v1/nfc-tags`; Detect rooms via `PUT /detects/{id}/settings`; calibration would be new HA-side UX.

---
## Appendix: actual tests/integration result against 89077bf (scratch copy, unchanged code)
Failures (all caused by the Master PIN gate; log line: "could not set up the Home Assistant Guard user: Current Master Passcode is required to modify passcodes"):
- tests/integration/test_api.py::test_user_crud
- tests/integration/test_openapi.py::test_live_responses_match
- tests/integration/test_service_user.py: ~13 tests (created_and_used_without_a_code, recreated_when_deleted, replaced_when_passcode_changed_elsewhere, reused_id_never_touches_another_user, concurrent_ensure_creates_one_user, option_off_*, rotate, replace_creates_nothing_*, removed_with_the_integration, ensure_queued_behind_remove_*, removal_cleans_up_*, calls_queued_behind_entry_removal_*)
Other integration tests (alarm panel, config flow, coordinator, sensors, guard_not_a_detect) were not reported failing (output truncated after the service_user list; re-run to confirm).
