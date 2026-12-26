# Guard Address Discovery Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The app's stored Guard address follows the Guard. It is learned from the Guard's tunnel connection, so nobody has to reserve an address in the router.

**Architecture:** A new gateway patch (0006) writes `{node_id, lan_addr, at_utc}` to a private state file when the Guard's tunnel opens. On each status refresh, the controller reads that file. It checks the address and adopts it into `guard.json`, which in turn rewrites `nsr.env`. The page shows the address and where it came from. The copy that tells users to reserve addresses is removed.

**Tech Stack:** C++ patch on OpenWeave `MockTunnelServer.cpp` (applied in the Dockerfile), Python 3 controller (stdlib only), pytest, plain HTML/JS page.

**Spec:** `docs/superpowers/specs/2026-12-24-guard-discovery-design.md`

## Global Constraints

- Learned-address safeguard. Accept an address only if all of these hold:
  - the node ID matches the enrolled Guard (case-insensitive, optional `0x`);
  - it is a private IPv4 address (an IPv4-mapped `::ffff:a.b.c.d` form is normalised first);
  - it is inside the /24 of the recorded HA host address (`Provisioning.advertise_host`);
  - it is not that host address;
  - it is not in `172.30.32.0/23` (HA Supervisor network) or `172.17.0.0/16` (Docker default bridge).
- When the learned address is accepted and differs from the stored one, the learned address wins.
- On adoption, log exactly one line at INFO: `Guard address changed: <old> -> <new>` (`<old>` is `none` when nothing was stored).
- Nothing new on the arm/disarm path. Adoption runs only inside `Controller.refresh()`, with no new thread.
- The state file is written atomically (tmp file, then rename) with mode 0600. It contains no secrets.
- Never edit `.upstream/`. Gateway changes go only in `app/secure_alarm_companion/patches/0006-guard-address.patch`, applied after 0005.
- IPv4 only.
- Release as app **0.4.2**. Lock Link owns 0.5.0. Do not touch `docs/superpowers/plans/2026-12-23-lock-link.md`, `docs/superpowers/specs/2026-12-23-lock-link-design.md` or `.claude/`.
- Exact page copy:
  - Enrol note: `The Guard must be on your Wi-Fi (set up over Bluetooth). Its address is in your router's device list. The app keeps track of it after enrolment.`
  - Provision confirmation: `` `The Guard will be told to connect to ${s.advertise_host} (${src}). The Guard is given this address once. If this host's address ever changes, the Guard must be enrolled again.` ``
  - Address sources: `learned from the Guard's connection` (source `tunnel`) and `entered at Enrol` (source `enrol`).
- Commits end with:
  ```
  Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
  Claude-Session: https://claude.ai/code/session_01WFFvignLnRMHhNN7hR3oN4
  ```

## Review Focus

1. **A corrupt, partial or empty state file** (gateway killed mid-write, or an old format). Expected: it is ignored, the stored address is kept, and refresh does not raise.
2. **The Guard's address actually changes** (the router hands it .160). Expected: the next refresh stores .160, `nsr.env` shows `NSR_GUARD_IP=192.168.1.160`, and exactly one "changed" line is logged. Further refreshes log nothing.
3. **A `guard.json` written by 0.4.1** (no `source` key). Expected: it loads as source `enrol`, and the address is still used.
4. **The gateway reports a Docker or Supervisor address** (for example `172.30.32.1`) or the host's own address. Expected: it is rejected and the stored address is unchanged.
5. **Not yet enrolled, or no state file** (the Guard hasn't connected yet). Expected: nothing changes, and the snapshot shows the typed address with source `enrol`, or `null`.

---

### Task 1: Gateway patch 0006 records the Guard's LAN address on TunOpen

**Files:**
- Create: `app/secure_alarm_companion/patches/0006-guard-address.patch`
- Modify: `app/secure_alarm_companion/Dockerfile` (apply 0006 right after 0005, with a one-line purpose comment like 0005's)
- Modify: `app/secure_alarm_companion/controller/sac_controller/paths.py`: add `Layout.guard_addr_file` → `self.state_dir / "guard-addr.json"`, next to `tunnel_log`
- Modify: `app/secure_alarm_companion/controller/sac_controller/roles.py`: in the gateway role env, set `"SAC_GUARD_ADDR_FILE": str(layout.guard_addr_file)` next to `SAC_TUNNEL_LOG`
- Test: `tests/app/test_patches.py`, `tests/app/test_paths_options.py`, `tests/app/test_roles.py`

**Interfaces:**
- Produces: the file at `$SAC_GUARD_ADDR_FILE`. It holds one JSON object on one line, with exactly these keys:
  `{"node_id":"18b43000004052c7","lan_addr":"192.168.1.159","at_utc":"2026-12-24T19:01:15.310Z"}`
  - `node_id` is 16 lowercase hex digits with no `0x`.
  - `lan_addr` is the tunnel connection's `PeerAddr` as `ToString` prints it.
  - `at_utc` uses the same format as the `[sac-tunnel]` timestamps.
- Produces: `Layout.guard_addr_file: Path`.

The patch is written against the tree after 0001, 0004 and 0005. In the `TunOpenV2` handler, `SacTunLog("tun-open ...")` (see the 0005 hunk) gains an `addr=%s` field from `ec->Con->PeerAddr`. Right after it, a new `static void SacRecordGuardAddr(uint64_t nodeId, const char *addr)` writes the file:
- it does nothing when the env var is unset or empty;
- it writes to `<path>.tmp`, `fchmod`s it to 0600, then `rename`s it;
- on failure it logs one `[sac-tunnel] ... guard-addr-write-failed errno=<n>` line;
- it never aborts.

Reuse 0005's timestamp helper, or factor it out if it is local to `SacTunLog`. Build the patch the way 0005 was built: apply 0001, 0004 and 0005 in a temp tree, edit, then `diff -u`. Give it a header comment block in 0005's style, including the Apache/NOTICE lines.

- [ ] **Step 1: Write the failing tests.** Add a `gateway_0006` fixture: the `gateway_0005` fixture's tree, plus 0006 applied. Add these tests:

```python
def test_0006_tun_open_logs_addr(gateway_0006):
    src = (gateway_0006 / "openweave-src/src/test-apps/MockTunnelServer.cpp").read_text()
    assert 'tun-open con=%p node=0x%016" PRIx64 " addr=%s' in src

def test_0006_records_guard_addr_atomically(gateway_0006):
    src = (gateway_0006 / "openweave-src/src/test-apps/MockTunnelServer.cpp").read_text()
    assert 'getenv("SAC_GUARD_ADDR_FILE")' in src
    assert "fchmod" in src and "0600" in src and "rename(" in src
    assert '\\"node_id\\":\\"%016" PRIx64 "\\"' in src
    assert '\\"lan_addr\\"' in src and '\\"at_utc\\"' in src
    assert "guard-addr-write-failed" in src

def test_0006_applied_after_0005_in_dockerfile():
    text = DOCKERFILE.read_text()   # use the module's existing Dockerfile path constant
    assert text.index("0005-tunnel-keepalive.patch") < text.index("0006-guard-address.patch")
```

  Also add:
  - in `test_paths_options.py`: `assert layout.guard_addr_file == layout.state_dir / "guard-addr.json"`;
  - in `test_roles.py`: the gateway env has `SAC_GUARD_ADDR_FILE == str(layout.guard_addr_file)`, and no other role has it.

  Adjust the exact substring asserts to the format string you actually write, but keep each one checking the same fact.

- [ ] **Step 2: Run the tests and confirm they fail.** Run: `python -m pytest tests/app/test_patches.py tests/app/test_paths_options.py tests/app/test_roles.py -q`. Expected: the new tests FAIL (missing patch, attribute or env).

- [ ] **Step 3: Write the patch, the Dockerfile step, the `paths.py` property and the roles env.**

- [ ] **Step 4: Run the tests and confirm they pass.** Run the same command, plus the full root suite: `python -m pytest -q`. Expected: all pass.

- [ ] **Step 5: Build the image on the Mac Mini and confirm the patch compiles.** Use the same build and smoke commands as the 0.4.1 Task 1. Expected: SMOKE-OK and CONTAINER-OK.

- [ ] **Step 6: Commit:** `feat(gateway): record the Guard's LAN address when its tunnel opens (patch 0006)`

---

### Task 2: The controller adopts the learned address

**Files:**
- Create: `app/secure_alarm_companion/controller/sac_controller/guard_address.py`
- Modify: `app/secure_alarm_companion/controller/sac_controller/provisioning.py` (`save_guard_ip`, new `load_guard_source`)
- Modify: `app/secure_alarm_companion/controller/sac_controller/controller.py` (`refresh()`: adopt before `_write_env`, and the snapshot fields)
- Test: create `tests/app/test_guard_address.py`; modify `tests/app/test_nsr_env.py` and `tests/app/test_controller.py`

**Interfaces:**
- Consumes: `Layout.guard_addr_file` and the file format from Task 1.
- Produces:
  - `provisioning.save_guard_ip(layout: Layout, ip: str, source: str = "enrol") -> None`. Writes `{"guard_ip": ip, "source": source}`. `source` must be `"enrol"` or `"tunnel"`, otherwise `ValueError`. Existing callers keep working unchanged.
  - `provisioning.load_guard_source(layout: Layout) -> str | None`. Returns `None` when no valid address is stored, `"enrol"` when the key is missing (a 0.4.1 file), and otherwise the stored value if it is valid (`"enrol"` for anything else).
  - `guard_address.learned(layout: Layout, *, node_id: str, host: str) -> str | None`. Applies the Global Constraints safeguard. Returns `None` on any problem: missing, unreadable, not JSON, not an object, wrong types, or failing the safeguard.
  - `guard_address.adopt(layout: Layout, record: Provisioning) -> bool`. Calls `learned(...)` with `record.guard_node_id` and `record.advertise_host`.
    - If the result is not `None` and differs from `load_guard_ip`: calls `save_guard_ip(..., source="tunnel")`, logs the change line and returns `True`.
    - If it equals the stored address but the stored source is not `"tunnel"`: re-saves it with `source="tunnel"`, without logging, and returns `False`. The tunnel has now confirmed the address.
    - Otherwise: returns `False`.
    - `OSError` from the save is logged at ERROR and returns `False`.
  - The `Controller.refresh()` snapshot gains `"guard_ip": str | None` and `"guard_ip_source": "enrol" | "tunnel" | None`.

- [ ] **Step 1: Write the failing tests** in `tests/app/test_guard_address.py`. Use the existing `layout` fixture. A helper writes the state file. `REC = Provisioning("18b43000004052c7", "<fabric>", "192.168.1.42")`.

```python
def test_learned_accepts_guard_on_host_subnet(layout):
    write_addr(layout, node_id="18b43000004052c7", lan_addr="192.168.1.159")
    assert guard_address.learned(layout, node_id="18B43000004052C7", host="192.168.1.42") == "192.168.1.159"

def test_learned_normalises_ipv4_mapped(layout):
    write_addr(layout, lan_addr="::ffff:192.168.1.159")
    assert guard_address.learned(layout, node_id=NODE, host=HOST) == "192.168.1.159"

@pytest.mark.parametrize("addr", ["192.168.2.159", "192.168.1.42", "172.30.32.1",
                                  "172.17.0.1", "8.8.8.8", "fe80::1", "not-an-ip", ""])
def test_learned_rejects_unsafe_addresses(layout, addr):
    write_addr(layout, lan_addr=addr)
    assert guard_address.learned(layout, node_id=NODE, host=HOST) is None

def test_learned_rejects_other_node(layout):
    write_addr(layout, node_id="18b43000004052c8")
    assert guard_address.learned(layout, node_id=NODE, host=HOST) is None

@pytest.mark.parametrize("raw", ["", "{", "[]", '{"node_id": 5}', '{"lan_addr": "192.168.1.159"}'])
def test_learned_ignores_corrupt_file(layout, raw):
    layout.guard_addr_file.parent.mkdir(parents=True, exist_ok=True)
    layout.guard_addr_file.write_text(raw)
    assert guard_address.learned(layout, node_id=NODE, host=HOST) is None

def test_learned_none_without_file(layout):
    assert guard_address.learned(layout, node_id=NODE, host=HOST) is None

def test_adopt_updates_store_and_logs_once(layout, caplog):
    provisioning.save_guard_ip(layout, "192.168.1.159")
    write_addr(layout, lan_addr="192.168.1.160")
    assert guard_address.adopt(layout, REC) is True
    assert provisioning.load_guard_ip(layout) == "192.168.1.160"
    assert provisioning.load_guard_source(layout) == "tunnel"
    assert guard_address.adopt(layout, REC) is False
    assert [r.getMessage() for r in caplog.records if "Guard address changed" in r.getMessage()] == \
        ["Guard address changed: 192.168.1.159 -> 192.168.1.160"]

def test_adopt_from_nothing_logs_none(layout, caplog):
    write_addr(layout, lan_addr="192.168.1.160")
    assert guard_address.adopt(layout, REC) is True
    assert "Guard address changed: none -> 192.168.1.160" in caplog.text

def test_adopt_same_address_marks_tunnel_silently(layout, caplog):
    provisioning.save_guard_ip(layout, "192.168.1.159")
    write_addr(layout, lan_addr="192.168.1.159")
    assert guard_address.adopt(layout, REC) is False
    assert provisioning.load_guard_source(layout) == "tunnel"
    assert "Guard address changed" not in caplog.text

def test_adopt_keeps_store_when_rejected(layout):
    provisioning.save_guard_ip(layout, "192.168.1.159")
    write_addr(layout, lan_addr="172.30.32.1")
    assert guard_address.adopt(layout, REC) is False
    assert provisioning.load_guard_ip(layout) == "192.168.1.159"
    assert provisioning.load_guard_source(layout) == "enrol"
```

  In `test_nsr_env.py`:
  - a 0.4.1-format `guard.json` (`{"guard_ip": "192.168.1.159"}`) gives `load_guard_source == "enrol"`;
  - `save_guard_ip(layout, ip, source="bogus")` raises `ValueError`.

  In `test_controller.py`:
  - with a provisioned record, a stored `.159` and a state file saying `.160`, `refresh()` returns `guard_ip == "192.168.1.160"` and `guard_ip_source == "tunnel"`, and `nsr.env` contains `NSR_GUARD_IP=192.168.1.160`;
  - unprovisioned: the snapshot has `guard_ip is None` and `guard_ip_source is None`;
  - a corrupt state file does not raise, and the stored address is kept.

- [ ] **Step 2: Run the tests and confirm they fail.** Run: `python -m pytest tests/app/test_guard_address.py tests/app/test_nsr_env.py tests/app/test_controller.py -q`. Expected: FAIL (no module, no attribute, missing keys).

- [ ] **Step 3: Implement `guard_address.py`, the `provisioning.py` changes, and the `refresh()` wiring.** In `refresh()`, call `guard_address.adopt(self._layout, record)` inside the lock, just before `self._write_env(record)`, only when `record is not None`. Read `guard_ip` and `guard_ip_source` for the snapshot after adoption.

- [ ] **Step 4: Run the tests and confirm they pass.** Run the same command, then `python -m pytest -q`. Expected: all pass.

- [ ] **Step 5: Commit:** `feat: adopt the Guard's address from its tunnel connection`

---

### Task 3: Page and docs copy, release 0.4.2

**Files:**
- Modify: `app/secure_alarm_companion/controller/sac_controller/page.html`
  - the Enrol note (line ~48) and the Provision confirmation (line ~90) get the Global Constraints copy;
  - add `<dt>Guard address</dt><dd id="guardip">–</dd>` after the Advertised host row. It renders `` `${s.guard_ip} (${label})` ``, where `label` comes from the two source strings, or `–` when `guard_ip` is null.
- Modify: `app/secure_alarm_companion/DOCS.md`
  - line 41: drop "; reserve it there";
  - line 50: replace it with: `After enrolment the app follows the Guard's address automatically. This host's address must not change after enrolment; if it does, enrol the Guard again.`
- Modify: `app/secure_alarm_companion/CHANGELOG.md`. Add a new `## 0.4.2` section at the top:
  - `- The app now follows the Guard's address. If your router gives the Guard a new address, the app picks it up the next time the Guard connects. You no longer need to reserve the Guard's address in your router.`
  - `- The app page shows the Guard's current address and where it came from.`
- Modify: version 0.4.2 in `app/secure_alarm_companion/config.yaml`, `controller/sac_controller/__init__.py`, and the version assert in `tests/app/test_controller.py`. These are the same three places as the 0.4.1 bump in commit 9562b55.
- Test: `tests/app/test_page_script.py` and `tests/app/test_changelog.py` (existing patterns)

**Interfaces:**
- Consumes: the `guard_ip` and `guard_ip_source` snapshot fields from Task 2.

- [ ] **Step 1: Write the failing tests.** In `test_page_script.py`, following its existing pattern, add:
  - the page contains both source strings;
  - the page does not contain `reserve it`;
  - the page contains the exact Enrol note and Provision confirmation from the Global Constraints;
  - if the existing harness evaluates `render()`: a snapshot with `guard_ip: "192.168.1.159", guard_ip_source: "tunnel"` sets `#guardip` to `192.168.1.159 (learned from the Guard's connection)`, and a null `guard_ip` sets it to `–`.

  `test_changelog.py` must pass with a 0.4.2 entry.

- [ ] **Step 2: Run the tests and confirm they fail.** Run: `python -m pytest tests/app/test_page_script.py tests/app/test_changelog.py tests/app/test_controller.py -q`. Expected: FAIL.

- [ ] **Step 3: Make the copy, page, docs, changelog and version edits.**

- [ ] **Step 4: Run the full root suite.** Run: `python -m pytest -q`. Expected: all pass. Then `grep -rni "reserve" app/secure_alarm_companion --include=*.html --include=DOCS.md` must return nothing.

- [ ] **Step 5: Commit:** `release: app 0.4.2 (follow the Guard's address)`

---

## Hardware checkpoint (after merge and update, with the user)

1. After updating to 0.4.2, wait for the Guard to reconnect. In the Guard logs zip, `sac-tunnel.log` should show `tun-open ... addr=192.168.1.159`.
2. The app page shows `Guard address: 192.168.1.159 (learned from the Guard's connection)`. The app log has no `Guard address changed` line, because the address did not change.
3. Optional, real change: the user power-cycles the Guard, or changes its lease if the router allows. Once it reconnects from a new address, the page shows the new address within one refresh.
